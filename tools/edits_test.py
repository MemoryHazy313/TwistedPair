"""Every change to a playlist, the queue and the likes, and its undo: the real
window side (gui/edits.py, undo.py), the real background player (daemon.py's
routes, library.py, playqueue.py) and a pretended Spotify in one process.

First each trouble the trial found, one by one. Then random sequences:
playlists with a song twice, episodes, files from the PC and songs Spotify
does not take; every request may be refused, get no answer (made or not), or
the player ends in the middle of it; the phone changes the list between any
two requests; undo, redo and "try again" at any moment; the window closed.
Afterwards Spotify's list, the kept copy and the rows on screen must be the
same, and no song may be gone, or there twice, that the window was not told
of. No network, no daemon process, no settings written.

Usage: .venv\\Scripts\\python tools\\edits_test.py [rounds] [first round's number]
"""

import gc
import json
import logging
import os
import random
import sys
import tempfile
import time
from collections import Counter, deque
from pathlib import Path
from types import SimpleNamespace

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from twistedpair import client as cmod, config, daemon as dmod, library, playqueue  # noqa: E402
from twistedpair.gui import pages, undo  # noqa: E402
from twistedpair.gui.edits import Edits  # noqa: E402
from twistedpair.gui.side import Library as Shelf  # noqa: E402
from twistedpair.gui.undo import Changes  # noqa: E402
from twistedpair.webapi import WebAPIError  # noqa: E402

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 600
FIRST = int(sys.argv[2]) if len(sys.argv) > 2 else 0
if ROUNDS > 1200:       # about 1 MB stays in use per round: three runs of 3000 took the whole PC's memory
    sys.exit("At most 1200 rounds in one run (1.2 GB). For more, run it again with a later first round: 1200 1200, "
             "1200 2400, one after the other.")
TRACE = False                           # one round alone: every request is printed
logging.disable(logging.CRITICAL)
library.TRY_AGAIN, library.LOOK_AFTER, undo.ASK_AGAIN = (0, 0, 0), (0, 0, 0, 0), (0,) * 8      # nobody waits here
library.LateFile.later = lambda self: setattr(self, "timer", SimpleNamespace(cancel=lambda: None))   # no threads
library.Library._settle_later = lambda self, seconds: None                                   # the test says when
disk = {}                               # the queue's file, as far as this test writes it
playqueue.write_whole = lambda path, data, **k: disk.__setitem__(path, data)
app = QApplication([])
failed = 0
broken = []                             # faults of ours that undo.py swallows, so that the changes after them go on
undo.log.exception = lambda *a, **k: broken.append(repr(sys.exc_info()[1]))
T, F, E = "spotify:track:", "spotify:local:", "spotify:episode:"
DEAD = T + "99"                         # a song Spotify does not put into any playlist


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:88} {detail if not ok else ''}")


def track(n):
    n = str(n)
    uri = n if ":" in n else T + n
    n = uri.split(":")[-1]
    return {"id": None if uri.startswith(F) else n, "uri": uri, "name": f"Song {n}", "artists": [{"id": "a", "name": "X"}],
            "album": {"id": "al", "name": "Al"}, "duration": 1000, "added_at": None, "is_local": uri.startswith(F)}


class Crash(BaseException):
    """The background player ends in the middle of what it does."""


class Spotify:
    """Spotify's side, in place of webapi.WebAPI. Entries are [uri, number]:
    the number tells two copies of a song apart, as Spotify's snapshots do."""

    def __init__(self):
        self.lists, self.names, self.version, self.old = {}, {}, {}, {}
        self.saved, self.calls, self.serial = [], [], 0
        self.library_ids = []
        self.plan = deque()             # what happens to the next requests: None or a kind of trouble
        self.trouble = lambda method: None
        self.between = lambda: None     # called before every request (the phone)
        self.online, self.lag = True, 0

    def new_list(self, pid, uris):
        self.lists[pid], self.names[pid], self.version[pid] = [self.entry(u) for u in uris], pid, 0
        self.library_ids.insert(0, pid)
        self.remember(pid)

    def entry(self, uri):
        self.serial += 1
        return [uri, self.serial]

    def uris(self, pid="p"):
        return [u for u, _n in self.lists[pid]]

    def snapshot(self, pid):
        return f"{pid}-{self.version[pid]}"

    def remember(self, pid):
        self.old[self.snapshot(pid)] = list(self.lists[pid])

    def bump(self, pid):
        self.version[pid] += 1
        self.remember(pid)
        return {"snapshot_id": self.snapshot(pid)}

    def head(self, pid):
        return {"id": pid, "uri": f"spotify:playlist:{pid}", "name": self.names[pid], "owner": {"id": "me"},
                "snapshot_id": self.snapshot(pid), "items": {"total": len(self.lists[pid])}, "images": []}

    # ---------- as webapi.WebAPI is asked ----------

    def ask(self, method, path, params, body):
        self.between()
        self.calls.append((method, path, body))
        what = self.plan.popleft() if self.plan else self.trouble(method)
        if TRACE:
            print("      ", method, path, body or "", "->", what or "", [u.split(":")[-1] for u in self.uris()] if "p" in self.lists else "")
        if what == "crash":
            raise Crash()
        if what == "crash after":
            self.answer(method, path, params or {}, body)
            raise Crash()
        if what in ("lost", "lost, made", "broken, made"):
            if what != "lost":
                try:
                    self.answer(method, path, params or {}, body)
                except WebAPIError:
                    pass
            e = WebAPIError(502 if what == "broken, made" else 0, "no answer")
            e.unsure = True
            raise e
        if what:
            raise WebAPIError(what, "no", retry_after=99 if what == 429 else None)
        return self.answer(method, path, params or {}, body)

    def answer(self, method, path, params, body):
        seg = path.strip("/").split("/")
        if path == "/me":
            return {"id": "me", "display_name": "Me"}
        if path == "/me/library":
            uris = params["uris"].split(",")
            if len(uris) > 40 or (DEAD in uris):
                raise WebAPIError(400, "bad uris")
            self.saved = [u for u in self.saved if u not in uris]
            self.library_ids = [i for i in self.library_ids if f"spotify:playlist:{i}" not in uris]
            if method == "PUT":
                self.saved[:0] = [u for u in uris if ":playlist:" not in u]
                self.library_ids[:0] = [u.split(":")[-1] for u in uris if ":playlist:" in u]
            return None
        if path == "/me/playlists":
            if method == "POST":
                pid = f"new{len(self.lists)}"
                self.new_list(pid, [])
                self.names[pid] = body["name"]
                return self.head(pid)
            return {"items": [self.head(i) for i in self.library_ids], "total": len(self.library_ids), "next": None}
        pid = seg[1]
        lst = self.lists[pid]
        if len(seg) == 2:
            if method == "PUT":
                self.names[pid] = body["name"]
                return None
            return self.head(pid)
        if method == "GET":
            return {"items": [self.raw(u) for u, _n in lst], "total": len(lst), "next": None}
        if method == "POST":
            at = body.get("position", len(lst))
            if at > len(lst) or len(body["uris"]) > 100 or any(u.startswith(F) or u == DEAD for u in body["uris"]):
                raise WebAPIError(400, "Index out of bounds")
            lst[at:at] = [self.entry(u) for u in body["uris"]]
        elif method == "DELETE":            # what the snapshot it is asked for holds: what came later stays
            then = {n for _u, n in self.old[body.get("snapshot_id") or self.snapshot(pid)]}
            gone = {x["uri"] for x in body["items"]}
            lst[:] = [x for x in lst if x[0] not in gone or x[1] not in then]
        else:                               # a move is made on that snapshot too, and carried over
            then = self.old[body.get("snapshot_id") or self.snapshot(pid)]
            s, n, to = body["range_start"], body["range_length"], body["insert_before"]
            if s + n > len(then) or to > len(then):
                raise WebAPIError(400, "Index out of bounds")
            block = [x for x in then[s:s + n] if x in lst]
            below = next((x for x in then[to:] if x in lst and x not in block), None)
            rest = [x for x in lst if x not in block]
            at = rest.index(below) if below else len(rest)
            lst[:] = rest[:at] + block + rest[at:]
        return self.bump(pid)

    @staticmethod
    def raw(uri):
        t = track(uri)
        return {"added_at": "2026-01-01T00:00:00Z", "item": {
            "type": "episode" if uri.startswith(E) else "track", "id": t["id"], "uri": uri, "name": t["name"],
            "is_local": t["is_local"], "duration_ms": 1000, "artists": [], "album": {}}}

    def get(self, path, params=None, background=False):
        return self.ask("GET", path, params, None)

    def pages(self, path, params=None, limit=50, key=None, max_items=None, background=False, strict=False):
        return list(self.ask("GET", path, params, None)["items"])

    def put(self, path, params=None, body=None):
        return self.ask("PUT", path, params, body)

    def post(self, path, params=None, body=None):
        return self.ask("POST", path, params, body)

    def delete(self, path, params=None, body=None):
        return self.ask("DELETE", path, params, body)


