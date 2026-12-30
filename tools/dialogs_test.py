"""The cards over the window (gui/dialogs.py), the Settings page
(gui/settings.py), and the keymap with its menu (gui/keys.py): the keys of
both hands and the mouse in each, what they tell the window, the setup from
the first step to the login, and that nothing is cut at any text size.
Off screen, with a stand-in window: no daemon, no browser, no Spotify calls;
the settings folder is a temporary one.

Usage: .venv\\Scripts\\python tools\\dialogs_test.py
"""

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
HOME = tempfile.TemporaryDirectory(prefix="twistedpair-dialogs-")
os.environ["TWISTEDPAIR_HOME"] = HOME.name
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import webbrowser  # noqa: E402

opened = []
webbrowser.open = lambda *a, **k: opened.append(a[0]) or True

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QAccessible, QKeyEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QMainWindow, QMenu, QWidget  # noqa: E402
from twistedpair import config, errors  # noqa: E402
from twistedpair.gui import dialogs as d, keys, settings as st, theme  # noqa: E402

failed = 0
ID = "0123456789abcdef0123456789abcdef"
OTHER = "fedcba9876543210fedcba9876543210"
NONE, SHIFT = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier
SCAN = {"w": 0x11, "a": 0x1E, "s": 0x1F, "d": 0x20, "f": 0x21, "x": 0x2D, "r": 0x13, "g": 0x22}


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:72} {detail if not ok else ''}".rstrip())


def pump(seconds=0.03):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.002)


def press(key, w=None, held=False, mods=NONE):
    """A key press as the keyboard sends it: a letter by its place, its text of any layout."""
    w = w or QApplication.activePopupWidget() or app.focusWidget() or app.activeWindow()
    if isinstance(key, str):
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key(ord(key.upper())), mods, SCAN[key], 0, 0, key, held)
    else:
        event = QKeyEvent(QEvent.Type.KeyPress, key, mods, 0, 0, 0, " " if key == Qt.Key.Key_Space else "", held)
    app.sendEvent(w, event)
    pump()


def on_window(kind) -> list:
    """What of this kind is on the window, after what was given up is gone."""
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    return win.findChildren(kind, options=Qt.FindChildOption.FindDirectChildrenOnly)


def spoken(w) -> str:
    return QAccessible.queryAccessibleInterface(w).text(QAccessible.Text.Name)


def click(w, pos):
    QTest.mouseClick(w, Qt.MouseButton.LeftButton, NONE, pos)
    pump()


app = QApplication([])
theme.follow_focus(app)


def style(name="twistedpair", size=11):
    win.colours = theme.colours(name)
    app.setPalette(theme.palette(win.colours))
    app.setStyleSheet(theme.stylesheet(win.colours, size=size))
    pump()


class Window(QMainWindow):
    """What a card needs of the app's window."""

    def __init__(self):
        super().__init__()
        self.keymap, self.hand, self.state, self.presses = keys.load_keymap(), "right", {}, 0

    def mousePressEvent(self, event):
        self.presses += 1


win = Window()
style()
win.resize(700, 600)                            # (the off-screen display is 800 x 800)
win.show()
app.setActiveWindow(win)
pump()

# ---------- the keymap ----------

FREE = ("find_anything", "undo", "redo", "visuals", "full_screen", "queue_view")
check("the actions without a key are in the keymap", all(win.keymap[a] == [] for a in FREE))
check("an empty list has no key for either hand", all(keys.hand_keys(win.keymap, a, h) == []
                                                       for a in FREE for h in ("left", "right")))
check("no key runs an action without one", all(keys.action_for(win.keymap, k) not in FREE for ks in win.keymap.values()
                                                for k in ks) and keys.action_for(win.keymap, "") is None)
config.KEYMAP_FILE.write_text('[keys]\nundo = "ctrl+z"\nfull_screen = ["f11"]\nvisuals = "x"\nnonsense = "q"\n')
mine = keys.load_keymap()
check("keymap.toml gives them keys", mine["undo"] == ["ctrl+z"] and mine["full_screen"] == ["f11"]
      and keys.hand_keys(mine, "undo", "left") == ["ctrl+z"] and "nonsense" not in mine)
check("a key given away there no longer runs its old action", keys.action_for(mine, "x") == "visuals"
      and mine["like_playing"] == ["'"], f"{mine['like_playing']}")
check("F11 has a name", keys.key_name(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F11, NONE)) == "f11")
config.KEYMAP_FILE.write_text('[keys]\nundo = "Ctrl+Z"\nfull_screen = "F11"\nredo = "Shift+B"\n'
                              'visuals = ["Page Up", "Esc"]\n')
mine = keys.load_keymap()
check("keys can be written there as the screen shows them",
      [mine[a] for a in ("undo", "full_screen", "redo", "visuals")]
      == [["ctrl+z"], ["f11"], ["B"], ["pageup", "escape"]], f"{mine}")
check("the usual keys are named by their own names", all(keys.as_named(k) == k for ks in keys.DEFAULT_KEYMAP.values()
                                                         for k in ks))
config.KEYMAP_FILE.write_text("[keys\nundo = ")
check("a broken keymap.toml leaves the usual keys", keys.load_keymap() == {a: list(k) for a, k in
                                                                           keys.DEFAULT_KEYMAP.items()})
config.KEYMAP_FILE.unlink()
check("keys are named as on a keyboard", [keys.keycap(k) for k in ("ctrl+z", "f11", "shift+left", "A", "escape", ",")]
      == ["Ctrl+Z", "F11", "Shift+Left", "Shift+A", "Esc", ","])

# ---------- the menu ----------

ran = []


def make_menu():
    m = keys.Menu(win)
    m.add("Undo", lambda: ran.append("undo"), enabled=False, why="nothing to undo")
    m.add("Play", lambda: ran.append("play"))
    sub = m.add_menu("Go to")
    sub.add("Back", enabled=False)
    sub.add("Simon & Garfunkel", lambda: ran.append("artist"))
    m.addMenu("Old way").addAction("entry", lambda: ran.append("entry"))
    return m, sub


menu, sub = make_menu()
menu.popup_by_key(win.mapToGlobal(QPoint(50, 50)))
pump()
check("a menu opened by key starts on the first entry that can be used", menu.activeAction().text() == "Play")
check("an entry that cannot be used says why", menu.actions()[0].text() == "Undo   (nothing to undo)"
      and not menu.actions()[0].isEnabled())
