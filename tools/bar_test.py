"""The now-playing bar and the lyrics on their own: no window, no daemon, no
network, no settings (a folder of its own). What fits at which size, what
the hand can do, what a screen reader hears, what can be read in every
theme, and how long a frame of the sliding lyrics takes.

Usage: .venv\\Scripts\\python tools\\bar_test.py
"""

import os
import statistics
import sys
import tempfile
import time
import warnings
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-bar-")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, Signal  # noqa: E402
from PySide6.QtGui import (QAccessible, QColor, QContextMenuEvent, QDragEnterEvent, QDragLeaveEvent,  # noqa: E402
                           QDropEvent, QHelpEvent, QKeyEvent, QMouseEvent, QPainter, QPixmap, QWheelEvent)
from PySide6.QtWidgets import QApplication, QToolTip, QVBoxLayout, QWidget  # noqa: E402
from twistedpair.gui import drag, lyrics, nowplaying as np_, theme  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:78} {detail}")


app = QApplication([])
lyrics.still = lambda: False            # the tests decide, not this PC's setting
LEFT, RIGHT, NONE = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton, Qt.MouseButton.NoButton
MODS = Qt.KeyboardModifier.NoModifier
T = theme.colours("twistedpair")
WORDS = [("again", "again"), ("next_track", "next"), ("why", "why")]


def dress(size=11, c=T):
    app.setPalette(theme.palette(c))
    app.setStyleSheet(theme.stylesheet(c, size=size))


def pump(ms=0):
    end = time.monotonic() + ms / 1000
    app.processEvents()
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.004)


def song(**kw) -> dict:
    now = {"id": "x", "uri": "spotify:track:x", "name": "A Song With A Rather Long Name (Deluxe Edition)",
           "artists": [{"id": "a", "name": "Somebody"}], "album": {"name": "A", "image": "u"}, "duration": 200_000,
           "position": 50_000, "paused": True, "local": True, "volume": 45, "shuffle": False, "repeat_mode": 0,
           "liked": True}
    now.update(kw)
    return {"now": now}


class Host(QWidget):
    """A window with nothing but the bar in it."""

    def __init__(self, w=1100, h=None, mini=False, cover=True, **kw):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.np = np_.NowPlaying()
        lay.addWidget(self.np)
        self.np.set_colours(T.accent, T.rule, T.selection, T.panel)
        self.np.big.set_colours(T.accent, T.foreground, T.muted, T.background)
        self.np.set_mini(mini)
        self.np.show_state(song(**kw))
        if cover:
            pix = QPixmap(64, 64)
            pix.fill(QColor("#446688"))
            self.np.set_cover(pix)
        self.np.set_lyric("a line of the song")
        self.resize(w, h or self.np.card_h)
        self.show()
        pump()


def mouse(w, kind, x, button=LEFT, held=LEFT, y=None):
    pos = QPointF(x, w.height() / 2 if y is None else y)
    app.sendEvent(w, QMouseEvent(kind, pos, QPointF(w.mapToGlobal(pos.toPoint())), button, held, MODS))


def press(w, x, button=LEFT, y=None):
    mouse(w, QEvent.Type.MouseButtonPress, x, button, button, y)


def move(w, x, held=LEFT, y=None):
    mouse(w, QEvent.Type.MouseMove, x, NONE, held, y)


def release(w, x, button=LEFT):
    mouse(w, QEvent.Type.MouseButtonRelease, x, button, NONE)


def wheel(w, dy):
    at = QPointF(w.width() / 2, w.height() / 2)
    app.sendEvent(w, QWheelEvent(at, QPointF(w.mapToGlobal(at.toPoint())), QPoint(), QPoint(0, dy), NONE, MODS,
                                 Qt.ScrollPhase.NoScrollPhase, False))


def esc(w, kind=QEvent.Type.KeyPress, again=False):
    app.sendEvent(w, QKeyEvent(kind, Qt.Key.Key_Escape, MODS, "", again))


def parts(np) -> dict:
    out = {"title": np.title, "heart": np.heart, "sub": np.sub, "lyric": np.lyric_label, "trouble": np.trouble,
           "trouble's second line": np.trouble_more,
           "bar": np.bar, "volume": np.vol_bar, "volume word": np.vol_label, "value": np.vol_value,
           "position": np.pos_label, "length": np.dur_label, "cover": np.cover, "video": np.video_word,
           "mini": np.mini_word, **np.words, **{f"help {w.text()}": w for w in np.trouble_words}}
    return {k: w for k, w in out.items() if w.isVisible()}


def clashes(np) -> list:
    """Parts drawn over each other, past the edge, or words without their whole room."""
    out, ps = [], list(parts(np).items())
    for i, (a, w) in enumerate(ps):
        r = w.geometry()
        if r.left() < 0 or r.top() < 0 or r.right() > np.width() or r.bottom() > np.height():
            out.append(f"{a} leaves the bar {r.getRect()}")
        if isinstance(w, np_.Word) and w.width() < w.sizeHint().width():
            out.append(f"{a} is cut")
        if isinstance(w, (np_.Word, np_.Bar)) and w.height() < 24:
            out.append(f"{a} is {w.height()} px high")
        out += [f"{a} over {b}" for b, v in ps[i + 1:] if r.intersects(v.geometry())]
    return out


dress()

# ---------- the wheel ----------


class Step:
    def __init__(self, y):
        self.y = y

    def angleDelta(self):
        return QPoint(0, self.y)


n = np_.Notches()
check("small wheel steps add up to whole notches, both ways alike",
      [n.add(Step(30)) for _ in range(8)] == [0, 0, 0, 1] * 2 and [n.add(Step(-30)) for _ in range(4)] == [0, 0, 0, -1])
n.add(Step(90))
check("a change of direction starts the count again", n.add(Step(-30)) == 0 and n.add(Step(-90)) == -1)
check("a fast wheel gives several at once", np_.Notches().add(Step(360)) == 3)

h = Host()
np = h.np
got = []
np.volume_by.connect(lambda k: got.append(("volume", k)))
np.seek_by.connect(lambda k: got.append(("seek", k)))
for target in (np, np.vol_bar, np.bar):
    for _ in range(4):
        wheel(target, 30)
    for _ in range(4):
        wheel(target, -30)
check("a touchpad turns the volume and the song up as well as down, one step per notch",
      got == [("volume", 1), ("volume", -1)] * 2 + [("seek", 5000), ("seek", -5000)], str(got))

# ---------- the bars ----------


def thickness(bar) -> float:
    """In the units of the layout, whatever the display's scale (QT_SCALE_FACTOR=1.5 must pass too)."""
    im = bar.grab().toImage()
    x = im.width() - 30
    ground = im.pixelColor(x, 0)
    return round(sum(im.pixelColor(x, y) != ground for y in range(im.height())) / im.devicePixelRatio(), 1)


check("a bar is 3 px thick in a target of 24", np.bar.height() >= 24 and 2.6 < thickness(np.bar) < 3.4,
      f"{thickness(np.bar)} in {np.bar.height()}")