class Player:
    """The background player, reached as the window reaches it: requests are
    answered when the test says so (deliver), by the daemon's own routes."""

    def __init__(self, spotify):
        self.spotify = spotify
        self.jobs = deque()
        self.lose = lambda: None            # "before" / "after": the window hears nothing of this one
        self.told = Counter()               # songs in and out, by every answer the window got
        self.crashes = 0
        self.windows = []
        self.fresh()

    def fresh(self):
        """The player started (again): what it knows is what it wrote down."""
        self.lib = library.Library(self.spotify)
        self.lib.me, self.lib.owner = {"id": "me"}, "me"
        self.lib.data["playlists"] = [library.norm_playlist(self.spotify.head(i), "me") for i in self.spotify.library_ids]
        d.library = self.lib

    def ask(self, method, path, body=None):
        body = json.loads(json.dumps(body))
        headers = {"Host": f"127.0.0.1:{d.port}", cmod.KEY_HEADER: d.api_key}
        status, raw, _type = d.handle(method, path, {}, json.dumps(body).encode() if body is not None else b"", headers)
        if status >= 400:
            raise cmod._error(status, raw)
        return json.loads(raw)

    def post(self, path, body, callback=None, timeout=30):
        self.jobs.append(("POST", path, body, callback))

    def fetch(self, path, callback, timeout=60, still=None):
        self.jobs.append(("GET", path, None, callback))

    def deliver(self, n=1):
        while self.jobs and n:
            n -= 1
            method, path, body, callback = self.jobs.popleft()
            result, error, lost = None, None, self.lose() if method == "POST" else None
            if lost == "before":
                error = cmod.DaemonDown("no answer")
            else:
                try:
                    result = self.ask(method, path, body)
                except cmod.DaemonError as e:
                    error = e
                except Crash:
                    self.crashes += 1
                    d.library.editing = None
                    self.fresh()
                    error = cmod.DaemonDown("no answer")
                if lost:
                    result, error = None, cmod.DaemonDown("no answer")
                if lost == "ends after":
                    queue_restarts()
            if TRACE and method == "POST":
                print("   ", path, body.get("op"), {k: v for k, v in body.items() if k in ("rows", "uris", "change")}, "=>",
                      str(result)[:300], repr(error), lost or "")
            if method == "POST" and "library" in path:
                # (after an unsure one the same change is asked again: its whole answer counts)
                did = result if error is None else None if getattr(error, "unsure", False) else getattr(error, "part", None)
                for r in (did or {}).get("added") or []:
                    self.told[r["uri"]] += 1
                for r in (did or {}).get("taken") or []:
                    self.told[r["uri"]] -= 1
            if callback is not None:
                callback(result, error)

    def settle(self, w=None):
        """Everything asked for is answered, also what is asked again after a pause."""
        quiet = 0
        for _ in range(4000):
            app.processEvents()
            quiet = 0 if self.jobs or (w is not None and any(x.changes.busy for x in self.windows)) else quiet + 1
            number = self.lib.changed["playlists"], self.crashes
            for x in self.windows if quiet == 2 and w is not None else ():
                if x.__dict__.get("number") != number:                  # as follow_library does
                    x.number = number
                    x.library.load(("playlists",))
            if quiet > 3:
                return True
            self.deliver()
        return False


class Bar:
    def show_state(self, *a, **k):
        pass


class Window(Edits):
    """As much of MainWindow as the changes need."""

    def __init__(self, player):
        self.client = self.player = player
        player.windows.append(self)
        self.changes = Changes(player)
        self.library = Shelf(player)
        self.library.changed.connect(self.library_moved)
        self.saved = {"tracks": set(), "albums": set(), "artists": set()}
        self.page_cache, self.kept_rows, self.cfg = {}, {}, {"folders": {}, "pinned": []}
        self.roots = {"playlists": pages.PlaylistsPage({}), "queue": pages.QueuePage(),
                      "liked": pages.TrackListPage("Liked Songs", "/x", context_uri="liked"),
                      "albums": pages.ListPage("Albums", "/x", "album", pages.album_parts),
                      "artists": pages.ListPage("Artists", "/x", "artist", pages.album_parts)}
        self.side_queue = pages.QueuePage()
        self.nowplaying = Bar()
        self.add_card = None
        self.state = {"now": None}
        self.said, self.wrong, self.asked = [], [], []
        self.answer_yes = True
        self.page = None
        self.offers = []                    # what the band's "undo" would take back, beside every sentence that has it
        self.changes.said.connect(lambda text, undo: (self.said.append(text), self.offers.append(
            (text, self.changes.done[-1].label if self.changes.done else None)) if undo else None))
        self.changes.failed.connect(lambda label, e: self.wrong.append(f"{label}. {e}"))
        self.again = []                     # the sentences that have "try again" beside them
        self.changes.said.connect(lambda text, undo: self.again.append(text) if self.changes.again_here else None)
        self.changes.failed.connect(lambda label, e: self.again.append(label) if self.changes.again_here else None)

    def flash(self, text, *a, **k):
        self.said.append(text)

    def current_song(self):
        return self.state.get("now") or {}

    def refresh_marks(self):
        pass

    def show_side_playlists(self):
        pass

    def save(self, **k):
        pass

    def current_page(self):
        return self.page

    def trail(self):
        return ()

    def goto(self, key):
        pass

    def confirm(self, *a):
        self.asked.append(a)
        return self.answer_yes

    def ask_text(self, *a, **k):
        return "Name"

    def render_nav(self):
        pass

    def load_queue(self):
        self.client.fetch("/api/queue/mine", self.show_queue)

    def show_queue(self, r, e):
        if e is None:
            self.roots["queue"].populate({"now": None, "handed_over": None, "items": r["items"], "then": []}, None)

    def open(self, pid):
        """The playlist's page on the screen."""
        p = next(x for x in self.library.data["playlists"] if x["id"] == pid)
        page = pages.PlaylistPage(p)
        page.load = lambda _client, page=page: self.client.fetch(f"/api/playlist/{pid}", page.populate)
        page.client = self.client
        page.load(self.client)
        self.page_cache[("playlist", pid)] = self.page = page
        self.player.settle(self)
        return page


d = dmod.Daemon({**config.DEFAULTS, "client_id": "cid", "port": 5999, "tray": False})
d.note_change = lambda: None
d.library_real = d.library


def setup(uris, opened=True, others=()):
    """(spotify, player, window, the open page) with one playlist "p"."""
    for f in d.library.files if d.library is not None else ():
        f.path().unlink(missing_ok=True)
    s = Spotify()
    for pid, some in others:
        s.new_list(pid, some)
    s.new_list("p", uris)
    pl = Player(s)
    d.queue = playqueue.PlayQueue(Path(tempfile.gettempdir()) / "no-such-queue.json", lambda uri: None)
    w = Window(pl)
    w.library.load(("playlists",))
    pl.settle(w)
    page = w.open("p") if opened else None
    s.calls.clear()
    return s, pl, w, page


def of(*numbers):
    return [x if isinstance(x, str) else f"{T}{x}" for x in numbers]


def shown(page):
    return [(t["pos"], t["uri"]) for t in page.model.tracks]


def truth(s, pid="p"):
    return [(i, u) for i, u in enumerate(s.uris(pid)) if not u.startswith(E)]


def kept(pl, pid="p"):
    k = pl.lib.playlists_kept.get(pid)
    return [(t["pos"], t["uri"]) for t in k["tracks"]] if k else None


def agree(s, pl, page):
    return shown(page) == truth(s) == kept(pl) and pl.lib.playlists_kept["p"]["snapshot_id"] == s.snapshot("p") \
        and pl.lib.playlists_kept["p"]["size"] == len(s.lists["p"]) == page.size


def P(w, pid="p"):
    return next(x for x in w.library.data["playlists"] if x["id"] == pid)


# ==================== what the trial found, one by one ====================

# #1, #20, #77: closing
s, pl, w, page = setup(of(1, 2, 3, 2, 4))
w.remove_from_playlist(page, [page.model.tracks[1]])
for x in (5, 6, 7):
    w.add_to_playlist(P(w), [track(x)])
real_events = undo.QCoreApplication.processEvents
undo.QCoreApplication = SimpleNamespace(processEvents=lambda *a: (pl.deliver(), app.processEvents()))
done = w.changes.finish(5)
check("#1 #20 #77 closed at once: everything the screen showed is done, the other copy too", done
      and s.uris() == of(1, 3, 2, 4, 5, 6, 7), s.uris())
w.add_to_playlist(P(w), [track(8)])
pl.deliver = lambda n=1: None
check("...and when Spotify never answers, it says so and names what is missing", not w.changes.finish(0.05)
      and w.changes.unsent() == ["Added Song 8 to p"], w.changes.unsent())
