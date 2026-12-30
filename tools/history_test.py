"""Offline test of the history p goes back through (daemon.note_song_change).

Runs on a Daemon object that is never started, with the history file, the
play log and the queue pointed at a temporary folder: the running daemon,
playback and the user's own recent.json and plays.sqlite are not touched.
Usage: .venv\\Scripts\\python tools\\history_test.py
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-test-")      # nothing of the user's, no login
from twistedpair import config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="history_test_"))
config.RECENT_FILE = TMP / "recent.json"
config.LAST_SONG_FILE = TMP / "last-song.json"
# the songs it plays are made up (s0, s1, ...): in the user's own play log
# they showed in History and made a play from there fail (2026-11-21)
config.PLAYS_DB = TMP / "plays.sqlite"
config.QUEUE_FILE = TMP / "queue.json"
from twistedpair import daemon as dmod  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:60} {detail}")


d = dmod.Daemon({**config.DEFAULTS, "port": 5998, "tray": False})
d.queue.observe = lambda *a: None
d.check_sleep = lambda s=None: None
d.refresh_upcoming = lambda: None


def play(name):
    d.on_playback({"uri": f"spotify:track:{name}", "id": name, "name": name, "artists": ["x"],
                   "album": {"name": "a"}, "duration": 200_000, "position": 1000})


def hist():
    return "".join(h["id"] for h in d.history)


for s in "ABCDE":
    play(s)
check("moving on adds each song left behind", hist() == "ABCD", hist())
play("D")                                   # p: Spotify's previous lands on D
check("p back one step cuts the list instead of adding E", hist() == "ABC", hist())
play("C")
play("B")
check("spamming p keeps going back, no bouncing", hist() == "A", hist())
play("F")
check("moving on again adds the song left behind", hist() == "AB", hist())
for s in "GHIJ":
    play(s)
d.back_to = "spotify:track:B"               # a burst of p ending on B (skip_to)
play("B")
check("a jump back several songs cuts the list at that song", hist() == "A", hist())
d.write_recent()                            # a second later by itself, or when the player stops
check("the list is saved for the next start", [h["id"] for h in dmod.Daemon.load_recent()] == ["A"])
for i in range(dmod.HISTORY_KEEP + 30):
    play(f"s{i}")
check(f"at most {dmod.HISTORY_KEEP} songs are kept", len(d.history) == dmod.HISTORY_KEEP, str(len(d.history)))
check(f"the UI gets the latest {dmod.HISTORY_SENT}",
      len(d.history) >= dmod.HISTORY_SENT and dmod.HISTORY_SENT >= 50)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
