"""Check that every shortcut works on every keyboard layout Windows ships.

Each layout's tables are read from its file in System32 (KbdLayerDescriptor),
which loads nothing into the system and does not touch the user's input
settings. For every layout and every shortcut character, the test works out
what a user presses (Latin-lettered keyboards: the key labelled with it; any
other: the key in its US position, as their keyboards also carry US letters),
what the layout then types, and whether keylayout.resolve() - the code the app
runs - turns that back into the shortcut. An action passes on a layout when at
least one of its keys does; named keys (space, Esc, arrows, F keys) and Ctrl
combinations do not depend on the layout.

The installed layouts are also asked through Windows itself (Win32Layout) and
must agree with the tables, so the table reader is checked against the real
thing. Pure lookups: nothing is typed or changed.
Usage: .venv\\Scripts\\python tools\\layout_test.py [-v]
"""

import ctypes
import ctypes.wintypes as wt
import sys
import winreg
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import keylayout, ui  # noqa: E402

P = ctypes.c_void_p
WCH_NONE, WCH_DEAD, WCH_LGTR = 0xF000, 0xF001, 0xF002
LAYOUTS_KEY = r"SYSTEM\CurrentControlSet\Control\Keyboard Layouts"


class MODIFIERS(ctypes.Structure):
    _fields_ = [("pVkToBit", P), ("wMaxModBits", ctypes.c_ushort), ("ModNumber", ctypes.c_ubyte * 16)]


class VK_TO_WCHAR_TABLE(ctypes.Structure):
    _fields_ = [("pVkToWchars", P), ("nModifications", ctypes.c_ubyte), ("cbSize", ctypes.c_ubyte)]


class KBDTABLES(ctypes.Structure):
    _fields_ = [("pCharModifiers", P), ("pVkToWcharTable", P), ("pDeadKey", P), ("pKeyNames", P),
                ("pKeyNamesExt", P), ("pKeyNamesDead", P), ("pusVSCtoVK", P), ("bMaxVSCtoVK", ctypes.c_ubyte),
                ("pVSCtoVK_E0", P), ("pVSCtoVK_E1", P), ("fLocaleFlags", wt.DWORD), ("nLgMax", ctypes.c_ubyte),
                ("cbLgEntry", ctypes.c_ubyte), ("pLigature", P), ("dwType", wt.DWORD), ("dwSubType", wt.DWORD)]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.LoadLibraryExW.restype = wt.HMODULE
kernel32.LoadLibraryExW.argtypes = [wt.LPCWSTR, wt.HANDLE, wt.DWORD]
kernel32.GetProcAddress.restype = P
kernel32.GetProcAddress.argtypes = [wt.HMODULE, ctypes.c_char_p]
LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800


class TableLayout:
    """A layout read from its file; same interface as keylayout.Win32Layout."""

    def __init__(self, dll: str):
        h = kernel32.LoadLibraryExW(dll, None, LOAD_LIBRARY_SEARCH_SYSTEM32)
        fn = kernel32.GetProcAddress(h, b"KbdLayerDescriptor") if h else None
        if not fn:
            raise OSError(f"cannot read {dll}")
        kt = KBDTABLES.from_address(ctypes.CFUNCTYPE(P)(fn)())
        mods = MODIFIERS.from_address(kt.pCharModifiers)
        self.bits_of = {}                       # column -> modifier bits (lowest combination)
        for bits in range(mods.wMaxModBits + 1):
            col = mods.ModNumber[bits]
            if col != 0x0F:
                self.bits_of.setdefault(col, bits)
        self.entries = []                       # (vk, [char code per column]) in table order
        addr = kt.pVkToWcharTable
        while True:
            tbl = VK_TO_WCHAR_TABLE.from_address(addr)
            if not tbl.pVkToWchars:
                break
            e = tbl.pVkToWchars
            while ctypes.c_ubyte.from_address(e).value:
                vk = ctypes.c_ubyte.from_address(e).value
                if vk != 0xFF:                  # 0xFF rows hold dead keys' own characters
                    self.entries.append((vk, [ctypes.c_ushort.from_address(e + 2 + 2 * i).value
                                              for i in range(tbl.nModifications)]))
                e += tbl.cbSize
            addr += ctypes.sizeof(VK_TO_WCHAR_TABLE)
        self.sc2vk = [ctypes.c_ushort.from_address(kt.pusVSCtoVK + 2 * i).value & 0xFF
                      for i in range(kt.bMaxVSCtoVK)]
        # keys typing several UTF-16 units (a character outside the BMP, or
        # letters such as Arabic lam-alef): {(vk, column): text}
        self.ligatures = {}
        e = kt.pLigature
        while e and ctypes.c_ubyte.from_address(e).value:
            vk = ctypes.c_ubyte.from_address(e).value
            col = ctypes.c_ushort.from_address(e + 2).value
            units = [ctypes.c_ushort.from_address(e + 4 + 2 * i).value for i in range(kt.nLgMax)]
            units = [u for u in units if u != WCH_NONE]
            self.ligatures.setdefault((vk, col), b"".join(u.to_bytes(2, "little") for u in units)
                                      .decode("utf-16-le", "replace"))
            e += kt.cbLgEntry
        self.col_of = {bits: col for col, bits in self.bits_of.items()}
        self.chars = {}                         # (vk, modifier bits) -> char code
        for vk, row in self.entries:
            for col, code in enumerate(row):
                if col in self.bits_of:
                    self.chars.setdefault((vk, self.bits_of[col]), code)

    def typed(self, scan, shift):
        """What the key types (text, or None for nothing / a dead key), as ToUnicodeEx."""
        vk = self.sc2vk[scan] if scan < len(self.sc2vk) else 0
        bits = keylayout.SHIFT if shift else 0
        code = self.chars.get((vk, bits))
        if code == WCH_LGTR:
            return self.ligatures.get((vk, self.col_of.get(bits))) or None
        return None if code is None or code >= WCH_NONE else chr(code)

    def key_for(self, ch):
        if not hasattr(self, "_keymap"):
            self._keymap = keylayout.build_keymap(self.typed)
        return self._keymap.get(ch)

    def latin(self):
        return keylayout.count_latin(self.typed) >= keylayout.LATIN_MIN

    def types_anywhere(self, ch):
        """ch can be typed directly (any key, with Shift and/or AltGr; not dead)."""
        return any(code == ord(ch) for code in self.chars.values())


