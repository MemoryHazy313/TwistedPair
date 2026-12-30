"""Headless test of the desktop app (PySide6) against the running
daemon. Commands and library changes are recorded, never sent; Spotify-backed
routes are answered offline (tools/offline_spotify.py); the user's settings
are never written; no window appears (QT_QPA_PLATFORM=offscreen).

Usage: .venv\\Scripts\\python tools\\gui_test.py
"""

import os
import sys
import time
import warnings
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
warnings.filterwarnings("ignore", category=DeprecationWarning)      # setActiveWindow: the only way off screen
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")     # the liked mark in details
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from twistedpair import config, keylayout  # noqa: E402
from twistedpair.client import DaemonError  # noqa: E402
from offline_spotify import LiveCall, OfflineSpotify  # noqa: E402

saves = []
config.update = lambda **changes: saves.append(changes)      # recorded, never written
config.save = lambda cfg: None
import webbrowser  # noqa: E402
webbrowser.open = lambda *a, **k: print(f"NOTE  the app wanted to open the browser: {a[:1]} (not done)") or True
_us = next((h for h in keylayout.installed_layouts() if (h or 0) & 0xFFFF == 0x0409), None)

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QPushButton, QApplication, QLineEdit, QMenu  # noqa: E402
from twistedpair.gui import client as cmod  # noqa: E402
from twistedpair.gui import pages, window as wmod  # noqa: E402

offline = OfflineSpotify()
live_calls, sent, posted = [], [], []
_real_call = cmod.daemon_call


def guarded(port, method, path, body=None, timeout=5):
    if method != "GET":
        posted.append((path, body))
        return {"done": True}
    try:
        faked = offline.answer(path, lambda p: _real_call(port, "GET", p, None, timeout))
    except LiveCall as e:
        live_calls.append(str(e))
        raise DaemonError(str(e))
    return faked if faked is not None else _real_call(port, method, path, body, timeout)


cmod.daemon_call = guarded
cmod.DaemonClient.send = lambda self, name, arg=None: sent.append((name, arg))
cmod.start_daemon = lambda: print("NOTE  the app wanted to start the daemon (not done in the test)")
cmod.DaemonClient.start_daemon_again = lambda self: print("NOTE  the app wanted to start the daemon (not done)")
wmod.MainWindow.confirm = lambda self, *a: True          # dialogs would block: a yes
wmod.MainWindow.ask_text = lambda self, title, label, text="", ok="save": "Test name"
menus = []
_real_popup = QMenu.popup


def _record_popup(self, *a, **k):            # record the menu's entries, then close it at once
    menus.append([x.text() for x in self.actions()])
    self.close()


QMenu.popup = _record_popup

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:60} {detail}")


app = QApplication([])
cfg = config.load()
cfg.update(video_on=True, mini_lyrics=True, bar_lyric=True, show_sidebar=True, show_lyrics=True,
           home_hidden=[], sidebar_sizes=None, panel_sizes=None, stage_sizes=None, panes=None,
           picture_size="medium")   # the user's own switches must not steer the checks
win = wmod.MainWindow(cfg)                                          # (video_on True: it must not start by itself)
win.show()


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def press(key, scan=0, text="", mods=Qt.KeyboardModifier.NoModifier):
    w = app.focusWidget() or win
    app.sendEvent(w, QKeyEvent(QEvent.Type.KeyPress, key, mods, scan, 0, 0, text))
    pump(0.1)


def wait_loaded(page, secs=15):
    end = time.time() + secs
    while time.time() < end and not page.loaded:
        pump(0.1)
    return page.loaded


# ---------- milestone 1: the window, the state, keys, the now-playing bar ----------
for _ in range(60):                             # up to 6 s: the daemon may be busy with another client
    pump(0.1)
    if win.state is not None:
        break
check("the state arrived from the daemon", win.state is not None, f"version {(win.state or {}).get('version')}")
pump(1.6)
win.client.state.disconnect(win.on_state)       # from here the state is the test's own: someone may be using the player
check("the video does not start by itself, whatever it was last time", win.video is None)
if win.state is not None and not win.now():
    # nothing playing on this PC: a song is pretended so seeking and the volume have something to act on
    # (its lyrics are in the cache first: the daemon must not ask LRCLIB for "Song" by "A")
    win.lyrics_cache["fake"] = {"status": "none", "source": None, "offset_ms": 0, "plain": None, "synced": None}
    win.state["now"] = {"id": "fake", "uri": "spotify:track:fake", "name": "Song", "artists": [{"id": None, "name": "A"}],
                        "album": {"name": "Al", "uri": None, "image": None}, "duration": 120_000, "position": 10_000,
                        "paused": True, "local": True, "volume": 30, "shuffle": False, "repeat_mode": 0,
                        "device_name": "test"}
    win.nowplaying.show_state(win.state)
    print("NOTE  nothing is playing here: a song is pretended for the seek and volume checks")
check("the now-playing bar shows a song or a message", win.nowplaying.title.text() != "", win.nowplaying.title.text())
win.goto("liked")
liked = win.roots["liked"]
check("Liked Songs loads", wait_loaded(liked) and liked.model.rowCount() > 0, f"{liked.model.rowCount()} rows")
win.sidebar.setFocus()
pump(0.1)
row0 = win.sidebar.currentRow()
press(Qt.Key.Key_Down)
check("Down moves the page list", win.sidebar.currentRow() == (row0 + 1) % win.sidebar.count())
press(Qt.Key.Key_Up)
press(Qt.Key.Key_Return)
check("Enter goes into the page; the title takes the accent", app.focusWidget() is liked.table
      and liked.title_label.property("inside") == "true")
press(Qt.Key.Key_S, scan=0x1F, text="s")
press(Qt.Key.Key_S, scan=0x1F, text="s")
check("S moves down in the list", liked.table.current_row() == 2, f"row {liked.table.current_row()}")
first_before = liked.model.track_at(0)["name"]
liked.table.horizontalHeader().sectionClicked.emit(1)       # a click on the title column
titles = [pages.fold(liked.model.track_at(i)["name"]) for i in range(liked.model.rowCount())]     # accents and signs do not count
check("a click on the title header sorts by title", liked.model.sort_key == "title" and titles == sorted(titles)
      and liked.table.horizontalHeader().isSortIndicatorShown(), f"{titles[:3]}")
liked.table.horizontalHeader().sectionClicked.emit(1)
check("a second click reverses the sort", liked.model.sort_reverse
      and pages.fold(liked.model.track_at(0)["name"]) == max(titles))
liked.table.horizontalHeader().sectionClicked.emit(0)
check("a click on # puts the list's own order back", liked.model.sort_key is None
      and liked.model.track_at(0)["name"] == first_before)
check("the cursor stayed on its song through the sorts", liked.table.current_row() == 2,
      f"row {liked.table.current_row()}")
n0 = len(sent)
press(Qt.Key.Key_Return)
check("Enter on a song plays it in the Liked context", sent[n0:] and sent[-1][0] == "play_context"
      and sent[-1][1].get("context_uri") == "liked", f"{sent[n0:]}")
rep = win.nowplaying.words["cycle_repeat"]
turns = 0
while rep.text() != "repeat one" and turns < 3:
    win.action_cycle_repeat()
    turns += 1
pump(0.1)
check("'repeat one' gets its room in the bar", rep.text() == "repeat one" and rep.width() >= rep.sizeHint().width(),
      f"{rep.text()} {rep.width()} of {rep.sizeHint().width()}")
while rep.text() != "repeat":
    win.action_cycle_repeat()
press(Qt.Key.Key_Slash, scan=0x35, text="/")
check("/ opens Search with the box focused", isinstance(app.focusWidget(), QLineEdit)
      and app.focusWidget() is win.roots["search"].box)
press(Qt.Key.Key_Escape)
check("Esc leaves the box", app.focusWidget() is not win.roots["search"].box)
search = win.roots["search"]
check("with nothing searched yet, Esc goes back to the page before", win.page_key() == "liked", win.page_key())
win.action_search()
search.box.setFocus()                           # typed, as a user does
search.box.setText("bones")
search.run()
pump(2.5)
heads = [search.tree.topLevelItem(i).text(0).split()[0] for i in range(search.tree.topLevelItemCount())]
check("a search lists songs, albums, artists and playlists", heads[:4] == ["Songs", "Albums", "Artists", "Playlists"],
      f"{heads}")
check("the cursor lands on the first song, not the heading", search.selected()[0] == "track",
      f"{search.selected()[0]}")
n0 = len(sent)
press(Qt.Key.Key_Return)
check("Enter on a result plays it with the songs after it", sent[n0:] and sent[-1][0] == "play_context"
      and sent[-1][1].get("uris"), f"{sent[n0:][:1]}")
