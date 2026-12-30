"""The dialogs: the key list (F1), the theme picker with live preview and
favourites, the first-run setup (Client ID and the login), and the small
cards the window asks with (a text, a question, a choice, the last
messages). Flat cards over the app, keys as everywhere: up / down, Enter
does it, Esc leaves. What the keys do has a word to click as well, and the
key beside it is one of the hand in use.

They are not modal in Qt's sense: a modal card never hears of a click beside
it. Behind watches the window instead: nothing behind a card can be clicked
or typed into, and a click there closes the card where nothing is lost.

Every size is measured in the font (letters and lines), so a card grows with
the text size, also while it is open.
"""

import random
import re
import time
import webbrowser

from PySide6.QtCore import QEvent, QEventLoop, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QAccessible, QAccessibleAnnouncementEvent, QColor, QCursor, QFont, QFontMetrics,
                           QGuiApplication, QPainter, QPalette, QPen, QTextLayout, QTextOption, QWindow)
from PySide6.QtWidgets import (QApplication, QDialog, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSizePolicy, QSpacerItem, QStyle, QStyledItemDelegate,
                               QStyleOptionFrame, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import themes
from . import keys as keymod, theme as thememod

LEFT_MIDDLE = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
SPOKEN = Qt.ItemDataRole.AccessibleTextRole
KIND = Qt.ItemDataRole.UserRole + 1         # how a cell of Rows is drawn: "", "quiet", "bad", "head", "note"


def cards_css(c, size: int = 11) -> str:
    """The rules for the words on the cards (theme.EXTRA_CSS). Lists, words
    to press and the edge are drawn by hand, in the same colours."""
    return f"""
    QLabel#card-title {{ font-weight: bold; }}
    QLabel#card-step {{ color: {c.accent}; font-weight: bold; }}
    QLabel#card-quiet {{ color: {c.muted}; }}
    QLabel#card-bad {{ color: {c.error}; font-weight: bold; }}
    QWidget#card-part {{ background: transparent; }}
    QDialog QLineEdit {{ selection-background-color: {c.selection_panel}; }}
    QDialog QLineEdit#card-box {{ padding-left: 0; padding-right: 0; }}
    """


if cards_css not in thememod.EXTRA_CSS:
    thememod.EXTRA_CSS.append(cards_css)


def colours_of(widget) -> thememod.Colours:
    """The colours the window around this widget wears now."""
    while widget is not None:
        c = getattr(widget, "colours", None)
        if isinstance(c, thememod.Colours):
            return c
        widget = widget.parentWidget()
    return thememod.colours("")


def speak(widget, text: str) -> None:
    """Text that appeared by itself, to a screen reader."""
    if text and QAccessible.isActive():
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(widget, text))


def breakable(text: str) -> str:
    """A text with a path or a very long word in it, for a label that wraps:
    it may break after each folder, and within the word (a label cuts what
    it cannot break)."""
    text = re.sub(r"([\\/])", "\\1\u200b", text)
    return re.sub(r"[^\s\u200b]{25,}", lambda m: re.sub(r"(.{8})", "\\1\u200b", m[0]), text)


def wrapped(text: str, font: QFont, width: int) -> tuple:
    """(the text laid out in this width, its height); a word longer than
    the line is broken, never cut."""
    layout = QTextLayout(text, font)
    option = QTextOption(Qt.AlignmentFlag.AlignLeft)
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    step, y = QFontMetrics(font).height(), 0
    layout.beginLayout()
    while (line := layout.createLine()).isValid():
        line.setLineWidth(max(1, width))
        line.setPosition(QPointF(0, y))
        y += step
    layout.endLayout()
    return layout, max(y, step)


class Card(QDialog):
    """A dialog that takes the app's keys for moving and leaving."""

    def __init__(self, parent, title: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setObjectName("card")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)     # the keys come here, not to the window behind
        self.keymap = parent.keymap if hasattr(parent, "keymap") else keymod.load_keymap()
        self.hand = getattr(parent, "hand", "right")        # the hand in use: whose keys the card names

    def cap(self, action: str, but: str = "") -> str:
        """The key for this action, of the hand in use (another than `but`)."""
        ks = [k for k in keymod.hand_keys(self.keymap, action, self.hand) if k != but]
        return keymod.keycap(ks[0]) if ks else ""

    def open_key(self) -> str:
        """The key that takes what the cursor is on. The right hand's is
        Enter, which a card takes whatever the keymap says."""
        return self.cap("open") if self.hand == "left" else "Enter"

    def leave_key(self) -> str:
        """Esc leaves every card; it is the left hand's, the right one has its own beside it."""
        own = self.cap("back", but="escape") if self.hand == "right" else ""
        return f"Esc or {own}" if own else "Esc"

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.focusWidget() is None:
            self.setFocus()

    def keyPressEvent(self, event) -> None:
        name = keymod.key_name(event)
        action = keymod.action_for(self.keymap, name)
        if action == "back" or name == "escape":
            self.reject()
        elif action == "up":
            self.move(-1)
        elif action == "down":
            self.move(1)
        elif action == "open" or name == "enter":
            self.pick()
        elif not self.own_key(name, action):
            super().keyPressEvent(event)

    def own_key(self, name: str, action) -> bool:
        return False

    def move(self, delta: int) -> None:
        pass

    def pick(self) -> None:
        self.accept()


# ---------- what the cards are made of ----------

class Behind(QObject):
    """Watches the window under a card. Presses, the wheel and typing there
    do nothing to it; the card hears of a press, keeps its place when the
    window moves, and goes when the window closes."""
    EATEN = {QEvent.Type.MouseMove, QEvent.Type.MouseButtonDblClick, QEvent.Type.Wheel, QEvent.Type.ContextMenu,
             QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride}

    def __init__(self, card, window):
        super().__init__(window)
        self.card, self.pressed = card, False
        self.windows = [window] + window.findChildren(QWindow)      # the video has a native window of its own
        for w in self.windows:
            w.installEventFilter(self)

    def stop(self) -> None:
        """The card is closed. By a press: the release still belongs to it."""
        self.card = None
        if not self.pressed:
            self.leave()

    def leave(self) -> None:
        for w in self.windows:
            try:
                w.removeEventFilter(self)
            except RuntimeError:            # that window is gone
                pass
        self.windows = []
        self.deleteLater()

    def eventFilter(self, obj, event) -> bool:
        t = event.type()
        if t == QEvent.Type.MouseButtonRelease and self.pressed:
            self.pressed = False
            if self.card is None:
                self.leave()
            return True
        if self.card is None:
            if t == QEvent.Type.MouseButtonPress:       # that release never came: this press is the window's own
                self.pressed = False
                self.leave()
            return False
        if t == QEvent.Type.MouseButtonPress:
            self.pressed = True
            self.card.pressed_outside()
            return True
        if t == QEvent.Type.KeyPress:       # the window came to the front by its title bar: the keys are the card's
            self.card.activateWindow()
            return True
        if t in (QEvent.Type.Move, QEvent.Type.Resize):
            QTimer.singleShot(0, self.card.place)
        elif t == QEvent.Type.Close:
            self.card.reject()
        return t in self.EATEN


