"""Lyrics for the playing song (daemon side).

Synced lyrics from the net: sources in the
order LRCLIB -> YouTube Music (QQ Music dropped 2026-11-11: the user did not want
song details sent to Tencent's servers); synced lyrics from any source win
over plain text from a higher one; a search hit counts only when its title AND
artist fuzzy-match the song (score >= 70), studio versions before live / remix
/ karaoke; a second pass with a cleaned title (no brackets, no " - Remastered")
and the first artist. Not used: Musixmatch, Genius,
NetEase, KuGou, lyrics.ovh, AZLyrics.

Improvements possible here because Spotify says exactly what is playing:
- LRCLIB /api/get first, with track, artist, album and duration (an exact
  lookup; LRCLIB matches the duration within about 2 s).
- Every candidate's duration is compared with Spotify's: synced lyrics more
  than SYNC_TOLERANCE seconds off belong to another cut of the song (radio
  edit, live) and are kept only as plain text.
- Results are cached per Spotify track id in config.LYRICS_DIR, together with
  the user's timing nudge for that song.

YouTube Music goes through ytmusicapi; it is the daemon's one dependency outside the
standard library and is imported only when YouTube Music is asked.

Probed 2026-11-11: LRCLIB /get answers in about 0.1 s; YouTube Music about
3 s for search + lyrics.
"""

import json
import logging
import re
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import __version__, config

log = logging.getLogger(__name__)

TIMEOUT = 8                  # seconds per HTTP request
BUDGET = 25                  # seconds for the whole source chain; later sources are skipped after it
SYNC_TOLERANCE = 5           # seconds: a synced file further off Spotify's duration is used as plain text only
RETRY_AFTER = 300            # "nothing found" and plain-only results are looked up again after 5 minutes
MIN_SCORE = 70
ID_RE = re.compile(r"^[A-Za-z0-9]{1,64}$")      # Spotify ids; also keeps cache file names safe
USER_AGENT = f"TwistedPair/{__version__} (personal Spotify player)"


class SourceError(Exception):
    """A source could not be asked (network, server error); not the same as
    "this source has no lyrics", which is cached."""


def _http(url: str, params: dict = None, body=None, headers=None):
    if params:
        url += "?" + urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method="POST" if data is not None else "GET",
                  headers={"User-Agent": USER_AGENT, **({"Content-Type": "application/json"} if data else {}),
                           **(headers or {})})
    try:
        with urlopen(req, timeout=TIMEOUT) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:
        if getattr(e, "code", None) == 404:
            return None
        raise SourceError(f"{type(e).__name__}: {e}") from e


# ---------- fuzzy matching (rapidfuzz's token_set_ratio, on the standard library) ----------

def _lcs(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0]
        for j, cb in enumerate(b):
            cur.append(prev[j] + 1 if ca == cb else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1]


def ratio(a: str, b: str) -> float:
    """0-100 similarity (rapidfuzz fuzz.ratio: normalized indel distance)."""
    a, b = a[:200], b[:200]
    if not a and not b:
        return 100.0
    return 200.0 * _lcs(a, b) / (len(a) + len(b))


def token_set_ratio(a: str, b: str) -> float:
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    sect = ta & tb
    if sect and (not ta - tb or not tb - ta):
        return 100.0
    s = " ".join(sorted(sect))
    sa = " ".join(sorted(ta - tb))
    sb = " ".join(sorted(tb - ta))
    sab = f"{s} {sa}".strip()
    sba = f"{s} {sb}".strip()
    return max(ratio(sab, sba), ratio(s, sab) if s else 0.0, ratio(s, sba) if s else 0.0)


_VERSION_TAGS = re.compile(
    r"\s*[\(\[（【][^\)\]）】]*(live|remix|version|ver\.|edit|instrumental|karaoke|cover|"
    r"acoustic|explicit|clean|remaster|tv|feat\.?|ft\.)[^\)\]）】]*[\)\]）】]", re.I)
_DASH_TAG = re.compile(r"\s+-\s+.*\b(live|remix|version|edit|remaster(ed)?|mono|stereo|acoustic|demo|"
                       r"radio|mix|recorded|session)\b.*$", re.I)


def norm(s: str) -> str:
    s = _VERSION_TAGS.sub("", s or "")
    s = _DASH_TAG.sub("", s)
    return re.sub(r"\s+", " ", s).strip().lower()


