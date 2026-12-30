"""What was pressed stays shown until Spotify agrees (gui/shown.py), and
changes can be taken back in order (gui/undo.py, gui/drag.py's moves). Pure
logic: no window, no daemon, no network.

Usage: .venv\\Scripts\\python tools\\shown_test.py
"""

import os
import random
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from PySide6.QtCore import QCoreApplication  # noqa: E402
from twistedpair.gui import drag  # noqa: E402
from twistedpair.gui.shown import SONG_S, Shown  # noqa: E402
from twistedpair.client import DaemonDown  # noqa: E402
from twistedpair.gui import undo as undo_module  # noqa: E402
from twistedpair.gui.undo import Change, Changes  # noqa: E402

app = QCoreApplication([])
failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:76} {detail}")


clock = [1000.0]


def song(name, **kw):
    return {"uri": f"spotify:track:{name}", "name": name, "artists": ["X"], "duration": 200_000, "position": 0,
            "paused": False, "local": True, "volume": 50, "shuffle": False, "repeat_mode": 0, **kw}


def report(t, age=0.0):
    return {"now": dict(t) if t else None, "state_age": age}


# ---------- a chosen song ----------
s = Shown(lambda: clock[0])
a, b, c = song("A", position=90_000), song("B"), song("C")
s.expect(dict(b), a)
st = s.lay_over(report(a))
check("a late report of the old song does not put it back", st["now"]["name"] == "B" and st["now"]["position"] == 0)
check("nothing is said in the first moments", s.waiting() == "")
clock[0] += 4
check("after three seconds it says it is waiting", s.waiting() == "waiting for Spotify...")
clock[0] += 10
check("after twelve that it still is", s.waiting() == "still waiting for Spotify...")
st = s.lay_over(report(song("B", position=300)))
check("when the song plays the report is taken as it is", st["now"]["position"] == 300 and not s.expecting()
      and s.waiting() == "")
st = s.lay_over(report(a))
check("later reports are never held back", st["now"]["name"] == "A")

s.expect(dict(b), a)
s.expect(dict(c), b)
st = s.lay_over(report(b))
check("a burst of skips does not flicker through the songs passed", st["now"]["name"] == "C")
st = s.lay_over(report(song("Z")))
check("a song nobody asked for here (the phone) is shown", st["now"]["name"] == "Z" and not s.expecting())

s.expect(dict(b), a)
st = report(a)
check("a refused play brings the old song back", s.refused("play_context", st) and st["now"]["name"] == "A"
      and st["now"]["position"] == 90_000)
s.expect(dict(b), a)
s.expect(dict(c), b)
st = report(a)
s.refused("next", st)
check("a refused burst goes back to where it began", st["now"]["name"] == "A")
s.expect(dict(b), None)
st = s.lay_over(report(None))
check("with nothing playing before, the chosen song shows", st["now"]["name"] == "B")
clock[0] += SONG_S + 1
check("a song that never starts is overdue", s.overdue())
st = s.lay_over(report(a))
check("and then what plays is shown again", st["now"]["name"] == "A" and not s.expecting())
relinked = song("B", uri="spotify:track:other-copy")
s.expect(dict(b), a)
s.lay_over(report(relinked))
check("the copy of a song Spotify plays instead counts as that song", not s.expecting())

# ---------- switches, the volume, the place ----------
s = Shown(lambda: clock[0])
s.hold("paused", True, False)
st = s.lay_over(report(a))
check("a report from before the pause does not resume the word", st["now"]["paused"] is True)
st = s.lay_over(report({**a, "paused": True}))
check("agreed: nothing is held any more", "paused" not in s.held)
s.hold("volume", 80, 50)
clock[0] += 3.5
st = s.lay_over(report(a))
check("a volume nobody confirms is let go after three seconds", st["now"]["volume"] == 50 and not s.held)
s.hold("volume", 60, 50)
s.hold("volume", 70, 60)
st = report({**a, "volume": 70})
s.refused("volume", st)
check("a refused volume goes back to the one before all of it", st["now"]["volume"] == 50)
s.hold("position", (150_000, clock[0]), 90_000)
clock[0] += 1
st = s.lay_over(report(a, age=0.2))
check("a jump in the song is not undone by an older place", abs(st["now"]["position"] - 151_000) < 50,
      f"{st['now']['position']}")
st = s.lay_over(report({**a, "position": 151_200}))
check("the place is taken as reported once it is the new one", "position" not in s.held
      and st["now"]["position"] == 151_200)
