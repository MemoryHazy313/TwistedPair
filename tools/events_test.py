"""The daemon's event stream (GET /api/events), in process on an unstarted
daemon with a temporary folder: a change is announced at once, a waiter
wakes within a fraction of a second, an unchanged state waits out its time,
the position advancing is not a change but a seek is. No Spotify calls.

Usage: .venv\\Scripts\\python tools\\events_test.py
"""

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-test-")      # nothing of the user's, no login
from twistedpair import config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="twistedpair-events-"))
config.PLAYS_DB = TMP / "plays.sqlite"
config.RECENT_FILE = TMP / "recent.json"
config.LAST_SONG_FILE = TMP / "last-song.json"
config.RELEASES_CACHE = TMP / "releases.json"
config.LIBRARY_CACHE = TMP / "library.json"
config.LYRICS_DIR = TMP / "lyrics"

from twistedpair import daemon as dmod  # noqa: E402
from twistedpair.client import KEY_HEADER  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:58} {detail}")


d = dmod.Daemon({**config.DEFAULTS, "port": 5996, "tray": False})
headers = {"Host": "127.0.0.1:5996", KEY_HEADER: d.api_key}


def get(path):
    route, _, query = path.partition("?")
    params = dict(part.split("=", 1) for part in query.split("&")) if query else {}
    st, body, _ = d.handle("GET", route, params, b"", headers)
    return st, json.loads(body)


def post_state(uri, position, paused=False, volume=50):
    body = json.dumps({"ready": True, "device_id": "dev", "volume": volume,
                       "state": {"uri": uri, "id": uri.rsplit(":", 1)[-1], "name": f"Song {uri[-1]}", "artists": ["A"],
                                 "album": {"name": "Al", "uri": None, "image": None}, "duration": 200_000,
                                 "position": position, "paused": paused, "shuffle": False, "repeat_mode": 0}}).encode()
    d.handle("POST", "/bridge/state", {}, body, {"Host": "127.0.0.1:5996", KEY_HEADER: d.page_key})


st, first = get("/api/events?since=0&wait=0")
check("the route answers with a state and a version", st == 200 and "version" in first and "now" in first, f"{st}")
post_state("spotify:track:a", 1000)
began = time.time()
st, s1 = get("/api/events?since=0&wait=0")
check("a song announced by the player bumps the version", s1["version"] > first["version"] and
      (s1["now"] or {}).get("uri") == "spotify:track:a", f"{first['version']} -> {s1['version']}")

t0 = time.time()
st, same = get(f"/api/events?since={s1['version']}&wait=0.8")
check("nothing changed: the waiter waits out its time and gets the same version",
      same["version"] == s1["version"] and 0.7 <= time.time() - t0 <= 1.5, f"{time.time() - t0:.2f} s")

post_state("spotify:track:a", 1000 + round((time.time() - began) * 1000))      # it plays on, nothing else: no change
st, s2 = get(f"/api/events?since={s1['version']}&wait=0")
check("the position advancing is not a change", s2["version"] == s1["version"])

post_state("spotify:track:a", 60_000)            # a jump: a seek
st, s3 = get(f"/api/events?since={s1['version']}&wait=0")
check("a seek is a change", s3["version"] > s1["version"])

post_state("spotify:track:a", 60_500, paused=True)
st, s4 = get(f"/api/events?since={s3['version']}&wait=0")
check("a pause is a change", s4["version"] > s3["version"] and s4["now"]["paused"])

got = {}


def waiter():
    t = time.time()
    got["st"], got["body"] = get(f"/api/events?since={s4['version']}&wait=5")
    got["took"] = time.time() - t


th = threading.Thread(target=waiter)
th.start()
time.sleep(0.3)
post_state("spotify:track:b", 0)
th.join(6)
check("a waiter wakes the moment the next song is reported", not th.is_alive() and got["body"]["version"] > s4["version"]
      and got["body"]["now"]["uri"] == "spotify:track:b" and 0.25 <= got["took"] <= 1.0, f"{got.get('took', 0):.2f} s")

post_state("spotify:track:b", 500, volume=20)
st, s5 = get(f"/api/events?since={got['body']['version']}&wait=0")
check("a volume change is a change", s5["version"] > got["body"]["version"] and s5["now"]["volume"] == 20)

st, bad = get("/api/events?since=notanumber&wait=zzz")
check("bad parameters are taken as the defaults, no error", st == 200 and "version" in bad)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
