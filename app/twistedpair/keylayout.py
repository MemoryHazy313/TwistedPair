"""Keyboard shortcuts that work in any keyboard layout.

The terminal delivers characters only (probed 2026-11-11 in Windows Terminal,
in the console mode Textual uses: every key arrives with key code 0 and scan
code 0), so the app works out the key from the character:

- Every layout counts by position (the hot keys are a hand shape,
  the same keys under the fingers on any keyboard): a character counts as the
  key it sits on. Russian "т" is n, Russian "." (on the / key) is /, French
  AZERTY "a" (on the US Q key) is q. Windows says which key and Shift state
  types the character (in the active layout first, then the other installed
  ones), and the key's scan code says what it is on a US keyboard. Hints and
  the key list show the US labels. (Until then, Latin-lettered layouts took
  English characters as typed; latin() is still reported for the test.)
- Caps Lock is ignored for shortcuts (with it on, n arrived as N).
- A key typing two letters at once (Arabic lam-alef on the B key) arrives as
  two characters; resolve() takes the pair as that key (the UI holds a
  possible first letter back 30 ms to see whether the second follows).

Keys a layout cannot type at all (Georgian Shift+H) or only as dead keys never
reach the app; such shortcuts have a second key (see ui.DEFAULT_KEYMAP and
tools/layout_test.py, which checks every layout Windows ships).

The logic (resolve) works on any object with key_for() and latin(): Win32Layout
asks Windows about a loaded layout; the test feeds it layout tables read from
the layout files, which needs nothing installed.
"""

import ctypes
import ctypes.wintypes as wt
import sys
import unicodedata
from functools import lru_cache

if sys.platform == "win32":
    user32 = ctypes.windll.user32
    user32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.POINTER(wt.HKL)]
    user32.GetKeyboardLayout.argtypes = [wt.DWORD]
    user32.GetKeyboardLayout.restype = wt.HKL
    user32.GetForegroundWindow.restype = wt.HWND
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.c_void_p]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.ToUnicodeEx.argtypes = [wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_ubyte), wt.LPWSTR, ctypes.c_int,
                                   wt.UINT, wt.HKL]
    user32.MapVirtualKeyExW.argtypes = [wt.UINT, wt.UINT, wt.HKL]
    user32.MapVirtualKeyExW.restype = wt.UINT
    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetKeyState.restype = ctypes.c_short
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short

# US keyboard: scan code -> (unshifted, shifted). Scan codes name physical keys.
US_SCAN = {**{0x02 + i: (str((i + 1) % 10), s) for i, s in enumerate("!@#$%^&*()")},
           0x0C: ("-", "_"), 0x0D: ("=", "+"),
           **{0x10 + i: (c, c.upper()) for i, c in enumerate("qwertyuiop")},
           0x1A: ("[", "{"), 0x1B: ("]", "}"),
           **{0x1E + i: (c, c.upper()) for i, c in enumerate("asdfghjkl")},
           0x27: (";", ":"), 0x28: ("'", '"'), 0x29: ("`", "~"), 0x2B: ("\\", "|"),
           **{0x2C + i: (c, c.upper()) for i, c in enumerate("zxcvbnm")},
           0x33: (",", "<"), 0x34: (".", ">"), 0x35: ("/", "?")}
SHIFT, CTRL, ALT = 0x1, 0x2, 0x4
LATIN_MIN = 13          # letter keys typing a-z for a layout to count as Latin (all 217 split 0-1 vs 21-26)
VK_SHIFT, VK_CAPITAL = 0x10, 0x14
MAPVK_VSC_TO_VK = 1
DONT_CHANGE_STATE = 0x4     # ToUnicodeEx: leave the keyboard state (dead keys) as it is


def resolve(ch: str, active, others=(), shift_held: bool = False):
    """The US character of the key that typed `ch`, or None to take `ch` as
    typed. `active`: the layout in use (or None if unknown); `others`: more
    layouts to ask about a non-English character the active one cannot type;
    `shift_held`: whether Shift was down, for keys that type the same with
    and without it (standard Georgian letters)."""
    # control characters and space are never shortcuts; anything else a key
    # types is (Khmer's / key types an invisible zero-width space)
    if not ch or ch == " " or any(unicodedata.category(c) == "Cc" for c in ch):
        return None
    # Every layout by position: the hot keys are a hand
    # shape, the same keys under the fingers on any keyboard. (Before, Latin
    # layouts took English characters as typed.)
    for layout in ([active] if active is not None else []) + ([] if ch.isascii() else list(others)):
        key = layout.key_for(ch)
        if key is not None:
            scan, shift = key
            if shift is None:
                shift = shift_held
            us = US_SCAN.get(scan)
            if us:
                return us[1 if shift else 0]
    return None


