"""Visuals of the user's own: each is one small text file (TOML) in
%APPDATA%\\TwistedPair\\visuals. STARTER is such a file and explains them.

A file holds formulas, never code: a formula is read into its parts, every
part must be on the short lists below, and the numbers are worked out here
(numpy, for all places at once). Nothing of a file is ever run, so a file from
somebody else can at worst be ugly.
"""

import ast
import logging
import math
import operator
import tomllib

from .. import config

log = logging.getLogger(__name__)
FOLDER = config.APP_DIR / "visuals"
PREFIX = "own:"                     # a visual's key: "own:" and the file's name
MAX_FILES, MAX_BYTES, MAX_TEXT, MAX_PARTS = 60, 5000, 1000, 300
CHARS = " .:-=+*#%@"

STARTER = '''# A visual of your own. Change it and save: the picture changes while you watch.
# Every file in this folder that ends in .toml is one visual.

name = "NAME"
about = "rings that the bass pushes outwards"

# How bright each place is, from 0 (empty) to 1 (full).
value = "smooth(0.5, 1, sin(d * (9 - 4 * bass) - t * 2)) * (0.35 + 0.65 * note(d)) + 0.05 * sin(a * 6 + t)"

# Which colour it has, from 0 (the quiet one) to 1 (the loud one). Leave it out: the value itself.
colour = "0.3 + 0.7 * value"

# The characters, from empty to full. Leave it out: the app's own.
chars = " .:-=+*#%@"

# What a formula can use:
#   x, y        the place: 0 in the middle, y goes up; the short side is from -1 to 1
#   d, a        the same as distance from the middle and angle
#   t           seconds
#   bass, energy, beat          what is heard: the low notes, the loudness, the beat (0 to 1)
#   before      the value this place had in the last picture: 0.9 * before leaves a trail
#   note(p)     how loud a note is; p from 0 (the lowest) to 1 (the highest)
#   wave(p)     the sound itself, from -1 to 1; p from 0 to 1
#   sin cos tan abs sqrt exp log floor fract min max mix(a, b, how much) step(edge, v) smooth(from, to, v)
#   + - * / % **   ( )   < > <= >=   pi   one if x > 0 else other
'''


def same_place(np, old, shape: tuple):
    """A grid's numbers on another grid: each cell takes those of the cell that was there."""
    rows, cols = shape
    return old[np.arange(rows) * old.shape[0] // rows][:, np.arange(cols) * old.shape[1] // cols]


class Full(OSError):
    """No room for another file."""


class Wrong(Exception):
    """What is wrong with a file, in words for its author."""


class Shut(Wrong):
    """The file cannot be opened now (deleted, or another program has it): worth another try."""


# ---------- formulas ----------

PLACES = ("x", "y", "d", "a", "t", "bass", "energy", "beat", "before", "pi")
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.Mod: operator.mod, ast.Pow: operator.pow}
TESTS = {ast.Lt: operator.lt, ast.Gt: operator.gt, ast.LtE: operator.le, ast.GtE: operator.ge}
FUNCS = {"sin": 1, "cos": 1, "tan": 1, "abs": 1, "sqrt": 1, "exp": 1, "log": 1, "floor": 1, "fract": 1,
         "min": 2, "max": 2, "mix": 3, "step": 2, "smooth": 3, "note": 1, "wave": 1}


