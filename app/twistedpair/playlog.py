"""The play log (daemon side): every song played, on any device, kept forever
 (pages show the last 30 days). SQLite from the
standard library, one file: config.PLAYS_DB.

Two sources:
- observe(): every playback update the daemon sees (this PC's player every
  0.5 s, another device through the 5 s poll). Time is counted only while the
  song plays, from the wall clock between updates (at most STEP_CAP per step,
  so seeks and gaps add nothing). A play is written the moment a song is on
  (a song played at any point belongs in Recently
  played) and its listened time updated as it goes and when the song ends.
- backfill(): Spotify's last 50 plays (/me/player/recently-played), for the
  time the daemon was not running. A play already logged is not added twice.
"""

import json
import logging
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

STEP_CAP = 10.0              # most seconds one update may add (remote polls are 5 s apart)
MATCH_SLACK = 120            # seconds of slack when matching Spotify's plays to logged ones
SCHEMA = """
CREATE TABLE IF NOT EXISTS plays (
    id INTEGER PRIMARY KEY,
    uri TEXT NOT NULL, track_id TEXT, name TEXT, artists TEXT, album TEXT,
    duration_ms INTEGER, started_at REAL NOT NULL, listened_ms INTEGER,
    device TEXT, context_uri TEXT, source TEXT
);
CREATE INDEX IF NOT EXISTS plays_started ON plays(started_at);
CREATE INDEX IF NOT EXISTS plays_uri ON plays(uri);
"""


def _artists(x) -> list:
    return [{"id": a.get("id"), "name": a.get("name") or ""} if isinstance(a, dict) else {"id": None, "name": a}
            for a in x or []]


