"""The sound of one process tree (the browser that plays) and nothing else, on
Linux: PulseAudio, or PipeWire with its PulseAudio side. pactl says which stream
belongs to the browser, parec reads that stream alone. The same shape as the
Windows module: get_read_available, read, stop_stream, close."""

import json
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

RATE, CHANNELS = 48000, 2
FRAME = 4 * CHANNELS                # 32 bit float
KEEP = RATE * FRAME // 2            # half a second: older sound is of no use to a picture
LOOK_S = 1.0                        # how often the browser's stream is looked for (it is there only while music is loaded)


def tree(root: int) -> set:
    """A process and everything it started."""
    parents = {}
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                parents[int(p.name)] = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                pass
    out, grew = {int(root)}, True
    while grew:
        more = {pid for pid, parent in parents.items() if parent in out} - out
        grew = bool(more)
        out |= more
    return out


def find_stream(root: int):
    """The number of the sound stream of this process tree, or None."""
    try:
        said = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True, timeout=5).stdout
        streams = json.loads(said or b"[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    pids = tree(root)
    for s in streams if isinstance(streams, list) else []:
        try:
            if int((s.get("properties") or {}).get("application.process.id") or 0) in pids:
                return int(s["index"])
        except (KeyError, TypeError, ValueError):
            pass
    return None


class PulseStream:
    """Quacks like the stream audio_capture reads. Gives nothing while there is no music."""
    rate, channels = RATE, CHANNELS

    def __init__(self, pid: int):
        self.pid = pid
        self.lock = threading.Lock()
        self.data = bytearray()
        self.proc = None
        self.over = threading.Event()
        threading.Thread(target=self._run, name="pulse-capture", daemon=True).start()

    def _run(self) -> None:
        while not self.over.is_set():
            index = find_stream(self.pid)
            if index is None:
                self.over.wait(LOOK_S)
                continue
            try:
                proc = self.proc = subprocess.Popen(
                    ["parec", f"--monitor-stream={index}", "--format=float32le", f"--rate={RATE}", f"--channels={CHANNELS}",
                     "--latency-msec=20", "--raw"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as e:
                log.warning("the sound cannot be read: %s", e)
                return
            if self.over.is_set():              # closed while it was being opened
                proc.terminate()
            log.info("listening to stream %s of process %s", index, self.pid)
            while not self.over.is_set():
                got = proc.stdout.read1(1 << 16)
                if not got:
                    break
                with self.lock:
                    self.data += got
                    if len(self.data) > KEEP:
                        del self.data[: (len(self.data) - KEEP) // FRAME * FRAME]
            proc.terminate()
            proc.stdout.close()
            proc.wait()
            self.over.wait(0.2)                 # the stream ended (another song, another output): looked for again

    def get_read_available(self) -> int:
        with self.lock:
            return len(self.data) // FRAME

    def read(self, frames: int, exception_on_overflow: bool = False) -> bytes:
        until = time.monotonic() + 1.0
        while self.get_read_available() < frames and time.monotonic() < until and not self.over.is_set():
            time.sleep(0.003)
        with self.lock:
            out = bytes(self.data[: frames * FRAME])
            del self.data[: frames * FRAME]
        return out.ljust(frames * FRAME, b"\0")

    def stop_stream(self) -> None:
        self.over.set()
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()

    def close(self) -> None:
        self.stop_stream()


class NoPortAudio:
    def terminate(self) -> None:
        pass


def open_process_loopback(pid: int):
    """(pa, stream, rate, channels, name) as audio_capture wants it, or None without PulseAudio's tools."""
    if not pid or not (shutil.which("pactl") and shutil.which("parec")):
        return None
    stream = PulseStream(int(pid))
    return NoPortAudio(), stream, stream.rate, stream.channels, f"process {pid}"