def read_formula(text, more: tuple = ()) -> ast.AST:
    """The formula as a tree of parts that are all known here (Wrong: it is
    not). more: names it may use besides PLACES."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        if not abs(text) < 1e9:
            raise Wrong("is not a usual number")
        text = repr(text)
    if not isinstance(text, str) or not text.strip():
        raise Wrong("is empty")
    if len(text) > MAX_TEXT:
        raise Wrong(f"is longer than {MAX_TEXT} letters")
    try:
        tree = ast.parse(" ".join(text.split()), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise Wrong("cannot be read: is a bracket or a sign missing?") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_PARTS:
        raise Wrong("has too many parts")
    look_over(tree, PLACES + tuple(more))
    return tree


def look_over(n: ast.AST, names: tuple) -> None:
    if isinstance(n, ast.Constant):
        if type(n.value) not in (int, float) or not abs(n.value) < 1e9:
            raise Wrong(f"has something that is not a usual number: {str(n.value)[:20]}")
        parts = []
    elif isinstance(n, ast.Name):
        if n.id not in names:
            raise Wrong(f'has a word that is not known: "{n.id[:20]}"' + (" (it needs brackets)" if n.id in FUNCS else ""))
        parts = []
    elif isinstance(n, ast.BinOp) and type(n.op) in OPS:
        parts = [n.left, n.right]
    elif isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
        parts = [n.operand]
    elif isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in TESTS:
        parts = [n.left, n.comparators[0]]
    elif isinstance(n, ast.IfExp):
        parts = [n.test, n.body, n.orelse]
    elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
        if n.func.id not in FUNCS:
            raise Wrong(f'has a word that is not known: "{n.func.id[:20]}"')
        if len(n.args) != FUNCS[n.func.id]:
            raise Wrong(f"{n.func.id} takes {FUNCS[n.func.id]}, not {len(n.args)}")
        parts = n.args
    else:
        raise Wrong("has something a formula cannot have")
    for p in parts:
        look_over(p, names)


class Sums:
    """Works formulas out over all places at once."""

    def __init__(self, np):
        self.np = np
        self.levels = self.sound = None

    def at(self, values, p):
        """The values read at p, 0 to 1, between two of them a bit of each."""
        np = self.np
        p = np.clip(np.nan_to_num(np.asarray(p, dtype=np.float32)), 0, 1)
        return np.interp(p, np.linspace(0, 1, len(values)), values).astype(np.float32)

    def call(self, name: str, v: list):
        np = self.np
        if name == "fract":
            return v[0] - np.floor(v[0])
        if name in ("min", "max"):
            return (np.minimum if name == "min" else np.maximum)(*v)
        if name == "mix":
            return v[0] + (v[1] - v[0]) * v[2]
        if name == "step":
            return np.where(np.asarray(v[1]) >= v[0], np.float32(1), np.float32(0))
        if name == "smooth":
            f = np.clip((v[2] - v[0]) / (v[1] - v[0]), 0, 1)
            return f * f * (3 - 2 * f)
        if name == "note":
            return self.at(self.levels, v[0])
        if name == "wave":
            return self.at(self.sound, v[0])
        return getattr(np, name)(v[0])          # sin cos tan abs sqrt exp log floor: numpy has them under these names

    def work(self, n: ast.AST, names: dict):
        np = self.np
        if isinstance(n, ast.Constant):
            return np.float32(n.value)
        if isinstance(n, ast.Name):
            return names[n.id]
        if isinstance(n, ast.BinOp):
            return OPS[type(n.op)](self.work(n.left, names), self.work(n.right, names))
        if isinstance(n, ast.UnaryOp):
            v = self.work(n.operand, names)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.Compare):
            yes = TESTS[type(n.ops[0])](self.work(n.left, names), self.work(n.comparators[0], names))
            return np.where(yes, np.float32(1), np.float32(0))
        if isinstance(n, ast.IfExp):
            return np.where(np.asarray(self.work(n.test, names)) != 0, self.work(n.body, names), self.work(n.orelse, names))
        return self.call(n.func.id, [self.work(a, names) for a in n.args])


# ---------- the files ----------

def read(path) -> dict:
    """A file as {"name", "about", "chars", "value", "colour"}, or Wrong."""
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise Wrong("the file is too long")
        d = tomllib.loads(raw.decode("utf-8-sig"))
    except OSError:
        raise Shut("the file cannot be opened") from None
    except UnicodeDecodeError:
        raise Wrong("the file is not saved as UTF-8") from None
    except (ValueError, RecursionError, MemoryError) as e:     # (a number of thousands of digits is a plain ValueError)
        raise Wrong(f"the file cannot be read: {one_line(str(e), 80)}") from None
    out = {"name": one_line(d.get("name"), 24) or path.stem[:24], "about": one_line(d.get("about"), 70) or "your own"}
    chars = d.get("chars", CHARS)
    if not isinstance(chars, str) or not 2 <= len(chars) <= 32 or not chars.isprintable():
        raise Wrong("chars: 2 to 32 characters, from empty to full")
    out["chars"] = chars
    for key, usual, more in (("value", None, ()), ("colour", "value", ("value",))):
        try:
            out[key] = read_formula(d.get(key, usual), more)
        except Wrong as e:
            raise Wrong(f"{key} {e}") from None
    return out


def one_line(text, most: int) -> str:
    text = " ".join(text.split()) if isinstance(text, str) else ""
    return "".join(c for c in text if c.isprintable())[:most]


def stamp(path):
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


seen = {}                           # path: (stamp, name, about), so a menu reads only what is new


def forms() -> list:
    """[(key, name, about)] of the files there are; one that is wrong is listed too and says so."""
    try:
        paths = sorted((p for p in FOLDER.glob("*.toml") if p.is_file() and path_of(PREFIX + p.stem)), key=lambda p: p.stem.lower())
    except OSError:
        return []
    out = []
    for p in paths[:MAX_FILES]:
        now = stamp(p)
        if now is None or seen.get(p, (None,))[0] != now:
            try:
                d = read(p)
                seen[p] = now, d["name"], d["about"]
            except Wrong as e:
                seen[p] = None if isinstance(e, Shut) else now, one_line(p.stem, 24), str(e)
        out.append((PREFIX + p.stem, *seen[p][1:]))
    return out


def path_of(key: str):
    """The file of a visual's key; None for a key that names anything but a file in the folder."""
    stem = key[len(PREFIX):]
    if not key.startswith(PREFIX) or not stem or set(stem) & set('/\\:*?"<>|') or stem.startswith("."):
        return None
    return FOLDER / f"{stem}.toml"


