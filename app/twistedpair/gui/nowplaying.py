"""The now-playing bar along the bottom, laid out like Spotify's: the cover
and the song on the left, the controls in the middle with the bar under
them, the volume on the right; the lyric line under the song. It draws from
the state the daemon pushes and advances the position itself between
states.

It lays its parts out by hand from the room it has (relayout), never
through nested layouts that get squeezed: what does not fit is dropped in
a fixed order (the volume's word and bar, never its number while there is
a place for it; "video", shuffle and repeat, the cover, then previous and
next), so nothing is ever cut or drawn over something else. Every measure
comes from the font, so the bar holds at any text size; rows are at least
24 px apart, and each word and bar fills its row, so there is no dead space
between two targets. What fits depends on the window alone, never on what
plays: the controls stand still from the first moment on.

In the mini-player the form follows the window's height: a strip (one row),
the card (the name over the controls, with the lyrics above them when there
is room), or tall (the cover with the lyrics drawn over it, above the card).
"""

import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAccessible, QAccessibleStateChangeEvent, QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractSlider, QAccessibleWidget, QApplication, QLabel, QPushButton, QSizePolicy,
                               QToolTip, QWidget)

from ..themes import mix
from . import theme
from .theme import tip_text
from .drag import MIME, read
from .keys import DEFAULT_KEYMAP, keycap
from .lyrics import CoverLyrics, Notches, blend

REPEAT_NAMES = ["off", "all", "one"]
REPEAT_TEXTS = ("repeat", "repeat all", "repeat one")
GLOW_MS = 180                   # how long a clicked word stays lit after the click
REPEAT_NEXT = ["context", "track", "off"]       # what to send after each mode
QWIDGETSIZE_MAX = 16777215
VIDEO_MIN_H = 60        # the video shows in the mini-player where this much is left over the card
TALL_MIN_W, TALL_MIN_H = 480, 360       # the mini-player shows the big picture only from this size up
TARGET = 24                     # px: nothing to click is lower than this
HEART, HEART_OPEN = "♥", "♡"
DROP_TEXT = "add to the queue"
NO_PLAYER = "The player is not running"
LOG_IN = "Log in to Spotify to play"
# the app's own sentences where there is little room: whole words, never half a sentence
SHORTER = {NO_PLAYER: ("Player not running", "No player", "Stopped"), "Nothing playing": ("Nothing plays", "Nothing"),
           "Starting the player...": ("Starting...", "Starting"),
           "Still starting the player...": ("Still starting...", "Starting...", "Starting"),
           "waiting for Spotify...": ("waiting...", "waiting"), LOG_IN: ("Log in to play", "Log in", "")}
NAV = ("prev_track", "toggle_play", "next_track")
ALL_WORDS = ("toggle_shuffle", *NAV, "cycle_repeat")