check("an & in a name is shown", sub.actions()[1].text() == "Simon && Garfunkel")
press("s")
check("S goes down in a menu", menu.activeAction().text() == "Go to")
press("d")
check("D opens a submenu, on its first usable entry", sub.isVisible() and sub.activeAction() is sub.actions()[1])
press("a")
check("A leaves the submenu, the menu stays", not sub.isVisible() and menu.isVisible())
press("w")
check("W goes up", menu.activeAction().text() == "Play", menu.activeAction().text())
press("d")
check("D runs an entry and the menu closes", ran == ["play"] and not menu.isVisible(), f"{ran}")
menu, sub = make_menu()
menu.popup_by_key(win.mapToGlobal(QPoint(50, 50)))
press("a")
check("A closes a menu", not menu.isVisible())
menu.popup_by_key(win.mapToGlobal(QPoint(50, 50)))
press(Qt.Key.Key_Down)
press(Qt.Key.Key_Right)
check("the arrows do the same", sub.isVisible() and sub.activeAction() is sub.actions()[1])
press(Qt.Key.Key_Return)
check("Enter runs an entry of a submenu", ran[-1] == "artist" and not menu.isVisible(), f"{ran}")
menu.popup_by_key(win.mapToGlobal(QPoint(50, 50)))
press("g")
check("the menu key closes the menu again", not menu.isVisible())
menu.again = menu.actions()[1]
menu.popup_by_key(win.mapToGlobal(QPoint(50, 50)))
ran.clear()
press("g", held=True)
check("... held down it does nothing", menu.isVisible() and not ran)
press("s")
press("d")
press("d", held=True)
check("... nor does a held D run what it opened", sub.isVisible() and not ran)
press("g")
check("... pressed again it runs the entry set for that, from a submenu too", ran == ["play"]
      and not menu.isVisible() and not sub.isVisible(), f"{ran}")
check("addMenu(text) gives a menu with the same keys", isinstance(menu.actions()[3].menu(), keys.Menu))
seen, real_popup = [], QMenu.popup
QMenu.popup = lambda self, *a, **k: seen.append([x.text() for x in self.actions()])
menu.popup_by_key(QPoint(0, 0))
QMenu.popup = real_popup
check("popup_by_key goes through popup (gui_test records it there)", len(seen) == 1 and len(seen[0]) == 4)

old = len(on_window(keys.Menu))
for _ in range(5):
    menu, sub = make_menu()
    menu.popup_by_key(win.mapToGlobal(QPoint(50, 50)))
    pump()
    menu.close()
    pump()
now = len(on_window(keys.Menu))
check("closed menus do not pile up on the window", now <= old, f"{old} {now}")

# ---------- a question, a text ----------


def run_card(make, *steps):
    """Runs a card's ask() with these steps done while it is open."""
    at = [80]
    for step in steps:
        QTimer.singleShot(at[0], step)
        at[0] += 120
    return make()


def card():
    return app.activeWindow()


ASK = ("Remove the playlist Metal?", "It leaves your library. Undo brings it back.", "remove Metal", "keep it")
looks = {}


def look():
    c = card()
    looks.update(on=c.focusWidget().text(), frameless=bool(c.windowFlags() & Qt.WindowType.FramelessWindowHint),
                 off=(c.frameGeometry().center() - win.frameGeometry().center()).manhattanLength())


check("Enter on a question keeps the thing", run_card(lambda: d.QuestionCard.ask(win, *ASK), look,
                                                      lambda: press(Qt.Key.Key_Return)) is False)
check("the cursor starts on the harmless answer; the card is flat and centred", looks["on"] == "keep it"
      and looks["frameless"] and looks["off"] <= 2, f"{looks}")
check("Down and Enter say yes", run_card(lambda: d.QuestionCard.ask(win, *ASK), lambda: press(Qt.Key.Key_Down),
                                         lambda: press(Qt.Key.Key_Return)) is True)
check("the left hand alone says yes too", run_card(lambda: d.QuestionCard.ask(win, *ASK), lambda: press("s"),
                                                   lambda: press("d")) is True)
check("Tab walks the answers", run_card(lambda: d.QuestionCard.ask(win, *ASK), lambda: QTest.keyClick(
    card().focusWidget(), Qt.Key.Key_Tab), lambda: press(Qt.Key.Key_Return)) is True)
check("an Enter still held down answers nothing", run_card(
    lambda: d.QuestionCard.ask(win, *ASK), lambda: press(Qt.Key.Key_Down), lambda: press(Qt.Key.Key_Return, held=True),
    lambda: press(Qt.Key.Key_Escape)) is False)
win.presses = 0
handle = win.windowHandle()
check("a click beside it closes it as no", run_card(lambda: d.QuestionCard.ask(win, *ASK), lambda: QTest.mouseClick(
    handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))) is False)
pump()
check("... and the window behind does not get that click", win.presses == 0, f"{win.presses}")
QTest.mouseClick(handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))
pump()
check("... but it gets the next one", win.presses == 1, f"{win.presses}")
moved = {}


def move_window():
    win.move(win.x() + 40, win.y() + 30)
    pump(0.05)
    moved["off"] = (card().frameGeometry().center() - win.frameGeometry().center()).manhattanLength()


run_card(lambda: d.QuestionCard.ask(win, *ASK), move_window, lambda: press(Qt.Key.Key_Escape))
check("the card follows its window", moved["off"] <= 2, f"{moved}")
win.move(0, 0)

names = {}
LONG = "SexualHarassmentInTheWorkPlaceAndOtherVeryLongWordsWithoutASpaceInThem"


def look_long():
    c = card()
    names.update(title=c.title.heightForWidth(c.title.width()) <= c.title.height()
                 and c.title.width() >= c.title.minimumSizeHint().width(),
                 word=c.yes.geometry().right() <= c.contentsRect().right() - c.letters(2), said=spoken(c.yes))


run_card(lambda: d.QuestionCard.ask(win, f"Remove {LONG}?", "", f"remove {LONG}", "keep it"), look_long,
         lambda: press(Qt.Key.Key_Escape))
check("a name of one endless word is wrapped, its answer stays inside the card", names["title"] and names["word"]
      and names["said"] == f"remove {LONG}", f"{names}")
