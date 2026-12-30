"""The text size while the wheel turns. Laying the window out for another
size takes about 0.1 s (every widget is styled again, seen or not), which is
too long for every notch. So each part of the window is shown as a picture of
itself that grows and shrinks with the wheel, and the real thing takes its
place when the wheel rests (window.wheel_rested)."""

import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QWidget

GLIDE_S = 0.09          # from one notch's size to the next


class Part(QWidget):
    """One part of the window, as large as it is, its content scaled from the
    top left corner, or from the middle where it stands in the middle (the lyrics)."""

    def __init__(self, zoom, of: QWidget, middle: bool):
        super().__init__(zoom.window)
        self.middle = middle
        self.zoom, self.picture = zoom, of.grab()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(of.mapTo(zoom.window, of.rect().topLeft()).x(), of.mapTo(zoom.window, of.rect().topLeft()).y(),
                         of.width(), of.height())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), self.zoom.ground)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        k, ratio = self.zoom.scale, self.picture.devicePixelRatio()
        w, h = self.picture.width(), self.picture.height()
        wide, high = min(w, self.width() * ratio / k), min(h, self.height() * ratio / k)        # only what fits is drawn
        shown = QRectF((w - wide) / 2 if self.middle else 0, 0, wide, high)
        at = (self.width() - wide / ratio * k) / 2 if self.middle else 0
        p.drawPixmap(QRectF(at, 0, wide / ratio * k, high / ratio * k), self.picture, shown)
        p.end()


class Zoom:
    def __init__(self, window):
        self.window = window
        self.parts, self.ground, self.base = [], None, 0
        self.scale = self.begin = self.end = 1.0
        self.began = 0.0
        self.timer = QTimer(window)
        self.timer.setInterval(12)
        self.timer.timeout.connect(self.step)
        self.ending = QTimer(window)
        self.ending.setSingleShot(True)
        self.ending.timeout.connect(self.over)

    def to(self, size: int, now: int, parts, ground) -> None:
        """Glide to the look of this text size (now: the one it has).
        parts(): [(widget, from its middle)] that are pictures meanwhile."""
        self.ending.stop()
        if not self.parts:
            self.ground, self.scale, self.base = ground, 1.0, now
            self.parts = [Part(self, w, m) for w, m in parts() if w.isVisible() and w.width() > 1 and w.height() > 1]
            for part in self.parts:
                part.show()
                part.raise_()
        self.begin, self.end, self.began = self.scale, size / self.base, time.monotonic()
        self.timer.start()
        self.step()

    def step(self) -> None:
        f = min(1.0, (time.monotonic() - self.began) / GLIDE_S)
        self.scale = self.begin + (self.end - self.begin) * f * (2 - f)
        if f >= 1:
            self.timer.stop()
        for part in self.parts:
            part.update()

    def over_soon(self) -> None:
        """The window has the new size: a moment for its layout to come to rest behind the pictures."""
        self.ending.start(40)

    def over(self) -> None:
        """The real thing is there again."""
        self.timer.stop()
        parts, self.parts = self.parts, []
        for part in parts:
            part.hide()
            part.deleteLater()