from twistedpair.gui import main as gmain  # noqa: E402
gmain.FINISH_S, told_later = 0.05, []
gmain.finish_changes(w)
gmain.say_unsent(SimpleNamespace(closing=False, flash=lambda text, kind: told_later.append(text)))
gmain.say_unsent(SimpleNamespace(closing=False, flash=lambda text, kind: told_later.append(text)))
check("...the next start says so, once", len(told_later) == 1 and "Added Song 8 to p" in told_later[0], told_later)
undo.QCoreApplication = SimpleNamespace(processEvents=real_events)

# #2, #31: one of two copies, the second request refused
s, pl, w, page = setup(of(1, 2, 3, 2, 4))
s.plan.extend([None, None, 429])
w.remove_from_playlist(page, [page.model.tracks[1]])
pl.settle(w)
check("#2 #31 the other copy cannot be put back now: the change stands, that is said, undo is there",
      s.uris() == of(1, 3, 4) and len(w.changes.done) == 1 and any("other copy" in x for x in w.said), w.said)
pl.fresh()
pl.lib.settle()
w.page.load(None)
pl.settle(w)
check("...it comes back by itself, after a restart of the player too", s.uris() == of(1, 3, 2, 4) and agree(s, pl, page),
      s.uris())
w.changes.take_back()
pl.settle(w)
check("...and undo makes it as it was", s.uris() == of(1, 2, 3, 2, 4) and agree(s, pl, page), s.uris())
s.plan.extend([None, None, 502, 502, 502, 502, 502])
w.remove_from_playlist(page, [page.model.tracks[1]])
w.changes.take_back()
pl.settle(w)
check("...undo at once, with the copy still out: it goes back first, then the song", s.uris() == of(1, 2, 3, 2, 4)
      and agree(s, pl, page), s.uris())

# #3, #19, #75: undo of an add to a playlist that is not open
s, pl, w, _page = setup(of(1, 2, 3), opened=False)
pl.lib.playlist("p")
w.add_to_playlist(P(w), [track(2)])
pl.settle(w)
check("#3 #19 #75 a playlist that is not open and has the song says so, and nothing is added", s.uris() == of(1, 2, 3)
      and w.said[-1] == "Already in p" and not w.changes.done, w.said)
pl.lib.forget_playlist("p")
w.add_to_playlist(P(w), [track(2), track(4)])
pl.settle(w)
check("...also when nobody has read that playlist yet", s.uris() == of(1, 2, 3, 4)
      and w.said[-1] == "Added 1 song to p, 1 was there already", w.said)
w.changes.take_back()
pl.settle(w)
check("...undo leaves it as it was before", s.uris() == of(1, 2, 3) and P(w)["total"] == 3, (s.uris(), P(w)["total"]))
w2 = Window(pl)
w2.library.load(("playlists",))
pl.settle(w2)
for x in (w, w2):
    x.put_into(P(x), [track(7)], None, 0)
pl.settle(w)
pl.settle(w2)
check("...two windows add the same song at the same moment: it is in once", s.uris() == of(1, 2, 3, 7), s.uris())
w2.changes.take_back()
pl.settle(w2)
check("...and the undo of the one that added nothing takes nothing out", s.uris() == of(1, 2, 3, 7), s.uris())

# #35
s, pl, w, page = setup(of(1, 2, 3))
w.add_to_playlist(P(w), [track(2), track(3), track(9)])
check("#35 songs left out of a drop are mentioned, but not in the name of the undo", w.said[-1]
      == "Added 1 song to p, 2 were there already" and w.changes.done[-1].label == "Added 1 song to p", w.said)
pl.settle(w)

w.add_to_playlist(P(w), [track(11), track(12), track(11), track(2)])
pl.settle(w)
check("...a song chosen twice (History has it as often as it played) goes in once", s.uris() == of(1, 2, 3, 9, 11, 12)
      and w.said[-1] == "Added 2 songs to p, 1 was there already" and agree(s, pl, page), (s.uris(), w.said[-1]))

# #4, #21: an undo that is refused
s, pl, w, page = setup(of(1, 2, 3, 4, 5, 6, 7, 8))
w.remove_from_playlist(page, [page.model.tracks[i] for i in (1, 3, 5)])
pl.settle(w)
s.plan.extend([None, None, 429])                    # the look, the first song, the second refused
w.changes.take_back()
pl.settle(w)
check("#4 an undo that stops half way stays undoable and says so", s.uris() == of(1, 2, 3, 5, 7, 8)
      and len(w.changes.done) == 1 and "not back" in w.said[-1] and agree(s, pl, page), (s.uris(), w.said[-1:]))
w.changes.take_back()
pl.settle(w)
check("...and goes on where it stopped", s.uris() == of(1, 2, 3, 4, 5, 6, 7, 8) and not w.changes.done
      and agree(s, pl, page), s.uris())
w.changes.make_again()
pl.settle(w)
s.trouble = lambda method: 403 if method == "POST" else None
w.changes.take_back()
pl.settle(w)
s.trouble = lambda method: None
check("#21 an undo that did nothing: the song is still out on screen, and undo is there again",
      s.uris() == of(1, 3, 5, 7, 8) and agree(s, pl, page) and len(w.changes.done) == 1 and w.changes.can_try_again
      and w.wrong[-1].startswith("Undo: removed"), w.wrong)
w.changes.try_again()
pl.settle(w)
check("...try again does it", s.uris() == of(1, 2, 3, 4, 5, 6, 7, 8) and agree(s, pl, page), s.uris())

# #5: a file from this PC among them
s, pl, w, page = setup(of(1, F + "x", 2, 3))
w.answer_yes = False
w.remove_from_playlist(page, page.model.tracks[:3])
check("#5 a file from this PC: asked first, and no means nothing happens", w.asked and "No app can put" in w.asked[0][1]
      and not pl.jobs, w.asked)
w.answer_yes = True
w.remove_from_playlist(page, page.model.tracks[:3])
pl.settle(w)
w.changes.take_back()
pl.settle(w)
check("...undo brings the songs back and says what stays out", s.uris() == of(1, 2, 3) and "without Song x" in w.said[-1]
      and agree(s, pl, page), (s.uris(), w.said[-1:]))
s, pl, w, page = setup(of(1, F + "x", 2, F + "x"))
w.remove_from_playlist(page, [page.model.tracks[1]])
pl.settle(w)
check("...one of two copies of a file: refused in words, nothing is lost", s.uris() == of(1, F + "x", 2, F + "x")
      and "more than once" in w.wrong[-1] and agree(s, pl, page), w.wrong)

s, pl, w, page = setup(of(1, 2, F + "x", 3))
w.remove_from_playlist(page, [page.model.tracks[0]])
w.move_in_playlist(page, [1], 0)
w.remove_from_playlist(page, [page.model.tracks[0]])
pl.settle(w)
for _ in range(3):
    w.changes.take_back()
    pl.settle(w)
check("...a file that was moved and then removed does not stand in the way of older undos", s.uris() == of(1, 2, 3)
      and not w.changes.done and any(x.startswith("Nothing to move back: Song x is not") for x in w.said)
      and agree(s, pl, page), (s.uris(), w.said, w.wrong))

# #6, #78: a change that builds on a refused one
s, pl, w, page = setup(of(1, 2, 3, 4, 5, 6))
s.plan.extend([None, 429])
w.remove_from_playlist(page, [page.model.tracks[0]])
w.move_in_playlist(page, [0], 5)
w.like([track(3)])
pl.settle(w)
check("#6 #78 what was built on a refused change is not sent, goes back too, and is named", s.uris() == of(1, 2, 3, 4, 5, 6)
      and agree(s, pl, page) and "moved Song 2" in w.wrong[-1], (s.uris(), w.wrong))
check("...another change made meanwhile is", s.saved == of(3) and [c.label for c in w.changes.done] == ["Liked Song 3"],
      s.saved)
w.changes.take_back()
pl.settle(w)
s.plan.extend([None, 429])
w.remove_from_playlist(page, [page.model.tracks[2]])
w.remove_from_playlist(page, [page.model.tracks[2]])
w.changes.take_back()
pl.settle(w)
check("...two removals, the first refused, the second undone meanwhile: nothing has moved", s.uris() == of(1, 2, 3, 4, 5, 6)
      and agree(s, pl, page), s.uris())

# #7: changed on the phone
s, pl, w, page = setup(of(1, 2, 3, 4, 5, 6))
s.lists["p"].insert(0, s.entry(T + "50"))
s.bump("p")
w.move_in_playlist(page, [4], 0)
pl.settle(w)
check("#7 the phone put a song on top: the song that was meant is moved", s.uris() == of(50, 5, 1, 2, 3, 4, 6)
      and agree(s, pl, page), s.uris())
