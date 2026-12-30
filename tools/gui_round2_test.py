"""The second trial's findings (2026-12-30), each as a check: the whole app
off screen on made-up data (tools/pretend.py). No player, no Spotify.

Usage: .venv\\Scripts\\python tools\\gui_round2_test.py
"""

import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pretend  # noqa: E402
from PySide6.QtCore import QEvent, Qt  # noqa: E402

rig = pretend.Rig(size=(1200, 760))
win, player = rig.win, rig.player
from twistedpair.gui import pages, window as wmod  # noqa: E402

failed = 0
spoken = []
_say = wmod.say
wmod.say = lambda w, text: spoken.append(text) or _say(w, text)
TEXT = Qt.ItemDataRole.AccessibleTextRole
NO_NET = ("network", "No connection to Spotify. Check the internet connection.")


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:88} {detail if not ok else ''}")


def front():
    rig.app.setActiveWindow(win)
    rig.pump(0.05)


def lines():
    """The last item menu's lines."""
    return rig.menus[-1]


front()
lib = win.library.data
by = {p["name"]: p for p in lib["playlists"]}
own = [p for p in lib["playlists"] if p.get("own")]

# ---------- the band ----------
for wide in (800, 1000, 1200):
    win.resize(wide, 700)
    rig.pump(0.1)
    win.flash("Could not remove Ghost Glass Rivers from songs that feel like the end of a very long film. " + NO_NET[1], "error")
    s = win.status
    check(f"R1 a reason of two lines is whole at {wide}", s.heightForWidth(s.width()) <= win.band.height() + 2
          and s.width() > win.band.width() * 0.5, f"{s.width()} {s.heightForWidth(s.width())} {win.band.height()}")
win.resize(1200, 760)
win.flash_until = 0
win.render_status()
rig.pump(0.1)

# ---------- refused together, tried again together ----------
liked = lib["liked"]
a, b, c = liked[5], liked[9], liked[14]
gym = by["gym"]
has = {t["uri"] for t in player.lib["contents"][gym["id"]]}
fresh = [t for t in player.lib["tracks"] if t["uri"] not in has][:2]
for op in ("op:unsave", "op:add_rows"):
    player.refuse[op] = NO_NET
for t in (a, b):
    win.like([t])
win.add_to_playlist(gym, fresh)
rig.pump(0.6)
check("R2 the band says how many did not go through", "3 changes did not go through" in win.status.text()
      or "3 changes" in win.messages[-1][1], win.messages[-1][1])
player.refuse.clear()
n = len(player.lib["contents"][gym["id"]])
win.action_change_again()
rig.pump(0.6)
gone = {t["uri"] for t in player.lib["liked"]}
check("R2 try again does all of them", a["uri"] not in gone and b["uri"] not in gone
      and len(player.lib["contents"][gym["id"]]) == n + 2 and not win.changes.can_try_again)
for _ in range(3):
    win.action_undo()
    rig.pump(0.2)
check("R10 an undo that works takes the old reason away", "Undone" in win.status.text() or "Liked again" in win.status.text(),
      win.status.text())

# ---------- undo in the moment of an add ----------
rig.pump(0.3)
mumbai = by["mumbai -> goa"]
has = {t["uri"] for t in player.lib["contents"][mumbai["id"]]}
one = next(t for t in player.lib["tracks"] if t["uri"] not in has)
before = len(player.lib["contents"][mumbai["id"]])
win.like([c])
rig.pump(0.3)
for some in (None, []):                         # its songs known here, and not known
    if some is not None:
        keep, lib["in_playlists"] = lib["in_playlists"], some
    player.delay = 0.3
    win.add_to_playlist(mumbai, [one])
    win.action_undo()
    rig.pump(1.6)
    player.delay = 0
    check("R3 undo right after an add takes back the add, nothing else", len(player.lib["contents"][mumbai["id"]]) == before
          and c["uri"] not in {t["uri"] for t in player.lib["liked"]}, f"{some}")
lib["in_playlists"] = keep
win.action_undo()
rig.pump(0.3)

# ---------- several songs ----------
win.open_from_side(gym)
rig.pump(0.3)
page = win.current_page()
ids = win.saved["tracks"]
mixed = next(r for r in range(page.model.rowCount() - 1) if (pages.liked_as(page.model.track_at(r), ids) is None)
             != (pages.liked_as(page.model.track_at(r + 1), ids) is None))
