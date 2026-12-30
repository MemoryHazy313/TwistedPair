"""Measure how long next / previous / play-from-list / shuffle / repeat take.
CHANGES PLAYBACK (a few skips; shuffle and repeat are put back afterwards).

For each action: "accepted" = the daemon answered the command; "visible" =
/api/state shows the change; "audio" = for song changes, the new song's
position has started moving (the song is actually playing).
Usage: .venv\\Scripts\\python tools\\latency_actions.py [--direct]
  --direct  for play-from-list, also time a variant without device_id
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair import client, config  # noqa: E402

PORT = int(config.load()["port"])


def call(method, path, body=None):
    return client.call(PORT, method, path, body, timeout=30)


def state():
    return call("GET", "/api/state")


def until(cond, secs=15, step=0.02):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < secs:
        s = state()
        if cond(s):
            return time.perf_counter(), s
        time.sleep(step)
    return None, state()


def song_change(label, name, arg=None):
    before = state()["now"]
    t0 = time.perf_counter()
    call("POST", "/api/cmd", {"name": name, "arg": arg})
    t_ack = time.perf_counter()
    t_vis, s = until(lambda s: s["now"] and s["now"]["uri"] != before["uri"])
    t_seen, s2 = until(lambda s: s["now"] and s["now"]["uri"] != before["uri"] and s["now"]["position"] > 0
                       and not s["now"]["paused"])
    # when the song really started: when its position was reported, minus that position
    # (fetched_at is the daemon's receive time of the player's report)
    t_audio = None
    if t_seen:
        now_ = s2["now"]
        age = time.time() - now_["fetched_at"]
        t_audio = t_seen - age - now_["position"] / 1000
    ms = lambda t: f"{(t - t0) * 1000:6.0f} ms" if t else "  timeout"
    print(f"{label:28} accepted {ms(t_ack)}   visible {ms(t_vis)}   playing {ms(t_audio)}"
          f"   -> {s['now']['name'][:30] if s['now'] else None}", flush=True)
    time.sleep(1.5)


def toggle(label, name, arg, check):
    t0 = time.perf_counter()
    call("POST", "/api/cmd", {"name": name, "arg": arg})
    t_ack = time.perf_counter()
    t_vis, _ = until(check)
    ms = lambda t: f"{(t - t0) * 1000:6.0f} ms" if t else "  timeout"
    print(f"{label:28} accepted {ms(t_ack)}   visible {ms(t_vis)}", flush=True)
    time.sleep(1.0)


s0 = state()["now"]
if not s0 or s0["paused"]:
    sys.exit("start some music first")
print(f"playing {s0['name']} on {s0['device_name']} (local={s0['local']})\n", flush=True)

song_change("n (next)", "next")
song_change("n (next) again", "next")
song_change("p (previous)", "prev")

liked = call("GET", "/api/library/liked")["items"]
song_change("Enter in Liked Songs", "play_context", {"context_uri": "liked", "offset_uri": liked[20]["uri"]})
song_change("Enter in Liked Songs again", "play_context", {"context_uri": "liked", "offset_uri": liked[40]["uri"]})

sh = state()["now"]["shuffle"]
rep = state()["now"]["repeat_mode"]
toggle("s (shuffle)", "shuffle", not sh, lambda s: s["now"]["shuffle"] == (not sh))
toggle("s (shuffle back)", "shuffle", sh, lambda s: s["now"]["shuffle"] == sh)
toggle("r (repeat)", "repeat", "context" if rep == 0 else "off", lambda s: s["now"]["repeat_mode"] != rep)
toggle("r (repeat back)", "repeat", ["off", "context", "track"][rep], lambda s: s["now"]["repeat_mode"] == rep)
