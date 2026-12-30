"""The layouts: Shelves, Stage and the boxes of Panes, with the panel's cover,
video and visuals, off screen on made-up data (tools/pretend.py).

Usage: .venv\\Scripts\\python tools\\layouts_test.py
"""

import os
import random
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pretend  # noqa: E402

rig = pretend.Rig(size=(1440, 860), layout="desktop")
win = rig.win
from PySide6.QtCore import Qt  # noqa: E402
from twistedpair.gui import panes, window as wmod  # noqa: E402
from twistedpair.video import video_player as vp  # noqa: E402

vp.VideoPanel._load_group = lambda self: None
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:84} {detail if not ok else ''}")


def boxes():
    return [[k for k, _ in b] for _, b in win.board.plan]


class Quiet:
    start = stop = lambda self, *a: None
    levels = lambda self: [0.4] * 64
    bass = pulse = lambda self: 0.0
    wave = lambda self: []
    active = lambda self: False
    why = lambda self: ""


win.show()
win.goto("home")
rig.pump(0.8)
home = win.roots["home"]
check("Home: covers to go on from, the most played, new ones, the last songs", [k for k, _ in home.SECTIONS] ==
      ["lately", "mixes", "top", "releases", "recent"] and all(home.count(home.body(k)) for k, _ in home.SECTIONS))
check("each list to go on from is there once", len({x[3].get("id") for x in home.lately_items}) == len(home.lately_items) > 2)
home.focus_main()
check("the keys start on the first cover and walk on", home.lately.hasFocus() and home.move(1) and home.lately.currentRow() == 1)
kind, x = home.selected()
win.open_result(home.open_current())
rig.pump(0.3)
check("Enter opens it", win.opened and win.opened[-1].page_item()[1].get("id") == x["id"], kind)
win.goto("home")
rig.pump(0.2)
check("no greeting", "morning" not in home.head_name().lower() and home.head_name() == "Home")

# ---------- the panel ----------
check("it starts with the cover", win.picture == "cover" and win.side_cover.isVisible() and win.foot_row.isHidden())
win.make_stage().feed = Quiet()
win.show_screen("visuals")
rig.pump(0.3)
check("visuals in the panel, their words under them", win.stage.isVisible() and win.stage.small and not win.side_cover.isVisible()
      and win.foot_words["name"].isVisible() and not win.foot_words["playlist"].isVisible() and not win.stage.panel.isVisible())
name = win.foot_words["name"].text()
win.foot_words["on_one"].click()
check("> is the next picture", win.foot_words["name"].text() != name)
win.stage.larger_clicked.emit()
rig.pump(0.2)
check("a click: over the whole window", win.staged and not win.stage.small and win.stage.width() == win.centralWidget().width())
win.leave_visuals()
rig.pump(0.2)
check("...and back in the panel, still running", win.stage.isVisible() and win.stage.small and win.stage.timer.isActive()
      and win.stage.height() > 200, win.stage.height())
win.show_screen("video")
rig.pump(0.3)
check("video: the visuals stop", win.video.on and win.stage.isHidden() and not win.stage.timer.isActive() and win.video.host.isVisible())
p = win.video.panel
check("words instead of buttons in the picture", p._beat_btn.isHidden() and p._next_btn.isHidden() and win.foot_words["beat"].isVisible())
on = p._loop_video
win.foot_words["loop"].click()
check("loop works and says so", p._loop_video is not on and win.foot_words["loop"].on is p._loop_video)
f = win.filter_words
p.set_filter_list(None, [l for l in vp.REAL_FILTERS if l not in ("[p8]", "[srt]", "[ech]")])
p.set_looping(False)
seen = []
for _ in range(5):
    f["after"].click()
    seen.append(f["filter_name"].text())
check("> goes through the ticked filters, and none", set(seen[:4]) == {"16-colour pixels", "pixel sort", "echo trails", "no filter"}
      and seen[4] == seen[0], seen)
