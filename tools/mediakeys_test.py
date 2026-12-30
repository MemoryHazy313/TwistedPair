"""Offline test of the media keys (mediakeys.MediaKeys).

No key is registered with Windows and no key is pressed or sent: the Win32
calls are replaced by a recorder, and hot key presses are fed in directly.
Also checks that no part of the app installs a keyboard hook (the media keys
used one once; it sees every key typed anywhere).
Usage: .venv\\Scripts\\python tools\\mediakeys_test.py
"""

import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))
from twistedpair import mediakeys  # noqa: E402
from twistedpair.mediakeys import HOTKEY_IDS, KEYS, MOD_NOREPEAT, MediaKeys  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:58} {detail}")


class FakeUser32:
    """RegisterHotKey / UnregisterHotKey, recorded; `taken` keys fail as Windows does."""

    def __init__(self, taken=()):
        self.held, self.taken, self.calls = set(), set(taken), []

    def RegisterHotKey(self, hwnd, hid, mods, vk):
        self.calls.append(("register", hid, mods, vk))
        if vk in self.taken:
            return False
        self.held.add(vk)
        return True

    def UnregisterHotKey(self, hwnd, hid):
        self.calls.append(("unregister", hid))
        self.held.discard(HOTKEY_IDS[hid])
        return True


def queued(mk):
    out = []
    while not mk.actions.empty():
        out.append(mk.actions.get())
    return out


PLAY, NEXT, PREV, STOP, VOL_UP = 0xB3, 0xB0, 0xB1, 0xB2, 0xAF
ID = {vk: hid for hid, vk in HOTKEY_IDS.items()}
real_user32 = mediakeys.user32
try:
    fake = mediakeys.user32 = FakeUser32()
    mk = MediaKeys(act=None)
    mk.apply(True)
    check("play/pause, next, previous, stop are registered", fake.held == {PLAY, NEXT, PREV, STOP})
    check("...and nothing else (no volume keys, no letters)", set(KEYS) == {PLAY, NEXT, PREV, STOP}
          and VOL_UP not in fake.held)
    check("holding a key does not repeat it", all(c[2] & MOD_NOREPEAT for c in fake.calls if c[0] == "register"))
    for vk in (PLAY, NEXT, PREV, STOP):
        mk.on_hotkey(ID[vk])
    check("...and carried out", queued(mk) == ["toggle", "next", "prev", "pause"])
    mk.on_hotkey(99)
    check("an unknown hot key id does nothing", queued(mk) == [])
    mk.apply(True)
    check("registering twice asks Windows once", sum(c[0] == "register" for c in fake.calls) == 4)
    mk.set_enabled(False)               # no thread: only the flag changes, as before the thread starts
    mk.apply(False)
    check("turned off: every key goes back to Windows", fake.held == set() and mk.registered == set())
    mk.on_hotkey(ID[NEXT])
    check("...and a late press is ignored", queued(mk) == [])
    mk.set_enabled(True)
    mk.apply(True)
    mk.on_hotkey(ID[NEXT])
    check("turned on again: taken", fake.held == {PLAY, NEXT, PREV, STOP} and queued(mk) == ["next"])

    fake = mediakeys.user32 = FakeUser32(taken={PLAY})
    mk = MediaKeys(act=None)
    mk.apply(True)
    check("a key another program holds stays with it", fake.held == {NEXT, PREV, STOP} and ID[PLAY] not in mk.registered)
    mk.retry()
    check("asking again while it is still held logs nothing new", fake.held == {NEXT, PREV, STOP}
          and mk.refused == {ID[PLAY]})
    fake.taken.clear()                  # the other program closes
    mk.retry()
    check("once that program lets go, the retry takes the key", fake.held == {PLAY, NEXT, PREV, STOP}
          and not mk.refused)
    calls = len(fake.calls)
    mk.retry()
    check("with every key held, the retry asks Windows nothing", len(fake.calls) == calls)
    fake.taken.add(PLAY)
    mk.apply(False)
    fake.held.clear()
    mk.apply(True)
    mk.set_enabled(False)
    mk.retry()
    check("turned off: no retry", fake.held == {NEXT, PREV, STOP})
    calls = len(fake.calls)
    mk.apply(False)
    check("...and a refused key is never unregistered from the other program",
          ("unregister", ID[PLAY]) not in fake.calls[calls:])
finally:
    mediakeys.user32 = real_user32

hooks = [f"{p.relative_to(APP)}:{n}" for p in APP.rglob("*.py")
         for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
         if re.search(r"SetWindowsHookEx", line)]
check("no keyboard hook anywhere in the app", not hooks, ", ".join(hooks))

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
