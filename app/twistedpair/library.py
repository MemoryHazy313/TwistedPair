"""The user's library and every other read or write of Spotify data (daemon side).

The UI never holds a Spotify token; it asks the daemon, which uses this module.

What the Web API allows this app (probed 2026-11-11):
- Playlist contents only through /playlists/{id}/items (entries under "item"),
  and only for playlists the user owns or collaborates on. Other people's
  playlists return 403: they can be played as a whole but not listed.
- No artist top tracks (403); artist "tracks" come from a search instead.
- Search and artist albums take at most 10 items per page.
- /me/playlists answers a page of 50 with no items at all (but the right
  "total", seen 2026-11-15; 10 and 20 work): it is read 20 at a time, and
  an empty page that claims items is an error, never an empty list (the
  refresh had saved "0 playlists" over the user's 11).
- Batch lookups (/tracks?ids, /artists?ids) and the old .../contains checks
  are refused; /me/library/contains?uris= works, and so do PUT/DELETE
  /me/library?uris= for liking tracks, saving albums and following artists.
- Playlist writes: POST /me/playlists, PUT /playlists/{id} (name, description),
  POST/PUT/DELETE /playlists/{id}/items (add with optional "position",
  reorder, remove {"items": [{uri}]}; removal takes every copy of the track).
- /browse/new-releases is refused (403): new releases come from one
  /artists/{id}/albums call per followed artist (newest first), once a day.
  Asking for all 54 followed artists in 27 s (one per 0.5 s) hit 429 and the
  limit lasted minutes (2026-11-11), so it is one artist every RELEASE_STEP
  seconds, and a 429 pauses the job (RATE_PAUSE or Spotify's Retry-After).
- A long 429 (seen: 15 hours, 2026-11-11) is remembered per endpoint by
  WebAPI, which then refuses without asking until it ends; the library
  refresh asks for one item per list first and re-reads only what changed.
- /me/top/tracks|artists work (50 max) but are not used: they rank by Spotify's taste
  score, not by plays (dropped 2026-11-11; the Top page counts the play log).
"""

import contextlib
import hashlib
import html
import json
import logging
import math
import threading
import time
from collections import Counter

from . import config, errors, secretstore
from .playqueue import find, places_for, range_moves, reordered, together, with_rows, without
from .webapi import LONG_WAIT, IncompleteList, WebAPI, WebAPIError

log = logging.getLogger(__name__)

REFRESH_EVERY = 600          # seconds between background refreshes of the library
# A refresh first asks one small page per list (its size and newest entry)
# and re-reads only the lists that changed: about 4 requests every 10 minutes
# instead of about 17 (615 liked songs are 13 pages). Everything is re-read
# anyway this often (a reorder or an edit elsewhere keeps the size and top).
FULL_REFRESH_EVERY = 6 * 3600
SEARCH_LIMIT = 10            # the most this app may ask for per search / artist-albums page
PLAYLISTS_LIMIT = 20         # /me/playlists: a page of 50 comes back empty (2026-11-15)
ARTIST_TRACK_PAGES = 2       # search pages used to build an artist's track list
KINDS = ("liked", "playlists", "albums", "artists")
RELEASES_EVERY = 86400       # seconds between checks of one artist's releases (a new follow: soon)
RELEASES_DAYS = 60           # how far back a release still counts as new
RELEASE_STEP = 120           # seconds between two artists' checks: 54 artists take about 2 hours a day
RATE_PAUSE = 600             # seconds the job stops after a 429 (longer if Spotify asks)
# Opening a playlist read it whole from Spotify every time: one request for the
# playlist and one per 50 songs, about 0.35 s each (3 to 10 requests, 1 to 4 s
# for the user's lists). The songs are kept by the playlist's snapshot_id (it
# changes with every edit), so an open shows the kept copy at once and asks
# only for the playlist; the songs are read again only when it changed. The
# playlists this app may list are read ahead in the background, one every
# PLAYLIST_READ_STEP seconds, when their snapshot differs from the kept copy.
PLAYLIST_READ_STEP = 5
KEPT_SAVE_DELAY = 10         # seconds a read waits for others before the kept playlists, albums, artists are written
LIBRARY_SAVE_DELAY = 2       # ... and a change of the library's own lists (a flurry of likes is one write)
KEPT_MAX = 200               # albums and artists kept, the ones not opened for longest dropped first
ARTIST_FRESH = 86400         # seconds an artist's name, picture and genres are taken as they were read
RETRY_UNREAD = 60            # seconds until the library is tried again when it could never be read yet
# An edit by this app is made in the kept copy too, so the next open needs no
# read. Spotify's answer gives only the snapshot after the edit: were the copy
# not the state right before it, wrong songs would be kept under the right
# snapshot for good. So the copy's snapshot is compared first (one small
# request), unless that was seen to be right this many seconds ago. Such a
# copy ("unsafe") is not trusted for a change that goes by places. And every
# copy edited here ("unchecked") is read again once, some time after the last
# edit: whatever happened elsewhere at the same moment is found then.
TOLD_FOR = 30.0                 # s a name or description given here stands over Spotify's answers
SURE_FOR = 30
HEAD_FIELDS = "snapshot_id,items(total),tracks(total)"      # of a playlist: enough to see whether it changed
SAVE_AT_ONCE = 40            # /me/library?uris= takes this many (Spotify's documentation)
# A change that has begun is not given up for a hiccup: the pauses before each
# next try, and when to look whether a request without an answer arrived.
TRY_AGAIN = (1, 3, 8)
LOOK_AFTER = (1, 2, 4, 8)
OWED_AGAIN = 20              # seconds until copies that could not be put back are tried again (then longer)
MADE_KEPT = 60               # answers kept for a window that asks for the same change again
CHANGES = KINDS + ("releases", "in_playlists")


# ---------- normalization: one shape per kind, used everywhere ----------

def _image(images):
    """A small image URL (the list is largest first)."""
    return images[-1]["url"] if images else None


def norm_track(t, added_at=None, album=None):
    if not t or t.get("type") not in (None, "track") or not t.get("uri"):
        return None
    alb = t.get("album") or album or {}
    release = alb.get("release_date") or alb.get("year") or ""
    return {
        "id": t.get("id"), "uri": t["uri"], "name": t.get("name") or "",
        "artists": [{"id": a.get("id"), "name": a.get("name") or ""} for a in t.get("artists") or []],
        "album": {"id": alb.get("id"), "uri": alb.get("uri"), "name": alb.get("name") or "",
                  "image": alb.get("image") or _image(alb.get("images")), "year": release[:4]},
        "duration": t.get("duration_ms") or 0, "explicit": bool(t.get("explicit")),
        "is_local": bool(t.get("is_local")), "added_at": added_at,
    }


# podcasts and audiobooks: (the saved ones, the key each stands under there, the parts of one)
SPOKEN = {"show": ("/me/shows", "show", "/shows/{}", "/shows/{}/episodes"),
          "audiobook": ("/me/audiobooks", None, "/audiobooks/{}", "/audiobooks/{}/chapters")}
SPOKEN_FRESH = 600              # s the list of saved ones is shown again without asking
SPOKEN_PAGE = 50                # episodes or chapters asked for at once


def norm_show(x, kind: str):
    """A podcast or an audiobook, in the shape of an album."""
    if not x or not x.get("id") or not x.get("uri"):
        return None
    by = x.get("publisher") or ", ".join(a.get("name") or "" for a in x.get("authors") or [])
    return {"id": x["id"], "uri": x["uri"], "name": x.get("name") or "", "type": kind,
            "artists": [{"id": None, "name": by}] if by else [], "year": "",
            "total_tracks": x.get("total_episodes") or x.get("total_chapters") or 0,
            "image": _image(x.get("images")), "description": x.get("description") or ""}


def norm_part(x, show: dict):
    """An episode or a chapter, in the shape of a song: its show stands for
    the album. played: how far it was heard, in ms; done: to its end."""
    if not x or not x.get("uri") or x.get("is_playable") is False:
        return None
    heard = x.get("resume_point") or {}
    return {"id": x.get("id"), "uri": x["uri"], "name": x.get("name") or "", "spoken": True,
            "artists": list(show.get("artists") or []),
            "album": {k: show.get(k) for k in ("id", "uri", "name", "image", "year", "type")},
            "duration": x.get("duration_ms") or 0, "explicit": bool(x.get("explicit")), "is_local": False,
            "added_at": x.get("release_date"), "played": heard.get("resume_position_ms") or 0,
            "done": bool(heard.get("fully_played"))}


def playlist_rows(raw: list) -> list:
    """A playlist's entries as songs, each with "pos", its real place in
    Spotify's list: entries this app leaves out (a podcast episode, a song
    that is gone) still count there, and moves and inserts go by it."""
    rows = ((i, norm_track(x.get("item"), x.get("added_at"))) for i, x in enumerate(raw))
    return [{**t, "pos": i} for i, t in rows if t]


def as_track(t, added_at=None):
    """A song as a front end sends it back (a row of some list, or what is
    playing, with artists by name beside artist_links) in norm_track's shape;
    None when it is not a song."""
    if not isinstance(t, dict) or not str(t.get("uri") or "").startswith(("spotify:track:", "spotify:local:")):
        return None
    if not isinstance(t["uri"], str) or not isinstance(t.get("name") or "", str):
        return None
    alb = t.get("album") if isinstance(t.get("album"), dict) else {}
    artists = t.get("artist_links") or t.get("artists")
    artists = artists if isinstance(artists, list) else []
    artists = [a if isinstance(a, dict) else {"name": str(a)} for a in artists if a]
    album_uri = alb.get("uri") if isinstance(alb.get("uri"), str) else None
    length = t.get("duration")
    return {
        "id": t.get("id") or (t["uri"].split(":")[2] if t["uri"].startswith("spotify:track:") else None),
        "uri": t["uri"], "name": t.get("name") or "",
        "artists": [{"id": a.get("id"), "name": a.get("name") or ""} for a in artists],
        "album": {"id": alb.get("id") or (album_uri.split(":")[-1] if album_uri else None), "uri": album_uri,
                  "name": alb.get("name") or "", "image": alb.get("image"), "year": alb.get("year") or ""},
        "duration": int(length) if isinstance(length, (int, float)) else 0, "explicit": bool(t.get("explicit")),
        "is_local": bool(t.get("is_local")), "added_at": added_at or t.get("added_at"),
    }


def is_file(t: dict) -> bool:
    """A file from the listener's PC: Spotify lets no app put one into a playlist."""
    return bool(t.get("is_local")) or str(t.get("uri")).startswith("spotify:local:")


class ListMoved(WebAPIError):
    """The playlist became another one just before our request; now: as it is."""

    def __init__(self, pid: str, now: dict):
        super().__init__(409, f"playlist {pid} changed while it was being changed here", kind="changed")
        self.now = now


def now_stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


RELINK_SLACK_MS = 2000      # a relinked copy is the same recording: its length differs by a second at most


def song_key(t) -> tuple:
    """A song by its name and first artist: the same song can play under
    another track id than the one in Liked Songs (Spotify relinks a track
    to the copy on another release, a single or a market's version). The
    key alone is not enough (another recording can share the name): the
    length must match too (liked_id_for)."""
    first = (t.get("artists") or [None])[0]
    first = first.get("name") if isinstance(first, dict) else first
    return ((t.get("name") or "").strip().lower(), (first or "").strip().lower())


def album_key(t) -> str:
    return ((t.get("album") or {}).get("name") or "").strip().lower()


def norm_album(a, added_at=None):
    if not a:
        return None
    return {
        "id": a.get("id"), "uri": a.get("uri"), "name": a.get("name") or "",
        "artists": [{"id": x.get("id"), "name": x.get("name") or ""} for x in a.get("artists") or []],
        "year": (a.get("release_date") or "")[:4], "total_tracks": a.get("total_tracks") or 0,
        "type": a.get("album_group") or a.get("album_type") or "album",
        "image": _image(a.get("images")), "added_at": added_at,
    }


def norm_artist(a):
    if not a:
        return None
    return {"id": a.get("id"), "uri": a.get("uri"), "name": a.get("name") or "",
            "genres": a.get("genres") or [], "image": _image(a.get("images"))}


def norm_playlist(p, me_id):
    if not p:
        return None
    owner = p.get("owner") or {}
    count = (p.get("items") or p.get("tracks") or {}).get("total")
    return {
        "id": p.get("id"), "uri": p.get("uri"), "name": p.get("name") or "",
        "owner_id": owner.get("id"), "owner_name": owner.get("display_name") or owner.get("id") or "",
        "own": owner.get("id") == me_id, "collaborative": bool(p.get("collaborative")),
        "public": p.get("public"), "total": count, "image": _image(p.get("images")),
        "description": p.get("description") or "", "snapshot_id": p.get("snapshot_id"),
    }


def shaped(kind: str, item: dict):
    """What a front end sent as the item of a like, a saved album or a follow, in the list's own shape."""
    if kind == "liked":
        return as_track(item, now_stamp())
    if not isinstance(item, dict) or not item.get("id") or not item.get("uri"):
        return None
    blank = norm_album({"id": None}, now_stamp()) if kind == "albums" else norm_artist({"id": None})
    return {k: item[k] if item.get(k) is not None and (v is None or isinstance(item[k], type(v))) else v
            for k, v in blank.items()}