answer = []
QTimer.singleShot(80, lambda: answer.append(card()))
QTimer.singleShot(160, win.close)
check("closing the window with a question open answers no", d.QuestionCard.ask(win, *ASK) is False and len(answer) == 1)
win.show()
app.setActiveWindow(win)
pump()
check("used cards do not pile up on the window", not on_window(d.WindowCard), f"{on_window(d.WindowCard)}")
under, over = d.AskCard(win, "Rename", "Its name", "Metal"), d.QuestionCard(win, *ASK)
under.show()
over.show()
pump()
over.close()
pump()
check("a card under another one has the keys again", app.activeWindow() is under, f"{app.activeWindow()}")
under.close()

check("a text is given back without the spaces around it", run_card(
    lambda: d.AskCard.ask(win, "New playlist", "Its name"), lambda: QTest.keyClicks(card().box, " Night was "),
    lambda: press(Qt.Key.Key_Return)) == "Night was")
check("Esc gives None", run_card(lambda: d.AskCard.ask(win, "Rename", "Its name", "Metal"),
                                 lambda: press(Qt.Key.Key_Escape)) is None)
ask = d.AskCard(win, "Rename", "Its name", "Metal")
ask.show()
pump()
check("the old text is chosen, ready to be typed over", ask.box.hasFocus() and ask.box.selectedText() == "Metal")
ask.box.setText("")
press(Qt.Key.Key_Return)
check("an empty text is not taken, and it says so", ask.isVisible() and ask.message.isVisible()
      and ask.message.text() == "Nothing is typed yet.")
ask.box.setText("Metal, but new")
QTest.mouseClick(handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))
pump()
check("a click beside it does not lose what was typed", ask.isVisible())
press(Qt.Key.Key_Down)
press(Qt.Key.Key_Down)
press(Qt.Key.Key_Return)
check("Down reaches cancel", not ask.isVisible() and ask.value is None)
check("a screen reader hears what is asked", spoken(ask.box) == "Its name" and spoken(ask) == "Rename")

# ---------- choices, messages ----------

LAYOUTS = [("framed", "Framed", "sidebar, the list, the lyrics on the right"),
           ("desktop", "Desktop", "sidebar, the list, the big cover and the lyrics on the right"),
           ("classic", "Classic", "sidebar and the list; no lyrics")]
tried = []
check("a choice: Down and Enter", run_card(
    lambda: d.ChoiceCard.ask(win, "Layout", LAYOUTS, "desktop"), lambda: press(Qt.Key.Key_Down),
    lambda: press(Qt.Key.Key_Return)) == "classic")
check("Esc on a choice gives None, and what was tried is put back", run_card(
    lambda: d.ChoiceCard.ask(win, "Layout", LAYOUTS, "desktop", tried.append), lambda: press("s"), lambda: pump(0.2),
    lambda: press(Qt.Key.Key_Escape)) is None and tried == ["classic", "desktop"], f"{tried}")
tried.clear()
c = d.ChoiceCard(win, "Layout", LAYOUTS, "desktop", tried.append)
c.show()
pump()
check("the choice in use is under the cursor and marked", c.key() == "desktop" and c.list.item(1, 2).text() == "now"
      and c.list.hasFocus())
at = c.list.visualItemRect(c.list.item(0, 0)).center()
click(c.list.viewport(), at)
check("with a preview a click tries a line", c.isVisible() and tried == ["framed"], f"{tried}")
QTest.mouseClick(handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))
pump()
check("... a click beside the card puts the old one back", not c.isVisible() and c.value is None
      and tried == ["framed", "desktop"], f"{tried} {c.value}")
for word, value, after in (("yes", "framed", ["framed"]), ("no", None, ["framed", "desktop"])):
    tried.clear()
    c = d.ChoiceCard(win, "Layout", LAYOUTS, "desktop", tried.append)
    c.show()
    pump()
    click(c.list.viewport(), at)
    w = getattr(c, word)
    click(w, w.rect().center())
    check(f"... the word '{w.text()}' does what it says", not c.isVisible() and c.value == value and tried == after,
          f"{tried} {c.value}")
tried.clear()
c = d.ChoiceCard(win, "Layout", LAYOUTS, "desktop", tried.append)
c.show()
pump()
click(c.list.viewport(), at)
click(c.list.viewport(), at)
check("... and a second one keeps it", not c.isVisible() and c.value == "framed" and tried == ["framed"], f"{tried}")
c = d.ChoiceCard(win, "Layout", LAYOUTS, "desktop")
c.show()
pump()
click(c.list.viewport(), at)
check("without a preview one click chooses", not c.isVisible() and c.value == "framed")

m = d.MessagesCard(win, [("21:04", "Added Night Drive to classy", ""), (0, "Spotify did not answer.", "error")])
m.show()
pump()
check("the messages: time, words, trouble in bold and in words for a reader", m.list.rowCount() == 2
      and len(m.list.item(1, 0).text()) == 5 and m.list.item(1, 1).data(d.KIND) == "bad"
      and m.list.item(1, 0).data(d.SPOKEN).startswith("trouble, Spotify did not answer."))
press(Qt.Key.Key_Down)
press(Qt.Key.Key_Return)
check("Enter copies the line", app.clipboard().text() == "Spotify did not answer." and "Copied" in m.foot.text())
click(m.no, m.no.rect().center())
check("the word close closes", not m.isVisible() and m.no.text() == "close")
m = d.MessagesCard(win, [])
m.show()
pump()
press(Qt.Key.Key_Escape)
check("no messages: a sentence, and Esc closes", m.none.text() == "Nothing was said yet." and not m.isVisible())

# ---------- the key list ----------

NOTE = "Several songs: Ctrl or Shift and a click, or Select songs in the item menu. They can be dragged to a playlist."
HELP = [(None, "Hot keys"), ("up", "move up"), ("down", "move down"), ("back", "back; closes menus, ends a selection"),
        ("open", "open, or play the selected song"), ("toggle_play", "play or pause"),
        ("item_menu", "item menu: actions for the selected row, or the playing song"),
        ("mini_player", "the mini-player, a small window on top; again: back"), ("volume_up", "louder"),
        ("volume_down", "quieter"), (None, "Without a key"), ("undo", "take back the last change"), (None, NOTE)]


