"""Find and do, and Add to playlist (gui/palette.py): what a search finds and
in which order, that 20,000 entries are searched within a keystroke, the
cursor, the keys and the mouse of both cards, and what they tell the window.
Off screen, with made-up songs: no window, no daemon, no Spotify calls, no
settings written.

Usage: .venv\\Scripts\\python tools\\palette_test.py
"""

import gc
import os
import random
import statistics
import sys
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import config  # noqa: E402

config.update = lambda **changes: check("nothing writes the settings", False, f"{changes}")
config.save = lambda cfg: None

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QAccessible, QColor, QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
from shiboken6 import delete  # noqa: E402
from twistedpair.gui import palette as pal, theme  # noqa: E402
from twistedpair.gui.palette import AddToPlaylist, Entry, Finder, Index, matched, plain, rank  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:66} {detail}")


def labels(entries) -> list:
    return [e.label for e in entries]


# ---------- matching ----------

few = [Entry("Theme", words="dark mode, colours"), Entry("Next song", keys="E"), Entry("Liked Songs", kind="page"),
       Entry("Dark Matter", "playlist, 9 songs", "playlist"), Entry("Kill Yourself", "song, $uicideboy$", "song"),
       Entry("$uicideboy$", "artist", "artist"), Entry("Déjà Vu", "song, Beyoncé", "song"),
       Entry("Highway to Hell", "song, AC/DC", "song"), Entry("AC/DC", "artist", "artist"),
       Entry("Don't Stop Me Now", "song, Queen", "song"), Entry("So What", "song, P!nk", "song"),
       Entry("P!nk", "artist", "artist"), Entry("!!!", "artist", "artist"), Entry("ليلة", "song, فيروز", "song"),
       Entry("ミドリ", "artist", "artist"), Entry("Night", "song, Zola", "song"), Entry("Nightcall", "song", "song"),
       Entry("Overnight", "song", "song"), Entry("Red Night", "song", "song"),
       Entry("Night Drive", "playlist, 3 songs", "playlist"), Entry("R.E.M.", "artist", "artist")]
ix = Index(few)
for query, first in (("lkd", "Liked Songs"), ("suicideboys", "$uicideboy$"), ("$uicide", "$uicideboy$"),
                     ("dark mode", "Theme"), ("DEJA vu", "Déjà Vu"), ("vu deja", "Déjà Vu"),
                     ("dont stop", "Don't Stop Me Now"),
                     ("don't stop", "Don't Stop Me Now"), ("pink", "P!nk"), ("acdc", "AC/DC"), ("ac/dc", "AC/DC"),
                     ("!!!", "!!!"), ("ミド", "ミドリ"), ("ليل", "ليلة"), ("rem", "R.E.M."),
                     ("hell acdc", "Highway to Hell"), ("zz", None),
                     ("queen stop", "Don't Stop Me Now"), ("ls", "Liked Songs")):
    got = labels(ix.find(query))
    check(f"{query!r} finds {first or 'nothing'}", got[:1] == ([first] if first else []), f"{got[:4]}")
got = labels(ix.find("night"))
check("exact, then beginnings, then words, then inside a word",
      got[:5] == ["Night", "Night Drive", "Nightcall", "Red Night", "Overnight"], f"{got}")
check("every word must match", not ix.find("night queen"))
check("equals: the kinds' order", labels(rank("x", [Entry("x b", kind="song"), Entry("x a", kind="album"),
                                                    Entry("x c", kind="command")])) == ["x c", "x a", "x b"])
check("equals of a kind: the last used first, then as given",
      labels(rank("x", [Entry("x 1"), Entry("x 2", used=5), Entry("x 3"), Entry("x 4", used=9)]))
      == ["x 4", "x 2", "x 1", "x 3"])
check("nothing typed finds nothing", not ix.find("  "))


def cut(label, query, other=""):
    data = label.encode("utf-16-le")            # as Qt counts
    return [data[2 * s:2 * (s + n)].decode("utf-16-le") for s, n in matched(label, query, other)]


check("matched letters: a beginning", cut("Night Drive", "nig") == ["Nig"])
check("matched letters: two words", cut("Red Light District", "dis red") == ["Red", "Dis"])
check("matched letters: in order", cut("Liked Songs", "lkd") == ["L", "k", "d"])
check("matched letters: signs and accents", cut("$uicideboy$", "suicideboys") == ["$uicideboy$"]
      and cut("Déjà Vu", "deja") == ["Déjà"], f"{cut('$uicideboy$', 'suicideboys')}")
check("matched letters: after an emoji-wide character", cut("\U0001D11E Clef", "clef") == ["Clef"])
check("matched letters: none for a word found in the note", cut("Kill Yourself", "suicide", "song, $uicideboy$") == [])
check("matched letters: a sign after emojis, counted as Qt counts",
      cut("\U0001F3B5 \U0001F525 x", "\U0001F525") == ["\U0001F525"], f"{cut(chr(0x1F3B5) + ' !!!', '!!!')}")