w.changes.take_back()
pl.settle(w)
check("...and undone", s.uris() == of(50, 1, 2, 3, 4, 5, 6) and agree(s, pl, page), s.uris())
w.remove_from_playlist(page, [page.model.tracks[6]])
pl.settle(w)
del s.lists["p"][3:]
s.bump("p")
w.changes.take_back()
pl.settle(w)
check("...the list is shorter now: undo puts the song at its end and says to look", s.uris() == of(50, 1, 2, 6)
      and "elsewhere" in w.said[-1] and agree(s, pl, page), (s.uris(), w.said[-1:]))
s.lists["p"].append(s.entry(T + "2"))
s.bump("p")
w.remove_from_playlist(page, [page.model.tracks[2]])
pl.settle(w)
check("...the phone added a second copy: only the one shown goes", s.uris() == of(50, 1, 6, 2) and agree(s, pl, page), s.uris())
w.changes.take_back()
pl.settle(w)
check("...and undo has both", Counter(s.uris()) == Counter(of(50, 1, 2, 6, 2)) and agree(s, pl, page), s.uris())
s.lists["p"] = [x for x in s.lists["p"] if x[0] != T + "1"]
s.bump("p")
w.move_in_playlist(page, [1], 0)
pl.settle(w)
check("...a song that is gone there: refused as changed, and read again", "changed elsewhere" in w.wrong[-1]
      and agree(s, pl, page) and not any(t["uri"] == T + "1" for t in page.model.tracks), w.wrong)

# #9: a copy edited within 30 s of being read
s, pl, w, page = setup(of(1, 2, 3, 4, 5))
w.page.load(None)                                   # opened again: the copy is seen to be right
pl.settle(w)
s.lists["p"][0], s.lists["p"][4] = s.lists["p"][4], s.lists["p"][0]
s.bump("p")
pl.lib.add_items("p", of(9), [track(9)])            # as the terminal app does: no look first
check("#9 (the kept copy is wrong now, as before)", kept(pl)[0][1] != s.uris()[0])
w.page.load(None)
pl.settle(w)
w.move_in_playlist(page, [0], 3)
pl.settle(w)
check("...a change that goes by places reads it again first: the song shown is the one moved",
      s.uris() == of(2, 3, 1, 4, 9, 5) or s.uris().index(T + "1") != 0, s.uris())
s.lists["p"][2] = s.entry(T + "77")
s.bump("p")
pl.lib.add_items("p", of(10), [track(10)])
pl.lib.playlists_kept["p"]["unchecked"] -= library.SURE_FOR + 1
w.page.load(None)
pl.settle(w)
check("...and any copy edited here is compared with Spotify's list once", agree(s, pl, page), (shown(page), s.uris()))
s.calls.clear()
w.page.load(None)
pl.settle(w)
check("...once, not every time", len(s.calls) == 1, s.calls)

# #10: more than 100 songs
s, pl, w, _page = setup(of(500), opened=False)
s.plan.extend([None, None, None, None, 429])        # read, look, first hundred, then no
w.add_to_playlist(P(w), [track(x) for x in range(1000, 1250)])
pl.settle(w)
check("#10 250 songs, the second hundred refused: it says how many are in", len(s.lists["p"]) == 101
      and "100 of 250 songs were added to p" in w.said[-1] and w.changes.can_try_again, (len(s.lists["p"]), w.said[-1:]))
w.changes.try_again()
pl.settle(w)
check("...try again adds the rest, none twice, in order", s.uris()[1:] == of(*range(1000, 1250)), len(s.lists["p"]))
w.changes.take_back()
pl.settle(w)
check("...and undo takes all of them out", s.uris() == of(500), len(s.lists["p"]))

# #15, #85, #28: a new playlist
s, pl, w, _page = setup(of(1), opened=False)
made, failures = [], []
s.plan.extend([None, None, 429])                    # made, looked at, songs refused
w.new_playlist([track(1), track(2)], "Mix", made=made.append, failed=failures.append)
pl.settle(w)
check("#15 #85 made, its songs refused: said as it is, one playlist, undo is there", s.names["new1"] == "Mix"
      and s.uris("new1") == [] and "Mix was made, but" in w.said[-1] and made and not failures and len(w.changes.done) == 1
      and P(w, "new1")["total"] == 0, (w.said[-1:], w.wrong))
w.changes.try_again()
pl.settle(w)
check("...try again fills that one", s.uris("new1") == of(1, 2) and list(s.lists) == ["p", "new1"], s.lists)
w.changes.take_back()
pl.settle(w)
check("...undo takes it out of the library", s.library_ids == ["p"] and [x["id"] for x in w.library.data["playlists"]] == ["p"])
w.changes.make_again()
w.changes.take_back()
w.changes.make_again()
pl.settle(w)
check("#28 redo brings the same playlist back", s.library_ids == ["new1", "p"] and P(w, "new1")["total"] == 2, s.library_ids)
w.add_to_playlist(P(w, "new1"), [track(5)])
pl.settle(w)
w.changes.take_back(), w.changes.take_back(), w.changes.make_again(), w.changes.make_again()
pl.settle(w)
check("...and what is done again after it goes into that one", s.uris("new1") == of(1, 2, 5) and len(s.lists) == 2, s.lists)
s.plan.append("lost, made")
w.new_playlist([track(3)], "Once", made=made.append)
pl.settle(w)
check("...an answer that got lost: the playlist is found, not made twice", list(s.names.values()).count("Once") == 1
      and s.uris(made[-1]["id"]) == of(3), s.names)

# #16: no answer in time
s, pl, w, page = setup(of(1, 2, 3))
lost = deque(["after", "before", "after"])
pl.lose = lambda: lost.popleft() if lost else None
w.add_to_playlist(P(w), [track(x) for x in range(20, 25)])
pl.settle(w)
check("#16 the window hears nothing in time: it asks what became of it, and nothing is there twice",
      s.uris() == of(1, 2, 3, *range(20, 25)) and agree(s, pl, page) and not w.wrong, (s.uris(), w.wrong))
pl.lose = lambda: "before"
w.add_to_playlist(P(w), [track(30)])
pl.settle(w)
pl.lose = lambda: None
check("...it gives up in the end, says that it does not know, and offers to look again", "not known" in w.wrong[-1]
      and w.changes.can_try_again and not w.changes.busy, w.wrong)
w.changes.try_again()
pl.settle(w)
check("...which does", s.uris()[-1] == T + "30" and s.uris().count(T + "30") == 1 and len(w.changes.done) == 2, s.uris())

# #84: an episode among them
s, pl, w, page = setup([E + "e", *of(1, 2, 3, 4, 5)])
w.remove_from_playlist(page, [page.model.tracks[0]])
check("#84 the places follow a change at once, the episode counted", shown(page) == [(i + 1, T + str(i + 2)) for i in range(4)],
      shown(page))
w.move_in_playlist(page, [0], 3)
pl.settle(w)
check("...a quick second change moves the song that was meant", s.uris() == [E + "e", *of(3, 4, 2, 5)]
      and agree(s, pl, page), s.uris())

# #88: the page read again under an open menu
s, pl, w, page = setup(of(1, 2, 3))
picked = page.model.tracks[1]
s.lists["p"].insert(0, s.entry(T + "9"))
s.bump("p")
w.page.load(None)
pl.settle(w)
w.remove_from_playlist(page, [picked])
pl.settle(w)
check("#88 the song the menu was opened on goes, although the page was read again", s.uris() == of(9, 1, 3), s.uris())
w.remove_from_playlist(page, [picked])
check("...and one that is gone is said to be", w.said[-1] == "That song is not there any more", w.said[-1])

# #8: another login
w.add_to_playlist(P(w), [track(40)])
w.forget_account()
pl.settle(w)
w.changes.take_back()
check("#8 after another login there is nothing to undo, and nothing is on its way", not w.changes.done and not w.changes.undone
      and not w.changes.busy and not w.kept_rows and not w.changes.waiting)

# ---------- the second look: what the first round of fixes left ----------

# an answer that comes after another change was made, or after its own change was undone
s, pl, w, _page = setup(of(1, 2, 3), opened=False)
w.put_into(P(w), [track(2), track(7)], None, 0)             # the window does not know yet that 2 is in it
w.like([track(9)])
w.offers.clear()
pl.settle(w)
check("a late 'was there already' does not offer to undo the change made after it",
      "Added 1 song to p, 1 was there already" in w.said and not w.offers, w.offers)
w.new_playlist([track(1)], "Gone again", made=lambda p: w.said.append("MADE"))
w.changes.take_back()
w.offers.clear()
shown_lists = []
w.library.changed.connect(lambda kind: shown_lists.append([x["name"] for x in w.library.data["playlists"]]))
pl.settle(w)
check("a new playlist undone before it was there never shows, and opens nothing", "MADE" not in w.said
      and not any("Gone again" in x for x in shown_lists) and s.library_ids == ["p"], (shown_lists, w.said[-3:]))
