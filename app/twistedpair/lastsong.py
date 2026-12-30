"""The song that played last on this PC, where it was and what it belonged to,
kept on disk: with nothing playing anywhere the app shows it paused, and play
goes on from there (daemon.from_rest). Nothing in here starts music."""

import json
import logging
import threading
import time
from pathlib import Path

from . import secretstore

log = logging.getLogger(__name__)
KEEP = ("uri", "id", "name", "artists", "artist_links", "album", "duration", "position", "shuffle", "repeat_mode",
        "context_uri", "next", "prev")
WRITE_EVERY = 15.0      # seconds: how far back a crash can put the place
AT_THE_END_MS = 3000    # this near to its end a song starts again


class LastSong:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.asked = []                 # the songs of the plain list that was played last (Spotify names no context for one)
        self.quiet = None               # whether the song was paused when it was last seen
        self.written = 0.0
        self.unsaved = False
        self.song = self._read()

    def _read(self):
        try:
            s = json.loads(self.path.read_text(encoding="utf-8"))
            ok = s is not None and isinstance(s, dict) and isinstance(s.get("uri"), str) and isinstance(s.get("name"), str) \
                and all(isinstance(s.get(k) or 0, (int, float)) for k in ("position", "duration", "repeat_mode")) \
                and all(isinstance(s.get(k) or [], list) for k in ("artists", "artist_links", "next", "prev", "list")) \
                and isinstance(s.get("album") or {}, dict) and isinstance(s.get("context_uri") or "", str) \
                and all(isinstance(t, dict) for k in ("next", "prev") for t in s.get(k) or []) \
                and all(isinstance(u, str) for u in s.get("list") or [])
            return s if ok else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            log.warning("the last song cannot be read: %s", e)
            return None

    def list_played(self, uris: list) -> None:
        with self.lock:
            self.asked = list(uris)

    def see(self, s: dict) -> None:
        """A report of this PC's player, twice a second. On disk at a new
        song, at a pause, and now and then in between."""
        if not s.get("uri") or not s.get("name"):
            return
        with self.lock:
            old = self.song or {}
            song = {k: s.get(k) for k in KEEP}
            song["list"] = None if s.get("context_uri") else self.asked if s["uri"] in self.asked else \
                old.get("list") if s["uri"] in (old.get("list") or []) else None
            paused = bool(s.get("paused"))
            new = song["uri"] != old.get("uri") or paused != self.quiet
            self.unsaved = self.unsaved or song != old
            self.song, self.quiet = song, paused
            due = self.unsaved and (new or time.monotonic() - self.written > WRITE_EVERY)
        if due:
            self.write()

    def change(self, **changes) -> None:
        """A place, shuffle or repeat set while it rests."""
        with self.lock:
            if self.song is None:
                return
            self.song = {**self.song, **changes}
            self.unsaved = True
        self.write()

    def write(self) -> None:
        with self.lock:
            if not self.unsaved or self.song is None:
                return
            self.written = time.monotonic()
            try:
                secretstore.write_whole(self.path, json.dumps(self.song, ensure_ascii=False).encode("utf-8"), tries=2, sync=False)
                self.unsaved = False
            except OSError as e:                # the next report tries again
                log.info("the last song is written later: %s", e)

    def forget(self) -> None:
        """A logout: nothing of the account stays."""
        with self.lock:
            self.song, self.asked, self.quiet, self.unsaved = None, [], None, False
            try:
                secretstore.write_whole(self.path, b"null", sync=False)     # (no file: a version that kept none)
            except OSError as e:
                log.warning("the last song could not be taken away: %s", e)

    def beside(self, which: str):
        """The song after or before it, as the player knew them; None: not known."""
        with self.lock:
            songs = [t for t in (self.song or {}).get(which) or [] if t.get("uri")]
        return (songs[0] if which == "next" else songs[-1]) if songs else None

    def again(self, uri: str = None) -> dict:
        """What to play (daemon.play_context): the song from its place, or
        another one of the same music from its start."""
        with self.lock:
            s = self.song
            wanted = uri or s["uri"]
            at = int(s.get("position") or 0) if wanted == s["uri"] and uri is None else 0
            if (s.get("duration") or 0) - at < AT_THE_END_MS:
                at = 0
            if s.get("context_uri"):
                a = {"context_uri": s["context_uri"], "offset_uri": wanted}
            elif wanted in (s.get("list") or []):
                a = {"uris": list(s["list"]), "offset": s["list"].index(wanted)}
            else:
                a = {"uris": [wanted]}
            return {**a, "only": wanted, "position_ms": at, "shuffle": bool(s.get("shuffle")),
                    "repeat": s.get("repeat_mode") or 0}