def build_keymap(typed) -> dict:
    """{text a key types: (scan code, shifted)} over the keys of a US keyboard,
    from typed(scan, shifted) -> the text, or None for nothing / a dead key.
    Text one key types with and without Shift gets shifted None (the caller
    looks at the Shift key). Text two different keys type is left out: the
    app cannot tell which was pressed, and no shortcut beats the wrong one.
    Shared by Win32Layout and the test's layout tables."""
    seen = {}
    for shift in (False, True):
        for scan in US_SCAN:
            text = typed(scan, shift)
            if text:
                seen.setdefault(text, []).append((scan, shift))
    out = {}
    for text, keys in seen.items():
        if len({scan for scan, _ in keys}) == 1:
            out[text] = keys[0] if len(keys) == 1 else (keys[0][0], None)
    return out


def count_latin(typed) -> int:
    """Letter keys (a-z on a US keyboard) that type a Latin letter unshifted."""
    n = 0
    for scan, (c, _) in US_SCAN.items():
        t = typed(scan, False) if c.isalpha() else None
        n += bool(t and len(t) == 1 and "a" <= t <= "z")
    return n


class Win32Layout:
    """A layout loaded in Windows (installed for the user), asked through user32
    what each key types. ToUnicodeEx handles every character (VkKeyScanEx only
    those of one UTF-16 unit, which left out e.g. Gothic and Osmanya)."""

    def __init__(self, hkl):
        self.hkl = hkl

    def typed(self, scan: int, shift: bool):
        return _typed(self.hkl, scan, shift)

    def key_for(self, ch: str):
        """(scan code, shifted) of the key typing ch without Ctrl or AltGr, or None."""
        return _keymap(self.hkl).get(ch)

    def latin(self) -> bool:
        return _latin(self.hkl)

    def starts_pair(self, ch: str) -> bool:
        """ch is the first letter of a key that types several."""
        return ch in _pair_starts(self.hkl)


@lru_cache(maxsize=4096)
def _typed(hkl, scan: int, shift: bool):
    vk = user32.MapVirtualKeyExW(scan, MAPVK_VSC_TO_VK, hkl)
    if not vk:
        return None
    state = (ctypes.c_ubyte * 256)()
    if shift:
        state[VK_SHIFT] = 0x80
    buf = ctypes.create_unicode_buffer(16)
    n = user32.ToUnicodeEx(vk, scan, state, buf, 16, DONT_CHANGE_STATE, hkl)
    if n <= 0:                          # nothing, or a dead key (negative)
        return None
    return buf[:n].encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


@lru_cache(maxsize=64)
def _keymap(hkl) -> dict:
    return build_keymap(lambda scan, shift: _typed(hkl, scan, shift))


@lru_cache(maxsize=64)
def _pair_starts(hkl) -> frozenset:
    return frozenset(text[0] for text in _keymap(hkl) if len(text) > 1)


@lru_cache(maxsize=64)
def _latin(hkl) -> bool:
    return count_latin(lambda scan, shift: _typed(hkl, scan, shift)) >= LATIN_MIN


def installed_layouts() -> list:
    if sys.platform != "win32":
        return []
    n = user32.GetKeyboardLayoutList(0, None)
    arr = (wt.HKL * n)()
    user32.GetKeyboardLayoutList(n, arr)
    return list(arr)


def active_layout():
    """The layout of the window being typed into (the terminal), or None."""
    if sys.platform != "win32":
        return None
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    return user32.GetKeyboardLayout(user32.GetWindowThreadProcessId(hwnd, None)) or None


def caps_lock_on() -> bool:
    if sys.platform != "win32":
        return False
    return bool(user32.GetKeyState(VK_CAPITAL) & 1)


def shift_down() -> bool:
    """Shift held right now (the key event is handled within milliseconds of
    the press, while it is still down)."""
    if sys.platform != "win32":
        return False
    return bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)


@lru_cache(maxsize=4096)
def to_us(ch: str, active=None, shift_held: bool = False):
    """What the key that typed `ch` stands for as a shortcut, or None to take
    `ch` as typed. `active` is the current layout's handle."""
    return resolve(ch, Win32Layout(active) if active else None,
                   [Win32Layout(h) for h in installed_layouts()], shift_held)


def starts_pair(ch: str, active=None) -> bool:
    """ch may be the first of two letters one key types in the active layout."""
    return bool(active) and Win32Layout(active).starts_pair(ch)


def shortcut_char(ch: str, active=None) -> str:
    """The character a shortcut should be matched against for `ch`, typed
    with the layout `active` (Caps Lock undone, then to_us)."""
    if caps_lock_on() and ch.lower() != ch.upper():
        # undone only into something the layout types (Georgian letters have
        # Unicode capitals no Georgian layout produces)
        flipped = ch.swapcase()
        if len(flipped) == 1 and (flipped.isascii() or to_us(flipped, active)):
            ch = flipped
    return to_us(ch, active, shift_down()) or ch
