"""The window frame in the theme's colours. Windows 11 lets an app colour
its own title bar, title text and border (DwmSetWindowAttribute); without
that every theme sat under the same grey bar. Older Windows ignores the
call and keeps its own frame.
"""

import ctypes
import logging
import os
import sys
from ctypes import wintypes as wt

from PySide6.QtGui import QColor

log = logging.getLogger(__name__)
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36


def colorref(colour: str) -> int:
    c = QColor(colour)
    return c.red() | (c.green() << 8) | (c.blue() << 16)       # COLORREF is 0x00BBGGRR


_dwm = None


def dwmapi():
    global _dwm
    if _dwm is None:
        _dwm = ctypes.WinDLL("dwmapi")
    return _dwm


DWMWA_CLOAK = 13


def cloak(widget, on: bool) -> bool:
    """Hide the window from the screen while it stays shown for Windows and
    Qt (DWM cloaking): its first frame can be drawn before anyone sees it,
    and it can vanish at once. True when Windows took it."""
    if sys.platform != "win32":
        return False
    try:
        from PySide6.QtGui import QGuiApplication
        if QGuiApplication.platformName() != "windows":
            return False                # off screen (tests): no real window to cloak
        v = ctypes.c_int(1 if on else 0)
        hr = dwmapi().DwmSetWindowAttribute(ctypes.c_void_p(int(widget.window().winId())), DWMWA_CLOAK,
                                            ctypes.byref(v), 4)
        return hr == 0
    except (OSError, AttributeError) as e:
        log.debug("cloak: %s", e)
        return False


def fills_screen(widget, on: bool) -> bool:
    """Tell Windows' taskbar that this window fills the screen, or no longer
    does (ITaskbarList2.MarkFullscreenWindow). It finds that out by itself
    only from a window it can see changing its size, and this one is cloaked
    while it does: the taskbar stayed in front of it."""
    if sys.platform != "win32":
        return False
    try:
        from PySide6.QtGui import QGuiApplication
        if QGuiApplication.platformName() != "windows":
            return False
        ole = ctypes.WinDLL("ole32")
        ole.CoInitialize(None)                          # (Qt has done it: then this changes nothing)
        guid = ctypes.c_byte * 16
        cls, iid = guid(), guid()
        ole.CLSIDFromString("{56FDF344-FD6D-11D0-958A-006097C9A090}", ctypes.byref(cls))
        ole.CLSIDFromString("{602D4995-B13A-429B-A66E-1935E44F4317}", ctypes.byref(iid))
        bar = ctypes.c_void_p()
        if ole.CoCreateInstance(ctypes.byref(cls), None, 1, ctypes.byref(iid), ctypes.byref(bar)) != 0 or not bar:
            return False
        calls = ctypes.cast(ctypes.cast(bar, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        try:
            ready = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(calls[3])
            mark = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)(calls[8])
            return ready(bar) == 0 and mark(bar, int(widget.window().winId()), int(on)) == 0
        finally:
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(calls[2])(bar)      # Release
    except (OSError, AttributeError) as e:
        log.debug("full screen mark: %s", e)
        return False


GWL_EXSTYLE, WS_EX_TOPMOST = -20, 0x8
GW_HWNDPREV, MONITOR_NEAREST = 3, 2


def _user32():
    """user32 with its types: a handle has 64 bits."""
    u, h = ctypes.WinDLL("user32"), ctypes.c_void_p
    for name, result, args in (("GetForegroundWindow", h, ()), ("GetWindowLongPtrW", ctypes.c_ssize_t, (h, ctypes.c_int)),
                               ("GetWindow", h, (h, ctypes.c_uint)), ("IsWindowVisible", ctypes.c_int, (h,)),
                               ("GetClassNameW", ctypes.c_int, (h, ctypes.c_wchar_p, ctypes.c_int)),
                               ("MonitorFromWindow", h, (h, ctypes.c_uint)),
                               ("GetWindowThreadProcessId", ctypes.c_uint, (h, ctypes.c_void_p))):
        f = getattr(u, name)
        f.restype, f.argtypes = result, args
    return u


def gives_way(hwnd: int) -> bool:
    """Whether another program's ordinary window is in use on the same
    screen: only then a window that fills the screen lets others in front. (A
    screenshot, the volume's own display and Start stand above it anyway.)"""
    u = _user32()
    front = u.GetForegroundWindow()
    if not front or front == hwnd:
        return False
    pid = ctypes.c_uint(0)
    u.GetWindowThreadProcessId(front, ctypes.byref(pid))
    return pid.value != os.getpid() and not u.GetWindowLongPtrW(front, GWL_EXSTYLE) & WS_EX_TOPMOST \
        and u.MonitorFromWindow(front, MONITOR_NEAREST) == u.MonitorFromWindow(hwnd, MONITOR_NEAREST)


def under_taskbar(hwnd: int) -> bool:
    """Whether the taskbar of the same screen is in front of the window."""
    u = _user32()
    above, name, here = u.GetWindow(hwnd, GW_HWNDPREV), ctypes.create_unicode_buffer(64), u.MonitorFromWindow(hwnd, MONITOR_NEAREST)
    for _ in range(2000):
        if not above:
            return False
        if u.IsWindowVisible(above):
            u.GetClassNameW(above, name, 64)
            if name.value in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd") and u.MonitorFromWindow(above, MONITOR_NEAREST) == here:
                return True
        above = u.GetWindow(above, GW_HWNDPREV)
    return False


DWMWA_CORNERS, ROUND = 33, 2


def _inside(hwnd: int) -> tuple:
    """What a window shows, without its frame, in the screen's pixels: (x, y, width, height)."""
    u, r, p = ctypes.WinDLL("user32"), wt.RECT(), wt.POINT(0, 0)
    u.GetClientRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    u.ClientToScreen(ctypes.c_void_p(hwnd), ctypes.byref(p))
    return p.x, p.y, r.right, r.bottom


def _put_inside(hwnd: int, want: tuple) -> None:
    """The window so large and there that its inside is `want`, whatever frame it has now."""
    u, r = ctypes.WinDLL("user32"), wt.RECT()
    u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_uint]
    keep = 0x4 | 0x10                                               # neither its place among the windows nor the focus
    u.SetWindowPos(hwnd, None, 0, 0, 0, 0, keep | 0x1 | 0x2 | 0x20)     # the frame is worked out anew
    u.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    x, y, w, h = _inside(hwnd)
    u.SetWindowPos(hwnd, None, want[0] - (x - r.left), want[1] - (y - r.top),
                   want[2] + (r.right - r.left - w), want[3] + (r.bottom - r.top - h), keep | 0x20)


