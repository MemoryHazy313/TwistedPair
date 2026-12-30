"""End-to-end window test: open the UI, move its window, then twice over: quit
everything while recording any windows that appear, reopen, and check the
window came back at exactly the same spot (no drift between reopens).
Opens a real window on screen; starts no music.

Usage: .venv\\Scripts\\python tools\\window_test.py
"""

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
APP = TOOLS.parent / "app"
sys.path.insert(0, str(APP))
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

from twistedpair import client, config, launch  # noqa: E402

PYW = str(Path(sys.executable).with_name("pythonw.exe"))
ENV = {**os.environ, "PYTHONPATH": str(APP)}
TARGET = (420, 160)


def wait(cond, secs, step=0.25):
    end = time.time() + secs
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


def daemon_ready():
    try:
        return client.call(5173, "GET", "/api/state", timeout=2).get("ready")
    except Exception:
        return False


def open_ui():
    subprocess.Popen([PYW, "-m", "twistedpair", "open"], cwd=APP)
    h = wait(launch.find_ui_window, 15)
    wait(daemon_ready, 20)
    time.sleep(2.5)                     # past the UI's first position check and save
    return h


h = launch.find_ui_window() or open_ui()
launch.move_frame_to(h, *TARGET)
time.sleep(3)
print(f"start: window at {launch.window_geometry(h)}, saved {config.load().get('window')}")

ok = True
for cycle in (1, 2):
    out = Path(tempfile.gettempdir()) / f"twistedpair-monitor-{cycle}.json"
    m = subprocess.Popen([sys.executable, str(TOOLS / "window_monitor.py"), "6", str(out)])
    time.sleep(0.5)
    subprocess.run([sys.executable, "-m", "twistedpair", "stop"], capture_output=True, env=ENV)
    m.wait()
    appeared = json.loads(out.read_text())
    gone = wait(lambda: not launch.find_ui_window() and not daemon_ready(), 5)
    h = open_ui()
    g = launch.window_geometry(h) if h else None
    same = bool(g) and (g["x"], g["y"]) == TARGET
    ok = ok and same and not appeared and bool(gone)
    print(f"cycle {cycle}: quit closed everything: {bool(gone)}; windows that flashed: {appeared or 'none'}; "
          f"reopened at {g}; exact position: {same}")
print("PASS" if ok else "FAIL")
