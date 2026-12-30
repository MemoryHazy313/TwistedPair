"""The head of an opened page (a playlist, an album, an artist): the cover,
what it is, its name large, and the facts in one quiet line, with the page's
words under them. In a low window it folds into the one line the lists have,
so the songs keep the room.
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QStyle, QStyleOption, QVBoxLayout, QWidget

from .theme import tip_text

SMALL = "ab67616d00004851"      # i.scdn.co names an album cover's size in its id: 64 px...
MIDDLE = "ab67616d00001e02"     # ...and 300 px, the same picture


def length_words(ms: int) -> str:
    """A list's length: "3 h 56 min", "42 min", "50 s"."""
    s = int(ms // 1000)
    if s < 60:
        return f"{s} s"
    minutes = round(s / 60)
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def count_and_length(tracks: list) -> str:
    n = len(tracks)
    total = sum(t.get("duration") or 0 for t in tracks)
    return ("1 song" if n == 1 else f"{n} songs") + (f", {length_words(total)}" if total else "")


def larger(url: str) -> str:
    """The same cover at 300 px where the address says it is the 64 px one."""
    return url.replace(SMALL, MIDDLE) if url else url


def cover_urls(image: str, tracks: list) -> list:
    """What to draw as a list's cover: its own picture, else the covers of
    its first four albums (Spotify's own mosaics live on a server the
    background player does not fetch from), else one of them."""
    if image and "/image/" in image and ("i.scdn.co/" in image or ".spotifycdn.com/" in image):
        return [larger(image)]
    urls = list(dict.fromkeys(u for u in ((t.get("album") or {}).get("image") for t in tracks) if u))
    return urls[:4] if len(urls) >= 4 else [larger(urls[0])] if urls else []


def mosaic(pixmaps: list, side: int, ratio: float) -> QPixmap:
    """One picture, or four in a square, `side` wide in window pixels."""
    px = round(side * ratio)
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    cells = 2 if len(pixmaps) >= 4 else 1
    for i, pix in enumerate(pixmaps[:cells * cells]):
        a, b = px * (i % cells) // cells, px * (i // cells) // cells
        size = px // cells + (1 if cells > 1 else 0)
        scaled = pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap(a, b, scaled, (scaled.width() - size) // 2, (scaled.height() - size) // 2, size, size)
    p.end()
    out.setDevicePixelRatio(ratio)
    return out


class Elided(QLabel):
    """A label that ends in an ellipsis where it does not fit, instead of in
    the middle of a letter; the whole text is its tooltip then. text() stays
    the whole text. It gives way before the words beside it do."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(min(hint.width(), self.fontMetrics().horizontalAdvance("0") * 6))
        return hint

    def paintEvent(self, event) -> None:
        inside = self.contentsRect()
        fm = self.fontMetrics()
        need = fm.horizontalAdvance(self.text())
        whole = need + (self.sizeHint().width() - need) <= self.width() + 1
        tip = "" if whole else tip_text(self.text())
        if self.toolTip() != tip:
            self.setToolTip(tip)
        if whole:
            super().paintEvent(event)
            return
        opt = QStyleOption()
        opt.initFrom(self)
        p = QPainter(self)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, opt, p, self)
        p.setFont(self.font())
        p.setPen(self.palette().color(self.foregroundRole()))
        p.drawText(inside, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   fm.elidedText(self.text(), Qt.TextElideMode.ElideRight, inside.width()))
        p.end()


class PageHead(QWidget):
    """show_as(kind, name, facts); the page puts its own words (play,
    shuffle) into `words_layout`."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pixmaps = []
        self.name = ""
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 8, 6)
        row.setSpacing(14)
        self.cover = QLabel()
        self.cover.setObjectName("head-cover")
        self.cover.setAccessibleName("cover")
        self.cover.hide()
        row.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.kind = Elided("")
        self.kind.setObjectName("head-kind")
        self.title = QLabel("")
        self.title.setObjectName("head-title")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.words = QWidget()
        self.words_layout = QHBoxLayout(self.words)
        self.words_layout.setContentsMargins(0, 2, 0, 0)
        self.words.setObjectName("head-words")
        self.words_layout.setSpacing(2)
        for w in (self.kind, self.title, self.words):
            col.addWidget(w)
        row.addLayout(col, 1)

    def show_as(self, kind: str, name: str) -> None:
        self.kind.setText(kind or " ")          # a line in any case: the title stands at one height on every page
        self.name = name
        self.fit()

    def set_cover(self, pixmaps: list) -> None:
        self.pixmaps = [p for p in pixmaps if p is not None and not p.isNull()]
        self.fit()

    def side(self) -> int:
        """The cover as high as the text beside it."""
        line = self.fontMetrics().height()          # (the words' row may not be filled yet: a word is a line and its padding)
        return self.kind.sizeHint().height() + self.title.sizeHint().height() + max(self.words.sizeHint().height(), line + 8)

    def fit(self) -> None:
        side = self.side()
        roomy = self.width() >= side * 4
        self.cover.setVisible(bool(self.pixmaps) and roomy)
        if self.pixmaps and roomy:
            self.cover.setFixedSize(side, side)
            self.cover.setPixmap(mosaic(self.pixmaps, side, self.devicePixelRatioF()))
        m = self.layout().contentsMargins()
        room = self.width() - m.left() - m.right() - ((side + 14) if self.pixmaps and roomy else 0)
        fm = self.title.fontMetrics()
        shown = fm.elidedText(self.name, Qt.TextElideMode.ElideRight, max(40, room - 4))
        self.title.setText(shown)
        self.title.setToolTip(tip_text(self.name) if shown != self.name else "")
        self.title.setAccessibleName(self.name)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit()
