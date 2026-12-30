"""The audio shell on Linux: Brave or Chrome with a profile of its own, running
the player page (see ../shell.py for Windows).

A window cannot be put out of sight on every Linux desktop (Wayland lets no
program choose its place). So the browser gets a screen of its own that nobody
sees, from Xvfb. Its sound goes to the desktop's sound server as usual, and the
desktop's media keys reach it through MPRIS, which the browser offers by itself.
Without Xvfb it opens minimized on the ordinary screen."""

import json
import logging
import os
import secrets
import shutil
import signal
import struct
import subprocess
import time
from pathlib import Path

from . import browser
from .browser import PROFILE_PREFS, prepare_profile  # noqa: F401  (part of this module's face)

log = logging.getLogger(__name__)

BROWSER_EXES = {"brave", "brave-browser", "brave-browser-stable", "brave-origin", "google-chrome", "google-chrome-stable",
                "google-chrome-beta", "chrome"}
BROWSER_CANDIDATES = ["brave-browser", "brave", "brave-browser-stable", "google-chrome-stable", "google-chrome",
                      "/opt/brave.com/brave/brave", "/opt/google/chrome/chrome"]
STOP_WAIT = 4.0         # seconds a browser gets to end by itself
XVFB_WAIT = 10.0        # seconds the unseen screen may take to come up

_ignored = set()        # browser settings already warned about


def find_browser(configured: str = "") -> str:
    """The browser for the shell: the configured one, else the first installed.
    Only ever Brave or Chrome: the setting cannot make the player start some
    other program. (Chromium itself lacks Widevine, which Spotify's player needs.)"""
    if configured and Path(configured).name not in BROWSER_EXES:
        if configured not in _ignored:
            _ignored.add(configured)
            log.warning("browser setting ignored: %s is not Brave or Chrome", configured)
        configured = ""
    for c in ([configured] if configured else []) + BROWSER_CANDIDATES:
        path = c if os.path.isabs(c) else shutil.which(c)
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise FileNotFoundError("no Brave or Chrome found; set 'browser' in config.json")


def widevine_ready(profile_dir: Path) -> bool:
    """Widevine is there: in the profile (Brave downloads it), or it came with Chrome."""
    return browser.widevine_ready(profile_dir) or any(Path(p).is_dir() for p in (
        "/opt/google/chrome/WidevineCdm", "/opt/google/chrome-beta/WidevineCdm"))


# ---------- processes ----------

def alive(pid: int) -> bool:
    """Runs, and is no zombie."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def command_line(pid: int) -> list:
    try:
        return [x.decode("utf-8", "replace") for x in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if x]
    except OSError:
        return []


def profile_owner_pid(profile_dir: Path) -> int:
    """The browser process running this profile now, or 0. Chromium leaves a
    link "SingletonLock" in the profile that names its computer and process."""
    try:
        pid = int(os.readlink(Path(profile_dir) / "SingletonLock").rsplit("-", 1)[1])
    except (OSError, ValueError, IndexError):
        return 0
    ours = f"--user-data-dir={profile_dir}"
    return pid if alive(pid) and any(ours in part for part in command_line(pid)) else 0


def end(pid: int) -> None:
    """A process and what it started (each of ours leads a group of its own)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            group = os.getpgid(pid)
            if group == os.getpgid(0):
                os.kill(pid, sig)               # never our own group
            else:
                os.killpg(group, sig)
        except (ProcessLookupError, PermissionError):
            return
        until = time.monotonic() + STOP_WAIT
        while time.monotonic() < until:
            if not alive(pid):
                return
            time.sleep(0.05)


# ---------- the screen nobody sees ----------

