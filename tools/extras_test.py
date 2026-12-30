"""What the app has beside music, each with its switch: podcasts and
audiobooks. Off screen on made-up data (tools/pretend.py).

Usage: .venv\\Scripts\\python tools\\extras_test.py
"""

import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pretend  # noqa: E402

rig = pretend.Rig(size=(1300, 800), layout="desktop")
win, player = rig.win, rig.player
from twistedpair.gui import window as wmod  # noqa: E402
from twistedpair.gui.nowplaying import like_state  # noqa: E402
from twistedpair.gui.pages import likeable  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:88} {detail if not ok else ''}")


def names():
    return [win.sidebar.item(i).text() for i in range(win.sidebar.count()) if not win.sidebar.isRowHidden(i)]


win.show()
rig.app.setActiveWindow(win)
rig.pump(0.3)
check("both have a page", {"Podcasts", "Audiobooks"} <= set(names()))
win.goto("podcasts")
rig.pump(0.4)
page = win.roots["podcasts"]
check("the saved podcasts, by whom, with how many episodes", page.list.count() == 1 and "120 episodes" in page.list.item(0).text(),
      page.list.count() and page.list.item(0).text())
rig.grab("podcasts")
win.focus_page()
page.list.setCurrentRow(0)
win.open_result(page.open_current())
rig.pump(0.5)
show = win.current_page()
check("one opened: its episodes, how far each was heard", show.kind == "show" and show.model.rowCount() == 50
      and show.model.notes[:3] == ["heard", "11 min left", "22:00"], getattr(show, "model", None) and show.model.notes[:3])
check("its facts and its words", "120 episodes" in show.header.text() and "Words & more" in show.header.text()
      and list(show.action_words) == ["play", "older"], (show.header.text(), list(show.action_words)))
rig.grab("podcast")
win.page_action(show, "older")
rig.pump(0.4)
check("more episodes under them", show.model.rowCount() == 100 and "older" in show.action_words)
win.page_action(show, "older")
rig.pump(0.4)
check("...to the last one", show.model.rowCount() == 120 and "older" not in show.action_words, show.model.rowCount())
show.load(win.client)
rig.pump(0.4)
check("read again: all of them stay", show.model.rowCount() == 120 and "older" not in show.action_words, (show.model.rowCount(), list(show.action_words)))
ep = show.model.tracks[4]
check("an episode is no song: no heart", not likeable(ep) and like_state(ep) is None)
show.table.select(4)
win.open_result(show.open_current())
rig.pump(0.3)
sent = [a for a in player.commands if a[0] == "play_context"][-1][1] if hasattr(player, "commands") else None
now = win.current_song()
check("Enter plays it inside its podcast", now.get("uri") == ep["uri"] or (sent or {}).get("offset_uri") == ep["uri"], (now.get("name"), sent))
rig.menus.clear()
win.focus_page()
win.action_item_menu()
lines = rig.menus[-1]
check("its menu has nothing that only songs have", not any(w in " ".join(lines) for w in ("Like", "Add to playlist", "album")) and "Add to queue" in lines
      and "This podcast" in " ".join(lines), lines)

# ---------- search, saving, taking back ----------
win.goto("search")
s = win.roots["search"]
s.box.setText("two")
s.run()
rig.pump(0.6)
check("the search asks for them too", [k for k, _ in s.KINDS][-2:] == ["show", "audiobook"] and [x["name"] for x in s.results["show"]["items"]] == ["Two Mics"],
      s.results.get("show"))
mics = s.results["show"]["items"][0]
win.save_show(mics, True)
rig.pump(0.3)
check("saved: on its page at once, and at Spotify", win.show_saved(mics) and mics["id"] in player.saved_shows)
win.action_undo()
rig.pump(0.3)
check("undone", not win.show_saved(mics) and mics["id"] not in player.saved_shows)
win.open_item("show", mics)
rig.pump(0.4)
check("opened from the search, three episodes and no more", win.current_page().model.rowCount() == 3 and "older" not in win.current_page().action_words)

