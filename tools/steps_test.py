"""Quick skips on shuffled music (steps.py, daemon.skip_to): the real daemon
with a made-up player that is as slow, as deaf and as odd as the real one can
be. No network, no browser, nothing of the user's is read or written.

Usage: .venv\\Scripts\\python tools\\steps_test.py
"""

import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-steps-")


def no_net(*_a, **_k):
    raise OSError("no network in this test")


urllib.request.urlopen = socket.create_connection = no_net
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from twistedpair import config, daemon as dm  # noqa: E402

failed = 0
LIST = [f"S{i}" for i in range(30)]


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:92} {detail if not ok else ''}", flush=True)


class Sim:
    """A player that behaves as player.html: one command at a time, a report after each and every 0.5 s."""
    def __init__(s, order, ctx="spotify:playlist:p", shuffle=True, slow=None, lose=(), api_delay=0.05, queue_len=20, listed=None):
        home = Path(tempfile.mkdtemp(prefix="twistedpair-steps-"))      # each its own play log: they do not wait for each other
        config.PLAYS_DB, config.RECENT_FILE, config.QUEUE_FILE = home / "plays.sqlite", home / "recent.json", home / "queue.json"
        config.LAST_SONG_FILE = home / "last-song.json"
        s.d = dm.Daemon({**config.DEFAULTS, "port": 5998, "tray": False})
        s.d.history.clear(); s.d.lyrics.prefetch = lambda *a: None
        s.order, s.at, s.paused, s.shuffle, s.ctx = order, 0, False, shuffle, ctx
        s.slow, s.lose, s.n, s.log, s.over = slow or {}, lose, 0, [], False
        s.api_delay, s.queue_len, s.asked, s.listed = api_delay, queue_len, [], listed
        s.d.api.request = s.request
        s.d.tokens.access_token = lambda: "x"
        s.t0 = time.monotonic(); s.plock = threading.Lock()
        s.report(); 
        threading.Thread(target=s.loop, daemon=True).start(); threading.Thread(target=s.tick, daemon=True).start()
    def uri(s, i): return f"spotify:track:{s.order[i % len(s.order)]}"
    def t(s, i): 
        n = s.order[i % len(s.order)]
        return {"uri": f"spotify:track:{n}", "id": n, "name": n, "artists": ["x"], "artist_links": [{"id":"x","name":"x"}], "album": {"name": "a"}, "duration": 200000}
    def request(s, method, path, params=None, body=None, background=False):
        s.asked.append((round(time.monotonic()-s.t0,2), method, path, body))
        time.sleep(s.api_delay)
        if path == "/me/player/play" or (path == "/me/player/next" and method == "POST"):      # a new song starts
            name = str(((body or {}).get("offset") or {}).get("uri")).split(":")[-1]
            s.at = s.order.index(name) if name in s.order else s.at + 1
            s.paused, s.loaded = False, time.monotonic()
            s.report()
        if path == "/me/player/queue" and method == "GET":
            l = s.listed or [s.t(s.at+1+k) for k in range(s.queue_len)]
            return {"queue": [{**x, "type": "track", "artists": [{"id":"x","name":"x"}], "duration_ms": 200000} for x in l]}
        return None
    def report(s):
        with s.plock:
            st = {**s.t(s.at), "position": 1000, "paused": s.paused, "shuffle": s.shuffle, "repeat_mode": 0, "context_uri": s.ctx, "next": [s.t(s.at+1), s.t(s.at+2)], "prev": []}
            s.d.page_report({"ready": True, "device_id": "dev", "page_id": "pg", "volume": 70, "state": st, "stalls": 0, "troubles": []})
    def tick(s):
        while not s.over:
            time.sleep(0.5)
            if not s.busy: s.report()
    busy, loaded, deaf = False, 0.0, 0.0
    def loop(s):
        while not s.over:
            with s.d.cmd_cond:
                if not s.d.commands: s.d.cmd_cond.wait(timeout=1)
                cmds, s.d.commands = s.d.commands, []
            for c in cmds:
                s.busy = True
                if c["name"] == "next":
                    s.n += 1
                    time.sleep(s.slow.get(s.n, 0.05))
                    if s.n not in s.lose: s.at += 1; s.paused = False
                    s.loaded = time.monotonic()
                elif c["name"] == "prev": time.sleep(.05); s.at -= 1; s.paused = False; s.loaded = time.monotonic()
                elif c["name"] == "pause":
                    time.sleep(.03)
                    s.paused = time.monotonic() - s.loaded > s.deaf         # lost while a song loads, as the real one does
                elif c["name"] in ("play", "toggle"):
                    s.paused = c["name"] == "toggle" and not s.paused
                s.log.append((round(time.monotonic()-s.t0, 2), c["name"], s.order[s.at % len(s.order)]))
                s.report()
            s.busy = False
    def on(s): return s.order[s.at % len(s.order)]
    def cmd(s, name, arg=None): 
        t = time.monotonic(); r = s.d.api_cmd({"name": name, "arg": arg}); return r[0], round(time.monotonic()-t, 2)
    def to(s, name): return s.cmd("skip_to", {"uri": f"spotify:track:{name}"})