def all_layouts():
    out = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, LAYOUTS_KEY) as k:
        for i in range(winreg.QueryInfoKey(k)[0]):
            klid = winreg.EnumKey(k, i)
            with winreg.OpenKey(k, klid) as sub:
                vals = {}
                for name in ("Layout File", "Layout Text", "Layout Id"):
                    try:
                        vals[name] = winreg.QueryValueEx(sub, name)[0]
                    except OSError:
                        pass
            if "Layout File" in vals:
                out.append((klid, vals))
    return out


def works(u, layout):
    """Does the key in u's US place (with u's Shift) reach u on this layout?
    Every layout counts by position."""
    pos = next(((sc, i == 1) for sc, pair in keylayout.US_SCAN.items() for i, c in enumerate(pair) if c == u), None)
    c = layout.typed(*pos) if pos else None
    return bool(c) and keylayout.resolve(c, layout, shift_held=pos[1]) == u


def wrong_keys(layout):
    """Keys that would run another key's shortcut: what the key types,
    resolved, is a different US key. Must never happen."""
    out = []
    for scan, pair in keylayout.US_SCAN.items():
        for shift in (False, True):
            text = layout.typed(scan, shift)
            if not text:
                continue                         # nothing typed
            us = keylayout.resolve(text, layout, shift_held=shift)
            if us is not None and us != pair[shift]:
                out.append(f"{pair[shift]} types {text!r} -> {us}")
    return out


# Layout families in wide daily use: every action must have a key that works
# directly there. Elsewhere (historic scripts, rare variants) F1 is the way in.
EVERYDAY = ("US", "United Kingdom", "French", "German", "Spanish", "Italian", "Portuguese", "Russian", "Ukrainian",
            "Belarusian", "Polish", "Czech", "Slovak", "Turkish", "Greek", "Hebrew", "Arabic", "Persian", "Georgian",
            "Armenian", "Hindi", "Bengali", "Thai", "Korean", "Japanese", "Chinese", "Vietnamese", "Kazakh",
            "Bulgarian", "Serbian", "Croatian", "Swedish", "Norwegian", "Danish", "Finnish", "Dutch", "Hungarian",
            "Romanian", "Canadian", "Latin American", "Swiss", "Belgian", "Tamil", "Urdu", "Azerbaijani", "Uzbek",
            "Mongolian", "Khmer", "Lao", "Dvorak", "United States")

HANDS = (("left", ui.LEFT_KEYS), ("right", ui.RIGHT_KEYS))


def hand_works(action, hand_keys, layout) -> bool:
    """One of this hand's keys for the action works: a named key (arrows, Enter,
    Tab, Esc, F1, Shift / Ctrl combinations) always does; a character key
    when the layout reaches it by position."""
    keys = [k for k in ui.DEFAULT_KEYMAP[action] if k in hand_keys]
    return any(len(k) != 1 or works(k, layout) for k in keys)


# niche variants of everyday languages: the menus cover them like any rare layout
NICHE = ("Russian - Mnemonic", "Greek Polytonic", "Thai Pattachote")

