"""
audio_capture.py — Captures system audio via WASAPI loopback (Windows).
Sends chunks at 44.1kHz (Shazam-friendly), not 16kHz.
"""

import threading
import logging
import math
import numpy as np
try:
    import pyaudiowpatch as pyaudio
except ImportError:             # Linux: the player's own stream only (linux/video/process_loopback.py)
    pyaudio = None
import wave
import io
import time

from .beat_tracker import BeatTracker

log = logging.getLogger(__name__)

# ── Device-change resilience ─────────────────────────────────────────────────
# A WASAPI loopback endpoint delivers NO data while nothing renders to it, and a
# blocking stream.read() then hangs forever. That happens when the user switches
# output device (the music moves, the captured endpoint goes idle) or the player
# releases its stream. So we never block: poll get_read_available(), and if no
# data arrives for STALL_REOPEN_S, tear PortAudio down completely and reopen on
# the *current* default output. A full Pa_Terminate is required: PortAudio only
# re-enumerates devices when its init refcount drops to zero.
STALL_REOPEN_S      = 3.0    # no data this long -> reopen on current default
STALL_REOPEN_MAX_S  = 30.0   # backoff cap while the system stays silent
SILENT_CHUNKS_REOPEN = 2     # consecutive digitally-silent chunks -> reopen
                             # (old device still alive but music moved away)
_FRAMES_PER_BUFFER  = 1024


