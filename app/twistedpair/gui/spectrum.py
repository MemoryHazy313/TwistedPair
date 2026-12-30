"""What the visuals hear: the player's own sound as a list of band levels.

The sound comes only from the player's process tree (video/process_loopback,
the way the video panel's beat tracker hears it), never from the whole PC:
another app's sound must not dance on this screen. Where that cannot be had
(no numpy, no player process, an older Windows) the feed says so in one
plain sentence (why()) and gives silence; the visuals then move by
themselves.

A thread of its own reads the sound without blocking (a loopback gives no
data at all while nothing plays), looks at it about 90 times a second, and
puts a finished list where levels() finds it. The window's thread only ever
takes that list, so a slow frame never holds the sound up and the sound
never holds a frame up.
"""

import logging
import math
import threading
import time

from PySide6.QtCore import QObject

log = logging.getLogger(__name__)

BANDS = 64
F_MIN, F_MAX = 40.0, 16000.0
HOP_S = 1 / 90                      # how often the bands are taken: a little more often than a screen draws
LONG, SHORT = 4096, 2048            # samples looked at for the low notes and for the rest
SPLIT_HZ = 250.0                    # below: the long look, above: the short one
NEWEST = 0.16                       # the part of a look after its peak: the newest sound counts most. An even
                                    # window has its peak in the middle, 43 ms in the past for the low notes
TILT_DB = 3.0                       # dB per octave added: music falls about this much, the eye wants it level
RANGE_DB = 38.0                     # from an empty band to a full one
FLOOR_DB = -110.0                   # quieter than this is silence (an app's sound has no hiss of its own)
ATTACK_S = 0.008                    # how fast a level rises
FALL = 6.0                          # how fast a fall speeds up (full heights per second, per second)
LIFT, LIFT_S = 0.85, 0.9            # what stands out from the last second counts this much more: a steady wall of sound moves too
HEADROOM_DB = 2.0                   # the loudest band stays this far under a full one, so the tops still move
CEILING_MIN_DB = -82.0              # the gain goes no further
CEILING_RISE_S = 0.12               # the gain follows louder music this fast ...
CEILING_FALL_DB = 5.0               # ... and quieter music by this many dB a second
STALL_S, STALL_MAX_S = 3.0, 30.0    # no data this long: open the capture again, later and later
QUIET_S = 0.6                       # silence this long: the sound is not active
SILENT_S = 4.0                      # and this long, though a song plays: it is said
REST_S = 0.05                       # between two looks at silence that has settled

NO_PLAYER = "No sound to follow: the player is not running"
NO_NUMPY = "No sound to follow: the video extras are not installed"
NO_CAPTURE = "No sound to follow: Windows does not hand it over"
NO_SOUND = "No sound to follow: the player on this PC is silent (muted, or the song plays elsewhere)"


class Listening:
    """One start() of the feed: what its thread hears, until it is told to
    end. The thread knows only this, never the feed, so an earlier thread
    cannot write into what a later one hears, and a feed that is thrown
    away takes its thread with it."""

    def __init__(self, pid: int, bands: int):
        self.pid, self.bands = pid, bands
        self.end = threading.Event()
        self.thread = None
        self.source, self.reason = "idle", ""
        self.levels, self.wave = [0.0] * bands, []
        self.bass = self.pulse = 0.0
        self.pulse_at = self.heard_at = 0.0
        self.since = time.monotonic()       # sound, or the wish for it, began here

    def fail(self, reason: str) -> None:
        self.levels, self.wave = [0.0] * self.bands, []
        self.bass = self.pulse = 0.0
        self.source, self.reason = "idle", reason


