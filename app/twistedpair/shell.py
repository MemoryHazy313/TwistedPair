"""The audio shell: a Chromium browser in app mode running the player page.

Spotify's Web Playback SDK needs a browser engine with Widevine, so the shell
is Brave (or Chrome) with an isolated profile and a flag set found
by measuring. The window is never hidden: Chromium defers media in a page that
is not shown, and the audio service then never starts (no sound while the
player reports playing). Instead it opens off-screen at an ordinary position
and is stashed: marked as a tool window so it has no taskbar button and no
Alt-Tab entry. The anti-throttling flags keep the off-screen page running.

Never add --disable-component-update (breaks Widevine) or
--disable-site-isolation-trials (shows a security warning banner).

Privacy (checked 2026-11-11): the shell listens on no port; it sends nothing
to Brave (usage ping and product analytics are switched off in its profile
before every start, see quiet_profile), uses no QUIC (no UDP socket), does no
Cast / local device discovery and no Chromium network-error reports.
"""

import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import subprocess
import time
from pathlib import Path

log = logging.getLogger(__name__)

user32 = ctypes.windll.user32
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
user32.GetForegroundWindow.restype = wt.HWND
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindowVisible.argtypes = [wt.HWND]
kernel32 = ctypes.windll.kernel32
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
BROWSER_EXES = {"brave.exe", "chrome.exe"}
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
OFFSCREEN = (-4000, -4000)    # not -32000: that is where minimized windows sit, and counts as hidden
ONSCREEN = (80, 80)           # where "Show player window" (tray) puts it, on the primary screen
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x4, 0x10
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

BROWSER_CANDIDATES = [
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    *(path for channel in ("Beta", "Nightly") for path in (
        rf"C:\Program Files\BraveSoftware\Brave-Browser-{channel}\Application\brave.exe",
        os.path.expandvars(rf"%LOCALAPPDATA%\BraveSoftware\Brave-Browser-{channel}\Application\brave.exe"))),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

DISABLED_FEATURES = ",".join([
    "BraveRewards", "BraveAds", "BraveSync", "BraveNews", "BraveWallet", "BraveVPN",
    "BraveTalk", "BraveAIChat", "SpeedReader",
    "MediaRouter",                # no Cast: no local device discovery (mDNS) from the shell
    # HardwareMediaKeyHandling stays on: it is also what shows the player in
    # Windows' media overlay (player.html sets the song through the Media
    # Session API). The keys themselves never reach the shell while the
    # daemon holds them as hot keys (mediakeys.py); handed back, they come here
    # and go through the daemon all the same.
])

# Settings written into the profile's Local State before each start (the
# browser is not running then, so they are read, not overwritten): Brave's
# daily usage ping, its product analytics (P3A) and Chromium's usage metrics.
PROFILE_PREFS = {("brave", "widevine_opted_in"): True,     # Widevine without asking (a fresh profile asked)
                 ("brave", "stats", "reporting_enabled"): False,
               ("brave", "p3a", "enabled"): False,
               ("user_experience_metrics", "reporting_enabled"): False}


def widevine_ready(profile_dir: Path) -> bool:
    """Widevine has been downloaded into the profile (WidevineCdm/<version>/)."""
    folder = profile_dir / "WidevineCdm"
    return folder.is_dir() and any(p.is_dir() and p.name[:1].isdigit() for p in folder.iterdir())


def prepare_profile(profile_dir: Path) -> None:
    path = profile_dir / "Local State"
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        log.warning("shell profile: Local State unreadable; telemetry settings not written")
        return
    changed = False
    for keys, value in PROFILE_PREFS.items():
        node = state
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        if node.get(keys[-1]) != value:
            node[keys[-1]] = value
            changed = True
    if changed:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
        log.info("shell profile: Widevine allowed; Brave usage ping and analytics switched off")


FLAGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-brave-extension",
    "--disable-brave-rewards-extension",
    # not --disable-brave-update: it switches off Brave's macOS updater (Sparkle) and does
    # nothing on Windows; the browser keeps updating through Brave's own updater either way
    # not --disable-background-networking: it blocks the Widevine component
    # download on a fresh profile, and the player never initializes
    "--disable-sync",
    "--disable-breakpad",
    "--disable-quic",                   # plain HTTPS over TCP: no UDP socket open
    "--disable-domain-reliability",     # no network-error reports to Google
    "--disable-gpu",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--window-size=760,640",
    # Opened off-screen (see OFFSCREEN); the daemon then stashes it off the taskbar.
    f"--window-position={OFFSCREEN[0]},{OFFSCREEN[1]}",
    f"--disable-features={DISABLED_FEATURES}",
    # Tried for memory (2026-11-12) and dropped: --renderer-process-limit=1
    # with --disable-site-isolation-trials (one renderer instead of three,
    # Widevine still fine, but the main process grew by as much and site
    # isolation is worth keeping), --in-process-gpu and an in-process
    # network service (no saving at all). The shell's ~530 MB is Brave's own
    # floor; closing the app window is the real lever.
]


_ignored = set()        # browser settings already warned about (the daemon looks again every few seconds)