def cut(c) -> list:
    """Every text on the card that has less room than it needs."""
    bad = []
    rows = c.table
    for row in range(rows.rowCount()):
        for col in range(1 if rows.is_head(row) else 3):
            item, width = rows.item(row, col), rows.cell_width(row, col)
            layout, high = d.wrapped(item.text(), rows.bold(), width)
            wide = max((layout.lineAt(i).naturalTextWidth() for i in range(layout.lineCount())), default=0)
            if high > rows.rowHeight(row) or wide > width + 1:
                bad.append(item.text())
    room = c.contentsRect()
    for lab in c.findChildren(QLabel):
        if lab.isVisible() and (lab.height() < lab.heightForWidth(lab.width()) or not room.contains(lab.geometry())):
            bad.append(lab.text())
    return bad


for size in (9, 11, 16, 18):
    style(size=size)
    k = d.KeysDialog(win, win.keymap, HELP)
    k.resize(760, 560)
    k.show()
    pump()
    across = sum(k.table.columnWidth(i) for i in range(3))
    check(f"key list, 760 x 560, text size {size}: nothing is cut", not cut(k) and k.size().width() == 760
          and across <= k.table.viewport().width(), f"{cut(k)} {across} {k.table.viewport().width()} {k.size()}")
    k.close()
style()
ran = []
k = d.KeysDialog(win, win.keymap, HELP)
k.run.connect(ran.append)
k.show()
pump()
check("a row per action, both hands, headings over the whole width", k.table.item(1, 0).text() == "W"
      and k.table.item(1, 1).text() == "Up" and k.table.columnSpan(0, 0) == 3 and k.actions[1] == "up")
check("the notes stand under the lines, whole", k.table.item(12, 0).text() == NOTE and k.table.columnSpan(12, 0) == 3)
check("the list has the keys, and a reader hears a line", k.table.hasFocus()
      and k.table.item(1, 0).data(d.SPOKEN) == "move up: W or Up")
shot = k.table.viewport().grab().toImage()
bar = win.colours.accent
mid = k.table.visualItemRect(k.table.item(1, 0)).center().y()
check("the cursor's line has the accent bar", shot.pixelColor(1, mid).name() == bar, shot.pixelColor(1, mid).name())
press("f")
check("F goes to the filter", k.box.hasFocus())
check("the filter's bar in the list goes while typing", k.table.viewport().grab().toImage().pixelColor(1, mid).name()
      != bar)
QTest.keyClicks(k.box, "lou")
shown = [k.table.item(r, 2).text() for r in k.table.lines()]
check("the filter leaves the lines with these letters", shown == ["louder"] and k.table.isRowHidden(10), f"{shown}")
press(Qt.Key.Key_Return)
check("Enter in the filter goes to the list", k.table.hasFocus() and k.isVisible())
press(Qt.Key.Key_Return)
check("Enter runs the line", ran == ["volume_up"] and not k.isVisible(), f"{ran}")
k = d.KeysDialog(win, win.keymap, HELP)
k.show()
pump()
k.box.setText("zebra")
check("a filter without a match says so", k.none.isVisible() and k.table.currentRow() == -1)
k.resize(k.width(), k.lines(16))
pump()
k.box.setText("quieter")
k.box.setText("")
pump()
rect = k.table.visualItemRect(k.table.currentItem())
check("the filter gone, the line it found is still in view", k.table.item(k.table.currentRow(), 2).text() == "quieter"
      and k.table.viewport().rect().contains(rect), f"{rect} {k.table.viewport().rect()}")
press(Qt.Key.Key_End)
check("End goes to the last line, past headings and notes", k.table.currentRow() == 11 and not k.none.isVisible())
press("s")
check("Down from the last goes round to the first", k.table.currentRow() == 1)
QTest.mouseClick(handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))
pump()
check("a click beside it closes it, nothing run", not k.isVisible() and ran == ["volume_up"])
k = d.KeysDialog(win, win.keymap, HELP)
k.show()
pump()
click(k.no, k.no.rect().center())
check("the word close does too", not k.isVisible() and k.no.text() == "close")

# ---------- the theme picker ----------

names, seen = list(theme.all_themes()), []
tp = d.ThemePicker(win, names, "twistedpair", ["mt-aether"])
tp.preview.connect(seen.append)
tp.show()
pump()
check("the picker's list has the keys; its filter just says filter", tp.list.hasFocus()
      and tp.box.placeholderText() == "filter the themes")
fav = tp.list.item(1)
check("a reader hears a theme's name and that it is a favourite", fav.data(d.SPOKEN) == "aether, favourite"
      and tp.list.currentItem().data(d.SPOKEN) == "TwistedPair, in use", fav.data(d.SPOKEN))
press("s")
press(Qt.Key.Key_Escape)
pump(0.2)
check("Esc right after a step previews nothing", not seen and tp.result() == 0)
style(size=18)
tp = d.ThemePicker(win, names, "mt-paper", [])
tp.show()
pump()
off = tp.list.visualItemRect(tp.list.currentItem()).center().y() - tp.list.viewport().height() / 2
check("it opens with the theme in use in the middle, at large text too", abs(off) < tp.delegate.row_h() * 1.2, f"{off}")
press(Qt.Key.Key_Escape)
style()
tp = d.ThemePicker(win, names, "twistedpair", ["mt-aether"])
tp.show()
pump()
heights = [tp.list.visualItemRect(tp.list.item(tp.list.currentRow())).height()]
style(size=17)
pump(0.1)
heights.append(tp.list.visualItemRect(tp.list.item(tp.list.currentRow())).height())
check("its rows grow with the text, also while it is open", heights[1] >= heights[0] * 1.4
      and tp.width() > 600, f"{heights} {tp.width()}")
QTest.mouseClick(handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))
pump()
check("a click beside it puts the old one back", tp.result() == 0 and tp.chosen is None, f"{tp.result()}")
style()
for how in ("keep it", "put the old one back", "beside", "closed"):
    tp, seen = d.ThemePicker(win, names, "twistedpair", []), []
    tp.preview.connect(seen.append)
    tp.show()
    pump()
    press("s")
    press("s")
    pump(0.2)
    word = {"keep it": tp.yes, "put the old one back": tp.no}.get(how)
    if word is not None:
        click(word, word.rect().center())
    elif how == "beside":
        QTest.mouseClick(handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))
        pump()
    else:
        tp.close()
    kept = how == "keep it"
    check(f"a theme tried, then {how}: it is {'kept' if kept else 'not kept'}", not tp.isVisible() and len(seen) == 1
          and (tp.result(), tp.chosen) == ((1, seen[0]) if kept else (0, None))
          and (word is None or word.text() == how), f"{tp.result()} {tp.chosen} {seen}")