def _album(a) -> dict:
    a = a or {}
    uri = a.get("uri")
    images = a.get("images") or []
    return {"id": a.get("id") or (uri.rsplit(":", 1)[-1] if uri else None), "uri": uri, "name": a.get("name") or "",
            "image": a.get("image") or (images[-1]["url"] if images else None)}


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PlayLog:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()
        self.cur = None              # the song being listened to: what observe() keeps between updates

    # ---------- logging ----------

    def observe(self, s: dict, device: str = None, local: bool = True, now: float = None) -> None:
        now = time.time() if now is None else now
        uri, pos, dur = s.get("uri"), s.get("position") or 0, s.get("duration") or 0
        if str(uri).startswith(("spotify:episode:", "spotify:chapter:")):
            uri = None                      # the log, Top and "this week" are about music
        with self.lock:
            c = self.cur
            looped = c is not None and uri == c["uri"] and dur and c["pos"] > dur - 10_000 and pos < 5_000
            if c is None or uri != c["uri"] or looped:
                self._finish()
                self.cur = None if not uri else {
                    "uri": uri, "s": s, "started": now - pos / 1000, "listened": 0.0, "t": now, "pos": pos,
                    "playing": not s.get("paused"), "row": None, "device": device,
                    "source": "player" if local else "remote"}
                if self.cur is not None:
                    # a play is logged the moment the song is on (a song played at
                    # any point belongs in Recently played); its listened time is updated as it goes
                    self.cur["row"] = self._insert(s, self.cur["started"], 0.0, device, self.cur["source"])
                return
            if c["playing"]:
                c["listened"] += min(max(now - c["t"], 0.0), STEP_CAP) * 1000
            c.update(t=now, pos=pos, playing=not s.get("paused"), s=s)
            if c["row"] is None:
                c["row"] = self._insert(s, c["started"], c["listened"], c["device"], c["source"])

    def _insert(self, t: dict, started: float, listened: float, device, source) -> int:
        cur = self.db.execute(
            "INSERT INTO plays (uri, track_id, name, artists, album, duration_ms, started_at, listened_ms, device,"
            " context_uri, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (t["uri"], t.get("id"), t.get("name") or "",
             json.dumps(_artists(t.get("artist_links") or t.get("artists")), ensure_ascii=False),
             json.dumps(_album(t.get("album")), ensure_ascii=False), int(t.get("duration") or 0), started,
             int(listened), device, t.get("context_uri"), source))
        self.db.commit()
        return cur.lastrowid

    def _finish(self) -> None:
        c = self.cur
        if c and c["row"] is not None:
            self.db.execute("UPDATE plays SET listened_ms = ? WHERE id = ?", (int(c["listened"]), c["row"]))
            self.db.commit()

    def close(self) -> None:
        """Daemon shutdown: keep the listened time of the song on now."""
        with self.lock:
            self._finish()
            self.cur = None

    def backfill(self, items: list) -> int:
        """Add Spotify's recent plays the log does not have. Spotify's
        played_at is taken as the end of the play. Returns how many were added;
        a matching logged play gets the artist and album ids Spotify sends."""
        added = 0
        with self.lock:
            for it in items or []:
                t = it.get("track") or {}
                if not t.get("uri") or not it.get("played_at"):
                    continue
                end = datetime.fromisoformat(it["played_at"].replace("Z", "+00:00")).timestamp()
                dur = (t.get("duration_ms") or 0) / 1000
                row = self.db.execute(
                    "SELECT id FROM plays WHERE uri = ? AND started_at BETWEEN ? AND ?",
                    (t["uri"], end - dur - MATCH_SLACK, end + MATCH_SLACK)).fetchone()
                if row:
                    self.db.execute("UPDATE plays SET artists = ?, album = ? WHERE id = ?",
                                    (json.dumps(_artists(t.get("artists")), ensure_ascii=False),
                                     json.dumps(_album(t.get("album")), ensure_ascii=False), row[0]))
                    continue
                track = {"uri": t["uri"], "id": t.get("id"), "name": t.get("name"), "artists": t.get("artists"),
                         "album": t.get("album"), "duration": t.get("duration_ms"),
                         "context_uri": (it.get("context") or {}).get("uri")}
                self._insert(track, end - dur, dur * 1000, None, "spotify")
                added += 1
            self.db.commit()
        return added

    # ---------- reading ----------

    COLS = "uri, track_id, name, artists, album, duration_ms, started_at, listened_ms, device, context_uri"

    @staticmethod
    def _track(r) -> dict:
        """A row in the shape the pages use (library.norm_track) plus when it was played."""
        uri, tid, name, artists, album, dur, started, listened, device, ctx = r
        alb = json.loads(album or "{}")
        alb.setdefault("year", "")
        return {"id": tid, "uri": uri, "name": name or "", "artists": json.loads(artists or "[]"), "album": alb,
                "duration": dur or 0, "explicit": False, "is_local": False, "added_at": iso(started),
                "played_at": started, "device": device, "context_uri": ctx}

    def recent(self, n: int = 20) -> list:
        with self.lock:
            rows = self.db.execute(f"SELECT {self.COLS} FROM plays ORDER BY started_at DESC LIMIT ?", (n,)).fetchall()
        return [self._track(r) for r in rows]

    def since(self, days: float, now: float = None) -> list:
        """Every play of the last `days` days, newest first."""
        start = (time.time() if now is None else now) - days * 86400
        with self.lock:
            rows = self.db.execute(f"SELECT {self.COLS} FROM plays WHERE started_at >= ? ORDER BY started_at DESC",
                                   (start,)).fetchall()
        return [self._track(r) for r in rows]

    def listened(self, days: float, now: float = None) -> list:
        """Every play of the last `days` days with "heard": the ms listened to (None: not known)."""
        start = (time.time() if now is None else now) - days * 86400
        with self.lock:
            rows = self.db.execute(f"SELECT {self.COLS} FROM plays WHERE started_at >= ?", (start,)).fetchall()
        return [{**self._track(r), "heard": r[7]} for r in rows]

    def week(self, now: float = None) -> list:
        """[(day, minutes listened)] of the last seven days, today last. A
        play without a listened time (from another device) counts whole."""
        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        days = [today - timedelta(days=6 - i) for i in range(7)]
        with self.lock:
            rows = self.db.execute("SELECT started_at, COALESCE(listened_ms, duration_ms, 0) FROM plays WHERE started_at >= ?",
                                   (days[0].timestamp(),)).fetchall()
        ms = Counter()
        for at, heard in rows:
            ms[datetime.fromtimestamp(at).date()] += heard
        return [(d.strftime("%a"), round(ms[d.date()] / 60000)) for d in days]

    def first_played(self):
        """When the earliest play in the log started (None if it is empty)."""
        with self.lock:
            return self.db.execute("SELECT MIN(started_at) FROM plays").fetchone()[0]

    def top_tracks(self, days: float, n: int = 10, now: float = None) -> list:
        """Most played songs of the last `days` days: the latest play of each,
        with "count", most played first (ties: played more recently first)."""
        best = {}
        for t in self.since(days, now):              # newest first: the first seen is the latest play
            b = best.setdefault(t["uri"], {**t, "count": 0})
            b["count"] += 1
        return sorted(best.values(), key=lambda t: (-t["count"], -t["played_at"]))[:n]

    def top_artists(self, days: float, n: int = 10, now: float = None) -> list:
        counts = {}
        for t in self.since(days, now):
            for a in t["artists"]:
                key = a["name"].lower()              # plays seen here have names only; Spotify's have ids too
                c = counts.setdefault(key, {"id": a.get("id"), "uri": f"spotify:artist:{a['id']}" if a.get("id") else None,
                                            "name": a["name"], "genres": [], "image": None, "count": 0})
                c["count"] += 1
                c["id"] = c["id"] or a.get("id")
        return sorted(counts.values(), key=lambda a: -a["count"])[:n]