def find_browser(configured: str = "") -> str:
    """The browser for the shell: the configured one, else the first installed
    candidate. Only ever brave.exe or chrome.exe: the setting cannot make the
    daemon start some other program at every login."""
    if configured and Path(configured).name.lower() not in BROWSER_EXES:
        if configured not in _ignored:
            _ignored.add(configured)
            log.warning("browser setting ignored: %s is not brave.exe or chrome.exe", configured)
        configured = ""
    candidates = ([configured] if configured else []) + BROWSER_CANDIDATES
    for c in candidates:
        if c and Path(c).is_file():
            return c
    raise FileNotFoundError("no Brave or Chrome found; set 'browser' in config.json")


def find_windows(title: str) -> list:
    """Top-level windows (visible or hidden) with exactly this title."""
    found = []

    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == title:
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def window_pid(hwnd) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def profile_owner_pid(profile_dir: Path) -> int:
    """PID of the browser process currently running this profile, or 0.

    Chromium browsers keep a hidden "Chrome_MessageWindow" titled with the
    profile path; a second launch on the same profile hands its window over to
    that process instead of starting its own.
    """
    h = user32.FindWindowW("Chrome_MessageWindow", str(profile_dir))
    return window_pid(h) if h else 0


def process_image(pid: int) -> str:
    """Full path of a process's executable, or "" if it cannot be read."""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(len(buf))
        return buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        kernel32.CloseHandle(h)


class Shell:
    def __init__(self, url: str, profile_dir: Path, title: str, browser: str = "", hide: bool = True):
        self.url = url
        self.profile_dir = Path(profile_dir)
        self.title = title
        self.browser = browser
        self.hide_wanted = hide
        self.proc = None
        self.prev_foreground = None     # who had keyboard focus when the shell was launched

    def start(self) -> None:
        exe = find_browser(self.browser)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        # A browser still running on our profile (left by a killed daemon) would
        # receive the new window instead: two players, and a window opened that
        # way gets activated and steals keyboard focus. Close it first.
        stale = profile_owner_pid(self.profile_dir)
        if stale:
            log.warning("closing a leftover browser on the shell profile (pid %s)", stale)
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(stale)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(30):
                if not profile_owner_pid(self.profile_dir):
                    break
                time.sleep(0.1)
        prepare_profile(self.profile_dir)
        self.prev_foreground = user32.GetForegroundWindow()
        args = [exe, f"--app={self.url}", f"--user-data-dir={self.profile_dir}", *FLAGS]
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = SW_SHOWNOACTIVATE          # never take keyboard focus
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=si)
        log.info("shell started: %s (pid %s)", exe, self.proc.pid)

    def windows(self) -> list:
        # Title alone is not proof: stash() and stop() act on these windows, so
        # only ever touch ones that belong to a browser process.
        return [h for h in find_windows(self.title)
                if Path(process_image(window_pid(h))).name.lower() in BROWSER_EXES]

    def stash(self) -> bool:
        """Take shell windows off the taskbar and Alt-Tab while keeping them shown
        (off-screen). Returns True if a window was changed."""
        changed = False
        for hwnd in self.windows():
            ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            if ex & WS_EX_TOOLWINDOW:
                continue
            # The taskbar only re-reads the style when the window is re-shown.
            user32.ShowWindow(hwnd, SW_HIDE)
            user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
            user32.SetWindowPos(hwnd, None, *OFFSCREEN, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            changed = True
        return changed

    def show(self) -> bool:
        """The opposite of stash, for anyone who wants to see what the shell is
        doing (tray menu, "Show player window"): on the primary screen, with a
        taskbar button. Returns True if a window was shown."""
        shown = False
        for hwnd in self.windows():
            ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            user32.ShowWindow(hwnd, SW_HIDE)
            user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, (ex | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW)
            user32.SetWindowPos(hwnd, None, *ONSCREEN, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            shown = True
        return shown

    def park(self) -> None:
        """Back off-screen where the shell starts, as it is (with hide_shell
        off it keeps its taskbar button there)."""
        for hwnd in self.windows():
            user32.SetWindowPos(hwnd, None, *OFFSCREEN, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def return_focus(self) -> bool:
        """If the off-screen shell holds keyboard focus, give it back to the
        window that had it before launch. Brave ignores the no-activate hint,
        and Windows lets it take focus when it descends from the focused
        program (as it does when the UI starts the daemon). Returns True if
        focus was handed back."""
        fg = user32.GetForegroundWindow()
        ours = self.windows()
        if not fg or fg not in ours:
            return False
        prev = self.prev_foreground
        if prev and prev not in ours and user32.IsWindow(prev) and user32.IsWindowVisible(prev):
            return bool(user32.SetForegroundWindow(prev))
        return False

    def pid(self) -> int:
        """The browser process playing on the shell profile (the root of the
        tree the video panel captures), or 0."""
        if self.proc is not None and self.proc.poll() is None:
            return self.proc.pid
        return profile_owner_pid(self.profile_dir) or 0

    def is_alive(self) -> bool:
        # The launched process may hand off to an existing browser process and
        # exit, so the window is the reliable sign of life.
        if self.proc is not None and self.proc.poll() is None:
            return True
        return bool(self.windows())

    def stop(self) -> None:
        pids = {window_pid(h) for h in self.windows()}
        owner = profile_owner_pid(self.profile_dir)
        if owner:
            pids.add(owner)
        if self.proc is not None and self.proc.poll() is None:
            pids.add(self.proc.pid)
        for pid in pids:
            # CREATE_NO_WINDOW: the daemon has no console, so without it every
            # taskkill got a fresh console window that flashed on screen.
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if pids:
            log.info("shell stopped (pids %s)", sorted(pids))
        self.proc = None
