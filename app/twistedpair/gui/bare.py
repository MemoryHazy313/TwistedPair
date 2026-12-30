"""The mini-player as its picture alone: no frame, no controls. A sheet nobody
sees lies over the picture and takes the mouse: dragged, it moves the window;
at an edge it changes its size; the wheel is the volume, a double click brings
the controls back, the right button has the rest."""

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtWidgets import QApplication, QWidget

from .lyrics import Notches

EDGE = 9                # pixels along the border that change the size
SMALLEST = (120, 68)

SHAPES = {(1, 0): Qt.CursorShape.SizeHorCursor, (0, 1): Qt.CursorShape.SizeVerCursor,
          (1, 1): Qt.CursorShape.SizeFDiagCursor, (1, -1): Qt.CursorShape.SizeBDiagCursor}


def resized(rect: QRect, across: int, down: int, dx: int, dy: int) -> QRect:
    """The window with the held edge moved: across, down: -1 left / top, 1 right / bottom, 0 neither."""
    left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    if across < 0:
        left = min(left + dx, right - SMALLEST[0] + 1)
    elif across > 0:
        right = max(right + dx, left + SMALLEST[0] - 1)
    if down < 0:
        top = min(top + dy, bottom - SMALLEST[1] + 1)
    elif down > 0:
        bottom = max(bottom + dy, top + SMALLEST[1] - 1)
    return QRect(left, top, right - left + 1, bottom - top + 1)


class Sheet(QWidget):
    volume = Signal(int)                # notches of the wheel
    controls = Signal()                 # a double click
    menu = Signal(object)               # the right button, where

    def __init__(self, window):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setMouseTracking(True)
        self.setAccessibleName("mini-player without controls")
        self.setAccessibleDescription("a double click brings the controls back, the right button shows a menu")
        self.notches = Notches()
        self.held = None                # (where the mouse was pressed, the window then, the edges held)

    def edges(self, at) -> tuple:
        across = -1 if at.x() < EDGE else 1 if at.x() >= self.width() - EDGE else 0
        return across, -1 if at.y() < EDGE else 1 if at.y() >= self.height() - EDGE else 0

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.held = event.globalPosition().toPoint(), self.window().geometry(), self.edges(event.position())

    def mouseMoveEvent(self, event) -> None:
        if self.held is None:
            across, down = self.edges(event.position())
            self.setCursor(SHAPES[(abs(across), across * down if across and down else abs(down))] if across or down
                           else Qt.CursorShape.ArrowCursor)
            return
        began, rect, (across, down) = self.held
        way = event.globalPosition().toPoint() - began
        if across or down:
            self.window().setGeometry(resized(rect, across, down, way.x(), way.y()))
        elif way.manhattanLength() >= QApplication.startDragDistance():
            handle = self.window().windowHandle()
            if handle is not None and QApplication.platformName() == "windows" and handle.startSystemMove():
                self.held = None        # Windows moves it from here on, and lets it stick to the screen's edges
            else:
                self.window().move(rect.topLeft() + way)

    def mouseReleaseEvent(self, _event) -> None:
        self.held = None

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.held = None
            self.controls.emit()

    def wheelEvent(self, event) -> None:
        n = self.notches.add(event)
        if n:
            self.volume.emit(n)
        event.accept()

    def contextMenuEvent(self, event) -> None:
        self.menu.emit(event.globalPos())