page.table.setFocus()
page.table.choose([mixed, mixed + 1], mixed)
rig.press("r")
check("R4 a mixed choice offers both", "Like the 1 not liked yet" in lines() and "Unlike the 1 liked" in lines(), f"{lines()}")
page.table.header_clicked(1)
page.table.select(2)
rig.press("r")
check("R7 a sorted playlist says how its songs can be moved", "Show its own order, to move songs" in lines())
rig.menu_line("Show its own order, to move songs").trigger()
check("R7 and that does it", page.can_place())
win.queue_songs([liked[i] for i in range(20, 26)])
rig.pump(0.3)
win.goto("queue")
rig.pump(0.4)
q = win.roots["queue"].list
mine = [r for r in range(q.count()) if q.entry(r).get("role") == "mine"]
q.setFocus()
q.clearSelection()
for r in mine[-2:]:
    q.item(r).setSelected(True)
q.setCurrentItem(q.item(mine[-1]), q.selectionModel().SelectionFlag.NoUpdate)
want = [q.entry(r)["uri"] for r in mine[-2:]]
rig.press("r")
line = rig.menu_line("Move to the top")
check("R6 several queued songs can be moved", line is not None, f"{lines()}")
line.trigger()
rig.pump(0.4)
check("R6 together, in their order", [t["uri"] for t in player.queue[:2]] == want)
said = [q.item(r).data(TEXT) or "" for r in range(q.count())]
check("R35 a reader hears whose song it is", any(x.endswith("playing") for x in said)
      and any(x.endswith("added by you") for x in said) and any(x.endswith("next from the list") for x in said), f"{said[:4]}")
win.queue_clear()
rig.pump(0.2)

# ---------- search ----------
front()
win.action_search()
box = win.roots["search"].box
box.setText(liked[30]["name"])
rig.pump(0.1)
s = win.roots["search"]
row = next(it for it in s.rows() if it.data(0, Qt.ItemDataRole.UserRole)[0] == "track")
s.tree.setFocus()
s.tree.setCurrentItem(row)
rig.press("enter")
rig.pump(0.2)
cmd = [x for x in player.commands if x[0] == "play_context"][-1][1]
check("R5 a song of the library found in Search plays on in its own list", bool(cmd.get("context_uri")), f"{list(cmd)}")

# ---------- places ----------
win.goto("artists")
rig.pump(0.3)
win.open_item("artist", lib["artists"][0])
rig.pump(0.4)
art = win.current_page()
check("R22 nothing claims to be all of an artist's songs", not art.which_words["all"].text().startswith("all"),
      art.which_words["all"].text())
if art.releases.count() > 2:
    art.releases.setFocus()
    art.releases.setCurrentRow(2)
    rig.press("enter")
    rig.pump(0.3)
    rig.press("backspace")
    rig.pump(0.2)
    check("R39 back from a release lands on that release", rig.app.focusWidget() is art.releases
          and art.releases.currentRow() == 2, f"{type(rig.app.focusWidget()).__name__} {art.releases.currentRow()}")
win.goto("home")
rig.pump(0.4)
hp = win.roots["home"]
hp.releases.setFocus()
hp.releases.setCurrentRow(3)
rig.press("enter")
rig.pump(0.3)
rig.press("backspace")
rig.pump(0.2)
check("R39 on Home, too", rig.app.focusWidget() is hp.releases and hp.releases.currentRow() == 3)
check("R43 the keys can play the most played", any("most played" in t.lower() for t, _ in hp.more_words()))
same = {t["uri"] for t in hp.top_model.tracks[:4]}
win.source = {"page": win.page_id(hp), "name": "Home", "root": "home", "trail": (), "uris": same, "list": list(same)}
win.state["now"].update(uri=next(iter(same)), context_uri=None)
check("R14 a few of the most played are not the most played", not win.plays_here(hp))
made = []
_real = win.ask_text
win.new_playlist([liked[2]], "Road trip")
rig.pump(0.4)
new = next(p for p in lib["playlists"] if p["name"] == "Road trip")
win.open_from_side(new)
rig.pump(0.3)
win.action_undo()
rig.pump(0.4)
check("R8 a new playlist that is undone leaves the screen", not win.opened and win.page_key() == "playlists")