np.bar.hovered = True
check("and 5 px under the mouse", 4.6 < thickness(np.bar) < 5.4, str(thickness(np.bar)))
np.bar.hovered = False
seeks = []
np.seek_to.connect(seeks.append)
W = np.bar.width()
press(np.bar, 5)
move(np.bar, W / 2)
np.tick()
check("while the song bar is dragged the time says where it would go on, in the accent",
      np.pos_label.text() in ("1:39", "1:40") and np.pos_label.property("held") == "true" and not seeks,
      np.pos_label.text())
release(np.bar, W / 2)
check("letting go seeks once and the time goes back to the clock", len(seeks) == 1 and abs(seeks[0] - 0.5) < 0.01
      and np.pos_label.property("held") == "false")
np.show_state(song())
seeks.clear()
leaked = []


class Window(QWidget):
    def keyPressEvent(self, event):
        leaked.append(event.key())


other = Window()
press(np.bar, 5)
move(np.bar, W * 0.8)
esc(other)
esc(other, again=True)                          # still held down
release(np.bar, W * 0.8)
np.tick()
check("Esc lets go of the bar without seeking, and does nothing else", not seeks and not leaked
      and not np.bar.dragging and np.pos_label.text() == "0:50", f"{seeks} {leaked} {np.pos_label.text()}")
esc(other, QEvent.Type.KeyRelease)
esc(other)
check("the next Esc is the window's own again", leaked == [Qt.Key.Key_Escape])
leaked.clear()
press(np.bar, 5)
esc(other)
esc(other)                                      # its release went to another window
check("also when nobody saw it let go", leaked == [Qt.Key.Key_Escape] and not seeks)
esc(other, QEvent.Type.KeyRelease)
press(np.bar, 5)
move(np.bar, W * 0.5)
np.show_state(song(uri="spotify:track:other", name="The next song", duration=100_000, position=0))
release(np.bar, W * 0.5)
check("a song that ends under the hand takes the drag with it: nothing seeks in the next one",
      not seeks and np.pos_label.text() == "0:00", f"{seeks} {np.pos_label.text()}")
same = song()
np.show_state(same)
press(np.bar, 5)
move(np.bar, W * 0.5)
same["now"] = song(uri="spotify:track:skipped", position=0)["now"]
np.show_state(same)                             # as the window shows a skip: in the state it has
release(np.bar, W * 0.5)
check("also when the window changes the song inside its own state", not seeks, str(seeks))
np.show_state(song())
press(np.bar, 5)
np.show_state(song(position=60_000))
check("a new report of the same song does not", np.bar.dragging)
move(np.bar, W * 0.8, held=NONE)
check("a release nobody saw ends the drag", not np.bar.dragging and not seeks and np.pos_label.text() == "1:00")
np.show_state(song())
menus = []
np.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
np.customContextMenuRequested.connect(menus.append)


def ask_menu(w):
    app.sendEvent(w, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(20, 10), w.mapToGlobal(QPoint(20, 10)),
                                       MODS))


press(np.bar, 5)
move(np.bar, W * 0.8)
press(np.bar, W * 0.8, RIGHT)
ask_menu(np.bar)
release(np.bar, W * 0.8)
check("a right press during a drag lets go too, and opens no menu", not seeks and not menus)
ask_menu(np.bar)
check("a right click at other times opens the menu", len(menus) == 1)
press(np.bar, 5)
check("cancel_drag() lets go, and says whether there was something", np.cancel_drag() and not np.cancel_drag()
      and not seeks)
vols = []
np.volume_to.connect(vols.append)
V = np.vol_bar.width()
press(np.vol_bar, V * 0.45)
move(np.vol_bar, V * 0.9)
during = list(vols)
np.cancel_drag()
check("the volume follows the hand, and a cancelled drag puts it back", during and during[-1] == 90 and vols[-1] == 45,
      str(vols))
np.show_state(song())


def help_at(w, x):
    pos = QPoint(int(x), w.height() // 2)
    app.sendEvent(w, QHelpEvent(QEvent.Type.ToolTip, pos, w.mapToGlobal(pos)))


help_at(np.bar, W * 0.25)
there = QToolTip.text()
move(np.bar, W * 0.75, held=NONE)
check("the time under the mouse is the bar's tooltip and goes along with it", there in ("0:49", "0:50")
      and QToolTip.text() in ("2:29", "2:30"), f"{there} {QToolTip.text()}")
QToolTip.hideText()
np.vol_bar.setValue(80)
check("a screen reader's slider command sets the volume", vols[-1] == 80)
np.show_state(song())

# ---------- what a screen reader finds ----------
QAccessible.setActive(True)


def told(w) -> tuple:
    i = QAccessible.queryAccessibleInterface(w)
    return i.role(), i.text(QAccessible.Text.Name)


check("both bars are sliders with a name and a value",
      told(np.bar) == (QAccessible.Role.Slider, "place in the song")
      and told(np.vol_bar) == (QAccessible.Role.Slider, "volume")
      and (np.bar.value(), np.bar.maximum(), np.vol_bar.value()) == (50, 200, 45),
      f"{told(np.bar)} {np.bar.value()} of {np.bar.maximum()}")
np.show_state(song(shuffle=True, repeat_mode=2))
check("a word that is on says so", told(np.words["toggle_shuffle"])[1] == "shuffle, on"
      and told(np.words["cycle_repeat"])[1] == "repeat one, on")
np.show_state(song(repeat_mode=0, liked=False))
check("and off", told(np.words["toggle_shuffle"])[1] == "shuffle, off"
      and told(np.words["cycle_repeat"])[1] == "repeat, off")

# ---------- words ----------
rep = np.words["cycle_repeat"]
texts, places = [], set()
for mode in (0, 1, 2):
    np.show_state(song(repeat_mode=mode))
    pump()
    texts.append((rep.text(), rep.property("on")))
    places.add(tuple(np.words[a].geometry().getRect() for a in np_.ALL_WORDS))
check("repeat says which of the three it is, and nothing moves for it", texts == [
    ("repeat", "false"), ("repeat all", "true"), ("repeat one", "true")] and len(places) == 1, str(texts))
row = [np.words[a].geometry() for a in np_.ALL_WORDS]
check("no dead space between the control words, each 24 px high",
      all(a.right() + 1 == b.left() for a, b in zip(row, row[1:])) and min(r.height() for r in row) >= 24)
pressed = []
w_ = np_.Word("again", "again", h)
w_.clicked.connect(lambda: pressed.append(1))
check("a word takes no focus unless asked", w_.focusPolicy() == Qt.FocusPolicy.NoFocus)
w_.set_focusable(True)
app.sendEvent(w_, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, MODS))
check("a focused word is pressed by Enter, at once", pressed == [1] and w_.focusPolicy() == Qt.FocusPolicy.StrongFocus)
w_.setParent(None)