class SpectrumFeed(QObject):
    """start(pid), stop(), and the latest of what is heard: levels(),
    bass(), pulse(), wave(). `source` is "process" while the player's sound
    is being read, else "idle" (why() says why)."""

    def __init__(self, parent=None, bands: int = BANDS):
        super().__init__(parent)
        self.bands = bands
        self.now = Listening(0, bands)
        holder = self._holder = [self.now]      # what the destroyed signal may still touch
        self.destroyed.connect(lambda *_: holder[0].end.set())

    # ---------- what the window asks ----------

    @property
    def source(self) -> str:
        return self.now.source

    def levels(self) -> list:
        """The bands from low to high, 0..1. Not to be changed: the list is shared."""
        return self.now.levels

    def wave(self) -> list:
        """The sound itself, about a fiftieth of a second of it, -1..1; empty in silence."""
        return self.now.wave

    def bass(self) -> float:
        return self.now.bass

    def pulse(self) -> float:
        """1 at a beat in the bass, gone about half a second later."""
        now = self.now
        return now.pulse * math.exp(-(time.monotonic() - now.pulse_at) / 0.18) if now.pulse else 0.0

    def active(self) -> bool:
        """Real sound is arriving."""
        return self.now.source == "process" and time.monotonic() - self.now.heard_at < QUIET_S

    def why(self) -> str:
        """Why nothing can be heard, in one sentence; "" while it can (or is not known yet)."""
        now = self.now
        if now.source == "process" and time.monotonic() - max(now.since, now.heard_at) > SILENT_S:
            return NO_SOUND
        return now.reason

    # ---------- start and stop ----------

    def start(self, pid) -> None:
        """Listen to this process and its children. The same pid again
        changes nothing; another one (the player was restarted) moves over.
        Returns at once: numpy and the capture are opened on the thread."""
        pid = int(pid or 0)
        if pid and pid == self.now.pid and self.now.thread is not None and self.now.thread.is_alive():
            return
        self._begin(pid)
        if not pid:
            self.now.reason = NO_PLAYER
            return
        self.now.thread = threading.Thread(target=listen, args=(self.now,), name="spectrum", daemon=True)
        self.now.thread.start()

    def stop(self) -> None:
        """The thread ends by itself within a few milliseconds (it is not waited for: this is the window's thread)."""
        self._begin(0)

    def _begin(self, pid: int) -> None:
        self.now.end.set()
        self.now = self._holder[0] = Listening(pid, self.bands)


# ---------- the thread ----------

def listen(now: Listening) -> None:
    """The thread: the capture opened, read until the end, closed again."""
    try:
        import numpy as np
    except ImportError:
        now.fail(NO_NUMPY)
        return
    captures = []                               # the one that is open, or none
    try:
        if not open_capture(now.pid, captures):
            now.fail(NO_CAPTURE)
            return
        ear = Ear(np, captures[0][2], now.bands)
        now.since = time.monotonic()
        now.source = "process"
        log.info("visuals: listening to process %s", now.pid)
        read(now, captures, ear, np)
    except Exception:                           # noqa: BLE001  (a broken capture must not take the app with it)
        log.exception("visuals: the sound could not be read")
        now.fail(NO_CAPTURE)
    finally:
        close_capture(captures)


def open_capture(pid: int, captures: list) -> bool:
    from ..video import process_loopback
    opened = process_loopback.open_process_loopback(pid)
    if opened is not None:
        captures.append(opened)
    return opened is not None


def close_capture(captures: list) -> None:
    while captures:
        stream = captures.pop()[1]
        try:
            stream.stop_stream()
            stream.close()
        except Exception:                       # noqa: BLE001  (the process is gone: there is nothing to close)
            log.debug("visuals: closing the capture", exc_info=True)


