"""The playlists under the sidebar's pages, always at hand: a click opens one,
songs dropped on one go into it, pinned ones stay on top, folders fold. The
one that plays is lit. And the library as the window knows it (Library):
one place for the finder, for Search while typing, for "liked by you" on an
artist's page.
"""

import logging

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem

from .theme import tip_text
from .pages import DropOnRows, RowDelegate, artist_names, fold, matches, takes_songs, track_text

log = logging.getLogger(__name__)

OPEN, SHUT = "▾ ", "▸ "         # as the sections on Home


class SidePlaylists(DropOnRows, QListWidget):
    opened = Signal(dict)                       # a playlist was clicked (or Enter on it)
    songs_dropped = Signal(list, dict)          # (tracks, the playlist they were let go on)
    folder_changed = Signal(list)               # the folders that are open now, to remember

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("side-playlists")
        self.setAccessibleName("your playlists")
        self.setItemDelegate(RowDelegate(self, scales=RowDelegate.SIDE))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setUniformItemSizes(True)
        self.setup_drops()
        self.covers, self.asked_for = None, {}       # the window's covers: a small picture before each name
        self.playlists, self.folders, self.pins = [], {}, []
        self.open_folders = set()
        self.playing_from = None
        self.itemClicked.connect(self.act_on)

    def show_playlists(self, playlists: list, folders: dict, pins: list) -> None:
        self.playlists, self.folders, self.pins = list(playlists), dict(folders or {}), list(pins or [])
        self.rebuild()

    def set_playing_from(self, uri) -> None:
        if uri != self.playing_from:
            self.playing_from = uri
            for i in range(self.count()):
                it = self.item(i)
                d = it.data(Qt.ItemDataRole.UserRole)
                if d.get("id"):
                    it.setData(RowDelegate.PARTS, self.words(d, it.data(RowDelegate.PARTS)[0][:2] == "  "))
                    it.setData(Qt.ItemDataRole.AccessibleTextRole, self.said(d, it.data(RowDelegate.PARTS)))

    def said(self, d: dict, parts: tuple) -> str:
        """The row for a screen reader."""
        return ", ".join(x for x in (
            d.get("name") or f"folder {d.get('folder')}, {'open' if d.get('folder') in self.open_folders else 'closed'}",
            parts[2] if d.get("id") else "", "playing" if parts[3] == "accent" else "") if x)

    def words(self, p: dict, inside: bool = False) -> tuple:
        lit = p.get("uri") and p.get("uri") == self.playing_from
        return ("  " if inside else "") + (p.get("name") or ""), "", "pinned" if p.get("id") in self.pins else "", \
            "accent" if lit else ""

    def rows(self) -> list:
        """[(words, data)]: the pinned first, then the folders, then the rest."""
        by_id = {p["id"]: p for p in self.playlists}
        out = [(self.words(by_id[i]), by_id[i]) for i in self.pins if i in by_id]
        placed = {i for i in self.pins if i in by_id}
        for name in sorted(self.folders, key=str.lower):
            members = [by_id[i] for i in self.folders[name] if i in by_id]
            placed.update(p["id"] for p in members)
            is_open = name in self.open_folders
            out.append((((OPEN if is_open else SHUT) + name, "", str(len(members)), ""), {"folder": name}))
            if is_open:
                out += [(self.words(p, True), p) for p in members]
        return out + [(self.words(p), p) for p in self.playlists if p["id"] not in placed]

    def rebuild(self) -> None:
        rows = self.rows()
        if rows == getattr(self, "shown", None):
            return
        self.shown = rows
        cur, scroll, row = self.current(), self.verticalScrollBar().value(), self.currentRow()
        self.blockSignals(True)
        self.clear()
        for parts, d in rows:
            it = QListWidgetItem(parts[0].strip())
            it.setData(Qt.ItemDataRole.UserRole, d)
            it.setData(RowDelegate.PARTS, parts)
            it.setToolTip(tip_text(d.get("name") or ""))
            it.setData(Qt.ItemDataRole.AccessibleTextRole, self.said(d, parts))
            self.addItem(it)
        if cur is not None:
            self.mark(cur.get("id"), cur.get("folder"))
            if self.currentRow() < 0 and self.hasFocus() and self.count():      # it is gone: the one in its place
                self.setCurrentRow(min(row, self.count() - 1))
        self.blockSignals(False)
        self.verticalScrollBar().setValue(scroll)

    def current(self):
        it = self.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def mark(self, pid, folder=None) -> None:
        """The cursor on this playlist (the one that is open), or on nothing."""
        for i in range(self.count()):
            d = self.item(i).data(Qt.ItemDataRole.UserRole)
            if (pid and d.get("id") == pid) or (folder and d.get("folder") == folder):
                self.setCurrentRow(i)
                return
        self.setCurrentRow(-1)
        self.clearSelection()

    def act_on(self, item=None) -> None:
        d = self.current() if item is None else item.data(Qt.ItemDataRole.UserRole)
        if not d:
            return
        if "folder" in d:
            name = d["folder"]
            (self.open_folders.discard if name in self.open_folders else self.open_folders.add)(name)
            self.rebuild()
            self.folder_changed.emit(sorted(self.open_folders))
        else:
            self.opened.emit(d)

    def move(self, delta: int) -> bool:
        """A row up or down; False past either end (the pages are there)."""
        row = self.currentRow() + delta
        if not 0 <= row < self.count():
            return False
        self.setCurrentRow(row)
        return True

    def playlist_at(self, pos):
        it = self.itemAt(pos)
        p = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return (p, self.visualItemRect(it)) if takes_songs(p) else (None, None)

    def keyPressEvent(self, event) -> None:
        event.ignore()                          # the window's keymap decides

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        self.paint_drop()


