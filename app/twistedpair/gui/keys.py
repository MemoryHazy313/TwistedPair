"""The keymap (the terminal UI's DEFAULT_KEYMAP and keymap.toml) and Qt key
events as the same key names, so the one-handed scheme and
tools/layout_test.py keep their meaning. A printable key is named by the
US character at its place on the keyboard (keylayout.US_SCAN from the
event's scan code), as keylayout does for the terminal from the typed text:
keys follow their position on every layout. Menu is the app's menu: the
same keys walk it.
"""

import logging
import sys
import tomllib

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QMenu
from shiboken6 import isValid

from .. import config, keylayout

log = logging.getLogger(__name__)

SCAN_FROM = 0 if sys.platform == "win32" else 8     # X11 and Wayland count the same codes from 8

# The terminal UI's keymap, copied so the Qt UI does not import Textual.
DEFAULT_KEYMAP = {
    "up": ["w", "up"],
    "down": ["s", "down"],
    "back": ["a", "escape", "left", "backspace"],
    "open": ["d", "right", "enter"],
    "toggle_play": ["space"],
    "prev_track": ["q", ","],
    "next_track": ["e", "."],
    "item_menu": ["r", "m", "ctrl+down"],
    "app_menu": ["g", ";", "ctrl+up"],
    "search": ["f", "/"],
    "like_playing": ["x", "'"],
    "lyrics_view": ["c", "l"],
    "mini_player": ["tab", "p", "shift+tab", "P"],   # in and out of the mini-player (inside it Esc leaves too)
    "toggle_video": ["v", "]"],                      # the video where the cover is, on and off
    "show_keys": ["f1", "\\"],
    "toggle_hints": ["h"],
    "seek_back": ["A", "shift+left"],
    "seek_forward": ["D", "shift+right"],
    "volume_up": ["W", "shift+up"],
    "volume_down": ["S", "shift+down"],
    "quit": ["ctrl+q"],
    # no key of their own (menus and words do them); who wants one gives it in keymap.toml: undo = "ctrl+z"
    "find_anything": [],
    "undo": [],
    "redo": [],
    "visuals": [],
    "full_screen": [],
    "queue_view": [],
}
LEFT_KEYS = {"w", "s", "a", "escape", "d", "space", "q", "e", "r", "g", "f", "x", "c", "tab", "f1", "A", "D", "W", "S",
             "ctrl+q", "h", "shift+tab", "v"}
RIGHT_KEYS = {"up", "down", "left", "backspace", "right", "enter", "space", ",", ".", "m", ";", "/", "'", "l", "p", "\\",
              "shift+left", "shift+right", "shift+up", "shift+down", "ctrl+q", "ctrl+down", "ctrl+up", "h", "P", "]"}

NAMED = {
    Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right",
    Qt.Key.Key_Return: "enter", Qt.Key.Key_Enter: "enter", Qt.Key.Key_Escape: "escape",
    Qt.Key.Key_Backspace: "backspace", Qt.Key.Key_Tab: "tab", Qt.Key.Key_Backtab: "shift+tab",
    Qt.Key.Key_Space: "space", Qt.Key.Key_F1: "f1", Qt.Key.Key_PageUp: "pageup", Qt.Key.Key_PageDown: "pagedown",
    Qt.Key.Key_Home: "home", Qt.Key.Key_End: "end", Qt.Key.Key_Delete: "delete",
    **{getattr(Qt.Key, f"Key_F{n}"): f"f{n}" for n in range(2, 13)},      # free for keymap.toml: full_screen = "f11"
}
CAPS = {"escape": "Esc", "pageup": "Page Up", "pagedown": "Page Down"}
ALSO = {"esc": "escape", "return": "enter", "del": "delete"}        # what people write in keymap.toml


def as_named(key: str) -> str:
    """A key as somebody wrote it in keymap.toml, perhaps the way the screen
    shows it ("Ctrl+Z", "Esc", "Shift+A", "Page Up"), by its name here."""
    key = key.strip() or key
    if len(key) == 1:
        return key
    *held, last = [part.strip() for part in key.split("+")] if not key.endswith("+") else (key,)
    held = [h.lower() for h in held]
    if len(last) == 1 and held == ["shift"] and last.isalpha():
        return last.upper()
    last = last.lower().replace(" ", "")
    return "+".join([*held, ALSO.get(last, last)])