win.open_item("audiobook", player.shows[2])
rig.pump(0.4)
check("an audiobook Spotify does not let play says so", "does not let your account play the chapters" in win.current_page().message.text(),
      win.current_page().message.text())

# ---------- an episode is no song, wherever it is ----------
ep = {**show.model.tracks[6]}
posts = lambda: [p for p in player.posts if "action" in p[0]] if hasattr(player, "posts") else []  # noqa: E731
from twistedpair.gui import drag, edits as ed  # noqa: E402
sent_ops = []
_make = win.changes.make
win.changes.make = lambda change: sent_ops.append(change.label) or _make(change)
said = []
_flash = win.flash
win.flash = lambda text, *a, **k: said.append(text) or _flash(text, *a, **k)
own = next(p for p in win.library.data["playlists"] if p.get("own"))
win.like([ep])
win.add_to_playlist(own, [ep])
win.action_add_to_playlist([ep])
check("not liked, not put into a playlist, and why is said", not sent_ops and any("liked" in t for t in said) and said.count(ed.NOT_IN_LISTS) == 2,
      (sent_ops, said))
win.add_to_playlist(own, [ep, win.library.data["liked"][20]])
rig.pump(0.3)
check("among songs it is left out", len(sent_ops) == 1 and "2 songs" not in sent_ops[0], sent_ops)
win.changes.make = _make
check("dragged out as text it is an episode's address", "open.spotify.com/episode/" in drag.mime_for([ep]).text())
win.goto("podcasts")
rig.pump(0.2)
win.open_item("show", player.shows[0])
rig.pump(0.3)
page = win.current_page()
page.filter.setText("part 12")
rig.pump(0.1)
from twistedpair import daemon as dm  # noqa: E402
cmd = page.play_command(page.model.shown()[0])
check("in a filtered podcast an episode can be played", all(dm.EPISODE.fullmatch(x) for x in cmd.get("uris") or []) or cmd.get("offset_uri"), cmd)
page.clear_filter()
top = {**page.model.tracks[0], "id": "new", "uri": "spotify:episode:new", "name": "Brand new"}
page.asked_to, page.more = 100, True
rows_before = page.model.rowCount()
page.populate({"show": player.shows[0], "tracks": [top] + page.model.tracks[:49], "total": 121, "more": True}, None)
check("a new episode comes on top, the ones fetched before stay", page.model.rowCount() == rows_before + (rows_before > 50 or 0)
      and page.model.tracks[0]["name"] == "Brand new", (rows_before, page.model.rowCount()))
book = win.show_of({"album": {"uri": "spotify:show:b1", "type": "audiobook", "name": "B"}})
check("a chapter leads to its audiobook, not to a podcast", book["type"] == "audiobook" and book["id"] == "b1", book)
pods = win.roots["podcasts"]
pods.loaded, pods.given, pods.client = False, [], None      # never opened in this session
win.save_show(player.shows[1], True)
rig.pump(0.5)
check("saving before the page was read keeps the other saved ones", {x["name"] for x in pods.given} == {"The Rest of Rome", "Two Mics"},
      [x["name"] for x in pods.given])
win.action_undo()
rig.pump(0.3)
win.flash = _flash

# ---------- mixes and radio ----------
from twistedpair import mixes as mx  # noqa: E402

win.goto("home")
rig.pump(0.5)
home = win.roots["home"]
check("Home has the mixes, asked for once", home.mixes.isVisible() and home.mixes.count() == 2
      and sum(g == "/api/mixes" for g in player.gets) == 1, (home.mixes.count(), [g for g in player.gets if "mix" in g]))
