"""Motion: lists that glide under the mouse wheel, and none of it for
people who asked Windows for less (Settings, Accessibility, Visual effects,
Animation effects) or switched it off in the app.

Qt moves a list by three whole rows at a time, in one jump: the eye loses
the row it was on. Here each notch adds to a place the list is heading for,
and the scroll bar eases there in GLIDE_MS, fastest at the start: the first
step is drawn with the notch itself, so nothing waits for the motion, and it
never runs past its end.

What makes that cheap is the ground a list is drawn on: a stylesheet makes
Qt forget that the list covers it, and every pixel scrolled drew all of its
rows again (6 to 9 ms) instead of the strip that came into view (about 1).
An installed list fills its own ground, by key and by drag too.
"""

import ctypes
import sys
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QApplication

GLIDE_MS = 140                  # from the last notch to standing still
NOTCH = 120                     # one click of a wheel, in Qt's eighths of a degree
SPI_GETCLIENTAREAANIMATION = 0x1042
ASK_AGAIN_S = 5.0               # Windows' setting may change while the app runs

_override = None                # the app's own setting: True less motion, False motion, None as Windows says
_asked = (None, 0.0)            # (what Windows said, when)


# ---------- less motion ----------

def set_override(reduced) -> None:
    """The app's own setting: True (less motion), False (motion whatever
    Windows says) or None (as Windows says)."""
    global _override
    _override = None if reduced is None else bool(reduced)


def windows_reduces() -> bool:
    if sys.platform != "win32":
        return False
    on = ctypes.c_int(1)
    try:
        if not ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(on), 0):
            return False
    except (OSError, AttributeError):
        return False
    return not on.value


def reduced_motion() -> bool:
    """True: show the end of every movement at once."""
    global _asked
    if _override is not None:
        return _override
    now = time.monotonic()
    if _asked[0] is None or now - _asked[1] > ASK_AGAIN_S:
        _asked = (windows_reduces(), now)
    return _asked[0]


def duration(ms: int) -> int:
    """How long an animation of `ms` may take now: 0 with less motion."""
    return 0 if reduced_motion() else ms


# ---------- the wheel ----------