got = labels(rank("n", [Entry("Gym", "playlist, 3 songs", "playlist"), Entry("Gold", "song, Nas", "song")]))
check("one letter inside a word of the note is no match, one at its start is", got == ["Gold"], f"{got}")
got = labels(rank("ng", [Entry("Gym", "playlist, 3 songs", "playlist"), Entry("Night Gown", "song", "song")]))
check("two letters neither", got == ["Night Gown"], f"{got}")

random.seed(7)
SYLLABLES = ("ka lo mi ra ven dor sha li night red the love you blue sun ner ta del mon ice fire dré ño $he "
             "ing er").split()


def word() -> str:
    return "".join(random.choice(SYLLABLES) for _ in range(random.randint(1, 3))).capitalize()


def many(n: int) -> list:
    artists = [f"{word()} {word()}" for _ in range(1500)]
    return [Entry(" ".join(word() for _ in range(random.randint(1, 5))), "song, " + random.choice(artists), "song")
            for _ in range(n - 100)] + [Entry(f"{word()} mix", "playlist, 60 songs", "playlist") for _ in range(100)]


big = many(20_000)
plain.cache_clear()
t = time.perf_counter()
index = Index(big)
first_build = (time.perf_counter() - t) * 1000
t = time.perf_counter()
Index(big)
check("the index of 20,000 entries is built", len(index) == 20_000,
      f"first {first_build:.0f} ms, again after a change {(time.perf_counter() - t) * 1000:.0f} ms")
worst, times = (0, ""), []
for text in ("e", "a", "night", "love you", "kalomi", "xqz", "the red fire", "lkd", "nrd", "song", "shella",
             "miravendor", "ngt lv", "$he", "zzzzzz", "s e a r c h"):
    index.kept = []
    for n in range(1, len(text) + 1):
        took = 1e9
        kept = list(index.kept)
        for _ in range(3):              # the best of three: this computer has other work too
            index.kept = list(kept)
            t = time.perf_counter()
            index.find(text[:n])
            took = min(took, (time.perf_counter() - t) * 1000)
        times.append(took)
        worst = max(worst, (took, text[:n]))
check("a search through 20,000 entries takes less than 25 ms", worst[0] < 25,
      f"worst {worst[0]:.1f} ms ({worst[1]!r}), median {statistics.median(times):.1f} ms")
fresh = 0
for text in ("e", "ng", "lkd", "ka mi", "the red fire", "zzzzzz"):      # pasted: nothing to narrow from
    index.kept = []
    t = time.perf_counter()
    index.find(text)
    fresh = max(fresh, (time.perf_counter() - t) * 1000)
check("a pasted text too", fresh < 25, f"worst {fresh:.1f} ms")
differs = []
for text in ("night love", "kalo ra", "lkdr", "d$he", "p!nk", "no&w", "red.the"):
    index.kept = []
    for n in range(1, len(text) + 1):
        narrowed = index.find(text[:n])
        if labels(narrowed) != labels(Index(big).find(text[:n])):
            differs.append(text[:n])
    for n in range(len(text) - 1, 0, -1):               # and back
        if labels(index.find(text[:n])) != labels(Index(big).find(text[:n])):
            differs.append(text[:n] + " (back)")
check("narrowing finds the same as searching anew", not differs, f"{differs}")

# ---------- the cards ----------

app = QApplication([])
colours = theme.colours("twistedpair")
app.setPalette(theme.palette(colours))
if pal.palette_css not in theme.EXTRA_CSS:
    theme.EXTRA_CSS.append(pal.palette_css)       # as the app does it
app.setStyleSheet(theme.stylesheet(colours))
win = QWidget()
win.setGeometry(0, 0, 780, 780)          # the screen of the offscreen platform is 800 x 800
win.show()
app.processEvents()
K = Qt.Key


def step(seconds: float = 0.0) -> None:
    end = time.time() + seconds
    app.processEvents()
    while time.time() < end:
        time.sleep(0.005)
        app.processEvents()


def mouse(view, row, button=Qt.MouseButton.LeftButton, click=True) -> None:
    at = QPointF(view.visualRect(view.model().index(row)).center())
    where = view.viewport().mapToGlobal(at)
    kinds = [(QEvent.Type.MouseMove, Qt.MouseButton.NoButton)]
    if click:
        kinds += [(QEvent.Type.MouseButtonPress, button), (QEvent.Type.MouseButtonRelease, button)]
    for kind, b in kinds:
        app.sendEvent(view.viewport(), QMouseEvent(kind, at, where, b, b, Qt.KeyboardModifier.NoModifier))


opened = []
for _ in range(12):
    t = time.perf_counter()
    f = Finder(win, index, few[:8])
    f.show()
    app.processEvents()
    opened.append((time.perf_counter() - t) * 1000)
    f.reject()
    step()
check("the Finder is open in less than 30 ms", statistics.median(opened) < 30,
      f"median {statistics.median(opened):.1f} ms, worst {max(opened):.1f} ms (off screen)")