# ---------- the name and its heart ----------
likes, opened = [], []
np.like_clicked.connect(lambda: likes.append(1))
np.song_clicked.connect(lambda: opened.append(1))
np.show_state(song(name="Go", liked=True))
check("the name is the plain name, the heart right after it", np.full["title"] == "Go" and np.title.text() == "Go"
      and np.heart.isVisible() and np.heart.text() == np_.HEART and np.heart.property("on") == "true"
      and np.heart.x() == np.title.geometry().right() + 1)
np.show_state(song(name="Go", liked=False))
check("open when not liked", np.heart.isVisible() and np.heart.text() == np_.HEART_OPEN
      and np.heart.property("on") == "false")
press(np.heart, 10)
check("a click on it is a like, not the song's menu", likes == [1] and not opened)
h_ = np_.Heart()
h_.set_liked(np_.like_state(song(liked=True)["now"]))
on_ = (h_.text(), h_.on)
h_.set_liked(False)
check("the same heart for other places", on_ == (np_.HEART, True) and (h_.text(), h_.on) == (np_.HEART_OPEN, False)
      and np_.like_state(None) is None and np_.like_state({"id": "x", "is_local": True}) is None and h_.room() >= 24)
h_.deleteLater()
np.show_state(song())
check("a long name gives way to the heart", np.title.text().endswith("…") and np.heart.isVisible()
      and np.full["title"] in np.title.toolTip())
np.show_state(song(uri="spotify:local:a:b:c:200", id=None))
check("no heart on a file of one's own", not np.heart.isVisible())
np.show_state(song(name="The same long beginning of a name, one of two"))
np.show_state(song(name="The same long beginning of a name, two of two"))
check("a screen reader hears the whole name, also when two are cut to the same letters",
      np.title.accessibleName().endswith("two of two"), np.title.accessibleName())
np.show_state(song(name="one\nline\tonly", artists=[None, {"name": None}, {"name": "B"}, "C"], volume=None,
                   repeat_mode=9, album=None, position=None))
check("odd names stay on one line, missing ones are left out", np.title.text() == "one line only"
      and np.sub.text() == "B, C" and np.vol_value.text() == "", f"{np.title.text()!r} {np.sub.text()!r}")
np.show_state({"logged_in": True, "now": None})
check("nothing playing says what to do, uncut", np.sub.text() == "Press play or Space to start", np.sub.text())
np.show_state({"logged_in": False, "now": None})
check("logged out, play would do nothing: it says what helps", np.sub.text() == "Log in to Spotify to play", np.sub.text())
np.show_state({})
check("none when nothing plays", not np.heart.isVisible() and np.lyric_label.text() == "", np.title.text())
np.show_state(None)
check("the message while connecting is not cut", not np.title.text().endswith("…"), np.title.text())

# ---------- tooltips ----------
keys = {"next_track": "E", "toggle_play": "Space", "lyrics_view": "C", "like_playing": "X", "mini_player": "Tab"}
np.set_tips(lambda a: keys.get(a, ""))
np.show_state(song())
np.set_lyric("a line of the song")
tips = {k: w.toolTip() for k, w in parts(np).items()}
check("every word explains itself, with its key", tips["next_track"] == "next song   E"
      and tips["toggle_play"] == "play   Space" and tips["heart"].endswith("   X") and tips["mini"].endswith("   Tab")
      and "mutes" in tips["volume word"] and tips["cover"] == "all lyrics   C" and tips["lyric"] == "all lyrics   C"
      and tips["sub"] == "open the artist" and "menu" in tips["title"], str(tips))
check("none is missing", all(tips[k] for k in tips if k not in ("bar", "volume", "value", "position", "length")))
np.show_state(song(artists=["Somebody"]))
check("artists without a page promise nothing", np.sub.toolTip() == ""
      and np.sub.cursor().shape() == Qt.CursorShape.ArrowCursor)
np.show_state(song(name="<b>x</b> " * 20))
check("a name with < in it stays text in the tooltip", "&lt;b&gt;" in np.title.toolTip())
np.set_tips(None)
np.show_state(song())
check("without set_tips the default keys show", "Tab" in np.mini_word.toolTip() and "V" in np.video_word.toolTip())

# ---------- waiting, trouble, muted ----------
np.show_state(song(paused=False))
np.set_wait("waiting for Spotify...")
pump(60)
np.tick()
check("waiting shows in the artists' line and holds the position", np.sub.text() == "waiting for Spotify..."
      and np.pos_label.text() == "0:00" and np.bar.fraction == 0 and np.now()["position"] == 0)
np.set_wait("")
np.tick()
check("and is gone again", np.sub.text() == "Somebody" and np.pos_label.text() == "0:50", np.pos_label.text())
acts = []
np.action.connect(acts.append)
np.set_trouble("This song did not start.", WORDS)
pump()
shown = parts(np)
check("trouble stands in the lyric line's place with its words", "lyric" not in shown and "trouble" in shown
      and [k for k in shown if k.startswith("help")] == ["help again", "help next", "help why"])
np.trouble_words[0].click()
check("a word there goes out through `action`", acts == ["again"])
np.action.connect(end_it := lambda _: np.set_trouble("", []))
again = np.trouble_words[0]
press(again, 5)
release(again, 5)
pump(20)
check("a word may take the whole line away while it is still being pressed", acts == ["again"] * 2
      and not np.trouble_words and np.lyric_label.isVisible())
np.action.disconnect(end_it)
np.set_trouble("This song did not start.", WORDS)
pump()
np.set_lyric("the next line")
np.show_state(song())
check("and it lasts while the song goes on", np.trouble.isVisible() and not np.lyric_label.isVisible())
np.set_trouble("", [])
pump()
check("until it is taken away", not np.trouble.isVisible() and np.lyric_label.text() == "the next line"
      and not np.trouble_words)
np.set_lyric_line(False)
np.set_trouble("This song did not start.", WORDS)
check("also with the lyric line switched off", np.trouble.isVisible() and not clashes(np), str(clashes(np)))
np.set_trouble("", [])
np.set_lyric_line(True)
np.show_state(song(volume=0))
check("a volume of 0 is 0%", np.vol_value.text() == "0%")
np.set_volume_muted(45)
np.show_state(song(volume=0))
check("the sound switched off reads muted", np.vol_value.text() == "muted" and "back" in np.vol_label.toolTip())
np.show_state(song(volume=45))
np.show_state(song(volume=0))
check("an old report of the volume does not end it", np.vol_value.text() == "muted")
np.show_state(song(volume=50))
check("louder shows the volume again", np.vol_value.text() == "50%")
np.show_state(song(volume=0))
check("and turning it down by hand is not muted", np.vol_value.text() == "0%")
np.show_state(song())
np.flash("Added to the queue")
check("a message takes the lyric line for a moment", np.lyric_label.text() == "Added to the queue"
      and np.lyric_label.property("loud") == "true")
np.set_lyric("sung meanwhile")
np.flash_until = 0
np.tick()
check("then the line that is sung by now", np.lyric_label.text() == "sung meanwhile"
      and np.lyric_label.property("loud") == "false")