def without_frame(widget, on: bool) -> None:
    """The window with or without Windows' title bar and border, the same
    window all the while (Qt's way through the widget hides it and shows
    another one)."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    handle = widget.windowHandle()
    flags = widget.windowFlags()
    widget.overrideWindowFlags(flags | Qt.WindowType.FramelessWindowHint if on else flags & ~Qt.WindowType.FramelessWindowHint)
    if handle is None:
        return
    real = sys.platform == "win32" and QGuiApplication.platformName() == "windows"
    inside = _inside(int(widget.winId())) if real else None
    handle.setFlag(Qt.WindowType.FramelessWindowHint, on)
    if real:
        try:
            _put_inside(int(widget.winId()), inside)
            v = ctypes.c_int(ROUND if on else 0)        # Windows 11 rounds only framed windows by itself
            dwmapi().DwmSetWindowAttribute(ctypes.c_void_p(int(widget.winId())), DWMWA_CORNERS, ctypes.byref(v), 4)
        except (OSError, AttributeError) as e:
            log.debug("corners: %s", e)


def paint_frame(widget, background: str, foreground: str, border: str = None) -> bool:
    """The widget's top-level frame in these colours. True when Windows took it."""
    if sys.platform != "win32":
        return False
    try:
        hwnd = int(widget.window().winId())
        dwm = dwmapi()
        dark = ctypes.c_int(1 if QColor(background).lightness() < 128 else 0)
        dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark), 4)
        for attr, value in ((DWMWA_CAPTION_COLOR, background), (DWMWA_TEXT_COLOR, foreground),
                            (DWMWA_BORDER_COLOR, border or background)):
            v = ctypes.c_uint32(colorref(value))
            if dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr, ctypes.byref(v), 4) != 0:
                return False
        return True
    except (OSError, AttributeError) as e:
        log.debug("frame colours: %s", e)
        return False


def system_text_size(usual: int, sizes: tuple) -> int:
    """The text size that fits Windows' own accessibility setting (Settings,
    Accessibility, Text size: 100 to 225 %), until the user picks one here."""
    if sys.platform != "win32":
        return usual
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Accessibility") as k:
            scale = int(winreg.QueryValueEx(k, "TextScaleFactor")[0])
    except (OSError, ValueError):
        return usual
    return max(sizes[0], min(sizes[-1], round(usual * scale / 100)))
