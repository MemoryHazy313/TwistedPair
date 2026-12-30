"""Live: does n (next) land on the app queue's songs, in order? CHANGES
PLAYBACK. Puts two test songs at the front of the queue and skips through
them; the user's own queued songs stay in the queue (a song already handed to
Spotify plays first, as it would anyway).
Usage: .venv\\Scripts\\python tools\\skip_queue_test.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import client, config  # noqa: E402

PORT = int(config.load()["port"])


def call(method, path, body=None):
    return client.call(PORT, method, path, body, timeout=30)


def now():
    return call("GET", "/api/state")["now"]


def wait_change(uri, secs=10):
    end = time.time() + secs
    while time.time() < end:
        n = now()
        if n and n["uri"] != uri:
            return n
        time.sleep(0.1)
    return None


start = now()
if not start or start["paused"]:
    sys.exit("start some music first")
q = call("GET", "/api/queue")
handed = q["handed_over"]
mine = [t["uri"] for t in q["items"]]
liked = call("GET", "/api/library/liked")["items"]
X, Y = [t for t in liked[100:200] if t["uri"] not in mine and t["uri"] != start["uri"]][:2]
call("POST", "/api/queue/action", {"op": "play_next", "track": Y})
call("POST", "/api/queue/action", {"op": "play_next", "track": X})
expected = ([handed] if handed else []) + [X, Y]
print("expected after each n:", " | ".join(t["name"] for t in expected), flush=True)

failed = 0
cur = start
for want in expected:
    call("POST", "/api/cmd", {"name": "next"})
    got = wait_change(cur["uri"])
    ok = bool(got) and got["uri"] == want["uri"]
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  n -> {got['name'] if got else None}   (expected {want['name']})", flush=True)
    cur = got or cur
    time.sleep(1.5)

left = [t["uri"] for t in call("GET", "/api/queue")["items"]]
check = left == mine[len(left) - len(mine):] if left else not mine
print(f"{'PASS' if left == mine else 'FAIL'}  your own queued songs are untouched ({len(left)} left)")
failed += left != mine
print("ALL PASSED" if not failed else f"{failed} FAILED")
