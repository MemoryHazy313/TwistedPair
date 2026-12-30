"""The song that played last (lastsong.py, daemon.from_rest): shown paused
while nothing plays, taken up again by play, and never started by anything
else. The real daemon with a made-up Spotify; no network, no browser, nothing
of the user's is read or written.

Usage: .venv\\Scripts\\python tools\\rest_test.py
"""

import json
import os
import socket
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-rest-")


def no_net(*_a, **_k):
    raise OSError("no network in this test")


urllib.request.urlopen = socket.create_connection = no_net
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from twistedpair import config, daemon as dm  # noqa: E402
from twistedpair.webapi import WebAPIError  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:92} {detail if not ok else ''}", flush=True)


def song(name, **more):
    return {"uri": f"spotify:track:{name * 22}"[:36], "id": (name * 22)[:22], "name": name, "artists": ["x"],
            "album": {"name": "a", "image": None}, "duration": 200_000, **more}


def start(ready=True):
    """The daemon as it is after its start: the player there, nothing playing."""
    d = dm.Daemon({**config.DEFAULTS, **{k: v for k, v in config.load().items() if k == "volume"}, "tray": False})
    d.lyrics.prefetch = lambda *a: None
    d.asked, d.answers = [], {}

    def request(method, path, params=None, body=None, background=False):
        d.asked.append((method, path, params, body))
        fail = d.answers.get((method, path))
        if fail:
            e = fail.pop(0) if fail else None
            if e:
                raise e
        return None
    d.api.request = request
    d.tokens.access_token = lambda: "x"
    d.tokens._tokens = {"refresh_token": "x", "access_token": "x"}
    report(d, None, ready=ready)
    return d


def report(d, state, ready=True, volume=None):
    d.page_report({"ready": ready, "device_id": "dev" if ready else None, "page_id": "pg",
                   "volume": d.cfg["volume"] if volume is None else volume, "state": state, "stalls": 0, "troubles": []})


def cmd(d, name, arg=None):
    status, body, _ = d.api_cmd({"name": name, "arg": arg})
    return status


def plays(d):
    return [a for a in d.asked if a[1] == "/me/player/play"]


A, B, C = song("A"), song("B"), song("C")
d = start()
check("a first start: nothing to show", d.state_payload()["now"] is None)
check("...the volume can be set all the same", cmd(d, "volume", 20) == 200 and d.state_payload()["volume"] == 20
      and {"name": "volume", "arg": 20} in d.commands and not d.asked, (d.commands, d.asked))
playing = {**A, "position": 61_000, "paused": False, "shuffle": True, "repeat_mode": 1, "context_uri": "spotify:playlist:p1",
           "next": [B], "prev": [C]}
report(d, playing)
check("a song that plays is itself", not d.state_payload()["now"].get("resting"))
report(d, {**playing, "position": 73_000})
d.last.write()                                      # what quitting does
d2 = start()
now = d2.state_payload()["now"]
check("the next start shows it, paused, at its place", now and now["name"] == "A" and now["paused"] and now["position"] == 73_000
      and now["resting"] and now["shuffle"] and now["repeat_mode"] == 1, now)
check("...and nothing was asked of Spotify or the player", not d2.asked and not d2.commands, (d2.asked, d2.commands))
check("the volume before it plays: the player's, at once", cmd(d2, "volume", 9) == 200 and d2.state_payload()["now"]["volume"] == 9
      and d2.commands == [{"name": "volume", "arg": 9}] and not d2.asked)
check("the place, shuffle and repeat can be set before it plays", cmd(d2, "seek", 5_000) == 200 and cmd(d2, "shuffle", False) == 200
      and cmd(d2, "repeat", "off") == 200 and not d2.asked and [d2.state_payload()["now"][k] for k in ("position", "shuffle", "repeat_mode")]
      == [5_000, False, 0])
cmd(d2, "seek", 73_000), cmd(d2, "shuffle", True), cmd(d2, "repeat", "context")
check("pause does nothing", cmd(d2, "pause") == 200 and not d2.asked)
check("play goes on from there, on this PC", cmd(d2, "play") == 200 and plays(d2) == [
    ("PUT", "/me/player/play", {"device_id": "dev"}, {"context_uri": "spotify:playlist:p1", "position_ms": 73_000,
                                                      "offset": {"uri": A["uri"]}})], d2.asked)