class Library(QObject):
    """Liked songs, playlists, albums and artists, from the background
    player's own copy (no Spotify call), read when the app starts and again
    when they change."""
    changed = Signal(str)
    missed = Signal(str)                        # a read failed: this list is still to be read
    late = Signal(str)                          # an answer came too late to count: this list is to be read again
    KINDS = ("liked", "playlists", "albums", "artists", "in_playlists")     # the last: the songs of one's own playlists
    KIND_OF = {"track": "liked", "playlist": "playlists", "album": "albums", "artist": "artists"}

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.client = client
        self.data = {k: [] for k in self.KINDS}
        self.read = set()
        self.texts = {}                         # kind: [(folded text, item)], made when first asked for
        self.changes_of = {k: 0 for k in self.KINDS}    # how often each was changed here: an older read must not undo it

    def load(self, kinds=KINDS) -> None:
        for k in kinds:
            self.client.fetch(f"/api/library/{k}", lambda r, e, k=k, n=self.changes_of[k]: self.got(k, r, e, n))

    def got(self, kind: str, result, error, asked_at: int = None) -> None:
        if asked_at is not None and asked_at != self.changes_of[kind]:
            self.late.emit(kind)                # changed here since it was asked for: that read is old, once more later
            return
        if error is not None or not isinstance(result, dict):
            log.info("library %s: %s", kind, error)
            if getattr(error, "status", None) != 404:       # an older player does not know every list: not asked again
                self.missed.emit(kind)
            return
        self.show(kind, [x for x in result.get("items") or [] if isinstance(x, dict)])

    def put(self, kind: str, items: list) -> None:
        """A change made here."""
        self.changes_of[kind] += 1
        self.show(kind, items)

    def show(self, kind: str, items: list) -> None:
        if kind in self.read and items == self.data[kind]:
            return
        self.data[kind] = items
        self.read.add(kind)
        self.texts.pop(kind, None)
        self.changed.emit(kind)

    def text_of(self, kind: str, x: dict) -> str:
        return track_text(x) if kind in ("liked", "in_playlists") else fold(f"{x.get('name') or ''}\n{artist_names(x)}")

    def find(self, text: str, most: dict) -> dict:
        """{"track": [...], "album": ...}: what has every word, names that
        begin with the text first. most: how many of each kind."""
        whole = fold(text).strip()
        words = whole.split()
        out = {}
        if not words:
            return out
        for name, kind in self.KIND_OF.items():
            best, good = [], []
            for folded, x in self.text_list(kind):
                if matches(words, folded):
                    (best if folded.startswith(whole) else good).append(x)
                    if len(best) >= most.get(name, 5):
                        break
            out[name] = (best + good)[:most.get(name, 5)]
        have = {t.get("id") for t in out.get("track", [])}
        for folded, t in self.text_list("in_playlists"):    # songs of one's playlists that are not liked
            if len(have) >= most.get("track", 5):
                break
            if t.get("id") not in have and matches(words, folded):
                have.add(t.get("id"))
                out["track"].append(t)
        return out

    def text_list(self, kind: str) -> list:
        if kind not in self.texts:
            self.texts[kind] = [(self.text_of(kind, x), x) for x in self.data[kind]]
        return self.texts[kind]

    def context_of(self, t: dict) -> dict:
        """The play command for a song of the library: in the playlist it was
        found in, else in Liked Songs, else on its own."""
        if t.get("playlist"):
            return {"context_uri": f"spotify:playlist:{t['playlist']}", "offset_uri": t["uri"]}
        if any(x.get("uri") == t.get("uri") for x in self.data["liked"]):
            return {"context_uri": "liked", "offset_uri": t["uri"]}
        return {"uris": [t["uri"]], "offset": 0}

    def liked_by(self, artist: dict) -> list:
        """The liked songs of one artist, in the order they were liked."""
        aid, name = artist.get("id"), fold(artist.get("name"))
        return [t for t in self.data["liked"]
                if any((a.get("id") == aid if aid and a.get("id") else fold(a.get("name")) == name)
                       for a in t.get("artists") or [] if isinstance(a, dict))]
