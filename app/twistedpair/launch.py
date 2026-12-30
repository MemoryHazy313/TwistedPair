"""Opening the window, and remembering where the terminal UI's was.

open_ui() brings an open window to the front, or starts the desktop app (or, when
the settings say so, the terminal UI in a new Windows Terminal window at the
position and size it had last time). The tray
icon, the Start menu entry (`twistedpair open`) and the launcher all use it.

The UI calls own_terminal_window() and window_geometry() to record its
window. Measured on Windows Terminal: `--pos x,y` places the visible frame
(DWM extended frame bounds) at x,y, and `--size c,r` gives exactly c x r cells,
so those are what get saved.
"""

import ctypes
import json
import ctypes.wintypes as wt
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .shell import find_windows, process_image, window_pid

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.IsIconic.argtypes = [wt.HWND]
user32.IsZoomed.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
user32.MonitorFromPoint.restype = wt.HANDLE
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
kernel32.GetConsoleWindow.restype = wt.HWND
dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "twistedpair.cmd"
UI_TITLE = "TwistedPair"                  # the UI's terminal window title (ui.main sets it)
TERMINAL_EXES = {"windowsterminal.exe", "openconsole.exe", "conhost.exe"}
WT_WINDOW_CLASS = "CASCADIA_HOSTING_WINDOW_CLASS"
SW_RESTORE = 9
GA_ROOTOWNER = 3
MONITOR_DEFAULTTONULL = 0
DWMWA_EXTENDED_FRAME_BOUNDS = 9
MIN_COLS, MIN_ROWS = 40, 12

_last_launch = 0.0


def child_env(**extra) -> dict:
    """Environment for processes we start (the daemon, UI windows). The daemon
    can be started by anything (a script, a tool, the UI); whatever that had in
    its environment must not decide how the UI looks. NO_COLOR in particular
    turned every window opened from the tray gray."""
    env = {k: v for k, v in os.environ.items() if k != "NO_COLOR"}
    env.update(extra)
    return env


# ---------- opening ----------

PYTHON_EXES = {"python.exe", "pythonw.exe"}


def find_ui_window():
    """The UI's window: the desktop app (a Python process) or the terminal
    UI (a Windows Terminal window), whichever is open."""
    for hwnd in find_windows(UI_TITLE):
        if Path(process_image(window_pid(hwnd))).name.lower() in TERMINAL_EXES | PYTHON_EXES:
            return hwnd
    return None


VIDEO_TITLE = "TwistedPair video"
WM_CLOSE = 0x0010
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]


def find_video_window():
    for hwnd in find_windows(VIDEO_TITLE):
        if Path(process_image(window_pid(hwnd))).name.lower() in PYTHON_EXES:
            return hwnd
    return None


def video_missing() -> list:
    """The video extras that are not installed (app/requirements-video.lock)."""
    import importlib.util
    return [name for name, mod in (("numpy", "numpy"), ("PyAudioWPatch", "pyaudiowpatch"), ("yt-dlp", "yt_dlp"),
                                   ("PySide6-Addons", "PySide6.QtMultimedia"))
            if importlib.util.find_spec(mod) is None]


def open_video() -> str:
    """Focus the video panel, or start it (`pythonw -m twistedpair video`)."""
    hwnd = find_video_window()
    if hwnd:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return "focused"
    missing = video_missing()
    if missing:
        return "missing: " + ", ".join(missing)
    cmd = desktop_app_command()
    cmd[-1] = "video"
    subprocess.Popen(cmd, cwd=str(ROOT / "app"), env=child_env(), creationflags=subprocess.CREATE_NO_WINDOW)
    log.info("opened the video panel")
    return "opened"


def close_video() -> bool:
    """Ask the video panel's window to close (it saves its settings). True if it was open."""
    hwnd = find_video_window()
    if not hwnd:
        return False
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return True


def desktop_app_command() -> list:
    """`pythonw -m twistedpair gui` with the project's own interpreter."""
    py = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not py.exists():
        py = Path(sys.executable)
    return [str(py), "-m", "twistedpair", "gui"]


def geometry_args(cfg: dict) -> list:
    """Windows Terminal options that restore the saved window, skipping a
    position that is no longer on any monitor."""
    w = cfg.get("window") or {}
    args = []
    x, y = w.get("x"), w.get("y")
    if isinstance(x, int) and isinstance(y, int) and \
            user32.MonitorFromPoint(wt.POINT(x + 40, y + 10), MONITOR_DEFAULTTONULL):
        args += ["--pos", f"{x},{y}"]
    cols, rows = w.get("cols"), w.get("rows")
    if isinstance(cols, int) and isinstance(rows, int) and cols >= MIN_COLS and rows >= MIN_ROWS:
        args += ["--size", f"{cols},{rows}"]
    if w.get("maximized"):
        args.append("--maximized")
    return args


