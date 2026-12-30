"""The visuals: the song as a moving picture over the whole window, drawn the
way a terminal would, from characters, block cells and braille dots.

Stage is the widget. It asks its feed (spectrum.SpectrumFeed) what is heard,
hands that to the form being shown (FORMS: each a small class that turns
the levels into cells) and draws the words over it: the song, the bar, the
controls, and the form's name. The words go away when the mouse rests and
come back with any move or key.

Kept fast by never drawing text while it moves: a form's characters are drawn
once, in every colour step, into one picture (Glyphs), and a frame copies
cells out of it, half a microsecond each. The size of a cell grows with the
window, so a big screen has about twice the cells of a small one, not
five times. All of it works in the screen's own pixels: nothing is scaled,
nothing is blurred.

Nothing here flashes: a beat moves things and the brightness of the picture
follows a slow average. With Windows' animations switched off everything
is slower and beats are left out.
"""

import bisect
import colorsys
import logging
import math
import random
import time
import unicodedata
from collections import deque

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTextBoundaryFinder, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QGraphicsOpacityEffect, QLabel, QSizePolicy, QWidget

from ..themes import mix
from . import keys, ownvisuals
from .motion import reduced_motion
from .lyrics import Notches, StageLyrics
from .nowplaying import TARGET, Bar, Heart, Word, fmt_ms, like_state, set_tip
from .spectrum import BANDS, Caps, SpectrumFeed
from .theme import contrast, readable, tip_text

log = logging.getLogger(__name__)
STEPS = 16                          # colour steps from the background (0) to the brightest (15)
HIDE_MS = 1200                      # the words go this long after the last move over them, the pointer too
FIRST_HIDE_MS = 6000                # longer when there is something to read
FADE_S = 0.2                        # how long the words take to go
DISSOLVE_S = 0.3                    # the picture before melting into the new one
DENSITY = " .:-=+*#%@"              # characters from empty to full
SAID_MS = 2000                      # a word about what a key changed (the volume) stays this long
NOTE_S = 1.5                        # a song plays this long without sound before the reason is given
HEAVY_MS, LIGHT_MS = 12.0, 9.0      # a frame that costs more: 30 a second and even, not 45 and jerky; and back
HELD = {"volume_up", "volume_down", "seek_back", "seek_forward"}    # a held key repeats only these, as in the window


# ---------- colours ----------

