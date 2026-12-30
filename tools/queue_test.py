"""Offline test of the app-managed queue (playqueue.py) against a simulated
player. No Spotify calls; nothing on the account or the user's queue changes.
Usage: .venv\\Scripts\\python tools\\queue_test.py
"""

import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from twistedpair.playqueue import PlayQueue  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:58} {detail}")


def track(name):
    return {"uri": f"spotify:track:{name}", "name": name}


class Player:
    """Spotify, simplified: its own queue plays before the context."""

    def __init__(self, context):
        self.context = list(context)
        self.spotify_queue = []
        self.current = self.context.pop(0)
        self.position, self.duration = 0, 200_000
        self.played = [self.current]

    def hand_over(self, uri):
        self.spotify_queue.append(uri)

    def next_track(self):
        self.current = self.spotify_queue.pop(0) if self.spotify_queue else self.context.pop(0)
        self.position = 0
        self.played.append(self.current)

    def run(self, q, seconds_step=5):
        """Play the current track to its end, reporting like the daemon does."""
        while self.position < self.duration:
            q.observe(self.current, self.position, self.duration)
            self.position += seconds_step * 1000
        self.next_track()
        q.observe(self.current, self.position, self.duration)


path = Path(tempfile.mkdtemp()) / "queue.json"
ctx = [f"spotify:track:ctx{i}" for i in range(10)]

p = Player(ctx)
q = PlayQueue(path, p.hand_over)
q.observe(p.current, 0, p.duration)
for n in ("A", "B", "C"):
    q.add(track(n))
check("nothing handed over early in a song", not p.spotify_queue and q.snapshot()["handed_over"] is None)
p.run(q)
check("A plays right after the current song", p.current == "spotify:track:A", p.current)
check("A left the list once it played", [t["name"] for t in q.snapshot()["items"]] == ["B", "C"]
      and q.snapshot()["handed_over"] is None)
q.play_next(track("X"))
q.move(2, 1)                                # X, B, C -> X, C, B
q.remove(2)                                 # drop B
p.run(q)
check("play next X, reorder, remove B: X plays next", p.current == "spotify:track:X", p.current)
p.run(q)
check("then C", p.current == "spotify:track:C", p.current)
p.run(q)
check("queue empty: the context carries on", p.current == "spotify:track:ctx1", p.current)
check("each song handed over exactly once", p.played.count("spotify:track:A") == 1 and
      len([u for u in p.played if "ctx" not in u]) == 3, str(p.played))

q.add(track("D"))
q.add(track("E"))
q.before_next()
p.next_track()
q.observe(p.current, 0, p.duration)
check("n with a queue skips to the user's next song", p.current == "spotify:track:D", p.current)

q2 = PlayQueue(path, p.hand_over)
check("a restart keeps the list", [t["name"] for t in q2.snapshot()["items"]] == ["E"])

q2.clear()
check("clear empties the list", q2.snapshot()["items"] == [])

calls = []
q3 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", lambda uri: calls.append(uri))
q3.observe("spotify:track:now", 0, 200_000)
q3.add(track("F"))
q3.observe("spotify:track:now", 190_000, 200_000)
q3.observe("spotify:track:now", 195_000, 200_000)
check("handed over once, not on every update", calls == ["spotify:track:F"], str(calls))


def refuse(uri):
    raise RuntimeError("Spotify said no")


q4 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", refuse)
q4.add(track("G"))
try:
    q4.observe("spotify:track:now", 195_000, 200_000)
except RuntimeError:
    pass
check("a refused hand-over keeps the song in the list", [t["name"] for t in q4.snapshot()["items"]] == ["G"]
      and q4.snapshot()["handed_over"] is None)

import twistedpair.playqueue as pq_module  # noqa: E402

# Starting other music empties Spotify's queue: the handed-over song must come back.
calls5 = []
q5 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", lambda uri: calls5.append(uri))
q5.add(track("H"))
q5.add(track("I"))
q5.observe("spotify:track:now", 195_000, 200_000)            # H handed over
check("fresh hand-over is not second-guessed (Spotify's view lags)",
      not q5.reconcile([], "spotify:track:other") and q5.snapshot()["handed_over"]["name"] == "H")
