"""The user's own pictures (gui/ownvisuals.py) and the order of albums,
artists and playlists: the app off screen on made-up data (tools/pretend.py).
No player, no Spotify, nothing of the user's is read or written.

Usage: .venv\\Scripts\\python tools\\own_test.py
"""

import math
import os
import sys
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pretend  # noqa: E402

rig = pretend.Rig(size=(1200, 760))
win = rig.win
from twistedpair.gui import ownvisuals as own, visuals  # noqa: E402

failed = 0
opened = []
visuals.open_folder = opened.append


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:88} {detail if not ok else ''}")


def wrong(text) -> str:
    try:
        own.read_formula(text)
        return ""
    except own.Wrong as e:
        return str(e)


# ---------- formulas ----------
np = __import__("numpy")
sums = own.Sums(np)
sums.levels, sums.sound = np.linspace(0, 1, 48, dtype=np.float32), np.array([-1, 1], dtype=np.float32)
names = {n: np.float32(0) for n in own.PLACES} | {"pi": np.float32(math.pi), "x": np.array([-1, 0, 1], dtype=np.float32)}
for text, want in (("1 + 2 * 3", 7), ("-(2 ** 3) % 5", 2), ("x", [-1, 0, 1]), ("abs(x)", [1, 0, 1]), ("sin(pi / 2)", 1),
                   ("mix(2, 4, 0.5)", 3), ("step(0.5, x)", [0, 0, 1]), ("smooth(0, 1, 0.5)", 0.5), ("fract(2.25)", 0.25),
                   ("note(0.5)", 0.5), ("wave(x)", [-1, -1, 1]), ("max(x, 0)", [0, 0, 1]), ("7 if x > 0 else 3", [3, 3, 7]),
                   ("(x < 0) + (x <= 0)", [2, 1, 0]), ("floor(-0.5)", -1), ("sqrt(16) + log(exp(1))", 5)):
    got = sums.work(own.read_formula(text), names)
    check(f"{text} is right", np.allclose(got, want, atol=1e-5), got)
bad = ["__import__('os')", "x.__class__", "(lambda: 1)()", "[1, 2]", "x[0]", "'a' * 9", "open(1)", "sin", "sin(1, 2)", "sin(x=1)",
       "x and y", "not x", "1 < x < 2", "True", "1e999", "10 ** 5000 if", "", "   ", "f'{x}'", "(x := 3)", "x // 2", "x @ y", "~1",
       "1j", "9" * 900, "(" * 400 + "x" + ")" * 400, "+".join("x" * 400), "x" * 2000, None, True, ["x"], "exec('1')", "names", "*x",
       "sin(*x)", "t if x", "x\n; y", "__builtins__", "nan"]
for text in bad:
    check(f"refused: {str(text)[:40]!r}", bool(wrong(text)))
check("what is wrong is said in words", 'not known: "bas"' in wrong("bas * 2") and "sin takes 1, not 2" in wrong("sin(1, 2)"), wrong("bas"))
check("a sum far too large does not stop anything", np.isfinite(own.Picture.work(
    type("P", (), {"np": np, "sums": sums, "shape": (1, 3)})(), own.read_formula("9 ** 9 ** 9 ** 9 / (x - x)"), names)).all())

# ---------- files ----------
check("no folder, no pictures", own.forms() == [] and str(pretend.config.APP_DIR) in str(own.FOLDER), own.FOLDER)
for key in ("own:../x", "own:a/b", "own:c:\\x", "own:", "bars", "own:..", 'own:a"b'):
    check(f"no way out of the folder: {key}", own.path_of(key) is None)
win.show()
win.action_visuals()
stage = win.stage
rig.pump(0.2)
before = [k for k, _, _ in visuals.FORMS]
stage.make_own()
rig.pump(0.3)
check("make one: a file, shown at once, its folder opened", stage.form == "own:my visual" and opened == [own.FOLDER]
      and (own.FOLDER / "my visual.toml").exists() and stage.picture.trouble is None and len(stage.picture.cells) > 100, stage.form)
check("its name stands below, whole", stage.panel.words["form"].text() == "my visual"
      and stage.panel.words["form"].width() >= stage.panel.words["form"].sizeHint().width())
check("it is remembered", win.cfg.get("visual") == "own:my visual")
rig.grab("own_starter")
stage.make_own()
check("a second one does not write over the first", stage.form == "own:my visual 2")
menu = []
stage.open_menu()
menu = [a.text() for a in stage.menu.actions()]
stage.menu.close()
rig.pump(0.1)
check("the menu has both, and the way to more", sum("my visual" in m for m in menu) == 2 and any("make one of your own" in m for m in menu)
      and any("the folder" in m for m in menu), menu)