# ---------- layouts and the side panel ----------
front()
for key in ("liked", "home"):
    win.apply_layout("tabs", save=False)
    win.goto(key)
    rig.pump(0.1)
    win.tabs.setFocus()
    win.apply_layout("desktop", save=False)
    rig.pump(0.1)
    check(f"R38 the keys stay on the page names when the layout changes ({key})", rig.app.focusWidget() is win.sidebar,
          type(rig.app.focusWidget()).__name__)


def cover():
    pix = win.side_cover.pixmap()
    return 0 if pix.isNull() else pix.width() / pix.devicePixelRatio()


win.goto("liked")
rig.pump(0.2)
win.action_toggle_lyrics()
rig.pump(0.1)
win.action_toggle_lyrics()
rig.pump(0.2)
check("R11 the big cover comes back with the side panel", cover() > 120, f"{cover()}")
win.resize(700, 700)
rig.pump(0.2)
win.resize(1200, 760)
rig.pump(0.2)
check("R11 after a narrow window as well", cover() > 120, f"{cover()}")
check("R19 the cover does not hold the panel open", win.side_cover.minimumSizeHint().width() <= 1
      or win.side_cover.minimumWidth() == 1 and win.lyrics_side.minimumSizeHint().width() < 200,
      f"{win.lyrics_side.minimumSizeHint().width()}")
for size, screen in ((18, 960), (14, 960)):
    win.cfg["text_size"] = size
    win.apply_theme(win.colours)
    win.apply_text_size()
    rig.pump(0.1)
    w, h = win.smallest()
    check(f"R30 at {size} the window fits half a screen", w <= 944 and h <= 480, f"{w} {h}")
    heads = [hp.heads[k][0] for k, _ in hp.SECTIONS]
    tight = [x.text() for head in heads for x in head.findChildren(pages.Word) if x.height() < x.sizeHint().height()]
    win.goto("home")
    rig.pump(0.3)
    tight = [x.text() for head in heads for x in head.findChildren(pages.Word) if x.height() < x.fontMetrics().height()]
    check(f"R32 the section words are whole at {size}", not tight, f"{tight}")
win.cfg["text_size"] = 11
win.apply_theme(win.colours)
win.apply_text_size()
rig.pump(0.1)

# ---------- what is said ----------
front()
other = own[3]
player.start({"context_uri": other["uri"]})
player.bump()
rig.pump(0.5)
tree = win.roots["playlists"]
win.goto("playlists")
rig.pump(0.2)
items = pages.shown_items(tree.tree)
heard = [it.data(0, TEXT) for it in items if (it.data(0, TEXT) or "").endswith("playing")]
side = [win.side.item(i).data(TEXT) for i in range(win.side.count()) if (win.side.item(i).data(TEXT) or "").endswith("playing")]
check("R28 a reader hears the playlist that plays, in both lists", len(heard) == 1 and other["name"] in heard[0]
      and len(side) == 1 and other["name"] in side[0], f"{heard} {side}")
spoken.clear()
was = dict(player.extra)
player.extra = {**was, "online": False}
player.bump()
rig.pump(0.4)
win.flash_until = 0
win.render_status()
check("R29 that the connection is gone is spoken once", sum("No connection" in x for x in spoken) == 1, f"{spoken}")
player.extra = was
player.bump()
rig.pump(0.4)
win.render_status()
check("R29 and that it is back", spoken and "No connection" not in spoken[-1], f"{spoken}")
spoken.clear()
name = win.current_song()["name"]
win.found(None, type("E", (), {"kind": "do", "payload": ("do", None, win.action_toggle_play)})(), False) \
    if False else win.run_action("toggle_play")
check("R33 pause is spoken however it was asked for", spoken and spoken[-1] in ("paused", "playing"), f"{spoken}")
win.goto("liked")
rig.pump(0.2)
lp = win.roots["liked"]
lp.filter.setText("night")
rig.pump(0.05)
check("R34 a filter says how many it leaves", lp.head.kind.text() == f"{lp.model.rowCount()} of {len(lp.model.tracks)} songs",
      lp.head.kind.text())
lp.clear_filter()
check("R34 and the head goes back", " of " not in lp.head.kind.text(), lp.head.kind.text())
lp.table.setFocus()
lp.table.select(2)
win.start_selecting(lp.table)
check("R42 marking says what is marked", "1 song marked" in win.status.text(), win.status.text())
rig.press("s")
rig.press("d")
check("R36 and names the keys, not the mouse", "2 songs marked" in win.status.text() and "right-click" not in win.status.text(),
      win.status.text())
