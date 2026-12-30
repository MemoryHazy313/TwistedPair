"""Find and do: one text box over the app that finds every command, page,
playlist, album, artist and song (Finder), and the card that adds songs to
playlists (AddToPlaylist). Both are flat cards in the upper part of the
window: the box has the keys from the start, the arrows move, Enter does
what the foot line says, Esc or a click outside closes. Letters are text
there, so Tab gives the keys to the rows, where the move, open and back keys
of both hands do what they do in every list.

The matching (Index) keeps no Qt objects: it can be built in a worker thread
when the library changes and handed to any number of Finders.
"""

import re
import time
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from PySide6.QtCore import (Property, QAbstractListModel, QEvent, QEventLoop, QModelIndex, QObject, QPoint, QPointF,
                            QRect, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QAccessible, QAccessibleAnnouncementEvent, QColor, QCursor, QFont, QFontMetrics,
                           QGuiApplication, QPainter, QPalette, QTextCharFormat, QTextLayout, QTextOption)
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit, QListView, QPushButton, QScrollBar,
                               QSizePolicy, QStyledItemDelegate, QVBoxLayout, QWidget)
from shiboken6 import isValid

from .. import themes
from . import keys as keymod
from .dialogs import Card, ClearMark
from .theme import DEFAULT_SIZE, TEXT, readable

KINDS = ("command", "page", "playlist", "album", "artist", "song", "recent", "search")     # equals come in this order
VERBS = {"command": "run", "page": "open", "playlist": "open", "album": "open", "artist": "open", "song": "play",
         "recent": "open", "search": "search"}
WITH_MENU = {"playlist", "album", "artist", "song", "recent"}       # Shift+Enter and right click open their menu
MOST = 200                          # results kept per search: nobody scrolls further, they type another letter
BREAKS = {i: " " for i in (*range(32), 127, 0x85, 0x2028, 0x2029)}     # a name from Spotify may have a line break in it


# ---------- matching ----------

@dataclass(slots=True)
class Entry:
    """One thing the Finder can find."""
    label: str
    note: str = ""                  # quiet words on the right: "playlist, 64 songs", "song, BONES"
    kind: str = "command"           # one of KINDS
    keys: str = ""                  # the shortcut in words, "" for none
    payload: Any = None             # for whoever made the entry: an action's name, a track
    words: str = ""                 # more text that finds it: "dark mode" for Theme
    verb: str = ""                  # what Enter does ("play", "open", "run"); "" takes the kind's
    used: float = 0.0               # when it was last used (any growing number): the newest first among equals

    def does(self) -> str:
        return self.verb or VERBS.get(self.kind, "open")


_LETTERS = {"ø": "o", "ł": "l", "æ": "ae", "œ": "oe", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}   # no accent to take off
_SPECIAL = re.compile(r"[$!.&'`]")
_ASCII = {i: chr(i) if chr(i).isalnum() else " " for i in range(128)}


@lru_cache(maxsize=4096)
def _fold(ch: str) -> str:
    """One character without its case and accent; a space for a sign."""
    out = ""
    for c in unicodedata.normalize("NFKD", ch).casefold():
        if unicodedata.combining(c) or c in "'`\u2019\u2018":
            continue
        out += _LETTERS.get(c, c) if c.isalnum() or unicodedata.category(c)[0] == "M" else " "
    return out


def _pieces(text: str) -> list:
    """What each character of the text is matched as (the slow way, for text
    with signs or accents, and for finding which letters matched)."""
    out = []
    for i, ch in enumerate(text):
        after = text[i + 1:i + 2]
        inside = i > 0 and text[i - 1].isalpha() and after.isalpha()
        if ch == "$":
            out.append(" " if after.isdigit() else "s")         # $uicideboy$, A$AP; a price stays a number
        elif ch == "!":
            out.append("i" if inside else " ")                  # P!nk
        elif ch == ".":
            out.append("" if inside else " ")                   # R.E.M., will.i.am
        elif ch == "&":
            out.append(" and ")
        else:
            out.append(_fold(ch))
    return out


@lru_cache(maxsize=65536)
def plain(text: str) -> str:
    """The text as it is matched: small letters without accents, words with
    one space between. Kept, so a rebuilt index costs almost nothing."""
    if text.isascii() and not _SPECIAL.search(text):
        return " ".join(text.lower().translate(_ASCII).split())
    return " ".join("".join(_pieces(text)).split())


def _joined(text: str) -> str:
    """The words written with a stroke in one piece as well: "acdc" for
    AC/DC, "lofi" for Lo-Fi, "blink182"."""
    if "-" not in text and "/" not in text:
        return ""
    return " ".join(plain(w.replace("-", "").replace("/", "")) for w in text.split() if "-" in w or "/" in w)


def _in_order(word: str) -> re.Pattern:
    """The word's letters in this order, the first one at the start of a
    word ("lkd" is in "liked songs"). Each step looks only as far as the
    next letter, so a miss costs one pass over the text."""
    return re.compile(" " + "".join((f"[^{re.escape(c)}]*" if i else "") + re.escape(c) for i, c in enumerate(word)))


def _in_note(word: str, text: str) -> bool:
    """Whether the synonyms or the note have the word. One or two letters
    count at the start of a word only: "n" is no reason to show every row
    whose note says "songs"."""
    return (word if len(word) > 2 else " " + word) in text


def _units(text: str) -> int:
    """The length as Qt counts it: a character beyond U+FFFF is two."""
    return len(text) + sum(c > "\uffff" for c in text)


def _skipped(match: re.Match, word: str, text: str) -> int:
    """How many letters lie between the matched ones; none for initials."""
    if "".join(w[0] for w in text[match.start():].split()).startswith(word):
        return 0
    return len(match.group().replace(" ", "")) - len(word)