rows = search.rows()
more = next((r for r in rows if r.data(0, Qt.ItemDataRole.UserRole)[0] == "more"), None)
if more is not None:
    kind = more.data(0, Qt.ItemDataRole.UserRole)[1]
    before = len(search.results[kind]["items"])
    search.tree.setCurrentItem(more)
    press(Qt.Key.Key_Return)
    pump(2.0)
    check("Enter on 'more' loads the next page of that kind", len(search.results[kind]["items"]) > before,
          f"{before} -> {len(search.results[kind]['items'])}")
    check("the cursor stays on the list after more", search.tree.currentItem() is not None)
search.box.setText("https://open.spotify.com/track/" + search.results["track"]["items"][0]["id"] + "?si=abc")
search.run()
pump(2.0)
check("a pasted song link shows the song", search.header.text() == "From the link"
      and search.selected()[0] == "track", f"{search.header.text()}")
for key, scan, text, want in ((Qt.Key.Key_Space, 0x39, " ", "toggle"), (Qt.Key.Key_E, 0x12, "e", "next"),
                              (Qt.Key.Key_Q, 0x10, "q", "prev"), (Qt.Key.Key_Period, 0x34, ".", "next"),
                              (Qt.Key.Key_Comma, 0x33, ",", "prev")):
    pump(0.4)                                   # quick presses are one jump (checked below): these are single ones
    win.shown.forget()                          # as if the player had confirmed the song before
    win.nowplaying.set_wait("")
    if win.state["now"]:
        win.state["now"]["position"] = 10_000   # previous then starts the song again: a plain "prev"
        win.position_is_now()
        win.nowplaying.show_state(win.state)
    press(key, scan=scan, text=text)
    check(f"{text.strip() or 'Space'} sends {want}", sent and sent[-1][0] == want, f"{sent[-1:]}")
press(Qt.Key.Key_Right, mods=Qt.KeyboardModifier.ShiftModifier)
check("Shift+Right seeks", sent[-1][0] == "seek", f"{sent[-1]}")
press(Qt.Key.Key_Up, mods=Qt.KeyboardModifier.ShiftModifier)
check("Shift+Up turns the volume up", sent[-1][0] == "volume", f"{sent[-1]}")
check("the hint line names the keys", "Space" in win.hints.text() and "search" in win.hints.text())
n0 = len(sent)
before_name = win.now()["name"]
st_now = win.state["now"]
st_now["next"] = [{"uri": "spotify:track:nxt", "id": "nxt", "name": "The Coming Song", "artists": ["Someone"],
                   "album": {"name": "Soon", "uri": None, "image": None}, "duration": 100_000}]
pump(0.4)
press(Qt.Key.Key_E, scan=0x12, text="e")
check("E shows the coming song at once, before Spotify answers", sent[-1][0] == "next"
      and win.nowplaying.full["title"].startswith("The Coming Song") and win.now()["position"] < 1000,
      f"{win.nowplaying.full['title']!r}")
win.shown.forget()                              # the song plays: the player has confirmed it
win.state["now"]["position"] = 10_000
win.position_is_now()
win.nowplaying.show_state(win.state)
pump(0.4)
press(Qt.Key.Key_Q, scan=0x10, text="q")
check("Q a few seconds in shows the same song from the start", win.nowplaying.full["title"].startswith("The Coming Song")
      and win.now()["position"] < 1000)
check("the bar has a mini word with a tooltip", win.nowplaying.mini_word.isVisible()
      and win.nowplaying.mini_word.text() == "mini" and "Tab" in win.nowplaying.mini_word.toolTip())