def read(now: Listening, captures: list, ear, np) -> None:
    """Until the end is asked for, or no capture can be had any more."""
    last_data = last_look = time.monotonic()
    patience = STALL_S
    while not now.end.is_set():
        _, stream, rate, channels, _ = captures[0]
        at = time.monotonic()
        frames = stream.get_read_available()
        if frames > 0:
            data = np.frombuffer(stream.read(frames), dtype=np.float32)
            ear.hear(data.reshape(-1, channels).mean(axis=1) if channels > 1 else data)
            last_data, patience = at, STALL_S
        elif at - last_data > 0.1:
            ear.hear(np.zeros(int(rate * HOP_S), np.float32))   # nothing comes while nothing plays: silence
        if at - last_data > patience:           # the capture may have died with the process: a new one, now and then
            close_capture(captures)
            last_data, patience = at, min(patience * 2, STALL_MAX_S)
            if not open_capture(now.pid, captures):
                now.fail(NO_PLAYER)
                return
        resting = False
        if at - last_look >= HOP_S:
            heard = ear.look(at - last_look)
            last_look = at
            now.levels, now.wave, now.bass = ear.levels, ear.wave, ear.bass
            if heard:
                now.heard_at = at
            if ear.beat:
                now.pulse, now.pulse_at = 1.0, at
            resting = not heard and not any(ear.levels)
        now.end.wait(REST_S if resting else 0.004)      # silence is looked at less often: a paused song costs nothing


def lopsided(np, size: int):
    """A window that rises slowly and falls fast at the newest sound."""
    after = max(8, int(size * NEWEST))
    up, down = np.arange(size - after) / (size - after), np.arange(after) / after
    return np.concatenate((np.sin(up * np.pi / 2) ** 2, np.cos(down * np.pi / 2) ** 2)).astype(np.float32)


