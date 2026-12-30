"""Media keys, taken by this app only.

Windows normally sends the media keys to several apps at once (YouTube, VLC,
SoundCloud all react). Registered as hot keys (RegisterHotKey), the four
media keys come to this app alone; while they are registered they play /
pause / skip here. Turning it off (tray menu, config "media_keys")
unregisters them and hands the keys back to Windows, which passes them on to
the shell's media session like any other player's (shell.py,
HardwareMediaKeyHandling).

Hot keys, not a keyboard hook: a hot key brings this app those four keys and
nothing else, while a low-level keyboard hook sees every
key typed in every app, which is how keyloggers work. tools/mediakeys_test.py
checks that no keyboard hook comes back anywhere in the app.

A key another program registered first stays with it (logged once); it is
asked for again every RETRY seconds, so it comes here once that program lets
go of it (closes). Holding a key
does not repeat it (MOD_NOREPEAT). The hot keys belong to the thread that
registered them, so registering and unregistering happen on that thread: it
runs its own message loop, and set_enabled asks it by a thread message. A
worker thread carries the action out, so the loop always answers at once.
ctypes only.
"""

import ctypes
import ctypes.wintypes as wt
import logging
import queue
import threading

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wt.BOOL
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t

WM_HOTKEY, WM_QUIT, WM_USER, WM_TIMER = 0x312, 0x12, 0x400, 0x113
WM_SET_ENABLED = 0x8000 + 2         # WM_APP + 2: register (wParam 1) or unregister (0) the keys
PM_NOREMOVE = 0
MOD_NOREPEAT = 0x4000
ERROR_HOTKEY_ALREADY_REGISTERED = 1409
KEYS = {0xB3: "toggle", 0xB0: "next", 0xB1: "prev", 0xB2: "pause"}     # play/pause, next, previous, stop
HOTKEY_IDS = {i + 1: vk for i, vk in enumerate(KEYS)}                   # RegisterHotKey's id for each key
RETRY = 60               # seconds between asks for keys another program held


class MediaKeys:
    def __init__(self, act, enabled: bool = True):
        """act(name): carries out "toggle", "next", "prev" or "pause"."""
        self.act = act
        self.enabled = enabled
        self.actions = queue.SimpleQueue()
        self.registered = set()                 # hot key ids this app holds now
        self.refused = set()                    # ... and those Windows refused (logged once each)
        self.thread_id = None

    # ---------- what the hot key thread does, kept apart from the loop for the test ----------

    def on_hotkey(self, hotkey_id: int) -> None:
        """A registered key was pressed: queue its action."""
        name = KEYS.get(HOTKEY_IDS.get(hotkey_id))
        if name and self.enabled:
            self.actions.put(name)

    def apply(self, on: bool) -> None:
        """Register (True) or unregister (False) the keys. On the hot key thread only."""
        if on:
            for hid, vk in HOTKEY_IDS.items():
                if hid in self.registered:
                    continue
                if user32.RegisterHotKey(None, hid, MOD_NOREPEAT, vk):
                    self.registered.add(hid)
                    if hid in self.refused:
                        self.refused.discard(hid)
                        log.info("media keys: %s is ours now", KEYS[vk])
                elif hid not in self.refused:
                    self.refused.add(hid)
                    err = ctypes.get_last_error()
                    log.warning("media keys: %s %s; asked again every %ss", KEYS[vk], "is taken by another program"
                                if err == ERROR_HOTKEY_ALREADY_REGISTERED else f"not registered (error {err})", RETRY)
        else:
            for hid in sorted(self.registered):
                user32.UnregisterHotKey(None, hid)
            self.registered.clear()
            self.refused.clear()

    def retry(self) -> None:
        """The timer: ask again for the keys another program held. On the hot key thread only."""
        if self.enabled and len(self.registered) < len(HOTKEY_IDS):
            self.apply(True)

    # ---------- threads ----------

    def start(self) -> None:
        threading.Thread(target=self._run_keys, name="media-keys", daemon=True).start()
        threading.Thread(target=self._run_actions, name="media-key-actions", daemon=True).start()

    def stop(self) -> None:
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        self.actions.put(None)

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_SET_ENABLED, int(on), 0)
        log.info("media keys: %s", "this app only" if on else "handed back to Windows")

    def _run_keys(self) -> None:
        try:
            msg = wt.MSG()
            # the thread's message queue exists from here on, so set_enabled can post to it
            user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)
            self.thread_id = kernel32.GetCurrentThreadId()
            self.apply(self.enabled)
            log.info("media keys: %s", f"{len(self.registered)} of {len(KEYS)} registered"
                     if self.enabled else "off")
            user32.SetTimer(None, 0, RETRY * 1000, None)
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.on_hotkey(msg.wParam)
                elif msg.message == WM_TIMER:
                    self.retry()
                elif msg.message == WM_SET_ENABLED:
                    self.apply(bool(msg.wParam))
        except Exception:
            log.exception("media keys")
        finally:
            self.apply(False)

    def _run_actions(self) -> None:
        while True:
            name = self.actions.get()
            if name is None:
                return
            try:
                self.act(name)
            except Exception:
                log.exception("media key %s", name)