class Index:
    """The entries with everything a search needs worked out once. A search
    whose text grew looks through the previous results alone."""

    def __init__(self, entries):
        order = {k: i for i, k in enumerate(KINDS)}
        # already in the order equals are shown in, so no search has to sort
        self.entries = sorted(entries, key=lambda e: (order.get(e.kind, 99), -e.used))
        self.labels = [" " + plain(e.label) for e in self.entries]          # a space first: " x" is a word's start
        self.names = [lab + "\n " + plain(e.words) if e.words else lab
                      for lab, e in zip(self.labels, self.entries)]         # with the synonyms
        self.texts = [f"{n}\n {plain(e.note)} {_joined(e.label)} {_joined(e.note)}"
                      for n, e in zip(self.names, self.entries)]            # and the note
        self.kept = []              # (query, those with every word, those that may match in any way) for each
        #                             beginning of the text typed so far: Backspace finds its answer here too

    def __len__(self) -> int:
        return len(self.entries)

    def find(self, query: str, limit: int = MOST) -> list:
        """The entries that match every word: the label itself, labels that
        begin with the text, words that begin with it, words that have it
        inside, matches in the note, and letters in order at the end."""
        q = plain(query)
        if not q:
            return self.find_signs(query.strip().casefold(), limit)
        words = q.split()
        everything = range(len(self.entries))
        while self.kept and not q.startswith(self.kept[-1][0]):
            self.kept.pop()
        whole, maybe = self.kept[-1][1:] if self.kept else (everything, everything)
        texts, names, labels = self.texts, self.names, self.labels
        for w in words:
            whole = [i for i in whole if w in texts[i]]
        head = " " + q
        out = [i for i in whole if labels[i].startswith(head)]
        exact = [i for i in out if labels[i] == head]
        if exact:
            out = exact + [i for i in out if labels[i] != head]
        for where, start in ((names, " "), (names, ""), (texts, " "), (texts, "")):
            if len(out) >= limit or (where is texts and not start and min(map(len, words)) < 3):
                break                       # (see _in_note)
            taken = set(out)
            hits = [i for i in whole if i not in taken] if taken else whole
            for w in words:
                w = start + w
                hits = [i for i in hits if w in where[i]]
            out += hits
        if len(out) < limit and len(q) > 1:
            loose, maybe = self.find_loose(words, maybe, set(out))
            out += loose
        if self.kept and self.kept[-1][0] == q:
            self.kept.pop()
        self.kept.append((q, whole, maybe))
        return [self.entries[i] for i in out[:limit]]

    def find_loose(self, words: list, among, taken: set) -> tuple:
        """Those with each word's letters in order in the label (the closest
        together first), and all that could still match a longer text."""
        labels, names, texts = self.labels, self.names, self.texts
        tests = [(w, _in_order(w).search) for w in words]
        for w, test in tests:
            among = [i for i in among if test(labels[i]) or w in texts[i]]
        scored = []
        for i in among:
            if i in taken:
                continue
            total = 0
            for w, test in tests:
                if w not in names[i] and not _in_note(w, texts[i]):
                    match = test(labels[i])
                    skipped = _skipped(match, w, labels[i]) if match else 99
                    if skipped > 2 * len(w):
                        break               # so far apart that it reads as chance, not as a match
                    total += skipped
            else:
                scored.append((total, i))
        return [i for _, i in sorted(scored)], among

    def find_signs(self, raw: str, limit: int) -> list:
        """A name made of signs alone ("!!!", "+"), which plain() drops."""
        if not raw:
            return []
        hits = [e for e in self.entries if raw in e.label.casefold()]
        return sorted(hits, key=lambda e: e.label.casefold() != raw)[:limit]


def rank(query: str, entries, limit: int = MOST) -> list:
    """The entries that match, best first. For more than one search keep an
    Index: it is built once and narrows while the text grows."""
    return (entries if isinstance(entries, Index) else Index(entries)).find(query, limit)


def matched(label: str, query: str, other: str = "") -> list:
    """[(start, length)] of the label's letters that the query matched, in
    the units Qt counts text in. A word found in `other` (the synonyms, the
    note) marks nothing."""
    q = plain(query)
    if not q:
        signs = query.strip()
        at = label.find(signs) if signs else -1
        return [(_units(label[:at]), _units(signs))] if at >= 0 else []
    flat, owner = [" "], [-1]
    for i, piece in enumerate(_pieces(label)):
        for c in piece:
            if c != " " or flat[-1] != " ":
                flat.append(c)
                owner.append(i)
    text = "".join(flat)
    marked = set()
    at = text.find(" " + q)
    if at >= 0:
        marked.update(range(at + 1, at + 1 + len(q)))
    else:
        other = " " + plain(other)
        for w in q.split():
            at = text.find(" " + w)
            at = at + 1 if at >= 0 else text.find(w)
            if at >= 0:
                marked.update(range(at, at + len(w)))
            elif not _in_note(w, other):
                m = _in_order(w).search(text)
                at = m.start() if m else -1
                for c in w if m else "":
                    at = text.index(c, at + 1)
                    marked.add(at)
    letters = sorted({owner[i] for i in marked if owner[i] >= 0})
    if not label.isascii():                                         # Qt counts a character beyond U+FFFF as two
        place = [0]
        for ch in label:
            place.append(place[-1] + _units(ch))
    else:
        place = range(len(label) + 1)
    spans = []
    for i in letters:
        start, size = place[i], place[i + 1] - place[i]
        if spans and sum(spans[-1]) == start:
            spans[-1] = (spans[-1][0], spans[-1][1] + size)
        else:
            spans.append((start, size))
    return spans


# ---------- rows ----------

@dataclass(slots=True)
class Line:
    """One row as it is drawn: the label, the letters that matched, and
    words on the right as (text, style, width in letters or 0)."""
    label: str
    spans: list = ()
    right: list = ()                # styles: "quiet", "ink", "done"; the first is the first to be shortened
    head: bool = False              # a heading: the cursor passes over it
    said: str = ""                  # what a screen reader says
    apart: bool = False             # a thin rule above it: it is no part of the rows over it

    def __post_init__(self):
        self.label = self.label.translate(BREAKS)       # one for one, so the spans stay right


class RowModel(QAbstractListModel):
    """Items of any kind; `draw` makes the Line of one, only when it is shown."""

    def __init__(self, draw, parent=None):
        super().__init__(parent)
        self.draw = draw
        self.items = []
        self.lines = {}

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.items)

    def line(self, row: int) -> Line:
        got = self.lines.get(row)
        if got is None:
            got = self.lines[row] = self.draw(self.items[row])
        return got

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not 0 <= index.row() < len(self.items):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.line(index.row()).label
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return self.line(index.row()).said
        return None

    def flags(self, index):
        if 0 <= index.row() < len(self.items) and self.line(index.row()).head:
            return Qt.ItemFlag.ItemIsEnabled
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def fill(self, items: list) -> None:
        self.beginResetModel()
        self.items = items
        self.lines = {}
        self.endResetModel()

    def redraw(self, row: int) -> None:
        self.lines.pop(row, None)
        self.dataChanged.emit(self.index(row), self.index(row))


def _colour_property(name: str):
    def read(self) -> QColor:
        return self.colour(name)

    def write(self, value) -> None:
        self.colours[name] = QColor(value)
    return Property(QColor, read, write)