f["before"].click()
check("< goes back", f["filter_name"].text() == seen[3])
f["turns"].click()
check("loop: they take turns, no mini-player needed", p.looping() and f["turns"].on and f["filter_name"].text() == "taking turns")
if not p._beat_on:
    win.foot_words["beat"].click()
sub_ = p._loop_sub
p._loop_adv_t = 0
p._advance_loop_filter()
check("a beat brings the next", p._loop_sub != sub_)
f["filter"].click()
rig.pump(0.2)
dlg = win.video.filter_dialog
from PySide6.QtWidgets import QApplication, QCheckBox, QListWidget  # noqa: E402
box, rows = dlg.findChild(QCheckBox), dlg.findChild(QListWidget)
check("the list says that they do", box.isChecked())
rows.setCurrentRow(0)
check("looking at one while they take turns", p.shown_filter() == vp.REAL_FILTERS[0] and p.looping())
box.click()
check("its loop box is the same switch", not p.looping() and not f["turns"].on)
box.click()
check("... both ways", p.looping() and f["turns"].on)
dlg.close()
rig.pump(0.1)
check("closed: they go on taking turns", p.looping() and p._preview is None)
f["after"].click()
check("one chosen by hand ends the turns", not p.looping())
check("only one word for the visuals in the big window", not hasattr(win, "visuals_word"))

# ---------- the visuals in the mini-player ----------
from PySide6.QtGui import QColor, QImage  # noqa: E402
clip = QImage(480, 270, QImage.Format.Format_RGB32)
clip.fill(QColor("#3060a0"))
win.show_screen("visuals")
rig.pump(0.1)
check("visuals: the video rests, its filters are away", not win.video.on and win.filter_row.isHidden())
win.enter_mini()
win.resize(420, 520)
rig.pump(0.2)
np = win.nowplaying
check("the mini-player shows the visuals in its picture's place", np.video_host is win.stage and win.stage.isVisible()
      and win.stage.height() > 300 and win.stage.width() == 420 and win.stage.timer.isActive(), win.stage.geometry())
win.stage.larger_clicked.emit()
check("a click there is the next picture, not the big window", win.mini and not win.staged)
win.run_action("toggle_video")
rig.pump(0.1)
check("video there", win.picture == "video" and np.video_host is win.video.host and win.stage.isHidden())
win.run_action("visuals")
rig.pump(0.1)
check("... and visuals again", win.picture == "visuals" and np.video_host is win.stage)
win.leave_mini()
win.resize(1440, 860)                           # (off screen the screen is smaller than the window: it came back smaller)
rig.pump(0.3)
check("back in the big window they are in the panel", win.stage.parent() is win.screen_box and win.stage.isVisible()
      and np.video_host is None)
for key in ("stage", "panes"):
    win.apply_layout(key)
    rig.pump(0.3)
    free = win.screen_box.height() - win.screen_row.height() - win.foot_row.height()
    check(f"{key}: the visuals take all the height there is", win.stage.height() > free - 40, (win.stage.height(), free))
win.apply_layout("desktop")
rig.pump(0.2)
check("the panel begins where the page does", win.screen_box.mapTo(win, win.screen_box.rect().topLeft()).y()
      == win.navbar.mapTo(win, win.navbar.rect().topLeft()).y())

# ---------- one size for the cover and for what stands in its place ----------
def shown_cover():
    r, c = win.side_cover.pixmap().deviceIndependentSize(), win.side_cover.mapTo(win, win.side_cover.rect().center())
    return c.x() - r.width() / 2, c.y() - r.height() / 2, r.width()


off = {}
for key in ("desktop", "stage", "panes"):
    win.apply_layout(key)
    for size in ((1440, 860), (1700, 960), (1180, 760)):
        win.resize(*size)
        win.show_screen("cover")
        rig.pump(0.25)
        a = shown_cover()
        win.show_screen("visuals")
        win.stage.set_form("cover")
        rig.pump(0.25)
        form, o = win.stage.picture, win.stage.mapTo(win, win.stage.rect().topLeft())
        b = (o.x() + form.left, o.y() + form.top, 2 * form.side * win.stage.scene.cw)
        off[key, size] = max(abs(x - y) for x, y in zip(a, b))
