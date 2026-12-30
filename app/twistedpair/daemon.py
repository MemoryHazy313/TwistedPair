"""The background daemon.

Owns the Spotify login, the audio shell, the bridge to the player page and a
local HTTP API that the terminal UI and the CLI talk to. Binds to 127.0.0.1
only. Standard library only (http.server with a thread per request).

Access control. Every route except the player page itself and the OAuth
callback needs a per-session key in the X-TwistedPair-Key header. There are
two, both random per daemon start: the API key, stored DPAPI-encrypted in
config.API_KEY_FILE for the UI and CLI, opens /api/* only; the page key,
handed to the player page in its URL fragment, opens /token and /bridge/*
only. The page runs Spotify's SDK script, loaded from Spotify's servers, so
whatever that script does it cannot reach the API (shutdown, settings, the
library). The player page is served with a Content-Security-Policy: scripts
only from the page itself and Spotify's SDK host, connections only to this
daemon and Spotify. A custom header cannot be sent cross-site by a web page
without a CORS preflight, which this server never approves, so websites in the
user's browser cannot drive it. The Host header must be 127.0.0.1:<port>
(defeats DNS rebinding), and an Origin header, when present, must be our own.

Routes
  Player page:  GET /            GET /callback   GET /token
  Bridge:       GET /bridge/config  GET /bridge/cmd  POST /bridge/state  POST /bridge/log
                POST /bridge/action  {name: play|pause|next|prev|seek|transfer, arg}
  API:          GET /api/state   POST /api/cmd   GET /api/devices   GET /api/login
                GET /api/log     POST /api/shutdown   POST /api/logout
  Library:      GET /api/library/{liked|playlists|albums|artists|saved}   POST /api/library/refresh
                GET /api/{playlist|album|artist}/<id>/kept (the last read, no Spotify call; {}: none)
                GET /api/playlist/<id>   GET /api/album/<id>
                GET /api/artist/<id>?offset=&part={songs|releases} (without part: both)
                GET /api/search?q=&type=&offset=   POST /api/library/action
                GET /api/shows?type=show|audiobook   GET /api/show/<id>?type=&offset= (its episodes or chapters)
                GET /api/library/in_playlists (the songs of the user's own playlists as last read; no Spotify call)
  Queue, sleep: GET /api/queue   GET /api/queue/mine (what was added here; no Spotify call)
                POST /api/queue/action   POST /api/sleep
  Settings:     POST /api/settings   {start_with_windows | media_keys | notify_song_change: bool, browser: path}
  Lyrics:       GET /api/lyrics?id=&name=&artists=<json list>&album=&duration=   POST /api/lyrics/offset
  Plays:        GET /api/home   GET /api/history?days=   GET /api/top
  Events:       GET /api/events?since=&wait=   (long poll: the state once its version is past since)
  Cover art:    GET /api/cover?url=https://i.scdn.co/image/<id>   (JPEG bytes)
  Links:        GET /api/track/<id>   GET /api/resolve?url=https://spotify.link/<code>

Errors. Every error reply is {"error", "status", "retry_after", "kind"}, the
words made in errors.py for the listener; Spotify's own text goes to the log.
What lasts longer than one request is in the state: "online", "login_error"
and "trouble" (the player on this PC, no browser).

Changes. POST /api/library/action and /api/queue/action take {"op", ...}. A
window may name its change ("change": any text of its own): the same change
asked again, after an answer that got lost, is answered and not made twice.
  Playlists:  take_rows {id, rows [{uri, pos}] | uris, if_there}   put_rows {id, rows [{pos, track}]}
              add_rows {id, tracks, before {pos, uri, after} | null, new_only}
              move_rows {id, rows [{uri, pos}], before | rows with "to"}   make_playlist {name, tracks}
              each with "snapshot", the one the window was looking at; one operation each (library.py)
  Library:    save | unsave {uri, item} or {uris, items}   remove_playlist | restore_playlist {playlist}
              rename_playlist {id, name}   describe_playlist {id, description}
  Queue:      take {rows [{uri, pos}]}   put {rows [{pos, track}]}   put_in {tracks, before {uri, pos} | first}
              shift {rows, before | rows with "to"}, each with "passed" as GET /api/queue/mine said it   clear
              play_now {index, uri}
  Of older windows and the terminal app: create_playlist, add_items, insert_items, remove_items, move_range,
  insert_item, move_item; in the queue add, play_next, insert, take_out, remove, move.
"""

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import re
import socket
import secrets
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from . import auth, autostart, client, config, errors, launch, links, secretstore
from .client import KEY_HEADER
from .credits import Credits
from . import mixes
from .lastsong import LastSong
from .library import KINDS, SPOKEN, Library, norm_track
from .lyrics import LyricsStore, song_of
from .mediakeys import MediaKeys
from .playlog import PlayLog
from .steps import Steps
from .playqueue import NotWaiting, PlayQueue, is_song
from .shell import BROWSER_EXES, Shell, find_browser, widevine_ready
from .tray import Tray
from .webapi import WebAPI, WebAPIError

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
PAGE_COMMANDS = {"play", "pause", "toggle", "next", "prev", "seek", "volume", "connect"}
STALE_AFTER = 20      # seconds without a state post before the shell counts as dead
RESTART_COOLDOWN = 60
WIDEVINE_WAIT = 600   # seconds a fresh shell profile gets to download Widevine before restarts may happen
REMOTE_POLL = 5       # seconds between Web API polls while another device is playing
REMOTE_POLL_FAST = 2  # ... while the queue or sleep timer needs a track change caught promptly
UPCOMING_CACHE = 2.0  # seconds Spotify's upcoming list is reused for the queue page
SETTLE_AFTER_PLAY = 2.0   # seconds after starting a list before checking what it did to Spotify's queue
REREGISTER_WAIT = 8.0     # seconds a reloaded page gets to register this PC's player with Spotify again
PLAY_WAIT = 15.0          # seconds a play waits for this PC's player to be ready instead of failing
REREGISTER_FRESH = 5.0    # seconds a fresh registration is reused by plays that failed alongside
PAUSED_CHECK_EVERY = 600  # seconds between checks that Spotify still knows the player paused on this PC
HISTORY_KEEP = 200    # songs p can go back through, saved in config.RECENT_FILE
HISTORY_SENT = 50     # ... of which the UI gets the latest with every state (it plans bursts of p from them)
BACKFILL_EVERY = 900  # seconds between reads of Spotify's last 50 plays (fills the log while the daemon was off)
API_LEVEL = 6                   # goes up when the app needs something new of this daemon (it says so when it is older)
# Spotify's own picture servers only: albums and artists on the first, the pictures people give their playlists on the others
COVER_URL = re.compile(r"^https://(?:i\.scdn\.co|image-cdn-[a-z]{2}\.spotifycdn\.com)/image/([0-9a-f]{16,64})\Z")
COVER_MAX = 3 * 1024 * 1024     # bytes; Spotify's covers are about 50-150 KB
SHOW_DAYS = 30        # the History page and "most played this month"
NOTIFY_AFTER = 0.3    # seconds after a song change before its notification: at once, bar a quick skip
                      # through songs (each change restarts the wait, so only the song that stays is shown)