_ARTIST_SEP = re.compile(r"\s*(?:[;,&/]|\bfeat\.?|\bft\.|\bx\b)\s*", re.I)


def match_score(title: str, artists: list, hit_title: str, hit_artists: list) -> float:
    """min(title similarity, similarity of our main artist to the hit's)."""
    t = max(token_set_ratio(norm(title), norm(hit_title)),
            token_set_ratio(title.lower(), (hit_title or "").lower()))
    main = norm(artists[0]) if artists else ""
    # one string can hold several artists ("BONES;grayera" is one of them)
    split = [p for x in hit_artists if x for p in _ARTIST_SEP.split(x) if p.strip()]
    hits = [norm(x) for x in split] + [norm(", ".join(x for x in hit_artists if x))]
    a = max([token_set_ratio(main, h) for h in hits if h] or [0])
    return min(t, a)


def is_alt_version(hit_title: str, title: str) -> bool:
    """True for live / remix / etc. versions the song itself is not."""
    h, q = (hit_title or "").lower(), title.lower()
    return any(k in h and k not in q for k in ("live", "remix", "karaoke", "instrumental", "ver.", "version"))


def rank(song: dict, hits: list) -> list:
    """hits: [(title, [artists], duration s or None, payload)] -> the matching
    ones, best first: studio before alternate versions, then closest duration,
    then best score."""
    dur = song["duration"] / 1000
    good = []
    for h_title, h_artists, h_dur, payload in hits:
        score = match_score(song["name"], song["artists"], h_title, h_artists)
        if score < MIN_SCORE:
            continue
        off = abs(h_dur - dur) if h_dur and dur else 999
        good.append(((is_alt_version(h_title, song["name"]), off > SYNC_TOLERANCE, -score, off),
                     (h_title, h_artists, h_dur, payload)))
    if not good and hits:
        log.info("  no hit matches %r by %r (top: %r by %r)", song["name"], song["artists"][:1],
                 hits[0][0], ", ".join(hits[0][1]))
    return [h for _, h in sorted(good, key=lambda x: x[0])]


# ---------- LRC ----------

_STAMP = re.compile(r"\[(\d+):(\d+)(?:[.:](\d+))?\]")


def parse_lrc(text: str):
    """[(ms, line)] sorted by time, or None. Handles 2- and 3-digit fractions
    and several time stamps on one line."""
    out = []
    for raw in (text or "").splitlines():
        raw = raw.strip()
        stamps = []
        while True:
            m = _STAMP.match(raw)
            if not m:
                break
            frac = m.group(3) or "0"
            ms = int(frac) * (10 if len(frac) == 2 else 1 if len(frac) == 3 else 100)
            stamps.append((int(m.group(1)) * 60 + int(m.group(2))) * 1000 + ms)
            raw = raw[m.end():].strip()
        out.extend((t, raw) for t in stamps)
    out.sort(key=lambda x: x[0])
    return out or None


def tidy(synced: list):
    """Drop empty lines at the start and end and collapse runs of empty ones
    (an empty line marks a break in the singing)."""
    out = []
    for t, text in synced:
        text = "" if text.strip() in ("", "♪") else text.strip()
        if not text and (not out or not out[-1][1]):
            continue
        out.append([t, text])
    while out and not out[-1][1]:
        out.pop()
    return out or None


def plain_lines(text: str) -> list:
    return [l.rstrip() for l in (text or "").strip().splitlines()]


# ---------- sources: each returns (synced or None, plain lines or None, duration s or None) or None ----------

def _usable(synced, plain):
    synced = tidy(synced) if synced else None
    if not plain and synced:
        plain = [t for _, t in synced]
    if plain and len("".join(plain)) < 20:
        return None, None
    return synced, plain