s.plan.extend([None, None, 429])
w.new_playlist([track(1), track(2)], "Half")
w.changes.take_back()
w.offers.clear()
pl.settle(w)
check("...nor is there anything left to try again when its songs were refused", not w.changes.can_try_again
      and s.library_ids == ["p"] and not w.offers, (w.said[-2:], w.offers))

s, pl, w, _page = setup(of(1), opened=False)
s.trouble = lambda method: 429 if method == "PUT" else None
w.like([track(4)])
pl.settle(w)
w.pin_playlist(P(w))
check("'try again' stands beside the sentence it belongs to, not beside the next change", w.again == ["Liked Song 4"]
      and w.changes.can_try_again, w.again)

# a read that was on its way when a change was made
s, pl, w, page = setup(of(1, 2, 3))
del page.load                               # as the app has it, not this test's short way
page.load(pl)
w.remove_from_playlist(page, [page.model.tracks[0]])
pl.deliver()                                # the page as it was before the change
first = shown(page)
page.load(pl)
w.move_in_playlist(page, [0], 2)
while pl.jobs and shown(page) == [(0, T + "3"), (1, T + "2")]:
    pl.deliver()
check("a read from before a change does not bring the old rows back for a moment", first == [(0, T + "2"), (1, T + "3")]
      and not pl.jobs and pl.settle(w) and agree(s, pl, page), (first, shown(page)))
s.lists["p"].append(s.entry(T + "8"))
s.bump("p")
page.load(pl)
pl.settle(w)
check("...and the page is read as before when the changes are through", shown(page)[-1] == (2, T + "8"), shown(page))
d.queue.items = [track(1), track(2)]
d.api_queue = lambda: d.json(200, {**d.queue.snapshot(), "now": None, "then": []})      # nobody is logged in here
q = w.roots["queue"]
q.load(pl)
pl.settle(w)
q.load(pl)
w.queue_remove([w.queue_mine()[0]])
pl.deliver()
first = [x["uri"] for x in w.queue_mine()]
pl.settle(w)
d.queue.add(track(5))
q.load(pl)
pl.settle(w)
check("...the queue likewise", first == of(2) and [x["uri"] for x in w.queue_mine()] == of(2, 5), (first, w.queue_mine()))

# a song Spotify does not put back
s, pl, w, page = setup([DEAD, *of(1), DEAD, *of(2)])
w.remove_from_playlist(page, [page.model.tracks[0]])
pl.settle(w)
check("another copy that Spotify does not take back: the listener is told", s.uris() == of(1, 2)
      and any("does not take it back" in x for x in w.said) and pl.lib.state()["lost"] and agree(s, pl, page), w.said)

# the phone takes a song out in the moment between our look and our removal
s, pl, w, page = setup(of(1, 2, 3, 7, 4, 7))
moments = []


def shorter():
    moments.append(1)
    if len(moments) == 2:                   # the look has been, the removal comes
        s.lists["p"].pop(0)
        s.bump("p")


s.between = shorter
w.remove_from_playlist(page, [page.model.tracks[3]])
pl.settle(w)
s.between = lambda: None
check("the list got shorter just before our removal: the other copy still goes back, at the end", s.uris() == of(2, 3, 4, 7)
      and not pl.lib.state()["lost"] and agree(s, pl, page), (s.uris(), w.said))

# closing while Spotify refuses
s, pl, w, page = setup(of(1, 2, 3))
s.trouble = lambda method: 429 if method == "PUT" else None
w.like([track(4)])
w.remove_from_playlist(page, [page.model.tracks[0]])
undo.QCoreApplication = SimpleNamespace(processEvents=lambda *a: (pl.deliver(), app.processEvents()))
done, unsent = w.changes.finish(5), w.changes.unsent()
undo.QCoreApplication = SimpleNamespace(processEvents=real_events)
check("closed while Spotify refuses a like: that counts as not done, the rest is", not done and unsent == ["Liked Song 4"]
      and s.uris() == of(2, 3), (done, unsent))
gmain.UNSENT_FILE.write_text(json.dumps(["Older one"]), encoding="utf-8")
w.changes.finish = lambda seconds: False
gmain.finish_changes(w)
told_later.clear()
gmain.say_unsent(SimpleNamespace(closing=False, flash=lambda text, kind: told_later.append(text)))
check("...and is said at the next start, with what an earlier window had left", len(told_later) == 1
      and "Older one, Liked Song 4" in told_later[0], told_later)

# a fault of ours on the way
s, pl, w, page = setup(of(1, 2, 3))
w.changes.make(undo.Change("Broken", lambda results: results[5], [], heard=None))
w.changes.make(undo.Change("Worse", [("/api/library/action", {"op": "save", "uri": T + "5"})], [], after=lambda way: 1 / 0))
w.like([track(6)])
pl.settle(w)
check("a fault of ours does not keep the changes after it waiting for ever", not w.changes.busy and T + "6" in s.saved
      and w.wrong[-1].startswith("Broken") and len(broken) == 2, (s.saved, w.wrong, broken))
broken.clear()

# logged out while another copy is still out
s, pl, w, page = setup(of(1, 2, 3, 2))
s.plan.extend([None, None, 429])
w.remove_from_playlist(page, [page.model.tracks[1]])
pl.settle(w)
pl.lib.forget_account()
pl.fresh()
on_disk = pl.lib.unfinished_file.path().read_text(encoding="utf-8")
check("logged out while another copy is still out: the list and the address of the song are kept, no names",
      s.uris() == of(1, 3) and T + "2" in on_disk and "Song" not in on_disk and '"me"' not in on_disk, on_disk)
pl.lib.me, pl.lib.owner = {"id": "you"}, "you"
s.calls.clear()
pl.lib.settle()
check("...another account's login does not touch it", not s.calls and pl.lib.state()["owed"] == 0 and pl.lib.owed)
pl.lib.me, pl.lib.owner = {"id": "me"}, "me"
pl.lib.settle()
w.page.load(None)
pl.settle(w)
check("...the next login of its owner puts it back", s.uris() == of(1, 3, 2) and agree(s, pl, page) and not pl.lib.owed
      and all(t["name"] for t in page.model.tracks), s.uris())

# drop_from_playlist: closed playlist, every copy
s, pl, w, _page = setup(of(1, 2, 3, 2), opened=False)
w.drop_from_playlist(P(w), [track(2)])
pl.settle(w)
gone = s.uris()
w.changes.take_back()
pl.settle(w)
check("the add card's tick taken away: every copy goes, undo puts each back in its place", gone == of(1, 3)
      and s.uris() == of(1, 2, 3, 2) and P(w)["total"] == 4, (gone, s.uris(), P(w)["total"]))

# #32: the songs of one's own playlists
s, pl, w, page = setup(of(1, 2, 1), others=[("q", of(1, 5))])
pl.lib.playlist("q")
got = pl.ask("GET", "/api/library/in_playlists")
n = got["updated"]
check("#32 the songs of one's own playlists, each once per playlist, without asking Spotify",
      sorted((t["playlist"], t["uri"]) for t in got["items"]) == sorted([("p", T + "1"), ("p", T + "2"), ("q", T + "1"),
                                                                         ("q", T + "5")])
      and n == pl.lib.state()["changed"]["in_playlists"], got["items"])
w.add_to_playlist(P(w), [track(8)])
pl.settle(w)
s.calls.clear()
again = pl.ask("GET", "/api/library/in_playlists")
check("...its number moves with a change", again["updated"] > n and any(t["uri"] == T + "8" for t in again["items"])
      and not s.calls)

# ==================== likes ====================
s, pl, w, _page = setup(of(1), opened=False)
order = lambda: [t["id"] for t in w.library.data["liked"]]          # noqa: E731


def likes(*numbers):
    s.saved = of(*numbers)
    pl.lib.data["liked"] = [track(x) for x in numbers]
    w.library.put("liked", [track(x) for x in numbers])
    w.saved["tracks"] = {str(x) for x in numbers}


likes(1, 2, 3, 4)
w.like([track(9), track(8)])
check("liked songs go to the top of Liked Songs at once", order() == ["9", "8", "1", "2", "3", "4"] and "9" in w.saved["tracks"])
w.changes.take_back()
w.like([track(7), track(1)])
check("songs liked already are not counted", w.said[-1] == "Liked Song 7", w.said[-1])
w.changes.take_back()
check("undo takes them out again", order() == ["1", "2", "3", "4"] and "9" not in w.saved["tracks"])
w.like([track(2), track(3)])
check("an unlike takes the rows out", order() == ["1", "4"])
w.changes.take_back()
pl.settle(w)
check("#33 liked again they are on top, at once and at Spotify, and the words say so", order() == ["2", "3", "1", "4"]
      and s.saved == of(2, 3, 1, 4) and w.said[-1] == "Liked again: 2 songs, they are now first in Liked Songs", (order(), w.said[-1]))