# ---------- songs dropped on the bar ----------
dropped = []
np.songs_dropped.connect(dropped.append)
mime = drag.mime_for([{"id": "1", "uri": "spotify:track:1", "name": "one"}])
warnings.simplefilter("ignore", DeprecationWarning)     # Qt's older way to make up a drag
enter = QDragEnterEvent(QPoint(400, 20), Qt.DropAction.CopyAction, mime, LEFT, MODS)
app.sendEvent(np, enter)
check("songs held over the bar: it says what would happen", enter.isAccepted() and np.drop_on
      and np.lyric_label.text() == np_.DROP_TEXT)
app.sendEvent(np, QDragLeaveEvent())
check("and stops when they leave", np.lyric_label.text() == "sung meanwhile" and not np.drop_on)
app.sendEvent(np, QDragEnterEvent(QPoint(400, 20), Qt.DropAction.CopyAction, mime, LEFT, MODS))
app.sendEvent(np, QDropEvent(QPointF(400, 20), Qt.DropAction.CopyAction, mime, LEFT, MODS))
check("let go, they are handed over", len(dropped) == 1 and dropped[0][0]["uri"] == "spotify:track:1"
      and not np.drop_on)
from PySide6.QtCore import QMimeData  # noqa: E402
text = QMimeData()
text.setText("hello")
no = QDragEnterEvent(QPoint(400, 20), Qt.DropAction.CopyAction, text, LEFT, MODS)
app.sendEvent(np, no)
check("something else is not taken", not no.isAccepted() and not np.drop_on)

# ---------- the layout at every text size ----------
h.resize(1100, np.card_h)
pump()
name_w = np.title_room[2]
check("in the usual window the name has room for 30 letters and more", name_w >= 34 * np.char, f"{name_w} px")
check("the right side is two rows: video and mini over the volume",
      np.video_word.y() == np.mini_word.y() == np.words["toggle_play"].y() and np.vol_bar.y() == np.bar.y()
      and np.vol_bar.y() > np.mini_word.y())
wide = []
for w in range(640, 1700, 20):
    h.resize(w, np.card_h)
    pump()
    wide.append((w, np.title_room[2], set(parts(np))))
check("the volume goes before shuffle and repeat, those before the cover",
      all(("volume" not in s or "toggle_shuffle" in s) and ("toggle_shuffle" not in s or "cover" in s)
          for _, _, s in wide))
check("a part that is there stays there in every wider window",
      all(a[2] - {"heart"} <= b[2] for a, b in zip(wide, wide[1:])),
      str([(a[0], a[2] - b[2]) for a, b in zip(wide, wide[1:]) if a[2] - b[2]]))
check("the controls stand in the middle of a wide window",
      abs(np.bar.geometry().center().x() - h.width() / 2) < 3)
bad = []
LYRICS = [(i * 1000, f"line {i} of the song that is sung") for i in range(30)]
for size in range(9, 19):
    dress(size)
    for mini in (False, True):
        for trouble in (False, True):
            for cover in (True, False):
                x = Host(640, 60 if mini else None, mini=mini, cover=cover, duration=6_100_000 if trouble else 200_000)
                if trouble:
                    x.np.set_trouble("This song did not start.", WORDS)
                sizes = [(320, 56), (420, 60), (560, 70), (900, 64), (320, 90), (400, 110), (560, 132), (440, 200),
                         (420, 520), (520, 420), (480, 360), (800, 300)] if mini else \
                    [(w, None) for w in (640, 760, 900, 1100, 1500)]
                for w, hh in sizes:
                    x.resize(w, hh or x.np.card_h)
                    pump()
                    for c in clashes(x.np):
                        bad.append(f"{size} pt {'mini ' if mini else ''}{w}x{x.height()} trouble={trouble}: {c}")
                    if trouble and not [k for k in parts(x.np) if k.startswith("help")]:
                        bad.append(f"{size} pt {w}x{x.height()}: trouble without a word")
                x.close()
                x.deleteLater()
check("9 to 18 pt, every form: nothing cut, overlapping or under 24 px", not bad, f"{len(bad)} {bad[:4]}")
x = Host(560, 132, mini=True)
dress(11)
pump()
low = x.np.card_h
dress(16)
pump()
check("another text size lays the open bar out anew", x.np.card_h > low and not clashes(x.np), f"{low} {x.np.card_h}")
dress(11)
x.close()

# ---------- the mini-player ----------
m = Host(560, 132, mini=True)
s = parts(m.np)
check("the card: the name has the first row, back at its end, the volume and video stay",
      m.np.form == "card" and s["title"].y() == s["mini"].y() < s["toggle_play"].y() and "volume" in s and "video" in s
      and "volume word" not in s and m.np.title_room[2] > 17 * m.np.char, f"{m.np.title_room[2]} px for the name")
for size in ((560, 132), (505, 400), (420, 520), (760, 600)):
    m.resize(*size)
    seen = set()
    for line in ("", "a line of the song"):
        m.np.set_lyric(line)
        m.np.relayout()
        pump()
        seen.add(tuple((w.isVisible(), w.x(), w.y() - m.np.title.y()) for w in (m.np.visuals_word, m.np.video_word, m.np.bare_word, m.np.mini_word)))
    check(f"{size[0]} x {size[1]}: visuals, video, bare and back stand together, with the lyrics or without", len(seen) == 1
          and all(on for on, _, _ in list(seen)[0]) and len({y for _, _, y in list(seen)[0]}) == 1, seen)
m.np.set_lyric("")
m.resize(560, 132)
pump()
m.resize(520, 60)
pump()
strip = m.np.form
m.resize(480, 360)
pump()
tall = m.np.form
m.resize(479, 520)
pump()
m.np.big.set_lines("k", LYRICS)
pump()
check("strip, tall from 480 x 360, else the card", (strip, tall, m.np.form) == ("strip", "tall", "card"),
      f"{strip} {tall} {m.np.form}")
check("a high narrow card has the lyrics over it, without the picture", m.np.big.isVisible() and m.np.big.plain
      and not m.np.lyric_label.isVisible() and m.np.title.y() > 300 and not m.np.big.over_picture())
m.np.big.set_overlay(False)
pump()
check("with the lyrics switched off it has the lyric line again", not m.np.big.isVisible()
      and m.np.lyric_label.isVisible())
m.np.big.set_overlay(True)
m.resize(420, 60)
pump()
long_ = m.np.heart.isVisible()
m.np.show_state(song(name="Go"))
check("in a narrow strip the heart gives way to a long name only", not long_ and m.np.heart.isVisible()
      and not clashes(m.np), str(clashes(m.np)))
m.np.show_state(song())
press(m.np.bar, 5)
move(m.np.bar, m.np.bar.width() / 2)
held_tip = QToolTip.text()
sought_ = []
m.np.seek_to.connect(sought_.append)
esc(m)
pump(400)                                       # a tooltip goes after a moment
check("a strip without the times says the place in a tooltip, gone with the drag", "times" not in parts(m.np)
      and not m.np.pos_label.isVisible() and held_tip in ("1:38", "1:39", "1:40", "1:41") and not sought_
      and not QToolTip.isVisible(), f"{held_tip!r} {QToolTip.text()!r}")