win.stop_selecting(lp.table)
empty = by["empty one"]
win.open_from_side(empty)
rig.pump(0.3)
win.focus_page()
rig.press("r")
check("R45 an empty playlist's menu is about the playlist", not lines()[0].startswith("Playing:"), f"{lines()[:3]}")
tops = []
for key in ("home", "liked", "devices", "history"):
    win.goto(key)
    rig.pump(0.3)
    t = win.current_page().head.title
    tops.append(t.mapTo(win, t.rect().center()).y())
check("R26 the title stands at one height on every page", len(set(tops)) == 1, f"{tops}")

# ---------- the third code review ----------
front()
win.goto("queue")
win.queue_songs([liked[i] for i in range(60, 64)])
rig.pump(0.5)
q = win.roots["queue"].list
second = [q.entry(r) for r in range(q.count()) if q.entry(r).get("role") == "mine"][1]
win.play_queued(second)
rig.pump(1.0)
win.run_action("next_track")
rig.pump(1.0)
shown_ = [q.entry(r).get("uri") for r in range(q.count()) if q.entry(r).get("role") == "mine"]
check("the queue on screen goes on after play now", shown_ == [t["uri"] for t in player.queue], f"{len(shown_)} {len(player.queue)}")
win.failed_command = ("play_queued", {"role": "mine", "uri": "gone", "index": 0, "name": "Gone"})
n = len(player.commands)
win.action_try_again()
rig.pump(0.2)
check("try again is about the queued song, not the list before it", not [c for c in player.commands[n:] if c[0] == "play_context"],
      f"{player.commands[n:]}")
win.queue_clear()
rig.pump(0.2)
asks = []
real_fetch, win.client.fetch = win.client.fetch, lambda path, cb, *a, **k: (
    asks.append(path), cb({"status": "error"}, None)) if path.startswith("/api/lyrics") else real_fetch(path, cb, *a, **k)
win.lyrics_cache.clear()
win.lyrics_loading.clear()
for _ in range(20):
    win.render_lyric()
win.client.fetch = real_fetch
check("lyrics nobody can look up are not asked for without end", len(asks) <= 2, len(asks))
win.lyrics_cache.clear()
win.source = {"page": "x", "name": "History", "root": "history", "trail": (), "uris": {"a"}, "list": ["a"]}
win.play({"uris": [t["uri"] for t in liked[:3]], "offset": 0}, liked[0])
check("a few songs on their own are not from the list before them", win.source is None)
rig.pump(0.5)
win.goto("home")
rig.pump(0.4)
gets = len([g for g in player.gets if g.startswith("/api/home")])
win.play({"context_uri": "liked", "offset_uri": liked[8]["uri"]}, liked[8])
rig.pump(1.2)
check("Home hears of a song that was picked", len([g for g in player.gets if g.startswith("/api/home")]) > gets)
art_ = pages.ArtistPage(lib["artists"][3])
art_.client = win.client
art_.populate({"artist": lib["artists"][3], "tracks": [], "part": "songs"}, None, asked="songs")
art_.populate(None, RuntimeError("No connection."), asked="releases")
late_ = pages.ArtistPage(lib["artists"][4])
late_.client = win.client
late_.populate(None, RuntimeError("No connection."), asked="songs")
late_.populate({"artist": lib["artists"][4], "albums": [], "part": "releases"}, None, asked="releases")
check("...also when the half that failed came first", "songs did not load" in late_.message.text() and late_.message_words,
      late_.message.text())
check("the mini-player's lyrics are wired: a line plays from there, the word asks again",
      win.nowplaying.big.receivers("2seek_to_ms(int)") > 0 and win.nowplaying.big.receivers("2word_clicked()") > 0)
check("half an artist's page that did not load says so", "releases did not load" in art_.message.text() and art_.message_words,
      art_.message.text())
win.open_from_side(gym)
rig.pump(0.4)
page = win.current_page()
if not page.can_place():
    page.own_order()