q5.handed_at -= pq_module.SETTLE_S + 1                        # some time later
check("still in Spotify's queue: left alone", not q5.reconcile(["spotify:track:H"], "spotify:track:now"))
check("dropped by Spotify: back at the front",
      q5.reconcile(["spotify:track:ctx9"], "spotify:track:other") and
      [t["name"] for t in q5.snapshot()["items"]] == ["H", "I"] and q5.snapshot()["handed_over"] is None)
q5.before_next()
check("then handed over again on the next skip", calls5 == ["spotify:track:H", "spotify:track:H"], str(calls5))

# ---------- several at once, and their undo ----------
q6 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", lambda uri: None)
names = lambda q: "".join(t["name"] for t in q.snapshot()["items"])  # noqa: E731
for n in "ABA":
    q6.add(track(n))
q6.insert(1, [track("X"), track("Y"), "junk"])
check("several songs put in at one place", names(q6) == "AXYBA", names(q6))
q6.insert(99, [track("Z")])
check("...past the end: at the end", names(q6) == "AXYBAZ", names(q6))
check("take_out takes one entry per song, the last added first", q6.take_out(["spotify:track:A"], from_end=True) == 1
      and names(q6) == "AXYBZ", names(q6))
check("...and what is gone already is no error", q6.take_out(["spotify:track:Q"]) == 0 and names(q6) == "AXYBZ")

# ---------- a slow Spotify: the list is free while a song is handed over ----------
answer, asked = threading.Event(), []


def slow(uri):
    asked.append(uri)
    answer.wait(5)


q7 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", slow)
q7.observe("spotify:track:now", 0, 200_000)
q7.add(track("J"))
q7.add(track("K"))
th = threading.Thread(target=lambda: q7.observe("spotify:track:now", 195_000, 200_000))
th.start()
while not asked:
    time.sleep(0.01)
t0 = time.time()
q7.snapshot(), q7.count(), q7.add(track("L")), q7.observe("spotify:track:now", 195_500, 200_000)
check("the list can be read and changed while Spotify is asked", time.time() - t0 < 0.5 and len(asked) == 1,
      f"{time.time() - t0:.2f} s")
q7.move(0, 2)                                   # the song on its way is moved to the end meanwhile
answer.set()
th.join()
check("...the song handed over is the one asked for", q7.snapshot()["handed_over"]["name"] == "J" and names(q7) == "KL",
      names(q7))
answer.clear()
asked.clear()
q7.observe("spotify:track:J", 0, 200_000)       # J plays; K goes over next, and starts before the answer is here
th = threading.Thread(target=q7.before_next)
th.start()
while not asked:
    time.sleep(0.01)
q7.observe("spotify:track:K", 0, 200_000)
answer.set()
th.join()
check("a song that starts before the answer does not stay handed over", q7.snapshot()["handed_over"] is None
      and names(q7) == "L", q7.snapshot())

# ---------- songs told by uri and place, and a file another program holds ----------
q8 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", lambda uri: None)
for n in "ABCDEF":
    q8.add(track(n))
row = lambda n, p, **k: {"uri": f"spotify:track:{n}", "pos": p, **k}        # noqa: E731
q8.before_next()                                # A goes to Spotify: every place moves up
got = q8.take([row("B", 1), row("E", 4)], passed=0)
check("songs are found by uri when the queue has moved on", names(q8) == "CDF" and [x["pos"] for x in got["taken"]] == [0, 3],
      f"{names(q8)} {got}")
q8.put([{"pos": x["pos"], "track": x["track"]} for x in got["taken"]], got["passed"])
check("...and go back to where they were", names(q8) == "BCDEF", names(q8))
got = q8.shift([row("E", 3), row("F", 4)], row("B", 0))
check("several to the top in one step", names(q8) == "EFBCD", names(q8))
q8.handed = None
q8.before_next()                                # E plays next
q8.shift([{"uri": m["uri"], "pos": m["to"], "to": m["from"]} for m in got["moved"]], None, got["passed"])
check("#24 #76 undone after one of them has left: only the other moves", names(q8) == "BCDF" or names(q8) == "BCFD",
      names(q8))