esc(m, QEvent.Type.KeyRelease)
gone = Host()
press(gone.np.bar, 5)                           # closed with a hand on the bar and the lyrics sliding
gone.np.big.set_lines("x", LYRICS)
gone.np.big.show()
gone.np.big.set_current(1)
gone.close()
gone.deleteLater()
pump(60)
leaked.clear()
esc(other)
check("closed in the middle of a drag, the bar leaves nothing behind", leaked == [Qt.Key.Key_Escape])
m.resize(320, 56)
pump()
check("the smallest strip keeps previous, play and next",
      {"prev_track", "toggle_play", "next_track"} <= set(parts(m.np)))
names = {}
for w in (420, 560, 800, 1100):
    m.resize(w, 60)
    pump()
    names[w] = m.np.title.width() // m.np.char
check("a wider strip never has less room for the name than a narrow one has", names[420] >= 8 and names[560] >= 9
      and names[800] >= 18 and names[1100] >= 15, str(names))
m.close()

# ---------- the controls stand still, whatever plays ----------


def still_places(np) -> tuple:
    return tuple(w.geometry().getRect() for w in (*np.words.values(), np.bar, np.pos_label, np.dur_label, np.mini_word)
                 if w.isVisible())


moved = []
for size in (9, 11, 18):
    dress(size)
    for w in (640, 800, 1100, 1600, 2200):
        x = Host(w)
        want = still_places(x.np)
        for what, do in (("no picture", lambda: x.np.set_cover(None)),
                         ("nothing playing", lambda: x.np.show_state({"now": None})),
                         ("no player", lambda: x.np.show_state(None)),
                         ("playing again", lambda: x.np.show_state(song())),
                         ("waiting", lambda: x.np.set_wait("waiting for Spotify...")),
                         ("trouble", lambda: x.np.set_trouble("No connection.", WORDS[:1]))):
            do()
            pump()
            if still_places(x.np) != want:
                moved.append((size, w, what))
        x.np.set_lyrics_beside(True)            # two lines only: trouble must not push them up
        x.np.set_trouble("", [])
        pump()
        want = [x.np.words[a].geometry().getRect() for a in x.np.words]
        x.np.set_trouble("No connection.", WORDS[:1])
        pump()
        if [x.np.words[a].geometry().getRect() for a in x.np.words] != want or not x.np.trouble.isVisible():
            moved.append((size, w, "trouble with two lines"))
        x.close()
        x.deleteLater()
dress()
check("the controls stand still: playing, nothing playing, no player, waiting, trouble", not moved, str(moved[:4]))
x = Host(1100)
x.np.set_lyrics_beside(True)
want = [w.geometry().getRect() for w in x.np.words.values()]
x.np.set_trouble("Spotify can not play this song here: it is not available in your country.",
                 [("again", "try again"), ("next_track", "next"), ("ok", "all right")])
pump()
check("a long trouble beside the lyrics panel moves no control either", want
      == [w.geometry().getRect() for w in x.np.words.values()] and x.np.trouble.text().endswith("country.")
      and all(w.isVisible() for w in x.np.trouble_words) and not clashes(x.np), f"{x.np.trouble.text()} {clashes(x.np)}")
x.close()
x = Host(2200)
check("a large window gives the time bar its share", 0.35 * 2200 < x.np.bar.width() < 0.5 * 2200, str(x.np.bar.width()))
x.close()

# ---------- while there is no state ----------
x = Host()
x.np.show_state(None)
check("without the player the bar says so, and how to start it", x.np.title.text() == "The player is not running"
      and "start" in x.np.sub.text(), f"{x.np.title.text()!r} {x.np.sub.text()!r}")
check("no word is lit for a player that is not there", x.np.words["toggle_shuffle"].property("on") != "true"
      and x.np.words["cycle_repeat"].text() == "repeat")
fresh_ = np_.NowPlaying()               # as the window has it before the first answer, nobody starting anything
fresh_.set_starting("")
check("also in a bar that never had a state", fresh_.full["title"] == np_.NO_PLAYER, fresh_.full["title"])
fresh_.deleteLater()
x.np.set_starting("Starting the player...")
check("on its way: the words it is given", x.np.title.text() == "Starting the player..." and x.np.sub.text() == "")
x.np.set_starting("")
gone_again = x.np.title.text()
x.np.show_state(song(name="Go"))
x.np.set_starting("Starting the player...")
check("they never cover a song", gone_again == "The player is not running" and x.np.title.text() == "Go",
      x.np.title.text())
x.np.show_state({"now": None, "volume": 30})
check("the volume is known also while nothing plays", x.np.vol_value.text() == "30%", x.np.vol_value.text())
x.close()

dots = []
for size in (9, 11, 14, 18):
    dress(size)
    for w in (640, 800, 1100):
        if w < 58 * size:
            continue                            # (the window is no narrower at this text size)
        x = Host(w)
        for st in (None, {"now": None}, {"now": None, "logged_in": False}):
            x.np.show_state(st)
            pump()
            dots += [(size, w, t.text()) for t in (x.np.title, x.np.sub) if t.text().endswith("…")]
        x.np.show_state(song(name="Go"))
        x.np.set_wait("waiting for Spotify...")
        dots += [(size, w, x.np.sub.text())] if x.np.sub.text().endswith("…") else []
        x.close()
        x.deleteLater()
dress()
check("the bar's own sentences are shortened to whole words, not cut", not dots, str(dots))

# ---------- how loud it is, at every size ----------
lost = []
for size, w in ((11, 640), (11, 800), (14, 800), (18, 1024), (18, 1100), (18, 1280)):
    dress(size)
    x = Host(w)
    if not x.np.vol_value.isVisible() or clashes(x.np):
        lost.append((size, w, clashes(x.np)))
    x.close()
dress()
check("how loud it is can be read in every ordinary window", not lost, str(lost))
x = Host(640)
mutes = []
x.np.mute_clicked.connect(lambda: mutes.append(1))
press(x.np.vol_value, 5)
check("a click on the value mutes, as on the word", mutes == [1] and "mutes" in x.np.vol_value.toolTip())
check("the value alone says what it is", told(x.np.vol_value)[1] == "volume, 45%", str(told(x.np.vol_value)))
x.close()

# ---------- what went wrong, whole ----------
WHY = "Spotify can not play this song here: it is not available in your country."
cut = []
for size in (9, 11, 14, 18):
    dress(size)
    for w, hh, mini in ((640, None, False), (800, None, False), (1100, None, False), (2000, None, False),
                        (560, 132, True), (479, 520, True)):
        if size > 14 and w < 1100 or size == 14 and w < 800:
            continue
        for beside in (False, True):
            x = Host(w, hh, mini=mini)
            x.np.set_lyrics_beside(beside)
            x.np.set_trouble(WHY, [("again", "try again"), ("next_track", "next"), ("ok", "all right")])
            pump()
            read_ = " ".join(t.text() for t in (x.np.trouble, x.np.trouble_more) if t.isVisible())
            enough = len(read_) >= 45 if mini else read_ == WHY     # (cut there, it has a tooltip)
            helps = len([k for k in parts(x.np) if k.startswith("help")])
            if not enough or helps < (2 if mini and read_ == WHY else 3) or clashes(x.np):
                cut.append((size, w, mini, beside, read_[-30:], clashes(x.np)))
            x.close()
            x.deleteLater()