def same_list(a: list, b: list) -> bool:
    """Equal but for added_at: our own like is stamped with this PC's clock, Spotify's a second later."""
    return a == b or [{**x, "added_at": None} for x in a] == [{**x, "added_at": None} for x in b]


class LateFile:
    """A cache file written a little after its contents changed: one write for
    a burst of changes, off the request that made them. Written to a temp name
    first, and in pieces: 10,000 liked songs turned into text in one go held
    every other thread up for 27 ms."""

    def __init__(self, path, contents, delay: float):
        self.path, self.contents, self.delay = path, contents, delay      # path, contents: called at the write
        self.lock, self.writing = threading.Lock(), threading.Lock()
        self.timer = None                   # a write is due

    def later(self) -> None:
        with self.lock:
            if self.timer is None:
                self.timer = threading.Timer(self.delay, self.write)
                self.timer.daemon = True
                self.timer.start()

    def now(self) -> None:
        self.later()
        self.write()

    def write(self) -> None:
        """What later() asked for (nothing when nothing did)."""
        with self.writing:
            with self.lock:
                if self.timer is None:      # written or dropped meanwhile
                    return
                self.timer.cancel()
                self.timer = None
            path = self.path()
            try:
                contents = self.contents()
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write("{")
                    for i, (key, value) in enumerate(contents.items()):
                        f.write((", " if i else "") + json.dumps(str(key)) + ": ")
                        if isinstance(value, list):
                            f.write("[")
                            for at in range(0, len(value), 200):
                                f.write((", " if at else "") + json.dumps(value[at:at + 200])[1:-1])
                            f.write("]")
                        else:
                            f.write(json.dumps(value))
                    f.write("}")
                secretstore.replace(tmp, path)
            except OSError as e:            # tried again a little later, and when the player stops
                log.warning("could not save %s, tried again: %s", path.name, e)
                self.later()

    def drop(self) -> None:
        """Nothing more is written, and the file goes (a logout)."""
        with self.writing:
            with self.lock:
                if self.timer is not None:
                    self.timer.cancel()
                    self.timer = None
            for p in (self.path(), self.path().with_suffix(".tmp")):
                try:
                    p.unlink(missing_ok=True)
                except OSError as e:        # held by another program: then at least nothing is left in it
                    log.warning("could not delete %s, it is emptied: %s", p.name, e)
                    try:
                        p.write_text("{}", encoding="utf-8")
                    except OSError as e2:
                        log.error("%s stays as it is: %s", p.name, e2)

    def read(self) -> dict:
        try:
            with open(self.path(), encoding="utf-8") as f:
                found = json.load(f)
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}