class AudioCapture:
    def __init__(self, chunk_duration=8.0, target_pid=None):
        """
        chunk_duration: seconds per chunk. 8s gives Shazam more to work with
                        than 5s, especially for songs with long intros.
        target_pid: capture this process tree's sound only (TwistedPair: the
                    audio shell), through process_loopback; None, or a PC that
                    cannot do it, captures the whole output.
        """
        self.chunk_duration = chunk_duration
        self.target_pid = target_pid
        self.source = None            # "process" or "output": what the last open gave
        self.is_running = False
        self._thread = None
        self._gen = 0          # bumped on every start(); a stale thread exits on mismatch

        self.on_chunk        = None   # (wav_bytes,)
        self.on_level        = None   # float 0..1  (overall RMS)
        self.on_spectrum     = None   # list[float]  per-band levels, 0..1
        self.on_viz_spectrum = None   # list[float]  per-band levels for VizScreen
        self.on_beat         = None   # dict  beat event from BeatTracker (raw audio, not the AGC'd bands)
        self.on_error        = None   # str
        self._beats          = BeatTracker()

        # AGC: running peak magnitude across all FFT bins.
        # Instant attack, slow exponential decay (~23s half-life at 60 fps).
        # Keeps bars full-height regardless of system volume level.
        self._agc_max = 1e-6

        # Sliding-window buffer for mini viz (on_spectrum) — 2048-sample window, 1024-sample hop
        self._spec_buf   = []
        self._spec_samps = 0

        # Separate FFT state for VizScreen (configurable window size / bar count)
        self._viz_fft_size  = 1024   # FFT window length (samples)
        self._viz_n_bars    = 48     # number of log-spaced bands
        self._viz_fft_buf   = []     # raw mono sample accumulator
        self._viz_fft_samps = 0      # samples currently buffered
        self._viz_agc_max   = 1e-6   # separate AGC ceiling for viz

    def start(self):
        if self.is_running:
            return
        self._agc_max       = 1e-6   # reset ceiling on each new listening session
        self._viz_agc_max   = 1e-6
        self._spec_buf      = []
        self._spec_samps    = 0
        self._viz_fft_buf   = []
        self._viz_fft_samps = 0
        self._beats.reset()
        self.is_running = True
        self._gen += 1
        self._thread = threading.Thread(target=self._capture_loop, args=(self._gen,), daemon=True)
        self._thread.start()

    def set_viz_fft_size(self, n):
        """Change FFT window size for the VizScreen spectrum (256–4096)."""
        self._viz_fft_size  = n
        self._viz_fft_buf   = []
        self._viz_fft_samps = 0
        self._viz_agc_max   = 1e-6

    def set_viz_bar_count(self, n):
        """Change the number of frequency bands emitted to VizScreen."""
        self._viz_n_bars = n

    def stop(self):
        self.is_running = False
        if self._thread:
            self._thread.join(timeout=3)
            if self._thread.is_alive():
                log.warning("Audio: capture thread did not exit within 3s")

    def _open_loopback(self):
        """The target process tree's sound when one is set and Windows can
        (process loopback), else a fresh PortAudio instance (re-enumerates
        devices) and a loopback stream on the current default output.
        Returns (pa, stream, rate, channels, name) or None when no loopback
        device exists. Raises on open failure."""
        if self.target_pid:
            from .process_loopback import open_process_loopback
            opened = open_process_loopback(self.target_pid)
            if opened:
                self.source = "process"
                return opened
            log.warning("Audio: process loopback unavailable; capturing the whole output")
        self.source = "output"
        return self._open_output_loopback()

    @staticmethod
    def _open_output_loopback():
        if pyaudio is None:
            return None
        pa = pyaudio.PyAudio()
        try:
            wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = pa.get_device_info_by_index(
                wasapi_info["defaultOutputDevice"]
            )

            loopback_device = None
            for i in range(pa.get_device_count()):
                dev = pa.get_device_info_by_index(i)
                if (dev["name"].startswith(default_speakers["name"])
                        and dev["isLoopbackDevice"]):
                    loopback_device = dev
                    break

            if not loopback_device:
                pa.terminate()
                return None

            native_rate = int(loopback_device["defaultSampleRate"])
            channels = loopback_device["maxInputChannels"]
            stream = pa.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=native_rate,
                input=True,
                input_device_index=loopback_device["index"],
                frames_per_buffer=_FRAMES_PER_BUFFER,
            )
            return pa, stream, native_rate, channels, default_speakers["name"]
        except Exception:
            pa.terminate()
            raise

    @staticmethod
    def _close_loopback(pa, stream):
        try:
            if stream is not None:
                stream.stop_stream()
                stream.close()
        except Exception:
            pass
        try:
            if pa is not None:
                pa.terminate()
        except Exception:
            pass

    def _capture_loop(self, gen):
        pa = stream = None
        try:
            opened = self._open_loopback()
            if not opened:
                if self.on_error:
                    self.on_error("No WASAPI loopback device found.")
                return
            pa, stream, native_rate, channels, dev_name = opened
            log.info(f"Audio: capturing '{dev_name}' ({native_rate} Hz, {channels} ch)")
            frames_per_buffer = _FRAMES_PER_BUFFER

            accumulated = []
            accumulated_samples = 0
            target_samples = int(native_rate * self.chunk_duration)

            last_data     = time.monotonic()
            reopen_after  = STALL_REOPEN_S
            silent_chunks = 0
            reopen_reason = None

            while self.is_running and gen == self._gen:
                # ── (Re)open on the current default device when needed ──────
                if reopen_reason:
                    self._close_loopback(pa, stream)
                    pa = stream = None
                    try:
                        opened = self._open_loopback()
                    except Exception as e:
                        opened = None
                        log.warning(f"Audio: reopen failed: {e}")
                    if not opened:
                        # No device right now (unplugged, all disabled) — retry later
                        time.sleep(min(reopen_after, 2.0))
                        reopen_after = min(reopen_after * 2, STALL_REOPEN_MAX_S)
                        continue
                    old_name = dev_name
                    pa, stream, native_rate, channels, dev_name = opened
                    if dev_name != old_name:
                        log.info(f"Audio: output device changed '{old_name}' -> '{dev_name}' "
                                 f"({native_rate} Hz, {channels} ch) [{reopen_reason}]")
                    else:
                        log.debug(f"Audio: reopened '{dev_name}' [{reopen_reason}]")
                    accumulated = []
                    accumulated_samples = 0
                    target_samples = int(native_rate * self.chunk_duration)
                    self._spec_buf, self._spec_samps = [], 0
                    self._viz_fft_buf, self._viz_fft_samps = [], 0
                    self._beats.reset(native_rate)
                    last_data = time.monotonic()
                    reopen_reason = None

                # ── Non-blocking read: an idle loopback endpoint never returns ─
                try:
                    avail = stream.get_read_available()
                except Exception as e:
                    reopen_reason = f"stream error: {e}"
                    continue
                if avail < frames_per_buffer:
                    idle = time.monotonic() - last_data
                    if idle > reopen_after:
                        if reopen_after == STALL_REOPEN_S:
                            log.info(f"Audio: no data from '{dev_name}' for {idle:.0f}s "
                                     f"— checking current default output")
                        reopen_reason = f"no data for {idle:.0f}s"
                        reopen_after = min(reopen_after * 2, STALL_REOPEN_MAX_S)
                    else:
                        time.sleep(0.005)
                    continue
                try:
                    data = stream.read(frames_per_buffer, exception_on_overflow=False)
                except Exception as e:
                    reopen_reason = f"read error: {e}"
                    continue
                last_data    = time.monotonic()
                reopen_after = STALL_REOPEN_S

                audio_array = np.frombuffer(data, dtype=np.float32)

                if self.on_level or self.on_spectrum or self.on_viz_spectrum or self.on_beat:
                    # Mix frame to mono for analysis
                    if channels > 1:
                        frame_mono = audio_array.reshape(-1, channels).mean(axis=1)
                    else:
                        frame_mono = audio_array

                    on_beat = self.on_beat
                    if on_beat:
                        for ev in self._beats.feed(frame_mono, native_rate):
                            on_beat(ev)

                    if self.on_level:
                        rms = float(np.sqrt(np.mean(frame_mono ** 2)))
                        if rms < 1e-6:
                            level = 0.0
                        else:
                            db = 20.0 * math.log10(rms)
                            level = max(0.0, min(1.0, (db + 60.0) / 60.0))
                        self.on_level(level)

                    # Initialized before the conditional: on_spectrum can be
                    # assigned from the UI thread between the two checks below,
                    # which would otherwise hit an undefined _spec_chunk.
                    _spec_chunk = None
                    if self.on_spectrum:
                        self._spec_buf.append(frame_mono)
                        self._spec_samps += len(frame_mono)
                        if self._spec_samps >= 2048:
                            _combined        = np.concatenate(self._spec_buf)
                            _spec_chunk      = _combined[:2048]
                            self._spec_buf   = [_spec_chunk[1024:]]
                            self._spec_samps = len(self._spec_buf[0])
                    if self.on_spectrum and _spec_chunk is not None:
                        n = 2048
                        if n >= 64:
                            windowed = _spec_chunk * np.hanning(n)
                            fft_mag  = np.abs(np.fft.rfft(windowed)) / (n * 0.5)
                            freqs    = np.fft.rfftfreq(n, d=1.0 / native_rate)

                            # ── AGC (Automatic Gain Control) ──────────────────────────
                            # DO NOT CHANGE these values without understanding the full
                            # system. This block is what makes the visualizer work at any
                            # volume level (20%–100%). Changing it will break low-volume
                            # behavior.
                            #
                            # Key design decisions:
                            #   - Peak measured ONLY within displayed range (60–16kHz).
                            #     Out-of-range content (notifications, >16kHz) must not
                            #     inflate the ceiling and suppress the displayed bars.
                            #   - Instant attack: a new loud frame sets the ceiling
                            #     immediately so bars never clip.
                            #   - 0.990 decay per emit (~23fps with 2048 window) = ~3s half-life.
                            #     Fast enough to recover within seconds when the user
                            #     lowers volume. 0.9995 (the previous value) had a 30s
                            #     half-life and caused flat bars at low volumes.
                            #   - _agc_max is reset to 1e-6 in start() so each listening
                            #     session calibrates fresh with no stale ceiling.
                            # ──────────────────────────────────────────────────────────
                            disp_mask  = (freqs >= 60.0) & (freqs <= 16000.0)
                            frame_peak = float(np.max(fft_mag[disp_mask])) if disp_mask.any() else 1e-6
                            if frame_peak > self._agc_max:
                                self._agc_max = frame_peak          # instant attack
                            else:
                                self._agc_max *= 0.990              # ~1.5s half-life at ~47fps
                            fft_norm = fft_mag / max(self._agc_max, 1e-6)

                            n_bars, f_min, f_max = 22, 60.0, 16000.0
                            bands = []
                            for i in range(n_bars):
                                f_lo = f_min * (f_max / f_min) ** (i / n_bars)
                                f_hi = f_min * (f_max / f_min) ** ((i + 1) / n_bars)
                                mask = (freqs >= f_lo) & (freqs < f_hi)
                                # np.max picks the loudest bin in the band instead of
                                # averaging quiet noise bins — critical for low volumes
                                mag  = float(np.max(fft_norm[mask])) if mask.any() else 0.0
                                if mag > 1e-10:
                                    db   = 20.0 * math.log10(mag)
                                    # 40 dB window: after AGC the loudest band is always
                                    # near 0 dBFS, so -40..0 fills the bars naturally
                                    blvl = max(0.0, min(1.0, (db + 40.0) / 40.0))
                                else:
                                    blvl = 0.0
                                bands.append(blvl)
                            self.on_spectrum(bands)

                    if self.on_viz_spectrum:
                        self._viz_fft_buf.append(frame_mono)
                        self._viz_fft_samps += len(frame_mono)
                        if self._viz_fft_samps >= self._viz_fft_size:
                            combined = np.concatenate(self._viz_fft_buf)
                            chunk    = combined[:self._viz_fft_size]
                            hop      = min(self._viz_fft_size // 2, 2048)
                            remaining = chunk[hop:]
                            self._viz_fft_buf   = [remaining]
                            self._viz_fft_samps = len(remaining)

                            vn       = self._viz_fft_size
                            windowed = chunk * np.hanning(vn)
                            fft_mag  = np.abs(np.fft.rfft(windowed)) / (vn * 0.5)
                            vfreqs   = np.fft.rfftfreq(vn, d=1.0 / native_rate)

                            vdisp  = (vfreqs >= 60.0) & (vfreqs <= 16000.0)
                            vpeak  = float(np.max(fft_mag[vdisp])) if vdisp.any() else 1e-6
                            if vpeak > self._viz_agc_max:
                                self._viz_agc_max = vpeak
                            else:
                                self._viz_agc_max *= 0.99
                            vfft_norm = fft_mag / max(self._viz_agc_max, 1e-6)

                            vn_bars, vf_min, vf_max = self._viz_n_bars, 60.0, 16000.0
                            viz_bands = []
                            for j in range(vn_bars):
                                vf_lo = vf_min * (vf_max / vf_min) ** (j / vn_bars)
                                vf_hi = vf_min * (vf_max / vf_min) ** ((j + 1) / vn_bars)
                                vmask = (vfreqs >= vf_lo) & (vfreqs < vf_hi)
                                if vmask.any():
                                    vmag = float(np.max(vfft_norm[vmask]))
                                else:
                                    # Band narrower than one FFT bin — use nearest bin
                                    vmag = float(vfft_norm[np.argmin(np.abs(vfreqs - (vf_lo + vf_hi) * 0.5))])
                                if vmag > 1e-10:
                                    vdb   = 20.0 * math.log10(vmag)
                                    vblvl = max(0.0, min(1.0, (vdb + 40.0) / 40.0))
                                else:
                                    vblvl = 0.0
                                viz_bands.append(vblvl)
                            self.on_viz_spectrum(viz_bands)

                accumulated.append(audio_array)
                accumulated_samples += len(audio_array) // channels

                if accumulated_samples >= target_samples:
                    full_audio = np.concatenate(accumulated)

                    # Mix to mono
                    if channels > 1:
                        full_audio = full_audio.reshape(-1, channels).mean(axis=1)

                    # Normalize volume so quiet audio still gets fingerprinted
                    peak = np.max(np.abs(full_audio))
                    if peak > 0.001:
                        full_audio = full_audio / peak * 0.9
                        silent_chunks = 0
                    else:
                        # Data flows but it is digital silence: the music may have
                        # moved to another output while this one stays open.
                        silent_chunks += 1
                        if silent_chunks >= SILENT_CHUNKS_REOPEN:
                            silent_chunks = 0
                            reopen_reason = f"{SILENT_CHUNKS_REOPEN} silent chunks"

                    # Convert to 44100Hz WAV (Shazam's preferred rate)
                    wav_bytes = self._to_wav_bytes(full_audio, native_rate, target_rate=44100)

                    if self.on_chunk:
                        self.on_chunk(wav_bytes)

                    accumulated = []
                    accumulated_samples = 0

        except Exception as e:
            log.exception("Audio capture error")
            if self.on_error:
                self.on_error(f"Audio capture error: {e}")
        finally:
            self._close_loopback(pa, stream)

    @staticmethod
    def _to_wav_bytes(float32_audio, source_rate, target_rate=44100):
        """Convert float32 mono to WAV at target sample rate."""
        if source_rate != target_rate:
            duration = len(float32_audio) / source_rate
            target_length = int(duration * target_rate)
            indices = np.linspace(0, len(float32_audio) - 1, target_length)
            float32_audio = np.interp(indices, np.arange(len(float32_audio)), float32_audio)

        int16_audio = (float32_audio * 32767).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(target_rate)
            wf.writeframes(int16_audio.tobytes())
        return buf.getvalue()