dress()
check("why a song does not play can be read to its end, with its three words", not cut, str(cut[:3]))
lost = []
x = Host()
HELP = [("again", "try again"), ("next_track", "next"), ("ok", "all right")]
for size in (11, 18):
    dress(size)
    for mini, hh, wides in ((False, None, range(640, 1400, 60)), (True, 56, range(320, 900, 60)),
                            (True, 132, range(320, 900, 37)), (True, 420, range(320, 900, 37))):
        x.np.set_mini(mini)
        for text in ("This song did not start on your TV.", "The song is not on it", "No.", WHY,
                     "この曲はお使いの国では再生できません。別の曲をお試しください。", "x" * 90):
            for help_ in ([], HELP):
                x.np.set_trouble(text, help_)
                for w in wides:
                    x.np.resize(w, hh or x.np.card_h)
                    x.np.relayout()
                    labels = [t for t in (x.np.trouble, x.np.trouble_more) if t in x.np.shown]
                    said = "".join(t.text() for t in labels).replace(" ", "")
                    dots_ = said.endswith("…") and len(said) >= 4 and any(text[:9] in t.toolTip() for t in labels)
                    if said != text.replace(" ", "") and not dots_:
                        lost.append((size, hh, w, len(help_), text[:12], said))
x.close()
x.deleteLater()
dress()
check("no word of what went wrong goes without dots and a tooltip", not lost, f"{len(lost)} {lost[:3]}")
x = Host()
x.np.set_trouble(WHY, HELP)
x.close()
x = Host(440, 132, mini=True)
x.np.set_trouble(WHY, HELP)
check("in a small mini-player the end of the reason comes before the last word", x.np.trouble_more.text()
      == "available in your country." and [w.text() for w in x.np.trouble_words if w in x.np.shown]
      == ["try again", "next"], x.np.trouble_more.text())
x.np.set_mini(True)
x.np.set_trouble("", [])
own = []
for st, starting in ((None, ""), (None, "Starting the player..."), ({"now": None}, "")):
    x.np.show_state(st)
    x.np.set_starting(starting)
    for w in range(320, 800, 40):
        for hh in (40, 56, 80, 110):
            x.np.resize(w, hh)
            x.np.relayout()
            own += [(w, hh, t.text()) for t in (x.np.title, x.np.sub) if t in x.np.shown and "…" in t.text()]
check("nor are the bar's own sentences cut in the mini-player", not own, str(own[:5]))
x.np.show_state(song())
x.np.set_trouble(WHY, HELP)
check("a reader hears all of it from its first line", told(x.np.trouble)[1] == WHY, told(x.np.trouble)[1])
x.close()

# ---------- what answers a click is a button for a screen reader ----------
x = Host()


def acts_of(w) -> list:
    return list(QAccessible.queryAccessibleInterface(w).actionInterface().actionNames())


Button = QAccessible.Role.Button
clickable = {"cover": x.np.cover, "name": x.np.title, "heart": x.np.heart, "artists": x.np.sub,
             "line": x.np.lyric_label, "volume": x.np.vol_label}
check("the cover, the name, the heart, the artists, the line and the volume word are buttons with Press",
      all(told(w)[0] == Button and "Press" in acts_of(w) and told(w)[1] for w in clickable.values()),
      str({k: told(w) for k, w in clickable.items()}))
hearts = []
x.np.like_clicked.connect(lambda: hearts.append(1))
QAccessible.queryAccessibleInterface(x.np.heart).actionInterface().doAction("Press")
full_ = QAccessible.queryAccessibleInterface(x.np.heart).state()
x.np.show_state(song(liked=False))
empty_ = QAccessible.queryAccessibleInterface(x.np.heart).state()
check("the heart is pressed by a reader, and says whether it is on", hearts == [1] and full_.checkable and full_.checked
      and empty_.checkable and not empty_.checked and told(x.np.heart)[1] == "like", str(told(x.np.heart)))
x.np.show_state(song(artists=["Somebody"]))
check("what does nothing now is no button", told(x.np.sub)[0] == QAccessible.Role.StaticText and not acts_of(x.np.sub))
x.np.show_state(song(position=49_000, duration=95_000))
check("the place in the song is said as a time", x.np.bar.accessibleDescription() == "0:49 of 1:35",
      x.np.bar.accessibleDescription())
x.close()


class Fold(QWidget):
    """A widget of another module, as Home's section titles are."""
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.open = True
        self.setCursor(Qt.CursorShape.PointingHandCursor)


np_.make_button(Fold, lambda w: "Recently played", lambda w: {"expanded": w.open})
fold, folds = Fold(), []
fold.clicked.connect(lambda: folds.append(1))
i_ = QAccessible.queryAccessibleInterface(fold)
i_.actionInterface().doAction("Press")
was_open = i_.state().expandable and i_.state().expanded and not i_.state().collapsed
fold.open = False
check("make_button gives any widget a name, a state and Press", told(fold) == (Button, "Recently played")
      and folds == [1] and was_open and i_.state().collapsed and not i_.state().expanded)

# ---------- colours ----------
low_track, low_played, dim = [], [], []
panel = lyrics.CoverLyrics()
for name in theme.all_themes():
    c = theme.colours(name)
    app.setPalette(theme.palette(c))
    np.set_colours(c.accent, c.rule, c.selection, c.panel)
    if theme.contrast(np.bar.rest.name(), c.panel) < 1.6:
        low_track.append(name)
    if theme.contrast(np.bar.accent.name(), np.bar.rest.name()) < 2:
        low_played.append(name)
    panel.set_colours(c.accent, c.foreground, c.muted, c.background)
    worst = theme.contrast(lyrics.blend(panel.foreground, panel.background, panel.floor), c.background)
    if min(worst, theme.contrast(c.accent, c.background)) < min(4.5, theme.contrast(c.foreground, c.background)) - 0.01:
        dim.append((name, round(worst, 2)))
check("the part of a bar not played yet shows in every theme (1.6 to 1)", not low_track, str(low_track[:5]))
check("and the played part on it (2 to 1)", not low_played, str(low_played[:5]))
check("every lyric line can be read in every theme (4.5 to 1)", not dim, str(dim[:5]))
dress()
np.set_colours(T.accent, T.rule, T.selection, T.panel)
check("the volume is quiet until the hand is on it", np.vol_bar.quiet == QColor(T.foreground) and np.bar.quiet is None)
check("the lyric line in the bar is the text's colour, not the accent",
      np.lyric_label.palette().color(np.lyric_label.foregroundRole()).name() == T.foreground,
      np.lyric_label.palette().color(np.lyric_label.foregroundRole()).name())