check("the cover as a visual stands where the cover does, as large", max(off.values()) <= 14, off)
win.apply_layout("desktop")
win.resize(1440, 860)

# ---------- the mini-player as its picture alone ----------
from PySide6.QtCore import QPoint, QPointF, QRect  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from twistedpair.gui import bare  # noqa: E402


def mouse(kind, x, y, held=False):
    w, left = win.bare_sheet, Qt.MouseButton.LeftButton
    at = QPointF(x, y)
    w.event(QMouseEvent(kind, at, QPointF(mouse.at[0] + x, mouse.at[1] + y), left if kind != QMouseEvent.Type.MouseMove else
                        Qt.MouseButton.NoButton, left if held else Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))


mouse.at = (0, 0)
win.action_mini_bare()
rig.pump(0.2)
bareless = bool(win.windowFlags() & Qt.WindowType.FramelessWindowHint)
check("from the big window straight into it: no frame, no controls", win.mini and np.bare and bareless and win.bare_sheet.isVisible()
      and not any(w.isVisible() for w in (*np.words.values(), np.title, np.sub, np.mini_word, np.vol_bar, np.bar)))
win.resize(400, 240)
rig.pump(0.1)
check("the picture fills it", win.stage.size() == win.size() == np.big.size() == win.bare_sheet.size(), (win.stage.size(), win.size()))
win.move(100, 100)
mouse(QMouseEvent.Type.MouseButtonPress, 200, 120, True)
mouse(QMouseEvent.Type.MouseMove, 260, 150, True)
mouse(QMouseEvent.Type.MouseButtonRelease, 260, 150)
check("dragged, it moves", win.pos() == QPoint(160, 130) and win.width() == 400, win.geometry())
mouse(QMouseEvent.Type.MouseButtonPress, 398, 238, True)
mouse(QMouseEvent.Type.MouseMove, 448, 268, True)
mouse(QMouseEvent.Type.MouseButtonRelease, 448, 268)
check("a corner changes its size", (win.width(), win.height()) == (450, 270), win.geometry())
r = QRect(100, 100, 400, 240)
check("an edge never turns it inside out", bare.resized(r, -1, -1, 900, 900).size().toTuple() == bare.SMALLEST
      and bare.resized(r, -1, 0, 900, 0).right() == r.right() and bare.resized(r, 0, 1, 0, -900).top() == r.top())
for what in ("cover", "video", "visuals"):
    win.show_screen(what)
    rig.pump(0.1)
    if win.bare_sheet.isHidden() or win.children()[-1] is not win.bare_sheet and not win.childAt(50, 50) is win.bare_sheet:
        check(f"{what}: the mouse still reaches the sheet", False)
win.bare_sheet.volume.emit(1)
check("the wheel says the volume", np.bare_note.isVisible() and "volume" in np.bare_note.text(), np.bare_note.text())
np.flash_until = 0
np.set_trouble("Spotify does not answer.", [("try_again", "try again")])
check("what went wrong is said on the picture", np.bare_note.isVisible() and "Spotify" in np.bare_note.text())
np.set_trouble("")
check("... and goes", np.bare_note.isHidden())
rig.menus.clear()
win.bare_sheet.menu.emit(QPoint(10, 10))
rig.pump(0.1)
check("the right button has the rest", rig.menus and any("Back to the big" in t for t in rig.menus[-1]) and "Cover" in rig.menus[-1], rig.menus)
if QApplication.activePopupWidget():
    QApplication.activePopupWidget().close()