# ---------- the keys the cards name are the ones of the hand in use ----------
for hand, take, leave, move, box in (("left", "D", "Esc", "W and S", "Tab, then D"),
                                     ("right", "Enter", "Esc or Left", "Up and Down", "Enter")):
    win.hand = hand
    cards = [d.ThemePicker(win, names, "twistedpair", []), d.ChoiceCard(win, "Layout", LAYOUTS, "desktop", print),
             d.KeysDialog(win, win.keymap, HELP), d.MessagesCard(win, [("21:04", "Added", "")]),
             d.QuestionCard(win, *ASK), d.AskCard(win, "New playlist", "Its name")]
    tp, c, k, m, q, a = cards
    check(f"{hand} hand: every card names its keys", [x.yes.key for x in (tp, c)] == [take] * 2
          and [x.no.key for x in (tp, c, k, m, q)] == [leave] * 5 and tp.foot.text().startswith(f"{move} try")
          and k.foot.text().startswith(f"{take} or") and m.foot.text().startswith(f"{take} or") and a.yes.key == box,
          f"{[x.no.key for x in (tp, c, k, m, q)]} {tp.foot.text()} {k.foot.text()} {a.yes.key}")
    for x in cards:
        x.deleteLater()
win.hand = "left"
check("the left hand alone makes a playlist: Tab, then D", run_card(
    lambda: d.AskCard.ask(win, "New playlist", "Its name"), lambda: QTest.keyClicks(card().box, "dawn"),
    lambda: QTest.keyClick(card().box, Qt.Key.Key_Tab), lambda: press("d")) == "dawn")
win.hand = "right"

# ---------- the setup ----------


def words(c) -> list:
    return [w.text() for w in c.words.values() if w.isVisibleTo(c)]


app.clipboard().setText("a song name")
s = d.SetupDialog(win)
asked, came_in = [], []
s.submitted.connect(asked.append)
s.logged_in.connect(lambda: came_in.append(True))
s.show()
pump()
check("a first run opens on step 1 of 3 and says Premium is needed", s.step_label.text() == "step 1 of 3"
      and s.premium.text() == "Playing needs Spotify Premium." and s.premium.isVisible() and not s.box.isVisible())
check("step 1 has only its own words", sorted(words(s)) == sorted(
    ["open Spotify's dashboard", "copy the redirect address", "done, next step", "later"]), f"{words(s)}")
press(Qt.Key.Key_Return)
check("Enter opens the dashboard", opened == [d.DASHBOARD_URL], f"{opened}")
press("s")
press("d")
check("the redirect address is copied, and it says so", app.clipboard().text() == d.REDIRECT_URI
      and s.status.isVisible() and s.status.text().startswith("Copied") and s.step == 1)
press("s")
press(Qt.Key.Key_Return)
check("step 2 asks for the Client ID", s.step == 2 and s.box.hasFocus() and s.step_label.text() == "step 2 of 3")
QTest.keyClicks(s.box, "not-an-id")
press(Qt.Key.Key_Return)
check("a wrong one is refused in words", "32 letters" in s.status.text() and not asked, s.status.text())
s.box.clear()
s.seen_clip = f"  Client ID: {ID}\n"            # as if it had been there before: this one is pasted by hand
app.clipboard().blockSignals(True)
app.clipboard().setText(s.seen_clip)
app.clipboard().blockSignals(False)
s.box.paste()
pump()
check("pasting counts as pressing, also with words around the ID", asked == [ID] and s.step == 3, f"{asked}")
check("the card waits, and opens no browser for the login itself", s.waiting and len(opened) == 1
      and "browser" in s.status.text() and s.words["login"].text() == "open Spotify's page again")
s.follow({"logged_in": False, "login_error": None})
for _ in range(s.HELP_AFTER - 1):
    s.wait_on()
check("no help before 25 seconds", not s.help.isVisible())
s.wait_on()
check("after 25 seconds it says what may be wrong, with the address to copy", s.help.isVisible()
      and d.REDIRECT_URI in s.help.text() and "copy the redirect address" in words(s))
s.follow({"logged_in": False, "login_error": errors.say("login_cancelled")})
check("a refused login shows its reason in the place of the waiting", not s.waiting
      and s.status.text() == errors.say("login_cancelled") and s.words["login"].text() == "log in"
      and not s.help.isVisible(), s.status.text())
press(Qt.Key.Key_Return)
check("log in tries again", asked == [ID, ID] and s.waiting)
s.follow({"logged_in": False, "login_error": errors.say("login_cancelled")})     # from before that try
check("news from before the new try does not end it", s.waiting)
s.follow({"logged_in": False, "login_error": None})
s.follow({"logged_in": False, "login_error": errors.say("login_cancelled")})
check("the same refusal twice is shown twice", not s.waiting)
s.words["login"].click()
s.words["login"].click()
check("a double press opens Spotify's page once", asked == [ID] * 3 and s.waiting, f"{asked}")
QTest.mouseClick(handle, Qt.MouseButton.LeftButton, NONE, QPoint(5, 5))
pump()
check("a click beside it does not close the setup", s.isVisible())
s.follow({"logged_in": True})
check("it closes by itself once logged in", not s.isVisible() and came_in == [True])
check("a closed card watches nothing any more", not s.watch.isActive() and not s.tick.isActive())

app.clipboard().setText(ID)
s = d.SetupDialog(win)
asked = []
s.submitted.connect(asked.append)
s.show()
pump()
check("a Client ID already on the clipboard is taken, and it says so", s.box.text() == ID and s.step == 2
      and "clipboard" in s.status.text() and not asked and s.words["go"].hasFocus())