s.trouble = lambda method: 429
w.like([track(9)])
pl.settle(w)
check("a like Spotify refuses goes back", order() == ["2", "3", "1", "4"] and "9" not in w.saved["tracks"])
w.like([track(3)])
pl.settle(w)
check("...a refused unlike too, to its own place", order() == ["2", "3", "1", "4"] and s.saved == of(2, 3, 1, 4), order())
s.trouble = lambda method: None
w.changes.try_again()
pl.settle(w)
check("...and both can be tried again together, in order", order() == ["9", "2", "1", "4"] and s.saved == of(9, 2, 1, 4)
      and not w.changes.can_try_again, order())
likes(*range(100, 300))
s.calls.clear()
w.like([track(x) for x in range(100, 300)])
pl.settle(w)
check("#79 200 songs unliked are 5 requests, not 200", len(s.calls) == 5 and not s.saved and not order(), len(s.calls))
w.changes.take_back()
pl.settle(w)
check("...and undone in 5", len(s.calls) == 10 and s.saved == of(*range(100, 300)) and order()[0] == "100", len(s.calls))
s.plan.extend([None, None, 429])
w.like([track(x) for x in range(100, 300)])
pl.settle(w)
check("...stopped half way: said how many, undo is there for those", "80 of 200 songs were unliked" in w.said[-1]
      and len(s.saved) == 120, w.said[-1])
w.changes.try_again()
pl.settle(w)
check("...try again does the others", not s.saved and len(w.changes.done) >= 1, len(s.saved))
w.changes.take_back()
pl.settle(w)
check("...and undo has all of them", sorted(s.saved) == sorted(of(*range(100, 300))), len(s.saved))
likes()
w.like([track(1), track(99), track(3)])
pl.settle(w)
check("...one song Spotify does not take keeps nobody else out", sorted(s.saved) == of(1, 3), s.saved)

# ==================== playlists themselves ====================
s, pl, w, _page = setup([], opened=False, others=[(x, of(1)) for x in "cba"])
made = []
w.new_playlist([track(1), track(2)], "Fresh", made=made.append)
pl.settle(w)
check("a new playlist with songs is made and filled", made and s.uris(made[0]["id"]) == of(1, 2)
      and w.library.data["playlists"][0]["name"] == "Fresh" and w.library.data["playlists"][0]["total"] == 2)
w.changes.take_back()
check("undo takes the new playlist away", not any(x["name"] == "Fresh" for x in w.library.data["playlists"]))
pl.settle(w)
ids = [x["id"] for x in w.library.data["playlists"]]
w.remove_playlist(w.library.data["playlists"][2])
gone = [x["id"] for x in w.library.data["playlists"]]
w.changes.take_back()
pl.settle(w)
check("a removed playlist comes back in its place", gone == ids[:2] + ids[3:]
      and [x["id"] for x in w.library.data["playlists"]] == ids)
w.pin_playlist(P(w, "c"))
w.file_playlist(P(w, "a"), "F")
pinned, filed = list(w.cfg["pinned"]), dict(w.cfg["folders"])
w.changes.take_back()
w.changes.take_back()
check("pins and folders can be undone too", pinned == ["c"] and filed == {"F": ["a"]} and w.cfg["pinned"] == []
      and w.cfg["folders"] == {})
w.add_to_playlist({"id": "zz", "name": "Local only"}, [{**track(1), "is_local": True}])
check("a file from this PC is refused in words", "file from this PC" in w.said[-1])

# ==================== the queue ====================
names = lambda: [t["name"].split()[-1] for t in d.queue.snapshot()["items"]]        # noqa: E731
seen = lambda: [t["name"].split()[-1] for t in w.queue_mine()]                      # noqa: E731


def queue(*numbers, look=True):
    global s, pl, w
    s, pl, w, _p = setup([], opened=False)
    d.queue.items = [track(x) for x in numbers]
    if look:
        w.load_queue()
        pl.settle(w)


def play(n=1):
    """The next songs start: each goes to Spotify and leaves the list."""
    for _ in range(n):
        if d.queue.before_next():
            d.queue.observe(d.queue.handed["uri"], 0, 200_000)


queue(1, 2, 3, 4)
entry = w.queue_mine()[1]
play()
w.queue_remove([entry])
pl.settle(w)
check("#13 #88 the queue moved on under the menu: the song it was opened on goes", names() == ["3", "4"] == seen(), names())
w.changes.take_back()
pl.settle(w)
check("...and comes back before the same song", names() == ["2", "3", "4"] == seen(), names())
play(2)
w.queue_remove([entry])
pl.settle(w)
check("...one that has played is said to have", names() == ["4"] and "It has played" in w.wrong[-1], (names(), w.wrong))
queue(1, 2, 3, look=False)
w.queue_clear()
pl.settle(w)
check("#23 #74 a queue never looked at is cleared as it is", names() == [] and w.said[-1] == "Cleared the queue, 3 songs", w.said)
queue(1, 2, 3, 4)
play(2)
w.queue_clear()
pl.settle(w)
check("...an old view does not count: what is really there, and how many", names() == []
      and w.said[-1] == "Cleared the queue, 2 songs", w.said)
w.changes.take_back()
pl.settle(w)
check("...undo brings back those, not the ones that played", names() == ["3", "4"] == seen(), names())
queue()
w.queue_clear()
pl.settle(w)
check("...an empty one says so", w.said[-1] == "You have added nothing to the queue" and not w.changes.done)
queue(1, 2, 3, 4)
w.queue_move([3], 0)
pl.settle(w)
play()
w.changes.take_back()
pl.settle(w)
check("#24 the moved song has played: undo moves nobody else and says so", names() == ["1", "2", "3"] == seen()
      and "Too late" in w.said[-1], (names(), w.said[-1:]))
queue("A", "B", "C", "D", "E")
w.queue_move([1, 2], 5)
pl.settle(w)
was = names()
play()
w.changes.take_back()
pl.settle(w)
check("#76 two moved songs go back after the next one started", was == ["A", "D", "E", "B", "C"]
      and names() == ["B", "C", "D", "E"] == seen(), (was, names()))
queue(1, 2)
w.queue_songs([track(7)])
w.queue_songs([track(8)], next_=True)
w.queue_songs([track(5), track(6)], before=1)
pl.settle(w)
was = names()
for _ in range(3):
    w.changes.take_back()
pl.settle(w)
check("songs added at the end, next and between, and all of it undone", was == ["8", "5", "6", "1", "2", "7"]
      and names() == ["1", "2"] == seen(), (was, names()))


def queue_restarts():
    """The player ends and starts again: the queue is what its file says."""
    path = Path(tempfile.mkdtemp()) / "queue.json"
    path.write_bytes(disk.get(d.queue.path) or b"{}")
    d.queue, was = playqueue.PlayQueue(path, d.queue.hand_over), d.queue
    d.queue.path, d.queue.last_uri = was.path, was.last_uri


queue(1, 2)
pl.lose = lambda: queue_ends.pop() if queue_ends else None
queue_ends = ["ends after"]
w.queue_songs([track(7), track(8)])
pl.settle(w)
check("#16 the player ends after a change to the queue, before the window hears of it: the songs are in once",
      names() == ["1", "2", "7", "8"] == seen() and not queue_ends, (names(), seen()))
w.changes.take_back()
pl.settle(w)
check("...and undo takes them out", names() == ["1", "2"] == seen(), names())

# ---------- the second code review (2026-12-30) ----------
s, pl, w, page = setup(of(1, 2, 3), opened=False)
known = w.library.data["in_playlists"] = [{**track(n), "playlist": "p"} for n in (1, 2, 3)]      # as last read
w.take_out("p", "p", None, [track(2)])
w.add_to_playlist(P(w), [track(2)])
pl.settle(w)
check("a song taken out of a closed playlist and put straight back is in it", known and sorted(s.uris()) == sorted(of(1, 2, 3)),
      (s.uris(), w.said[-3:]))

s, pl, w, page = setup(of(1, 2, 3, 4, 5))
s.lists["p"].pop(1)                                     # the phone has just deleted song 2
s.bump("p")
w.move_in_playlist(page, [1], 5)
pl.settle(w)
before, words = s.uris(), len(w.said)
if w.changes.can_try_again:
    w.changes.try_again()
    pl.settle(w)
check("a refused move tried again never moves another song", s.uris() == before, (s.uris(), w.said[words:]))
queue(1, 2, 3)
d.queue.take([{"uri": T + "1", "pos": 0}])              # it plays: gone from the queue
w.move_again(w.queue_mine(), [(T + "1", 0)], None, 3, lambda r, b: w.said.append("MOVED"))
marks = [t["uri"] for t in w.queue_mine()]
check("...nor in the queue", (T + "1" in marks) or w.said[-1] == "That song is not there any more", w.said[-1:])

