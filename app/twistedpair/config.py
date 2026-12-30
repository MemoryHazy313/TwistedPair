"""Paths and settings. Everything the app owns lives under %APPDATA%\\TwistedPair, on
Linux ~/.local/share/twistedpair (TWISTEDPAIR_HOME overrides it: tests keep their files apart)."""

import contextlib
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

if sys.platform == "win32":
    _home = Path(os.environ.get("APPDATA", str(Path.home()))) / "TwistedPair"
else:
    _home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "twistedpair"
APP_DIR = Path(os.environ.get("TWISTEDPAIR_HOME") or _home)
CONFIG_FILE = APP_DIR / "config.json"
CONFIG_BACKUP = APP_DIR / "config.json.bak"   # the last good file: read when config.json is missing or broken
CONFIG_LOCK = APP_DIR / "config.lock"         # held while the file is read, changed and written
TOKEN_FILE = APP_DIR / "tokens.bin"           # Spotify tokens, DPAPI-encrypted (see secretstore.py)
API_KEY_FILE = APP_DIR / "api.key"            # per-session daemon API key, DPAPI-encrypted (see client.py)
LIBRARY_CACHE = APP_DIR / "cache" / "library.json"   # liked songs, playlists, albums, artists (see library.py)
RELEASES_CACHE = APP_DIR / "cache" / "releases.json"  # new releases of followed artists (see library.py)
PLAYLISTS_CACHE = APP_DIR / "cache" / "playlists.json"  # the songs of each playlist opened, by snapshot (see library.py)
PLAYS_DB = APP_DIR / "plays.sqlite"           # every song played, any device, kept forever (see playlog.py)
COVERS_DIR = APP_DIR / "cache" / "covers"     # album covers from i.scdn.co, one JPEG per image id (see daemon.py)
LYRICS_DIR = APP_DIR / "cache" / "lyrics"     # one file per track id: lyrics and the timing nudge (see lyrics.py)
QUEUE_FILE = APP_DIR / "queue.json"           # the app-managed queue (see playqueue.py)
RECENT_FILE = APP_DIR / "recent.json"         # songs p goes back through, kept across restarts (see daemon.py)
LAST_SONG_FILE = APP_DIR / "last-song.json"   # where the music stopped: play goes on from there (see lastsong.py)
LOG_FILE = APP_DIR / "daemon.log"
LOG_MAX = 5_000_000                            # bytes a log may have when it is opened
KEYMAP_FILE = APP_DIR / "keymap.toml"          # optional overrides of the default keys (see ui.py)
THEME_FILE = APP_DIR / "theme.toml"            # optional custom colour theme (see themes.py)
SHELL_PROFILE_DIR = APP_DIR / "shell-profile"  # the audio shell's isolated browser profile
SHELL_TITLE = "TwistedPair audio shell"        # window title of the audio shell (page <title>); must differ from the UI's

DEFAULTS = {
    "client_id": "",              # Spotify developer app client id (not a secret)
    "port": 5173,                 # daemon port; the redirect URI registered on the app uses it
    "browser": "",                # path to brave.exe or chrome.exe; empty means auto-detect
    "device_name": "TwistedPair",     # how the player is named in Spotify's device list
    "volume": 70,
    "hide_shell": True,
    "theme": "twistedpair",       # ours (twistedpair, midnight), MonkeyType's (mt-...), custom, or a Textual one
    "volume_step": 5,             # percent per press of the volume keys
    "volume_fine_step": 1,        # percent per press of the fine volume keys
    "tray": True,                 # tray icon while the daemon runs
    "media_keys": True,           # the media keys work this app only (see mediakeys.py); tray menu toggles
    "notify_song_change": False,  # a Windows notification when a new song starts; tray menu toggles
    "start_with_windows": False,  # the daemon starts at login (see autostart.py): asked, never assumed; tray toggles
    "show_lyrics": True,          # UI layout, remembered between runs
    "show_sidebar": True,
    "show_hints": True,
    "folders": {},                # local playlist folders: {folder name: [playlist ids]}
    "favourite_themes": [],       # starred in the theme picker (see themes.py)
    "layout": "desktop",          # where the player, lists and lyrics go (ui.LAYOUTS; the desktop app's main one)
    "picture_size": "medium",     # the covers in the lists: "small" (one row of text), "medium", "large"
    "text_size": None,            # the desktop app's text in points (9 to 18); None: as Windows' accessibility setting says
    "motion": "windows",          # gliding and sliding: as Windows' animation setting says, or "full" / "less"
    "side_playlists": True,       # the playlists under the sidebar's pages
    "side_shows": "lyrics",       # the panel beside the list: "lyrics" or "queue"
    "pinned": [],                 # playlist ids that stand first in the sidebar
    "sorts": {},                  # how each list was sorted last: {its uri or route: [column, reversed]}
    "recent_searches": [],        # searches that led somewhere, the latest first (Search has "forget these")
    "on_top": False,              # the UI window stays above other windows (app menu, Window)
    "with_podcasts": True,        # what the app has beside music, each with a switch in Settings (gui/window.py EXTRAS)
    "with_audiobooks": True,
    "with_credits": True,
    "with_mixes": True,
    "ui": "desktop",              # what `open` and the tray start: the desktop app, or "terminal" (the old UI)
}