def make() -> str:
    """A new file to start from. Its key."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    if len(forms()) >= MAX_FILES:
        raise Full(f"There are {MAX_FILES} of your own already: take one out of the folder first.")
    for n in range(1, 1000):
        name = "my visual" if n == 1 else f"my visual {n}"
        try:
            with open(FOLDER / f"{name}.toml", "x", encoding="utf-8", newline="\n") as f:
                f.write(STARTER.replace("NAME", name))
            return PREFIX + name
        except FileExistsError:
            continue
    raise OSError("too many files")


# ---------- the picture ----------

class Picture:
    """What a file says, worked out for a grid of places."""
    CHANGE = 0.6                    # how much the brightness of a part of the picture may change in a second: no flashing
    PARTS = 4                       # ...looked at in this many parts across and down

    def __init__(self, spec: dict):
        import numpy as np              # an optional extra: whoever calls this says so when it is missing
        self.np, self.spec, self.sums = np, spec, Sums(np)
        self.shape, self.fresh = None, True

    def resize(self, cols: int, rows: int) -> None:
        """The places' numbers. A cell is twice as high as wide."""
        np = self.np
        self.shape = rows, cols
        wide, high = cols, rows * 2
        short = max(1, min(wide, high))
        x = ((np.arange(cols, dtype=np.float32) + 0.5) * 2 - wide) / short
        y = (high - (np.arange(rows, dtype=np.float32) + 0.5) * 4) / short
        x, y = np.meshgrid(x, y)
        self.places = {"x": x, "y": y, "d": np.hypot(x, y), "a": np.arctan2(y, x), "pi": np.float32(math.pi)}
        if self.fresh:
            self.before = self.before_colour = np.zeros(self.shape, dtype=np.float32)
        else:                           # the same picture in another size goes on where it was
            self.before = same_place(np, self.before, self.shape)
            self.before_colour = same_place(np, self.before_colour, self.shape)

    def work(self, formula, names: dict):
        np = self.np
        with np.errstate(all="ignore"):
            v = np.nan_to_num(np.asarray(self.sums.work(formula, names), dtype=np.float32), nan=0.0, posinf=1.0, neginf=0.0)
        return np.broadcast_to(np.clip(v, 0, 1), self.shape)

    def step(self, dt: float, t: float, bass: float, energy: float, beat: float, levels: list, sound: list) -> tuple:
        """(value, colour) of every place, 0 to 1."""
        np = self.np
        self.sums.levels = np.asarray(levels or [0.0, 0.0], dtype=np.float32)
        self.sums.sound = np.asarray(sound or [0.0, 0.0], dtype=np.float32)
        names = {**self.places, "t": np.float32(t), "bass": np.float32(bass), "energy": np.float32(energy),
                 "beat": np.float32(beat), "before": self.before}
        value = self.work(self.spec["value"], names)
        if not self.fresh:
            value = self.steady(value, self.before, dt)
        colour = self.work(self.spec["colour"], {**names, "value": value})
        if not self.fresh:
            colour = self.steady(colour, self.before_colour, dt)
        self.fresh = False
        self.before, self.before_colour = value, colour
        return value, colour

    def steady(self, value, before, dt: float):
        """Shapes may move as they like; a whole part of the picture gets
        brighter or darker only slowly, whatever the formula says."""
        np = self.np
        change = value - before
        most = max((abs(float(part.mean())) for row in np.array_split(change, self.PARTS)
                    for part in np.array_split(row, self.PARTS, axis=1) if part.size), default=0.0)
        allowed = self.CHANGE * dt
        return value if most <= allowed else before + change * np.float32(allowed / most)