FRAGMENT_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows Terminal" / "Fragments" / "TwistedPair"
PROFILE_NAME = "TwistedPair"
PADDING_PX = 8                  # the profile's padding around the cells (the terminal's default, pinned)
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]


def measure_cell_px(hwnd, cols: int, rows: int):
    """The real size of a cell in pixels, from the window's client area minus
    the profile's padding: (width, height) as floats, or None. Windows
    Terminal answers no cell-size query, so textual-image falls back to a
    guessed 10 x 20 and draws every cover from the guess (too wide, and a
    spill past the rows at the bottom edge scrolled the window)."""
    r = wt.RECT()
    if not hwnd or cols <= 0 or rows <= 0 or not user32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    w, h = r.right - r.left - 2 * PADDING_PX, r.bottom - r.top - 2 * PADDING_PX
    if w <= 0 or h <= 0:
        return None
    cw, ch = w / cols, h / rows
    return (cw, ch) if 4 <= cw <= 40 and 6 <= ch <= 80 else None


def ensure_terminal_profile() -> bool:
    """A Windows Terminal profile of our own, through the terminal's fragment
    extensions (a JSON file it picks up; the user's settings stay untouched):
    no scrollbar (the terminal's scrollbar setting is per profile, and the UI
    never scrolls), our icon, the launcher as its command so the entry in the
    terminal's own menu opens the app too. True when the file is in place."""
    icon = str(ICON_FILE).replace("\\", "/")
    fragment = {"profiles": [{"name": PROFILE_NAME, "commandline": f'"{LAUNCHER}" ui', "startingDirectory": str(ROOT),
                              "icon": icon, "scrollbarState": "hidden", "padding": str(PADDING_PX), "tabTitle": UI_TITLE,
                              "suppressApplicationTitle": True}]}       # the tab is always "TwistedPair"
    text = json.dumps(fragment, indent=2)
    path = FRAGMENT_DIR / "profile.json"
    try:
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return True
        FRAGMENT_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        log.info("wrote the terminal profile %s", path)
        # a running terminal reads fragments only when it reloads its settings:
        # touching the settings file (same content) makes it do that
        settings = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.WindowsTerminal_8wekyb3d8bbwe"             / "LocalState" / "settings.json"
        if settings.exists():
            os.utime(settings, None)
        return True
    except OSError as e:
        log.warning("could not write the terminal profile: %s", e)
        return False


def open_ui() -> str:
    """Focus the open UI window, or open the UI. Returns what it did."""
    global _last_launch
    hwnd = find_ui_window()
    if hwnd:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return "focused"
    if time.time() - _last_launch < 5:          # a double click must not open two windows
        return "already opening"
    _last_launch = time.time()
    cfg = config.load()
    if cfg.get("ui") != "terminal":
        subprocess.Popen(desktop_app_command(), cwd=str(ROOT / "app"), env=child_env(),
                         creationflags=subprocess.CREATE_NO_WINDOW)
        log.info("opened the desktop app")
        return "opened"
    wt_exe = shutil.which("wt.exe")
    if wt_exe:
        # its own window (-w new: never a tab in one of the user's terminals) in
        # focus mode: no tab row and no title bar, the UI draws its own title row
        # window options (-w, --focus, --pos, --size) first; -p, -d and the
        # command belong to the tab and must come after them
        profile = ["-p", PROFILE_NAME] if ensure_terminal_profile() else []
        subprocess.Popen([wt_exe, "-w", "new", "--focus", *geometry_args(cfg), *profile, "-d", str(ROOT),
                          "cmd", "/c", str(LAUNCHER), "ui", "--framed"], env=child_env())
    else:
        subprocess.Popen(["cmd", "/c", "start", "", str(LAUNCHER)], creationflags=subprocess.CREATE_NO_WINDOW,
                         env=child_env())
    log.info("opened the UI")
    return "opened"


# ---------- remembering (called from inside the UI) ----------

def own_terminal_window():
    """The Windows Terminal window hosting this process, or None."""
    con = kernel32.GetConsoleWindow()
    if not con:
        return None
    owner = user32.GetAncestor(con, GA_ROOTOWNER)
    if not owner:
        return None
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(owner, cls, 64)
    return owner if cls.value == WT_WINDOW_CLASS else None


user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010