class Library:
    def __init__(self, api: WebAPI):
        self.api = api
        self.lock = threading.RLock()               # the data: held for moments, never while Spotify is asked
        self.me = None                              # who is logged in: id, display_name, product
        self.owner = None                           # whose lists these are (me is unknown for a moment after a login)
        self.account = 0                            # goes up with a logout: an answer still on its way is dropped
        self.data = {k: [] for k in KINDS}
        self.updated = 0.0                          # when a list last really changed
        self.changed = dict.fromkeys(CHANGES, 0)    # ... and how often each did: front ends reload just that one
        self.read = False                           # the library has been read from Spotify at least once
        self.own_writes = dict.fromkeys(KINDS, 0)   # moves at both ends of a change made here: see refresh
        self.refreshing = False
        self.refreshed_at = 0.0                     # when Spotify was last asked for all of it, and answered
        self.refreshes = 0                          # how many are over: "updated" moves only when a list changed
        self.failed = False                         # the last refresh did not get through
        self.refresh_now = threading.Event()
        self.force_refresh = False          # the next refresh re-reads everything (the user asked)
        self.fingerprints = {}              # list -> (size, newest entry) when it was last read
        self.full_at = 0.0                  # when everything was last read
        self.new_releases = {}                      # artist id -> {"checked": time, "items": [albums]}
        self.releases_paused_until = 0.0       # also when artist releases may be asked again at all
        # the last read of each: shown at once when it is opened again (/kept)
        self.playlists_kept = {}                    # id -> playlist, readable, tracks, size, snapshot_id
        self.albums_kept = {}                       # id -> album, tracks
        self.artists_kept = {}                      # id -> artist, read_at, albums..., tracks, parts
        self.artist_locks = {}                      # id -> lock: both halves of an artist page ask for them once
        self.editing = threading.RLock()            # one change to a playlist at a time, Spotify's answer included
        self.edits = {}                             # playlist id -> moves at both ends of a change made here
        self.sure_at = {}                           # playlist id -> when its kept copy was seen to be Spotify's
        self.spoken_changes = 0
        self.spoken = {}                            # "show" / "audiobook" -> (when asked, the saved ones)
        self.told = {}                              # playlist id -> (its name or description given here, until when it stands)
        self.replaced = {}                          # playlist id -> snapshots that changes made here have replaced
        self.taken = {}                             # uri -> song: those last taken out of playlists (undo)
        self.by_playlist = {}                       # playlist id -> (its songs, the finder's rows made of them)
        # compound changes (see there)
        self.for_account, self.for_owner = 0, None  # the account the change under way began with (see _mark_of)
        self.leaving = threading.Event()            # stopping or logging out: no more waiting in between
        self.owed = {}                              # playlist id -> songs taken out only to be put back, and for whom
        self.lost, self.lost_now = [], []           # songs Spotify did not take back: since the start, in this change
        self.begun = {}                             # change -> its request that got no answer yet
        self.made = {}                              # change -> its answer, or the error it ended with
        self.asking = {}                            # change -> lock, while it is being made
        self.owe_timer, self.owe_tries = None, 0
        folder = config.LIBRARY_CACHE.parent
        self.library_file = LateFile(lambda: config.LIBRARY_CACHE, self._library_contents, LIBRARY_SAVE_DELAY)
        self.releases_file = LateFile(lambda: config.RELEASES_CACHE, self._releases_contents, LIBRARY_SAVE_DELAY)
        self.playlists_file = LateFile(lambda: config.PLAYLISTS_CACHE, self._playlists_contents, KEPT_SAVE_DELAY)
        self.albums_file = LateFile(lambda: folder / "albums.json", lambda: self._copy(self.albums_kept),
                                    KEPT_SAVE_DELAY)
        self.artists_file = LateFile(lambda: folder / "artists.json", lambda: self._copy(self.artists_kept),
                                     KEPT_SAVE_DELAY)
        self.unfinished_file = LateFile(lambda: folder / "unfinished.json", self._unfinished_contents,
                                        LIBRARY_SAVE_DELAY)
        self.files = (self.library_file, self.releases_file, self.playlists_file, self.albums_file, self.artists_file,
                      self.unfinished_file)
        self._load_cache()
        self._load_unfinished()

    # ---------- cache ----------

    def _load_cache(self):
        """What the last run kept. A file that is broken, or holds something
        else than it should, is read again from Spotify: it must never keep
        the player from starting."""
        cached = self.library_file.read()
        try:
            for k in KINDS:
                items = cached.get(k)
                self.data[k] = [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []
            self.updated = float(cached.get("updated") or 0.0)
            self.read = bool(cached.get("read", self.updated))
            self.me = self._who(cached.get("me"))
            self.owner = cached.get("owner") or (self.me or {}).get("id")
            self.changed.update({k: int(v) for k, v in (cached.get("changed") or {}).items() if k in CHANGES})
            self.fingerprints = {k: tuple(v) for k, v in (cached.get("fingerprints") or {}).items()}
            self.full_at = float(cached.get("full_at") or 0.0)
        except (TypeError, ValueError, AttributeError) as e:
            log.warning("library cache unreadable, read again from Spotify: %s", e)
        artists = self.releases_file.read().get("artists")
        if isinstance(artists, dict):
            self.new_releases = {k: v for k, v in artists.items() if isinstance(v, dict)
                                 and isinstance(v.get("items"), list)}
        for pid, kept in self.playlists_file.read().items():
            if not isinstance(kept, dict) or not isinstance(kept.get("tracks") or [], list):
                continue
            if "size" not in kept:          # from before the songs carried their place ("pos")
                tracks = kept.get("tracks") or []
                if kept.get("readable") and (kept.get("playlist") or {}).get("total") != len(tracks):
                    continue                # some entries were left out: the places are not known, read it again
                kept = {**kept, "tracks": [{**t, "pos": i} for i, t in enumerate(tracks)], "size": len(tracks)}
            if isinstance(kept.get("playlist"), dict) and isinstance(kept.get("tracks"), list) and "readable" in kept:
                self.playlists_kept[pid] = kept
        self.albums_kept, self.artists_kept = (
            {k: v for k, v in file.read().items() if isinstance(v, dict) and isinstance(v.get(what), dict)
             and isinstance(v.get("tracks"), list)}
            for file, what in ((self.albums_file, "album"), (self.artists_file, "artist")))

    @staticmethod
    def _who(me):
        """Of Spotify's answer about the account only what is used here (it also has the e-mail address)."""
        return {k: me.get(k) for k in ("id", "display_name", "product")} if me and me.get("id") else None

    def _copy(self, kept: dict) -> dict:
        with self.lock:
            return dict(kept)

    def _library_contents(self) -> dict:
        with self.lock:
            return {**self.data, "updated": self.updated, "read": self.read, "changed": dict(self.changed),
                    "me": self.me, "owner": self.owner, "fingerprints": dict(self.fingerprints),
                    "full_at": self.full_at}

    def _releases_contents(self) -> dict:
        with self.lock:
            return {"artists": dict(self.new_releases)}

    def _playlists_contents(self) -> dict:
        with self.lock:
            listed = {p.get("id") for p in self.data["playlists"]}
            if listed - {None}:             # playlists gone from the library are not kept
                for pid in [k for k in self.playlists_kept if k not in listed]:
                    del self.playlists_kept[pid]
            return dict(self.playlists_kept)

    def flush_playlists(self):
        """The daemon is stopping: every write still waiting is done now."""
        for f in self.files:
            f.write()

    def _bump(self, *kinds) -> None:
        """These lists really changed (caller holds the lock)."""
        for k in kinds:
            self.changed[k] += 1
        if "playlists" in kinds and "in_playlists" not in kinds:
            own = {p.get("id") for p in self.data["playlists"] if p.get("own")} & set(self.playlists_kept)
            if own != set(self.by_playlist):            # one came or went: so did its songs
                self.changed["in_playlists"] += 1
        self.updated = max(time.time(), self.updated + 0.001)

    def state(self) -> dict:
        """What every front end hears of the library with the player's state."""
        with self.lock:
            return {"read": self.read, "refreshing": self.refreshing, "changed": dict(self.changed),
                    "owed": sum(len(o["rows"]) for pid, o in self.owed.items() if self._owing(pid)),
                    "lost": list(self.lost)}

    # ---------- whose library it is ----------

    def new_login(self) -> None:
        """Somebody logged in: read everything now (a first login used to show
        empty pages for up to 10 minutes). Another account than before: what
        was kept goes, as soon as Spotify has said who it is (read_me)."""
        with self.lock:
            self.me = None
            self.force_refresh = True
        self.refresh_now.set()

    def read_me(self) -> dict:
        account = self.account
        me = self._who(self.api.get("/me"))
        if not me:
            raise WebAPIError(200, "/me: an answer without an account")
        with self.lock:
            if account != self.account:
                return me
            other = self.owner and self.owner != me["id"]
            if other:
                log.info("another account: the last one's library is put away")
                self.account += 1               # what is still being read for the last one is dropped
                self._put_away()
            self.me, self.owner = me, me["id"]
        if other:                               # nothing of it stays on disk either
            for f in self.files:
                f.drop()
            self.library_file.later()
            if self.owed:
                self.unfinished_file.now()
        return me

    def _put_away(self) -> None:
        """Everything read for the account so far (caller holds the lock)."""
        self.data = {k: [] for k in KINDS}
        self.fingerprints, self.full_at = {}, 0.0
        self.new_releases = {}
        self.playlists_kept, self.albums_kept, self.artists_kept = {}, {}, {}
        self.sure_at, self.replaced, self.taken, self.by_playlist = {}, {}, {}, {}
        self.told, self.spoken = {}, {}
        self.begun, self.made, self.lost = {}, {}, []
        # copies still to be put back wait for this account's next login: which songs of which list, nothing else
        for o in self.owed.values():
            o["rows"] = [{"pos": r["pos"], "track": {"uri": r["track"]["uri"], "name": ""}} for r in o["rows"]]
            o["bare"], o["sure"] = True, False
        self.read = False
        self._bump(*CHANGES)

    def forget_account(self) -> None:
        """A logout: nothing of the account stays, in memory or on disk."""
        with self.lock:
            self.account += 1
            self._put_away()
            self.me = self.owner = None
            self.updated = 0.0
            self.force_refresh = False
            self.leaving.clear()
        for f in self.files:
            f.drop()
        if self.owed:
            self.unfinished_file.now()

    # ---------- reading the library ----------

    def user_id(self) -> str:
        me = self.me or self.read_me()
        return me["id"]

    def user_name(self):
        """The name on the account, when it is known already; no request."""
        me = self.me
        return (me.get("display_name") or me.get("id")) if me else None

    def fingerprint(self, kind: str):
        """One small request that changes when the list does (its size and
        newest entry), or None for a list that is cheaper to read whole."""
        if kind == "liked":
            d = self.api.get("/me/tracks", {"limit": 1}, background=True) or {}
            first = (d.get("items") or [{}])[0]
            return (d.get("total"), first.get("added_at"), (first.get("track") or {}).get("id"))
        if kind == "albums":
            d = self.api.get("/me/albums", {"limit": 1}, background=True) or {}
            first = (d.get("items") or [{}])[0]
            return (d.get("total"), first.get("added_at"), (first.get("album") or {}).get("id"))
        if kind == "artists":
            page = (self.api.get("/me/following", {"type": "artist", "limit": 1}, background=True) or {})["artists"]
            return (page.get("total"), ((page.get("items") or [{}])[0]).get("id"))
        return None                                 # playlists: one page holds them all

    def fetch(self, kind: str) -> list:
        if kind == "liked":
            raw = self.api.pages("/me/tracks", background=True, strict=True)
            return [t for t in (norm_track(x.get("track"), x.get("added_at")) for x in raw) if t]
        if kind == "playlists":
            me = self.user_id()
            return [p for p in (norm_playlist(x, me) for x in self.api.pages("/me/playlists", limit=PLAYLISTS_LIMIT,
                                                                               background=True, strict=True)) if p]
        if kind == "albums":
            raw = self.api.pages("/me/albums", background=True, strict=True)
            return [a for a in (norm_album(x.get("album"), x.get("added_at")) for x in raw) if a]
        if kind == "artists":                       # cursor-paged, unlike the others
            out, after = [], None
            while True:
                params = {"type": "artist", "limit": 50, **({"after": after} if after else {})}
                page = self.api.get("/me/following", params, background=True)["artists"]
                out += [a for a in (norm_artist(x) for x in page.get("items") or []) if a]
                after = (page.get("cursors") or {}).get("after")
                if not page.get("next") or not after:
                    return sorted(out, key=lambda a: a["name"].lower())
        raise ValueError(kind)

    def _unchanged(self, kind: str, mark) -> bool:
        """The list is as it was when it was last read. After a change made
        here the fingerprint is the one expected of it, without Spotify's own
        time stamp (None): the list need not be read again for that change."""
        known = self.fingerprints.get(kind)
        if mark is None or known is None:
            return False
        if len(known) == 3 and known[1] is None and (known[0], known[2]) == (mark[0], mark[2]):
            self.fingerprints[kind] = mark
        return self.fingerprints[kind] == mark

    def refresh(self, kinds=KINDS, force: bool = False) -> bool:
        """Re-read the lists that changed (all of them when forced, or after
        FULL_REFRESH_EVERY). Only a list that comes back different counts as
        a change: front ends reload on it, and unchanged ones reloading every
        10 minutes cost the listener their place in the list. False: the
        library has never been read and one of its lists still has not."""
        with self.lock:
            if self.refreshing:
                return True
            self.refreshing = True
            account = self.account
        read, missed, first = [], [], False
        try:
            full = force or time.time() - self.full_at > FULL_REFRESH_EVERY
            if full or not self.me:
                try:
                    self.read_me()              # the name or the plan may have changed, or the account
                except WebAPIError:
                    if not self.me:
                        raise
                account = self.account          # another account than before: this reads its library
            for kind in kinds:
                writes = self.own_writes[kind]
                mark = self.fingerprint(kind)
                if not full and self._unchanged(kind, mark):
                    continue
                try:
                    items = self.fetch(kind)
                except IncompleteList as e:     # Spotify sent an empty page: this list keeps what it had
                    log.warning("library refresh: %s kept as it was (%s)", kind, e)
                    missed.append(kind)
                    continue
                with self.lock:
                    if account != self.account:
                        return True
                    if writes != self.own_writes[kind]:
                        # changed here while it was being read: what was read may be from before that
                        log.info("library refresh: %s changed here meanwhile; read again next time", kind)
                        missed.append(kind)
                        self.fingerprints.pop(kind, None)
                        if not self.read:           # all it has now is that one change: not in 10 minutes, now
                            self.refresh_now.set()
                        continue
                    if kind == "playlists":
                        items = [self._newest(p) for p in items]
                    same = same_list(items, self.data[kind])
                    self.data[kind] = items         # first: _bump looks at which playlists are there now
                    if not same:
                        self._bump(kind)
                    if mark is not None:
                        self.fingerprints[kind] = mark
                read.append(kind)
            with self.lock:
                if account != self.account:
                    return True
                if full and set(kinds) == set(KINDS):
                    self.full_at = time.time()
                # "read" makes the pages say that an empty list is empty: only once every list is known
                first = not self.read and not missed
                self.read = self.read or first
                if first and not self.updated:      # an account with nothing in it has been read too
                    self.updated = time.time()
                whole = self.read
            if not missed and set(kinds) == set(KINDS):
                self.refreshed_at = time.time()
            if read:
                log.info("library refreshed (%s): %s", ", ".join(read),
                         ", ".join(f"{k} {len(self.data[k])}" for k in KINDS))
            return whole
        finally:
            self.refreshing = False
            self.refreshes += 1
            if (read or first) and account == self.account:
                self.library_file.now()             # on the refresher's own thread already

    def _newest(self, p: dict) -> dict:
        """A playlist as listed, or as it is after our own change when
        Spotify's list still names the snapshot from before it."""
        if p.get("snapshot_id") in self.replaced.get(p.get("id"), ()):
            mine = next((x for x in self.data["playlists"] if x.get("id") == p["id"]), None)
            return mine or p
        with self.lock:
            told = self._told(p.get("id"))
        return {**p, **told} if told else p

    def run_refresher(self, stopping: threading.Event, logged_in) -> None:
        """Background loop: refresh at start, every REFRESH_EVERY, and on
        request (a login, the connection coming back, the refresh word)."""
        first, soon = True, False
        while not stopping.is_set():
            if not first:
                self.refresh_now.wait(RETRY_UNREAD if soon else REFRESH_EVERY)
                self.refresh_now.clear()
            first = False
            if stopping.is_set():
                return
            if not logged_in():
                continue
            force, self.force_refresh = self.force_refresh, False
            self.settle()
            try:
                self.failed = soon = not self.refresh(force=force)
                self.settle()                       # a login that is known only now
            except Exception as e:
                self.failed = True
                # no connection: online_changed asks for the next try, but one that came back
                # while this one was still waiting for its time-out is heard too early
                soon = not self.read or getattr(e, "kind", None) == "network"
                self.force_refresh = self.force_refresh or force
                log.warning("library refresh failed: %s", e)
                continue
            self.read_playlists_ahead(stopping)

    def read_playlists_ahead(self, stopping: threading.Event) -> None:
        """Keep the songs of every playlist this app may list (own or
        collaborative) whose snapshot differs from the kept copy, one every
        PLAYLIST_READ_STEP seconds, so opening one shows its songs at once.
        Any error (a 429 above all) stops it until the next refresh."""
        with self.lock:
            todo = [p for p in self.data["playlists"] if (p.get("own") or p.get("collaborative"))
                    and p.get("snapshot_id") and p.get("id")
                    and ((self.playlists_kept.get(p["id"]) or {}).get("snapshot_id") != p["snapshot_id"]
                         or self._doubtful(self.playlists_kept[p["id"]], p))]
        for p in todo:
            if stopping.wait(PLAYLIST_READ_STEP) or self.refresh_now.is_set():
                return
            try:
                self.read_playlist(p["id"], dict(p), background=True)
            except Exception as e:
                log.warning("reading playlists ahead stopped: %s", e)
                return

    # ---------- new releases from followed artists ----------

    def releases(self) -> dict:
        """Releases of the last RELEASES_DAYS from the artists followed now, newest first."""
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - RELEASES_DAYS * 86400))
        with self.lock:
            followed = {a["id"] for a in self.data["artists"]}
            found = {}
            for arid, entry in self.new_releases.items():
                if arid in followed:
                    for al in entry["items"]:
                        if (al.get("release_date") or "") >= cutoff:
                            found.setdefault(al["id"], al)
            checked = sum(1 for arid in followed if arid in self.new_releases)
        items = sorted(found.values(), key=lambda al: al["release_date"], reverse=True)
        return {"items": items, "checked": checked, "followed": len(followed)}

    def check_next_artist(self) -> bool:
        """Check the followed artist whose releases are oldest, if one is due.
        True if a check ran."""
        with self.lock:
            due = [(self.new_releases.get(a["id"], {}).get("checked", 0), a["id"]) for a in self.data["artists"]]
        due = [d for d in due if time.time() - d[0] > RELEASES_EVERY]
        if not due:
            return False
        arid = min(due)[1]
        account = self.account
        page = self.api.get(f"/artists/{arid}/albums", {"include_groups": "album,single", "limit": SEARCH_LIMIT},
                            background=True)
        items = []
        for x in page.get("items") or []:
            album = norm_album(x)
            if album:
                album["release_date"] = x.get("release_date") or ""
                items.append(album)
        with self.lock:
            if account != self.account:
                return True
            before = self._release_ids()
            self.new_releases[arid] = {"checked": time.time(), "items": items}
            if self._release_ids() != before:
                self.changed["releases"] += 1
                self.library_file.later()       # the numbers are saved with the library
        self.releases_file.later()
        return True

    def _release_ids(self) -> list:
        return [al["id"] for al in self.releases()["items"]]

    def run_releases(self, stopping: threading.Event, logged_in) -> None:
        """Background loop: one followed artist every RELEASE_STEP seconds,
        each once a day (a newly followed one soon); a 429 pauses it."""
        while not stopping.wait(RELEASE_STEP):
            if logged_in():
                self.releases_tick()

    def releases_tick(self) -> None:
        """One step of run_releases."""
        if self.updated and time.time() >= self.releases_paused_until:
            try:
                self.check_next_artist()
            except WebAPIError as e:
                if e.status == 429:
                    pause = max(RATE_PAUSE, e.retry_after or 0)
                    self.releases_paused_until = time.time() + pause
                    log.warning("new releases: rate limited (Spotify asked %ss); pausing %ss", e.retry_after, pause)
                else:
                    log.warning("new releases check failed: %s", e)
            except Exception as e:
                log.warning("new releases check failed: %s", e)

    def get(self, kind: str) -> dict:
        with self.lock:
            return {"items": list(self.data[kind]), "updated": self.updated, "refreshing": self.refreshing,
                    "refreshes": self.refreshes, "refreshed_at": self.refreshed_at, "read": self.read}

    def liked_ids(self) -> set:
        with self.lock:
            return {t["id"] for t in self.data["liked"]}

    def lookup(self):
        """(liked ids, [(id, length)] by song_key), built once per change of
        Liked Songs: every change makes a new list (it is never edited in
        place), so the list itself says whether the maps are still right."""
        with self.lock:
            liked = self.data["liked"]
            cached = getattr(self, "_lookup", None)
            if cached and cached[0] is liked:
                return cached[1]
        ids = {t["id"] for t in liked}
        keys = {}
        for t in liked:
            keys.setdefault(song_key(t), []).append((t["id"], int(t.get("duration") or 0), album_key(t)))
        maps = (ids, keys)
        with self.lock:
            self._lookup = (liked, maps)
        return maps

    def liked_id_for(self, t: dict):
        """The id under which this song is in Liked Songs: its own, or that
        of the copy Spotify relinked it from (same name, first artist and
        length); None when it is not liked."""
        ids, keys = self.lookup()
        if t.get("id") in ids:
            return t["id"]
        length, album = int(t.get("duration") or 0), album_key(t)
        for lid, ldur, lalbum in keys.get(song_key(t), ()):
            # the same recording (its length), or the same song on the same album (a re-release
            # of it can be a few seconds longer); another album's song of the same name is not it
            if (length and ldur and abs(ldur - length) <= RELINK_SLACK_MS) or (album and album == lalbum):
                return lid
        return None

    def enrich(self, tracks: list) -> list:
        """Songs from the play log with liked_id where the song is in Liked
        Songs under any id (hearts show). Artists stay as the log has them:
        with their ids when it recorded them, else by name (the app looks
        such a name up through its song when it is clicked; guessing by the
        name alone opened another artist of the same name)."""
        out = []
        for t in tracks or []:
            t = dict(t)
            t["liked_id"] = self.liked_id_for(t)
            out.append(t)
        return out

    def saved(self) -> dict:
        """IDs in the library, for liked / saved / followed markers in the UI."""
        with self.lock:
            return {"tracks": [t["id"] for t in self.data["liked"]],
                    "albums": [a["id"] for a in self.data["albums"]],
                    "artists": [a["id"] for a in self.data["artists"]]}

    # ---------- pages ----------

    def kept_playlist(self, pid: str) -> dict:
        """The last read of a playlist, without asking Spotify ({} when it was
        never read): the page shows it while the fresh answer comes."""
        with self.lock:
            kept = self.playlists_kept.get(pid)
        return {**kept, "kept": True} if kept else {}

    def _told(self, pid: str) -> dict:
        """The name or description given here in the last TOLD_FOR seconds, or
        being given now: it stands over whatever Spotify answers, which may
        be from before it (caller holds the lock)."""
        facts, until = self.told.get(pid, ({}, 0))
        if facts and time.monotonic() > until:
            del self.told[pid]
            return {}
        return facts

    def _hold_facts(self, pid: str, facts: dict) -> None:
        """A playlist's name or description in the library and in its kept copy (caller holds the lock)."""
        kept = self.playlists_kept.get(pid)
        if kept and any(kept["playlist"].get(k) != v for k, v in facts.items()):
            self.playlists_kept[pid] = {**kept, "playlist": {**kept["playlist"], **facts}}
            self.playlists_file.later()
        self._update_entry(pid, facts)

    def playlist(self, pid: str) -> dict:
        """A playlist and its songs, with the name and description last given here."""
        out = self._playlist(pid)
        with self.lock:
            told = self._told(pid)
            if told:
                self._hold_facts(pid, told)
                out = {**out, "playlist": {**out["playlist"], **told}}
        return out

    def _playlist(self, pid: str) -> dict:
        """One request for the playlist, and its
        songs read again only when its snapshot_id differs from the kept copy."""
        edits = self.edits.get(pid, 0)
        meta = norm_playlist(self.api.get(f"/playlists/{pid}"), self.user_id())
        with self.lock:
            meta = {**meta, **self._told(pid)}
            if edits == self.edits.get(pid, 0) and meta.get("snapshot_id") not in self.replaced.get(pid, ()):
                self._hold_facts(pid, {k: meta[k] for k in ("name", "description")})       # changed on the phone: the lists show it too
            kept = self.playlists_kept.get(pid)
            if kept and meta.get("snapshot_id") and kept.get("snapshot_id") == meta["snapshot_id"] \
                    and not self._doubtful(kept, meta):
                if edits != self.edits.get(pid, 0):     # the answer may be from before a new name or description
                    return self._shown(kept)
                self.sure_at[pid] = time.monotonic()
                return self._shown(kept, meta)
            if kept and (edits != self.edits.get(pid, 0) or meta.get("snapshot_id") in self.replaced.get(pid, ())):
                return self._shown(kept)            # Spotify's answer is from before a change made here
        try:
            return self.read_playlist(pid, meta, edits=edits)
        except IncompleteList as e:                 # Spotify sent an empty page: the kept copy, if any
            if not kept:
                # nothing kept: the songs Spotify did send, as before the kept
                # copies (an error page showed none); not kept, being short
                log.warning("playlist %s: shown as sent, not kept (%s)", pid, e)
                raw = self.api.pages(f"/playlists/{pid}/items")
                return {"playlist": meta, "readable": True, "tracks": playlist_rows(raw), "size": len(raw)}
            log.warning("playlist %s: kept copy shown (%s)", pid, e)
            return self._shown(kept, meta)

    @staticmethod
    def _doubtful(kept: dict, meta: dict) -> bool:
        """A copy edited here that has not as many entries as Spotify counts:
        somebody added or removed a song elsewhere in the seconds before our
        change (SURE_FOR). A song swapped for another shows in no number: so
        any copy edited here is compared with Spotify's list once, a while
        after the last edit. The songs are read again (once: both marks are
        then gone)."""
        if kept.get("edited") and isinstance(meta.get("total"), int) and meta["total"] != kept.get("size"):
            return True
        return bool(kept.get("unchecked")) and abs(time.time() - kept["unchecked"]) > SURE_FOR

    @staticmethod
    def _shown(kept: dict, meta: dict = None) -> dict:
        return {"playlist": meta or kept["playlist"], "readable": kept["readable"], "tracks": kept["tracks"],
                "size": kept.get("size", 0)}

    def read_playlist(self, pid: str, meta: dict, background: bool = False, edits: int = None) -> dict:
        """Every song of a playlist from Spotify, kept under its snapshot_id
        (not when this app changed it meanwhile: the pages may be from both
        sides of the change). size: how many entries it has, those this app
        leaves out counted too."""
        edits = self.edits.get(pid, 0) if edits is None else edits
        account = self.account
        try:
            raw = self.api.pages(f"/playlists/{pid}/items", background=background, strict=True)
        except WebAPIError as e:
            if e.status != 403:
                raise
            out = {"playlist": meta, "readable": False, "tracks": [], "size": 0}
        else:
            out = {"playlist": meta, "readable": True, "tracks": playlist_rows(raw), "size": len(raw)}
        if meta.get("snapshot_id"):
            with self.lock:
                if account == self.account and edits == self.edits.get(pid, 0):
                    self._keep_playlist(pid, {**out, "snapshot_id": meta["snapshot_id"]})
                    self.sure_at.pop(pid, None)     # somebody else may have changed it between the pages
                    self.playlists_file.later()
        return out

    def forget_playlist(self, pid: str) -> None:
        """The kept songs of a playlist are out of date."""
        with self.lock:
            gone = pid in self.playlists_kept
            self._keep_playlist(pid, None)
            self.sure_at.pop(pid, None)
        if gone:
            self.playlists_file.later()

    def _keep(self, kept: dict, key: str, entry: dict, file: LateFile, account: int) -> None:
        """The last read of an album or artist, the KEPT_MAX opened last."""
        with self.lock:
            if account != self.account:
                return
            kept.pop(key, None)
            kept[key] = entry
            while len(kept) > KEPT_MAX:
                del kept[next(iter(kept))]
        file.later()

    def track(self, tid: str) -> dict:
        """One song (a pasted link); single lookups work, batch ones are refused."""
        return norm_track(self.api.get(f"/tracks/{tid}"))

    def kept_album(self, aid: str) -> dict:
        """The last read of an album without asking Spotify ({}: never read)."""
        with self.lock:
            kept = self.albums_kept.get(aid)
        return {**kept, "kept": True} if kept else {}

    def album(self, aid: str) -> dict:
        account = self.account
        a = self.api.get(f"/albums/{aid}")
        album = norm_album(a)
        raw = list((a.get("tracks") or {}).get("items") or [])
        if (a.get("tracks") or {}).get("next"):
            raw = self.api.pages(f"/albums/{aid}/tracks")
        tracks = [t for t in (norm_track(x, album=album) for x in raw) if t]
        out = {"album": album, "tracks": tracks}
        self._keep(self.albums_kept, aid, out, self.albums_file, account)
        return out

    def kept_artist(self, arid: str) -> dict:
        """The last read of an artist without asking Spotify ({}: never read).
        parts: which halves of the page it has ("songs", "releases")."""
        with self.lock:
            kept = self.artists_kept.get(arid)
        if not kept:
            return {}
        return {**{k: v for k, v in kept.items() if k != "read_at"}, "kept": True}

    def _artist(self, arid: str) -> dict:
        """The artist (name, picture, genres), asked for once for both halves
        of the page and again only after ARTIST_FRESH."""
        with self.lock:
            asking = self.artist_locks.setdefault(arid, threading.Lock())
        with asking:
            with self.lock:
                kept = self.artists_kept.get(arid) or {}
            if kept.get("artist") and time.time() - kept.get("read_at", 0) < ARTIST_FRESH:
                return kept["artist"]
            account = self.account
            artist = norm_artist(self.api.get(f"/artists/{arid}"))
            blank = {"albums": [], "albums_total": 0, "albums_offset": 0, "tracks": [], "albums_limited": None,
                     "parts": []}
            self._keep(self.artists_kept, arid, {**blank, **kept, "artist": artist, "read_at": time.time()},
                       self.artists_file, account)
            return artist

    def _keep_part(self, arid: str, part: str, found: dict, account: int) -> None:
        with self.lock:
            kept = self.artists_kept.get(arid)
            if kept:
                parts = [p for p in ("songs", "releases") if p == part or p in kept["parts"]]
                self._keep(self.artists_kept, arid, {**kept, **found, "parts": parts}, self.artists_file, account)

    def artist(self, arid: str, offset: int = 0, part: str = None) -> dict:
        """An artist's page. part "songs" or "releases" answers that half
        alone, so a page that asks for both shows whichever comes first."""
        out = {"artist": self._artist(arid)}
        if part != "songs":
            out.update(self._artist_releases(arid, offset))
        if part != "releases":
            out["tracks"] = self._artist_songs(arid, out["artist"]) if offset == 0 else []
        return {**out, "part": part} if part else out

    def _artist_releases(self, arid: str, offset: int) -> dict:
        account, page, limited = self.account, {}, None
        if time.time() < self.releases_paused_until:
            limited = self.releases_paused_until - time.time()
        else:
            try:
                page = self.api.get(f"/artists/{arid}/albums", {"include_groups": "album,single,compilation",
                                                                 "limit": SEARCH_LIMIT, "offset": offset})
            except WebAPIError as e:
                if e.status != 429:
                    raise
                limited = e.retry_after or RATE_PAUSE
                self.releases_paused_until = time.time() + limited      # the release job waits too
        found = {"albums": [a for a in (norm_album(x) for x in page.get("items") or []) if a],
                 "albums_total": page.get("total") or 0, "albums_offset": offset}
        if limited is not None:
            with self.lock:
                kept = self.artists_kept.get(arid) or {}
            if offset == 0 and "releases" in kept.get("parts", ()):     # those of the last visit rather than none
                found = {k: kept[k] for k in found}
        elif offset == 0:
            self._keep_part(arid, "releases", found, account)
        return {**found, "albums_limited": round(limited) if limited else None}

    def _artist_songs(self, arid: str, artist: dict) -> list:
        """Top tracks are refused for this app: a search by the artist's name instead."""
        account = self.account
        raw = self.api.pages("/search", {"q": f'artist:"{artist["name"]}"', "type": "track"},
                             limit=SEARCH_LIMIT, key="tracks", max_items=SEARCH_LIMIT * ARTIST_TRACK_PAGES)
        tracks = [t for t in (norm_track(x) for x in raw) if t and any(a["id"] == arid for a in t["artists"])]
        self._keep_part(arid, "songs", {"tracks": tracks}, account)
        return tracks

    # ---------- podcasts and audiobooks ----------

    def shows(self, kind: str) -> list:
        """The saved ones, asked for when their page is opened (nobody who has
        them switched off pays for them), then again after SPOKEN_FRESH."""
        with self.lock:
            at, items = self.spoken.get(kind, (0.0, None))
            if items is not None and time.monotonic() - at < SPOKEN_FRESH:
                return items
            number = self.spoken_changes
        account = self.account
        path, key, _one, _parts = SPOKEN[kind]
        raw = self.api.pages(path)
        items = [s for s in (norm_show(x.get(key) if key else x, kind) for x in raw if x) if s]
        with self.lock:
            if account == self.account and number == self.spoken_changes:
                self.spoken[kind] = time.monotonic(), items
        return items

    def show(self, kind: str, sid: str, offset: int = 0) -> dict:
        """A podcast or an audiobook with a page of its parts, the newest
        episodes first as Spotify has them. total: how many there are."""
        _path, _key, one, parts = SPOKEN[kind]
        show = norm_show(self.api.get(one.format(sid)), kind)
        page = self.api.get(parts.format(sid), {"limit": SPOKEN_PAGE, "offset": offset}) or {}
        return {"show": show, "tracks": [t for t in (norm_part(x, show or {}) for x in page.get("items") or []) if t],
                "total": page.get("total") or 0, "offset": offset, "more": bool(page.get("next"))}

    def keep_show(self, uri: str, on: bool) -> None:
        """A podcast or an audiobook saved, or not any more."""
        try:
            (self.api.put if on else self.api.delete)("/me/library", params={"uris": uri})
        finally:
            self.forget_spoken()            # the next look at the list asks Spotify

    def forget_spoken(self) -> None:
        with self.lock:
            self.spoken_changes += 1        # a read under way is from before
            self.spoken.clear()

    def search(self, q: str, kind: str, offset: int = 0) -> dict:
        d = self.api.get("/search", {"q": q, "type": kind, "limit": SEARCH_LIMIT, "offset": offset})[kind + "s"]
        norm = {"track": norm_track, "album": norm_album, "artist": norm_artist,
                "show": lambda x: norm_show(x, "show"), "audiobook": lambda x: norm_show(x, "audiobook"),
                "playlist": lambda p: norm_playlist(p, self.user_id())}[kind]
        return {"items": [x for x in (norm(i) for i in d.get("items") or []) if x],
                "total": d.get("total") or 0, "offset": offset}

    # ---------- writes ----------

    def set_saved(self, uri: str, saved: bool, item=None) -> None:
        """Like/unlike a track, save/remove an album, follow/unfollow an artist."""
        self._set_some([uri], saved, [item])

    def set_many(self, uris: list, saved: bool, items: list = None) -> dict:
        """The same for many, in a few requests (one per song got this app
        blocked for hours). The first given ends up on top, so the last ones
        go first. A group Spotify does not take is tried by halves.
        Answer: "done", the uris that went through; an error carries it as
        its part, and the others are "left"."""
        items = list(items or [])[:len(uris)]
        items += [None] * (len(uris) - len(items))
        todo, seen = {}, set()
        for u, x in zip(uris, items):
            if u not in seen:
                seen.add(u)
                todo.setdefault(u.split(":")[1], []).append((u, x))
        groups = [some[i:i + SAVE_AT_ONCE] for some in todo.values() for i in range(0, len(some), SAVE_AT_ONCE)]
        if saved:
            groups.reverse()
        done, refused, error = [], [], None
        while groups:
            some = groups.pop(0)
            try:
                self._set_some([u for u, _x in some], saved, [x for _u, x in some])
                done += [u for u, _x in some]
            except Exception as e:
                if getattr(e, "status", None) == 400 and len(some) > 1:
                    half = len(some) // 2           # by halves: 40 single ones at once is what gets an app blocked
                    groups[:0] = [some[half:], some[:half]] if saved else [some[:half], some[half:]]
                    continue
                error = e
                if getattr(e, "status", None) == 400:       # this one never; the others all the same
                    refused.append(some[0][0])
                    continue
                refused += [u for g in [some, *groups] for u, _x in g]
                break
        if error is not None:
            error.unsure = False                # asked again, a like is the same like
            if done:
                error.part = {"done": done}
                error.left = refused
            raise error
        return {"done": done}

    def _set_some(self, uris: list, saved: bool, items: list) -> None:
        """One request for songs (or albums, or artists) of one kind."""
        kind = {"track": "liked", "album": "albums", "artist": "artists"}[uris[0].split(":")[1]]
        given = [shaped(kind, x) if saved and x else None for x in items]
        new = [x for x in given if x]
        account = self.account
        with self.lock:
            self.own_writes[kind] += 1
        try:
            (self.api.put if saved else self.api.delete)("/me/library", params={"uris": ",".join(uris)})
            with self.lock:
                if account != self.account:
                    return
                before, released = self.data[kind], self._release_ids()
                gone = set(uris)
                items = [x for x in before if x["uri"] not in gone]
                delta = len(items) - len(before)
                if new:
                    items[:0] = new
                    delta += len(new)
                    if kind == "artists":           # that list goes by name
                        items.sort(key=lambda a: a["name"].lower())
                self.data[kind] = items
                self._expect(kind, delta, items)
                if new or delta:
                    self._bump(kind)
                if self._release_ids() != released:     # releases show for followed artists only
                    self.changed["releases"] += 1
        finally:
            with self.lock:
                self.own_writes[kind] += 1
        if saved and len(new) < len(uris):          # we lack the full object: that list is read again
            self.refresh_now.set()
        self.library_file.later()

    def _expect(self, kind: str, delta: int, items: list) -> None:
        """The fingerprint Spotify's list has after a change made here, so the
        next refresh need not read the whole list again for it (615 liked
        songs are 13 requests). None in place of Spotify's time stamp, which
        is not known; anything unsure and the list is read again."""
        known = self.fingerprints.pop(kind, None)
        top = items[0] if items else {}
        whole = not top or (kind == "liked" and (top.get("album") or {}).get("id") and top.get("duration")) \
            or (kind == "albums" and top.get("total_tracks"))
        # (which of several songs liked in one request Spotify puts on top is not known)
        if known and len(known) == 3 and isinstance(known[0], int) and (delta == 1 or delta < 0) and whole:
            self.fingerprints[kind] = (known[0] + delta, None, top.get("id"))

    def create_playlist(self, name: str) -> dict:
        account, me = self.account, self.user_id()      # asked first: a look that fails after the playlist is there
        p = norm_playlist(self.api.post("/me/playlists", body={"name": name, "public": False}), me)     # made two of them
        with self.lock:
            if account == self.account:
                self.own_writes["playlists"] += 1
                p["total"] = p["total"] or 0
                self.data["playlists"] = [p, *self.data["playlists"]]
                self._bump("playlists")
                if p.get("snapshot_id"):            # known to be empty: songs put in need no read
                    self._keep_playlist(p["id"], {"playlist": p, "readable": True, "tracks": [], "size": 0,
                                                  "snapshot_id": p["snapshot_id"]})
                    self.sure_at[p["id"]] = time.monotonic()
                    self.playlists_file.later()
        self.library_file.later()
        return p

    # ---------- changes to a playlist, made in the kept copy too ----------

    def _sure_of(self, pid: str, ask: bool = False):
        """The kept copy when it is what Spotify has right now, else None (see
        SURE_FOR). ask: look in any case, and take no copy that was edited
        without looking."""
        with self.lock:
            kept = self.playlists_kept.get(pid)
            sure_at = self.sure_at.get(pid)
        if not kept or not kept.get("readable") or not kept.get("snapshot_id"):
            return None
        if ask and kept.get("unsafe"):
            return None
        if not ask and sure_at is not None and time.monotonic() - sure_at < SURE_FOR:
            return kept
        try:
            now = self.api.get(f"/playlists/{pid}", {"fields": HEAD_FIELDS}, background=True) or {}
        except WebAPIError as e:
            if e.kind == "network":
                raise                       # the change itself would only wait for the same timeout again
            return None
        total = (now.get("items") or now.get("tracks") or {}).get("total")
        if now.get("snapshot_id") in self.replaced.get(pid, ()):
            return kept                     # Spotify's answer is from before our own last change
        return kept if now.get("snapshot_id") == kept["snapshot_id"] and not (
            kept.get("edited") and isinstance(total, int) and total != kept["size"]) else None

    def _change(self, pid: str, requests: list, edit, delta: int = 0) -> None:
        """Send a change to a playlist (requests: functions, one after the
        other) and make it in the kept copy. edit(tracks, size) returns the
        songs after it and how many entries the playlist then has, or None
        when that cannot be told: the copy is then forgotten and read again,
        as it is when it was not the state right before the change."""
        if self._owing(pid):                    # copies still to be put back count in every place after them
            with self._changing(pid):
                self._settled(pid, self._as_it_is(pid))
        with self.editing:
            looked = time.monotonic() - self.sure_at.get(pid, -SURE_FOR) >= SURE_FOR
            kept, account = self._sure_of(pid), self.account
            self._edited(pid)
            done, answer = 0, None
            try:
                for send in requests:
                    answer = send()
                    done += 1
            except Exception as e:
                status = getattr(e, "status", None)
                if done or not status or status >= 500:     # part of it, or nobody knows: Spotify is asked next time
                    self.forget_playlist(pid)
                if done:
                    e.part = {"requests": done}
                raise
            finally:
                self._edited(pid)
            snapshot = answer.get("snapshot_id") if isinstance(answer, dict) else None
            try:
                after = edit(kept["tracks"], kept["size"]) if kept and snapshot else None
            except Exception:               # Spotify has made the change: an error now would have it made twice
                log.exception("playlist %s: the kept copy could not follow a change", pid)
                after = None
            with self.lock:
                if account != self.account:
                    return
                entry = next((p for p in self.data["playlists"] if p.get("id") == pid), None)
                old = {x.get("snapshot_id") for x in (kept, entry) if x} - {None, snapshot}
                if snapshot:
                    self.replaced[pid] = (self.replaced.get(pid, []) + sorted(old))[-50:]
                news = {"snapshot_id": snapshot} if snapshot else {}
                if after:
                    tracks, size = after
                    news["total"] = size
                    self._keep_playlist(pid, {**kept, "tracks": tracks, "size": size, "snapshot_id": snapshot,
                                              "edited": True, "unchecked": time.time(),
                                              "unsafe": bool(kept.get("unsafe")) or not looked,
                                              "playlist": {**kept["playlist"], **news}})
                    self.sure_at[pid] = time.monotonic()
                    self.playlists_file.later()
                else:
                    self.forget_playlist(pid)
                    if entry and isinstance(entry.get("total"), int):
                        news["total"] = max(0, entry["total"] + delta)
                self._update_entry(pid, news)

    def _edited(self, pid: str) -> None:
        """Both ends of a change: what is being read from Spotify meanwhile is not kept."""
        with self.lock:
            self.edits[pid] = self.edits.get(pid, 0) + 1
            self.own_writes["playlists"] += 1

    def _update_entry(self, pid: str, news: dict) -> None:
        """A playlist's row in the library changed (caller holds the lock)."""
        rows = [{**p, **news} if p.get("id") == pid else p for p in self.data["playlists"]]
        if rows != self.data["playlists"]:
            self.data["playlists"] = rows
            self._bump("playlists")
            self.library_file.later()

    def _rows_for(self, uris: list, given: list = None):
        """Full songs for these uris: those the front end sent along, or that
        this app knows from somewhere. None when one is unknown."""
        known = {t["uri"]: t for t in map(as_track, given or []) if t and t["name"]}
        missing = {u for u in uris if u not in known}
        with self.lock:
            places = [list(self.taken.values()), self.data["liked"],
                      *(k["tracks"] for k in self.playlists_kept.values())]
        for place in places:
            if not missing:
                break
            for t in place:
                if t["uri"] in missing:
                    known[t["uri"]] = as_track(t)
                    missing.discard(t["uri"])
        if missing:
            return None
        stamp = now_stamp()
        return [{**known[u], "added_at": stamp} for u in uris]

    # ---------- compound changes: one operation each, finished here ----------
    #
    # Spotify can only take out every copy of a song, add 100 at a time and move
    # one block per request, so most of what a listener does is several requests.
    # Made by the window one after the other, a refusal or a closed window in the
    # middle lost songs for good. Here each is one operation:
    #   - it starts from the list as Spotify has it now (_as_it_is) and finds the
    #     rows meant by song and place: a list changed on the phone is no trap;
    #   - what goes out only to be put back (other copies of a song) is written
    #     down first (owed) and put back as soon as Spotify lets us, also after a
    #     restart;
    #   - a request that got no answer is looked for in the list, never just
    #     sent again (songs would be in twice);
    #   - a change that stops half way says what it did and what is left.
    # A window names every change it asks for: asked again after a lost answer,
    # it gets that answer, not a second change.

    def once(self, change: str, make):
        """make(), or its answer when this change has been made already. Asked
        for once more while it is still being made, the second waits for the
        first; other changes do not (a like has nothing to do with a playlist
        whose songs are just being put back)."""
        if not change:
            return make()
        with self.lock:
            asking = self.asking.setdefault(change, threading.Lock())
        with asking:
            was = self.made.get(change)
            if isinstance(was, Exception):
                raise was
            if was is not None:
                return was
            try:
                answer = make()
            except Exception as e:
                if not getattr(e, "unsure", False):
                    self._answered(change, e)
                raise
            finally:
                with self.lock:
                    if len(self.asking) > MADE_KEPT:
                        self.asking = {k: v for k, v in self.asking.items() if v.locked()}
            self._answered(change, answer or {"done": True})
            return answer

    def _answered(self, change: str, answer) -> None:
        with self.lock:
            begun = self.begun.pop(change, None)
            self._know_begun(change, not isinstance(answer, Exception))     # (found done, without a request of its own)
            self.made[change] = answer
            while len(self.made) > MADE_KEPT:
                del self.made[next(iter(self.made))]
        if begun:
            self.unfinished_file.now()

    def _begin(self, change, step: dict, part: dict, pid: str = None) -> None:
        """Before a request that must not be made twice: what it does, and the answer so far."""
        if change:
            with self.lock:
                self.begun[change] = {"step": step, "part": part, **({"pid": pid} if pid else {})}
                while len(self.begun) > MADE_KEPT:
                    del self.begun[next(iter(self.begun))]
            self.unfinished_file.now()

    def _unfinished_contents(self) -> dict:
        with self.lock:
            made = {k: v for k, v in list(self.made.items())[-5:] if not isinstance(v, Exception)}
            return {"owed": dict(self.owed), "begun": dict(self.begun), "made": made}

    def _load_unfinished(self) -> None:
        found = self.unfinished_file.read()
        try:
            for pid, o in (found.get("owed") or {}).items():
                rows = [{"pos": int(r["pos"]), "track": {**r["track"], "uri": str(r["track"]["uri"])}}
                        for r in o["rows"]]
                if rows:                    # nobody knows how far it had come: Spotify's list is compared
                    self.owed[pid] = {"rows": rows, "want": {k: int(v) for k, v in o["want"].items()}, "sure": False,
                                      "owner": o.get("owner") or self._mark_of(self.owner), "bare": bool(o.get("bare"))}
            self.begun = {k: v for k, v in (found.get("begun") or {}).items() if isinstance(v, dict)
                          and isinstance(v.get("step"), dict) and isinstance(v.get("part"), dict)}
            self.made = {k: v for k, v in (found.get("made") or {}).items() if isinstance(v, dict)}
        except (TypeError, ValueError, KeyError, AttributeError) as e:
            log.warning("unfinished changes unreadable: %s", e)

    @contextlib.contextmanager
    def _changing(self, pid: str):
        """One change to this playlist, start to end; what is read of it meanwhile is not kept."""
        with self.editing:
            self._edited(pid)
            before = self.for_account, self.for_owner, self.lost_now
            self.for_account, self.for_owner, self.lost_now = self.account, self._mark_of(self.owner), []
            try:
                yield
            finally:
                self.for_account, self.for_owner, self.lost_now = before
                self._edited(pid)

    @contextlib.contextmanager
    def _still_open(self, change: str):
        """While it is found out what an earlier asking of this change did: a
        refusal here says nothing about that, so it is not the answer yet
        ("unsure": the window asks once more)."""
        try:
            yield
        except Exception as e:
            if change in self.begun:
                e.unsure = True
            raise

    @staticmethod
    def _mark_of(owner) -> str:
        """An account as it is written beside what is owed to its playlists: told apart, not named."""
        return hashlib.sha256(str(owner).encode()).hexdigest()[:16] if owner else ""

    def _owing(self, pid: str):
        """What is still to be put back into this playlist under the login of now, or None."""
        o = self.owed.get(pid)
        return o if o and self.owner and o["owner"] in ("", self._mark_of(self.owner)) else None

    def _same_login(self) -> None:
        if self.for_account != self.account:
            raise WebAPIError(401, "another login since this change began", kind="login")

    def _as_it_is(self, pid: str) -> dict:
        """The playlist as Spotify has it right now: the kept copy when that
        is it, else read again. Whatever goes by places starts here."""
        kept = self._sure_of(pid, ask=True)
        for _ in range(3):
            if kept is not None:
                return kept
            self._same_login()
            meta = norm_playlist(self.api.get(f"/playlists/{pid}"), self.user_id())
            out = self.read_playlist(pid, meta)
            if not out["readable"]:
                raise WebAPIError(403, f"playlist {pid} cannot be read by this app")
            kept = {**out, "snapshot_id": meta.get("snapshot_id")}
            now = self._snapshot(pid)
            if not now or now == kept["snapshot_id"] or now in self.replaced.get(pid, ()):
                return kept
            kept = None                     # changed elsewhere while it was read
        raise WebAPIError(409, f"playlist {pid} keeps changing", kind="changed")

    def _snapshot(self, pid: str) -> str:
        return (self.api.get(f"/playlists/{pid}", {"fields": HEAD_FIELDS}) or {}).get("snapshot_id")

    def _elsewhere(self, pid: str, now: dict, seen: str) -> bool:
        """The list is not the one the window was looking at (`seen`, its
        snapshot), and not because of a change made here."""
        return bool(seen) and seen != now["snapshot_id"] and seen not in self.replaced.get(pid, ())

    def _store(self, pid: str, now: dict) -> None:
        """The list after a request of ours: the kept copy, and its row in the library."""
        with self.lock:
            if self.for_account != self.account:
                return
            entry = next((p for p in self.data["playlists"] if p.get("id") == pid), None)
            kept = self.playlists_kept.get(pid)
            old = {x.get("snapshot_id") for x in (kept, entry) if x} - {None, now["snapshot_id"]}
            self.replaced[pid] = (self.replaced.get(pid, []) + sorted(old))[-50:]
            news = {"snapshot_id": now["snapshot_id"], "total": now["size"]}
            self._keep_playlist(pid, {**now, "readable": True, "edited": True, "unchecked": time.time(),
                                      "playlist": {**now["playlist"], **news}})
            self.sure_at[pid] = time.monotonic()
            self._edited(pid)
            self.playlists_file.later()
            self._update_entry(pid, news)

    def _wait(self, seconds: float) -> bool:
        """Before the same request goes out once more; False: the player is stopping."""
        return not self.leaving.wait(seconds)

    def _look_at_begun(self, pid: str, now: dict, change) -> None:
        """Right before a request of this change: did the others' requests
        nobody heard of (the player ended in the middle of one, the answer got
        lost) arrive? That is read off the list, and this is the last list
        that can tell: with songs taken out or put in by this change, a look
        later counted wrong, and songs went in twice. It holds once this
        change is known to have gone through (_know_begun)."""
        with self.lock:
            for other, was in self.begun.items():
                if other != change and was.get("pid") == pid and "arrived" not in was:
                    was["maybe"] = {"by": change, "arrived": self._happened(was["step"], now)}

    def _know_begun(self, change, went_through: bool = True) -> None:
        with self.lock:
            for was in self.begun.values():
                if (was.get("maybe") or {}).get("by", self) == change:
                    maybe = was.pop("maybe")
                    if went_through:
                        was["arrived"] = maybe["arrived"]

    def _arrived(self, was: dict, now: dict) -> bool:
        if "arrived" in was:
            return was["arrived"]
        maybe = was.get("maybe")
        by = self.begun.get(maybe["by"]) if maybe else None
        if by is not None and self._happened(by["step"], now):      # nobody heard of that one either, but it is there
            return maybe["arrived"]
        return self._happened(was["step"], now)

    @staticmethod
    def _happened(step: dict, now: dict) -> bool:
        """Whether this request was carried out, by the list as it is now."""
        rows = [[t["pos"], t["uri"]] for t in now["tracks"]]
        if step["kind"] == "move":
            return rows == [list(x) for x in step["after"]]
        have = Counter(u for _p, u in rows)
        if step["kind"] == "out":
            return sum(have[u] for u in step["had"]) < sum(step["had"].values())
        return all(have[u] >= n for u, n in step["then"].items())

    def _ask(self, pid: str, now: dict, step: dict, after: tuple, send, begun: bool, change=None, part=None) -> dict:
        """One request of a change, made for certain. after: (rows, size) of
        the list once it is made; begun: an earlier request of the same change
        has gone through, so this one is worth waiting for. Returns the list
        as it is then. Raises when it was not made: ListMoved when the list
        has become another one, "unsure" when the line went dead before the
        answer and stays dead."""
        pauses = iter(TRY_AGAIN)
        self._look_at_begun(pid, now, change)
        self._begin(change, step, part or {}, pid)
        while True:
            self._same_login()
            try:
                answer = send(now["snapshot_id"])
                break
            except Exception as e:
                asked = getattr(e, "retry_after", None) or 0
                if getattr(e, "unsure", False):
                    fresh = self._look(pid, now, e)
                    e.unsure = False
                    if fresh is not None:
                        if self._happened(step, fresh):
                            self._know_begun(change)
                            self._store(pid, fresh)
                            return fresh
                        raise ListMoved(pid, fresh) from e
                elif getattr(e, "status", None) == 400:     # the list may have got shorter since we looked
                    fresh = self._as_it_is(pid)
                    # (the same snapshot is no proof: ours can be named after a request that Spotify
                    # carried out on a list the phone had changed a moment before)
                    if (fresh["snapshot_id"], fresh["size"]) != (now["snapshot_id"], now["size"]):
                        raise ListMoved(pid, fresh) from e
                    raise
                elif getattr(e, "kind", None) not in ("wait", "network") or not begun:
                    raise
                pause = next(pauses, None)
                if pause is None or asked > LONG_WAIT or not self._wait(max(pause, asked)):
                    raise
        self._know_begun(change)
        snapshot = answer.get("snapshot_id") if isinstance(answer, dict) else None
        if not snapshot:
            self.forget_playlist(pid)
            try:
                return self._as_it_is(pid)
            except WebAPIError as e:
                e.unsure = True         # it was made: only what the list is now is not known
                raise
        now = {**now, "tracks": after[0], "size": after[1], "snapshot_id": snapshot}
        self._store(pid, now)
        return now

    def _look(self, pid: str, now: dict, e: Exception):
        """The list after a request that got no answer; None: still the one
        from before it. Spotify's own view can lag a moment, so it is asked
        twice. Nobody answers at all: `e` again, still unsure."""
        same = 0
        for pause in LOOK_AFTER:
            if not self._wait(pause):
                break
            try:
                snapshot = self._snapshot(pid)
                if snapshot == now["snapshot_id"] or snapshot in self.replaced.get(pid, ()):
                    same += 1
                    if same == 2:
                        return None
                    continue
                self.forget_playlist(pid)
                return self._as_it_is(pid)
            except WebAPIError as again:
                log.info("looking whether a change arrived: %s", again)
        raise e

    # what the requests are

    def _put(self, pid: str, now: dict, rows: list, begun: bool, change=None, part=None, end: bool = False) -> tuple:
        """Songs in: rows [(place, song)], rising. Neighbours go together, 100
        at most. Returns (the list, [(place, song)] put in, [songs Spotify does
        not take]); an error carries those so far (.placed, .refused) and what
        is left (.rows)."""
        placed, refused, groups = [], [], []
        for (_p, t), at in zip(rows, places_for(now["size"], [p for p, _t in rows])):
            if groups and groups[-1][0] + len(groups[-1][1]) == at and len(groups[-1][1]) < 100:
                groups[-1][1].append(t)
            else:
                groups.append((at, [t]))
        moved_on = 0
        while groups:
            at, some = groups[0]
            at = min(at, now["size"])
            have = Counter(t["uri"] for t in now["tracks"])
            stamp = now_stamp()
            new = [(at + i, {**t, "added_at": stamp}) for i, t in enumerate(some)]
            step = {"kind": "in", "then": {u: have[u] + n for u, n in Counter(t["uri"] for t in some).items()},
                    "rows": [{"pos": p, "track": t} for p, t in new]}
            body = {"uris": [t["uri"] for t in some], **({} if end and at == now["size"] else {"position": at})}
            try:
                now = self._ask(pid, now, step, with_rows(now["tracks"], now["size"], new),
                                lambda _s, body=body: self.api.post(f"/playlists/{pid}/items", body=body),
                                begun or bool(placed), change, {**(part or {}), "placed": placed, "refused": refused})
            except Exception as e:
                if isinstance(e, ListMoved) and moved_on < 3:
                    now, moved_on = e.now, moved_on + 1
                    continue
                if getattr(e, "status", None) == 400:       # one song of them is not taken: which one?
                    if len(some) == 1:
                        refused = refused + some
                        groups = [(p - 1, ts) for p, ts in groups[1:]]
                    else:
                        half = len(some) // 2
                        groups[:1] = [(at, some[:half]), (at + half, some[half:])]
                    continue
                e.placed, e.refused = placed, refused
                e.rows = [(p + i, t) for p, ts in groups for i, t in enumerate(ts)]
                raise
            placed = placed + new
            groups.pop(0)
        return now, placed, refused

    def _settled(self, pid: str, now: dict, begun: bool = False) -> dict:
        """Copies an earlier removal took along and has not put back yet go
        back first; raises when that cannot be done now."""
        owed = self._owing(pid)
        if not owed:
            return now
        rows = [(r["pos"], r["track"]) for r in owed["rows"]]
        if not owed["sure"]:                # how far it came is not known: only what is missing is put back
            have, standing = Counter(t["uri"] for t in now["tracks"]), {(t["pos"], t["uri"]) for t in now["tracks"]}
            lack = {u: max(0, n - have[u]) for u, n in owed["want"].items()}
            some = []
            for p, t in sorted(rows, key=lambda r: (r[0], r[1]["uri"]) in standing):
                if lack.get(t["uri"]):
                    lack[t["uri"]] -= 1
                    some.append((p, t))
            rows = sorted(some, key=lambda r: r[0])
        try:
            now, _placed, refused = self._put(pid, now, rows, begun)
        except Exception as e:
            if hasattr(e, "rows"):
                self._owe(pid, e.rows, owed["want"], sure=not getattr(e, "unsure", False), bare=owed.get("bare"))
            if owed.get("bare"):
                self.forget_playlist(pid)
            raise
        if refused:                         # the listener hears of it: in this answer and in the state
            log.error("playlist %s: Spotify does not take back %s", pid, [t["uri"] for t in refused])
            with self.lock:
                some = [{"uri": t["uri"], "name": t.get("name") or ""} for t in refused]
                self.lost_now = self.lost_now + some
                self.lost = (self.lost + [{**x, "playlist": pid} for x in some])[-20:]
        self._owe(pid, [], {}, True)
        if owed.get("bare"):                # only the addresses were written down: the songs are read again
            self.forget_playlist(pid)
            return self._as_it_is(pid)
        return now

    def _owe(self, pid: str, rows: list, want: dict, sure: bool, bare: bool = False) -> None:
        with self.lock:
            if rows:
                same = self.for_account == self.account         # else logged out meanwhile: as _put_away leaves it
                self.owed[pid] = {"rows": [{"pos": p, "track": t if same else {"uri": t["uri"], "name": ""}}
                                           for p, t in rows], "want": dict(want), "sure": sure and same,
                                  "owner": self.for_owner, "bare": bool(bare) or not same}
            elif self.owed.pop(pid, None) is None:
                return
        self.unfinished_file.now()

    def settle(self) -> None:
        """Put back what is still owed to any playlist (after a refusal, a lost
        connection, a restart). What does not work now is tried again later."""
        with self.lock:
            if self.owe_timer is not None:
                self.owe_timer.cancel()
                self.owe_timer = None
            pids = [pid for pid in self.owed if self._owing(pid)]
        wait = 0
        for pid in pids:
            try:
                with self._changing(pid):
                    self._settled(pid, self._as_it_is(pid))     # (no waiting in here: the user's changes come first)
                log.info("playlist %s: the copies taken out along with a removed song are back", pid)
            except Exception as e:
                log.warning("playlist %s: copies still to be put back: %s", pid, e)
                if getattr(e, "status", None) in (403, 404):        # gone, or not ours any more
                    with self._changing(pid):
                        self._owe(pid, [], {}, True)
                else:
                    wait = max(wait, getattr(e, "retry_after", None) or 0, OWED_AGAIN)
        self.owe_tries = self.owe_tries + 1 if wait else 0
        if wait:
            self._settle_later(max(wait, min(600, OWED_AGAIN * 2 ** min(self.owe_tries, 6))))

    def _settle_later(self, seconds: float) -> None:
        with self.lock:
            if self.owe_timer is None and not self.leaving.is_set():
                self.owe_timer = threading.Timer(seconds, self.settle)
                self.owe_timer.daemon = True
                self.owe_timer.start()

    def finish(self, seconds: float) -> bool:
        """The player is stopping, or the user logs out: a change under way
        ends first (without any more waiting for Spotify in between)."""
        self.leaving.set()
        with self.lock:
            if self.owe_timer is not None:
                self.owe_timer.cancel()
                self.owe_timer = None
        if not self.editing.acquire(timeout=seconds):
            log.error("a change to a playlist did not end in %s s", seconds)
            return False
        self.editing.release()
        return True

    def _news(self, now: dict, **answer) -> dict:
        """An answer to a change. lost: other copies that went out with a
        song and that Spotify does not take back ([{"uri", "name"}])."""
        return {**answer, **({"lost": self.lost_now} if self.lost_now else {}), "snapshot_id": now["snapshot_id"],
                "total": now["size"]}

    # the operations

    def take_rows(self, pid: str, rows: list = None, uris: list = None, seen: str = None, if_there: bool = False,
                  change: str = None) -> dict:
        """Exactly these rows ({"uri", "pos"}) out of a playlist, or every copy
        of `uris`. Other copies of the same songs stay: Spotify takes them out
        as well, and they are put back in the same operation. Answer: "taken"
        ([{"uri", "pos", "track"}], as they stood), "missing" (how many were
        not there any more), "late" (how many other copies are not back yet:
        that goes on by itself). if_there: none of them left is fine (an undo)."""
        with self._changing(pid):
            was, taken, late, done = self.begun.get(change), [], 0, False
            with self._still_open(change):
                now = self._as_it_is(pid)
                if was is not None and was["step"].get("kind") == "out":
                    part = was["part"]
                    taken, rows, uris = list(part["taken"]), part["left"], None
                    if self._arrived(was, now):
                        taken, rows = taken + part["these"], part["rest"]
                        done = not rows
                try:
                    now = self._settled(pid, now)
                except Exception as e:
                    if not done:
                        raise
                    late = self._late(pid, e)       # all of it is out; only the other copies are not back
            if uris is not None:
                rows = [{"uri": t["uri"], "pos": t["pos"]} for t in now["tracks"] if t["uri"] in set(uris)]
            found = find(now["tracks"], rows or [])
            missing, left = sum(p is None for p in found), sorted(p for p in found if p is not None)
            if not left and not taken and not if_there:
                raise WebAPIError(409, f"playlist {pid}: none of the rows is there any more", kind="changed")
            going = {t["uri"] for t in now["tracks"] if t["pos"] in set(left)}
            if any(t["uri"] in going and t["pos"] not in left and is_file(t) for t in now["tracks"]):
                raise WebAPIError(409, "a local file is in the list more than once", kind="refused",
                                  words="local_copies")
            moved_on = 0

            def stood(p: int) -> int:           # a place as it was before this operation
                for g in sorted(x["pos"] for x in taken):
                    p += g <= p
                return p

            def half(e: Exception, left_rows: list) -> None:
                if taken:
                    e.part = self._news(self.playlists_kept.get(pid) or now, taken=sorted(
                        taken, key=lambda x: x["pos"]), missing=missing, late=late)
                    e.left = left_rows
            while left:
                here = {t["pos"]: t for t in now["tracks"]}
                group = list(dict.fromkeys(here[p]["uri"] for p in left))[:100]
                out = [p for p in left if here[p]["uri"] in group]
                down = lambda p, out=out: p - sum(o < p for o in out)       # noqa: E731  (its place once they are out)
                every = [t["pos"] for t in now["tracks"] if t["uri"] in group]
                stay = [(down(p), here[p]) for p in every if p not in out]
                want = Counter(t["uri"] for _p, t in stay)
                these = [{"uri": here[p]["uri"], "pos": stood(p), "track": here[p]} for p in out]
                rest = [{"uri": here[p]["uri"], "pos": down(p)} for p in left if p not in out]
                still = [{"uri": here[p]["uri"], "pos": p} for p in left]
                self._owe(pid, stay, want, sure=False)
                try:
                    now = self._ask(
                        pid, now, {"kind": "out", "had": dict(Counter(here[p]["uri"] for p in every))},
                        without(now["tracks"], now["size"], every),
                        lambda s, group=group: self.api.delete(f"/playlists/{pid}/items", body={
                            "items": [{"uri": u} for u in group], **({"snapshot_id": s} if s else {})}),
                        bool(taken), change, {"taken": taken, "these": these, "left": still, "rest": rest})
                except Exception as e:
                    if getattr(e, "unsure", False):
                        self._settle_later(OWED_AGAIN)      # should it have arrived, the copies come back anyway
                    else:
                        self._owe(pid, [], {}, True)
                    if isinstance(e, ListMoved) and moved_on < 3:
                        now, moved_on = e.now, moved_on + 1
                        left = sorted(p for p in find(now["tracks"], still) if p is not None)
                        continue
                    half(e, still)
                    raise
                taken = taken + these               # (a new list: the one before is written down with the request)
                self._remember_taken([x["track"] for x in these])
                self._owe(pid, stay, want, sure=True)
                try:
                    now = self._settled(pid, now, begun=True)
                except Exception as e:
                    late = self._late(pid, e)
                    if rest:                    # the others cannot be placed before that: the window asks for the rest
                        e.unsure = False
                        half(e, rest)
                        raise
                left = [r["pos"] for r in rest]
            return self._news(self.playlists_kept.get(pid) or now, taken=sorted(taken, key=lambda x: x["pos"]),
                              missing=missing, late=late, elsewhere=self._elsewhere(pid, now, seen))

    def _late(self, pid: str, e: Exception) -> int:
        """Copies that could not be put back now: how many, and tried again later."""
        n = len((self._owing(pid) or {}).get("rows") or [])
        log.warning("playlist %s: %d copies are not back yet: %s", pid, n, e)
        self._settle_later(max(OWED_AGAIN, getattr(e, "retry_after", None) or 0))
        return n

    def _remember_taken(self, tracks: list) -> None:
        with self.lock:
            for t in tracks:
                self.taken.pop(t["uri"], None)
                self.taken[t["uri"]] = t
            while len(self.taken) > 1000:
                del self.taken[next(iter(self.taken))]

    def _full(self, given: list) -> list:
        """The songs a window sent along, in full; one it only named is looked up here."""
        out = []
        for t in given:
            whole = as_track(t)
            if whole is None or not whole["name"]:
                named = isinstance(t, dict) and isinstance(t.get("uri"), str)
                known = self._rows_for([t["uri"]]) if named else None
                whole = known[0] if known else whole
            if whole is None:
                raise ValueError("not a song")
            out.append(whole)
        return out

    def _put_all(self, pid: str, now: dict, rows: list, answer: dict, change, before: tuple = ((), ()),
                 end: bool = False) -> dict:
        """Put these in, and what the window hears of it, also half way.
        before: (rows, refused songs) of a try whose answer was lost."""
        done, turned_down = list(before[0]), list(before[1])

        def told(placed: list, refused: list) -> dict:
            names = [{"uri": t["uri"], "name": t["name"]} for t in turned_down + refused]
            return {**{k: v for k, v in answer.items() if k != "tracks"},
                    "added": [{"uri": t["uri"], "pos": p} for p, t in done + placed],
                    "left_out": answer.get("left_out", []) + names}
        try:
            now, placed, refused = self._put(pid, now, rows, bool(done), change,
                                             {**answer, "done": done, "turned_down": turned_down}, end)
        except Exception as e:
            if done or getattr(e, "placed", None):
                e.part = self._news(self.playlists_kept.get(pid) or now, **told(e.placed, e.refused))
                e.left = [{"pos": p, "uri": t["uri"], "track": t} for p, t in e.rows]
            raise
        return self._news(now, **told(placed, refused))

    def _half_put(self, change, now: dict):
        """What an asking that got no answer has put in: (rows, songs refused);
        None when this change is asked for the first time."""
        was = self.begun.get(change)
        if was is None or was["step"].get("kind") != "in":
            return None
        part = was["part"]
        rows = [(p, t) for p, t in (part.get("done") or []) + (part.get("placed") or [])]
        if self._arrived(was, now):
            rows += [(r["pos"], r["track"]) for r in was["step"]["rows"]]
        return rows, (part.get("turned_down") or []) + (part.get("refused") or [])

    def put_rows(self, pid: str, rows: list, seen: str = None, change: str = None) -> dict:
        """Songs back at their places (the undo of a removal), rows: [{"pos",
        "track"}]. A list that is shorter now takes them at its end; a file
        from this PC cannot be put back and is left out, the places after it
        move up. Answer: "added" [{"uri", "pos"}], "left_out" [{"uri", "name"}],
        "elsewhere" (the list is not the one the window knew)."""
        with self._changing(pid):
            rows = sorted(rows, key=lambda r: r["pos"])
            some, files = [], []
            for r, t in zip(rows, self._full([r["track"] for r in rows])):
                if is_file(t):
                    files.append(t)
                else:
                    some.append((max(0, int(r["pos"])) - len(files), t))
            with self._still_open(change):
                now = self._as_it_is(pid)
                half = self._half_put(change, now) or ([], [])
                now = self._settled(pid, now)
            # what Spotify refused before the answer was lost left its place to those after it
            rest = [(max(0, p - len(half[1])), t) for p, t in some[len(half[0]) + len(half[1]):]]
            return self._put_all(pid, now, rest, {
                "left_out": [{"uri": t["uri"], "name": t["name"]} for t in files],
                "elsewhere": self._elsewhere(pid, now, seen)}, change, half)

    @staticmethod
    def _place(now: dict, before: dict) -> int:
        """Where the window's "before this row" is now: {"pos", "uri" (None:
        after the last), "after": the uri above it}. The list may be another
        one than the window's: the song below or the one above tells the
        place, and when both are gone the change is refused."""
        pos, uri, above = before["pos"], before.get("uri"), before.get("after")
        if uri is None:
            return now["size"]
        below = find(now["tracks"], [{"uri": uri, "pos": pos}])[0]
        if below is not None:
            return below
        if above is not None:
            there = find(now["tracks"], [{"uri": above, "pos": pos - 1}])[0]
            if there is not None:
                return there + 1
        raise WebAPIError(409, "the place in the list is gone", kind="changed")

    def add_rows(self, pid: str, tracks: list, before: dict = None, seen: str = None, new_only: bool = False,
                 change: str = None) -> dict:
        """Songs into a playlist, at its end or before a row (_place). new_only:
        those it has already are left out. Answer: "added" [{"uri", "pos"}],
        "there" (how many it had), "left_out" (what Spotify does not take)."""
        with self._changing(pid):
            tracks = self._full(tracks)
            files, tracks = [t for t in tracks if is_file(t)], [t for t in tracks if not is_file(t)]
            with self._still_open(change):
                now = self._as_it_is(pid)
                half, there = self._half_put(change, now), 0
                now = self._settled(pid, now)
            if half is not None:
                part = self.begun[change]["part"]
                tracks, there = part["tracks"][len(half[0]) + len(half[1]):], part["there"]
                if new_only:                    # one of them may have come in since, by another change or late
                    has = {t["uri"] for t in now["tracks"]}
                    there += sum(t["uri"] in has for t in tracks)
                    tracks = [t for t in tracks if t["uri"] not in has]
            elif new_only:
                has = {t["uri"] for t in now["tracks"]}
                there = sum(t["uri"] in has for t in tracks)
                tracks = [t for t in tracks if t["uri"] not in has]
            at = half[0][-1][0] + 1 if half and half[0] else self._place(now, before) if before else now["size"]
            return self._put_all(pid, now, [(at + i, t) for i, t in enumerate(tracks)], {
                "there": there, "elsewhere": self._elsewhere(pid, now, seen),
                "left_out": [{"uri": t["uri"], "name": t["name"]} for t in files],
                "tracks": [t for _p, t in half[0]] + half[1] + tracks if half else tracks}, change, half or ((), ()),
                end=not before)

    def move_rows(self, pid: str, rows: list, before: dict = None, seen: str = None, if_there: bool = False,
                  change: str = None) -> dict:
        """Rows ({"uri", "pos"}) to stand together before another one (_place),
        or, with "to" in each, every one at a place of its own (the undo).
        Answer: "moved" [{"uri", "from", "to"}], "missing". if_there: none of
        them left is fine (an undo: refused, it would stand in the way of
        every older one)."""
        with self._changing(pid):
            was, missing, first = self.begun.get(change), 0, None
            with self._still_open(change):
                now = self._as_it_is(pid)
                if was is not None and was["step"].get("kind") == "move":  # on from where the lost answer left it
                    part = was["part"]
                    stands = dict(part["then" if self._arrived(was, now) else "now"])
                    rows = [{"uri": m["uri"], "pos": stands[m["from"]], "to": m["to"]} for m in part["moved"]]
                    before, missing, first = None, part["missing"], [m["from"] for m in part["moved"]]
                now = self._settled(pid, now)
            found = find(now["tracks"], rows)
            if all(p is None for p in found) and not if_there:
                raise WebAPIError(409, f"playlist {pid}: none of the rows is there any more", kind="changed")
            missing += sum(p is None for p in found)
            came = {p: (first[i] if first else p) for i, p in enumerate(found) if p is not None}
            if before is not None:
                pairs = together(list(came), self._place(now, before))
            else:
                pairs = sorted(((p, r["to"]) for p, r in zip(found, rows) if p is not None), key=lambda x: x[1])
                pairs = list(zip([p for p, _to in pairs], places_for(now["size"] - len(pairs), [t for _p, t in pairs])))
            uri = {t["pos"]: t["uri"] for t in now["tracks"]}
            answer = {"moved": [{"uri": uri[a], "from": came[a], "to": b} for a, b in pairs], "missing": missing,
                      "elsewhere": self._elsewhere(pid, now, seen)}
            place = {a: a for a, _b in pairs}           # where each stands while the blocks move
            for i, (start, n, to) in enumerate(range_moves(now["size"], pairs)):
                block = together(range(start, start + n), to)
                after = reordered(now["tracks"], now["size"], block)
                order = [p for p in range(now["size"]) if not start <= p < start + n]
                order[block[0][1]:block[0][1]] = range(start, start + n)
                stands = {p: k for k, p in enumerate(order)}
                then = {a: stands[p] for a, p in place.items()}
                body = {"range_start": start, "range_length": n, "insert_before": to}
                try:
                    now = self._ask(pid, now, {"kind": "move", "after": [[t["pos"], t["uri"]] for t in after]},
                                    (after, now["size"]), lambda s, body=body: self.api.put(
                                        f"/playlists/{pid}/items", body={**body, **({"snapshot_id": s} if s else {})}),
                                    i > 0, change, {**answer, "now": [[came[a], p] for a, p in place.items()],
                                                    "then": [[came[a], p] for a, p in then.items()]})
                except Exception as e:
                    if i or any(came[a] != place[a] for a in place):
                        e.part = self._news(
                            self.playlists_kept.get(pid) or now, missing=missing, elsewhere=False,
                            moved=[{"uri": uri[a], "from": came[a], "to": place[a]} for a, _b in pairs])
                        e.left = [{"uri": uri[a], "pos": place[a], "to": b} for a, b in pairs]
                    raise
                place = then
            return self._news(now, **answer)

    def make_playlist(self, name: str, tracks: list = (), change: str = None) -> dict:
        """A new playlist with its first songs. It exists as soon as Spotify
        has made it: songs that did not get in are "left", and "why" says what
        was in the way (an error reply); add_rows fills it later."""
        tracks = self._full(list(tracks))
        with self.editing:
            was = (self.begun.get(change) or {}).get("step") or {}
            with self.lock:
                step = {"kind": "new", "known": was.get("known") or [p.get("id") for p in self.data["playlists"]]}
                p = next((p for p in self.data["playlists"] if was.get("id") and p.get("id") == was["id"]), None)
            if p is None and was:
                with self._still_open(change):
                    p = self._made_already(name, step["known"])
            if p is None:
                self._begin(change, step, {})
                try:
                    p = self.create_playlist(name)
                except WebAPIError as e:
                    if not e.unsure or not self._wait(LOOK_AFTER[0]):
                        raise
                    try:
                        p = self._made_already(name, step["known"])
                    except WebAPIError:
                        raise e from None               # still nobody knows
                    if p is None:
                        e.unsure = False
                        raise
            answer = {"playlist": p, "added": [], "left": [], "left_out": []}
            if tracks:
                self._begin(change, {**step, "id": p["id"]}, {})
                try:
                    got = self.add_rows(p["id"], tracks, new_only=bool(was))
                    answer.update({k: got[k] for k in ("added", "left_out", "snapshot_id", "total")})
                except Exception as e:
                    part = getattr(e, "part", None)
                    answer["added"] = part["added"] if part else []
                    answer["left"] = [r["track"] for r in e.left] if part else tracks
                    answer["why"] = errors.of(e)
                    log.warning("playlist %s was made, %d songs are not in it: %s", p["id"], len(answer["left"]), e)
            return answer

    def _made_already(self, name: str, known: list):
        """The playlist a request without an answer may have made: a new one of that name."""
        account = self.account
        for x in (self.api.get("/me/playlists", {"limit": PLAYLISTS_LIMIT, "offset": 0}) or {}).get("items") or []:
            p = norm_playlist(x, self.user_id())
            if p and p["own"] and p["name"] == name and p["id"] not in known:
                with self.lock:
                    if account == self.account and not any(q.get("id") == p["id"] for q in self.data["playlists"]):
                        self.data["playlists"] = [p, *self.data["playlists"]]
                        self._bump("playlists")
                return p
        return None

    # ---------- the songs of the user's own playlists, for the finder ----------

    def _keep_playlist(self, pid: str, entry) -> None:
        """The kept copy of a playlist (None: forgotten); the caller holds the
        lock. Its songs different: the finder's list of them is, too."""
        old = self.playlists_kept.pop(pid, None)
        if entry is not None:
            self.playlists_kept[pid] = entry
        if (old or {}).get("tracks") != (entry or {}).get("tracks"):
            self.changed["in_playlists"] += 1
            self.library_file.later()                   # the numbers are saved with the library

    def in_playlists(self) -> dict:
        """The songs of the user's own playlists as they were last read, each
        once per playlist, with that playlist's id. No Spotify call; only a
        playlist that changed is gone through again."""
        with self.lock:
            number = self.changed["in_playlists"]
            kept = [(p["id"], self.playlists_kept[p["id"]].get("tracks") or []) for p in self.data["playlists"]
                    if p.get("own") and p.get("id") in self.playlists_kept]
        built, items = {}, []
        for pid, tracks in kept:
            was = self.by_playlist.get(pid)
            if was is None or was[0] is not tracks:
                once = {t["uri"]: t for t in reversed(tracks)}              # the first of several copies
                was = (tracks, [{**{k: v for k, v in t.items() if k != "pos"}, "playlist": pid}
                                for t in reversed(once.values())])
            built[pid] = was
            items += was[1]
        self.by_playlist = built
        return {"items": items, "updated": number}

    # ---------- the single changes (the terminal app and older windows) ----------

    def rename_playlist(self, pid: str, name: str) -> None:
        self._set_facts(pid, {"name": name}, {"name": name})

    def describe_playlist(self, pid: str, description: str) -> None:
        self._set_facts(pid, {"description": description}, {"description": html.escape(description)})     # as it comes back

    def _set_facts(self, pid: str, body: dict, facts: dict) -> None:
        """A playlist's name or description: what is sent, and how the
        playlist holds it. The songs stay as they are, so the kept copy does
        too. (Spotify's answer names no snapshot; if this makes a new one,
        the next open reads the songs again.)"""
        with self.editing:
            with self.lock:
                before = self._told(pid)
                was = next((x for x in self.data["playlists"] if x.get("id") == pid), None) \
                    or self.playlists_kept.get(pid, {}).get("playlist") or {}
                was = {k: was[k] for k in facts if k in was}
                self.told[pid] = {**before, **facts}, math.inf
            self._edited(pid)
            done = False
            try:
                self.api.put(f"/playlists/{pid}", body=body)
                done = True
            finally:
                self._edited(pid)
                with self.lock:
                    self.told[pid] = {**before, **(facts if done else {})}, time.monotonic() + TOLD_FOR
                    self._hold_facts(pid, facts if done else was)   # (a page read meanwhile may have shown the refused one)

    def add_items(self, pid: str, uris: list, tracks: list = None) -> None:
        """Songs at the end. tracks: the same songs in full, when the front
        end has them, so the kept copy can grow without a read."""
        self._insert(pid, uris, None, tracks)

    def insert_items(self, pid: str, uris: list, position: int, tracks: list = None) -> None:
        """Songs put in together at one place (undo of a removal, a drop into a list)."""
        if position < 0:
            raise ValueError("position out of range")
        self._insert(pid, uris, position, tracks)

    def _insert(self, pid: str, uris: list, position, tracks) -> None:
        def send(i):
            at = {} if position is None else {"position": position + i}
            return self.api.post(f"/playlists/{pid}/items", body={"uris": uris[i:i + 100], **at})

        def edit(rows, size):
            new = self._rows_for(uris, tracks)
            return new and put_in(rows, size, new, size if position is None else position)
        if uris:
            self._change(pid, [lambda i=i: send(i) for i in range(0, len(uris), 100)], edit, len(uris))

    def insert_item(self, pid: str, uri: str, positions: list) -> None:
        """Put a track back at the given positions (undo of a removal). Inserting
        in ascending order restores every copy to its original place."""
        places = sorted(int(p) for p in positions)

        def edit(rows, size):
            new = self._rows_for([uri])
            for pos in places if new else ():
                rows, size = put_in(rows, size, new, pos)
            return new and (rows, size)
        if places:
            self._change(pid, [lambda p=p: self.api.post(f"/playlists/{pid}/items", body={"uris": [uri], "position": p})
                               for p in places], edit, len(places))

    def remove_items(self, pid: str, uris: list, count: int = None) -> None:
        """Take songs out, every copy of each; count: how many rows that is."""
        def send(i):
            return self.api.delete(f"/playlists/{pid}/items", body={"items": [{"uri": u} for u in uris[i:i + 100]]})

        def edit(rows, size):
            gone = set(uris)
            with self.lock:                         # an undo can put them back without a read
                for t in rows:
                    if t["uri"] in gone:
                        self.taken.pop(t["uri"], None)
                        self.taken[t["uri"]] = t
                while len(self.taken) > 1000:
                    del self.taken[next(iter(self.taken))]
            return take_out(rows, size, gone)
        if uris:
            self._change(pid, [lambda i=i: send(i) for i in range(0, len(uris), 100)], edit, -(count or len(uris)))

    def move_item(self, pid: str, from_index: int, to_index: int) -> None:
        """Move one entry so it ends up at to_index."""
        self.move_range(pid, from_index, 1, to_index + 1 if to_index > from_index else to_index)

    def move_range(self, pid: str, start: int, length: int, before: int) -> None:
        """Move `length` entries from `start` so they stand before the entry
        now at `before` (one request, however many songs)."""
        if start < 0 or length < 1 or before < 0:
            raise ValueError("position out of range")
        self._change(pid, [lambda: self.api.put(f"/playlists/{pid}/items", body={
            "range_start": start, "range_length": length, "insert_before": before})],
            lambda rows, size: moved(rows, size, start, length, before))

    def set_playlist_kept(self, playlist: dict, keep: bool) -> None:
        """Take a playlist out of the library, or put it back (undo). Spotify
        has no real deletion: an own playlist taken out is only hidden, so
        putting it back brings it back whole."""
        uri = playlist["uri"]
        if not uri.startswith("spotify:playlist:"):
            raise ValueError("not a playlist")
        account = self.account
        with self.lock:
            self.own_writes["playlists"] += 1
        try:
            (self.api.put if keep else self.api.delete)("/me/library", params={"uris": uri})
            with self.lock:
                if account != self.account:
                    return
                items = [p for p in self.data["playlists"] if p["uri"] != uri]
                if keep:
                    at = playlist.get("at")
                    items.insert(at if isinstance(at, int) else 0, {k: v for k, v in playlist.items() if k != "at"})
                self.data["playlists"] = items
                self._bump("playlists")
        finally:
            with self.lock:
                self.own_writes["playlists"] += 1
        self.library_file.later()


