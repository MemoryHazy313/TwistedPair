"""Opening the window on Linux (see ../launch.py for Windows). Places, sizes and
"always on top" are Qt's business here; a second start finds the open window
through instance.py."""

import logging
import os
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[3]
APP_ID = "twistedpair"
UI_TITLE = "TwistedPair"
ICON_FILE = Path(__file__).resolve().parents[1] / "assets" / "icon.jpg"

_last_launch = 0.0


def child_env(**extra) -> dict:
    """The environment for processes we start: what started the daemon must not
    decide how the window looks, and the package is found from anywhere."""
    env = {k: v for k, v in os.environ.items() if k != "NO_COLOR"}
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(ROOT / "app"), env.get("PYTHONPATH", "")) if x)
    env.update(extra)
    return env


def command(*args) -> list:
    return [sys.executable, "-m", "twistedpair", *args]


def desktop_app_command() -> list:
    return command("gui")


def _start(*args) -> subprocess.Popen:
    return subprocess.Popen(command(*args), cwd=str(ROOT / "app"), env=child_env(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def open_ui() -> str:
    """The window: a second one brings the first forward and ends (gui/main.py)."""
    global _last_launch
    if time.time() - _last_launch < 2:          # a double click must not open two windows
        return "already opening"
    _last_launch = time.time()
    _start("gui")
    log.info("opened the desktop app")
    return "opened"


def video_missing() -> list:
    """The video extras that are not installed (app/requirements-video-linux.lock)."""
    import importlib.util
    return [name for name, mod in (("numpy", "numpy"), ("yt-dlp", "yt_dlp"), ("PySide6-Addons", "PySide6.QtMultimedia"))
            if importlib.util.find_spec(mod) is None]


def open_video() -> str:
    missing = video_missing()
    if missing:
        return "missing: " + ", ".join(missing)
    _start("video")
    return "opened"


# What Windows is asked for about its terminal and the windows of other processes; here nobody can say.
user32 = None


def ensure_terminal_profile() -> None:
    pass


def find_ui_window():
    return None


def find_video_window():
    return None


def close_video() -> bool:
    return False


def set_topmost(_hwnd, _on: bool) -> None:
    pass