class Still:
    """No cell of the picture flickers, whatever a file says. What counts is
    the light that is drawn (a character's ink in its colour), not the
    numbers: a hair more can turn an empty cell into a full one. A cell that
    got brighter may get darker again only after HOLD_S, and the other way
    round, so none can go on and off more than about once a second."""
    HOLD_S = 0.4
    LEAST = 0.012                   # a change smaller than this is none; brightness as the eye has it, 1 is a white cell

    def __init__(self, np, lights, shape: tuple):
        self.np, self.lights = np, lights
        self.k = None
        self.way = np.ones(shape, dtype=np.int8)                    # 1: it was getting brighter, -1: darker
        self.far = np.full(shape, -1.0, dtype=np.float32)           # the most it got that way
        self.since = np.full(shape, self.HOLD_S, dtype=np.float32)  # seconds since it turned

    def moved_to(self, lights, shape: tuple) -> None:
        """The same picture in another size or other colours."""
        np = self.np
        self.lights = lights
        self.way, self.since = same_place(np, self.way, shape), same_place(np, self.since, shape)
        if self.k is None:
            self.far = same_place(np, self.far, shape)
        else:
            self.k, self.step = same_place(np, self.k, shape), same_place(np, self.step, shape)
            self.far = lights[self.k, self.step]

    def keep(self, k, step, dt: float) -> tuple:
        """(character, colour step) of every cell as they may be drawn."""
        np = self.np
        self.since += dt
        light = self.lights[k, step]
        ahead = (light - self.far) * self.way
        turns = ahead < -self.LEAST
        held = turns & (self.since < self.HOLD_S)
        if self.k is not None:
            k, step = np.where(held, self.k, k), np.where(held, self.step, step)
        turned = turns & ~held
        self.way[turned] *= -1
        self.since[turned] = 0
        self.far = np.where(turned | (ahead > 0), light, self.far)
        self.k, self.step = k, step
        return k, step