# ---------- the same changes on the kept rows ("pos": a row's place in Spotify's list) ----------

def put_in(rows: list, size: int, new: list, position: int) -> tuple:
    """`new` songs from `position` on, what stood there and after moved along."""
    at, n = min(position, size), len(new)
    before = [t for t in rows if t["pos"] < at]
    after = [{**t, "pos": t["pos"] + n} for t in rows if t["pos"] >= at]
    return before + [{**t, "pos": at + i} for i, t in enumerate(new)] + after, size + n


def take_out(rows: list, size: int, uris: set) -> tuple:
    """Without every copy of these songs, the rest closed up."""
    left, gone = [], 0
    for t in rows:
        if t["uri"] in uris:
            gone += 1
        else:
            left.append({**t, "pos": t["pos"] - gone} if gone else t)
    return left, size - gone


def moved(rows: list, size: int, start: int, length: int, before: int):
    """The `length` entries from `start` on, standing before the entry that
    was at `before`; None when that reaches past the end."""
    if start + length > size or before > size:
        return None
    if start <= before <= start + length:
        return rows, size                           # where they stood already
    to = before if before < start else before - length

    def place(p):
        if start <= p < start + length:
            return to + p - start
        p -= length if p >= start + length else 0
        return p + length if p >= to else p
    return sorted(({**t, "pos": place(t["pos"])} for t in rows), key=lambda t: t["pos"]), size