class WindowCard(Card):
    """A flat card with a thin rule around it, over the middle of the
    window. Its size comes from its words: LETTERS wide, as high as they
    need. Up and down walk what can take the keys, Tab does too."""
    LETTERS = 58
    TALL = 26                               # lines: how high a card with a list may get over a low window

    def __init__(self, parent, title: str):
        super().__init__(parent, title)
        self.setModal(False)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAccessibleName(title)
        self.ensurePolished()               # the stylesheet's font, before anything is measured in it
        self.behind = None
        self.measured = self.gap = None
        self.column = QVBoxLayout(self)
        self.column.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.column.setSpacing(0)

    # ---------- measures ----------

    def letters(self, n: float) -> int:
        return round(self.fontMetrics().horizontalAdvance("0") * n)

    def lines(self, n: float) -> int:
        return round(self.fontMetrics().height() * n)

    def window_behind(self):
        return self.parentWidget().window() if self.parentWidget() is not None else None

    def screen_room(self) -> QRect:
        behind = self.window_behind()
        screen = QGuiApplication.screenAt(behind.frameGeometry().center()) if behind is not None else None
        return (screen or QGuiApplication.primaryScreen()).availableGeometry()

    def fit(self) -> None:
        """The size its words need, at the text size of now."""
        self.measured = self.font().toString()
        side, top = self.letters(2.5), self.lines(1)
        self.column.setContentsMargins(side, top, side, top)
        if self.gap is not None:
            self.gap.changeSize(0, self.lines(0.7))
        self.spread()
        room, behind = self.screen_room(), self.window_behind()
        over = max(behind.width() - self.letters(2), self.letters(44) + 2 * side) if behind else room.width()
        width = min(self.letters(self.LETTERS) + 2 * side, over, room.width() - self.letters(2))
        rows = getattr(self, "list", None)
        if isinstance(rows, Rows):
            rows.fit(width - 2 * side)
        self.column.invalidate()
        self.column.activate()
        height = self.column.totalHeightForWidth(width) if self.column.hasHeightForWidth() \
            else self.column.totalSizeHint().height()
        if rows is not None:                # a list scrolls: the card stays inside the window
            height = min(height, max(self.lines(self.TALL), behind.height() - self.lines(3) if behind else 0))
        self.resize(width, min(height, room.height() - self.lines(1)))

    def spread(self) -> None:
        """The spaces between a card's parts, in lines (each card its own)."""

    def place(self) -> None:
        behind, room = self.window_behind(), self.screen_room()
        at = behind.frameGeometry().center() if behind is not None and behind.isVisible() else room.center()
        left = max(room.left(), min(at.x() - self.width() // 2, room.right() + 1 - self.width()))
        top = max(room.top(), min(at.y() - self.height() // 2, room.bottom() + 1 - self.height()))
        QDialog.move(self, left, top)       # move() is the cursor's here

    def refit(self) -> None:
        """After its words or the text size changed."""
        self.fit()
        self.place()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange) and self.isVisible() \
                and self.measured != self.font().toString():
            self.measured = self.font().toString()
            QTimer.singleShot(0, self.refit)

    # ---------- opening and closing ----------

    def setVisible(self, on: bool) -> None:
        if on and not self.isVisible():
            if self.measured is None:
                self.fit()
            self.place()                    # before the first frame: it never jumps
        super().setVisible(on)

    def showEvent(self, event) -> None:
        window = self.window_behind()
        if self.behind is None and window is not None and window.windowHandle() is not None:
            self.behind = Behind(self, window.windowHandle())
        first = self.first()
        if first is not None:
            first.setFocus()
        super().showEvent(event)
        self.raise_()
        self.activateWindow()

    def first(self):
        """What has the keys when the card opens."""
        return next(iter(self.stops()), None)

    def exec(self) -> int:
        """As QDialog's, but not modal (see the top of this file). The card is
        used up after it: a closed one left on the window would be styled
        again with every theme that is tried."""
        loop = QEventLoop()
        self.finished.connect(loop.quit)
        self.show()
        loop.exec()
        self.deleteLater()
        return self.result()

    def done(self, result: int) -> None:
        if self.behind is not None:
            self.behind.stop()
            self.behind = None
        mine = self.isActiveWindow()
        super().done(result)
        window = self.window_behind()
        if mine and window is not None and window.isVisible():
            under = [w for w in self.parentWidget().findChildren(WindowCard) if w is not self and w.isVisible()]
            (under[-1] if under else window).activateWindow()       # a card this one opened over has the keys again

    def pressed_outside(self) -> None:
        """A press beside the card: it closes, unless something would be lost."""
        if self.keeps_open():
            self.activateWindow()
        else:
            self.reject()

    def keeps_open(self) -> bool:
        return False

    # ---------- the cursor ----------

    def stops(self) -> list:
        """What the keys can be on, from top to bottom."""
        parts = [self.column.itemAt(i).widget() for i in range(self.column.count())]
        return [w for w in parts if isinstance(w, (CardWord, QLineEdit, Rows, QListWidget))
                and w.isVisibleTo(self) and w.isEnabled()]

    def move(self, delta: int) -> None:
        self.walk(delta)

    def walk(self, delta: int) -> None:
        stops, on = self.stops(), self.focusWidget()
        if stops:
            at = stops.index(on) if on in stops else (-1 if delta > 0 else 0)
            stops[(at + delta) % len(stops)].setFocus(Qt.FocusReason.TabFocusReason)

    def focusNextPrevChild(self, forward: bool) -> bool:
        """Tab: the same order as the eye."""
        self.walk(1 if forward else -1)
        return True

    def keyPressEvent(self, event) -> None:
        """A word under the cursor is pressed by Enter and the open keys. A
        held key only moves: the Enter that opened the card must not answer it."""
        name = keymod.key_name(event)
        action = keymod.action_for(self.keymap, name)
        opens = action == "open" or name == "enter"
        if event.isAutoRepeat() and (opens or action == "back"):
            return
        if opens and isinstance(self.focusWidget(), CardWord):
            self.focusWidget().click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        c = colours_of(self)
        painter = QPainter(self)
        painter.setPen(QColor(themes.mix(c.muted, c.panel, 0.4)))   # seen against a window of nearly the same colour
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    # ---------- parts ----------

    def add(self, w) -> None:
        """The next part of the card; None: a space, as before its words."""
        if w is None:
            self.gap = QSpacerItem(0, 0)
            self.column.addItem(self.gap)
        else:
            self.column.addWidget(w, 1 if isinstance(w, (Rows, QListWidget)) else 0)

    def label(self, text: str = "", look: str = "text", wrap: bool = True) -> QLabel:
        """look: "title", "step", "quiet", "bad" or "text"."""
        lab = QLabel(text, self)
        lab.setObjectName(f"card-{look}")
        lab.setTextFormat(Qt.TextFormat.PlainText)
        lab.setWordWrap(wrap)
        return lab


class CardWord(QPushButton):
    """Something to do on a card, in words, one to a line. The one the keys
    are on has "> " before it, in the accent and bold; its place is kept,
    so nothing moves. key: the key that does it from anywhere on the card,
    in quiet letters behind the words."""

    def __init__(self, card, text: str, run=None, key: str = ""):
        super().__init__(text, card)
        self.key = key
        self.setObjectName("card-word")
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        if run is not None:
            self.clicked.connect(lambda _checked=False: run())

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        font = self.font()
        font.setBold(True)
        fm = QFontMetrics(font)
        return QSize(fm.horizontalAdvance(f"> {self.text()}   {self.key} "), round(fm.height() * 1.5))

    def minimumSizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance("0") * 8, self.sizeHint().height())

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space:
            super().keyPressEvent(event)
        else:
            event.ignore()                  # the card's (Qt's own arrows would walk another way)

    def mouseDoubleClickEvent(self, event) -> None:
        event.accept()                      # one press: a double click must not open two pages in the browser

    def paintEvent(self, event) -> None:
        c, painter, font = colours_of(self), QPainter(self), self.font()
        on = self.hasFocus()
        font.setBold(on)
        painter.setFont(font)
        lit = on or self.isDown() or self.underMouse()
        painter.setPen(QColor(c.faint if not self.isEnabled() else c.accent if lit else c.foreground))
        fm = painter.fontMetrics()
        room = self.width() - (fm.horizontalAdvance(f"   {self.key} ") if self.key else 0)
        words = fm.elidedText(("> " if on else "  ") + self.text(), Qt.TextElideMode.ElideRight, room)
        painter.drawText(self.rect(), LEFT_MIDDLE, words)
        if self.key:
            left = fm.horizontalAdvance(words + "   ")
            font.setBold(False)
            painter.setFont(font)
            painter.setPen(QColor(c.muted))
            painter.drawText(self.rect().adjusted(left, 0, 0, 0), LEFT_MIDDLE, self.key)


class ClearMark(QPushButton):
    """The thin x at the end of a box that empties it, there while there is
    text. As high as the box, 24 px at least, and it grows with the text."""

    def __init__(self, box):
        super().__init__("", box)
        self.box, self.inset = box, 0       # inset: how far from the box's end, where rows under it end earlier
        self.setAccessibleName("clear")
        self.setToolTip("clear")
        self.setAutoDefault(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self.empty)
        box.textChanged.connect(lambda text: self.setVisible(bool(text)))
        self.setVisible(bool(box.text()))

    def empty(self) -> None:
        self.box.clear()
        self.box.setFocus()

    def side(self) -> int:
        return max(24, round(self.box.fontMetrics().height() * 1.3))

    def place(self) -> None:
        """At the box's right end, level with the letters; the text ends before it."""
        side = self.side()
        if self.box.minimumHeight() != side:
            self.box.setMinimumHeight(side)     # (at 9 points a line of text is lower than a target)
        fm, frame = self.box.fontMetrics(), QStyleOptionFrame()
        self.box.initStyleOption(frame)
        inside = self.box.style().subElementRect(QStyle.SubElement.SE_LineEditContents, frame, self.box)
        foot = inside.top() + (inside.height() - fm.height() + 1) // 2 + fm.ascent()    # what the letters stand on
        middle = foot - (fm.xHeight() + 1) // 2
        self.setGeometry(self.box.width() - self.inset - side,
                         max(0, min(self.box.height() - side, middle - side // 2)), side, side)
        margins = self.box.textMargins()
        if margins.right() != side + self.inset:
            margins.setRight(side + self.inset)
            self.box.setTextMargins(margins)

    def paintEvent(self, event) -> None:
        c, painter = colours_of(self), QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        lit = self.underMouse() or self.isDown()
        painter.setPen(QPen(QColor(c.foreground if lit else c.muted), max(1.4, self.width() / 16)))
        r = self.width() * 0.17
        middle = QPointF(self.width() / 2, self.height() / 2)
        for way in (1, -1):
            painter.drawLine(middle - QPointF(r, r * way), middle + QPointF(r, r * way))


class CardBox(QLineEdit):
    """A text box on a card; Enter, Esc, up and down are the card's."""
    mark = None                                     # the x that empties it, where there is one

    def __init__(self, card, name: str, text: str = "", hint: str = ""):
        super().__init__(text, card)
        self.setObjectName("card-box")
        self.setAccessibleName(name)
        self.setPlaceholderText(hint)
        self.setTextMargins(-2, 0, 0, 0)            # a line edit adds 2 of its own: the text stands under the title

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.mark is not None:
            self.mark.place()

    def keyPressEvent(self, event) -> None:
        if keymod.key_name(event) in ("enter", "escape", "up", "down"):
            event.ignore()
        else:
            super().keyPressEvent(event)
            event.accept()


class Rows(QTableWidget):
    """The lines of a card's list, in columns, wrapped where they are long.
    The line the keys are on has a bar at its left end and a background;
    the bar goes while the keys are somewhere else. One column (`wide`)
    takes the width the others leave."""
    pressed_row = Signal(int, bool)         # a click on a line; True: the cursor was on it already
    twice = Signal(int)                     # a double click

    def __init__(self, card, name: str, columns: int, wide: int):
        super().__init__(0, columns, card)
        self.card, self.wide, self.hover_row = card, wide, -1
        self.names = []                     # what stands over the columns (ColumnNames): each fits over its own
        self.margin = 10                    # the scroll bar's place, kept free: it comes without a jump
        self.setAccessibleName(name)
        self.verticalHeader().hide()
        self.verticalHeader().setMinimumSectionSize(1)
        self.horizontalHeader().hide()
        self.horizontalHeader().setMinimumSectionSize(1)
        self.setShowGrid(False)
        self.setTabKeyNavigation(False)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setItemDelegate(RowsDelegate(self))

    # ---------- filling and measuring ----------

    def add(self, cells: list, spoken: str = "") -> int:
        """cells: [(text, kind)], one per column. A heading ("head") or a
        note is one cell over the whole width, and no place for the cursor."""
        row = self.rowCount()
        self.insertRow(row)
        head = cells[0][1] in ("head", "note")
        for i in range(self.columnCount()):
            text, kind = cells[i] if i < len(cells) else ("", cells[0][1])
            item = QTableWidgetItem(text)
            item.setData(KIND, kind)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled if head
                          else Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if spoken:
                item.setData(SPOKEN, spoken)
            self.setItem(row, i, item)
        if head:
            self.setSpan(row, 0, 1, self.columnCount())
        return row

    def is_head(self, row: int) -> bool:
        return self.item(row, 0).data(KIND) in ("head", "note")

    def pad(self) -> int:
        """Where the words begin: a letter after the cursor's bar."""
        self.ensurePolished()
        return thememod.ROW_BAR + self.fontMetrics().horizontalAdvance("0")

    def bold(self) -> QFont:
        font = QFont(self.font())
        font.setBold(True)
        return font

    def fit(self, width: int = 0) -> None:
        """The columns and the heights of the lines for this width."""
        self.ensurePolished()
        width = (width or self.width()) - self.margin
        fm = QFontMetrics(self.bold())
        gap = 2 * fm.horizontalAdvance("0")
        natural, least = [0] * self.columnCount(), [0] * self.columnCount()
        for i, name in enumerate(self.names):
            natural[i] = least[i] = fm.horizontalAdvance(name)
        for row in range(self.rowCount()):
            if self.is_head(row):
                continue
            for i in range(self.columnCount()):
                text = self.item(row, i).text()
                natural[i] = max(natural[i], fm.horizontalAdvance(text))
                least[i] = max([least[i]] + [fm.horizontalAdvance(w) for w in text.split()])
        sizes = [n + (gap if n else 0) + (self.pad() if i == 0 else 0) for i, n in enumerate(natural)]
        others = [i for i in range(len(sizes)) if i != self.wide]
        if width - sum(sizes[i] for i in others) < min(natural[self.wide], 15 * gap):
            for i in others:                        # too narrow: the short columns wrap as well
                sizes[i] = min(sizes[i], max(least[i] + gap + (self.pad() if i == 0 else 0), width // 5))
        sizes[self.wide] = max(5 * gap, width - sum(sizes[i] for i in others))
        for i, size in enumerate(sizes):
            self.setColumnWidth(i, size)
        for row in range(self.rowCount()):
            self.setRowHeight(row, self.row_need(row))
        self.verticalScrollBar().setSingleStep(fm.height())
        self.updateGeometry()

    def cell_width(self, row: int, column: int) -> int:
        """The room for the words of a cell."""
        pad = self.pad() if column == 0 else 0
        if self.is_head(row):
            return sum(self.columnWidth(i) for i in range(self.columnCount())) - pad
        gap = 2 * self.fontMetrics().horizontalAdvance("0")
        last = column == self.columnCount() - 1         # (the one that takes the rest needs no gap after it there)
        return self.columnWidth(column) - (0 if column == self.wide and last else gap) - pad

    def row_need(self, row: int) -> int:
        line = self.fontMetrics().height()
        if self.is_head(row):
            if self.item(row, 0).data(KIND) == "note":
                return wrapped(self.item(row, 0).text(), self.font(), self.cell_width(row, 0))[1] + round(line * 0.5)
            return round(line * (1.4 if row == 0 else 2))
        words = max(wrapped(self.item(row, i).text(), self.bold(), self.cell_width(row, i))[1]
                    for i in range(self.columnCount()))
        return words + round(line * 0.4)

    def sizeHint(self) -> QSize:
        return QSize(100, sum(self.rowHeight(r) for r in range(self.rowCount()) if not self.isRowHidden(r)))

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.fit()

    # ---------- the cursor ----------

    def lines(self) -> list:
        """The rows the cursor can be on."""
        return [r for r in range(self.rowCount()) if not self.is_head(r) and not self.isRowHidden(r)]

    def step(self, delta: int) -> None:
        rows = self.lines()
        if not rows:
            return
        row = self.currentRow()
        at = rows.index(row) if row in rows else (-1 if delta > 0 else 0)
        self.go(rows[(at + delta) % len(rows)] if abs(delta) == 1 else rows[max(0, min(len(rows) - 1, at + delta))])

    def go(self, row: int) -> None:
        self.setCurrentCell(row, 0)
        if row < 0:
            return
        bar, line = self.verticalScrollBar(), self.fontMetrics().height()
        top, height = self.rowViewportPosition(row), self.rowHeight(row)
        around = max(0, min(line * 2, (self.viewport().height() - height) // 2))    # a low list: the line itself first
        if row == next(iter(self.lines()), row):
            bar.setValue(0)                         # the heading over the first line too
        elif top < around or row == self.lines()[-1]:               # the last one: what stands under it too
            bar.setValue(bar.value() + top - around)
        elif top + height > self.viewport().height() - around:      # what comes next is in view
            bar.setValue(bar.value() + top + height - self.viewport().height() + around)

    def keyPressEvent(self, event) -> None:
        event.ignore()                              # the card's

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.viewport().update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.viewport().update()

    # ---------- the mouse ----------

    def line_at(self, event) -> int:
        row = self.rowAt(round(event.position().y()))
        return row if row >= 0 and not self.is_head(row) else -1

    def set_hover(self, row: int) -> None:
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if row >= 0 else Qt.CursorShape.ArrowCursor)

    def mouseMoveEvent(self, event) -> None:
        self.set_hover(self.line_at(event))

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.Leave:
            self.set_hover(-1)
        return super().viewportEvent(event)

    def mousePressEvent(self, event) -> None:
        row = self.line_at(event)
        if row >= 0 and event.button() == Qt.MouseButton.LeftButton:
            already = row == self.currentRow()
            self.setCurrentCell(row, 0)
            self.pressed_row.emit(row, already)
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        row = self.line_at(event)
        if row >= 0 and event.button() == Qt.MouseButton.LeftButton:
            self.twice.emit(row)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        event.accept()


class RowsDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index) -> None:
        rows, row, column = self.parent(), index.row(), index.column()
        c, r, line = colours_of(rows), option.rect, rows.fontMetrics().height()
        kind = index.data(KIND) or ""
        current = row == rows.currentRow() and kind not in ("head", "note")
        if current:
            painter.fillRect(r, QColor(c.selection_panel))
            if column == 0 and rows.hasFocus():
                painter.fillRect(QRect(r.left(), r.top(), thememod.ROW_BAR, r.height()), QColor(c.accent))
        elif row == rows.hover_row:
            painter.fillRect(r, QColor(c.background))
        r = r.adjusted(0, round(line * 0.3), 0, 0) if kind == "note" else r
        font = QFont(rows.font())
        font.setBold(kind in ("head", "bad") or (current and column == 0 and kind != "quiet"))
        layout, height = wrapped(index.data() or "", font, rows.cell_width(row, column))
        top = r.bottom() + 1 - height - round(line * 0.3) if kind == "head" else r.top() + round(line * 0.2)
        painter.setPen(QColor({"quiet": c.muted, "note": c.muted, "bad": c.error}.get(kind, c.foreground)))
        layout.draw(painter, QPointF(r.left() + (rows.pad() if column == 0 else 0), top))


class ColumnNames(QWidget):
    """The quiet names over the columns of Rows; they stay while it scrolls."""

    def __init__(self, card, rows: Rows, names: list):
        super().__init__(card)
        self.rows, self.names = rows, names
        rows.names = names
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        return QSize(10, round(self.fontMetrics().height() * 1.7))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setPen(QColor(colours_of(self).muted))
        for i, name in enumerate(self.names):
            left = self.rows.columnViewportPosition(i) + (self.rows.pad() if i == 0 else 0)
            painter.drawText(QRect(left, 0, self.rows.columnWidth(i), self.height()), LEFT_MIDDLE, name)


class ListCard(WindowCard):
    """A card whose list takes the keys: up, down, Page Up, Page Down, Home, End."""
    list = None

    def first(self):
        return self.list

    def move(self, delta: int) -> None:
        if isinstance(self.focusWidget(), (CardWord, QLineEdit)) and self.list.isVisibleTo(self):
            self.list.setFocus()
        else:
            self.step(delta)

    def step(self, delta: int) -> None:
        self.list.step(delta)

    def own_key(self, name: str, action) -> bool:
        by = {"pageup": -10, "pagedown": 10, "home": -10_000, "end": 10_000}.get(name)
        if by is not None:
            self.step(by)
        return by is not None


# ---------- the small cards the window asks with ----------

class AskCard(WindowCard):
    """One text to give: a name, a number. Enter in the box takes it. check:
    a function that says what is wrong with a text, in a sentence, or "" when
    it will do. may_be_empty: no text is an answer too ("")."""
    LETTERS = 50

    def __init__(self, parent, title: str, label: str, text: str = "", ok: str = "save", check=None,
                 may_be_empty: bool = False):
        super().__init__(parent, title)
        self.before, self.check, self.may_be_empty, self.value = text, check, may_be_empty, None
        self.title = self.label(breakable(title), "title")
        self.asked = self.label(breakable(label), "quiet")
        self.asked.setVisible(bool(label))
        self.box = CardBox(self, label or title, text)
        self.box.selectAll()
        self.box.textEdited.connect(lambda _t: self.say(""))
        self.message = self.label("", "bad")
        self.message.hide()
        # in the box a letter is text: the left hand goes to the word first
        self.yes = CardWord(self, ok, self.pick, "Enter" if self.hand == "right" else f"Tab, then {self.open_key()}")
        self.no = CardWord(self, "cancel", self.reject, "Esc")
        for w in (self.title, self.asked, self.box, self.message, None, self.yes, self.no):
            self.add(w)
        self.fit()

    def spread(self) -> None:
        self.title.setContentsMargins(0, 0, 0, self.lines(0.6))
        self.message.setContentsMargins(0, self.lines(0.5), 0, 0)

    def first(self):
        return self.box

    def say(self, text: str) -> None:
        """What is wrong, under the box."""
        if breakable(text) != self.message.text():
            self.message.setText(breakable(text))
            self.message.setVisible(bool(text))
            self.refit()
            speak(self, text)

    def pick(self) -> None:
        text = self.box.text().strip()
        wrong = "Nothing is typed yet." if not text and not self.may_be_empty else \
            self.check(text) if text and self.check is not None else ""
        if wrong:
            self.say(wrong)
            self.box.setFocus()
            return
        self.value = text
        self.accept()

    def keeps_open(self) -> bool:
        text = self.box.text().strip()
        return text != self.before.strip() and (bool(text) or self.may_be_empty)

    @staticmethod
    def ask(parent, title: str, label: str, text: str = "", ok: str = "save", check=None, may_be_empty: bool = False):
        """The text, or None when it was cancelled."""
        card = AskCard(parent, title, label, text, ok, check, may_be_empty)
        card.exec()
        card.deleteLater()
        return card.value


class QuestionCard(WindowCard):
    """Something that cannot be undone, asked once: the title names it, the
    detail says what happens, and the words say what each answer does. The
    cursor is on the harmless one."""
    LETTERS = 50

    def __init__(self, parent, title: str, detail: str, yes: str, no: str):
        super().__init__(parent, title)
        self.setAccessibleDescription(detail)
        self.title = self.label(breakable(title), "title")
        self.detail = self.label(breakable(detail))
        self.detail.setVisible(bool(detail))
        self.no = CardWord(self, no, self.reject, self.leave_key())
        self.yes = CardWord(self, yes, self.accept)
        for w in (self.title, self.detail, None, self.no, self.yes):
            self.add(w)
        self.fit()

    def spread(self) -> None:
        self.title.setContentsMargins(0, 0, 0, self.lines(0.4) if self.detail.text() else 0)

    def first(self):
        return self.no

    @staticmethod
    def ask(parent, title: str, detail: str, yes: str, no: str) -> bool:
        card = QuestionCard(parent, title, detail, yes, no)
        said = card.exec() == QDialog.DialogCode.Accepted
        card.deleteLater()
        return said


class CreditsCard(ListCard):
    """Who made a song: [[what they did, [names]]]."""
    LETTERS = 66

    def __init__(self, parent, name: str, rows: list):
        super().__init__(parent, "Credits")
        self.title = self.label(breakable(name), "title")
        self.list = Rows(self, "Credits", 2, wide=1)
        for what, names in rows:
            self.list.add([(what, "quiet"), (", ".join(names), "")], f"{what}: {', '.join(names)}")
        self.none = self.label("Nobody has written down yet who made this song.", "quiet")
        self.none.setVisible(not rows)
        self.list.setVisible(bool(rows))
        self.foot = self.label("From MusicBrainz, which people write together.", "quiet")
        self.no = CardWord(self, "close", self.reject, self.leave_key())
        for w in (self.title, self.none, self.list, None, self.foot, self.no):
            self.add(w)
        self.fit()
        if rows:
            self.list.go(0)

    def first(self):
        return self.list if self.list.rowCount() else self.no

    def spread(self) -> None:
        self.title.setContentsMargins(0, 0, 0, self.lines(0.6))
        self.foot.setContentsMargins(0, self.lines(0.4), 0, self.lines(0.4))

    def pick(self) -> None:
        self.reject()


class MessagesCard(ListCard):
    """The last things the status band said, the newest first: a message
    that went by too fast can be read here, and copied. messages: [(time,
    text, kind)]; time as "21:04" or in seconds, kind "error" for trouble."""
    LETTERS = 74
    TROUBLE = ("error", "bad", "trouble", "grave")

    def __init__(self, parent, messages: list):
        super().__init__(parent, "Messages")
        self.title = self.label("Messages", "title")
        self.list = Rows(self, "Messages", 2, wide=1)
        for at, text, kind in messages:
            at = time.strftime("%H:%M", time.localtime(at)) if isinstance(at, (int, float)) else str(at)
            bad = kind in self.TROUBLE
            self.list.add([(at, "quiet"), (text, "bad" if bad else "")],
                          f"{'trouble, ' if bad else ''}{text}, {at}")
        self.none = self.label("Nothing was said yet.", "quiet")
        self.none.setVisible(not messages)
        self.list.setVisible(bool(messages))
        self.list.twice.connect(lambda _row: self.pick())
        self.help = f"{self.open_key()} or a double click copies a line."
        self.foot = self.label(self.help, "quiet")
        self.foot.setVisible(bool(messages))
        self.no = CardWord(self, "close", self.reject, self.leave_key())
        for w in (self.title, self.none, self.list, None, self.foot, self.no):
            self.add(w)
        self.fit()
        if messages:
            self.list.go(0)

    def first(self):
        return self.list if self.list.rowCount() else self.no

    def spread(self) -> None:
        self.title.setContentsMargins(0, 0, 0, self.lines(0.6))
        self.foot.setContentsMargins(0, 0, 0, self.lines(0.4))

    def step(self, delta: int) -> None:
        self.list.step(delta)
        if self.list.rowCount():
            self.foot.setText(self.help)

    def pick(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            self.reject()
            return
        QApplication.clipboard().setText(self.list.item(row, 1).text())
        self.foot.setText("Copied.")
        speak(self, "Copied")


class ChoiceCard(ListCard):
    """One of a few things: choices = [(key, name, what it is)]. preview:
    called with a key as the cursor rests on it, and with the old one again
    when the choice is left with Esc or a click beside the card; then a
    click tries a line, and a second one or "keep it" keeps it. Without it a
    click chooses. The card is as wide as its longest line."""
    REST_MS = 140

    def __init__(self, parent, title: str, choices: list, current, preview=None):
        super().__init__(parent, title)
        self.keys, self.current, self.preview = [k for k, _n, _w in choices], current, preview
        self.shown, self.value = current, None
        self.LETTERS = max(44, min(84, 12 + sum(max((len(c[i]) for c in choices), default=0) for i in (1, 2))))
        self.title = self.label(title, "title")
        self.list = Rows(self, title, 3, wide=1)
        for key, name, what in choices:
            now = "now" if key == current else ""
            self.list.add([(name, ""), (what, "quiet"), (now, "quiet")], ", ".join(x for x in (name, what, now) if x))
        tries = preview is not None
        self.yes = CardWord(self, "keep it" if tries else "choose it", self.pick, self.open_key())
        self.no = CardWord(self, "put the old one back" if tries else "cancel", self.reject, self.leave_key())
        self.list.margin = 0 if len(choices) <= 12 else self.list.margin
        for w in (self.title, self.list, None, self.yes, self.no):
            self.add(w)
        self.rest = QTimer(self)
        self.rest.setSingleShot(True)
        self.rest.setInterval(self.REST_MS)
        self.rest.timeout.connect(self.try_it)
        self.list.pressed_row.connect(self.clicked)
        self.fit()
        self.list.go(self.keys.index(current) if current in self.keys else 0)

    def spread(self) -> None:
        self.title.setContentsMargins(0, 0, 0, self.lines(0.6))

    def key(self):
        row = self.list.currentRow()
        return self.keys[row] if 0 <= row < len(self.keys) else None

    def step(self, delta: int) -> None:
        self.list.step(delta)
        self.rest.start()

    def clicked(self, _row: int, already: bool) -> None:
        if self.preview is None or already:
            self.pick()
        else:
            self.try_it()

    def try_it(self) -> None:
        self.rest.stop()
        if self.preview is not None and self.key() != self.shown:
            self.shown = self.key()
            self.preview(self.shown)

    def pick(self) -> None:
        self.rest.stop()
        self.value = self.key()
        self.accept()

    def reject(self) -> None:
        self.rest.stop()
        if self.preview is not None and self.shown != self.current:
            self.shown = self.current
            self.preview(self.current)
        super().reject()

    @staticmethod
    def ask(parent, title: str, choices: list, current, preview=None):
        """The key chosen, or None."""
        card = ChoiceCard(parent, title, choices, current, preview)
        card.exec()
        card.deleteLater()
        return card.value


# ---------- the key list ----------

class FilterCard(ListCard):
    """A list with a box above it that narrows it. The search key goes to
    the box; Enter, Down or Esc in it go back to the list, the filter kept."""

    def make_box(self, name: str) -> CardBox:
        self.box = CardBox(self, name, hint=name)
        self.box.mark = ClearMark(self.box)
        self.box.installEventFilter(self)
        return self.box

    def own_key(self, name: str, action) -> bool:
        if action == "search":
            self.box.setFocus()
            self.box.selectAll()
            return True
        return super().own_key(name, action)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.box and event.type() == QEvent.Type.KeyPress:
            name = keymod.key_name(event)
            if name in ("escape", "enter", "down") or (name == "backspace" and not self.box.text()):
                self.list.setFocus()
                return True
        return super().eventFilter(obj, event)


class KeysDialog(FilterCard):
    """Every action with its keys for each hand; Enter runs the selected one.
    help_lines: (action, what it does), (None, a short heading), (None, a
    long note): the notes stand under the lines and scroll with them, so
    they never take the room of the list."""
    run = Signal(str)
    LETTERS = 84
    NOTE = 40                               # a heading is shorter than this

    def __init__(self, parent, keymap: dict, help_lines: list):
        super().__init__(parent, "All keys")
        self.keymap = keymap
        self.title = self.label("All keys", "title")
        self.make_box("filter the keys")
        self.box.textChanged.connect(self.narrow)
        self.table = self.list = Rows(self, "All keys", 3, wide=2)
        self.names = ColumnNames(self, self.table, ["left hand", "right hand", "what it does"])
        self.actions, self.notes, free = [], [], False
        for action, label in help_lines:
            if action is None and len(label) > self.NOTE:
                self.notes.append(label)
                continue
            if action is None:
                self.table.add([(label, "head")])
            else:
                left, right = (", ".join(keymod.keycap(k) for k in keymod.hand_keys(keymap, action, hand))
                               for hand in ("left", "right"))
                free = free or not left
                by = f"{left} or {right}" if left != right else left or "no key"
                self.table.add([(left or "no key", "" if left else "quiet"), (right, ""), (label, "")],
                               f"{label}: {by}")
            self.actions.append(action)
        for text in self.notes:
            self.table.add([(text, "note")])
        self.none = self.label("No key does that.", "quiet")
        self.none.hide()
        self.foot = self.label(f"{self.open_key()} or a double click runs a line, search ({self.cap('search')}) goes to "
                               "the filter. Keys keep their place on every keyboard layout" +
                               ('; keymap.toml gives a line one of its own.' if free else "."), "quiet")
        self.no = CardWord(self, "close", self.reject, self.leave_key())
        for w in (self.title, self.box, self.names, self.table, self.none, None, self.foot, self.no):
            self.add(w)
        self.table.twice.connect(lambda _row: self.pick())
        self.fit()
        self.table.go(next(iter(self.table.lines()), -1))

    def spread(self) -> None:
        self.title.setContentsMargins(self.table.pad(), 0, 0, self.lines(0.3))
        self.box.setTextMargins(self.table.pad() - 2, 0, self.box.mark.side(), 0)       # a line edit adds 2 of its own
        self.none.setContentsMargins(self.table.pad(), self.lines(0.4), 0, self.lines(0.4))
        self.foot.setContentsMargins(self.table.pad(), 0, 0, self.lines(0.4))

    def narrow(self, text: str) -> None:
        """Only the lines with these words in them, under their headings."""
        words, head, found = text.lower().split(), None, False
        for row, action in enumerate(self.actions):
            if action is None:
                head = row
                self.table.setRowHidden(row, bool(words))
                continue
            has = " ".join(self.table.item(row, i).text() for i in range(3)).lower() + " " + action.replace("_", " ")
            shown = all(w in has for w in words)
            self.table.setRowHidden(row, not shown)
            if shown:
                found = True
                if head is not None:
                    self.table.setRowHidden(head, False)
        for row, text in enumerate(self.notes, len(self.actions)):
            shown = all(w in text.lower() for w in words)
            self.table.setRowHidden(row, not shown)
            found = found or shown
        self.none.setVisible(not found)
        self.table.doItemsLayout()              # how far it can scroll now
        rows, row = self.table.lines(), self.table.currentRow()
        self.table.go(row if row in rows else rows[0] if rows else -1)      # also when it stays: always in view

    def pick(self) -> None:
        row = self.table.currentRow()
        action = self.actions[row] if 0 <= row < len(self.actions) and not self.table.isRowHidden(row) else None
        if action:
            self.accept()
            self.run.emit(action)


# ---------- the theme picker ----------

class ThemeRows(QListWidget):
    """The theme list. A click on a row's heart (its right end) stars or
    unstars it without moving the cursor; the row under the mouse is known
    so the heart can show on hover."""
    fav_clicked = Signal(int)           # a row's heart
    picked = Signal(int)                # a row clicked (its preview comes at once)
    kept = Signal(int)                  # a row double-clicked: that theme is kept

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hover_row = -1
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)  # plain mouse moves go to the viewport
        self.setAccessibleName("Themes")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)

    @property
    def fav_w(self) -> int:
        """The heart's width at the right end of a row."""
        return 4 * self.fontMetrics().horizontalAdvance("0")

    def keyPressEvent(self, event) -> None:
        event.ignore()                      # the card's

    def is_theme(self, row: int) -> bool:
        it = self.item(row)
        return it is not None and (it.data(Qt.ItemDataRole.UserRole) or ("head",))[0] == "theme"

    def on_heart(self, pos) -> bool:
        return pos.x() >= self.viewport().width() - self.fav_w

    def set_hover(self, row: int) -> None:
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if self.is_theme(row)
                                  else Qt.CursorShape.ArrowCursor)

    def refresh_hover(self) -> None:
        """The row under a mouse that did not move (the list was rebuilt or
        scrolled under it): the heart follows the row, not the old index."""
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        self.set_hover(self.indexAt(pos).row() if self.viewport().rect().contains(pos) else -1)

    def mouseMoveEvent(self, event) -> None:
        self.set_hover(self.indexAt(event.position().toPoint()).row())
        super().mouseMoveEvent(event)

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.Leave:   # off the rows (onto the scroll bar too)
            self.set_hover(-1)
        return super().viewportEvent(event)

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        self.refresh_hover()

    def mouseDoubleClickEvent(self, event) -> None:
        """A double click on a theme keeps it; on the heart it is one star,
        not a star and an unstar."""
        pos = event.position().toPoint()
        row = self.indexAt(pos).row()
        if event.button() == Qt.MouseButton.LeftButton and self.is_theme(row) and not self.on_heart(pos):
            self.kept.emit(row)
        event.accept()

    def mousePressEvent(self, event) -> None:
        pos = event.position().toPoint()
        row = self.indexAt(pos).row()
        if event.button() == Qt.MouseButton.LeftButton and self.is_theme(row):
            if self.on_heart(pos):
                self.fav_clicked.emit(row)      # the heart: the cursor stays where it is
                return
            self.setCurrentRow(row)
            self.picked.emit(row)
            return
        if not self.is_theme(row):
            return                              # a heading is not a place to land
        super().mousePressEvent(event)


class ThemeRowDelegate(QStyledItemDelegate):
    """Each theme drawn in its own colours (its background, its text, a bar
    of its accent), so the list itself shows what the cursor passes over;
    the row under the cursor has an outline in the dialog's text colour,
    which stays readable whatever theme is being tried."""

    def __init__(self, picker):
        super().__init__(picker.list)
        self.picker = picker
        self.cache = {}

    def colours(self, name: str):
        c = self.cache.get(name)
        if c is None:
            from . import theme as thememod
            c = self.cache[name] = thememod.colours(name)
        return c

    def row_h(self) -> int:
        return round(self.picker.list.fontMetrics().height() * 1.65)

    def sizeHint(self, option, index):
        entry = index.data(Qt.ItemDataRole.UserRole) or ("head",)
        return QSize(10, self.row_h() if entry[0] == "theme" else round(self.row_h() * 0.9))

    def paint(self, painter, option, index) -> None:
        entry = index.data(Qt.ItemDataRole.UserRole) or ("head", "")
        lst = self.picker.list
        ink = option.palette.color(QPalette.ColorRole.WindowText)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if entry[0] == "head":
            f = QFont(option.font)
            f.setBold(True)
            painter.setFont(f)
            painter.setPen(option.palette.color(QPalette.ColorRole.PlaceholderText))
            painter.drawText(option.rect.adjusted(0, 0, -8, -4),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom), entry[1])
            painter.restore()
            return
        _, _section, name = entry
        c = self.colours(name)
        r = QRectF(option.rect.adjusted(2, 2, -6, -2))      # the outline needs two pixels around it
        current = index.row() == lst.currentRow()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(c.background))
        painter.drawRoundedRect(r, 4, 4)
        painter.setBrush(QColor(c.accent))
        painter.drawRoundedRect(QRectF(r.left(), r.top(), 5, r.height()), 2, 2)
        if current:                     # where the cursor is, in a colour that never blends into the row
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(ink, 2))
            painter.drawRoundedRect(r.adjusted(-1, -1, 1, 1), 5, 5)
        f = QFont(option.font)
        f.setBold(current)
        painter.setFont(f)
        painter.setPen(QColor(c.foreground))
        text_r = r.adjusted(16, 0, -lst.fav_w - QFontMetrics(f).horizontalAdvance("in use") - 16, 0)
        painter.drawText(text_r, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         QFontMetrics(f).elidedText(themes.label(name), Qt.TextElideMode.ElideRight,
                                                    int(text_r.width())))
        f.setBold(False)
        painter.setFont(f)
        if name == self.picker.current:          # the theme the app had when the picker opened
            painter.setPen(QColor(c.muted))
            painter.drawText(r.adjusted(0, 0, -lst.fav_w - 4, 0),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), "in use")
        fav = name in self.picker.favourites
        hovered = index.row() == lst.hover_row
        if fav or hovered:              # the heart: filled when a favourite, open on hover where a click adds it
            painter.setPen(QColor(c.accent))
            painter.drawText(QRectF(r.right() - lst.fav_w, r.top(), lst.fav_w, r.height()),
                             int(Qt.AlignmentFlag.AlignCenter), "♥" if fav else "♡")
        painter.restore()


class ThemePicker(FilterCard):
    """Themes with a live preview: the app takes the theme the cursor rests
    on (moving through the list restyles nothing until it stops, so holding
    a key is smooth), open or a double click keeps it; Esc, a click beside
    the card or closing it puts the old one back. Each row is drawn in its
    own theme's colours; the heart at a row's end, or the like key, stars a
    favourite without moving the cursor; the search key filters; random
    picks one."""
    preview = Signal(str)
    starred = Signal(str, bool)
    REST_MS = 140                       # the app is restyled once the cursor rests this long
    LETTERS = 50
    TALL = 30

    def __init__(self, parent, names: list, current: str, favourites: list):
        super().__init__(parent, "Theme")
        self.names = names
        self.current = current          # the theme in use when the picker opened
        self.favourites = list(favourites)
        self.chosen = None
        self.previewed = current
        self.where = self.label("", "title", wrap=False)    # which theme is being tried, and where in the list
        self.where.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.make_box("filter the themes")
        self.box.textChanged.connect(lambda _t: self.rebuild())
        self.list = ThemeRows()
        self.delegate = ThemeRowDelegate(self)
        self.list.setItemDelegate(self.delegate)
        self.list.currentRowChanged.connect(self.on_row)
        self.list.kept.connect(lambda _row: self.pick())
        self.list.fav_clicked.connect(lambda row: self.toggle_favourite(self.name_at(row)))
        self.list.picked.connect(lambda _row: self.preview_now())
        self.yes = CardWord(self, "keep it", self.pick, self.open_key())
        self.no = CardWord(self, "put the old one back", self.reject, self.leave_key())
        self.random = CardWord(self, "random", self.pick_random)
        self.foot = self.label(f"{self.cap('up')} and {self.cap('down')} try a theme. Like ({self.cap('like_playing')}) or "
                               f"the heart makes a favourite, search ({self.cap('search')}) goes to the filter.", "quiet")
        for w in (self.where, self.box, self.list, None, self.yes, self.no, self.random, self.foot):
            self.add(w)
        self.rest_timer = QTimer(self)
        self.rest_timer.setSingleShot(True)
        self.rest_timer.setInterval(self.REST_MS)
        self.rest_timer.timeout.connect(self.preview_now)
        self.fit()
        self.rebuild(keep=("section_of_current",))

    def spread(self) -> None:
        self.where.setContentsMargins(0, 0, 0, self.lines(0.3))
        self.foot.setContentsMargins(0, self.lines(0.4), 0, 0)

    def fit(self) -> None:
        """Rows are drawn in letters too: a new text size lays them out again."""
        self.list.setMinimumHeight(0)
        self.list.scheduleDelayedItemsLayout()
        super().fit()
        self.resize(self.width(), min(self.lines(self.TALL + 4), max(
            self.lines(self.TALL), self.window_behind().height() - self.lines(3) if self.window_behind() else 0),
            self.screen_room().height() - self.lines(1)))

    def refit(self) -> None:
        super().refit()
        self.centre()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.centre()                       # now the list has its real height

    def centre(self) -> None:
        self.list.doItemsLayout()
        if self.list.currentItem() is not None:
            self.list.scrollToItem(self.list.currentItem(), QListWidget.ScrollHint.PositionAtCenter)

    # ---------- the list ----------

    def groups(self) -> list:
        return [("Favourites", [n for n in self.names if n in self.favourites]),
                ("TwistedPair", [n for n in self.names if not n.startswith(themes.MT_PREFIX)]),
                ("MonkeyType", [n for n in self.names if n.startswith(themes.MT_PREFIX)])]

    def entry(self, row: int):
        it = self.list.item(row)
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def name_at(self, row: int):
        """The theme on this row, or None (a heading, or no row)."""
        e = self.entry(row)
        return e[2] if e and e[0] == "theme" else None

    @property
    def rows(self) -> list:
        """The theme name per row (None: a heading), read from the items."""
        return [self.name_at(i) for i in range(self.list.count())]

    def theme_rows(self) -> list:
        return [i for i in range(self.list.count()) if self.name_at(i)]

    def rebuild(self, keep=None, keep_y=None) -> None:
        """The list again (a filter, a favourite). keep: the entry the cursor
        is on, ("theme", section, name); it stays on it (or, gone, on the row
        that took its place), at the same height in the view."""
        if keep is None:
            row = self.list.currentRow()
            keep = self.entry(row) if row >= 0 else None
            if keep_y is None and row >= 0:
                keep_y = self.list.visualItemRect(self.list.item(row)).top()
        old_row = self.list.currentRow()
        q = self.box.text().strip().lower()
        self.list.blockSignals(True)
        self.list.clear()
        for heading, members in self.groups():
            members = [n for n in members if not q or q in themes.label(n).lower()]
            if not members:
                continue
            head = QListWidgetItem("")
            head.setFlags(Qt.ItemFlag.NoItemFlags)
            head.setData(Qt.ItemDataRole.UserRole, ("head", heading))
            self.list.addItem(head)
            for n in members:
                it = QListWidgetItem("")
                it.setData(Qt.ItemDataRole.UserRole, ("theme", heading, n))
                it.setData(SPOKEN, themes.label(n) + (", favourite" if n in self.favourites else "")
                           + (", in use" if n == self.current else ""))
                self.list.addItem(it)
        entries = [self.entry(i) for i in range(self.list.count())]
        if keep == ("section_of_current",):     # opening: on the theme in use, in its own group
            row = next((i for i, e in enumerate(entries) if e[0] == "theme" and e[2] == self.current
                        and e[1] != "Favourites"), None)
            if row is None:
                row = next((i for i, e in enumerate(entries) if e[0] == "theme" and e[2] == self.current), None)
        else:
            row = next((i for i, e in enumerate(entries) if keep is not None and e == keep), None)
            if row is None and keep is not None and keep[0] == "theme":
                row = next((i for i, e in enumerate(entries) if e[0] == "theme" and e[2] == keep[2]), None) \
                    if keep[1] != "Favourites" else None
            if row is None and old_row >= 0:    # gone (a favourite taken out): the nearest one of its group
                section = keep[1] if keep and keep[0] == "theme" else None
                near = min(old_row, len(entries) - 1)
                same = [i for i, e in enumerate(entries) if e[0] == "theme" and e[1] == section]
                if same:
                    row = min(same, key=lambda i: (abs(i - near), i > near))   # the one before on a tie
                else:
                    row = near
        if row is None:
            row = 0
        while 0 <= row < len(entries) and entries[row][0] != "theme":
            row += 1
        if row >= len(entries):
            row = next((i for i, e in enumerate(entries) if e[0] == "theme"), -1)
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        self.on_row(row)                        # the theme under the cursor may be another now: its preview follows
        self.list.refresh_hover()
        if row >= 0:
            item = self.list.item(row)
            if keep_y is not None:              # the same height in the view as before: nothing jumps
                bar = self.list.verticalScrollBar()
                bar.setValue(bar.value() + self.list.visualItemRect(item).top() - keep_y)
            else:
                self.list.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)
        self.show_where()

    def show_where(self) -> None:
        row = self.list.currentRow()
        name = self.name_at(row)
        themes_rows = self.theme_rows()
        if name is None:
            self.where.setText("No theme matches the filter")
            return
        at = themes_rows.index(row) + 1
        tail = "   (in use)" if name == self.current else f"   in use: {themes.label(self.current)}"
        self.where.setText(f"{themes.label(name)}   {at} of {len(themes_rows)}{tail}")

    def on_row(self, row: int) -> None:
        self.show_where()
        self.list.viewport().update()
        if self.name_at(row):
            self.rest_timer.start()             # the app takes it once the cursor rests

    def preview_now(self) -> None:
        self.rest_timer.stop()
        name = self.name_at(self.list.currentRow())
        if name and name != self.previewed:
            self.previewed = name
            self.preview.emit(name)

    def step(self, delta: int) -> None:
        theme_rows = self.theme_rows()
        if not theme_rows:
            return
        row = self.list.currentRow()
        at = theme_rows.index(row) if row in theme_rows else (-1 if delta > 0 else len(theme_rows))
        if abs(delta) == 1:
            nxt = theme_rows[(at + delta) % len(theme_rows)]
        else:                                   # a page or the ends: no wrapping
            nxt = theme_rows[max(0, min(len(theme_rows) - 1, at + delta))]
        self.list.setCurrentRow(nxt)
        self.keep_in_view(nxt)

    def keep_in_view(self, row: int) -> None:
        """The cursor's row in view with two rows of room around it: what
        comes next is always visible (at the very edge it was not)."""
        rect = self.list.visualItemRect(self.list.item(row))
        room = 2 * self.delegate.row_h()
        bar = self.list.verticalScrollBar()
        height = self.list.viewport().height()
        if rect.bottom() > height - room:
            bar.setValue(bar.value() + rect.bottom() - (height - room))
        elif rect.top() < room:
            bar.setValue(bar.value() - (room - rect.top()))

    def toggle_favourite(self, name: str) -> None:
        """Star or unstar; the cursor stays on the row it was on, the view
        where it was."""
        if not name:
            return
        if name in self.favourites:
            self.favourites.remove(name)
        else:
            self.favourites.append(name)
        self.starred.emit(name, name in self.favourites)
        self.rebuild()

    def own_key(self, name: str, action) -> bool:
        if action == "like_playing":
            name = self.name_at(self.list.currentRow())
            if name:
                self.toggle_favourite(name)
            return True
        return super().own_key(name, action)

    def pick_random(self) -> None:
        theme_rows = self.theme_rows()
        if theme_rows:
            row = random.choice(theme_rows)
            self.list.setCurrentRow(row)
            self.list.scrollToItem(self.list.item(row), QListWidget.ScrollHint.PositionAtCenter)
            self.preview_now()

    def pick(self) -> None:
        self.rest_timer.stop()
        self.chosen = self.name_at(self.list.currentRow())
        self.accept()

    def reject(self) -> None:
        """The old theme back (the window does it), and no preview left
        waiting to undo that. A click beside the card and closing it come
        here too: only what was kept in so many words stays."""
        self.rest_timer.stop()
        super().reject()