f = Finder(win, index, few[:8])
f.show()
step()
strokes, paints = [], []
for ch in "night lo" + "\b" * 8 + "lkd" + "\b" * 3 + "e":
    t = time.perf_counter()
    QTest.keyClick(f.box, K.Key_Backspace) if ch == "\b" else QTest.keyClicks(f.box, ch)
    app.processEvents()
    strokes.append((time.perf_counter() - t) * 1000)
    t = time.perf_counter()
    f.grab()
    paints.append((time.perf_counter() - t) * 1000)
check("a keystroke is on the screen within a frame (16.7 ms)", max(strokes) < 16.7,
      f"median {statistics.median(strokes):.1f} ms, worst {max(strokes):.1f} ms with 20,000 entries")
check("the whole card paints in a few milliseconds", statistics.median(paints) < 8,
      f"median {statistics.median(paints):.1f} ms")
steps = []
for _ in range(40):
    t = time.perf_counter()
    QTest.keyClick(f.box, K.Key_Down)
    app.processEvents()
    steps.append((time.perf_counter() - t) * 1000)
check("a step of the cursor takes a few milliseconds", statistics.median(steps) < 8,
      f"median {statistics.median(steps):.1f} ms, worst {max(steps):.1f} ms")
f.reject()

f = Finder(win, ix, [few[2], Entry("Used", used=3)])
got = []
f.picked.connect(lambda e, other: got.append((e.label, e.kind, e.payload, other, f.isVisible())))
f.show()
step()
check("empty: the last used first", labels(f.found.model().items) == ["Used", "Liked Songs"])
check("the box has the keyboard", f.focusWidget() is f.box)
check("the card is in the upper part of its window", win.geometry().contains(f.geometry())
      and abs(f.geometry().center().x() - win.geometry().center().x()) < 2
      and f.geometry().center().y() < win.geometry().center().y() + 40, f"{f.geometry()}")
QTest.keyClicks(f.box, "night")
check("the first result is current, the search is the last row",
      f.item().label == "Night" and f.stops[-1][0] is f.search and f.search.model().rowCount() == 1)
QTest.keyClick(f.box, K.Key_Up)
check("Up from the first row goes to the last", f.item().kind == "search" and f.found.cur == -1 and f.search.cur == 0)
QTest.keyClick(f.box, K.Key_Down)
check("Down from the last row goes to the first", f.item().label == "Night")
QTest.keyClick(f.box, K.Key_PageDown)
check("PageDown stops at the end", f.item().kind == "search")
QTest.keyClick(f.box, K.Key_PageUp)
QTest.keyClick(f.box, K.Key_PageUp)
check("PageUp stops at the start", f.cursor == 0)
check("the foot says what Enter does", f.foot.whole == "Enter to play, Shift+Enter for its menu, Tab for the list",
      f.foot.whole)
