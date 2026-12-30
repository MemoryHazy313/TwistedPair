"""`twistedpair gui`: the desktop app."""

import json
import logging
import os
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .. import config
from ..launch import APP_ID, ICON_FILE
from .window import MainWindow

log = logging.getLogger(__name__)

FINISH_S = 90           # how long the hidden process stays to get the last changes through
LOOK_AGAIN_S = (1.5, 15, 45, 100)       # when a new window looks what the last one had to give up (it may still try)
UNSENT_FILE = config.APP_DIR / "unsent.json"    # changes that did not get through all the same: said at the next start


def take_app_identity() -> None:
    """The window is TwistedPair on the taskbar (its own button, name and
    icon; the daemon registered the identity), not "python"."""
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError) as e:
        log.warning("could not set the app identity: %s", e)


def since_start_ms() -> float:
    """Milliseconds since this process was created (Windows), for the log."""
    if sys.platform != "win32":
        return -1.0
    import ctypes
    import ctypes.wintypes as wt
    created, x1, x2, x3 = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = ctypes.c_void_p
    if not k.GetProcessTimes(ctypes.c_void_p(k.GetCurrentProcess()), ctypes.byref(created), ctypes.byref(x1),
                             ctypes.byref(x2), ctypes.byref(x3)):
        return -1.0
    now = wt.FILETIME()
    k.GetSystemTimeAsFileTime(ctypes.byref(now))
    ticks = lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime      # noqa: E731  (100 ns units)
    return (ticks(now) - ticks(created)) / 10_000


def setup_logging() -> None:
    """To gui.log beside the daemon's log, and to the console when there is
    one (pythonw, the usual way the app starts, has none)."""
    config.APP_DIR.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(config.APP_DIR / "gui.log", encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)
    sys.excepthook = lambda t, v, tb: log.error("unhandled", exc_info=(t, v, tb))


CLOSING_S = 15          # seconds a second start waits for a window that is closing
_instance = None                    # the named mutex that says the app is running (held for the process's life)


INSTANCE = "Local\\TwistedPair.Desktop"


def already_running(wait: float = 0.0) -> bool:
    """True when another TwistedPair window process is running (a second
    start: the Start menu or the pin clicked twice, or while one opens).
    Else this process is the one that runs, from here on. wait: seconds for
    the other to end; of several that wait exactly one gets its turn."""
    global _instance
    if sys.platform != "win32":
        from .. import instance
        return instance.already_running(wait)
    k = _mutex_calls()
    mutex = k.CreateMutexW(None, False, INSTANCE)
    if not mutex or k.WaitForSingleObject(mutex, round(wait * 1000)) in (0, 0x80):     # ours, or its owner died
        _instance = mutex
        return False
    k.CloseHandle(mutex)
    return True


def let_another_start() -> None:
    """The window is gone: from here on a new start opens a new one, also
    while this process still gets its last changes through."""
    global _instance
    if sys.platform != "win32":
        from .. import instance
        instance.let_go()
    elif _instance:
        k = _mutex_calls()
        k.ReleaseMutex(_instance)
        k.CloseHandle(_instance)
        _instance = None


def _mutex_calls():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.ReleaseMutex.argtypes = k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def finish_changes(window) -> bool:
    """What the screen said was done is done, also when the window is closed
    right after: what still waits goes out first. Should that take too long
    (no connection, or Spotify makes the app wait), the next start says so."""
    if window.changes.finish(FINISH_S):
        return True
    unsent = window.changes.unsent()
    log.error("closed with changes that did not get through: %s", unsent)
    try:
        UNSENT_FILE.write_text(json.dumps(noted() + unsent), encoding="utf-8")
    except OSError as e:
        log.error("could not note them: %s", e)
    return False


def noted() -> list:
    """What windows closed before this one could not get through, and nobody was told yet."""
    try:
        return [x for x in json.loads(UNSENT_FILE.read_text(encoding="utf-8")) if isinstance(x, str)]
    except (OSError, ValueError, TypeError):
        return []


def say_unsent(window) -> None:
    """The changes the last window could not get through before it ended, in words."""
    if window.closing:                      # nobody would read it: left for the next start
        return
    unsent = noted()
    try:
        UNSENT_FILE.unlink(missing_ok=True)
    except OSError:                         # held by another program: said at the next look, not now and again then
        return
    if unsent:
        more = f" and {len(unsent) - 3} more" if len(unsent) > 3 else ""
        window.flash(f"Not done before the app was closed: {', '.join(unsent[:3])}{more}. Look whether it is as you "
                     "want it.", "error")


def bring_forward_running() -> bool:
    """The window of the app already running, in front (it may still be
    opening: waited for a few seconds). False: it has none, it is closing."""
    if sys.platform != "win32":
        from .. import instance
        return instance.bring_forward()
    import time
    from ..launch import SW_RESTORE, find_ui_window, user32
    for _ in range(30):
        hwnd = find_ui_window()
        if hwnd:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            return True
        time.sleep(0.1)
    return False


def main(argv=None) -> int:
    setup_logging()
    if already_running():
        if bring_forward_running():
            return 0
        if already_running(wait=CLOSING_S):     # it has no window any more: it is closing, this one opens after it
            return 0
    take_app_identity()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("TwistedPair")
    app.setDesktopFileName("twistedpair")       # (Linux: the menu entry this window belongs to)
    if ICON_FILE.exists():
        app.setWindowIcon(QIcon(str(ICON_FILE)))
    config.LOCK_WAIT, config.MUST_LOCK = 0.2, True      # (see MainWindow.save_unsaved)
    window = MainWindow(config.load())
    hwnd = int(window.winId())          # the native window now, so its frame and taskbar button are set
    window.paint_frames()               # before the first frame (no grey title bar flashing to the theme's)
    if sys.platform == "win32":
        # the window's own taskbar identity: pinning it keeps TwistedPair's
        # icon and name and relaunches `open` (without this a pinned button
        # became pythonw's)
        from ..launch import set_taskbar_identity
        set_taskbar_identity(hwnd)
    else:
        from .. import instance

        def come_forward() -> None:
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
            window.raise_()
            window.activateWindow()
        instance.listen(come_forward)
    window.show_first()
    for seconds in LOOK_AGAIN_S:
        QTimer.singleShot(round(seconds * 1000), window, lambda: say_unsent(window))
    log.info("window shown %.0f ms after the process started", since_start_ms())
    rc = app.exec()
    config.LOCK_WAIT, config.MUST_LOCK = 5.0, False     # the last ones are written now, whatever it takes,
    window.save_unsaved()                               # and before a new window reads them
    let_another_start()
    finish_changes(window)
    # The window is gone and its changes are through: the process must go too,
    # now. A fetch still on its way (up to a minute) or the video's media
    # teardown must not keep a windowless pythonw alive behind the user's
    # back, so the last Qt teardown is skipped on purpose (everything worth
    # saving was saved in closeEvent).
    window.client.wait_for_changes(3000)
    window.client.pool.waitForDone(500)
    if sys.platform == "win32":
        # Qt hands a copied link to Windows when it is torn down; that teardown is
        # skipped below, so the clipboard is handed over here (a copied link stays)
        import ctypes
        try:
            ctypes.windll.ole32.OleFlushClipboard()
        except OSError:
            pass
    logging.shutdown()
    os._exit(rc)