class Rows(QListView):
    """The rows of a card. It shows the card's cursor and tells of the
    mouse; the keys, while Tab has brought them here, are the card's. Its
    colours come from the stylesheet (palette_css)."""
    hovered = Signal(int)               # the mouse moved onto a row (not: a row came under a still mouse)
    picked = Signal(int, bool)          # a click; True for the right button
    # set as qproperty-... in palette_css: text, quiet text, matched letters, the current row's bar and ground, rules
    ink, quiet, match = _colour_property("ink"), _colour_property("quiet"), _colour_property("match")
    bar, current = _colour_property("bar"), _colour_property("current")
    rule, thin = _colour_property("rule"), _colour_property("thin")         # the card's edge, a rule between rows

    def __init__(self, card, draw, name: str):
        super().__init__(card)
        self.card = card
        self.cur = -1
        self.colours = {}
        self.setObjectName("palette-rows")
        self.setAccessibleName(name)
        self.setModel(RowModel(draw, self))
        self.setItemDelegate(RowDelegate(self))
        self.setUniformItemSizes(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)         # a click leaves the keys in the box
        self.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.setAutoScroll(False)               # keep_in_view scrolls, with room around the cursor
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.pressed_row = -1
        # the scroll bar lies over the margin instead of beside the rows, so the current row goes from edge to edge
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        own = self.verticalScrollBar()
        self.slider = QScrollBar(Qt.Orientation.Vertical, self)
        self.slider.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.slider.hide()
        own.rangeChanged.connect(self.fit_slider)
        own.valueChanged.connect(self.slider.setValue)
        self.slider.valueChanged.connect(own.setValue)

    def fit_slider(self, *_range) -> None:
        own, wide = self.verticalScrollBar(), self.slider.sizeHint().width()
        self.slider.setRange(own.minimum(), own.maximum())
        self.slider.setPageStep(own.pageStep())
        self.slider.setSingleStep(self.row_height())
        self.slider.setValue(own.value())
        self.slider.setGeometry(self.width() - wide, 0, wide, self.height())
        self.slider.setVisible(own.maximum() > own.minimum())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_slider()

    def colour(self, name: str) -> QColor:
        """A colour the stylesheet gave, or the nearest one of the palette."""
        roles = QPalette.ColorRole
        role = {"quiet": roles.PlaceholderText, "rule": roles.PlaceholderText, "thin": roles.Mid,
                "current": roles.Highlight, "match": roles.Link, "bar": roles.Link}.get(name, roles.Text)
        return self.colours.get(name) or self.palette().color(role)

    def row_height(self) -> int:
        return round(self.fontMetrics().height() * 1.6)

    def show_rows(self, most: int) -> None:
        """As high as its rows, at most this many."""
        height = min(self.model().rowCount(), most) * self.row_height()
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)
        self.verticalScrollBar().setSingleStep(self.row_height())

    def set_current(self, row: int) -> None:
        if row == self.cur:
            return
        old, self.cur = self.cur, row
        for r in (old, row):
            if r >= 0:
                self.update(self.model().index(r))
        self.setCurrentIndex(self.model().index(row) if row >= 0 else QModelIndex())

    def keep_in_view(self, row: int) -> None:
        """The row in view with one more row of room, so what comes next shows."""
        h = self.row_height()
        bar, top = self.verticalScrollBar(), row * h
        self.executeDelayedItemsLayout()        # new rows: the scroll range must be theirs already
        if top - h < bar.value():
            bar.setValue(top - h)
        elif top + 2 * h > bar.value() + self.height():
            bar.setValue(top + 2 * h - self.height())

    def keyPressEvent(self, event) -> None:
        event.ignore()                          # the card's

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.viewport().update()                # the > before the current row
        self.card.show_foot()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.viewport().update()

    def row_at(self, event) -> int:
        row = self.indexAt(event.position().toPoint()).row()
        return row if row >= 0 and not self.model().line(row).head else -1

    def mouseMoveEvent(self, event) -> None:
        row = self.row_at(event)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if row >= 0 else Qt.CursorShape.ArrowCursor)
        at = event.globalPosition().toPoint()
        if at != self.card.mouse_at:            # Qt also reports a still mouse when the rows change under it
            self.card.mouse_at = at
            if row >= 0:
                self.hovered.emit(row)

    def mousePressEvent(self, event) -> None:
        self.pressed_row = self.row_at(event)
        if self.pressed_row >= 0:
            self.hovered.emit(self.pressed_row)
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        self.mousePressEvent(event)             # two quick clicks are two clicks

    def mouseReleaseEvent(self, event) -> None:
        row, self.pressed_row = self.pressed_row, -1
        if row >= 0 and row == self.row_at(event):
            if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
                self.picked.emit(row, event.button() == Qt.MouseButton.RightButton)
        event.accept()

    def contextMenuEvent(self, event) -> None:
        event.accept()                          # the right button was a pick already