page.table.setFocus()
page.table.select(4)
rig.press("r")
rig.menu_line("Move down").trigger()
rig.pump(0.3)
rig.press("r")
m = rig.last_menu
order_ = [t["uri"] for t in player.lib["contents"][gym["id"]]]
check("the move can be repeated", m.again is not None)
m.own_key_again("app_menu")
rig.pump(0.3)
check("but not with the other menu's key", [t["uri"] for t in player.lib["contents"][gym["id"]]] == order_)
from twistedpair.gui import client as gclient     # noqa: E402
check("settings keep their order, and nothing pressed waits behind a page", "/api/settings" in gclient.SWITCHES
      and "/api/shutdown" in gclient.AT_ONCE)

front()
target = next(p for p in lib["playlists"] if p.get("own") and p["name"] == "shower concerts")
inside_ = {t["uri"] for t in player.lib["contents"][target["id"]]}
fresh_ = next(t for t in player.lib["tracks"] if t["uri"] not in inside_)
win.action_add_to_playlist([fresh_])
rig.pump(0.6)
card = win.add_card
row = card.by_id[target["id"]]
was = (row.total, row.inside)
player.refuse["op:add_rows"] = NO_NET
player.delay = 0.2
for press in range(2):                          # in, and out again before Spotify has answered
    row.learnt = 0.0
    card.toggle(row)
rig.pump(1.2)
player.refuse.clear()
player.delay = 0
check("a refusal after two quick presses in the add card goes back to what Spotify has", (row.total, row.inside) == was,
      f"{(row.total, row.inside)} {was} {row.said}")
row.learnt = 0.0                                # the first goes through, the second is refused
player.refuse["op:take_rows"] = NO_NET
player.delay = 0.2
card.toggle(row)
card.toggle(row)
rig.pump(1.4)
player.refuse.clear()
player.delay = 0
check("...and when only the second is refused, to what the first one made", (row.total, row.inside) == (was[0] + 1, 1)
      and len(player.lib["contents"][target["id"]]) == was[0] + 1, f"{(row.total, row.inside)} {was}")
card.close()
front()
# another card on the same playlist while the first one's change is still under way, and that one is refused
extra = [t for t in player.lib["tracks"] if t["uri"] not in {x["uri"] for x in player.lib["contents"][target["id"]]}][:2]
player.delay = 0.3
win.action_add_to_playlist([extra[0]])
card = win.add_card
card.toggle(card.by_id[target["id"]])
card.close()
win.action_add_to_playlist([extra[1]])
card = win.add_card
card.toggle(card.by_id[target["id"]])
rig.pump(0.35)
player.refuse["op:add_rows"] = NO_NET
rig.pump(1.6)
player.refuse.clear()
player.delay = 0
rig.pump(0.3)
row, there = card.by_id[target["id"]], [t["uri"] for t in player.lib["contents"][target["id"]]]
check("the card tells the truth also about a change made beside it", row.inside == (extra[1]["uri"] in there)
      and row.total == len(there) and (row.said != "added" or extra[1]["uri"] in there), f"{row.total} {len(there)} {row.said}")
card.close()
front()

target = by["coding at 3am"]
there = player.lib["contents"][target["id"]]
three = [there[5]] + [t for t in player.lib["tracks"] if t["uri"] not in {x["uri"] for x in there}][:2]     # one is in it
win.action_add_to_playlist(three)
rig.pump(0.6)
card = win.add_card
row = card.by_id[target["id"]]
row.learnt = 0.0
card.toggle(row)
rig.pump(0.8)
check("the missing songs are added", row.said == "added" and row.inside == 3, (row.said, row.inside))
card.toggle(row)
rig.pump(0.8)
check("taking out what the card added is not called a failure", row.said == "removed" and row.inside == 1, (row.said, row.inside))
row.said, row.want, row.before = "added", 3, [(row.total, 1, None)]
card.truth(target["id"], row.total, {t["uri"] for t in three[:2]})
check("some of them went in: the number says so", card.state(row)[0] == "2 of 3 in it", card.state(row))
card.close()
front()
from twistedpair import config as conf    # noqa: E402
import pretend as pre                       # noqa: E402
real_update, held_ = conf.update, []


def busy(**c):
    held_.append(c)
    raise conf.Locked("held")


conf.update = busy
win.save(on_top=True)
win.save(volume_step=7)
conf.update = real_update
pre.saves.clear()
rig.pump(0.8)
check("settings another program holds are saved a moment later, all of them", {"on_top": True, "volume_step": 7} in pre.saves
      and not win.unsaved, f"{pre.saves}")

