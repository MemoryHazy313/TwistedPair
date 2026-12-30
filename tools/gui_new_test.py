"""The desktop app's newer behaviour against a pretended player (pretend.py):
what is pressed shows at once and stays, changes and their undo, several
songs chosen, songs dragged, the finder, the add card, search while typing,
the queue, trouble in words, the visuals, text sizes. No daemon, no Spotify,
no settings written, nothing on the screen.

Usage: .venv\\Scripts\\python tools\\gui_new_test.py
"""

import sys
import time

import pretend
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:82} {'' if ok else detail}")


from twistedpair.gui import window as wmod  # noqa: E402
rig = pretend.Rig(size=(1200, 760))
win, player = rig.win, rig.player
from twistedpair.gui import motion, pages, theme as thememod  # noqa: E402
liked = win.roots["liked"]
table = liked.table
name_of = lambda r: liked.model.track_at(r)["name"]     # noqa: E731


def show_liked():
    rig.app.setActiveWindow(win)            # off screen no window comes back to the front by itself after a card
    win.goto("liked")
    win.focus_page()
    rig.pump(0.1)
    if table.selecting:
        table.set_selecting(False)
    table.select(0)


# ---------- what is pressed shows at once ----------
show_liked()
player.command_delay = 0.6
want = liked.model.track_at(5)
table.select(5)
rig.press("enter", wait=0)
check("a song chosen shows in the bar in the same moment, before Spotify answers",
      win.nowplaying.title.text() == want["name"] and win.current_song()["uri"] == want["uri"])
check("its row is marked at the same time", liked.model.playing_uri == want["uri"])
player.bump()                                           # a report from before it
rig.pump(0.25)
check("a report made before the press does not put the old song back", win.nowplaying.title.text() == want["name"])
check("its clock stands until it really plays", win.now()["position"] < 100, f"{win.now()['position']}")
rig.pump(0.8)
check("then it plays", not win.shown.expecting() and win.now()["position"] > 100)
n = len(player.commands)
song = win.current_song()["name"]
order = [t["name"] for t in player.order]
at = player.at
for _ in range(4):
    rig.press("e", wait=0.05)
rig.pump(0.1)
check("quick presses of next show where they have come to", win.current_song()["name"] == order[at + min(4, 2)]
      or win.current_song()["name"] in order[at + 1:at + 5], win.current_song()["name"])
rig.pump(1.6)
sent = [c[0] for c in player.commands[n:]]
check("and are one skip and one jump, not a skip for every press", len(sent) <= 3 and sent[0] == "next", f"{sent}")
player.command_delay = 0
rig.press("space")
check("pause turns the word at once and tells the player", win.nowplaying.words["toggle_play"].text() == "play"
      and player.paused)
rig.press("space")

player.refuse["play_context"] = ("premium", "Spotify plays here only with Premium.")
was = win.current_song()["name"]
table.select(8)
rig.press("enter")
rig.pump(0.3)
check("a play that is refused goes back and says why in the bar, to stay", win.current_song()["name"] == was
      and win.trouble.startswith("Spotify plays here"), f"{win.current_song()['name']} {win.trouble}")
rig.pump(0.5)
del player.refuse["play_context"]
win.nowplaying.action.emit("try_again")
rig.pump(0.3)
check("try again plays the song that was wanted", win.current_song()["uri"] == liked.model.track_at(8)["uri"] and not win.trouble)
player.ignore.add("play_context")
table.select(9)
rig.press("enter")
win.shown.song_at -= 4
rig.pump(0.4)
check("a slow start says it is waiting", "waiting for Spotify" in win.nowplaying.sub.text(), win.nowplaying.sub.text())
win.shown.song_at -= 30
rig.pump(0.5)
check("one that never comes ends in words, with the old song back", "did not start" in win.trouble
      and win.current_song()["uri"] == liked.model.track_at(8)["uri"], win.trouble)
player.ignore.clear()
win.clear_trouble()

# ---------- which list plays ----------
check("the play word of the list that plays pauses it", liked.action_words["play"].text() == "pause")
rig.click(liked.action_words["play"])
check("a click on it pauses, and does not start the list over", player.paused and player.order[player.at]["uri"]
      == liked.model.track_at(8)["uri"])
rig.click(liked.action_words["play"])
check("the band names the list", win.band_word.text() == "from Liked Songs", win.band_word.text())
win.goto("home")
rig.click(win.band_word)
rig.pump(0.4)
check("and leads back to it, on the playing song", win.page_key() == "liked" and table.current_row() == 8, f"{table.current_row()}")
win.goto("history")
rig.pump(0.2)
h = win.roots["history"]
h.table.setFocus()
h.table.select(6)
rig.press("enter")
rig.pump(0.2)
cmd = [c for c in player.commands if c[0] == "play_context"][-1][1]
check("a song from History brings the songs above it along (previous goes up the list)", cmd["offset"] == 6 and
      cmd["uris"][6] == h.model.track_at(6)["uri"], f"{cmd.get('offset')}")
check("and the band knows it plays from History", win.band_word.text() == "from History", win.band_word.text())
show_liked()
table.horizontalHeader().sectionClicked.emit(1)
table.select(3)
rig.press("enter")
rig.pump(0.2)
cmd = [c for c in player.commands if c[0] == "play_context"][-1][1]
check("a sorted list plays in the order it shows", cmd.get("uris") and cmd["uris"][3:6] ==
      [liked.model.track_at(r)["uri"] for r in (3, 4, 5)])