def move_frame_to(hwnd, x: int, y: int) -> None:
    """Put the window's visible frame exactly at x, y. Windows Terminal's
    --pos lands a pixel off; without this the window would creep a pixel per
    reopen."""
    g = window_geometry(hwnd)
    if not g or g["maximized"] or (g["x"], g["y"]) == (x, y):
        return
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    dx, dy = g["x"] - r.left, g["y"] - r.top            # invisible resize border
    user32.SetWindowPos(hwnd, None, x - dx, y - dy, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)


def window_geometry(hwnd):
    """{"maximized": True}, {"x", "y", "maximized": False}, or None when the
    window is minimized or cannot be read."""
    if user32.IsIconic(hwnd):
        return None
    if user32.IsZoomed(hwnd):
        return {"maximized": True}
    r = wt.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        return None
    return {"x": r.left, "y": r.top, "maximized": False}


# ---------- our own title row (the window opens in focus mode: no tabs, no title bar) ----------

user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
SW_MAXIMIZE, SW_MINIMIZE = 3, 6
SWP_NOMOVE = 0x0002
SWP_ASYNCWINDOWPOS = 0x4000         # queue the move for the window's own thread; never wait on it
WM_CLOSE = 0x0010
VK_LBUTTON = 0x01
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
DRAG_STEP = 0.004                   # seconds between cursor reads while dragging (about 250 a second)


def drag_window(hwnd, step: float = DRAG_STEP) -> None:
    """Move the window with the mouse, from a thread of its own: call on a
    press in the title row. The window follows the cursor, keeping the offset
    it had at the press, until the button is let go. Asking Windows for its
    own move (WM_SYSCOMMAND SC_MOVE | HTCAPTION) never took on the Windows
    Terminal window, and joining its input state first only slowed things
    down, so this loop is the one mover: every move is queued for the
    terminal's thread (SWP_ASYNCWINDOWPOS) so a busy redraw never stalls it,
    and the thread reads physical pixels so a scaled display does not make
    the window creep."""
    if not hwnd or user32.IsZoomed(hwnd):
        return
    try:
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
    except AttributeError:
        pass                        # older Windows: the virtualized coordinates still match each other
    pt, r = wt.POINT(), wt.RECT()
    if not user32.GetCursorPos(ctypes.byref(pt)) or not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return
    dx, dy = pt.x - r.left, pt.y - r.top
    last = (r.left, r.top)
    flags = SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
    while user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000:
        user32.GetCursorPos(ctypes.byref(pt))
        target = (pt.x - dx, pt.y - dy)
        if target != last:
            user32.SetWindowPos(hwnd, None, target[0], target[1], 0, 0, flags)
            last = target
        time.sleep(step)


ICON_FILE = Path(__file__).parent / "assets" / "icon.ico"
WM_SETICON = 0x0080
ICON_SMALL, ICON_BIG = 0, 1
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x0010
SMTO_ABORTIFHUNG = 0x0002
SM_CXICON, SM_CXSMICON = 11, 49
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.c_void_p]
_icons = []                         # loaded icons stay alive while the window shows them


def set_window_icon(hwnd) -> None:
    """Give the terminal window the app's icon (taskbar and Alt-Tab): the
    window is Windows Terminal's, which shows the shell's icon otherwise."""
    if not hwnd or not ICON_FILE.exists():
        return
    for which, size in ((ICON_BIG, user32.GetSystemMetrics(SM_CXICON)), (ICON_SMALL, user32.GetSystemMetrics(SM_CXSMICON))):
        icon = user32.LoadImageW(None, str(ICON_FILE), IMAGE_ICON, size, size, LR_LOADFROMFILE)
        if icon:
            _icons.append(icon)
            user32.SendMessageTimeoutW(hwnd, WM_SETICON, which, icon, SMTO_ABORTIFHUNG, 1000, None)


# The taskbar button's icon and name come from the window's app identity
# (AppUserModelID), which is Windows Terminal's: the window grouped under the
# Terminal and wore its icon. Giving the window its own identity, with the
# relaunch command and icon spelled out, makes the button TwistedPair's.
ole32 = ctypes.WinDLL("ole32")
shell32 = ctypes.WinDLL("shell32")
APP_ID = "TwistedPair.App"


class GUID(ctypes.Structure):
    _fields_ = [("d1", wt.DWORD), ("d2", wt.WORD), ("d3", wt.WORD), ("d4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s: str):
        import uuid
        u = uuid.UUID(s).bytes_le
        g = cls()
        ctypes.memmove(ctypes.byref(g), u, 16)
        return g


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", wt.USHORT), ("r1", wt.WORD), ("r2", wt.WORD), ("r3", wt.WORD), ("pwszVal", wt.LPWSTR),
                ("pad", ctypes.c_byte * 8)]


IID_IPropertyStore = GUID.parse("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")
PKEY_APPUSERMODEL = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"
VT_LPWSTR = 31
IPropertyStore_SetValue = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY),
                                             ctypes.POINTER(PROPVARIANT))
