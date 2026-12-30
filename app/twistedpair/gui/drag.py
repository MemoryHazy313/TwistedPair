"""Songs in the hand: dragging rows out of a list and into a playlist, the
queue, or another place in the same list. A drag carries the songs
themselves (our own mime type) and, as text, their links, so a song dropped
on a browser or a chat is a link there.

The views draw where a drop would land as one line in the accent colour
between two rows (DropLine), and a list held at its edge rolls on, faster
the nearer the hand is to the edge (EdgeRoll).
"""

import json

from PySide6.QtCore import QMimeData, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QDrag, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

MIME = "application/x-twistedpair-songs"
EDGE = 34               # px from a list's edge in which a held drag rolls it
ROLL_MAX = 18           # px per tick at the very edge


def songs(n: int) -> str:
    return "1 song" if n == 1 else f"{n} songs"


def mime_for(tracks: list, source: dict = None) -> QMimeData:
    """source: where they come from ({"kind": "playlist", "id", "rows"} or
    {"kind": "queue", "rows"}), so a drop in the same place is a move."""
    mime = QMimeData()
    mime.setData(MIME, json.dumps({"tracks": tracks, "source": source or {}}).encode())
    kinds = [("episode" if str(t.get("uri")).startswith("spotify:episode:") else "track", t["id"]) for t in tracks
             if t.get("id") and not t.get("is_local")]
    mime.setText("\n".join(f"https://open.spotify.com/{kind}/{i}" for kind, i in kinds))
    return mime


def read(mime: QMimeData):
    """(tracks, source) of one of our drags, or None."""
    if not mime.hasFormat(MIME):
        return None
    try:
        d = json.loads(bytes(mime.data(MIME)))
        return [t for t in d["tracks"] if isinstance(t, dict) and t.get("uri")], d.get("source") or {}
    except (ValueError, KeyError, TypeError):
        return None


def label_for(tracks: list) -> str:
    return tracks[0].get("name") or "1 song" if len(tracks) == 1 else songs(len(tracks))


def tag(text: str, widget) -> QPixmap:
    """What follows the mouse: the song's name, or how many, on the accent."""
    font = QFont(widget.font())
    font.setBold(True)
    fm = QFontMetrics(font)
    text = fm.elidedText(text, Qt.TextElideMode.ElideRight, 280)
    w, h = fm.horizontalAdvance(text) + 20, fm.height() + 8
    ratio = widget.devicePixelRatioF()
    pix = QPixmap(int(w * ratio), int(h * ratio))
    pix.setDevicePixelRatio(ratio)
    model = getattr(widget, "track_model", None)
    fill = model.accent if model is not None else widget.palette().highlight().color()
    pix.fill(fill)
    p = QPainter(pix)
    p.setFont(font)
    dark = QColor("#111111")
    p.setPen(dark if fill.lightnessF() > 0.45 else QColor("#ffffff"))
    p.drawText(0, 0, w, h, int(Qt.AlignmentFlag.AlignCenter), text)
    p.end()
    return pix


def start(view, tracks: list, source: dict = None) -> None:
    """Take the songs in the hand; returns when they are let go."""
    if not tracks:
        return
    drag = QDrag(view)
    drag.setMimeData(mime_for(tracks, source))
    drag.setPixmap(tag(label_for(tracks), view))
    drag.setHotSpot(QPoint(-14, -8))
    drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, Qt.DropAction.CopyAction)


def far_enough(a: QPoint, b: QPoint) -> bool:
    return (a - b).manhattanLength() >= QApplication.startDragDistance()


class EdgeRoll(QObject):
    """Rolls a view while something is held near its top or bottom edge."""

    def __init__(self, view, moved=None):
        super().__init__(view)
        self.view, self.moved, self.speed = view, moved, 0
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.roll)

    def at(self, y: float) -> None:
        h = self.view.viewport().height()
        near = EDGE - y if y < EDGE else y - (h - EDGE) if y > h - EDGE else 0
        self.speed = 0 if not near else round(max(1.0, min(1.0, near / EDGE) * ROLL_MAX)) * (-1 if y < EDGE else 1)
        if self.speed and not self.timer.isActive():
            self.timer.start()
        elif not self.speed:
            self.timer.stop()

    def stop(self) -> None:
        self.speed = 0
        self.timer.stop()

    def roll(self) -> None:
        bar = self.view.verticalScrollBar()
        before = bar.value()
        step = self.speed
        if self.view.verticalScrollMode() == self.view.ScrollMode.ScrollPerItem:
            step = 1 if step > 0 else -1
        bar.setValue(before + step)
        if bar.value() == before:
            self.timer.stop()
        elif self.moved is not None:
            self.moved()


def draw_line(view, y: int, colour: QColor) -> None:
    """The place a drop lands: a line across the list with a small end mark."""
    p = QPainter(view.viewport())
    w = view.viewport().width()
    y = max(1, min(view.viewport().height() - 2, y))
    p.fillRect(0, y - 1, w, 2, colour)
    p.fillRect(0, y - 4, 2, 8, colour)
    p.end()


def find_rows(tracks: list, marks: list) -> list:
    """Where the songs of marks [(uri, the row it had)] stand now: the list
    may have changed since a menu opened or a drag began. The copy nearest to
    the old row; a song that is gone is left out."""
    out = []
    for uri, row in marks:
        there = [i for i, t in enumerate(tracks) if t.get("uri") == uri and i not in out]
        if there:
            out.append(min(there, key=lambda i: abs(i - row)))
    return sorted(out)


def moves(rows: list, before: int) -> list:
    """The range moves [(start, length, before)] that take the entries at
    `rows` (their places in the list) together to before entry `before`,
    in the order they must be asked for. Songs next to each other move in
    one request; [] when nothing would change."""
    runs = []
    for r in sorted(set(rows)):
        if runs and runs[-1][0] + runs[-1][1] == r and r != before:
            runs[-1][1] += 1
        else:
            runs.append([r, 1])
    out = []
    at = before
    for start_, n in reversed([r for r in runs if r[0] < before]):  # those above: the lowest first, no index below moves
        if start_ + n != at:
            out.append((start_, n, at))
        at -= n
    at = before
    for start_, n in [r for r in runs if r[0] >= before]:           # those below: from the top, each right after the last
        if start_ != at:
            out.append((start_, n, at))
        at += n
    return out


def moved(items: list, move: tuple) -> list:
    """The list after one range move (what Spotify does with it)."""
    start_, n, before = move
    block = items[start_:start_ + n]
    rest = items[:start_] + items[start_ + n:]
    at = before if before <= start_ else before - n
    return rest[:at] + block + rest[at:]


def inverse(move: tuple) -> tuple:
    """The range move that undoes one."""
    start_, n, before = move
    if before <= start_:
        return (before, n, start_ + n)
    return (before - n, n, start_)