s.hold("paused", True, False)
s.expect(dict(b), a)
check("another song forgets the pause of the one before", "paused" not in s.held)

# ---------- range moves ----------
random.seed(7)
bad = 0
for _ in range(5000):
    n = random.randint(1, 9)
    items, rows, before = list(range(n)), random.sample(range(n), random.randint(1, n)), random.randint(0, n)
    want = [x for x in items if x < before and x not in rows] + sorted(rows) + \
        [x for x in items if x >= before and x not in rows]
    cur, moves = items, drag.moves(rows, before)
    for m in moves:
        cur = drag.moved(cur, m)
    back = cur
    for m in reversed(moves):
        back = drag.moved(back, drag.inverse(m))
    bad += cur != want or back != items
check("any rows dropped anywhere land together there, and undo puts them back", not bad, f"{bad} wrong of 5000")
check("rows let go where they are ask for nothing", drag.moves([2, 3], 2) == [] and drag.moves([2, 3], 4) == []
      and drag.moves([2, 3], 3) == [])

# ---------- undo ----------


class FakeClient:
    """Answers when told to, so the order of things is in the test's hands."""

    def __init__(self):
        self.asked, self.waiting = [], []

    def post(self, path, body, callback=None, timeout=30):
        self.asked.append(body["op"])
        self.waiting.append(callback)

    def answer(self, error=None, result=None):
        self.waiting.pop(0)(result if error is None else None, error)


client = FakeClient()
ch = Changes(client)
said, wrong = [], []
ch.said.connect(lambda text, undo: said.append((text, undo)))
ch.failed.connect(lambda text, e: wrong.append((text, str(e))))
rows = ["a", "b", "c"]


def removal(x):
    at = rows.index(x)
    return Change(f"Removed {x}", [("/p", {"op": f"remove {x}"})], [("/p", {"op": f"insert {x}"})],
                  apply=lambda: rows.remove(x), revert=lambda: rows.insert(at, x))


ch.make(removal("b"))
check("a change shows before anyone is asked", rows == ["a", "c"] and said[-1] == ("Removed b", True))
ch.take_back()
check("undo shows at once, even before the change was answered", rows == ["a", "b", "c"] and client.asked == ["remove b"])
client.answer()
check("and is asked for only after the change", client.asked == ["remove b", "insert b"])
client.answer()
ch.make_again()
check("redo does it again", rows == ["a", "c"])
client.answer()
ch.make(removal("a"))
check("a new change forgets what could be redone", not ch.undone and rows == ["c"])
client.answer(error=RuntimeError("no"))
check("a refused change goes back and says so", rows == ["a", "c"] and wrong and wrong[-1][0] == "Removed a"
      and len(ch.done) == 1)
ch.take_back()
client.answer(error=RuntimeError("no"))
check("a refused undo leaves the change standing", rows == ["a", "c"] and wrong[-1][0].startswith("Undo"))
made = Change("Made X", [("/p", {"op": "create"})], lambda results: [("/p", {"op": f"delete {results[0]['id']}"})])
ch.make(made)
client.answer(result={"id": "77"})
ch.take_back()
check("an undo can use what the change gave back (a new playlist's id)", client.asked[-1] == "delete 77")
client.answer()
two = Change("Made Y with songs", lambda got: [("/p", {"op": "create"})] + ([("/p", {"op": f"fill {got[0]['id']}"})] if got else []),
             lambda got: [("/p", {"op": f"delete {got[0]['id']}"})])
ch.make(two)
client.answer(result={"id": "9"})
check("a later step can use an earlier one's answer", client.asked[-1] == "fill 9")
client.answer()
check("nothing is left waiting", not client.waiting and not ch.waiting and not ch.busy)


# ---------- what is refused half way, builds on it, or is never answered ----------
class Half(RuntimeError):
    def __init__(self, part=None, left=(), unsure=False):
        super().__init__("no")
        self.part, self.left, self.unsure = part, list(left), unsure


def on(about, name, **kw):
    return Change(name, [("/p", {"op": name})], [("/p", {"op": f"un-{name}"})], apply=lambda: rows.append(name),
                  revert=lambda: rows.remove(name), about=about, **kw)


rows.clear(), client.asked.clear(), said.clear(), wrong.clear()
ch.done.clear(), ch.undone.clear()
for about, name in (("list", "one"), ("list", "two"), ("other", "three"), ("list", "four")):
    ch.make(on(about, name))
