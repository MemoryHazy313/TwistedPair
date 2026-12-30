"""A pretended player for the desktop app: a made-up library, playlists that can
be changed, a queue, playback that moves on, lyrics and covers, with as much
delay and trouble as a test asks for. The app runs against it exactly as it
does against the background player, in this process: no daemon, no Spotify,
no network, no settings written, nothing on the screen.

    import pretend                          # before anything of twistedpair.gui
    rig = pretend.Rig(layout="desktop")     # the window, shown off screen, everything loaded
    rig.press("w"); rig.click(widget); rig.pump(0.2); rig.grab("name")
    rig.player.delay = 1.5                  # every answer takes this long
    rig.player.refuse["play_context"] = ("network", "No connection to Spotify.")
    rig.close()

The posts and commands are in rig.player.posts and rig.player.commands, the
settings the app wanted to save in rig.saves, menus shown in rig.menus (their
lines; rig.last_menu is the real one).
"""

import os
import random
import re
import sys
import tempfile
import threading
import time
import warnings
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-pretend-")     # nothing of the user's is read
warnings.filterwarnings("ignore", category=DeprecationWarning)      # setActiveWindow: the only way off screen
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QKeyEvent, QLinearGradient, QMouseEvent, QPainter, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu, QWidget  # noqa: E402
from twistedpair import config  # noqa: E402
from twistedpair.client import DaemonDown, DaemonError  # noqa: E402
from twistedpair.playqueue import (NotWaiting, PlayQueue, find, places_for, reordered, together,  # noqa: E402
                                     with_rows, without)

saves = []
config.update = lambda **changes: saves.append(changes)
config.save = lambda cfg: None
import webbrowser  # noqa: E402
opened_in_browser = []
webbrowser.open = lambda *a, **k: opened_in_browser.append(a[:1]) or True

ARTISTS = ["Nova Kline", "The Paper Lungs", "Ishaan Verma", "Midori", "Tomás Ibarra", "Vela", "Low Pulse", "$ilver Coast",
           "Ananya Rao", "Beyoncé Knowes", "Ólafur Hrafn", "ミドリ", "Glass Harbour", "Ruth & the Rivers"]
WORDS = ["Night", "Drive", "Glass", "Teeth", "Soft", "Launch", "Ghost", "Notes", "Amber", "Alert", "Slow", "Rivers", "Paper",
         "Moon", "Static", "Garden", "Velvet", "Engine", "Hollow", "Summer", "Copper", "Signal", "Late", "Light", "Winter",
         "Arcade", "Salt", "Mirror", "Kerosene", "Honey", "Lantern", "Exit", "Ocean", "Fever", "Blue", "Hour"]


def tid(n: int, kind: str = "T") -> str:
    """A made-up Spotify id: 22 letters and digits, the same every time."""
    return f"{kind}{n:021d}"