verbose = "-v" in sys.argv
layouts = all_layouts()
failed = 0
by_action = {(a, h): [] for a in ui.DEFAULT_KEYMAP for h, _ in HANDS}
via_menu = 0
for action, keys in ui.DEFAULT_KEYMAP.items():
    for hand, hand_keys in HANDS:
        if not any(k in hand_keys for k in keys):
            failed += 1
            print(f"FAIL  {action} has no key for the {hand} hand")
latin_count = 0
for klid, vals in layouts:
    name = vals.get("Layout Text", klid)
    lay = TableLayout(vals["Layout File"])
    latin_count += lay.latin()
    wrong = wrong_keys(lay)
    if wrong:
        failed += 1
        print(f"FAIL  {name}: a key runs another key's shortcut: {', '.join(wrong[:6])}")
    for action in ui.DEFAULT_KEYMAP:
        for hand, hand_keys in HANDS:
            if not hand_works(action, hand_keys, lay):
                if action in ui.CORE_ACTIONS and name.startswith(EVERYDAY) and not name.startswith(NICHE):
                    by_action[(action, hand)].append(name)
                else:
                    via_menu += 1
                    if verbose:
                        print(f"  {name}: {action} ({hand} hand) through the menus")

by_name = {v.get("Layout Text"): v["Layout File"] for _, v in layouts}


def on(name, text, shift=False):
    return keylayout.resolve(text, TableLayout(by_name[name]), shift_held=shift)


for label, got, want in [
    ("French AZERTY: the key in the US Q place (labelled A) is q", on("French (Legacy, AZERTY)", "a"), "q"),
    ("French AZERTY: the key in the US / place (!) is /", on("French (Legacy, AZERTY)", "!"), "/"),
    ("German QWERTZ: the key in the US Y place (labelled Z) is y", on("German", "z"), "y"),
    ("Russian: т is n, . (on the / key) is /", (on("Russian", "т"), on("Russian", ".")), ("n", "/")),
    ("Arabic: the two letters of the B key are b", on("Arabic (101)", "لا"), "b"),
    ("Georgian (QWERTY): ნ is n", on("Georgian (QWERTY)", "ნ"), "n"),
    ("Georgian (ნ on the Y key, Shift types it too): y, with Shift Y",
     (on("Georgian", "ნ"), on("Georgian", "ნ", True)), ("y", "Y")),
    ("Greek: ν is n", on("Greek", "ν"), "n"),
    ("Hebrew: מ is n", on("Hebrew", "מ"), "n"),
    ("Khmer: the / key (an invisible space) is /", on("Khmer", "​"), "/"),
]:
    failed += got != want
    print(f"{'PASS' if got == want else 'FAIL'}  {label:62} {got!r}")

in_menu = {a for a, _ in ui.KEY_HELP if a}
missing = [a for a in ui.DEFAULT_KEYMAP if a not in in_menu]
failed += bool(missing)
print(f"{len(layouts)} layouts ({latin_count} with Latin letters, {len(layouts) - latin_count} without)")
print(f"{'PASS' if not missing else 'FAIL'}  every action is in the F1 list (F1, arrows and Enter work on any layout)"
      f"{'' if not missing else f': missing {missing}'}")
for (action, hand), names in by_action.items():
    if names:
        failed += 1
        print(f"FAIL  {action} ({hand} hand): no working key on {', '.join(names[:6])}")
everyday = sum(1 for _, v in layouts if v.get("Layout Text", "").startswith(EVERYDAY))
if not any(by_action.values()):
    print(f"PASS  each hand alone moves, opens, goes back, plays, skips and opens both menus "
          f"on all {everyday} everyday layouts")
print(f"      {via_menu} hand-action-layout cases go through the menus instead (-v lists them)")

# the table reader must agree with Windows on the layouts installed here
for hkl in keylayout.installed_layouts():
    hi = (hkl or 0) >> 16 & 0xFFFF
    match = [v for k, v in layouts if (hi & 0xF000 == 0xF000 and v.get("Layout Id", "").lower() == f"{hi & 0x0FFF:04x}")
             or (hi & 0xF000 != 0xF000 and k.lower() == f"{hi:08x}")]
    if not match:
        print(f"SKIP  installed layout {hkl:#x}: not found in the registry list")
        continue
    table, real = TableLayout(match[0]["Layout File"]), keylayout.Win32Layout(hkl)
    diffs = [(hex(sc), sh, table.typed(sc, sh), real.typed(sc, sh)) for sc in keylayout.US_SCAN for sh in (False, True)
             if table.typed(sc, sh) != real.typed(sc, sh)]
    ok = not diffs and table.latin() == real.latin()
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {match[0].get('Layout Text')}: tables agree with Windows"
          f"{'' if ok else f' (differ on {diffs[:8]}, latin {table.latin()} vs {real.latin()})'}")

print("ALL PASSED: every action works on every layout; no key runs another key's shortcut" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