client.answer(error=RuntimeError("no"))
check("a refused change takes the waiting ones about the same list with it, and names them", rows == ["three"]
      and wrong[-1][0] == "one, nor what came after it: two, four" and [c.label for c in ch.done] == ["three"], f"{wrong}")
check("one about something else is asked for all the same", client.asked == ["one", "three"])
client.answer()
half = on("list", "five", rest=lambda body, e: {"op": "rest of five", "rows": e.left})
ch.make(half)
client.answer(error=Half({"added": [1]}, [2, 3]))
check("half done: it stands, undo and try again are offered", half in ch.done and "five" in rows and ch.can_try_again
      and said[-1][1] and not ch.busy)
ch.try_again()
check("...try again asks for what is left", client.asked[-1] == "rest of five")
client.answer()
ch.take_back()
client.answer(error=Half({"taken": [1]}, [4]))
check("an undo that stops half way can be undone again...", ch.done[-1] is half and half not in ch.undone)
ch.take_back()
check("...and asks for the rest only", client.asked[-1] == "rest of five")
client.answer()
check("...then it is done", half in ch.undone and half not in ch.done)
ch.make_again()
client.answer(error=RuntimeError("no"))
check("a refused redo can be made again", ch.undone[-1] is half and "five" not in rows)

names_, real_post = [], client.post
client.post = lambda path, body, callback=None, timeout=30: (names_.append(body["change"]), real_post(path, body, callback))
undo_module.ASK_AGAIN = (0, 0)
ch.make(on("list", "six"))
for _ in range(2):
    client.answer(error=DaemonDown("no answer"))
    app.processEvents()
check("no answer: the very same change is asked again, not a new one", len(names_) == 3 and len(set(names_)) == 1
      and "six" in rows and ch.busy, f"{names_}")
client.answer()
check("...until there is one", not ch.busy and ch.done[-1].label == "six")
gone = DaemonDown("the background player is not running", refused=True)
ch.make(on("list", "seven"))
client.answer(error=gone)
check("a player that is not there was not asked: refused at once", "seven" not in rows and not ch.busy)
ch.make(on("list", "eight"))
ch.make(on("list", "nine"))
ch.forget()
client.answer()
check("another login: nothing to undo or redo, nothing sent any more, a late answer means nothing", not ch.done
      and not ch.undone and not ch.busy and client.asked[-1] == "eight" and not client.waiting)

# ---------- the second code review (2026-12-30) ----------
s = Shown(lambda: clock[0])
x, a, b = song("X", shuffle=False), song("A"), song("B")
s.expect(dict(a), x)
s.asked = ("play_context", {"n": "A"})
clock[0] += 0.5
s.expect(dict(b), a)
s.asked = ("play_context", {"n": "B"})
check("the refusal of an earlier song is not about the one chosen since", s.about_another("play_context", {"n": "A"})
      and not s.about_another("play_context", {"n": "B"}))
s = Shown(lambda: clock[0])
s.expect(dict(b), x)
clock[0] += 5
st = s.lay_over(report(song("X", volume=70, shuffle=True)))
check("the volume of the reports counts while a song is on its way", st["now"]["volume"] == 70 and st["now"]["shuffle"]
      and st["now"]["name"] == "B")
s = Shown(lambda: clock[0])
now = song("X", shuffle=True)                           # as window.play leaves it: set, then held, then the song expected
s.hold("shuffle", True, False, with_song=True)
s.expect(dict(b), now)
st = {"now": dict(b), "state_age": 0}
s.refused("play_context", st)
check("shuffle set with a song that was refused goes back with it", st["now"]["name"] == "X" and st["now"]["shuffle"] is False
      and s.lay_over(report(song("X", shuffle=False)))["now"]["shuffle"] is False)
s = Shown(lambda: clock[0])
s.hold("position", (199_000, clock[0]), 10_000, uri="spotify:track:X")
clock[0] += 2
st = s.lay_over(report(song("Y", position=1_000)))
check("a seek to the end of a song does not move the next one", st["now"]["position"] == 1_000)
s2 = Shown(lambda: clock[0])
s2.hold("shuffle", True, False, with_song=True)
s2.lay_over(report(song("X", shuffle=True)))
s2.expect(dict(b), song("X", shuffle=True))
st = {"now": dict(b), "state_age": 0}
s2.refused("next", st)
check("a refusal long after a list was shuffled does not touch shuffle", st["now"]["shuffle"] is True)
s.hold("position", (50_000, clock[0]), 10_000, uri="spotify:track:Y")
check("...and holds in its own", s.lay_over(report(song("Y", position=10_000)))["now"]["position"] == 50_000)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