# ---------- the first run ----------

DASHBOARD_URL = "https://developer.spotify.com/dashboard"
REDIRECT_URI = "http://127.0.0.1:5173/callback"
CLIENT_ID = re.compile(r"(?<![0-9a-zA-Z])[0-9a-fA-F]{32}(?![0-9a-zA-Z])")


def client_id_in(text: str) -> str:
    """The Client ID in a text (alone, or copied with what stood around it), or ""."""
    found = CLIENT_ID.findall(text or "") if len(text or "") < 500 else []
    return found[0] if len(set(found)) == 1 else ""


class SetupDialog(WindowCard):
    """First run, one step at a time: the app on Spotify's site, its Client
    ID, the login in the browser. Each step shows only its own words. A
    Client ID on the clipboard is taken by itself.

    submitted(client_id) asks for the login: the background player opens
    Spotify's page, this card never does. follow(state), with every state,
    is how it hears the answer: it closes when the login worked (logged_in)
    and says why when it did not. step="login" is for a login that ran out:
    only the last step.

    A Client ID the app has already (client_id) is only replaced after
    "start over": any 32 such letters copied meanwhile, a checksum or the
    client secret, must not take its place."""
    submitted = Signal(str)
    logged_in = Signal()
    LETTERS = 60
    HELP_AFTER = 25                         # seconds of waiting before the card says what may be wrong
    AGAIN_AFTER = 2                         # seconds before "log in" opens the page once more: not at a double Enter

    def __init__(self, parent, client_id: str = "", step=None):
        super().__init__(parent, "Set up TwistedPair")
        self.cid = client_id_in(client_id)
        self.kept, self.asked_at = bool(self.cid), 0.0
        self.again = step == "login" and bool(self.cid)     # it was set up once: nothing but the login is needed
        self.taken_here = False         # the ID came from this card: it has never worked yet
        self.step, self.waiting, self.waited = 0, False, 0
        state = getattr(parent, "state", None)
        state = state if isinstance(state, dict) else {}
        self.was_in = state.get("logged_in")            # None: not known yet
        self.stamp, self.error = state.get("login_at"), str(state.get("login_error") or "")
        self.standing = self.error if self.is_ended(self.error) else ""
        self.build()

        self.seen_clip = self.clip_text()
        found = client_id_in(self.seen_clip)
        if self.cid:
            self.show_step(3)
            if self.error and self.error not in self.text.text():
                self.failed(self.error)
        elif found:                         # copied before the card opened
            self.box.setText(found)
            self.show_step(2)
            self.say("Found your Client ID: it was on your clipboard.")
        else:
            self.show_step(1)
        self.watch = QTimer(self)           # some programs change the clipboard without Windows telling
        self.watch.setInterval(700)
        self.watch.timeout.connect(self.check_clipboard)
        self.watch.start()
        QApplication.clipboard().dataChanged.connect(self.copied)

    # ---------- building ----------

    def build(self) -> None:
        top = QHBoxLayout()
        self.title = self.label("Set up TwistedPair", "title", wrap=False)
        self.step_label = self.label("", "step", wrap=False)
        top.addWidget(self.title)
        top.addStretch(1)
        top.addWidget(self.step_label)
        self.column.addLayout(top)
        self.premium = self.label("Playing needs Spotify Premium.", "quiet")
        self.text = self.label()
        self.todo = QWidget(self)           # the numbered lines of the first step, their numbers in a column
        self.todo.setObjectName("card-part")
        self.todo_grid = QGridLayout(self.todo)
        for i, line in enumerate(("Open Spotify's dashboard, log in there and press Create app. Any name will do.",
                                  "Copy the redirect address, paste it into Redirect URI and press Add.",
                                  "Tick Web API and Web Playback SDK, then save."), 1):
            self.todo_grid.addWidget(self.label(f"{i}", "step", wrap=False), i, 0, Qt.AlignmentFlag.AlignTop)
            self.todo_grid.addWidget(self.label(line), i, 1)
        self.todo_grid.setColumnStretch(1, 1)
        self.box = CardBox(self, "Client ID", hint="Client ID")
        self.box.textEdited.connect(self.on_edited)
        self.box_len = 0
        self.status = self.label()          # what is happening, or what went wrong
        self.help = self.label(f"Nothing yet? If Spotify's page says INVALID_CLIENT or speaks of the redirect URI, the "
                               f"address in the dashboard must be exactly {REDIRECT_URI}", "quiet")
        self.words = {
            "next": CardWord(self, "done, next step", lambda: self.show_step(2)),
            "dashboard": CardWord(self, "open Spotify's dashboard", self.open_dashboard),
            "copy": CardWord(self, "copy the redirect address", self.copy_redirect),
            "go": CardWord(self, "go on", self.pick, "Enter" if self.hand == "right" else f"Tab, then {self.open_key()}"),
            "login": CardWord(self, "log in", self.log_in),
            "over": CardWord(self, "start over", self.start_over),
            "later": CardWord(self, "later", self.reject, "Esc")}
        for w in (self.premium, self.text, self.todo, self.box, self.status, self.help, None, *self.words.values()):
            self.add(w)
        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self.wait_on)

    def spread(self) -> None:
        self.premium.setContentsMargins(0, self.lines(0.2), 0, 0)
        for w in (self.text, self.todo, self.status, self.help):
            w.setContentsMargins(0, self.lines(0.8), 0, 0)
        self.todo_grid.setContentsMargins(0, 0, 0, 0)
        self.todo_grid.setHorizontalSpacing(self.letters(2))
        self.todo_grid.setVerticalSpacing(self.lines(0.35))
        self.box.setMinimumHeight(self.lines(2.2))      # room above what is typed: it stands under a paragraph

    def first(self):
        return {1: self.words["dashboard"], 2: self.box if not self.box.text() else self.words["go"]}.get(
            self.step, self.words["login"])

    def keeps_open(self) -> bool:
        return True                         # a click on the way back from the browser must not lose it

    # ---------- the steps ----------

    def show_step(self, step: int) -> None:
        self.step = step
        self.step_label.setText(f"step {step} of 3")
        self.step_label.setVisible(not self.again)
        self.premium.setVisible(not self.again)
        self.title.setText("Log in again" if self.again else "Set up TwistedPair")
        self.text.setText({
            1: "Spotify wants a player like this one registered once, under your own account. It takes a minute.",
            2: "On your new app's page press Settings and copy the Client ID. Once it is copied, this card takes it "
               "and opens the login.",
            3: "Spotify wants you to log in again." if self.again else
               "Log in with Spotify in your browser and allow access. This card closes by itself after that."}[step])
        self.todo.setVisible(step == 1)
        self.box.setVisible(step == 2)
        self.box_len = len(self.box.text())
        self.waiting = False
        self.tick.stop()
        self.tell("")
        self.show_words()
        if self.isVisible() and self.first() is not None:
            self.first().setFocus()

    def show_words(self) -> None:
        """The words of this step, and only them."""
        late = self.waiting and self.waited >= self.HELP_AFTER
        shown = {1: ("dashboard", "copy", "next", "later"), 2: ("go", "dashboard", "over", "later"),
                 3: ("login", *(("copy", "dashboard") if late else ()), "over", "later")}[self.step]
        for key in shown:                   # in this step's order
            self.column.removeWidget(self.words[key])
            self.column.addWidget(self.words[key])
        self.words["login"].setText("open Spotify's page again" if self.waiting else "log in")
        for key, word in self.words.items():
            word.setVisible(key in shown)
        self.help.setVisible(late)
        self.status.setVisible(bool(self.status.text()))
        self.refit()

    def tell(self, text: str, bad: bool = False) -> None:
        """The line under the step's words; bad: in the colour of trouble."""
        look = "card-bad" if bad else "card-text"
        if self.status.objectName() != look:
            self.status.setObjectName(look)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
        self.status.setText(text)

    def say(self, text: str, bad: bool = False) -> None:
        self.tell(text, bad)
        self.status.setVisible(bool(text))
        self.refit()
        speak(self, text)

    def open_dashboard(self) -> None:
        webbrowser.open(DASHBOARD_URL)

    def copy_redirect(self) -> None:
        self.seen_clip = REDIRECT_URI
        QApplication.clipboard().setText(REDIRECT_URI)
        self.say("Copied. Paste it into Redirect URI on Spotify's page.")

    def start_over(self) -> None:
        self.again, self.kept, self.cid = False, False, ""
        self.box.clear()
        self.show_step(1)

    # ---------- the Client ID ----------

    @staticmethod
    def clip_text() -> str:
        try:
            return QApplication.clipboard().text() or ""
        except Exception:                   # noqa: BLE001  another program holds the clipboard
            return ""

    def copied(self) -> None:
        """Something was copied just now, perhaps the same ID once more after "start over"."""
        self.check_clipboard(fresh=self.step != 3 and not self.box.text())

    def check_clipboard(self, fresh: bool = False) -> None:
        """A Client ID copied anywhere while the card is open is taken."""
        if not self.isVisible():
            return
        text = self.clip_text()
        if not text or (text == self.seen_clip and not fresh):
            return
        self.seen_clip = text
        if self.kept:                   # it has one; "start over" is for another
            other = client_id_in(text)
            if other and other != self.cid and self.step == 3 and not self.again:
                hint = "You copied another one. If the first was wrong: start over, then copy the right one again."
                if self.waiting:
                    self.waiting_text = self.waiting_text.split("\n")[0] + "\n" + hint
                    self.status.setText(self.waiting_text)
                else:                           # after a try that ended: no waiting text stands there
                    why = self.status.text().split("\n")[0] if self.status.isVisible() else ""
                    self.say(f"{why}\n{hint}" if why and why != hint else hint, bad=self.status.objectName() == "card-bad")
                    return
                self.refit()                    # two lines more
                speak(self, self.waiting_text)
            return
        cid = client_id_in(text)
        if cid and cid != self.cid:
            self.box.setText(cid)
            self.submit(cid, "Client ID taken from your clipboard. ")

    def on_edited(self, text: str) -> None:
        """Pasted, not typed: that was all there is to do."""
        if self.step != 2:
            return
        grew, self.box_len = len(text) - self.box_len, len(text)
        if self.status.text():
            self.say("")
        if grew > 8:
            self.pick()

    def pick(self) -> None:
        """Enter in the box, or "go on"."""
        if self.step == 3:
            self.log_in()
            return
        text = self.box.text().strip() or client_id_in(self.clip_text())
        cid = client_id_in(text)
        if cid:
            self.box.setText(cid)
            self.submit(cid)
            return
        if self.step != 2:
            self.show_step(2)
        self.say("That is not a Client ID. It is 32 letters and digits (0-9, a-f)." if text else
                 "Paste the Client ID first: 32 letters and digits, on the app's Settings page.", bad=True)
        self.box.setFocus()

    # ---------- the login ----------

    def submit(self, cid: str, said: str = "") -> None:
        self.taken_here = self.taken_here or cid != self.cid
        self.cid = cid
        self.kept = True                # one is enough: the client secret beside it on Spotify's page looks the same
        if self.step != 3:
            self.show_step(3)
        self.waiting, self.waited, self.asked_at = True, 0, time.monotonic()
        self.waiting_text = said + "Say yes on the page that opens in your browser."
        self.tell(self.waiting_text)
        self.tick.start()
        self.show_words()
        speak(self, self.waiting_text)
        self.submitted.emit(cid)

    def log_in(self) -> None:
        if not self.waiting or time.monotonic() - self.asked_at > self.AGAIN_AFTER:
            self.submit(self.cid)

    def wait_on(self) -> None:
        """Every second while Spotify's page is open: a sign of life, and
        after a while what may be wrong."""
        if not self.status.text().startswith(self.waiting_text):
            self.failed(self.status.text())     # the window wrote there why the login could not start
            return
        self.waited += 1
        self.status.setText(f"{self.waiting_text}\nWaiting for Spotify" + "." * (self.waited % 4))
        if self.waited in (1, self.HELP_AFTER):
            self.show_words()
            if self.waited > 1:
                speak(self, self.help.text())

    def failed(self, why: str) -> None:
        """The login did not work: the reason where the waiting text was,
        "log in" to try again."""
        from .. import errors
        why = str(why or "").strip()
        if self.taken_here and why == errors.say("client_id"):      # that ID is the mistake: the next one copied is
            self.kept, self.seen_clip = False, ""                   # taken, or the one copied meanwhile. (Cancelled, or no
            QTimer.singleShot(0, self.check_clipboard)              # connection, says nothing about the ID: it stays)
        if "access_denied" in why:
            why = "You pressed Cancel on Spotify's page."
        elif not why.endswith((".", "!", "?")):
            why = f"The login did not work: {why}." if why else "The login did not work."
        if "log in" not in why:
            why += " Press log in to try again."
        self.waiting = False
        self.tick.stop()
        self.tell(why, bad=True)
        self.show_words()
        if self.isVisible():
            self.words["login"].setFocus()
        speak(self, why)

    def follow(self, state: dict) -> None:
        """Every state the background player reports. login_at, any value
        that changes with each finished login, tells of a new login while an
        old one still stood ("set up again")."""
        state = state or {}
        now_in, before = bool(state.get("logged_in")), self.was_in
        self.was_in = now_in
        stamp, old_stamp = state.get("login_at"), self.stamp
        self.stamp = stamp
        if now_in and (before is False or (self.waiting and (before is None or stamp != old_stamp))):
            self.logged_in.emit()
            self.accept()
            return
        error = str(state.get("login_error") or "")
        if not error:
            self.standing = ""              # a new try was begun: the same words after it are its answer
        elif self.is_ended(error) and not self.waiting:
            self.standing = error
        # that the old login has ended stays true until there is a new one: no answer to this try
        if error and error != self.error and self.step == 3 and not (self.waiting and error == self.standing) \
                and error not in self.text.text():
            self.failed(error)
        self.error = error

    @staticmethod
    def is_ended(error: str) -> bool:
        """Whether these are the words for a login that ran out (errors.py), not for a try that failed."""
        try:
            from .. import errors
            return error in (errors.say("login"), errors.say("client_id"))
        except (ImportError, AttributeError, KeyError):
            return False

    def done(self, result: int) -> None:
        self.watch.stop()
        self.tick.stop()
        try:
            QApplication.clipboard().dataChanged.disconnect(self.copied)
        except (RuntimeError, TypeError):   # closed twice
            pass
        super().done(result)