check("how a list is sorted is remembered", rig.saves[-1].get("sorts", {}).get("liked") == ["title", False], f"{rig.saves[-1]}")
table.horizontalHeader().sectionClicked.emit(0)

# ---------- keeping the place ----------
show_liked()
table.select(200)
scroll = table.verticalScrollBar().value()
liked.load(win.client)
rig.pump(0.3)
check("the same list read again moves nothing", table.current_row() == 200 and table.verticalScrollBar().value() == scroll)
player.lib["liked"].insert(0, dict(player.lib["tracks"][500]))
player.counts["liked"] += 1
uri = liked.model.track_at(200)["uri"]
player.bump()
rig.until(lambda: liked.model.rowCount() == 401, 3)
check("a song liked elsewhere comes in; the cursor stays on its song", liked.model.track_at(table.current_row())["uri"] == uri
      and table.current_row() == 201, f"{table.current_row()}")

# ---------- likes, undo ----------
show_liked()
first = liked.model.track_at(0)
n = len(player.posts)
heart = table.visualRect(liked.model.index(0, 5)).center()
player.delay = 0.4
rig.click(table.viewport(), heart, wait=0)
check("an unlike takes the row out of Liked Songs at once", liked.model.track_at(0)["uri"] != first["uri"])
check("the band offers undo", win.band_word.isVisible() and win.band_word.text() == "undo", win.band_word.text())
rig.click(win.band_word, wait=0)
check("undo puts it back at once, before the player answered anything", liked.model.track_at(0)["uri"] == first["uri"])
player.delay = 0
rig.pump(1.2)
check("the player was asked for both, in order", [p[1]["op"] for p in player.posts[n:]] == ["unsave", "save"])
player.refuse["op:unsave"] = ("network", "No connection to Spotify.")
rig.click(table.viewport(), heart)
rig.pump(0.3)
check("a refused change goes back and says why", liked.model.track_at(0)["uri"] == first["uri"]
      and "No connection" in win.status.text(), win.status.text())
del player.refuse["op:unsave"]

# ---------- choosing several songs ----------
show_liked()
vp = table.viewport()
rig.click(vp, rig.cell(table, 2))
rig.click(vp, rig.cell(table, 5), shift=True)
check("Shift and a click choose a range", table.chosen_rows() == [2, 3, 4, 5], f"{table.chosen_rows()}")
rig.click(vp, rig.cell(table, 9), ctrl=True)
check("Ctrl and a click add one", table.chosen_rows() == [2, 3, 4, 5, 9])
table.setFocus()
rig.press("r")
check("the item menu is about all of them", rig.menus[-1][0] == "5 songs chosen" and "Add to playlist..." in rig.menus[-1],
      f"{rig.menus[-1][:4]}")
rig.menu_line("Add to queue").trigger()
rig.pump(0.2)
check("they are queued together, in order", [t["uri"] for t in player.queue] ==
      [liked.model.track_at(r)["uri"] for r in (2, 3, 4, 5, 9)])
win.action_undo()
rig.pump(0.2)
check("and taken out again by undo", not player.queue)
table.setFocus()
rig.press("escape")
check("Esc ends the choice first", len(table.chosen_rows()) == 1 and win.page_key() == "liked")
rig.press("r")
rig.menu_line("Select songs").trigger()
rig.pump(0.05)
table.select(1)
for key in ("enter", "s", "s", "enter"):
    rig.press(key)
check("marking by key: Enter marks, moving keeps the marks", 1 in table.chosen_rows() and 3 in table.chosen_rows()
      and 2 not in table.chosen_rows(), f"{table.chosen_rows()}")
rig.press("escape")
check("Esc ends marking", not table.selecting)
rig.click(vp, QPoint(table.visualRect(liked.model.index(4, 0)).center()), ctrl=True)
check("Ctrl and a click on the number chooses, it does not play", 4 in table.chosen_rows())

# ---------- a playlist: put in, moved, taken out ----------
win.goto("playlists")
rig.pump(0.1)
p = win.library.data["playlists"][1]
win.open_from_side(p)
rig.pump(0.3)
page = win.current_page()
contents = player.lib["contents"][p["id"]]
rows = lambda: [t["uri"] for t in page.model.tracks]        # noqa: E731
there = lambda: [t["uri"] for t in contents]                # noqa: E731
check("a playlist opens with a head: what it is, its name, how long", page.head.isVisible()
      and page.head.title.text() == p["name"] and "songs" in page.head.kind.text() and "h" in page.head.kind.text(),
      page.head.kind.text())