def fmt_ms(ms) -> str:
    s = int((ms or 0) // 1000)
    return f"{s // 60}:{s % 60:02d}"


def default_key(action: str) -> str:
    """The key of an action as the keymap comes, until the window says
    better (set_tips: the user's own keys, for the hand in use)."""
    keys = DEFAULT_KEYMAP.get(action)
    return keycap(keys[0]) if keys else ""


def set_tip(w, text: str) -> None:
    if w.toolTip() != text:
        w.setToolTip(text)


def set_mark(w, name: str, on: bool) -> None:
    """A state the stylesheet reads ("true" / "false"), restyled on change only."""
    if (w.property(name) or "false") != ("true" if on else "false"):
        w.setProperty(name, "true" if on else "false")
        repolish(w)


def bar_css(c, size: int) -> str:
    """The bar's own rules, part of the app's stylesheet (theme.EXTRA_CSS).
    The accent is for what is on, what plays and what is loved: the lyric
    line is plain italic, a message in its place lights up."""
    def px(n: int) -> int:
        return max(1, round(n * size / theme.DEFAULT_SIZE))
    return f"""
    QLabel#np-lyric {{ color: {c.foreground}; font-style: italic; }}
    QLabel#np-lyric[loud="true"], QLabel#np-sub[loud="true"], QLabel#np-title[loud="true"]
        {{ color: {c.accent}; font-style: normal; font-weight: bold; }}
    QLabel#np-trouble {{ color: {c.error}; font-weight: bold; }}
    QLabel#np-heart {{ color: {c.muted}; }}
    QLabel#np-heart:hover {{ color: {c.foreground}; }}
    QLabel#np-heart[on="true"] {{ color: {c.accent}; }}
    QLabel#np-time[held="true"] {{ color: {c.accent}; font-weight: bold; }}
    QLabel#np-volume-label:hover {{ color: {c.foreground}; }}
    QWidget#nowplaying QLabel#np-cover[empty="true"] {{ background: {mix(c.panel, c.foreground, 0.07)}; }}
    QWidget#nowplaying QPushButton#word[on="true"] {{ text-decoration: underline; }}
    QWidget#nowplaying QPushButton#word[left="true"] {{ text-align: left; padding-left: {px(7) + 3}px; }}
    """


if bar_css not in theme.EXTRA_CSS:
    theme.EXTRA_CSS.append(bar_css)


# ---------- what a screen reader finds ----------

BUTTONS = {}                    # class -> (name_fn, state_fn, press_fn, role, value_fn), for its subclasses too


class SpokenButton(QAccessibleWidget):
    """A widget that answers a click, as a screen reader finds it: a button
    with a name, a state and "Press". While a click on it does nothing (its
    pointer is no hand) it is plain text."""
    ACTIONS = ("Press", "Toggle", "ShowMenu")       # Windows asks for the second of what is on or off

    def __init__(self, widget, spec):
        super().__init__(widget, QAccessible.Role.Button)
        self.name_fn, self.state_fn, self.press_fn, self.kind, self.value_fn = spec

    def answers(self) -> bool:
        w = self.widget()
        return w is not None and w.isEnabled() and w.cursor().shape() == Qt.CursorShape.PointingHandCursor

    def role(self):
        return self.kind if self.answers() else QAccessible.Role.StaticText

    def text(self, which) -> str:
        said = {QAccessible.Text.Name: self.name_fn, QAccessible.Text.Value: self.value_fn}.get(which)
        if said is not None and self.widget() is not None:
            return said(self.widget()) or ""
        return super().text(which)

    def state(self):
        state = super().state()
        said = self.state_fn(self.widget()) if self.state_fn is not None and self.widget() is not None else None
        for flag, on in (said or {}).items():
            if flag == "checked":
                state.checkable = True
            elif flag == "expanded":
                state.expandable, state.collapsed = True, not on
            setattr(state, flag, bool(on))
        return state

    def actionNames(self) -> list:
        return [] if not self.answers() else ["Press", "Toggle"] if self.state().checkable else ["Press"]

    def doAction(self, name: str) -> None:
        if name in self.ACTIONS and self.answers():
            self.press_fn(self.widget())


def spoken_button(_key: str, widget):
    """Qt asks this for every widget a screen reader comes to."""
    for kind in type(widget).__mro__ if BUTTONS else ():
        if kind in BUTTONS:
            return SpokenButton(widget, BUTTONS[kind])
    return None


def make_button(widget_class, name_fn, state_fn=None, press_fn=None, role=QAccessible.Role.Button,
                value_fn=None) -> None:
    """Every widget of this class is a button to a screen reader from now on.
    name_fn(widget) is its name; state_fn(widget) what else is so, as
    {"checked": bool} or {"expanded": bool} (None: nothing); press_fn(widget)
    presses it, or its `clicked` is sent. Only while its pointer is the hand:
    with an arrow it is plain text. Call state_said(widget, "expanded") when
    a state changes. role, value_fn: for something that is pressed but is no
    plain button, a choice with its value."""
    if not BUTTONS:
        QAccessible.installFactory(spoken_button)
    BUTTONS[widget_class] = (name_fn, state_fn, press_fn or (lambda w: w.clicked.emit()), role, value_fn)


def state_said(widget, *flags) -> None:
    """These parts of a widget's state are others now, for a screen reader."""
    if QAccessible.isActive():
        changed = QAccessible.State()
        for flag in flags:
            setattr(changed, flag, True)
        QAccessible.updateAccessibility(QAccessibleStateChangeEvent(widget, changed))


class Bar(QAbstractSlider):
    """A thin bar in a high target: the played part in the accent colour; a
    click seeks, a drag follows the mouse and seeks where it lets go, the
    wheel nudges. Esc or a right press during a drag lets go without
    seeking. A slider for a screen reader, with a name and a value."""
    seek = Signal(float)                # 0..1
    wheel = Signal(int)                 # notches, up is positive
    held = Signal(bool)                 # a drag moved (True) or ended (False): `fraction` is under the hand

    def __init__(self, parent=None):
        super().__init__(parent)
        self.fraction = 0.0
        self.dragging = False
        self.before_drag = 0.0
        self.hovered = False            # under the mouse: thicker, with a knob where it would seek to
        self.live = False               # True: a drag reports as it goes (the volume), not only on release
        self.live_sent = (None, 0.0)    # (value, time) last reported during a live drag
        self.quiet = None               # its colour at rest when that is not the accent (the volume)
        self.tip_for = None             # fn(fraction) -> what is at that place, as the tooltip
        self.tip_shown = False
        self.eat_menu = False           # the right press that ended a drag opens no menu
        self.esc_down = False
        self.syncing = False
        self.notches = Notches()
        self.accent = QColor("#e2a64a")
        self.rest = QColor("#444444")
        self.setRange(0, 100)
        self.setFixedHeight(TARGET)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.valueChanged.connect(self.value_asked)

    def set_colours(self, accent: str, rest: str, quiet: str = None) -> None:
        self.accent, self.rest = QColor(accent), QColor(rest)
        self.quiet = QColor(quiet) if quiet else None
        self.update()

    def set_scale(self, most: int) -> None:
        """What the whole bar stands for in its value (seconds, percent)."""
        if most != self.maximum():
            self.syncing = True
            self.setRange(0, max(1, most))
            self.setValue(round(self.fraction * self.maximum()))
            self.syncing = False

    def set_fraction(self, f: float) -> None:
        f = max(0.0, min(1.0, f))
        if abs(f - self.fraction) >= 0.002 or (f != self.fraction and f in (0.0, 1.0)):
            self.fraction = f
            self.update()
        value = round(f * self.maximum())
        if value != self.value():
            self.syncing = True
            self.setValue(value)
            self.syncing = False

    def value_asked(self, value: int) -> None:
        """A value set from outside (a screen reader's slider commands)."""
        if not self.syncing:
            self.fraction = value / max(1, self.maximum())
            self.update()
            self.seek.emit(self.fraction)

    def enterEvent(self, event) -> None:
        self.hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hovered = self.tip_shown = False
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        self.cancel_drag()
        self.hovered = self.tip_shown = False
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        """A thin line; under the mouse or while dragged it thickens and a
        knob shows where the played part ends (it answers the hand)."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self.hovered or self.dragging
        ratio = self.devicePixelRatioF()
        h = round((5 if active else 3) * ratio) / ratio
        y = (self.height() - h) / 2
        on = p.deviceTransform().map(QPointF(0, y)).y()
        y += (round(on) - on) / ratio           # on the screen's whole pixels: a sharp line, not a blurred one
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.rest)
        p.drawRoundedRect(QRectF(0, y, self.width(), h), h / 2, h / 2)
        p.setBrush(self.accent if active or self.quiet is None else self.quiet)
        played = self.width() * self.fraction
        if played >= 1:
            p.drawRoundedRect(QRectF(0, y, max(h, played), h), h / 2, h / 2)
        if active:
            r = 5
            x = min(max(r, played), self.width() - r)
            p.drawEllipse(QRectF(x - r, y + h / 2 - r, 2 * r, 2 * r))

    # ---------- what is under the mouse ----------

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip and self.tip_for is not None:
            self.show_tip(event.pos().x())
            return True
        return super().event(event)

    def show_tip(self, x: float) -> None:
        """The place under the mouse in words, over the bar; it goes along
        with the mouse once it is there."""
        text = self.tip_for(max(0.0, min(1.0, x / max(1, self.width())))) if self.tip_for else ""
        self.tip_shown = bool(text)
        if text:
            fm = self.fontMetrics()
            # Qt shows it 21 px under the point it is given: this puts it whole over the bar, never on the line
            at = QPoint(int(x) - fm.horizontalAdvance(text) // 2 - 12, -fm.height() - 48)
            QToolTip.showText(self.mapToGlobal(at), tip_text(text), self)

    # ---------- the hand ----------

    def at(self, event) -> float:
        return max(0.0, min(1.0, event.position().x() / max(1, self.width())))

    def mousePressEvent(self, event) -> None:
        self.eat_menu = False
        if event.button() == Qt.MouseButton.RightButton and self.cancel_drag():
            self.eat_menu = True
        elif self.width() > 0 and event.button() == Qt.MouseButton.LeftButton:
            self.dragging = True
            self.tip_shown = False
            self.before_drag = self.fraction
            QApplication.instance().installEventFilter(self)        # Esc is read before the window's own keys
            self.set_fraction(self.at(event))       # the bar follows the mouse at once
            self.held.emit(True)

    LIVE_MS = 50                        # a live drag reports at most this often (each report is a command)

    def mouseMoveEvent(self, event) -> None:
        if self.dragging and not event.buttons() & Qt.MouseButton.LeftButton:
            self.cancel_drag()              # let go where nobody told us (over a menu, another window)
        elif self.dragging:
            f = self.at(event)
            self.set_fraction(f)
            self.held.emit(True)
            if self.live:
                value, at = self.live_sent
                now = time.monotonic()
                if round(f * 100) != value and (now - at) * 1000 >= self.LIVE_MS:
                    self.live_sent = (round(f * 100), now)
                    self.seek.emit(f)
        elif self.tip_shown:
            self.show_tip(event.position().x())

    def mouseReleaseEvent(self, event) -> None:
        if self.dragging and event.button() == Qt.MouseButton.LeftButton:
            self.let_go()
            f = self.at(event)
            self.set_fraction(f)
            if not self.live or round(f * 100) != self.live_sent[0]:
                self.seek.emit(f)
            self.live_sent = (None, 0.0)

    def let_go(self) -> None:
        self.dragging = False
        if not self.esc_down:
            QApplication.instance().removeEventFilter(self)
        self.update()
        self.held.emit(False)

    def cancel_drag(self) -> bool:
        """Lets go where the drag began; True if there was one."""
        if not self.dragging:
            return False
        self.set_fraction(self.before_drag)
        told = self.live_sent[0] is not None
        self.live_sent = (None, 0.0)
        self.let_go()
        if told:                        # the volume went along with the hand: back to what it was
            self.seek.emit(self.before_drag)
        return True

    def eventFilter(self, obj, event) -> bool:
        """Only there while something is dragged: Esc calls the drag off and
        does nothing else, also while it stays down."""
        kind = event.type()
        if kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and event.key() == Qt.Key.Key_Escape:
            if kind == QEvent.Type.KeyPress and self.dragging:
                self.esc_down = True
                self.cancel_drag()
            elif not event.isAutoRepeat():      # let go; or pressed anew: letting go went to another window
                self.esc_down = False
                if not self.dragging:
                    QApplication.instance().removeEventFilter(self)
                return kind == QEvent.Type.KeyRelease
            return True
        return False

    def contextMenuEvent(self, event) -> None:
        if self.eat_menu:
            self.eat_menu = False
            event.accept()
        else:
            event.ignore()              # the bar around it has the menu

    def keyPressEvent(self, event) -> None:
        event.ignore()                  # the window's keymap decides

    def wheelEvent(self, event) -> None:
        notches = self.notches.add(event)
        if notches:
            self.wheel.emit(notches)
        event.accept()


class Word(QPushButton):
    """A control that is a word (plain words over symbols). `texts`: every
    word it can show (play / pause): it is as wide as the widest, so a
    change of word moves nothing around it. A word that is on or off says
    so to a screen reader."""

    def __init__(self, text: str, action: str, parent=None, texts=()):
        super().__init__(text, parent)
        self.action = action
        self.texts = tuple(texts) or (text,)
        self.on = None                              # True / False once set_on was called: a word with two states
        self.setObjectName("word")
        self.setFlat(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.glow_timer = QTimer(self)              # a short glow after a click (the press itself is brief)
        self.glow_timer.setSingleShot(True)
        self.glow_timer.setInterval(GLOW_MS)
        self.glow_timer.timeout.connect(lambda: self.set_glow(False))
        # The glow starts with the press: on release Qt repaints the button at once in
        # its plain look before it says "released", so a glow begun there flashed twice
        # (pressed, one plain frame, glow). Begun at the press, it is one flash.
        self.pressed.connect(lambda: (self.glow_timer.stop(), self.set_glow(True)))
        self.released.connect(self.glow_timer.start)

    def set_glow(self, on: bool) -> None:
        if self.property("glow") != ("true" if on else "false"):
            self.setProperty("glow", "true" if on else "false")
            repolish(self)

    def sizeHint(self):
        hint = super().sizeHint()
        if len(self.texts) > 1:
            fm = self.fontMetrics()
            # ("&&" is one "&" on the button)
            extra = max(fm.horizontalAdvance(t.replace("&&", "&")) for t in self.texts) \
                - fm.horizontalAdvance(self.text().replace("&&", "&"))
            if extra > 0:
                hint.setWidth(hint.width() + extra)     # the text stays centred in the wider button
        hint.setHeight(max(TARGET, hint.height()))
        return hint

    def set_texts(self, texts) -> None:
        """Every word it can show from now on."""
        if tuple(texts) != self.texts:
            self.texts = tuple(texts) or (self.text(),)
            self.updateGeometry()

    def setText(self, text: str) -> None:
        if text != self.text():
            super().setText(text)
            self.name_state()

    def set_on(self, on: bool) -> None:
        self.on = bool(on)
        self.name_state()
        if self.property("on") != ("true" if on else "false"):
            self.setProperty("on", "true" if on else "false")
            repolish(self)

    def name_state(self) -> None:
        if self.on is not None:
            name = f"{self.text()}, {'on' if self.on else 'off'}"
            if name != self.accessibleName():
                self.setAccessibleName(name)

    def set_focusable(self, on: bool) -> None:
        """Whether the keys can come to this word (Tab in a dialog, or the
        page's own walk); Enter and Space press it then. The stylesheet
        draws the outline of a focused word."""
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if on else Qt.FocusPolicy.NoFocus)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self.click()                # Qt presses a flat button with Space only; at once, the glow shows it
        else:
            super().keyPressEvent(event)


class ClickLabel(QLabel):
    """A label that answers a left click (the song's name, the artists, the
    lyric line, the cover), and a screen reader's "press". Its pointer tells
    whether it does: an arrow where a click does nothing now."""
    clicked = Signal()

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.line_on_hover = False      # True: underlined under the mouse, as the names in the lists are
        self.on = None                  # True / False once set_on was called: something that is on or off
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def spoken(self) -> str:
        return self.accessibleName() or self.text() or ("cover" if not self.pixmap().isNull() else "")

    def set_on(self, on: bool) -> None:
        """On or off, for the stylesheet and a screen reader (the heart)."""
        if on != self.on:
            self.on = on
            set_mark(self, "on", on)
            state_said(self, "checked")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        if self.line_on_hover:
            self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if self.line_on_hover:
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.line_on_hover and self.text() and self.underMouse() \
                and self.cursor().shape() == Qt.CursorShape.PointingHandCursor:
            fm = self.fontMetrics()
            p = QPainter(self)
            y = (self.height() - fm.height()) // 2 + fm.ascent() + 2
            wide = min(self.width(), fm.horizontalAdvance(self.text()))
            left = self.width() - wide if self.alignment() & Qt.AlignmentFlag.AlignRight else 0
            p.fillRect(left, y, wide, 1, self.palette().color(self.foregroundRole()))


make_button(ClickLabel, ClickLabel.spoken, lambda w: None if w.on is None else {"checked": w.on})


SPOKEN = ("spotify:episode:", "spotify:chapter:", "spotify:show:")     # what is no song: no heart, no playlists


def like_state(t):
    """Whether this song is liked, or None: no heart (a local file, nothing playing)."""
    t = t or {}
    if not t.get("id") or t.get("is_local") or str(t.get("uri")).startswith(SPOKEN) or str(t.get("uri")).startswith("spotify:local:"):
        return None
    return bool(t.get("liked"))


class Heart(ClickLabel):
    """The heart after a song's name, the same wherever the song stands: in
    the bar, over the visuals, in the lyrics window. set_liked says what it
    shows, `clicked` that the like is to change."""

    def __init__(self, parent=None):
        super().__init__(HEART_OPEN, parent)
        self.setObjectName("np-heart")
        self.setAccessibleName("like")              # and its state says whether it is
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def room(self) -> int:
        """The width it takes: enough to be hit."""
        return max(TARGET, self.fontMetrics().horizontalAdvance(HEART) + 12)

    def sizeHint(self) -> QSize:
        return QSize(self.room(), max(TARGET, super().sizeHint().height()))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def set_liked(self, liked) -> None:
        self.setText(HEART if liked else HEART_OPEN)
        self.set_on(bool(liked))

    def mouseDoubleClickEvent(self, event) -> None:
        """Two quick clicks are two clicks, and no double click for what is behind (the visuals fill the screen on one)."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        event.accept()


def repolish(w) -> None:
    w.style().unpolish(w)
    w.style().polish(w)


class NowPlaying(QWidget):
    action = Signal(str)                # a control word pressed: the keymap action to run
    seek_to = Signal(float)             # fraction of the song
    seek_by = Signal(int)               # ms, from the wheel on the bar
    volume_to = Signal(int)
    volume_by = Signal(int)             # wheel notches on the volume bar
    song_clicked = Signal()             # the name: the item menu for the playing song
    like_clicked = Signal()             # the heart after the name
    artists_clicked = Signal()
    lyrics_clicked = Signal()           # the lyric line or the cover: the lyrics
    mute_clicked = Signal()             # the volume word: mute, and back
    mini_clicked = Signal()             # the mini word: into the mini-player, and back
    songs_dropped = Signal(list)        # songs let go on the bar: into the queue

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("nowplaying")
        self.state = None
        self.state_time = 0.0
        self.pixmap = None
        self.lyric = ""
        self.form = "card"
        self.mini = False
        self.card_h = 82

        self.big = CoverLyrics(self)        # the tall form: the cover with the lyrics over it
        self.big.lines_changed.connect(self.on_big_lines)
        self.cover = ClickLabel("", self)
        self.cover.setObjectName("np-cover")
        self.cover.setScaledContents(True)
        self.cover.setAccessibleName("cover")
        self.cover.setProperty("empty", "true")
        self.cover.clicked.connect(self.lyrics_clicked)
        self.title = ClickLabel("", self)
        self.title.setObjectName("np-title")
        self.title.clicked.connect(self.song_clicked)
        self.heart = Heart(self)
        self.heart.clicked.connect(self.like_clicked)
        self.sub = ClickLabel("", self)
        self.sub.setObjectName("np-sub")
        self.sub.clicked.connect(self.artists_clicked)
        self.lyric_label = ClickLabel("", self)
        self.lyric_label.setObjectName("np-lyric")
        self.lyric_label.clicked.connect(self.lyrics_clicked)
        # what went wrong, for as long as it is so, with words that help; the second label: its second line
        self.trouble, self.trouble_more = QLabel("", self), QLabel("", self)
        for label in (self.trouble, self.trouble_more):
            label.setObjectName("np-trouble")
            label.setTextFormat(Qt.TextFormat.PlainText)
        self.trouble_words = []
        self.trouble_text = ""
        self.words = {}
        for text, act, texts in (("shuffle", "toggle_shuffle", ()), ("previous", "prev_track", ()),
                                 ("pause", "toggle_play", ("play", "pause")), ("next", "next_track", ()),
                                 ("repeat", "cycle_repeat", REPEAT_TEXTS)):
            w = Word(text, act, self, texts)
            w.clicked.connect(lambda _=False, a=act: self.action.emit(a))
            self.words[act] = w
        self.words["toggle_play"].setProperty("main", "true")
        self.words["cycle_repeat"].setProperty("left", "true")      # the room kept for "repeat one" comes after it
        self.video_word = Word("video", "toggle_video", self)       # the video where the cover is
        self.video_word.clicked.connect(lambda _=False: self.action.emit("toggle_video"))
        self.visuals_word = Word("visuals", "visuals", self)        # (the mini-player: the big window has it in its panel)
        self.visuals_word.clicked.connect(lambda _=False: self.action.emit("visuals"))
        self.bare_word = Word("bare", "mini_bare", self)            # (the mini-player) the picture alone
        self.bare_word.clicked.connect(lambda _=False: self.action.emit("mini_bare"))
        self.bare = False
        self.bare_note = QLabel(self)       # what is said there: it has no other line for it
        self.bare_note.setObjectName("bare-note")
        self.bare_note.setTextFormat(Qt.TextFormat.PlainText)
        self.bare_note.hide()
        self.mini_word = Word("mini", "mini_player", self)          # the small window on top, and back
        self.mini_word.clicked.connect(lambda _=False: self.mini_clicked.emit())
        self.full = {"title": "", "sub": "", "lyric": ""}           # the whole words; the labels show what fits
        self.title_room = None              # (x, y, width, height) for the name and its heart
        self.shown = set()                  # the parts this size has room for
        self.liked = None                   # True / False, or None: no heart (a local file, nothing playing)
        self.has_links = False              # an artist's page can be opened
        self.shown_uri = ""                 # the song shown: a drag on its bar ends with it
        self.wait = ""                      # what the artists' line says while a song is on its way
        self.starting = ""                  # what the name's line says while the player is on its way
        self.muted_from = 0                 # the volume before the sound was switched off, or 0
        self.drop_on = False                # songs are held over the bar
        self.key_words = default_key
        self.flash_text, self.flash_until = "", 0.0
        self.wants_picture = False          # the video is on: the mini-player gives it all the room it has
        self.video_host = None              # the video's host widget while the video is on
        self.video_frame = None             # the last frame, for the small cover
        self.show_lyric_line = True         # the lyric line in the card (View menu switches it)
        self.lyrics_beside = False          # the lyrics panel is open next to it: the line would be there twice
        self.accent = QColor("#e2a64a")
        self.panel_colour = None            # the bar's own background, a shade off the window's
        self.rule_colour = QColor("#444444")
        self.notches = Notches()
        self.time_chars = 5                 # "00:00", more for a song over 100 minutes
        self.pos_label = QLabel("0:00", self)
        self.pos_label.setObjectName("np-time")
        self.pos_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.bar = Bar(self)
        self.bar.setAccessibleName("place in the song")
        self.bar.seek.connect(self.seek_to)
        self.bar.wheel.connect(lambda n: self.seek_by.emit(5000 * n))
        self.bar.held.connect(self.on_held)
        self.bar.tip_for = lambda f: fmt_ms(f * self.duration()) if self.duration() else ""
        self.dur_label = QLabel("0:00", self)
        self.dur_label.setObjectName("np-time")
        self.vol_label = ClickLabel("volume", self)
        self.vol_label.setObjectName("np-volume-label")
        self.vol_label.clicked.connect(self.mute_clicked)
        self.vol_bar = Bar(self)
        self.vol_bar.setAccessibleName("volume")
        self.vol_bar.live = True            # the volume follows the drag as it goes
        self.vol_bar.seek.connect(lambda f: self.volume_to.emit(round(f * 100)))
        self.vol_bar.wheel.connect(self.volume_by)
        self.vol_bar.tip_for = lambda f: f"{round(f * 100)}%"
        self.vol_value = ClickLabel("", self)       # stands alone where the bar beside it has no room
        self.vol_value.setObjectName("np-volume-label")
        self.vol_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.vol_value.clicked.connect(self.mute_clicked)
        for label in (self.title, self.sub, self.lyric_label, self.vol_label, self.vol_value):
            label.line_on_hover = True
        for w in self.children():
            if isinstance(w, QWidget):
                w.hide()
        self.setAcceptDrops(True)
        self.render_tips()

        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    # ---------- looks ----------

    def set_colours(self, accent: str, rest: str, tint: str = None, panel: str = None,
                    foreground: str = None, muted: str = None) -> None:
        """accent, the rule's colour, the bar's background, and the text
        colours (read from the app's palette when not given). The part of a
        bar not played yet is drawn from the muted text, so its end can be
        seen in every theme."""
        pal = QApplication.palette()
        foreground = foreground or pal.color(pal.ColorRole.WindowText).name()
        muted = muted or pal.color(pal.ColorRole.PlaceholderText).name(QColor.NameFormat.HexRgb)
        ground = panel or pal.color(pal.ColorRole.Window).name()
        track = next((c for c in (blend(QColor(muted), QColor(ground), a / 100) for a in range(25, 100, 5))
                      if theme.contrast(c, ground) >= 1.65), muted)
        played = theme.readable(accent, (track,), 2.0) if theme.contrast(accent, track) < 2 else accent
        self.accent = QColor(accent)
        self.bar.set_colours(played, track)
        self.vol_bar.set_colours(played, track, foreground)
        self.rule_colour = QColor(rest)
        self.panel_colour = QColor(panel) if panel else None
        self.update()

    def paintEvent(self, event) -> None:
        """The bar's own background and a rule along its top, so it reads as
        its own section under the lists; lit while songs are held over it."""
        p = QPainter(self)
        if self.panel_colour is not None:
            p.fillRect(self.rect(), self.panel_colour)
        if self.drop_on:
            glow = QColor(self.accent)
            glow.setAlphaF(0.12)
            p.fillRect(self.rect(), glow)
            p.fillRect(0, 0, self.width(), 2, self.accent)
        else:
            p.fillRect(0, 0, self.width(), 1, self.rule_colour)

    def changeEvent(self, event) -> None:
        """Another text size: the parts are restyled after this, so the new
        measures are taken in the next round, before anything is painted."""
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange) and hasattr(self, "timer"):
            QApplication.postEvent(self, QEvent(QEvent.Type.LayoutRequest))
            self.restyled = True

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest and getattr(self, "restyled", False):
            self.restyled = False
            self.relayout()
        return super().event(event)

    def set_lyric_line(self, on: bool) -> None:
        if on != self.show_lyric_line:
            self.show_lyric_line = on
            self.relayout()

    def set_lyrics_beside(self, on: bool) -> None:
        """The lyrics panel shows beside the lists: the bar leaves its line
        out (the same words twice in one window). The mini-player, which has
        no panel, keeps it."""
        if on != self.lyrics_beside:
            self.lyrics_beside = on
            self.relayout()

    def line_wanted(self) -> bool:
        """Whether the row under the artists is there for the lyric line."""
        return self.show_lyric_line and (self.mini or not self.lyrics_beside)

    def set_mini(self, on: bool) -> None:
        """In the mini-player the bar takes the whole window and picks its
        form from the height; otherwise it is one card high."""
        self.mini = on
        self.mini_word.setText("back" if on else "mini")
        self.render_tips()
        if on:
            self.setMinimumHeight(0)
            self.setMaximumHeight(QWIDGETSIZE_MAX)
        self.relayout()

    # ---------- words that explain ----------

    def set_tips(self, fn) -> None:
        """fn(action) -> the action's key as words ("E"), or "" for none;
        the tooltips are then "next song   E"."""
        self.key_words = fn or default_key
        self.render_tips()

    def tip(self, text: str, action: str = "") -> str:
        key = self.key_words(action) if action else ""
        return f"{text}   {key}" if key else text

    def render_tips(self) -> None:
        words = self.words
        paused = words["toggle_play"].text() == "play"
        set_tip(words["toggle_shuffle"], self.tip("shuffle: the songs in a random order", "toggle_shuffle"))
        set_tip(words["prev_track"], self.tip("previous song", "prev_track"))
        set_tip(words["toggle_play"], self.tip("play" if paused else "pause", "toggle_play"))
        set_tip(words["next_track"], self.tip("next song", "next_track"))
        set_tip(words["cycle_repeat"], self.tip("repeat: off, all, one", "cycle_repeat"))
        set_tip(self.bare_word, "the picture alone, without frame and controls: a double click brings them back")
        set_tip(self.visuals_word, self.tip("the music as a picture, where the cover is", "visuals"))
        set_tip(self.video_word, self.tip("the video where the cover is, on and off", "toggle_video"))
        set_tip(self.mini_word, self.tip("back to the whole window" if self.mini else
                                         "the mini-player: a small window on top", "mini_player"))
        for label in (self.vol_label, self.vol_value):
            set_tip(label, "the sound is off: a click brings it back" if self.is_muted() else
                    "volume: a click mutes, the wheel changes it")
        set_tip(self.cover, self.tip("all lyrics", "lyrics_view"))
        set_tip(self.heart, self.tip("liked: a click takes it back" if self.liked else "like this song",
                                     "like_playing"))

    # ---------- what the three lines say ----------

    def flash(self, text: str) -> None:
        """A message for a moment where the lyric line is (the mini-player
        has no status band); in a form without it, over the artists, else
        over the song's name. The words come back by themselves (tick)."""
        self.flash_text, self.flash_until = text, time.time() + 3
        self.say()

    def say(self) -> None:
        """Every line's words and tooltip: the song's own, or for a moment
        a message in the lowest line there is."""
        passing = DROP_TEXT if self.drop_on else self.flash_text if time.time() < self.flash_until else ""
        self.say_bare(passing or self.trouble_text)
        place = next((w for w in (self.lyric_label, self.sub, self.title) if w in self.shown), None)
        t = bool((self.state or {}).get("now"))
        for label, key in ((self.title, "title"), (self.sub, "sub"), (self.lyric_label, "lyric")):
            own = self.wait if key == "sub" and self.wait else self.full[key]
            loud = bool(passing) and label is place
            set_mark(label, "loud", loud)
            text = passing if loud else own
            if key == "title":
                self.place_title(text, heart=not loud)
            fm, room = label.fontMetrics(), max(10, label.width() - 1)
            brief = SHORTER.get(text) or (("Press play to start", "Press play", "") if key == "sub" and not t else ())
            if brief and not loud:
                text = next((x for x in (text, *brief) if fm.horizontalAdvance(x) <= room), text)
            shown = fm.elidedText(text, Qt.TextElideMode.ElideRight, room)
            if label.text() != shown:
                label.setText(shown)
            said = text or ("lyrics" if key == "lyric" else "")
            if label.accessibleName() != said:      # two long names can be cut to the same letters
                label.setAccessibleName(said)
            does = "" if loud else \
                "the song's menu: like, queue, playlists" if key == "title" and t else \
                self.tip("all lyrics", "lyrics_view") if key == "lyric" and text else \
                "open the artist" if key == "sub" and self.has_links and not self.wait else ""
            set_tip(label, tip_text(text if shown != text else "", does))

    def say_bare(self, text: str) -> None:
        """At the foot of the picture that stands alone: a message for a moment, or what went wrong."""
        note = self.bare_note
        if not (self.mini and self.bare and text):
            note.hide()
            return
        note.setText(note.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(40, self.width() - 40)))
        note.adjustSize()
        note.move((self.width() - note.width()) // 2, self.height() - note.height() - 8)
        note.show()
        note.raise_()

    def fit_text(self, label, key: str) -> None:
        """Kept for callers: the label's words cut to its width with an
        ellipsis (a QLabel would cut mid-letter), the whole as the tooltip."""
        self.say()

    def place_title(self, text: str, heart: bool = True) -> None:
        """The name as wide as it is, the heart right after it; a long name
        gives way to the heart."""
        if self.title_room is None or self.title not in self.shown:
            self.heart.hide()
            return
        x, y, room, h = self.title_room
        fm = self.title.fontMetrics()
        hw = self.heart.room()
        need = fm.horizontalAdvance(text) + 2
        heart = heart and self.liked is not None and room >= hw + min(need, 9 * fm.averageCharWidth())
        w = min(need, room - (hw if heart else 0))
        rect = (x, y, max(TARGET, w), h)
        if self.title.geometry().getRect() != rect:
            self.title.setGeometry(*rect)
        if heart:
            self.heart.setGeometry(x + rect[2], y, hw, h)
        self.heart.setVisible(heart)

    def set_wait(self, text: str = "") -> None:
        """A song is on its way: `text` in the artists' place, the position
        held at the start until set_wait("")."""
        if text != self.wait:
            self.wait = text
            self.say()
            self.tick()

    def set_trouble(self, text: str, words: list = ()) -> None:
        """What went wrong, for as long as it is so, in the lyric line's
        place (the artists' where there is none), with words that do
        something about it: [(action, label)], sent through `action`. One
        that does not fit there gets a second line, where the time bar is:
        nothing sounds that it could show. "" takes it away."""
        words = list(words) if text else []
        if (text, words) == (self.trouble_text, [(w.action, w.text()) for w in self.trouble_words]):
            return
        for w in self.trouble_words:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        self.trouble_text = text
        self.trouble_words = [Word(label, act, self) for act, label in words]
        for w in self.trouble_words:
            w.setProperty("main", "true")       # bright: it is what to do next
            w.clicked.connect(lambda _=False, a=w.action: self.action.emit(a))
        self.relayout()

    def set_starting(self, text: str) -> None:
        """What to say while there is no state from the player ("Starting
        the player..."); "" when nobody is starting it: it is not running."""
        if text != self.starting or not self.full["title"]:     # (a bar that never had a state says nothing yet)
            self.starting = text
            if self.state is None:
                self.show_state(None, fresh=False)

    def set_volume_muted(self, before: int = 0) -> None:
        """The sound was switched off and was at `before` (0: it is not
        off): the value reads "muted" while the volume is 0."""
        self.muted_from = int(before or 0)
        self.render_volume()

    def is_muted(self) -> bool:
        return bool(self.muted_from) and self.volume() == 0

    def volume(self):
        st = self.state or {}
        now = st.get("now") or {}
        return now.get("volume") if now.get("uri") else st.get("volume")

    def render_volume(self) -> None:
        vol = self.volume()
        if vol and vol != self.muted_from:
            self.muted_from = 0                 # turned up again (an older report of the old volume is not that)
        text = "" if vol is None else "muted" if self.is_muted() else f"{vol}%"
        if self.vol_value.text() != text:
            self.vol_value.setText(text)
            for w in (self.vol_label, self.vol_value):
                w.setAccessibleName(f"volume, {text}" if text else "volume")
            self.vol_bar.setAccessibleDescription(text)
            self.render_tips()
        if not self.vol_bar.dragging:       # the hand on the bar wins over an older volume echoed back
            self.vol_bar.set_fraction(0 if vol is None else vol / 100)

    def wheelEvent(self, event) -> None:
        """The wheel anywhere else on the bar changes the volume (the mini
        card has no volume bar)."""
        notches = self.notches.add(event)
        if notches:
            self.volume_by.emit(notches)
        event.accept()

    # ---------- the hand on the bar, songs held over it ----------

    def on_held(self, on: bool) -> None:
        """While the song bar is dragged the time says where it would go on;
        in a form without the times a tooltip does."""
        set_mark(self.pos_label, "held", on)
        self.tick()
        if self.pos_label not in self.shown:
            if on:
                self.bar.show_tip(self.bar.fraction * self.bar.width())
            else:
                self.bar.tip_shown = False
                QToolTip.hideText()

    def cancel_drag(self) -> bool:
        """Lets go of a bar without seeking; True if one was held. (Esc and
        a right press do it by themselves.)"""
        return self.bar.cancel_drag() or self.vol_bar.cancel_drag()

    def set_drop(self, on: bool) -> None:
        if on != self.drop_on:
            self.drop_on = on
            self.say()
            self.update()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(MIME):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.set_drop(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if self.drop_on:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dragLeaveEvent(self, event) -> None:
        self.set_drop(False)

    def dropEvent(self, event) -> None:
        self.set_drop(False)
        got = read(event.mimeData())
        if got and got[0]:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.songs_dropped.emit(got[0])
        else:
            event.ignore()

    # ---------- the video ----------

    def set_form(self, form: str) -> None:      # kept for callers; the form follows the size now
        self.relayout()

    def on_picture(self, w) -> bool:
        """Whether this widget is the mini-player's big picture, or stands on it."""
        return any(p is not None and (p is w or p.isAncestorOf(w)) for p in (self.big, self.video_host))

    def set_video(self, host) -> None:
        """The video's host, or the visuals, takes the big cover's place (the tall form), the
        lyrics drawn over it; None puts the cover back."""
        if host is self.video_host:
            return
        if self.video_host is not None:
            self.video_host.hide()
        self.video_host = host
        if host is not None:
            host.setParent(self)
            host.lower()
        self.big.set_transparent(host is not None, host is not None and host.objectName() == "stage")
        self.big.raise_()
        self.relayout()

    def set_video_on(self, on: bool, lit: bool = None) -> None:
        self.video_word.set_on(on if lit is None else lit)
        if not on:
            self.video_frame = None
            self.show_cover()

    def show_cover(self) -> None:
        """The picture, or a quiet square in its place: what stands beside
        it keeps its place while a picture is on its way, or there is none."""
        self.cover.setPixmap(self.pixmap if self.pixmap is not None else QPixmap())
        set_mark(self.cover, "empty", self.pixmap is None)

    def show_video_frame(self, image) -> None:
        """A frame of the video for the small cover (the video is on)."""
        self.video_frame = image
        if self.cover.isVisible():
            side = self.cover.width()
            self.cover.setPixmap(QPixmap.fromImage(image.scaled(
                side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.FastTransformation)))

    def on_big_lines(self) -> None:
        if self.mini:
            self.relayout()                 # the card has the lyrics above it, or the lyric line, or neither

    # ---------- layout ----------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.relayout()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.relayout()

    def measure(self) -> None:
        """Every length the layout uses, from the fonts."""
        self.title.ensurePolished()
        fm = self.title.fontMetrics()
        self.char = max(4, fm.horizontalAdvance("0"))
        self.line = max(fm.height(), self.sub.fontMetrics().height(), self.lyric_label.fontMetrics().height())
        # a word owns half the space to its neighbours: no gap between two that answers nothing
        self.word_w = {w: w.sizeHint().width() + 6 for w in
                       (*self.words.values(), self.video_word, self.visuals_word, self.bare_word, self.mini_word, *self.trouble_words)}
        self.pitch = max(TARGET, self.line + 6, self.words["next_track"].sizeHint().height())
        self.side = max(8, round(self.line * 0.67))         # the edge the band and the lists keep to: 12 at 11 pt
        self.gap = max(8, round(self.char * 1.3))
        word = self.words["next_track"]                     # the empty part of a word before its letters
        self.pad = (self.word_w[word] - word.fontMetrics().horizontalAdvance(word.text())) // 2
        self.time_w = self.time_chars * self.char + 2
        self.value_w = 5 * self.char + 2                    # "muted", "100%"
        self.big_step = self.char / 9                       # 1 at the usual text size

    def words_w(self, actions) -> int:
        return sum(self.word_w[self.words[a]] for a in actions)

    def rows_high(self, n: int, air: int = 8) -> int:
        return (n - 1) * self.pitch + self.line + 2 * air

    def relayout(self) -> None:
        self.measure()
        W, H = self.width(), self.height()
        self.card_h = card_h = self.rows_high(3)
        if not self.mini and (self.minimumHeight() != card_h or self.maximumHeight() != card_h):
            self.setFixedHeight(card_h)             # a resize follows and lays out again
            if self.height() != H:
                return
        if W < 40 or H < 16:
            return
        self.form = form = "tall" if self.mini and self.bare else "card" if not self.mini else "strip" if H < card_h - 6 else \
            "tall" if (H >= TALL_MIN_H and W >= TALL_MIN_W) or (
                self.wants_picture and H - self.rows_high(3) >= VIDEO_MIN_H) else "card"
        self.shown = set()
        self.big.set_plain(self.mini and form != "tall")
        if form == "strip":
            self.layout_strip(W, H)
        elif self.mini and self.bare:
            for w in (self.video_host, self.big):
                if w is not None:
                    self.put(w, 0, H / 2, W, H)
        elif not self.mini:
            self.layout_card(W, H)
        else:
            self.layout_mini(W, H)
        for w in self.children():
            if isinstance(w, QWidget) and w not in (self.heart, self.bare_note):
                w.setVisible(w in self.shown)
        self.say()
        if self.video_frame is not None and self.cover.isVisible():
            self.show_video_frame(self.video_frame)

    def put(self, w, x, y_mid, width, height=None) -> None:
        """A part with its middle on this height, one row high unless said."""
        height = self.pitch if height is None else height
        if isinstance(w, Bar) and w.height() != int(height):
            w.setFixedHeight(int(height))
        w.setGeometry(int(x), int(y_mid - height / 2), int(max(1, width)), int(height))
        self.shown.add(w)

    def put_title(self, x, y_mid, width) -> None:
        self.title_room = (int(x), int(y_mid - self.pitch / 2), int(max(40, width)), self.pitch)
        self.put(self.title, x, y_mid, max(40, width))

    def put_words(self, x, y_mid, actions) -> float:
        for a in actions:
            w = self.words[a]
            self.put(w, x, y_mid, self.word_w[w])
            x += self.word_w[w]
        return x

    def put_right(self, right, y_mid, words) -> float:
        """Words that end at this edge (their letters do); returns where
        the first begins."""
        x = right + self.pad
        for w in reversed(words):
            x -= self.word_w[w]
            self.put(w, x, y_mid, self.word_w[w])
        return x

    def put_bar(self, x, y_mid, width, times: bool, edge: bool = False) -> None:
        """edge: the times start and end at the edges the lines above keep to."""
        if times:
            self.dur_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignRight if edge else
                                                                         Qt.AlignmentFlag.AlignLeft))
            self.pos_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignLeft if edge else
                                                                         Qt.AlignmentFlag.AlignRight))
            self.put(self.pos_label, x, y_mid, self.time_w)
            self.put(self.dur_label, x + width - self.time_w, y_mid, self.time_w)
            x, width = x + self.time_w + 8, width - 2 * (self.time_w + 8)
        self.put(self.bar, x, y_mid, width)

    def volume_w(self, label: bool) -> int:
        return (self.label_w() if label else 0) + 10 * self.char + 8 + self.value_w

    def label_w(self) -> int:
        return 6 * self.char + 10

    def put_volume(self, right, y_mid, label: bool) -> None:
        x = right - self.volume_w(label)
        if label:
            self.put(self.vol_label, x, y_mid, self.label_w())
            x += self.label_w()
        self.put(self.vol_bar, x, y_mid, 10 * self.char)
        self.put(self.vol_value, right - self.value_w, y_mid, self.value_w)

    def split_trouble(self, rooms: list) -> tuple:
        """What went wrong over lines this wide: (the text of each line as it
        is shown, the words that help behind the last one, whether all of it
        is there). The first word always has its place, the others where 20
        letters of the text have one too; a text that is too long ends in
        dots, on the line before where the last one has no room for any."""
        self.trouble.ensurePolished()
        fm = self.trouble.fontMetrics()

        def wide(some: str) -> int:
            return fm.horizontalAdvance(some) + 2
        rest = " ".join(self.trouble_text.split())
        least = min(wide(rest), 20 * self.char) if len(rooms) == 1 else 0
        words, left = [], rooms[-1] + self.pad                  # the last word's letters end at the edge
        for w in self.trouble_words:
            if self.word_w[w] <= left - (least if words else 0):
                words.append(w)
                left -= self.word_w[w]
        if not words:
            left = rooms[-1]
        lines = []
        for room in rooms[:-1]:
            line = rest
            while wide(line) > room and " " in line:
                line = line[:line.rindex(" ")]
            while wide(line) > room and len(line) > 1:      # no spaces in it (Japanese, an address)
                line = line[:-1]
            lines.append(line)
            rest = rest[len(line):].lstrip()
        for n in range(len(words) - 1, 0, -1):          # the end of the reason before the last words ("next" is above)
            more = rooms[-1] + self.pad - sum(self.word_w[w] for w in words[:n])
            if left < wide(rest) <= more:
                words, left = words[:n], more
        whole = not rest or wide(rest) <= left
        if not whole and left < 4 * self.char:
            rest = ""
            if lines:
                lines[-1] = fm.elidedText(lines[-1] + "\u2026" * 3, Qt.TextElideMode.ElideRight, int(rooms[-2]) - 2)
        elif not whole:
            rest = fm.elidedText(rest, Qt.TextElideMode.ElideRight, int(left) - 2)
        return [*lines, rest], words, whole and len(words) == len(self.trouble_words)

    def put_trouble(self, places: list) -> None:
        """What went wrong, with its words, over these lines: [(x, the
        middle's height, room)]."""
        lines, words, whole = self.split_trouble([room for _x, _y, room in places])
        fm = self.trouble.fontMetrics()
        for label, text, (x, y_mid, _room) in zip((self.trouble, self.trouble_more), lines, places):
            label.setText(text)
            label.setAccessibleName(self.trouble_text if label is self.trouble else text)
            set_tip(label, "" if whole else tip_text(self.trouble_text))
            if text:
                width = fm.horizontalAdvance(text) + 2
                self.put(label, x, y_mid, width)
                x += width
            else:
                x -= min(self.pad, self.gap)    # the first word's letters stand where the text would
        for w in words:
            self.put(w, x, y_mid, self.word_w[w])
            x += self.word_w[w]

    def layout_card(self, W, H) -> None:
        """The whole window's bar, in columns: the cover and the song's
        lines; the control words over the bar; on the right "video mini"
        over the volume. The middle stands in the middle of the window as
        soon as the name has room enough beside it."""
        M, GAP, char = self.side, self.gap, self.char
        cover = min(H - 14, self.rows_high(3, 0))
        corner = self.word_w[self.video_word] + self.word_w[self.mini_word] - self.pad
        only_mini = max(self.word_w[self.mini_word] - self.pad, self.value_w)
        # the least room for the name, what the right column holds, the words, the cover: given up in this order
        steps = [(20, max(self.volume_w(True), corner), "label", ALL_WORDS, cover),
                 (13, max(self.volume_w(False), corner), "volume", ALL_WORDS, cover),
                 (13, corner, "corner", ALL_WORDS, cover), (12, only_mini, "mini", ALL_WORDS, cover),
                 (12, only_mini, "mini", NAV, cover), (12, only_mini, "mini", NAV, 0), (12, 0, "", NAV, 0),
                 (8, 0, "", ("toggle_play",), 0)]
        for name, right_w, right, words, cover in steps:
            words_w = self.words_w(words)
            left_min = name * char + (cover + GAP if cover else 0)
            if 2 * M + left_min + GAP + words_w + (GAP + right_w if right_w else 0) <= W:
                break
        end = W - M - (right_w + GAP if right_w else 0)             # where the middle column must stop
        middle_w = max(words_w, min((end - M) * 0.5, max(560 * self.big_step, W * 0.42)))
        middle_w = min(middle_w, end - M - left_min - GAP) if end - M - left_min - GAP >= words_w else words_w
        x = M + (cover + GAP if cover else 0)
        at_least = x + 36 * char + GAP                      # room for a long name before that
        mx = int(min(end - middle_w, max((W - middle_w) / 2, at_least)))
        name_w = mx - GAP - x
        # the rows' heights: two in the middle, or three with the lyric line; what went wrong takes the lowest
        # one, needs it more room the time bar's too, then the volume's, and only where that is not enough a
        # third row: the words above it stand still as long as they can
        rows, over_bar, trouble = 3 if self.line_wanted() else 2, False, []
        low, wide = W - M - x, end - x
        if self.trouble_text:
            ways = [(3, False, [low])] if rows == 3 else [(2, False, [name_w]), (2, True, [wide]), (2, True, [low])]
            for rows, over_bar, trouble in (*ways, (3, True, [wide, low])):
                if self.split_trouble(trouble)[2]:
                    break
        y0 = (H - self.rows_high(rows, 0)) / 2 + self.line / 2      # the middle of the first line
        y1, y2 = y0 + self.pitch, y0 + 2 * self.pitch
        if cover:
            self.put(self.cover, M, H / 2, cover, cover)
        self.put_title(x, y0, name_w)
        if trouble:
            self.put_trouble([(x, y, room) for y, room in zip((y1, y2)[rows - 1 - len(trouble):], trouble)])
        elif rows == 3:
            self.put(self.lyric_label, x, y2, W - M - x)
        if not trouble or (rows == 3 and not over_bar):
            self.put(self.sub, x, y1, name_w)
        self.put_words(mx + (middle_w - words_w) / 2, y0, words)
        if not over_bar:
            self.put_bar(mx, y1, middle_w, middle_w >= 2 * self.time_w + 16 + 8 * char)
        if right in ("label", "volume", "corner"):
            self.put_right(W - M, y0, [self.video_word, self.mini_word])
        elif right == "mini":
            self.put_right(W - M, y0, [self.mini_word])
        if rows == 2 and trouble == [low]:
            return                                          # (no volume: the reason stands there)
        if right in ("label", "volume"):
            self.put_volume(W - M, y1, label=right == "label")
        elif right:
            self.put(self.vol_value, W - M - self.value_w, y1, self.value_w)

    def layout_mini(self, W, H) -> None:
        """The mini-player's card, rows on top of each other: the name has
        the first to itself ("back" at its end), then the artists, the
        words, the bar with the volume, the lyric line. Low windows put the
        artists and the words on one row. With five rows or more to spare
        the card stands at the bottom and the lyrics themselves above it;
        in the tall form the big picture does."""
        M, GAP, pitch, char = self.side, self.gap, self.pitch, self.char
        tall = self.form == "tall"
        fits = max(3, int((H - 10 - self.line) // pitch) + 1)
        trouble = bool(self.trouble_text)
        above = tall or (self.big.show_lines() and H - self.rows_high(5 if trouble else 4) >= 5 * pitch)
        line = trouble or (self.line_wanted() and not (above and self.big.show_lines()))    # not the same words twice
        if tall:
            plan = ["both", "bar"]
        elif fits - line >= 4:
            plan = ["artists", "words", "bar"]
        elif fits >= 4 or not trouble:
            plan, line = ["both", "bar"], line and fits >= 4            # three rows: the lyric line goes first
        else:
            plan, line = ["words"], True                                # what went wrong, in the artists' place
        plan = ["line", *plan] if plan == ["words"] else plan + (["line"] if line else [])
        n = 1 + len(plan)
        air = 8 if H >= self.rows_high(n) else 5
        block = self.rows_high(n, 0)
        top = H - air - block if above else (H - block) / 2
        if above:
            if tall and self.video_host is not None:
                self.put(self.video_host, 0, (top - air) / 2, W, int(top - air))
            self.put(self.big, 0, (1 + top - air) / 2, W, int(top - air - 1))
        bar_min = 2 * (self.time_w + 8) + 7 * char
        vol_w = GAP + self.volume_w(False)
        cover = min(int(block), self.rows_high(4, 0)) if not tall else 0
        if cover and W - 2 * M - cover - GAP < bar_min + vol_w:
            cover = 0                                   # the volume stays over the cover, as the user has it
        x = M
        if cover:
            self.put(self.cover, x, top + block / 2, cover, cover)
            x += cover + GAP
        right = W - M
        room = right - x
        video_w = self.word_w[self.video_word]
        bar_room = room - (vol_w if room >= bar_min + vol_w else 0)
        # too long for its own row: the time bar's too, right over it, and at last the volume's place in that
        rows = [room]
        if trouble and plan[-2:] == ["bar", "line"]:
            rows = next((r for r in ([room], [bar_room, room]) if self.split_trouble(r)[2]), [room, room])
        both = len(rows) == 2
        # what the window shows, and the way back: together at the end of the first row in every form, so no word
        # moves when the lyrics come or go. In a narrow window they give way, in this order
        corner = [self.visuals_word, self.video_word, self.bare_word, self.mini_word]
        name = 12 * char                        # (the same for every song: the words do not come and go with its length)
        for w in (self.bare_word, self.visuals_word, self.video_word):
            if sum(self.word_w[k] for k in corner) + name > room:
                corner.remove(w)
        aside = [w for w in (self.video_word,) if w not in corner]          # it finds a place further down
        edge = self.put_right(right, top + self.line / 2, corner)
        self.put_title(x, top + self.line / 2, edge - x)
        for i, what in enumerate(plan, 1):
            y = top + self.line / 2 + i * pitch
            if what == "artists":
                self.put(self.sub, x, y, (self.put_right(right, y, aside) if aside else right) - x)
            elif what in ("words", "both"):             # both: the artists, and the words after them
                taken = 14 * char if what == "both" else 0
                words = next((ws for ws in (ALL_WORDS, NAV) if self.words_w(ws) + taken <= room), ("toggle_play",))
                if words == ("toggle_play",) and self.words_w(NAV) - 2 * self.pad <= room:
                    words, what = NAV, "words"          # the artists go before previous and next do
                words_w = self.words_w(words)
                wx = x + (room - words_w) / 2 if what == "words" else \
                    right + (self.pad if words is not ALL_WORDS else 0) - words_w
                self.put_words(wx, y, words)
                if what == "both":
                    self.put(self.sub, x, y, wx - x)
            elif what == "bar":
                if not both:
                    self.put_bar(x, y, bar_room, bar_room >= bar_min, edge=True)
                if bar_room < room and not (both and rows[0] == room):
                    self.put_volume(right, y, label=False)
            elif trouble:
                self.put_trouble([(x, y - pitch * (len(rows) - 1 - k), r) for k, r in enumerate(rows)])
            elif aside and "both" in plan and room >= 24 * char + video_w:
                self.put(self.lyric_label, x, y, self.put_right(right, y, aside) - x)
            else:
                self.put(self.lyric_label, x, y, room)

    def layout_strip(self, W, H) -> None:
        """One row: cover, the song (the artists under it when two lines
        fit), previous / pause / next, the time and the bar, the volume,
        "back"."""
        M, GAP, char, y = self.side, self.gap, self.char, H / 2
        two = H >= self.pitch + self.line + 4
        trouble = bool(self.trouble_text)
        cover = min(self.rows_high(3, 0), H - 8) if H >= 32 else 0
        text_min = 8 * char + 3
        help_w = sum(self.word_w[w] for w in self.trouble_words)
        if trouble:
            text_min += help_w
        bar_min = 7 * char
        # the parts beside the name and the play words, in the order they are given up
        parts = {"video": self.word_w[self.video_word], "volume word": self.label_w(),
                 "volume": self.volume_w(False) + GAP,
                 "all words": self.words_w(ALL_WORDS) - self.words_w(NAV),
                 "times": 2 * (self.time_w + 8), "back": self.word_w[self.mini_word], "cover": cover + GAP}
        keep = dict(parts)
        if not cover:
            del keep["cover"]
        if W < 760 * self.big_step:
            del keep["video"], keep["volume word"], keep["volume"]
        if trouble:
            keep.pop("times")
        if W < 620 * self.big_step:
            del keep["all words"]
        room = W - 2 * M
        words, bar = self.words_w(NAV), 0 if trouble else bar_min + GAP      # nothing sounds then: the reason's
        for k in parts:                                 # a name of 8 letters is worth the cover, not the volume
            most = text_min + {"back": 0, "cover": 0, "times": 6, "volume": 10, "all words": 10}.get(k, 14) * char
            if most + GAP + words + bar + sum(keep.values()) <= room:
                break
            keep.pop(k, None)
        if text_min + GAP + words + bar + sum(keep.values()) > room:
            bar = 0                                     # too narrow for the bar: previous and next stay
            words -= self.pad                           # the last word's letters end at the edge
            text_min -= 2 * char
        if trouble and self.trouble_words:              # what split_trouble gives the reason and its first word
            text_min = min(text_min, 20 * char + self.word_w[self.trouble_words[0]])
        order = ALL_WORDS if "all words" in keep else NAV
        if text_min + GAP + words + bar + sum(keep.values()) > room:
            order, words = ("toggle_play",), self.word_w[self.words["toggle_play"]]
        if trouble and text_min + GAP + words > room:   # what to do about it comes before everything else
            order, words = (), 0
        free = room - GAP - words - sum(keep.values()) - (GAP if bar else 0)
        text_w = free                                   # the bar gets what a name of some 24 letters leaves of it
        if bar:
            text_w = max(text_min, min(free * 0.45, 40 * char), min(free - bar_min, 24 * char))
        x = M
        if "cover" in keep:
            self.put(self.cover, x, y, cover, cover)
            x += cover + GAP
        y_name = y - self.pitch / 2 if two else y
        if two or not trouble:
            self.put_title(x, y_name, text_w)
        if trouble:
            self.put_trouble([(x, y + self.pitch / 2 if two else y, text_w)])
        elif two:
            self.put(self.sub, x, y + self.pitch / 2, text_w)
        x = self.put_words(x + text_w + GAP, y, order)
        if bar:
            x += GAP
            width = free - text_w + (2 * (self.time_w + 8) if "times" in keep else 0)
            self.put_bar(x, y, width, "times" in keep)
            x += width
        if "volume" in keep:
            x += GAP + self.volume_w("volume word" in keep)
            self.put_volume(x, y, label="volume word" in keep)
        ends = [w for k, w in (("video", self.video_word), ("back", self.mini_word)) if k in keep]
        if ends:
            self.put_right(W - M, y, ends)

    # ---------- state ----------

    def now(self) -> dict:
        """The track with its position advanced to this moment, or None."""
        t = (self.state or {}).get("now") if self.state else None
        if not t or not t.get("uri"):
            return None
        t = dict(t)
        if self.wait:
            t["position"] = 0               # asked for, not sounding yet
        elif not t.get("paused") and not t.get("resting"):      # (resting: asked for, not sounding yet)
            if t.get("local"):
                base = self.state_time - (self.state.get("state_age") or 0)
            else:
                base = t.get("fetched_at") or self.state_time
            t["position"] = min(t.get("duration") or 0, (t.get("position") or 0) + (time.time() - base) * 1000)
        return t

    def duration(self) -> int:
        return ((self.state or {}).get("now") or {}).get("duration") or 0

    def show_state(self, st, fresh: bool = True) -> None:
        """A state to show. fresh: it came now (from the daemon, or a local
        change that set the position to this moment); not fresh: the same
        state with a word changed (volume, shuffle, a like), so the clock its
        position runs on is kept (resetting it threw the bar and the lyrics
        back to the last report on every volume step)."""
        self.state = st
        if fresh:
            self.state_time = time.time()
        uri = ((st or {}).get("now") or {}).get("uri") or ""
        if uri != self.shown_uri:           # kept apart: the window changes the song inside the same state
            self.shown_uri = uri
            self.bar.cancel_drag()          # the place under the hand was one in the song before
        self.tick()
        t = self.now()
        play, shuffle, repeat = (self.words[a] for a in ("toggle_play", "toggle_shuffle", "cycle_repeat"))
        chars = max(5, len(fmt_ms(t.get("duration")))) if t else 5
        again, self.time_chars = chars != self.time_chars, chars
        self.big.set_paused(not t or bool(t.get("paused")))
        if not t:
            self.liked, self.has_links = None, False
            self.lyric = self.full["lyric"] = ""
            self.full["title"] = "Nothing playing" if st is not None else self.starting or NO_PLAYER
            key = self.key_words("toggle_play")
            self.full["sub"] = "" if st is None and self.starting else \
                LOG_IN if st is not None and st.get("logged_in") is False else \
                f"Press play{f' or {key}' if key else ''} to start{'' if st is not None else ' it'}"
            play.setText("play")
            shuffle.set_on(False)
            repeat.setText(REPEAT_TEXTS[0])
            repeat.set_on(False)
            if st is not None:
                self.render_volume()
        else:
            self.liked = like_state(t)
            self.full["title"] = " ".join((t.get("name") or "").split())        # one line, whatever is in it
            names = [a.get("name") if isinstance(a, dict) else a for a in t.get("artists") or []]
            self.full["sub"] = ", ".join(" ".join(str(n).split()) for n in names if n)
            self.has_links = any(isinstance(a, dict) and a.get("id")
                                 for a in (t.get("artist_links") or t.get("artists") or []))
            play.setText("play" if t.get("paused") else "pause")
            shuffle.set_on(bool(t.get("shuffle")))
            mode = t.get("repeat_mode") or 0
            repeat.setText(REPEAT_TEXTS[mode] if 0 <= mode < 3 else "repeat")
            repeat.set_on(mode != 0)
            self.render_volume()
        self.title.setCursor(Qt.CursorShape.PointingHandCursor if t else Qt.CursorShape.ArrowCursor)
        self.sub.setCursor(Qt.CursorShape.PointingHandCursor if self.has_links else Qt.CursorShape.ArrowCursor)
        for label in (self.cover, self.lyric_label):        # they open the song's lyrics
            label.setCursor(Qt.CursorShape.PointingHandCursor if t else Qt.CursorShape.ArrowCursor)
        self.heart.set_liked(self.liked)
        self.render_tips()
        if QAccessible.isActive():          # said with every report and every jump, not with every second
            t = t or {}
            self.bar.setAccessibleDescription(
                f"{fmt_ms(t.get('position'))} of {fmt_ms(t.get('duration'))}" if t else "")
        if again:
            self.relayout()
        else:
            self.say()

    def set_lyric(self, line: str) -> None:
        if line != self.lyric:
            self.lyric = self.full["lyric"] = line
            self.say()

    def set_cover(self, pixmap) -> None:
        self.pixmap = pixmap
        if self.video_frame is None:
            self.show_cover()
        self.big.set_backdrop(pixmap)

    def tick(self) -> None:
        if self.flash_text and time.time() >= self.flash_until:
            self.flash_text = ""
            self.say()
        t = self.now()
        pos, dur = (t.get("position") or 0, t.get("duration") or 0) if t else (0, 0)
        self.bar.set_scale(int(dur // 1000))
        if not self.bar.dragging:           # while dragged, the bar shows where the hand is
            self.bar.set_fraction(pos / dur if dur else 0.0)
        else:
            pos = self.bar.fraction * dur   # ...and the time says what place that is
        for label, text in ((self.pos_label, fmt_ms(pos)), (self.dur_label, fmt_ms(dur))):
            if label.text() != text:
                label.setText(text)


def pixmap_from_jpeg(data: bytes, side: int = 640):
    image = QImage.fromData(data, "JPEG")
    if image.isNull():
        return None
    return QPixmap.fromImage(image.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio,
                                          Qt.TransformationMode.SmoothTransformation))