home.mixes.setFocus()
home.mixes.setCurrentRow(0)
win.open_result(home.open_current())
rig.pump(0.3)
mix = win.current_page()
check("one opened: its songs, nothing asked for", mix.kind == "mix" and mix.model.rowCount() == 30 and "what you play" in mix.header.text(), mix.kind)
rig.grab("mix")
win.focus_page()
rig.menus.clear()
win.action_item_menu()
check("its menu: play, queue, keep as a playlist", "This mix" in rig.menus[-1] and "Start a radio" in rig.menus[-1], rig.menus[-1])
liked = win.library.data["liked"]
win.start_radio(liked[8])
rig.pump(0.5)
check("a radio opens and plays, the song first", win.current_page().page_title.startswith("Radio: ") and win.current_page().model.rowCount() == 25
      and win.current_song().get("uri") == liked[8]["uri"], (win.current_page().page_title, win.current_song().get("name")))
where = win.current_page()
win.start_radio(liked[5])
rig.pump(0.4)
check("nothing goes with it: said, and nothing else happens", win.current_page() is where and win.current_song().get("uri") == liked[8]["uri"])
win.change_setting("with_mixes", False)
win.goto("home")
rig.pump(0.3)
rig.menus.clear()
win.action_item_menu(item=("track", liked[0]))
check("switched off: not on Home, not in the menu", not home.mixes.isVisible() and home.heads["mixes"][0].isHidden() and "Start a radio" not in rig.menus[-1])
win.change_setting("with_mixes", True)
rig.pump(0.3)
check("on again: there again", home.mixes.isVisible())