worst = []
panel.resize(500, 400)
for shade in ("#ffffff", "#ffee00", "#808080", "#101010"):
    pix = QPixmap(200, 200)
    pix.fill(QColor(shade))
    panel.set_colours(T.accent, T.foreground, T.muted, T.background)
    panel.set_backdrop(pix)
    tint, accent = panel.picture_look()
    under = lyrics.blend(QColor("#000000"), QColor(shade), tint / 255)
    worst.append((shade, round(theme.contrast(lyrics.blend(panel.WHITE, QColor(under), panel.NEAR), under), 1),
                  round(theme.contrast(accent.name(), under), 1)))
check("words over a cover can be read on a white one too", all(a >= 4.5 and b >= 3 for _, a, b in worst), str(worst))

# ---------- the lyrics ----------
SONG = [(i * 2000, t) for i, t in enumerate(
    ["Just one long moment in the flame gettin' burnt", "What I learned", "Don't trust nobody",
     "Those around you will crack a smile when they see you drownin'", "What I learned",
     "Aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaah", ""] * 8)]
p = lyrics.CoverLyrics()
p.set_colours(T.accent, T.foreground, T.muted, T.background)
p.resize(290, 400)
p.show()
changes, sought, words = [], [], []
p.following_changed.connect(changes.append)
p.seek_to_ms.connect(sought.append)
p.word_clicked.connect(lambda: words.append(1))
p.set_lines("a", SONG)


def settle(q=None):
    q = q or p
    end = time.monotonic() + 1.5
    while q.anim_timer.isActive() and time.monotonic() < end:
        pump(10)
    q.grab()


bad, far = [], []
for size in (9, 11, 18):
    dress(size)
    for wide_ in (200, 290, 500):
        p.resize(wide_, 420)
        for i in range(8, 22):
            p.set_current(i)
            settle()
            for k, r in p.spot_rects.items():
                if k != i and (r.top() < p.TOP - 1 or r.bottom() > p.height()):
                    bad.append((size, wide_, i, k, r.getRect()))
                room = max((w for _, w in p.measure(k, k == i)[0]), default=0)
                if room > wide_ - 2 * p.margin + 1:
                    bad.append((size, wide_, i, k, "too wide"))
            far.append(abs(p.spot_rects[i].center().y() - 0.42 * p.height()))
dress(11)
p.resize(290, 400)
check("only whole lines show, 12 px under what is above, and long words break", not bad, str(bad[:3]))
check("the line that is sung stands at 42 % of the height", max(far) <= 2, f"{max(far):.1f} px off at most")
check("a line that is not sung leans without an italic font", not p.small.italic() and not p.big.italic()
      and lyrics.SLANT <= 0.18)
cut = []
for size, hh in ((9, 70), (11, 80), (14, 90), (18, 104), (18, 180)):
    dress(size)
    for wide_ in (200, 290):
        p.resize(wide_, hh)
        for i in (1, 2, 4, 7):                  # (seven words in 200 px at 18 points need more than there is)
            if i == 7 and wide_ < 290:
                continue
            p.set_current(i)
            settle()
            if i not in p.spot_rects or p.spot_rects[i].top() < 0 or p.spot_rects[i].bottom() > hh:
                cut.append((size, wide_, hh, i, p.spot_rects.get(i) and p.spot_rects[i].getRect()))
dress(11)
p.resize(290, 400)
check("in a low panel the line that is sung is still whole", not cut, str(cut))
p.set_current(10)
settle()
check("its name for a screen reader is the line", told(p)[1] == f"lyrics: {SONG[10][1]}", told(p)[1])
p.set_current(11)
sliding = p.anim_timer.isActive()
for _ in range(60):                             # a busy PC may paint the first picture late
    pump(4)
    mid = p.eye
    if mid > 10.05:
        break
settle()
check("a change of line slides", sliding and 10 < mid < 11 and p.eye == 11, f"{mid:.2f}")
wraps = [k for k in range(len(SONG)) if [t for t, _ in p.measure(k, True)[0]] != [t for t, _ in p.measure(k, False)[0]]]
check("a line breaks at the same words whether it is current or not", not wraps, str(wraps[:5]))
lone = [k for k in range(len(SONG)) if len(rows := p.measure(k, True)[0]) > 1 and " " not in rows[-1][0]
        and len(rows[-1][0]) < 6]
check("no short word is left alone in a line's last row", not lone, str([SONG[k][1] for k in lone[:3]]))
whole = lyrics.CoverLyrics()
whole.set_lines("w", [(0, "internationalization a b"), (1, "so counterrevolutionaries go on")])
split = []
for w in range(180, 420, 7):
    whole.resize(w, 300)
    whole.prepare()
    for k, (_, text_) in enumerate(whole.lines):
        rows = [r[0] for r in whole.measure(k, True)[0]]
        if " ".join(rows) != text_ and max(whole.big_fm.horizontalAdvance(x) for x in text_.split()) < w - 40:
            split.append((w, rows))
check("evening the rows never breaks a word that fits", not split, str(split[:2]))
apart = []
for t_ in (0.42, 0.5, 0.58):                    # half way both looks are on the screen: they must cover each other
    spans = []
    for look in (True, False):
        shot = QPixmap(p.size())
        shot.fill(QColor("#000000"))
        q_ = QPainter(shot)
        fm_scale = p.shrink + (1 - p.shrink) * t_ if look else 1 + (1 / p.shrink - 1) * t_
        p.put(q_, 10, look, QColor("#ffffff"), 100, 1.0, fm_scale,
              -lyrics.SLANT * (1 - t_) if look else lyrics.SLANT * t_)
        q_.end()
        im = shot.toImage()
        cols = [x for x in range(im.width()) if any(im.pixelColor(x, y).lightness() > 60 for y in range(im.height()))]
        rows = [y for y in range(im.height()) if any(im.pixelColor(x, y).lightness() > 60 for x in range(im.width()))]
        spans.append((cols[0], cols[-1], rows[0], rows[-1]))
    apart.append(max(abs(a - b) for a, b in zip(*spans)))
check("half way through a slide the two looks of a line cover each other", max(apart) <= 3, f"{apart} px apart")
p.scroll_by(1)
sliding = p.anim_timer.isActive()
settle()
check("a step by hand slides too and stops the following", sliding and not p.following and changes == [False]
      and int(p.scroll) == 12)
p.set_current(12)
p.set_current(13)
check("the song going on does not take the place away", int(p.scroll) == 12 and not p.following)
check("the panel follows again 4 seconds after the last step", p.hold_timer.isActive() and p.HOLD_MS == 4000
      and p.hold_timer.interval() == 4000)
p.set_paused(True)
p.hold_over()
stayed = not p.following
p.set_paused(False)
check("but not while the song is paused", stayed and p.following and changes == [False, True])
settle()
check("then it is back at the song", p.eye == 13)
check("Enter while following does nothing", p.play_from_middle() is False and not sought)
p.scroll_by(3)
settle()
check("Enter while reading plays from the line in the middle and follows",
      p.play_from_middle() is True and sought == [16 * 2000] and p.following and p.current == 16)