def load_keymap() -> dict:
    """The defaults with keymap.toml over them. A key given to an action
    there is taken from the action that had it (only one can answer to it).
    A file that cannot be read leaves the defaults: a typing mistake in it
    must not keep the app from opening."""
    keymap = {action: list(keys) for action, keys in DEFAULT_KEYMAP.items()}
    user = {}
    if config.KEYMAP_FILE.exists():
        try:
            with open(config.KEYMAP_FILE, "rb") as f:
                user = tomllib.load(f).get("keys", {})
            user = {action: [as_named(str(k)) for k in ([keys] if isinstance(keys, str) else keys)]
                    for action, keys in user.items() if action in keymap}
        except (OSError, ValueError, TypeError, AttributeError) as e:
            log.warning("keymap.toml: %s; the usual keys are used", e)
            user = {}
    taken = {k for keys in user.values() for k in keys}
    for action, keys in keymap.items():
        keymap[action] = user[action] if action in user else [k for k in keys if k not in taken]
    return keymap


def key_name(event) -> str:
    """The key of a QKeyEvent as the keymap names it, or ""."""
    key, mods = event.key(), event.modifiers()
    ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
    shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
    if key in NAMED:
        name = NAMED[key]
        if name == "shift+tab":
            return name
        if ctrl:
            return f"ctrl+{name}"
        if shift and name in ("left", "right", "up", "down"):
            return f"shift+{name}"
        return name
    pair = keylayout.US_SCAN.get(event.nativeScanCode() - SCAN_FROM)
    if pair:
        plain, shifted = pair
        if ctrl:
            return f"ctrl+{plain}"
        return shifted if shift and plain.isalpha() else plain
    text = event.text()
    if text and text.isprintable() and len(text) == 1:
        return f"ctrl+{text.lower()}" if ctrl else text
    return ""


def action_for(keymap: dict, name: str):
    if not name:
        return None
    for action, keys in keymap.items():
        if name in keys:
            return action
    return None


def hand_keys(keymap: dict, action: str, hand: str) -> list:
    own = LEFT_KEYS if hand == "left" else RIGHT_KEYS
    keys = keymap.get(action) or []
    return [k for k in keys if k in own and not k.startswith("ctrl+")] or keys[:1]


def keycap(key: str) -> str:
    """A key as the screen names it: "Esc", "Shift+Left", "Ctrl+Z"."""
    if len(key) == 1:
        return f"Shift+{key}" if key.isalpha() and key.isupper() else key.upper()
    *held, last = key.split("+") if not key.endswith("+") else (key,)
    return "+".join([h.capitalize() for h in held] + [CAPS.get(last) or last.capitalize()])