s, pl, w, page = setup(of(1, 2, 3))
w.like([track(9)])                                      # a change is under way when the news comes
s.lists["p"].append(s.entry(T + "50"))
s.bump("p")
pl.lib.playlists_kept.pop("p", None)
fresh = [{**x, "snapshot_id": s.snapshot("p"), "total": 4} if x["id"] == "p" else x for x in w.library.data["playlists"]]
page.answered = True
w.follow_lists(w.library.data["playlists"])
w.follow_lists(fresh)
w.library.data["playlists"] = fresh
w.changes.idle.connect(w.look_again)
pl.settle(w)
check("a change made on the phone while one of ours was under way is not missed", T + "50" in [t["uri"] for t in page.model.tracks],
      [t["uri"][-2:] for t in page.model.tracks])

s, pl, w, page = setup([])
w.library.data["artists"] = [{"id": x, "uri": f"spotify:artist:{x}", "name": x} for x in "ABCD"]
w.saved["artists"] = set("ABCD")
s.trouble = lambda method: 429 if method in ("PUT", "DELETE") else None
load, w.library.load = w.library.load, lambda kinds=(): None
w.toggle_saved("artist", w.library.data["artists"][2])
pl.settle(w)
check("a refused unfollow goes back to its place", [x["name"] for x in w.library.data["artists"]] == list("ABCD"),
      [x["name"] for x in w.library.data["artists"]])
s.trouble = lambda method: None

s, pl, w, page = setup([])
made = []
w.new_playlist([track(1)], "Mix", made=made.append)
w.changes.take_back()
w.like([track(5)])                                      # empties the list of undone changes
pl.settle(w)
check("a new playlist undone before it was there never shows again", not made
      and "Mix" not in [x["name"] for x in w.library.data["playlists"]], made)

s, pl, w, page = setup(of(*range(1, 4)))
s.plan = deque()
w.add_to_playlist(P(w), [track(x) for x in range(1000, 1160)])
pl.lose = lambda: "before"
for _ in range(3):
    pl.settle(w)
    if w.changes.can_try_again:
        w.changes.try_again()
pl.settle(w)
check("songs asked for again and again without an answer stand on the page once", len(page.model.tracks) <= 163,
      len(page.model.tracks))
pl.lose = lambda: None

# the player ends in the middle of an add that Spotify made; another window changes the list before it is asked again
s, pl, w, page = setup(of(6, 7, 7, 1), opened=False)
rows = {"id": "p", "tracks": [track(11), track(1)], "before": {"pos": 1, "uri": T + "7", "after": T + "6"}, "new_only": False}
s.plan = deque()
real_ask = s.ask


def ends(method, path, params, body):
    out = real_ask(method, path, params, body)
    if method == "POST":
        s.ask = real_ask
        raise Crash()
    return out


s.ask = ends
try:
    pl.ask("POST", "/api/library/action", {"op": "add_rows", "change": "mine", **rows})
except Crash:
    pass
pl.fresh()
middle = s.uris()
pl.ask("POST", "/api/library/action", {"op": "take_rows", "change": "the other window's", "id": "p",
                                       "rows": [{"uri": T + "1", "pos": len(middle) - 1}]})
pl.ask("POST", "/api/library/action", {"op": "add_rows", "change": "mine", **rows})
check("songs added while the player ended are not added twice, whatever another window did meanwhile",
      s.uris() == of(6, 11, 1, 7, 7), s.uris())

# an add that got no answer; another change comes in between; then it is asked again under its own name
for came, label in ((None, "it never arrived, and another window added the same song"),
                    ("late", "it arrived late, while another change was being made")):
    s, pl, w, page = setup(of(1, 2, 3), opened=False)
    add = {"op": "add_rows", "id": "p", "tracks": [track(5)], "before": None, "new_only": True}
    real_ask, late = s.ask, []

    def unheard(method, path, params, body):
        if method == "POST" and path.endswith("/items"):
            late.append((method, path, params, body))
            raise Crash()
        return real_ask(method, path, params, body)
    s.ask = unheard
    try:
        pl.ask("POST", "/api/library/action", {**add, "change": "A"})
    except Crash:
        pass
    s.ask = real_ask
    pl.fresh()
    if came is None:
        pl.ask("POST", "/api/library/action", {**add, "change": "B"})
    else:
        def then_it_comes(method, path, params, body):
            if method == "DELETE" and late:
                real_ask(*late.pop())                   # A takes effect now, before B's own request
                raise WebAPIError(400, "snapshot")
            return real_ask(method, path, params, body)
        s.ask = then_it_comes
        pl.ask("POST", "/api/library/action", {"op": "take_rows", "id": "p", "change": "B", "rows": [{"uri": T + "1", "pos": 0}]})
        s.ask = real_ask
    pl.ask("POST", "/api/library/action", {**add, "change": "A"})
    check(f"the song is in it once: {label}", s.uris().count(T + "5") == 1, s.uris())

# two changes to the same playlist, both made, both without an answer; asked again, the second first
for first, second, want, label in (
        ({"op": "take_rows", "rows": [{"uri": T + "1", "pos": 0}]}, {"op": "add_rows", "tracks": [track(1)], "before": None, "new_only": True},
         of(2, 1), "a song taken out and put back is in it"),
        ({"op": "add_rows", "tracks": [track(7)], "before": None, "new_only": True}, {"op": "take_rows", "rows": [{"uri": T + "7", "pos": 2}]},
         of(1, 2), "a song put in and taken out is not")):
    s, pl, w, page = setup(of(1, 2), opened=False)
    real_ask = s.ask

    def silent(method, path, params, body):
        out = real_ask(method, path, params, body)
        if method in ("POST", "DELETE"):
            raise Crash()
        return out
    for name, body in (("A", first), ("B", second)):
        s.ask = silent
        try:
            pl.ask("POST", "/api/library/action", {"id": "p", "change": name, **body})
        except Crash:
            pass
        s.ask = real_ask
        pl.fresh()
    for name, body in (("B", second), ("A", first)):
        pl.ask("POST", "/api/library/action", {"id": "p", "change": name, **body})
    check(f"both without an answer: {label}", s.uris() == want, s.uris())

# an undo asked again after a lost answer, with songs Spotify refuses among those put back
ends = []
for lost in range(-1, 12):                      # which answer gets lost, the looks after it too (-1: none)
    s, pl, w, page = setup(of(*range(1, 7)), opened=False)
    s.plan = deque([None] * lost + ["lost, made"] + [503] * 9 if lost >= 0 else [])
    rows = [{"pos": 0, "track": track(DEAD)}, {"pos": 2, "track": track(8)}, {"pos": 4, "track": track(9)},
            {"pos": 7, "track": track(10)}]
    for _ in range(30):
        try:
            d.library.put_rows("p", rows, change="again")
            break
        except Exception as e:      # noqa: BLE001  the fake's own trouble
            if not getattr(e, "unsure", False):
                raise
    ends.append(s.uris())
check("songs put back stand at the same places whichever answer was lost", all(x == ends[0] for x in ends),
      [x for x in ends if x != ends[0]][:2])

# ==================== random sequences: a playlist ====================
KINDS = (429, 502, 503, 403, 0, "lost", "lost, made", "broken, made", "crash", "crash after")
wrong, steps, crashes, half = {}, 0, 0, 0


def fault(what, r):
    wrong.setdefault(what, []).append(r)


def some_uris(rnd, n):
    out = [f"{T}{rnd.randint(1, 7)}" for _ in range(n)]
    if rnd.random() < 0.35:
        out.insert(rnd.randint(0, len(out)), E + "e")
    if rnd.random() < 0.2:
        out.insert(rnd.randint(0, len(out)), F + "x")
        if rnd.random() < 0.3:
            out.insert(rnd.randint(0, len(out)), F + "x")
    return out


def tidy(r):
    """The rounds before's pages go: 3000 rounds of them once took 6 GB."""
    for old in app.topLevelWidgets():
        old.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    if r % 50 == 0:
        gc.collect()