stage.set_form("cover")
stage.next_form()
check("they come after the app's own", stage.form == "own:my visual", stage.form)
stage.next_form()
stage.next_form()
check("...and after them the first", stage.form == before[0], stage.form)

path = own.FOLDER / "test.toml"


def write(text) -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(time.time_ns(), time.time_ns()))


write('name = "dots"\nvalue = "step(0, x)"\nchars = " #"')
stage.set_form("own:test")
rig.pump(0.1)
s = stage.scene
right = [c for c in stage.picture.cells if c[0] < s.w // 2 - s.cw]
check("the right half is drawn, the left is not", stage.picture.cells and not right, len(right))
write('name = "other"\nvalue = "step(0, 0 - x)"')
rig.pump(1.6)
check("a saved change shows by itself, with its name", stage.panel.words["form"].text() == "other"
      and any(c[0] < s.w // 2 for c in stage.picture.cells), stage.panel.words["form"].text())
write('value = "step(0, 0 - z)"')
rig.pump(1.6)
check("a mistake is said and the last good picture stays", 'test.toml: value has a word that is not known: "z"' == stage.panel.note_text
      and stage.picture.cells, stage.panel.note_text)
write('value = "0.5"')
rig.pump(1.6)
check("mended, the words go", stage.picture.trouble is None and "test.toml" not in stage.panel.note_text, stage.panel.note_text)
path.unlink()
rig.pump(1.6)
check("the file is deleted: said, nothing stops", "cannot be opened" in stage.panel.note_text and stage.picture.cells, stage.panel.note_text)
stage.next_form()
check("...and the next picture comes", stage.form != "own:test", stage.form)
stage.set_form("own:gone")
check("a picture that is not there any more: the first", stage.form == before[0])
for name, text, words in (("a", "value = ", "cannot be read"), ("b", 'chars = "ab"', "value is empty"), ("c", 'value="x"\nchars=" "', "chars:"),
                          ("d", 'value="x"\ncolour="os"', "colour has a word"), ("e", "x" * 30_000, "too long")):
    (own.FOLDER / f"{name}.toml").write_text(text, encoding="utf-8")
    try:
        own.read(own.FOLDER / f"{name}.toml")
        check(f"wrong file {name}", False)
    except own.Wrong as e:
        check(f"wrong file {name}: {words}", words in str(e), e)
(own.FOLDER / "f.toml").write_bytes(b'value = "x" # \xff')
check("one that is not UTF-8 is listed and says so", any(k == "own:f" and "UTF-8" in a for k, _, a in own.forms()))
(own.FOLDER / "g.toml").write_text('value = "x"\nn = ' + "1" * 4900, encoding="utf-8")
(own.FOLDER / "h.toml").write_text("value = 0x" + "f" * 4900, encoding="utf-8")
(own.FOLDER / "i.toml").write_text('value="x"\n' + "a." * 2400 + "a=1", encoding="utf-8")
(own.FOLDER / "._j.toml").write_text('value="x"', encoding="utf-8")
(own.FOLDER / ".toml").write_text('value="x"', encoding="utf-8")
(own.FOLDER / "k.toml").write_text('value="x"\nabout="<img src=\'x.png\'>"\nname="A & B"', encoding="utf-8")
t = time.perf_counter()
there = {k: a for k, _, a in own.forms()}
took = time.perf_counter() - t
check("numbers of thousands of digits are only a wrong file", "read" in there["own:g"] and "usual number" in there["own:h"]
      or "read" in there["own:h"], (there["own:g"], there["own:h"]))
check("a file of dots takes no time", took < 0.3, took)
check("...and none when nothing changed", (lambda t: own.forms() and time.perf_counter() - t)(time.perf_counter()) < 0.02)
check("files that cannot be named are left out", not any(k.startswith("own:.") for k in there) and "own:" not in there, list(there))
stage.set_form("own:k")
tip = stage.panel.words["form"].toolTip()
check("a tooltip shows letters, never a picture", "<img" not in tip and "&lt;img" in tip, tip)
check("an & in a name stays", stage.panel.words["form"].text() == "A && B")
stage.set_form("bars")
stage.own = []
for _ in visuals.FORMS:
    stage.next_form()
check("the keys reach the user's own without the menu", stage.form.startswith("own:"), stage.form)
stage.set_form("own:my visual")
stage.paused = True
write('value = "1"')
stage.set_form("own:test")
stage.hide_words()
write('value = "z"')
rig.pump(1.6)
check("paused too a mistake shows within a second, and the words come for it", "not known" in stage.panel.note_text
      and stage.panel.isVisible(), stage.panel.note_text)
stage.paused = False
write('value = "max(0.95 * before, 0.8)"')
stage.picture.look_at = 0
rig.pump(1.2)
before = float(stage.picture.picture.before.mean())
write('value = "zz"')
stage.picture.look_at = 0
stage.advance(0.016)
check("a mistake leaves the last good picture where it was", "zz" in stage.picture.trouble
      and abs(float(stage.picture.picture.before.mean()) - before) < 0.05 and before > 0.3, before)
stage.hide_words()
write('value = "sin(d"')
stage.picture.look_at = 0
stage.advance(0.016)
stage.hide_words()
write('value = "d * (4 + 2"')
stage.picture.look_at = 0
stage.advance(0.016)
check("the same kind of mistake saved again is said again", stage.panel.isVisible() and "bracket" in stage.panel.note_text)
write('value = "0.5"')
_read = own.read


def shut(p):
    raise own.Shut("the file cannot be opened")


own.read = shut
stage.picture.look_at = 0
stage.advance(0.016)
check("another program has the file: said", "cannot be opened" in (stage.picture.trouble or ""))
own.read = _read
stage.picture.look_at = 0
stage.advance(0.016)
check("...and read at the next look, without another save", stage.picture.trouble is None, stage.picture.trouble)
path.unlink()
stage.set_form("own:a")
rig.pump(0.1)
check("a wrong one can be shown: empty, with the reason", stage.form == "own:a" and not stage.picture.cells and "a.toml" in stage.panel.note_text)

# ---------- no flashing, and fast ----------
for value in ("step(0.5, fract(t * 5))", "step(0, x) if fract(t * 5) > 0.5 else 0", "beat"):
    p = own.Picture({"value": own.read_formula(value), "colour": own.read_formula("value", ("value",)), "chars": " #"})
    p.resize(160, 50)
    worst, old = 0.0, None
    for i in range(240):
        v, c = p.step(1 / 60, i / 60, 0.5, 0.5, float(i // 6 % 2), [0.5] * 48, [])
        parts = np.array([[q.mean() for q in np.array_split(r, 4, axis=1)] for r in np.array_split(v, 4)])
        if old is not None:
            worst = max(worst, float(abs(parts - old).max()) * 60)
        old = parts
    check(f"no part of it flashes: {value}", worst <= own.Picture.CHANGE * 1.05, worst)
grabbed = []
write('value = "0"')
stage.set_form("own:test")
stage.timer.stop()
for value, colour, chars in (("0.5 + 0.01 * sin(t * 40)", "1", " \u2588"), ("t * 0.55 - floor(t * 0.55)", "1", " \u2588" * 16),
                             ("step(0.5, fract(floor(x * 5) / 2 + floor(t * 20) / 2))", "1", " #"), ("1", "fract(t * 7)", " \u2588"),
                             ("step(0.5, fract(t * 9))", "value", own.CHARS), ("beat", "1", " @"),
                             ("0.22 * step(0.5, fract(floor(x * 5) / 2 + floor(t * 20) / 2))", "1", own.CHARS),
                             ("step(0.5, fract(t * 5)) + 0", "1", " \u2588")):
    resizing = value.endswith("+ 0")            # the last one while the window is dragged larger
    p = stage.picture
    p.picture = own.Picture({"value": own.read_formula(value), "colour": own.read_formula(colour, ("value",)), "chars": chars,
                             "name": "t", "about": "t"})
    s = stage.scene
    s.calm, p.still = False, None
    p.resize(s)
    p.look_at = time.monotonic() + 1000
    lights = p.lights(np)
    far, way, turns = None, None, 0
    for i in range(300):                        # five seconds of 60 pictures; how often each cell turns, by what is drawn
        s.t, s.pulse = i / 60, float(i // 5 % 2)
        if resizing and i % 2:
            s.fit(1200 + i % 40, 760, p.scale, stage.font())
            p.resize(s)
        p.step(s, 1 / 60)
        if resizing:                            # another grid: the middle of the picture stands for it
            light = lights[p.still.k, p.still.step][5:20, 20:60]
        else:
            light = lights[p.still.k, p.still.step]
        if far is None:
            far, way, turns = light.copy(), np.ones(light.shape), np.zeros(light.shape)
            continue
        back = (light - far) * way < -0.014
        turns += back
        far = np.where(back | ((light - far) * way > 0), light, far)
        way = np.where(back, -way, way)
    check(f"no cell flickers: {value[:30]} {chars[:4]!r}", turns.max() / 5 <= 2.6 and float(lights.max()) > 0.03, turns.max() / 5)
stage.refit()
stage.pace()
own.seen.clear()
stage.set_form("own:my visual")
for size in ((1200, 760), (2560, 1440)):
    win.resize(*size)
    rig.pump(0.2)
    took = []
    for _ in range(40):
        t = time.perf_counter()
        stage.picture.step(stage.scene, 0.016)
        took.append((time.perf_counter() - t) * 1000)
    ms = sorted(took)[20]
    check(f"fast at {size[0]}: a step under 8 ms", ms < 8, ms)
    print(f"      {size[0]} x {size[1]}: {ms:.1f} ms, {len(stage.picture.cells)} cells")
win.resize(1200, 760)
win.leave_visuals()

# ---------- the order of albums, artists, playlists ----------
from twistedpair.gui.pages import fold  # noqa: E402

from PySide6.QtCore import Qt  # noqa: E402
ROLE = Qt.ItemDataRole.UserRole


def rows(page):
    return [page.list.item(i).data(ROLE) for i in range(page.list.count())]


win.goto("albums")
rig.pump(0.4)
page = win.roots["albums"]
given = [a["id"] for a in rows(page)]
word = page.action_words.get("sort")
check("the word says the order", word is not None and word.text() == "order: Spotify's", word and word.text())
page.list.setCurrentRow(3)
kept = page.current()["id"]
word.click()
rig.pump(0.1)
check("a click: by name, at once", [fold(a["name"]) for a in rows(page)] == sorted(fold(a["name"]) for a in rows(page))
      and word.text() == "order: name", word.text())
check("the cursor stays on its album", page.current()["id"] == kept)
win.resize(1000, 420)
for _ in range(6):
    win.action_sort_column()
    rig.pump(0.05)
    seen = page.list.viewport().rect().contains(page.list.visualItemRect(page.list.currentItem()).center())
    check(f"...and in sight: {word.text()}", seen)
check("in a low window the word is short", page.head_folded and not word.text().startswith("order"), word.text())
win.resize(1200, 760)
rig.pump(0.1)
win.roots["albums"].set_order("name", False)
win.action_sort_column()
win.action_sort_reverse()
win.action_sort_reverse()
check("a longer or shorter word is whole and at the edge at once", word.width() == word.sizeHint().width()
      and word.x() == 0, (word.width(), word.sizeHint().width(), word.x()))
win.roots["albums"].set_order("name", False)
check("the same word, not a new one", page.action_words["sort"] is word)
win.action_sort_column()
check("by artist", [a["artists"][0]["name"] for a in rows(page)] == sorted((a["artists"][0]["name"] for a in rows(page)), key=fold))
win.action_sort_column()
years = [a["year"] for a in rows(page)]
check("by year, the newest first", years == sorted(years, reverse=True) and word.text() == "order: year", word.text())
win.action_sort_reverse()
years = [a["year"] for a in rows(page)]
check("reversed", years == sorted(years) and word.text() == "order: year, reversed", word.text())
check("remembered", win.cfg["sorts"].get("page:Albums") == ["year", False], win.cfg["sorts"])
page.populate({"items": list(page.given)}, None)
check("the library read again keeps it", [a["year"] for a in rows(page)] == years)
page.filter.setText(rows(page)[0]["name"])
rig.pump(0.1)
win.action_sort_column()
check("a filter stays over a new order", any(page.list.item(i).isHidden() for i in range(page.list.count())))
check("round again: as Spotify has them", [a["id"] for a in rows(page)] == given and "page:Albums" not in win.cfg["sorts"])
win.action_sort_reverse()
check("...the oldest first", [a["id"] for a in rows(page)] == given[::-1] and win.cfg["sorts"]["page:Albums"] == [None, True])
win.action_sort_reverse()
page.clear_filter()
rig.grab("order_albums")
win.goto("artists")
rig.pump(0.3)
page = win.roots["artists"]
page.action_words["sort"].click()
check("artists by name", [fold(a["name"]) for a in rows(page)] == sorted(fold(a["name"]) for a in rows(page)))
win.goto("playlists")
rig.pump(0.3)
page = win.roots["playlists"]
side = lambda: [win.side.item(i).data(ROLE).get("id") for i in range(win.side.count())]  # noqa: E731
tree = lambda: [it.data(0, ROLE)["id"] for it in page.visible_playlists()]  # noqa: E731
folders = dict(win.cfg.get("folders") or {})
page.action_words["sort"].click()
rig.pump(0.1)
by = {p["id"]: p for p in page.playlists}
loose = [i for i in tree() if not any(i in v for v in page.folders.values())]
check("playlists by name", [fold(by[i]["name"]) for i in loose] == sorted(fold(by[i]["name"]) for i in loose))
pins = set(win.cfg.get("pinned") or [])
check("the sidebar in the same order", [i for i in side() if i in loose and i not in pins] == [i for i in loose if i not in pins], side())
check("the folders the user made are untouched", (win.cfg.get("folders") or {}) == folders)
win.action_sort_column()
check("own ones first", [by[i]["own"] for i in tree()] == sorted((by[i]["own"] for i in tree()), reverse=True))
win.action_sort_column()
check("most songs first", (lambda n: n == sorted(n, reverse=True))([by[i]["total"] for i in loose and tree() if i in loose]))
rig.grab("order_playlists")
win.list_menu(m := visuals.keys.Menu(win))
check("the list menu can do it too", {a.text(): a.isEnabled() for a in m.actions()}.get("The next order") is True,
      [a.text() for a in m.actions()])
# ---------- the description of a playlist ----------
from twistedpair.gui import window as wmod  # noqa: E402
from twistedpair.gui.pages import plain  # noqa: E402
p = next(x for x in win.library.data["playlists"] if x.get("own") and x["total"] > 5)
entry = lambda: next(x for x in win.library.data["playlists"] if x["id"] == p["id"])  # noqa: E731
there = lambda: next(x for x in rig.player.lib["playlists"] if x["id"] == p["id"])["description"]  # noqa: E731
asked = []
answers_ = ['rain & "tea" <3']
win.ask_text = lambda title, label, text="", **k: asked.append((title, text, k)) or answers_[0]
win.open_item("playlist", p)
rig.pump(0.5)
page = win.current_page()
facts = page.header.text()
win.describe_playlist(p)
check("a description shows at once, as it was typed", page.header.text() == facts + '. rain & "tea" <3', page.header.text())
rig.pump(0.4)
check("...and is sent as it was typed", plain(there()) == 'rain & "tea" <3', there())
win.describe_playlist(p)
check("asked again, the words are there to change; the same ones change nothing", asked[-1][1] == 'rain & "tea" <3' and
      asked[-1][2].get("may_be_empty") and asked[-1][2]["check"]("x" * 301) and not asked[-1][2]["check"]("x" * 300), asked[-1])
rig.grab("described")
win.action_undo()
rig.pump(0.4)
check("undo takes it back everywhere", there() == "" and page.header.text() == facts and entry()["description"] == "", page.header.text())
win.action_redo()
rig.pump(0.4)
answers_[0] = ""
win.describe_playlist(p)
rig.pump(0.4)
check("it can be emptied", there() == "" and page.header.text() == facts, there())
next(x for x in rig.player.lib["playlists"] if x["id"] == p["id"]).update(description="from the phone", name="phone name")
page.load(win.client)
rig.pump(0.5)
win.library.load(["playlists"])
rig.pump(0.5)
page.playlist = {**page.playlist, "description": "", "name": "older"}       # a page that stayed open since before
answers_[0] = "mine"
win.describe_playlist(p)
rig.pump(0.4)
check("what the phone wrote is what is offered", asked[-1][1] == "from the phone", asked[-1])
win.action_undo()
rig.pump(0.4)
check("...and what undo brings back", there() == "from the phone", there())
page.load(win.client)
rig.pump(0.5)
answers_[0] = None
facts = page.header.text()
win.describe_playlist(p)
check("cancelled: nothing", page.header.text() == facts)
check("Spotify's own way of writing is read", plain('a &amp; b <a href="spotify:x">link</a> &#x27;c&#x27;') == "a & b link 'c'")

win.goto("queue")
rig.pump(0.2)
check("the queue has no order word", "sort" not in win.roots["queue"].action_words)
from twistedpair.gui.theme import tip_text  # noqa: E402
evil = "<img src='//host/x.png'>"
win.library.put("playlists", [{**x, "name": evil} if x["id"] == p["id"] else x for x in win.library.data["playlists"]])
win.show_side_playlists()
tips = [win.side.item(i).toolTip() for i in range(win.side.count())]
check("a playlist's name from anybody is never read as HTML", "<img" not in "".join(tips) and any("&lt;img" in t for t in tips)
      and tip_text("Simon") == "Simon" and tip_text("") == "", tips)
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
os._exit(bool(failed))
