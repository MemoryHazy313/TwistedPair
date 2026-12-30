"""Offline test of the play log (playlog.py) and the Home / History / Top routes.

The database and the releases cache point at a temporary folder before the
daemon module is imported; the Daemon object is never started. The running
daemon, playback and the user's own plays.sqlite are not touched.
Usage: .venv\\Scripts\\python tools\\playlog_test.py
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-test-")      # nothing of the user's, no login
from twistedpair import config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="playlog_test_"))
config.PLAYS_DB = TMP / "plays.sqlite"
config.RELEASES_CACHE = TMP / "releases.json"
config.RECENT_FILE = TMP / "recent.json"
config.LAST_SONG_FILE = TMP / "last-song.json"
from twistedpair import daemon as dmod  # noqa: E402
from twistedpair.client import KEY_HEADER  # noqa: E402
from twistedpair.playlog import PlayLog, iso  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:62} {detail}")


T0 = 1_800_000_000.0


def song(name, dur=200_000, artists=("Artist A",)):
    return {"uri": f"spotify:track:{name}", "id": name, "name": name, "artists": list(artists),
            "album": {"name": "Album", "uri": "spotify:album:al1", "image": None}, "duration": dur}


def listen(pl, s, start, seconds, step=0.5, pos0=0, paused=False, device="This PC"):
    """Feed updates every `step` s for `seconds` s, as the player page does."""
    t, pos = start, pos0
    while t <= start + seconds + 1e-9:
        pl.observe({**s, "position": pos, "paused": paused}, device, True, now=t)
        t += step
        if not paused:
            pos += step * 1000
    return t


pl = PlayLog(TMP / "a.sqlite")
t = listen(pl, song("A"), T0, 40)
t = listen(pl, song("B"), t, 10)                 # skipped after 10 s
t = listen(pl, song("C"), t, 20, paused=True)    # paused the whole time
pl.observe({**song("D"), "position": 0, "paused": False}, "This PC", True, now=t)
uris = [x["uri"] for x in pl.recent(10)]
check("40 s listened counts as a play", "spotify:track:A" in uris, f"{uris}")
def listened_ms(uri):
    return pl.db.execute("SELECT listened_ms FROM plays WHERE uri=?", (uri,)).fetchone()[0]


check("a 10 s skip is a play too (any play shows, with its 10 s)", "spotify:track:B" in uris
      and 9_000 <= listened_ms("spotify:track:B") <= 11_500, f"{listened_ms('spotify:track:B')} ms")
check("a paused song is logged with no listening time", "spotify:track:C" in uris
      and listened_ms("spotify:track:C") <= 500, f"{listened_ms('spotify:track:C')} ms")
a = pl.recent(10)[0]
check("listened time is kept when the song ends (about 40 s)", 39_000 <= pl.db.execute(
    "SELECT listened_ms FROM plays WHERE uri='spotify:track:A'").fetchone()[0] <= 41_500)
check("a play has the shape the pages use", a["artists"] == [{"id": None, "name": "Artist A"}]
      and a["album"]["id"] == "al1" and a["added_at"] == iso(a["played_at"]))

pl2 = PlayLog(TMP / "b.sqlite")
s = song("E")
pl2.observe({**s, "position": 0, "paused": False}, None, True, now=T0)
pl2.observe({**s, "position": 150_000, "paused": False}, None, True, now=T0 + 1)    # seek far ahead
pl2.observe({**s, "position": 151_000, "paused": False}, None, True, now=T0 + 2)
check("a seek does not add listening time", pl2.cur["listened"] <= 2_000, f"{pl2.cur['listened']:.0f} ms")
pl2.observe({**s, "position": 0, "paused": False}, None, False, now=T0 + 3)
pl2.observe({**s, "position": 40_000, "paused": False}, None, False, now=T0 + 13)    # remote poll gap 10 s
check("a gap between polls adds at most 10 s", pl2.cur["listened"] <= 13_000, f"{pl2.cur['listened']:.0f} ms")

pl3 = PlayLog(TMP / "c.sqlite")
s = song("F", dur=60_000)
t = listen(pl3, s, T0, 59, pos0=0)
t = listen(pl3, s, t, 40, pos0=0)                # repeat one: starts over
pl3.observe({**song("G"), "position": 0, "paused": False}, None, True, now=t)
n = pl3.db.execute("SELECT COUNT(*) FROM plays WHERE uri='spotify:track:F'").fetchone()[0]
check("repeat-one gives two plays", n == 2, f"{n}")
short = song("H", dur=40_000)
t = listen(pl3, short, t, 22)
pl3.observe({**song("I"), "position": 0, "paused": False}, None, True, now=t)
check("a 40 s song counts after half of it", pl3.db.execute(
    "SELECT COUNT(*) FROM plays WHERE uri='spotify:track:H'").fetchone()[0] == 1)

# backfill from Spotify's recent plays
end_a = pl.recent(10)[-1]["played_at"] + 200       # A started at T0 and is 200 s long
items = [{"track": {"uri": "spotify:track:A", "id": "A", "name": "A", "duration_ms": 200_000,
                    "artists": [{"id": "ar1", "name": "Artist A"}],
                    "album": {"id": "al1", "uri": "spotify:album:al1", "name": "Album", "images": []}},
          "played_at": iso(end_a), "context": None},
         {"track": {"uri": "spotify:track:Z", "id": "Z", "name": "Z", "duration_ms": 180_000,
                    "artists": [{"id": "ar9", "name": "Artist Z"}],
                    "album": {"id": "al9", "uri": "spotify:album:al9", "name": "Other", "images": []}},
          "played_at": iso(T0 - 3600), "context": {"uri": "spotify:playlist:p1"}}]
added = pl.backfill(items)
check("backfill adds a play the log missed, not one it has", added == 1, f"added {added}")
again = pl.backfill(items)
check("a second backfill adds nothing", again == 0)
a = next(x for x in pl.since(10_000, now=T0 + 1000) if x["uri"] == "spotify:track:A")
check("a logged play gets Spotify's artist ids", a["artists"][0]["id"] == "ar1")

# counts and windows
pl4 = PlayLog(TMP / "d.sqlite")
now = time.time()
for i, (name, ago_days) in enumerate([("X", 1), ("X", 2), ("X", 3), ("Y", 1), ("Y", 40), ("Y", 41), ("Y", 42)]):
    pl4._insert({**song(name), "duration": 200_000}, now - ago_days * 86400, 60_000, None, "player")
top = pl4.top_tracks(30, 10)
check("most played counts only the last 30 days", [(t["uri"][-1], t["count"]) for t in top] == [("X", 3), ("Y", 1)],
      f"{[(t['uri'][-1], t['count']) for t in top]}")
check("older plays are kept (never pruned)", len(pl4.since(100)) == 7)
check("top artists by our counts", pl4.top_artists(30)[0]["count"] == 4 and pl4.top_artists(30)[0]["id"] is None)

# routes, in-process on an unstarted daemon
d = dmod.Daemon({**config.DEFAULTS, "port": 5997, "tray": False})
d.plays = pl4
d.library.data["artists"] = [{"id": "ar1", "name": "Artist A"}]
d.library.new_releases = {"ar1": {"checked": now, "items": [{"id": "r1", "uri": "spotify:album:r1", "name": "New",
                                                            "release_date": time.strftime("%Y-%m-%d")}]}}
headers = {"Host": "127.0.0.1:5997", KEY_HEADER: d.api_key}
st, body, _ = d.handle("GET", "/api/home", {}, b"", headers)
home = json.loads(body)
check("GET /api/home has the three sections", st == 200 and set(home) == {"recent", "most_played", "new_releases"}
      and home["most_played"][0]["count"] == 3 and home["new_releases"][0]["id"] == "r1")
st, body, _ = d.handle("GET", "/api/history", {"days": "30"}, b"", headers)
check("GET /api/history gives 30 days, newest first", st == 200 and len(json.loads(body)["items"]) == 4)
st, body, _ = d.handle("GET", "/api/top", {}, b"", headers)
top = json.loads(body)
w = top.get("windows") or {}
check("GET /api/top: our counts for 7 days, 30 days and all time", st == 200 and set(w) == {"7", "30", "all"})
check("...most played first, counted per window",
      [(t["uri"][-1], t["count"]) for t in w["30"]["tracks"]] == [("X", 3), ("Y", 1)]
      and [(t["uri"][-1], t["count"]) for t in w["all"]["tracks"]] == [("Y", 4), ("X", 3)]
      and [(t["uri"][-1], t["count"]) for t in w["7"]["tracks"]] == [("X", 3), ("Y", 1)], f"{w.get('all')}")
check("...and says when the log starts", abs(top["since"] - (now - 42 * 86400)) < 5)
st, _, _ = d.handle("GET", "/api/home", {}, b"", {"Host": "127.0.0.1:5997"})
check("the routes need the key", st == 403)
d.handle("GET", "/api/home", {}, b"", headers)
t0 = time.perf_counter()
for _ in range(20):
    d.handle("GET", "/api/home", {}, b"", headers)
ms = (time.perf_counter() - t0) / 20 * 1000
check("GET /api/home answers fast", ms < 50, f"{ms:.1f} ms")

# new releases: one artist per step, oldest check first, a 429 pauses the job
from twistedpair import library as libmod  # noqa: E402
from twistedpair.webapi import WebAPIError  # noqa: E402


class FakeAPI:
    def __init__(self):
        self.calls, self.fail = [], None

    def get(self, path, params=None, background=False):
        self.calls.append((path, background))
        if self.fail:
            raise self.fail
        return {"items": [{"id": "n" + path.split("/")[2], "uri": "spotify:album:x", "name": "x",
                           "release_date": time.strftime("%Y-%m-%d"), "artists": [], "images": []}]}


lib = libmod.Library(FakeAPI())
lib.updated = now
lib.data["artists"] = [{"id": "old", "name": "O"}, {"id": "new", "name": "N"}]
lib.new_releases = {"old": {"checked": now - 2 * 86400, "items": []}}
lib.releases_tick()
lib.releases_tick()
lib.releases_tick()
paths = [c[0] for c in lib.api.calls]
check("releases: never-checked artist first, then the stale one", paths == ["/artists/new/albums",
                                                                             "/artists/old/albums"], f"{paths}")
check("releases: nothing more until a day has passed", len(lib.api.calls) == 2)
check("releases: calls are marked as background (no retry on 429)", all(b for _, b in lib.api.calls))
check("releases: found albums show up", len(lib.releases()["items"]) == 2)
lib.new_releases["old"]["checked"] = 0
lib.api.fail = WebAPIError(429, "rate limited", retry_after=1800)
lib.releases_tick()
check("a 429 pauses the job as long as Spotify asks", 1700 < lib.releases_paused_until - time.time() <= 1800)
n = len(lib.api.calls)
lib.api.fail = None
lib.releases_tick()
check("...and while paused nothing is asked", len(lib.api.calls) == n)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