logins, real_fetch = [], win.client.fetch
win.client.fetch = lambda path, *a, **k: logins.append((path, dict(win.unsaved))) if path == "/api/login" else \
    real_fetch(path, *a, **k)
conf.update = busy
win.start_login("0123456789abcdef0123456789abcdef")
rig.pump(0.3)
check("the login does not start before the Client ID is saved", not logins, logins)
conf.update = real_update
rig.pump(1.0)
check("...and starts as soon as it is", logins == [("/api/login", {})], logins)
win.client.fetch = real_fetch

# ---------- signs where the bar is not ----------
front()
win.goto("liked")
win.action_lyrics_view()
rig.pump(0.2)
d = win.lyrics_dialog
was = d.heart.isVisible()
win.run_action("volume_up")
win.tell_dialog("volume_up")
rig.pump(0.3)
check("R40 the lyrics window says the volume", d.source.text().startswith("volume"), d.source.text())
rig.pump(2.0)
check("R40 for a moment", not d.source.text().startswith("volume"), d.source.text())
check("R40 and has the heart", was)
d.close()
front()
win.action_visuals()
rig.pump(0.2)
said = []
win.flash_until = 0
real_say, win.stage.say = win.stage.say, said.append
win.stage_action("volume_up")
win.flash("Liked Slow")
check("R40 the visuals say the volume and what a key did", len(said) == 2 and said[0].startswith("volume"), f"{said}")
win.stage.say = real_say
win.leave_visuals()
rig.pump(0.2)

# ---------- a player from before an update ----------
from twistedpair import daemon as dmod  # noqa: E402
check("the window needs exactly the player that comes with it", wmod.NEEDS_PLAYER == dmod.API_LEVEL)
keep = dict(player.extra)
for old in ({}, {"api": 2}):
    player.extra = {**keep, "api": None, **old}
    player.bump()
    rig.pump(0.4)
    win.flash_until = 0
    win.render_status()
    check(f"an older player is said, with the word that helps ({old})", win.band_word.text() == "restart it"
          and win.band_word.isVisible(), win.status.text())
    player.refuse["op:unsave"] = ("internal", "unknown op")
    win.like([liked[40]])
    rig.pump(0.4)
    player.refuse.clear()
    check("a change it does not know says that, not its own words", "unknown" not in win.status.text()
          and win.band_word.text() == "restart it", win.status.text())
asked, started = [], []
real_post, real_start = win.client.post, win.start_player
win.client.post = lambda path, body, cb, timeout=60: (asked.append((path, body)), cb({}, None))
win.start_player = lambda then=None: started.append(1)
win.confirm = lambda *x: True
win.restart_player()
rig.pump(1.0)
check("restart it: the player is asked to end for a restart, and started again", asked == [("/api/shutdown", {"restart": True})]
      and started == [1], f"{asked} {started}")
win.client.post, win.start_player = real_post, real_start
player.extra = keep
player.bump()
rig.pump(0.4)
win.flash_until = 0
win.render_status()
check("with the right player the band is itself again", win.band_word.text() != "restart it", win.band_word.text())

# ---------- logged out ----------
front()
rig.pump(0.2)
card = []
win.show_setup, real_setup = lambda: card.append(1), win.show_setup
for uri in (a, b, c):
    win.like([uri])
player.delay = 0.3
win.confirm = lambda *x: True
win.log_out()
rig.pump(2.5)
player.delay = 0
posts = [p for p, _ in getattr(player, "posts", [])]
check("R13 logging out waits for the changes under way", not win.changes.busy and not win.changes.unsent())
player.extra = {"logged_in": False}
player.bump()
rig.pump(0.4)
check("R17 no undo of the last account is offered", win.band_word.text() != "undo", win.band_word.text())
player.order = []
player.bump()
rig.pump(0.3)
card.clear()
win.on_refused("toggle", None, type("X", (), {"kind": "login", "__str__": lambda self: "x"})())
rig.pump(0.1)
check("R18 logged out, the play word opens the login", card == [1], f"{card}")
win.came_timer.start()
win.on_refused("toggle", None, type("X", (), {"kind": "network", "__str__": lambda self: NO_NET[1]})())
check("R20 no second, false message after a refused play", not win.came_timer.isActive())

print("ALL PASSED" if not failed else f"{failed} FAILED", flush=True)
rig.close()
sys.exit(1 if failed else 0)