press(Qt.Key.Key_Return)
check("... one Enter goes on with it", asked == [ID] and s.step == 3)
app.clipboard().setText(OTHER)
pump()
check("the client secret copied after it (it looks the same) is not taken for one", asked == [ID] and s.cid == ID, f"{asked}")
check("...and it says how to take another one", "start over" in s.status.text(), s.status.text())
s.status.setText("The login could not start. No connection")
s.wait_on()
check("a reason the window wrote there ends the waiting", not s.waiting and "Press log in" in s.status.text())
s.words["over"].click()
check("start over goes back to step 1", s.step == 1 and s.box.text() == "" and s.cid == "")
pump(0.8)
check("... and does not take the old ID off the clipboard by itself", s.step == 1 and len(asked) == 1)
app.clipboard().setText(OTHER)
pump()
check("... but copied once more it is taken", asked == [ID, OTHER], f"{asked}")
s.follow({"logged_in": False, "login_error": None})
for _ in range(2):                              # the same refusal after a second try is an answer again
    s.asked_at = -99
    s.log_in()
    s.follow({"logged_in": False, "login_error": None})
    s.follow({"logged_in": False, "login_error": errors.say("client_id")})
    s.follow({"logged_in": False, "login_error": errors.say("client_id")})
check("an ID that Spotify refuses twice does not leave the card waiting", not s.waiting
      and s.status.objectName() == "card-bad", s.status.text())
app.clipboard().setText("something else")
pump()
n_ = len(asked)
RIGHT, SUM = "00112233445566778899aabbccddeeff", "ffeeddccbbaa99887766554433221100"
s.asked_at = -99
s.log_in()
s.follow({"logged_in": False, "login_error": None})
s.failed("access_denied")
app.clipboard().setText(SUM)
pump()
check("after Cancel a checksum that is copied does not take the ID's place", SUM not in asked, f"{asked[n_:]}")
check("...and the card says how to take another one", "start over" in s.status.text(), s.status.text())
s.asked_at = -99
s.log_in()
app.clipboard().setText(RIGHT)                          # copied while the card still waits for the wrong one
pump()
check("the hint about another ID is whole", s.status.height() >= s.status.heightForWidth(s.status.width()) - 1,
      f"{s.status.height()} {s.status.heightForWidth(s.status.width())}")
s.failed(errors.say("client_id"))
pump()
check("when Spotify refuses the ID, the one copied meanwhile is tried", asked[-1] == RIGHT and s.cid == RIGHT, f"{asked[n_:]}")
press(Qt.Key.Key_Escape)
check("Esc is later", not s.isVisible())

win.state = {"logged_in": False, "login_error": errors.say("login")}
s = d.SetupDialog(win, ID, step="login")
asked, came_in = [], []
s.submitted.connect(asked.append)
s.logged_in.connect(lambda: came_in.append(True))
s.show()
pump()
check("a login that ran out shows only the last step", s.text.text() == "Spotify wants you to log in again."
      and not s.step_label.isVisible() and not s.premium.isVisible() and not s.status.isVisible()
      and sorted(words(s)) == ["later", "log in", "start over"], f"{words(s)} {s.status.text()}")
press(Qt.Key.Key_Return)
s.follow({"logged_in": False, "login_error": errors.say("login")})
check("... that the old login ended is no answer to the new try", asked == [ID] and s.waiting)
app.clipboard().setText("f" * 32)
pump()
check("... and a checksum copied meanwhile does not take the ID's place", asked == [ID] and s.cid == ID, f"{asked}")
s.follow({"logged_in": True})
check("... and it closes when the login worked", came_in == [True] and not s.isVisible())
win.state = {"logged_in": True}
s = d.SetupDialog(win, ID)
s.show()
pump()
s.follow({"logged_in": True})
check("set up again while logged in stays open", s.isVisible() and s.step == 3)
s.log_in()
s.follow({"logged_in": True})
still = s.isVisible()
s.follow({"logged_in": True, "login_at": 5})
check("... until a login finished after it was asked for", still and not s.isVisible())
win.state = {}
check("no step without a Client ID can be the last one", d.SetupDialog(win, "", step="login").step in (1, 2))

# ---------- words, columns and the x, at every text size ----------
wrong = []
for size in (9, 11, 14, 18):
    style(size=size)
    for width in (560, 760, 1000):
        win.resize(width, 700)
        k = d.KeysDialog(win, win.keymap, [(None, "Play"), ("next_track", "next song")])
        k.show()
        pump()
        k.box.setText("ne")
        fm = k.names.fontMetrics()
        for i, name in enumerate(k.names.names):
            room = k.table.columnWidth(i) - (k.table.pad() if i == 0 else 0)
            if fm.horizontalAdvance(name) + fm.horizontalAdvance("0") > room:
                wrong.append((size, width, name, room))
        mark = k.box.mark
        if not mark.isVisible() or min(mark.width(), mark.height()) < max(24, k.box.fontMetrics().height()) \
                or not k.box.rect().contains(mark.geometry()) or spoken(mark) != "clear":
            wrong.append((size, width, "the x", mark.geometry().getRect(), k.box.rect().getRect()))
        QTest.mouseClick(mark, Qt.MouseButton.LeftButton)
        if k.box.text() or mark.isVisible():
            wrong.append((size, width, "the x does not empty"))
        k.close()
        c = d.ChoiceCard(win, "Movement", st.MOTIONS, "windows")
        c.show()
        pump()
        for row in range(c.list.rowCount()):        # the words of a column end before the next one begins
            line = d.wrapped(c.list.item(row, 1).text(), c.list.bold(), c.list.cell_width(row, 1))[0]
            wide = max(line.lineAt(n).naturalTextWidth() for n in range(line.lineCount()))
            if wide + fm.horizontalAdvance("0") > c.list.columnWidth(1):
                wrong.append((size, width, c.list.item(row, 1).text()))
        c.close()
style()
win.resize(700, 600)
check("the names stand over their own columns, columns keep apart, the x is a target with a name", not wrong,
      f"{wrong[:3]}")

# ---------- the Settings page ----------

def layout_shown(p):
    return p.controls["layout"].currentData()