check("and a cover made of its albums'", page.head.cover.isVisible())
start = rows()
where = QPoint(100, page.table.row_top(1) + 2)
took = rig.drop(page.table, [page.model.tracks[4]], {"kind": "playlist", "id": p["id"], "rows": [4]}, where)
check("a song dropped higher up moves there", took and rows()[1] == start[4] and rows() == there(), f"{took}")
new = [player.lib["tracks"][555], player.lib["tracks"][556]]
rig.drop(page.table, new, {}, QPoint(100, page.table.row_top(3) + 2))
check("songs from elsewhere go in where they are let go", rows()[3:5] == [t["uri"] for t in new] and rows() == there())
win.action_undo()
win.action_undo()
rig.pump(0.3)
check("two undos bring the playlist back exactly", rows() == start == there())
page.table.setFocus()
page.table.choose([0, 2], 0)
rig.press("r")
rig.menu_line("Remove from this playlist").trigger()
rig.pump(0.2)
check("chosen songs are removed without a question", rows() == [u for i, u in enumerate(start) if i not in (0, 2)] == there())
win.action_undo()
rig.pump(0.2)
check("undo puts each back in its place", rows() == start == there())
win.action_redo()
rig.pump(0.2)
check("redo takes them out again", len(rows()) == len(start) - 2 and rows() == there())
win.action_undo()
rig.pump(0.2)
page.table.header_clicked(1)
check("a sorted playlist takes no songs between its rows", not rig.drop(page.table, new, {}, where))
page.table.header_clicked(0)
target = next(i for i in range(win.side.count()) if win.side.item(i).data(Qt.ItemDataRole.UserRole).get("name") == "gym")
gym = win.side.item(target).data(Qt.ItemDataRole.UserRole)
win.side.scrollToItem(win.side.item(target))
rig.pump(0.05)
n = len(player.lib["contents"][gym["id"]])
inside = {t["uri"] for t in player.lib["contents"][gym["id"]]}
fresh = [t for t in player.lib["tracks"] if t["uri"] not in inside][:2]
took = rig.drop(win.side, fresh, {}, win.side.visualItemRect(win.side.item(target)).center())
rig.pump(0.3)
check("songs dropped on a playlist in the sidebar go into it", took and len(player.lib["contents"][gym["id"]]) == n + 2)
rig.drop(win.side, fresh, {}, win.side.visualItemRect(win.side.item(target)).center())
rig.pump(0.3)
check("dropped again they are not doubled", len(player.lib["contents"][gym["id"]]) == n + 2)
friend = next(i for i in range(win.side.count()) if win.side.item(i).data(Qt.ItemDataRole.UserRole).get("own") is False)
check("somebody else's playlist takes none", not rig.drop(win.side, new, {}, win.side.visualItemRect(win.side.item(friend)).center()))
rig.drop(win.nowplaying, new, {}, QPoint(300, 20))
check("songs dropped on the bar are queued", [t["uri"] for t in player.queue] == [t["uri"] for t in new])

# ---------- the queue ----------
win.goto("queue")
rig.pump(0.4)
q = win.roots["queue"]
heads = [x["name"] for x in q.items if x.get("role") == "heading"]
check("the queue has its three parts under headings", heads[0] == "Playing" and heads[1] == "Added by you"
      and heads[2].startswith("Next"), f"{heads}")