settle()
k = 15
r = p.spot_rects[k]
press(p, r.center().x(), RIGHT, r.center().y())
check("a right click does not seek", sought == [32000])
move(p, r.center().x(), NONE, r.center().y())
lit = p.hovered == k and p.cursor().shape() == Qt.CursorShape.PointingHandCursor
press(p, r.center().x(), LEFT, r.top() - 3)
check("the line under the mouse lights up, and a click (also just above it) plays from it", lit
      and sought[-1] == k * 2000)
settle()
at = p.eye
for _ in range(3):
    wheel(p, -30)
little = p.scroll
wheel(p, -30)
check("a touchpad's small steps move the lyrics a line per notch, not per step", little == at and p.scroll == at + 1)
p.follow_again()
settle()
p.set_current(40)
check("a seek jumps, it does not slide past everything between", not p.anim_timer.isActive() and p.eye == 40)
lyrics.still = lambda: True
p.set_current(41)
check("with Windows' animations off lines jump", not p.anim_timer.isActive() and p.eye == 41)
lyrics.still = lambda: False
changes.clear()
p.set_lines("b", [(None, t) for _, t in SONG])
p.grab()
p.scroll_by(3)
settle()
check("lyrics without times: a text to scroll, nothing to follow, nothing marked", not changes
      and not p.hold_timer.isActive() and min(p.spot_rects) == 3 and p.spot_rects[3].top() <= p.TOP + 1
      and p.play_from_middle() is False)
p.scroll_by(1000)
settle()
check("its end stays in view", max(p.spot_rects) == len(SONG) - 1 and len(p.spot_rects) > 3, str(len(p.spot_rects)))
p.set_lines("c", [], "No lyrics found for this song.", "look again")
p.grab()
press(p, p.word_rect.center().x(), LEFT, p.word_rect.center().y())
check("a message has a word to press under it", words == [1] and p.word_rect.height() >= 24
      and p.word_rect.top() > p.height() * 0.42)
p.set_lines("c", [], "Still nothing.")
alone = []
for size_ in (9, 11, 14, 18):
    dress(size_)
    for w_ in (180, 240, 280, 340):
        for text in ("No lyrics for this song.", "Play a song to see its lyrics.", "Looking for the lyrics..."):
            room = w_ - 2 * p.margin
            rows = p.evened(text, p.font(), room)
            if len(rows) > 1 and (rows[-1][1] < 0.35 * max(r[1] for r in rows) or max(r[1] for r in rows) > room + 1
                                  or " ".join(r[0] for r in rows) != text):
                alone.append((size_, w_, rows))
dress()
check("a message leaves no word alone in its last row", not alone, str(alone[:2]))
check("the message can change for the same song", p.message == "Still nothing." and p.word == "")
heard = []
real_say, lyrics.say = lyrics.say, lambda w, text: heard.append(text)
v = lyrics.CoverLyrics()
v.set_lines("a", SONG)
v.set_current(2)
for step_ in (1, 1, -1):
    v.scroll_by(step_)
check("each step by hand is said, the first one with what Enter does", heard == [f"{SONG[3][1]}. Enter plays from here",
                                                                                 SONG[4][1], SONG[3][1]], str(heard))
v.set_current(6)
check("the panel's name is the line read ahead to, also while the song goes on", told(v)[1] == f"lyrics: {SONG[3][1]}",
      told(v)[1])
v.follow_again()
check("... and the one being sung when it follows again", told(v)[1] == "lyrics" and len(heard) == 3, told(v)[1])
v.set_current(7)
check("a line sung by itself is not said aloud", told(v)[1] == f"lyrics: {SONG[7][1]}" and len(heard) == 3)
v.set_lines("plain", [(None, "one"), (None, "two"), (None, "")] * 30)
heard.clear()
for step_ in (1, 1):
    v.scroll_by(step_)
check("a text without times is read line by line too", heard == ["two", "no words"], str(heard))
lyrics.say = real_say
v.set_lines("a", SONG)
v.set_backdrop(QPixmap(64, 64))
v.resize(520, 340)
v.show()
v.set_current(9)
settle(v)
check("over a picture: the line before, the line, the line after, in the middle", sorted(v.spot_rects) == [8, 9, 10]
      and abs(v.spot_rects[9].center().y() - 170) <= 2, str(sorted(v.spot_rects)))
v.set_lines("d", SONG[:3])
v.grab()
check("a shorter song after a longer one is no trouble", v.current == -1 and v.eye == 0)
v.close()

# ---------- how long a sliding frame takes ----------


took = []


class Timed(lyrics.CoverLyrics):
    def paintEvent(self, event):
        t0 = time.perf_counter()
        super().paintEvent(event)
        took.append((time.perf_counter() - t0) * 1000)


def frame_ms(q, w, hh, most) -> tuple:
    """The best of up to three rounds: another program's work is not ours."""
    rounds = []
    while len(rounds) < 3 and (not rounds or rounds[-1][0] >= most):
        rounds.append(one_round(q, w, hh))
    return min(rounds)


def one_round(q, w, hh) -> tuple:
    """(median, what 9 in 10 stay under) of the frames of a song's slides."""
    took.clear()
    q.resize(w, hh)
    q.show()
    q.set_lines("perf", SONG)
    pump(60)                            # shown for real: before that nothing is painted
    for i in range(8, 20):
        q.set_current(i)
        q.anim_timer.stop()
        for step in range(20):
            q.slide_t0 = time.monotonic() - q.ANIM_S * step / 20
            q.anim_tick()
            q.repaint()
    all_ = sorted(took[5:])
    return statistics.median(all_), all_[int(len(all_) * 0.9)]


side = Timed()
side.set_colours(T.accent, T.foreground, T.muted, T.background)
a = frame_ms(side, 400, 700, 1.5)
check("a sliding frame in the side panel (400 x 700) under 1.5 ms", a[0] < 1.5,
      f"{a[0]:.2f} ms, 9 in 10 under {a[1]:.2f}")
over = Timed()
over.set_colours(T.accent, T.foreground, T.muted, T.background)
cover = QPixmap(640, 640)
cover.fill(QColor("#c0a080"))
over.set_backdrop(cover)
b = frame_ms(over, 900, 700, 3)
check("over a picture (900 x 700) under 3 ms", b[0] < 3, f"{b[0]:.2f} ms, 9 in 10 under {b[1]:.2f}")
t0 = time.perf_counter()
for _ in range(100):
    np.relayout()
c = (time.perf_counter() - t0) * 10
check("laying the bar out anew under 2 ms", c < 2, f"{c:.2f} ms")
t0 = time.perf_counter()
for _ in range(400):
    np.tick()
c = (time.perf_counter() - t0) * 2.5
check("a tick of its clock under 0.2 ms", c < 0.2, f"{c:.3f} ms")

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
