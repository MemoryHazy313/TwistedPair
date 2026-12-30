"""Who made a song: from MusicBrainz, a free public database (Spotify gives
apps no credits). Asked only when somebody opens a song's credits, and what goes there is the recording's international code
(ISRC, which Spotify names) and nothing else: no song or artist name, no
account, no word of this app. Answers are kept on disk, so each song is asked
for once.

MusicBrainz takes one request a second and answers 503 when it is busy: both
are kept to here. Its search is overloaded most of the time; looking a code up
is exact and is not (measured the same day).
"""

import json
import logging
import re
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import config

log = logging.getLogger(__name__)
SERVER = "https://musicbrainz.org/ws/2/"
AGENT = "music-credits-client/1.0"
GAP, TIMEOUT = 1.1, 10          # s between requests, s for an answer
PATIENCE = 30                   # s for one song in all: the window waits no longer than a minute
ANSWER_MAX = 2 * 1024 * 1024
NONE_FRESH = 7 * 86400                  # "nothing known" is asked again after a week: people add to it
ISRC = re.compile(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}")
MBID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SONG = re.compile(r"[A-Za-z0-9]{1,64}")
WROTE = {"writer": "Written by", "composer": "Music", "lyricist": "Words", "arranger": "Arranged by"}
MADE = {"producer": "Produced by", "engineer": "Engineer", "recording": "Recorded by", "mix": "Mixed by",
        "mastering": "Mastered by", "programming": "Programming", "remixer": "Remixed by", "sound": "Sound"}
PLAYED = {"vocal": "vocals", "instrument": "", "performer": "performer", "performing orchestra": "orchestra",
          "conductor": "conductor"}


def people(recording: dict) -> list:
    """[(what they did, [names])] in the order of a record sleeve: who wrote
    it, who made it, who plays; each name once per line."""
    rows = {}

    def add(what: str, name) -> None:
        if isinstance(name, str) and name and name not in rows.setdefault(what, []):
            rows[what].append(name)
    relations = [r for r in recording.get("relations") or [] if isinstance(r, dict)]
    for r in relations:
        for w in (r.get("work") or {}).get("relations") or []:
            if w.get("type") in WROTE:
                add(WROTE[w["type"]], (w.get("artist") or {}).get("name"))
    for kind, what in {**WROTE, **MADE}.items():
        for r in relations:
            if r.get("type") == kind:
                add(what, (r.get("artist") or {}).get("name"))
    played = {}
    for r in relations:
        if r.get("type") in PLAYED:
            name = (r.get("artist") or {}).get("name")
            parts = [str(a) for a in r.get("attributes") or [] if a not in ("additional", "guest", "solo")] or [PLAYED[r["type"]]]
            if name:
                played.setdefault(name, []).extend(p for p in parts if p and p not in played.get(name, []))
    out = [[what, names] for what, names in rows.items() if names]
    return out + [[name, [", ".join(dict.fromkeys(parts)) or "performer"]] for name, parts in played.items()]


class Credits:
    def __init__(self, api, folder=None):
        self.api, self.folder = api, folder or config.APP_DIR / "cache" / "credits"
        self.asking, self.asked_at = threading.Lock(), 0.0

    def get(self, sid: str) -> dict:
        """{"rows": [[what, [names]]]}; no rows: MusicBrainz knows nothing."""
        if not SONG.fullmatch(sid):
            raise ValueError("not a song's id")
        path = self.folder / f"{sid}.json"
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
            if kept["rows"] or time.time() - kept["at"] < NONE_FRESH:
                return {"rows": kept["rows"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        code = str(((self.api.get(f"/tracks/{sid}") or {}).get("external_ids") or {}).get("isrc") or "").upper()
        rows, whole = self.ask(code) if ISRC.fullmatch(code) else ([], True)
        if whole:                               # (else asked again the next time)
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"rows": rows, "at": time.time()}, ensure_ascii=False), encoding="utf-8")
                tmp.replace(path)
            except OSError as e:
                log.warning("credits: not kept: %s", e)
        return {"rows": rows}

    def ask(self, code: str) -> tuple:
        """(the rows, whether every entry was read). Raises when none could be."""
        until = time.monotonic() + PATIENCE
        found = [r["id"] for r in (self.read(f"isrc/{code}?fmt=json", until) or {}).get("recordings") or []
                 if isinstance(r, dict) and MBID.fullmatch(str(r.get("id")))]
        best = []
        for mbid in found[:3]:                  # one code, sometimes several entries: the fullest
            try:
                rows = people(self.read(f"recording/{mbid}?inc=artist-rels+work-rels+work-level-rels&fmt=json", until) or {})
            except (OSError, ValueError):
                if not best:
                    raise
                return best, False              # what is there already is better than nothing
            best = max(best, rows, key=len)
            if len(best) > 3:
                break
        return best, True

    def read(self, path: str, until: float):
        """One answer; None: there is no such entry. Raises when it cannot be had by then."""
        with self.asking:
            n = -1
            while True:
                n += 1
                time.sleep(max(0.0, self.asked_at + GAP * (1 if n == 0 else 2 ** n) - time.monotonic()))
                self.asked_at = time.monotonic()
                try:
                    with urlopen(Request(SERVER + path, headers={"User-Agent": AGENT, "Accept": "application/json"}),
                                 timeout=TIMEOUT) as r:
                        raw = r.read(ANSWER_MAX + 1)
                    if len(raw) > ANSWER_MAX:
                        raise ValueError("an answer of that size is no song's")
                    d = json.loads(raw)
                    if not isinstance(d, dict):
                        raise ValueError("that is no answer of MusicBrainz")
                    return d
                except HTTPError as e:
                    if e.code == 404:
                        return None
                    if e.code != 503 or time.monotonic() + GAP * 2 ** (n + 1) > until:
                        raise