def make_library(songs: int = 600) -> dict:
    rnd = random.Random(5)
    artists = [{"id": tid(i, "A"), "uri": f"spotify:artist:{tid(i, 'A')}", "name": n, "genres": ["dream pop", "ambient"][: i % 3],
                "image": f"https://i.scdn.co/image/ab67616d0000485100000000000000000000a{i:03d}"} for i, n in enumerate(ARTISTS)]
    albums = []
    for i in range(max(8, songs // 9)):
        a = artists[i % len(artists)]
        albums.append({"id": tid(i, "B"), "uri": f"spotify:album:{tid(i, 'B')}", "name": " ".join(rnd.sample(WORDS, 2)),
                       "artists": [{"id": a["id"], "name": a["name"]}], "year": str(1995 + i % 31), "type":
                       ("album", "single", "compilation")[i % 7 == 3 or 2 * (i % 11 == 5)], "total_tracks": 9,
                       "image": f"https://i.scdn.co/image/ab67616d00004851{i:024x}", "added_at": "2026-10-01T10:00:00Z"})
    tracks = []
    for i in range(songs):
        alb = albums[i % len(albums)]
        by = [dict(alb["artists"][0])]
        if i % 6 == 2:
            other = artists[(i * 7) % len(artists)]
            if other["id"] != by[0]["id"]:
                by.append({"id": other["id"], "name": other["name"]})
        name = " ".join(rnd.sample(WORDS, 1 + i % 3)) + (" (feat. Somebody With a Very Long Name) - Remastered 2011"
                                                         if i % 23 == 7 else "")
        tracks.append({"id": tid(i), "uri": f"spotify:track:{tid(i)}", "name": name, "artists": by,
                       "album": {k: alb[k] for k in ("id", "uri", "name", "image", "year")},
                       "duration": 95_000 + (i * 7919) % 260_000, "explicit": i % 5 == 0, "is_local": False,
                       "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - i * 40_000))})
    names = ["late night, red light", "coding at 3am", "songs that feel like the end of a very long film", "深夜ドライブ",
             "shower concerts", "2023", "mumbai -> goa", "Slow rivers", "for the video", "empty one", "gym"]
    playlists, contents = [], {}
    for i, n in enumerate(names):
        pid = tid(i, "P")
        some = [] if n == "empty one" else [dict(tracks[(i * 31 + k * 3) % songs]) for k in range(min(songs, 12 + i * 17))]
        for pos, t in enumerate(some):
            t["pos"] = pos
        contents[pid] = some
        own = i % 5 != 3
        playlists.append({"id": pid, "uri": f"spotify:playlist:{pid}", "name": n, "owner_id": "me" if own else "x",
                          "owner_name": "You" if own else "A Friend", "own": own, "collaborative": i == 7, "public": False,
                          "total": len(some), "image": None, "description": "", "snapshot_id": f"s{i}"})
    return {"liked": [dict(t) for t in tracks[: songs * 2 // 3]], "playlists": playlists, "albums": albums[: len(albums) // 2],
            "artists": artists[:9], "tracks": tracks, "all_albums": albums, "all_artists": artists, "contents": contents}


def cover_bytes(url: str) -> bytes:
    """A picture made from the address: two colours and a circle or bars."""
    seed = random.Random(url)
    img = QImage(300, 300, QImage.Format.Format_RGB32)
    p = QPainter(img)
    g = QLinearGradient(0, 0, 300, 300)
    hue = seed.randrange(360)
    g.setColorAt(0, QColor.fromHsv(hue, 200, 210))
    g.setColorAt(1, QColor.fromHsv((hue + 60) % 360, 220, 60))
    p.fillRect(0, 0, 300, 300, g)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor.fromHsv((hue + 180) % 360, 120, 240, 190))
    if seed.random() < 0.5:
        p.drawEllipse(70, 70, 160, 160)
    else:
        for i in range(6):
            p.drawRect(30 + i * 42, 60 + seed.randrange(120), 24, 160)
    p.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPEG", 90)
    return bytes(buf.data())


def make_shows() -> list:
    return [{"id": tid(700 + i, "S"), "uri": f"spotify:show:{tid(700 + i, 'S')}", "name": n, "type": kind,
             "artists": [{"id": None, "name": by}], "year": "", "total_tracks": total, "image": None, "description": "Words &amp; more"}
            for i, (n, by, kind, total) in enumerate((("The Rest of Rome", "A Studio", "show", 120), ("Two Mics", "Ann", "show", 3),
                                                      ("Dune, read slowly", "Ben", "audiobook", 12)))]


def episode(show: dict, i: int) -> dict:
    return {"id": tid(i, "E" + show["name"][0]), "uri": f"spotify:episode:{tid(i, 'E' + show['name'][0])}", "name": f"Part {i + 1}", "spoken": True,
            "artists": show["artists"], "album": {k: show.get(k) for k in ("id", "uri", "name", "image", "year")},
            "duration": 60000 * (20 + i), "explicit": False, "is_local": False, "added_at": "2026-12-01", "played": 600000 if i == 1 else 0,
            "done": i == 0}


class Player:
    """The background player's side: answers every route the app asks for."""

    def __init__(self, songs: int = 600, playing: bool = True, api: int = 6):
        self.lib = make_library(songs)
        self.shows = make_shows()
        self.saved_shows = {self.shows[0]["id"]}
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.version = 1
        self.posts, self.commands, self.gets = [], [], []
        self.delay = 0.0            # seconds every answer takes
        self.command_delay = 0.0    # seconds until a play or skip is confirmed by the state
        self.refuse = {}            # command, or "op:<op>", or a path prefix: (kind, words)
        self.ignore = set()         # commands that are taken and then never happen
        self.lost = {}              # playlist ids etc. that went missing
        self.queue = []
        self.context, self.order, self.at = None, [], 0
        self.position, self.position_at, self.paused = 0, time.time(), True
        self.volume, self.shuffle, self.repeat = 45, False, 0
        self.history = [dict(t, played_at=time.time() - 300 * (i + 1)) for i, t in enumerate(self.lib["tracks"][40:70])]
        self.extra = {}             # laid over the state: {"logged_in": False}, {"online": False}, ...
        self.api = api
        self.counts = {k: 1 for k in ("liked", "playlists", "albums", "artists", "releases", "in_playlists")}
        self.lyrics_missing = False
        self.down = False
        self.stopped = False
        self.passed = 0             # songs that have left the queue at its top (playqueue.PlayQueue)
        self.made = 0               # playlists made: every one has an id of its own, as Spotify's have
        self.answered = {}          # a window's name for a change: its answer (asked again, it is not made twice)
        if playing:
            self.start({"context_uri": self.lib["playlists"][0]["uri"]})
            self.position = 48_000

    # ---------- playback ----------

    def track(self, uri):
        return next((t for t in self.lib["tracks"] if t["uri"] == uri), None)

    def tracks_of(self, ctx):
        if ctx == "liked" or str(ctx).endswith(":collection"):
            return self.lib["liked"]
        x = str(ctx).split(":")[-1]
        if ":playlist:" in str(ctx):
            return self.lib["contents"].get(x, [])
        if ":album:" in str(ctx):
            return [t for t in self.lib["tracks"] if t["album"]["id"] == x]
        return []

    def start(self, a: dict) -> None:
        if a.get("uris"):
            self.context, self.order = None, [t for t in map(self.track, a["uris"]) if t]
            self.at = min(a.get("offset") or 0, max(0, len(self.order) - 1))
        else:
            ctx = a["context_uri"]
            self.context = "spotify:user:me:collection" if ctx == "liked" else ctx
            self.order = list(self.tracks_of(ctx))
            self.at = next((i for i, t in enumerate(self.order) if t["uri"] == a.get("offset_uri")), 0)
        if "shuffle" in a:
            self.shuffle = bool(a["shuffle"])
        self.position, self.position_at, self.paused = 0, time.time(), False

    def place(self) -> float:
        return self.position + (0 if self.paused else (time.time() - self.position_at) * 1000)

    def now(self):
        if not self.order:
            return None
        t = self.order[self.at]
        slim = lambda x: {k: x[k] for k in ("id", "uri", "name", "artists", "album", "duration")}      # noqa: E731
        return {**slim(t), "artist_links": t["artists"], "artists": [a["name"] for a in t["artists"]],
                "album": {**t["album"], "image": t["album"]["image"].replace("00004851", "0000b273")},
                "position": self.place(), "paused": self.paused, "local": True, "fetched_at": time.time(),
                "volume": self.volume, "shuffle": self.shuffle, "repeat_mode": self.repeat, "device_name": "This PC",
                "device_id": "pc", "context_uri": self.context, "liked": any(x["id"] == t["id"] for x in self.lib["liked"]),
                "next": [slim(x) for x in self.order[self.at + 1:self.at + 3]],
                "prev": [slim(x) for x in self.order[max(0, self.at - 2):self.at]]}

    def command(self, name: str, arg=None) -> None:
        self.commands.append((name, arg))
        if name in self.refuse:
            kind, words = self.refuse[name]
            raise self.error(kind, words)
        if name in self.ignore:
            return
        slow = name in ("play_context", "next", "prev", "skip_to") and self.command_delay
        if slow:
            threading.Timer(self.command_delay, lambda: self.happen(name, arg)).start()
        else:
            self.happen(name, arg)

    def happen(self, name, arg) -> None:
        with self.lock:
            if name in ("toggle", "play", "pause"):
                self.position, self.position_at = self.place(), time.time()
                self.paused = not self.paused if name == "toggle" else name == "pause"
            elif name == "play_context":
                self.start(arg)
            elif name == "next":
                if self.queue:
                    self.order.insert(self.at + 1, self.queue.pop(0))
                    self.passed += 1
                self.at = min(self.at + 1, len(self.order) - 1)
                self.position, self.position_at = 0, time.time()
            elif name == "prev":
                if self.place() <= 3000:
                    self.at = max(0, self.at - 1)
                self.position, self.position_at = 0, time.time()
            elif name == "skip_to":
                at = next((i for i, t in enumerate(self.order) if t["uri"] == arg["uri"]), None)
                if at is None and self.track(arg["uri"]):
                    self.order.insert(self.at, self.track(arg["uri"]))
                    at = self.at
                self.at = at or 0
                self.position, self.position_at = 0, time.time()
            elif name == "seek":
                self.position, self.position_at = int(arg), time.time()
            elif name == "volume":
                self.volume = int(arg)
            elif name == "shuffle":
                self.shuffle = bool(arg)
            elif name == "repeat":
                self.repeat = {"off": 0, "context": 1, "track": 2}[arg]
        self.bump()

    def bump(self) -> None:
        with self.changed:
            self.version += 1
            self.changed.notify_all()

    def state(self) -> dict:
        with self.lock:
            now = self.now()
            return {"quitting": False, "logged_in": True, "client_id_set": True, "shell_alive": True, "shell_pid": None,
                    "page_age": 0.1, "state_age": 0, "ready": True, "online": True, "trouble": None, "login_error": None,
                    "device_id": "pc", "volume": self.volume, "state": now, "now": now, "queue_count": len(self.queue),
                    "queue_next": self.queue[0] if self.queue else None, "queue_upcoming": self.queue[:5],
                    "spotify_upcoming": self.order[self.at + 1:self.at + 11], "history": list(reversed(self.history[:20])),
                    "sleep": None, "library_updated": sum(self.counts.values()),
                    "library": {"read": True, "refreshing": False, "changed": dict(self.counts), "owed": 0,
                                "lost": []},
                    "user": {"name": "Sam"}, "version": self.version, "api": self.api, **self.extra}

    @staticmethod
    def error(kind: str, words: str, status: int = 502) -> DaemonError:
        e = DaemonError(words)
        e.kind, e.status, e.retry_after = kind, status, None
        return e

    # ---------- the routes ----------

    def call(self, port, method, path, body=None, timeout=5):
        if self.down:
            e = DaemonDown("the background player is not running")
            e.refused = True
            raise e
        if self.delay and not path.startswith("/api/events"):
            time.sleep(self.delay)
        if method == "POST":
            return self.post(path, body)
        for prefix, (kind, words) in list(self.refuse.items()):
            if prefix.startswith("/") and path.startswith(prefix):
                raise self.error(kind, words)
        self.gets.append(path)
        return self.get(path)

    def post(self, path, body):
        if path == "/api/cmd":
            self.command(body["name"], body.get("arg"))
            return {"done": body["name"]}
        name = (body or {}).get("change")
        if name in self.answered:
            return self.answered[name]
        self.posts.append((path, body))
        op = (body or {}).get("op")
        if f"op:{op}" in self.refuse:
            raise self.error(*self.refuse[f"op:{op}"])
        if path in self.refuse:
            raise self.error(*self.refuse[path])
        with self.lock:
            out = {"/api/queue/action": self.queue_op, "/api/library/action": self.library_op}.get(
                path, lambda b: {"done": True})(body)
        self.bump()
        if name:
            self.answered[name] = out or {"done": True}
        return out or {"done": True}

    def queue_op(self, b):
        """As the real queue answers: its own arithmetic (playqueue.PlayQueue), on this list."""
        op, did = b["op"], None
        if op in ("add", "play_next", "take", "put", "put_in", "shift", "clear"):
            real = PlayQueue(Path(os.environ["TWISTEDPAIR_HOME"]) / "pretended-queue.json", lambda uri: None)
            real._save = lambda: None
            real.items, real.passed, real.handed = self.queue, self.passed, None
            before = b.get("before")
            try:
                if op in ("add", "play_next"):
                    did = real.put_in([b["track"]], first=op == "play_next")
                elif op == "take":
                    did = real.take(b["rows"], b.get("passed"), bool(b.get("if_there")))
                elif op == "put":
                    did = real.put(b["rows"], b.get("passed"))
                elif op == "put_in":
                    did = real.put_in(b["tracks"], before, bool(b.get("first")))
                elif op == "shift":
                    did = real.shift(b["rows"], before, b.get("passed"), bool(b.get("if_there")))
                else:
                    did = real.clear()
            except NotWaiting:
                raise self.error("changed", "That song is not waiting in the queue any more. It has played, or was "
                                 "taken out.", 409) from None
            self.queue[:] = real.items
        else:
            self.old_queue_op(b)
        return {**(did or {}), "queue": {"items": list(self.queue), "handed_over": None, "passed": self.passed}}

    def old_queue_op(self, b):
        op, q = b["op"], self.queue
        if op == "insert":
            at = max(0, min(len(q), b["index"]))
            q[at:at] = b["tracks"]
        elif op == "take_out":
            for u in b["uris"]:
                found = [i for i, t in enumerate(q) if t["uri"] == u]
                if found:
                    q.pop(found[-1] if b.get("from_end") else min(found, key=lambda i: abs(i - (b.get("near") or 0))))
        elif op == "remove":
            q.pop(b["index"])
        elif op == "move":
            q.insert(b["to"], q.pop(b["from"]))
        elif op == "play_now":
            t = q.pop(find([{"uri": x["uri"], "pos": i} for i, x in enumerate(q)],
                           [{"uri": b.get("uri") or q[b["index"]]["uri"], "pos": b["index"]}])[0])
            self.order.insert(self.at + 1, t)
            self.at += 1
            self.position, self.position_at, self.paused = 0, time.time(), False

    def library_op(self, b):
        op, lib = b["op"], self.lib
        rows = lib["contents"].get(b.get("id"))
        changed = "playlists"
        out = None
        if op in ("save", "unsave"):
            uris, items = b.get("uris") or [b["uri"]], b.get("items") or [b.get("item")]
            if uris[0].startswith("spotify:show:"):
                (self.saved_shows.add if op == "save" else self.saved_shows.discard)(uris[0].split(":")[2])
                return None
            changed = {"track": "liked", "album": "albums", "artist": "artists"}[uris[0].split(":")[1]]
            lib[changed] = [x for x in lib[changed] if x["uri"] not in uris]
            if op == "save":
                lib[changed][:0] = [x or self.track(u) for u, x in zip(uris, items)]
            out = {"done": uris} if "uris" in b else None
        elif op == "make_playlist":
            p = self.library_op({"op": "create_playlist", "name": b["name"]})["playlist"]
            if "op:add_items" in self.refuse:           # the playlist is there, its songs are not
                kind, words = self.refuse["op:add_items"]
                out = {"playlist": p, "added": [], "left": list(b["tracks"]), "why": {"error": words, "kind": kind}}
            else:
                got = self.library_op({"op": "add_rows", "id": p["id"], "tracks": b["tracks"]})
                out = {"playlist": {**p, "total": len(b["tracks"])}, "added": got["added"], "left": []}
        elif op in ("take_rows", "put_rows", "add_rows", "move_rows"):
            size, before = len(rows), b.get("before")
            files = lambda ts: [{"uri": t["uri"], "name": t["name"]} for t in ts if t.get("is_local")]      # noqa: E731

            def place():
                if before is None or before.get("uri") is None:
                    return size
                at = find(rows, [before])[0]
                return size if at is None else at
            if op == "take_rows":
                at = [t["pos"] for t in rows if t["uri"] in b["uris"]] if "uris" in b else find(rows, b["rows"])
                there = sorted(p for p in at if p is not None)
                if not there and not b.get("if_there"):
                    raise self.error("changed", "This playlist was changed elsewhere. It was read again: look once more.", 409)
                out = {"taken": [{"uri": rows[p]["uri"], "pos": p, "track": dict(rows[p])} for p in there],
                       "missing": len(at) - len(there), "late": 0}
                rows[:] = without(rows, size, there)[0]
            elif op == "move_rows":
                found = [(p, r) for p, r in zip(find(rows, b["rows"]), b["rows"]) if p is not None]
                pairs = together([p for p, _r in found], place()) if before else [(p, r["to"]) for p, r in found]
                out = {"moved": [{"uri": rows[a]["uri"], "from": a, "to": z} for a, z in pairs], "missing": 0}
                rows[:] = reordered(rows, size, pairs)
            else:
                some = [(r["pos"], r["track"]) for r in b["rows"]] if op == "put_rows" else None
                there = 0
                if some is None:
                    has = {t["uri"] for t in rows} if b.get("new_only") else set()
                    new = [t for t in b["tracks"] if t["uri"] not in has]
                    there, some = len(b["tracks"]) - len(new), [(place() + i, t) for i, t in enumerate(new)]
                out = {"there": there, "left_out": files([t for _p, t in some])}
                some = [(p, dict(self.track(t["uri"]) or t)) for p, t in some if not t.get("is_local")]
                out["added"] = [{"uri": t["uri"], "pos": p} for (_p, t), p in zip(some, places_for(size, [p for p, _t in some]))]
                rows[:] = with_rows(rows, size, some)[0]
        elif op == "create_playlist":
            self.made += 1
            pid = tid(900 + self.made, "P")
            p = {"id": pid, "uri": f"spotify:playlist:{pid}", "name": b["name"], "own": True, "collaborative": False,
                 "owner_name": "You", "owner_id": "me", "total": 0, "image": None, "description": "", "snapshot_id": "n"}
            lib["playlists"].insert(0, p)
            lib["contents"][pid] = []
            out = {"playlist": dict(p)}
        elif op == "rename_playlist":
            for p in lib["playlists"]:
                if p["id"] == b["id"]:
                    p["name"] = b["name"]
        elif op == "describe_playlist":
            for p in lib["playlists"]:
                if p["id"] == b["id"]:
                    p["description"] = b["description"].replace("&", "&amp;").replace("<", "&lt;")      # as Spotify sends it
        elif op == "add_items":
            rows += [dict(self.track(u) or {}) for u in b["uris"]]
        elif op == "insert_items":
            rows[b["position"]:b["position"]] = [dict(self.track(u) or {}) for u in b["uris"]]
        elif op == "remove_items":
            rows[:] = [t for t in rows if t["uri"] not in b["uris"]]
        elif op == "move_range":
            s, n, at = b["start"], b["length"], b["before"]
            block = rows[s:s + n]
            del rows[s:s + n]
            at = at if at <= s else at - n
            rows[at:at] = block
        elif op == "remove_playlist":
            lib["playlists"] = [p for p in lib["playlists"] if p["uri"] != b["playlist"]["uri"]]
        elif op == "restore_playlist":
            p = {k: v for k, v in b["playlist"].items() if k != "at"}
            lib["playlists"].insert(b["playlist"].get("at") or 0, p)
        else:
            raise self.error("bad_request", f"unknown op {op}", 400)
        if rows is not None:
            for i, t in enumerate(rows):
                t["pos"] = i
            for p in lib["playlists"]:
                if p["id"] == b.get("id"):
                    p["total"] = len(rows)
                    p["snapshot_id"] = f"n{self.version}-{len(self.posts)}"
                    if isinstance(out, dict):
                        out.update(snapshot_id=p["snapshot_id"], total=len(rows))
            self.counts["in_playlists"] += 1
        self.counts[changed] += 1
        return out

    def get(self, path):
        parts = urlsplit(path)
        route, q = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        segs = route.strip("/").split("/")
        if route == "/api/events":
            since, end = int(q.get("since") or 0), time.time() + 5
            with self.changed:
                while self.version <= since and time.time() < end and not self.stopped:
                    self.changed.wait(0.5)
            if self.down:
                return self.call(0, "GET", path)
            return self.state()
        if route == "/api/state":
            return self.state()
        with self.lock:
            lib = self.lib
            if segs[1] == "library" and self.extra.get("logged_in") is False:
                return {"items": [], "updated": 0.0, "refreshing": False, "read": False}
            if route == "/api/library/in_playlists":
                return {"items": [{**{k: v for k, v in t.items() if k != "pos"}, "playlist": p["id"]}
                                  for p in lib["playlists"] if p["own"]
                                  for t in {t["uri"]: t for t in lib["contents"].get(p["id"], [])}.values()],
                        "updated": self.counts["in_playlists"]}
            if segs[1] == "library":
                if segs[2] == "saved":
                    return {"tracks": [t["id"] for t in lib["liked"]], "albums": [a["id"] for a in lib["albums"]],
                            "artists": [a["id"] for a in lib["artists"]]}
                return {"items": [dict(x) for x in lib[segs[2]]], "updated": 1.0, "refreshing": False}
            if route == "/api/home":
                return {"recent": self.history[:12], "most_played": [dict(t, count=30 - i) for i, t in enumerate(lib["tracks"][9:19])],
                        "new_releases": [dict(a, release_date="2026-12-1" + str(i)) for i, a in enumerate(lib["all_albums"][4:12])]}
            if route == "/api/shows":
                return {"items": [dict(x) for x in self.shows if x["type"] == q.get("type") and x["id"] in self.saved_shows]}
            if route.startswith("/api/show/"):
                show = next(x for x in self.shows if x["id"] == segs[2])
                at = int(q.get("offset") or 0)
                if show["name"].startswith("Dune"):         # listed, but nothing of it may be played
                    return {"show": dict(show), "tracks": [], "total": 12, "offset": 0, "more": False}
                return {"show": dict(show), "tracks": [episode(show, i) for i in range(at, min(at + 50, show["total_tracks"]))],
                        "total": show["total_tracks"], "offset": at, "more": at + 50 < show["total_tracks"]}
            if route.startswith("/api/credits/"):
                return {"rows": [["Written by", ["Ann Bell", "Ben Cole"]], ["Produced by", ["Ann Bell"]], ["Dee Ellis", ["guitar, piano"]]]
                        if segs[2] != lib["tracks"][1]["id"] else []}
            if route == "/api/mixes":
                return {"items": [{"id": k, "name": n, "about": a, "tracks": [dict(t) for t in lib["tracks"][i * 30:i * 30 + 30]]}
                                  for i, (k, n, a) in enumerate((("artist-0", "Midori and others", "what you play around them"),
                                                                 ("back", "Not for a while", "played often once")))]}
            if route.startswith("/api/radio/"):
                at = next((i for i, t in enumerate(lib["tracks"]) if t["id"] == segs[2]), 0)
                return {"tracks": [dict(t) for t in lib["tracks"][at:at + (1 if at == 5 else 25)]]}
            if route == "/api/week":
                return {"days": [["Thu", 124], ["Fri", 70], ["Sat", 176], ["Sun", 94], ["Mon", 200], ["Tue", 144], ["Wed", 40]]}
            if route == "/api/history":
                return {"items": self.history}
            if route == "/api/top":
                return {"windows": {"30": {"tracks": [dict(t, count=40 - i) for i, t in enumerate(lib["tracks"][5:40])]}}}
            if route == "/api/queue/mine":
                return {"handed_over": None, "items": list(self.queue), "passed": self.passed}
            if route == "/api/queue":
                return {"handed_over": None, "items": list(self.queue), "now": self.now(), "passed": self.passed,
                        "then": self.order[self.at + 1:self.at + 21]}
            if route == "/api/devices":
                return {"devices": [{"id": "pc", "name": "This PC", "type": "Computer", "is_active": True},
                                    {"id": "ph", "name": "Phone", "type": "Smartphone", "is_active": False},
                                    {"id": "tv", "name": "Living room", "type": "TV", "is_active": False, "is_restricted": True}]}
            if route == "/api/lyrics":
                if self.lyrics_missing or not q.get("id"):
                    return {"status": "none", "synced": None, "plain": None, "source": None, "offset_ms": 0}
                n = int(q["id"][1:]) if q["id"][1:].isdigit() else 0
                words = random.Random(n)
                lines = [" ".join(words.choice(WORDS).lower() for _ in range(words.randint(2, 9))) for _ in range(40)]
                return {"status": "found", "source": "LRCLIB", "plain": None, "offset_ms": 0,
                        "synced": [[2000 + i * 4200, s] for i, s in enumerate(lines)]}
            if route == "/api/search":
                kind, text = q["type"], unquote(q["q"]).lower()
                pool = {"track": lib["tracks"], "album": lib["all_albums"], "artist": lib["all_artists"],
                        "playlist": lib["playlists"], "show": [x for x in self.shows if x["type"] == "show"],
                        "audiobook": [x for x in self.shows if x["type"] == "audiobook"]}[kind]
                hits = [x for x in pool if text in x["name"].lower() or any(text in a["name"].lower() for a in x.get("artists", []))]
                at = int(q.get("offset") or 0)
                return {"items": hits[at:at + 10], "total": len(hits), "offset": at}
            if segs[1] == "playlist":
                p = next((p for p in lib["playlists"] if p["id"] == segs[2]), None)
                if p is None:
                    raise self.error("gone", "Spotify does not have this playlist any more.", 404)
                if not p["own"] and not p["collaborative"]:
                    return {"playlist": p, "readable": False, "tracks": []}
                return {"playlist": dict(p), "readable": True, "tracks": [dict(t) for t in lib["contents"][p["id"]]]}
            if segs[1] == "album":
                a = next((a for a in lib["all_albums"] if a["id"] == segs[2]), lib["all_albums"][0])
                return {"album": a, "tracks": [dict(t, added_at=None) for t in lib["tracks"] if t["album"]["id"] == a["id"]]}
            if segs[1] == "artist":
                if segs[3:] == ["kept"]:
                    return {}
                a = next((a for a in lib["all_artists"] if a["id"] == segs[2]), lib["all_artists"][0])
                mine = [x for x in lib["all_albums"] if x["artists"][0]["id"] == a["id"]]
                at = int(q.get("offset") or 0)
                if q.get("part"):
                    half = {"artist": a, "part": q["part"]}
                    return {**half, "tracks": [t for t in lib["tracks"] if any(x["id"] == a["id"] for x in t["artists"])][:20]} \
                        if q["part"] == "songs" else {**half, "albums": mine[:10], "albums_total": len(mine), "albums_limited": None}
                return {"artist": a, "albums": mine[at:at + 10], "albums_total": len(mine), "albums_offset": at,
                        "albums_limited": None, "tracks": [] if at else
                        [t for t in lib["tracks"] if any(x["id"] == a["id"] for x in t["artists"])][:20]}
            if segs[1] == "track":
                return self.track(f"spotify:track:{segs[2]}") or lib["tracks"][0]
        if route == "/api/login":
            return {"url": "https://accounts.example/authorize"}
        raise self.error("bad_request", f"no pretended route {route}", 404)


KEYS = {"up": Qt.Key.Key_Up, "down": Qt.Key.Key_Down, "left": Qt.Key.Key_Left, "right": Qt.Key.Key_Right,
        "enter": Qt.Key.Key_Return, "escape": Qt.Key.Key_Escape, "backspace": Qt.Key.Key_Backspace, "tab": Qt.Key.Key_Tab,
        "space": Qt.Key.Key_Space, "f1": Qt.Key.Key_F1, "home": Qt.Key.Key_Home, "end": Qt.Key.Key_End,
        "pageup": Qt.Key.Key_PageUp, "pagedown": Qt.Key.Key_PageDown, "delete": Qt.Key.Key_Delete}


class Rig:
    """The window against a pretended player, and hands to use it with."""

    def __init__(self, songs: int = 600, playing: bool = True, size=(1100, 680), show_menus: bool = False, api: int = 6, **cfg):
        from twistedpair.gui import client as cmod, covers as covmod, window as wmod
        self.saves, self.menus, self.last_menu = saves, [], None
        self.player = Player(songs, playing, api)
        cmod.daemon_call = self.player.call
        covmod.get_bytes = lambda port, path, timeout=20: (time.sleep(self.player.delay), cover_bytes(
            unquote(path.split("url=")[-1])))[1]
        cmod.start_daemon = lambda: None
        cmod.DaemonClient.ensure_daemon = lambda self: None
        real_popup = QMenu.popup
        rig = self

        def popup(menu, *a, **k):
            rig.menus.append([x.text() for x in menu.actions()])
            rig.last_menu = menu
            if show_menus:
                real_popup(menu, *a, **k)
        if not getattr(QMenu, "pretended", False):
            QMenu.pretended = True
            QMenu.popup = popup
        self.app = QApplication.instance() or QApplication([])
        self.wmod = wmod
        settings = dict(config.DEFAULTS, client_id="0" * 32, last_page="home", video_on=False)
        settings.update(cfg)
        self.win = wmod.MainWindow(settings)
        self.win.resize(*size)
        self.win.show()
        self.app.setActiveWindow(self.win)
        self.until(lambda: self.win.state is not None and len(self.win.library.read) >= 4, 10)
        self.pump(0.4)

    def pump(self, seconds: float = 0.05) -> None:
        end = time.time() + seconds
        while True:
            self.app.processEvents()
            if time.time() >= end:
                return
            time.sleep(0.004)

    def until(self, fn, seconds: float = 5.0) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            self.pump(0.01)
            if fn():
                return True
        return False

    def press(self, name: str, ctrl=False, shift=False, held=False, to: QWidget = None, wait: float = 0.05) -> None:
        """A key by its name in the keymap ("w", "/", "enter")."""
        from twistedpair import keylayout
        mods = Qt.KeyboardModifier.NoModifier
        if ctrl:
            mods |= Qt.KeyboardModifier.ControlModifier
        if shift:
            mods |= Qt.KeyboardModifier.ShiftModifier
        w = to or self.app.activePopupWidget() or self.app.focusWidget() or self.app.activeWindow() or self.win
        if name in KEYS:
            key, scan, text = KEYS[name], 0, " " if name == "space" else ""
        else:
            scan = next((s for s, pair in keylayout.US_SCAN.items() if name in pair), 0)
            key, text = Qt.Key(ord(name.upper())), name
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            self.app.sendEvent(w, QKeyEvent(kind, key, mods, scan, 0, 0, text, held))
        self.pump(wait)

    def type(self, text: str, wait: float = 0.02) -> None:
        for c in text:
            w = self.app.focusWidget() or self.win
            self.app.sendEvent(w, QKeyEvent(QEvent.Type.KeyPress, Qt.Key(ord(c.upper())) if ord(c) < 128 else Qt.Key(0),
                                            Qt.KeyboardModifier.NoModifier, c))
            self.pump(wait)

    def mouse(self, w: QWidget, kind, pos, button=Qt.MouseButton.LeftButton, held=None, ctrl=False, shift=False) -> None:
        mods = (Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier) | \
            (Qt.KeyboardModifier.ShiftModifier if shift else Qt.KeyboardModifier.NoModifier)
        p = QPointF(pos)
        down = kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
        self.app.sendEvent(w, QMouseEvent(kind, p, QPointF(w.mapToGlobal(p)), button if kind != QEvent.Type.MouseMove else
                                          Qt.MouseButton.NoButton, (button if down else Qt.MouseButton.NoButton)
                                          if held is None else held, mods))

    def click(self, w: QWidget, pos=None, button=Qt.MouseButton.LeftButton, twice=False, wait: float = 0.05, **k) -> None:
        pos = pos if pos is not None else w.rect().center()
        self.mouse(w, QEvent.Type.MouseButtonPress, pos, button, **k)
        self.mouse(w, QEvent.Type.MouseButtonRelease, pos, button, **k)
        if twice:
            self.mouse(w, QEvent.Type.MouseButtonDblClick, pos, button, **k)
            self.mouse(w, QEvent.Type.MouseButtonRelease, pos, button, **k)
        self.pump(wait)

    def cell(self, table, row: int, col: int = 1) -> QPoint:
        """A point in a table's cell that is on no link's words."""
        r = table.visualRect(table.track_model.index(row, col))
        return QPoint(r.right() - 3, r.center().y())

    def wheel(self, w: QWidget, notches: int, ctrl=False, pixels: int = 0) -> None:
        p = QPointF(w.rect().center())
        self.app.sendEvent(w, QWheelEvent(p, QPointF(w.mapToGlobal(p)), QPoint(0, pixels), QPoint(0, 120 * notches),
                                          Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier if ctrl else
                                          Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))

    def drop(self, view, tracks: list, source: dict, pos) -> bool:
        """Songs let go over a view at this point; whether it took them."""
        from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
        from twistedpair.gui import drag
        self.mime = drag.mime_for(tracks, source)       # kept: Qt does not own it
        target = view.viewport() if hasattr(view, "viewport") else view
        args = (Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, self.mime, Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier)
        enter = QDragEnterEvent(pos, *args)
        self.app.sendEvent(target, enter)
        move = QDragMoveEvent(pos, *args)
        self.app.sendEvent(target, move)
        if not move.isAccepted():
            return False
        d = QDropEvent(QPointF(pos), *args)
        self.app.sendEvent(target, d)
        self.pump(0.1)
        return d.isAccepted()

    def menu_line(self, text: str):
        """The action of the last menu (or its submenus) whose words start so."""
        def look(menu):
            for a in menu.actions():
                if a.text().startswith(text):
                    return a
                if a.menu() is not None:
                    found = look(a.menu())
                    if found is not None:
                        return found
            return None
        return look(self.last_menu) if self.last_menu is not None else None

    def grab(self, name: str, folder: str = None, w: QWidget = None) -> str:
        folder = Path(folder or os.path.join(tempfile.gettempdir(), "twistedpair-pretend"))
        folder.mkdir(parents=True, exist_ok=True)
        path = str(folder / f"{name}.png")
        (w or self.win).grab().save(path)
        return path

    def close(self) -> None:
        self.player.stopped = True
        self.player.bump()
        self.win.close()
        self.pump(0.2)


if __name__ == "__main__":                      # every page, as pictures: python tools/pretend.py [folder]
    out = sys.argv[1] if len(sys.argv) > 1 else None
    rig = Rig()
    print(rig.grab("home", out))
    for page_ in ("liked", "playlists", "albums", "artists", "history", "search", "top", "queue", "devices", "settings"):
        rig.win.goto(page_)
        rig.pump(0.5)
        print(rig.grab(page_, out))
    rig.close()