def settle(s, seconds: float = 12.0, on: str = None) -> None:
    """Until no walk is under way (and the wanted song is on)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and (s.d.steps.walk is not None or (on and s.on() != on)):
        time.sleep(0.03)
    time.sleep(0.4)


def plays(s) -> list:
    return [c for c in s.asked if c[1] == "PUT" and c[2] == "/me/player/play"]


s = Sim(LIST)
time.sleep(0.2)
_code, took = s.to("S8")
check("a jump is answered at once", took < 0.2, took)
time.sleep(0.9)
s.cmd("pause")
time.sleep(1.5)
check("a pause on the way ends it: silence stays", s.paused and s.on() != "S8", s.on())
s.over = True

s = Sim(LIST)
time.sleep(0.2)
began = time.time()
s.to("S8")
settle(s, on="S8")
check("a plain jump of 8: that song, by steps alone", s.on() == "S8" and s.n == 8 and not plays(s), (s.on(), s.n))
heard = [t["name"] for t in s.d.plays.recent(20) if t["played_at"] > began]
check("the songs passed over were not heard: not in the log, not in the history", heard[:1] == ["S8"] and not {"S3", "S5"} & set(heard)
      and [h["name"] for h in s.d.history][-1:] == ["S0"], (heard, [h["name"] for h in s.d.history]))
s.d.history.append({"uri": "spotify:track:S12", "name": "S12", "context_uri": s.ctx})
s.cmd("skip_to", {"uri": "spotify:track:S12", "way": "next"})
settle(s, on="S12")
check("a song heard before, but ahead: still by steps", s.on() == "S12" and not plays(s), (s.on(), plays(s)))
s.cmd("skip_to", {"uri": "spotify:track:S8", "way": "prev"})
time.sleep(0.4)
check("back: through the history, as before", len(plays(s)) == 1, plays(s))
s.over = True

for late in (1.1, 1.6, 2.4):
    s = Sim(LIST, slow={6: late})
    time.sleep(0.2)
    s.to("S6")
    settle(s, on="S6")
    time.sleep(1.2)
    check(f"the last step takes {late} s: not sent again", s.on() == "S6" and s.n == 6, (s.on(), s.n))
    s.over = True

s = Sim(LIST, lose=(2, 5))
time.sleep(0.2)
s.to("S7")
settle(s, on="S7")
check("two steps are lost: made up for, no more", s.on() == "S7" and s.n == 9, (s.on(), s.n))
s.over = True

s = Sim(LIST)
time.sleep(0.2)
s.cmd("next")
time.sleep(0.35)
s.to("S6")
time.sleep(0.3)
s.cmd("next")
s.cmd("next")
settle(s, on="S8")
check("next pressed during a jump: the goal moves on by as many", s.on() == "S8" and not plays(s), s.on())
s.to("S11")
time.sleep(0.4)
s.to("S14")
settle(s, on="S14")
check("another burst during a jump: one walk to the last one", s.on() == "S14" and not plays(s), s.on())
s.to("S20")
time.sleep(0.5)
s.cmd("prev")
time.sleep(1.5)
check("previous during a jump ends it", s.on() not in ("S20",) and s.d.steps.walk is None and s.log[-1][1] == "prev", (s.on(), s.log[-3:]))
s.over = True

s = Sim(LIST, listed=[], queue_len=0)
time.sleep(0.2)
real_list = [f"T{i}" for i in range(20)]
s.listed = [{"uri": f"spotify:track:{n}", "id": n, "name": n, "artists": [], "album": {}, "duration": 1} for n in ("S1", "S2", "X3", "X4", "X5")]
s.d.upcoming = (time.time(), s.listed)
s.to("X5")
settle(s)
check("the order was another one: the wanted song is played directly", len(plays(s)) == 1 and "X5" in str(plays(s)[0][3]), (s.on(), plays(s)))
s.over = True

s = Sim(LIST, api_delay=1.2, queue_len=20)
time.sleep(0.2)
s.d.read_ahead, s.d.upcoming = [], (0.0, [])
t = threading.Thread(target=s.to, args=("S9",))
t.start()
time.sleep(0.4)
_code, took = s.cmd("next")
check("while Spotify is asked what comes next, another skip does not wait", took < 0.5, took)
t.join(5)
settle(s, on="S9")
check("...and the jump arrives", s.on() == "S9", s.on())
s.over = True

s = Sim(["S0", "S1", "S2", "S3", "S4"], lose=(3,))
time.sleep(0.2)
s.d.upcoming = (time.time(), [{"uri": f"spotify:track:S{i % 5}"} for i in range(1, 15)])
s.at = 3
s.report()
s.to("S1")
settle(s, on="S1")
check("a short list that repeats: a lost step costs one, not a whole round", s.on() == "S1" and s.n <= 5, (s.on(), s.n))
s.over = True

s = Sim(LIST)
time.sleep(0.2)
s.to("S9")
time.sleep(0.7)
s.d.silence()
time.sleep(1.2)
check("the sleep timer, a logout or quitting during a jump: silence", s.paused, s.on())
s.over = True

for name in ("pause", "toggle"):
    s = Sim(LIST)
    s.deaf = 0.6
    time.sleep(0.2)
    s.cmd("next")
    time.sleep(0.12)
    s.cmd(name)
    time.sleep(2.2)
    check(f"a {name} while the next song loads is lost by the player, and holds all the same", s.paused, s.log)
    s.cmd("next")
    time.sleep(0.12)
    s.cmd("pause")
    time.sleep(0.1)
    s.cmd("play")
    time.sleep(2.0)
    check("...but not against a play that comes after it", not s.paused, s.log[-5:])
    s.over = True
s = Sim(LIST)
s.deaf = 0.6
time.sleep(0.2)
s.to("S9")
time.sleep(0.8)
s.cmd("pause")
time.sleep(2.5)
check("a pause in the middle of a jump holds, too", s.paused and s.on() != "S9", (s.on(), s.log[-4:]))
s.over = True

s = Sim(LIST)
time.sleep(0.2)
t0 = time.monotonic()
for _ in range(4):
    s.cmd("next")
settle(s, 4, on="S4")
check("four media key presses at once: four songs on", s.on() == "S4", s.on())
s.d.upcoming = (time.time(), [{"uri": "x"}])
s.cmd("shuffle", False)
check("another order: what was known of the songs ahead is forgotten", s.d.upcoming[1] == [] and s.d.read_ahead == [])
s.over = True
# ---------- found by the review of the fixes ----------
s = Sim(LIST)
time.sleep(0.2)
s.d.history.append({"uri": "spotify:track:S12", "name": "S12", "context_uri": s.ctx})
for way in ({"way": "prev"}, {}):
    s.cmd("skip_to", {"uri": "spotify:track:S12", **way})
time.sleep(0.8)
check("back to a song that also comes later: not walked to", s.n == 0 and s.on() == "S12", (s.n, plays(s)))
s.over = True

s = Sim(LIST, queue_len=8)
time.sleep(0.2)
s.d.spotify_upcoming()
s.to("S8")
time.sleep(0.5)
s.cmd("next")
s.cmd("next")
settle(s, on="S10")
check("next past the last song known: the jump, then those", s.on() == "S10" and not plays(s), s.on())
s.over = True

s = Sim(LIST, slow={i: 0.45 for i in range(40)}, queue_len=25)
time.sleep(0.2)
s.to("S3")
for _ in range(9):
    time.sleep(0.42)
    s.cmd("next")
settle(s, 25, on="S12")
check("steady presses during a jump: none is lost", s.on() == "S12", (s.on(), s.n))
s.over = True

s = Sim(LIST)
s.deaf = 0.6
time.sleep(0.2)
s.cmd("next")
time.sleep(0.12)
s.cmd("toggle")
time.sleep(0.2)
s.cmd("toggle")
time.sleep(2.0)
check("two toggles right after a next: it plays on", not s.paused, s.log)
s.cmd("pause")
time.sleep(4.0)
s.cmd("next")
s.cmd("toggle")
time.sleep(2.5)
check("paused, next, toggle at once: quiet", s.paused, s.log[-5:])
s.over = True

s = Sim(LIST)
time.sleep(0.2)
s.to("S9")
time.sleep(0.9)
s.d.woke_up(3600)
s.paused = True
time.sleep(2.0)
check("the PC slept during a jump: no step starts the music again", s.paused and s.on() != "S9", (s.on(), s.log[-3:]))
s.over = True

s = Sim(LIST, api_delay=1.0)
time.sleep(0.2)
s.d.read_ahead, s.d.upcoming = [], (0.0, [])
t = threading.Thread(target=s.to, args=("S9",))
t.start()
time.sleep(0.4)
s.cmd("pause")
t.join(5)
time.sleep(1.5)
check("a pause while Spotify is still asked what comes next: the jump does not begin", s.paused and s.on() == "S0", (s.on(), s.log))
s.over = True

s = Sim(LIST)
time.sleep(0.2)
s.to("S9")
time.sleep(0.8)
s.to(s.on())
time.sleep(1.5)
check("the song that is on is chosen during a jump: it stays near it", s.on() != "S9" and s.d.steps.walk is None, s.on())
s.over = True

s = Sim(LIST)
s.deaf = 0.6
time.sleep(0.2)
s.cmd("prev")
s.loaded = time.monotonic()
time.sleep(0.12)
s.cmd("pause")
time.sleep(2.5)
check("a pause right after previous holds, too", s.paused, s.log)
s.over = True
s = Sim(LIST, queue_len=2)
time.sleep(0.2)
s.d.spotify_upcoming()
s.to("S2")
for _ in range(5):
    s.cmd("next")
time.sleep(1.4)
s.queue_len = 25
s.d.upcoming = (0.0, [])
s.to("S14")
settle(s, 15, on="S14")
check("a jump asked for while the presses before it are still being made: it arrives", s.on() == "S14", (s.on(), s.n))
s.over = True

for name, start in (("a jump back", lambda: s.cmd("skip_to", {"uri": "spotify:track:S20", "way": "prev"})),
                    ("another list", lambda: s.cmd("play_context", {"context_uri": "spotify:playlist:q"}))):
    for late in (0.3, 2.2):
        s = Sim(LIST, api_delay=late)
        s.deaf = 0.6
        time.sleep(0.2)
        s.d.history.append({"uri": "spotify:track:S20", "name": "S20", "context_uri": s.ctx})
        t = threading.Thread(target=start)
        t.start()
        time.sleep(0.12)
        s.cmd("pause")
        t.join(8)
        time.sleep(2.6)
        check(f"a pause while {name} is on its way ({late} s): quiet", s.paused, s.log)
        s.over = True

s = Sim(LIST)
time.sleep(0.2)
s.cmd("next")
time.sleep(0.3)
s.paused = True
s.report()
time.sleep(1.0)
s.cmd("toggle")
time.sleep(0.8)
check("the player stopped by itself after a next: toggle does what the button shows, it plays", not s.paused, s.log)
s.over = True
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
os._exit(bool(failed))