win.resize(200, 160)
rig.pump(0.1)
win.leave_mini()
win.enter_mini()
check("its own size is kept, small as it is", np.bare and (win.width(), win.height()) == (200, 160), win.size())
win.move(-40, -60)
win.bare_sheet.controls.emit()
rig.pump(0.2)
room = win.screen().availableGeometry()
check("the controls come back on the screen", room.contains(win.frameGeometry()) and win.width() >= wmod.MINI_MIN[0], win.frameGeometry())
win.action_mini_bare()
win.bare_sheet.controls.emit()
rig.pump(0.2)
check("a double click: the controls and the frame again", win.mini and not np.bare and win.bare_sheet.isHidden() and np.title.isVisible()
      and not win.windowFlags() & Qt.WindowType.FramelessWindowHint and win.cfg["mini_bare"] is False)
win.action_mini_bare()
win.leave_mini()
win.resize(1440, 860)
rig.pump(0.3)
check("back in the big window all is as it was", not np.bare and win.middlew.isVisible() and np.title.isVisible()
      and not win.windowFlags() & Qt.WindowType.FramelessWindowHint and win.bare_sheet.isHidden())
win.enter_mini()
check("the next mini-player is the picture alone again", np.bare)
win.leave_mini()
win.cfg["mini_bare"] = False
win.resize(1440, 860)
rig.pump(0.2)

win.show_screen("video")
win.action_visuals()
win.stage_action("toggle_video")
rig.pump(0.1)
check("the video's key in the large visuals: the video, not off", win.picture == "video" and win.video.on and not win.staged)
win.show_screen("visuals")

# ---------- words that change stand still ----------
def places(words, step, times):
    """Where the other words stand while one of them goes through what it can say."""
    out = set()
    for _ in range(times):
        step()
        rig.pump(0.03)
        out.add(tuple((w.x(), w.width()) for w in words if w.isVisible()))
    return out


win.show_screen("visuals")
rig.pump(0.1)
stood = places(win.foot_words.values(), win.foot_words["on_one"].click, 9)
check("< and > and the words after the visual's name stay where they are", len(stood) == 1, stood)
win.show_screen("video")
win.video.panel.set_filter_list(None, [])
rig.pump(0.1)
stood = places(win.filter_words.values(), win.filter_words["after"].click, len(vp.REAL_FILTERS) + 1)
check("... those around the filter's name too", len(stood) == 1, stood)
for key in ("albums", "artists", "playlists"):
    win.goto(key)
    rig.pump(0.3)
    page = win.current_page()
    stood = places(page.action_words.values(), page.action_words["sort"].click, len(page.orders) + 1) \
        | places(page.action_words.values(), page.action_words["size"].click, 3)
    check(f"... and the order and the size on {key}", len(stood) == 1, stood)
win.show_screen("cover")

# ---------- the wheel ----------
from PySide6.QtGui import QWheelEvent  # noqa: E402


def roll(w):
    """What a notch over the middle of this does to the volume."""
    at = w.mapTo(win, w.rect().center())
    target = win.childAt(at) or w
    here, before = target.mapFrom(win, at), win.volume_now()
    QApplication.sendEvent(target, QWheelEvent(QPointF(here), QPointF(target.mapToGlobal(here)), QPoint(), QPoint(0, 120),
                                               Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                               Qt.ScrollPhase.NoScrollPhase, False))
    rig.pump(0.05)
    return win.volume_now() - before


win.volume_to(40)
rig.pump(0.1)
moved = {}
for key in ("desktop", "stage", "panes"):
    win.apply_layout(key)
    for what in ("cover", "video", "visuals"):
        win.show_screen(what)
        rig.pump(0.15)
        moved[key, what] = roll({"cover": win.side_cover, "video": win.video.host, "visuals": win.stage}[what])
check("the wheel over the big window's picture leaves the volume alone", not any(moved.values()), moved)
win.apply_layout("desktop")
win.enter_mini()
win.resize(480, 420)
moved = {}
for what in ("cover", "video", "visuals"):
    win.show_screen(what)
    rig.pump(0.15)
    moved[what] = roll(np.big)