class Ear:
    """Sound in, levels out: no thread, no clock and no Windows in it, so the
    test can feed it tones. numpy is handed in (it is an optional extra)."""

    def __init__(self, np, rate: int, bands: int = BANDS):
        self.np, self.rate, self.n = np, rate, bands
        self.heard = np.zeros(LONG, np.float32)         # the last LONG samples
        edges = F_MIN * (F_MAX / F_MIN) ** (np.arange(bands + 1) / bands)
        self.centres = np.sqrt(edges[:-1] * edges[1:])
        self.tilt = TILT_DB * np.log2(self.centres / 100.0)
        self.low = int(np.searchsorted(self.centres, SPLIT_HZ))
        self.looks = []                 # (samples, window, frequencies, first bin and one-past-last bin of each band)
        for size in (LONG, SHORT):
            freqs = np.fft.rfftfreq(size, 1 / rate)
            first = np.searchsorted(freqs, edges[:-1])
            last = np.maximum(np.searchsorted(freqs, edges[1:]), first + 1)
            window = lopsided(np, size)
            self.looks.append((size, window / (window.sum() / 2), freqs, first, last))
        self.db = np.full(bands, FLOOR_DB)
        self.level = np.zeros(bands)
        self.usual = np.zeros(bands)    # what each band was like lately
        self.speed = np.zeros(bands)    # how fast each band is falling
        self.ceiling = None             # dB that fills a band: the gain
        self.levels = [0.0] * bands
        self.wave = []
        self.wave_top = 0.0
        self.wave_last = None           # the piece of sound shown last
        self.bass, self.bass_slow, self.beat, self.since_beat = 0.0, 0.0, False, 1.0

    def hear(self, mono) -> None:
        """New samples, however many came."""
        if len(mono) >= LONG:
            self.heard = self.np.array(mono[-LONG:], self.np.float32)
        elif len(mono):
            self.heard = self.np.concatenate((self.heard[len(mono):], mono))

    def look(self, dt: float) -> bool:
        """The bands of what was heard last, moved on by dt seconds. True when there was sound."""
        np = self.np
        for part, (size, window, freqs, first, last) in enumerate(self.looks):
            strength = np.abs(np.fft.rfft(self.heard[-size:] * window))
            # a band is its loudest frequency; one narrower than the look's own steps is read between two of them
            loud = np.maximum.reduceat(np.append(strength, 0.0), np.stack((first, last), 1).ravel())[::2]
            wide = last - first > 1
            value = np.where(wide, loud, np.interp(self.centres, freqs, strength))
            db = 20 * np.log10(value + 1e-9)
            if part == 0:
                self.db = db
            else:
                self.db[self.low:] = db[self.low:]
        top = float(self.db.max())
        heard = top > FLOOR_DB
        target = np.zeros(self.n)
        if heard:
            tilted = self.db + self.tilt
            peak = max(CEILING_MIN_DB, float(tilted[self.db > FLOOR_DB].max()) + HEADROOM_DB)
            if self.ceiling is None:
                self.ceiling = peak
            elif peak > self.ceiling:
                self.ceiling += (peak - self.ceiling) * (1 - math.exp(-dt / CEILING_RISE_S))
            else:
                self.ceiling = max(peak, self.ceiling - CEILING_FALL_DB * dt)
            target = np.clip((tilted - self.ceiling + RANGE_DB) / RANGE_DB, 0.0, 1.0) ** 1.35
            target[self.db <= FLOOR_DB] = 0.0
            pad = np.pad(target, 1, mode="edge")
            target = 0.7 * target + 0.15 * (pad[:-2] + pad[2:])     # neighbours lean on each other: a hill, not spikes
        # what is always there sinks to the lower half, a hit rises over it
        # (downwards less: quiet music after loud is quiet, not gone)
        shown = np.clip(0.75 * target + np.maximum(LIFT * (target - self.usual), -0.3 * target), 0.0, 1.0)
        self.usual += (target - self.usual) * (1 - math.exp(-dt / LIFT_S))
        full, target = target, shown
        rising = target > self.level
        self.speed = np.where(rising, 0.0, self.speed + FALL * dt)
        fallen = np.maximum(target, self.level - self.speed * dt)
        self.level = np.where(rising, self.level + (target - self.level) * (1 - math.exp(-dt / ATTACK_S)), fallen)
        self.level[self.level < 0.002] = 0.0
        self.levels = self.level.tolist()
        self.bass = float(self.level[:max(1, self.n // 6)].mean())
        self._listen_for_beat(float(full[:max(1, self.n // 6)].mean()), dt)
        self._take_wave(heard)
        return heard

    def _listen_for_beat(self, bass: float, dt: float) -> None:
        """A beat: the bass well over what it was lately, and not twice at once."""
        self.since_beat += dt
        self.beat = bass > 0.25 and bass > self.bass_slow * 1.22 + 0.04 and self.since_beat > 0.24
        if self.beat:
            self.since_beat = 0.0
        self.bass_slow += (bass - self.bass_slow) * (1 - math.exp(-dt / 0.22))

    def _take_wave(self, heard: bool) -> None:
        """The last samples. They begin where the sound crosses zero upwards,
        at the crossing after which it looks most like what was shown last:
        so the picture of a held note stands still, and music sways."""
        np = self.np
        if not heard:
            self.wave, self.wave_last = [], None
            return
        size = 1024
        tail = self.heard[-2 * size:]
        soft = np.convolve(tail, np.full(15, 1 / 15), mode="same")
        crossings = np.nonzero((soft[:size - 1] <= 0) & (soft[1:size] > 0))[0][-32:]
        if not len(crossings):
            start = size
        elif self.wave_last is None:
            start = int(crossings[-1])
        else:
            pieces = soft[crossings[:, None] + np.arange(0, size, 2)]
            alike = pieces @ self.wave_last / (np.sqrt((pieces * pieces).sum(axis=1)) + 1e-9)
            start = int(crossings[int(alike.argmax())])
        piece = soft[start:start + size:2]
        self.wave_last = piece
        top = float(np.abs(piece).max())
        self.wave_top = max(top, self.wave_top * 0.985, 1e-5)
        self.wave = (piece / self.wave_top).tolist()


class Caps:
    """The peak caps over the bars: each waits a moment on its band's highest
    point, then drops, faster and faster."""
    HOLD_S, GRAVITY = 0.35, 1.9

    def __init__(self, n: int):
        self.at = [0.0] * n
        self.speed = [0.0] * n
        self.wait = [0.0] * n

    def step(self, levels, dt: float) -> list:
        at, speed, wait = self.at, self.speed, self.wait
        for i, v in enumerate(levels):
            if v >= at[i]:
                at[i], speed[i], wait[i] = v, 0.0, self.HOLD_S
            elif wait[i] > 0:
                wait[i] -= dt
            else:
                speed[i] += self.GRAVITY * dt
                at[i] = max(v, at[i] - speed[i] * dt)
        return at