changes, signals = [], []
page = st.SettingsPage({})
win.setCentralWidget(page)
page.changed.connect(lambda k, v: changes.append((k, v)))
page.pick_theme.connect(lambda: signals.append("theme"))
page.setup_again.connect(lambda: signals.append("setup"))
page.log_out.connect(lambda: signals.append("out"))
CFG = {"theme": "twistedpair", "layout": "desktop", "client_id": ID, "volume_step": 5, "device_name": "TwistedPair"}
page.show_settings(CFG)
page.show_account({"logged_in": True, "user": {"name": "Sam Reader"}})
app.setActiveWindow(win)
pump()
check("showing the settings changes none", not changes, f"{changes}")
from twistedpair.gui.panes import LAYOUTS as LAYOUTS_  # noqa: E402
KEYS = {"layout", "text_size", "picture_size", "show_sidebar", "side_playlists", "show_lyrics", "bar_lyric", "show_hints", "on_top",
        "motion", "mini_lyrics", "device_name", "volume_step", "media_keys", "notify_song_change", "start_with_windows",
        "browser", "with_podcasts", "with_audiobooks", "with_credits", "with_mixes"}
offered = [page.controls["layout"].itemData(i) for i in range(len(page.controls["layout"].choices))]
check("Settings offers every layout there is, Stage and Panes too", offered == [k for k, _n, _w in LAYOUTS_] and {"stage", "panes"} <= set(offered), offered)
check("every setting has its control", set(page.controls) == KEYS, f"{set(page.controls) ^ KEYS}")
page.show_settings({**CFG, "volume_step": "five", "text_size": "big", "layout": 3, "browser": None, "theme": None})
check("settings that make no sense show the usual ones", page.controls["volume_step"].value() == 5
      and page.controls["text_size"].value() == theme.DEFAULT_SIZE and layout_shown(page) == "desktop" and not changes)
page.show_settings(CFG)
on = {k for k, w in page.controls.items() if isinstance(w, st.Switch) and w.isChecked()}
check("what was never set shows its default", {"side_playlists", "show_sidebar", "media_keys"} <= on
      and not on & st.OFF_AT_FIRST and page.controls["motion"].currentData() == "windows"
      and page.controls["text_size"].value() == theme.DEFAULT_SIZE)
page.focus_main()
walk = []
for _ in range(len(page.stops())):
    walk.append(app.focusWidget())
    page.move(1)
check("Down reaches every control and every word once, then the first again", walk == page.stops()
      and app.focusWidget() is walk[0] and len(walk) == len(KEYS) + 3, f"{len(walk)}")  # + theme, log out, set up again
page.step_focus(-1)
check("Shift+Tab goes back", app.focusWidget() is walk[-1])
page.step_focus(1)
marked = [r.name for r in page.rows if isinstance(r, st.Row) and r.on]
check("exactly the line with the keys is marked", marked == ["Theme"], f"{marked}")
before, rects = page.body.grab().toImage(), [(r.name_rect, r.note_rect, r.controls[0].geometry()) for r in page.rows
                                             if isinstance(r, st.Row)]
page.move(1)
after = page.body.grab().toImage()
check("moving changes what is seen", before != after)
check("no line's place moves when one is marked", rects == [
    (r.name_rect, r.note_rect, r.controls[0].geometry()) for r in page.rows if isinstance(r, st.Row)])
page.controls["show_hints"].setFocus()
page.open_current()
pump()
check("Enter flips a switch", changes == [("show_hints", False)], f"{changes}")
click(page.controls["on_top"], QPoint(4, 8))
click(page.body, page.rows[9].name_rect.topLeft() + QPoint(30, 8))
check("a click on the switch or on the name flips it", changes[1] == ("on_top", True) and changes[2][0] == "show_hints",
      f"{changes}")
changes.clear()
page.show_settings(CFG)
page.theme_value.setFocus()
page.open_current()
page.log_out_word.setFocus()
pump()
page.open_current()
pump()
check("Enter presses the words: theme, log out", signals == ["theme", "out"], f"{signals}")
line_ = next(r for r in page.rows if isinstance(r, st.Row) and r.name == "Lyric line")
check("the lyric line's note says when it shows", line_.note == "in the bar, panel hidden", line_.note)
check("the account says who is logged in", page.account.note == "logged in as Sam Reader"
      and not page.log_in_word.isVisible())
page.show_account({"logged_in": False})
check("logged out: log in takes the place, and the keys", page.log_in_word.isVisible()
      and page.log_in_word.hasFocus() and page.account.note == "nobody is logged in")
page.open_current()
pump()
check("log in asks for the setup", signals[-1] == "setup")

def with_card(w, *steps):
    """Enter on this control, and these steps on the card it opens."""
    w.setFocus()
    page.open_current()
    for i, step in enumerate(steps):
        QTimer.singleShot(100 + 120 * i, step)
    pump(0.1 + 0.12 * len(steps) + 0.05)


def follow_changes(k, v):
    CFG[k] = v                                  # as the window does: kept, then shown again
    page.show_settings(CFG)


def note(key):
    def step():
        looks[key] = (type(card()).__name__, list(changes))
    return step


page.changed.connect(follow_changes)
rest = lambda: pump(0.2)  # noqa: E731
layout, size_of, browser = (page.controls[k] for k in ("layout", "text_size", "browser"))
with_card(layout, lambda: press("s"), rest, note("layout"), lambda: press(Qt.Key.Key_Escape))
check("the layouts open on a card, the one under the cursor tried", looks["layout"]
      == ("ChoiceCard", [("layout", "stage")]), f"{looks['layout']}")
check("Esc puts the old one back", changes[-1] == ("layout", "desktop") and layout.hasFocus()
      and layout.currentData() == "desktop", f"{changes}")
changes.clear()
with_card(size_of, lambda: press("s"), lambda: press("s"), rest, note("size"), lambda: press(Qt.Key.Key_Escape))
check("the text size is tried live", looks["size"][1][-1] == ("text_size", 13), f"{looks['size']}")
check("Esc goes back to a size never chosen, not to a number", changes[-1] == ("text_size", None), f"{changes}")
with_card(size_of, lambda: press("s"), rest, lambda: (press("w"), press(Qt.Key.Key_Return)))
check("Enter back on the old one, at once, puts that back too", changes[-1] == ("text_size", None), f"{changes}")
with_card(size_of, lambda: press("s"), lambda: press(Qt.Key.Key_Return))
check("Enter keeps one", changes[-1] == ("text_size", 12) and page.usual.isEnabled(), f"{changes}")
page.step_focus(1)
page.open_current()
pump()
check("as usual takes it back and steps aside", changes[-1] == ("text_size", None) and not page.usual.isEnabled()
      and size_of.hasFocus() and size_of.value() == theme.DEFAULT_SIZE)