def read_json(path: Path):
    """The file's JSON, retried while another process has it open for a
    moment (Windows); None when it is missing or not JSON."""
    for attempt in range(25):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None
        except PermissionError:
            time.sleep(0.02 * (attempt + 1))
        except (OSError, ValueError) as e:
            log.warning("%s unreadable: %s", path.name, e)
            return None
    return None


def stored() -> dict:
    """What is on disk: config.json, or its backup when that is missing or
    broken (a crash between the two renames, or a cut-off write)."""
    data = read_json(CONFIG_FILE)
    if not isinstance(data, dict):
        data = read_json(CONFIG_BACKUP)
        if isinstance(data, dict):
            log.warning("settings read from the backup copy")
    return data if isinstance(data, dict) else {}


def load() -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(stored())
    return cfg


class Locked(OSError):
    """Another process holds the settings, and this one may not wait for them (MUST_LOCK)."""


MUST_LOCK = False       # True in the window: it does not stand still for a lock, it saves a moment later
LOCK_WAIT = 12.0        # seconds; then written all the same


def _hold(wait: float):
    """The settings' lock, within `wait` seconds: a function that lets go of
    it, or None. On Windows a named mutex: those who wait get it one after the
    other, and it is free again when a process dies with it. (A locked file
    was tried every 20 ms before: a process that saved again and again always
    came first, the others gave up and wrote over its changes.)"""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = wintypes.HANDLE
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.ReleaseMutex.argtypes = k.CloseHandle.argtypes = [wintypes.HANDLE]
        folder = hashlib.sha256(str(APP_DIR.resolve()).lower().encode()).hexdigest()[:16]     # one for each data folder
        mutex = k.CreateMutexW(None, False, f"Local\\TwistedPair.settings.{folder}")
        if not mutex:
            return None
        if k.WaitForSingleObject(mutex, round(wait * 1000)) not in (0, 0x80):       # got it, or its owner died
            k.CloseHandle(mutex)
            return None

        def release() -> None:
            k.ReleaseMutex(mutex)
            k.CloseHandle(mutex)
        return release
    import fcntl
    f, end = open(CONFIG_LOCK, "a+b"), time.monotonic() + wait
    while True:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f.close
        except OSError:
            if time.monotonic() > end:
                f.close()
                return None
            time.sleep(0.01)


@contextlib.contextmanager
def locked():
    """One process at a time inside: the daemon and the UI both read, change
    and write the settings, so without this one side lost the other's change."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    release = _hold(LOCK_WAIT)
    if release is None:
        if MUST_LOCK:
            raise Locked("the settings are locked")
        log.warning("the settings stayed locked for %.0f s; written without the lock", LOCK_WAIT)
    try:
        yield
    finally:
        if release is not None:
            release()


def _write(data: dict) -> None:
    """Whole file at once: written to a temp name of this process's own,
    then renamed over the last one (kept as the backup). Each rename is
    retried while the other process has the file open."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_name(f"config.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    if CONFIG_FILE.exists():
        _replace(CONFIG_FILE, CONFIG_BACKUP)
    _replace(tmp, CONFIG_FILE)


def _replace(src: Path, dst: Path) -> None:
    for attempt in range(50):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(0.02 * (attempt + 1))
    os.replace(src, dst)


def save(cfg: dict) -> None:
    with locked():
        _write(cfg)


def update(**changes) -> None:
    """Change only the given keys in the file. The daemon and the UI both write
    settings; re-reading first under the lock means neither overwrites the
    other's."""
    with locked():
        current = stored()
        current.update(changes)
        _write(current)


def keep_private() -> None:
    """Linux: whatever this process writes is for this user alone (the plays, the
    logs, the library). On Windows the user's folder is that already."""
    if sys.platform == "win32":
        return
    os.umask(0o077)
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        APP_DIR.chmod(0o700)
    except OSError as e:
        log.warning("the data folder could not be made private: %s", e)


def log_file(path: Path) -> logging.Handler:
    """The log, begun anew when it has grown large (the last one is kept as .old)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size > LOG_MAX:
            os.replace(path, path.with_name(path.name + ".old"))
    except OSError:                 # not there yet, or open in another program: it goes on
        pass
    return logging.FileHandler(path, encoding="utf-8")