S = lambda n, a, i=0: {"uri": f"u{n}", "id": f"i{n}", "name": f"s{n}", "artists": [{"name": a}], "album": {}}  # noqa: E731
DAY = 86400
plays = [{**S(n % 40, "A" if n % 40 < 20 else f"B{n % 7}"), "played_at": 50 * DAY + n * 200 + (n // 20) * 4000, "heard": 60_000} for n in range(400)]
plays += [{**S(900 + n, "Skipped"), "played_at": 50 * DAY + n * 200, "heard": 3000} for n in range(60)]
plays += [{**S(200 + n % 15, f"C{n % 5}"), "played_at": 5 * DAY + n * 200, "heard": None} for n in range(60)]
hearts = [S(n, f"L{n % 9}") for n in range(300, 330)] + [S(3, "A")]
now = 60 * DAY
got = mx.mixes(plays, hearts, {}, now, "2026-12-30")
by = {m["id"]: m["tracks"] for m in got}
u = lambda ts: [t["uri"] for t in ts]  # noqa: E731
check("no song twice, none that was only skipped", all(len(set(u(t))) == len(t) for t in by.values())
      and not any(int(x[1:]) >= 900 for t in by.values() for x in u(t)))
check("liked and never heard; not for a while", set(u(by["unheard"])) == {f"u{n}" for n in range(300, 330)}
      and set(u(by["back"])) == {f"u{200 + n}" for n in range(15)}, (len(by["unheard"]), len(by.get("back", []))))
check("the same all day, another tomorrow", mx.mixes(plays, hearts, {}, now, "2026-12-30") == got
      and mx.mixes(plays, hearts, {}, now, "2026-12-31") != got)
check("nothing to go by: no mixes", mx.mixes([], [], {}, now, "x") == [] and mx.radio("u1", [], [], {}) == [])
r = mx.radio("u3", plays, hearts, {"p": [S(3, "A"), S(777, "Z")]}, [S(800 + n, "A") for n in range(20)], seed=2)
check("radio: the song first, a playlist's neighbour, new ones of the artist", u(r)[0] == "u3" and "u777" in u(r)
      and 5 <= sum(800 <= int(x[1:]) < 900 for x in u(r)) <= 12 and len(set(u(r))) == len(r) <= mx.SIZE, u(r))
few = [{**S(500, "Q"), "played_at": 1, "heard": 60_000}, {**S(501, "R"), "played_at": 100, "heard": 60_000}]
few += [{**S(501 + n, f"D{n}"), "played_at": 9000 + n * 100, "heard": 60_000} for n in range(40)]
r = mx.radio("u500", few, [], {}, seed=3)
check("a song heard once: what goes with its neighbour comes along", len(r) >= 6 and u(r)[0] == "u500" and len(set(u(r))) == len(r), len(r))
mixed = mx.spread([S(n, "X") for n in range(10)] + [S(n, "Y") for n in range(20, 30)], mx.random.Random(1))
check("artists take turns", not any(mx.artist_of(a) == mx.artist_of(b) for a, b in zip(mixed, mixed[1:])))

# ---------- credits ----------
from twistedpair import credits as cr  # noqa: E402
from twistedpair.gui import dialogs  # noqa: E402

cards = []
dialogs.CreditsCard.exec = lambda self: cards.append((self.title.text(), self.list.rowCount(), self.none.isHidden()))
win.goto("liked")
rig.pump(0.3)
win.focus_page()
rig.menus.clear()
win.action_item_menu()
check("a song's menu offers its credits, and asks for none by itself", "Credits..." in rig.menus[-1]
      and not any("credits" in g for g in player.gets))
songs = win.library.data["liked"]
win.show_credits(songs[0])
rig.pump(0.3)
win.show_credits(songs[1])
rig.pump(0.3)
check("opened: the people; and words when nobody is known", [c[1:] for c in cards] == [(3, True), (0, False)], cards)
win.change_setting("with_credits", False)
rig.menus.clear()
win.action_item_menu()
check("switched off: not in the menu", "Credits..." not in rig.menus[-1])
win.change_setting("with_credits", True)

A = lambda n: {"name": n}  # noqa: E731
rec = {"relations": [{"type": "producer", "artist": A("Pat")}, {"type": "vocal", "attributes": ["lead vocals"], "artist": A("Fay")},
                     {"type": "instrument", "attributes": ["piano"], "artist": A("Fay")}, {"type": "instrument", "attributes": ["piano"], "artist": A("Fay")},
                     {"type": "performance", "work": {"relations": [{"type": "writer", "artist": A("Fay")}, {"type": "writer", "artist": A("Pat")}]}},
                     {"type": "samples material", "artist": A("X")}, "junk", {"type": "producer"}]}
check("in the order of a sleeve: written, made, played", cr.people(rec) == [["Written by", ["Fay", "Pat"]], ["Produced by", ["Pat"]],
      ["Fay", ["lead vocals, piano"]]], cr.people(rec))


class Spotify:
    asked = 0

    def get(self, path):
        self.asked += 1
        return {"name": "A secret song", "external_ids": {"isrc": self.code}}


class Answer:
    def __init__(self, d):
        self.raw = __import__("json").dumps(d).encode()

    read = lambda self, n=-1: self.raw
    __enter__ = lambda self: self
    __exit__ = lambda self, *a: None


sent, busy = [], [2]


def server(req, timeout):
    sent.append((req.full_url, dict(req.header_items()), cr.time.monotonic()))
    if busy[0]:
        busy[0] -= 1
        raise cr.HTTPError(req.full_url, 503, "busy", {}, None)
    return Answer({"recordings": [{"id": "32c7e292-14f1-4080-bddf-ef852e0a4c59"}, {"id": "../x"}]} if "/isrc/" in req.full_url else rec)


cr.urlopen, cr.GAP = server, 0.05
api = Spotify()
api.code = "GBUM71029622"
store = cr.Credits(api, Path(pretend.tempfile.mkdtemp()))
rows = store.get("abc")["rows"]
check("a busy server is asked again, more and more slowly", len(rows) == 3 and len(sent) == 4
      and sent[2][2] - sent[1][2] > sent[1][2] - sent[0][2], [round(b[2] - a[2], 3) for a, b in zip(sent, sent[1:])])
said = " ".join(u + str(h) for u, h, _t in sent).lower()
check("only the recording's code goes out: no name, no app, no account", "gbum71029622" in said and "secret" not in said
      and "twistedpair" not in said and "spotify" not in said and all(set(h) <= {"User-agent", "Accept"} for _u, h, _t in sent), said[:200])
n = len(sent), api.asked
check("asked for once, then from the disk", store.get("abc")["rows"] == rows and (len(sent), api.asked) == n)
busy[0] = 10 ** 6
cr.PATIENCE = 0.4
api.code = "GBUM71029623"
began = cr.time.monotonic()
try:
    store.get("ghi")
    check("a server that stays busy: given up in time", False)
except cr.HTTPError:
    check("a server that stays busy: given up in time", cr.time.monotonic() - began < 1.5, cr.time.monotonic() - began)
busy[0] = 0
two = {"recordings": [{"id": "32c7e292-14f1-4080-bddf-ef852e0a4c59"}, {"id": "32c7e292-14f1-4080-bddf-ef852e0a4c50"}]}
small = {"relations": rec["relations"][:1]}


def half(req, timeout):
    if "/isrc/" in req.full_url:
        return Answer(two)
    if req.full_url.count("4c50"):
        raise TimeoutError("late")
    return Answer(small)


cr.urlopen = half
check("one entry does not answer: the other's people are shown, and it is not taken as final",
      store.get("jkl")["rows"] == [["Produced by", ["Pat"]]] and not (store.folder / "jkl.json").exists())
cr.urlopen = lambda req, timeout: Answer(["odd"])
try:
    store.get("mno")
    check("an odd answer is not kept as 'nobody knows'", False)
except ValueError:
    check("an odd answer is not kept as 'nobody knows'", not (store.folder / "mno.json").exists())
cr.urlopen = server
n = len(sent), api.asked
api.code = "../../etc"
check("a code that is none is not sent", store.get("def")["rows"] == [] and len(sent) == n[0])
try:
    store.get("../abc")
    check("an id that is none is refused", False)
except ValueError:
    check("an id that is none is refused", True)

# ---------- the switches ----------
win.goto("podcasts")
rig.pump(0.2)
player.gets.clear()
win.change_setting("with_podcasts", False)
rig.pump(0.3)
check("switched off while its page shows: Home, and no name of it", win.page_key() == "home" and "Podcasts" not in names() and "Audiobooks" in names(),
      (win.page_key(), names()))
check("the search asks for it no more", "show" not in [k for k, _ in s.KINDS])
check("the app menu's Go to and the way back leave it out", "podcasts" not in dict(win.page_names())
      and not any(p[0] == "podcasts" or any(k == "show" for k, _x in p[1]) for p in win.history), win.history)
from twistedpair import links  # noqa: E402
check("a copied link to a podcast or a book can be pasted", links.parse("https://open.spotify.com/show/" + "a" * 22) == ("show", "a" * 22)
      and links.parse("https://open.spotify.com/audiobook/" + "b" * 22) == ("audiobook", "b" * 22))
win.sidebar.setFocus()
keys = [k for k, _ in wmod.PAGES]
win.sidebar.setCurrentRow(keys.index("artists"))
win.move_in_focus(1)
check("the keys step over it", win.page_key() == "audiobooks", win.page_key())
win.move_in_focus(-1)
check("...both ways", win.page_key() == "artists", win.page_key())
check("it is not in the finder's pages", not any(getattr(e, "text", getattr(e, "name", "")) == "Podcasts" for e in win.finder_entries())
      if hasattr(win, "finder_entries") else True)
win.change_setting("with_audiobooks", False)
player.gets.clear()
win.goto("home")
s.box.setText("one more")
s.run()
rig.pump(0.4)
check("both off: nothing was asked for them", not any("/api/show" in g for g in player.gets), [g for g in player.gets if "show" in g])
win.change_setting("with_podcasts", True)
win.change_setting("with_audiobooks", True)
rig.pump(0.2)
check("on again: there again", {"Podcasts", "Audiobooks"} <= set(names()) and win.cfg["with_podcasts"] is True)
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
os._exit(bool(failed))