changes.clear()
w = page.controls["volume_step"]
app.sendEvent(w, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, NONE))
QTest.wheelEvent(win.windowHandle(), w.mapTo(win, QPoint(5, 5)).toPointF(), QPoint(0, 120))
check("neither an arrow nor the wheel over a number changes it", w.value() == 5 and not changes, f"{changes}")

exe = Path(HOME.name) / "brave.exe"
exe.write_bytes(b"")
with_card(browser, lambda: card().box.setText("D:/nowhere/brave.exe"), lambda: press(Qt.Key.Key_Return),
          lambda: looks.update(
              wrong=(card().message.isVisible(), card().message.text().replace("\u200b", ""), list(changes))),
          lambda: card().box.setText(f'"{exe}"'), lambda: press(Qt.Key.Key_Return))
check("a browser path without a file is refused, under the box", looks["wrong"]
      == (True, "There is no file at D:/nowhere/brave.exe.", []), f"{looks['wrong']}")
check("a path that exists is taken, quotes and all", changes == [("browser", str(exe))]
      and browser.text() == "brave.exe", f"{changes}")
exe.unlink()
page.show_settings(CFG)
check("a browser that is gone is said under its line, and to a screen reader", page.browser_row.wrong_rect.height() > 8
      and "There is no file" in page.browser_row.wrong and "There is no file" in browser.accessibleDescription())
check("only Brave or Chrome will do", "not brave.exe" in page.no_browser(sys.executable)
      and page.no_browser("") == "", page.no_browser(sys.executable))
with_card(page.controls["device_name"], lambda: card().box.setText("Desk"), lambda: press(Qt.Key.Key_Return))
check("the device name is asked for on a card", changes[-1] == ("device_name", "Desk")
      and page.controls["device_name"].text() == "Desk" and page.controls["device_name"].hasFocus(), f"{changes[-1:]}")
check("nothing on the page traps the letter keys", not page.findChildren(QLineEdit)
      or all(not e.isVisible() for e in page.findChildren(QLineEdit)))
said = [spoken(w) for w in page.stops()]
check("every control has a name of its own for a screen reader", len(set(said)) == len(said) and all(said), f"{said}")
said = QAccessible.queryAccessibleInterface(page.controls["media_keys"])
check("... a switch says its name, its state, and its note once", spoken(page.controls["media_keys"]) == "Media keys"
      and said.text(QAccessible.Text.Description) == "when off, Windows decides" and said.state().checkable
      and bool(said.state().checked) == page.controls["media_keys"].isChecked(),
      f"{said.text(QAccessible.Text.Name)}, {said.text(QAccessible.Text.Description)}")
said = QAccessible.queryAccessibleInterface(layout)
check("... a choice is a list with its value", said.role() == QAccessible.Role.ComboBox
      and said.text(QAccessible.Text.Value) == "Shelves" and "Press" in said.actionInterface().actionNames(),
      f"{said.role()} {said.text(QAccessible.Text.Value)}")
n_widgets = len(page.findChildren(QWidget))
check("the page is made of few widgets: each costs time with every new theme", n_widgets <= 60, f"{n_widgets}")
page.show_account({"logged_in": True, "user": {"name": "A listener with quite a long name of their own"}})


def page_cut() -> list:
    bad, right = [], page.body.width()
    boxes = []
    for r in page.rows:
        if isinstance(r, QLabel):
            boxes.append((r.text()[:20], r.geometry()))
            if r.height() < r.heightForWidth(r.width()):
                bad.append((r.text()[:20], "low"))
            continue
        boxes += [(f"{r.name} {what}", rect) for what, rect in (("name", r.name_rect), ("note", r.note_rect),
                                                                ("wrong", r.wrong_rect)) if rect.width()]
        for w in r.shown():
            boxes.append((f"{r.name} value", w.geometry()))
            if w.width() < w.sizeHint().width() or w.height() < w.sizeHint().height():
                bad.append((r.name, "small"))
    bad += [(what, "past the edge") for what, rect in boxes if rect.right() >= right or rect.left() < 0]
    bad += [f"{a} over {b}" for i, (a, x) in enumerate(boxes) for b, y in boxes[i + 1:] if x.intersects(y)]
    if max(rect.bottom() for _, rect in boxes) >= page.body.height():
        bad.append("the last line is under the end")
    return bad


shapes = set()
for width in (430, 620, 1000):
    for size in (9, 11, 16, 18):
        win.resize(width, 640)
        style(size=size)
        pump(0.08)
        for _ in range(4):                      # a busy PC: the columns, then the heights that follow
            app.processEvents()
        shapes.add(page.shape)
        check(f"settings, {width} wide, text size {size}: nothing is cut", not page_cut()
              and page.body.width() <= page.scroll.viewport().width(), f"{page.shape} {page_cut()[:3]}")
win.resize(609 + win.width() - page.body.width(), 640)      # the page's width in a window as it first opens
style()
pump(0.08)
# (a name is as long as it is, and when the lyric line shows takes a second line to say)
wraps = [r.name for r in page.rows if isinstance(r, st.Row) for layout, _at, kind in r.laid
         if kind == "note" and layout.lineCount() > 1 and " as " not in r.note and r.name != "Lyric line"]
check("in the usual window the notes stand beside the values, one line each", page.shape == "wide" and not wraps,
      f"{page.body.width()} {page.shape} {wraps}")
check("the columns find three shapes", shapes == {"wide", "under", "stacked"}, f"{shapes}")
style()
win.resize(700, 420)
pump(0.05)
page.focus_main()
hidden = []
for _ in range(len(page.stops())):
    page.move(1)
    r, view = app.focusWidget().line, page.scroll.viewport().rect()
    top = page.body.mapTo(page.scroll.viewport(), QPoint(0, r.top)).y()
    if top < 0 or top + r.height > view.height():
        hidden.append(r.name)
check("the marked line is always in view", not hidden, f"{hidden}")

for name in ("mt-paper", "mt-9009", "mt-aether", "midnight"):       # light ones, and themes whose accent is their text
    style(name)
    page.focus_main()
    page.move(1)
    c = d.QuestionCard(win, *ASK)
    c.show()
    pump()
    c.grab()
    c.close()
    pump()
    a = page.body.grab().toImage()
    page.move(1)
    check(f"{name}: the marked line shows", a != page.body.grab().toImage())

win.close()
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