mine = lambda: [t["uri"] for t in player.queue]             # noqa: E731
rig.drop(q.list, [new[1]], {"kind": "queue", "rows": [1]}, QPoint(60, q.list.visualItemRect(q.list.item(3)).top() + 1))
check("a queued song dragged up plays first", mine() == [new[1]["uri"], new[0]["uri"]], f"{mine()}")
row = next(i for i in range(q.list.count()) if (q.list.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("role") == "spotify")
nxt = q.list.item(row + 2).data(Qt.ItemDataRole.UserRole)
q.list.setFocus()
q.list.setCurrentRow(row + 2)
rig.press("enter")
rig.pump(0.3)
check("Enter on a song further down the list goes there; what was added stays", win.current_song()["uri"] == nxt["uri"]
      and len(player.queue) == 2, win.current_song()["name"])
q.list.setCurrentRow(next(i for i in range(q.list.count()) if (q.list.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("role") == "mine"))
rig.press("r")
check("a queued song has a song's menu and its own lines", {"Play now", "Take out of the queue", "Like", "Copy link"}
      <= set(rig.menus[-1]) or {"Play now", "Take out of the queue", "Unlike", "Copy link"} <= set(rig.menus[-1]), f"{rig.menus[-1]}")
rig.click(q.action_words["clear_queue"])
rig.pump(0.2)
check("one word clears what was added", not player.queue)
win.action_undo()
rig.pump(0.2)
check("and undo brings it back", len(player.queue) == 2)
win.queue_clear()
win.show_side("queue")
rig.pump(0.3)
check("the queue shows beside the list too", win.side_queue.isVisible() and win.side_queue.list.count() > 3
      and not win.lyrics.isVisible())
win.show_side("lyrics")
rig.pump(0.1)

# ---------- search ----------
rig.press("/")
box = win.roots["search"].box
check("the search key goes to the box", rig.app.focusWidget() is box)
gets = len([g for g in player.gets if g.startswith("/api/search")])
box.setText("beyonce")
rig.pump(0.05)
s = win.roots["search"]
kinds = {it.data(0, Qt.ItemDataRole.UserRole)[0] for it in s.rows()}
check("typing shows the library's own at once, accents or not", "track" in kinds and "album" in kinds and
      any("Beyoncé" in a["name"] for it in s.rows() if it.data(0, Qt.ItemDataRole.UserRole)[0] == "track"
          for a in it.data(0, Qt.ItemDataRole.UserRole)[1]["artists"]), f"{kinds}")
check("Spotify is not asked while typing", len([g for g in player.gets if g.startswith("/api/search")]) == gets)
box.setText("night")
rig.press("enter")
rig.pump(0.4)
check("Enter asks Spotify", s.header.text() == "Results for night" and s.results["track"]["total"] > 10, s.header.text())
rig.press("enter")
rig.pump(0.2)
check("a search that led somewhere is remembered", any(x.get("recent_searches") == ["night"] for x in rig.saves))
box.setText("")
rig.pump(0.05)
check("an empty box offers it again", s.rows() and s.rows()[0].text(1) == "night")
gets = len([g for g in player.gets if g.startswith("/api/search")])
box.setText("night")
rig.pump(0.05)
check("the same search again shows at once, without asking", s.header.text() == "Results for night" and
      len([g for g in player.gets if g.startswith("/api/search")]) == gets)
box.setText("zzzqqq")
rig.press("enter")
rig.pump(0.3)
check("nothing found says so in words", s.message.text().startswith('Nothing found for "zzzqqq"') and s.message.isVisible())

# ---------- filters ----------
show_liked()
liked.filter.setText("nova night")
rig.pump(0.05)
check("a filter finds words in any order, over title, artist and album", liked.model.rowCount() > 0 and all(
      "nova" in pages.track_text(liked.model.track_at(r)) and "night" in pages.track_text(liked.model.track_at(r))
      for r in range(liked.model.rowCount())), f"{liked.model.rowCount()}")
liked.filter.setText("zzzz")
rig.pump(0.05)
check("no match says so and offers a way on", liked.message.isVisible() and [w.text() for w in liked.message_words] ==
      ["clear", "search Spotify for it"])
rig.click(liked.message_words[0])
check("clear brings the list back", liked.model.rowCount() > 300 and not liked.message.isVisible())

# ---------- the finder ----------
rig.click(win.find_word)
rig.pump(0.2)
card = rig.app.activeModalWidget() or next((w for w in rig.app.topLevelWidgets() if type(w).__name__ == "Finder" and w.isVisible()), None)
check("the word find opens the finder with the keys in its box", card is not None and isinstance(rig.app.focusWidget(), QLineEdit))
card.box.setText("suffle on")
rig.pump(0.05)
card.box.setText("shuffle")
rig.pump(0.05)
check("a command is found by its name", card.item() is not None and "huffle" in card.item().label, f"{card.item()}")
card.box.setText("turn shuffle on")
rig.pump(0.05)
rig.press("enter", to=card.box)
rig.pump(0.3)
check("Enter runs it", player.shuffle is True)
win.action_find_anything()
rig.pump(0.2)
card = next(w for w in rig.app.topLevelWidgets() if type(w).__name__ == "Finder" and w.isVisible())
card.box.setText("songs that feel")
rig.pump(0.05)
rig.press("enter", to=card.box)
rig.pump(0.3)
check("a playlist opens from it", isinstance(win.current_page(), pages.PlaylistPage) and
      win.current_page().page_title.startswith("songs that feel"))
rig.press("g")
check("the app menu's first line is the finder", rig.menus[-1][0] == "Find or do anything...", f"{rig.menus[-1][:3]}")
check("and undo stands in it by name", any(x.startswith("Undo") for x in rig.menus[-1]))

# ---------- the add card ----------
show_liked()
t = liked.model.track_at(0)
inside = [p for p in win.library.data["playlists"] if (p["own"] or p["collaborative"])
          and any(x["uri"] == t["uri"] for x in player.lib["contents"][p["id"]])]
win.action_add_to_playlist([t])
rig.pump(0.4)
card = win.add_card
check("the add card knows which playlists have the song", card is not None and all(card.by_id[p["id"]].inside == 1 for p in inside)
      and any(x.inside == 0 for x in card.targets), f"{[(x.name, x.inside) for x in card.targets]}")
gym = next(p for p in win.library.data["playlists"] if p["name"] == "empty one")
card.toggle(card.by_id[gym["id"]])
rig.pump(0.3)
check("a tick adds it, the card stays", player.lib["contents"][gym["id"]] and win.add_card is card)
card.toggle(card.by_id[gym["id"]])
rig.pump(0.3)
check("the tick taken away takes it out", not player.lib["contents"][gym["id"]])
card.new_playlist.emit([t], "Brand new")
rig.pump(0.4)
check("a new playlist is made with the song in it", any(p["name"] == "Brand new" for p in win.library.data["playlists"]) and
      any(p["name"] == "Brand new" and player.lib["contents"][p["id"]] for p in player.lib["playlists"]))
card.accept()
rig.pump(0.1)
win.add_to_playlist(gym, [t])
rig.pump(0.2)
win.open_from_side(gym)
rig.pump(0.3)
n = len(player.lib["contents"][gym["id"]])
win.add_to_playlist(gym, [t])
rig.pump(0.2)
check("a song that is in the playlist already is not added twice", len(player.lib["contents"][gym["id"]]) == n
      and win.status.text().startswith("Already in"), win.status.text())

# ---------- the sidebar ----------
win.pin_playlist(gym)
rig.pump(0.1)
check("a pinned playlist stands first in the sidebar", win.side.item(0).data(Qt.ItemDataRole.UserRole)["id"] == gym["id"])
win.action_undo()
rig.app.setActiveWindow(win)
win.goto("settings")
rig.pump(0.1)
win.sidebar.setFocus()
rig.press("down")
check("Down from the last page goes on into the playlists", rig.app.focusWidget() is win.side and win.side.currentRow() == 0)
rig.press("up")
check("and Up comes back", rig.app.focusWidget() is win.sidebar and win.page_key() == "settings")

# ---------- keys ----------
show_liked()
last = liked.model.rowCount() - 1
table.select(last)
rig.press("down", held=True)
check("a held key stops at the end of a list", table.current_row() == last)
rig.press("down")
check("a press there goes round", table.current_row() == 0)
n = len(player.commands)
rig.press("space", held=True)
check("a held Space does not flip the music on and off", len(player.commands) == n)
win.goto("playlists")
win.focus_page()
rig.press("/")
rig.press("escape")
rig.press("escape")
check("Esc out of Search goes back to where it was called from", win.page_key() == "playlists", f"{win.page_key()}")

# ---------- trouble that lasts ----------
player.extra = {"online": False}
player.bump()
win.flash_until = 0
rig.pump(0.4)
check("no network stays in the band until it is back", win.status.text().startswith("No connection to Spotify"), win.status.text())
player.extra = {"logged_in": False, "login_error": "Spotify wants you to log in again."}
win.setup_shown = True
player.bump()
rig.pump(0.4)
check("logged out: the band says so and has the word for it", win.band_word.text() == "log in" and
      win.status.text().startswith("Spotify wants you"), f"{win.status.text()} {win.band_word.text()}")
player.extra = {}
player.bump()
rig.pump(0.3)
player.refuse["/api/history"] = ("network", "No connection to Spotify.")
h.loaded = False
win.goto("history")
rig.pump(0.3)
check("a page that did not load says why and has a word to try again", "No connection" in h.message.text()
      and [w.text() for w in h.message_words] == ["try again"], h.message.text())
del player.refuse["/api/history"]
rig.click(h.message_words[0])
rig.pump(0.3)
check("which loads it", h.model.rowCount() > 0 and not h.message.isVisible())
player.down = True
player.bump()
rig.until(lambda: win.state is None, 4)
rig.pump(0.3)
check("without the player the band has the word that starts it", win.band_word.text() == "start it" or "tarting" in win.status.text(),
      f"{win.status.text()} / {win.band_word.text()}")
rig.press("space")
player.down = False
n = len(player.commands)
rig.until(lambda: win.state is not None, 5)
rig.pump(0.3)
check("a play pressed meanwhile happens when it is there", ("play", None) in player.commands[n:], f"{player.commands[n:]}")

# ---------- the visuals ----------
win.action_visuals()
rig.pump(0.4)
check("the visuals fill the window", win.staged and win.stage.isVisible() and win.stage.size() == win.centralWidget().size()
      and not win.nowplaying.isVisible())
rig.press("space")
rig.pump(0.1)
check("the player's keys work there", win.current_song()["paused"] == player.paused)
form = win.stage.form
rig.press("down")
check("up and down change the picture, remembered", win.stage.form != form and win.cfg.get("visual") == win.stage.form)
rig.press("escape")
rig.pump(0.1)
check("back leaves them, everything as it was", not win.staged and win.nowplaying.isVisible() and win.middlew.isVisible()
      and not win.stage.timer.isActive())

# ---------- sizes, layouts, windows ----------
show_liked()
before = table.verticalHeader().defaultSectionSize()
rig.wheel(table.viewport(), 1, ctrl=True)
rig.pump(0.03)
check("the size follows the wheel at once, as a picture", len(win.zoom.parts) >= 3 and win.zoom.end > 1.05, win.zoom.end)
rig.pump(0.4)
check("... and the real thing takes its place", not win.zoom.parts)
check("Ctrl and the wheel make the text larger, the rows with it", win.text_size() == thememod.DEFAULT_SIZE + 1
      and table.verticalHeader().defaultSectionSize() > before, f"{win.text_size()}")
for size in (9, 14, 18):
    win.cfg["text_size"] = size
    win.apply_theme(win.colours)
    win.apply_text_size()
    rig.pump(0.1)
    fm = table.fontMetrics()
    check(f"text size {size}: rows are high enough for their words", table.verticalHeader().defaultSectionSize() >= fm.height()
          and win.sidebar.sizeHintForRow(0) >= win.sidebar.fontMetrics().height())
win.resize_text(0)
win.goto("liked")
bar = table.verticalScrollBar()
bar.setValue(0)
rig.wheel(table.viewport(), -1)
rig.pump(0.03)
mid = bar.value()
rig.pump(0.4)
check("the wheel glides", 0 < mid < bar.value() or motion.reduced_motion(), f"{mid} {bar.value()}")
win.resize(1200, 420)
rig.pump(0.2)
check("a low window keeps the pages and drops the playlists under them", not win.side.isVisible() and win.sidebar.isVisible())
win.open_from_side(p)
rig.pump(0.3)
check("and folds a page's large head into one line", not win.current_page().head.isVisible() and win.current_page().headrow.isVisible())
win.resize(1200, 760)
rig.pump(0.2)
check("which comes back with the room", win.current_page().head.isVisible() and win.side.isVisible())
check("nothing went to a browser", not pretend.opened_in_browser)

# ---------- the artist's page ----------
a = win.library.data["artists"][0]
win.open_item("artist", a)
rig.pump(0.4)
ap = win.current_page()
check("an artist's page shows a few songs, then the releases", ap.model.rowCount() == ap.FEW and ap.releases.count() > 0)
rig.click(ap.which_words["liked"])
check("a word shows the ones you like", ap.shows == "liked" and ap.model.rowCount() == len(win.library.liked_by(a)) > 0)
win.toggle_saved("artist", a)
check("follow and unfollow show at once", a["id"] not in win.saved["artists"])
win.action_undo()

# ---------- what the first trial found ----------
rig.app.setActiveWindow(win)
win.goto("home")
rig.pump(0.1)
n = len(player.commands)
row = [k for k, _ in win.page_names()].index("search")
for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
    rig.mouse(win.sidebar.viewport(), kind, win.sidebar.visualItemRect(win.sidebar.item(row)).center())
rig.pump(0.1)
box.clear()
rig.type("queen")
check("a click on Search puts the keys in its box: typing is not hot keys", box.text() == "queen" and len(player.commands) == n,
      f"{box.text()!r} {player.commands[n:]}")
win.goto("liked")
win.focus_page()
win.action_search()
rig.pump(0.1)
check("Search opened over earlier results still takes the typing", rig.app.focusWidget() is box)
box.setText("night")
rig.pump(0.05)
gets = len([g for g in player.gets if g.startswith("/api/search")])
s.answers.clear()
box.setText("nigh")
rig.pump(0.05)
rig.click(s.tree.viewport(), s.tree.visualItemRect(s.rows()[0]).center())
rig.pump(0.3)
check("one click on 'search Spotify for' does it", len([g for g in player.gets if g.startswith("/api/search")]) == gets + len(s.KINDS))
s.answers.clear()
box.setText("ligh")
for _ in range(3):
    s.run()
rig.pump(0.4)
check("Enter pressed three times asks once", len([g for g in player.gets if g.startswith("/api/search") and "ligh" in g]) == len(s.KINDS))
songs_ = [it for it in s.rows() if it.data(0, Qt.ItemDataRole.UserRole)[0] == "track"]
s.tree.setFocus()
rig.click(s.tree.viewport(), s.tree.visualItemRect(songs_[0]).center())
s.tree.setCurrentItem(songs_[0])
for it in songs_[1:4]:
    it.setSelected(True)
rig.press("r")
check("several songs of a search can be chosen together", rig.menus[-1][0] == "4 songs chosen", f"{rig.menus[-1][:2]}")
check("a result reads as a sentence", " by " in (songs_[0].data(0, Qt.ItemDataRole.AccessibleTextRole) or ""))
dark = []
for key in ("home", "liked", "playlists", "albums", "artists", "history", "top", "queue", "devices"):
    win.goto(key)
    rig.pump(0.2)
    win.sidebar.setFocus()
    rig.press("d")
    rig.pump(0.05)
    w = rig.app.focusWidget()
    if w is win.sidebar or not w.selectionModel().hasSelection():
        dark.append(key)
check("the first row is lit when a list is entered, on every page", not dark, f"{dark}")
win.goto("albums")
rig.pump(0.2)
al = win.roots["albums"]
rig.click(al.list.viewport(), al.list.visualItemRect(al.list.item(2)).center())
rig.pump(0.3)
check("one click opens an album", isinstance(win.current_page(), pages.AlbumPage))
opened = win.current_page()
rig.pump(0.6)
win.action_back()
rig.pump(0.1)
n = len(player.commands)
where = al.list.visualItemRect(al.list.item(2)).center()
rig.click(al.list.viewport(), where, wait=0)        # as Qt sends a double click: the page is there after the first half
rig.pump(0.02)
row1 = rig.cell(opened.table, 1)
rig.mouse(opened.table.viewport(), QEvent.Type.MouseButtonDblClick, row1)
rig.mouse(opened.table.viewport(), QEvent.Type.MouseButtonRelease, row1)
rig.pump(0.1)
check("a double click on an album opens it and plays nothing in it", win.current_page() is opened and
      len(player.commands) == n, f"{player.commands[n:]}")
rig.click(opened.table.viewport(), row1)
check("a click of its own right after it counts", opened.table.current_row() == 1, f"{opened.table.current_row()}")
rig.pump(0.6)
win.current_page().table.setFocus()
rig.press("backspace")
rig.pump(0.1)
check("back lands on the list, on the album that was open", rig.app.focusWidget() is al.list and al.list.currentRow() == 2,
      f"{type(rig.app.focusWidget()).__name__} {al.list.currentRow()}")
rig.type("asd")
check("and hot keys are not typed into its filter", al.filter.text() == "", al.filter.text())

win.open_from_side(p)
rig.pump(0.3)
page = win.current_page()
page.table.setFocus()
page.table.select(12)
rig.press("r")
rig.menu_line("Remove from this playlist").trigger()
rig.pump(0.2)
check("after a removal the cursor stays at its height", page.table.current_row() == 12, f"{page.table.current_row()}")
win.action_undo()
rig.pump(0.2)
rig.press("r")
rig.menu_line("Move down").trigger()
rig.pump(0.2)
rig.press("r")
check("a move can be repeated with the menu's own key", rig.last_menu.again is not None and
      rig.last_menu.again.text().startswith("Move down"), f"{rig.last_menu.again}")
page.table.select(3)
rig.press("r")
check("but not on another song", rig.last_menu.again is None or not rig.last_menu.again.text().startswith("Move"),
      f"{rig.last_menu.again and rig.last_menu.again.text()}")
win.action_undo()
rig.pump(0.2)
player.refuse["/api/playlist/"] = ("network", "No connection to Spotify. Check the internet connection.")
other = win.library.data["playlists"][5]
win.open_from_side(other)
rig.pump(0.3)
bad = win.current_page()
fm = bad.message.fontMetrics()
check("why a page did not load can be read in full", bad.message.width() >= min(fm.horizontalAdvance(bad.message.text()),
      bad.width() - 200) and bad.message.height() >= bad.message.heightForWidth(bad.message.width()) - 2)
bad.focus_main()
del player.refuse["/api/playlist/"]
player.refuse["op:save"] = player.refuse["op:unsave"] = ("network", "No connection to Spotify.")
hot = win.library.data["liked"][3]
win.like([hot])
rig.pump(0.5)
del player.refuse["op:save"], player.refuse["op:unsave"]
check("a change that did not go through offers try again, in the band and in the menu", win.band_again.isVisible()
      and "Try the last change again" in [t for t, *_ in win.commands()], win.status.text())
win.band_again.click()
rig.pump(0.5)
check("and that does it", hot["uri"] not in {t["uri"] for t in player.lib["liked"]} and not win.band_again.isVisible(),
      win.status.text())
win.action_undo()
rig.pump(0.3)
rig.press("enter")
rig.pump(0.3)
check("Enter there tries again", bad.model.rowCount() > 0)

bad.fetch = pages.Page.fetch.__get__(bad)
answers, real = [], bad.client.fetch
bad.client.fetch = lambda path, done, still=None: answers.append(done)
got = []
bad.fetch("/x", lambda r, e: got.append(r), wait=True)
bad.fetch("/x", lambda r, e: got.append(r), wait=True)
answers[1]("new", None)
answers[0]("old", None)
bad.client.fetch = real
check("an older answer that comes late is dropped", got == ["new"], f"{got}")
win.action_lyrics_view()
rig.pump(0.1)
win.lyrics_dialog.close()
rig.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
check("a closed lyrics window is gone", not win.findChildren(wmod.LyricsDialog))

win.goto("home")
rig.pump(0.3)
hp = win.roots["home"]
hp.table.setFocus()
hp.table.select(2)
rig.press("enter")
rig.pump(0.2)
n = len(player.commands)
win.page_action(hp, "play")
check("play beside the most played starts them, though a song of Home plays", player.commands[n:] and
      player.commands[n][0] == "play_context", f"{player.commands[n:]}")
show_liked()
liked.filter.setText("nova")
rig.pump(0.05)
table.select(1)
rig.press("enter")
rig.pump(0.2)
cmd = [c for c in player.commands if c[0] == "play_context"][-1][1]
check("a filtered list plays what it shows", cmd.get("uris") and len(cmd["uris"]) == min(100, liked.model.rowCount()))
win.goto("home")
player.happen("play_context", {"context_uri": "liked", "offset_uri": next(
    t["uri"] for t in liked.model.tracks if "nova" not in pages.track_text(t))})
rig.pump(0.3)
win.go_to_source()
rig.pump(0.4)
check("the way back to the list takes away a filter that hides the song", table.current_track() and
      table.current_track()["uri"] == win.current_song()["uri"])
liked.clear_filter()
order_ = [t["uri"] for t in player.order]
rig.pump(0.4)
player.refuse["next"] = ("wait", "Spotify asks this app to wait.")
rig.press("e")
rig.pump(0.3)
del player.refuse["next"]
n = len(player.commands)
win.action_try_again()
rig.pump(0.2)
check("try again after a refused skip skips, it does not start an old song", player.commands[n:] and
      player.commands[n][0] == "next", f"{player.commands[n:]}")
rig.pump(0.6)
from types import SimpleNamespace                       # noqa: E402
refusal = SimpleNamespace(kind="network", __str__=lambda self: "No.")
n = len(player.commands)
win.on_refused("next", None, refusal)
win.on_refused("volume", 30, refusal)
win.action_try_again()
rig.pump(0.1)
check("a refused volume does not take the place of the refused skip", player.commands[n:] and
      player.commands[n][0] == "next", f"{player.commands[n:]}")
rig.pump(0.6)
win.on_refused("next", None, refusal)
win.clear_trouble()
n = len(player.commands)
win.action_try_again()
rig.pump(0.1)
check("with nothing failed any more, try again starts no old song", not player.commands[n:], f"{player.commands[n:]}")
rig.pump(0.3)
at = win.now()["position"]
win.action_toggle_play()
check("a pause leaves the time where it is", abs(win.now()["position"] - at) < 60, f"{at} {win.now()['position']}")
win.action_toggle_play()

win.show_side("queue")
win.queue_songs([liked.model.track_at(i) for i in (3, 4, 5)])
rig.pump(0.5)
sq = win.side_queue
row = next(i for i in range(sq.list.count()) if (sq.list.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("role") == "mine") + 1
sq.list.customContextMenuRequested.emit(sq.list.visualItemRect(sq.list.item(row)).center())
rig.pump(0.1)
check("a right click in the queue beside the list is about that row", "Take out of the queue" in rig.menus[-1], f"{rig.menus[-1][:5]}")
key = win.page_key()
sq.list.setFocus()
rig.press("down")
check("and the move keys stay in it", rig.app.focusWidget() is sq.list and win.page_key() == key)
win.goto("liked")
win.goto("queue")
rig.pump(0.3)
qp = win.roots["queue"]
mine = [(r, qp.list.entry(r)) for r in range(qp.list.count()) if qp.list.entry(r).get("role") == "mine"]
qp.list.setFocus()
qp.list.setCurrentRow(mine[2][0])
want = mine[2][1]["uri"]
rig.press("r")
line = rig.menu_line("Move to the top")
player.queue.pop(0)                                  # its first song starts to play while the menu is open
win.queue_put([t for _, t in mine[1:]])
line.trigger()
rig.pump(0.3)
check("a menu that was open while the queue moved on acts on its own song", player.queue[0]["uri"] == want,
      f"{[t['name'] for t in player.queue]}")
win.goto("liked")
win.show_side("lyrics")
win.queue_clear()
rig.pump(0.2)
gym = next(p for p in win.library.data["playlists"] if p["name"] == "2023")
win.queue_list("playlist", gym, False)
rig.pump(0.4)
check("a whole playlist can be queued from its name", len(player.queue) == len(player.lib["contents"][gym["id"]]),
      f"{len(player.queue)}")
win.queue_clear()
rig.pump(0.2)

seen = []
for key in ("classic", "tabs"):
    win.apply_layout(key, save=False)
    rig.pump(0.1)
    before = win.lyrics_side.isHidden()
    win.action_toggle_lyrics()
    rig.pump(0.1)
    up = not win.lyrics_side.isHidden()
    win.action_toggle_lyrics()
    rig.pump(0.1)
    seen.append((before, up, win.lyrics_side.isHidden()))
check("the side panel can be shown and hidden in the layouts that have none", seen == [(True, True, True)] * 2, f"{seen}")
win.apply_layout("desktop", save=False)
rig.pump(0.1)
win.enter_mini()
rig.pump(0.1)
win.action_toggle_lyrics()
win.leave_mini()
rig.app.setActiveWindow(win)
rig.pump(0.2)
check("the mini-player does not switch the side panel off for later", win.cfg.get("show_lyrics", True) and
      not win.lyrics_side.isHidden())
win.apply_layout("tabs", save=False)
rig.pump(0.2)
check("the page row is as high as its names need at once", win.tabs.height() >= max(
      win.tabs.visualItemRect(win.tabs.item(i)).bottom() for i in range(win.tabs.count())))
win.goto("liked")
win.focus_page()
rig.pump(0.1)
rig.press("a")
check("back finds the page names in the row along the top", rig.app.focusWidget() is win.tabs)
win.apply_layout("desktop", save=False)
rig.pump(0.2)
check("the big cover comes back at its size", win.side_cover.pixmap().width() / win.side_cover.pixmap().devicePixelRatio() > 120)
win.resize(700, 700)
rig.pump(0.2)
small = win.lyrics_side.isHidden()
win.resize(1200, 760)
rig.pump(0.2)
check("a narrow window gives the list the panel's room, and gives it back", small and not win.lyrics_side.isHidden())

who = win.account
base = {**win.state, "logged_in": True}
for name in ("Sam", None, "Bob"):
    if name == "Sam":
        win.account = None
    win.follow_account({**base, "user": {"name": name} if name else None})
    if name == "Sam":
        win.goto("playlists")
        win.open_from_side(win.library.data["playlists"][0])
        rig.pump(0.2)
        kept_before = bool(win.page_cache)
check("another account without a log out between clears the pages, too", kept_before and not win.page_cache)
win.account = who
rig.until(lambda: len(win.library.data["liked"]) > 0, 4)
rig.pump(0.3)

out = dict(player.extra)
player.extra = {"logged_in": False}
liked_before = len(win.library.data["liked"])
player.bump()
rig.pump(0.5)
check("logged out, nothing can be undone any more", not win.changes.done and not win.page_cache)
check("and an empty page says to log in, with the word for it", liked.message.text().startswith("Log in to Spotify") and
      [w.text() for w in liked.message_words] == ["log in"], liked.message.text())
if win.setup_card is not None:
    win.setup_card.reject()
player.extra = out
player.bump()
rig.until(lambda: len(win.library.data["liked"]) == liked_before, 4)
rig.pump(0.3)
check("logged in again, the library is back", len(win.library.data["liked"]) == liked_before)
rig.app.setActiveWindow(win)
player.order = []
player.bump()
rig.pump(0.4)
n = len(player.commands)
win.action_toggle_shuffle()
check("with nothing playing the words say so", "Nothing is playing" in win.status.text() and len(player.commands) == n)
player.start({"context_uri": "liked"})
player.bump()
rig.pump(0.3)

# ---------- what a reader hears ----------
from PySide6.QtGui import QAccessible  # noqa: E402
show_liked()
said = liked.model.data(liked.model.index(0, 1), Qt.ItemDataRole.AccessibleTextRole)
check("a row reads as a song", " by " in said and "liked" in said, said)
nameless = [type(w).__name__ for w in (win.sidebar, win.side, table, liked.filter, win.nowplaying.bar, win.nowplaying.vol_bar, box, s.tree)
            if not QAccessible.queryAccessibleInterface(w).text(QAccessible.Text.Name)]
check("lists, boxes and bars have names", not nameless, f"{nameless}")
rig.close()
check("no error was logged by a callback", not getattr(rig, "errors", None))
# ---------- found in daily use ----------
from twistedpair.gui.head import cover_urls as _urls  # noqa: E402
from twistedpair.daemon import COVER_URL as _ok  # noqa: E402
own_picture = "https://image-cdn-fa.spotifycdn.com/image/" + "ab" * 20
check("a playlist's own picture is used, not a collage", _urls(own_picture, [{"album": {"image": "x"}}] * 5) == [own_picture]
      and _ok.match(own_picture) and not _ok.match("https://image-cdn-fa.spotifycdn.com.evil.example/image/" + "ab" * 20)
      and not _ok.match("https://evil.example/image/" + "ab" * 20) and not _ok.match(own_picture + "\n"))
check("nothing in the settings leads to the old terminal screen", "ui" not in getattr(win.roots["settings"], "rows", {}) and
      "Opens as" not in "".join(w.text() for w in win.roots["settings"].findChildren(QLabel)))
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