t0 = time.time()
for r in range(FIRST, FIRST + ROUNDS):
    rnd = random.Random(r)
    start = some_uris(rnd, rnd.randint(0, 9))
    opened = rnd.random() < 0.8
    tidy(r)
    s, pl, w, page = setup(start, opened=opened)
    ws = [(w, page)]
    if rnd.random() < 0.25:                 # a second window at the same playlist
        w2 = Window(pl)
        w2.library.load(("playlists",))
        pl.settle(w2)
        ws.append((w2, w2.open("p") if rnd.random() < 0.8 else None))
    other = Counter()                       # what the phone put in and took out
    phoned = [0]
    bad = rnd.choice((0, 0, 0.1, 0.3))
    ring = rnd.choice((0, 0, 0.15))

    def phone(new=(1, 9), take=True):
        phoned[0] += 1
        lst, kind = s.lists["p"], rnd.random()
        if kind < 0.4 or not lst:
            u = f"{T}{rnd.randint(*new)}"
            lst.insert(rnd.randint(0, len(lst)), s.entry(u))
            other[u] += 1
        elif kind < 0.65 and take:
            other[lst.pop(rnd.randrange(len(lst)))[0]] -= 1
        else:
            lst.insert(rnd.randrange(len(lst)), lst.pop(rnd.randrange(len(lst))))
        s.bump("p")
    # between two requests of one operation it adds songs of its own and moves. In some rounds it takes songs
    # out there too: one taken out at the very moment our own removal is on its way may come back (nobody can
    # tell the two apart), but none may get lost
    takes = bool(ring) and rnd.random() < 0.4
    s.between = lambda: phone((30, 39), takes) if ring and rnd.random() < ring else None
    s.trouble = lambda method: rnd.choice(KINDS) if bad and rnd.random() < bad else None
    pl.lose = lambda: rnd.choice(("before", "after")) if bad and rnd.random() < bad / 3 else None
    log_ = []
    TRACE = ROUNDS == 1
    try:
        for _ in range(rnd.randint(1, 7)):
            w, page = rnd.choice(ws)
            rows = page.model.tracks if page is not None else []
            songs_ = [track(DEAD if rnd.random() < 0.03 else x) for x in rnd.sample(range(1, 12), rnd.randint(1, 3))]
            kind = rnd.choice(("add", "insert", "remove", "remove", "move", "undo", "undo", "redo", "again", "phone", "drop",
                               "wait", "restart", "older"))
            log_.append(kind)
            steps += 1
            if kind == "add":
                w.add_to_playlist(P(w), songs_)
            elif kind == "insert" and page is not None:
                w.add_to_playlist(P(w), songs_, before=rnd.randint(0, len(rows)))
            elif kind == "remove" and rows:
                w.remove_from_playlist(page, rnd.sample(rows, rnd.randint(1, min(3, len(rows)))))
            elif kind == "move" and rows:
                w.move_in_playlist(page, rnd.sample(range(len(rows)), rnd.randint(1, min(3, len(rows)))),
                                   rnd.randint(0, len(rows)))
            elif kind == "drop":
                w.drop_from_playlist(P(w), songs_[:1])
            elif kind == "undo":
                w.changes.take_back()
            elif kind == "redo":
                w.changes.make_again()
            elif kind == "again":
                w.changes.try_again()
            elif kind == "phone" and ring:
                phone()
            elif kind == "restart" and rnd.random() < 0.5:
                pl.lib.finish(1)
                pl.fresh()
                pl.crashes += 1
            elif kind == "older" and not bad and not ring:      # the terminal app: single changes, by the old routes
                n = rnd.randint(1, 7)
                if rnd.random() < 0.5:
                    pl.lib.add_items("p", of(n), [track(n)])
                    other[f"{T}{n}"] += 1
                else:
                    other[f"{T}{n}"] -= s.uris().count(f"{T}{n}")
                    pl.lib.remove_items("p", of(n))
                phoned[0] += 1
            if rnd.random() < 0.6:
                pl.deliver(rnd.choice((1, 1, 2, 5, 50)))
                app.processEvents()
        # everything settles: no more trouble, no more phone
        s.trouble, s.between, pl.lose = lambda method: None, lambda: None, lambda: None
        if not pl.settle(w):
            fault("never settled", r)
            continue
        for w, _p in ws:
            while w.changes.can_try_again and "not known" in "".join(w.wrong[-1:]) and w.changes.try_again():
                pl.settle(w)                # it was not known what became of it: looked at, so the window knows
        crashes += pl.crashes
        half += any(x in " ".join(w.said) for w, _p in ws for x in ("Undo again", "Only some", "Only part", " copy went out", "copies went"))

        def now_right(what):
            pl.lib.settle()
            if "p" in pl.lib.playlists_kept:
                pl.lib.playlists_kept["p"]["unchecked"] = 1.0       # a while later
            for w, page in ws:
                (page or w.open("p")).load(None)
                pl.settle(w)
            if not all(agree(s, pl, page or w.page) for w, page in ws):
                fault(f"{what}: Spotify, the kept copy and the screen differ", r)
            want = Counter(start)
            want.update(other)
            want.update(pl.told)
            want = {u: n for u, n in want.items() if n}
            have = Counter(s.uris())
            if any(have[u] < n for u, n in want.items()):
                fault(f"{what}: songs lost", r)
            if have != want and not takes:
                fault(f"{what}: songs lost or twice", r)
            if pl.lib.owed:
                fault(f"{what}: still owed", r)
        now_right("after it")
        # and all of it undone
        lost_for_good = Counter()
        for _ in range(60):
            w = next((w for w, _p in ws if w.changes.done), None)
            if w is None:
                break
            before = len(w.changes.done)
            w.changes.take_back()
            pl.settle(w)
            if len(w.changes.done) >= before:
                fault(f"undo refused without a reason: {w.wrong[-1:]}", r)
                break
        now_right("undone")
        files = [u for u in start if u.startswith(F)]
        if not phoned[0] and not files and len(ws) == 1 and s.uris() != start:
            fault("undone, but not as it was", r)
        if ROUNDS == 1:
            print("start", start, "\nsteps", log_, "\nphone", other, "\ntold", pl.told, "\nlist", s.uris(), *(
                x for w, _p in ws for x in ("\nsaid", w.said, "\nwrong", w.wrong)))
    except Exception as e:      # noqa: BLE001  a fault of the code: said with its round
        if ROUNDS == 1:
            raise
        fault(f"{type(e).__name__}: {str(e)[:80]}", r)
check("no fault of ours was swallowed on the way", not broken, broken[:4])
broken.clear()
check(f"{ROUNDS} random sequences on a playlist ({steps} steps, {crashes} ends of the player, {half} stopped half way)",
      not wrong, {k: (len(v), v[:6]) for k, v in wrong.items()})
check("...among them ends in the middle and changes that stopped half way", ROUNDS < 900 or (crashes and half))
print(f"      {time.time() - t0:.0f} s")

# ==================== random sequences: the queue ====================
wrong = {}
for r in range(FIRST, FIRST + ROUNDS):
    tidy(r)
    rnd = random.Random(r)
    queue(*[rnd.randint(1, 5) for _ in range(rnd.randint(0, 6))])
    start, played = [t["uri"] for t in d.queue.items], []
    lose = rnd.choice((0, 0, 0.2))
    pl.lose = lambda: rnd.choice(("before", "after", "ends after")) if rnd.random() < lose else None
    moves_on = rnd.random() < 0.5
    try:
        for _ in range(rnd.randint(1, 7)):
            mine = w.queue_mine()
            kind = rnd.choice(("end", "next", "before", "remove", "move", "clear", "undo", "redo", "play"))
            some = [track(x) for x in rnd.sample(range(1, 9), rnd.randint(1, 3))]
            if kind in ("end", "next"):
                w.queue_songs(some, next_=kind == "next")
            elif kind == "before":
                w.queue_songs(some, before=rnd.randint(0, len(mine)))
            elif kind == "remove" and mine:
                w.queue_remove(rnd.sample(mine, rnd.randint(1, min(3, len(mine)))))
            elif kind == "move" and mine:
                w.queue_move(rnd.sample(range(len(mine)), rnd.randint(1, min(3, len(mine)))), rnd.randint(0, len(mine)))
            elif kind == "clear":
                w.queue_clear()
            elif kind == "undo":
                w.changes.take_back()
            elif kind == "redo":
                w.changes.make_again()
            elif kind == "play" and moves_on and d.queue.items:
                played.append(d.queue.items[0]["uri"])
                play()
            if rnd.random() < 0.7:
                pl.deliver(rnd.choice((1, 2, 50)))
                app.processEvents()
        pl.lose = lambda: None
        if not pl.settle(w):
            fault("never settled", r)
            continue
        w.load_queue()                      # as follow_queue does when the state says that a song has gone
        pl.settle(w)
        if names() != seen():
            fault("the view is not the queue", r)
        while w.changes.done:
            before = len(w.changes.done)
            w.changes.take_back()
            pl.settle(w)
            if len(w.changes.done) >= before:
                fault(f"undo refused: {w.wrong[-1:]}", r)
                break
        if names() != seen():
            fault("undone: the view is not the queue", r)
        have = [t["uri"] for t in d.queue.items]
        if ROUNDS == 1:
            print("start", start, "\nplayed", played, "\nqueue", names(), "\nview", seen(), "\nsaid", w.said, w.wrong)
        if not played and have != start:
            fault("undone, but not as it was", r)
        if Counter(start) - Counter(played) - Counter(have):
            fault("a song is gone that did not play", r)
    except Exception as e:      # noqa: BLE001
        fault(f"{type(e).__name__}: {str(e)[:80]}", r)
check(f"{ROUNDS} random sequences on the queue: the view is what it holds, undo puts it back", not wrong,
      {k: (len(v), v[:6]) for k, v in wrong.items()})

check("...and no fault of ours was swallowed", not broken, broken[:4])

print("ALL PASSED" if not failed else f"{failed} FAILED", flush=True)
os._exit(1 if failed else 0)            # Qt's own teardown of a thousand pages is not what is tested