check("...with shuffle and repeat as they were", [a[2].get("state") for a in d2.asked[1:3]] == ["true", "context"], d2.asked)
check("a pause before the player has heard of it is a pause", cmd(d2, "pause") == 200 and d2.asked[-1][1] == "/me/player/pause", d2.asked)
d2.commands.clear()


def seeks():
    return d2.commands.count({"name": "seek", "arg": 73_000})


report(d2, {**playing, "position": 300})
check("Spotify began at 0:00 (it does, in a playlist): sent to the place", seeks() == 1, d2.commands)
report(d2, {**playing, "position": 700})
check("...not twice in a moment, and the bar stays where it is going", seeks() == 1
      and d2.state_payload()["now"]["position"] == 73_000)
time.sleep(0.8)
report(d2, {**playing, "position": 1_500})
check("...again when it did not listen", seeks() == 2)
report(d2, {**playing, "position": 73_500})
report(d2, {**playing, "position": 2_000})
check("...and never after it was there", seeks() == 2)
check("then it is a song like any other", not d2.state_payload()["now"].get("resting"))

d3 = start()
cmd(d3, "play"), cmd(d3, "seek", 10_000)
report(d3, {**playing, "position": 10_000})
check("another place asked for meanwhile stands", {"name": "seek", "arg": 73_000} not in d3.commands, d3.commands)
d3.last.change(position=73_000), d3.last.write()
d3 = start()
check("next: the song after it, from its start", cmd(d3, "next") == 200 and plays(d3)[0][3] == {
    "context_uri": "spotify:playlist:p1", "offset": {"uri": B["uri"]}}, d3.asked)
d3 = start()
check("previous a minute into it: the same song from its start", cmd(d3, "prev") == 200 and plays(d3)[0][3]["offset"] == {"uri": A["uri"]}
      and "position_ms" not in plays(d3)[0][3], d3.asked)
d3 = start()
cmd(d3, "seek", 1_000)
check("previous at its beginning: the song before it", cmd(d3, "prev") == 200 and plays(d3)[0][3]["offset"] == {"uri": C["uri"]}, d3.asked)
cmd(start(), "seek", 73_000)

# ---------- something was chosen a moment ago, the player has not said so yet ----------
def chosen():
    d = start()
    cmd(d, "play_context", {"context_uri": "spotify:playlist:other", "offset_uri": B["uri"]})
    d.asked.clear(), d.commands.clear()
    return d


for press, path in (("pause", "/me/player/pause"), ("toggle", "/me/player/pause"), ("next", "/me/player/next"),
                    ("shuffle", "/me/player/shuffle")):
    dx = chosen()
    cmd(dx, press, True if press == "shuffle" else None)
    check(f"{press} right after another song was chosen is about that one", [a[1] for a in dx.asked] == [path]
          and dx.last.song["uri"] == A["uri"], dx.asked)
dx = start()
slow = dx.api.request


def play_slowly(method, path, params=None, body=None, background=False):
    if path == "/me/player/play":
        time.sleep(0.4)
    return slow(method, path, params, body)


dx.api.request = play_slowly
import threading  # noqa: E402
t = threading.Thread(target=cmd, args=(dx, "play"))
t.start()
time.sleep(0.15)
cmd(dx, "pause")
t.join()
check("a pause while play is on its way holds", {"name": "pause", "arg": None} in dx.commands, dx.commands)
report(dx, {**playing, "position": 73_000})
time.sleep(0.5)
report(dx, {**playing, "position": 73_500})
time.sleep(0.3)
check("... until it is quiet", sum(c["name"] == "pause" for c in dx.commands) > 1, dx.commands)
dx.stopping.set()
dx = start()
dx.answers[("PUT", "/me/player/play")] = [WebAPIError(500, "no"), None]
cmd(dx, "play")
check("a play that was refused: it rests again, and play is play", cmd(dx, "play") == 200 and len(plays(dx)) == 2, dx.asked)