def lrclib(song: dict, title: str, artist: str, exact: bool):
    def result(d):
        if d.get("instrumental"):
            return {"instrumental": True, "duration": d.get("duration")}
        synced, plain = _usable(parse_lrc(d.get("syncedLyrics")), plain_lines(d.get("plainLyrics")))
        return {"synced": synced, "plain": plain, "duration": d.get("duration")} if plain else None

    if exact:
        params = {"track_name": title, "artist_name": artist}
        if song["duration"]:
            params["duration"] = round(song["duration"] / 1000)
        if song.get("album"):
            params["album_name"] = song["album"]
        body = _http("https://lrclib.net/api/get", params)
        return result(json.loads(body)) if body else None
    body = _http("https://lrclib.net/api/search", {"track_name": title, "artist_name": artist})
    hits = [(d.get("trackName", ""), [d.get("artistName", "")], d.get("duration"), d)
            for d in (json.loads(body) if body else [])[:20]]
    best_plain = None
    for h in rank(song, hits):
        r = result(h[3])
        if r and (r.get("synced") or r.get("instrumental")):
            return r
        best_plain = best_plain or r
    return best_plain


_ytm_client = None
_ytm_lock = threading.Lock()        # one ytmusicapi client, not thread-safe


def _ytmusic_client():
    """ytmusicapi's client, created on first use (the import costs time the
    daemon should not spend at start)."""
    global _ytm_client
    if _ytm_client is None:
        import requests
        from ytmusicapi import YTMusic

        class _TimeoutSession(requests.Session):
            def request(self, *a, **kw):
                kw.setdefault("timeout", TIMEOUT)
                return super().request(*a, **kw)

        _ytm_client = YTMusic(requests_session=_TimeoutSession())
    return _ytm_client


def ytmusic(song: dict, title: str, artist: str, exact: bool):
    """YouTube Music through ytmusicapi, as before."""
    try:
        with _ytm_lock:
            yt = _ytmusic_client()
            results = yt.search(f"{title} {artist}", filter="songs", limit=5)
            hits = [(r.get("title", ""), [x.get("name", "") for x in r.get("artists") or []],
                     r.get("duration_seconds"), r) for r in results if r.get("videoId")]
            ranked = rank(song, hits)
            if not ranked:
                return None
            best = ranked[0]
            watch = yt.get_watch_playlist(videoId=best[3]["videoId"])
            browse_id = watch.get("lyrics")
            if not browse_id:
                log.info("  YouTube Music: %r has no lyrics", best[0])
                return None
            ly = yt.get_lyrics(browse_id, timestamps=True)
    except Exception as e:          # network errors, and ytmusicapi's own when YouTube changes something
        raise SourceError(f"{type(e).__name__}: {e}") from e
    if not ly or not ly.get("lyrics"):
        return None
    if ly.get("hasTimestamps"):
        synced, plain = _usable([(l.start_time, l.text) for l in ly["lyrics"]], None)
    else:
        synced, plain = _usable(None, plain_lines(ly["lyrics"]))
    return {"synced": synced, "plain": plain, "duration": best[2]} if plain else None


SOURCES = (("LRCLIB", lrclib), ("YouTube Music", ytmusic))


def clean_title(title: str) -> str:
    t = re.sub(r"\s*[\(\[].*?[\)\]]", "", title)
    t = re.sub(r"\s+-\s+.*$", "", t)
    return t.strip()


def find(song: dict) -> dict:
    """Look the song up in every source. song: {"name", "artists", "album",
    "duration" (ms)}. Returns {"status": "found" | "instrumental" | "none" |
    "error", "source", "synced": [[ms, line]] or None, "plain": [lines]}."""
    deadline = time.time() + BUDGET
    title, artist = song["name"], (song["artists"] or [""])[0]
    passes = [(title, artist, False)]
    if clean_title(title) and clean_title(title) != title:
        passes.append((clean_title(title), artist, True))
    plain, errors, asked = None, 0, 0
    for q_title, q_artist, cleaned in passes:
        steps = ([("LRCLIB", lrclib, True)] if not cleaned else []) + [(n, f, False) for n, f in SOURCES]
        for name, fn, exact in steps:
            if time.time() > deadline:
                log.info("lyrics: out of time for %r", title)
                errors += 1
                break
            label = name + (" (cleaned title)" if cleaned else "") + (" exact" if exact else "")
            asked += 1
            try:
                r = fn(song, q_title, q_artist, exact)
            except (SourceError, ValueError, KeyError, TypeError, AttributeError) as e:
                log.info("lyrics: %s failed: %s", label, e)
                errors += 1
                continue
            if not r:
                continue
            if r.get("instrumental"):
                log.info("lyrics: %s says %r is instrumental", label, title)
                return {"status": "instrumental", "source": name, "synced": None, "plain": None}
            off = abs(r["duration"] - song["duration"] / 1000) if r.get("duration") and song["duration"] else 0
            if r["synced"] and off <= SYNC_TOLERANCE:
                log.info("lyrics: synced from %s for %r", label, title)
                return {"status": "found", "source": name, "synced": r["synced"], "plain": r["plain"]}
            if r["synced"]:
                log.info("lyrics: %s has synced lyrics for another cut (%.0f s off); kept as plain", label, off)
            plain = plain or {"status": "found", "source": name, "synced": None, "plain": r["plain"]}
    if plain:
        log.info("lyrics: plain only, from %s, for %r", plain["source"], title)
        return plain
    # every source failed: offline, not cached; some failed: "none" for now
    return {"status": "error" if errors == asked else "none", "incomplete": bool(errors),
            "source": None, "synced": None, "plain": None}