class RowDelegate(QStyledItemDelegate):
    """Draws a Line. The cursor's row has a bar at its left end, a bold
    label and a background: marked without relying on the colour. While the
    rows have the keys it has a > too, as a word on a card has."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(0, self.parent().row_height())

    def paint(self, painter: QPainter, option, index) -> None:
        rows = self.parent()
        line = rows.model().line(index.row())
        current = index.row() == rows.cur
        r = option.rect
        font = QFont(rows.font())
        fm = QFontMetrics(font)
        ch = fm.horizontalAdvance("0")
        # everything stands on one line of writing: centred by its own height, a text with an emoji or
        # Japanese in it (another font, taller) would sit lower than its neighbours
        base = r.top() + (r.height() - fm.height()) // 2 + fm.ascent()
        if line.head:
            painter.setFont(font)
            painter.setPen(rows.colour("quiet"))
            painter.drawText(QPoint(r.left() + 2 * ch, r.bottom() + 1 - round(fm.height() * 0.15) - fm.descent()),
                             line.label)
            return
        if line.apart and not current:
            painter.fillRect(QRect(r.left(), r.top(), r.width(), 1), rows.colour("thin"))
        if current:
            painter.fillRect(r, rows.colour("current"))
            painter.fillRect(QRect(r.left(), r.top(), max(3, ch // 3), r.height()), rows.colour("bar"))
        left, right = r.left() + 2 * ch, r.right() + 1 - 2 * ch    # the scroll bar fits into the margin
        label_w = QFontMetrics(font).horizontalAdvance(line.label)
        # the words on the right, from the right end; the first one gives way to the label
        painter.setFont(font)
        for i in range(len(line.right) - 1, -1, -1):
            text, style, letters = line.right[i]
            text = text.translate(BREAKS)
            width = max(letters * ch, fm.horizontalAdvance(text))
            if i == 0:
                room = right - left - min(label_w, round((right - left) * 0.6)) - 3 * ch
                if width > room:
                    text, width = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(0, room)), max(0, room)
            if text:
                painter.setPen(rows.colour({"ink": "ink", "done": "match"}.get(style, "quiet")))
                painter.drawText(QPoint(right - fm.horizontalAdvance(text), base), text)
            if width:
                right -= width + 3 * ch
        font.setBold(current)
        if current and rows.hasFocus():         # in the margin: no label moves
            painter.setPen(rows.colour("match"))
            painter.setFont(font)
            painter.drawText(QPoint(left - round(1.5 * ch), base), ">")
        self.draw_label(painter, rows, font, line, left, base, max(0, right - left))

    def draw_label(self, painter, rows, font, line, left: int, base: int, width: int) -> None:
        text = QFontMetrics(font).elidedText(line.label, Qt.TextElideMode.ElideRight, width)
        painter.setPen(rows.colour("ink"))
        painter.setFont(font)
        if not line.spans:
            painter.drawText(QPoint(left, base), text)
            return
        layout = QTextLayout(text, font)        # one layout, so Arabic or Hindi letters stay joined
        option = QTextOption(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute)
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(option)
        end = _units(text) - 1 if text != line.label else 1 << 30      # the dots are no match
        ink, match = rows.colour("ink"), rows.colour("match")
        alike = max(abs(a - b) for a, b in zip(ink.getRgb(), match.getRgb())) < 60     # a theme of one colour
        marks = []
        for start, size in line.spans:
            if start < end:
                mark = QTextLayout.FormatRange()
                mark.start, mark.length = start, min(size, end - start)
                mark.format = QTextCharFormat()
                mark.format.setForeground(match)
                mark.format.setFontUnderline(alike)
                marks.append(mark)
        layout.setFormats(marks)
        layout.beginLayout()
        laid = layout.createLine()
        laid.setLineWidth(width + 1)
        layout.endLayout()
        layout.draw(painter, QPointF(left, base - laid.ascent()))


# ---------- the card ----------

class _Outside(QObject):
    """Watches the window behind a card: a press there closes the card and
    goes no further (nothing behind is clicked by accident, and nothing is
    played by the second half of a double click), and the card keeps its
    place when that window moves."""

    def __init__(self, card, window):
        super().__init__(window)
        self.card, self.window, self.swallow = card, window, False
        self.second = QTimer(self)              # runs while the closing click can still become a double click
        self.second.setSingleShot(True)
        self.second.setInterval(QApplication.doubleClickInterval())
        self.second.timeout.connect(self.leave)
        window.installEventFilter(self)

    def stop(self) -> None:
        """The card closed; when a press did it, the rest of that click is still to come."""
        if not self.swallow:
            self.leave()

    def leave(self) -> None:
        if self.window is not None:
            self.window.removeEventFilter(self)
            self.window = None
            self.deleteLater()

    def eventFilter(self, obj, event) -> bool:
        t = event.type()
        if t == QEvent.Type.MouseButtonPress and self.card.closed:
            self.swallow = False                # a new click: it counts (of a double click Qt sends the next one too)
        elif t in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.swallow = True
            if not self.card.closed:
                self.card.reject()
            return True
        elif t == QEvent.Type.MouseButtonRelease and self.swallow:
            self.swallow = False                # the end of the click that closed the card
            self.second.start()
            return True
        elif t in (QEvent.Type.Resize, QEvent.Type.Move) and not self.card.closed:
            QTimer.singleShot(0, self.card.place)
        return False


class Box(QLineEdit):
    """The text box: it asks the card first, so the arrows and Enter work
    while the typing goes on."""

    def __init__(self, card, placeholder: str, longest: int):
        super().__init__(card)
        self.card = card
        self.setMaxLength(longest)      # a whole page pasted by mistake would only hold the search up
        self.setPlaceholderText(placeholder)
        self.setAccessibleName(placeholder)
        self.mark = ClearMark(self)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.mark.place()

    def keyPressEvent(self, event) -> None:
        if self.card.steer(event):
            event.accept()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.card.show_foot()           # what Enter does is another thing while a word button has the keys


class WordButton(QPushButton):
    """A word that is a button; the foot line tells of it while it has the keys."""

    def __init__(self, card, text: str):
        super().__init__(text, card)
        self.card = card
        self.setObjectName("word")
        self.setProperty("main", "true")
        self.setAutoDefault(False)      # the card gives Enter to the row, or to the word that has the focus

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.card.show_foot()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space:
            super().keyPressEvent(event)
        else:
            event.ignore()              # the card's (Qt's own arrows would walk another way)


class Said(QLabel):
    """A line of text that is shortened to the room it has instead of
    widening the card, whole parts from the end first; `last` is always
    shown, the words before it give way. A screen reader gets all of it."""

    def __init__(self, card, name: str):
        super().__init__(card)
        self.setObjectName(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.whole, self.parts, self.last = "", ("",), ""

    def say(self, *parts, last: str = "") -> None:
        parts = tuple(p.translate(BREAKS) for p in parts)
        if (parts, last) != (self.parts, self.last):
            self.parts, self.last, self.whole = parts, last, ", ".join(x for x in (*parts, last) if x)
            self.setAccessibleName(self.whole)
            self.shorten()

    def shorten(self) -> None:
        fm, end, n = self.fontMetrics(), f", {self.last}" if self.last else "", len(self.parts)
        width = self.contentsRect().width() - fm.horizontalAdvance(end)
        while n > 1 and fm.horizontalAdvance(", ".join(self.parts[:n])) > width:
            n -= 1
        self.setText(fm.elidedText(", ".join(self.parts[:n]), Qt.TextElideMode.ElideRight, width) + end)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.shorten()


class FlatCard(Card):
    """A frameless card in the upper part of the window with a text box and
    rows. One cursor walks all of its lists (`views`), past the headings.
    The keys are in the box, in the rows (Tab) or on a word of the card."""
    LETTERS = 76                        # the width, in letters of the font
    ROWS = 10                           # rows shown at once
    LONGEST = 200                       # letters the box takes

    def __init__(self, parent, title: str, placeholder: str):
        super().__init__(parent, title)
        self.setModal(False)            # a modal card never hears of a click outside
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("palette")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)         # a click on its edge must not take the keys from the box
        self.setAccessibleName(title)
        self.closed = False             # set the moment it closes; late answers for it are dropped
        self.views = []
        self.stops = []                 # (view, row) of every row the cursor can be on
        self.cursor = -1
        self.outside = None
        self.mouse_at = QPoint(-1, -1)
        self.rows_shown = self.ROWS
        self.box = Box(self, placeholder, self.LONGEST)
        self.box.setObjectName("palette-box")
        self.foot = Said(self, "palette-foot")

    def footer(self, *words) -> QWidget:
        """The foot line and the word buttons beside it, under a thin rule."""
        w = QWidget(self)
        w.setObjectName("palette-footer")
        self.foot_row = QHBoxLayout(w)
        self.foot_row.setSpacing(0)
        self.foot_row.addWidget(self.foot, 1)
        for word in words:
            self.foot_row.addWidget(word)
        return w

    # ---------- opening, place and closing ----------

    def open(self) -> None:
        self.show()

    def exec(self) -> int:
        """As QDialog's, but not modal (see __init__)."""
        loop = QEventLoop(self)
        self.finished.connect(loop.quit)
        self.show()
        loop.exec()
        return self.result()

    def showEvent(self, event) -> None:
        self.mouse_at = QCursor.pos()
        behind = self.parentWidget().window().windowHandle() if self.parentWidget() else None
        if behind is not None and self.outside is None:
            self.outside = _Outside(self, behind)
        super().showEvent(event)
        self.box.setFocus()
        self.raise_()
        self.activateWindow()

    def setVisible(self, on: bool) -> None:
        if on and not self.isVisible():
            self.place()                # before the first frame, so it never jumps
        super().setVisible(on)

    def place(self) -> None:
        """Centred in the upper part of the window, whole on its screen; as
        many rows as there is height for."""
        if self.closed:
            return
        behind = self.parentWidget().window().frameGeometry() if self.parentWidget() else None
        screen = QGuiApplication.screenAt(behind.center()) if behind is not None else None
        screen = (screen or QGuiApplication.primaryScreen()).availableGeometry()
        behind = behind or screen
        for w in (self, self.box, self.foot, *self.views, *self.findChildren(QPushButton), *self.findChildren(Said)):
            w.ensurePolished()          # the stylesheet's font now: everything below is measured in it
        self.align()
        ch, line = self.box.fontMetrics().horizontalAdvance("0"), self.views[0].row_height()
        width = min(self.LETTERS * ch, max(round(behind.width() * 0.92), 44 * ch), screen.width())
        top = max(screen.top(), behind.top() + round(behind.height() * 0.12))
        self.rows_shown = most = min(self.ROWS, self.rows_wanted())
        self.fit()
        self.layout().activate()
        rest = self.sizeHint().height() - self.rows_height()
        room = max(screen.bottom() - top, screen.height() // 2)
        self.rows_shown = max(min(3, most), min(most, (room - rest) // line))
        height = rest + self.rows_shown * line
        top = max(screen.top(), min(top, screen.bottom() + 1 - height))
        left = max(screen.left(), min(behind.center().x() - width // 2, screen.right() + 1 - width))
        self.fit()
        self.setFixedSize(width, height)
        self.setGeometry(left, top, width, height)

    def align(self) -> None:
        """The box, the title and the foot begin where the rows' labels do;
        the rows themselves go from edge to edge."""
        ch, line = self.box.fontMetrics().horizontalAdvance("0"), self.box.fontMetrics().height()
        self.layout().setContentsMargins(1, round(line * 0.5), 1, 1)
        self.foot_row.setContentsMargins(0, 1, max(0, 2 * ch - 8), 0)   # a word button has 8 of its own
        self.box.setTextMargins(2 * ch - 2, 0, 2 * ch, 0)       # a line edit adds 2 of its own
        for w in self.findChildren(Said):
            w.setContentsMargins(2 * ch, round(line * 0.3), ch, round(line * 0.3))
        self.box.mark.inset = max(0, 2 * ch - round(self.box.mark.side() * 0.33))       # the x ends where the rows do
        self.box.mark.place()
        for w in self.findChildren(WordButton):
            w.setMinimumHeight(round(line * 1.6))

    def rows_height(self) -> int:
        return sum(v.minimumHeight() for v in self.views)

    def fit(self) -> None:
        """The lists as high as their rows; the last list of the card with
        many rows gives way so that all together show at most rows_shown."""
        left = self.rows_shown
        for v in sorted(self.views, key=lambda v: v.model().rowCount()):
            v.show_rows(left)
            left -= min(left, v.model().rowCount())

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        t = event.type()
        if t == QEvent.Type.ActivationChange and not self.isActiveWindow():
            # another window of ours was chosen (its title bar, the lyrics window). Later than the press
            # itself, which _Outside takes; another program in front leaves the card as it is.
            QTimer.singleShot(150, self.leave_if_behind)
        elif t in (QEvent.Type.FontChange, QEvent.Type.StyleChange) and self.isVisible():
            QTimer.singleShot(0, self.place)

    def leave_if_behind(self) -> None:
        if not self.closed and QApplication.activeWindow() not in (None, self):
            self.reject()

    def gone(self) -> bool:
        """Closed, or taken along by the window it belonged to."""
        return self.closed or not isValid(self)

    def done(self, result: int) -> None:
        if self.closed:
            return
        self.closed = True
        if self.outside is not None:
            self.outside.stop()
            self.outside = None
        super().done(result)
        self.deleteLater()              # gone with its timers and lists (it is parented to the window)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)        # the edge that a frameless card needs over a window of its own colour
        painter.setPen(self.views[0].colour("rule"))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    # ---------- the cursor ----------

    def add_view(self, draw, name: str) -> Rows:
        view = Rows(self, draw, name)
        view.hovered.connect(lambda row: self.on_mouse(view, row))
        view.picked.connect(lambda row, right: self.on_click(view, row, right))
        self.views.append(view)
        return view

    def list_stops(self) -> None:
        self.stops = [(v, i) for v in self.views for i, item in enumerate(v.model().items) if not self.is_head(item)]

    def item(self):
        """What the cursor is on, or None."""
        if not 0 <= self.cursor < len(self.stops):
            return None
        view, row = self.stops[self.cursor]
        return view.model().items[row]

    def set_cursor(self, at: int, scroll: bool = True) -> None:
        self.cursor = at if 0 <= at < len(self.stops) else -1
        view, row = self.stops[self.cursor] if self.cursor >= 0 else (None, -1)
        for v in self.views:
            v.set_current(row if v is view else -1)
        if view is not None and scroll:
            view.keep_in_view(row)
        if self.in_rows():              # the list with the cursor has the keys; a screen reader hears its row from Qt
            (view or self.box).setFocus()
        elif view is not None:
            self.say_row(view.model().line(row).said)
        self.show_foot()

    def say_row(self, text: str) -> None:
        """The row, to a screen reader: while the keyboard stays in the box
        nothing else would tell of it."""
        if QAccessible.isActive() and text:
            QAccessible.updateAccessibility(
                QAccessibleAnnouncementEvent(self.box, f"{text}, {self.cursor + 1} of {len(self.stops)}"))

    def move(self, delta: int) -> None:
        n = len(self.stops)
        if not n:
            return
        if abs(delta) == 1:
            self.set_cursor((self.cursor + delta) % n if self.cursor >= 0 else 0)
        else:                           # a page: no wrapping
            self.set_cursor(max(0, min(n - 1, self.cursor + delta)))

    def on_mouse(self, view, row: int) -> None:
        self.touch()
        self.set_cursor(self.stops.index((view, row)), scroll=False)

    def on_click(self, view, row: int, right: bool) -> None:
        self.on_mouse(view, row)
        self.pick(alternate=right)

    def anchor(self) -> QPoint:
        """Where a menu for the current row belongs, on the screen."""
        if self.cursor < 0:
            return self.mapToGlobal(QPoint(0, 0))
        view, row = self.stops[self.cursor]
        r = view.visualRect(view.model().index(row))
        return view.viewport().mapToGlobal(QPoint(r.left() + 2 * view.fontMetrics().horizontalAdvance("0"), r.bottom()))

    # ---------- keys ----------

    def in_rows(self) -> bool:
        return isinstance(self.focusWidget(), Rows)

    def typing(self) -> bool:
        return not isinstance(self.focusWidget(), (Rows, WordButton))

    def to_rows(self) -> None:
        """The keys to the rows, where letters are keys again."""
        if self.stops:
            self.touch()
            if self.cursor < 0:
                self.set_cursor(0)
            self.stops[self.cursor][0].setFocus()

    def focusNextPrevChild(self, forward: bool) -> bool:
        """Tab: from the box to the rows, from anywhere else back to it.
        Shift+Tab goes round the other way, past the card's words."""
        on, words = self.focusWidget(), self.findChildren(WordButton)
        at = words.index(on) if on in words else len(words) if on is self.box else -1
        self.hand = "left"              # whose key Tab is: the foot names that hand's
        if forward and on is self.box or not forward and at == 0:
            self.to_rows()
        elif not forward and at > 0:
            words[at - 1].setFocus()
        else:
            self.box.setFocus()
        return True

    def steer(self, event) -> bool:
        """The keys that are not text: True when one was used. Outside the
        box the keymap's keys count too, whatever they were changed to."""
        name, held = keymod.key_name(event), event.isAutoRepeat()
        typing = self.typing()
        action = None if typing else keymod.action_for(self.keymap, name)
        if not typing and (name in keymod.LEFT_KEYS) != (name in keymod.RIGHT_KEYS):
            self.hand = "left" if name in keymod.LEFT_KEYS else "right"
        way = action if action in ("up", "down") else name
        if way in ("up", "down"):
            self.touch()
            self.move(-1 if way == "up" else 1)
        elif name in ("pageup", "pagedown"):
            self.touch()
            self.move((self.rows_shown - 1) * (-1 if name == "pageup" else 1))
        elif name == "enter" or action == "open":
            if not held:                        # Enter held down runs one thing once
                self.touch()
                self.pick(alternate=name == "enter" and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        elif name.startswith("ctrl+") and keymod.action_for(self.keymap, name) == "item_menu":
            self.touch()
            self.pick(alternate=True)
        elif name == "escape":
            self.reject()
        elif action == "back" or (name == "backspace" and not typing):
            if not held:
                self.box.setFocus()
        elif name == "backspace" and not self.box.text():
            if not held:                        # the right hand's way out; the one that emptied the box stops there
                self.reject()
        else:
            return False
        return True

    def keyPressEvent(self, event) -> None:
        """Keys while the rows or a word of the card have them: the open
        keys press the word, up and down leave it for the rows, any letter
        that is no key here goes on in the text box."""
        word, name = self.focusWidget(), keymod.key_name(event)
        action = keymod.action_for(self.keymap, name)
        if isinstance(word, WordButton) and (name == "enter" or action == "open"):
            if not event.isAutoRepeat():
                word.click()
        elif isinstance(word, WordButton) and (name in ("up", "down") or action in ("up", "down")):
            self.to_rows()
        elif self.steer(event):
            event.accept()
        elif event.text().isprintable() and event.text():
            self.box.setFocus()
            self.box.insert(event.text())

    def key(self) -> str:
        """What picks the row, as the foot names it: letters are text in the box."""
        return "Enter" if self.typing() else self.open_key()

    def way(self) -> str:
        """The foot's last words: where Tab, or back, brings the keys."""
        if not self.stops or isinstance(self.focusWidget(), WordButton):
            return ""
        return f"{self.cap('back', but='escape') or 'Tab'} for the box" if self.in_rows() else "Tab for the list"

    def way_out(self) -> list:
        """What the foot says of the right hand's way to close the card (Esc stands beside the word that does)."""
        return ["Backspace to close"] if self.hand == "right" and self.typing() and not self.box.text() else []

    # ---------- the parts each card fills in ----------

    def rows_wanted(self) -> int:
        """How many rows the card could ever need: its height is set once,
        so it does not change size under the eyes while the text grows."""
        return self.ROWS

    def is_head(self, item) -> bool:
        """Whether this item is a heading (asked for every row, so without drawing it)."""
        return False

    def touch(self) -> None:
        """The user did something."""

    def show_foot(self) -> None:
        pass


# ---------- find and do ----------

class Finder(FlatCard):
    """Play, find or do anything. The card is closed before `picked` comes,
    so what it opens is never under it; `at` is where a menu belongs."""
    picked = Signal(object, bool)       # the Entry; True: its menu is wanted (Shift+Enter, right click)

    def __init__(self, parent, index_or_entries, empty_entries=(), placeholder: str = "play, find or do anything"):
        super().__init__(parent, "Find and do", placeholder)
        self.index = index_or_entries if isinstance(index_or_entries, Index) else Index(index_or_entries)
        self.empty = sorted(empty_entries, key=lambda e: -e.used)       # recently used first, else as given
        self.query = ""
        self.at = QPoint()
        self.found = self.add_view(self.draw, "Results")
        self.search = self.add_view(self.draw, "Search Spotify")        # always in view under the results
        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        layout.addWidget(self.box)
        layout.addWidget(self.found)
        layout.addWidget(self.search)
        layout.addStretch(1)
        self.leave = WordButton(self, "close (Esc)")
        self.leave.setAccessibleName("Close this card")
        self.leave.clicked.connect(self.reject)
        layout.addWidget(self.footer(self.leave))
        self.box.textChanged.connect(self.refresh)
        self.refresh("")

    def draw(self, e: Entry) -> Line:
        right = [(e.note, "quiet", 0)] if e.note else []
        if e.keys:
            right.append((e.keys, "quiet", 0))
        spans = matched(e.label, self.query, f"{e.words} {e.note}") if self.query and e.kind != "search" else []
        return Line(e.label, spans, right, said=", ".join(x for x in (e.label, e.note, e.keys) if x),
                    apart=e.kind == "search" and self.found.model().rowCount() > 0)

    def refresh(self, text: str) -> None:
        """The rows for this text; the best one under the cursor."""
        self.query = text.strip()
        self.found.model().fill(self.index.find(self.query) if self.query else self.empty)
        self.search.model().fill([Entry(f'search Spotify for "{self.query}"', kind="search", payload=self.query,
                                        verb="search Spotify")] if self.query else [])
        self.found.cur = self.search.cur = -1
        self.list_stops()
        self.fit()
        self.found.verticalScrollBar().setValue(0)
        self.set_cursor(0)

    def show_foot(self) -> None:
        e = self.item()
        if isinstance(self.focusWidget(), WordButton):
            self.foot.say(f"{self.key()} to close")
        elif e is None:
            self.foot.say("Type a song, a playlist, or what you want to do")
        else:
            nothing = "Nothing of yours matches. " if self.query and not self.found.model().rowCount() else ""
            menu = ["Shift+Enter for its menu"] if e.kind in WITH_MENU and (self.typing() or self.hand == "right") else []
            self.foot.say(f"{nothing}{self.key()} to {e.does()}", *self.way_out(), *menu, last=self.way())

    def pick(self, alternate: bool = False) -> None:
        e = self.item()
        if e is not None:
            self.at = self.anchor()
            self.accept()
            self.picked.emit(e, alternate and e.kind in WITH_MENU)


# ---------- add to playlist ----------

class _Target:
    """A playlist in the AddToPlaylist card and what is known of it."""
    __slots__ = ("playlist", "name", "total", "inside", "which", "added", "before", "said", "group", "learnt", "want")

    def __init__(self, playlist: dict, group: str = "rest"):
        self.playlist = playlist
        self.name = playlist.get("name") or "Untitled"
        self.total = playlist.get("total")
        self.inside = None              # how many of the songs are in it (None: not known yet)
        self.which = None               # the uris of those, once the window told
        self.added = None               # the songs this card added, to take the same ones out again
        self.before = None              # [(total, inside, which)] before each press Spotify has not answered yet
        self.said = ""                  # what was done here
        self.group = group              # "new", "in", "rest"
        self.want = None                # how many of the songs should be in it after the last press
        self.learnt = 0.0               # when it turned out, under the cursor, to have the songs already


class AddToPlaylist(FlatCard):
    """Add one song or many to playlists. Enter, open in the rows, or a click
    puts them in or takes them out and says so at once; the card stays for
    the next one. What Spotify answers comes back through failed() and
    playlist_made()."""
    add = Signal(object, list)          # playlist, the tracks to add (the missing ones when known)
    remove = Signal(object, list)       # playlist, the tracks to take out
    new_playlist = Signal(list, str)    # tracks, the new playlist's name
    HEADS = {"new": "Just made", "in": "Already in", "rest": "Your playlists"}
    ROWS = 12
    LONGEST = 100                       # as long as Spotify lets a playlist's name be

    def __init__(self, parent, tracks: list, playlists: list):
        self.tracks = list(tracks)
        self.one = len(self.tracks) == 1
        name = f'"{self.tracks[0]["name"]}"' if self.one and self.tracks[0].get("name") else \
            "this song" if self.one else f"{len(self.tracks)} songs"
        super().__init__(parent, f"Add {name} to a playlist", "find a playlist, or name a new one")
        self.these = "this song" if self.one else "these songs"
        self.targets = [_Target(p) for p in playlists]
        self.by_id = {t.playlist.get("id"): t for t in self.targets}
        self.names = None               # the Index of the playlists' names, built with the first letter
        self.touched = False            # from the first key on, no row changes its group
        self.placed = None              # the playlist the card itself put the cursor on; None once the user moved it
        self.title = Said(self, "palette-title")
        self.title.say(f"Add {name} to a playlist")
        self.fresh = self.add_view(self.draw_new, "New playlist")
        self.fresh.model().fill([""])
        self.list = self.add_view(self.draw, "Playlists")
        self.finish = WordButton(self, "done (Esc)")
        self.finish.setAccessibleName("Done, close this card")
        self.finish.clicked.connect(self.accept)
        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        layout.addWidget(self.title)
        layout.addWidget(self.box)
        layout.addWidget(self.fresh)
        layout.addWidget(self.list)
        layout.addStretch(1)
        layout.addWidget(self.footer(self.finish))
        self.regroup_timer = QTimer(self)       # many answers at once make one new order
        self.regroup_timer.setSingleShot(True)
        self.regroup_timer.setInterval(0)
        self.regroup_timer.timeout.connect(self.regroup)
        self.box.textChanged.connect(self.on_text)
        self.refresh()

    # ---------- what the window tells ----------

    def set_membership(self, playlist_id, inside) -> None:
        """How many of the tracks the playlist has: a number, or (better) the
        uris of those it has, so only the missing ones are added."""
        t = None if self.gone() else self.by_id.get(playlist_id)
        if t is None or t.added is not None or t.said in ("added", "removed"):
            return                      # closed, not in the list, or changed here since: what is shown is newer
        n = len(self.tracks)
        if not isinstance(inside, int):
            t.which = set(inside)
            inside = sum(x.get("uri") in t.which for x in self.tracks)
        t.inside = max(0, min(n, inside))
        full = t.inside == n
        if full and self.isVisible() and self.item() is t:
            t.learnt = time.monotonic()
        if not self.touched and t.group != ("in" if full else "rest"):
            t.group = "in" if full else "rest"
            self.regroup_timer.start()
        self.redraw(t)

    def failed(self, playlist_id, why: str = "not changed") -> None:
        """Spotify refused the last change: the row is as before and says so.
        A playlist made here (playlist_made came first) stays, without the songs."""
        t = None if self.gone() else self.by_id.get(playlist_id)
        if t is not None and t.before is None and t.group == "new" and t.said == "added":
            t.before, why = [(0, 0, set())], "made, the songs are not in it" if why == "not changed" else why
        if t is not None and t.before is not None:
            t.total, t.inside, t.which = t.before[0]        # (the presses after a refused one go with it)
            t.before = t.added = None
        if t is not None:
            t.said = why
            self.redraw(t)

    def truth(self, playlist_id, total, uris: set) -> None:
        """What the playlist really holds, now that nothing is under way."""
        t = None if self.gone() else self.by_id.get(playlist_id)
        if t is None:
            return
        was = t.before[0][1] if t.before else None      # how many were in it before the presses this is about
        t.before, t.which = None, set(uris)
        t.total = total if isinstance(total, int) else t.total
        t.inside = sum(x.get("uri") in t.which for x in self.tracks)
        t.added = [x for x in t.added if x.get("uri") in t.which] or None if t.added else None
        if t.said in ("added", "removed") and t.want is not None and t.inside != t.want:
            t.said = "not changed" if t.inside == was else ""       # some of them: then their number says it
        self.redraw(t)

    def playlist_made(self, playlist: dict) -> None:
        """The playlist that new_playlist asked for exists: its row can be
        used like the others. Its "total" says how many of the songs Spotify
        took: Enter adds the rest to it, never to a second playlist."""
        t = None if self.gone() else next((t for t in self.targets if t.group == "new" and not t.playlist.get("id")
                                           and t.name == playlist.get("name")), None)
        if t is not None:
            t.playlist = playlist
            self.by_id[playlist.get("id")] = t
            took = playlist.get("total")
            if isinstance(took, int) and took < len(self.tracks) and t.said == "added":
                t.total = t.inside = took
                t.which = {x.get("uri") for x in self.tracks[:took]}        # they go in in this order
                t.added, t.said = None, "" if took else "made, the songs are not in it"
            self.redraw(t)

    def playlist_failed(self, name: str, why: str = "not made") -> None:
        t = None if self.gone() else next((t for t in self.targets if t.group == "new" and not t.playlist.get("id")
                                           and t.name == name), None)
        if t is not None:
            t.said, t.total, t.inside = why, None, 0
            self.redraw(t)

    # ---------- rows ----------

    def new_name(self) -> str:
        """The name a new playlist gets: the typed one; else the song's, as
        Spotify does it, or the album's when the songs share one."""
        typed = " ".join(self.box.text().split())
        if typed:
            return typed
        if self.one:
            return self.tracks[0].get("name") or "New playlist"
        albums = {(x.get("album") or {}).get("name") or "" for x in self.tracks}
        return albums.pop() or "New playlist" if len(albums) == 1 else "New playlist"

    def draw_new(self, _item) -> Line:
        typed = " ".join(self.box.text().split())
        label = f'New playlist "{typed}"' if typed else f"New playlist with {self.these}"
        return Line(label, said=label)

    def state(self, t: _Target) -> tuple:
        """(words, style) for a row's right end."""
        n = len(self.tracks)
        if not n:
            return "", "quiet"
        if t.said:
            return t.said, "done" if t.said == "added" else "ink"
        if t.inside is None:
            return "looking...", "quiet"
        if t.inside == n:
            return "in it", "ink"
        return (f"{t.inside} of {n} in it", "ink") if t.inside else ("", "quiet")

    def rows_wanted(self) -> int:
        return len(self.targets) + 1 + len(self.HEADS)      # the row for a new one, and the headings

    def is_head(self, item) -> bool:
        return isinstance(item, str) and item in self.HEADS

    def draw(self, t) -> Line:
        if isinstance(t, str):
            return Line(self.HEADS[t], head=True, said=self.HEADS[t])
        words, style = self.state(t)
        n = len(self.tracks)
        count = "" if t.total is None else f"{t.total:,} song{'' if t.total == 1 else 's'}"
        wide = len("looking..." if self.one else f"{n} of {n} in it")   # one column, so the counts stay in line
        return Line(t.name, matched(t.name, self.box.text()) if self.box.text().strip() else [],
                    [(count, "quiet", 0), (words, style, max(wide, len("looking...")))],
                    said=", ".join(x for x in (t.name, count, words) if x))

    def redraw(self, t: _Target) -> None:
        """One row again in its place."""
        items = self.list.model().items
        for i, x in enumerate(items):
            if x is t:
                self.list.model().redraw(i)
                break
        if self.item() is t:
            self.show_foot()

    def refresh(self, on=None) -> None:
        """The rows for the text in the box, the cursor on `on` (a playlist),
        or on the first playlist that does not have the songs yet: Enter
        then never makes a playlist by accident."""
        text = self.box.text().strip()
        if text:
            if self.names is None:
                self.names = Index([Entry(t.name, kind="playlist", payload=t) for t in self.targets])
            shown = [e.payload for e in self.names.find(text, 1000)]
        else:
            shown = self.targets
        items = []
        for group in self.HEADS:
            members = [t for t in shown if t.group == group]
            if members:
                items += [group, *members]
        self.list.model().fill(items)
        self.fresh.model().redraw(0)
        self.list.cur = -1
        self.list_stops()
        self.fit()
        self.list.verticalScrollBar().setValue(0)
        places = {id(v.model().items[row]): i for i, (v, row) in enumerate(self.stops)}
        first = next((i for i, (v, row) in enumerate(self.stops) if v is self.list
                      and v.model().items[row].group == "rest"), min(1, len(self.stops) - 1))
        if text and shown:
            first = places[id(shown[0])]        # the best match, whichever group it is in
        at = places.get(id(on), first) if on is not None else first
        self.placed = self.stops[at][0].model().items[self.stops[at][1]]
        self.set_cursor(at)
        if self.cursor >= 0 and self.stops[self.cursor][1] <= self.rows_shown - 3:
            self.list.verticalScrollBar().setValue(0)       # the first heading stays in view

    def regroup(self) -> None:
        """What is known now put in order, while nothing was pressed yet; the
        cursor stays on its playlist."""
        self.regroup_timer.stop()
        if not self.touched and not self.closed:
            self.refresh(on=self.item() if self.isVisible() else None)

    def setVisible(self, on: bool) -> None:
        if on and self.regroup_timer.isActive():
            self.regroup()              # answers from before the card shows: in order from its first frame
        super().setVisible(on)

    def touch(self) -> None:
        self.touched = True

    def move(self, delta: int) -> None:
        self.placed = None
        super().move(delta)

    def on_mouse(self, view, row: int) -> None:
        self.placed = None
        super().on_mouse(view, row)

    def on_text(self, _text: str) -> None:
        self.touch()
        self.refresh()

    # ---------- doing ----------

    def show_foot(self) -> None:
        t, n = self.item(), len(self.tracks)
        it, key = "it" if self.one else f"all {n}", self.key()
        name = f'"{t.name}"' if isinstance(t, _Target) else ""
        if isinstance(self.focusWidget(), WordButton):
            text = f"{key} to close"
        elif not n:
            text = "No songs to add"
        elif t is None:
            text = "No playlists yet"
        elif isinstance(t, str):
            text = f'{key} to make "{self.new_name()}" with {self.these}'
        elif not t.playlist.get("id"):
            text = f"{name} is being made" if t.inside else f"{name} was not made. {key} to try again"
        elif t.inside == n and t.added is None and self.placed is t:
            text = f"{name} has {'it' if self.one else 'them'} already"
        elif t.inside == n:
            out = "it" if self.one else f"the {len(t.added)}" if t.added and len(t.added) < n else it
            text = f"{key} to take {out} out of {name}"
        elif t.which is not None and t.inside:
            text = f"{key} to add the {n - t.inside} missing to {name}"
        else:
            text = f"{key} to add {it} to {name}"
        self.foot.say(text, *self.way_out(), last=self.way() if n else "")

    def pick(self, alternate: bool = False) -> None:
        t = self.item()
        if alternate or not self.tracks or t is None or self.closed:
            return                      # a right click has no meaning here and must not change or make a playlist
        if isinstance(t, str):
            self.make_new()
        elif t.playlist.get("id"):
            self.toggle(t)
        elif t.group == "new" and not t.inside:         # it was not made: once more
            t.inside, t.total, t.said = len(self.tracks), len(self.tracks), "added"
            self.redraw(t)
            self.new_playlist.emit(list(self.tracks), t.name)
        if self.box.text():
            self.box.selectAll()        # the next letters look for the next playlist

    def toggle(self, t: _Target) -> None:
        n = len(self.tracks)
        if t.inside == n and t.added is None and (self.placed is t or time.monotonic() - t.learnt < 0.6):
            # Enter was meant to add: the card chose this row (a name was typed, or all playlists have the
            # song), or the answer that it is there came a moment before
            t.learnt, self.placed = 0.0, None
            it = "it" if self.one else "them"
            text = f'"{t.name}" has {it} already. {self.key()} again to take {it} out'
            self.foot.say(text, last=self.way())
            self.say_row(text)
            return
        before = (t.total, t.inside, t.which)
        if t.inside == n:
            gone = t.added if t.added is not None else list(self.tracks)
            t.inside = n - len(gone)
            t.which = None if t.which is None else t.which - {x.get("uri") for x in gone}
            t.total = None if t.total is None else max(0, t.total - len(gone))
            t.added, t.said, t.want = None, "removed", t.inside
            t.before = [*(t.before or []), before]
            self.remove.emit(t.playlist, gone)
        else:
            missing = [x for x in self.tracks if t.which is None or x.get("uri") not in t.which]
            t.total = None if t.total is None else t.total + len(missing)
            t.inside = n
            t.which = None if t.which is None else t.which | {x.get("uri") for x in missing}
            t.added, t.said, t.want = missing, "added", n
            t.before = [*(t.before or []), before]
            self.add.emit(t.playlist, missing)
        self.redraw(t)
        self.say_row(f"{t.said}, {t.name}")

    def make_new(self) -> None:
        """The new playlist is in the list at once, the cursor on it: a
        second Enter cannot make a second one."""
        name = self.new_name()
        t = _Target({"id": None, "name": name, "total": len(self.tracks)}, group="new")
        t.inside, t.added, t.said = len(self.tracks), list(self.tracks), "added"
        self.targets.insert(0, t)
        self.names = None
        self.box.blockSignals(True)
        self.box.clear()
        self.box.blockSignals(False)
        self.refresh(on=t)
        self.new_playlist.emit(list(self.tracks), name)


# ---------- colours ----------

def palette_css(c, size: int = DEFAULT_SIZE) -> str:
    """The rules of these cards, for theme.EXTRA_CSS. The rows are drawn by
    hand; their colours reach them as properties. The current row has the
    ground it has in every menu and dialog. What is measured in letters is
    set in FlatCard.align."""
    current = c.selection_panel
    on = (c.panel, current)

    def px(n: int) -> int:              # as in theme.stylesheet
        return max(1, round(n * size / DEFAULT_SIZE))
    rule = themes.mix(c.muted, c.panel, 0.4)        # the card's edge: seen against a window of nearly the same colour
    ink, quiet, match = (readable(x, on, TEXT) for x in (c.foreground, c.muted, c.accent))
    return f"""
    QDialog#palette {{ background: {c.panel}; }}
    QListView#palette-rows {{ background: {c.panel}; border: none; outline: none; padding: 0;
                              qproperty-ink: {ink}; qproperty-quiet: {quiet}; qproperty-match: {match};
                              qproperty-bar: {c.accent}; qproperty-current: {current};
                              qproperty-rule: {rule}; qproperty-thin: {c.rule}; }}
    QListView#palette-rows QScrollBar:vertical {{ background: transparent; }}
    QWidget#palette-footer {{ background: {c.panel}; border-top: 1px solid {c.rule}; }}
    QLineEdit#palette-box {{ background: {c.panel}; padding: {px(4)}px 0 {px(7) + 1}px 0;
                             placeholder-text-color: {quiet}; }}
    QLineEdit#palette-box:focus {{ padding-bottom: {px(7)}px; }}
    QLabel#palette-title {{ font-weight: bold; }}
    QLabel#palette-foot {{ color: {quiet}; }}
    """