mouse(f.found, 2, click=False)
check("the mouse moves the cursor", f.cursor == 2)
QTest.keyClick(f.box, K.Key_Down)
app.sendEvent(f.found.viewport(), QMouseEvent(QEvent.Type.MouseMove, QPointF(9, 9), QPointF(f.mouse_at),
              Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
check("a mouse that lies still does not", f.cursor == 3)
QTest.keyClick(f.box, K.Key_Return, Qt.KeyboardModifier.ShiftModifier)
check("Shift+Enter asks for the menu, the card closed before", got == [("Red Night", "song", None, True, False)],
      f"{got}")
step()
for button, other in ((Qt.MouseButton.LeftButton, False), (Qt.MouseButton.RightButton, True)):
    got.clear()
    f = Finder(win, ix)
    f.picked.connect(lambda e, a: got.append((e.label, a)))
    f.show()
    f.box.setText("night")
    step()
    mouse(f.found, 1, button)
    check(f"a {'right' if other else 'left'} click picks", got == [("Night Drive", other)], f"{got}")
    step()
got.clear()
f = Finder(win, ix)
f.picked.connect(lambda e, a: got.append((e.kind, e.payload, a)))
f.show()
QTest.keyClicks(f.box, " qq zz ")
QTest.keyClick(f.box, K.Key_Return, Qt.KeyboardModifier.ShiftModifier)
check("nothing found: Enter searches Spotify", got == [("search", "qq zz", False)], f"{got}")
step()


def outside(card) -> tuple:
    """Whether a click on the window beside the card closed it, and whether the window got it."""
    seen = []
    win.mousePressEvent = lambda e: seen.append(1)
    card.show()
    step()
    QTest.mouseClick(win.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(5, 700))
    step()
    closed = card.closed
    QTest.mouseClick(win.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(5, 700))
    step()
    return closed, len(seen)


check("a click outside closes the card and does nothing else; the next one counts",
      outside(Finder(win, ix)) == (True, 1))
f = Finder(win, ix)
f.show()
step()
seen = []
win.mousePressEvent = win.mouseDoubleClickEvent = lambda e: seen.append(e.type().name)
QTest.mouseDClick(win.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(5, 700))
check("a double click outside only closes it (it would play the song under it)", f.closed and not seen, f"{seen}")
step(QApplication.doubleClickInterval() / 1000 + 0.05)
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)       # what the app's own event loop does by itself
check("nothing keeps watching the window afterwards", not win.windowHandle().findChildren(pal._Outside))
f = Finder(win, ix)
f.show()
QTest.keyClick(f.box, K.Key_Escape)
check("Esc closes", f.closed)
step()

f = Finder(win, ix)
QTimer.singleShot(20, lambda: QTest.keyClick(f.box, K.Key_Escape))
check("exec() works too, and is not modal", f.exec() == 0 and f.closed and not f.isModal())
step()
other_window = QWidget()
f = Finder(win, ix)
f.show()
step()
other_window.show()
other_window.activateWindow()
step(0.3)
check("another window of the app chosen: the card closes", f.closed)
other_window.close()
win.activateWindow()
step()

# ---------- add to playlist ----------

songs = [{"uri": f"spotify:track:{i}", "name": f"Song {i}", "album": {"name": "One Album"}} for i in range(12)]
lists = [{"id": n.lower(), "name": n, "total": 10} for n in ("Gym", "Rain", "Focus", "Party", "Old", "Road")]


def card(tracks):
    c = AddToPlaylist(win, tracks, lists)
    c.log = []
    c.add.connect(lambda p, t: c.log.append(("add", p["name"], len(t))))
    c.remove.connect(lambda p, t: c.log.append(("remove", p["name"], len(t))))
    c.new_playlist.connect(lambda t, n: c.log.append(("new", n, len(t))))
    return c


def rows(c) -> list:
    return [x if isinstance(x, str) else x.name for x in c.list.model().items]


def state(c, pid) -> str:
    return c.state(c.by_id[pid])[0]


def says(c) -> str:
    """The foot without its ways about: the right hand's way out, and where Tab brings the keys."""
    return c.foot.whole.removesuffix(", Tab for the list").removesuffix(", Backspace to close")


a = card(songs[:1])
check("the title names the song and says what happens", a.windowTitle() == 'Add "Song 0" to a playlist'
      and card(songs).windowTitle() == "Add 12 songs to a playlist", a.windowTitle())
a.set_membership("rain", 1)
a.set_membership("gym", 0)
a.show()
step()
check("those that have the song come first", rows(a) == ["in", "Rain", "rest", "Gym", "Focus", "Party", "Old", "Road"],
      f"{rows(a)}")
check("the cursor waits on the first that has not", a.item().name == "Gym")
check("said in words: in it, nothing, looking",
      [state(a, p) for p in ("rain", "gym", "old")] == ["in it", "", "looking..."])
a.set_membership("old", 1)
step()
check("before a key: rows may still change groups, the cursor stays on its playlist",
      rows(a)[:3] == ["in", "Rain", "Old"] and a.item().name == "Gym", f"{rows(a)}")
QTest.keyClick(a.box, K.Key_Down)
before, bar = rows(a), a.list.verticalScrollBar().value()
a.set_membership("road", 1)
a.set_membership("focus", 0)
step()
check("after a key: no row moves, the words change", rows(a) == before and a.item().name == "Focus"
      and state(a, "road") == "in it" and a.list.verticalScrollBar().value() == bar)
QTest.keyClick(a.box, K.Key_Return)
check("Enter adds, says so and counts it at once", a.log == [("add", "Focus", 1)] and state(a, "focus") == "added"
      and a.by_id["focus"].total == 11 and a.isVisible(), f"{a.log}")
a.set_membership("focus", 0)
check("an answer from before the change is not shown", state(a, "focus") == "added")
QTest.keyClick(a.box, K.Key_Return)
check("Enter again takes it out", a.log[-1] == ("remove", "Focus", 1) and state(a, "focus") == "removed"
      and a.by_id["focus"].total == 10)
QTest.keyClick(a.box, K.Key_Return)
kept_ = (a.by_id["focus"].total, a.by_id["focus"].inside)
a.failed("focus", "Spotify said no")
check("a refused change goes back and says why", state(a, "focus") == "Spotify said no"
      and a.by_id["focus"].total == 10 and a.by_id["focus"].inside == 0)
row = rows(a).index("Party")
mouse(a.list, row)
check("a click adds to one that is still being looked up", a.log[-1] == ("add", "Party", 1))
n = len(a.log)
mouse(a.list, row, Qt.MouseButton.RightButton)
check("a right click changes nothing", len(a.log) == n)
QTest.keyClicks(a.box, "ra")
check("typing filters at once", rows(a) == ["in", "Rain"] or rows(a)[:2] == ["in", "Rain"], f"{rows(a)}")
QTest.keyClicks(a.box, "iny days")
check("a name that matches nothing makes a new one", rows(a) == [] and a.item() == ""
      and a.fresh.model().line(0).label == 'New playlist "rainy days"', a.fresh.model().line(0).label)
QTest.keyClick(a.box, K.Key_Return)
check("it is made once, and shown at once", a.log[-1] == ("new", "rainy days", 1)
      and rows(a)[:2] == ["new", "rainy days"]
      and a.item().name == "rainy days" and not a.box.text())
n = len(a.log)
QTest.keyClick(a.box, K.Key_Return)
check("a second Enter makes no second one", len(a.log) == n)
a.playlist_made({"id": "new1", "name": "rainy days", "total": 1})
QTest.keyClick(a.box, K.Key_Return)
check("once it exists its row works like the others", a.log[-1] == ("remove", "rainy days", 1))
a.finish.setFocus()
step()
check("on done the foot says so", a.foot.whole == "Enter to close", a.foot.whole)
QTest.keyClick(a.finish, K.Key_Return)
check("Enter on done closes", a.closed)
step(0.05)
a.set_membership("gym", 1)
a.failed("gym")
check("an answer after closing does no harm", True)

a = card(songs[:1])
a.show()
step()
a.set_membership("gym", 1)              # the answer comes in the moment before Enter
QTest.keyClick(a.box, K.Key_Return)
check("Enter meant to add never takes out", a.log == [] and "already" in a.foot.whole, a.foot.whole)
QTest.keyClick(a.box, K.Key_Return)
check("the next Enter does", a.log == [("remove", "Gym", 1)])
a.reject()

a = card(songs)
a.set_membership("gym", {s["uri"] for s in songs[:3]})
a.set_membership("rain", 5)
a.show()
step()
check("part of the songs: in words", state(a, "gym") == "3 of 12 in it" and state(a, "rain") == "5 of 12 in it")
QTest.keyClick(a.box, K.Key_Return)
check("only the missing ones are added when they are known", a.log == [("add", "Gym", 9)]
      and a.by_id["gym"].total == 19)
check("the foot knows how many go out again", says(a) == 'Enter to take the 9 out of "Gym"', a.foot.whole)
QTest.keyClick(a.box, K.Key_Return)
check("the same ones go out again, the three stay", a.log[-1] == ("remove", "Gym", 9) and a.by_id["gym"].inside == 3)
QTest.keyClick(a.box, K.Key_Down)
QTest.keyClick(a.box, K.Key_Return)
check("all are added when only their number is known", a.log[-1] == ("add", "Rain", 12))
a.set_cursor(0)
QTest.keyClick(a.box, K.Key_Return)
check("without a typed name the album's name is taken", a.log[-1] == ("new", "One Album", 12), f"{a.log[-1]}")
a.reject()
a = AddToPlaylist(win, songs[:1], [])
a.show()
step()
check("no playlists yet: the new one is offered", a.item() == "" and a.height() < 300, f"{a.height()} px high")
a.reject()

lots = [{"id": str(i), "name": f"{word()} {i}", "total": i} for i in range(600)]
t = time.perf_counter()
a = AddToPlaylist(win, songs, lots)
a.show()
app.processEvents()
took = (time.perf_counter() - t) * 1000
t = time.perf_counter()
for i in range(600):
    a.set_membership(str(i), i % 13)
app.processEvents()
check("600 playlists: open in 30 ms, 600 answers in 50 ms", took < 30 and (time.perf_counter() - t) < 0.05,
      f"open {took:.1f} ms, answers {(time.perf_counter() - t) * 1000:.1f} ms")
a.reject()

a = card(songs[:1])
for button_or_key in ("right click", "Shift+Enter"):
    if button_or_key == "right click":
        mouse(a.fresh, 0, Qt.MouseButton.RightButton)
    else:
        a.show()
        a.set_cursor(0)
        QTest.keyClick(a.box, K.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    check(f"{button_or_key} on the first row makes no playlist", a.log == [], f"{a.log}")
a.set_membership("gym", 1)
QTest.keyClicks(a.box, "gym")
check("a typed name that has the song already: the foot says so", a.item().name == "Gym"
      and says(a) == '"Gym" has it already', a.foot.whole)
QTest.keyClick(a.box, K.Key_Return)
check("Enter after typing never takes a song out unasked", a.log == [] and "Enter again" in a.foot.whole, a.foot.whole)
QTest.keyClick(a.box, K.Key_Return)
check("asked, it does", a.log == [("remove", "Gym", 1)], f"{a.log}")
a.failed("gym")
a.set_membership("gym", 0)
check("after a refusal a new answer counts again", a.by_id["gym"].inside == 0 and state(a, "gym") == "not changed")
a.box.clear()
QTest.keyClicks(a.box, "brand new")
QTest.keyClick(a.box, K.Key_Return)
a.playlist_failed("brand new")
check("a new playlist that failed says so", says(a) == '"brand new" was not made. Enter to try again',
      a.foot.whole)
QTest.keyClick(a.box, K.Key_Return)
check("Enter tries it again", a.log[-2:] == [("new", "brand new", 1)] * 2, f"{a.log}")
a.box.clear()
QTest.keyClicks(a.box, "half made")
QTest.keyClick(a.box, K.Key_Return)
a.playlist_made({"id": "half", "name": "half made"})
a.failed("half")
check("made, but its songs refused: it says so, and Enter adds them to it", "songs are not in it" in state(a, "half")
      and says(a) == 'Enter to add it to "half made"', f"{state(a, 'half')} {a.foot.whole}")
QTest.keyClick(a.box, K.Key_Return)
check("... not to a second playlist", a.log[-1] == ("add", "half made", 1), f"{a.log[-2:]}")
QTest.keyClicks(a.box, "none in it")
QTest.keyClick(a.box, K.Key_Return)
a.playlist_made({"id": "none", "name": "none in it", "total": 0})
check("the same when only its total tells", "songs are not in it" in state(a, "none")
      and says(a) == 'Enter to add it to "none in it"', f"{state(a, 'none')} {a.foot.whole}")
a.reject()
some_ = [{"id": f"s{i}", "uri": f"spotify:track:s{i}", "name": f"S{i}"} for i in range(5)]
a = AddToPlaylist(win, some_, lists)
sent = []
a.add.connect(lambda p, t: sent.append((p["id"], [x["id"] for x in t])))
a.show()
QTest.keyClicks(a.box, "partly")
QTest.keyClick(a.box, K.Key_Return)
a.playlist_made({"id": "part", "name": "partly", "total": 3})
half_said = (state(a, "part"), says(a))
QTest.keyClick(a.box, K.Key_Return)
check("some of its songs refused: how many are in, and Enter adds the others", half_said
      == ("3 of 5 in it", 'Enter to add the 2 missing to "partly"') and sent == [("part", ["s3", "s4"])],
      f"{half_said} {sent}")
a.reject()
f = Finder(win, ix)
f.show()
mark = f.box.mark
empty_ = mark.isVisible()
QTest.keyClicks(f.box, "night")
there = mark.isVisible()
said_ = QAccessible.queryAccessibleInterface(mark).text(QAccessible.Text.Name)
QTest.mouseClick(mark, Qt.MouseButton.LeftButton)
check("the x empties the box: 24 px high and more, named, only there while there is text", not empty_ and there
      and said_ == "clear" and min(mark.width(), mark.height()) >= 24 and f.box.text() == "" and not mark.isVisible()
      and f.focusWidget() is f.box, f"{mark.size()} {said_!r} {empty_} {there} {f.box.text()!r}")
f.reject()
off = []
for size_ in (9, 11, 14, 18):
    app.setStyleSheet(theme.stylesheet(colours, size=size_))
    f = Finder(win, ix)
    f.show()
    f.box.setText("xxxx")
    f.box.deselect()
    step()
    shot = f.box.grab().toImage()
    ground = shot.pixel(1, 1)
    x_, half = f.box.mark.x(), f.box.width() // 3

    def middle(left: int, right: int) -> float:
        rows_ = [y for y in range(f.box.height() - 4) if any(shot.pixel(x, y) != ground for x in range(left, right))]
        return (rows_[0] + rows_[-1]) / 2
    ch_ = f.box.fontMetrics().horizontalAdvance("x")
    off += [(size_, middle(2 * ch_, 4 * ch_), middle(x_, x_ + f.box.mark.width()))]
    f.reject()
app.setStyleSheet(theme.stylesheet(colours))
check("the x stands level with the letters", all(abs(a_ - b_) <= 1.5 for _s, a_, b_ in off), str(off))
a = AddToPlaylist(win, [], lists)
a.show()
QTest.keyClick(a.box, K.Key_Return)
check("no songs: nothing to do, and it says so", says(a) == "No songs to add", a.foot.whole)
a.reject()
a = AddToPlaylist(win, [{}], [{}, {"id": "x", "name": "one\ntwo", "total": None}, {"id": "x", "name": None}])
sent = []
a.new_playlist.connect(lambda t, n: sent.append(n))
a.show()
a.set_cursor(1)
QTest.keyClick(a.box, K.Key_Return)
check("a playlist without an id cannot be changed or made", sent == [], f"{sent}")
check("a line break in a name stays on one line", "\n" not in a.list.model().line(2).label)
high = a.foot.sizeHint().height()
a.set_cursor(2)
check("the foot stays one line high too", a.foot.sizeHint().height() == high and "one two" in a.foot.text(),
      a.foot.text())
a.reject()

# ---------- the left hand: Tab to the rows ----------

SCAN = {"w": 0x11, "a": 0x1E, "s": 0x1F, "d": 0x20, "i": 0x17, "k": 0x25, "l": 0x26}


def key(k, text: str = "", held: bool = False) -> None:
    """A key to whatever has the keys: a letter by its place, with the text its layout gives it."""
    place = SCAN.get(k, 0) if isinstance(k, str) else 0
    code = k if not isinstance(k, str) else K(ord(k.upper()))
    w = app.focusWidget() or app.activeWindow()
    app.sendEvent(w, QKeyEvent(QEvent.Type.KeyPress, code, Qt.KeyboardModifier.NoModifier, place, 0, 0,
                               text or (k if isinstance(k, str) else ""), held))
    step()


def finder(text: str = "", keymap=None) -> Finder:
    c = Finder(win, ix)
    c.keymap = keymap or c.keymap
    c.got = []
    c.picked.connect(lambda e, menu: c.got.append((e.label, menu)))
    c.show()
    c.activateWindow()
    step()
    QTest.keyClicks(c.box, text)
    return c


f = finder("night")
still = f.found.viewport().grab().toImage()
key(K.Key_Tab)
check("Tab gives the keys to the rows, and the row says so", f.in_rows() and f.found.hasFocus() and f.cursor == 0
      and f.found.viewport().grab().toImage() != still)
check("the foot names the left hand's keys and the way back", f.foot.whole == "D to play, A for the box", f.foot.whole)
key("s")
key("s")
key("w")
check("S and W move there, nothing is typed", f.cursor == 1 and f.box.text() == "night", f"{f.cursor} {f.box.text()!r}")
key(K.Key_Down)
check("the arrows too, and the foot follows the hand", f.cursor == 2 and f.foot.whole
      == "Enter to play, Shift+Enter for its menu, Left for the box", f.foot.whole)
key("w")
key("a")
check("A goes back to the box", f.focusWidget() is f.box and f.foot.whole.endswith("Tab for the list")
      and f.box.text() == "night" and not f.closed, f.foot.whole)
key(K.Key_Tab)
key(K.Key_Tab)
check("Tab goes back too", f.focusWidget() is f.box)
key(K.Key_Tab)
key("x")
check("any other letter returns to the box and is typed", f.focusWidget() is f.box and f.box.text() == "nightx")
key(K.Key_Backspace)
key(K.Key_Tab)
for _ in range(len(f.stops) - 1):
    key("s")
check("the keys go along into the next list", f.search.hasFocus() and f.item().kind == "search" and f.in_rows())
key("s")
key("s")
key("d", held=True)
check("a held D picks nothing", not f.closed and f.got == [])
key("d")
check("D picks the row", f.closed and f.got == [("Night Drive", False)], f"{f.got}")
step()
f = finder("night")
key(K.Key_Tab)
key("w", "z")
key("w", "z")
check("on another layout the keys keep their place (AZERTY: Z moves up)", f.in_rows() and f.box.text() == "night"
      and f.cursor == len(f.stops) - 2, f"{f.cursor}")
key("i", "é")
check("and a letter is typed as that layout has it", f.box.text() == "nighté", f.box.text())
key(K.Key_Escape)
check("Esc closes from anywhere", f.closed)
step()
own = {**f.keymap, "up": ["i"], "down": ["k"], "open": ["l"], "back": ["a"]}
f = finder("night", own)
key(K.Key_Tab)
key("k")
at_ = f.cursor
key("l")
check("keys changed in keymap.toml count", at_ == 1 and f.got == [("Night Drive", False)], f"{at_} {f.got}")
step()
f = finder()
key(K.Key_Tab)
check("no rows: Tab leaves the keys in the box", f.focusWidget() is f.box and "Tab" not in f.foot.whole, f.foot.whole)
key("s")
key(K.Key_Backspace, held=True)
check("Backspace held down empties the box and stops there", f.box.text() == "" and not f.closed)
key(K.Key_Backspace, held=True)
check("... however long it is held", not f.closed)
key(K.Key_Backspace)
check("Backspace in an empty box closes: the right hand's way out", f.closed)
step()
f = Finder(win, ix, few[:3])
f.show()
f.activateWindow()
step()
check("and the foot tells the right hand", f.foot.whole == "Enter to run, Backspace to close, Tab for the list", f.foot.whole)
QTest.mouseClick(f, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(3, f.height() - 3))
check("a click on the card's edge leaves the keys in the box", f.focusWidget() is f.box)
QTest.mouseClick(f.leave, Qt.MouseButton.LeftButton)
check("the finder has a word to close it", f.closed and f.leave.text() == "close (Esc)" and f.result() == 0)
step()

a = card(songs[:1])
a.set_membership("gym", 0)
a.show()
a.activateWindow()
step()
key(K.Key_Tab)
key("s")
key("d")
check("add card, left hand alone: Tab, S, D adds", a.log == [("add", "Rain", 1)] and a.box.text() == ""
      and a.in_rows(), f"{a.log} {a.box.text()!r}")
check("the foot goes on from there", a.foot.whole == 'D to take it out of "Rain", A for the box', a.foot.whole)
key("w")
key("w")
key("d")
check("W up to the new playlist, D makes it; the keys go along to its row", a.log[-1][0] == "new"
      and a.item().name == "Song 0" and a.list.hasFocus(), f"{a.log} {a.foot.whole}")
key("a")
QTest.keyClicks(a.box, "gym")
key(K.Key_Tab)
key("d")
key("p")
check("after a pick the next letter looks for the next playlist", a.log[-1] == ("add", "Gym", 1) and a.box.text() == "p",
      f"{a.log[-1]} {a.box.text()!r}")
a.box.clear()
back_ = QKeyEvent(QEvent.Type.KeyPress, K.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
app.sendEvent(app.focusWidget(), back_)
step()
check("Shift+Tab reaches done", a.finish.hasFocus() and a.foot.whole == "D to close", a.foot.whole)
app.sendEvent(app.focusWidget(), back_)
step()
check("... and the rows", a.in_rows())
app.sendEvent(app.focusWidget(), back_)
step()
check("... and the box again", a.focusWidget() is a.box)
app.sendEvent(app.focusWidget(), back_)
key("s")
check("S on done goes to the rows", a.in_rows() and a.box.text() == "")
a.finish.setFocus()
ended = []
a.finished.connect(ended.append)
key("d")
check("D presses done", ended == [1], f"{ended}")
step()

# ---------- closing, often and suddenly ----------

other = QWidget()
other.show()
step()
cards = [Finder(other, ix), card(songs), AddToPlaylist(other, songs, lists)]
for c in cards:
    c.show()
cards[2].set_membership("gym", 12)          # its timer runs
other.resize(500, 500)
delete(other)
step(0.2)
try:
    cards[2].set_membership("rain", 1)
    cards[2].failed("rain")
    cards[2].playlist_made({"id": "y", "name": "y"})
    cards[2].playlist_failed("y")
    check("the window gone under an open card: late answers do no harm", True)
except RuntimeError as e:
    check("the window gone under an open card: late answers do no harm", False, str(e))
cards[1].reject()


def alive() -> tuple:
    step()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    return len(app.allWidgets()), sum(isinstance(o, (pal.FlatCard, pal.Rows, pal._Outside)) for o in gc.get_objects())


del cards, c, a, f
start = alive()
for i in range(50):
    x = Finder(win, ix, few[:5]) if i % 2 else card(songs)
    x.show()
    QTest.keyClicks(x.box, "ni")
    x.reject()
    step()
del x
end = alive()
check("opened and closed 50 times: nothing is left behind", end <= start, f"widgets, cards before {start}, after {end}")

# ---------- for everyone ----------

f = Finder(win, ix)
f.show()
f.box.setText("night")
step()
model = f.found.model()
check("a screen reader hears the whole row", model.data(model.index(1), Qt.ItemDataRole.AccessibleTextRole)
      == "Night Drive, playlist, 3 songs" and f.box.accessibleName() and f.accessibleName() == "Find and do")
check("the search row is set apart from the results", f.search.model().line(0).apart)
f.box.setText("n" * 500)
check("a pasted page is cut to what a name can be", len(f.box.text()) == f.LONGEST)
check("nothing found: the foot says so", f.foot.whole.startswith("Nothing of yours matches. Enter to search Spotify"),
      f.foot.whole)
f.box.setText("song")
step()
own = f.found.verticalScrollBar()
f.found.slider.setValue(30)
check("the scroll bar scrolls, over the rows and not beside them", own.value() == 30 and f.found.slider.isVisible()
      and f.found.viewport().width() == f.found.width() and f.search.slider.isHidden())
f.box.setText("night")
f.foot.resize(f.foot.fontMetrics().horizontalAdvance("0") * 40, f.foot.height())
check("too narrow: the foot leaves out whole parts, never the way to the list", f.foot.text()
      == "Enter to play, Tab for the list", f.foot.text())
f.foot.resize(f.foot.fontMetrics().horizontalAdvance("0") * 28, f.foot.height())
check("narrower still: the rest gives way to it", f.foot.text().startswith("Enter") and f.foot.text().endswith(
      "…, Tab for the list"), f.foot.text())
heights = []
for size in (9, 11, 14, 18):
    app.setStyleSheet(theme.stylesheet(colours, size=size))
    step(0.03)
    heights.append((f.height(), f.found.row_height()))
    inside = f.rect().contains(f.foot.parentWidget().geometry())
    check(f"text size {size}: the rows grow with it, all of the card shows", f.found.row_height() >
          f.found.fontMetrics().height() and inside and f.search.geometry().bottom() < f.foot.parentWidget().y(),
          f"card {f.width()} x {f.height()}, row {f.found.row_height()}")
check("a larger text makes larger rows", heights == sorted(set(heights)), f"{heights}")
f.reject()
weak = []
for name in theme.all_themes():
    c = theme.colours(name)
    app.setStyleSheet("")
    css = pal.palette_css(c)
    v = {k: css.split(f"qproperty-{k}: ")[1].split(";")[0] for k in ("ink", "quiet", "match", "current")}
    for k in ("ink", "quiet", "match"):
        low = min(theme.contrast(v[k], c.panel), theme.contrast(v[k], v["current"]))
        if low < 4.4 or not QColor(v[k]).isValid():
            weak.append(f"{name} {k} {low:.1f}")
    if theme.distance(v["current"], c.panel) < theme.SEEN * 0.95:
        weak.append(f"{name}: the current row does not show")
check("every text is readable (4.5:1) and the current row shows in every theme", not weak,
      f"{len(theme.all_themes())} themes; {weak[:6]}")

print(f"\n{failed} failed" if failed else "\nall passed")
sys.exit(1 if failed else 0)