# ---------- cache and the daemon's entry points ----------

class LyricsStore:
    """Per-track results on disk, one lookup at a time per track, shared by
    every caller asking for it."""

    def __init__(self, folder=None):
        self.folder = folder or config.LYRICS_DIR
        self.lock = threading.Lock()
        self.running = {}           # track id -> threading.Event, set when its lookup is done

    def _path(self, track_id: str):
        return self.folder / f"{track_id}.json"

    def cached(self, track_id: str):
        try:
            with open(self._path(track_id), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _save(self, track_id: str, entry: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self._path(track_id).with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entry, f, ensure_ascii=False)
        tmp.replace(self._path(track_id))

    @staticmethod
    def fresh(entry) -> bool:
        if not entry:
            return False
        if entry["status"] in ("none",) or (entry["status"] == "found" and not entry.get("synced")):
            return time.time() - entry.get("fetched_at", 0) < RETRY_AFTER
        return True

    def get(self, song: dict, wait: bool = True):
        """The lyrics for song (needs "id"), looking them up if not cached.
        With wait=False, starts the lookup and returns what is cached (or None)."""
        tid = song["id"]
        if not ID_RE.match(tid or ""):
            raise ValueError("bad track id")
        entry = self.cached(tid)
        if self.fresh(entry):
            return entry
        with self.lock:
            ev = self.running.get(tid)
            owner = ev is None
            if owner:
                ev = self.running[tid] = threading.Event()
        if owner:
            if wait:
                return self._lookup(song, entry, ev)
            threading.Thread(target=self._lookup, args=(song, entry, ev), name="lyrics", daemon=True).start()
            return entry
        if wait:
            ev.wait(BUDGET + TIMEOUT)
            return self.cached(tid) or entry or {"status": "error", "source": None, "synced": None, "plain": None}
        return entry

    def _lookup(self, song: dict, old, ev: threading.Event):
        tid = song["id"]
        try:
            r = find(song)
            if r["status"] == "error":
                return old or r             # not cached: asked again next time
            latest = self.cached(tid) or old or {}       # keeps a nudge made while this ran
            entry = {**r, "fetched_at": time.time(), "offset_ms": latest.get("offset_ms", 0),
                     "song": {k: song.get(k) for k in ("name", "artists", "album", "duration")}}
            self._save(tid, entry)
            return entry
        except Exception:
            log.exception("lyrics lookup for %s", tid)
            return old or {"status": "error", "source": None, "synced": None, "plain": None}
        finally:
            with self.lock:
                self.running.pop(tid, None)
            ev.set()

    def prefetch(self, song) -> None:
        if song and ID_RE.match(song.get("id") or "") and song.get("name"):
            self.get(song, wait=False)

    def set_offset(self, track_id: str, offset_ms: int) -> None:
        if not ID_RE.match(track_id or ""):
            raise ValueError("bad track id")
        entry = self.cached(track_id)
        if entry is None:
            raise KeyError("no lyrics for that track yet")
        entry["offset_ms"] = max(-60_000, min(60_000, int(offset_ms)))
        self._save(track_id, entry)


def song_of(t: dict):
    """The lookup fields from any track shape the daemon handles (player page,
    remote poll, norm_track)."""
    if not t or not t.get("id"):
        return None
    album = t.get("album")
    return {"id": t["id"], "name": t.get("name") or "",
            "artists": [a["name"] if isinstance(a, dict) else a for a in t.get("artists") or []],
            "album": (album or {}).get("name") if isinstance(album, dict) else album or "",
            "duration": int(t.get("duration") or 0)}
