"""Open the real UI on several pages in turn and capture each window to a PNG.

Uses the remembered last page to choose where the UI opens, closes the
window after each capture (the background player keeps running), and puts
the user's own last page back at the end.
Usage: .venv\\Scripts\\python tools\\snap_pages.py liked playlists artists
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
APP = TOOLS.parent / "app"
sys.path.insert(0, str(APP))
from twistedpair import config, launch  # noqa: E402

WM_CLOSE = 0x0010
PYW = str(Path(sys.executable).with_name("pythonw.exe"))
user_last = config.load().get("last_page")


def wait(cond, secs):
    end = time.time() + secs
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.25)
    return None


if launch.find_ui_window():
    # Never touch the user's own window: `open` would focus it instead of
    # opening a new one, and this script closes the window it captured.
    sys.exit("a TwistedPair window is open; close it first (ctrl+q), then run this again")

try:
    for page in sys.argv[1:]:
        config.update(last_page=page)
        subprocess.Popen([PYW, "-m", "twistedpair", "open"], cwd=APP, env={**os.environ, "PYTHONPATH": str(APP)})
        h = wait(launch.find_ui_window, 15)
        if not h:
            print(f"{page}: window did not open")
            continue
        time.sleep(4)                                   # let the page load its data
        out = Path(tempfile.gettempdir()) / f"twistedpair-page-{page}.png"
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                            str(TOOLS / "snap.ps1"), "-Hwnd", str(h), "-Out", str(out)], capture_output=True, text=True)
        print(f"{page}: {r.stdout.strip() or r.stderr.strip()}")
        ctypes.windll.user32.PostMessageW(h, WM_CLOSE, 0, 0)
        wait(lambda: not launch.find_ui_window(), 10)
        time.sleep(1)
finally:
    config.update(last_page=user_last)