IPropertyStore_Commit = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)
IUnknown_Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
shell32.SHGetPropertyStoreForWindow.argtypes = [wt.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
shell32.SHGetPropertyStoreForWindow.restype = ctypes.HRESULT


def relaunch_command() -> str:
    """What the taskbar runs for "open" on the button or a pinned TwistedPair:
    the same as the Start menu entry, with the package found by path."""
    py = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    code = (f"import runpy, sys; sys.path.insert(0, r'{ROOT / 'app'}'); sys.argv[1:] = ['open']; "
            "runpy.run_module('twistedpair', run_name='__main__')")
    return f'"{py}" -c "{code}"'


def set_taskbar_identity(hwnd, app_id: str = APP_ID, name: str = UI_TITLE) -> bool:
    """Make the window its own taskbar app: TwistedPair's name, icon and
    relaunch command instead of Windows Terminal's. True when it took."""
    if not hwnd:
        return False
    ole32.CoInitialize(None)
    store = ctypes.c_void_p()
    try:
        shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(IID_IPropertyStore), ctypes.byref(store))
    except OSError:
        return False
    if not store:
        return False
    vtable = ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p)).contents
    table = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p * 8)).contents
    set_value, commit, release = IPropertyStore_SetValue(table[6]), IPropertyStore_Commit(table[7]), IUnknown_Release(table[2])
    keep = []                                   # the strings must outlive the calls
    ok = True
    try:
        for pid, value in ((5, app_id), (2, relaunch_command()), (4, name), (3, f"{ICON_FILE},0")):
            key = PROPERTYKEY(GUID.parse(PKEY_APPUSERMODEL), pid)
            buf = ctypes.create_unicode_buffer(value)
            keep.append(buf)
            var = PROPVARIANT(vt=VT_LPWSTR, pwszVal=ctypes.cast(buf, wt.LPWSTR))
            if set_value(store, ctypes.byref(key), ctypes.byref(var)) != 0:
                ok = False
        if commit(store) != 0:
            ok = False
    except OSError:
        ok = False
    finally:
        release(store)
    return ok


def minimize(hwnd) -> None:
    if hwnd:
        user32.ShowWindow(hwnd, SW_MINIMIZE)


def toggle_maximize(hwnd) -> None:
    if hwnd:
        user32.ShowWindow(hwnd, SW_RESTORE if user32.IsZoomed(hwnd) else SW_MAXIMIZE)


def is_maximized(hwnd) -> bool:
    return bool(hwnd and user32.IsZoomed(hwnd))


def window_size_px(hwnd) -> tuple:
    """(width, height) of the window in pixels, or (0, 0)."""
    r = wt.RECT()
    if not hwnd or not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return (0, 0)
    return (r.right - r.left, r.bottom - r.top)


def resize_px(hwnd, width: int, height: int) -> None:
    if hwnd and not user32.IsZoomed(hwnd):
        user32.SetWindowPos(hwnd, None, 0, 0, max(100, width), max(50, height), SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)


def resize_cells(hwnd, cols: int, rows: int, now_cols: int, now_rows: int, cell: tuple) -> None:
    """Make the window cols x rows cells. The frame around the cells (borders,
    padding, scrollbar) is what the window has now beyond now_cols x now_rows
    cells of cell = (width, height) pixels."""
    if not hwnd or user32.IsZoomed(hwnd) or not cell or not cell[0] or not cell[1]:
        return
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    extra_w = (r.right - r.left) - now_cols * cell[0]
    extra_h = (r.bottom - r.top) - now_rows * cell[1]
    # half a cell of slack on each side: the terminal keeps whole cells only, and a
    # measured cell a hair too small left the window a row (or a column) short
    user32.SetWindowPos(hwnd, None, 0, 0, round(extra_w + (cols + 0.5) * cell[0]), round(extra_h + (rows + 0.5) * cell[1]),
                        SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)


HWND_TOPMOST, HWND_NOTOPMOST = -1, -2


def set_topmost(hwnd, on: bool) -> None:
    """Keep the window above other windows (or stop)."""
    if hwnd:
        user32.SetWindowPos(hwnd, wt.HWND(HWND_TOPMOST if on else HWND_NOTOPMOST), 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
