"""The lyrics as the song sings them: the line it is on upright, bold and in
the accent colour, the lines around it leaning and quieter with the
distance. A change of line slides them, and the line that becomes current
straightens on its way (one slant, no italic font under it).

The panel follows the song. The wheel or the keys read ahead or back: the
middle line then is the one Enter plays from, the sung one keeps the accent,
and 4 seconds after the last step the panel goes back to the song (not while
it is paused: nobody is sung after then). A click on a line plays from it.
Lyrics without times are a plain text to scroll; nothing in them is current.

A slide draws 60 pictures a second beside the lists, so nothing is worked
out while painting that was known before: fonts, where the text breaks, how
high it is, every line as a finished picture and the darkened cover are kept
until the size, the font, the colours or the song change.
"""

import math
import time
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QAccessible, QColor, QFont, QFontInfo, QFontMetrics, QImage, QPainter, QPixmap, QTextLayout,
                           QTextOption)
from PySide6.QtWidgets import QSizePolicy, QWidget

from .speech import say
from .theme import contrast, readable

NOTCH = 120             # one step of a common mouse wheel, in Qt's units
SLANT = 0.18            # how far a line that is not current leans
READ = 4.5              # the contrast every line keeps, however far it is from the middle


def still() -> bool:
    """True when Windows' "Animation effects" are off: lines then jump."""
    try:
        from .motion import reduced_motion
        return bool(reduced_motion())
    except (ImportError, AttributeError):
        pass
    try:
        import ctypes
        on = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)      # SPI_GETCLIENTAREAANIMATION
        return not on.value
    except (AttributeError, OSError):
        return False


class Notches:
    """Whole wheel notches from however small steps: touchpads and fine
    wheels send a few units at a time, and a plain division by 120 turned
    each tiny step down into a whole notch and each step up into none."""

    def __init__(self):
        self.rest = 0

    def add(self, event) -> int:
        """The whole notches this event completes (up is positive); what is
        left counts towards the next, unless the direction changes."""
        step = event.angleDelta().y()
        if step * self.rest < 0:
            self.rest = 0
        self.rest += step
        whole = int(self.rest / NOTCH)          # towards zero, both ways alike
        self.rest -= whole * NOTCH
        return whole


def blend(top: QColor, ground: QColor, alpha: float) -> str:
    """What `top` looks like on `ground` at this opacity, as #rrggbb."""
    return "#" + "".join(f"{round(a * alpha + b * (1 - alpha)):02x}" for a, b in
                         ((top.red(), ground.red()), (top.green(), ground.green()), (top.blue(), ground.blue())))


