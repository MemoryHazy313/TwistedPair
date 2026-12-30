"""Live test of the app-managed queue and the sleep timer. CHANGES PLAYBACK:
it queues songs, seeks near the end of each track to speed things up, and
pauses at the end. Run only with the user's go-ahead.

Plays on whatever is active; queues 4 songs from Liked Songs:
  add A, add B, add C, play-next D, move C before B, remove A
  expected order: D, C, B   (each checked as it starts playing)
Then: sleep timer "end of this track" pauses at the next change.
Leaves the queue empty and the sleep timer off.
Usage: .venv\\Scripts\\python tools\\queue_live_test.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import client, config  # noqa: E402

PORT = int(config.load()["port"])
failed = 0


def call(method, path, body=None):
    return client.call(PORT, method, path, body, timeout=30)


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:50} {detail}", flush=True)


def now():
    return call("GET", "/api/state")["now"]


def q(op, **kw):
    return call("POST", "/api/queue/action", {"op": op, **kw})


def wait_for(cond, secs, step=0.5):
    end = time.time() + secs
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


def play_out_current():
    """Seek to 12 s before the end and wait for the next track to start."""
    t = now()
    call("POST", "/api/cmd", {"name": "seek", "arg": max(0, t["duration"] - 12_000)})
    return wait_for(lambda: (n := now()) and n["uri"] != t["uri"] and n, 30)


start = now()
if not start or start["paused"]:
    sys.exit("start some music first (this test follows the playing track)")
print(f"playing: {start['name']} on {start['device_name']}", flush=True)

liked = call("GET", "/api/library/liked")["items"]
pool = [t for t in liked[5:60] if t["uri"] != start["uri"]]
A, B, C, D = pool[0], pool[1], pool[2], pool[3]
q("clear")
for t in (A, B, C):
    q("add", track=t)
q("play_next", track=D)
q("move", **{"from": 3, "to": 2})       # D, A, B, C -> D, A, C, B
q("remove", index=1)                    # -> D, C, B
names = [t["name"] for t in call("GET", "/api/queue")["items"]]
check("queue holds D, C, B after the edits", names == [D["name"], C["name"], B["name"]], str(names))

for label, expect in (("D (play next)", D), ("C (moved up)", C), ("B (last)", B)):
    got = play_out_current()
    check(f"{label} plays next", bool(got) and got["uri"] == expect["uri"],
          f"got {got['name'] if got else None}, expected {expect['name']}")

after = play_out_current()
check("queue empty: the playlist carries on", bool(after) and after["uri"] not in {D["uri"], C["uri"], B["uri"]},
      after["name"] if after else "")
check("nothing left in the app's queue", call("GET", "/api/state")["queue_count"] == 0)

call("POST", "/api/sleep", {"set": "end_of_track"})
check("sleep timer set", call("GET", "/api/state")["sleep"] == {"end_of_track": True})
t = now()
call("POST", "/api/cmd", {"name": "seek", "arg": max(0, t["duration"] - 6_000)})
paused = wait_for(lambda: (n := now()) and n["paused"], 20)
check("sleep timer paused at the end of the track", bool(paused))
check("sleep timer cleared itself", call("GET", "/api/state")["sleep"] is None)

q("clear")
call("POST", "/api/sleep", {"set": "off"})
print("ALL PASSED" if not failed else f"{failed} FAILED")
