r"""The player side against a fake Spotify: what the listener is told when
something goes wrong, and what the kept copies do.

A whole daemon runs in this process on a free port, in a folder of its own
(TWISTEDPAIR_HOME), with a fake Spotify beside it (http.server on another
free port), a pretended browser and a pretended player page. Nothing real is
reached: no Spotify, no LRCLIB, no browser, no window, not the user's daemon.

Usage: .venv\Scripts\python tools\player_side_test.py
"""

import faulthandler
import html
import http.client
import json
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

TMP = Path(tempfile.mkdtemp(prefix="twistedpair-player-side-"))
os.environ["TWISTEDPAIR_HOME"] = str(TMP / "home")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import auth, client, config, daemon as dmod, errors, library, secretstore, webapi  # noqa: E402

assert config.APP_DIR == TMP / "home", config.APP_DIR
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:78} {detail if not ok or len(str(detail)) < 60 else ''}")


def wait_for(fn, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return bool(fn())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sid(n) -> str:
    return f"{n:0>22}"


def raw_track(name, n=0):
    return {"type": "track", "id": sid(name), "uri": f"spotify:track:{sid(name)}", "name": f"Song {name}",
            "duration_ms": 200_000 + n, "artists": [{"id": sid("art"), "name": "Artist"}],
            "album": {"id": sid("alb"), "uri": f"spotify:album:{sid('alb')}", "name": "Album",
                      "release_date": "2019-01-01", "images": [{"url": "https://i.scdn.co/image/ab"}]}}


# ---------- the fake Spotify ----------
class Spotify:
    """Its data, and how it misbehaves: mode None, "reset", "short" (an answer
    cut off), "silent" (no answer in time) or (status, body, headers)."""

    def __init__(self):
        self.calls, self.mode, self.only, self.delay = [], None, None, 0.0
        self.me = {"id": "me", "display_name": "Sol", "product": "premium", "email": "x@example.org"}
        self.liked = [("2026-01-01T00:00:00Z", raw_track(f"L{i}")) for i in range(3)]
        self.lists = {}                 # playlist id -> [raw entries]
        self.snap, self.names, self.about = {}, {}, {}
        self.product_403 = False
        self.active = True              # there is an active device
        self.devices = []
        self.refresh_answer = None      # (status, body) of the token endpoint, None: a new token
        self.refreshes = 0
        self.played = []

    def asked(self, part):
        return [c for c in self.calls if part in c]

    def new_list(self, pid, names):
        """names: song names, or None for an entry the app leaves out (an episode)."""
        self.lists[pid] = [raw_track(n) if n else {"type": "episode", "uri": "spotify:episode:e", "name": "Talk"}
                           for n in names]
        self.snap[pid], self.names[pid] = f"{pid}-0", f"List {pid}"

    def bump(self, pid):
        self.snap[pid] = f"{pid}-{int(self.snap[pid].rsplit('-', 1)[1]) + 1}"
        return {"snapshot_id": self.snap[pid]}

    def head(self, pid):
        return {"id": pid, "uri": f"spotify:playlist:{pid}", "name": self.names[pid], "owner": {"id": "me"},
                "description": self.about.get(pid, ""),
                "snapshot_id": self.snap[pid], "items": {"total": len(self.lists[pid])}, "images": []}

    @staticmethod
    def page(items, q):
        at, n = int(q.get("offset", 0)), int(q.get("limit", 50))
        return {"items": items[at:at + n], "total": len(items), "next": "x" if at + n < len(items) else None}

    def answer(self, method, path, q, body):
        if path == "/api/token":
            self.refreshes += 1
            if self.refresh_answer:
                return self.refresh_answer
            return 200, {"access_token": f"t{self.refreshes}", "refresh_token": f"r{self.refreshes}",
                  "expires_in": 3600}
        if path == "/me":
            return 200, self.me
        if path == "/me/tracks":
            return 200, self.page([{"added_at": a, "track": t} for a, t in self.liked], q)
        if path == "/me/albums":
            return 200, self.page([], q)
        if path == "/me/following":
            return 200, {"artists": {"items": [], "total": 0, "next": None}}
        if path == "/me/playlists":
            return 200, self.page([self.head(p) for p in self.lists], q)
        if path == "/me/library":
            return 200, None
        if path == "/me/player/devices":
            return 200, {"devices": self.devices}
        if path == "/me/player/queue" and method == "GET":
            return 200, {"queue": []}
        if path.startswith("/me/player"):
            if path == "/me/player" and method == "GET":
                return 204, None
            if self.product_403:
                return 403, {"error": {"status": 403, "message": "Restriction violated"}}
            if not self.active and not q.get("device_id") and path == "/me/player/play":
                return 404, {"error": {"status": 404, "message": "Player command failed: No active device found",
                                       "reason": "NO_ACTIVE_DEVICE"}}
            self.played.append((path, q, body))
            return 204, None
        show = {"id": "sh1", "uri": "spotify:show:sh1", "name": "A Show", "publisher": "A Studio", "total_episodes": 120,
                "images": [{"url": "big"}, {"url": "small"}], "description": "words"}
        book = {"id": "bk1", "uri": "spotify:show:bk1", "name": "A Book", "authors": [{"name": "Ann"}, {"name": "Ben"}],
                "total_chapters": 2, "images": []}
        if path == "/me/shows":
            return 200, self.page([{"added_at": "x", "show": show}, {"show": None}], q)
        if path == "/me/audiobooks":
            return 200, self.page([book, None], q)
        if path == "/search" and q["type"] in ("show", "audiobook"):
            return 200, {q["type"] + "s": self.page([show if q["type"] == "show" else book, None], q)}
        if path in ("/shows/sh1", "/audiobooks/bk1"):
            return 200, show if "shows" in path else book
        if path == "/shows/sh1/episodes":
            return 200, self.page([None if i == 3 else {
                "id": f"e{i}", "uri": f"spotify:episode:e{i}", "name": f"Episode {i}", "duration_ms": 1000 * i,
                "release_date": "2026-12-01", "is_playable": i != 4,
                "resume_point": {"resume_position_ms": 5 * i, "fully_played": i == 1}} for i in range(120)], q)
        if path == "/audiobooks/bk1/chapters":
            return 200, self.page([{"id": "c1", "uri": "spotify:episode:c1", "name": "One", "duration_ms": 9}], q)
        if path == "/search":
            return 200, {q["type"] + "s": self.page([raw_track("S1"), raw_track("S2")], q)}
        m = re.fullmatch(r"/artists/(\w+)(/albums)?", path)
        if m and m[2]:
            return 200, self.page([{"id": sid("alb"), "uri": f"spotify:album:{sid('alb')}", "name": "Album",
                                    "release_date": "2019-01-01", "total_tracks": 2}], q)
        if m:
            return 200, {"id": m[1], "uri": f"spotify:artist:{m[1]}", "name": "Artist", "genres": ["g"]}
        m = re.fullmatch(r"/albums/(\w+)", path)
        if m:
            return 200, {"id": m[1], "uri": f"spotify:album:{m[1]}", "name": "Album", "total_tracks": 1,
                         "tracks": {"items": [raw_track("A1")], "next": None}}
        m = re.fullmatch(r"/playlists/(\w+)(/items)?", path)
        if m and m[1] in self.lists:
            pid, items = m[1], self.lists[m[1]]
            if not m[2]:
                if method == "PUT":
                    self.names[pid] = body.get("name", self.names[pid])
                    self.about[pid] = html.escape(body.get("description", self.about.get(pid, "")))
                    return 200, None
                return 200, {"snapshot_id": self.snap[pid], "items": {"total": len(items)}} if q.get("fields") \
                    else self.head(pid)
            if method == "GET":
                return 200, self.page([{"added_at": "2026-01-01T00:00:00Z", "item": t} for t in items], q)
            if method == "POST":
                at = body.get("position", len(items))
                if at > len(items):
                    return 400, {"error": {"status": 400, "message": "Index out of bounds"}}
                items[at:at] = [raw_track(u.rsplit(":", 1)[1].lstrip("0")) for u in body["uris"]]
            elif method == "DELETE":
                gone = {x["uri"] for x in body["items"]}
                items[:] = [t for t in items if t["uri"] not in gone]
            elif method == "PUT":
                s, n, b = body["range_start"], body.get("range_length", 1), body["insert_before"]
                if s + n > len(items) or b > len(items):
                    return 400, {"error": {"status": 400, "message": "Index out of bounds"}}
                block = items[s:s + n]
                rest = items[:s] + items[s + n:]
                to = b if b <= s else max(s, b - n)
                items[:] = rest[:to] + block + rest[to:]
            return 201 if method == "POST" else 200, self.bump(pid)
        return 404, {"error": {"status": 404, "message": "Resource not found"}}


fake = Spotify()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def go(self, method):
        parts = urlsplit(self.path)
        path = parts.path.removeprefix("/v1")
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        fake.calls.append(f"{method} {path}" + (f"?{parts.query}" if parts.query else ""))
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = raw.decode()
        hit = fake.mode and path != "/api/token" and (fake.only is None or fake.only in path)
        if fake.delay:
            time.sleep(fake.delay)
        headers = {}
        if hit and fake.mode == "reset":
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
            self.close_connection = True
            return
        if hit and fake.mode == "silent":
            time.sleep(1.2)
            self.close_connection = True
            return
        if hit and fake.mode == "short":
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b'{"items": [')
            self.close_connection = True
            return
        if hit:
            status, data, headers = fake.mode
        else:
            status, data = fake.answer(method, path, q, body)
        out = b"" if data is None else data.encode() if isinstance(data, str) else json.dumps(data).encode()
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        if status != 204:
            self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        if status != 204:
            self.wfile.write(out)

    def do_GET(self):
        self.go("GET")

    def do_PUT(self):
        self.go("PUT")

    def do_POST(self):
        self.go("POST")

    def do_DELETE(self):
        self.go("DELETE")

    def log_message(self, *a):
        pass