class Menu(QMenu):
    """A menu that both hands can walk: up, down, open and back are the keys
    they are everywhere (W S D A by their place, the arrows, Enter, Esc);
    open goes into a submenu or runs the entry, back leaves the submenu, or
    closes the menu. The key that opened it closes it again, or runs the
    entry set as `again`. A key held down only moves.

    popup_by_key(pos) is for a menu opened from the keyboard: its first
    entry is chosen from the start. add() and add_menu() take a reason why
    an entry cannot be used now, shown after its name.

    A menu is made each time it is opened, so it is used once: the closed
    one goes when its parent gets the next. Left on the window they would
    be styled again, all of them, with every theme that is tried."""

    def __init__(self, *args):
        super().__init__(*args)
        QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateMenu, False)    # there at once, not faded in
        self.setToolTipsVisible(False)
        self.used = False
        self.aboutToShow.connect(self.now_used)
        for old in self.parentWidget().findChildren(Menu, options=Qt.FindChildOption.FindDirectChildrenOnly) \
                if self.parentWidget() is not None and not isinstance(self.parentWidget(), Menu) else ():
            if old is not self and getattr(old, "used", False) and not old.isVisible():
                old.deleteLater()
        self.opened_by = None           # the action whose key opened it
        self.again = None               # the entry that the menu's own key runs when it is pressed again
        self._keymap = None

    @property
    def keymap(self) -> dict:
        """The window's keymap (a submenu: its menu's)."""
        if self._keymap is None:
            w = self.parentWidget()
            while w is not None and not isinstance(getattr(w, "keymap", None), dict):
                w = w.parentWidget()
            self._keymap = w.keymap if w is not None else load_keymap()
        return self._keymap

    def now_used(self) -> None:
        self.used = True

    # ---------- filling ----------

    @staticmethod
    def words(text: str, enabled: bool, why: str) -> str:
        return text if enabled or not why else f"{text}   ({why})"

    def add(self, text: str, run=None, enabled: bool = True, why: str = ""):
        """One entry. why: said in brackets while it cannot be used ("nothing to undo")."""
        action = self.addAction(self.words(text, enabled, why))
        if run is not None:
            action.triggered.connect(lambda _checked=False: run())
        action.setEnabled(bool(enabled))
        return action

    def add_menu(self, text: str, enabled: bool = True, why: str = "") -> "Menu":
        sub = self.addMenu(self.words(text, enabled, why))
        sub.menuAction().setEnabled(bool(enabled))
        return sub

    def addAction(self, *args, **more):
        """An & in a name ("Simon & Garfunkel") is a letter, not the mark of a shortcut."""
        if args and isinstance(args[0], str):
            args = (args[0].replace("&", "&&"), *args[1:])
        return super().addAction(*args, **more)

    def addMenu(self, *args):
        """Submenus take the same keys."""
        if len(args) == 1 and isinstance(args[0], str):
            sub = Menu(args[0].replace("&", "&&"), self)
            super().addMenu(sub)
            return sub
        return super().addMenu(*args)

    # ---------- keys ----------

    def popup_by_key(self, pos) -> None:
        self.popup(pos)
        self.choose_first()

    def choose_first(self) -> None:
        first = next((a for a in self.actions() if a.isEnabled() and a.isVisible() and not a.isSeparator()), None)
        if first is not None:
            self.setActiveAction(first)

    def keyPressEvent(self, event) -> None:
        name = key_name(event)
        action = action_for(self.keymap, name)
        on = self.activeAction()
        if event.isAutoRepeat() and (name in ("enter", "escape")
                                     or action in ("open", "back", "item_menu", "app_menu")):
            return
        if action in ("item_menu", "app_menu"):
            self.own_key_again(action)
            return
        if name not in ("up", "down", "left", "right", "enter", "escape"):      # those are Qt's own already
            if action in ("up", "down"):
                event = self.as_key(Qt.Key.Key_Up if action == "up" else Qt.Key.Key_Down)
            elif action == "open":
                event = self.as_key(Qt.Key.Key_Right if on is not None and on.menu() else Qt.Key.Key_Return)
            elif action == "back":
                event = self.as_key(Qt.Key.Key_Escape)
        elif name == "right" and on is not None and on.menu() is None:         # the arrows as in every list
            event = self.as_key(Qt.Key.Key_Return)
        elif name == "left" and not isinstance(self.parentWidget(), Menu):
            event = self.as_key(Qt.Key.Key_Escape)
        sub = on.menu() if on is not None else None
        super().keyPressEvent(event)        # may run an entry that asks something: this menu can be gone after it
        if not isValid(self) or not isValid(sub):
            return
        if isinstance(sub, Menu) and sub.isVisible() and (sub.activeAction() is None
                                                          or not sub.activeAction().isEnabled()):
            sub.choose_first()          # a submenu opened by key: on its first entry that can be used

    def own_key_again(self, action: str) -> None:
        top = self
        while isinstance(top.parentWidget(), Menu):
            top = top.parentWidget()
        top.close()                     # with the submenus over it
        if top.again is not None and top.again.isEnabled() and top.opened_by in (None, action):
            top.again.trigger()

    @staticmethod
    def as_key(key) -> QKeyEvent:
        return QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
