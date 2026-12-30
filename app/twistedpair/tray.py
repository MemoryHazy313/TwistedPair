"""System tray icon for the daemon (Win32 through ctypes, no extra packages).

Left click opens the terminal UI, or brings its window to the front when it
is already open. Right click shows a menu: Open, Play/Pause, Next, Previous,
whether the media keys work this app only, song-change notifications on or
off, start with Windows, Show player window (the hidden audio shell on
screen, to see what it does), Quit (stops the music and the daemon). Notifications are the tray
icon's balloons, which Windows shows as ordinary notifications. The tooltip shows the current track.
Runs in its own thread with its own hidden window and message loop.
"""

import ctypes
import ctypes.wintypes as wt
import logging
import threading
from pathlib import Path

from .launch import APP_ID, UI_TITLE, open_ui

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HICON)]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wt.HICON
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.DestroyWindow.argtypes = [wt.HWND]
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.RegisterWindowMessageW.restype = wt.UINT
user32.IsIconic.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE

WM_NULL, WM_DESTROY, WM_CLOSE, WM_TIMER, WM_CONTEXTMENU = 0x0000, 0x0002, 0x0010, 0x0113, 0x007B
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
WM_TRAY = 0x8000 + 1                       # WM_APP + 1: our tray callback
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_REALTIME = 0x1, 0x2, 0x4, 0x10, 0x40
NIIF_USER, NIIF_NOSOUND, NIIF_LARGE_ICON = 0x4, 0x10, 0x20
MF_STRING, MF_CHECKED, MF_SEPARATOR = 0x0, 0x8, 0x800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40
IDI_APPLICATION = 32512

MENU_OPEN, MENU_TOGGLE, MENU_NEXT, MENU_PREV, MENU_QUIT, MENU_KEYS, MENU_NOTIFY, MENU_AUTOSTART = 1, 2, 3, 4, 5, 6, 7, 8
MENU_SHELL = 9
ICON_FILE = Path(__file__).parent / "assets" / "icon.ico"
CLASS_NAME = "TwistedPairTray"


