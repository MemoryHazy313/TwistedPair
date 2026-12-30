"""Live: a burst of n / p ends in one jump (skip_to) to the right song, forward
through Spotify's upcoming songs and back through the app's history. CHANGES
PLAYBACK. Usage: .venv\\Scripts\\python tools\\burst_live_test.py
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


def state():
    return call("GET", "/api/state")


def wait_for(uri, secs=10):
    t0 = time.perf_counter()
    seen = []
    while time.perf_counter() - t0 < secs:
        n = state()["now"]
        if n and (not seen or seen[-1] != n["name"]):
            seen.append(n["name"])
        if n and n["uri"] == uri:
            return time.perf_counter() - t0, seen
        time.sleep(0.05)
    return None, seen


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:46} {detail}", flush=True)


s = state()
if not s["now"] or s["now"]["paused"]:
    sys.exit("start some music first")
for _ in range(30):                       # Spotify's upcoming list arrives a second after a song starts
    s = state()
    if len(s.get("spotify_upcoming") or []) >= 5:
        break
    time.sleep(0.5)
up = s["spotify_upcoming"]
check("upcoming songs known", len(up) >= 5, f"{len(up)}")

# forward: like pressing n five times fast (first press skips, then one jump)
target = up[4]
start = s["now"]
call("POST", "/api/cmd", {"name": "next"})
time.sleep(0.25)
call("POST", "/api/cmd", {"name": "skip_to", "arg": {"uri": target["uri"]}})
took, seen = wait_for(target["uri"])
check("5 quick n land on the 5th song", took is not None, f"{target['name'][:28]} in {took or 0:.1f} s")
check("only one song in between was loaded", len(seen) <= 3, " -> ".join(x[:18] for x in seen))
time.sleep(2.5)

# back: like pressing p three times fast, through the app's history
h = state()["history"]
check("history has the songs played", len(h) >= 3, " | ".join(x["name"][:15] for x in h[-4:]))
target = h[-3]
call("POST", "/api/cmd", {"name": "prev"})
time.sleep(0.25)
call("POST", "/api/cmd", {"name": "skip_to", "arg": {"uri": target["uri"]}})
took, seen = wait_for(target["uri"])
check("3 quick p go back 3 songs (not 2 cycling)", took is not None, f"{target['name'][:28]} in {took or 0:.1f} s")
print("ALL PASSED" if not failed else f"{failed} FAILED")
