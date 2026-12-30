"""Measure how long the daemon takes to apply a command to the local player.

Times from POST /api/cmd until /api/state reflects the change. Changes
volume by 1 and seeks 5 s forward, then puts both back.

Usage: python tools/latency.py [port]
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import client  # noqa: E402

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5173


def call(method, path, body=None):
    return client.call(PORT, method, path, body, timeout=10)


def now():
    return call("GET", "/api/state")["now"]


def timed(name, arg, done, limit=5.0):
    start = time.perf_counter()
    call("POST", "/api/cmd", {"name": name, "arg": arg})
    while time.perf_counter() - start < limit:
        if done(now()):
            return (time.perf_counter() - start) * 1000
        time.sleep(0.01)
    return None


def report(label, ms):
    print(f"{label:28} {'TIMEOUT' if ms is None else f'{ms:6.0f} ms'}")


t = now()
if not t or not t.get("local"):
    sys.exit("not playing on this PC; start playback here first")
vol = t["volume"]
for _ in range(3):
    report(f"volume {vol} -> {vol - 1}", timed("volume", vol - 1, lambda s: s["volume"] == vol - 1))
    report(f"volume {vol - 1} -> {vol}", timed("volume", vol, lambda s: s["volume"] == vol))
for _ in range(2):
    p = now()["position"]
    target = p + 5000
    report("seek +5 s", timed("seek", target, lambda s: abs(s["position"] - target) < 1200))
    p = now()["position"]
    target = max(0, p - 5000)
    report("seek -5 s", timed("seek", target, lambda s: abs(s["position"] - target) < 1200))

# Stress: the pattern that froze the player before (rapid overlapping commands).
print("stress: 20 volume changes 30 ms apart, then 6 seeks 150 ms apart")
for i in range(20):
    call("POST", "/api/cmd", {"name": "volume", "arg": vol - (i % 2)})
    time.sleep(0.03)
for i in range(6):
    p = now()["position"]
    call("POST", "/api/cmd", {"name": "seek", "arg": max(0, p + (2000 if i % 2 == 0 else -2000))})
    time.sleep(0.15)
time.sleep(3)
st = call("GET", "/api/state")
print(f"after stress: page age {st['page_age']} s, ready {st['ready']}, sdk stalls {st['sdk_stalls']}, "
      f"still playing here {bool(st['now'] and st['now']['local'] and not st['now']['paused'])}, volume {st['volume']}")
call("POST", "/api/cmd", {"name": "volume", "arg": vol})
slow = [l for l in call("GET", "/api/log") if "timed out" in l or " took " in l or "error" in l.lower()]
print("player log, slow or failed SDK calls:", slow[-10:] or "none")