win.nowplaying.mini_word.click()
pump(0.2)
m_in = win.mini and win.nowplaying.mini_word.text() == "back"
win.nowplaying.mini_word.click()
pump(0.2)
check("the mini word goes into the mini-player and back", m_in and not win.mini)
vb = win.nowplaying.vol_bar
n0 = len(sent)
app.sendEvent(vb, QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(5, 6), vb.mapToGlobal(QPointF(5, 6)),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
app.sendEvent(vb, QMouseEvent(QEvent.Type.MouseMove, QPointF(vb.width() / 2, 6), vb.mapToGlobal(QPointF(vb.width() / 2, 6)),
                              Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
moved = [c for c in sent[n0:] if c[0] == "volume"]
app.sendEvent(vb, QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(vb.width() / 2, 6), vb.mapToGlobal(QPointF(vb.width() / 2, 6)),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
check("dragging the volume bar changes the volume as it goes", moved and 40 <= moved[-1][1] <= 60, f"{moved[-1:]}")
sb = win.nowplaying.bar
n0 = len(sent)
app.sendEvent(sb, QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(5, 6), sb.mapToGlobal(QPointF(5, 6)),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
app.sendEvent(sb, QMouseEvent(QEvent.Type.MouseMove, QPointF(sb.width() / 2, 6), sb.mapToGlobal(QPointF(sb.width() / 2, 6)),
                              Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
during = [c for c in sent[n0:] if c[0] == "seek"]
app.sendEvent(sb, QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(sb.width() / 2, 6), sb.mapToGlobal(QPointF(sb.width() / 2, 6)),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
after = [c for c in sent[n0:] if c[0] == "seek"]
check("dragging the song bar seeks once, when let go", not during and len(after) == 1, f"{after}")
app.setActiveWindow(win)                        # off screen the remade native window is not activated by itself
if not win.hints.isVisible():                   # the user's own setting may have them hidden
    win.action_toggle_hints()
press(Qt.Key.Key_H, scan=0x23, text="h")
hidden = not win.hints.isVisible()
press(Qt.Key.Key_H, scan=0x23, text="h")
check("H hides the hints and brings them back", hidden and win.hints.isVisible(),
      f"hidden {hidden}, visible {win.hints.isVisible()}")

# ---------- milestone 2: pages opened from pages, menus, the queue, the library ----------
win.goto("playlists")
pl = win.roots["playlists"]
check("Playlists load into the tree", wait_loaded(pl) and pl.tree.topLevelItemCount() > 0,
      f"{pl.tree.topLevelItemCount()} rows")
win.focus_page()
pump(0.1)
while pl.current() is None and pl.tree.currentItem() is not None:      # past a folder row
    pl.move(1)
own = pl.current()
check("a playlist is under the cursor", own is not None, f"{(own or {}).get('name')}")
press(Qt.Key.Key_Return)
pump(0.3)
page = win.current_page()
check("Enter opens the playlist on top of the page", isinstance(page, pages.PlaylistPage) and len(win.opened) == 1)
check("the playlist loads (or says it cannot be listed)", wait_loaded(page), f"{page.model.rowCount()} rows")
pump(0.3)                                       # the fresh answer after the kept one
pid = page.playlist.get("id")
check("the playlist asks for the kept songs (no Spotify call) and the fresh ones",
      f"/api/playlist/{pid}/kept" in offline.calls and f"/api/playlist/{pid}" in offline.calls)
resets = []
count_reset = lambda: resets.append(1)          # noqa: E731
page.model.modelReset.connect(count_reset)
page.populate({"playlist": page.playlist, "readable": page.readable, "tracks": list(page.model.tracks)}, None)
check("a fresh answer with the same songs leaves the rows as they are", not resets, f"{len(resets)} resets")
page.model.modelReset.disconnect(count_reset)
check("the breadcrumb shows where we are", "Playlists  >" in page.title_label.text(), page.title_label.text())
check("the navigation row shows the trail with back lit", win.back_word.isEnabled() and not win.forward_word.isEnabled()
      and [w.text() for w in win.crumb_widgets if isinstance(w, QPushButton)] == ["Playlists"]
      and win.nav_title.text() == page.page_title, f"{[w.text() for w in win.crumb_widgets]}")
n0 = len(sent)
page.action_words["play"].click()
pump(0.1)
check("the play word plays the whole playlist, shuffle off, in one command", len(sent) == n0 + 1
      and sent[-1][0] == "play_context" and sent[-1][1].get("context_uri") == page.playlist.get("uri")
      and sent[-1][1].get("shuffle") is False, f"{sent[n0:]}")
n0 = len(sent)
page.action_words["shuffle"].click()
pump(0.1)
uris = [t["uri"] for t in page.model.tracks]
check("the shuffle word starts it at a random song with shuffle on", len(sent) == n0 + 1
      and sent[-1][1].get("shuffle") is True and (not uris or sent[-1][1].get("offset_uri") in uris),
      f"{sent[n0:]}")
opened_page = page
press(Qt.Key.Key_A, scan=0x1E, text="a")
check("A goes back to Playlists", not win.opened and win.current_page() is pl)
check("forward is lit now, back is not", win.forward_word.isEnabled())
win.history_forward()
pump(0.2)
check("forward brings the same playlist page back without loading again", win.current_page() is opened_page
      and len(win.opened) == 1)
from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402


def click_list_row(lst, row):
    """A real press and release on a row of a list (the app's own filter sees the press)."""
    vp_ = lst.viewport()
    c = QPointF(lst.visualItemRect(lst.item(row)).center())
    for kind_, held in ((QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                        (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
        app.sendEvent(vp_, QMouseEvent(kind_, c, vp_.mapToGlobal(c), Qt.MouseButton.LeftButton, held,
                                       Qt.KeyboardModifier.NoModifier))


click_list_row(win.sidebar, win.sidebar.currentRow())         # a click on the page already chosen
pump(0.2)
check("a click on the chosen sidebar page returns to its list", not win.opened and win.current_page() is pl)
win.history_back()
pump(0.2)
check("back from there is the playlist again", win.current_page() is opened_page)
win.crumb_widgets[0].click()
pump(0.2)
check("the first word of the trail goes to the list", not win.opened and win.current_page() is pl)
pl.tree.itemActivated.emit(pl.tree.currentItem(), 0)        # what a double click sends (item and column)
pump(0.3)
check("a double click on a playlist opens it", isinstance(win.current_page(), pages.PlaylistPage))
vp = win.current_page().table.viewport()
ev = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(5, 5), vp.mapToGlobal(QPointF(5, 5)),
                 Qt.MouseButton.BackButton, Qt.MouseButton.BackButton, Qt.KeyboardModifier.NoModifier)
app.sendEvent(vp, ev)
pump(0.2)
check("the mouse's back button goes back", not win.opened and win.current_page() is pl)
win.history_forward()
pump(0.2)
menus_before = len(menus)
rect = pl.tree.visualItemRect(pl.tree.currentItem())
pl.tree.customContextMenuRequested.emit(rect.center())      # a right click on the row
pump(0.2)
check("a right click on a row opens its item menu", len(menus) == menus_before + 1
      and any("playlist" in x.lower() or "Open" in x for x in menus[-1]),
      f"{menus[-1][:4] if menus[menus_before:] else 'no menu'}")

win.goto("albums")
al = win.roots["albums"]
check("Albums load", wait_loaded(al) and al.list.count() > 0, f"{al.list.count()} albums")
win.focus_page()
press(Qt.Key.Key_D, scan=0x20, text="d")
pump(0.3)
page = win.current_page()
check("D opens the album", isinstance(page, pages.AlbumPage) and wait_loaded(page) and page.model.rowCount() > 0,
      f"{type(page).__name__} {getattr(page, 'model', None) and page.model.rowCount()} tracks")
press(Qt.Key.Key_Escape)
check("Esc goes back to Albums", not win.opened)
# an artist's name in a track list is a link
win.goto("liked")
win.focus_page()
pump(0.1)
tbl = liked.table
row = next((r for r in range(min(40, liked.model.rowCount()))
            if any(isinstance(a, dict) and a.get("id") for a in liked.model.track_at(r).get("artists") or [])), None)
if row is not None:
    tbl.scrollTo(liked.model.index(row, 2))
    r = tbl.visualRect(liked.model.index(row, 2))
    opt = pages.QStyleOptionViewItem(); tbl.initViewItemOption(opt); opt.rect = r
    tr = tbl.delegate.text_rect(opt, liked.model.index(row, 2))
    pt = QPointF(tr.x() + 4, tr.center().y())
    app.sendEvent(tbl.viewport(), QMouseEvent(QEvent.Type.MouseMove, pt, tbl.viewport().mapToGlobal(pt),
                                              Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                              Qt.KeyboardModifier.NoModifier))
    pump(0.05)
    check("hovering an artist's name underlines it and shows the hand", tbl.hover is not None
          and tbl.hover[3] == "artist" and tbl.viewport().cursor().shape() == Qt.CursorShape.PointingHandCursor,
          f"{tbl.hover and tbl.hover[3:]}")
    want = tbl.hover[4] if tbl.hover else None
    app.sendEvent(tbl.viewport(), QMouseEvent(QEvent.Type.MouseButtonPress, pt, tbl.viewport().mapToGlobal(pt),
                                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                              Qt.KeyboardModifier.NoModifier))
    check("the press alone opens nothing: it may be the start of a drag", win.current_page() is liked)
    app.sendEvent(tbl.viewport(), QMouseEvent(QEvent.Type.MouseButtonRelease, pt, tbl.viewport().mapToGlobal(pt),
                                              Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                                              Qt.KeyboardModifier.NoModifier))
    pump(0.3)
    page = win.current_page()
    check("a click on the name opens that artist", isinstance(page, pages.ArtistPage) and want is not None
          and page.artist.get("id") == want.get("id"), f"{type(page).__name__}")
    press(Qt.Key.Key_Escape)
    pump(0.1)
    tbl.set_hover(None)
else:
    print("SKIP  no liked song with an artist id in the first rows")

win.goto("artists")
ar = win.roots["artists"]
check("Artists load", wait_loaded(ar) and ar.list.count() > 0, f"{ar.list.count()} artists")
win.focus_page()
press(Qt.Key.Key_Return)
pump(0.3)
page = win.current_page()
check("Enter opens the artist with songs or releases", isinstance(page, pages.ArtistPage) and wait_loaded(page)
      and (page.model.rowCount() > 0 or page.releases.count() > 0),
      f"{page.model.rowCount() if isinstance(page, pages.ArtistPage) else '-'} songs, "
      f"{page.releases.count() if isinstance(page, pages.ArtistPage) else '-'} releases")
if isinstance(page, pages.ArtistPage) and page.model.rowCount() and page.releases.count():
    page.table.setFocus()
    page.table.select(page.model.rowCount() - 1)
    pump(0.1)
    press(Qt.Key.Key_Down)
    check("Down past the last song moves into the releases", page.releases.hasFocus())
if isinstance(page, pages.ArtistPage) and page.albums_total > len(page.albums):
    more_row = page.releases.count() - 1
    page.releases.setFocus()
    page.releases.setCurrentRow(more_row)
    n_before = len(page.albums)
    press(Qt.Key.Key_Return)
    pump(2.0)
    check("Enter on 'more releases' loads the next page of them", len(page.albums) > n_before,
          f"{n_before} -> {len(page.albums)} of {page.albums_total}")
elif isinstance(page, pages.ArtistPage):
    print(f"NOTE  the artist's releases fit one page ({len(page.albums)}); the more row is not shown")
if isinstance(page, pages.ArtistPage):
    check("the artist page has play and shuffle words when it has songs",
          ("play" in page.action_words) == (page.model.rowCount() > 0))
press(Qt.Key.Key_Backspace)
check("Backspace goes back to Artists", not win.opened)

win.goto("queue")
q = win.roots["queue"]
check("the Queue page loads", wait_loaded(q), f"{q.list.count()} rows")
win.goto("devices")
dv = win.roots["devices"]
check("the Devices page loads", wait_loaded(dv), f"{dv.list.count()} devices")
win.goto("home")
home = win.roots["home"]
wait_loaded(home)
for _ in range(30):                             # Home loads again on every visit: the fresh rows, not the start's
    if not win.now() or (home.model.notes or [""])[0] == "now":
        break
    pump(0.1)
check("Home shows Recently played with the song now first", home.loaded and home.model.rowCount() > 0
      and (home.model.notes[0] == "now" or not win.now()), f"{home.model.rowCount()} rows")
win.goto("history")
check("History loads with when it was played", wait_loaded(win.roots["history"]) and
      (win.roots["history"].model.notes or [""])[0] != "", f"{(win.roots['history'].model.notes or [''])[0]}")
win.goto("top")
check("Top loads with play counts", wait_loaded(win.roots["top"]), f"{win.roots['top'].model.rowCount()} rows")

# the item menu on a song, recorded instead of shown
win.goto("liked")
win.focus_page()
pump(0.1)
press(Qt.Key.Key_R, scan=0x13, text="r")
check("R opens the item menu for the selected song", menus and "Play next" in menus[-1] and "Add to queue" in menus[-1]
      and "Copy link" in menus[-1], f"{menus[-1:] }")
t = liked.table.current_track()
n0 = len(posted)
win.queue_songs([t])
pump(0.3)
check("Add to queue posts the song to the queue", posted[n0:] and posted[-1][0] == "/api/queue/action"
      and posted[-1][1]["op"] == "add" and posted[-1][1]["track"]["uri"] == t["uri"])
n0 = len(posted)
win.toggle_saved("track", t)
pump(0.3)
check("Like posts a save with the song", posted[n0:] and posted[-1][0] == "/api/library/action"
      and posted[-1][1]["op"] in ("save", "unsave") and posted[-1][1]["uri"] == t["uri"])
win.toggle_saved("track", t)              # back as it was
press(Qt.Key.Key_G, scan=0x22, text="g")
check("G opens the app menu with the pages and the switches", menus and "Go to" in menus[-1] and "Playback" in menus[-1]
      and "View" in menus[-1], f"{menus[-1:]}")
win.action_filter()
pump(0.1)
check("the filter box appears with the focus", liked.filter.isVisible() and app.focusWidget() is liked.filter)
liked.filter.setText("zzzzqqq")
pump(0.1)
check("the filter narrows the list", liked.model.rowCount() == 0)
press(Qt.Key.Key_Escape)
check("Esc leaves the box with the filter kept", liked.filter.isVisible() and liked.model.rowCount() == 0
      and app.focusWidget() is liked.table)
press(Qt.Key.Key_Escape)
check("Esc on the list clears the filter", not liked.filter.text() and liked.model.rowCount() > 0)
liked.filter.setFocus()                         # the box is always there, above the list
press(Qt.Key.Key_B, scan=0x30, text="b")
check("the filter box above the list takes typing", liked.filter.isVisible() and liked.filter.text() == "b"
      and app.focusWidget() is liked.filter, f"{liked.filter.text()!r}")
press(Qt.Key.Key_Down)
check("Down in the filter goes to the first match, the filter kept", app.focusWidget() is liked.table
      and liked.filter.text() == "b" and liked.table.current_row() == 0)
press(Qt.Key.Key_Escape)
pump(0.1)
n0 = len(posted)
first_uri = liked.model.track_at(0)["uri"]
r0 = liked.table.visualRect(liked.model.index(0, 5))
app.sendEvent(liked.table.viewport(), QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(r0.center()),
                                                  liked.table.viewport().mapToGlobal(QPointF(r0.center())),
                                                  Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                                  Qt.KeyboardModifier.NoModifier))
pump(0.1)
check("a click on the heart column likes or unlikes that song", len(posted) > n0
      and posted[-1][0] == "/api/library/action" and posted[-1][1]["uri"] == first_uri,
      f"{posted[n0:][:1]}")
r1 = liked.table.visualRect(liked.model.index(1, 0))
app.sendEvent(liked.table.viewport(), QMouseEvent(QEvent.Type.MouseMove, QPointF(r1.center()),
                                                  liked.table.viewport().mapToGlobal(QPointF(r1.center())),
                                                  Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                                  Qt.KeyboardModifier.NoModifier))
pump(0.05)
check("hovering a row's number shows the play mark", liked.model.hover_row == 1
      and liked.model.data(liked.model.index(1, 0)) == pages.PLAYING)
r1_plays = win.current_song().get("uri") == liked.model.track_at(1)["uri"]    # the real player's song: then it pauses
n0 = len(sent)
app.sendEvent(liked.table.viewport(), QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(r1.center()),
                                                  liked.table.viewport().mapToGlobal(QPointF(r1.center())),
                                                  Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                                  Qt.KeyboardModifier.NoModifier))
pump(0.1)
check("a click on the number plays that song", sent[n0:] and (sent[-1][0] == "toggle" if r1_plays else
      sent[-1][0] == "play_context" and sent[-1][1].get("offset_uri") == liked.model.track_at(1)["uri"]),
      f"{sent[n0:][:1]}")
vpt = liked.table.viewport()
r2 = liked.table.visualRect(liked.model.index(2, 0))
n0 = len(sent)
for kind_ in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
              QEvent.Type.MouseButtonRelease):
    held = Qt.MouseButton.LeftButton if kind_ != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    app.sendEvent(vpt, QMouseEvent(kind_, QPointF(r2.center()), vpt.mapToGlobal(QPointF(r2.center())),
                                   Qt.MouseButton.LeftButton, held, Qt.KeyboardModifier.NoModifier))
pump(0.1)
plays = [c for c in sent[n0:] if c[0] == "play_context"]
check("a double click on a number plays the song once", len(plays) == 1, f"{len(plays)} plays")
playing_row = next((r for r in range(liked.model.rowCount()) if liked.model.track_at(r)["uri"] == liked.model.playing_uri), None)
if playing_row is not None:
    liked.table.scrollTo(liked.model.index(playing_row, 0)); pump(0.05)
    rp = liked.table.visualRect(liked.model.index(playing_row, 0))
    liked.model.set_hover_row(playing_row)
    mark = liked.model.data(liked.model.index(playing_row, 0))
    want = pages.PAUSE if liked.model.paused else pages.PLAYING
    check("the playing song's mark says its state (play while playing, pause while paused)", mark == want,
          f"{mark!r} paused={liked.model.paused}")
    n0 = len(sent)
    app.sendEvent(liked.table.viewport(), QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(rp.center()),
                                                      liked.table.viewport().mapToGlobal(QPointF(rp.center())),
                                                      Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                                      Qt.KeyboardModifier.NoModifier))
    pump(0.1)
    check("on the playing song the number is the pause mark and a click pauses or resumes",
          mark in (pages.PAUSE, pages.PLAYING) and sent[n0:] and sent[-1][0] in ("toggle", "play", "pause"), f"{mark} {sent[n0:][:1]}")
    liked.model.set_hover_row(-1)
win.goto("playlists")
pump(0.2)
win.focus_page()
pl.filter.setFocus()
press(Qt.Key.Key_Z, scan=0x2C, text="z")
check("the Playlists page has a filter too", pl.filter.isVisible() and pl.filter.text() == "z")
pl.filter.setText(pl.playlists[0]["name"][:4].lower() if pl.playlists else "")
pump(0.1)
shown = pl.visible_playlists()
check("the playlist filter narrows the tree", 1 <= len(shown) < max(2, len(pl.playlists)), f"{len(shown)} shown")
press(Qt.Key.Key_Escape); press(Qt.Key.Key_Escape)
check("Esc twice clears it", pl.filter.isVisible() and not pl.filter.text()
      and len(pl.visible_playlists()) == len(pl.playlists))
win.goto("liked")
note = win.action_sort_column
win.action_sort_column()
check("sorting by title changes the first row", liked.model.sort_key == "title")
liked.model.set_sort(None, False)
n0 = len(posted)
win.set_sleep("15")
pump(0.3)
check("the sleep timer posts its setting", posted[n0:] and posted[-1][0] == "/api/sleep" and posted[-1][1]["set"] == "15")
win.choose_theme("mt-serika_dark")
pump(0.2)
check("a theme applies", win.colours.name == "mt-serika_dark")
check("a cover arrived (or the song has none)", win.nowplaying.pixmap is not None
      or not ((win.now() or {}).get("album") or {}).get("image"))

# ---------- milestone 3: lyrics, dialogs, layouts, the mini-player ----------
from twistedpair.gui import dialogs  # noqa: E402
t = win.now() or {"id": "fake", "name": "Song", "artists": [], "album": {"name": "x"}, "duration": 120_000,
                  "position": 10_000, "uri": "spotify:track:fake"}
if not win.now():
    win.state = dict(win.state or {}); win.state["now"] = dict(t, paused=True, local=True)
    win.nowplaying.show_state(win.state)
for _ in range(60):                             # the real lookup must land first, or it overwrites the fake
    if t["id"] in win.lyrics_cache or t["id"] not in win.lyrics_loading:
        break
    pump(0.25)
win.lyrics_cache[t["id"]] = {"status": "found", "source": "test", "offset_ms": 1,     # a new key for the panel
                             "synced": [[i * 2000, f"line {i}"] for i in range(60)], "plain": None}
win.render_lyric()
pump(0.2)
check("the lyrics panel holds every line with the current one marked", len(win.lyrics.lines) == 60
      and win.lyrics.current >= 0, f"{len(win.lyrics.lines)} lines, current {win.lyrics.current}")
win.lyrics.scroll_by(5)
check("a scroll by hand stops the panel following", not win.lyrics.following)
win.lyrics.follow_again()
check("Enter follows again", win.lyrics.following)
win.action_lyrics_view()
pump(0.3)
check("the lyrics view opens beside the cover with the song", win.lyrics_dialog is not None
      and win.lyrics_dialog.title.text() == t["name"] and len(win.lyrics_dialog.panel.lines) == 60)
ld = win.lyrics_dialog
ld.resize(900, 600)
pump(0.2)
ld.panel.grab()                                 # a paint: the spotlight records where each line sits
check("the lyrics window has the spotlight look with lines each side of the current one",
      ld.panel.spotlight and ld.panel.current in ld.panel.spot_rects and len(ld.panel.spot_rects) >= 5,
      f"{len(ld.panel.spot_rects)} lines drawn around {ld.panel.current}")
k = min((j for j in ld.panel.spot_rects if j != ld.panel.current), key=lambda j: abs(j - ld.panel.current),
        default=ld.panel.current)            # a line next to the current one (above it near the song's end)
r = ld.panel.spot_rects[k]
n0 = len(sent)
app.sendEvent(ld.panel, QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(r.center()), ld.panel.mapToGlobal(QPointF(r.center())),
                                    Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
check("a click on a line in the window seeks to it (and a paused song goes on)", sent[n0:] and sent[n0][0] == "seek"
      and abs(sent[n0][1] - k * 2000) < 1500, f"{sent[n0:]}")
check("the artists in the window are a link when they have an id",
      (ld.by.cursor().shape() == Qt.CursorShape.PointingHandCursor) == bool(win.artist_links(t)))
win.lyrics_dialog.close()
pump(0.2)
check("Esc closes it", win.lyrics_dialog is None)
n0 = len(posted)
win.nudge_lyrics(250)
pump(0.6)
check("a timing nudge is saved after a moment", posted[n0:] and posted[-1][0] == "/api/lyrics/offset"
      and posted[-1][1]["offset_ms"] == 251, f"{posted[n0:]}")      # 1 (the fake's) + 250
dlg = dialogs.KeysDialog(win, win.keymap, wmod.KEY_HELP)
check("the key list has a row per action with both hands", dlg.table.rowCount() > 15
      and dlg.table.item(1, 0).text() == "W" and dlg.table.item(1, 1).text() == "Up")
dlg.close()
picked = []
tp = dialogs.ThemePicker(win, list(__import__("twistedpair.gui.theme", fromlist=["all_themes"]).all_themes()),
                         win.colours.name, [])
tp.preview.connect(picked.append)
tp.move(1); tp.move(1)
moving = len(picked)
pump(0.4)
check("the theme picker restyles nothing while the cursor moves, then previews where it rests",
      moving == 0 and len(picked) == 1 and picked[-1] == tp.rows[tp.list.currentRow()], f"{moving} {picked[-1:]}")
tp.show()
pump(0.1)
tp.close()
pump(0.1)
check("closing the theme picker puts the old theme back", tp.result() != dialogs.ThemePicker.DialogCode.Accepted
      and tp.chosen is None, f"result {tp.result()} chosen {tp.chosen}")
stars = []
tp2 = dialogs.ThemePicker(win, list(__import__("twistedpair.gui.theme", fromlist=["all_themes"]).all_themes()),
                          win.colours.name, [])
tp2.starred.connect(lambda n, on: stars.append((n, on)))
tp2.resize(460, 600)
tp2.show()
pump(0.2)
tp2.move(30)
pump(0.05)
row = tp2.list.currentRow()
name = tp2.rows[row]
y_before = tp2.list.visualItemRect(tp2.list.item(row)).top()
vp2 = tp2.list.viewport()
heart = QPointF(vp2.width() - 10, tp2.list.visualItemRect(tp2.list.item(row)).center().y())
app.sendEvent(vp2, QMouseEvent(QEvent.Type.MouseButtonPress, heart, vp2.mapToGlobal(heart), Qt.MouseButton.LeftButton,
                               Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
pump(0.05)
row2 = tp2.list.currentRow()
check("the heart at a theme's end adds it to the favourites", stars == [(name, True)] and name in tp2.favourites
      and tp2.rows[1] == name, f"{stars} {tp2.rows[:3]}")
check("favouriting keeps the cursor on its row, where it was in the view", tp2.rows[row2] == name
      and tp2.list.visualItemRect(tp2.list.item(row2)).top() == y_before,
      f"{tp2.rows[row2]} y {y_before} -> {tp2.list.visualItemRect(tp2.list.item(row2)).top()}")
press(Qt.Key.Key_X, scan=0x2D, text="x")
check("X takes it out again, the cursor still there", name not in tp2.favourites
      and tp2.rows[tp2.list.currentRow()] == name)
check("the line at the top says which theme is tried and where", tp2.where.text().startswith(
    __import__("twistedpair.themes", fromlist=["label"]).label(name)) and " of " in tp2.where.text(),
      tp2.where.text())
tp2.close()
tp.close()
all_names_ = list(__import__("twistedpair.gui.theme", fromlist=["all_themes"]).all_themes())
seen3 = []
tp3 = dialogs.ThemePicker(win, all_names_, win.colours.name, ["mt-serika_dark", "mt-aether", "mt-iceberg_dark"])
tp3.preview.connect(seen3.append)
tp3.show()
pump(0.2)
tp3.move(1)
tp3.reject()                                    # Esc within the rest time
pump(0.4)
check("Esc right after a step leaves no preview to undo the cancel", not seen3, f"{seen3}")
tp4 = dialogs.ThemePicker(win, all_names_, win.colours.name, ["mt-serika_dark", "mt-aether", "mt-iceberg_dark"])
seen4 = []
tp4.preview.connect(seen4.append)
tp4.resize(460, 600)
tp4.show()
pump(0.2)
r4 = tp4.list.currentRow()
c4 = QPointF(40, tp4.list.visualItemRect(tp4.list.item(r4)).center().y())
v4 = tp4.list.viewport()
for kind_ in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
              QEvent.Type.MouseButtonRelease):
    held = Qt.MouseButton.LeftButton if kind_ != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    app.sendEvent(v4, QMouseEvent(kind_, c4, v4.mapToGlobal(c4), Qt.MouseButton.LeftButton, held,
                                  Qt.KeyboardModifier.NoModifier))
pump(0.1)
check("a double click on a theme keeps it", tp4.result() == dialogs.ThemePicker.DialogCode.Accepted
      and tp4.chosen == tp4.name_at(r4), f"{tp4.result()} {tp4.chosen}")
tp5 = dialogs.ThemePicker(win, all_names_, win.colours.name, ["mt-serika_dark", "mt-aether", "mt-iceberg_dark"])
seen5 = []
tp5.preview.connect(seen5.append)
tp5.show()
pump(0.2)
first = tp5.name_at(tp5.list.currentRow())
tp5.box.setText("zz" if "zz" not in __import__("twistedpair.themes", fromlist=["label"]).label(first) else "qq")
tp5.box.setText("rose")                         # the cursor's theme is filtered out: it lands on another
pump(0.4)
now5 = tp5.name_at(tp5.list.currentRow())
check("a filter that moves the cursor previews the theme it lands on", now5 and seen5 and seen5[-1] == now5,
      f"{now5} {seen5[-1:]}")
tp5.box.setText("")
pump(0.05)
fav_rows = [i for i in tp5.theme_rows() if tp5.entry(i)[1] == "Favourites"]
tp5.list.setCurrentRow(fav_rows[-1])
gone = tp5.name_at(fav_rows[-1])
tp5.toggle_favourite(gone)                      # the last favourite taken out
e5 = tp5.entry(tp5.list.currentRow())
check("taking out the last favourite leaves the cursor on the favourite before it", e5[1] == "Favourites"
      and e5[2] != gone, f"{e5}")
tp5.box.setText("no theme is called this")
pump(0.05)
tp5.box.setText("")
tp5.list.setCurrentRow(-1)
tp5.move(-1)
check("Up from no row goes to the last theme", tp5.list.currentRow() == tp5.theme_rows()[-1])
tp5.reject()
win.apply_layout("tabs", save=False)
pump(0.1)
check("Tabs: the page names along the top, no sidebar", win.tabs.isVisible() and not win.sidebar.isVisible())
win.apply_layout("desktop", save=False)
pump(0.1)
check("Desktop: the lyrics panel with the big cover", win.lyrics_side.isVisible() and win.side_cover.isVisible())
win.apply_layout("framed", save=False)
press(Qt.Key.Key_Tab)
pump(0.2)
check("Tab enters the mini-player", win.mini)
if not win.now():                               # nothing plays here and a live state replaced the pretended song
    win.state = dict(win.state or {})
    win.state["now"] = {"id": "fake", "uri": "spotify:track:fake", "name": "Song", "artists": [], "album": {},
                        "duration": 120_000, "position": 10_000, "paused": True, "local": True, "volume": 30}
    win.nowplaying.show_state(win.state)
n0 = len(sent)
press(Qt.Key.Key_Right)
check("Right seeks inside it", sent[n0:] and sent[-1][0] == "seek",
      f"sent {sent[n0:][:2]} now={bool(win.now())} focus={type(app.focusWidget()).__name__} "
      f"active={type(app.activeWindow()).__name__} popup={app.activePopupWidget()}")
press(Qt.Key.Key_Tab)
pump(0.2)
check("Tab again leaves it", not win.mini)
win.enter_mini()
pump(0.2)
check("the mini-player hides the pages and keeps the bar", win.mini and not win.middlew.isVisible()
      and win.nowplaying.isVisible())
win.resize(560, 132); pump(0.2)
check("the mini card has a volume bar", win.nowplaying.vol_bar.isVisible() and win.nowplaying.vol_value.isVisible()
      and not win.nowplaying.vol_label.isVisible() and win.nowplaying.mini_word.isVisible())
win.resize(520, 60); pump(0.1)
strip = win.nowplaying.form
win.resize(520, 420); pump(0.1)
tall = win.nowplaying.form
check("the mini-player's form follows its height", strip == "strip" and tall == "tall", f"{strip} / {tall}")
press(Qt.Key.Key_Escape)
pump(0.2)
check("Esc leaves the mini-player with the pages back", not win.mini and win.middlew.isVisible())

# ---------- the same things in every layout ----------
app.setActiveWindow(win)                        # the mini-player round trip above remade the native window
for lay in ("desktop", "framed", "classic", "tabs"):
    win.apply_layout(lay, save=False)
    pump(0.2)
    win.goto("playlists")
    pump(0.2)
    win.focus_page()
    while pl.current() is None and pl.tree.currentItem() is not None:
        pl.move(1)
    press(Qt.Key.Key_Return)
    pump(0.3)
    pg = win.current_page()
    ok = (isinstance(pg, pages.PlaylistPage) and win.navbar.isVisible() and win.back_word.isVisible()
          and win.nav_title.isVisible() and "play" in pg.action_words and pg.action_words["play"].isVisible()
          and (pg.headrow.isVisible() or pg.head.isVisible()) and (lay != "tabs" or win.tabs.isVisible()) and (lay == "tabs" or win.sidebar.isVisible()))
    press(Qt.Key.Key_Escape)
    pump(0.2)
    check(f"{lay}: the navigation row, the trail and the play words show and Esc goes back", ok and not win.opened,
          f"{type(pg).__name__} nav {win.navbar.isVisible()} words {list(getattr(pg, 'action_words', {}))} opened {len(win.opened)}")
    win.focus_page()
    pl.filter.setFocus()
    press(Qt.Key.Key_B, scan=0x30, text="b")
    f_ok = pl.filter.isVisible() and pl.filter.text() == "b"
    press(Qt.Key.Key_Escape); press(Qt.Key.Key_Escape)
    check(f"{lay}: the filter box takes typing, Esc twice clears it", f_ok and not pl.filter.text())
win.cfg["show_sidebar"] = False
win.apply_layout("desktop", save=False)
check("a hidden sidebar brings the tab row, so Settings stays reachable", win.tabs.isVisible()
      and not win.sidebar.isVisible())
win.cfg["show_sidebar"] = True
win.apply_layout("desktop", save=False)
win.action_toggle_sidebar()
pump(0.1)
check("View > Sidebar hidden also brings the tab row", win.tabs.isVisible() and not win.sidebar.isVisible())
win.action_toggle_sidebar()
pump(0.1)
check("and shown again takes it away", win.sidebar.isVisible() and not win.tabs.isVisible())

# ---------- the review's findings (2026-11-15) ----------
from PySide6.QtWidgets import QMenu as _QMenu  # noqa: E402
win.goto("liked")
pump(0.2)
win.focus_page()
pump(0.1)
row_before = liked.table.current_row()
menu = _QMenu(win)
hit = []
menu.addAction("first", lambda: hit.append(1))
_real_popup(menu, win.mapToGlobal(win.rect().center()))
pump(0.1)
n0 = len(sent)
press(Qt.Key.Key_Down)
press(Qt.Key.Key_Return)
menu_had_keys = QApplication.activePopupWidget() is menu or not menu.isVisible()
check("keys go to an open menu, not to the list behind it", liked.table.current_row() == row_before
      and not [c for c in sent[n0:] if c[0] == "play_context"] and menu_had_keys,
      f"row {row_before} -> {liked.table.current_row()}, {sent[n0:][:1]}")
menu.close()
pump(0.1)

albums_seen = []
for r in range(liked.model.rowCount()):
    t_ = liked.model.track_at(r)
    al_ = t_.get("album") or {}
    ar_ = next((a for a in t_.get("artists") or [] if isinstance(a, dict) and a.get("id")), None)
    if al_.get("id") and ar_ and al_["id"] not in {a["id"] for a, _ in albums_seen}:
        albums_seen.append((al_, ar_))
if len(albums_seen) >= 2:
    alA, arX = albums_seen[0]
    win.goto("home")
    pump(0.2)
    win.open_item("album", alA)
    pump(0.2)
    win.open_item("artist", arX)
    pump(0.2)
    win.open_item("album", alA)                 # the album again, from the artist: up to it, not a second copy
    pump(0.2)
    pgA = win.current_page()
    check("opening a page already on the trail goes back up to it", len(win.opened) == 1
          and isinstance(pgA, pages.AlbumPage) and win.stack.currentWidget() is pgA and win.stack.indexOf(pgA) >= 0,
          f"{[type(p).__name__ for p in win.opened]}")
    win.open_item("artist", arX)
    pump(0.2)
    win.crumb_to(1)                             # the album's word in the trail: a new place
    pump(0.2)
    win.focus_page()
    pump(0.1)
    press(Qt.Key.Key_Escape)                    # back from the album: up to Home, not down into the artist
    pump(0.2)
    check("Esc in an opened page goes up the trail, never down into a deeper page", not win.opened
          and win.page_key() == "home", f"{win.page_key()} {[type(p).__name__ for p in win.opened]}")
    trail_ = tuple(("album", a) for a, _ in albums_seen[:wmod.PAGE_CACHE + 2])
    try:
        win.visit("home", trail_)
        pump(0.3)
        deep_ok = len(win.opened) == len(trail_) and win.current_page() is win.opened[-1]
    except StopIteration:
        deep_ok = False
    check("a trail deeper than the page cache still opens", deep_ok, f"{len(win.opened)} of {len(trail_)}")
    win.goto("home")
    pump(0.2)
    kept = [p for p in win.page_cache.values() if p is not win.current_page()]
    win.refresh_kept(lambda p: True)
    check("a changed library marks the kept pages to load again", kept and all(getattr(p, "stale", False) for p in kept))
else:
    print("NOTE  too few albums with ids in Liked Songs for the trail checks")

dev = win.roots["devices"]
loads_ = []
_dev_load = type(dev).load
dev.load = lambda client, _f=_dev_load, _p=dev: (loads_.append(1), _f(_p, client))
win.refresh_timer.stop()                        # the Devices page's own 3 s refresh must not count
win.goto("home")
pump(0.2)
sv = win.sidebar.viewport()
rr = win.sidebar.visualItemRect(win.sidebar.item([k for k, _ in wmod.PAGES].index("devices")))
for kind_, held in ((QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                    (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
    app.sendEvent(sv, QMouseEvent(kind_, QPointF(rr.center()), sv.mapToGlobal(QPointF(rr.center())),
                                  Qt.MouseButton.LeftButton, held, Qt.KeyboardModifier.NoModifier))
pump(0.2)
del dev.load
win.refresh_timer.start()
check("one click on a sidebar page loads it once", win.page_key() == "devices" and len(loads_) == 1,
      f"{win.page_key()} loaded {len(loads_)} times")

win.goto("artists")
ar = win.roots["artists"]
pump(0.3)
if ar.list.count() > 3:
    name3 = ar.list.item(1).text()[:3]
    ar.filter.setText(name3)
    pump(0.1)
    win.focus_page()
    shown = [i for i in range(ar.list.count()) if not ar.list.item(i).isHidden()]
    landed_hidden = False
    for _ in range(len(shown) + 2):
        ar.move(1)
        it_ = ar.list.currentItem()
        landed_hidden |= it_ is None or it_.isHidden()
    check("moving in a filtered list stays on the rows it shows", not landed_hidden, f"{len(shown)} shown")
    ar.filter.setText("zzzzqqqq")
    pump(0.1)
    ar.focus_main()
    check("with nothing shown, nothing is under the cursor", ar.current() is None and ar.open_current() is None)
    ar.clear_filter()

lp = win.lyrics
win.lyrics_cache[t["id"]]["offset_ms"] = 3            # a new key: the panel takes the lines again
win.render_lyric()
pump(0.1)
cur = lp.current
if cur > 2:
    lp.scroll_by(-1)
    lp.set_current(cur)                         # the next tick, same line
    check("reading back in the lyrics is not undone by the next tick", not lp.following and int(lp.scroll) == cur - 1)
    lp.follow_again()
if not (win.state or {}).get("now"):          # nothing playing here: a song to change the volume of
    win.state = dict(win.state or {})
    win.state["now"] = {"id": "fake", "uri": "spotify:track:fake", "name": "Song", "artists": [], "album": {},
                        "duration": 120_000, "position": 0, "paused": True, "local": True, "volume": 30}
    win.nowplaying.show_state(win.state)
vb = win.nowplaying.vol_bar
n0 = len(sent)
app.sendEvent(vb, QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(2, 6), vb.mapToGlobal(QPointF(2, 6)),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
for x_ in range(4, int(vb.width()) - 2, 2):     # a fast drag: many moves within a few milliseconds
    app.sendEvent(vb, QMouseEvent(QEvent.Type.MouseMove, QPointF(x_, 6), vb.mapToGlobal(QPointF(x_, 6)),
                                  Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
app.sendEvent(vb, QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(vb.width() - 2, 6),
                              vb.mapToGlobal(QPointF(vb.width() - 2, 6)), Qt.MouseButton.LeftButton,
                              Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
vols = [c for c in sent[n0:] if c[0] == "volume"]
check("a fast volume drag sends a few commands, not one per move", 1 <= len(vols) <= 4 and vols[-1][1] >= 95,
      f"{len(vols)} commands, last {vols[-1:]}")
# ---------- Home, links and hearts the same everywhere (2026-11-15) ----------
win.goto("home")
hp = win.roots["home"]
wait_loaded(hp)
pump(0.5)
check("Home has its own sections: a few recent songs, most played, new releases",
      isinstance(hp, pages.HomePage) and 0 < hp.model.rowCount() <= hp.RECENT_ROWS
      and (hp.top_model.rowCount() > 0 or hp.releases.count() > 0),
      f"{hp.model.rowCount()} recent, {hp.top_model.rowCount()} most played, {hp.releases.count()} releases")
rows_ = [hp.model.track_at(r) for r in range(hp.model.rowCount())]
linked = sum(1 for t_ in rows_ if all(sp[2] is not None for sp in pages.link_spans(t_, 2)))
check("every artist on Home is a link (an id, or looked up on a click)", linked == len(rows_),
      f"{linked} of {len(rows_)}")
relinked = [t_ for t_ in rows_ + [hp.top_model.track_at(r) for r in range(hp.top_model.rowCount())]
            if t_.get("liked_id") and t_["liked_id"] != t_.get("id")]
if relinked:
    check("a song liked under another id shows its heart", all(hp.model.is_liked(t_) or hp.top_model.is_liked(t_)
                                                                 for t_ in relinked), relinked[0]["name"])
else:
    print("NOTE  no relinked liked song among Home's rows")
tm = hp.model
row_nl = next((r for r in range(tm.rowCount()) if not tm.is_liked(tm.track_at(r))), None)
if row_nl is not None:
    hp.table.scrollTo(tm.index(row_nl, 5))
    rh = hp.table.visualRect(tm.index(row_nl, 5))
    vp_h = hp.table.viewport()
    app.sendEvent(vp_h, QMouseEvent(QEvent.Type.MouseMove, QPointF(rh.center()), vp_h.mapToGlobal(QPointF(rh.center())),
                                    Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    pump(0.05)
    check("hovering a heart that is not filled shows an open one and the hand",
          tm.data(tm.index(row_nl, 5)) == pages.HEART_OPEN
          and vp_h.cursor().shape() == Qt.CursorShape.PointingHandCursor)
    hp.table.leaveEvent(QEvent(QEvent.Type.Leave))
fetched_ = []
_fetch2 = win.client.fetch
win.client.fetch = lambda path, cb, timeout=60, still=None: (fetched_.append(path), cb(
    {"id": "t1", "artists": [{"id": "ar1", "name": "Some Artist"}], "album": {"id": "al1", "name": "Al"}}, None))
opened_ = []
_open_item = win.open_item
win.open_item = lambda kind, x: opened_.append((kind, x)) if x.get("id") else _open_item(kind, x)
_open_item("artist", {"name": "some artist", "resolve_track": "t1"})
win.client.fetch = _fetch2
win.open_item = _open_item
check("an artist known by name only is looked up through its song, then opened",
      fetched_ == ["/api/track/t1"] and opened_ and opened_[0][1].get("id") == "ar1", f"{fetched_} {opened_}")
n_menus = len(menus)
n0 = len(sent)
app.setActiveWindow(win)
hp.focus_main()
pump(0.1)
at_before = [(w is hp.table, w is hp.top_table, hp.row_of(w)) for w in hp.parts() if w.hasFocus()]
press(Qt.Key.Key_S, scan=0x1F, text="s")
at_after = [(w is hp.table, w is hp.top_table, hp.row_of(w)) for w in hp.parts() if w.hasFocus()]
check("the keys move through Home's sections", at_before and at_after and at_before != at_after,
      f"{at_before} -> {at_after}")

# ---------- Home's sections fold away (2026-11-15) ----------
for k_ in list(hp.hidden):                      # the user's own folds must not steer the checks
    hp.set_folded(k_, False, animate=False)
pump(0.2)
head_, arrow_, count_ = hp.heads["recent"]
n_saves = len(saves)
c_ = QPointF(head_.rect().center())
app.sendEvent(head_, QMouseEvent(QEvent.Type.MouseButtonPress, c_, head_.mapToGlobal(c_), Qt.MouseButton.LeftButton,
                                 Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
pump(0.5)
check("a click on a Home section's title folds it away, its count shown",
      not hp.table.isVisible() and arrow_.text() == "▸" and "songs" in count_.text()
      and hp.table not in hp.parts(), f"{arrow_.text()} {count_.text()!r}")
check("a folded section is remembered", any(c.get("home_hidden") == ["recent"] for c in saves[n_saves:]),
      f"{saves[n_saves:]}")
hp.focus_main()
pump(0.1)
check("the keys skip a folded section", not hp.table.hasFocus())
app.sendEvent(head_, QMouseEvent(QEvent.Type.MouseButtonPress, c_, head_.mapToGlobal(c_), Qt.MouseButton.LeftButton,
                                 Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
pump(0.5)
check("a second click opens it again at its full height", hp.table.isVisible() and arrow_.text() == "▾"
      and hp.table.height() == hp.full_h["recent"] and count_.text() == "", f"{hp.table.height()} {hp.full_h}")
hp.focus_main()
pump(0.1)
press(Qt.Key.Key_R, scan=0x13, text="r")
check("Home's item menu can fold each section", menus and any(x.startswith("Hide most played") for x in menus[-1]),
      f"{menus[-1:]}")

# ---------- the second review's findings (2026-11-15) ----------
liked_ids_ = set(win.saved["tracks"])
some_liked = next(iter(liked_ids_), None)
if some_liked:
    relinked_row = {"id": "otherCopyId0000000000a", "uri": "spotify:track:otherCopyId0000000000a", "name": "X",
                    "artists": [], "album": {}, "liked_id": some_liked}
    win.track_menu(menu := __import__("PySide6.QtWidgets", fromlist=["QMenu"]).QMenu(win), relinked_row, None)
    words_ = [a.text() for a in menu.actions()]
    check("the item menu says Unlike for a song liked under another id, as its heart does",
          "Unlike" in words_ and hp.model.is_liked(relinked_row), f"{words_[:3]}")
    _post = win.client.post
    win.client.post = lambda path, body, cb=None, timeout=30: cb(None, RuntimeError("offline")) if cb else None
    win.toggle_saved("track", relinked_row)
    win.client.post = _post
    check("a like that fails puts the heart back", some_liked in win.saved["tracks"])
np_ = win.nowplaying
win.state = dict(win.state or {})
win.state["now"] = {"id": "fake", "uri": "spotify:track:fake", "name": "Song", "artists": [], "album": {},
                    "duration": 120_000, "position": 30_000, "paused": False, "local": True, "volume": 30}
win.state["state_age"] = 0
np_.show_state(win.state)
time.sleep(0.6)
pos_before = win.now()["position"]
win.volume_to(31)
pos_after = win.now()["position"]
check("a volume step does not throw the position back", pos_after >= pos_before - 50,
      f"{pos_before:.0f} -> {pos_after:.0f} ms")
win.state["now"]["album"] = {"image": "https://example.invalid/x.jpg"}
np_.show_state(win.state)
place_ = np_.cover.geometry().width()
st_none = dict(win.state); st_none["now"] = None
np_.show_state(st_none)
pump(0.05)
check("with nothing playing the cover's place stays, so nothing beside it moves", np_.cover.geometry().width() == place_ > 0)
from twistedpair.client import DaemonDown as _DD  # noqa: E402
late = _DD("timed out"); late.refused = False
got_ = []
alp = win.roots["albums"]
_cf = win.client.fetch
win.client.fetch = lambda path, cb, timeout=60, still=None: cb(None, late)
alp.fetch("/api/library/albums", lambda r, e: got_.append(e), wait=True)
win.client.fetch = _cf
check("a player that is up but slow is an error to show, not 'waiting for it to start'",
      got_ and got_[0] is late and not getattr(alp, "waiting", False))
win.goto("home")
wait_loaded(hp)
pump(0.3)
if hp.top_model.rowCount() > 3:
    hp.top_table.setFocus()
    hp.set_row(hp.top_table, 3)
    uri3 = hp.top_model.track_at(3)["uri"]
    hp.load(win.client)                         # the reload a song change makes
    for _ in range(30):
        pump(0.1)
        if hp.top_table.current_row() >= 0:
            break
    check("a Home reload keeps the cursor on its song", hp.top_table.hasFocus()
          and hp.top_model.track_at(max(0, hp.top_table.current_row()))["uri"] == uri3,
          f"row {hp.top_table.current_row()}")
    hp.set_folded("top", True, animate=True)
    pump(0.4)
    hp.set_folded("top", False, animate=True)
    pump(0.4)
    hp.full_h["top"] += 0
    hp.fit("top", hp.top_model.rowCount())
    check("after a fold and an open the section still follows its rows' height",
          not hp.anims and hp.top_table.height() == hp.full_h["top"], f"{hp.top_table.height()} {hp.full_h['top']}")
head2 = hp.heads["top"][0]
was_hidden = "top" in hp.hidden
c2 = QPointF(head2.rect().center())
for kind_ in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
              QEvent.Type.MouseButtonRelease):
    held = Qt.MouseButton.LeftButton if kind_ != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    app.sendEvent(head2, QMouseEvent(kind_, c2, head2.mapToGlobal(c2), Qt.MouseButton.LeftButton, held,
                                     Qt.KeyboardModifier.NoModifier))
pump(0.4)
check("a double click on a section's title folds it once", ("top" in hp.hidden) != was_hidden)
hp.set_folded("top", was_hidden, animate=False)
local_row = {"id": None, "uri": "spotify:local:a:b:c:1", "name": "Local", "artists": [], "album": {}, "is_local": True}
check("a local file has no heart to click", not pages.likeable(local_row))

# ---------- the start and the feel (2026-11-15) ----------
from twistedpair.client import DaemonDown  # noqa: E402
topp = win.roots["top"]
_fetch = win.client.fetch
_refused = DaemonDown("refused"); _refused.refused = True
win.client.fetch = lambda path, cb, timeout=60, still=None: cb(None, _refused)               # the player not up yet
topp.load(win.client)
win.client.fetch = _fetch
check("a page whose player is not up yet waits instead of showing an error",
      getattr(topp, "waiting", False) and "Waiting for the player" in topp.message.text(),
      topp.message.text())
st_up = win.state
win.on_state(None)
win.on_state(st_up)                             # the player answers
pump(1.0)
check("it loads by itself when the player answers", not getattr(topp, "waiting", False) and topp.loaded
      and "Starting" not in topp.message.text(), topp.message.text())
w_ = win.nowplaying.words["next_track"]
c_w = QPointF(w_.rect().center())
app.sendEvent(w_, QMouseEvent(QEvent.Type.MouseButtonPress, c_w, w_.mapToGlobal(c_w), Qt.MouseButton.LeftButton,
                              Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
lit_held = w_.property("glow") == "true"     # already lit when Qt repaints it at the release
app.sendEvent(w_, QMouseEvent(QEvent.Type.MouseButtonRelease, c_w, w_.mapToGlobal(c_w), Qt.MouseButton.LeftButton,
                              Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
lit = w_.property("glow") == "true"
pump(0.35)
check("a clicked word is lit from the press through a moment after the release, with no plain frame between",
      lit_held and lit and w_.property("glow") == "false")
now_ = (win.state or {}).get("now")
tid = (now_ or {}).get("id")
if now_ and tid:
    was_paused = now_.get("paused")
    now_["paused"] = False
    win.lyrics_cache[tid] = {"status": "found", "source": "test", "offset_ms": 7, "plain": None,
                             "synced": [[i * 1000, f"line {i}"] for i in range(400)]}
    win.nowplaying.show_state(win.state)
    win.render_lyric()
    left = win.lyric_timer.remainingTime()
    check("the next lyric line is timed to its timestamp, not the next tick", win.lyric_timer.isActive()
          and 0 <= left <= 1010, f"{left} ms")
    now_["paused"] = was_paused
    win.nowplaying.show_state(win.state)
    win.lyric_timer.stop()
sb = win.nowplaying.bar
app.sendEvent(sb, QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(3, 6), sb.mapToGlobal(QPointF(3, 6)),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
held_at = sb.fraction
win.nowplaying.tick()
check("the clock does not move the song bar while it is dragged", sb.fraction == held_at)
app.sendEvent(sb, QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(3, 6), sb.mapToGlobal(QPointF(3, 6)),
                              Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
pump(0.1)
check("the navigation row has a menu word", win.menu_word.isVisible() and win.menu_word.text() == "menu")
n_menus = len(menus)
win.menu_word.click()
pump(0.1)
check("the menu word opens the app menu", len(menus) == n_menus + 1 and "Go to" in menus[-1])
check("Desktop is the layout a fresh setup starts with", wmod.MainWindow.__init__.__code__.co_consts.count("desktop") >= 1
      and __import__("twistedpair.config", fromlist=["DEFAULTS"]).DEFAULTS["layout"] == "desktop")

# ---------- the library pages follow the daemon's library ----------
loads = []
_orig_load = win.library.load
win.library.load = lambda kinds=(): (loads.extend(kinds), _orig_load(kinds))
st2 = dict(win.state or {})
st2["library_updated"] = (st2.get("library_updated") or 0) + 1
st2.pop("library", None)                        # as an older player says it: something changed
win.library_marks = {"all": st2["library_updated"] - 1}
win.changes.waiting.clear()
win.changes.busy = False
win.on_state(st2)
pump(0.3)
win.library.load = _orig_load
check("a changed library is read again, every list of it", {"liked", "playlists", "albums", "artists"} <= set(loads), f"{loads}")

# ---------- the Settings page ----------
win.goto("settings")
pump(0.2)
sp = win.roots["settings"]
check("the Settings page shows the layout and the switches", sp.controls["layout"].currentData() == win.layout_key
      and sp.controls["show_hints"].isChecked() == bool(win.cfg.get("show_hints", True)),
      f"{sp.controls['layout'].currentData()} {win.layout_key}")
n_saved = len(saves)
sp.controls["volume_step"].setValue(sp.controls["volume_step"].value() + 1)
pump(0.1)
check("a changed number is saved at once", len(saves) > n_saved and "volume_step" in saves[-1], f"{saves[-1:]}")
n_posts = len(posted)
sp.controls["media_keys"].setChecked(not sp.controls["media_keys"].isChecked())
pump(0.1)
check("a setting the background player keeps goes to it", len(posted) > n_posts and posted[-1][0] == "/api/settings",
      f"{posted[-1:]}")
sp.controls["layout"].setCurrentIndex(sp.controls["layout"].findData("tabs"))
pump(0.2)
check("the layout box switches the layout", win.layout_key == "tabs" and win.tabs.isVisible())
sp.controls["layout"].setCurrentIndex(sp.controls["layout"].findData("framed"))
pump(0.2)
app.setActiveWindow(win)                        # a dialog earlier may have taken the active window
win.focus_page()
pump(0.1)
first = app.focusWidget()
press(Qt.Key.Key_S, scan=0x1F, text="s")
f = app.focusWidget()
check("S moves between the controls", f is not None and sp.body.isAncestorOf(f) and f is not first,
      f"{type(first).__name__} -> {type(f).__name__}")

# ---------- the video where the cover is (the extras installed here; yt-dlp and the capture stubbed) ----------
try:
    from twistedpair.video import audio_capture, video_player
    video_player._fetch_playlist = lambda pid=None: []
    video_player._resolve_stream = lambda vid: None
    audio_capture.AudioCapture.start = lambda self: setattr(self, "is_running", True)
    audio_capture.AudioCapture.stop = lambda self: setattr(self, "is_running", False)
    have_video = True
except ImportError:
    have_video = False
if have_video:
    from PySide6.QtGui import QImage
    win.apply_layout("desktop", save=False)
    win.action_toggle_video()
    pump(1.0)
    v = win.video
    check("the video word turns the video on beside the lyrics", v is not None and v.on and v.host.isVisible()
          and v.host.parent() is win.screen_box and not win.side_cover.isVisible())
    check("the bar's video word shows it is on", win.nowplaying.video_word.property("on") == "true")
    frame = QImage(276, 155, QImage.Format.Format_ARGB32)
    frame.fill(0xFF336699)
    v.frame.emit(frame)
    check("a frame reaches the small cover", win.nowplaying.video_frame is not None)
    win.enter_mini()
    win.resize(600, 520)
    pump(0.3)
    check("the tall mini form puts the video under the lyrics", win.nowplaying.form == "tall"
          and win.nowplaying.video_host is v.host and win.nowplaying.big.transparent and v.host.isVisible(),
          f"{win.nowplaying.form} {win.nowplaying.video_host is v.host}")
    win.resize(560, 132)
    pump(0.3)
    check("the card form has no room for it", win.nowplaying.video_host is None and not v.host.isVisible())
    check("the mini card has its own video word", win.nowplaying.video_word.isVisible())
    win.resize(440, 300)
    pump(0.3)
    check("a smaller mini-player shows the video over the card too",
          win.nowplaying.form == "tall" and v.host.isVisible(), win.nowplaying.form)
    win.leave_mini()
    pump(0.3)
    check("back in the window it is beside the lyrics again", v.host.parent() is win.screen_box and v.host.isVisible()
          and not win.nowplaying.big.transparent)
    win.action_toggle_video()
    pump(0.2)
    check("the word again turns it off", not v.on and not v.host.isVisible() and win.side_cover.isVisible()
          or not v.on and not v.host.isVisible())
    win.focus_page()
    press(Qt.Key.Key_V, scan=0x2F, text="v")
    pump(0.3)
    check("V turns the video on", v.on)
    press(Qt.Key.Key_V, scan=0x2F, text="v")
    pump(0.3)
    check("V again turns it off", not v.on)
    win.apply_layout("framed", save=False)
else:
    print("SKIP  the video extras are not installed")
sd = dialogs.SetupDialog(win, "")
sd.box.setText("not-a-client-id"); sd.pick()
check("setup: a malformed Client ID is refused", "32 letters" in sd.status.text())
sd.close()

check("no Spotify Web API call left the test", not live_calls, "; ".join(sorted(set(live_calls))))
closed = []
win.closeEvent = lambda ev: (closed.append(True), ev.accept())     # the real one ends the app
win.on_state(dict(win.state or {}, quitting=True))
check("a quitting player closes the window with it", closed)
print(f"      {len(offline.calls)} Spotify-backed requests answered offline; {len(sent)} commands and "
      f"{len(posted)} posts recorded, none sent")
win.close()
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
