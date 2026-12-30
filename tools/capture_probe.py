"""Does the per-process capture hear the audio shell? Opens process loopback
on the shell's browser process for a few seconds and reports how much
audio came and how loud. Read-only: changes nothing, plays nothing. Run it
while a song plays through TwistedPair; while paused the peak is 0 and
only the frame count says the capture works.

    python tools/capture_probe.py [seconds]
"""

import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
from twistedpair import config, shell  # noqa: E402
from twistedpair.video import process_loopback as pl  # noqa: E402

seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
pid = shell.profile_owner_pid(config.SHELL_PROFILE_DIR)
if not pid:
    print("the audio shell is not running")
    sys.exit(1)
print(f"audio shell: pid {pid}")
t0 = time.time()
opened = pl.open_process_loopback(pid)
if not opened:
    print("process loopback could not be opened (Windows before 10 2004, or the activation failed: see the log)")
    sys.exit(1)
pa, stream, rate, channels, name = opened
print(f"opened in {time.time() - t0:.2f} s: {rate} Hz, {channels} channels, {name}")
total, peak, rms = 0, 0.0, []
end = time.time() + seconds
while time.time() < end:
    if stream.get_read_available() >= 1024:
        a = np.frombuffer(stream.read(1024), np.float32)
        total += 1024
        peak = max(peak, float(np.abs(a).max()))
        rms.append(float(np.sqrt(np.mean(a * a))))
    else:
        time.sleep(0.005)
stream.stop_stream()
stream.close()
pa.terminate()
print(f"{seconds:.0f} s: {total} frames ({total / rate:.2f} s of audio), peak {peak:.4f}, "
      f"mean rms {np.mean(rms) if rms else 0:.4f}")
print("hearing the shell" if peak > 0.001 else "silence (is a song playing through TwistedPair?)")