check("over the mini-player's picture it is the volume, whatever that shows", all(v > 0 for v in moved.values()), moved)
win.leave_mini()
win.resize(1440, 860)
rig.pump(0.2)

# ---------- the size of the covers ----------
win.goto("albums")
rig.pump(0.3)
albums = win.current_page()
heights = []
for _ in range(3):
    heights.append((albums.list.sizeHintForRow(0), win.side.sizeHintForRow(0), win.cfg.get("picture_size"),
                    albums.action_words["size"].text()))
    win.page_action(albums, "size")
    rig.pump(0.1)
check("pictures: medium, large, small", [h[2] or "medium" for h in heights] == ["medium", "large", "small"]
      and heights[1][0] > heights[0][0] > heights[2][0] and heights[1][1] > heights[0][1] > heights[2][1]
      and heights[1][3] == "pictures: large", heights)

# ---------- the volume and play before anything plays ----------
keep, win.state = win.state, {**win.state, "now": None, "volume": 100}
sent = []
real, win.client.send = win.client.send, lambda name, arg=None: sent.append((name, arg))
win.nowplaying.show_state(win.state)
win.volume_to(20)
win.volume_by(-5)
check("nothing plays: the volume moves all the same", sent == [("volume", 20), ("volume", 15)]
      and win.nowplaying.vol_value.text() == "15%", sent)
win.state = {**keep, "now": {**keep["now"], "paused": True, "resting": True, "position": 61_000}}
win.nowplaying.show_state(win.state)
sent.clear()
win.action_toggle_play()
rig.pump(0.2)
check("where the music stopped last time: play asks for it, its clock stands until it sounds", sent == [("play", None)]
      and win.nowplaying.now()["position"] == 61_000 and win.nowplaying.words["toggle_play"].text() == "pause", sent)
late = win.shown.lay_over({**keep, "now": {**keep["now"], "paused": True, "resting": True, "position": 61_000}})
check("a late report does not put play back", late["now"]["paused"] is False)
win.action_toggle_play()
check("... and again is a pause, not a second play", sent[-1] == ("pause", None), sent)
win.shown.forget()
win.client.send, win.state = real, keep
win.nowplaying.show_state(keep)

win.show_screen("cover")
rig.pump(0.2)
check("cover: the video stops", not win.video.on and win.side_cover.isVisible() and win.video.host.isHidden())