class LyricsPanel(QWidget):
    seek_to_ms = Signal(int)            # a line was chosen: play from there
    following_changed = Signal(bool)    # False: reading elsewhere (show a "follow" word), True: with the song again
    word_clicked = Signal()             # the word under a message ("look again")
    lines_changed = Signal()            # other lyrics, or none: what is around the panel may lay itself out anew

    ANIM_S = 0.32                       # how long a change of line takes to slide
    HOLD_MS = 4000                      # after the last step by hand the panel follows the song again
    TOP = 12                            # px kept free above the first line (the cover sits right over it)
    BOTTOM = 8
    NEAR, FAR = 0.85, 0.6               # how strong the lines next to the middle are, and the outermost
    PLACE = 0.42                        # where the current line's middle stands, of the height
    PICTURES = 72                       # finished lines kept: two looks of every line in view, and those it slides to

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lines = []                 # [(ms or None, text)]
        self.current = -1               # the line the song is on; -1 before the first
        self.key = None                 # (track id, status) the lines belong to
        self.scroll = 0.0               # the line in the middle (or on its way there)
        self.eye = 0.0                  # where the slide is now, between two lines
        self.following = True
        self.paused = False
        self.overdue = False            # the 4 seconds ended while the song was paused
        self.message, self.word = "", ""
        self.word_rect = QRect()
        self.word_lit = False
        self.hovered = -1               # the line under the mouse: a click plays from it
        self.spot_rects = {}            # line -> QRect as last painted
        self.margin = 12
        self.accent = QColor("#e2a64a")
        self.foreground = QColor("#d7dbe2")
        self.muted = QColor("#777777")
        self.background = QColor("#15171c")
        self.floor = self.FAR
        self.sung = None                # the line sung before, while sliding on from it
        self.slide_from, self.slide_t0 = 0.0, 0.0
        self.notches = Notches()
        self.measured, self.places, self.pictures = {}, {}, OrderedDict()
        self.room = self.PICTURES
        self.fonts_key, self.measure_key = None, None
        self.anim_timer = QTimer(self)
        self.anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.anim_timer.setInterval(16)
        self.anim_timer.timeout.connect(self.anim_tick)
        self.hold_timer = QTimer(self)
        self.hold_timer.setSingleShot(True)
        self.hold_timer.setInterval(self.HOLD_MS)
        self.hold_timer.timeout.connect(self.hold_over)
        self.setMinimumWidth(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)       # it fills itself: nothing is erased first
        self.setAccessibleName("lyrics")
        self.told_enter = False         # a screen reader heard once what Enter does here

    # ---------- what it shows ----------

    def set_colours(self, accent: str, foreground: str, muted: str, background: str) -> None:
        self.accent, self.foreground = QColor(accent), QColor(foreground)
        self.muted, self.background = QColor(muted), QColor(background)
        # quieter with the distance, but only as far as the words can still be read in this theme
        self.floor = next((a / 100 for a in range(int(self.FAR * 100), 100, 5)
                           if contrast(blend(self.foreground, self.background, a / 100), background) >= READ), 1.0)
        self.pictures.clear()
        self.update()

    def set_lines(self, key, lines: list, message: str = "", word: str = "") -> None:
        """The lyrics of a song: [(ms or None, text)]. With none, `message`
        says why, and `word` (when given) is a word to press under it."""
        if key == self.key and (message, word) == (self.message, self.word):
            return
        fresh = key != self.key
        self.message, self.word = message, word
        self.word_lit = False
        if fresh:
            self.key = key
            self.lines = list(lines)
            self.current = -1
            self.hovered = -1
            self.stop_slide()                   # a slide from the song before must not read its lines
            self.scroll = self.eye = 0.0
            self.forget_lines()
            self.set_following(True)
        self.say_line()
        self.update()
        if fresh:
            self.lines_changed.emit()

    def set_current(self, idx: int) -> None:
        """The line the song is on now (-1: before the first)."""
        idx = min(idx, len(self.lines) - 1)
        if idx == self.current:
            return
        before, self.current = self.current, idx
        self.say_line()
        if self.following and self.timed():
            self.look_at(max(0, idx), sung=before)
        self.update()

    def set_paused(self, on: bool) -> None:
        """While the song is paused, a place looked up by hand stays."""
        self.paused = bool(on)
        if not self.paused and self.overdue:
            self.follow_again()

    def timed(self) -> bool:
        """Whether the lines have times (synced lyrics)."""
        return bool(self.lines) and self.lines[0][0] is not None

    def say_line(self) -> None:
        """A screen reader finds the line the song is on as the panel's
        name, or the line that was read ahead to."""
        row = self.current if self.following and self.timed() else int(self.scroll)
        line = self.lines[row][1] if 0 <= row < len(self.lines) else self.message if not self.lines else ""
        name = f"lyrics: {line}" if line else "lyrics"
        if name != self.accessibleName():
            self.setAccessibleName(name)

    def tell_step(self) -> None:
        """A step by hand, said aloud: the line now in the middle (of a
        plain text the one at the top), and once what Enter does with it."""
        line = self.lines[int(self.scroll)][1].strip() or "no words"
        self.say_line()
        say(self, f"{line}. Enter plays from here" if self.timed() and not self.told_enter else line)
        self.told_enter = self.told_enter or (self.timed() and QAccessible.isActive())

    # ---------- following the song, and reading elsewhere ----------

    def set_following(self, on: bool) -> None:
        if on:
            self.hold_timer.stop()
            self.overdue = False
        if on != self.following:
            self.following = on
            self.following_changed.emit(on)

    def follow_again(self) -> None:
        """Back to the line the song is on."""
        self.set_following(True)
        self.look_at(max(0, self.current), far=True)
        self.say_line()
        self.update()

    def hold_over(self) -> None:
        if self.paused:
            self.overdue = True
        else:
            self.follow_again()

    def scroll_by(self, rows: int) -> None:
        """A step by hand: the middle line moves, and the panel stops
        following until Enter, or until 4 seconds without a step."""
        if not self.lines:
            return
        if self.timed():
            self.overdue = False
            self.hold_timer.start()
            self.set_following(False)
        self.look_at(max(0, min(self.last_place(), int(self.scroll) + rows)), far=True)
        self.tell_step()
        self.update()

    def last_place(self) -> int:
        """The last line that can be in the middle, or for a plain text the
        line at the top when the end is in view."""
        if self.timed() or not self.lines:
            return max(0, len(self.lines) - 1)
        self.prepare()
        left = self.height() - self.top_edge() - self.BOTTOM + self.gap // 2
        k = len(self.lines)
        while k > 0:
            left -= self.measure(k - 1, False)[1] + self.gap // 2
            if left < 0:
                break
            k -= 1
        return min(k, len(self.lines) - 1)

    def play_from_middle(self) -> bool:
        """Enter while reading elsewhere: the song goes on from the line in
        the middle. False when there is nothing to do (already following,
        or lyrics without times)."""
        if self.following or not self.timed():
            return False
        self.play_from(int(self.scroll))
        return True

    def play_from(self, row: int) -> None:
        ms = self.lines[row][0]
        if ms is None:
            return
        self.set_following(True)
        self.current = row                      # shown at once; the song's own clock confirms it
        self.say_line()
        self.look_at(row, far=True)
        self.update()
        self.seek_to_ms.emit(int(ms))

    # ---------- the slide ----------

    def look_at(self, row: int, sung: int = None, far: bool = False) -> None:
        """Puts a line in the middle. sung: the line the song came from.
        A jump of the song (a seek) does not slide past everything between,
        steps by hand (far) do."""
        self.scroll = float(row)
        way = abs(row - self.eye)
        if way < 0.001 or not self.isVisible() or (way > 2.5 and not far) or way > 40 or still():
            self.stop_slide()
            self.eye = float(row)
            return
        self.sung = sung
        self.slide_from, self.slide_t0 = self.eye, time.monotonic()     # from where it is, also in mid-slide
        self.anim_timer.start()

    def stop_slide(self) -> None:
        self.anim_timer.stop()
        self.sung = None

    def anim_tick(self) -> None:
        t = (time.monotonic() - self.slide_t0) / self.ANIM_S
        if t >= 1:
            self.stop_slide()
            self.eye = self.scroll
        else:
            self.eye = self.slide_from + (self.scroll - self.slide_from) * (1 - (1 - t) ** 3)
        self.update()

    def hideEvent(self, event) -> None:
        self.stop_slide()
        self.eye = self.scroll
        super().hideEvent(event)

    # ---------- the mouse ----------

    def wheelEvent(self, event) -> None:
        """One line per notch (three of a plain text)."""
        n = self.notches.add(event)
        if n:
            self.scroll_by(-n if self.timed() else -3 * n)
        event.accept()

    def row_at(self, y: float) -> int:
        """The line under this y, or -1. The space between two lines
        belongs to the nearer one, so no click falls between them."""
        reach = getattr(self, "gap", 0) / 2 + 1
        for k, r in self.spot_rects.items():
            if r.top() - reach <= y <= r.bottom() + reach and 0 <= k < len(self.lines):
                return k
        return -1

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        if self.word_rect.contains(event.position().toPoint()):
            self.word_clicked.emit()
            return
        row = self.row_at(event.position().y())
        if row >= 0 and self.lines[row][0] is not None:
            self.play_from(row)

    def mouseMoveEvent(self, event) -> None:
        row = self.row_at(event.position().y()) if self.timed() else -1
        lit = self.word_rect.contains(event.position().toPoint())
        if (row, lit) != (self.hovered, self.word_lit):
            self.hovered, self.word_lit = row, lit
            self.setCursor(Qt.CursorShape.PointingHandCursor if row >= 0 or lit else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, event) -> None:
        if self.hovered >= 0 or self.word_lit:
            self.hovered, self.word_lit = -1, False
            self.update()
        super().leaveEvent(event)

    # ---------- measuring, once ----------

    def over_picture(self) -> bool:
        """Lines over a picture: the one before, the current one and the one
        after, in the middle; on a plain ground as many as fit."""
        return False

    def top_edge(self) -> int:
        return self.TOP

    def forget_lines(self) -> None:
        self.measured.clear()
        self.places.clear()
        self.pictures.clear()

    shade = shade_key = None

    def paint_shade(self, p, ground: QColor, dense: int) -> None:
        """Under the three lines only, drawn once per size: the rest of the picture stays as it is."""
        self.prepare()
        reach = min(1.3, 10.5 * self.small_fm.height() / max(1, self.height()))
        at = max(0, self.current if self.current is not None else 0)        # as wide as the widest of the three
        wide = max((r[1] for i in range(max(0, at - 1), min(len(self.lines), at + 2)) for r in self.measure(i, i == at)[0]), default=0)
        across = round(min(2.2, max(0.8, 1.75 * wide / max(1, self.width()))), 1)
        key = (self.size(), ground.rgba(), dense, round(reach, 2), round(across, 2))
        if key != self.shade_key:
            self.shade_key, self.shade = key, soft_shade(max(1, self.width()), max(1, self.height()), ground, dense, reach, across)
        p.drawPixmap(0, 0, self.shade)

    def lines_font(self) -> QFont:
        """The font everything else is measured from."""
        return self.font()

    def prepare(self) -> None:
        """The fonts and what follows from them; all measures are dropped
        when the font or the size changed."""
        over = self.over_picture()
        room = (self.height() - self.top_edge() - self.BOTTOM) / max(1, 4 * QFontMetrics(self.lines_font()).height())
        low = room < 1.8                        # little room: a whole line before a big one
        smaller = max(0.7, round(room, 1)) if room < 1 else 1.0
        key = (self.lines_font().key(), over, low, smaller, self.devicePixelRatioF())
        if key != self.fonts_key:
            self.fonts_key = key
            base = self.lines_font().pointSizeF()
            if base <= 0:
                base = QFontInfo(self.lines_font()).pointSizeF()
            self.small = QFont(self.lines_font())
            self.small.setPointSizeF(base * smaller + (0 if low else 2))
            self.big = QFont(self.small)
            self.big.setBold(True)
            if not over and not low:
                self.big.setPointSizeF(base + 4)        # on a plain ground the middle line is also bigger
            self.small_fm, self.big_fm = QFontMetrics(self.small), QFontMetrics(self.big)
            # the letters' widths, not the point sizes: these are rounded to pixels, and the two looks must match
            self.shrink = self.small_fm.horizontalAdvance("nothing else") / \
                max(1, self.big_fm.horizontalAdvance("nothing else"))
            self.gap = round(self.small_fm.height() * 0.9)
            self.forget_lines()
        key = (self.width(), self.height(), self.timed())
        if key != self.measure_key:
            if self.measure_key is None or key[0] != self.measure_key[0]:
                self.measured.clear()
                self.pictures.clear()
            self.measure_key = key
            self.places.clear()

    def measure(self, i: int, big: bool) -> tuple:
        """([(text, width) per row], height) of a line in this look. Both
        looks break at the same words, those of the bigger one: a line that
        becomes current grows where it stands, no word jumps to another row."""
        known = self.measured.get((i, big))
        if known is None and not big and self.timed():
            rows = [(text, self.small_fm.horizontalAdvance(text)) for text, _ in self.measure(i, True)[0]]
            known = self.measured[(i, big)] = (rows, self.small_fm.height() * max(1, len(rows)))
        if known is None:
            fm = self.big_fm if big else self.small_fm
            room = max(40, self.width() - 2 * self.margin - round(SLANT * fm.height()))
            text, font = self.lines[i][1] or "...", self.big if big else self.small
            rows = self.evened(text, font, room)
            known = self.measured[(i, big)] = (rows, fm.height() * max(1, len(rows)))
        return known

    @classmethod
    def evened(cls, text: str, font: QFont, room: int) -> list:
        """The text in as few rows as this room allows, all of about the
        same length: no word is left alone in the last one."""
        rows = cls.broken(text, font, room)
        if len(rows) > 1:
            longest = max((QFontMetrics(font).horizontalAdvance(word) for word in text.split()), default=0) + 1
            low, high = max(room // 2, min(room, longest)), room        # never so narrow that a word breaks for it
            while high - low > 6:
                try_ = (low + high) // 2
                even = cls.broken(text, font, try_)
                if len(even) > len(rows):
                    low = try_
                else:
                    high, rows = try_, even
        return rows

    @staticmethod
    def broken(text: str, font: QFont, room: int) -> list:
        """The text in rows no wider than `room`: [(text, width)]."""
        layout, option, rows = QTextLayout(text, font), QTextOption(), []
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(room)
            rows.append((text[line.textStart():line.textStart() + line.textLength()].strip(), line.naturalTextWidth()))
        layout.endLayout()
        return rows

    def place(self, a: int) -> dict:
        """Where every line sits when `a` is the one looked at:
        {line: (its middle, its height, shown)}. Only whole lines show, and
        two more on each side are placed for a slide to bring in."""
        known = self.places.get(a)
        if known is not None:
            return known
        n, H = len(self.lines), self.height()
        top, bottom = self.top_edge(), H - self.BOTTOM
        out = {}
        if not self.timed():                    # a plain text runs down from the top
            y, spare = top, 2
            for i in range(a, n):
                h = self.measure(i, False)[1]
                out[i] = (y + h / 2, h, y + h <= bottom or i == a)
                y += h + self.gap // 2
                if y > bottom:
                    spare -= 1
                    if not spare:
                        break
            y = top
            for i in range(a - 1, max(-1, a - 3), -1):
                h = self.measure(i, False)[1]
                y -= h + self.gap // 2
                out[i] = (y + h / 2, h, False)
        else:
            over = self.over_picture()
            h = self.measure(a, True)[1]
            middle = max(top + h / 2, min(bottom - h / 2, H * (0.5 if over else self.PLACE)))
            out[a] = (middle, h, True)
            for step in (-1, 1):
                edge, spare, i = middle + step * h / 2, 2, a + step
                while 0 <= i < n and spare:
                    hi = self.measure(i, False)[1]
                    near = edge + step * self.gap
                    edge = near + step * hi
                    whole = (edge >= top if step < 0 else edge <= bottom) and (not over or abs(i - a) <= 1)
                    out[i] = (near + step * hi / 2, hi, whole)
                    spare -= not whole
                    i += step
        self.places[a] = out
        return out

    def picture(self, i: int, big: bool, colour: QColor) -> QPixmap:
        """A line drawn once, ready to be put anywhere: upright and bold, or
        leaning (each row about its own foot, so the rows stay centred)."""
        key = (i, big, colour.rgba())
        pix = self.pictures.get(key)
        if pix is not None:
            self.pictures.move_to_end(key)
            return pix
        rows, h = self.measure(i, big)
        font, fm = (self.big, self.big_fm) if big else (self.small, self.small_fm)
        lean = 0.0 if big or not self.timed() else SLANT
        side = 2 + round(lean * fm.height())
        w = round(max((r[1] for r in rows), default=0)) + 2 * side
        ratio = self.devicePixelRatioF()
        pix = QPixmap(max(1, round(w * ratio)), max(1, round(h * ratio)))
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setFont(font)
        p.setPen(colour)
        for n, (text, natural) in enumerate(rows):
            p.save()
            p.translate(round((w - natural) / 2 - lean * fm.xHeight() / 2), n * fm.height() + fm.ascent())
            if lean:
                p.shear(-lean, 0)
            p.drawText(0, 0, text)
            p.restore()
        p.end()
        self.pictures[key] = pix
        while len(self.pictures) > self.room:
            self.pictures.popitem(last=False)
        return pix

    # ---------- painting ----------

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        self.paint_background(p)
        self.spot_rects = {}                # only what this paint draws can be clicked
        self.word_rect = QRect()
        if not self.show_lines():
            return
        if self.lines:
            self.paint_lines(p, self.foreground, self.accent, self.background, self.floor)
        elif self.message:
            self.paint_message(p)

    def show_lines(self) -> bool:
        return True

    def paint_background(self, p) -> None:
        p.fillRect(self.rect(), self.background)

    def paint_message(self, p) -> None:
        """Why there are no lines, and the word that does something about it."""
        self.prepare()
        fm = QFontMetrics(self.font())
        rows = self.evened(self.message, self.font(), max(40, self.width() - 2 * self.margin))
        h = len(rows) * fm.height()
        y = max(self.top_edge(), round(self.height() * self.PLACE - h / 2))
        p.setFont(self.font())
        p.setPen(self.muted)
        for n, (text, _wide) in enumerate(rows):
            p.drawText(QRect(0, y + n * fm.height(), self.width(), fm.height()), int(Qt.AlignmentFlag.AlignCenter), text)
        if self.word:
            font = QFont(self.font())
            font.setUnderline(True)
            w, box = fm.horizontalAdvance(self.word), max(24, fm.height() + 6)
            self.word_rect = QRect((self.width() - w) // 2 - 10, y + h + self.gap // 2, w + 20, box)
            p.setFont(font)
            p.setPen(self.accent if self.word_lit else self.foreground)
            p.drawText(self.word_rect, int(Qt.AlignmentFlag.AlignCenter), self.word)

    def paint_lines(self, p, base: QColor, accent: QColor, ground: QColor, floor: float) -> None:
        self.prepare()
        n, timed = len(self.lines), self.timed()
        eye = min(max(0.0, self.eye), n - 1)
        first = int(eye)
        t = eye - first
        here = self.place(first)
        there = self.place(first + 1) if t > 0 and first + 1 < n else here
        middle = here[first][0] if first in here else self.height() / 2
        extent = max(1.0, max(middle - self.top_edge(), self.height() - self.BOTTOM - middle))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for k in sorted(set(here) & set(there)):
            (y0, h0, in0), (y1, h1, in1) = here[k], there[k]
            seen = in0 + (in1 - in0) * t
            if seen <= 0.02:
                continue
            y, h = y0 + (y1 - y0) * t, h0 + (h1 - h0) * t
            near = max(0.0, 1 - abs(k - eye)) if timed else 0.0         # 1: the line looked at, upright and bold
            away = min(1.0, abs(y - middle) / extent)
            alpha = max(floor, self.NEAR - (self.NEAR - self.FAR) * away)
            now = timed and k == self.current
            if k == self.hovered or (now and self.sung is None) or not timed:
                alpha = 1.0
            alpha = (alpha + (1 - alpha) * near) * seen
            bold = min(1.0, max(0.0, (near - 0.4) * 5))                 # the two looks change over half way
            if bold < 1:                        # sung on to: it comes in plain and lights up as it straightens
                self.put(p, k, False, accent if now and self.sung is None else base, y,
                         alpha * (1 - bold), 1 + (1 / self.shrink - 1) * near, SLANT * near)
            if bold > 0:
                lit = now or (k == self.sung and self.following)
                self.put(p, k, True, accent if lit else base, y,
                         alpha * bold, self.shrink + (1 - self.shrink) * near, -SLANT * (1 - near))
            if seen > 0.5:
                self.spot_rects[k] = QRect(self.margin, int(y - h / 2), self.width() - 2 * self.margin, int(h))
        p.setOpacity(1.0)
        p.resetTransform()
        self.room = max(self.PICTURES, 3 * len(here))       # a tall panel shows more lines than usual

    def put(self, p, i: int, big: bool, colour: QColor, y: float, alpha: float, scale: float, lean: float) -> None:
        """A finished line with its middle at y; at rest exactly on the
        screen's pixels, also on a scaled display, so it is as sharp as text
        drawn there. While it straightens each row turns about its own
        middle, in both looks alike: they cover each other all the way."""
        pix = self.picture(i, big, colour)
        size = pix.deviceIndependentSize()
        x = self.width() / 2
        p.setOpacity(min(1.0, alpha))
        p.resetTransform()
        if abs(scale - 1) < 0.001 and abs(lean) < 0.001:
            at = QPointF(x - size.width() / 2, y - size.height() / 2)
            on = p.deviceTransform().map(at)            # in the screen's own pixels
            ratio = pix.devicePixelRatio()
            at.setX(at.x() + (round(on.x()) - on.x()) / ratio)
            if not self.anim_timer.isActive():
                at.setY(at.y() + (round(on.y()) - on.y()) / ratio)
            p.drawPixmap(at, pix)
            return
        fm, count = self.big_fm if big else self.small_fm, max(1, len(self.measure(i, big)[0]))
        foot = fm.ascent() - fm.xHeight() / 2           # the middle of the small letters: what a row turns about
        row, wide = pix.height() / count, pix.width()
        for n in range(count):
            p.resetTransform()
            p.translate(x, y + ((n - count / 2) * fm.height() + foot) * scale)
            p.shear(lean, 0)
            p.scale(scale, scale)
            p.drawPixmap(QRectF(-size.width() / 2, -foot, size.width(), fm.height()), pix,
                         QRectF(0, n * row, wide, row))


def soft_shade(width: int, height: int, ground: QColor, dense: int, reach: float, across: float) -> QPixmap:
    """A shade for words over something that moves: dense (of 255) in the
    middle, running out to all sides. reach, across: how much of the height
    and of the width it takes."""
    w, h = 48, 27
    small = QImage(w, h, QImage.Format.Format_ARGB32)
    for y in range(h):
        for x in range(w):
            a, b = abs((x + 0.5) / w - 0.5) * 2 / across, abs((y + 0.5) / h - 0.5) * 2 / max(0.1, reach)
            d = min(1.0, max(0.0, (math.hypot(a, b) - 0.35) / 0.65))
            colour = QColor(ground)
            colour.setAlpha(round(dense * (1 - d * d * (3 - 2 * d))))
            small.setPixelColor(x, y, colour)
    return QPixmap.fromImage(small.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation))


class StageLyrics(LyricsPanel):
    """The lines over the visuals: the look of the panel beside the list, on
    a shade that runs out softly to all sides, just dense enough to read
    them on. The mouse goes through to the picture."""
    GROUND = 175                        # of 255, in the middle

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setMinimumWidth(0)

    def set_lines(self, key, lines: list, message: str = "", word: str = "") -> None:
        super().set_lines(key, lines)           # nothing to say or to press over a picture: the panel has that

    def lines_font(self) -> QFont:
        """Large on a large window: read from across the room."""
        font = QFont(self.font())
        font.setPixelSize(max(QFontInfo(font).pixelSize(), min(round(self.height() / 27), round(self.width() / 44))))
        return font

    def over_picture(self) -> bool:
        return True                             # the line sung, the one before and the one after

    def paint_background(self, p) -> None:
        if self.lines:
            self.paint_shade(p, self.background, self.GROUND)


class CoverLyrics(LyricsPanel):
    """The cover with the lyrics drawn over it (the mini-player's tall
    form): the picture fills the panel, cropped, and is darkened just as far
    as the words need; with the lyrics switched off, or none, the picture
    alone, whole. Without a picture (the side panel, the lyrics window) it
    is the plain panel."""

    WHITE = QColor(245, 245, 245)
    TINT = 110                          # how dark the picture gets at least (of 255)
    VIDEO_TINT, ON_VISUALS = 80, 185

    def __init__(self, parent=None):
        super().__init__(parent)
        self.backdrop = None
        self.overlay = True
        self.plain = False              # the lines alone, the picture kept out of it (the mini-player's card)
        self.moving = False
        self.transparent = False        # over the video: no picture of its own, a tint under the lines
        self.spotlight = False
        self.ground_key, self.ground = None, None       # the finished picture under the lines
        self.look_key, self.look = None, (self.TINT, self.accent)
        self.setMinimumWidth(0)

    def set_transparent(self, on: bool, moving: bool = False) -> None:
        """Over the video (the mini-player's tall form with the video on):
        the panel paints only a tint and the lines, and lets the mouse
        through to the video's own words. moving: over the visuals, which are
        in the accent themselves: a soft shade of the theme's own under the
        lines, and those in the theme's colours."""
        if moving != self.moving:
            self.moving = moving
            self.update()
        if on != self.transparent:
            self.transparent = on
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, not on)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, on)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, on)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, on)
            self.update()

    def set_backdrop(self, pixmap) -> None:
        self.backdrop = pixmap if pixmap is not None and not pixmap.isNull() else None
        self.ground = self.ground_key = self.look_key = None
        self.update()

    def set_plain(self, on: bool) -> None:
        """The lines on the panel's own background, also with a cover."""
        if on != self.plain:
            self.plain = on
            self.update()

    def set_spotlight(self, on: bool) -> None:
        """Kept for callers: every panel has this look now, the line the
        song is on in the middle and the others fading around it."""
        self.spotlight = on
        self.update()

    def set_overlay(self, on: bool) -> None:
        if on != self.overlay:
            self.overlay = on
            self.update()
            self.lines_changed.emit()

    def set_colours(self, accent: str, foreground: str, muted: str, background: str) -> None:
        self.look_key = self.ground_key = None
        super().set_colours(accent, foreground, muted, background)

    def over_picture(self) -> bool:
        return self.transparent or (self.backdrop is not None and not self.plain)

    def show_lines(self) -> bool:
        if self.over_picture() or self.plain:
            return self.overlay and bool(self.lines)
        return True

    def picture_look(self) -> tuple:
        """(how dark to make the cover, the accent on it): from the cover's
        bright parts, so white words read on a white cover too."""
        key = (self.backdrop.cacheKey(), self.accent.rgba())
        if key != self.look_key:
            self.look_key = key
            small = self.backdrop.toImage().scaled(16, 16, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation)
            spots = sorted((small.pixelColor(x, y) for x in range(16) for y in range(16)), key=QColor.lightness)
            bright = spots[int(len(spots) * 0.96)]
            tint, under = self.TINT, "#000000"
            black = QColor("#000000")
            for tint in range(self.TINT, 226, 10):
                under = blend(black, bright, tint / 255)
                if contrast(blend(self.WHITE, QColor(under), self.NEAR), under) >= READ:
                    break
            self.look = (tint, QColor(readable(self.accent.name(), (under, "#101010"), 3.5)))
        return self.look

    def paint_background(self, p) -> None:
        if self.transparent:
            if self.show_lines() and self.moving:
                self.paint_shade(p, self.background, self.ON_VISUALS)
            elif self.show_lines():
                p.fillRect(self.rect(), QColor(0, 0, 0, self.VIDEO_TINT))
            return
        if self.backdrop is None or self.plain:
            p.fillRect(self.rect(), self.background)
            return
        W, H, lines, ratio = self.width(), self.height(), self.show_lines(), self.devicePixelRatioF()
        key = (W, H, lines, ratio)
        if key != self.ground_key:
            # scaling a cover smoothly takes several milliseconds: once per size, not once per frame
            self.ground_key = key
            ground = QPixmap(max(1, round(W * ratio)), max(1, round(H * ratio)))
            ground.setDevicePixelRatio(ratio)
            ground.fill(self.background)
            side = max(W, H) if lines else max(8, min(W, H) - 16)
            mode = Qt.AspectRatioMode.KeepAspectRatioByExpanding if lines else Qt.AspectRatioMode.KeepAspectRatio
            pix = self.backdrop.scaled(round(side * ratio), round(side * ratio), mode,
                                       Qt.TransformationMode.SmoothTransformation)
            pix.setDevicePixelRatio(ratio)
            size = pix.deviceIndependentSize()
            q = QPainter(ground)
            q.drawPixmap(QPointF(round((W - size.width()) / 2), round((H - size.height()) / 2)), pix)
            if lines:
                q.fillRect(QRectF(0, 0, W, H), QColor(0, 0, 0, self.picture_look()[0]))
            q.end()
            self.ground = ground
        p.drawPixmap(0, 0, self.ground)

    def paint_lines(self, p, base: QColor, accent: QColor, ground: QColor, floor: float) -> None:
        if self.over_picture() and not self.moving:
            base, floor = self.WHITE, self.NEAR
            if not self.transparent:
                accent = self.picture_look()[1]
        super().paint_lines(p, base, accent, ground, floor)