TOP_WINDOWS = {"7": 7, "30": 30, "all": 100 * 365}    # the Top page's time windows, in days
TOP_SIZE = 20        # songs / artists per Top list
# everything else needs the session key; the favicon is the browser asking for a tab icon
OPEN_ROUTES = {("GET", "/"), ("GET", "/callback"), ("GET", "/favicon.ico")}
PAGE_ROUTES = ("/token", "/bridge/")    # the player page's key opens these (and only these)
VERIFY_EVERY = 2.0      # seconds between two looks for a queued song nobody knows whether Spotify took
WOKE_AFTER = 30         # seconds in which nothing here looked at the clock (it does every 3 s) that mean the PC slept
PROBE_FIRST, PROBE_MAX = 10, 600    # seconds between two looks whether Spotify is there again after a sleep: doubled each time
HUSH_TRIES = 3          # so often music that goes on by itself is paused; after that somebody means it
QUIET_FOR = 20          # seconds the player is connected again before music that goes on by itself is no worry any more
ASKED_BEFORE = 20       # seconds before the sleep in which a play was asked for that may still be on its way
EPISODE = re.compile(r"spotify:(episode|chapter):[A-Za-z0-9]{1,40}")
PAUSE_HOLD = 3.0        # seconds after a change of song in which a pause is held on to
PAGE_ACTIONS = {"play", "pause", "next", "prev", "seek"}    # POST /bridge/action
INLINE_SCRIPT = re.compile(rb"<script>(.*?)</script>", re.S)     # the page's own script, hashed into the CSP
# media-src blob: the second of silence that keeps Windows' media overlay on this page (player.html)
PLAYER_CSP = ("default-src 'none'; script-src {scripts} https://sdk.scdn.co; frame-src https://sdk.scdn.co; "
              "connect-src 'self' https://*.spotify.com https://*.scdn.co wss://*.spotify.com; "
              "img-src 'self' data: https://i.scdn.co; media-src blob:; style-src 'unsafe-inline'; object-src 'none'; "
              "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
RUNNING_DAEMON_WAIT = 6.0   # ... and one that says nothing of ending (one from before it could say so)
OTHER_DAEMON_WAIT = 2 * 20.0 + 6    # seconds a daemon found answering may take to go: one that is quitting first
                      # ends the changes under way (LAST_CHANGE_WAIT, twice at most)
BODY_MAX = 8 * 1024 * 1024      # bytes a request may carry (a few thousand songs are 2 MB)
DRAIN_MAX = 1024 * 1024         # ... and what is read and thrown away of a refused one, so its answer arrives
PLAY_MAX = 100        # songs of a plain list sent with one play; Spotify's documentation names no limit
PLAY_BEFORE = 25      # ... of them, how many from above the chosen one when the list is longer
LAST_CHANGE_WAIT = 20.0         # seconds a stop or a logout waits for a change to a playlist under way
CHANGE_PAUSE = 0.5              # ... and a stop, after the last change, for a closing window to send its next one
QUIT_ANNOUNCE = 0.3   # seconds "quitting" is visible to UIs before the daemon goes away (they long-poll: at once)
SEEK_SLACK_MS = {True: 400, False: 1500}    # a start time moved by more is a seek (this PC / another device)
REPEAT = {"off": 0, "context": 1, "track": 2}
REST_LEFT_S = 8.0       # how long the player may take to report music started from rest
STARTS = {"play_context", "skip_to", "transfer", "play", "toggle"}      # commands that ask for music
# What the player page reports as gone wrong -> (state["trouble"]'s kind, the words' key in errors.WORDS).
PAGE_TROUBLE = {"account": ("account", "account"), "auth": ("auth", "auth"), "playback": ("playback", "playback"),
                "autoplay": ("autoplay", "autoplay"), "not_ready": ("not_ready", "not_ready"),
                "setting_up": ("not_ready", "setting_up")}
# A lesser trouble never hides a greater one: an account without Premium is
# reported first and the player going offline over it a moment later.
TROUBLE_RANK = {"no_browser": 3, "account": 2, "auth": 2}
PLAYER_TROUBLE = ("account", "auth", "playback", "autoplay", "not_ready")   # all but a missing browser
PLAYS_AFTER_MS = 1500       # a song that has moved on this far really plays: the trouble is over


def lf_only(text: bytes) -> bytes:
    """Line ends as an HTML parser sees them: CRLF and CR become LF."""
    return text.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


class BadRequest(ValueError):
    """A request the daemon cannot make sense of."""


def asked(body: bytes) -> dict:
    """A request's JSON object ({} for an empty body)."""
    try:
        a = json.loads(body or b"{}")
    except ValueError as e:
        raise BadRequest(f"not JSON: {e}") from e
    if a is not None and not isinstance(a, dict):
        raise BadRequest("not a JSON object")
    return a or {}


def number(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as e:
        raise BadRequest(f"not a number: {value!r}") from e


def given(a: dict, key: str, kind: type):
    """A field of a request that must be there and of this type."""
    if not isinstance(a.get(key), kind):
        raise BadRequest(f"{key} is missing or not a {kind.__name__}")
    return a[key]


def given_rows(a: dict, key: str, **needed) -> list:
    """A list of objects, each with these fields of these types."""
    for r in given(a, key, list):
        if not isinstance(r, dict) or not all(isinstance(r.get(k), t) and not isinstance(r.get(k), bool)
                                              for k, t in needed.items()):
            raise BadRequest(f"{key}: each needs {', '.join(needed)}")
    return a[key]


def given_before(a: dict):
    """The row something goes before: {"pos", "uri" (none: at the end), ...}, or None."""
    b = a.get("before")
    if b is None:
        return None
    if not isinstance(b, dict) or not isinstance(b.get("pos"), int) or not isinstance(b.get("uri"), (str, type(None))):
        raise BadRequest("before needs pos and uri")
    return b


def given_uris(a: dict) -> list:
    if not all(isinstance(u, str) for u in given(a, "uris", list)):
        raise BadRequest("uris must be texts")
    return a["uris"]


def normalize_remote(p: dict) -> dict:
    """GET /me/player shaped like the player page's state, plus device fields."""
    item = p["item"]
    album = item.get("album") or {}
    images = album.get("images") or []
    device = p.get("device") or {}
    return {
        "id": item.get("id"), "uri": item.get("uri"), "name": item.get("name"),
        "artists": [a["name"] for a in item.get("artists") or []],
        "artist_links": [{"id": a.get("id"), "name": a.get("name")} for a in item.get("artists") or []],
        "album": {"name": album.get("name"), "uri": album.get("uri"), "image": images[0]["url"] if images else None},
        "duration": item.get("duration_ms") or 0, "position": p.get("progress_ms") or 0,
        "paused": not p.get("is_playing"), "shuffle": bool(p.get("shuffle_state")),
        "repeat_mode": REPEAT.get(p.get("repeat_state"), 0),
        "context_uri": (p.get("context") or {}).get("uri"), "next": [],
        "device_name": device.get("name"), "device_id": device.get("id"),
        "volume": device.get("volume_percent"), "local": False, "fetched_at": time.time(),
    }


REFUSED_LOG_S = 10.0        # seconds between two lines about refused requests


class Daemon:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.port = int(cfg["port"])
        self.redirect_uri = f"http://127.0.0.1:{self.port}/callback"
        self.tokens = auth.TokenStore(cfg["client_id"])
        self.tokens.on_read = self.login_read
        self.api = WebAPI(self.tokens)
        self.api.on_online = self.online_changed
        self.library = Library(self.api)
        self.changing_lock = threading.Lock()
        self.changing, self.changed_at = 0, 0.0     # changes to the library or the queue under way; when the last ended
        self.queue = PlayQueue(config.QUEUE_FILE, self.hand_over)
        self.lyrics = LyricsStore()
        self.credits = Credits(self.api)
        self.mixes_of = (None, [])              # (the day and account they are for, the mixes)
        self.plays = PlayLog(config.PLAYS_DB)
        self.notified_uri = None    # the last song a notification was shown for
        self.waiting_for_widevine = False
        self.notify_timer = None
        self.media_keys = MediaKeys(lambda name: self.api_cmd({"name": name}), bool(cfg.get("media_keys", True)))
        self.sleep = None           # {"until": epoch seconds} or {"end_of_track": uri}
        self.upcoming = (0.0, [])   # (fetched at, Spotify's upcoming tracks)
        self.verified_at = 0.0
        self.verified_for = None    # song during which the handed-over song was last checked
        self.last_seen_uri = None   # current song at the previous playback update
        self.last_seen = None       # ... and that song, slimmed, with its context
        self.history = self.load_recent()   # songs played before the current one, oldest first
        self.last = LastSong(config.LAST_SONG_FILE)     # shown while nothing plays: see from_rest
        if self.last.song is None and self.history and self.tokens.logged_in and not config.LAST_SONG_FILE.exists():
            self.last.song = {**self.history[-1], "position": 0}        # (from a version that did not keep it)
        self.start_at = None        # (song, ms, until, asked at): the place it is to go on from (reach_place)
        self.rest_left = 0.0        # when music was last started from there (monotonic)
        self.back_to = None         # song a jump back through the history is heading for
        self.upcoming_timer = None
        self.api_key = secrets.token_urlsafe(32)     # the UI and CLI: /api/*
        self.page_key = secrets.token_urlsafe(32)    # the player page: /token and /bridge/*
        self.refused_at = -REFUSED_LOG_S             # when a refused request was last logged (monotonic)
        self.shell_shown = False                     # "Show player window" (tray): not stashed while on
        self.shell_lock = threading.Lock()           # the watchdog's stash and the tray's show, one at a time
        self.page_cache = (None, b"", "")            # player.html's (mtime, bytes, CSP): see player_page
        self.shell = Shell(url=f"http://127.0.0.1:{self.port}/#key={self.page_key}",
                           profile_dir=config.SHELL_PROFILE_DIR, title=config.SHELL_TITLE,
                           browser=cfg["browser"], hide=cfg["hide_shell"])
        self.lock = threading.Lock()
        self.commands = []          # queued for the page, drained by GET /bridge/cmd
        self.cmd_cond = threading.Condition()   # wakes the page's waiting /bridge/cmd request
        self.page = {}              # last state the page posted
        self.leaving_page = (None, 0.0)     # the page that was told to load again, and when
        self.page_ts = 0.0
        self.page_log = deque(maxlen=200)
        self.pending_logins = {}    # state -> verifier: login pages opened and not answered yet
        self.login_error = None     # why the last login did not work, in words
        self.login_lock = threading.Lock()
        self.logouts = 0            # goes up with every logout: a login begun before one ends with it
        self.login_at = None        # when the last login here was finished (one made while another still stood shows)
        self.trouble = None         # what keeps the player on this PC from playing: {"kind", "text", "since"}
        self.trouble_words = None   # ... and its key in errors.WORDS
        self.trouble_seen = (None, 0)       # (page id, number) of the last trouble the page reported
        self.ready_seen = (None, False)     # (page id, ready) of the page's last report
        self.play_mark = None       # (uri, position) of the first report of a song playing without a break
        self.ready_cond = threading.Condition()     # wakes a play that waits for the player (play_when_ready)
        self.play_ticket = 0        # goes up with every command that replaces a waiting play
        self.waiting_rest = False   # it is the song that rested: its place and switches can still be set
        self.waiting_play = None    # the ticket of the play that waits, or None
        self.shell_starting = threading.Lock()      # one start of the shell at a time, and none during its stop
        self.started = time.time()
        self.last_restart = 0.0
        self.remote = None          # playback on another device, from the Web API
        self.reregister_lock = threading.Lock()     # one page reload at a time (fresh_player)
        self.reregistered_at = 0.0
        self.paused_checked = time.time()           # last time poll_remote asked whether Spotify still knows this PC
        self.seen_lock = threading.RLock()  # one song change at a time
        self.quiets, self.started_clock = 0, 0.0    # how often quiet was asked for; started_at as time.time()
        self.wants = (False, 0.0)               # whether music was asked for last, or quiet, and when
        self.holding, self.started_at = None, 0.0   # a pause being held (hold_pause); when a song was last started from here
        self.steps = Steps(self.send_step, self.player_is_on, self.play_directly)
        self.read_ahead = []                    # Spotify's list as last read; "upcoming" is emptied with every song
        self.recent_lock, self.recent_timer = threading.Lock(), None    # the songs p goes back through, on disk
        self.clock_lock, self.looked_at = threading.Lock(), time.time()     # see slept
        self.hush, self.hush_pause = None, None         # after a sleep: see woke_up
        self.asked_at = 0.0         # when somebody last asked for music
        self.was_playing = False            # music played when the watchdog restarted the shell: said, never resumed
        self.volume_page, self.volume_sent = None, 0.0  # the page whose volume was looked at; when one was sent from here
        self.volume_changed_at = None       # volume to persist once it has settled
        self.poll_now = threading.Event()
        self.server = None
        self.tray = None
        self.ending = False         # it is stopping, for whatever reason (see wait_for_port)
        self.quitting = False       # announced to UIs before a deliberate shutdown so they close too
        self.stopping = threading.Event()
        # the event stream (GET /api/events): a version that moves whenever what
        # /api/state says has changed, and a condition that wakes the waiters
        self.state_version = 0
        self.state_mark = None
        self.state_start = None     # the playing song's start time (ms): a seek moves it
        self.state_cond = threading.Condition()

    def page_age(self) -> float:
        return time.time() - self.page_ts if self.page_ts else float("inf")

    # ---------- request handling: each returns (status, body, content_type) ----------

    def allowed(self, method: str, path: str, headers) -> bool:
        if headers.get("Host") != f"127.0.0.1:{self.port}":
            return False
        origin = headers.get("Origin")
        if origin is not None and origin != f"http://127.0.0.1:{self.port}":
            return False
        if (method, path) in OPEN_ROUTES:
            return True
        key = self.page_key if path.startswith(PAGE_ROUTES) else self.api_key
        # as bytes: text with other letters than ASCII makes compare_digest raise
        return hmac.compare_digest((headers.get(KEY_HEADER) or "").encode("utf-8", "replace"), key.encode())

    def player_page(self):
        """(page bytes, its Content-Security-Policy), read again only when the
        file changes. The page's own script is allowed by its hash, worked out
        here so the page can be edited freely; a script added to the page any
        other way does not run. The browser hashes the script after turning
        CRLF and CR into LF (the HTML parser does that first), so the hash is
        taken the same way: the file has CRLF line ends in a Windows checkout."""
        path = WEB_DIR / "player.html"
        mtime = path.stat().st_mtime_ns
        if self.page_cache[0] != mtime:
            page = path.read_bytes()
            hashes = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(lf_only(js)).digest()).decode()}'"
                              for js in INLINE_SCRIPT.findall(page))
            self.page_cache = (mtime, page, PLAYER_CSP.format(scripts=hashes))
        return self.page_cache[1:]

    def extra_headers(self, method: str, path: str) -> dict:
        """Response headers beyond the content type: the player page's CSP."""
        if (method, path) == ("GET", "/"):
            return {"Content-Security-Policy": self.player_page()[1]}
        return {}

    def handle(self, method: str, path: str, query: dict, body: bytes, headers):
        route = (method, path)
        if not self.allowed(method, path, headers):
            log.warning("refused %s %s (host=%s origin=%s)", method, path,
                        headers.get("Host"), headers.get("Origin"))
            return self.fail(403, "bad_request", "forbidden")
        try:
            return self.answer(route, query, body)
        except (WebAPIError, auth.AuthError) as e:
            return self.refused(e, path)
        except BadRequest as e:
            log.warning("%s %s: %s", method, path, e)
            return self.fail(400, "bad_request")

    def answer(self, route: tuple, query: dict, body: bytes):
        method, path = route
        if route == ("GET", "/"):
            return 200, self.player_page()[0], "text/html; charset=utf-8"
        if route == ("GET", "/favicon.ico"):
            return 204, b"", None
        if route == ("GET", "/callback"):
            return self.callback(query)
        if route == ("GET", "/token"):
            return self.token()
        if route == ("GET", "/bridge/config"):
            return self.json(200, {"device_name": self.cfg["device_name"], "volume": self.cfg["volume"]})
        if route == ("GET", "/bridge/cmd"):
            # Long poll: the page always has one of these open, so a command
            # reaches the player the moment it is queued.
            with self.cmd_cond:
                if not self.commands:
                    self.cmd_cond.wait(timeout=20)
                cmds, self.commands = self.commands, []
            return self.json(200, cmds)
        if route == ("POST", "/bridge/state"):
            return self.page_report(asked(body))
        if route == ("POST", "/bridge/action"):
            # the page's own commands: Windows' media overlay buttons; nothing else of
            # /api/cmd is open to the page key
            a = asked(body)
            if a.get("name") not in PAGE_ACTIONS:
                raise BadRequest(f"not a command the player page sends: {a.get('name')}")
            return self.api_cmd({"name": a["name"], "arg": a.get("arg")})
        if route == ("POST", "/bridge/log"):
            line = body.decode("utf-8", "replace")
            self.page_log.append(line)
            log.info("page: %s", line)
            return 204, b"", None
        if route == ("GET", "/api/state"):
            return self.api_state()
        if route == ("GET", "/api/events"):
            return self.api_events(query)
        if route == ("POST", "/api/cmd"):
            return self.api_cmd(asked(body))
        if route == ("GET", "/api/devices"):
            return self.api_devices()
        if route == ("GET", "/api/login"):
            return self.api_login()
        if route == ("POST", "/api/logout"):
            return self.api_logout()
        if route == ("GET", "/api/log"):
            return self.json(200, list(self.page_log))
        if route == ("POST", "/api/shutdown"):
            # {"restart": true} (tools/restart_daemon.ps1): no "quitting" announcement, so the
            # open windows stay and reconnect to the next daemon; otherwise they close with it
            restart = bool(asked(body).get("restart"))
            log.info("shutdown requested%s", " (restart)" if restart else "")
            threading.Timer(0.2, self.stop, kwargs={"announce": not restart}).start()
            return self.json(200, {"stopping": True})
        if route == ("GET", "/api/resolve"):
            return self.api_resolve(query.get("url") or "")
        if path.startswith(("/api/library", "/api/playlist/", "/api/album/", "/api/artist/", "/api/show", "/api/search",
                            "/api/track/")):
            with self.a_change() if method == "POST" else contextlib.nullcontext():
                answer = self.api_library(method, path, query, body)
            if method == "POST":
                self.note_change()          # the other windows hear of a like or an edit now, not at the next tick
            return answer
        if route == ("GET", "/api/queue"):
            return self.api_queue()
        if route == ("GET", "/api/queue/mine"):
            return self.json(200, self.queue.snapshot())
        if route == ("POST", "/api/queue/action"):
            with self.a_change():
                answer = self.api_queue_action(asked(body))
            self.note_change()
            return answer
        if route == ("POST", "/api/sleep"):
            answer = self.api_sleep(asked(body))
            self.note_change()
            return answer
        if route == ("POST", "/api/settings"):
            return self.api_settings(asked(body))
        if route == ("GET", "/api/lyrics"):
            return self.api_lyrics(query)
        if route == ("GET", "/api/cover"):
            return self.api_cover(query.get("url") or "")
        if route == ("GET", "/api/home"):
            lib = self.library                  # the play log knows artists by name: ids and hearts added
            return self.json(200, {"recent": lib.enrich(self.plays.recent(60)),
                                   "most_played": lib.enrich(self.plays.top_tracks(SHOW_DAYS, 10)),
                                   "new_releases": lib.releases()["items"][:20]})
        if method == "GET" and path.startswith("/api/credits/"):
            sid = path[len("/api/credits/"):]
            if not re.fullmatch(r"[A-Za-z0-9]{1,64}", sid):
                raise BadRequest("not a song's id")
            try:
                return self.json(200, self.credits.get(sid))
            except (WebAPIError, auth.AuthError):
                raise                           # Spotify's own refusals have their words already
            except Exception as e:              # MusicBrainz' trouble, never called Spotify's
                log.warning("credits: %s: %s", type(e).__name__, e)
                return self.fail(502, "server", "no_credits")
        if route == ("GET", "/api/mixes"):
            return self.json(200, {"items": self.make_mixes()})
        if method == "GET" and path.startswith("/api/radio/"):
            if not re.fullmatch(r"[A-Za-z0-9]{1,64}", path[len("/api/radio/"):]):
                raise BadRequest("not a song's id")
            return self.json(200, {"tracks": self.make_radio(path[len("/api/radio/"):])})
        if route == ("GET", "/api/week"):
            return self.json(200, {"days": self.plays.week()})
        if route == ("GET", "/api/history"):
            try:
                days = float(query.get("days") or SHOW_DAYS)
            except ValueError as e:
                raise BadRequest(f"days must be a number: {e}") from e
            return self.json(200, {"items": self.library.enrich(self.plays.since(days)), "days": days})
        if route == ("GET", "/api/top"):
            # the songs and artists played most, from the play log, for three windows
            windows = {key: {"tracks": self.library.enrich(self.plays.top_tracks(days, TOP_SIZE)),
                             "artists": self.plays.top_artists(days, TOP_SIZE)}
                       for key, days in TOP_WINDOWS.items()}
            return self.json(200, {"windows": windows, "since": self.plays.first_played()})
        if route == ("POST", "/api/lyrics/offset"):
            a = asked(body)
            try:
                self.lyrics.set_offset(a.get("id"), int(a.get("offset_ms") or 0))
            except (KeyError, ValueError) as e:
                raise BadRequest(str(e)) from e
            return self.json(200, {"done": True})
        return self.fail(404, "bad_request", "unknown_route")

    @staticmethod
    def json(status: int, obj):
        return status, json.dumps(obj).encode(), "application/json"

    def fail(self, status: int, kind: str, words: str = None):
        """A refusal of the daemon's own: Spotify was not asked."""
        return self.json(status, errors.reply(kind, status, words))

    def refused(self, e: Exception, what: str):
        """The reply for a request Spotify refused or never got: words for the
        listener (errors.py), Spotify's own text in the log."""
        r = errors.of(e)
        log.warning("%s: %s", what, e)
        if r["kind"] == "login":
            self.note_change()          # it may just have ended: every window hears it now
        return self.json({"login": 401, "internal": 500, "changed": 409}.get(r["kind"], 502), r)

    def unfetched(self, e: Exception, what: str, words: str):
        """The reply when something that is not the Web API could not be fetched."""
        log.warning("%s: %s: %s", what, type(e).__name__, e)
        status = e.code if isinstance(e, HTTPError) else 0 if isinstance(e, OSError) else 502
        return self.json(502, errors.reply(errors.kind_of(status), status, words if status else None))

    # ---------- player page ----------

    def callback(self, query: dict):
        """Spotify's login page sends the browser back here. Any web page can
        send it here too (the route is open), so only an answer that names a
        login begun here counts; no other one ends or changes a login."""
        logouts = self.logouts
        verifier = self.pending_logins.pop(query.get("state") or "", None)
        if verifier is None:
            if self.tokens.logged_in:       # a second tab of a login that worked
                return 200, b"TwistedPair is logged in already. You can close this tab.", "text/plain"
            if not self.pending_logins:     # begun before the player was started again: no other tab can finish it
                self.login_error = errors.say("login_old_page")
                self.note_change()
            return 400, errors.say("login_old_page").encode(), "text/plain"
        if "error" in query:
            return self.login_refused("login_cancelled" if query["error"] == "access_denied" else "login_failed",
                                      query["error"])
        try:
            tokens = auth.exchange(self.tokens.client_id, query.get("code", ""), verifier, self.redirect_uri)
        except auth.AuthError as e:
            words = "login_failed"
            if e.kind == "network":
                words = "login_offline"
            elif auth.LOGIN_OVER.get(e.code) == "client_id":
                words = "client_id"
            return self.login_refused(words, str(e))
        with self.login_lock:
            if logouts != self.logouts:         # logged out while Spotify was answering: that stands
                log.info("a login begun before the logout is dropped")
                return 400, errors.say("login_ended").encode(), "text/plain"
            self.tokens.set(tokens)
        self.pending_logins.clear()
        self.login_error, self.login_at = None, time.time()
        self.clear_trouble("account", "auth")
        self.library.new_login()                # read now, not at the next round
        if not self.plays_here():
            self.reload_page()                  # its player may still have the last login
        log.info("login complete")
        self.note_change()
        self.poll_now.set()
        return 200, b"TwistedPair is logged in. You can close this tab.", "text/plain"

    def login_refused(self, words: str, why: str):
        """The browser tab says it, and so does the app, which would otherwise wait for ever."""
        log.error("login: %s", why)
        self.login_error = errors.say(words)
        self.note_change()
        return 400, self.login_error.encode(), "text/plain"

    def login_read(self) -> None:
        """The login's file could be opened after all: as if it had been there from the start."""
        self.library.refresh_now.set()
        self.poll_now.set()
        self.note_change()

    def token(self):
        """The player page asks twice a second for as long as nobody is
        logged in: that answer is not worth a line in the log each time."""
        try:
            return self.json(200, {"access_token": self.tokens.access_token()})
        except auth.NotLoggedIn as e:
            self.note_change()              # the login may have ended with this very request
            return self.json(401, errors.of(e))

    def page_report(self, page: dict):
        """The player page's state, twice a second and at every change."""
        self.slept()
        if self.page.get("page_id") not in (None, page.get("page_id"), self.leaving_page[0]) and self.plays_here():
            self.was_playing = True             # it loaded again by itself in the middle of a song: said when it is ready
        with self.lock:
            was_local = bool(self.page.get("state"))
            if page.get("page_id") == self.leaving_page[0] and time.time() - self.leaving_page[1] < REREGISTER_WAIT:
                page = {**page, "ready": False, "device_id": None}      # told to load again: see reload_page
            self.page = page
            self.page_ts = time.time()
            now_local = bool(page.get("state"))
        self.follow_trouble(page)
        waiting = self.waiting_play is not None
        if waiting and page.get("ready"):
            with self.ready_cond:
                self.ready_cond.notify_all()
        if was_local and not now_local:
            self.poll_now.set()     # playback moved elsewhere; find out where
        if now_local:
            self.reach_place(page["state"])
            self.on_playback(page["state"])
        self.keep_quiet()
        self.note_change()
        vol = page.get("volume")
        if page.get("ready") and isinstance(vol, int) and self.volume_page != page.get("page_id"):
            self.volume_page = page.get("page_id")
            if vol != self.cfg["volume"] and not now_local:     # set while the player was starting
                self.send_volume()
        if now_local and isinstance(vol, int) and vol != self.cfg["volume"] and time.monotonic() - self.volume_sent > 2:
            self.cfg["volume"] = vol            # this PC's volume, restored on the next start
            self.volume_changed_at = time.time()
        if self.was_playing and page.get("ready"):
            # music starts only when somebody asks for it: taken back by itself it began to play out of
            # nothing after a crash, or hours later when the PC woke up
            self.was_playing = False
            if not waiting and not now_local:
                self.set_trouble("not_ready", "player_restarted")
        return 204, b"", None

    def send_volume(self) -> None:
        self.volume_sent = time.monotonic()     # reports from before it are not the user's doing
        with self.cmd_cond:
            self.commands.append({"name": "volume", "arg": self.cfg["volume"]})
            self.cmd_cond.notify_all()

    def reach_place(self, s: dict) -> None:
        """A song taken up again from its middle: Spotify starts it at 0:00
        when it belongs to a playlist, whatever place was asked for (tried
        2026-12-30). So it is sent there as soon as it is heard of, and again
        while it is still loading and does not listen."""
        with self.cmd_cond:
            if self.start_at is None:
                return
            uri, ms, until, asked = self.start_at
            t = time.monotonic()
            if t > until or (s.get("uri") == uri and (s.get("position") or 0) >= ms - 1500):
                self.start_at = None
            elif s.get("uri") == uri and t - asked > 0.7:
                self.start_at = (uri, ms, until, t)
                self.commands.append({"name": "seek", "arg": ms})
                self.cmd_cond.notify_all()

    def plays_here(self) -> bool:
        s = self.page.get("state") or {}
        return bool(s.get("uri") and not s.get("paused"))

    # ---------- trouble: what keeps the player on this PC from playing ----------

    def set_trouble(self, kind: str, words: str = None, text: str = None) -> None:
        """Shown by every front end until it is over (state["trouble"]). A
        song that did not play is a new trouble each time; the others last
        from when they were first seen."""
        old = self.trouble
        if old and TROUBLE_RANK.get(old["kind"], 1) > TROUBLE_RANK.get(kind, 1):
            return
        text = text or errors.say(words or kind)
        if old and old["text"] == text and kind != "playback":
            return
        self.trouble, self.trouble_words = {"kind": kind, "text": text, "since": time.time()}, words or kind
        self.play_mark = None
        self.note_change()

    def clear_trouble(self, *kinds, words: tuple = None) -> None:
        """This trouble is over (words: only these forms of it)."""
        t = self.trouble
        if t and t["kind"] in kinds and (words is None or self.trouble_words in words):
            self.trouble = None
            self.note_change()

    def follow_trouble(self, page: dict) -> None:
        """What the page's player says went wrong, each report once, and
        whether an earlier trouble is over: the player is back, or something
        plays."""
        page_id, ready = page.get("page_id"), bool(page.get("ready"))
        if ready and self.ready_seen != (page_id, True):
            self.clear_trouble("auth")                  # it has just been let in
        self.ready_seen = (page_id, ready)
        if ready:
            self.clear_trouble("not_ready", words=("not_ready", "setting_up", "browser_failed"))
        seen = self.trouble_seen[1] if self.trouble_seen[0] == page_id else 0       # else: loaded again, a new count
        for t in page.get("troubles") or []:
            n = t.get("n") if isinstance(t, dict) and t.get("kind") in PAGE_TROUBLE else None
            if not isinstance(n, int) or n <= seen:
                continue
            seen = n
            self.trouble_seen = (page_id, seen)
            kind, words = PAGE_TROUBLE[t["kind"]]
            log.warning("the player on this PC: %s (%s)", t["kind"], t.get("message"))
            if not (ready and kind == "not_ready"):     # lost and back again before the report: nothing to say
                self.set_trouble(kind, words)
        s = page.get("state") or {}
        if not s.get("uri") or s.get("paused"):
            self.play_mark = None
            return
        mark, position = self.play_mark, s.get("position") or 0
        if not mark or mark[0] != s["uri"] or position < mark[1]:
            self.play_mark = (s["uri"], position)
        elif position - mark[1] >= PLAYS_AFTER_MS:
            self.clear_trouble(*PLAYER_TROUBLE)

    def start_shell(self) -> bool:
        """The audio shell; when it cannot start, the reason goes into the
        state. Without Brave or Chrome the daemon used to end right here, and
        the app could only say that the player was not running."""
        with self.shell_starting:
            proc = self.shell.proc
            if self.stopping.is_set() or (proc is not None and proc.poll() is None):
                return True                     # quitting, or another thread has just started it
            self.shell.browser = self.cfg["browser"]
            try:
                self.shell.start()
            except FileNotFoundError as e:
                if self.trouble_words != "no_browser" or not self.trouble:
                    log.error("no player on this PC: %s", e)
                self.set_trouble("no_browser")
                return False
            except OSError as e:
                log.error("the browser for the player did not start: %s", e)
                self.set_trouble("not_ready", "browser_failed")
                return False
        self.clear_trouble("no_browser")
        return True

    def look_for_browser(self) -> None:
        """While there is no browser: has one been installed, or chosen in Settings?"""
        self.cfg["browser"] = config.load()["browser"]
        try:
            find_browser(self.cfg["browser"])
        except FileNotFoundError:
            return
        self.start_shell()
        self.last_restart = time.time()

    def reload_page(self) -> None:
        """A fresh player page: its player asks for the login and registers
        with Spotify again. (No page there: the next one is fresh anyway.)"""
        if self.page_age() > STALE_AFTER:
            return
        # it is leaving: nothing is sent to its player any more, whatever it still reports
        self.leaving_page = (self.page.get("page_id"), time.time())
        self.page = {**self.page, "ready": False, "device_id": None}
        with self.cmd_cond:
            if not any(c["name"] == "reload" for c in self.commands):
                self.commands.append({"name": "reload", "arg": None})
            self.cmd_cond.notify_all()

    def retry_player(self):
        """The command behind "try again": start the browser when it is not
        there, else load the player page again (not over music that plays)."""
        if not self.shell.is_alive():
            self.cfg["browser"] = config.load()["browser"]
            self.last_restart = time.time()
            if not self.start_shell():
                return self.fail(409, "no_player", self.trouble_words)
        elif not self.plays_here() and (not self.player_ready() or      # (a player that is ready only has to be asked,
                                        (self.trouble or {}).get("kind") in ("auth", "account")):   # but not one let out)
            self.reload_page()
        self.clear_trouble(*PLAYER_TROUBLE)
        return self.json(200, {"done": "retry_player"})

    def online_changed(self, online: bool) -> None:
        """Spotify stopped or began answering (called by WebAPI on the thread
        that noticed). Back again: what the library could not read meanwhile
        is read now."""
        if online and self.library.failed and not self.library.refreshing:
            self.library.refresh_now.set()
        self.note_change()

    # ---------- API (UI and CLI <-> daemon) ----------

    def api_state(self):
        return self.json(200, self.state_payload())

    def api_events(self, query: dict):
        """Long poll: the state as soon as its version is past `since` (at
        once if it already is), or the current state after `wait` seconds
        (at most 30) when nothing changed. Every front end gets a change the
        moment the daemon sees it, without polling."""
        try:
            since = int(query.get("since", 0))
        except (TypeError, ValueError):
            since = 0
        try:
            wait = min(30.0, max(0.0, float(query.get("wait", 25))))
        except (TypeError, ValueError):
            wait = 25.0
        with self.state_cond:
            self.state_cond.wait_for(lambda: self.state_version > since or self.stopping.is_set(), timeout=wait)
        return self.json(200, self.state_payload())

    def note_change(self) -> None:
        """Bump the state version when what a front end would see has changed,
        and wake every waiting GET /api/events. Called where the state moves
        (the player's reports, the remote poll, queue and sleep changes) and
        by a slow tick for the rest. The playing position itself is not a
        change (front ends advance it on their own); a seek is, so the song's
        start time is watched with 1.5 s of slack."""
        p = self.state_payload()
        now = p.get("now") or {}
        start = None
        if now.get("uri") and not now.get("paused"):
            if now.get("local"):        # the player page's report: its position is as of page_ts
                fetched = time.time() - (p.get("state_age") or 0)
            else:
                fetched = now.get("fetched_at") or time.time()
            start = fetched * 1000 - (now.get("position") or 0)
        sleep = p.get("sleep") or {}
        mark = (now.get("uri"), now.get("paused"), now.get("position") if now.get("paused") else None,
                now.get("volume"), now.get("shuffle"), now.get("repeat_mode"), now.get("device_name"),
                now.get("local"), now.get("liked"), p.get("queue_count"),
                tuple((x or {}).get("uri") for x in p.get("queue_upcoming") or []),
                tuple((x or {}).get("uri") for x in (p.get("spotify_upcoming") or [])[:3]),
                sleep.get("end_of_track") if sleep else None,
                (sleep.get("seconds_left") or 0) // 30 if sleep else None,
                p.get("logged_in"), p.get("ready"), p.get("quitting"), p.get("shell_alive"), p.get("device_id"),
                p.get("library_updated"), p.get("online"), p.get("login_error"), p.get("login_at"),
                p.get("client_id_set"), tuple((p.get("trouble") or {}).items()), (p.get("user") or {}).get("name"),
                p["library"]["read"], p["library"]["refreshing"], tuple(p["library"]["changed"].items()),
                p["library"]["owed"], len(p["library"]["lost"]))
        with self.state_cond:
            # a start time that moved is a seek, or the front ends' estimate drifting: either way
            # they get the state again (this PC's reports are exact, so 0.4 s is already a lot)
            seeked = (start is None) != (self.state_start is None) or \
                (start is not None and self.state_start is not None
                 and abs(start - self.state_start) > SEEK_SLACK_MS[bool(now.get("local"))])
            if mark != self.state_mark or seeked:
                self.state_mark, self.state_start = mark, start
                self.state_version += 1
                self.state_cond.notify_all()

    def run_event_tick(self) -> None:
        """Catches the changes nobody announced (a sleep timer counting down,
        the shell coming up); the announced ones arrive at once. Every so
        often the audio shell's row in Windows' volume mixer is named after
        the app (a browser's sound shows as the browser otherwise)."""
        labelled_at = 0.0
        while not self.stopping.wait(0.5):
            try:
                self.note_change()
                # every 5 s (about 10 ms each): a new session (the browser's audio process
                # restarted, another output device) shows as "Brave" until it is named
                if time.time() - labelled_at > 5 and self.shell.is_alive():
                    labelled_at = time.time()
                    self.label_mixer()
            except Exception:
                log.exception("event tick")

    def label_mixer(self) -> None:
        """The shell's sound as "TwistedPair" with the app's icon in the mixer
        (its session exists only while sound is open: tried again later)."""
        try:
            from . import audiosession
            pid = self.shell.pid()
            if pid:
                audiosession.label_tree(pid, "TwistedPair", audiosession.ICON_FILE)
        except Exception as e:              # noqa: BLE001  the mixer's label is never worth a crash
            log.debug("mixer label: %s", e)

    def state_payload(self) -> dict:
        with self.lock:
            page = dict(self.page)
            age = None if self.page_ts == 0 else round(self.page_age(), 1)
        logged_in, ended = self.tokens.logged_in, self.tokens.needs_login
        name = self.library.user_name() if logged_in else None
        return {
            "quitting": self.quitting,
            "logged_in": logged_in,
            "reading_login": self.tokens.reading,
            "ending": self.ending,
            "login_error": self.login_error or (errors.say(ended) if ended else None),
            "login_at": self.login_at,
            "user": {"name": name} if name else None,
            "online": self.api.online or not logged_in,     # nobody logged in: Spotify is not asked
            "trouble": self.trouble,
            "library": self.library.state(),
            "client_id_set": bool(self.tokens.client_id),
            "shell_alive": self.shell.is_alive(),
            "shell_pid": self.shell.pid(),
            "page_age": age,
            # how old the player's position is, for the UI to date it exactly
            # (it is up to 0.5 s old when the UI gets it; lyric lines need better)
            "state_age": None if self.page_ts == 0 else round(self.page_age(), 3),
            "ready": bool(page.get("ready")),
            "sdk_stalls": page.get("stalls"),
            "device_id": page.get("device_id"),
            "volume": self.cfg["volume"] if self.nothing_on() else page.get("volume"),
            "state": page.get("state"),
            "now": self.now_playing() or self.resting(),
            "queue_count": self.queue.count(),
            "queue_next": self.queue_next(),
            "queue_upcoming": self.queue_upcoming(),
            "spotify_upcoming": self.upcoming[1][:10],     # cached; refreshed once per song
            "history": list(self.history)[-HISTORY_SENT:],  # oldest first, before the current song
            "sleep": self.sleep_view(),
            "library_updated": self.library.updated,       # front ends reload their lists when this moves
            "version": self.state_version,
            "api": API_LEVEL,
        }

    def queue_next(self):
        """The song a skip will land on if it comes from the app's queue (the
        UI shows it the moment n is pressed), or None."""
        snap = self.queue.snapshot()
        return snap["handed_over"] or (snap["items"][0] if snap["items"] else None)

    def queue_upcoming(self, n: int = 5) -> list:
        """The next few songs from the app's queue, in play order (the UI uses
        them to show where several quick presses of n will land)."""
        snap = self.queue.snapshot()
        return ([snap["handed_over"]] if snap["handed_over"] else []) + snap["items"][:n]

    def now_playing(self):
        """What is playing anywhere: this PC's player when it is the active
        device, otherwise the account's playback as last polled. None if nothing."""
        with self.lock:
            s, volume, ts = self.page.get("state"), self.page.get("volume"), self.page_ts
        now = {**s, "device_name": self.cfg["device_name"], "volume": volume,
               "local": True, "fetched_at": ts} if s else self.remote
        going = self.start_at
        if s and going and s.get("uri") == going[0] and time.monotonic() < going[2]:
            now["position"] = going[1]  # on its way there (reach_place): the bar does not fall back to 0:00
        if not now or not now.get("uri"):
            return None                 # nothing, or a state without a song (the player just went quiet)
        liked_id = self.library.liked_id_for(now)      # also when Spotify plays a relinked copy
        return {**now, "liked": bool(liked_id), "liked_id": liked_id}

    # ---------- nothing plays: the song that did ----------

    def nothing_on(self) -> bool:
        return not self.page.get("state") and not self.remote

    def resting(self):
        """The song that played here last, paused where it stopped, while
        nothing plays anywhere; None: there is none."""
        s = self.last.song
        if not s or not self.tokens.logged_in:
            return None
        liked_id = self.library.liked_id_for(s)
        return {**{k: v for k, v in s.items() if k != "list"}, "paused": True, "resting": True, "local": True,
                "device_name": self.cfg["device_name"], "volume": self.cfg["volume"], "fetched_at": time.time(),
                "liked": bool(liked_id), "liked_id": liked_id}

    def just_left(self) -> bool:
        """Music was asked for a moment ago and the player has not reported it yet."""
        return time.monotonic() - self.rest_left < REST_LEFT_S

    def from_rest(self, name: str, arg):
        """A command while nothing plays anywhere. The volume, the place and
        the switches are set for the song that is shown; what asks for music
        plays it: (the reply, None), or (None, what to play)."""
        done = self.json(200, {"done": name})
        if name == "volume":
            self.cfg["volume"] = max(0, min(100, number(arg)))
            self.volume_changed_at = time.time()
            if self.page.get("ready"):          # (one that is not there yet gets it with its first report)
                self.send_volume()
            self.note_change()
            return done, None
        s = self.last.song
        if not s or not self.tokens.logged_in or self.just_left():
            return None, None
        if self.waiting_play is not None:       # something is chosen already, only the player is not there yet
            if not self.waiting_rest or name not in ("seek", "shuffle", "repeat"):
                return None, None
        if name == "seek":
            self.last.change(position=max(0, min(int(s.get("duration") or 0), number(arg))))
        elif name == "shuffle":
            self.last.change(shuffle=bool(arg))
        elif name == "repeat" and arg in REPEAT:
            self.last.change(repeat_mode=REPEAT[arg])
        elif name == "pause":
            pass
        elif name in ("play", "toggle"):
            return None, {**self.last.again(), "rest": True}
        elif name == "skip_to" and isinstance(arg, dict) and arg.get("uri"):
            queued = [t["uri"] for t in self.queue.snapshot()["items"]]
            if arg["uri"] in queued:            # one of the user's queue: those before it are passed over
                self.queue.skip(queued.index(arg["uri"]))
                return None, {**self.last.again(), "then_next": True}
            return None, self.last.again(arg["uri"])
        elif name in ("next", "prev"):
            if name == "next" and self.queue.count():       # the user's queue comes after a skip, as always
                return None, {**self.last.again(), "then_next": True}
            t = None if name == "prev" and (s.get("position") or 0) > 3000 else self.last.beside(name)
            return None, self.last.again((t or s)["uri"])
        else:
            return None, None
        self.note_change()
        return done, None

    def poll_remote(self):
        """Polls GET /me/player while this PC's player is not the active device;
        faster when the queue or the sleep timer is waiting for a track change."""
        while not self.stopping.is_set():
            r = self.remote or {}
            fast = self.queue.near_end(r.get("position"), r.get("duration")) or \
                bool(self.sleep and "end_of_track" in self.sleep)
            self.poll_now.wait(REMOTE_POLL_FAST if fast else REMOTE_POLL)
            self.poll_now.clear()
            if self.stopping.is_set():
                return
            if not self.tokens.logged_in:
                self.remote = None
                continue
            local = bool(self.page.get("state"))
            if local:
                self.check_paused_player()
                if self.api.online:
                    continue            # offline: ask all the same, so the connection's return is noticed
            try:
                p = self.api.get("/me/player")
            except Exception as e:
                if getattr(e, "kind", None) != "network":       # WebAPI says once that the connection is gone
                    log.warning("remote poll: %s", e)
                self.note_change()                              # offline, or the login has ended
                continue
            if local or not self.tokens.logged_in:              # (logged out while Spotify was asked)
                continue
            self.remote = normalize_remote(p) if p and p.get("item") else None
            if self.remote:
                self.on_playback(self.remote)
                if not self.remote["paused"]:           # music somewhere else: a song that failed here is history
                    self.clear_trouble("playback", "autoplay")
                    self.clear_trouble("not_ready", words=("player_restarted", "not_started"))
            self.note_change()

    def player_listed(self):
        """Whether Spotify lists this PC's player among the account's devices:
        True / False, None when it could not be asked. A refused play or an
        empty /me/player alone does not say the player was forgotten (a song
        removed from a list answers 404 too; a paused player can drop out of
        /me/player while still registered)."""
        device_id = self.page.get("device_id")
        if not device_id:
            return None
        try:
            devices = (self.api.get("/me/player/devices") or {}).get("devices") or []
        except Exception as e:
            log.warning("device list: %s", e)
            return None
        return any(d.get("id") == device_id for d in devices)

    def check_paused_player(self) -> None:
        """While this PC sits paused, ask Spotify now and then whether it still
        knows the player. After hours idle it forgets it while the SDK keeps
        saying it is connected (seen 2026-11-20 after 23 hours: every play
        failed until the app was restarted); a fresh page registers it again
        before the user presses anything."""
        st = self.page.get("state") or {}
        if not st.get("paused") or time.time() - self.paused_checked < PAUSED_CHECK_EVERY:
            return
        self.paused_checked = time.time()
        if self.player_listed() is not False:
            return
        log.info("Spotify no longer lists the paused player on this PC; registering it again")
        self.fresh_player()

    def fresh_player(self):
        """Reload the page so its player registers with Spotify again; returns
        the device id once it is ready (None if it did not come back in time).
        Plays that fail at once share one reload."""
        with self.reregister_lock:
            if time.time() - self.reregistered_at < REREGISTER_FRESH and self.page.get("device_id"):
                return self.page["device_id"]       # another play just had it done while this one waited
            old = self.page.get("page_id")
            self.leaving_page = (old, 0.0)      # asked for: not a page that broke down (its reports still count)
            reload = {"name": "reload", "arg": None}
            with self.cmd_cond:
                self.commands.append(reload)
                self.cmd_cond.notify_all()
            t0 = time.time()
            while time.time() - t0 < REREGISTER_WAIT and not self.stopping.is_set():
                pg = self.page
                if pg.get("page_id") != old and pg.get("ready") and pg.get("device_id"):
                    log.info("player registered again in %.1f s: %s", time.time() - t0, pg["device_id"])
                    self.reregistered_at = time.time()
                    return pg["device_id"]
                time.sleep(0.1)
            with self.cmd_cond:
                if reload in self.commands:     # never collected (a wedged page): a restarted shell must not get it
                    self.commands.remove(reload)
            log.warning("player did not register again within %.0f s", REREGISTER_WAIT)
            return None

    # ---------- the app-managed queue and the sleep timer ----------

    def hand_over(self, uri: str) -> None:
        """Give one song to Spotify's queue (PlayQueue calls this)."""
        self.api.post("/me/player/queue", params={"uri": uri, **self.target_device()})
        self.upcoming = (0.0, [])

    def on_playback(self, s: dict) -> None:
        """Every playback update, local (0.5 s) or remote (poll): drive the
        queue's hand-over and the sleep timer."""
        uri, pos, dur = s.get("uri"), s.get("position"), s.get("duration")
        if s.get("local", True) and self.steps.passing(uri):
            return                              # passed over on the way to another song: not heard, not in the history
        try:
            local = s.get("local", True)            # the remote poll's states say local False
            if local and self.tokens.logged_in and self.page.get("page_id") != self.leaving_page[0]:
                self.last.see(s)
            self.plays.observe(s, s.get("device_name") or (self.cfg["device_name"] if local else None), local)
        except Exception:
            log.exception("play log")
        with self.seen_lock:            # two reports at once (the page sends one with every change): one song change
            if uri != self.last_seen_uri:
                self.note_song_change(uri)
                self.last_seen_uri = uri
                self.last_seen = {"uri": uri, "id": s.get("id"), "name": s.get("name"),
                                  "artists": s.get("artists") or [], "album": s.get("album") or {},
                                  "duration": dur, "context_uri": s.get("context_uri")}
                self.upcoming = (0.0, [])       # Spotify's upcoming list moved on with the song
                # Fetch it once the song has been on for a second (not for every song
                # flashing past during fast skipping); the UI uses it for quick skips.
                if self.upcoming_timer:
                    self.upcoming_timer.cancel()
                self.upcoming_timer = threading.Timer(1.0, self.refresh_upcoming)
                self.upcoming_timer.daemon = True
                self.upcoming_timer.start()
                # the notification waits until the song has stayed on a while
                if self.notify_timer:
                    self.notify_timer.cancel()
                self.notify_timer = threading.Timer(NOTIFY_AFTER, self.notify_song)
                self.notify_timer.daemon = True
                self.notify_timer.start()
        # Once per song, as it nears its end: is the handed-over song really
        # still in Spotify's queue? (If not, it goes back into ours.)
        if self.queue.handed and dur and dur - (pos or 0) < 25_000 and (uri != self.verified_for or (
                self.queue.to_check() and time.time() - self.verified_at > VERIFY_EVERY)):
            self.verified_for, self.verified_at = uri, time.time()      # (a hand-over without an answer: until a look works)
            threading.Thread(target=self.verify_handed, daemon=True).start()
        try:
            self.queue.observe(uri, pos, dur)
        except Exception as e:
            log.warning("queue hand-over failed: %s", e)
        self.check_sleep(s)

    def note_song_change(self, uri: str) -> None:
        """Keep the history p goes back through (Spotify's own player remembers
        one or two songs) the way a browser keeps its back list: moving on adds
        the song left behind; going back (p, or a jump to an earlier song) cuts
        the list there instead. Adding the song left behind on the way back
        made the next p return to it, so spamming p bounced between two songs."""
        uris = [h["uri"] for h in self.history]
        back = uri in uris and (self.back_to == uri or uris[-1] == uri)
        self.back_to = None
        if back:
            cut = len(uris) - 1 - uris[::-1].index(uri)
            self.history = deque(list(self.history)[:cut], maxlen=HISTORY_KEEP)
        elif self.last_seen and (not uris or uris[-1] != self.last_seen["uri"]):
            self.history.append(self.last_seen)
        else:
            return
        self.save_recent()

    @staticmethod
    def load_recent() -> deque:
        try:
            with open(config.RECENT_FILE, encoding="utf-8") as f:
                items = [h for h in json.load(f) if isinstance(h, dict) and h.get("uri")]
        except (OSError, ValueError, TypeError):
            items = []
        return deque(items, maxlen=HISTORY_KEEP)

    def save_recent(self) -> None:
        """In a moment, off the report that brought the song: a burst of skips
        is one write. (Each writing at once, two of them met on the same file, and one failed.)"""
        with self.recent_lock:
            if self.recent_timer is None:
                self.recent_timer = threading.Timer(1.0, self.write_recent)
                self.recent_timer.daemon = True
                self.recent_timer.start()

    def write_recent(self) -> None:
        with self.recent_lock:
            if self.recent_timer is None:       # nothing to write
                return
            self.recent_timer.cancel()
            self.recent_timer = None
            try:
                secretstore.write_whole(config.RECENT_FILE, json.dumps(list(self.history), ensure_ascii=False).encode("utf-8"),
                                        sync=False)
                return
            except OSError as e:
                log.warning("could not save the recent songs, tried again: %s", e)
        self.save_recent()

    def verify_handed(self) -> None:
        """Ask Spotify for its queue and reconcile the handed-over song."""
        if not self.queue.handed:
            return
        try:
            self.upcoming = (0.0, [])
            upcoming = [t["uri"] for t in self.spotify_upcoming()]
        except Exception as e:
            log.warning("could not read Spotify's queue: %s", e)
            return
        now = self.now_playing()
        self.queue.reconcile(upcoming, now.get("uri") if now else None)

    def sleep_view(self):
        if not self.sleep:
            return None
        if "until" in self.sleep:
            return {"seconds_left": max(0, int(self.sleep["until"] - time.time()))}
        return {"end_of_track": True}

    def check_sleep(self, s=None) -> None:
        sl = self.sleep
        if not sl:
            return
        fire = False
        if "until" in sl:
            fire = time.time() >= sl["until"]
        elif s is not None:
            changed = s.get("uri") != sl["end_of_track"]
            ending = bool(s.get("duration")) and s["duration"] - (s.get("position") or 0) < 800
            fire = changed or ending
        if fire:
            self.sleep = None
            log.info("sleep timer: pausing")
            threading.Thread(target=self.api_cmd, args=({"name": "pause"},), daemon=True).start()

    def api_settings(self, a: dict):
        """Settings the daemon owns, changed from the app's Settings page:
        start with Windows, the media keys, notifications, the browser that
        plays the music (used from its next start on; at once when there was none)."""
        done = {}
        for key, value in a.items():
            if key == "start_with_windows":
                self.set_start_with_windows(bool(value))
            elif key == "media_keys":
                self.set_media_keys(bool(value))
            elif key == "notify_song_change":
                self.set_notify(bool(value))
            elif key == "browser":
                path = Path(str(value or "").strip().strip('"'))
                if value and (path.name.lower() not in BROWSER_EXES or not path.is_file()):
                    return self.fail(400, "bad_request", "no_browser_there")
                done[key] = str(path) if value else ""
                config.update(browser=done[key])        # saved first: the watchdog takes what the file says (look_for_browser)
                self.cfg["browser"] = done[key]
                if self.trouble and self.trouble["kind"] == "no_browser":
                    self.last_restart = time.time()     # its first page needs a while: the watchdog leaves it alone
                    threading.Thread(target=self.start_shell, name="shell-start", daemon=True).start()
                continue
            else:
                raise BadRequest(f"not a setting the background player keeps: {key}")
            done[key] = bool(value)
        return self.json(200, {"changed": done})

    def api_sleep(self, a: dict):
        what = a.get("set")
        if what == "off":
            self.sleep = None
        elif what == "end_of_track":
            now = self.now_playing()
            if not now:
                return self.fail(409, "bad_request", "nothing_playing")
            self.sleep = {"end_of_track": now["uri"]}
            self.poll_now.set()
        else:
            try:
                minutes = float(what)
            except (TypeError, ValueError):
                minutes = 0
            if not 0 < minutes <= 24 * 60:
                return self.fail(400, "bad_request", "bad_minutes")
            self.sleep = {"until": time.time() + minutes * 60}
        log.info("sleep timer: %s", self.sleep)
        return self.json(200, {"sleep": self.sleep_view()})

    def refresh_upcoming(self) -> None:
        try:
            self.spotify_upcoming()
        except Exception as e:                  # includes network timeouts
            log.warning("could not read Spotify's queue: %s", e)
        # lyrics for this song and the next, so they are there the moment it starts
        now = self.now_playing()
        upcoming = self.upcoming[1]
        self.lyrics.prefetch(song_of(now))
        self.lyrics.prefetch(song_of(self.queue_next() or (upcoming[0] if upcoming else None)))

    def api_cover(self, url: str):
        """An album cover for the UI (which never fetches anything itself):
        only from Spotify's picture servers, only JPEG, at most COVER_MAX bytes,
        cached in config.COVERS_DIR."""
        m = COVER_URL.match(url)
        if not m:
            return self.fail(400, "bad_request", "no_cover")
        path = config.COVERS_DIR / f"{m.group(1)}.jpg"
        try:
            return 200, path.read_bytes(), "image/jpeg"
        except OSError:
            pass
        try:
            with urlopen(Request(url, headers={"User-Agent": "TwistedPair"}), timeout=10) as r:
                data = r.read(COVER_MAX + 1)
        except Exception as e:
            return self.unfetched(e, "cover", "no_cover")
        if len(data) > COVER_MAX or not data.startswith(b"\xff\xd8\xff"):
            log.warning("cover: not a JPEG of a sensible size: %s", url)
            return self.fail(502, "spotify", "no_cover")
        config.COVERS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return 200, data, "image/jpeg"

    def api_resolve(self, url: str):
        """Where a spotify.link short link (a phone share) points: {"kind", "id"}.
        Only those hosts are asked; the answer is read for an open.spotify.com
        link (the redirect target, or the landing page's)."""
        if not links.is_short(url):
            return self.fail(400, "bad_request", "not_a_link")
        if not url.startswith("http"):
            url = "https://" + url
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 TwistedPair"}), timeout=10) as r:
                final = r.geturl()
                page = r.read(512 * 1024).decode("utf-8", "replace")
        except Exception as e:
            return self.unfetched(e, "short link", "dead_link")
        found = links.parse(final) or links.parse(links.find_open_link(page) or "")
        if not found:
            return self.fail(404, "gone", "dead_link")
        return self.json(200, {"kind": found[0], "id": found[1]})

    def set_start_with_windows(self, on: bool) -> None:
        autostart.set_enabled(on)
        self.cfg["start_with_windows"] = on
        config.update(start_with_windows=on)

    def sync_autostart(self) -> None:
        """The setting follows the Startup folder, never the other way round: a
        shortcut removed there (or never made) means off, and is not put back."""
        try:
            on = autostart.sync()
        except Exception as e:
            log.warning("start with Windows: %s", e)
            return
        if self.cfg.get("start_with_windows") != on:
            self.cfg["start_with_windows"] = on
            config.update(start_with_windows=on)

    def own_music(self) -> tuple:
        """What mixes and radio are made of: (the plays, Liked Songs, the user's playlists as last read)."""
        lists = {}
        for t in self.library.in_playlists()["items"]:
            lists.setdefault(t.get("playlist"), []).append(t)
        return self.plays.listened(400), self.library.get("liked")["items"], lists

    def make_mixes(self) -> list:
        """The day's mixes: made once a day (0.1 s now, 2 s with years of plays and 150 long playlists)."""
        day = time.strftime("%Y-%m-%d")
        if not self.library.read:               # Liked Songs and the playlists are still on their way: asked again later
            return []
        if self.mixes_of[0] != (day, self.library.account) or not self.mixes_of[1]:
            self.mixes_of = (day, self.library.account), mixes.mixes(*self.own_music(), time.time(), day)
        return [{**m, "tracks": self.library.enrich(m["tracks"])} for m in self.mixes_of[1]]

    def make_radio(self, sid: str) -> list:
        """A song and what goes with it, another choice each time. Its
        artist's other songs come from Spotify's search when they were not
        read before; without an answer the radio does without them."""
        plays, liked, lists = self.own_music()
        song = next((t for t in [*liked, *plays, *(t for s in lists.values() for t in s)] if t.get("id") == sid), None) \
            or self.library.track(sid)
        if not song:
            return []
        artist = next((a.get("id") for a in song.get("artists") or [] if isinstance(a, dict) and a.get("id")), None)
        more = []
        if artist:
            kept = self.library.kept_artist(artist)
            try:
                more = kept.get("tracks") if "songs" in kept.get("parts", ()) else self.library.artist(artist, part="songs")["tracks"]
            except (WebAPIError, auth.AuthError) as e:
                log.info("radio: no more songs of the artist: %s", e)
        return self.library.enrich(mixes.radio(song["uri"], [*plays, {**song, "played_at": 0, "heard": None}], liked, lists, more or []))

    def api_lyrics(self, q: dict):
        try:
            song = {"id": q["id"], "name": q["name"], "artists": json.loads(q.get("artists") or "[]"),
                    "album": q.get("album") or "", "duration": int(q.get("duration") or 0)}
            if not isinstance(song["artists"], list):
                raise ValueError("artists must be a list")
            return self.json(200, {"id": song["id"], **self.lyrics.get(song)})
        except (KeyError, ValueError) as e:
            raise BadRequest(f"lyrics: {type(e).__name__}: {e}") from e

    # ---------- steps to the next song (steps.py) ----------

    def songs_ahead(self) -> list:
        """The addresses of this song and the ones after it, as far as known:
        the player names two or three, Spotify's list goes on from there."""
        now = self.now_playing() or {}
        line = [now.get("uri")] + [t.get("uri") for t in now.get("next") or []]
        further = [t["uri"] for t in self.upcoming[1] or self.read_ahead]
        if line[-1] in further:
            line += further[further.index(line[-1]) + 1:]
        elif len(line) == 1:
            line += further
        return line

    def player_is_on(self) -> tuple:
        with self.lock:
            state, ts = self.page.get("state") or {}, self.page_ts
        with self.cmd_cond:
            pending = any(c["name"] == "next" for c in self.commands)
        return state.get("uri"), ts, pending

    def send_step(self) -> None:
        with self.cmd_cond:
            self.commands.append({"name": "next", "arg": None})
            self.cmd_cond.notify_all()

    def end_steps(self) -> None:
        """Something else is asked for: no more steps, also not one the player has not fetched yet."""
        self.steps.end()
        with self.cmd_cond:
            self.commands[:] = [c for c in self.commands if c["name"] != "next"]

    def walk_to(self, uri: str) -> bool:
        """To a song further on by real steps. False: it is not in the line known here."""
        mark = self.steps.ended                 # what is asked for while Spotify is asked below comes after this
        if self.steps.to(uri, self.songs_ahead(), mark):
            return True
        self.steps.grow([t["uri"] for t in self.read_ahead])
        if self.steps.to(uri, self.songs_ahead(), mark):
            return True
        self.upcoming = (0.0, [])
        try:
            self.steps.grow([t["uri"] for t in self.spotify_upcoming()])
        except (WebAPIError, auth.AuthError, OSError) as e:
            log.info("skip: the songs ahead could not be read: %s", e)
            return mark != self.steps.ended
        return self.steps.to(uri, self.songs_ahead(), mark)

    def play_directly(self, uri: str) -> None:
        """The wanted song, when the steps came to other ones. In a plain
        list it would be played alone, without the others: then the music
        stays where it came to."""
        if not (self.now_playing() or {}).get("context_uri") or not self.wants[0]:
            return
        try:
            self.play_from_here(uri)
            self.poll_now.set()
        except (WebAPIError, auth.AuthError, OSError) as e:
            log.warning("skip: %s", e)

    def play_from_here(self, uri: str, context=None) -> None:
        context = context or (self.now_playing() or {}).get("context_uri")
        with self.starting():
            if context:
                self.play_context({"context_uri": context, "offset_uri": uri})
            else:                               # not from a playlist / album: play just that song
                self.api.put("/me/player/play", params=self.target_device(), body={"uris": [uri]})

    @contextlib.contextmanager
    def starting(self):
        """Around every request that can start music. A pause that is asked
        for while it is on its way would stop the old song only, and the new
        one would play: then it is paused as soon as the request is through."""
        mark = self.quiets
        self.song_starts()
        try:
            yield
        finally:
            self.song_starts()
            if mark != self.quiets and not self.wants[0] and self.player_ready():
                with self.cmd_cond:
                    self.commands.append({"name": "pause", "arg": None})
                    self.cmd_cond.notify_all()
                self.hold_pause()

    def song_starts(self) -> None:
        self.started_at, self.started_clock = time.monotonic(), time.time()

    def report_is_old(self) -> bool:
        """What the player said last is from before the last change, or a pause is still being held."""
        with self.lock:
            at = self.page_ts
        return at < max(self.steps.sent_clock, self.started_clock) + 0.6 or self.holding is not None

    def just_changed(self) -> bool:
        """A song may still be loading in this PC's player."""
        return time.monotonic() - max(self.steps.sent_at, self.started_at) < PAUSE_HOLD

    def hold_pause(self) -> None:
        """Spotify's player loses a pause that comes while it loads a song
        (0.15 s after a next: always; measured 2026-12-30). So after one that
        close to a change it is looked whether it is quiet, and asked again."""
        if not self.just_changed():
            return
        me = self.holding = object()

        def look() -> None:
            sent, end = time.time(), time.time() + PAUSE_HOLD + 2
            quiet = None
            while time.time() < end and self.holding is me and not self.stopping.is_set():
                time.sleep(0.05)
                with self.lock:
                    state, at = self.page.get("state") or {}, self.page_ts
                if at < sent + 0.25 or not state:
                    continue                    # said before the pause could count
                if state.get("paused"):
                    quiet = quiet or time.time()
                    if time.time() - quiet > 1.0:
                        break
                else:
                    quiet, sent = None, time.time()
                    log.info("the pause was lost, asked again")
                    with self.cmd_cond:
                        if self.holding is not me:
                            return
                        self.commands.append({"name": "pause", "arg": None})
                        self.cmd_cond.notify_all()
            if self.holding is me:
                self.holding = None
        threading.Thread(target=look, name="hold-pause", daemon=True).start()

    def forget_ahead(self) -> None:
        """The order of what comes next is another one now (shuffle, repeat, another list): read again in a moment."""
        self.upcoming, self.read_ahead = (0.0, []), []
        timer = threading.Timer(1.5, self.refresh_upcoming)
        timer.daemon = True
        timer.start()

    def skip_to(self, a: dict):
        """The end of a burst of next / previous presses: go straight to that song in one
        step instead of loading every song in between (which froze playback).
        Returns the error reply of a step that was refused, or None."""
        uri = a.get("uri")
        now = self.now_playing()
        if not uri or not now or now["uri"] == uri:
            self.end_steps()                    # (it is on, maybe only in passing: then it stays)
            return
        snap = self.queue.snapshot()
        queued = ([snap["handed_over"]] if snap["handed_over"] else []) + snap["items"]
        queued_uris = [t["uri"] for t in queued]
        forward = a.get("way") == "next"        # the window says which way the presses went; an older one does not
        past = None if forward else next((h for h in reversed(self.history) if h["uri"] == uri), None)
        if uri in queued_uris:
            # one of the user's queued songs: skip there through Spotify's servers
            # one step at a time, so the queue keeps its order
            for _ in range(queued_uris.index(uri) + 1):
                step = self.api_cmd({"name": "next"})
                if step[0] >= 400:
                    return step
            return
        # shuffled: by steps, also to a song that was heard before (its place ahead counts, not the history)
        if past is None and a.get("way") != "prev" and not queued and now.get("shuffle") and now.get("local") and self.page.get("state") \
                and self.walk_to(uri):
            return
        self.end_steps()
        if past is not None:                    # back through the history
            self.back_to = uri                  # the history is cut there when it starts (note_song_change)
        else:                                   # forward, past any queued songs: they count as skipped
            self.queue.skip(len(queued))
        self.play_from_here(uri, (past or now).get("context_uri"))

    def spotify_upcoming(self) -> list:
        at, items = self.upcoming
        if time.time() - at > UPCOMING_CACHE:
            q = self.api.get("/me/player/queue") or {}
            items = [t for t in (norm_track(x) for x in q.get("queue") or []) if t]
            self.upcoming = (time.time(), items)
            self.read_ahead = items or self.read_ahead
        return items

    def api_queue(self):
        error = None
        try:
            then = list(self.spotify_upcoming())
            now = self.now_playing()
            self.queue.reconcile([t["uri"] for t in then], now.get("uri") if now else None)
        except auth.NotLoggedIn:
            raise
        except Exception as e:                  # the user's own queue shows all the same
            log.warning("could not read Spotify's queue: %s", e)
            then, error = [], errors.of(e)
        snap = self.queue.snapshot()
        if error:
            snap.update(error)                  # error (the words), status, retry_after, kind
        handed = snap["handed_over"]
        if handed:                          # it is in Spotify's list too; show it once
            for i, t in enumerate(then):
                if t["uri"] == handed["uri"]:
                    del then[i]
                    break
        return self.json(200, {**snap, "now": self.now_playing(), "then": then})

    @contextlib.contextmanager
    def a_change(self):
        """While something is changed: a stop waits for it (let_changes_end)."""
        with self.changing_lock:
            self.changing += 1
        try:
            yield
        finally:
            with self.changing_lock:
                self.changing -= 1
                self.changed_at = time.monotonic()

    def let_changes_end(self) -> None:
        """Before the player stops: a window that closes with it still sends
        the changes its screen showed, one after the other. A pause of
        CHANGE_PAUSE after the last means that there are no more."""
        end = time.monotonic() + LAST_CHANGE_WAIT
        while time.monotonic() < end:
            with self.changing_lock:
                if not self.changing and time.monotonic() - self.changed_at > CHANGE_PAUSE:
                    return
            time.sleep(0.02)

    def api_queue_action(self, a: dict):
        """Every answer has the queue as it is after it ("queue"). What a
        change did is in it as well, so a window can take it back: "taken",
        "added" or "moved", in the shapes of PlayQueue. A change the window
        gave a name ("change") is made once, however often it is asked for."""
        op, q, name = a.get("op"), self.queue, a.get("change")
        try:
            if op == "play_now":
                played = self.queue_play_now(int(a["index"]), a.get("uri") if isinstance(a.get("uri"), str) else None)
                if played[0] >= 400:
                    return played
                did = None
            elif isinstance(name, str) and name:
                did = q.once(name, lambda: self.queue_change(a))
            else:
                did = self.queue_change(a)
        except NotWaiting as e:
            log.info("queue %s: %s is not waiting any more", op, e)
            return self.fail(409, "changed", "not_waiting")
        except (KeyError, ValueError, IndexError, TypeError) as e:
            raise BadRequest(f"queue {op}: {type(e).__name__}: {e}") from e
        return self.json(200, {**(did or {}), "queue": q.snapshot()})

    def queue_change(self, a: dict):
        """One change to the queue; what it did, where the operation says it."""
        op, q, did = a.get("op"), self.queue, None
        passed = a.get("passed") if isinstance(a.get("passed"), int) else None
        uri = a.get("uri") if isinstance(a.get("uri"), str) else None
        if op in ("add", "play_next"):
            if not is_song(a["track"]):
                raise ValueError("not a song")
            did = q.put_in([a["track"]], first=op == "play_next")
        elif op == "take":
            did = q.take(given_rows(a, "rows", uri=str), passed, bool(a.get("if_there")))
        elif op == "put":
            did = q.put(given_rows(a, "rows", pos=int, track=dict), passed)
        elif op == "put_in":
            did = q.put_in(given_rows(a, "tracks", uri=str), given_before(a), bool(a.get("first")))
        elif op == "shift":
            before = given_before(a)
            rows = given_rows(a, "rows", uri=str, pos=int, **({} if before else {"to": int}))
            did = q.shift(rows, before, passed, bool(a.get("if_there")))
        elif op == "remove":
            q.remove(int(a["index"]), uri)
        elif op == "move":
            q.move(int(a["from"]), int(a["to"]), uri)
        elif op == "clear":
            did = q.clear()
        elif op == "insert":                    # several at once (index past the end: at the end)
            at = max(0, int(a["index"]))
            did = q.put([{"pos": at + i, "track": t} for i, t in enumerate(t for t in a["tracks"] if is_song(t))])
        elif op == "take_out":                  # undo of adding: those songs, the last ones added first
            q.take_out(list(a["uris"]), bool(a.get("from_end")), a.get("near"))
        else:
            raise BadRequest(f"unknown op {op}")
        return did

    def queue_play_now(self, index: int, uri: str = None):
        """Play a queued song right away. A song already handed to Spotify
        cannot be taken back, so it is skipped through first."""
        self.queue.to_front(index, uri)
        if self.queue.snapshot()["handed_over"]:
            self.api_cmd({"name": "next"})          # the handed-over song starts...
            for _ in range(30):                     # ...and leaves the queue once seen playing
                if not self.queue.snapshot()["handed_over"]:
                    break
                self.poll_now.set()
                time.sleep(0.1)
        return self.api_cmd({"name": "next"})       # hands the chosen song over, then skips to it

    def api_cmd(self, body: dict):
        name, arg = body.get("name"), body.get("arg")
        if not self.makes_sense(name, arg):
            log.warning("command %r with %r makes no sense", name, arg)
            return self.fail(400, "bad_request")
        if name == "retry_player":
            return self.retry_player()
        self.slept()                            # first of all: what is asked for now comes after the sleep
        if name in ("seek", "next", "prev", "skip_to", "play_context", "transfer"):
            self.start_at = None                # somebody wants another place, or another song
        if self.nothing_on():
            reply, music = self.from_rest(name, arg)
            if reply:
                return reply
            if music:
                reply = self.api_cmd({"name": "play_context", "arg": music})
                if reply[0] < 400 and music.get("then_next") and self.waiting_play is None:
                    return self.api_cmd({"name": "next"})
                return reply
            if name == "toggle" and self.just_left() and self.waiting_play is None:
                name = "pause" if self.wants[0] else "play"     # what the button showed
                body = {**body, "name": name}
        if name == "toggle" and self.hush is not None and self.page.get("state"):
            name = "pause" if self.plays_here() else "play"     # what the button showed, whatever the guard did meanwhile
            body = {**body, "name": name}
        playing = self.now_playing() if name == "toggle" else None
        if (name in STARTS or name in ("next", "prev")) and not (playing and not playing.get("paused")):
            self.end_hush()                     # somebody asks for music (a toggle that pauses does not)
            self.asked_at = time.time()
        if name in STARTS or name == "pause":
            later = self.wait_for_player(name, body)
            if later:
                return later
        local = bool(self.page.get("state"))
        if name == "toggle":
            # shortly after a change the player's report is old and a pause can get lost: what was asked for last counts
            wants, at = self.wants
            on = wants if self.just_changed() and self.report_is_old() and time.monotonic() - at < PAUSE_HOLD + 2 \
                else self.plays_here()
            if local and self.just_changed():
                name = "pause" if on else "play"
                body = {**body, "name": name}
            self.wants = not on, time.monotonic()
        elif name in STARTS or name in ("next", "prev", "pause"):
            self.wants = name != "pause", time.monotonic()
        if name in ("pause", "toggle") and not self.wants[0]:
            self.quiets += 1
        if name in ("play_context", "skip_to", "transfer", "play") and not local:
            self.rest_left = time.monotonic()   # from here on the song that rested is over (a refusal brings it back)
        if name == "prev":
            self.song_starts()
        if name in STARTS or name in ("next", "prev"):
            self.holding = None                 # a pause that is being held is over
        via_server = False
        if name == "next":
            self.verify_handed()                # a stale hand-over would block the queue
            try:
                self.queue.before_next()        # a skip goes to the user's queue first
            except Exception as e:
                log.warning("queue hand-over before skip failed: %s", e)
            # With a song in Spotify's queue, skip through Spotify's servers: they
            # take "add to queue" and "skip" in order. The player on this PC hears
            # about the queued song a moment later, so skipping there directly
            # landed on the playlist's next song instead.
            via_server = bool(self.queue.snapshot()["handed_over"])
        if name in STARTS - {"skip_to"} | {"pause", "prev"} or via_server:
            self.end_steps()
        if name == "next" and local and not via_server:
            self.steps.one(self.songs_ahead())
            return self.json(200, {"queued": name})
        if name in PAGE_COMMANDS and (local or name == "connect") and not via_server:
            with self.cmd_cond:
                self.commands.append({"name": name, "arg": arg})
                self.cmd_cond.notify_all()
            if name == "pause":
                self.hold_pause()
            return self.json(200, {"queued": name})
        try:
            if name == "skip_to":
                step = self.skip_to(arg or {})
                if step:
                    return step
                self.poll_now.set()
                return self.json(200, {"done": name})
            if name == "play_context":
                if (arg or {}).get("position_ms"):
                    self.start_at = (arg["only"], arg["position_ms"], time.monotonic() + 10, 0.0)
                with self.starting():
                    counts = self.play_context(arg or {})
                self.rest_left = time.monotonic()
                self.forget_ahead()
                self.poll_now.set()
                # starting other music may have emptied Spotify's queue
                threading.Timer(SETTLE_AFTER_PLAY, self.verify_handed).start()
                return self.json(200, {"done": name, **(counts or {})})
            if name == "queue":
                self.api.post("/me/player/queue", params={"uri": arg, **self.target_device()})
                return self.json(200, {"done": name})
            if name in ("play", "toggle") and not self.remote:
                name, arg = "transfer", None    # nothing playing anywhere: start here
            if name == "transfer":
                self.song_starts()              # a pause right after it is held on to
                device_id = arg or self.page.get("device_id")
                if not device_id:
                    return self.fail(409, "no_player", "not_started")
                try:
                    self.api.put("/me/player", body={"device_ids": [device_id], "play": True})
                except WebAPIError as e:
                    if e.status not in (400, 404) or device_id != self.page.get("device_id") \
                            or self.player_listed() is not False:
                        raise
                    log.warning("transfer to this PC refused (%s) and Spotify no longer lists the player; "
                                "registering it again", e)
                    device_id = self.fresh_player()
                    if not device_id:
                        raise
                    self.api.put("/me/player", body={"device_ids": [device_id], "play": True})
            elif name == "play":
                self.api.put("/me/player/play")
            elif name == "pause":
                self.api.put("/me/player/pause")
                if self.nothing_on():
                    self.hold_pause()           # the song may still be on its way to this PC's player
            elif name == "toggle":
                self.api.put("/me/player/play" if (self.remote or {}).get("paused") else "/me/player/pause")
            elif name == "next":
                with self.starting():
                    self.api.post("/me/player/next")
            elif name == "prev":
                with self.starting():
                    self.api.post("/me/player/previous")
            elif name == "seek":
                self.api.put("/me/player/seek", params={"position_ms": number(arg)})
            elif name == "volume":
                self.api.put("/me/player/volume", params={"volume_percent": max(0, min(100, number(arg)))})
            elif name == "shuffle":
                self.api.put("/me/player/shuffle", params={"state": "true" if arg else "false"})
                self.end_steps()
                self.forget_ahead()
            elif name == "repeat":
                if arg not in ("off", "context", "track"):
                    raise BadRequest("repeat arg must be off, context or track")
                self.api.put("/me/player/repeat", params={"state": arg})
                self.forget_ahead()
            else:
                raise BadRequest(f"unknown command {name}")
        except auth.AuthError as e:
            self.rest_left = 0.0
            return self.refused(e, name)
        except WebAPIError as e:
            if name in STARTS:
                self.rest_left = 0.0
            if e.status == 403 and (self.library.me or {}).get("product") in ("free", "open"):
                e.kind = "premium"                  # Spotify's text does not always say so; the account does
            elif e.kind == "no_player" and name == "transfer" and arg:
                e.words = "device_gone"
            return self.refused(e, name)
        except (KeyError, ValueError) as e:         # BadRequest too: this also runs without handle() around it
            log.warning("%s: %s: %s", name, type(e).__name__, e)
            return self.fail(400, "bad_request")
        self.poll_now.set()
        return self.json(200, {"done": name})

    @staticmethod
    def makes_sense(name, a) -> bool:
        """A command and its argument, looked at before anything is waited
        for or handed to the player page, where a fault would go unheard."""
        if name in ("seek", "volume"):
            return isinstance(a, (int, float)) or (isinstance(a, str) and a.strip().isdigit())
        if name not in ("play_context", "skip_to"):
            return isinstance(name, str)
        if not isinstance(a, dict):
            return False
        if a.get("uris"):
            return isinstance(a["uris"], list) and isinstance(a.get("offset") or 0, (int, float))
        return isinstance(a.get("context_uri") or a.get("uri"), str)

    def player_ready(self) -> bool:
        return bool(self.page.get("ready") and self.page.get("device_id"))

    def wait_for_player(self, name: str, body: dict):
        """A command that asks for music on this PC while its player is not
        ready yet (the app was just opened, the connection just came back):
        it waits up to PLAY_WAIT seconds on a thread of its own, and the
        reply says so at once, so the front end's next commands are not held
        up. What comes of it is in the state: the song, or a trouble. None:
        nothing to wait for, the command goes its usual way."""
        waiting = self.waiting_play is not None
        if name == "pause":
            if waiting:
                self.drop_waiting_play()
                return self.json(200, {"done": name})
            return None
        if name in ("play", "toggle") and waiting:      # the song that waits is the one to play
            return self.json(200, {"queued": name, "waiting": True})
        ticket = self.drop_waiting_play()               # the newest wish counts
        self.clear_trouble("playback", "autoplay")
        self.clear_trouble("not_ready", words=("not_started", "player_restarted"))
        r = self.remote
        nothing = not r and not self.page.get("state")
        here = {"play_context": not r or r.get("paused"), "transfer": not body.get("arg"),
                "play": nothing, "toggle": nothing}.get(name, False)
        if not here or self.player_ready():
            return None
        if not self.tokens.logged_in:
            return self.fail(401, "login", self.tokens.needs_login or "not_logged_in")
        if self.trouble and self.trouble["kind"] == "no_browser":
            return self.fail(409, "no_player", "no_browser")
        with self.ready_cond:
            newest = self.play_ticket == ticket         # else another one came in since: that one waits
            if newest:
                self.waiting_play = ticket
                self.waiting_rest = name == "play_context" and bool((body.get("arg") or {}).get("rest"))
        if newest:
            threading.Thread(target=self.play_when_ready, args=(body, ticket), name="play-waits", daemon=True).start()
        return self.json(200, {"queued": name, "waiting": True})

    def drop_waiting_play(self) -> int:
        """No play waits any more; the ticket for the next one."""
        with self.ready_cond:
            self.play_ticket += 1
            self.waiting_play = None
            self.ready_cond.notify_all()
            return self.play_ticket

    def play_when_ready(self, body: dict, ticket: int) -> None:
        log.info("%s waits for the player on this PC", body.get("name"))
        began = time.time()
        with self.ready_cond:
            self.ready_cond.wait_for(lambda: self.player_ready() or self.play_ticket != ticket
                                     or self.stopping.is_set(), timeout=PLAY_WAIT)
            if self.play_ticket != ticket or self.stopping.is_set():
                return
            self.waiting_play = None
        if self.slept() or time.time() - began > PLAY_WAIT + 3:
            log.info("%s dropped: the PC slept while it waited", body.get("name"))      # nobody waits for that music now
            return
        if not self.player_ready():
            log.warning("the player on this PC was not ready within %.0f s; %s dropped", PLAY_WAIT, body.get("name"))
            self.set_trouble("not_ready", "not_started")
            return
        a = body.get("arg") if isinstance(body.get("arg"), dict) else {}
        if a.get("rest") and self.last.song:
            body = {**body, "arg": self.last.again()}       # with the place and the switches as they are now
        status, reply, _ = self.api_cmd(body)
        if status < 400 and a.get("then_next"):
            status, reply, _ = self.api_cmd({"name": "next"})
        if status >= 400:                       # the front end has its reply already: the state says it
            r = json.loads(reply)
            self.set_trouble("account" if r["kind"] == "premium" else "playback", text=r["error"])

    def target_device(self) -> dict:
        """Where new playback goes: a device playing right now keeps it; else
        this PC. Returned as Web API query params; empty means "the active
        device". A paused state from Spotify is not enough to go by: after a
        while Spotify forgets which device was active and answers 404 to a
        play without a device (seen 2026-11-12: a double click after opening
        the app failed until the play word had made this PC active)."""
        device_id = self.page.get("device_id")
        if self.remote and not self.remote.get("paused") and self.remote.get("device_id") != device_id:
            return {}                   # playing elsewhere right now: stays there
        if self.page.get("state"):
            return {}                   # this PC is the active device already
        return {"device_id": device_id} if device_id else {}

    def play_on_device(self, params: dict, body: dict) -> dict:
        """PUT /me/player/play; a 404 (no active device) is retried on this PC,
        and a play this PC's player refuses is retried once it has registered
        with Spotify again (fresh_player). Returns the params the play went
        out with (a retry names this PC)."""
        try:
            self.api.put("/me/player/play", params=params, body=body)
            return params
        except WebAPIError as e:
            device_id = self.page.get("device_id")
            if not device_id or (params.get("device_id") or device_id) != device_id:
                raise
            if not params.get("device_id"):
                if e.status != 404:
                    raise
                log.info("play: no active device, playing on this PC")
                params = {"device_id": device_id}
                try:
                    self.api.put("/me/player/play", params=params, body=body)
                    return params
                except WebAPIError as e2:
                    e = e2
            # only a player Spotify no longer lists is reloaded: a refusal about
            # the request itself (a removed song, a bad context) stays an error
            if e.status not in (400, 404) or self.player_listed() is not False:
                raise e
            log.warning("play on this PC refused (%s) and Spotify no longer lists the player; "
                        "registering it again", e)
            device_id = self.fresh_player()
            if not device_id:
                raise e
            used = {"device_id": device_id}
            self.api.put("/me/player/play", params=used, body=body)
            return used

    def play_context(self, a: dict):
        """Start playback of a list at a given track. Of a plain list only
        PLAY_MAX songs go out with a play: {"played": n, "of": m} says so
        (None for a playlist, an album or Liked Songs: Spotify plays them whole).
        {"context_uri", "offset_uri"}: a playlist, album or Liked Songs context.
        {"uris", "offset"}: a plain list (search results, artist tracks).
        "shuffle": true / false sets the shuffle state to match, on the
        device that was just started (the UI's play and shuffle words)."""
        params = self.target_device()
        place = {"position_ms": int(a["position_ms"])} if a.get("position_ms") else {}
        if a.get("uris"):
            # One id Spotify does not know makes it refuse the whole list: those are left
            # out, and the start moves with them.
            start = int(a.get("offset") or 0)
            good = [isinstance(u, str) and ((links.parse(u) or ("",))[0] == "track" or bool(EPISODE.fullmatch(u))) for u in a["uris"]]
            uris = [u for u, ok in zip(a["uris"], good) if ok]
            if len(uris) < len(a["uris"]):
                log.warning("play: %d unplayable ids left out", len(a["uris"]) - len(uris))
                start = min(sum(good[:start]), len(uris) - 1)     # the chosen song, or the next good one
            if not uris:
                raise WebAPIError(400, "nothing in this list can be played on Spotify", words="unplayable")
            # the chosen song is always among them, with some of those above it for "previous"
            first = 0 if len(uris) <= PLAY_MAX else max(0, start - PLAY_BEFORE)
            some = uris[first:first + PLAY_MAX]
            used = self.play_on_device(params, {"uris": some, "offset": {"position": max(0, start - first)}, **place})
            self.last.list_played(some)
            self.shuffle_after_play(a, used)
            return {"played": len(some), "of": len(uris)}
        if a.get("context_uri") == "liked":
            a = {**a, "context_uri": f"spotify:user:{self.library.user_id()}:collection"}
        body = {"context_uri": a["context_uri"], **place}
        if a.get("offset_uri"):
            body["offset"] = {"uri": a["offset_uri"]}
        try:
            used = self.play_on_device(params, body)
        except WebAPIError as e:
            # Liked Songs as a context is not accepted everywhere; fall back to
            # its tracks as a list, starting at the chosen one.
            if e.status not in (400, 403, 404) or e.kind == "premium":
                raise
            liked = a["context_uri"].endswith(":collection")
            uris = [t["uri"] for t in self.library.get("liked")["items"]] if liked else []
            if a.get("only") and a["only"] not in uris:     # the playlist is gone, or the song from it: the song itself
                used = self.play_on_device(params, {"uris": [a["only"]], **place})
                self.last.list_played([a["only"]])
                self.shuffle_after_play(a, used)
                return None
            if not liked:
                raise
            start = uris.index(a["offset_uri"]) if a.get("offset_uri") in uris else 0
            some = uris[start:start + PLAY_MAX]
            used = self.play_on_device(params, {"uris": some, **place})
            self.last.list_played(some)
            self.shuffle_after_play(a, used)
            return {"played": len(some), "of": len(uris)}
        self.shuffle_after_play(a, used)
        return None

    def shuffle_after_play(self, a: dict, params: dict) -> None:
        """The shuffle state a play command asked for, on the device the
        play went to (the active one now, so no device is named when the
        play named none). A failure here must not undo the play: it is
        logged and the state shows what Spotify did."""
        if "shuffle" not in a:
            return
        want = bool(a["shuffle"])
        dev = {"device_id": params["device_id"]} if params.get("device_id") else {}
        try:
            self.api.put("/me/player/shuffle", params={**dev, "state": "true" if want else "false"})
        except (WebAPIError, auth.AuthError) as e:
            log.warning("shuffle after play: %s", e)
        try:
            if "repeat" in a:                   # a song taken up again: repeat as it was
                self.api.put("/me/player/repeat", params={**dev, "state": {v: k for k, v in REPEAT.items()}[a["repeat"]]})
        except (KeyError, WebAPIError, auth.AuthError) as e:
            log.warning("repeat after play: %s", e)

    def api_library(self, method: str, path: str, query: dict, body: bytes):
        lib = self.library
        try:
            parts = path.strip("/").split("/")          # ["api", "library", "liked"], ["api", "album", "<id>"]
            if method == "GET" and parts[1] == "library" and len(parts) == 3:
                if parts[2] == "saved":
                    return self.json(200, lib.saved())
                if parts[2] in KINDS:
                    return self.json(200, lib.get(parts[2]))
                if parts[2] == "in_playlists":
                    return self.json(200, lib.in_playlists())
            if (method, path) == ("POST", "/api/library/refresh"):
                lib.force_refresh = True
                lib.forget_spoken()
                lib.refresh_now.set()
                return self.json(200, {"refreshing": True})
            if (method, path) == ("POST", "/api/library/action"):
                a = asked(body)
                name = a["change"] if isinstance(a.get("change"), str) else None
                return self.json(200, lib.once(name, lambda: self.library_action(a, name)) or {"done": True})
            if method == "GET" and len(parts) == 3 and parts[1] == "playlist":
                return self.json(200, lib.playlist(parts[2]))
            kept = {"playlist": lib.kept_playlist, "album": lib.kept_album, "artist": lib.kept_artist}
            if method == "GET" and len(parts) == 4 and parts[1] in kept and parts[3] == "kept":
                return self.json(200, kept[parts[1]](parts[2]))          # no Spotify call: the last read
            if method == "GET" and len(parts) == 3 and parts[1] == "album":
                return self.json(200, lib.album(parts[2]))
            if method == "GET" and len(parts) == 3 and parts[1] == "track" and links.parse(f"spotify:track:{parts[2]}"):
                return self.json(200, lib.track(parts[2]))
            if method == "GET" and len(parts) == 3 and parts[1] == "artist":
                part = query.get("part") or None
                if part not in (None, "songs", "releases"):
                    raise BadRequest(f"no such part of an artist: {part}")
                return self.json(200, lib.artist(parts[2], int(query.get("offset") or 0), part))
            if method == "GET" and parts[1] in ("shows", "show") and len(parts) == (2 if parts[1] == "shows" else 3):
                kind = query.get("type") or "show"
                if kind not in SPOKEN or (len(parts) == 3 and not re.fullmatch(r"[A-Za-z0-9]{1,40}", parts[2])):
                    raise BadRequest("need type show|audiobook and an id")
                if len(parts) == 2:
                    return self.json(200, {"items": lib.shows(kind)})
                return self.json(200, lib.show(kind, parts[2], max(0, int(query.get("offset") or 0))))
            if (method, path) == ("GET", "/api/search"):
                kind = query.get("type", "track")
                if kind not in ("track", "album", "artist", "playlist", *SPOKEN) or not query.get("q"):
                    raise BadRequest("need q and type track|album|artist|playlist|show|audiobook")
                return self.json(200, lib.search(query["q"], kind, int(query.get("offset") or 0)))
        except (KeyError, ValueError, IndexError) as e:
            raise BadRequest(f"{type(e).__name__}: {e}") from e
        return self.fail(404, "bad_request", "unknown_route")

    def library_action(self, a: dict, change: str = None):
        """A change to the library. What it needs is looked at before Spotify
        is asked: a fault found afterwards would report a change as failed
        that was made."""
        op, lib = a.get("op"), self.library
        seen = a.get("snapshot") if isinstance(a.get("snapshot"), str) else None
        if op in ("save", "unsave") and "uris" in a:
            if not all(re.match(r"spotify:(track|album|artist):", u) for u in given_uris(a)):
                raise BadRequest("only songs, albums and artists can be saved")
            return lib.set_many(a["uris"], op == "save", a["items"] if isinstance(a.get("items"), list) else None)
        if op == "take_rows":
            uris = given_uris(a) if "uris" in a else None
            rows = given_rows(a, "rows", uri=str) if uris is None else None
            return lib.take_rows(given(a, "id", str), rows, uris, seen, bool(a.get("if_there")), change)
        if op == "put_rows":
            return lib.put_rows(given(a, "id", str), given_rows(a, "rows", pos=int, track=dict), seen, change)
        if op in ("add_rows", "make_playlist") and any(EPISODE.fullmatch(str(t.get("uri"))) for t in a.get("tracks") or []
                                                       if isinstance(t, dict)):
            raise BadRequest("episodes do not go into playlists here")
        if op == "add_rows":
            return lib.add_rows(given(a, "id", str), given_rows(a, "tracks", uri=str), given_before(a), seen,
                                bool(a.get("new_only")), change)
        if op == "move_rows":
            before = given_before(a)
            rows = given_rows(a, "rows", uri=str, pos=int, **({} if before else {"to": int}))
            return lib.move_rows(given(a, "id", str), rows, before, seen, bool(a.get("if_there")), change)
        if op == "make_playlist":
            return lib.make_playlist(given(a, "name", str), given_rows(a, "tracks", uri=str) if a.get("tracks") else [],
                                     change)
        if op in ("save", "unsave") and re.fullmatch(r"spotify:(show|audiobook):[A-Za-z0-9]{1,40}", str(a.get("uri"))):
            lib.keep_show(a["uri"], op == "save")
        elif op == "save":
            lib.set_saved(given(a, "uri", str), True, a.get("item"))
        elif op == "unsave":
            lib.set_saved(given(a, "uri", str), False)
        elif op == "create_playlist":
            return {"playlist": lib.create_playlist(given(a, "name", str))}
        elif op in ("remove_playlist", "restore_playlist"):
            given(given(a, "playlist", dict), "uri", str)
            lib.set_playlist_kept(a["playlist"], op == "restore_playlist")
        elif op == "rename_playlist":
            lib.rename_playlist(given(a, "id", str), given(a, "name", str))
        elif op == "describe_playlist":
            lib.describe_playlist(given(a, "id", str), given(a, "description", str))
        elif op == "add_items":
            lib.add_items(given(a, "id", str), given_uris(a), self.given_tracks(a))
        elif op == "remove_items":
            lib.remove_items(given(a, "id", str), given_uris(a), number(a["count"]) if a.get("count") else None)
        elif op == "insert_items":
            lib.insert_items(given(a, "id", str), given_uris(a), number(a.get("position")), self.given_tracks(a))
        elif op == "move_range":
            lib.move_range(given(a, "id", str), *(number(a.get(k)) for k in ("start", "length", "before")))
        elif op == "insert_item":
            lib.insert_item(given(a, "id", str), given(a, "uri", str), [number(p) for p in given(a, "positions", list)])
        elif op == "move_item":
            lib.move_item(given(a, "id", str), number(a.get("from")), number(a.get("to")))
        else:
            raise BadRequest(f"unknown op {op}")
        return None

    @staticmethod
    def given_tracks(a: dict):
        """The songs in full beside their uris. Only a help for the kept copy:
        what is no list of songs is left out, not refused."""
        return a["tracks"] if isinstance(a.get("tracks"), list) else None

    def api_devices(self):
        return self.json(200, self.api.get("/me/player/devices") or {"devices": []})

    def api_login(self):
        """The one place that opens the browser for a login."""
        # The client id may have been written to config.json after the daemon started.
        self.cfg = config.load()
        self.tokens.client_id = self.cfg["client_id"]
        if not self.tokens.client_id:
            return self.fail(400, "login", "no_client_id")
        url, verifier, state = auth.begin(self.tokens.client_id, self.redirect_uri)
        while len(self.pending_logins) > 4:     # pressed again and again: the last few pages all still work
            del self.pending_logins[next(iter(self.pending_logins))]
        self.pending_logins[state] = verifier
        self.login_error = None
        webbrowser.open(url)
        log.info("login started; browser opened")
        self.note_change()
        return self.json(200, {"url": url})

    def api_logout(self):
        """Log out: this PC's music stops, and the login and everything read
        for the account go, in memory and on disk. The play log, the queue
        and the settings stay. Music on another device is left alone."""
        self.drop_waiting_play()
        self.silence()
        self.library.finish(LAST_CHANGE_WAIT)   # a playlist half changed is finished under its own login
        self.library.settle()                   # ... and copies still to be put back get one more try
        with self.login_lock:
            self.logouts += 1
            self.pending_logins.clear()
            self.tokens.clear()
        self.library.forget_account()
        self.last.forget()
        if self.upcoming_timer:
            self.upcoming_timer.cancel()
        self.remote, self.upcoming, self.sleep = None, (0.0, []), None
        self.login_error = None
        self.was_playing = False
        self.clear_trouble(*PLAYER_TROUBLE)
        self.reload_page()                      # its player still holds a token; the fresh page waits for a login
        log.info("logged out")
        self.note_change()
        return self.json(200, {"done": True})

    # ---------- lifecycle ----------

    def watchdog(self):
        """Hides the shell window and restarts the shell if the page goes quiet."""
        while not self.stopping.is_set():
            try:
                # Right after a start the window appears within a second or two;
                # poll fast so it is hidden before anyone sees it.
                fresh = time.time() - max(self.started, self.last_restart) < 10
                if self.stopping.wait(0.2 if fresh else 3):
                    return
                self.slept()
                with self.shell_lock:       # a "Show player window" from the tray never gets stashed mid-way
                    hiding = self.cfg["hide_shell"] and not self.shell_shown
                    if hiding and self.shell.stash():
                        log.info("shell window stashed (off-screen, no taskbar button)")
                    if hiding and self.shell.return_focus():
                        log.info("keyboard focus handed back from the shell window")
                if self.volume_changed_at and time.time() - self.volume_changed_at > 2:
                    self.save_volume()
                if self.sleep and "until" in self.sleep:
                    self.check_sleep()          # timed sleep fires even with nothing reporting
                if self.trouble and self.trouble["kind"] == "no_browser":
                    self.look_for_browser()
                elif self.restart_due():
                    log.warning("no state from the player page for %ss; restarting the shell", STALE_AFTER)
                    with self.lock:
                        self.was_playing = self.plays_here()
                        self.page = {}
                    self.shell.stop()
                    with self.shell_lock:
                        self.shell_shown = False    # the new window starts off-screen like the first
                    self.start_shell()
                    self.last_restart = time.time()
            except Exception:
                log.exception("watchdog")

    def slept(self) -> bool:
        """Looked at before anything else is done: by the watchdog every 3 s,
        with every report of the page and every command. Whatever comes first
        after a sleep deals with it, so what is asked for then is always new."""
        with self.clock_lock:
            asleep, self.looked_at = time.time() - self.looked_at, time.time()
            if asleep <= WOKE_AFTER:
                return False
            self.woke_up(asleep)
            return True

    def woke_up(self, asleep: float) -> None:
        """The PC slept, or stood still for as long: what played then does not
        go on by itself, and what was pressed before it is not wanted any
        more. Spotify's player goes on once it is connected again, which can
        take minutes: until then the song from before the sleep is paused
        again (keep_quiet), unless somebody asks for music."""
        self.steps.end()                        # first, and before any other lock: a jump does not go on after a sleep
        log.info("nothing ran for %.0f s (sleep?): the music stays off until somebody asks for it", asleep)
        self.drop_waiting_play()
        self.page_ts = time.time()              # the page has just woken up as well: time to report
        st = self.page.get("state") or {}
        with self.cmd_cond:
            self.commands[:] = [c for c in self.commands if c["name"] not in STARTS | {"next", "prev"}]
            # a play pressed just before the sleep may still arrive, with any song
            any_song = time.time() - asleep - self.asked_at < ASKED_BEFORE
            old = self.hush                     # it woke up for a moment and slept again: the same guard goes on
            if not (self.plays_here() or any_song or old):
                return                          # nothing played, nothing was on its way: nothing can go on
            handed = self.queue.snapshot()["handed_over"]
            goes_on = {st.get("uri"), *(t.get("uri") for t in st.get("next") or [] if isinstance(t, dict)),
                       (handed or {}).get("uri")} - {None}
            self.hush = {"uris": goes_on | (old["uris"] if old else set()), "any": any_song or bool(old and old["any"]),
                         "since": time.monotonic(), "back_at": None, "probe_at": 0.0, "wait": PROBE_FIRST / 2, "quiet": False, "tries": 0}
            if self.plays_here():
                self.quiet_down()

    def keep_quiet(self) -> None:
        """With every report while the guard stands: see woke_up. (Under the
        lock of the commands: a play asked for meanwhile ends the guard before
        or after this, never in the middle, so no pause comes behind it.)"""
        with self.cmd_cond:
            hush, now, st = self.hush, time.time(), self.page.get("state") or {}
            if hush is None:
                return
            if st.get("uri") and not st.get("paused"):
                hush["back_at"] = None
                if hush["quiet"]:               # it had stopped and plays again
                    hush["quiet"], hush["tries"] = False, hush["tries"] + 1
                if hush["tries"] >= HUSH_TRIES or not (hush["any"] or st["uri"] in hush["uris"]):
                    self.end_hush()             # pressed on the phone again and again, or another song: somebody's choice
                else:
                    self.quiet_down()
                return
            hush["quiet"] = True
            answered = self.api.answered_at >= hush["since"]
            if not answered and now >= hush["probe_at"] and self.tokens.logged_in:
                hush["wait"] = min(PROBE_MAX, 2 * hush["wait"])     # rarer each time, and never again once it has answered
                hush["probe_at"] = now + hush["wait"]
                threading.Thread(target=self.probe_spotify, name="probe", daemon=True).start()
            if not (self.player_ready() and answered):
                hush["back_at"] = None          # not connected again yet, as far as anybody knows
            elif hush["back_at"] is None:
                hush["back_at"] = now
            elif now - hush["back_at"] > QUIET_FOR:
                self.end_hush()

    def probe_spotify(self) -> None:
        """Is Spotify there again? (While the page has a song nothing else asks.)"""
        try:
            self.api.get("/me/player", background=True)
        except (WebAPIError, auth.AuthError) as e:
            log.info("after the sleep, Spotify is not there yet: %s", e)

    def quiet_down(self) -> None:
        """(The caller holds cmd_cond.)"""
        if not any(c["name"] == "pause" for c in self.commands):
            self.hush_pause = {"name": "pause", "arg": None}
            self.commands.append(self.hush_pause)
            self.cmd_cond.notify_all()

    def end_hush(self) -> None:
        """Somebody asked for music: the guard goes, and its own pause with it
        when the player page has not collected that yet."""
        with self.cmd_cond:
            self.commands[:] = [c for c in self.commands if c is not self.hush_pause]
            self.hush = self.hush_pause = None

    def restart_due(self) -> bool:
        """The player page has gone quiet and the shell should be restarted.
        Not while a fresh profile is still downloading Widevine: a restart then
        interrupted it once and the player failed for good after."""
        since_start = time.time() - max(self.started, self.last_restart)
        if self.trouble_words == "browser_failed" and self.trouble and not self.shell.is_alive():
            return since_start > RESTART_COOLDOWN       # it never ran: there is no download to disturb
        stale = self.page_age() > STALE_AFTER and since_start > STALE_AFTER + 10 \
            and time.time() - self.last_restart > RESTART_COOLDOWN
        if stale and since_start < WIDEVINE_WAIT and not widevine_ready(config.SHELL_PROFILE_DIR):
            if not self.waiting_for_widevine:
                self.waiting_for_widevine = True
                log.info("waiting for Widevine to finish downloading before any restart")
            return False
        return stale

    def run_backfill(self) -> None:
        """Add the plays Spotify knows and the log does not (the daemon was off,
        or a song went by between two polls): soon after start, then every
        BACKFILL_EVERY seconds."""
        wait = 5
        while not self.stopping.wait(wait):
            wait = BACKFILL_EVERY
            if not self.tokens.logged_in:
                wait = 60
                continue
            try:
                items = (self.api.get("/me/player/recently-played", {"limit": 50}, background=True)
                         or {}).get("items") or []
                added = self.plays.backfill(items)
                if added:
                    log.info("play log: %d plays added from Spotify's recent plays", added)
            except Exception as e:
                log.warning("play log backfill: %s", e)
                wait = 120

    def set_notify(self, on: bool) -> None:
        self.cfg["notify_song_change"] = on
        config.update(notify_song_change=on)
        log.info("song-change notifications %s", "on" if on else "off")

    def notify_song(self) -> None:
        """A notification for the song that has stayed on NOTIFY_AFTER seconds
        (a fraction of a second: skipping through songs restarts the wait, so
        a flurry of skips shows only the song that stays; Windows would queue
        one toast per skipped song otherwise), and only while the UI is not
        on screen (its window closed or minimized)."""
        now = self.now_playing()
        if self.tray and self.cfg.get("notify_song_change") and now and not now.get("paused") \
                and now.get("uri") != self.notified_uri and not ui_on_screen():
            self.notified_uri = now["uri"]
            album = (now.get("album") or {}).get("name")
            self.tray.show_notification(now.get("name") or "", ", ".join(now.get("artists") or []) +
                                        (f" - {album}" if album else ""))

    def set_shell_shown(self, on: bool) -> None:
        """Tray, "Show player window": the hidden player on screen with a
        taskbar button, for anyone who wants to see what it is doing; off
        stashes it again (or, with hide_shell off, puts it back off-screen
        where it starts). Runs on its own thread: the calls wait on Brave's
        window, which must never hold up the tray."""
        with self.shell_lock:
            self.shell_shown = on
            if on:
                self.shell.show()
            elif self.cfg["hide_shell"]:
                self.shell.stash()
            else:
                self.shell.park()
        log.info("player window %s", "shown" if on else "hidden again")

    def set_media_keys(self, on: bool) -> None:
        """Media keys for this app only (True) or handed back to Windows."""
        self.media_keys.set_enabled(on)
        self.cfg["media_keys"] = on
        config.update(media_keys=on)

    def save_volume(self) -> None:
        self.volume_changed_at = None
        config.update(volume=self.cfg["volume"])

    def run(self) -> None:
        daemon = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _dispatch(self, method):
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                length, refused = self.asked_length(), None
                # who asks is looked at before the body is read: any web page can send one here
                if not daemon.allowed(method, parts.path, self.headers):
                    if time.monotonic() - daemon.refused_at > REFUSED_LOG_S:     # any page can send them without end
                        daemon.refused_at = time.monotonic()
                        log.warning("refused %s %s (host=%s origin=%s)", method, parts.path[:200],
                                    str(self.headers.get("Host"))[:100], str(self.headers.get("Origin"))[:100])
                    refused = daemon.fail(403, "bad_request", "forbidden")
                elif length is None:
                    refused = daemon.fail(400, "bad_request")
                elif length > BODY_MAX:
                    refused = daemon.fail(413, "bad_request", "too_big")
                if refused:
                    self.drop_body(length)
                    self.close_connection = True
                    self.reply(*refused, {"Connection": "close"})
                    return
                body = self.rfile.read(length) if length else b""
                try:
                    status, payload, ctype = daemon.handle(method, parts.path, query, body, self.headers)
                    extra = daemon.extra_headers(method, parts.path) if status == 200 else {}
                except Exception:
                    log.exception("%s %s", method, parts.path)
                    status, payload, ctype = daemon.fail(500, "internal")
                    extra = {}
                self.reply(status, payload, ctype, extra)

            def asked_length(self):
                """How long the body says it is; None when it does not say so in a way that makes sense."""
                if self.headers.get("Transfer-Encoding"):
                    return None
                text = (self.headers.get("Content-Length") or "0").strip()
                return int(text) if text.isascii() and text.isdigit() and len(text) < 16 else None

            def drop_body(self, length) -> None:
                """A little of a refused body is read and thrown away: closed on
                unread bytes, Windows cuts the line before the answer is read, and
                a window with an old key would not hear that it needs the new one."""
                left = min(length or 0, DRAIN_MAX)
                self.connection.settimeout(2)
                try:
                    while left > 0:
                        got = self.rfile.read(min(left, 65536))
                        if not got:
                            return
                        left -= len(got)
                except OSError:
                    pass

            def reply(self, status, payload, ctype, extra) -> None:
                self.send_response(status)
                if ctype:
                    self.send_header("Content-Type", ctype)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            def do_GET(self):
                self._dispatch("GET")

            def do_POST(self):
                self._dispatch("POST")

            def log_message(self, fmt, *args):
                pass    # request logging is noise; the daemon logs what matters

        # One daemon only. Python's server reuses the address, which on Windows
        # lets a second daemon bind the same port beside the first: requests
        # then land on either, and the key file belongs to one of them.
        # Without address reuse the bind itself says whether another daemon has
        # the port. One that is just stopping (a quit from the tray and the app
        # reopened at once) lets go of it within a second or two: the bind is
        # tried again for OTHER_DAEMON_WAIT; a daemon still holding it then is
        # a running one, and this one does not start.
        ThreadingHTTPServer.allow_reuse_address = False
        ThreadingHTTPServer.request_queue_size = 64      # a front end opening fires a dozen requests at once
        deadline = time.time() + RUNNING_DAEMON_WAIT       # (wait_for_port has waited already)
        while True:
            try:
                self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
                break
            except OSError as e:
                if time.time() > deadline:
                    log.error("port %s stays taken (%s): another daemon runs; not starting a second one", self.port, e)
                    return
                time.sleep(0.25)
        self.server.daemon_threads = True
        secretstore.save_json(config.API_KEY_FILE, {"key": self.api_key})
        log.info("daemon listening on 127.0.0.1:%s", self.port)
        # on a thread of its own: the front ends get their first answer without waiting for the browser
        threading.Thread(target=self.start_shell, name="shell-start", daemon=True).start()
        threading.Thread(target=self.watchdog, name="watchdog", daemon=True).start()
        threading.Thread(target=self.poll_remote, name="remote-poll", daemon=True).start()
        threading.Thread(target=self.library.run_refresher, args=(self.stopping, lambda: self.tokens.logged_in),
                         name="library", daemon=True).start()
        threading.Thread(target=self.library.run_releases, args=(self.stopping, lambda: self.tokens.logged_in),
                         name="releases", daemon=True).start()
        threading.Thread(target=self.run_backfill, name="backfill", daemon=True).start()
        threading.Thread(target=self.run_event_tick, name="events", daemon=True).start()
        self.media_keys.start()
        threading.Thread(target=self.sync_autostart, name="autostart", daemon=True).start()
        if self.cfg.get("tray", True):
            self.tray = Tray(self)
            self.tray.start()
        try:
            self.server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.stopping.set()
            if self.volume_changed_at:
                self.save_volume()
            self.plays.close()
            self.library.finish(LAST_CHANGE_WAIT)       # a playlist is not left half changed
            self.library.flush_playlists()
            self.queue.flush()
            self.write_recent()
            self.last.write()
            self.tokens.finish()
            self.media_keys.stop()
            if self.tray:
                self.tray.close()
            with self.shell_starting:           # not in the middle of its start: that browser would stay
                self.shell.stop()
            try:
                # the port last: a daemon waiting to start binds only now, so its browser
                # is never caught by this one's shell.stop, and it reads the saved volume
                self.server.server_close()
            except OSError:
                pass
            log.info("daemon stopped")

    def silence(self, wait: float = 0.6) -> None:
        """Pause this PC's playback and wait (briefly) until the player says it
        has: killing the browser mid-song cut the sound off with a crackle."""
        self.wants, self.quiets = (False, time.monotonic()), self.quiets + 1
        self.end_steps()
        st = (self.page or {}).get("state") or {}
        if not st or st.get("paused"):
            return
        with self.cmd_cond:
            self.commands.append({"name": "pause", "arg": None})
            self.cmd_cond.notify_all()
        end = time.time() + wait
        while time.time() < end:
            if ((self.page or {}).get("state") or {}).get("paused"):
                time.sleep(0.05)        # the audio's own fade-out
                return
            time.sleep(0.02)

    def stop(self, announce: bool = True) -> None:
        """Deliberate shutdown (tray Quit, the app menu's Quit and stop, `stop`).
        Announcing "quitting" for a moment first lets the open UI windows
        close as well; a restart (announce False) leaves them open to
        reconnect to the next daemon."""
        self.ending = True                  # a daemon waiting for the port hears that it is worth waiting
        if announce:
            self.quitting = True
            self.silence()              # the music stops first, cleanly (the browser is killed later)
            if self.tray:
                self.tray.close()       # the icon goes at once, not when everything else is done
            self.note_change()          # the open UI windows hear it at once and close with the player
            time.sleep(QUIT_ANNOUNCE)
        self.let_changes_end()
        self.stopping.set()
        self.poll_now.set()
        self.library.refresh_now.set()
        with self.cmd_cond:
            self.cmd_cond.notify_all()
        if self.server:
            self.server.shutdown()