class Tray:
    def __init__(self, daemon):
        self.daemon = daemon
        self.hwnd = None
        self.hicon = None
        self._tip = ""
        self._wndproc = WNDPROC(self._proc)     # keep a reference: Windows calls into it
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self.thread = threading.Thread(target=self._run, name="tray", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    # ---------- window and message loop ----------

    @staticmethod
    def register_app_id() -> None:
        """Windows shows a notification under the name and icon of the app that
        sent it. Without an identity of its own, this process was "Python" with
        whatever icon Windows had cached. So the daemon takes the app's
        identity (the same one the UI window carries) and registers its name
        and icon for it under HKCU, as a toast-sending Win32 app does."""
        try:
            import winreg
            key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}")
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, UI_TITLE)
            winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(ICON_FILE))
            winreg.CloseKey(key)
        except OSError as e:
            log.warning("could not register the app identity: %s", e)
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wt.LPCWSTR]
        if shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID) != 0:
            log.warning("could not set the app identity on this process")

    def _run(self) -> None:
        try:
            self.register_app_id()
            hinst = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = CLASS_NAME
            user32.RegisterClassW(ctypes.byref(wc))
            self.hwnd = user32.CreateWindowExW(0, CLASS_NAME, "TwistedPair tray", 0, 0, 0, 0, 0,
                                               None, None, hinst, None)
            if ICON_FILE.exists():
                self.hicon = user32.LoadImageW(None, str(ICON_FILE), IMAGE_ICON, 0, 0,
                                               LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if not self.hicon:
                self.hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            if not self._notify(NIM_ADD):
                log.warning("tray icon could not be added")
            user32.SetTimer(self.hwnd, 1, 2000, None)
            log.info("tray icon ready")
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            log.exception("tray")

    def _notify(self, op: int) -> bool:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = (self._tip or "TwistedPair")[:127]
        return bool(shell32.Shell_NotifyIconW(op, ctypes.byref(nid)))

    def show_notification(self, title: str, text: str) -> None:
        """A silent notification from the tray icon; dropped if Windows cannot
        show it now (a late "now playing" would be wrong)."""
        if not self.hwnd:
            return
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))    # empty text: the previous one goes away
        nid.uFlags = NIF_INFO | NIF_REALTIME
        nid.szInfoTitle = title[:63]
        nid.szInfo = text[:255]
        nid.dwInfoFlags = NIIF_USER | NIIF_NOSOUND | NIIF_LARGE_ICON
        nid.hBalloonIcon = self.hicon
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event == WM_LBUTTONUP:
                    open_ui()
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._menu()
                return 0
            if msg == WM_TIMER:
                self._update_tip()
                return 0
            if msg == self._taskbar_created:        # Explorer restarted: the icon is gone
                self._notify(NIM_ADD)
                return 0
            if msg == WM_CLOSE:
                self._notify(NIM_DELETE)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("tray message %#x", msg)
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # ---------- behaviour ----------

    def _update_tip(self) -> None:
        t = self.daemon.now_playing()
        if t:
            tip = f"{t.get('name')} - {', '.join(t.get('artists') or [])}{' (paused)' if t.get('paused') else ''}"
        else:
            tip = "TwistedPair"
        if tip != self._tip:
            self._tip = tip
            self._notify(NIM_MODIFY)

    def _menu(self) -> None:
        t = self.daemon.now_playing()
        h = user32.CreatePopupMenu()
        user32.AppendMenuW(h, MF_STRING, MENU_OPEN, "Open TwistedPair")
        user32.AppendMenuW(h, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(h, MF_STRING, MENU_TOGGLE, "Pause" if t and not t.get("paused") else "Play")
        user32.AppendMenuW(h, MF_STRING, MENU_NEXT, "Next track")
        user32.AppendMenuW(h, MF_STRING, MENU_PREV, "Previous track")
        user32.AppendMenuW(h, MF_SEPARATOR, 0, None)
        keys_on = self.daemon.media_keys.enabled
        user32.AppendMenuW(h, MF_STRING | (MF_CHECKED if keys_on else 0), MENU_KEYS,
                           "Media keys: this app only")
        notify_on = bool(self.daemon.cfg.get("notify_song_change"))
        user32.AppendMenuW(h, MF_STRING | (MF_CHECKED if notify_on else 0), MENU_NOTIFY,
                           "Notify on song change")
        autostart_on = bool(self.daemon.cfg.get("start_with_windows", False))
        user32.AppendMenuW(h, MF_STRING | (MF_CHECKED if autostart_on else 0), MENU_AUTOSTART,
                           "Start with Windows")
        shell_shown = self.daemon.shell_shown
        user32.AppendMenuW(h, MF_STRING | (MF_CHECKED if shell_shown else 0), MENU_SHELL,
                           "Show player window")
        user32.AppendMenuW(h, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(h, MF_STRING, MENU_QUIT, "Quit (stop music)")
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)       # so the menu closes when clicking elsewhere
        choice = user32.TrackPopupMenu(h, TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                                       pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(h)
        if choice == MENU_OPEN:
            open_ui()
        elif choice in (MENU_TOGGLE, MENU_NEXT, MENU_PREV):
            name = {MENU_TOGGLE: "toggle", MENU_NEXT: "next", MENU_PREV: "prev"}[choice]
            threading.Thread(target=self.daemon.api_cmd, args=({"name": name},), daemon=True).start()
        elif choice == MENU_KEYS:
            self.daemon.set_media_keys(not keys_on)
        elif choice == MENU_NOTIFY:
            self.daemon.set_notify(not notify_on)
        elif choice == MENU_AUTOSTART:
            threading.Thread(target=self.daemon.set_start_with_windows, args=(not autostart_on,),
                             daemon=True).start()
        elif choice == MENU_SHELL:
            threading.Thread(target=self.daemon.set_shell_shown, args=(not shell_shown,), daemon=True).start()
        elif choice == MENU_QUIT:
            log.info("quit from the tray")
            threading.Thread(target=self.daemon.stop, daemon=True).start()