class Quiet(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        pass                            # a client that stopped waiting


spotify_server = Quiet(("127.0.0.1", 0), Handler)
threading.Thread(target=spotify_server.serve_forever, daemon=True).start()
THERE = f"http://127.0.0.1:{spotify_server.server_address[1]}"
NOWHERE = f"http://127.0.0.1:{free_port()}"             # nothing listens: refused at once


def network(up: bool) -> None:
    webapi.BASE = (THERE if up else NOWHERE) + "/v1"
    auth.TOKEN_URL = (THERE if up else NOWHERE) + "/api/token"


network(True)
opened = []
dmod.webbrowser = SimpleNamespace(open=opened.append)
dmod.autostart.sync = lambda *a: False


# ---------- the words ----------
noon = time.mktime((2026, 12, 29, 12, 0, 0, 0, 0, -1))      # a Tuesday
check("a wait is a clock time", errors.say("wait", 9000, noon) == "Spotify asks this app to wait until 14:30.",
      errors.say("wait", 9000, noon))
check("...rounded up to the minute, never too early", errors.when(61, noon) == "12:02")
check("...with the day when it is not today", errors.when(70529, noon) == "tomorrow 07:36"
      and errors.when(3 * 86400, noon) == "Friday 12:00" and errors.when(10 * 86400, noon) == "8 January, 12:00",
      (errors.when(70529, noon), errors.when(3 * 86400, noon), errors.when(10 * 86400, noon)))
check("every kind has words, none of them technical", all(
    k in errors.WORDS and not re.search(r"\{|HTTP|API|Error|\bNone\b|\d{3}", errors.WORDS[k]) for k in errors.KINDS))
check("Spotify's statuses become kinds", [errors.kind_of(*a) for a in (
    (0,), (401,), (403, "Premium required"), (403, "Restriction"), (404, "Device not found"), (404, "", True),
    (404, "Resource not found", True), (404,), (429,), (500,), (503,), (400,), (200,))] == [
    "network", "login", "premium", "refused", "no_player", "no_player", "gone", "gone", "wait", "spotify", "spotify",
    "refused", "spotify"])

# ---------- the Web API client on its own ----------
secretstore.save_json(config.TOKEN_FILE,
      {"access_token": "t0", "refresh_token": "r0", "expires_at": time.time() + 3600})
api = webapi.WebAPI(auth.TokenStore("cid"))
heard = []
api.on_online = heard.append


def error_of(fn):
    try:
        fn()
    except Exception as e:
        return e
    return None


real_urlopen = webapi.urlopen
webapi.urlopen = lambda req, timeout=15: real_urlopen(req, timeout=0.5)
for mode in ("reset", "short", "silent"):
    fake.mode = mode
    e = error_of(lambda: api.get("/me"))
    check(f"a connection that fails ({mode}) is an error of kind network", isinstance(e, webapi.WebAPIError)
          and e.status == 0 and e.kind == "network" and not api.online, repr(e))
    fake.mode = None
    api.get("/me")
    check("...and any answer says online again", api.online)
network(False)
e = error_of(lambda: api.get("/me"))
check("no server at all: network too", isinstance(e, webapi.WebAPIError) and (e.status, e.kind) == (0, "network"),
      repr(e))
network(True)
fake.mode = (500, "broken", {})
e = error_of(lambda: api.get("/me"))
check("an error answer is an answer: online", api.online and e.kind == "spotify" and e.status == 500)
fake.mode = None
check("the change is told once each way", heard == [False, True] * 4, heard)
webapi.urlopen = lambda *a, **k: (_ for _ in ()).throw(TypeError("a bug"))
check("a mistake in the code is not taken for the network", isinstance(error_of(lambda: api.get("/me")), TypeError)
      and api.online)
webapi.urlopen = real_urlopen
api._answered()
api._unreachable(time.monotonic() - 1, "slow")
check("one slow request among answered ones is not offline", api.online)

# ---------- the token store ----------
fake.refreshes = 0
store = auth.TokenStore("cid")
store._tokens["expires_at"] = 0
got = []
ts = [threading.Thread(target=lambda: got.append(store.access_token())) for _ in range(8)]
[t.start() for t in ts], [t.join() for t in ts]
check("8 requests with an expired token make one refresh", fake.refreshes == 1 and set(got) == {"t1"},
      f"{fake.refreshes} {got}")
network(False)
store._tokens["expires_at"] = 0
e = error_of(store.access_token)
check("no network at a refresh: not logged out", isinstance(e, auth.AuthError) and e.kind == "network"
      and store.logged_in, repr(e))
network(True)
fake.refresh_answer = (400, {"error": "invalid_grant", "error_description": "Refresh token revoked"})
e = error_of(store.access_token)
check("a revoked login: needs_login, logged_in false", isinstance(e, auth.NotLoggedIn) and store.needs_login == "login"
      and not store.logged_in and errors.of(e)["error"] == "Spotify wants you to log in again.", repr(e))
n = fake.refreshes
error_of(store.access_token)
check("...and Spotify is not asked again with it", fake.refreshes == n)
store.set({"access_token": "x", "refresh_token": "y"})
check("...a new login ends it", store.logged_in and store.needs_login is None)
fake.refresh_answer = None
config.TOKEN_FILE.write_bytes(b"not a login")
store = auth.TokenStore("cid")
check("a login file that cannot be read: log in again, no crash", not store.logged_in and store.needs_login == "login")
config.TOKEN_FILE.unlink()


auth.WRITE_AGAIN_S = 0.3
store = auth.TokenStore("cid")
store.set({"access_token": "good", "refresh_token": "kept"})
real_sync = secretstore.os.fsync
secretstore.os.fsync = lambda fd: (_ for _ in ()).throw(OSError("the disk is full"))
store.set({"access_token": "newer", "refresh_token": "half written"})
secretstore.os.fsync = real_sync
check("#14 a login file whose write is cut off: the old one stays, nobody is logged out",
      auth.TokenStore("cid")._tokens["refresh_token"] == "kept" and store._tokens["refresh_token"] == "half written")
check("...and the new one is written as soon as that works (Spotify takes the old one no more)", wait_for(
    lambda: auth.TokenStore("cid")._tokens["refresh_token"] == "half written", 2))
secretstore.os.fsync = lambda fd: (_ for _ in ()).throw(OSError("the disk is full"))
store.set({"access_token": "late", "refresh_token": "late"})
secretstore.os.fsync = real_sync
store.clear()
time.sleep(0.5)
check("...but not after a logout", not config.TOKEN_FILE.exists())
real_replace, busy = secretstore.os.replace, [2]


def held_twice(a, b):
    if busy[0]:
        busy[0] -= 1
        raise PermissionError("a virus scanner has it")
    real_replace(a, b)


secretstore.os.replace = held_twice
store.set({"access_token": "newest", "refresh_token": "again"})
secretstore.os.replace = real_replace
check("...one that another program holds for a moment is written all the same",
      auth.TokenStore("cid")._tokens["refresh_token"] == "again")
store.clear()

# ---------- odd answers and a slow line ----------
store = auth.TokenStore("cid")
store.set({"access_token": "old", "refresh_token": "r"})
store._tokens["expires_at"] = 0
real_refresh = auth.refresh


def no_answer(client_id, token):
    time.sleep(0.4)
    raise auth.AuthError("timed out", status=0, kind="network")


auth.refresh = no_answer
t0 = time.time()
said = []
ts = [threading.Thread(target=lambda: said.append(error_of(store.access_token))) for _ in range(8)]
[t.start() for t in ts], [t.join() for t in ts]
check("8 requests with an expired token and no line: one time-out, not one after the other", time.time() - t0 < 1.0
      and [e.kind for e in said] == ["network"] * 8, f"{time.time() - t0:.1f} s")
auth.refresh = real_refresh
for answer in ("<html>a page</html>", "[]", {"token_type": "Bearer"}):
    fake.refresh_answer = (200, answer)
    e = error_of(store.access_token)
    check(f"a token answer that is none ({str(answer)[:12]}) is Spotify's trouble, not a crash",
          isinstance(e, auth.AuthError) and e.kind == "spotify" and store.logged_in, repr(e))
fake.refresh_answer = None
check("...and the next one works", error_of(store.access_token) is None)
real_save = secretstore.save_json
secretstore.save_json = lambda *a: (_ for _ in ()).throw(PermissionError("held by a virus scanner"))
store._tokens["expires_at"] = 0
check("a token file that cannot be written now does not fail the request", error_of(store.access_token) is None)
secretstore.save_json = real_save
api = webapi.WebAPI(store)
for given in ("Wed, 21 Oct 2026 07:28:00 GMT", "1.5", "-3"):
    fake.mode = (429, "", {"Retry-After": given})
    e = error_of(lambda: api.get("/me", background=True))
    check(f"Retry-After: {given[:14]} is a wait all the same", getattr(e, "kind", None) == "wait"
          and e.retry_after >= 1, repr(e))
fake.mode = None

# ---------- the first read of the library, disturbed ----------
lib = library.Library(api)
real_fetch = lib.fetch


def liked_meanwhile(kind):
    items = real_fetch(kind)
    if kind == "liked" and lib.fetch is liked_meanwhile:
        lib.fetch = real_fetch
        lib.set_saved(raw_track("mine")["uri"], True, raw_track("mine"))
    return items


lib.fetch = liked_meanwhile
stop = threading.Event()
threading.Thread(target=lib.run_refresher, args=(stop, lambda: True), daemon=True).start()
check("a like during the very first read: the whole list is there a moment later", wait_for(
    lambda: lib.read and len(lib.data["liked"]) >= 3, 5), f"{len(lib.data['liked'])} read={lib.read}")
stop.set()
lib.refresh_now.set()
lib = library.Library(api)
lib.forget_account()
real_answer, slips = fake.answer, [1]


def slip(method, path, q, body):
    if path == "/me/tracks" and q.get("limit") == "50" and slips:
        slips.pop()
        return 200, {"items": [], "total": 3, "next": None}
    return real_answer(method, path, q, body)


fake.answer = slip
error_of(lib.refresh)
check("a list Spotify sent empty by mistake at the first read: not said to be read", not lib.read, lib.data["liked"])
fake.answer = real_answer
error_of(lib.refresh)
check("...the next try has it", lib.read and len(lib.data["liked"]) == 3)
config.PLAYLISTS_CACHE.write_text('{"p": [1], "q": null, "r": {"size": 1}}')
(config.LIBRARY_CACHE.parent / "albums.json").write_text('{"a": 5}')
(config.LIBRARY_CACHE.parent / "artists.json").write_text('{"a": "x"}')
config.LIBRARY_CACHE.write_text('{"liked": {"a": 1}, "albums": "x", "changed": [1], "updated": "soon"}')
e = error_of(lambda: library.Library(api))
check("broken cache files do not keep the player from starting", e is None, repr(e))
if e is None:
    lib = library.Library(api)
    check("...what is broken in them is left out", lib.kept_playlist("p") == {} == lib.kept_album("a")
          and lib.kept_artist("a") == {} and lib.get("liked")["items"] == [] and lib.saved()["albums"] == [])
for p in config.LIBRARY_CACHE.parent.glob("*.json"):
    p.unlink()
config.TOKEN_FILE.unlink(missing_ok=True)


# ---------- a daemon, not logged in ----------
class FakeShell:
    """The browser, pretended: there or missing."""

    def __init__(self):
        self.proc, self.browser, self.missing, self.starts = None, "", True, 0

    def start(self):
        if self.missing:
            raise FileNotFoundError("no Brave or Chrome found")
        self.starts += 1
        self.proc = SimpleNamespace(poll=lambda: None, pid=1)

    def is_alive(self):
        return self.proc is not None

    def pid(self):
        return 0

    def stop(self):
        self.proc = None

    def stash(self):
        return False

    return_focus = show = park = stash


installed = False                       # what the daemon's own look for a browser finds, every 3 s


def find_browser(configured=""):
    if not installed:
        raise FileNotFoundError("none")
    return "brave.exe"


dmod.find_browser = find_browser
dmod.REMOTE_POLL = dmod.REMOTE_POLL_FAST = 0.3
library.PLAYLIST_READ_STEP = 0.05
library.LIBRARY_SAVE_DELAY = library.KEPT_SAVE_DELAY = 0.2
PORT = free_port()
config.save({**config.DEFAULTS, "port": PORT, "tray": False, "client_id": "cid"})
d = dmod.Daemon(config.load())
shell = d.shell = FakeShell()
d.media_keys = SimpleNamespace(start=lambda: None, stop=lambda: None, enabled=False, set_enabled=lambda on: None)
d.lyrics.prefetch = lambda song: None
runner = threading.Thread(target=d.run, daemon=True)
runner.start()
wait_for(lambda: config.API_KEY_FILE.exists() and d.server)


def get(path, timeout=20):
    return client.call(PORT, "GET", path, timeout=timeout)


def post(path, body=None, timeout=20):
    return client.call(PORT, "POST", path, body, timeout=timeout)


def state():
    return get("/api/state")


def cmd(name, arg=None):
    return post("/api/cmd", {"name": name, "arg": arg})


def refused(fn):
    """The DaemonError of a call that must fail."""
    e = error_of(fn)
    return e if isinstance(e, client.DaemonError) else SimpleNamespace(kind=repr(e), status=None, retry_after=None)


page_state = {"ready": False, "device_id": None, "page_id": "p1", "volume": 50, "state": None, "stalls": 0,
      "troubles": []}


def page(**changes):
    """A report of the player page, with its own key."""
    page_state.update(changes)
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
    conn.request("POST", "/bridge/state", json.dumps(page_state), {client.KEY_HEADER: d.page_key})
    try:
        r = conn.getresponse()
    except TimeoutError:                    # a report takes milliseconds: who holds it up?
        faulthandler.dump_traceback(all_threads=True)
        raise
    r.read()
    conn.close()
    return r.status


def song(name, position=0, paused=False):
    t = raw_track(name)
    return {"uri": t["uri"], "id": t["id"], "name": t["name"], "artists": ["Artist"], "duration": 200_000,
            "album": {"name": "Album", "uri": t["album"]["uri"], "image": None}, "position": position, "paused": paused,
            "shuffle": False, "repeat_mode": 0, "context_uri": None, "next": [], "prev": []}


check("without Brave or Chrome the player keeps serving", wait_for(lambda: (state()["trouble"] or {}).get("kind")
                                                                   == "no_browser") and runner.is_alive())
st = state()
check("...and the state says what to do", "Brave or Chrome" in st["trouble"]["text"] and st["trouble"]["since"] > 0
      and not st["shell_alive"], st["trouble"])
check("nobody logged in: said so, nothing else claimed", st["logged_in"] is False and st["login_error"] is None
      and st["online"] is True and st["user"] is None)
check("the library was never read", st["library"] == {"read": False, "refreshing": False, "changed": dict.fromkeys(
    ("liked", "playlists", "albums", "artists", "releases", "in_playlists"), 0), "owed": 0, "lost": []}, st["library"])
check("every field an older window knows is still there", {
    "quitting", "logged_in", "client_id_set", "shell_alive", "shell_pid", "page_age", "state_age", "ready",
          "sdk_stalls",
    "device_id", "volume", "state", "now", "queue_count", "queue_next", "queue_upcoming", "spotify_upcoming", "history",
    "sleep", "library_updated", "version", "api"} <= set(st) and st["api"] == dmod.API_LEVEL)
e = refused(lambda: get("/api/devices"))
check("a request without a login: kind login, plain words", e.kind == "login" and e.status == 401
      and str(e) == "You are not logged in to Spotify.", e)
e = refused(lambda: cmd("play_context", {"context_uri": "liked"}))
check("a play without a login does not wait for the player", e.kind == "login", e)
e = refused(lambda: cmd("retry_player"))
check("retry_player while there is still no browser: the same words", e.kind == "no_player"
      and "Brave or Chrome" in str(e))
e = refused(lambda: post("/api/settings", {"browser": r"C:\nowhere\notepad.exe"}))
check("a browser setting that is no browser is refused, in words", e.kind == "bad_request"
      and str(e) == "There is no brave.exe or chrome.exe at that path." and config.load()["browser"] == "", e)
exe = TMP / "brave.exe"
exe.write_bytes(b"MZ")
version = state()["version"]
shell.missing = False
post("/api/settings", {"browser": str(exe)})
check("a browser chosen in Settings starts the player at once", wait_for(lambda: shell.starts == 1, 2)
      and shell.browser == str(exe) and wait_for(lambda: state()["trouble"] is None))
check("...and waiting windows hear it", state()["version"] > version)
shell.stop()
shell.missing = True
d.start_shell()
shell.missing = False
check("retry_player starts it when it is there again", state()["trouble"]["kind"] == "no_browser"
      and cmd("retry_player") == {"done": "retry_player"} and shell.starts == 2 and state()["trouble"] is None)
shell.stop()
shell.missing = True
d.start_shell()
shell.missing, installed = False, True
check("a browser installed meanwhile is found without asking", wait_for(lambda: shell.starts == 3, 6)
      and wait_for(lambda: state()["trouble"] is None))

# ---------- the login ----------
fake.new_list("p1", ["a", "b", None, "c", "d"])
url = get("/api/login")["url"]
login = parse_qs(urlsplit(url).query)["state"][0]
check("the login opens the browser once", opened == [url])


def callback(query):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    conn.request("GET", "/callback?" + query)
    r = conn.getresponse()
    text = r.read().decode()
    conn.close()
    return r.status, text


st, text = callback("error=access_denied&state=wrong")
check("an answer to a login that was not begun here changes nothing", st == 400 and state()["login_error"] is None
      and login in d.pending_logins)
st, text = callback(f"error=access_denied&state={login}")
check("Cancel on Spotify's page is heard by the app", st == 400 and "Cancel" in (state()["login_error"] or ""), text)
login = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
check("a new login clears it", state()["login_error"] is None)
fake.refresh_answer = (400, {"error": "invalid_client"})
callback(f"code=c&state={login}")
check("a wrong Client ID is named", "Client ID" in (state()["login_error"] or ""), state()["login_error"])
fake.refresh_answer = None
first = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
second = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
t0 = time.time()
st, text = callback(f"code=c&state={first}")
check("of two login pages the first one still works", st == 200 and state()["logged_in"], text)
check("the first login reads the library at once", wait_for(lambda: len(get("/api/library/liked")["items"]) == 3, 5),
      f"{time.time() - t0:.2f} s")
wait_for(lambda: state()["library"]["read"])
s = state()
check("...the state says it was read, and what changed", s["library"]["read"] and s["library"]["changed"]["liked"] == 1
      and s["library"]["changed"]["playlists"] == 1 and s["library"]["changed"]["albums"] == 0, s["library"])
check("...whose account it is, with no e-mail kept", s["user"] == {"name": "Sol"}
      and wait_for(lambda: config.LIBRARY_CACHE.exists(), 2) and "example.org" not in config.LIBRARY_CACHE.read_text())
st, text = callback(f"code=c&state={second}")
check("the second tab is told it is done already", st == 200 and "logged in already" in text and
      state()["login_error"] is None, text)

# ---------- error replies ----------
KINDS = [
    ((403, {"error": {"message": "Player command failed: Premium required", "reason": "PREMIUM_REQUIRED"}}, {}),
     "premium", 403, "Premium"),
    ((403, {"error": {"message": "Restriction violated"}}, {}), "refused", 403, "does not allow"),
    ((404, {"error": {"message": "Device not found"}}, {}), "no_player", 404, "Press play again"),
    ((500, "oops", {}), "spotify", 500, "a problem right now"),
    ((503, "", {}), "spotify", 503, "a problem right now"),
    ("reset", "network", 0, "No connection"),
]
page(ready=True, device_id="dev")
fake.devices = [{"id": "dev", "name": "TwistedPair"}]
for mode, kind, status, words in KINDS:
    fake.mode, fake.only = mode, "/me/player/play"
    e = refused(lambda: cmd("play_context", {"context_uri": "spotify:album:x"}))
    check(f"a play answered {mode if isinstance(mode, str) else mode[0]} -> {kind}",
          (e.kind, e.status) == (kind, status)
          and words in str(e) and "{" not in str(e), f"{e.kind} {e.status} {e}")
fake.mode, fake.only = (429, "", {"Retry-After": "7200"}), "/search"
e = refused(lambda: get("/api/search?q=x"))
check("a long wait: a clock time, and the seconds beside it", e.kind == "wait" and e.status == 429
      and 7190 <= e.retry_after <= 7200 and re.search(r"until (tomorrow )?\d\d:\d\d\.", str(e)), f"{e.retry_after} {e}")
e = refused(lambda: get("/api/search?q=x"))
check("...also when the block is only remembered", e.kind == "wait" and e.retry_after > 7000 and "until" in str(e))
fake.mode = fake.only = None
d.api.blocked.clear()
e = refused(lambda: get(f"/api/playlist/{sid('none')}"))
check("a playlist that is gone", e.kind == "gone" and e.status == 404, e)
e = refused(lambda: cmd("dance"))
check("an unknown command", e.kind == "bad_request" and e.status == 400, e)
e = refused(lambda: get("/api/nonsense"))
check("an unknown route", e.kind == "bad_request" and e.status == 404, e)
e = refused(lambda: post("/api/sleep", {"set": "soon"}))
check("a sleep timer that is no number", e.kind == "bad_request" and "1 minute and 24 hours" in str(e), e)
e = refused(lambda: cmd("volume", "loud") if page(state=None) else None)
check("a volume that is no number", e.kind == "bad_request", e)
real_devices = d.api_devices
d.api_devices = lambda: 1 / 0
e = refused(lambda: get("/api/devices"))
check("a fault of ours: kind internal, words, no traceback", e.kind == "internal" and e.status == 500
      and "log" in str(e), e)
d.api_devices = real_devices
fake.product_403, fake.me["product"] = True, "free"
d.library.read_me()
e = refused(lambda: cmd("play_context", {"context_uri": "spotify:album:x"}))
check("a bare 403 on an account without Premium says Premium", e.kind == "premium", e)
fake.product_403, fake.me["product"] = False, "premium"
d.library.read_me()
fake.mode, fake.only = (404, {"error": {"message": "Device not found"}}, {}), "/me/player"
e = refused(lambda: cmd("transfer", "phone"))
check("a transfer to a phone that is gone names the device, not this PC", e.kind == "no_player"
      and "that device" in str(e))
fake.mode, fake.only = (500, "x", {}), "/me/player/queue"
d.upcoming = (0.0, [])
q = get("/api/queue")
check("Spotify's part of the queue unreadable: ours is there, with words", q["items"] == [] and q["kind"] == "spotify"
      and "Try again" in q["error"])
fake.mode = fake.only = None
real_port, bad = PORT, free_port()
e = error_of(lambda: client.call(bad, "GET", "/api/state", timeout=3))
check("no daemon: DaemonDown in plain words, the technical text beside it", isinstance(e, client.DaemonDown) and
      str(e) == "the background player is not running" and e.refused and "Error" in e.detail, f"{e} | {e.detail}")
with socket.socket() as mute:
    mute.bind(("127.0.0.1", 0))
    mute.listen()
    e = error_of(lambda: client.call(mute.getsockname()[1], "GET", "/api/state", timeout=0.3))
check("a daemon that does not answer", str(e) == "the background player does not answer" and not e.refused, e)
old = client._error(502, b'{"error": "Spotify API 404: {\\"error\\": \\"x\\"}", "status": 404}')
check("an older daemon's raw text is not shown", old.kind == "gone" and "API" not in str(old), old)

# ---------- offline and back ----------
version = state()["version"]
fake.liked.insert(0, ("2026-02-01T00:00:00Z", raw_track("new")))
network(False)
check("offline is a state within a moment", wait_for(lambda: state()["online"] is False, 3)
      and state()["version"] > version and state()["logged_in"])
page(state=song("a", 1000))             # music from this PC: nothing else would ask Spotify now
d.library.refresh_now.set()
wait_for(lambda: d.library.failed)
e = refused(lambda: get("/api/search?q=x"))
check("...and requests say it", e.kind == "network" and e.status == 0 and str(e).startswith("No connection"), e)
before = state()["library"]["changed"]["liked"]
network(True)
check("back again, noticed also while this PC plays", wait_for(lambda: state()["online"], 3))
check("...and what the library missed is read at once", wait_for(
    lambda: state()["library"]["changed"]["liked"] == before + 1, 3) and len(get("/api/library/liked")["items"]) == 4)

# ---------- the change numbers ----------


def numbers():
    s = state()
    return s["library"]["changed"], s["library_updated"]


def refresh(force=False):
    d.library.refresh(force=force)
    return numbers()


wait_for(lambda: d.library.playlists_kept.get("p1"))
n0, u0 = numbers()
check("a refresh that finds nothing new moves nothing", refresh() == (n0, u0))
check("...neither does one that reads everything again", refresh(force=True) == (n0, u0), numbers())
fresh = library.as_track({**song("like"), "artist_links": [{"id": sid("art"), "name": "Artist"}]})
fake.liked.insert(0, ("2026-03-01T00:00:00Z", raw_track("like")))
post("/api/library/action", {"op": "save", "uri": fresh["uri"], "item": song("like")})
n1, u1 = numbers()
top = get("/api/library/liked")["items"][0]
check("a like moves Liked Songs' number alone", n1 == {**n0, "liked": n0["liked"] + 1} and u1 > u0, n1)
check("...the song from the player's state is a whole row", top["uri"] == fresh["uri"]
      and top["album"]["id"] == sid("alb")
      and top["artists"][0]["name"] == "Artist" and top["duration"] == 200_000 and "position" not in top, top)
fake.calls.clear()
check("...and the next refresh neither reads the list again nor counts it", refresh() == (n1, u1)
      and len(fake.asked("/me/tracks")) == 1, fake.asked("/me/tracks"))
fake.liked.pop(0)
post("/api/library/action", {"op": "unsave", "uri": fresh["uri"]})
n2, _ = numbers()
fake.calls.clear()
check("an unlike likewise", n2["liked"] == n1["liked"] + 1 and refresh()[0] == n2
      and len(fake.asked("/me/tracks")) == 1)
fake.mode, fake.only = (500, "", {}), "/me/library"
refused(lambda: post("/api/library/action", {"op": "save", "uri": fresh["uri"], "item": song("like")}))
fake.mode = fake.only = None
check("a like Spotify refused moves nothing", numbers()[0] == n2)

real_fetch = d.library.fetch


def slow_fetch(kind):
    items = real_fetch(kind)
    if kind == "liked":                 # a like lands while the list is being read
        d.library.set_saved(fresh["uri"], True, song("like"))
    return items


d.library.fetch = slow_fetch
d.library.refresh(force=True)
d.library.fetch = real_fetch
check("a like made while the list is read is not lost to the older answer",
      d.library.data["liked"][0]["uri"] == fresh["uri"])
d.library.refresh(force=True)
lib2 = library.Library(d.api)
check("the numbers and the lists are there after a restart", wait_for(lambda: library.Library(d.api).changed ==
                                                                      d.library.changed) and lib2.read)

# ---------- playlist edits in the kept copy ----------


def true_rows(pid):
    return [(i, t["uri"]) for i, t in enumerate(fake.lists[pid]) if t["type"] == "track"]


def kept_rows(pid):
    return [(t["pos"], t["uri"]) for t in get(f"/api/playlist/{pid}/kept").get("tracks", [])]


def right(pid):
    """The kept copy is what Spotify has, under Spotify's snapshot."""
    k = get(f"/api/playlist/{pid}/kept")
    return bool(k) and kept_rows(pid) == true_rows(pid) and k["snapshot_id"] == fake.snap[pid] \
        and k["size"] == len(fake.lists[pid]) and k["playlist"]["total"] == k["size"]


def action(op, **a):
    return post("/api/library/action", {"op": op, "id": "p1", **a})


def uris(*names):
    return [raw_track(n)["uri"] for n in names]


opened_list = get("/api/playlist/p1")
check("a song's pos is its real place, the left-out entry counted",
      [t["pos"] for t in opened_list["tracks"]] == [0, 1, 3, 4]
      and opened_list["size"] == 5, [t["pos"] for t in opened_list["tracks"]])
fake.calls.clear()
number_before = numbers()[0]["playlists"]
action("remove_items", uris=uris("b"), count=1)
check("a removal: kept copy right, one request", right("p1") and len(fake.calls) == 1, (kept_rows("p1"), fake.calls))
check("...the playlist's row and number too", numbers()[0]["playlists"] == number_before + 1
      and get("/api/library/playlists")["items"][0]["total"] == 4)
action("insert_items", uris=uris("b"), position=1)
check("...taken back, the song known from before", right("p1"), kept_rows("p1"))
action("add_items", uris=uris("e", "f"), tracks=[song("e"), song("f")])
check("songs added with their full objects", right("p1")
      and get("/api/playlist/p1/kept")["tracks"][-1]["name"] == "Song f")
action("add_items", uris=uris("L0"))
check("songs this app knows from Liked Songs need no objects", right("p1"))
action("insert_item", uri=uris("a")[0], positions=[2, 5])
check("copies put in at several places", right("p1"), (kept_rows("p1"), true_rows("p1")))
action("remove_items", uris=uris("a", "L0"))
check("every copy of several songs taken out", right("p1"))
action("move_item", **{"from": 0, "to": 3})
check("one song moved", right("p1"), (kept_rows("p1"), true_rows("p1")))
action("rename_playlist", name="New name")
check("a new name keeps the songs", right("p1") and get("/api/playlist/p1/kept")["playlist"]["name"] == "New name"
      and get("/api/library/playlists")["items"][0]["name"] == "New name")
action("describe_playlist", description='rain & "tea" <3')
check("a description goes out as typed, is held as Spotify sends it, and the name stays",
      get("/api/library/playlists")["items"][0]["description"] == fake.about["p1"] == "rain &amp; &quot;tea&quot; &lt;3"
      and get("/api/playlist/p1/kept")["playlist"]["description"] == fake.about["p1"] and fake.names["p1"] == "New name" and right("p1"))
# ---------- quick skips on shuffle ----------
def on(i, n=2):
    """The player reports the i-th song of the line; it knows the next two."""
    t = lambda k: {"uri": f"spotify:track:L{k}", "id": f"L{k}", "name": f"L{k}", "artists": [], "album": {}, "duration": 200000}  # noqa: E731
    with d.lock:
        d.page = {**d.page, "state": {**t(i), "position": 10, "paused": False, "shuffle": True, "repeat_mode": 0,
                                      "context_uri": "spotify:user:me:collection", "next": [t(i + 1), t(i + 2)][:n], "prev": []}}
        d.page_ts = time.time()


def player(lose=()):
    """Takes the steps as the real one does; lose: which of them it drops."""
    at, count, mine = [0], [0], over

    def run():
        while not mine.is_set():
            with d.cmd_cond:
                got = [c for c in d.commands if c["name"] == "next"]
                d.commands[:] = [c for c in d.commands if c["name"] != "next"]
            for _ in got:
                times.append(time.monotonic())
                count[0] += 1
                if count[0] not in lose:
                    at[0] += 1
                    threading.Timer(0.15, on, [at[0]]).start()
            time.sleep(0.01)
    threading.Thread(target=run, daemon=True).start()
    return at


kept_page, kept_api = dict(d.page), d.play_context
jumped = []
d.play_context = lambda a: jumped.append(a)
for lose in ((), (2, 4)):
    over, times = threading.Event(), []
    d.steps.end()
    d.commands[:] = []
    on(0)
    d.upcoming = (time.time(), [{"uri": f"spotify:track:L{k}"} for k in range(1, 12)])
    at = player(lose)
    d.api_cmd({"name": "next"})
    d.api_cmd({"name": "skip_to", "arg": {"uri": "spotify:track:L7"}})     # answered at once, walked meanwhile
    end = time.monotonic() + 12
    while d.steps.walk is not None and time.monotonic() < end:
        time.sleep(0.05)
    time.sleep(0.3)
    check(f"shuffled, a jump ahead is made of real steps, none too fast{' (some are lost)' if lose else ''}",
          at[0] == 7 and not jumped and min(b - a for a, b in zip(times, times[1:])) > 0.29, (at, jumped, len(times)))
    over.set()
over, times = threading.Event(), []
d.steps.end()
on(0)
at = player()
t = threading.Thread(target=d.api_cmd, args=({"name": "skip_to", "arg": {"uri": "spotify:track:L9"}},))
t.start()
time.sleep(0.6)
d.api_cmd({"name": "play_context", "arg": {"context_uri": "spotify:playlist:p1"}})
t.join(5)
time.sleep(0.4)
check("something else is asked for on the way: the steps end", at[0] < 6 and jumped == [{"context_uri": "spotify:playlist:p1"}], (at, jumped))
over.set()
jumped.clear()
d.steps.end()
on(0)
d.api_cmd({"name": "skip_to", "arg": {"uri": "spotify:track:elsewhere"}})
check("a song not known ahead: as before", jumped and jumped[0]["offset_uri"] == "spotify:track:elsewhere", jumped)
d.play_context, d.page, d.commands[:] = kept_api, kept_page, []

# ---------- podcasts and audiobooks ----------
fake.calls.clear()
found = [get("/api/shows?type=show")["items"], get("/api/shows?type=audiobook")["items"]]
check("the saved podcasts and audiobooks, by whom, empty entries left out", [[(s["name"], s["type"], s["artists"][0]["name"],
      s["total_tracks"]) for s in f] for f in found] == [[("A Show", "show", "A Studio", 120)], [("A Book", "audiobook", "Ann, Ben", 2)]], found)
get("/api/shows?type=show")
check("asked for when they are wanted, and not again at once", [c.split("?")[0] for c in fake.calls] == ["GET /me/shows", "GET /me/audiobooks"], fake.calls)
one = get("/api/show/sh1?type=show")
part = one["tracks"][1]
check("a podcast with its first episodes, those that cannot play left out", len(one["tracks"]) == 48 and one["total"] == 120 and one["more"]
      and part["uri"] == "spotify:episode:e1" and part["album"]["name"] == "A Show" and part["done"] and part["played"] == 5, part)
last = get("/api/show/sh1?type=show&offset=100")
check("...and its last ones", len(last["tracks"]) == 20 and not last["more"] and last["tracks"][-1]["name"] == "Episode 119")
check("an audiobook with its chapters", [t["name"] for t in get("/api/show/bk1?type=audiobook")["tracks"]] == ["One"])
check("both can be searched for", [get(f"/api/search?q=x&type={k}")["items"][0]["name"] for k in ("show", "audiobook")] == ["A Show", "A Book"])
for bad in ("/api/shows?type=radio", "/api/show/..%2Fme?type=show", "/api/show/a%2Fb?type=show", "/api/show/sh1?type=x"):
    try:
        get(bad)
        check(f"refused: {bad}", False)
    except client.DaemonError as e:
        check(f"refused: {bad}", e.status in (400, 404), e)
fake.played.clear()
d.play_context({"context_uri": "spotify:show:sh1", "offset_uri": "spotify:episode:e7"})
check("an episode plays inside its podcast", fake.played and fake.played[-1][2] == {"context_uri": "spotify:show:sh1",
      "offset": {"uri": "spotify:episode:e7"}}, fake.played)
fake.names["p1"], fake.about["p1"] = "Phone name", "from the phone"
d.library.told.clear()                          # (our own words stand for half a minute)
get("/api/playlist/p1")
now = get("/api/library/playlists")["items"][0]
check("renamed on the phone: opening it tells the library too", (now["name"], now["description"]) == ("Phone name", "from the phone"), now)
_get = d.library.api.get


def slow(path, *a, **k):
    """The answer was on its way when the new description was given."""
    answer = _get(path, *a, **k)
    if path == "/playlists/p1":
        d.library.api.get = _get
        action("describe_playlist", description="newer")
    return answer


fake.names["p1"] = "Phone name 2"
d.library.told.clear()
get("/api/playlist/p1")
check("...and its kept copy", get("/api/playlist/p1/kept")["playlist"]["name"] == "Phone name 2")
action("rename_playlist", name="Ours")
fake.names["p1"] = "Phone name 2"               # Spotify still answers as before
check("an answer that lags behind a new name does not bring the old one back", get("/api/playlist/p1")["playlist"]["name"] == "Ours"
      and get("/api/library/playlists")["items"][0]["name"] == "Ours")
d.library.refresh()
check("...nor does the list of all playlists", get("/api/library/playlists")["items"][0]["name"] == "Ours")
_put = d.library.api.put


def refuse_name(path, *a, **k):
    """Spotify refuses, after a page was read in the meantime."""
    told.append(d.library.playlist("p1")["playlist"]["name"])
    raise webapi.WebAPIError(403, "no")


told = []
d.library.api.put = refuse_name
try:
    d.library.rename_playlist("p1", "Refused")
except webapi.WebAPIError:
    told.append("said")
d.library.api.put = _put
check("a refused name is gone from everywhere", told == ["Refused", "said"] and get("/api/playlist/p1")["playlist"]["name"] == "Ours"
      and get("/api/playlist/p1/kept")["playlist"]["name"] == "Ours" and get("/api/library/playlists")["items"][0]["name"] == "Ours", told)
d.library.told["p1"] = d.library.told["p1"][0], 0
check("...later Spotify's word counts again", get("/api/playlist/p1")["playlist"]["name"] == "Phone name 2"
      and get("/api/library/playlists")["items"][0]["name"] == "Phone name 2")
d.library.api.get = slow
check("an answer from before a change does not bring the old words back",
      get("/api/playlist/p1")["playlist"]["description"] == "newer"
      and get("/api/library/playlists")["items"][0]["description"] == "newer")
fake.calls.clear()
back = get("/api/playlist/p1")
check("opened again after all that: one request, no songs read", fake.calls == ["GET /playlists/p1"]
      and [(t["pos"], t["uri"]) for t in back["tracks"]] == true_rows("p1"), fake.calls)
number_before = numbers()[0]["playlists"]
d.library.refresh()
check("...and the next refresh sees nothing new", numbers()[0]["playlists"] == number_before)

wrong, reads, tried = [], 0, 0
for names in (["a", "b", "c", "d"], ["a", None, "b", "c", None]):
    size = len(names)
    for start in range(size):
        for length in range(1, size - start + 1):
            for before in range(size + 1):
                fake.new_list("p1", names)
                fake.snap["p1"] = f"p1-{1000 + tried * 10}"
                get("/api/playlist/p1")
                fake.calls.clear()
                action("move_range", start=start, length=length, before=before)
                tried += 1
                reads += len([c for c in fake.asked("/items") if c.startswith("GET")])
                if not right("p1"):
                    wrong.append((names, start, length, before, kept_rows("p1"), true_rows("p1")))
check(f"move_range for every start, length and place ({tried} moves)", not wrong and tried > 100, wrong[:2])
check("...without reading the songs again", reads == 0, reads)
e = refused(lambda: action("move_range", start=0, length=9, before=0))
check("a move past the end is refused and the kept copy stays", e.status == 400 and right("p1"), e)

fake.lists["p1"].insert(0, raw_track("phone"))          # changed on the phone; the copy here is old
fake.bump("p1")
d.library.sure_at.clear()
action("remove_items", uris=uris("a"))
check("a copy that was not the state before the change is forgotten", get("/api/playlist/p1/kept") == {})
check("...and the next open reads the truth", len(get("/api/playlist/p1")["tracks"]) == len(true_rows("p1"))
      and right("p1"))
action("add_items", uris=uris("unknown"))
check("a song nobody can name: forgotten too, not guessed", get("/api/playlist/p1/kept") == {})
get("/api/playlist/p1")
fake.mode, fake.only = "reset", "/items"
refused(lambda: action("remove_items", uris=uris("b")))
fake.mode = fake.only = None
check("a change that may or may not have arrived: forgotten", get("/api/playlist/p1/kept") == {})
get("/api/playlist/p1")
stale = fake.snap["p1"]
action("add_items", uris=uris("g"), tracks=[song("g")])
real_head = fake.head
fake.head = lambda pid: {**real_head(pid), "snapshot_id": stale}        # Spotify's answer lags behind the change
fake.calls.clear()
lagging = get("/api/playlist/p1")
check("Spotify still naming the state before our change: the kept copy counts",
      [t["uri"] for t in lagging["tracks"]][-1]
      == uris("g")[0] and len(fake.calls) == 1)
number_before = numbers()[0]["playlists"]
d.library.refresh()
check("...in the list of playlists too", numbers()[0]["playlists"] == number_before)
fake.head = real_head
fake.new_list("made", [])
real_answer = fake.answer
fake.answer = lambda m, p, q, b: (201, fake.head("made")) if (m, p) == ("POST", "/me/playlists") else real_answer(m, p,
      q, b)
post("/api/library/action", {"op": "create_playlist", "name": "made"})
fake.answer = real_answer
fake.calls.clear()
post("/api/library/action", {"op": "add_items", "id": "made", "uris": uris("a"), "tracks": [song("a")]})
check("a new playlist takes its first songs without a read", right("made") and len(fake.calls) == 1, fake.calls)

d.library.playlists_file.write()
config.PLAYLISTS_CACHE.write_text(json.dumps({
    "whole": {"playlist": {"total": 2}, "readable": True, "snapshot_id": "s", "tracks": [{"uri": "u1"}, {"uri": "u2"}]},
    "holes": {"playlist": {"total": 3}, "readable": True, "snapshot_id": "s",
          "tracks": [{"uri": "u1"}, {"uri": "u2"}]}}))
lib2 = library.Library(d.api)
check("copies from before pos: numbered when whole, read again when not", list(lib2.playlists_kept) == ["whole"]
      and [t["pos"] for t in lib2.playlists_kept["whole"]["tracks"]] == [0, 1])

# ---------- edits that do not go by the book ----------
fake.new_list("p1", ["a", "b", "c"])
fake.snap["p1"] = "p1-900000"
get("/api/playlist/p1")
for odd in ([{"uri": uris("z")[0], "album": "x", "name": "n"}], [5, None], "text", [{"uri": uris("z")[0],
            "name": "n", "artists": [None]}]):
    n = len(fake.lists["p1"])
    e = error_of(lambda: action("add_items", uris=uris("z"), tracks=odd))
    check(f"odd full objects ({str(odd)[:18]}...): the change counts, once", e is None
          and len(fake.lists["p1"]) == n + 1, repr(e))
get("/api/playlist/p1")
fake.lists["p1"].append(raw_track("phone"))             # from the phone, seconds after this app was sure of its copy
fake.bump("p1")
action("remove_items", uris=uris("a"))
got = get("/api/playlist/p1")
check("a song added on the phone just before our own change is not lost", [(t["pos"], t["uri"]) for t in got["tracks"]]
      == true_rows("p1"), (len(got["tracks"]), len(true_rows("p1"))))
fake.calls.clear()
get("/api/playlist/p1")
check("...and the list is read again once, not every time", len(fake.calls) == 1, fake.calls)
version = state()["version"]
heard = threading.Thread(target=lambda: got.update(at=(client.call(
    PORT, "GET", f"/api/events?since={version}&wait=5", timeout=9), time.time())[1]), daemon=True)
heard.start()
time.sleep(0.15)
t0 = time.time()
action("add_items", uris=uris("a"), tracks=[song("a")])
heard.join()
check("the other windows hear of our own change at once", got["at"] - t0 < 0.15, f"{(got['at'] - t0) * 1000:.0f} ms")
for body in ({"op": "add"}, {"op": "add", "track": "x"}, {"op": "add", "track": None}, {"op": "play_next", "track": 5},
             {"op": "add", "track": {"name": "no uri"}}, {"op": "take_out", "uris": 5}, {"op": "insert", "index": 0,
             "tracks": 5}, {"op": "move", "from": None, "to": 1}, {"op": "remove", "index": 99}):
    e = refused(lambda: post("/api/queue/action", body))
    check(f"queue {str(body)[7:50]}: refused in words", e.kind == "bad_request" and e.status == 400, e)
check("...and nothing odd is in the queue or stops the state", error_of(state) is None
      and get("/api/queue")["items"] == [])
for name, arg in (("play_context", "x"), ("play_context", {}), ("play_context", {"uris": 5}), ("skip_to", "x"),
                  ("play_context", {"uris": [None, 5]}), ("seek", None), ("play_context", {"uris": ["spotify:track:" +
                  sid("a")], "offset": "x"}), (5, None), (["x"], None)):
    e = refused(lambda: cmd(name, arg))
    check(f"command {name} {str(arg)[:30]}: no fault of ours", e.kind in ("bad_request", "refused"), e)
for op in ({"op": "save"}, {"op": "save", "uri": 5}, {"op": "save", "uri": "spotify"}, {"op": "move_range", "id": "p1"},
           {"op": "remove_playlist", "playlist": "x"}, {"op": "add_items", "id": "p1", "uris": 5},
           {"op": "save", "uri": uris("a")[0], "item": {"uri": uris("a")[0], "album": 5, "artists": 7}}):
    e = error_of(lambda: post("/api/library/action", op))
    check(f"library {str(op)[7:55]}: no fault of ours", e is None or e.kind == "bad_request", e)
d.library.refresh(force=True)

# ---------- one operation per change, asked by name ----------
fake.new_list("p1", ["a", "b", "a", "c"])
fake.snap["p1"] = "p1-940000"
get("/api/playlist/p1")
first = action("take_rows", rows=[{"uri": uris("a")[0], "pos": 2}], change="one", snapshot=fake.snap["p1"])
check("take_rows: exactly that copy, told by song and place", [u for _p, u in true_rows("p1")] == uris("a", "b", "c")
      and right("p1") and [(x["uri"], x["pos"]) for x in first["taken"]] == [(uris("a")[0], 2)], (true_rows("p1"), first))
n = len(fake.calls)
check("...asked again under the same name: the same answer, and Spotify is not asked", action(
    "take_rows", rows=[{"uri": uris("a")[0], "pos": 2}], change="one") == first and len(fake.calls) == n)
back = action("put_rows", rows=[{"pos": x["pos"], "track": x["track"]} for x in first["taken"]])
check("put_rows: back in its place", [u for _p, u in true_rows("p1")] == uris("a", "b", "a", "c") and right("p1"), back)
e = refused(lambda: action("take_rows", rows=[{"uri": uris("nowhere")[0], "pos": 1}]))
check("a row that is not there: kind changed, in words", e.kind == "changed" and "look once more" in str(e), e)
e = refused(lambda: action("add_rows", tracks=[song("d")], before={"pos": 1, "uri": uris("gone")[0], "after": uris("gone")[0]}))
check("...a place that is gone too", e.kind == "changed" and right("p1"), e)
got = action("move_rows", rows=[{"uri": uris("c")[0], "pos": 3}], before={"pos": 0, "uri": uris("a")[0]})
check("move_rows says from where to where", got["moved"] == [{"uri": uris("c")[0], "from": 3, "to": 0}] and right("p1"), got)
for body in ({"op": "take_rows", "id": "p1"}, {"op": "take_rows", "id": "p1", "rows": [5]}, {"op": "put_rows", "id": "p1",
             "rows": [{"pos": 1}]}, {"op": "move_rows", "id": "p1", "rows": [{"uri": "x", "pos": 0}]},
             {"op": "add_rows", "id": "p1", "tracks": [{"uri": "x"}]}, {"op": "save", "uris": ["x"]},
             {"op": "make_playlist"}):
    e = refused(lambda: post("/api/library/action", body))
    check(f"library {str(body)[7:58]}: refused in words", e.kind == "bad_request", e)
fake.delay = 0.6
slow_one = threading.Thread(target=lambda: action("add_rows", tracks=[song("d")], change="slow one"))
slow_one.start()
time.sleep(0.1)
t0 = time.time()
post("/api/library/action", {"op": "save", "uri": uris("b")[0], "item": song("b"), "change": "a like"})
took = time.time() - t0
twice = action("add_rows", tracks=[song("d")], change="slow one")
slow_one.join()
fake.delay = 0.0
check("a like does not wait for a playlist that is being changed", took < 1.0, f"{took:.1f} s")
check("...and that change asked for again meanwhile waits for the first: one song", len(twice["added"]) == 1
      and [u for _p, u in true_rows("p1")].count(uris("d")[0]) == 1 and right("p1"), true_rows("p1"))
post("/api/library/action", {"op": "unsave", "uri": uris("b")[0]})
got = post("/api/queue/action", {"op": "put_in", "tracks": [song("q1"), song("q2")], "change": "queue one"})
again = post("/api/queue/action", {"op": "put_in", "tracks": [song("q1"), song("q2")], "change": "queue one"})
mine = get("/api/queue/mine")
check("a change to the queue asked twice under one name is made once", got == again and len(mine["items"]) == 2, mine)
fake.calls.clear()
get("/api/queue/mine")
e = refused(lambda: post("/api/queue/action", {"op": "remove", "index": 0, "uri": uris("zz")[0]}))
check("the queue's own part asks Spotify nothing; a song that is not waiting is said to be gone", not fake.calls
      and e.kind == "changed" and "has played" in str(e), (fake.calls, e))
post("/api/queue/action", {"op": "clear"})

# ---------- who may send what ----------


def raw_request(headers, body=b"", path="/bridge/log"):
    """(status, seconds) of a POST with exactly these headers."""
    with socket.create_connection(("127.0.0.1", PORT), timeout=8) as c:
        t = time.time()
        lines_ = [f"POST {path} HTTP/1.1", f"Host: 127.0.0.1:{PORT}", *(f"{k}: {v}" for k, v in headers.items())]
        c.sendall("\r\n".join(lines_).encode("latin-1") + b"\r\n\r\n" + body)
        got = c.recv(200)
        return int(got.split()[1]) if got else None, time.time() - t


real_handle, handled = d.handle, []
d.handle = lambda *a: (handled.append(len(a[3])), real_handle(*a))[1]
st, took = raw_request({"Origin": "https://evil.example", "Content-Length": 300_000_000}, b"x" * 1000)
check("#12 a website's 300 MB: refused before they are read", st == 403 and not handled and took < 5, (st, handled, took))
check("...a key with odd letters is a wrong key, not a fault", raw_request(
    {client.KEY_HEADER: "k\xe9y", "Content-Length": 2}, b"{}", "/api/cmd")[0] == 403)
key = {client.KEY_HEADER: d.api_key}
check("...a length that is none: refused, from us too", [raw_request({**key, "Content-Length": n}, b"", "/api/cmd")[0]
                                                         for n in ("-5", "x", "9" * 30)] == [400] * 3)
check("...and more than any request needs", raw_request({**key, "Content-Length": 9_000_000}, b"", "/api/cmd")[0] == 413
      and not handled)
d.handle = real_handle
client._key = "an old one"
check("a window with the key from before a restart still learns the new one, also with a large request", error_of(
    lambda: post("/api/library/action", {"op": "nothing", "fill": "x" * 400_000})).kind == "bad_request"
      and client._key == d.api_key)

# ---------- many hands at once ----------
fake.new_list("p1", [f"s{i}" for i in range(12)])
fake.snap["p1"] = "p1-950000"
get("/api/playlist/p1")
faults = []


def hand(n):
    def turn(i):
        if n == 0:
            action("add_items", uris=uris(f"h{i}"), tracks=[song(f"h{i}")])
        elif n == 1:
            action("move_range", start=i % 5, length=2, before=8)
        elif n == 2:
            action("remove_items", uris=uris(f"s{i}"), count=1)
        elif n == 3:
            get("/api/playlist/p1")
        elif n == 4:
            d.library.refresh(force=True)
        else:
            post("/api/library/action", {"op": "save" if i % 2 else "unsave", "uri": uris("hand")[0],
                                         "item": song("hand")})
    for i in range(8):
        e = error_of(lambda: turn(i))
        if e:
            faults.append((n, i, repr(e)))


ts = [threading.Thread(target=hand, args=(n,)) for n in range(6)]
[t.start() for t in ts], [t.join() for t in ts]
got = get("/api/playlist/p1")
check("adding, moving, removing, reading and liking all at once: no fault", not faults, faults[:2])
check("...and the songs are what Spotify has", [(t["pos"], t["uri"]) for t in got["tracks"]] == true_rows("p1")
      and right("p1"), (len(got["tracks"]), len(true_rows("p1"))))
post("/api/library/action", {"op": "unsave", "uri": uris("hand")[0]})
d.library.refresh(force=True)

# ---------- albums and artists kept ----------
A, R = sid("alb"), sid("art")
check("an album never opened has no kept copy", get(f"/api/album/{A}/kept") == {}
      and get(f"/api/artist/{R}/kept") == {})
album = get(f"/api/album/{A}")
fake.calls.clear()
kept = get(f"/api/album/{A}/kept")
check("an album opened before is there without asking", kept == {**album, "kept": True} and not fake.calls)
songs = get(f"/api/artist/{R}?part=songs")
check("an artist's songs on their own", len(songs["tracks"]) == 2 and "albums" not in songs and
      songs["artist"]["name"] == "Artist" and get(f"/api/artist/{R}/kept")["parts"] == ["songs"], songs.keys())
fake.calls.clear()
rel = get(f"/api/artist/{R}?part=releases")
check("...and the releases, the artist not asked for twice", len(rel["albums"]) == 1 and "tracks" not in rel
      and len(fake.calls) == 1, fake.calls)
whole = get(f"/api/artist/{R}")
check("without part: the whole page as before",
      set(whole) == {"artist", "albums", "albums_total", "albums_offset", "tracks",
                                                               "albums_limited"} and whole["tracks"]
                                                                     and whole["albums"])
kept = get(f"/api/artist/{R}/kept")
check("both halves are kept", kept["parts"] == ["songs", "releases"] and kept["tracks"] == whole["tracks"]
      and kept["albums"] == whole["albums"] and kept["kept"])
fake.mode, fake.only = (429, "", {"Retry-After": "900"}), "/albums"
rel = get(f"/api/artist/{R}?part=releases")
check("releases limited: those of the last visit, and it says so", rel["albums"] == whole["albums"]
      and 890 <= rel["albums_limited"] <= 900, rel["albums_limited"])
fake.mode = fake.only = None
d.api.blocked.clear()
d.library.releases_paused_until = 0
e = refused(lambda: get(f"/api/artist/{R}?part=hats"))
check("an unknown half is a bad request", e.kind == "bad_request")
for i in range(library.KEPT_MAX + 5):
    d.library._keep(d.library.albums_kept, f"x{i}", {"album": {}, "tracks": []}, d.library.albums_file,
                    d.library.account)
check("at most 200 are kept, the latest", len(d.library.albums_kept) == library.KEPT_MAX
      and "x4" not in d.library.albums_kept
      and "x204" in d.library.albums_kept)
folder = config.LIBRARY_CACHE.parent
check("...on disk too", wait_for(lambda: (folder / "albums.json").exists() and (folder / "artists.json").exists(), 3)
      and wait_for(lambda: len(library.Library(d.api).albums_kept) == library.KEPT_MAX, 3))

# ---------- trouble from the player page ----------
page(state=None, troubles=[{"n": 1, "kind": "account",
      "message": "This functionality is restricted to premium users only"},
                           {"n": 2, "kind": "not_ready", "message": "offline"}], ready=False, device_id=None)
t = state()["trouble"]
check("the SDK's account error reaches the state, not hidden by what follows", t["kind"] == "account"
      and "Premium" in t["text"] and "restricted" not in t["text"], t)
v = state()["version"]
page()
page()
check("the same report again is not news", state()["trouble"] == t and state()["version"] == v)
page(ready=True, device_id="dev", state=song("a", 1000))
page(state=song("a", 1500))
check("a song that has only begun does not end it", state()["trouble"] == t)
page(state=song("a", 3000))
check("a song that plays does", state()["trouble"] is None and state()["version"] > v)
page(state=song("a", 3000, paused=True),
      troubles=[{"n": 3, "kind": "playback", "message": "Failed to perform playback"}])
check("a song that could not play", state()["trouble"]["kind"] == "playback"
      and "could not play" in state()["trouble"]["text"])
cmd("play_context", {"context_uri": "spotify:album:x"})
check("...until music is asked for again", state()["trouble"] is None)
page(troubles=[{"n": 4, "kind": "not_ready", "message": ""}], ready=False, device_id=None, state=None)
check("the player gone offline", state()["trouble"]["kind"] == "not_ready")
page(ready=True, device_id="dev")
check("...and back", state()["trouble"] is None)
page(page_id="p2", troubles=[{"n": 1, "kind": "autoplay", "message": ""}, {"n": 2, "kind": "dance"}, "junk"])
check("a page loaded again counts anew; what is unknown is ignored", state()["trouble"]["kind"] == "autoplay")
with d.cmd_cond:
    d.commands.clear()
check("retry_player leaves a player that is ready alone", cmd("retry_player") == {"done": "retry_player"}
      and not d.commands and d.player_ready() and state()["trouble"] is None)
page(page_id="p2", ready=False, device_id=None, troubles=[])
check("...and loads the page of one that is not again", cmd("retry_player") == {"done": "retry_player"}
      and d.commands == [{"name": "reload", "arg": None}])
page(page_id="p2", ready=True, device_id="dev", troubles=[])
check("...whose last reports do not count: nothing is played on a page that is leaving", not d.player_ready())
page(page_id="p3", ready=True, device_id="dev", troubles=[])
check("...until the new one is there", d.player_ready())
d.commands.clear()

# ---------- a play before the player is ready ----------
page(ready=False, device_id=None, state=None)
d.remote = None
fake.played.clear()
t0 = time.time()
r = cmd("play_context", {"context_uri": "spotify:album:first"})
r2 = cmd("play_context", {"context_uri": "spotify:album:second"})
r3 = cmd("toggle")
took = time.time() - t0
check("a play while the player gets ready waits, and says so at once",
      r == r2 == {"queued": "play_context", "waiting": True}
      and r3 == {"queued": "toggle", "waiting": True} and took < 0.5, f"{took:.2f} s")
time.sleep(0.3)
check("...nothing is sent to Spotify meanwhile", fake.played == [], fake.played)
t0 = time.time()
page(ready=True, device_id="dev9")
check("the player ready: the last chosen song starts at once, on this PC", wait_for(lambda: fake.played, 2) and
      [(q.get("device_id"), b["context_uri"]) for _, q, b in fake.played] == [("dev9", "spotify:album:second")]
      and time.time() - t0 < 0.5, fake.played)
time.sleep(0.3)
check("...and only that one", len(fake.played) == 1)
page(ready=False, device_id=None)
fake.played.clear()
cmd("play_context", {"context_uri": "spotify:album:x"})
check("pause takes a waiting play back", cmd("pause") == {"done": "pause"} and d.waiting_play is None)
page(ready=True, device_id="dev")
time.sleep(0.2)
check("...it does not start after all", not fake.played, fake.played)
page(ready=False, device_id=None)
dmod.PLAY_WAIT = 0.4
cmd("play")
check("not ready in time: the state says so", wait_for(lambda: (state()["trouble"] or {}).get("kind") == "not_ready", 2)
      and "Press play again" in state()["trouble"]["text"], state()["trouble"])
dmod.PLAY_WAIT = 15.0
fake.mode, fake.only = (403, {"error": {"message": "Premium required"}}, {}), "/me/player/play"
cmd("play_context", {"context_uri": "spotify:album:x"})
page(ready=True, device_id="dev")
check("a waiting play Spotify then refuses: the state says why", wait_for(
    lambda: (state()["trouble"] or {}).get("kind") == "account", 2), state()["trouble"])
fake.mode = fake.only = None
d.clear_trouble(*dmod.PLAYER_TROUBLE)
fake.active = False
page(state=song("a", 5000, paused=True))
fake.played.clear()
cmd("play_context", {"context_uri": "spotify:album:x"})
check("no active device: tried again on this PC, as before", [q.get("device_id") for _, q, _ in fake.played] == ["dev"],
      fake.played)
fake.active = True

fake.played.clear()
many = [raw_track(f"m{i}")["uri"] for i in range(250)]
r = cmd("play_context", {"uris": many, "offset": 120})
sent_uris, sent_at = fake.played[0][2]["uris"], fake.played[0][2]["offset"]["position"]
check("#25 a list of 250: 100 go out, the chosen song among them, and the answer says so",
      (r["played"], r["of"], len(sent_uris)) == (100, 250, 100) and sent_uris[sent_at] == many[120], r)
r = cmd("play_context", {"context_uri": "spotify:album:x"})
check("...an album says nothing of the kind: Spotify plays it whole", r == {"done": "play_context"}, r)

# ---------- many plays at the same moment, before the player is ready ----------
real_clear = d.clear_trouble
d.clear_trouble = lambda *a, **k: (time.sleep(0.01), real_clear(*a, **k))       # the gap in which another one comes in
wrong = 0
for turn in range(6):
    page(ready=False, device_id=None, state=None)
    d.remote = None
    fake.played.clear()
    ts = [threading.Thread(target=lambda i=i: d.api_cmd({"name": "play_context",
                                                         "arg": {"context_uri": f"spotify:album:n{i}"}}))
          for i in range(8)]
    [t.start() for t in ts], [t.join() for t in ts]
    page(ready=True, device_id="dev")
    wait_for(lambda: fake.played, 1)
    time.sleep(0.1)
    wrong += len([p for p in fake.played if p[0] == "/me/player/play"]) != 1
d.clear_trouble = real_clear
check("8 plays in the same instant: exactly one starts, every time", not wrong, f"{wrong} of 6 wrong")
page(ready=False, device_id=None, state=None)
fake.played.clear()
e = refused(lambda: cmd("play_context", "nonsense"))
check("a play that makes no sense is refused at once, not after the wait", e.kind == "bad_request"
      and d.waiting_play is None, e)
page(ready=True, device_id="dev")
d.clear_trouble(*dmod.PLAYER_TROUBLE)

# ---------- 20 windows while Spotify is slow ----------
page(state=song("a", 100_000))
d.queue.add(library.as_track(song("queued")))
version = state()["version"]
fake.delay = 3.0
slow = [threading.Thread(target=lambda i=i: error_of(lambda: get(f"/api/search?q=x{i}")), daemon=True)
      for i in range(6)]
[t.start() for t in slow]
threading.Thread(target=lambda: page(state=song("a", 190_000)),
      daemon=True).start()     # hands the queued song over: 3 s
time.sleep(0.4)
version = state()["version"]
heard_at = []


def window():
    since, s = version, None
    while not s or not s["now"]["paused"]:      # as a window does: ask again after every answer
        s = client.call(PORT, "GET", f"/api/events?since={since}&wait=10", timeout=15)
        since = s["version"]
    heard_at.append(time.time())


windows = [threading.Thread(target=window, daemon=True) for _ in range(20)]
[t.start() for t in windows]
time.sleep(0.4)
t0 = time.time()
page(state=song("a", 190_500, paused=True))
[t.join(5) for t in windows]
late = max(heard_at) - t0 if heard_at else 99
check("20 windows hear a pause at once while Spotify takes 3 s", len(heard_at) == 20 and late < 0.6,
      f"{len(heard_at)} heard, the last after {late * 1000:.0f} ms")
t0 = time.time()
state()
check("...and the state itself is not held up", time.time() - t0 < 0.2, f"{(time.time() - t0) * 1000:.0f} ms")
fake.delay = 0.0
[t.join(5) for t in slow]
check("the queued song was handed over once", wait_for(lambda: d.queue.snapshot()["handed_over"], 4)
      and len([p for p, *_ in fake.played if p == "/me/player/queue"]) == 1 and d.queue.snapshot()["items"] == [])

# ---------- a login taken back while the daemon runs ----------
page(state=None)
version = state()["version"]
fake.refresh_answer = (400, {"error": "invalid_grant"})
d.tokens._tokens["expires_at"] = 0
check("a revoked login is noticed by itself", wait_for(lambda: not state()["logged_in"], 3)
      and state()["login_error"] == "Spotify wants you to log in again."
      and wait_for(lambda: state()["version"] > version, 1), state()["login_error"])
e = refused(lambda: get("/api/search?q=x"))
check("...requests say the same", e.kind == "login" and str(e) == "Spotify wants you to log in again.", e)
check("...and the login did not open by itself", len(opened) == 4, len(opened))
fake.refresh_answer = None
login = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
callback(f"code=c&state={login}")
s = state()
check("logged in again: everything back", s["logged_in"] and s["login_error"] is None
      and time.time() - s["login_at"] < 5)
check("...the player page asks for the new login", {"name": "reload", "arg": None} in d.commands)
wait_for(lambda: d.library.me and not d.library.refreshing)

# ---------- another account, and logging out ----------
d.library.playlists_file.now()
d.library.artists_file.now()
fake.new_list("private", ["secret"])
real_answer, slow_read, hold = fake.answer, threading.Event(), threading.Event()


def held_back(method, path, q, body):
    out = real_answer(method, path, q, body)
    if path == "/playlists/private/items":
        slow_read.set()
        hold.wait(8)                    # the last account's list is still on its way when the other one is known
    return out


fake.answer = held_back
late_list = threading.Thread(target=lambda: error_of(lambda: d.library.read_playlist("private", fake.head("private"))),
                             daemon=True)
late_list.start()
slow_read.wait(3)
old_files = [p for p in (config.PLAYLISTS_CACHE, folder / "artists.json") if p.exists()]
fake.me = {"id": "you", "display_name": "", "product": "premium"}
fake.liked = fake.liked[:1]
fake.lists.pop("private")
login = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
callback(f"code=c&state={login}")
check("another account: its own library, nothing of the last one's", wait_for(
    lambda: len(get("/api/library/liked")["items"]) == 1 and (state()["user"] or {}).get("name") == "you", 4)
    and not d.library.albums_kept, state()["user"])
hold.set()
late_list.join(5)
fake.answer = real_answer
texts = [p.read_text(encoding="utf-8") for p in (config.PLAYLISTS_CACHE, folder / "artists.json") if p.exists()]
check("#11 ...nor on disk, and not from a read that was still on its way", old_files and "private" not in
      d.library.playlists_kept and not any("Song a" in x or "secret" in x for x in texts)
      and library.Library(d.api).kept_playlist("private") == {}, (old_files, d.library.playlists_kept.keys()))
page(state=song("a", 1000))
d.commands.clear()
d.library.library_file.now()
fake.delay = 0.5
late_read = threading.Thread(target=lambda: error_of(lambda: get(f"/api/album/{A}")), daemon=True)
late_read.start()
time.sleep(0.1)


def obey():                             # the page: pauses when it is told to
    if wait_for(lambda: any(c["name"] == "pause" for c in d.commands), 2):
        page(state=song("a", 1200, paused=True))


threading.Thread(target=obey, daemon=True).start()
check("logging out", post("/api/logout") == {"done": True})
names = [c["name"] for c in d.commands]
late_read.join()
fake.delay = 0.0
time.sleep(0.5)
s = state()
check("...the music stops first, then the player page starts afresh", names == ["pause", "reload"], names)
check("...nobody is logged in, nothing is left to see", not s["logged_in"] and s["user"] is None
      and s["login_error"] is None
      and not s["library"]["read"] and get("/api/library/liked")["items"] == [])
left = [p.name for p in (config.TOKEN_FILE, config.LIBRARY_CACHE, config.PLAYLISTS_CACHE, config.RELEASES_CACHE,
                         folder / "albums.json", folder / "artists.json") if p.exists()]
check("...no login or account data on disk", not left, left)
check("...an answer that was still on its way is not kept", get(f"/api/album/{A}/kept") == {})
check("...the play log, the queue and the settings stay", config.PLAYS_DB.exists() and config.QUEUE_FILE.exists()
      and config.load()["client_id"] == "cid")
conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
conn.request("POST", "/api/logout", b"{}", {"Origin": "https://evil.example", "Content-Type": "text/plain"})
r = conn.getresponse()
answer = json.loads(r.read())
check("a website cannot log anybody out", r.status == 403 and answer["kind"] == "bad_request")
conn.close()

# ---------- logged out: quiet, and complete ----------
lines = []
quiet = SimpleNamespace(level=0, handle=lambda r: lines.append(r.getMessage()))
dmod.log.addHandler(quiet)
for _ in range(5):                      # the player page asks twice a second for as long as nobody is logged in
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
    conn.request("GET", "/token", headers={client.KEY_HEADER: d.page_key})
    r = conn.getresponse()
    r.read()
    conn.close()
dmod.log.removeHandler(quiet)
check("the page asking for a token while logged out does not fill the log", r.status == 401 and not lines, lines[:2])
login = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
real_exchange, asked_for = auth.exchange, threading.Event()


def slow_exchange(*a):
    asked_for.set()
    time.sleep(0.5)
    return real_exchange(*a)


auth.exchange = slow_exchange
answers_ = []
page_open = threading.Thread(target=lambda: answers_.append(callback(f"code=c&state={login}")), daemon=True)
page_open.start()
asked_for.wait(3)
post("/api/logout")
page_open.join(5)
auth.exchange = real_exchange
check("#18 a logout ends a login that was being finished", answers_ and answers_[0][0] == 400 and not state()["logged_in"]
      and not config.TOKEN_FILE.exists(), answers_)
login = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
fake.refresh_answer = (200, "<html>")
st, text = callback(f"code=c&state={login}")
fake.refresh_answer = None
check("a login answered with nonsense: the app hears that it failed", st == 400 and state()["login_error"]
      and not state()["logged_in"], (st, text))
login = parse_qs(urlsplit(get("/api/login")["url"]).query)["state"][0]
callback(f"code=c&state={login}")
wait_for(lambda: state()["library"]["read"])
get(f"/api/album/{A}")
wait_for(lambda: (folder / "albums.json").exists() and config.LIBRARY_CACHE.exists(), 3)
real_unlink = Path.unlink


def held(self, missing_ok=False):
    if self.name in ("library.json", config.LIBRARY_CACHE.name, config.TOKEN_FILE.name):
        raise PermissionError("in use")
    return real_unlink(self, missing_ok=missing_ok)


Path.unlink = held
e = error_of(lambda: post("/api/logout"))
Path.unlink = real_unlink
again = auth.TokenStore("cid")
check("a file held by another program does not stop a logout half way", e is None and not state()["logged_in"]
      and not (folder / "albums.json").exists(), repr(e))
check("...and nobody is logged in after the next start", not again.logged_in)
check("...nor are the songs still in the file", library.Library(d.api).get("liked")["items"] == [])

# a window that closes with the player ("quit and stop") still sends what its screen showed
threading.Timer(0.05, d.stop, kwargs={"announce": False}).start()
sent, t0 = [], time.time()
for i in range(8):                              # one after the other, as the window does
    sent.append(error_of(lambda: post("/api/queue/action", {"op": "add", "track": song(f"last{i}"), "change": f"last {i}"})))
    time.sleep(0.12)
check("a player that is stopping takes the last changes of a closing window", sent == [None] * 8
      and [t["uri"] for t in d.queue.snapshot()["items"]][-8:] == uris(*[f"last{i}" for i in range(8)]), sent)
t0 = time.time()
runner.join(5)
check("the daemon stops cleanly, soon after them", not runner.is_alive() and shell.proc is None and time.time() - t0 < 2,
      f"{time.time() - t0:.1f} s")
shutil.rmtree(TMP, ignore_errors=True)
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
