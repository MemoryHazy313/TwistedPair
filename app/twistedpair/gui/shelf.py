"""A shelf: things side by side as cards, a cover with two lines under it
(Home: go on listening, new releases). A list like the others for the keys,
the menus and a screen reader; only drawn another way.
"""

import time

from PySide6.QtCore import QEvent, QTimer, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import QAbstractItemView, QListView, QListWidget, QSizePolicy, QStyle, QStyledItemDelegate

from .head import larger
from .theme import text_edge

AGAIN_S = 15.0          # a picture that did not come is asked for again after this long
COVER_EM, GAP_EM = 14, 1.8              # a card's cover and what stands between two, in characters


def blank(palette) -> QColor:
    """Where a picture is missing: a square a little off the background, in every theme."""
    a, b = palette.color(QPalette.ColorRole.Base), palette.color(QPalette.ColorRole.Text)
    return QColor.fromRgbF(*(x * 0.88 + y * 0.12 for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def picture(covers, url: str, view):
    """The cover, or None: it is on its way and the view is drawn again with it."""
    if covers is None or not url:
        return None
    pix = covers.have(url)
    if pix is None and time.monotonic() >= view.asked_for.get(url, 0):
        view.asked_for[url] = time.monotonic() + AGAIN_S        # one that fails is not asked for with every frame

        def here(_url, p, v=view) -> None:
            if p is not None:
                v.asked_for.pop(url, None)      # it may be dropped from memory later: then it is asked for anew
                v.viewport().update()
            else:                               # another look after a while (the player was starting, the net was away)
                QTimer.singleShot(int(AGAIN_S * 1000) + 100, v.viewport(), v.viewport().update)
        covers.get(url, here)
    return pix


class CardDelegate(QStyledItemDelegate):
    PARTS = int(Qt.ItemDataRole.UserRole) + 7   # the same as RowDelegate's: (name, quiet, right, tone)

    def sizeHint(self, option, index):
        return self.parent().card()

    def paint(self, p, option, index) -> None:
        view = self.parent()
        name, quiet, *_ = index.data(self.PARTS) or ("", "", "", "")
        x = index.data(Qt.ItemDataRole.UserRole) or {}
        r, side = option.rect, view.side()
        fm = QFontMetrics(option.font)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected) and view.hasFocus()
        over = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        cover = QRect(r.x(), r.y(), side, side)
        pix = picture(view.covers, larger(x.get("image")), view)
        if pix is None:
            p.fillRect(cover, blank(option.palette))
            big = QFont(option.font)
            big.setPixelSize(max(12, side // 3))
            p.setFont(big)
            liked = x.get("opens") == "liked"
            p.setPen(option.palette.color(QPalette.ColorRole.Accent if liked else QPalette.ColorRole.PlaceholderText))
            p.drawText(cover, int(Qt.AlignmentFlag.AlignCenter), "\u2665" if liked else (x.get("name") or name or "?")[:1].upper())
        else:
            s = min(pix.width(), pix.height())
            p.drawPixmap(cover, pix, QRect((pix.width() - s) // 2, (pix.height() - s) // 2, s, s))
        accent = option.palette.color(QPalette.ColorRole.Accent)
        if chosen or over:
            p.setPen(Qt.PenStyle.NoPen)
            c = QColor(accent)
            for i in range(3 if chosen else 1):         # a frame inside the cover: nothing moves
                p.setPen(c)
                p.drawRect(cover.adjusted(i, i, -1 - i, -1 - i))
        bold = QFont(option.font)
        bold.setBold(True)
        fb = QFontMetrics(bold)
        y = r.y() + side + fm.height() // 3
        p.setFont(bold)
        p.setPen(accent if chosen else option.palette.color(QPalette.ColorRole.Text))
        p.drawText(QRect(r.x(), y, side, fm.height()), int(Qt.AlignmentFlag.AlignLeft),
                   fb.elidedText(name, Qt.TextElideMode.ElideRight, side))
        p.setFont(option.font)
        p.setPen(option.palette.color(QPalette.ColorRole.PlaceholderText))
        p.drawText(QRect(r.x(), y + fm.height(), side, fm.height()), int(Qt.AlignmentFlag.AlignLeft),
                   fm.elidedText(quiet, Qt.TextElideMode.ElideRight, side))
        p.restore()


class Shelf(QListWidget):
    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setAccessibleName(name)
        self.covers, self.asked_for = None, {}
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(False)
        self.setMouseTracking(True)
        self.setItemDelegate(CardDelegate(self))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setViewportMargins(text_edge(), 0, 0, 0)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self.setViewportMargins(text_edge(self.font().pointSize()), 0, 0, 0)    # under the headings' first letter

    def side(self) -> int:
        return round(COVER_EM * self.fontMetrics().horizontalAdvance("0"))

    def card(self) -> QSize:
        h = self.fontMetrics().height()
        return QSize(self.side() + round(GAP_EM * self.fontMetrics().horizontalAdvance("0")), self.side() + h // 3 + 2 * h + 4)

    def full_height(self) -> int:
        return self.card().height() + 2 * self.frameWidth()

    def wheelEvent(self, event) -> None:
        """Sideways moves the shelf, up and down is the page's."""
        across = event.angleDelta().x() or (event.angleDelta().y() if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 0)
        if across:
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - across)
            event.accept()
        else:
            event.ignore()