def pixels(pixmap, cols: int, rows: int) -> list:
    """The picture made this small, as (red, green, blue) 0..255, row after
    row. Read as bytes: asking Qt for each place's colour took five times as long."""
    image = pixmap.toImage().scaled(cols, rows, Qt.AspectRatioMode.IgnoreAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
    data = bytes(image.convertToFormat(QImage.Format.Format_RGB32).constBits())     # blue, green, red, nothing
    return list(zip(data[2::4], data[1::4], data[0::4]))


def cover_colours(pixmap, background: str) -> list:
    """Two or three colours that stand for a cover, the main one first, each
    visible on the background; [] for a cover without colour (black and
    white, or no cover). A colour counts by how much of the cover it fills
    and how strong and bright it is; the ones after the first must be
    another hue, yet not one from across the colour wheel: what lies
    between those two is mud."""
    if pixmap is None or pixmap.isNull():
        return []
    bins = {}
    for red, green, blue in pixels(pixmap, 40, 40):
        hue, sat, val = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
        if sat < 0.16 or val < 0.16:
            continue
        weight = sat * val
        b = bins.setdefault(int(hue * 24) % 24, [0.0, 0.0, 0.0, 0.0])
        for i, v in enumerate((red / 255, green / 255, blue / 255, 1.0)):
            b[i] += v * weight
    best = sorted(bins.items(), key=lambda kv: -kv[1][3])
    if not best or best[0][1][3] < 16:
        return greys(pixmap, background)
    out, hues = [], []
    for hue, (r, g, bl, weight) in best:
        if weight < best[0][1][3] * 0.06 or len(out) == 3:
            break
        apart = [min(abs(hue - h), 24 - abs(hue - h)) for h in hues]
        if apart and (min(apart) < 2 or max(apart) > 8):
            continue
        colour = QColor.fromRgbF(r / weight, g / weight, bl / weight)
        h, s, v, _ = colour.getHsvF()
        colour = QColor.fromHsvF(h, min(1.0, s * 1.15), max(v, 0.62)).name()    # an average is duller than its parts
        out.append(readable(colour, (background,), 3.0))
        hues.append(hue)
    if len(out) == 1:
        out.append(readable(mix(out[0], background, 0.35), (background,), 3.0))
    return out


def greys(pixmap, background: str) -> list:
    """A black and white cover: its own light and dark, a hair warm or cold as
    the picture is. (It used the theme's colour, so for every third cover
    "colours from the cover" changed nothing.)"""
    dots = sorted(pixels(pixmap, 24, 24), key=sum)
    n = len(dots)
    if not n:
        return []
    out = []
    for part, least in ((dots[n * 8 // 10:], 0.80), (dots[n * 4 // 10:n * 7 // 10], 0.45)):
        r, g, b = (sum(d[i] for d in part) / len(part) / 255 for i in range(3))
        h, s, v, _ = QColor.fromRgbF(r, g, b).getHsvF()
        out.append(readable(QColor.fromHsvF(max(0.0, h), min(0.25, s), max(v, least)).name(), (background,), 3.0))
    return list(dict.fromkeys(out))


def ramp(background: str, foreground: str, colours: list) -> list:
    """STEPS colours from the background over faint to the main colour and
    a little beyond it. One colour: its own shades. Two or three: the one
    nearest to the background for the quiet parts, the brightest for the loudest."""
    if len(colours) == 1:
        low, main, top = mix(colours[0], background, 0.35), colours[0], mix(colours[0], foreground, 0.62)
    else:
        low, main, *rest = sorted(colours, key=lambda c: contrast(c, background))
        top = rest[0] if rest else mix(main, foreground, 0.5)
    stops = [(0.0, background), (0.10, mix(background, low, 0.22)), (0.45, mix(background, low, 0.78)),
             (0.80, main), (1.0, top)]
    out = []
    for i in range(STEPS):
        f = i / (STEPS - 1)
        for (a, ca), (b, cb) in zip(stops, stops[1:]):
            if f <= b:
                out.append(mix(ca, cb, (f - a) / (b - a)))
                break
    return out


# ---------- characters ----------

def letters(text: str) -> list:
    """The text as what a reader calls letters (an accent stays with its
    letter); spaces, pictures and emojis left out."""
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
    out, start = [], 0
    while (end := finder.toNextBoundary()) != -1:
        piece = text[start:end]
        start = end
        if piece and unicodedata.category(piece[0])[0] in "LNP":
            out.append(piece)
    return out


def words(text: str) -> list:
    """The words of a text, each as its letters. Chinese and Japanese are
    written without spaces: a phrase of theirs is cut into short pieces, or
    every column would hold the whole line."""
    out = []
    for part in text.replace(",", " ").split():
        w = letters(part)
        if len(w) > 7 and unicodedata.east_asian_width(w[0][0]) in "WF":
            n = len(w) // 4                     # even pieces: no letter is left over alone
            out += [w[i * len(w) // n:(i + 1) * len(w) // n] for i in range(n)]
        elif w:
            out.append(w)
    return out[:24]


class Glyphs:
    """Characters drawn once: one row of cells per colour step, one column
    per character, on the background colour. Copy a cell with
    p.drawPixmap(x, y, g.pix, g.x[char], step * g.h, g.w, g.h)."""

    def __init__(self, scene, chars=(), wide: int = 1):
        self.w, self.h = scene.cw * wide, scene.ch
        self.scene = scene
        self.x = {}
        self.pix = QPixmap()
        self.room = 0
        self.add(list(chars))

    def add(self, chars) -> None:
        """The characters not here yet, all at once (a batch costs little more than one)."""
        new = [c for c in dict.fromkeys(chars) if c not in self.x]
        if not new:
            return
        s = self.scene
        used = len(self.x)
        if used + len(new) > self.room:         # a bigger picture: what was drawn moves over
            self.room = max(used + len(new), min(2 * self.room, 512), 16)
            bigger = QPixmap(self.room * self.w, STEPS * self.h)
            bigger.fill(QColor(s.colours[0]))
            if used:
                p = QPainter(bigger)
                p.drawPixmap(0, 0, self.pix)
                p.end()
            self.pix = bigger
        mask = QImage(len(new) * self.w, self.h, QImage.Format.Format_ARGB32_Premultiplied)
        mask.fill(Qt.GlobalColor.transparent)
        p = QPainter(mask)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(s.font)
        fm = QFontMetrics(s.font)
        for i, c in enumerate(new):
            if len(c) == 1 and 0x2800 <= ord(c) <= 0x28FF:
                self._braille(p, i * self.w, ord(c) - 0x2800)
            else:
                r = QRect(i * self.w, 0, self.w, self.h)
                over = fm.horizontalAdvance(c) / self.w
                p.save()
                p.setClipRect(r)
                p.setPen(Qt.GlobalColor.white)
                if over > 1.02:                 # a letter wider than its cell is made narrower, never cut
                    p.translate(r.center().x(), 0)
                    p.scale(1 / over, 1)
                    r = QRect(-r.width(), 0, 2 * r.width(), r.height())
                p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), c)
                p.restore()
            self.x[c] = (used + i) * self.w
        p.end()
        p = QPainter(self.pix)
        for step, colour in enumerate(s.colours):
            tinted = QImage(mask)
            q = QPainter(tinted)
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            q.fillRect(tinted.rect(), QColor(colour))
            q.end()
            p.drawImage(used * self.w, step * self.h, tinted)
        p.end()

    def _braille(self, p, x: int, dots: int) -> None:
        """Braille drawn by hand, as terminals do: the dots of neighbouring
        cells keep one even grid, whatever the font thinks."""
        px, py = self.w / 2, self.h / 4
        d = max(1.0, min(px, py) * 0.62)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(Qt.GlobalColor.white)
        for col in range(2):
            for row in range(4):
                if dots & DOT[row][col]:
                    p.drawEllipse(QRectF(x + (col + 0.5) * px - d / 2, (row + 0.5) * py - d / 2, d, d))


DOT = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))      # [row][column] -> the braille bit
BRAILLE = [chr(0x2800 + i) for i in range(256)]


def dots_to_cells(dots: dict, glyphs: Glyphs, scene, left: int = 0, top: int = 0) -> list:
    """{(column, row): (bits, step)} as cells to copy."""
    x, w, h = glyphs.x, glyphs.w, glyphs.h
    return [(left + c * w, top + r * h, x[BRAILLE[bits]], step * h) for (c, r), (bits, step) in dots.items()]


# ---------- what the forms are given ----------

class Scene:
    """One frame's facts: the size in the screen's own pixels, the cells, the
    colours, and what is heard."""

    def __init__(self):
        self.w = self.h = 0
        self.cw, self.ch, self.cols, self.rows = 8, 16, 1, 1
        self.font = QFont()
        self.colours = ["#000000"] * STEPS
        self.dark = True
        self.t = 0.0                    # seconds of movement (slower with reduced motion)
        self.levels = [0.0] * BANDS
        self.bass = self.pulse = self.energy = 0.0
        self.wave = []
        self.calm = False               # reduced motion
        self.title, self.artists, self.lyric = "", "", ""
        self.cover = None
        self.own_colours = False        # the cover's own colours, not the theme's

    def fit(self, w: int, h: int, scale: float, family: QFont) -> None:
        """The cells for this many pixels: about 3700 in a window of 1100 x
        680, about 7000 on a screen of 2560 x 1440. scale: a form that
        wants finer cells."""
        self.w, self.h = max(1, w), max(1, h)
        wanted = 3740 * (self.w * self.h / 748_000) ** 0.4
        ch = math.sqrt(2 * self.w * self.h / max(400.0, wanted)) * scale
        self.ch = max(10, round(ch / 4) * 4)            # braille has four dots a cell: they must land on whole pixels
        self.cw = self.ch // 2
        self.cols, self.rows = self.w // self.cw + 1, self.h // self.ch + 1
        self.font = QFont(family)
        self.font.setPixelSize(100)
        advance = QFontMetrics(self.font).horizontalAdvance("M") / 100
        self.font.setPixelSize(max(6, round(self.cw / max(0.3, advance))))


def spread(levels: list, n: int, at=None) -> list:
    """The levels read at n places (between two bands: a bit of each).
    at: where, 0..1; otherwise evenly from the lowest to the highest."""
    last = len(levels) - 1
    out = []
    for i in range(n):
        f = (at[i] if at is not None else i / max(1, n - 1)) * last
        k = min(last - 1, int(f))
        f -= k
        out.append(levels[k] * (1 - f) + levels[k + 1] * f)
    return out


class Form:
    """A picture. resize() makes what depends on the size and the colours,
    step() turns what is heard into `cells`, paint() copies them."""
    scale = 1.0                         # the size of its cells

    def __init__(self):
        self.glyphs = None
        self.cells = []                 # [(x, y, x in the glyphs, y in the glyphs)]

    def resize(self, s: Scene) -> None:
        self.cells = []

    def words_changed(self, s: Scene) -> None:
        """The song or the lyric line is another one."""

    def cover_changed(self, s: Scene) -> None:
        """The cover is another one."""

    def step(self, s: Scene, dt: float) -> None:
        pass

    def paint(self, p, s: Scene) -> None:
        copy, pix, w, h = p.drawPixmap, self.glyphs.pix, self.glyphs.w, self.glyphs.h
        for x, y, gx, gy in self.cells:
            copy(x, y, pix, gx, gy, w, h)


def strip(s: Scene, width: int, rows: int, first: float, last: float, up: bool = True, fade: float = 1.0) -> QPixmap:
    """One bar at its full height, made of cells with a hair of background
    between them, from step `first` at its foot to `last` at its top (up:
    the foot is at the bottom). fade below 1 mixes it into the background."""
    pix = QPixmap(max(1, width), max(1, rows * s.ch))
    pix.fill(QColor(s.colours[0]))
    p = QPainter(pix)
    gap = max(1, s.ch // 10)
    for r in range(rows):
        f = (first + (last - first) * (r / max(1, rows - 1)) ** 0.85) * (STEPS - 1)
        k = min(STEPS - 2, int(f))
        colour = mix(s.colours[k], s.colours[k + 1], f - k)
        if fade < 1:
            colour = mix(s.colours[0], colour, fade * (1 - r / rows))
        y = (rows - 1 - r) * s.ch + gap if up else r * s.ch
        p.fillRect(0, y, width, s.ch - gap, QColor(colour))
    p.end()
    return pix


class Bars(Form):
    """The spectrum standing on a floor that mirrors it a little."""

    def resize(self, s: Scene) -> None:
        self.pitch = max(8, round(s.cw * 1.5))
        self.bar = self.pitch - max(2, self.pitch // 4)
        self.n = max(8, (s.w - s.cw) // self.pitch)
        self.left = (s.w - self.n * self.pitch + self.pitch - self.bar) // 2
        self.floor = round(s.h * 0.86 / s.ch) * s.ch
        self.tall = max(3, round(s.h * 0.82 / s.ch))
        self.up = strip(s, self.bar, self.tall, 0.42, 1.0)
        self.down = strip(s, self.bar, max(2, (s.h - self.floor) // s.ch), 0.42, 0.6, up=False, fade=0.42)
        self.caps = Caps(self.n)
        self.tops, self.cap_at = [0] * self.n, [0.0] * self.n

    def step(self, s: Scene, dt: float) -> None:
        shown = spread(s.levels, self.n)
        full = self.tall * 8
        self.tops = [int(v * full + 0.5) * s.ch // 8 for v in shown]    # eighths of a cell, as block characters have
        self.cap_at = [v * full * s.ch / 8 for v in self.caps.step(shown, dt)]

    def paint(self, p, s: Scene) -> None:
        up, down, bar, floor = self.up, self.down, self.bar, self.floor
        high, low = up.height(), down.height()
        thin = max(2, s.ch // 8)
        cap = QColor(s.colours[STEPS - 1])
        x = self.left
        for top, at in zip(self.tops, self.cap_at):
            if top:
                p.drawPixmap(x, floor - top, up, 0, high - top, bar, top)
                below = min(low, top // 3)
                if below:
                    p.drawPixmap(x, floor + thin, down, 0, 0, bar, below)
            p.fillRect(x, floor - int(at) - 2 * thin, bar, thin, cap)
            x += self.pitch


class Mirror(Form):
    """The spectrum opened from the middle: low notes in the centre, high
    ones outwards, the same above and below."""

    def resize(self, s: Scene) -> None:
        self.pitch = max(5, round(s.cw * 0.9))
        self.bar = max(2, self.pitch - max(2, self.pitch // 3))
        self.half = max(8, (s.w // 2 - s.cw) // self.pitch)
        self.mid = round(s.h * 0.5)
        self.tall = max(3, round(s.h * 0.50 / s.ch))
        self.up = strip(s, self.bar, self.tall, 0.36, 1.0)
        self.down = strip(s, self.bar, self.tall, 0.36, 1.0, up=False)
        self.places = [(i / self.half) ** 0.9 for i in range(self.half)]
        self.tops = [0] * self.half

    def step(self, s: Scene, dt: float) -> None:
        full = self.tall * s.ch
        self.tops = [max(2, int(v * full)) for v in spread(s.levels, self.half, self.places)]

    def paint(self, p, s: Scene) -> None:
        up, down, bar, high, mid = self.up, self.down, self.bar, self.up.height(), self.mid
        centre = s.w // 2 - bar // 2
        copy = p.drawPixmap
        for i, top in enumerate(self.tops):
            for x in ((centre + i * self.pitch, centre - i * self.pitch) if i else (centre,)):
                copy(x, mid - top, up, 0, high - top, bar, top)
                copy(x, mid, down, 0, 0, bar, top)


class Wave(Form):
    """The sound itself as an oscilloscope shows it, in braille dots, its
    last few moments still glowing behind it."""
    ECHOES, ECHO_S = 6, 0.045

    def resize(self, s: Scene) -> None:
        self.glyphs = Glyphs(s, BRAILLE)
        self.n = 2 * s.cols
        self.mid = round(4 * s.rows * 0.52)         # in dots
        self.high = 4 * s.rows * 0.46
        top = 4 * s.rows
        self.steps = [min(STEPS - 1, STEPS - 5 + round(5.5 * abs(y - self.mid) / self.high)) for y in range(top + 2)]
        self.taper = [math.sin(math.pi * (i + 0.5) / self.n) ** 0.5 for i in range(self.n)]
        self.line = [0.0] * self.n
        self.echoes = deque(maxlen=self.ECHOES)
        self.since = 0.0

    def step(self, s: Scene, dt: float) -> None:
        n = self.n
        if s.wave:
            last = len(s.wave) - 1
            fresh = [s.wave[i * last // (n - 1)] for i in range(n)]
            size = 0.45 + 0.55 * min(1.0, s.energy * 2.2)
        else:                                       # no sound to draw: a few slow swells made of the levels
            tones = [(s.levels[k], 2 * math.pi * f / n, s.t * v) for k, f, v in
                     ((2, 1.5, 0.9), (12, 2.5, -1.3), (24, 4.0, 1.7), (40, 7.0, -2.3))]
            # (loud, the four add up to more than the picture is high: the tops are rounded, not cut)
            fresh = [math.tanh(sum(a * math.sin(i * w + ph) for a, w, ph in tones)) for i in range(n)]
            size = 1.0
        keep = 0.35 if s.wave else 0.0              # some of the line before: it glides, it does not jitter
        self.line = [a * keep + b * (1 - keep) for a, b in zip(self.line, fresh)]
        low = len(self.steps) - 3
        ys = [max(0, min(low, self.mid - round(v * k * size * self.high))) for v, k in zip(self.line, self.taper)]
        self.since += dt
        if self.since >= self.ECHO_S:
            self.since = 0.0
            self.echoes.append(ys)
        dots = {}
        count = len(self.echoes)
        for age, old in enumerate(self.echoes):     # the oldest first, so newer dots win the colour
            self._draw(old, dots, [2 + round(5 * age / max(1, count))] * len(self.steps), 1)
        self._draw(ys, dots, self.steps, 2)
        self.cells = dots_to_cells(dots, self.glyphs, s)

    @staticmethod
    def _draw(ys: list, dots: dict, steps: list, thick: int) -> None:
        """steps: the colour at each height (the line glows where it swings far)."""
        before = ys[0]
        for x, y in enumerate(ys):
            a, b = (y, before) if y <= before else (before, y)
            column, side = x >> 1, x & 1
            for d in range(a, min(len(steps), max(a, b - 1) + thick)):
                at = (column, d >> 2)
                was = dots.get(at)
                dots[at] = ((was[0] if was else 0) | DOT[d & 3][side], steps[d])
            before = y


class Ridges(Form):
    """The last seconds as a mountain range: every line a moment of sound,
    the newest in front, the ones before it moving away."""
    LINES, LINE_S = 22, 0.14

    def resize(self, s: Scene) -> None:
        self.glyphs = Glyphs(s, BRAILLE)
        self.n = 2 * max(10, s.cols)                   # dots across: every picture goes from edge to edge
        self.left = (s.cols - self.n // 2) // 2 * s.cw
        self.gap = max(2.0, 4 * s.rows * 0.90 / self.LINES)    # dots between two lines
        self.front = 4 * s.rows * 0.96
        self.high = 4 * s.rows * 0.34
        self.shape = [math.exp(-((i / (self.n - 1) - 0.5) / 0.33) ** 2) for i in range(self.n)]
        rough = random.Random(7)
        self.rough = [rough.random() for _ in range(self.n)]
        self.places = [0.02 + 0.90 * (i / (self.n - 1)) for i in range(self.n)]
        self.past = deque([[0.0] * self.n for _ in range(self.LINES)], maxlen=self.LINES)
        self.since = 0.0

    def step(self, s: Scene, dt: float) -> None:
        self.since += dt
        now = [v ** 1.7 * k * self.high + r * 3.0 * v * k for v, k, r in
               zip(spread(s.levels, self.n, self.places), self.shape, self.rough)]
        slow = self.LINE_S * (2.5 if s.calm else 1.0)
        while self.since >= slow:
            self.since -= slow
            self.past.appendleft(now)
            self.rough.append(self.rough.pop(0))
        dots = {}
        edge = [10 ** 6] * self.n                   # the skyline so far: what is behind it is hidden
        moved = self.since / slow
        self._line(now, self.front, edge, dots, STEPS - 1)
        for i, line in enumerate(self.past):
            back = (i + moved) / self.LINES
            if back >= 1:
                break
            self._line(line, self.front - (i + moved) * self.gap, edge, dots,
                       max(3, round((STEPS - 2) * (1 - back) ** 0.75)))
        self.cells = dots_to_cells(dots, self.glyphs, s, self.left)

    @staticmethod
    def _line(heights: list, base: float, edge: list, dots: dict, step: int) -> None:
        before = None
        for x, high in enumerate(heights):
            y = int(base - high)
            limit = edge[x]
            if y < limit:
                bottom = y if before is None or before <= y else min(before - 1, limit - 1)
                column, side = x >> 1, x & 1
                for d in range(y, bottom + 1):
                    at = (column, d >> 2)
                    was = dots.get(at)
                    if was:
                        dots[at] = (was[0] | DOT[d & 3][side], was[1])      # the line in front keeps its colour
                    else:
                        dots[at] = (DOT[d & 3][side], step)
                edge[x] = y
            before = y


class Tunnel(Form):
    """A square tunnel whose walls are the sound: it is born in the middle
    and flies past, low notes on the floor, high ones overhead."""
    scale = 0.8
    DEPTH, LANES, RING = 120, 72, 18    # rings from the middle to the edge, lanes around, rings from frame to frame
    HOLE = 2.6                          # the dark end of it, in cells

    def resize(self, s: Scene) -> None:
        self.glyphs = Glyphs(s, DENSITY)
        cx, cy = (s.w / s.cw - 1) / 2, s.h / s.ch * 0.53
        far = math.log(max(cx, 2 * cy) * 1.12 / self.HOLE)

        across = [abs(c - cx) for c in range(s.cols)]
        down = [abs(r - cy) * cx / cy for r in range(s.rows)]           # the tunnel has the window's shape
        across8, down8 = [v ** 8 for v in across], [v ** 8 for v in down]
        next8, below8 = [(v + 1) ** 8 for v in across], [(v + cx / cy) ** 8 for v in down]      # one cell outwards
        hole8, scale, log = self.HOLE ** 8, self.DEPTH / (8 * far), math.log

        self.places = []                # (x, y, which cell of the walls, how near: a row of the table)
        self.edges = [[] for _ in range(self.DEPTH)]        # ring -> the cells a frame there is drawn with
        for r in range(s.rows):
            for c in range(s.cols):
                away8 = across8[c] + down8[r]               # a square with corners a little soft
                if away8 <= hole8:
                    continue
                dx, dy = c - cx, (r - cy) * cx / cy
                ring = min(self.DEPTH - 1, int(log(away8 / hole8) * scale))
                near = ring * 12 // self.DEPTH
                if abs(dx) >= abs(dy):                      # along the frame, 0 in the middle of the floor, once around
                    turn = 0.25 + 0.125 * (-dy / abs(dx)) if dx > 0 else 0.75 + 0.125 * (dy / abs(dx))
                else:
                    turn = (0.125 * dx / dy) % 1.0 if dy > 0 else 0.5 + 0.125 * (dx / dy)
                self.places.append((c * s.cw, r * s.ch, ring * self.LANES
                                    + int(turn * self.LANES + 0.5) % self.LANES, near))
                # a frame between this cell and the next one outwards is drawn here (across the corner, so it is
                # whole there too; elsewhere the other direction adds next to nothing): one cell thin, without holes
                outer = next8[c] + below8[r]
                for k in range(ring, min(self.DEPTH, max(ring + 1, int(log(outer / hole8) * scale)))):
                    self.edges[k].append((c * s.cw, r * s.ch, near))
        chars = [self.glyphs.x[c] for c in DENSITY]
        self.table = []                 # [how near][value 0..63] -> (x, y) in the glyphs, or None
        for near in range(12):
            row = []
            for v in range(64):
                f = v / 63
                step = max(1, round((STEPS - 1) * (0.25 + 0.75 * f) * (0.12 + 0.88 * (near / 11) ** 0.8)))
                k = round(f ** 0.7 * (len(DENSITY) - 1))
                row.append((chars[k], step * s.ch) if k else None)
            self.table.append(row)
        self.walls = deque(maxlen=self.DEPTH)
        self.frames = deque()                               # [ring it is at, how strong]
        self.count, self.due = 0, 0.0
        self.soft = list(s.levels)
        for _ in range(self.DEPTH):                         # the picture opens on a whole tunnel
            self._ring(s)

    def _ring(self, s: Scene) -> None:
        """What is heard now as a ring of the wall: every other lane, so the lanes show as lines running away."""
        self.count += 1
        half = self.LANES // 2
        heard = [int(58 * ((v - 0.22) / 0.78) ** 1.4) if v > 0.22 else 0 for v in spread(self.soft, half + 1)]
        ring = [heard[i if i <= half else self.LANES - i] if i % 2 == 0 else 0 for i in range(self.LANES)]
        self.walls.appendleft(ring)
        for frame in self.frames:
            frame[0] += 1
        if self.frames and self.frames[0][0] >= self.DEPTH:
            self.frames.popleft()
        if self.count % self.RING == 0:                     # a frame: there in silence too, brighter with the bass
            self.frames.append([0, 40 + int(20 * min(1.0, s.bass))])

    def step(self, s: Scene, dt: float) -> None:
        # softened, and never so fast that more than about three frames a second pass one place: that would flicker
        rise, fall = 1 - math.exp(-dt / 0.07), 1 - math.exp(-dt / 0.45)
        self.soft = [a + (b - a) * (rise if b > a else fall) for a, b in zip(self.soft, s.levels)]
        speed = (14 + 22 * s.energy + 12 * s.bass + 10 * s.pulse) * (0.35 if s.calm else 1.0)
        self.due = min(6.0, self.due + speed * dt)
        while self.due >= 1:
            self.due -= 1
            self._ring(s)
        flat = []
        for ring in self.walls:
            flat += ring
        table = self.table
        self.cells = [(x, y, g[0], g[1]) for x, y, k, near in self.places if (g := table[near][flat[k]])]
        for at, strong in self.frames:                      # over the walls
            self.cells += [(x, y, *table[near][strong]) for x, y, near in self.edges[at]]


class Rain(Form):
    """The song's own words falling: the line being sung, the title and the
    artists, each word read downwards; loud notes bring more of them."""
    KEPT = 400                          # letters kept drawn; more than this: only those still in use

    def resize(self, s: Scene) -> None:
        self.glyphs = Glyphs(s, wide=2)
        self.n = max(1, s.w // self.glyphs.w)
        self.left = (s.w - self.n * self.glyphs.w) // 2
        dice = random.Random(3)
        self.dice = dice
        order = [i / max(1, self.n - 1) for i in range(self.n)]
        dice.shuffle(order)                                 # each column its own note, spread over the width
        self.places = order
        self.pace = [0.7 + 0.6 * dice.random() for _ in range(self.n)]
        self.drops = [[] for _ in range(self.n)]            # per column: [y of the first letter, letters, sung]
        self.glow = [0.0] * self.n
        self.words_changed(s)
        for drops in self.drops:                            # it already rains when the picture opens
            y = s.h * dice.uniform(0.3, 1.2)
            while y > 0:
                word, sung = self._word()
                y -= len(word) * s.ch
                drops.append([y, word, sung])
                y -= dice.uniform(3, 14) * s.ch

    def words_changed(self, s: Scene) -> None:
        self.sung = words(s.lyric)
        self.named = words(s.title) + words(s.artists) or [list("twistedpair")]
        used = [c for w in self.sung + self.named for c in w]
        if len(self.glyphs.x) + len(used) > self.KEPT:      # a night of Japanese songs would fill the memory
            self.glyphs = Glyphs(s, wide=2)
            used += [c for drops in self.drops for _, w, _ in drops for c in w]
        self.glyphs.add(used)

    def _word(self) -> tuple:
        if self.sung and self.dice.random() < 0.6:
            return self.dice.choice(self.sung), True
        return self.dice.choice(self.named), False

    def step(self, s: Scene, dt: float) -> None:
        h, x_of, ch = s.h, self.glyphs.x, s.ch
        slow = 0.3 if s.calm else 1.0
        heard = spread(s.levels, self.n, self.places)
        follow = 1 - math.exp(-dt / 0.25)
        cells, w = [], self.glyphs.w
        for i, drops in enumerate(self.drops):
            self.glow[i] += (heard[i] - self.glow[i]) * follow
            glow = self.glow[i]
            fall = (3.5 + 11 * glow) * self.pace[i] * ch * dt * slow
            for d in drops:
                d[0] += fall
            if drops and drops[0][0] > h:                   # the lowest is the first
                drops.pop(0)
            if not drops or drops[-1][0] > 2.5 * ch:
                if self.dice.random() < (0.10 + 4.5 * glow * glow) * dt * (0.5 + 0.5 * slow):
                    word, sung = self._word()
                    drops.append([-len(word) * ch, word, sung])
            x = self.left + i * w
            for top, word, sung in drops:
                last = len(word) - 1
                bright = (0.62 if sung else 0.40) + 0.42 * glow
                for k, c in enumerate(word):
                    y = int(top) + k * ch
                    if -ch < y < h:
                        f = bright * (0.45 + 0.55 * (k + 1) / (last + 1))   # the head of the word leads, its tail fades
                        cells.append((x, y, x_of[c], min(STEPS - 1, max(2, int(f * STEPS))) * ch))
        self.cells = cells


class Field(Form):
    """A slow landscape of characters, drawn like the contour lines of a
    map: loud music fills it, bass bends it."""
    SPAN = 1152                         # values the table knows: more than the waves below can add up to

    def resize(self, s: Scene) -> None:
        self.glyphs = Glyphs(s, DENSITY)
        cx, cy = s.cols * 0.5, s.rows * 0.5
        size = math.hypot(cx, 2 * cy)
        self.far = [[min(255, int(255 * math.hypot(c - cx, 2 * (r - cy)) / size)) for c in range(s.cols)]
                    for r in range(s.rows)]
        chars = [self.glyphs.x[c] for c in DENSITY]
        self.table = []                 # value -> (x, y) in the glyphs, or None
        top = len(DENSITY) - 1
        for v in range(self.SPAN):
            f = v / (self.SPAN - 1)
            band = 0.5 - 0.5 * math.cos(2 * math.pi * (f * 4.0 + 0.1))          # four contours from low to high
            k = round(band ** 1.3 * top)
            step = 3 + round((STEPS - 4) * min(1.0, max(0.0, (f - 0.26) / 0.48)) * (0.6 + 0.4 * band))
            self.table.append((chars[k], step * s.ch) if k else None)
        self.phase = 0.0

    def step(self, s: Scene, dt: float) -> None:
        self.phase += dt * (0.22 + 0.9 * s.energy) * (0.35 if s.calm else 1.0)
        t, sin = self.phase, math.sin
        cols, rows, u = s.cols, s.rows, 2 * math.pi / s.cols
        swing = 10 + 26 * s.bass                            # how far the rows are pushed aside, in cells
        pad = 40
        long = cols + 2 * pad
        a = [int(92 * sin(x * u * 1.15 + t * 0.9) + 46 * sin(x * u * 2.7 - t * 1.3)) for x in range(long)]
        b = [int(84 * sin(x * u * 0.85 - t * 0.7) + 40 * sin(x * u * 3.6 + t * 0.8)) for x in range(cols + 2 * rows)]
        ring = 70 + 90 * s.bass
        r = [int(ring * sin(d / 255 * 9.0 - t * 2.2)) for d in range(256)]
        lift = self.SPAN // 2 + int(70 * (s.energy - 0.3))
        table, cw, ch = self.table, s.cw, s.ch
        cells = []
        xs = range(0, cols * cw, cw)
        for y in range(rows):
            v = 2 * y * u
            k = pad + int(swing * sin(v * 1.6 + t * 1.1) + 0.4 * swing * sin(v * 3.1 - t * 1.7))
            k = max(0, min(2 * pad, k))
            base = lift + int(88 * sin(v * 1.35 + t * 0.6 + sin(t * 0.5)))
            top = y * ch
            cells += [(x, top, g[0], g[1]) for x, p, q, d in zip(xs, a[k:], b[2 * y:], self.far[y])
                      if (g := table[base + p + q + r[d]])]
        self.cells = cells


class Cover(Form):
    """The album cover written in characters, in its own colours when those
    are asked for; the sound sways its rows and streams out on both sides.
    A row is one strip copied from the whole text, drawn beforehand at
    eight strengths: the louder its note, the stronger it stands."""
    scale = 0.52
    CHARS = " .,:;i1tfLC08@"
    LOUD = 8

    @staticmethod
    def whole_rows(s: Scene) -> None:
        """Cells of a size that goes into the height with next to nothing
        left over: the picture is as large as the cover itself is."""
        ch = min((c for c in range(max(8, s.ch - 4), s.ch + 5, 2)), key=lambda c: (s.h % c + 1.5 * abs(c - s.ch)))
        s.font.setPixelSize(max(6, round(s.font.pixelSize() * ch / s.ch)))
        s.ch, s.cw = ch, ch // 2
        s.cols, s.rows = s.w // s.cw + 1, s.h // s.ch + 1

    def resize(self, s: Scene) -> None:
        self.whole_rows(s)
        self.glyphs = Glyphs(s, "-")
        self.side = max(4, min(s.h // s.ch, s.w // (2 * s.cw)))     # rows of the picture: all there are, as the cover has
        self.top = max(0, s.h - self.side * s.ch) // 2
        self.left = (s.w - 2 * self.side * s.cw) // 2
        self.shift, self.ray = [0.0] * self.side, [0.0] * self.side
        self.rows = []                  # [(x, y, y in the text, strength)]
        self.cover_changed(s)

    def cover_changed(self, s: Scene) -> None:
        """The text and its colours. The full range from empty to dense is used, however dark or pale the cover is."""
        rows, cols = self.side, 2 * self.side
        own = None                      # the colours of the places, row after row
        if s.cover is not None and not s.cover.isNull():
            own = pixels(s.cover, cols, rows)
            # half by its strongest part: a strong red is no dark place
            lights = [0.15 * r + 0.30 * g + 0.05 * b + 0.5 * max(r, g, b) for r, g, b in own]
        else:                           # no cover: a record
            lights = []
            for r in range(rows):
                for c in range(cols):
                    d = math.hypot((c + 0.5) / rows - 1, 2 * (r + 0.5) / rows - 1)
                    lights.append(0 if d > 1 or d < 0.06 else 242 if d < 0.34 else 76 + 56 * math.sin(d * 46))
        flat = sorted(lights)
        many = len(flat)
        low, high = flat[many // 50], flat[-1 - many // 50]
        size, top = max(20, high - low), len(self.CHARS) - 1
        dense, steps = [], [QColor(c).getRgb()[:3] for c in s.colours]
        colours = bytearray(4 * many)
        for i, light in enumerate(lights):
            f = min(1.0, max(0.0, (light - low) / size))
            if size > 20:                               # half by rank: a dark cover is not a dark picture
                f = 0.5 * f + 0.5 * bisect.bisect_left(flat, light) / many
            f = f if s.dark else 1 - f                  # on paper the dark parts are the dense ones
            dense.append(round(f ** 0.85 * top))
            if own is None or not s.own_colours:
                red, green, blue = steps[round((STEPS - 1) * min(1.0, 0.24 + 0.80 * f))]
            else:                                       # its own hue; dark places can be seen, bright ones on paper too
                red, green, blue = own[i] if max(own[i]) else (1, 1, 1)
                k = 255 * (0.40 + 0.60 * f if s.dark else 0.72 - 0.42 * f) / max(red, green, blue)
                red, green, blue = int(red * k), int(green * k), int(blue * k)
            colours[4 * i:4 * i + 4] = blue, green, red, 255
        colours = QImage(bytes(colours), cols, rows, 4 * cols, QImage.Format.Format_RGB32).copy()
        ink = QPixmap(cols * s.cw, rows * s.ch)         # the characters alone, on nothing
        ink.fill(Qt.GlobalColor.transparent)
        letters_of = self._letters(s)
        p = QPainter(ink)
        for i, k in enumerate(dense):
            if k:
                p.drawPixmap(i % cols * s.cw, i // cols * s.ch, letters_of, k * s.cw, 0, s.cw, s.ch)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p.drawImage(ink.rect(), colours)                # every character takes the colour of its place
        p.end()
        self.ink, self.texts = ink, [None] * self.LOUD

    def text(self, loud: int, s: Scene) -> QPixmap:
        """The whole text at one strength, drawn when it is first wanted (all eight at once would hold a frame up)."""
        if self.texts[loud] is None:
            text = self.texts[loud] = QPixmap(self.ink.size())
            text.fill(QColor(s.colours[0]))
            p = QPainter(text)
            p.setOpacity(0.66 + 0.34 * loud / (self.LOUD - 1))
            p.drawPixmap(0, 0, self.ink)
            p.end()
        return self.texts[loud]

    def _letters(self, s: Scene) -> QPixmap:
        """The characters in a row, white on nothing."""
        pix = QPixmap(len(self.CHARS) * s.cw, s.ch)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setFont(s.font)
        p.setPen(Qt.GlobalColor.white)
        for i, c in enumerate(self.CHARS):
            p.drawText(QRect(i * s.cw, 0, s.cw, s.ch), int(Qt.AlignmentFlag.AlignCenter), c)
        p.end()
        return pix

    def step(self, s: Scene, dt: float) -> None:
        rows, cw, ch = self.side, s.cw, s.ch
        heard = spread(s.levels, rows)[::-1]                # low notes at the foot of the picture
        follow = 1 - math.exp(-dt / (0.5 if s.calm else 0.10))
        cells, self.rows = [], []
        dash, right = self.glyphs.x["-"], self.left + 2 * rows * cw
        reach = self.left // cw - 2
        for r in range(rows):
            self.ray[r] += (heard[r] - self.ray[r]) * follow
            loud = self.ray[r]
            push = 0 if s.calm else math.sin(r * 0.55 + s.t * 3.0) * loud * loud * 3.2 * cw * s.bass
            self.shift[r] += (push - self.shift[r]) * follow
            y = self.top + r * ch
            self.rows.append((self.left + round(self.shift[r]), y, r * ch, min(self.LOUD - 1, int(loud * self.LOUD))))
            far = int(loud * reach * 0.92)
            for k in range(far):                            # the row's note, streaming out, fainter with the way
                step = max(1, int((STEPS - 3) * (1 - k / far) * (0.35 + 0.65 * loud))) * ch
                cells.append((right + (k + 1) * cw, y, dash, step))
                cells.append((self.left - (k + 2) * cw, y, dash, step))
        self.cells = cells

    def paint(self, p, s: Scene) -> None:
        super().paint(p, s)
        wide = self.ink.width()
        for x, y, at, loud in self.rows:                    # over the streams: a swaying row covers their beginning
            p.drawPixmap(x, y, self.text(loud, s), 0, at, wide, s.ch)


class Own(Form):
    """A visual of the user's own (ownvisuals.py): its file is looked at once
    a second, so what is saved there shows while it plays. A file that is
    wrong leaves the last good picture and says what is wrong."""
    LOOK_S = 1.0

    def __init__(self, key: str):
        super().__init__()
        self.path = ownvisuals.path_of(key)
        self.stamp = self.picture = self.trouble = self.still = None
        self.news = False               # it was read again: another name, or something is wrong with it
        self.look_at = time.monotonic() + self.LOOK_S
        self.read()

    def read(self) -> bool:
        """Whether there is another picture now."""
        self.stamp, said, again = ownvisuals.stamp(self.path), self.trouble, False
        try:
            spec = ownvisuals.read(self.path)
            self.picture, self.trouble = ownvisuals.Picture(spec), None
            self.still, self.news = None, True
            return True
        except ownvisuals.Wrong as e:
            self.trouble = f"{self.path.name}: {e}"
            if isinstance(e, ownvisuals.Shut) and self.stamp is not None:
                self.stamp, again = 0, True     # it is there, another program has it: tried again at the next look
        except ImportError:
            self.trouble = "Pictures of your own need the parts for the video panel (numpy)."
        self.news = self.news or not again or self.trouble != said      # a file saved with a mistake says so every time
        return False

    def resize(self, s: Scene) -> None:
        self.cells = []
        if self.picture is None:
            self.glyphs = Glyphs(s, " ")
            return
        chars = self.picture.spec["chars"]
        self.glyphs = Glyphs(s, chars)
        np = self.picture.np
        self.at = np.array([self.glyphs.x[c] for c in chars])
        self.picture.resize(s.cols, s.rows)
        if self.still is None:
            self.still = ownvisuals.Still(np, self.lights(np), (s.rows, s.cols))
        else:
            self.still.moved_to(self.lights(np), (s.rows, s.cols))

    def lights(self, np):
        """How bright each character looks in each colour step, 0 to 1, read from the drawn characters."""
        g = self.glyphs
        image = g.pix.toImage().convertToFormat(QImage.Format.Format_RGB32)
        dots = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine() // 4, 4)
        light = (dots[:STEPS * g.h, :, :3].astype(np.float32) / 255) ** 2.2 @ np.array([0.0722, 0.7152, 0.2126], dtype=np.float32)
        return np.array([[light[k * g.h:(k + 1) * g.h, x:x + g.w].mean() for k in range(STEPS)] for x in self.at.tolist()],
                        dtype=np.float32) ** (1 / 2.2)

    def step(self, s: Scene, dt: float) -> None:
        if time.monotonic() >= self.look_at:            # (a paused picture's own time goes slower)
            self.look_at = time.monotonic() + self.LOOK_S
            if ownvisuals.stamp(self.path) != self.stamp:
                if self.read():                 # (a mistake leaves the last good one as it is)
                    self.resize(s)
        if self.picture is None:
            return
        np, chars = self.picture.np, self.picture.spec["chars"]
        try:
            value, colour = self.picture.step(dt, s.t, s.bass, s.energy, s.pulse, s.levels, s.wave)
        except Exception as e:          # a formula nobody thought of must not stop the page
            log.warning("%s: %r", self.path.name, e)
            self.picture, self.cells, self.trouble = None, [], f"{self.path.name}: it cannot be worked out"
            self.news = True
            return
        k, step = self.still.keep(np.rint(value * (len(chars) - 1)).astype(int),
                                  3 + np.rint(colour * (STEPS - 4)).astype(int), dt)
        row, col = np.nonzero(k > 0) if chars[0] == " " else np.nonzero(k >= 0)
        self.cells = list(zip((col * s.cw).tolist(), (row * s.ch).tolist(), self.at[k[row, col]].tolist(),
                              (step[row, col] * s.ch).tolist()))


def open_folder(path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


FORMS = [
    ("bars", "bars", "every note's strength, low to high"),
    ("mirror", "mirror", "the same, opened from the middle"),
    ("wave", "wave", "the sound itself, as a line"),
    ("ridges", "ridges", "the last seconds as a mountain range"),
    ("tunnel", "tunnel", "the sound flying towards you"),
    ("rain", "rain", "the song's own words falling"),
    ("field", "field", "a slow landscape that the bass bends"),
    ("cover", "cover", "the album cover written in characters"),
]
CLASSES = {"bars": Bars, "mirror": Mirror, "wave": Wave, "ridges": Ridges, "tunnel": Tunnel, "rain": Rain,
           "field": Field, "cover": Cover}


# ---------- the words over the picture ----------

class Panel(QWidget):
    """The words along the bottom: the song, the bar with its times, the
    controls, and what the picture is. Laid out by hand like the bar of the
    main window: what does not fit is left out in a fixed order (full
    screen, colours, lyrics, the cover), never cut."""
    MARGIN, GAP = 20, 12

    def __init__(self, stage):
        super().__init__(stage)
        self.setObjectName("stage-words")
        self.background = QColor("#000000")
        self.song = {"title": "Nothing playing", "sub": ""}
        self.note_text = ""
        self.liked = None                   # True / False, or None: no heart
        self.picture = None
        self.cover = QLabel(self)
        self.cover.setScaledContents(True)
        self.title, self.sub, self.note = QLabel(self), QLabel(self), QLabel(self)
        for label, name in ((self.title, "np-title"), (self.sub, "np-sub"), (self.note, "stage-note")):
            label.setObjectName(name)
            label.setTextFormat(Qt.TextFormat.PlainText)
        self.heart = Heart(self)
        self.pos, self.dur = QLabel("0:00", self), QLabel("0:00", self)
        self.pos.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.dur.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for label in (self.pos, self.dur):
            label.setObjectName("np-time")
        self.bar = Bar(self)
        self.bar.setAccessibleName("position in the song")
        self.words = {}
        for key, text, texts, tip in (
                ("prev_track", "previous", (), "the song before"), ("toggle_play", "pause", ("play", "pause"), ""),
                ("next_track", "next", (), "the next song"),
                ("form_back", "<", (), "the picture before (Up)"),
                ("form", FORMS[0][1], [name for _, name, _ in FORMS], "choose a picture"),
                ("form_on", ">", (), "the next picture (Down)"),
                ("lyrics", "lyrics", (), "the lyrics, over the picture"),
                ("colours", "colours", (), "colours from the album cover, or the theme's"),
                ("full", "full screen", ("full screen", "window"), "the whole screen, and back"),
                ("back", "back", (), "back to the app (Esc)")):
            w = Word(text, key, self, texts)
            w.setToolTip(tip)
            w.setAccessibleName(tip or text)
            self.words[key] = w
            w.ensurePolished()          # else it keeps the colours of the first stylesheet after the next one
        self.words["toggle_play"].setProperty("main", "true")
        self.words["form"].setProperty("main", "true")

    def paintEvent(self, event) -> None:
        """The picture sinks into the background under the words, so they can be read over anything."""
        fade = QLinearGradient(0, 0, 0, self.height())
        colour = QColor(self.background)
        for at, alpha in ((0.0, 0), (0.30, 190), (0.48, 236), (1.0, 250)):
            colour.setAlpha(alpha)
            fade.setColorAt(at, colour)
        QPainter(self).fillRect(self.rect(), fade)

    def needed(self) -> int:
        """The height that holds the words and a soft beginning over them."""
        lh = self.title.fontMetrics().height()
        return 4 * lh + 90 + (0 if self.in_one_row() else self.words["back"].sizeHint().height() + 6)

    def sizes(self) -> tuple:
        """({word: its width}, the height of a word)"""
        size = {k: w.sizeHint() for k, w in self.words.items()}
        return {k: v.width() for k, v in size.items()}, size["back"].height()

    CONTROLS, FORM, OTHERS = ("prev_track", "toggle_play", "next_track"), ("form_back", "form", "form_on"), \
        ("lyrics", "colours", "full", "back")

    @staticmethod
    def across(wide: dict, names) -> int:
        return sum(wide[k] for k in names) + 4 * (len(names) - 1)

    def in_one_row(self) -> bool:
        """Whether the controls fit in the middle, between the song and the words on the right."""
        wide, _ = self.sizes()
        side = self.width() / 2 - self.across(wide, self.CONTROLS) / 2 - self.MARGIN - self.GAP
        return side >= max(self.across(wide, self.OTHERS), self.across(wide, self.FORM), 210)

    def relayout(self) -> None:
        W, H, GAP = self.width(), self.height(), self.GAP
        M = self.MARGIN if W >= 700 else 12
        fm = self.title.fontMetrics()
        lh = max(fm.height(), self.sub.fontMetrics().height())
        wide, wh = self.sizes()
        one_row = self.in_one_row()
        others = list(self.OTHERS)
        shown = set()

        def place(w, x, y, width, height) -> None:
            w.setGeometry(int(x), int(y), int(max(1, width)), int(max(1, height)))
            shown.add(w)

        def row(names, x, y) -> None:
            for k in names:
                place(self.words[k], x, y, wide[k], wh)
                x += wide[k] + 4

        pitch = max(lh + 4, wh)                     # from the first line to the second: words never touch
        side = lh + pitch                           # the song's two lines, and the cover beside them
        y = H - 14 - side - (0 if one_row else wh + 6)
        line = y - 20                               # the middle of the bar, which is a high target around a thin line
        bar_h = self.bar.height()
        time_w = fm.horizontalAdvance("00:00") + 4
        place(self.pos, M, line - lh / 2, time_w, lh)
        place(self.dur, W - M - time_w, line - lh / 2, time_w, lh)
        place(self.bar, M + time_w + 8, line - bar_h / 2, W - 2 * (M + time_w + 8), bar_h)
        if self.note_text:
            place(self.note, M, line - bar_h / 2 - lh - 2, W - 2 * M, lh)
            self.note.setText(fm.elidedText(self.note_text, Qt.TextElideMode.ElideRight, W - 2 * M))
            self.note.setToolTip(tip_text(self.note_text))
        edge = W - M + 8                            # a word has 8 pixels of its own beside its letters
        if one_row:
            middle = W / 2 - self.across(wide, self.CONTROLS) / 2
            row(self.CONTROLS, middle, y + (side - wh) / 2)
            row(self.FORM, edge - self.across(wide, self.FORM), y + (lh - wh) / 2)
            row(others, edge - self.across(wide, others), y + pitch + (lh - wh) / 2)
            end = middle - GAP
        else:                                       # narrow: the controls get a row of their own
            low = H - 10 - wh
            for name in ("full", "colours", "lyrics"):
                if self.across(wide, self.CONTROLS) + GAP + self.across(wide, others) > W - 2 * M + 16:
                    others.remove(name)
            row(self.CONTROLS, M - 8, low)
            row(others, edge - self.across(wide, others), low)
            row(self.FORM, edge - self.across(wide, self.FORM), y + (lh - wh) / 2)
            end = edge - self.across(wide, self.FORM) - GAP
        x = M
        if self.picture is not None and end - x - side - GAP >= 110:
            place(self.cover, x, y, side, side)
            x += side + GAP
        for label, key, top in ((self.title, "title", y), (self.sub, "sub", y + pitch)):
            heart = self.heart.room() if key == "title" and self.liked is not None else 0
            full, fl = self.song[key], label.fontMetrics()
            text = fl.elidedText(full, Qt.TextElideMode.ElideRight, int(end - x) - 2 - heart)
            label.setText(text)
            label.setToolTip(tip_text(full) if text != full else "")
            place(label, x, top, min(end - x - heart, fl.horizontalAdvance(text) + 2) if heart else end - x, lh)
            if heart:                               # right after the name, as in the bar; a long name gives way to it
                high = max(TARGET, lh)
                place(self.heart, x + label.width(), top - (high - lh) / 2, heart, high)
        for w in self.children():
            if isinstance(w, QWidget):
                w.setVisible(w in shown)


class Stage(QWidget):
    """The picture and the words over it. It shows and hides nothing but
    its own words: closed() says the user wants to go back, action() passes
    on what the keys and the controls ask for."""
    action = Signal(str)                # a keymap action: toggle_play, next_track, volume_up ...
    seek_to = Signal(float)             # 0..1
    closed = Signal()
    form_changed = Signal(str)          # the key of the form now shown
    fullscreen_clicked = Signal()
    larger_clicked = Signal()           # a click on the small one
    words_changed = Signal(bool)        # the user switched the lyric line on or off
    cover_colours_changed = Signal(bool)    # the user switched between the cover's colours and the theme's

    def __init__(self, keymap: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("stage")
        self.keymap = keymap
        self.small = False                      # beside the list: the picture alone, its words stand under it (window)
        self.feed = SpectrumFeed(self)          # may be replaced by anything with the same methods
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.scene = Scene()
        self.own = []                           # the user's own (ownvisuals.forms), read when they are needed
        self.form = FORMS[0][0]
        self.picture = CLASSES[self.form]()
        self.ratio = 0.0
        self.pid, self.running = None, False
        self.paused, self.position, self.duration, self.position_at = True, 0.0, 0.0, 0.0
        self.words_on, self.from_cover = True, False
        self.next_line = ""
        self.base = {"background": "#15171c", "foreground": "#d7dbe2", "accent_fill": "#e2a64a",
                     "muted": "#9a9da3", "dark": True}
        self.accent = self.base["accent_fill"]
        self.cover = None
        self.hearing = 0.0                      # 0: moving by itself, 1: moving with the sound
        self.last = time.monotonic()
        self.old, self.old_until = None, 0.0    # the picture before, melting away
        self.lyrics = StageLyrics(self)         # the lines over the picture; the window feeds it like its other panels
        self.lyrics.hide()

        self.menu = None
        self.pointer = None                     # where the mouse was: a move is only one when it moved
        self.notches = Notches()
        self.step_ms = 0.0
        self.cost, self.heavy = 0.0, False      # what a frame takes lately, in ms (a big screen, a slow PC)
        self.silent_s = 0.0                     # how long a song has played without any sound
        self.said = self.why = ""               # the quiet line: a passing word, or why nothing is heard
        self.said_timer = QTimer(self)
        self.said_timer.setSingleShot(True)
        self.said_timer.timeout.connect(self.said_enough)
        self.written = None                     # the font it was laid out for
        self.relaid = QTimer(self)              # another text size: laid out anew once every word has it
        self.relaid.setSingleShot(True)
        self.relaid.timeout.connect(self.new_font)
        self.greeted = self.asleep = False
        self.toast = QLabel(self)               # a passing word while the words along the bottom are away
        self.toast.setObjectName("stage-toast")
        self.toast.setTextFormat(Qt.TextFormat.PlainText)
        self.toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.toast.hide()

        self.panel = Panel(self)
        self.veil = QGraphicsOpacityEffect(self.panel)
        self.veil.setEnabled(False)
        self.panel.setGraphicsEffect(self.veil)
        self.fading = None                      # when the words began to go, or None
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.rest)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        w = self.panel.words
        for name in Panel.CONTROLS:
            w[name].clicked.connect(lambda _=False, a=name: self.action.emit(a))
        self.panel.heart.clicked.connect(lambda: self.action.emit("like_playing"))
        w["form_back"].clicked.connect(lambda _=False: self.next_form(-1))
        w["form_on"].clicked.connect(lambda _=False: self.next_form(1))
        w["form"].clicked.connect(lambda _=False: self.open_menu())
        w["lyrics"].clicked.connect(lambda _=False: self.toggle_words())
        w["colours"].clicked.connect(lambda _=False: self.toggle_colours())
        w["full"].clicked.connect(lambda _=False: self.fullscreen_clicked.emit())
        w["back"].clicked.connect(lambda _=False: self.closed.emit())
        self.panel.bar.seek.connect(self.seek_to)
        self.panel.bar.tip_for = lambda f: fmt_ms(f * self.duration) if self.duration else ""
        self.panel.bar.wheel.connect(lambda n: self.action.emit("seek_forward" if n > 0 else "seek_back"))
        for child in (self.panel, *self.panel.findChildren(QWidget)):
            child.setMouseTracking(True)
            child.installEventFilter(self)      # a move over the words is a move too
        self.name_form()
        self.recolour()

    # ---------- what the window tells it ----------

    def set_colours(self, c) -> None:
        """The theme's colours (theme.Colours)."""
        self.base = {k: getattr(c, k) for k in ("background", "foreground", "accent_fill", "muted", "dark")}
        self.recolour()

    def set_song(self, track) -> None:
        """The playing song as the daemon's state has it, or None. Call it
        again when only its like changed: the heart follows."""
        t = track or {}
        liked = like_state(t)
        if liked is not self.panel.liked:
            self.panel.liked = liked
            self.panel.heart.set_liked(liked)
            set_tip(self.panel.heart, "liked: a click takes it back" if liked else "like this song")
            self.panel.relayout()
        names = [(a.get("name") if isinstance(a, dict) else str(a)) or "" for a in t.get("artists") or []]
        names = ", ".join(" ".join(n.split()) for n in names if n.strip())      # one line, whatever is in a name
        title = " ".join((t.get("name") or "").split())
        song = {"title": title or "Nothing playing", "sub": names}
        if song == self.panel.song:
            return
        self.panel.song = song
        self.panel.relayout()
        if self.scene.title and title and not self.small and self.isVisible():
            self.say(f"{title}   {names}")      # another song: its name, for a moment
        self.scene.title, self.scene.artists = title, names
        self.picture.words_changed(self.scene)

    def set_cover(self, pixmap) -> None:
        """The album cover (a QPixmap), or None."""
        self.cover = pixmap if pixmap is not None and not pixmap.isNull() else None
        self.scene.cover = self.cover
        self.panel.picture = self.cover
        self.panel.cover.setPixmap(self.cover if self.cover is not None else QPixmap())
        self.panel.relayout()
        if self.from_cover:
            self.recolour()                     # makes the picture anew, with the cover
        elif self.form == "cover":
            self.melt()
            self.picture.cover_changed(self.scene)

    def set_state(self, paused: bool, position_ms, duration_ms) -> None:
        self.paused = bool(paused)
        self.position, self.duration = float(position_ms or 0), float(duration_ms or 0)
        self.position_at = time.monotonic()
        self.panel.bar.set_scale(int(self.duration / 1000))         # a screen reader hears seconds
        word = "play" if self.paused else "pause"
        play = self.panel.words["toggle_play"]
        if play.text() != word:
            play.setText(word)
            play.setAccessibleName(word)
        self.show_position()
        self.pace()

    def set_lyric(self, line: str, next_line: str = "") -> None:
        """The line being sung, and the one after it."""
        line, next_line = " ".join((line or "").split()), " ".join((next_line or "").split())
        if (line, next_line) != (self.scene.lyric, self.next_line):
            self.scene.lyric, self.next_line = line, next_line
            self.picture.words_changed(self.scene)

    def say(self, text: str) -> None:
        """A few words in the quiet line for two seconds: what a key changed
        that nothing here shows (the bar and the status band are away)."""
        self.said = " ".join(text.split())
        self.said_timer.start(SAID_MS)
        self.show_note()

    def said_enough(self) -> None:
        self.said = ""
        self.show_note()

    def show_note(self) -> None:
        note = self.said or getattr(self.picture, "trouble", None) or self.why
        if note != self.panel.note_text:
            self.panel.note_text = note
            self.panel.relayout()
        self.show_toast()

    def show_toast(self) -> None:
        """What was said, at the foot of the picture, unless the words are there to say it."""
        on = bool(self.said) and not self.small and not self.panel.isVisible()
        if on and (self.toast.text() != self.said or not self.toast.isVisible()):
            self.toast.setText(self.said)
            self.toast.adjustSize()
            self.place_toast()
            self.toast.raise_()
        self.toast.setVisible(on)

    def place_toast(self) -> None:
        self.toast.move((self.width() - self.toast.width()) // 2, self.height() - self.toast.height() - 24)

    def start(self, pid) -> None:
        """Move with this process' sound (0 or None: move by itself). Call
        it again with the new pid when the player was restarted."""
        self.pid, self.running = pid, True
        if self.isVisible() and not self.asleep:
            self.feed.start(pid)
        self.last = time.monotonic()
        self.pace()

    def stop(self) -> None:
        self.running = False
        self.feed.stop()
        self.timer.stop()

    def set_form(self, key: str) -> None:
        """A form by its key (an unknown one: the first)."""
        if key not in CLASSES and not (str(key).startswith(ownvisuals.PREFIX) and self.find_own(key)):
            key = FORMS[0][0]
        if key != self.form:
            self.melt()
            self.form = key
            self.picture = CLASSES[key]() if key in CLASSES else Own(key)
            self.refit()
            self.name_form()
            self.form_changed.emit(key)

    def next_form(self, delta: int = 1) -> None:
        self.find_own(self.form)
        order = [key for key, _, _ in FORMS + self.own]
        at = order.index(self.form) if self.form in order else 0        # (its file is gone)
        self.set_form(order[(at + delta) % len(order)])

    def find_own(self, key: str) -> bool:
        """The user's own, read again; whether this one is there."""
        self.own = ownvisuals.forms()
        return any(k == key for k, _, _ in self.own)

    def make_own(self) -> None:
        """A new file to start from, shown at once, and its folder."""
        try:
            key = ownvisuals.make()
        except OSError as e:
            log.warning("own visual: %s", e)
            self.say(str(e) if isinstance(e, ownvisuals.Full) else "The file could not be written.")
            return
        self.set_form(key)
        self.say(f"{ownvisuals.path_of(key).name}: change it in any editor and save")
        open_folder(ownvisuals.FOLDER)

    def set_words(self, on: bool) -> None:
        """The lyric line over the picture."""
        self.words_on = bool(on)
        self.panel.words["lyrics"].set_on(self.words_on)
        self.place_lyrics()

    def set_from_cover(self, on: bool) -> None:
        """Colours from the cover (a cover without colour: the theme's accent)."""
        if bool(on) != self.from_cover:
            self.from_cover = bool(on)
            self.recolour()

    def set_full(self, on: bool) -> None:
        """Whether the window fills the screen now (the word for it changes)."""
        self.panel.words["full"].setText("window" if on else "full screen")

    def toggle_words(self) -> None:
        self.set_words(not self.words_on)
        self.words_changed.emit(self.words_on)

    def toggle_colours(self) -> None:
        self.set_from_cover(not self.from_cover)
        self.cover_colours_changed.emit(self.from_cover)

    # ---------- looks ----------

    def recolour(self) -> None:
        """Everything in the colours of the theme or the cover."""
        self.melt()
        bg, fg = self.base["background"], self.base["foreground"]
        found = cover_colours(self.cover, bg) if self.from_cover else []
        colours = found or [readable(self.base["accent_fill"], (bg,), 3.0)]
        self.accent = readable(colours[0], (bg,), 4.5)
        muted, strong = self.base["muted"], fg
        self.scene.colours = ramp(bg, fg, colours)
        self.scene.dark, self.scene.own_colours = bool(self.base["dark"]), bool(found)
        self.panel.background = QColor(bg)
        self.panel.bar.set_colours(self.accent, mix(bg, fg, 0.28))
        self.panel.setStyleSheet(f"""
            QWidget {{ background: transparent; }}
            QLabel {{ color: {muted}; }}
            QLabel#np-title {{ color: {strong}; font-weight: bold; }}
            QLabel#stage-note {{ color: {strong}; }}
            QLabel#np-heart:hover {{ color: {strong}; }}
            QLabel#np-heart[on="true"] {{ color: {self.accent}; }}
            QPushButton#word {{ border: none; background: transparent; color: {muted}; padding: 2px 8px; }}
            QPushButton#word:hover {{ color: {strong}; }}
            QPushButton#word[main="true"] {{ color: {strong}; font-weight: bold; }}
            QPushButton#word[on="true"] {{ color: {self.accent}; font-weight: bold; }}
            QPushButton#word[glow="true"], QPushButton#word:pressed {{ color: {self.accent}; }}
            QToolTip {{ background: {mix(bg, fg, 0.10)}; color: {strong}; border: none; padding: 4px; }}""")
        self.toast.setStyleSheet(f"color: {strong}; background: {bg}; padding: 6px 14px;")
        self.panel.words["lyrics"].set_on(self.words_on)
        self.panel.words["colours"].set_on(self.from_cover)
        self.lyrics.set_colours(self.accent, strong, muted, bg)
        self.refit()

    def melt(self) -> None:
        """Keep the picture as it is now, to fade over the one that comes."""
        if self.scene.w > 1 and self.isVisible():
            pix = QPixmap(self.scene.w, self.scene.h)
            p = QPainter(pix)
            self.draw(p, whole=False)
            p.end()
            self.old, self.old_until = pix, time.monotonic() + DISSOLVE_S

    def form_name(self) -> str:
        return next((n for k, n, _a in FORMS + self.own if k == self.form), "your own")

    def form_names(self) -> list:
        """All of them, for a word that shows one after the other (one of
        the user's own with a long name does not make it wider for all)."""
        return [n for _, n, _ in FORMS + self.own if len(n) <= 14]

    def name_form(self) -> None:
        name, about = next(((n, a) for k, n, a in FORMS + self.own if k == self.form), ("your own", "the file is gone"))
        word = self.panel.words["form"]
        word.setText(name.replace("&", "&&"))
        word.setToolTip(tip_text(f"{about} (a click or Enter: all pictures)"))
        word.setAccessibleName(f"picture: {name}, {about}")
        self.setAccessibleName(f"Visuals: {name}")
        self.setAccessibleDescription(about)
        self.panel.relayout()

    def refit(self) -> None:
        """Everything that depends on the size, the form or the colours."""
        ratio = self.devicePixelRatioF()
        w, h = max(16, round(self.width() * ratio)), max(16, round(self.height() * ratio))    # a form needs some cells
        self.ratio = ratio
        self.cost, self.heavy = 0.0, False
        s = self.scene
        s.fit(w, h, self.picture.scale, self.font())
        s.calm = reduced_motion()
        self.picture.resize(s)
        self.picture.step(s, 0.0)
        self.place_lyrics()
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.old = None
        self.place_panel()
        self.refit()
        self.place_toast()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self.relaid.start(0)

    def new_font(self) -> None:
        """The text size or the font was changed: the words need another place, the picture other letters."""
        now = (self.font().family(), self.panel.title.font().family(), self.panel.title.fontMetrics().height(),
               self.panel.words["back"].sizeHint().height())
        if now != self.written:
            self.written = now
            self.place_panel()
            self.refit()

    def place_panel(self) -> None:
        self.panel.resize(self.width(), self.panel.height())        # how high it must be depends on the width
        high = min(self.height(), self.panel.needed())
        self.panel.setGeometry(0, self.height() - high, self.width(), high)
        self.panel.relayout()

    def place_lyrics(self) -> None:
        """The lines stand over the middle of the picture."""
        self.lyrics.setVisible(self.words_on and not self.small)
        self.lyrics.setGeometry(self.rect())
        self.lyrics.lower()                     # (under the words)

    def draw(self, p, whole: bool = True) -> None:
        """One frame, in the screen's own pixels. whole: with the picture before it and the lyric line."""
        s = self.scene
        p.fillRect(0, 0, s.w, s.h, QColor(s.colours[0]))
        self.picture.paint(p, s)
        if not whole:
            return
        if self.old is not None:
            left = (self.old_until - time.monotonic()) / DISSOLVE_S
            if left > 0:
                p.setOpacity(left)
                p.drawPixmap(QRect(0, 0, s.w, s.h), self.old)
                p.setOpacity(1.0)
            else:
                self.old = None

    def paintEvent(self, event) -> None:
        began = time.perf_counter()
        p = QPainter(self)
        try:
            ratio = p.device().devicePixelRatioF()
            if ratio != 1.0:
                p.scale(1 / ratio, 1 / ratio)
            self.draw(p)
        finally:
            p.end()                     # a painter left open by an error would take the app with it
        self.cost += 0.05 * ((time.perf_counter() - began) * 1000 + self.step_ms - self.cost)

    # ---------- the clock ----------

    def pace(self) -> None:
        """How often to draw: 60 times a second while there is sound to
        follow (30 where this PC cannot keep that up), 30 when it moves by
        itself, 10 when paused and settled; not at all while it cannot be
        seen."""
        if not self.running or not self.isVisible():
            self.timer.stop()
            return
        if self.asleep:
            every = 400                         # minimised: a glance now and then
        elif self.old is not None or self.fading is not None:
            every = 16
        elif self.hearing > 0.02 or self.feed.active():
            self.heavy = self.cost > (LIGHT_MS if self.heavy else HEAVY_MS)
            every = 33 if self.scene.calm or self.heavy else 16
        else:
            every = 100 if self.paused else 33
        if self.timer.interval() != every or not self.timer.isActive():
            self.timer.start(every)

    def tick(self) -> None:
        now = time.monotonic()
        dt, self.last = min(0.12, now - self.last), now
        if self.window().isMinimized():         # nobody looks: no listening, no drawing, a glance now and then
            if not self.asleep:
                self.asleep = True
                self.feed.stop()
                self.pace()
            return
        if self.asleep:
            self.asleep = False
            self.feed.start(self.pid)
        began = time.perf_counter()
        self.advance(dt)
        self.step_ms = (time.perf_counter() - began) * 1000
        if self.fading is not None:
            gone = (now - self.fading) / FADE_S
            if gone >= 1:
                self.hide_words()
            else:
                self.veil.setOpacity(1 - gone)
        if self.panel.isVisible():
            self.show_position()
        self.pace()
        self.update()

    def advance(self, dt: float) -> None:
        """The picture moved on by dt seconds."""
        s = self.scene
        if self.devicePixelRatioF() != self.ratio:
            self.refit()                        # moved to a screen with another scale
        s.calm = reduced_motion()               # it may be switched while the picture runs
        active = self.feed.active()
        self.hearing += ((1.0 if active else 0.0) - self.hearing) * (1 - math.exp(-dt / 0.35))
        if self.hearing < 0.01 and not active:
            self.hearing = 0.0
        s.t += dt * (0.4 if s.calm else 1.0)
        heard = self.feed.levels()
        by_itself = 1.0 - self.hearing
        if by_itself > 0.01:                    # slow swells of its own, giving way to the sound
            rest = by_itself * (0.55 if self.paused else 1.0)
            t, sin, last = s.t, math.sin, max(1, len(heard) - 1)
            heard = [a * self.hearing + rest * (0.30 + 0.11 * sin(t * 0.8 + 5 * i / last)
                                                + 0.08 * sin(9 * i / last - t * 0.55) - 0.10 * i / last)
                     for i, a in enumerate(heard)]
        if s.calm and len(s.levels) == len(heard):      # no sudden changes: a slow average of the sound
            k = 1 - math.exp(-dt / 0.5)
            heard = [a + (b - a) * k for a, b in zip(s.levels, heard)]
        s.levels = heard
        s.bass += (sum(heard[:10]) / 10 - s.bass) * (1 - math.exp(-dt / 0.09))
        s.energy += (sum(heard) / max(1, len(heard)) - s.energy) * (1 - math.exp(-dt / 0.6))
        s.pulse = 0.0 if s.calm else self.feed.pulse() * self.hearing
        s.wave = self.feed.wave() if active and not s.calm else []
        self.silent_s = 0.0 if self.paused or active else self.silent_s + dt
        why, self.why = self.why, self.feed.why() if self.silent_s > NOTE_S else ""
        if self.why and not why and not self.panel.isVisible():
            self.say(self.why)
        elif why and not self.why and self.said == why:
            self.said_enough()
        self.show_note()
        self.picture.step(s, dt * (1 - 0.6 * by_itself) if self.paused else dt)     # a paused song: the picture drifts
        if getattr(self.picture, "news", False):
            self.picture.news = False
            self.find_own(self.form)
            self.name_form()
            if self.picture.trouble:            # who writes the file has the hands elsewhere: the words come by themselves
                self.show_note()
                self.wake(FIRST_HIDE_MS)

    def show_position(self) -> None:
        at = self.position
        if not self.paused:
            at += (time.monotonic() - self.position_at) * 1000
        at = min(at, self.duration) if self.duration else at
        panel = self.panel
        for label, text in ((panel.pos, fmt_ms(at)), (panel.dur, fmt_ms(self.duration))):
            if label.text() != text:
                label.setText(text)
        if not panel.bar.dragging:              # the hand on the bar wins
            panel.bar.set_fraction(at / self.duration if self.duration else 0.0)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.last = time.monotonic()
        self.new_font()                         # the text size may be another one since it was seen last
        if not self.small:
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        if self.running:
            self.feed.start(self.pid)           # it does not listen while it cannot be seen
        self.point()
        if not self.greeted and not self.small:
            self.greeted = True
            self.say("the controls are at the bottom edge, Esc goes back")
        self.pace()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.timer.stop()
        self.hide_timer.stop()
        self.feed.stop()
        self.hearing = self.silent_s = 0.0
        self.said_timer.stop()
        self.said = self.why = ""
        self.show_note()
        self.old, self.asleep = None, False

    # ---------- the words come and go ----------

    def wake(self, ms: int = HIDE_MS) -> None:
        """The words and the pointer, at once; they go again after a rest."""
        if self.small:
            return
        self.fading = None
        self.veil.setEnabled(False)
        if not self.panel.isVisible():
            self.show_position()
            self.panel.show()
            self.show_toast()
        self.unsetCursor()
        self.hide_timer.start(max(ms, self.hide_timer.remainingTime()))

    def point(self) -> None:
        """The pointer over the picture: it shows, and the words go."""
        if self.small:
            return
        self.unsetCursor()
        self.hide_timer.start(HIDE_MS)
        if self.panel.isVisible() and self.fading is None:
            self.rest()

    def reach(self) -> int:
        """How far up from the bottom edge the pointer calls the words."""
        return max(self.panel.height(), round(self.height() * 0.2))

    def set_small(self, on: bool, tip: str = "") -> None:
        """In the panel beside the list, or over the whole window."""
        self.small = on
        self.hide_timer.stop()
        self.fading = None
        self.panel.hide()
        self.veil.setEnabled(False)
        self.unsetCursor()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus if on else Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if on else Qt.CursorShape.ArrowCursor)
        self.setToolTip(tip)
        self.refit()
        self.point()

    def rest(self) -> None:
        """The mouse has rested, or left them: the words fade, unless a hand is on them."""
        if not self.panel.isVisible():
            self.setCursor(Qt.CursorShape.BlankCursor)
            return
        on_them = any(w.underMouse() for w in (*self.panel.words.values(), self.panel.heart, self.panel.bar))
        if on_them or self.panel.bar.dragging or self.menu is not None:
            self.hide_timer.start(HIDE_MS)
        elif not self.timer.isActive():
            self.hide_words()                   # nothing moves: nothing to fade over
        else:
            self.fading = time.monotonic()
            self.veil.setOpacity(0.999)
            self.veil.setEnabled(True)
            self.pace()

    def hide_words(self) -> None:
        self.fading = None
        self.panel.hide()
        self.veil.setEnabled(False)
        if not self.hide_timer.isActive():      # (else the pointer still moves over the picture)
            self.setCursor(Qt.CursorShape.BlankCursor)

    def eventFilter(self, watched, event) -> bool:
        if event.type() in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress):
            self.moved(event)
        return False

    def moved(self, event) -> None:
        """Down at the bottom edge the words come, elsewhere the pointer
        alone. (Qt also reports a move when the words go away under a resting
        mouse: only a real one counts.)"""
        at = event.globalPosition().toPoint()
        before, self.pointer = self.pointer, at
        if before is None or (at - before).manhattanLength() > 1 or event.type() != QEvent.Type.MouseMove:
            low = self.mapFromGlobal(at).y() >= self.height() - self.reach()
            self.wake() if low or self.panel.bar.dragging else self.point()

    def mouseMoveEvent(self, event) -> None:
        self.moved(event)

    def mousePressEvent(self, event) -> None:
        if self.small:
            if event.button() == Qt.MouseButton.LeftButton:
                self.larger_clicked.emit()
            return
        self.moved(event)
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.small:
            self.fullscreen_clicked.emit()

    def wheelEvent(self, event) -> None:
        """The volume, over the controls only: whoever scrolls past a picture
        does not mean the sound. (The mini-player's picture: the window.)"""
        if self.small or not self.panel.isVisible() or event.position().y() < self.height() - self.reach():
            event.ignore()
            return
        notches = self.notches.add(event)
        for _ in range(min(5, abs(notches))):
            self.action.emit("volume_up" if notches > 0 else "volume_down")
        event.accept()

    def contextMenuEvent(self, event) -> None:
        self.open_menu(event.globalPos())

    def open_menu(self, at=None) -> None:
        """Everything the words do, for the keyboard, and all the pictures at a glance."""
        self.wake()
        if self.menu is not None:
            return
        menu = keys.Menu(self)                  # both hands walk it
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.find_own(self.form)
        for key, name, about in FORMS + self.own:
            if self.own and key == self.own[0][0]:
                menu.addSeparator()
            entry = menu.addAction(f"{name}\t{about}", lambda k=key: self.set_form(k))
            if key == self.form:
                font = QFont(self.font())
                font.setBold(True)
                entry.setFont(font)
                menu.setActiveAction(entry)
        menu.addSeparator()
        menu.addAction("make one of your own...\ta small text file to change", self.make_own)
        if self.own:
            menu.addAction("the folder of your own", lambda: open_folder(ownvisuals.FOLDER))
        menu.addSeparator()
        if not self.small:
            menu.addAction("hide the lyrics" if self.words_on else "show the lyrics", self.toggle_words)
        menu.addAction("the theme's colours" if self.from_cover else "colours from the cover", self.toggle_colours)
        if self.small:
            menu.addAction("larger, over the whole window", self.larger_clicked.emit)
        else:
            menu.addAction(self.panel.words["full"].text(), self.fullscreen_clicked.emit)
            menu.addAction("back to the app", self.closed.emit)
        self.menu = menu
        menu.destroyed.connect(self.menu_gone)
        if at is None:                              # over the form's name, its foot on the words
            size, word = menu.sizeHint(), self.panel.words["form"]
            corner = word.mapToGlobal(QPoint(word.width(), 0))
            at = QPoint(max(self.mapToGlobal(QPoint(0, 0)).x(), corner.x() - size.width()), corner.y() - size.height())
        menu.popup(at)

    def menu_gone(self) -> None:
        self.menu = None

    # ---------- keys ----------

    def focusNextPrevChild(self, forward: bool) -> bool:
        return False                                # Tab is a key of the keymap here, not a walk through the words

    def keyPressEvent(self, event) -> None:
        """Up and down change the picture, back goes back, open and the
        item menu's key show the visuals' own menu; the rest is passed on. A key held
        down does one thing once (only the volume and seeking repeat): play
        and pause would alternate, and pictures would flicker past."""
        action = keys.action_for(self.keymap, keys.key_name(event))
        if event.isAutoRepeat() and action not in HELD:
            return
        if action is None:
            super().keyPressEvent(event)
        elif action in ("up", "down"):
            self.next_form(-1 if action == "up" else 1)
            self.say(self.form_name())
        elif action == "back":
            self.closed.emit()
        elif action in ("open", "item_menu"):
            self.open_menu()
        else:
            self.action.emit(action)