class _Glide(QObject):
    """One view's glide; a child of the view, so it goes when the view does.
    The way from `start` to `target` is a cubic curve that ends at rest; it
    starts at three times the average speed, the fastest that cannot run
    past the end, and a notch during a glide goes on at the speed there is."""

    def __init__(self, view: QAbstractScrollArea, owner: "SmoothScroll", solid: bool):
        super().__init__(view)
        self.solid, self.rows = solid, isinstance(view, QAbstractItemView)
        self.view, self.bar, self.owner = view, view.verticalScrollBar(), owner
        self.start = self.target = 0.0
        self.push = 0.0                 # the speed at the start, in pixels per whole glide
        self.began = 0.0
        self.rest = 0.0                 # the part of a pixel a fine wheel is still owed
        self.at = None                  # the current row (its index) when the glide began
        self.moving = False             # this very moment the bar is moved from here, by nobody else
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.step)
        self.bar.valueChanged.connect(self.moved)
        self.bar.sliderPressed.connect(self.stop)
        view.viewport().installEventFilter(self)
        self.fill()

    def fill(self) -> None:
        """The view's ground filled by itself (the module's docstring); asked
        at every move, since each new stylesheet or focus mark undoes it."""
        if self.solid and not self.view.viewport().autoFillBackground():
            self.view.viewport().setAutoFillBackground(True)

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Wheel:
            return self.wheel(event)
        if kind == QEvent.Type.MouseButtonPress:
            self.stop()                 # a click means the row that is under the mouse now
        return False

    def current(self):
        """The row the keys are on, by its place; nothing in a plain scroll area."""
        return self.view.currentIndex() if self.rows else None

    def notch_pixels(self) -> float:
        """How far one notch goes: Windows' number of lines, never more than
        a page (its "one screen at a time" is a number below 0)."""
        lines, page = QApplication.wheelScrollLines(), self.bar.pageStep()
        return page if lines < 0 else min(lines * self.bar.singleStep(), page)

    def wheel(self, event) -> bool:
        """True: taken. What is not ours to do goes on to Qt: a touchpad
        that sends pixels, sideways and zooming wheels, a list that stands
        at its end (the page around it scrolls then)."""
        delta, bar = event.angleDelta(), self.bar
        if not event.pixelDelta().isNull():
            self.stop()
            return False
        if event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier or not delta.y() or abs(delta.x()) > abs(delta.y()):
            return False
        if self.at != self.current():
            self.stop()                 # a key chose another row since: what was left of the glide is void
        going = self.timer.isActive()
        pixels = -delta.y() / NOTCH * self.notch_pixels()
        here = float(bar.value())
        end = bar.maximum() if pixels > 0 else bar.minimum()
        if not pixels or (here == end and not (going and self.target == end)):
            return False
        event.accept()
        onward = going and (self.target - here) * pixels > 0
        if delta.y() % NOTCH and not onward:    # a fine wheel or a touchpad: smooth by itself, so it leads directly
            self.stop()                         # (during a glide its bit is added to the way still to go)
            whole = int(self.rest + pixels)
            self.rest += pixels - whole
            self.put(here + whole)
            return True
        self.rest = 0.0
        # notches add up; one the other way counts from where the list is, not from where it was heading
        target = min(bar.maximum(), max(bar.minimum(), (self.target if onward else here) + pixels))
        if reduced_motion():
            self.stop()
            self.put(target)
            self.owner.settled.emit(self.view)
            return True
        now, frame = time.perf_counter(), self.frame_ms()
        far = target - here
        speed = self.speed(now) if onward else 0.0
        self.start, self.target = here, target
        if onward:
            self.push = max(1.5 * abs(far), min(3 * abs(far), abs(speed))) * (1 if far > 0 else -1)
            self.began = now
        else:
            self.at = self.current()
            self.push, self.began = 3 * far, now - frame / 1000     # the first step shows with the notch
        if not going:
            self.timer.start(frame)
        self.step()
        return True

    def frame_ms(self) -> int:
        """One picture of the screen this view is on (6 ms at 144 Hz)."""
        screen = self.view.screen()
        rate = screen.refreshRate() if screen is not None else 60.0
        return max(4, int(1000 / max(30.0, rate)))

    def speed(self, now: float) -> float:
        u = min(1.0, (now - self.began) * 1000 / GLIDE_MS)
        return self.push * (3 * u * u - 4 * u + 1) + (self.target - self.start) * 6 * u * (1 - u)

    def step(self) -> None:
        if self.at != self.current():   # chosen by key and already in view: the bar did not move, but the row must stay
            self.stop()
            return
        u = (time.perf_counter() - self.began) * 1000 / GLIDE_MS
        if u >= 1:
            self.timer.stop()
            self.put(self.target)
            self.owner.settled.emit(self.view)
            return
        way = self.push * u * (1 - u) ** 2 + (self.target - self.start) * u * u * (3 - 2 * u)
        self.put(self.start + way)

    def put(self, value: float) -> None:
        value, before = round(value), self.bar.value()
        if value == before:
            return
        self.fill()
        self.moving = True
        try:
            self.bar.setValue(value)
        finally:
            self.moving = False
        if self.bar.value() != before:
            self.owner.scrolled.emit(self.view)

    def moved(self, _value: int) -> None:
        self.fill()
        if not self.moving:             # a key brought another row into view, the bar was dragged, the list changed
            self.stop()

    def stop(self) -> None:
        """Stand still where the list is now."""
        if self.timer.isActive():
            self.timer.stop()
            self.owner.settled.emit(self.view)


class SmoothScroll(QObject):
    """install(view) for every list or scroll area whose wheel should glide;
    one SmoothScroll serves the whole app."""
    scrolled = Signal(object)           # the view, after every step: what depends on the row under the mouse
    settled = Signal(object)            # the view, once it stands still again

    def install(self, view: QAbstractScrollArea, solid: bool = True) -> None:
        """An item view is set to scroll by pixels (by rows there is nothing
        to glide over). Its own wheelEvent is not asked any more, except for
        what a glide leaves to Qt. solid=False: a list whose ground lets
        something shine through."""
        if self.glide(view) is not None:
            return
        rows = isinstance(view, QAbstractItemView)
        if rows:
            view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        view.wheel_glide = _Glide(view, self, solid and rows)

    @staticmethod
    def glide(view: QAbstractScrollArea):
        """Kept on the view itself: a closed page leaves nothing behind here."""
        return getattr(view, "wheel_glide", None)

    def stop(self, view: QAbstractScrollArea) -> None:
        """End a glide now, where it is. (A row chosen by key does so by itself.)"""
        glide = self.glide(view)
        if glide is not None:
            glide.stop()

    def gliding(self, view: QAbstractScrollArea) -> bool:
        glide = self.glide(view)
        return glide is not None and glide.timer.isActive()