dx = start(ready=False)
cmd(dx, "volume", 5)
report(dx, None, volume=70)
check("a volume set while the player starts reaches it", {"name": "volume", "arg": 5} in dx.commands, dx.commands)
report(dx, {**playing, "position": 1_000}, volume=70)
check("... and an old report does not undo it", dx.cfg["volume"] == 5)
dx.cfg["volume"] = 70

dx = start(ready=False)
cmd(dx, "play")
cmd(dx, "seek", 5_000), cmd(dx, "repeat", "off")
report(dx, None)
time.sleep(0.4)
check("a place and a switch set while play waits go with it", plays(dx) and plays(dx)[0][3]["position_ms"] == 5_000
      and [a[2]["state"] for a in dx.asked if a[1].endswith("repeat")] == ["off"], dx.asked)
dx.last.change(position=73_000, repeat_mode=1)
for ready in (True, False):
    dx = start(ready=ready)
    dx.queue.add(C), dx.queue.add(B)
    cmd(dx, "next")
    report(dx, None) if not ready else None
    time.sleep(0.4)
    check(f"next with a queue, the player {'there' if ready else 'not there yet'}: the queue's first song",
          [a[1] for a in dx.asked if a[0] == "POST"] == ["/me/player/queue", "/me/player/next"], dx.asked)
    dx.queue.clear()
dx = start()
cmd(dx, "play")
dx.api_logout()
report(dx, {**playing, "position": 9_000})
check("a report after the logout brings nothing back", dx.last.song is None and start().state_payload()["now"] is None)
dx = start()
dx.last.see({**playing, "position": 73_000}), dx.last.write()

d4 = start(ready=False)
check("the player is not there yet: play waits for it", cmd(d4, "play") == 200 and d4.waiting_play is not None and not d4.asked)
check("...and a pause means it", cmd(d4, "pause") == 200 and d4.waiting_play is None)
report(d4, None)
time.sleep(0.3)
check("...it does not start afterwards", not d4.asked, d4.asked)

d5 = start()
d5.answers[("PUT", "/me/player/play")] = [WebAPIError(404, "no such playlist")]
d5.player_listed = lambda: True
check("the playlist is gone: the song itself", cmd(d5, "play") == 200 and plays(d5)[-1][3] == {"uris": [A["uri"]], "position_ms": 73_000}, d5.asked)

d6 = start()
cmd(d6, "play_context", {"uris": [B["uri"], C["uri"], A["uri"]], "offset": 0})
report(d6, {**B, "position": 1000, "paused": False, "shuffle": False, "repeat_mode": 0, "context_uri": None, "next": [C], "prev": []})
d6.last.write()
d7 = start()
cmd(d7, "play")
check("a plain list goes on as a list", len(plays(d7)[0][3]["uris"]) == 3 and plays(d7)[0][3]["offset"] == {"position": 0}
      and plays(d7)[0][3]["position_ms"] == 1000, d7.asked)

d8 = start()
d8.remote = {**C, "paused": True, "local": False, "device_id": "phone", "position": 0}
check("music on another device is what shows", d8.state_payload()["now"]["name"] == "C")
cmd(d8, "volume", 40)
check("...and what the volume is for", d8.asked[-1][1] == "/me/player/volume", d8.asked)

d9 = start()
for _ in range(20):
    report(d9, None)
d9.was_playing = True
report(d9, None)
check("reports, a restart of the player: it never plays by itself", not d9.asked and not d9.commands, (d9.asked, d9.commands))
for junk in ("{", "[]", '{"uri": 5}', '{"uri": "spotify:track:x", "name": "n", "next": [3]}'):
    config.LAST_SONG_FILE.write_text(junk, encoding="utf-8")
    check(f"a broken file is no song: {junk[:24]}", start().state_payload()["now"] is None)
d9.last.see({**playing}), d9.last.write()
check("the file holds the song", json.loads(config.LAST_SONG_FILE.read_text(encoding="utf-8"))["name"] == "A")
d9.last.forget()
check("a logout takes it away", start().state_payload()["now"] is None and "Artist" not in config.LAST_SONG_FILE.read_text() and d9.state_payload()["now"] is None)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
os._exit(1 if failed else 0)