try:
    q8.take([row("A", 0)])
    gone = False
except pq_module.NotWaiting:
    gone = True
check("a song that is not waiting any more is an answer of its own", gone)
q8.move(0, 99, uri="spotify:track:B")
check("a move told by uri stops at the end", names(q8)[-1] == "B", names(q8))

real_write, tries = pq_module.write_whole, []


def blocked(*a, **k):
    tries.append(1)
    if len(tries) == 1:
        raise PermissionError("held by a backup")
    real_write(*a, **k)


pq_module.write_whole, pq_module.SAVE_AGAIN_S = blocked, 0.05
path9 = Path(tempfile.mkdtemp()) / "queue.json"
q9 = PlayQueue(path9, lambda uri: None)
q9.add(track("S"))                              # raised PermissionError before: "went wrong", and queued twice
check("#17 a queue file held by another program: the change counts", names(q9) == "S")
for _ in range(100):
    if path9.exists():
        break
    time.sleep(0.02)
pq_module.write_whole = real_write
check("...and is saved a moment later", names(PlayQueue(path9, lambda uri: None)) == "S")

# ---------- a change named by the window, and an answer that never came ----------
path10 = Path(tempfile.mkdtemp()) / "queue.json"
q10 = PlayQueue(path10, lambda uri: None)
did = q10.once("one", lambda: q10.put_in([track("A"), track("B")]))
check("a change asked twice under one name is made once", q10.once("one", lambda: q10.put_in([track("A"), track("B")])) == did
      and names(q10) == "AB", names(q10))
q10 = PlayQueue(path10, lambda uri: None)
check("...also when the player was started again in between", q10.once("one", lambda: q10.put_in([track("A"), track("B")]))
      == did and names(q10) == "AB", names(q10))


def refused_change():
    raise pq_module.NotWaiting("x")


try:
    q10.once("two", refused_change)
except pq_module.NotWaiting:
    pass
check("...one that was refused is not taken for made", "two" not in q10.named and not q10.holding)
path10.write_text('{"items": [], "named": [1]}', encoding="utf-8")
check("a file with nonsense in it does no harm", PlayQueue(path10, lambda uri: None).named == {})


class NoAnswer(Exception):
    unsure = True


calls11 = []


def given_no_answer(uri):
    calls11.append(uri)
    raise NoAnswer("the line went dead")


q11 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", given_no_answer)
q11.add(track("M"))
q11.observe("spotify:track:now", 195_000, 200_000)
q11.observe("spotify:track:now", 195_500, 200_000)
check("no answer to a hand-over: not given a second time (it would play twice)", calls11 == ["spotify:track:M"]
      and q11.snapshot()["handed_over"]["name"] == "M", calls11)
q11.handed_at -= pq_module.SETTLE_S + 1
check("...and when Spotify does not have it after all, it is back in the queue", q11.reconcile([], "spotify:track:other")
      and names(q11) == "M", names(q11))

q12 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", given_no_answer)
q12.add(track("N"))
q12.observe("spotify:track:now", 190_000, 200_000)
check("a hand-over nobody answered is looked for once it has settled", not q12.to_check())
q12.handed_at -= pq_module.SETTLE_S
check("...in the same song, in time to give it again", q12.to_check() and q12.reconcile([], "spotify:track:now")
      and names(q12) == "N" and not q12.to_check())
q13 = PlayQueue(Path(tempfile.mkdtemp()) / "queue.json", lambda uri: None)
for n in "abcd":
    q13.add(track(n))
gone = q13.take([{"uri": "spotify:track:b", "pos": 1}])
q13.to_front(1, "spotify:track:c")
q13.skip(1)
q13.put([{"pos": r["pos"], "track": r["track"]} for r in gone["taken"]], gone["passed"])
check("an undo after \"play now\" puts a song back at its place", names(q13) == "abd", names(q13))

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