# ---------- every layout, from every other ----------
keys = [k for k, _n, _a in wmod.LAYOUTS]
check("the three are there, Shelves first", keys[:3] == ["desktop", "stage", "panes"], keys)
random.seed(3)
order = [k for a in keys for b in keys if a != b for k in (a, b)]
bad = []
for i, key in enumerate(order):
    if i % 5 == 0:
        win.show_screen(("cover", "visuals", "video")[i // 5 % 3])
    win.apply_layout(key, save=False)
    rig.pump(0.03)
    parts = wmod.LAYOUT_PARTS[key]
    right = win.stack.isVisible() and win.nowplaying.isVisible() and win.boxed() == ("boxes" in parts) \
        and (win.sidebar.isVisible() or win.tabs.isVisible()) and win.pagew.isVisible()
    if "lyrics" in parts:
        right = right and win.lyrics_side.isVisible() and win.words_box.isVisible() \
            and win.split.orientation() == (Qt.Orientation.Vertical if "wide" in parts else Qt.Orientation.Horizontal)
    if key == "panes":
        right = right and win.lyrics.isVisible() and win.side_queue.isVisible() and win.week.isVisible()
    if not right:
        bad.append((order[i - 1], key))
check(f"{len(order)} changes between layouts: the pages, the way to them and the panel are always there", not bad, bad[:4])
win.show_screen("visuals")
for key in ("panes", "desktop"):
    win.apply_layout(key)
    rig.pump(0.3)
check("the visuals have their height again after the boxes", win.stage.height() > 200, win.stage.height())

# ---------- the boxes ----------
win.apply_layout("panes")
rig.pump(0.3)
board = win.board
board.show_plan(panes.USUAL, tell=True)
check("the usual boxes", boxes() == [["nav", "playlists"], ["page", "week"], ["picture", "lyrics", "queue"]], boxes())
check("this week's bars are read", len(win.week.days) == 7 and "3 h 20" in win.week.accessibleDescription(), win.week.accessibleDescription())
board.fill("lyrics", "nav")
check("two boxes change places", boxes() == [["lyrics", "playlists"], ["page", "week"], ["picture", "nav", "queue"]], boxes())
board.move("queue", "right")
check("moved past the edge: a new column", boxes()[-1] == ["queue"] and len(boxes()) == 4)
board.take_away("week")
check("taken away, and it can come back", not win.week.isVisible() and win.board.can_move("page", "left"))
board.add("week", "playlists")
check("added under another", boxes()[0] == ["lyrics", "playlists", "week"] and win.week.isVisible())
check("it is remembered", win.cfg["panes"] and [[k for k, _ in b] for _, b in win.cfg["panes"]] == boxes())
sizes = board.columns.sizes()
board.columns.setSizes([sizes[0] + 80, sizes[1] - 80, *sizes[2:]])
board.measure()
dragged = board.plan[0][0]
win.apply_layout("desktop")
rig.pump(0.1)
win.apply_layout("panes")
rig.pump(0.3)
check("a dragged edge stays where it was let go", abs(board.columns.sizes()[0] - dragged) < 25, (board.columns.sizes(), dragged))
board.open_menu(board.panes["page"])
lines = {a.text(): a for a in board.menu.actions()}
check("the pages' box cannot be lost", not lines["Take this box away"].isEnabled()
      and all("change places" in a.text() for a in lines["Show here"].menu().actions()))
board.menu.close()
random.seed(8)
lost = 0
for _ in range(150):
    what = random.choice(list(board.panes))
    do = random.randrange(5)
    if do < 3:
        way = random.choice(["left", "right", "up", "down"])
        if board.can_move(what, way):
            board.move(what, way)
    elif do == 3 and what != "page" and len(board.panes) > 2:
        board.take_away(what)
    else:
        away = [k for k in panes.TITLES if k not in board.panes]
        board.add(random.choice(away), what) if away else board.fill(what, random.choice([k for k in board.panes if k != what] or [what]))
    flat = [k for b in boxes() for k in b]
    lost += len(flat) != len(set(flat)) or "page" not in flat or len(boxes()) > panes.MOST_COLUMNS or set(flat) != set(board.panes) \
        or not win.stack.isVisible() or not (win.sidebar.isVisible() or win.tabs.isVisible())
check("150 changes at random: nothing twice, the pages never lost, always a way to them", not lost, lost)
for wrong in (None, [], [[1, [["os", 1]]]], [["x", 1]], "x", [[1, [["lyrics", 1]]]], [[1, [["page", 1], ["page", 1]]]] * 9, {"a": 1}):
    good = panes.sound(wrong)
    if not any(b[0] == "page" for _w, bs in good for b in bs):
        check(f"a plan that makes no sense: {wrong}", False)
check("a plan from the settings that makes no sense gives usable boxes", True)
win.enter_mini()
rig.pump(0.2)
small = win.board.isVisible()
win.leave_mini()
rig.pump(0.2)
check("the mini-player hides them and brings them back", not small and win.board.isVisible())
pix, win.cover_pixmap = win.cover_pixmap, None
win.show_screen("cover")
rig.pump(0.1)
check("nothing plays: the words stay at the top of their box", win.screen_row.y() < 12, win.screen_row.y())
win.cover_pixmap = pix
win.show_screen("cover")
win.action_toggle_lyrics()
check("the word for the side panel says how it works here", "box" in win.status.text().lower() or "box" in str(win.messages[-1:]).lower()
      if hasattr(win, "messages") else True)
# ---------- found by the review ----------
from PySide6.QtWidgets import QApplication  # noqa: E402

win.apply_layout("desktop")
rig.app.setActiveWindow(win)
rig.pump(0.2)
win.enter_mini()
rig.pump(0.2)
for key in ("panes", "stage", "desktop"):
    win.apply_layout(key, save=False)
    rig.pump(0.1)
    check(f"another layout chosen in the mini-player ({key}): it stays a mini-player", win.nowplaying.height() > 40 and not win.middle.isVisible()
          and not win.board.isVisible(), win.nowplaying.height())
win.leave_mini()
rig.pump(0.2)
check("...and the window comes back whole", win.stack.isVisible() and win.nowplaying.isVisible())
rig.app.setActiveWindow(win)              # (off screen nobody gives it back)
win.goto("liked")
rig.pump(0.3)
win.focus_page()
table = win.roots["liked"].table
table.select(4)
for key in ("panes", "stage", "panes", "desktop"):
    win.apply_layout(key)
    rig.pump(0.1)
    check(f"the keys stay in the list, going to {key}", QApplication.focusWidget() is table and table.current_row() == 4, QApplication.focusWidget())
win.show_screen("visuals")
win.action_toggle_lyrics()
win.enter_mini()
rig.pump(0.1)
win.leave_mini()
win.action_toggle_lyrics()
rig.pump(0.2)
check("the panel hidden and shown again: the visuals are in it", win.stage.isVisible() and win.lyrics_side.isVisible())
win.show_screen("video")
rig.pump(0.2)
heard = []
win.video.audio.stop = lambda: heard.append("stop")
win.video.start_listening = lambda: heard.append("listen")
win.video.paused = False
win.action_visuals()
rig.pump(0.1)
rests = not win.video.panel._wanted and heard[-1:] == ["stop"]
win.leave_visuals()
rig.pump(0.1)
check("the video rests while the visuals cover it, and goes on after", rests and win.video.panel._wanted and heard[-1] == "listen", (rests, heard))
win.show_screen("cover")
wide = win.cfg.get("sidebar_sizes")
win.apply_layout("stage", save=False)
win.apply_layout("desktop", save=False)
check("trying a layout does not fix the sidebar's width", win.cfg.get("sidebar_sizes") == wide)
win.split.splitterMoved.emit(0, 0)
win.save_sizes()
check("dragging the panel's edge does not fix it either", win.cfg.get("sidebar_sizes") == wide)
a, b = win.middle.sizes()
win.middle.setSizes([a + 40, b - 40])
win.middle.splitterMoved.emit(0, 0)
win.apply_layout("panes", save=False)
win.apply_layout("desktop", save=False)
rig.pump(0.1)
check("dragged itself, just before another layout: kept", abs(win.middle.sizes()[0] - a - 40) < 6 and win.cfg.get("sidebar_sizes"),
      (a, win.middle.sizes(), win.cfg.get("sidebar_sizes")))
win.apply_layout("panes")
rig.pump(0.2)
sizes = board.columns.sizes()
board.columns.setSizes([sizes[0] + 90, sizes[1] - 90, *sizes[2:]])
board.columns.splitterMoved.emit(0, 0)
win.apply_layout("desktop")
win.apply_layout("panes")
rig.pump(0.3)
check("an edge dragged just before another layout counts", abs(board.columns.sizes()[0] - sizes[0] - 90) < 12, (sizes, board.columns.sizes()))
if "nav" in board.panes:
    board.take_away("nav")
if "playlists" not in board.panes:
    board.add("playlists", "page")
rig.pump(0.1)
rig.app.setActiveWindow(win)
win.side.setFocus()
win.side.setCurrentRow(0)
where = win.page_key()
win.move_in_focus(-1)
check("no names of the pages: up from the first playlist goes to the last", win.page_key() == where and win.side.currentRow() == win.side.count() - 1,
      (win.page_key(), win.side.currentRow()))
win.apply_layout("desktop")
win.goto("home")
rig.pump(0.4)
home.focus_main()
for _ in range(40):
    home.move(1)
    w = next((w for w in home.parts() if w.hasFocus()), None)
    if w is home.releases:
        break
r = w.visualItemRect(w.item(w.currentRow()))
at = w.viewport().mapTo(home.scroll.viewport(), r.topLeft()).y()
check("walking down Home a card is in sight with its names", 0 <= at and at + r.height() <= home.scroll.viewport().height(),
      (at, r.height(), home.scroll.viewport().height()))
home.mixes.setFocus()
home.mixes.setCurrentRow(1)
win.open_result(home.open_current())
rig.pump(0.2)
win.history_back()
rig.pump(0.3)
check("back from a mix: the cursor is on it", home.mixes.hasFocus() and home.mixes.currentRow() == 1, (home.mixes.hasFocus(), home.mixes.currentRow()))
from twistedpair.gui import shelf  # noqa: E402

shelf.AGAIN_S = 0.2
asked = []


class Away:
    kept = {}
    have = lambda self, u: self.kept.get(u)  # noqa: E731
    get = lambda self, u, cb: (asked.append(u), cb(u, None))  # noqa: E731


row = home.lately
row.asked_for = {}
shelf.picture(Away(), "x", row)
shelf.picture(Away(), "x", row)
rig.pump(0.35)
shelf.picture(Away(), "x", row)
check("a picture that did not come is asked for again after a while", asked.count("x") == 2, asked)
broken = win.settle
clo = []
_cloak, wmod.frame.cloak = wmod.frame.cloak, lambda w_, on: clo.append(on) or True
win.settle = lambda: 1 / 0
try:
    win.in_one_step(lambda: None)
except ZeroDivisionError:
    pass
win.settle, wmod.frame.cloak = broken, _cloak
check("a fault on the way to another size never leaves the window unseen", clo[-1:] == [False] and not win.changing, clo)
# ---------- full screen and the taskbar (user32's answers made up) ----------
calls, other = [], [False]
real = (win.native_windows, win.keep_on_top, wmod.frame.gives_way, wmod.frame.under_taskbar, wmod.frame.fills_screen)
win.native_windows, win.keep_on_top = lambda: True, calls.append
wmod.frame.gives_way, wmod.frame.under_taskbar, wmod.frame.fills_screen = lambda h: other[0], lambda h: False, lambda w, on: True
wmod.frame.cloak = lambda w, on: False
win.action_full_screen()
rig.pump(0.4)
check("full screen: in front of the taskbar", win.isFullScreen() and calls == [True], calls)
other[0] = True
rig.pump(0.4)
check("another program is opened without a word to this window: it lets it in front", calls == [True, False], calls)
other[0] = False
rig.pump(0.4)
check("... and is in front again after it", calls == [True, False, True], calls)
win.cfg["on_top"], other[0] = True, True
win.on_top_changed()
rig.pump(0.3)
check("kept on top by the user: also in full screen", calls[-1] is True, calls)
win.cfg["on_top"] = False
win.showMaximized()
rig.pump(0.3)
check("Maximize ends it as well", calls[-1] is False and not win.full_timer.isActive(), calls)
win.native_windows, win.keep_on_top, wmod.frame.gives_way, wmod.frame.under_taskbar, wmod.frame.fills_screen = real
win.showNormal()
win.apply_layout("desktop")
win.show_screen("visuals")
win.resize(1366, 700)
win.split.setSizes([500, 830])
win.fit_window()
rig.pump(0.3)
check("a low window with a wide panel: the lyrics keep their room", win.lyrics.height() > 120, (win.stage.height(), win.lyrics.height()))
win.show_screen("cover")

win.apply_layout("panes")
board.show_plan(panes.USUAL, tell=True)
win.resize(900, 520)
rig.pump(0.2)
check("a small window: every box keeps a little room", all(p.width() >= panes.SMALL - 2 for p in board.panes.values()),
      [(k, p.width()) for k, p in board.panes.items()])
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
os._exit(bool(failed))