def ui_on_screen() -> bool:
    """The UI's window is open and not minimized."""
    from .launch import find_ui_window, user32 as launch_user32
    hwnd = find_ui_window()
    return bool(hwnd) and not launch_user32.IsIconic(hwnd)


def setup_logging() -> None:
    handlers = [config.log_file(config.LOG_FILE)]
    if sys.stderr is not None:          # pythonw (windowless) has no stderr
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)


def wait_for_port(port: int) -> bool:
    """Until the last daemon has let go of the port, before anything is read:
    while it ends it still writes the login, the queue and the library, and a
    login read before that is one Spotify has replaced. False: a daemon that
    runs has it, or one that does not end."""
    start = time.time()
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return True
            except OSError:
                pass
        waited = time.time() - start
        ending = True                   # nobody answers any more: it is writing its last files
        try:
            ending = bool(client.call(port, "GET", "/api/state", timeout=2).get("ending"))
        except client.DaemonError:      # another key: a daemon that has just started, or is about to go
            ending = False
        except (client.DaemonDown, AttributeError):
            pass
        if waited > (OTHER_DAEMON_WAIT if ending else RUNNING_DAEMON_WAIT):
            log.error("port %s stays taken: another daemon runs; not starting a second one", port)
            return False
        time.sleep(0.25)


def main() -> None:
    setup_logging()
    launch.ensure_terminal_profile()      # in place before the first UI window opens
    if wait_for_port(int(config.load()["port"])):
        Daemon(config.load()).run()