class Screen:
    """An Xvfb of our own. Only programs with its cookie can reach it: without
    one, every user of this computer could look at the player's window."""

    def __init__(self, folder: Path):
        self.auth = Path(folder) / "xvfb.auth"
        self.proc, self.display = None, None

    def start(self) -> bool:
        exe = shutil.which("Xvfb")
        if exe is None:
            log.warning("Xvfb is not installed: the player's window opens minimized instead of out of sight")
            return False
        name, cookie = b"MIT-MAGIC-COOKIE-1", secrets.token_bytes(16)
        entry = struct.pack(">HHH", 0xFFFF, 0, 0) + struct.pack(">H", len(name)) + name + struct.pack(">H", 16) + cookie
        self.auth.unlink(missing_ok=True)
        with os.fdopen(os.open(self.auth, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(entry)
        said, tell = os.pipe()
        try:
            self.proc = subprocess.Popen([exe, "-displayfd", str(tell), "-screen", "0", "800x700x24", "-nolisten", "tcp",
                                          "-auth", str(self.auth)], pass_fds=(tell,), stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            log.warning("Xvfb did not start: %s", e)
            os.close(said)
            return False
        finally:
            os.close(tell)
        number = b""
        os.set_blocking(said, False)
        until = time.monotonic() + XVFB_WAIT
        while time.monotonic() < until and not number.endswith(b"\n") and self.proc.poll() is None:
            try:
                number += os.read(said, 16)
            except BlockingIOError:
                pass
            time.sleep(0.02)
        os.close(said)
        if not number.strip().isdigit():
            log.warning("Xvfb did not come up")
            self.stop()
            return False
        self.display = f":{number.strip().decode()}"
        return True

    def env(self) -> dict:
        return {"DISPLAY": self.display, "XAUTHORITY": str(self.auth)}

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                end(self.proc.pid)
            self.proc.wait()
        self.proc = self.display = None
        self.auth.unlink(missing_ok=True)


# ---------- the shell ----------

class Shell:
    def __init__(self, url: str, profile_dir: Path, title: str, browser: str = "", hide: bool = True):
        self.url = url
        self.profile_dir = Path(profile_dir)
        self.title = title
        self.browser = browser
        self.hide_wanted = hide
        self.proc = None
        self.screen = Screen(self.profile_dir.parent)
        self.door_file = self.profile_dir.parent / "player-start.html"

    def door(self) -> str:
        """The page the browser is started with: a file only this user can read,
        which leads on to the player page. That page's address holds its key, and
        on Linux every user of the computer can read a program's command line."""
        self.door_file.unlink(missing_ok=True)
        with os.fdopen(os.open(self.door_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            f.write(f"<!doctype html><script>location.replace({json.dumps(self.url)})</script>")
        return self.door_file.as_uri()

    def start(self) -> None:
        exe = find_browser(self.browser)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.stop()                             # one left by a killed daemon would take the page to itself
        prepare_profile(self.profile_dir)
        env = {k: v for k, v in os.environ.items() if k != "NO_COLOR"}
        flags = [*browser.FLAGS, "--password-store=basic"]      # no question from the desktop's keyring: nobody would see it
        if self.hide_wanted and self.screen.start():
            env.pop("WAYLAND_DISPLAY", None)
            env.update(self.screen.env())
            flags += ["--ozone-platform=x11", "--window-position=0,0"]
        else:
            flags += ["--window-position=80,80", *(["--start-minimized"] if self.hide_wanted else [])]
        self.proc = subprocess.Popen([exe, f"--app={self.door()}", f"--user-data-dir={self.profile_dir}", *flags], env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        log.info("shell started: %s (pid %s) on %s", exe, self.proc.pid, self.screen.display or "the desktop")

    # Out of sight from the start, or not at all: nothing to do later.
    def stash(self) -> bool:
        return False

    def show(self) -> bool:
        return False

    def park(self) -> None:
        pass

    def return_focus(self) -> bool:
        return False

    def pid(self) -> int:
        """The browser process playing on the shell profile (the root of the
        tree the visuals listen to), or 0."""
        if self.proc is not None and self.proc.poll() is None:
            return self.proc.pid
        return profile_owner_pid(self.profile_dir)

    def is_alive(self) -> bool:
        return bool(self.pid())

    def stop(self) -> None:
        pids = {p for p in (self.proc.pid if self.proc is not None and self.proc.poll() is None else 0,
                            profile_owner_pid(self.profile_dir)) if p}
        for pid in pids:
            end(pid)
        if self.proc is not None:
            try:
                self.proc.wait(STOP_WAIT)
            except subprocess.TimeoutExpired:
                log.warning("the browser did not end")
        if pids:
            log.info("shell stopped (pids %s)", sorted(pids))
        self.proc = None
        self.door_file.unlink(missing_ok=True)
        self.screen.stop()
