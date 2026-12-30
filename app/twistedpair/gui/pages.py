"""The pages. Track lists (Liked Songs, History, Search, a playlist, an album,
Home, Top) share one table model; Playlists is a tree with the local
folders; Albums, Artists, Queue and Devices are lists of named things; an
artist page has its songs above its releases. Every page tells the window
what it holds (`selected()`), so one item menu serves them all.
"""

import functools
import html
import random
import re
import time
import unicodedata
from datetime import date, datetime
from urllib.parse import quote

from PySide6.QtCore import (QAbstractTableModel, QEasingCurve, QEvent, QItemSelection, QItemSelectionModel, QModelIndex, QPoint,
                            QRect, Qt, QVariantAnimation, QTimer, Signal)
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QScrollArea, QSizePolicy, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QTableView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import drag, speech
from .head import Elided, PageHead, count_and_length, cover_urls, larger
from .shelf import Shelf, blank, picture
from .nowplaying import SPOKEN, Word, fmt_ms, make_button, state_said
from .theme import text_edge

LIKED = "♥"
HEART_OPEN = "♡"            # on hover over a song not liked: the heart that a click fills
PLAYING = "▶"
PAUSE = "||"


def artist_names(x: dict) -> str:
    return ", ".join(a.get("name", "") if isinstance(a, dict) else str(a) for a in x.get("artists") or [])


def ago(t: float) -> str:
    s = max(0, time.time() - t)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    days = int(s // 86400)
    return "yesterday" if days == 1 else f"{days} days ago"


def plain(description) -> str:
    """A playlist's description as its author typed it: Spotify sends & and
    quotes as HTML, and links with their marks."""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", description or "")).split())


@functools.lru_cache(maxsize=65536)
def fold(text: str) -> str:
    """Text as it is compared: no accents, no case, and the signs artists put
    for letters read as those ("$uicideboy$" is found by "suicideboys")."""
    text = unicodedata.normalize("NFKD", text or "").casefold().replace("$", "s")
    return "".join(c for c in text if not unicodedata.combining(c))


def track_text(t: dict) -> str:
    """What a filter looks through: the title, the artists, the album."""
    return fold(f"{t.get('name') or ''}\n{artist_names(t)}\n{(t.get('album') or {}).get('name') or ''}")


def matches(words: list, text: str) -> bool:
    return all(w in text for w in words)


@functools.lru_cache(maxsize=8192)
def _day_words(iso: str, today: int) -> str:
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().date()
    except ValueError:
        return ""
    days = today - d.toordinal()
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 30:
        return f"{days} days ago"
    return f"{d.day} {d:%b} {d.year}"


def added_words(iso) -> str:
    """When a song was added to its list, as a person would say it."""
    return _day_words(iso, date.today().toordinal()) if iso else ""


# ---------- the track table ----------

class TrackModel(QAbstractTableModel):
    """Rows of tracks (library.norm_track shape); the playing one in the
    accent colour, the liked mark at the end; a note column when given; when
    each song was added, for the lists that know."""
    COLS = ("#", "title", "artist", "album", "time", LIKED, "added")
    ADDED = 6                           # shown before the time (TrackTable moves it there)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tracks = []
        self.notes = None               # per track, replaces the time column (e.g. "2 min ago")
        self.note_label = None          # what the notes column is called then ("played", "plays")
        self.has_added = False          # the songs say when they were added (a playlist, Liked Songs)
        self.playing_uri = None
        self.paused = False
        self.hover_row = -1             # the row whose number the mouse is on: it shows the play (or pause) mark
        self.hover_heart = -1           # the row whose heart the mouse is on
        self.liked_ids = set()
        self.accent = QColor("#e2a64a")
        self.muted = QColor("#888888")
        self.bold = QFont()
        self.bold.setBold(True)
        self.filter_text = ""
        self.sort_key = None
        self.sort_reverse = False
        self.rows = []                  # indexes into tracks after the filter and the sort
        self.texts = None               # what the filter looks through, per track, made when first filtered
        self.sort_values = {}           # sort key: its value per track, made when first sorted by it

    def set_tracks(self, tracks: list, notes: list = None, note_label: str = None) -> None:
        self.beginResetModel()
        self.tracks, self.notes, self.note_label = list(tracks), notes, note_label
        self.has_added = notes is None and any(t.get("added_at") for t in self.tracks)
        self.texts, self.sort_values = None, {}
        self.arrange()
        self.endResetModel()

    SORTS = {"title": lambda t: fold(t.get("name")), "artist": lambda t: fold(artist_names(t)),
             "album": lambda t: fold((t.get("album") or {}).get("name")), "time": lambda t: t.get("duration") or 0,
             "added": lambda t: t.get("added_at") or ""}

    def arrange(self) -> None:
        words = fold(self.filter_text).split()
        if words:
            if self.texts is None:
                self.texts = [track_text(t) for t in self.tracks]
            rows = [i for i, text in enumerate(self.texts) if matches(words, text)]
        else:
            rows = list(range(len(self.tracks)))
        if self.sort_key in self.SORTS:
            values = self.sort_values.get(self.sort_key)
            if values is None:
                values = self.sort_values[self.sort_key] = [self.SORTS[self.sort_key](t) for t in self.tracks]
            rows.sort(key=values.__getitem__, reverse=self.sort_reverse)
        self.rows = rows

    def uris(self) -> list:
        return [self.tracks[i].get("uri") for i in self.rows]

    def shown(self) -> list:
        """The songs in the order they are on screen."""
        return [self.tracks[i] for i in self.rows]

    def set_filter(self, text: str) -> None:
        self.beginResetModel()
        self.filter_text = text
        self.arrange()
        self.endResetModel()

    def set_sort(self, key, reverse: bool) -> None:
        self.beginResetModel()
        self.sort_key, self.sort_reverse = key, reverse
        self.arrange()
        self.endResetModel()

    def set_colours(self, accent: str, muted: str) -> None:
        self.accent, self.muted = QColor(accent), QColor(muted)
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.COLS) - 1))

    def set_marks(self, playing_uri, liked_ids, paused: bool = False) -> None:
        """Which song plays and which are liked. Only the rows that change are
        drawn again: the state arrives several times a minute."""
        paused = bool(paused)
        if liked_ids is not self.liked_ids and liked_ids != self.liked_ids:     # the window's own set, shared
            self.playing_uri, self.liked_ids, self.paused = playing_uri, liked_ids, paused
            if self.rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.COLS) - 1))
        elif playing_uri != self.playing_uri or paused != self.paused:
            touched = {self.playing_uri, playing_uri} - {None}
            self.playing_uri, self.paused = playing_uri, paused
            for r, i in enumerate(self.rows):
                if self.tracks[i].get("uri") in touched:
                    self.dataChanged.emit(self.index(r, 0), self.index(r, len(self.COLS) - 1))

    def is_liked(self, t: dict) -> bool:
        return liked_as(t, self.liked_ids) is not None

    def set_hover_heart(self, row: int) -> None:
        if row != self.hover_heart:
            old, self.hover_heart = self.hover_heart, row
            for r in (old, row):
                if 0 <= r < len(self.rows):
                    self.dataChanged.emit(self.index(r, 5), self.index(r, 5))

    def set_hover_row(self, row: int) -> None:
        if row != self.hover_row:
            old, self.hover_row = self.hover_row, row
            for r in (old, row):
                if 0 <= r < len(self.rows):
                    self.dataChanged.emit(self.index(r, 0), self.index(r, 0))

    def track_at(self, row: int):
        return self.tracks[self.rows[row]] if 0 <= row < len(self.rows) else None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if section == 4 and self.notes is not None:
                return self.note_label or ""
            return self.COLS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:       # a column's name stands over its words
            side = Qt.AlignmentFlag.AlignRight if section in (0, 4) else \
                Qt.AlignmentFlag.AlignHCenter if section == 5 else Qt.AlignmentFlag.AlignLeft
            return int(side | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole and section != 5:
            return "the list's own order" if section == 0 else f"sort by {self.COLS[section]}; again: reversed"
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return {0: "number", 5: "liked"}.get(section) or self.headerData(section, orientation)
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        t = self.track_at(index.row())
        if t is None:
            return None
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                if t.get("uri") == self.playing_uri:    # the state: playing, or paused (a click toggles)
                    return PAUSE if self.paused else PLAYING
                if index.row() == self.hover_row:       # the mouse is on it: a click plays this song
                    return PLAYING
                return str(self.rows[index.row()] + 1)
            if col == 1:
                return t.get("name") or ""
            if col == 2:
                return artist_names(t)
            if col == 3:
                return (t.get("album") or {}).get("name") or ""
            if col == 4:
                if self.notes is not None:
                    return self.notes[self.rows[index.row()]]
                return fmt_ms(t.get("duration"))
            if col == 5:
                if self.is_liked(t):
                    return LIKED
                return HEART_OPEN if index.row() == self.hover_heart and likeable(t) else ""
            return added_words(t.get("added_at"))
        if role == Qt.ItemDataRole.ForegroundRole:
            if col == 5 and index.row() == self.hover_heart:
                return self.accent              # the heart answers the mouse, as a link does
            if t.get("uri") == self.playing_uri:
                return self.accent
            return self.muted if col != 1 else None
        if role == Qt.ItemDataRole.FontRole:
            return self.bold if t.get("uri") == self.playing_uri else None
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (0, 4):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter) if col == 5 else None
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return self.spoken(t, index.row(), col)
        return None

    def spoken(self, t: dict, row: int, col: int) -> str:
        """What a screen reader says: the title cell tells the whole row."""
        if col == 1:
            state = "" if t.get("uri") != self.playing_uri else ", paused" if self.paused else ", playing"
            return f"{t.get('name') or ''} by {artist_names(t)}{state}{', liked' if self.is_liked(t) else ''}"
        if col == 0:
            return f"number {self.rows[row] + 1}"
        if col == 5:
            return "liked" if self.is_liked(t) else "not liked"
        return str(self.data(self.index(row, col)) or "")


PLAY_MAX = 100                  # songs a play command may carry
PLAY_BEFORE = 25                # of them, how many from above the chosen one: "previous" goes up the list


def play_from(tracks: list, track: dict) -> dict:
    """The command that plays a plain list from this song on. The songs just
    above it ride along, so "previous" goes up the list instead of nowhere."""
    playable = [t for t in tracks if t.get("uri") and not t.get("is_local")]
    at = next((i for i, t in enumerate(playable) if t is track), None)
    if at is None:
        at = next((i for i, t in enumerate(playable) if t["uri"] == track.get("uri")), 0)
    first = max(0, at - PLAY_BEFORE)
    return {"uris": [t["uri"] for t in playable[first:first + PLAY_MAX]], "offset": at - first}


def play_all_of(tracks: list, context_uri, shuffle: bool):
    """The command that plays a whole list. A context (a playlist, an album,
    Liked Songs) starts at its first song, or a random one when shuffling;
    a plain list is sent as its songs, shuffled when shuffling. The shuffle
    flag rides along for the background player to set. None: nothing to play."""
    playable = [t for t in tracks if t.get("uri") and not t.get("is_local")]
    if context_uri:
        cmd = {"context_uri": context_uri, "shuffle": shuffle}
        if playable:
            cmd["offset_uri"] = (random.choice(playable) if shuffle else playable[0])["uri"]
        return cmd
    if not playable:
        return None
    uris = [t["uri"] for t in playable]
    if shuffle:
        random.shuffle(uris)
    return {"uris": uris[:PLAY_MAX], "offset": 0, "shuffle": shuffle}


def reduced_motion() -> bool:
    try:
        from .motion import reduced_motion as asked
        return asked()
    except ImportError:
        return False


def discard_widgets(layout, widgets) -> None:
    """Take widgets out of a layout now (not when the event loop gets to
    deleting them, which would leave them drawn for a frame)."""
    for w in widgets:
        layout.removeWidget(w)
        w.hide()
        w.setParent(None)
        w.deleteLater()


def liked_as(t: dict, liked_ids):
    """The id under which this song is in Liked Songs, or None. One rule for
    the heart, the item menu and the like toggle: its own id; the id it is
    liked under (liked_id: Spotify played a relinked copy); else what the
    background player says (liked), which this window's set may lag behind."""
    if not t:
        return None
    if t.get("id") in liked_ids:
        return t["id"]
    lid = t.get("liked_id")
    if lid and lid in liked_ids:
        return lid
    if t.get("liked"):
        return lid or t.get("id")
    return None


def likeable(t: dict) -> bool:
    """A song the heart can like (a local file or a row without an id cannot)."""
    return bool(t and t.get("id") and t.get("uri") and not t.get("is_local") and not is_spoken(t))


def is_spoken(t: dict) -> bool:
    """An episode or a chapter, not a song."""
    return str((t or {}).get("uri")).startswith(SPOKEN)


def album_with_id(album) -> dict:
    """The album with its id; the player's state names it by uri only."""
    album = dict(album or {})
    if not album.get("id") and str(album.get("uri") or "").startswith("spotify:album:"):
        album["id"] = album["uri"].split(":")[-1]
    return album


def link_spans(t: dict, col: int) -> list:
    """The names in an artist (2) or album (3) cell as [(text, kind, item)]:
    what a click on each piece of the cell opens (item None: not a link)."""
    tid = t.get("id")
    if is_spoken(t):
        show = t.get("album") or {}
        return [(artist_names(t), "artist", None)] if col == 2 else \
            [(show.get("name") or "", show.get("type") or "show", {**show, "type": show.get("type") or "show"} if show.get("id") else None)] if col == 3 else []
    if col == 2:
        out = []
        for a in t.get("artist_links") or t.get("artists") or []:
            name = a.get("name", "") if isinstance(a, dict) else str(a)
            if isinstance(a, dict) and a.get("id"):
                out.append((name, "artist", a))
            else:                       # known by name only: looked up through the song on a click
                out.append((name, "artist", {"name": name, "resolve_track": tid} if tid and name else None))
        return out
    if col == 3:
        album = album_with_id(t.get("album"))
        name = album.get("name") or ""
        item = album if album.get("id") else ({"name": name, "resolve_track": tid} if tid and name else None)
        return [(name, "album", item)]
    return []


class LinkDelegate(QStyledItemDelegate):
    """Where the words of a cell stand. TrackTable paints its rows itself
    (paintEvent); this answers for the places the paint and the mouse share."""
    SEP = ", "

    def text_rect(self, option: QStyleOptionViewItem, index) -> QRect:
        inside = self.parent().inside
        return option.rect.adjusted(inside, 0, -inside, 0)


class TrackTable(QTableView):
    """Songs in rows. One click chooses a row; Ctrl and Shift choose several,
    as everywhere in Windows; by key, "Select songs" in the item menu turns
    on marking (selecting). What is chosen can be dragged: into a playlist,
    the queue, or another place in the same list where that is allowed."""
    activated_track = Signal(dict, int)     # the track and its row (Enter or a double click)
    sorted_by = Signal(str)                 # a header click sorted the list: words for the status row
    link_clicked = Signal(str, dict)        # a click on an artist's or the album's name: ("artist", a) / ("album", al)
    like_clicked = Signal(dict)             # a click in the heart column: like or unlike that song
    toggle_clicked = Signal()               # a click on the playing song's number: pause, or play on
    chosen_changed = Signal(int)            # how many songs are chosen now
    songs_dropped = Signal(list, dict, int)     # (tracks, where from, before which row) let go over this list
    SORT_KEYS = {1: "title", 2: "artist", 3: "album", 4: "time", 6: "added"}
    LINK_COLS = (2, 3)

    def __init__(self, model: TrackModel, parent=None):
        super().__init__(parent)
        self.track_model = model
        self.setModel(model)
        self.hover = None                   # (row, col, span index, kind, item) of the link under the mouse
        self.hover_line = -1                # the row under the mouse
        self.selecting = False              # marking songs by key: Enter marks, moving keeps the marks
        self.anchor = -1                    # where a Shift click's range begins
        self.press_at = None                # where the left button went down on a row that can be dragged
        self.press_link = None              # the name under it then: a click if let go there, a drag if moved
        self.press_row = -1                 # a chosen row pressed: alone chosen only if let go without a drag
        self.drag_source = lambda rows: {}  # where songs dragged from here come from (the page knows)
        self.drop_rule = lambda source: False       # may songs from there be put between these rows?
        self.drop_row = -1                  # a drag is over the list: it would land before this row
        self.hide_same = False              # True: a column that says the same on every row is left out
        self.last_at_least = 0              # the last column's least width (Home's two tables share theirs)
        self.roll = drag.EdgeRoll(self, self.drop_moved)
        self.delegate = LinkDelegate(self)
        self.setItemDelegate(self.delegate)
        self.set_fonts()
        pal = self.palette()
        self.look = {"background": pal.color(QPalette.ColorRole.Base), "foreground": pal.color(QPalette.ColorRole.Text),
                     "muted": QColor("#888888"), "accent": QColor("#e2a64a"),
                     "selection": pal.color(QPalette.ColorRole.Highlight),
                     "selection_quiet": pal.color(QPalette.ColorRole.Highlight),
                     "hover": pal.color(QPalette.ColorRole.AlternateBase)}      # until the window sets the theme's (set_look)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)  # plain mouse moves go to the viewport: hover needs them there
        self.setAcceptDrops(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setShowGrid(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.set_row_height(22)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("songs")
        h = self.horizontalHeader()
        h.setHighlightSections(False)
        h.setStretchLastSection(False)
        h.setMinimumSectionSize(16)
        h.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)        # fit_columns shares the width out
        h.moveSection(TrackModel.ADDED, 4)                          # "added" stands before the time
        h.setSectionsClickable(True)
        h.setSortIndicatorShown(False)
        h.sectionClicked.connect(self.header_clicked)
        model.modelReset.connect(self.on_reset)
        self.selectionModel().selectionChanged.connect(self.on_chosen)

    def set_row_height(self, height: int) -> None:
        self.verticalHeader().setMinimumSectionSize(height)
        self.verticalHeader().setDefaultSectionSize(height)
        self.fit_columns()

    def bold_font(self) -> QFont:
        f = QFont(self.font())
        f.setBold(True)
        return f

    def on_reset(self) -> None:
        self._time_em = None
        self.anchor, self.press_at, self.press_link, self.press_row, self.drop_row = -1, None, None, -1, -1
        self.fit_columns()

    def fit_columns(self) -> None:
        """The width shared out: the title takes the most; a narrow table
        drops when songs were added first, then the album, then the artist,
        so the title stays readable; the time is as wide as its words need."""
        w = self.viewport().width()
        fm = self.fontMetrics()
        m = self.track_model
        em = max(1, fm.horizontalAdvance("0"))
        if em != getattr(self, "_time_em", None):           # measured once per list and font (on_reset forgets it)
            self._time_em = em
            bold = self.measures[True]
            words = {str(n) for n in m.notes} | {m.note_label or ""} if m.notes is not None else \
                {fmt_ms(max((t.get("duration") or 0 for t in m.tracks), default=0)), "time"}
            self._time_w = max(max(bold.horizontalAdvance(n) for n in words) + 2 * self.inside + 6, self.last_at_least)
        number = max(2, len(str(len(m.tracks)))) * em + 18
        heart = 2 * em + 14
        added = 12 * em + 14 if m.has_added and w >= 78 * em else 0
        album = w >= (72 if m.notes is not None else 56) * em       # "35 min ago" takes the room it had
        artist = w >= 38 * em
        if self.hide_same and len(m.tracks) > 1:        # an album's page need not name the album on every row
            album = album and len({(t.get("album") or {}).get("name") for t in m.tracks}) > 1
            artist = artist and len({artist_names(t) for t in m.tracks}) > 1
        rest = max(40, w - number - self._time_w - heart - added)
        parts = {1: 40, 2: 34 if artist else 0, 3: 26 if album else 0}
        whole = sum(parts.values())
        self.setColumnHidden(2, not artist)
        self.setColumnHidden(3, not album)
        self.setColumnHidden(TrackModel.ADDED, not added)
        self.setColumnWidth(0, number)
        self.setColumnWidth(4, self._time_w)
        self.setColumnWidth(5, heart)
        if added:
            self.setColumnWidth(TrackModel.ADDED, added)
        # no column grows past what names need: what a wide window has left over stands before the
        # last columns, not between a title and its artist
        widths = {c: rest * parts[c] // whole for c in (1, 2, 3)}
        if artist:
            widths[1] = min(widths[1], 60 * em)
            widths[2] = min(widths[2], 40 * em)
        last = 3 if album else 2 if artist else 1
        widths[last] = rest - sum(widths[c] for c in (1, 2, 3) if c != last)
        for c in (1, 2, 3):
            if parts[c]:
                self.setColumnWidth(c, widths[c])

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_columns()

    def header_clicked(self, col: int) -> None:
        """A click sorts by that column, a second click reverses it, the #
        column puts the list's own order back."""
        key = self.SORT_KEYS.get(col)
        if key == "time" and self.track_model.notes is not None:
            key = None                      # "played", "plays": the list is in that order already
        m = self.track_model
        reverse = not m.sort_reverse if key and key == m.sort_key else key == "added"    # the newest first
        self.resort(key, reverse)
        self.sorted_by.emit(self.sort_words())

    def sort_words(self) -> str:
        m = self.track_model
        if not m.sort_key:
            return "in the list's own order"
        if m.sort_key == "added":
            return "sorted by when they were added" + (", newest first" if m.sort_reverse else ", oldest first")
        return f"sorted by {m.sort_key}{', reversed' if m.sort_reverse else ''}"

    def resort(self, key, reverse: bool) -> None:
        """Sort, keeping the cursor on the same song."""
        with_place = self.place()
        self.track_model.set_sort(key, reverse)
        self.show_sort()
        self.put_place(with_place, scroll=False)

    def show_sort(self) -> None:
        h = self.horizontalHeader()
        m = self.track_model
        col = next((c for c, k in self.SORT_KEYS.items() if k == m.sort_key), None)
        h.setSortIndicatorShown(col is not None)
        if col is not None:
            h.setSortIndicator(col, Qt.SortOrder.DescendingOrder if m.sort_reverse else Qt.SortOrder.AscendingOrder)

    # ---------- keeping the place over a reload ----------

    def place(self):
        """Where the user is: the song under the cursor, the chosen ones, the
        scroll. Songs are told apart by what they are and which copy."""
        uris = self.track_model.uris()
        mark = lambda r: (uris[r], uris[:r].count(uris[r]))         # noqa: E731
        cur = self.current_row()
        return (mark(cur) if 0 <= cur < len(uris) else None, [mark(r) for r in self.chosen_rows()[:500]],
                self.verticalScrollBar().value(), min(self.chosen_rows()[:1] or [cur]))

    def put_place(self, place, scroll: bool = True) -> None:
        current, chosen, at, row = place
        uris = self.track_model.uris()

        def find(mark) -> int:
            row = -1
            try:
                for _ in range(mark[1] + 1):
                    row = uris.index(mark[0], row + 1)
            except ValueError:                  # that copy is gone: the last one there is
                pass
            return row
        cur = find(current) if current is not None else -1
        rows = sorted({r for r in map(find, chosen) if r >= 0})
        if cur < 0 <= row and uris:             # its song is gone: the one that moved up into the gap
            cur = rows[-1] if rows else min(row, len(uris) - 1)     # (of several chosen the others stay)
        if cur >= 0:
            self.choose(rows or [cur], cur)
        if scroll:
            self.verticalScrollBar().setValue(at)
        elif cur >= 0:
            self.scrollTo(self.track_model.index(cur, 1))

    # ---------- choosing ----------

    def chosen_rows(self) -> list:
        return sorted({r for part in self.selectionModel().selection() for r in range(part.top(), part.bottom() + 1)})

    def chosen_tracks(self) -> list:
        """The chosen songs from top to bottom (the one under the cursor when none is)."""
        rows = self.chosen_rows()
        if not rows and self.current_row() >= 0:
            rows = [self.current_row()]
        return [self.track_model.track_at(r) for r in rows]

    def on_chosen(self, *_) -> None:
        self.chosen_changed.emit(sum(part.height() for part in self.selectionModel().selection()))

    def choose(self, rows: list, current: int = None) -> None:
        """Exactly these rows, the cursor on `current` (the last of them)."""
        m = self.track_model
        last = len(m.COLS) - 1
        sel = QItemSelection()
        for first, end in runs(rows):
            sel.merge(QItemSelection(m.index(first, 0), m.index(end, last)), QItemSelectionModel.SelectionFlag.Select)
        model = self.selectionModel()
        if current is None:
            current = rows[-1] if rows else -1
        if current >= 0:
            model.setCurrentIndex(m.index(current, 1), QItemSelectionModel.SelectionFlag.NoUpdate)
        model.select(sel, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if self.selecting:
            self.viewport().update()            # the outline of the cursor; else Qt redraws the rows that changed

    def selectRow(self, row: int) -> None:      # noqa: N802  (Qt's name: one row, whatever keys are held)
        self.anchor = row
        self.choose([row], row)

    def choose_all(self) -> None:
        n = self.track_model.rowCount()
        if n:
            self.choose(list(range(n)), max(0, self.current_row()))

    def flip(self, row: int) -> None:
        """Mark a row, or take its mark away; the others stay."""
        rows = set(self.chosen_rows())
        rows.symmetric_difference_update({row})
        self.anchor = row
        self.choose(sorted(rows), row)

    def set_selecting(self, on: bool) -> None:
        self.selecting = on
        if not on and self.current_row() >= 0:
            self.selectRow(self.current_row())
        self.viewport().update()

    def select_at(self, pos: QPoint) -> None:
        """The row under a right click becomes the current one; one of
        several chosen rows keeps them all."""
        idx = self.indexAt(pos)
        if idx.isValid():
            rows = self.chosen_rows()
            if idx.row() in rows and len(rows) > 1:
                self.choose(rows, idx.row())
            else:
                self.selectRow(idx.row())

    def activate(self, row: int) -> None:
        t = self.track_model.track_at(row)
        if t:
            self.activated_track.emit(t, row)

    def current_track(self):
        return self.track_model.track_at(self.currentIndex().row())

    def current_row(self) -> int:
        return self.currentIndex().row()

    def select(self, row: int) -> None:
        """The cursor on this row (while marking, the marks stay)."""
        if self.track_model.rowCount():
            row = max(0, min(self.track_model.rowCount() - 1, row))
            if self.selecting:
                self.choose(self.chosen_rows(), row)
            else:
                self.selectRow(row)
            self.scrollTo(self.track_model.index(row, 1))

    def move(self, delta: int) -> bool:
        """One row up or down, wrapping; False when there is nothing to move in."""
        n = self.track_model.rowCount()
        if not n:
            return False
        row = self.currentIndex().row()
        self.select(0 if row < 0 else (row + delta) % n)
        return True

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Home, Qt.Key.Key_End):
            self.select(0 if event.key() == Qt.Key.Key_Home else self.track_model.rowCount() - 1)
            return                      # the first or last row (QTableView's own Home goes to a column)
        if event.key() in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            page = max(1, self.viewport().height() // max(1, self.verticalHeader().defaultSectionSize()) - 1)
            self.select(max(0, self.current_row()) + (page if event.key() == Qt.Key.Key_PageDown else -page))
            return
        event.ignore()                  # the window's keymap decides; the table never eats a key

    # ---------- painting ----------

    def set_look(self, c) -> None:
        """The theme's colours (theme.Colours) for the rows."""
        self.look = {k: QColor(getattr(c, k)) for k in ("background", "foreground", "muted", "accent", "selection",
                                                        "selection_quiet", "hover")}
        self.track_model.set_colours(c.accent, c.muted)
        self.viewport().update()

    def set_fonts(self) -> None:
        """The fonts and measures the rows are drawn with, once per text size."""
        plain, bold = QFont(self.font()), self.bold_font()
        under = {}
        for is_bold, f in ((False, plain), (True, bold)):
            under[is_bold] = QFont(f)
            under[is_bold].setUnderline(True)
        self.fonts = {False: plain, True: bold}
        self.under = under
        self.measures = {False: QFontMetrics(plain), True: QFontMetrics(bold)}
        self.inside = max(1, round(6 * plain.pointSize() / 11)) + 3     # from a cell's edge to its words, as the header has it
        self.cuts = {}

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange) and hasattr(self, "fonts"):
            self.set_fonts()

    def cut(self, text: str, width: int, bold: bool) -> str:
        """The text with an ellipsis where it does not fit (kept: the same
        rows are drawn again and again)."""
        key = (text, width, bold)
        got = self.cuts.get(key)
        if got is None:
            if len(self.cuts) > 8000:
                self.cuts.clear()
            fm = self.measures[bold]
            got = self.cuts[key] = text if fm.horizontalAdvance(text) <= width else \
                fm.elidedText(text, Qt.TextElideMode.ElideRight, width)
        return got

    def paintEvent(self, event) -> None:
        """The rows in view, drawn here in one go. Qt's way asks the model
        eight things for each cell and styles each on its own: 26 ms for a
        window of songs; this is a fifth of it, so every step of the cursor
        fits a frame."""
        m, look = self.track_model, self.look
        area = event.rect()
        p = QPainter(self.viewport())
        p.fillRect(area, look["background"])
        n = m.rowCount()
        first = self.rowAt(max(0, area.top()))
        if n and first >= 0:
            last = self.rowAt(area.bottom())
            last = n - 1 if last < 0 else last
            head = self.horizontalHeader()
            cols = [(c, self.columnViewportPosition(c), self.columnWidth(c)) for c in
                    (head.logicalIndex(v) for v in range(head.count())) if not self.isColumnHidden(c)]
            strong = self.hasFocus()
            sel = self.selectionModel()
            root = QModelIndex()
            width = self.viewport().width()
            for row in range(first, last + 1):
                y, h = self.rowViewportPosition(row), self.rowHeight(row)
                chosen = sel.isRowSelected(row, root)
                if chosen:
                    p.fillRect(0, y, width, h, look["selection" if strong else "selection_quiet"])
                    if strong:
                        p.fillRect(0, y, 3, h, look["accent"])
                elif row == self.hover_line:
                    p.fillRect(0, y, width, h, look["hover"])
                self.paint_row(p, row, y, h, cols, chosen)
        if self.selecting and self.current_row() >= 0:      # the cursor among the marked rows
            r = self.visualRect(m.index(self.current_row(), 0))
            p.setPen(QPen(look["foreground"], 1))
            p.drawRect(0, r.top(), self.viewport().width() - 1, r.height() - 1)
        p.end()
        if self.drop_row >= 0:
            drag.draw_line(self, self.row_top(self.drop_row), look["accent"])

    def paint_row(self, p, row: int, y: int, h: int, cols: list, chosen: bool) -> None:
        m, look, inside = self.track_model, self.look, self.inside
        i = m.rows[row]
        t = m.tracks[i]
        playing = t.get("uri") == m.playing_uri
        fm = self.measures[playing]
        base = y + (h - fm.height()) // 2 + fm.ascent()
        words = look["foreground"] if chosen or not playing else look["accent"]
        quiet = look["accent"] if playing and not chosen else look["foreground"] if chosen else look["muted"]
        p.setFont(self.fonts[playing])
        for col, x, w in cols:
            room = w - 2 * inside
            if col == 1:
                p.setPen(words)
                p.drawText(x + inside, base, self.cut(t.get("name") or "", room, playing))
                continue
            p.setPen(quiet)
            if col == 0:
                if playing or row == m.hover_row:
                    p.setPen(look["accent"])
                    if playing and m.paused:
                        self.paint_pause(p, x + w - inside, y + h // 2, fm)
                        continue
                    text = PLAYING
                else:
                    text = str(i + 1)
                p.drawText(x + w - inside - fm.horizontalAdvance(text), base, text)
            elif col == 5:
                liked = m.is_liked(t)
                if liked or (row in (m.hover_heart, self.hover_line) and likeable(t)):
                    if row == m.hover_heart:
                        p.setPen(look["accent"])
                    text = LIKED if liked else HEART_OPEN
                    p.drawText(x + (w - fm.horizontalAdvance(text)) // 2, base, text)
            elif col == 4:
                text = str(m.notes[i]) if m.notes is not None else fmt_ms(t.get("duration"))
                p.drawText(x + w - inside - fm.horizontalAdvance(text), base, text)
            elif col == m.ADDED:
                p.drawText(x + inside, base, self.cut(added_words(t.get("added_at")), room, playing))
            else:
                hover = self.hover
                if hover is not None and hover[0] == row and hover[1] == col:
                    self.paint_links(p, t, col, x + inside, base, room, playing, hover[2])
                else:
                    text = artist_names(t) if col == 2 else (t.get("album") or {}).get("name") or ""
                    p.drawText(x + inside, base, self.cut(text, room, playing))

    def paint_links(self, p, t: dict, col: int, x: int, base: int, room: int, bold: bool, at: int) -> None:
        """The names of a cell under the mouse: the one it is on underlined,
        the way a link is; a cell that does not fit is one link."""
        spans, fm = link_spans(t, col), self.measures[bold]
        full = LinkDelegate.SEP.join(s[0] for s in spans)
        if fm.horizontalAdvance(full) > room:
            p.setFont(self.under[bold])
            p.drawText(x, base, self.cut(full, room, bold))
        else:
            for i, (text, _kind, item) in enumerate(spans):
                p.setFont(self.under[bold] if i == at and item is not None else self.fonts[bold])
                p.drawText(x, base, text)
                x += fm.horizontalAdvance(text)
                if i < len(spans) - 1:
                    p.setFont(self.fonts[bold])
                    p.drawText(x, base, LinkDelegate.SEP)
                    x += fm.horizontalAdvance(LinkDelegate.SEP)
        p.setFont(self.fonts[bold])

    @staticmethod
    def paint_pause(p, right: int, middle: int, fm) -> None:
        """The pause mark as two small bars, the size of the play mark (the
        glyph would be twice as wide)."""
        w, h = fm.horizontalAdvance(PLAYING), max(6, int(fm.ascent() * 0.8))
        bar = max(2, w // 4)
        colour = p.pen().color()
        p.fillRect(right - w, middle - h // 2, bar, h, colour)
        p.fillRect(right - bar, middle - h // 2, bar, h, colour)

    # ---------- the names as links ----------

    def link_at(self, pos: QPoint):
        """The link under the mouse: (row, col, span index, kind, item), or None."""
        idx = self.indexAt(pos)
        if not idx.isValid() or idx.column() not in self.LINK_COLS:
            return None
        t = self.track_model.track_at(idx.row())
        if not t:
            return None
        spans = link_spans(t, idx.column())
        opt = QStyleOptionViewItem()
        self.initViewItemOption(opt)
        opt.rect = self.visualRect(idx)
        rect = self.delegate.text_rect(opt, idx)
        font = QFont(self.font())
        if t.get("uri") == self.track_model.playing_uri:
            font.setBold(True)
        fm = QFontMetrics(font)
        x = pos.x() - rect.x()
        if x < 0 or x > rect.width():
            return None
        if fm.horizontalAdvance(LinkDelegate.SEP.join(s[0] for s in spans)) > rect.width():
            first = next(((i, s) for i, s in enumerate(spans) if s[2] is not None), None)
            return (idx.row(), idx.column(), first[0], first[1][1], first[1][2]) if first else None
        at = 0
        for i, (text, kind, item) in enumerate(spans):
            w = fm.horizontalAdvance(text)
            if at <= x <= at + w:
                return (idx.row(), idx.column(), i, kind, item) if item is not None else None
            at += w + fm.horizontalAdvance(LinkDelegate.SEP)
        return None

    def set_hover(self, hover) -> None:
        if hover == self.hover:
            return
        for h in (self.hover, hover):
            if h is not None:
                self.viewport().update(self.visualRect(self.track_model.index(h[0], h[1])))
        self.hover = hover

    def set_hover_line(self, row: int) -> None:
        if row != self.hover_line:
            old, self.hover_line = self.hover_line, row
            for r in (old, row):
                if r >= 0:
                    y = self.rowViewportPosition(r)
                    self.viewport().update(0, y, self.viewport().width(), self.rowHeight(r))

    def hover_at(self, pos: QPoint) -> None:
        """Everything a click on this spot would do shows it: a name is
        underlined, the number turns into the play mark, the heart opens,
        and the pointer is a hand on all of them."""
        self.set_hover(self.link_at(pos))
        idx = self.indexAt(pos)
        self.set_hover_line(idx.row() if idx.isValid() else -1)
        num = idx.row() if idx.isValid() and idx.column() == 0 else -1
        heart = idx.row() if idx.isValid() and idx.column() == 5 \
            and likeable(self.track_model.track_at(idx.row())) else -1
        self.track_model.set_hover_row(num)
        self.track_model.set_hover_heart(heart)
        if num >= 0 or heart >= 0 or self.hover is not None:
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().unsetCursor()

    def mouseMoveEvent(self, event) -> None:
        pos = event.position().toPoint()
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self.press_at is not None and drag.far_enough(pos, self.press_at):
                self.press_at = self.press_link = None
                self.press_row = -1
                rows = self.chosen_rows()
                drag.start(self, [self.track_model.track_at(r) for r in rows],
                           self.drag_source([self.track_model.rows[r] for r in rows]))
            return                      # no rubber band: a drag takes songs along, it does not choose them
        self.hover_at(pos)

    def leaveEvent(self, event) -> None:
        self.set_hover(None)
        self.set_hover_line(-1)
        self.track_model.set_hover_row(-1)
        self.track_model.set_hover_heart(-1)
        self.viewport().unsetCursor()
        super().leaveEvent(event)

    def wheelEvent(self, event) -> None:
        super().wheelEvent(event)
        self.rows_moved()

    def rows_moved(self) -> None:
        """The rows moved under a still mouse (the wheel): the underline and
        the play mark follow to the row now under it."""
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        if self.viewport().rect().contains(pos):
            self.hover_at(pos)

    def own_cell(self, pos: QPoint) -> bool:
        """A cell whose click does its own thing (a name, the number, the heart)."""
        idx = self.indexAt(pos)
        return self.link_at(pos) is not None or (idx.isValid() and idx.column() in (0, 5))

    def mouseDoubleClickEvent(self, event) -> None:
        """A double click plays the row. On a name, the number or the heart
        its first click already did the job; the second must not do it again
        (two plays, a like then an unlike, a page twice)."""
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mouseDoubleClickEvent(event)
        event.accept()
        self.press_at = self.press_link = None
        idx = self.indexAt(event.position().toPoint())
        if idx.isValid() and not self.own_cell(event.position().toPoint()) and not self.selecting:
            self.activate(idx.row())

    def mousePressEvent(self, event) -> None:
        """The number and the heart act on the press. Everywhere else the
        press chooses the row, and what follows decides: let go on a name, it
        opens; moved away, the chosen songs come along."""
        if event.button() != Qt.MouseButton.LeftButton:
            if event.button() == Qt.MouseButton.RightButton:
                event.accept()          # the item menu follows (select_at): the choice stays
                return
            return super().mousePressEvent(event)
        event.accept()
        pos = event.position().toPoint()
        idx = self.indexAt(pos)
        self.press_at = self.press_link = None
        self.press_row = -1
        if not idx.isValid():
            return
        row = idx.row()
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier) or self.selecting
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:       # from the last click to here
            start = self.anchor if self.anchor >= 0 else max(0, self.current_row())
            rows = set(range(min(start, row), max(start, row) + 1)) | (set(self.chosen_rows()) if ctrl else set())
            self.choose(sorted(rows), row)
            return
        if ctrl:
            self.flip(row)
            return
        t = self.track_model.track_at(row)
        if idx.column() == 0:                               # the number: play that song; the playing one pauses
            self.selectRow(row)
            if t.get("uri") == self.track_model.playing_uri:
                self.toggle_clicked.emit()
            else:
                self.activate(row)
            return
        if idx.column() == 5 and likeable(t):               # the heart column: like or unlike that song
            self.selectRow(row)
            self.like_clicked.emit(t)
            return
        self.press_at = pos
        self.press_link = self.link_at(pos)
        rows = self.chosen_rows()
        if row in rows and len(rows) > 1:
            self.press_row = row                            # perhaps the start of a drag of all of them
        else:
            self.selectRow(row)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            hit, row = self.press_link, self.press_row
            self.press_at = self.press_link = None
            self.press_row = -1
            if row >= 0:
                self.selectRow(row)
            elif hit is not None:
                self.link_clicked.emit(hit[3], hit[4])
            return
        super().mouseReleaseEvent(event)

    # ---------- songs dropped between the rows ----------

    def row_top(self, row: int) -> int:
        n = self.track_model.rowCount()
        if not n:
            return 1
        return self.rowViewportPosition(row) if row < n else self.rowViewportPosition(n - 1) + self.rowHeight(n - 1)

    def set_drop_row(self, row: int) -> None:
        if row != self.drop_row:
            self.drop_row = row
            self.viewport().update()

    def drop_moved(self) -> None:
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        self.set_drop_row(self.drop_place(pos.y()))

    def drop_place(self, y: int) -> int:
        """The row a drop at this height lands before."""
        row = self.rowAt(y)
        if row < 0:
            return self.track_model.rowCount() if y > 0 else 0
        return row + (y > self.rowViewportPosition(row) + self.rowHeight(row) / 2)

    def takes(self, event) -> bool:
        found = drag.read(event.mimeData()) if event.mimeData().hasFormat(drag.MIME) else None
        return bool(found and found[0]) and bool(self.drop_rule(found[1]))

    def dragEnterEvent(self, event) -> None:
        self._takes = self.takes(event)
        event.setAccepted(self._takes)

    def dragMoveEvent(self, event) -> None:
        if not getattr(self, "_takes", False):
            event.ignore()
            return
        y = event.position().toPoint().y()
        self.set_drop_row(self.drop_place(y))
        self.roll.at(y)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self.set_drop_row(-1)
        self.roll.stop()

    def dropEvent(self, event) -> None:
        found = drag.read(event.mimeData())
        row = self.drop_place(event.position().toPoint().y())
        self.set_drop_row(-1)
        self.roll.stop()
        if found and found[0] and self.drop_rule(found[1]):
            event.acceptProposedAction()
            self.songs_dropped.emit(found[0], found[1], row)


def runs(rows) -> list:
    """Rows as unbroken stretches: [(first, last)]."""
    out = []
    for r in sorted(set(rows)):
        if out and out[-1][1] == r - 1:
            out[-1][1] = r
        else:
            out.append([r, r])
    return [tuple(x) for x in out]


class RowDelegate(QStyledItemDelegate):
    """Rows of the plain lists (albums, releases, the queue, playlists): the
    name in the text colour, what else is known of it quiet beside it, a last
    word at the right edge. An item says its parts under PARTS as (name,
    quiet, right, tone); its text stays the whole line, for the filter and
    for a screen reader. tone: "" | "quiet" (all of it) | "accent" |
    "heading"."""
    PARTS = int(Qt.ItemDataRole.UserRole) + 7
    SCALES = {"small": 1.0, "medium": 2.0, "large": 3.4}        # a row with a picture, in rows of text
    SIDE = {"small": 1.0, "medium": 1.5, "large": 2.0}          # ... in the sidebar
    size = "medium"                             # config "picture_size": the same in every list
    COLUMN, WIDE = 0.46, 44                     # where the second column starts, and from how many characters on

    def __init__(self, view, padding: int = 0, like=None, scales: dict = None):
        super().__init__(view)
        self.scales = scales or self.SCALES
        self.padding = padding
        self.like = like                        # a TrackTable on the same page: the rows stand under its columns

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        h = QFontMetrics(option.font).height()
        parts = index.data(self.PARTS)
        apart = h // 2 if parts and parts[3] == "heading" and index.row() else 0     # a heading stands off the rows above
        row = h + 6 + 2 * self.padding
        if getattr(self.parent(), "covers", None) is not None and not (parts and parts[3] == "heading"):
            row = round(row * self.scales[self.size])
        hint.setHeight(row + apart)
        return hint

    def paint(self, painter, option, index) -> None:
        parts = index.data(self.PARTS)
        if not parts:
            return super().paint(painter, option, index)
        name, quiet, right, tone = parts
        if "\n" in name or "\n" in quiet:
            name, quiet = " ".join(name.split()), " ".join(quiet.split())
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style()
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        edge = text_edge(opt.font.pointSize())          # where every page's text starts
        rect = opt.rect.adjusted(edge, 0, -edge, 0)
        at = 0
        if self.like is not None and self.like.isVisible():
            t = self.like
            rect.setLeft(t.columnViewportPosition(1) + t.inside)
            rect.setRight(t.columnViewportPosition(4) + t.columnWidth(4) - t.inside)
            at = t.columnViewportPosition(2) + t.inside - rect.left() if not t.isColumnHidden(2) else 0
        covers = getattr(self.parent(), "covers", None)
        x = index.data(Qt.ItemDataRole.UserRole) if covers is not None else None
        if isinstance(x, dict) and x.get("id"):         # a small picture before the name
            air = 2 if opt.rect.height() < 40 else 4
            side = opt.rect.height() - 2 * air
            spot = QRect(rect.x() + (name[:2] == "  ") * min(side, 24) // 2, opt.rect.y() + air, side, side)
            pix = picture(covers, larger(x.get("image")) if side > 40 else x.get("image"), self.parent())
            if pix is None:
                painter.fillRect(spot, blank(opt.palette))
            else:
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                s = min(pix.width(), pix.height())
                painter.drawPixmap(spot, pix, QRect((pix.width() - s) // 2, (pix.height() - s) // 2, s, s))
                painter.restore()
            rect.setLeft(spot.right() + (9 if side < 40 else 14))
            name = name.lstrip()
        muted = opt.palette.color(QPalette.ColorRole.PlaceholderText)
        chosen = bool(opt.state & QStyle.StateFlag.State_Selected)      # the accent is too faint on the selection
        ink = opt.palette.color(QPalette.ColorRole.Accent if tone == "accent" and not chosen else QPalette.ColorRole.Text)
        flags = Qt.AlignmentFlag.AlignBottom if tone == "heading" else Qt.AlignmentFlag.AlignVCenter
        font = QFont(opt.font)
        font.setBold(font.bold() or tone in ("accent", "heading"))
        fm = QFontMetrics(font)
        plain = QFontMetrics(opt.font)
        painter.save()
        room = rect.width()
        if right:
            rw = plain.horizontalAdvance(right)
            if rw < room * 0.5:
                painter.setFont(opt.font)
                painter.setPen(muted)
                painter.drawText(rect, int(flags | Qt.AlignmentFlag.AlignRight), right)
                room -= rw + 14
        painter.setFont(font)
        painter.setPen(muted if tone == "quiet" else ink)
        if quiet and rect.height() >= 2 * fm.height() + 6 and tone != "heading":        # a high row: two lines, as a card has
            top = rect.y() + (rect.height() - 2 * fm.height()) // 2
            painter.drawText(QRect(rect.x(), top, room, fm.height()), int(Qt.AlignmentFlag.AlignLeft),
                             fm.elidedText(name, Qt.TextElideMode.ElideRight, room))
            painter.setFont(opt.font)
            painter.setPen(muted)
            painter.drawText(QRect(rect.x(), top + fm.height(), room, fm.height()), int(Qt.AlignmentFlag.AlignLeft),
                             plain.elidedText(quiet, Qt.TextElideMode.ElideRight, room))
            painter.restore()
            return
        # a wide list has columns, as the songs have: what is quiet starts where the artists do
        em = plain.horizontalAdvance("0")
        column = at if at and quiet else \
            min(int(rect.width() * self.COLUMN), 62 * em) if quiet and rect.width() >= self.WIDE * em else 0
        shown = fm.elidedText(name, Qt.TextElideMode.ElideRight, column - 2 * em if column else room)
        painter.drawText(QRect(rect.x(), rect.y(), room, rect.height()), int(flags | Qt.AlignmentFlag.AlignLeft), shown)
        left = fm.horizontalAdvance(shown) + 2 * plain.horizontalAdvance(" ")
        left = column or left
        if quiet and (column or shown == name) and room - left > 24:
            painter.setFont(opt.font)
            painter.setPen(muted)
            painter.drawText(QRect(rect.x() + left, rect.y(), room - left, rect.height()),
                             int(flags | Qt.AlignmentFlag.AlignLeft),
                             plain.elidedText(quiet, Qt.TextElideMode.ElideRight, room - left))
        painter.restore()


def list_item(parts: tuple, data) -> QListWidgetItem:
    """A list row from its parts (RowDelegate), with what it stands for."""
    it = QListWidgetItem("   ".join(p for p in parts[:3] if p))
    it.setData(Qt.ItemDataRole.UserRole, data)
    it.setData(RowDelegate.PARTS, tuple(parts) if len(parts) == 4 else (*parts, ""))
    return it


def album_parts(a: dict, by: bool = True) -> tuple:
    """An album's row: its name, by whom, and at the right when it came out,
    before it what it is when it is no album (single, compilation)."""
    kind = a.get("type") or ""
    when = added_words(a["release_date"]) if len(str(a.get("release_date") or "")) == 10 else \
        str(a.get("release_date") or a.get("year") or "")
    return a.get("name") or "", artist_names(a) if by else "", "  ".join(x for x in (kind if kind != "album" else "", when) if x)


# ---------- pages ----------

class Page(QWidget):
    """A page: a title row (the breadcrumb; the window shows it in its own
    row above the page), a header row (what the page is, with the page's
    own words after it: play, shuffle), a message with what to do about it,
    the main widget. `kind` says what the window opens it as. An opened page
    (a playlist, an album, an artist) has a large head instead of the header
    row while the window is high enough (PageHead)."""
    kind = "page"
    HEAD = False                            # True: the large head (every page that is a list)
    HEAD_MIN_ROWS = 17                      # below this many rows of height the head folds into the header row
    action_requested = Signal(str)          # one of the page's words was pressed: "play", "shuffle"
    retitled = Signal()                     # page_title changed (the real name arrived with the data)

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.page_title = title
        self.loaded = False
        self.client = None
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(0)
        self.title_label = QLabel(title)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setObjectName("page-title")
        self.headrow = QWidget()
        hl = QHBoxLayout(self.headrow)
        hl.setContentsMargins(0, 2, 8, 2)
        hl.setSpacing(4)
        self.header = Elided("")
        self.header.setObjectName("page-header")
        hl.addWidget(self.header)
        self.action_words = {}
        self.actions_box = QWidget()
        self.actions_layout = QHBoxLayout(self.actions_box)
        self.actions_layout.setContentsMargins(4, 0, 0, 0)
        self.actions_layout.setSpacing(2)
        hl.addWidget(self.actions_box)
        hl.addStretch(1)
        self.headrow_layout = hl
        self.headrow.hide()
        self.head = PageHead() if self.HEAD else None
        self.head_folded = True
        self.covers = None                  # the window's cover store (wire); None: no pictures
        self.message_row = QWidget()        # the message and the words that act on it
        ml = QHBoxLayout(self.message_row)
        ml.setContentsMargins(0, 0, 8, 0)
        ml.setSpacing(4)
        self.message = QLabel("Loading...")
        self.message.setObjectName("page-message")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        ml.addWidget(self.message, 1)
        self.message_layout = ml
        self.message_words = []
        self.turns, self.heard = {}, {}     # the page's own reads: how many were asked for, the latest answered
        self.logged_out, self.said_empty = False, ""
        self.log_in = lambda: None          # the window's login card
        self.filter = QLineEdit()           # always above a list: narrows it as you type
        self.filter.setObjectName("filter")
        self.filter.setPlaceholderText("filter this list")
        self.filter.setAccessibleName(f"filter {title}")
        self.filter.setClearButtonEnabled(True)
        self.filter.hide()                  # shown by the pages that have a list to filter
        self.filter.textChanged.connect(self.apply_filter)
        self.layout_.addWidget(self.title_label)
        if self.head is not None:
            self.layout_.addWidget(self.head)
            self.head.hide()
        self.layout_.addWidget(self.headrow)
        self.layout_.addWidget(self.filter)
        self.layout_.addWidget(self.message_row)

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)

    def set_header(self, text: str) -> None:
        self.header.setText(text)
        self.header.setVisible(bool(text))
        self.show_head()

    def filter_words(self) -> str:
        """While a filter is on: how many rows it leaves."""
        return ""

    def show_head(self) -> None:
        """The facts and the words, in the large head or in the header row."""
        wanted = bool(self.header.text()) or bool(self.action_words)
        order = self.action_words.get("sort")
        rows = self.height() / max(1, self.fontMetrics().height())
        folded = self.head is None or (self.isVisible() and self.height() > 40 and rows < self.HEAD_MIN_ROWS)
        if self.head is not None:
            if folded != self.head_folded:
                self.head_folded = folded
                (self.headrow_layout if folded else self.head.words_layout).insertWidget(1 if folded else 0,
                                                                                         self.actions_box)
                if not folded and self.head.words_layout.count() == 1:
                    self.head.words_layout.addStretch(1)
                self.actions_layout.setContentsMargins(4 if folded else 0, 0, 0, 0)
            if not folded:
                out = self.logged_out and self.LOGIN_NEEDED and not self.has_rows()
                self.head.show_as("" if out else self.filter_words() or self.header.text(), self.head_name())
            self.head.setVisible(not folded)
        if order is not None:
            order.set_texts([t.removeprefix(Ordered.ORDER) for t in order.choices] if folded else order.choices)
            order.setText(order.label.removeprefix(Ordered.ORDER) if folded else order.label)
        size = self.action_words.get("size")
        if size is not None:                    # the first to go in a narrow window: Settings has it as well
            room = self.width() - 2 * text_edge(self.font().pointSize()) - (self.header.sizeHint().width() if folded else 0)
            size.setVisible(sum(w.sizeHint().width() + 6 for w in self.action_words.values()) <= room)
        self.headrow.setVisible(wanted and folded)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_message()
        if self.head is not None:
            self.show_head()

    def retitle(self, name) -> None:
        if name and name != self.page_title:
            self.page_title = name
            self.retitled.emit()

    def press_first_word(self) -> bool:
        """Enter on a page without rows: the first thing its message offers."""
        if self.message_words and self.message_row.isVisible() and not self.has_rows():
            self.message_words[0].click()
            return True
        return False

    def has_rows(self) -> bool:
        w = self.main_widget()
        if isinstance(w, TrackTable):
            return bool(w.track_model.rowCount())
        if isinstance(w, QListWidget):
            return bool(shown_rows(w))
        return bool(shown_items(w)) if isinstance(w, QTreeWidget) else False

    def chosen_tracks(self) -> list:
        """The songs chosen on the page when there are several, else []."""
        table = next((t for t in self.tables() if t.hasFocus()), None)
        tracks = table.chosen_tracks() if table is not None else []
        return tracks if len(tracks) > 1 else []

    def more_words(self) -> list:
        """[(label, function)]: what the page's own words offer beyond play
        and shuffle, so the menus can offer it too."""
        return [(w.text(), w.click) for w in self.message_words if self.message_row.isVisible()]

    def head_name(self) -> str:
        return self.page_title

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.head is not None:
            self.show_head()                    # opened in a low window: folded from the first frame

    def show_cover(self, image: str, tracks: list) -> None:
        """The head's picture: the list's own, or one made of its albums'."""
        if self.head is None or self.covers is None:
            return
        urls = cover_urls(image, tracks)
        if urls and urls != getattr(self, "cover_shown", None):
            self.cover_shown = urls

            def here(pixmaps: list) -> None:
                self.head.set_cover(pixmaps)
                if len(pixmaps) < len(urls):
                    self.cover_shown = None     # one did not come: asked for again the next time
            self.covers.get_all(urls, here)

    PLAY_TEXTS = ("play", "pause")

    def set_actions(self, actions: list) -> None:
        """The page's own words after the header: [(action, label)]. The
        first one is the main one (play), drawn stronger; it reads "pause"
        while this very list is playing (set_playing_here)."""
        if [(a, label) for a, label in actions] == [(a, w.label) for a, w in self.action_words.items()]:
            return
        if [a for a, _ in actions] == list(self.action_words):      # other words for the same: a word keeps the keys
            for a, label in actions:
                w = self.action_words[a]
                if w.label != label:
                    w.label = label
                    w.setText(label)
            self.show_head()
            outer = self.actions_box.parentWidget()
            for layout in (self.actions_layout, outer.layout() if outer is not None else None):
                if layout is not None:          # now, not a frame later: the new word would first be cut
                    layout.activate()
            return
        discard_widgets(self.actions_layout, self.action_words.values())
        self.action_words = {}
        for i, (action, label) in enumerate(actions):
            w = Word(label, action, texts=self.PLAY_TEXTS if action == "play" else ())
            w.label = label
            w.choices = {"sort": lambda: [Ordered.ORDER + n for n in self.order_names()],
                         "size": lambda: [f"pictures: {n}" for n in RowDelegate.SCALES]}.get(action, lambda: ())()
            if w.choices:                                   # as wide for each of them: the next click finds it where it was
                w.set_texts(w.choices)
                w.setProperty("left", "true")
            w.setToolTip({"play": "play all of it", "shuffle": "play all of it in a random order",
                          "sort": "a click: the next order", "size": "a click: larger covers, then small ones again"}.get(action, ""))
            if i == 0:
                w.setProperty("first", "true")              # its letters stand under the title's
            if i == 0 and action not in ("sort", "size"):
                w.setProperty("main", "true")
            w.clicked.connect(lambda _=False, a=action: self.action_requested.emit(a))
            self.actions_layout.addWidget(w)
            self.action_words[action] = w
        self.actions_box.setVisible(bool(actions))
        self.show_head()

    def set_playing_here(self, here: bool, paused: bool) -> None:
        """Whether what plays comes from this page: its play word then pauses
        and goes on, instead of starting the list over."""
        w = self.action_words.get("play")
        text = "pause" if here and not paused else "play"
        if w is not None and w.text() != text:
            w.setText(text)

    def play_all(self, shuffle: bool):
        """The command that plays everything on the page (None: nothing to play)."""
        return None

    # ---------- the filter ----------

    def can_filter(self) -> bool:
        return False

    def apply_filter(self, text: str) -> None:
        pass

    def show_filter(self, text: str = None) -> None:
        """The filter box takes the typing; with text, that text typed into it."""
        if not self.can_filter():
            return
        self.filter.setFocus()
        self.filter.selectAll()
        if text is not None:
            self.filter.setText(text)
            self.filter.setCursorPosition(len(text))

    def clear_filter(self) -> None:
        self.filter.clear()             # the box stays: it is part of the page

    def filtering(self) -> bool:
        return not self.filter.isHidden() and bool(self.filter.text())

    def set_message(self, text: str, words: list = ()) -> None:
        """What the page has to say, and what can be done about it, as words
        to press: [(label, function)] (Enter presses the first while the
        page has no rows)."""
        if text and text != self.message.text() and self.isVisible():
            speech.say(self, text)
        discard_widgets(self.message_layout, self.message_words)
        self.message_words = []
        self.message.setText(text)
        for label, fn in words:
            w = Word(label, "")
            w.setProperty("main", "true")
            w.clicked.connect(lambda _=False, f=fn: f())
            self.message_layout.insertWidget(self.message_layout.count(), w)
            self.message_words.append(w)
        self.message_layout.setStretch(0, 0 if words else 1)
        self.message_layout.setAlignment(Qt.AlignmentFlag.AlignLeft if words else Qt.AlignmentFlag(0))
        self.message_row.setVisible(bool(text))
        self.message.setVisible(bool(text))
        self.fit_message()

    def fit_message(self) -> None:
        """The sentence on one line with its words right behind it; it wraps
        only where the page is too narrow for that."""
        if not self.message_words:
            self.message.setMinimumSize(0, 0)
            self.message.setMaximumWidth(16777215)
            return
        whole = self.message.fontMetrics().horizontalAdvance(self.message.text()) + 2 * text_edge(self.font().pointSize()) + 2
        room = self.width() - 16 - sum(w.sizeHint().width() + self.message_layout.spacing() for w in self.message_words)
        self.message.setFixedWidth(max(120, min(whole, room)))
        self.message.setMinimumHeight(self.message.heightForWidth(self.message.width()))    # a second line shows too

    LOGIN_NEEDED = False                    # True: what it shows is the account's own (the library, the history)

    def set_logged_out(self, out: bool) -> None:
        """Logged out, an empty page says that, not that the library is empty."""
        if out != self.logged_out:
            self.logged_out = out
            if self.loaded and not self.has_rows() and self.LOGIN_NEEDED:
                self.say_empty(self.said_empty)

    MENU_HOW = "right click"                # how a song's menu opens, in words (the window knows the keys)

    def say_empty(self, text: str, words: list = ()) -> None:
        self.said_empty = text = text.replace("{how}", self.MENU_HOW)
        if self.logged_out and self.LOGIN_NEEDED:
            self.set_message("Log in to Spotify to see your songs.", [("log in", lambda: self.log_in())])
        else:
            self.set_message(text, words)

    def land_on(self, kind: str, x: dict) -> None:
        """The cursor on this playlist, album or artist, if the page lists it."""

    def failed(self, what: str, error) -> None:
        """A load that did not work: why, in words, and the way to try again.
        What trouble of the moment caused (no network, the player not
        answering) is tried again by itself when that is over (waiting)."""
        self.waiting = getattr(error, "kind", None) in ("network", "wait", "login") or type(error).__name__ == "DaemonDown"
        self.stale = True                   # opened again later, it asks again
        self.set_message(f"{what} {error}", [("try again", lambda: self.load(self.client))])

    def library_words(self, result) -> str:
        """While the library has not been read yet an empty list is not empty."""
        if not self.logged_out and isinstance(result, dict) and "updated" in result and (not result["updated"] or result.get("refreshing")):
            return "Reading your library from Spotify..."
        return ""

    def set_inside(self, inside: bool) -> None:
        self.title_label.setProperty("inside", "true" if inside else "false")
        self.title_label.style().unpolish(self.title_label)
        self.title_label.style().polish(self.title_label)

    def main_widget(self):
        return None

    def mouse_widgets(self) -> list:
        """The views whose rows answer a right click with the item menu."""
        return [w for w in (self.main_widget(),) if w is not None]

    def tables(self) -> list:
        """The page's track tables (their links, hearts and numbers are wired by the window)."""
        t = getattr(self, "table", None)
        return [t] if isinstance(t, TrackTable) else []

    def select_at(self, view, pos: QPoint) -> None:
        """The row under a right click becomes the current one, so the item
        menu is about what was clicked."""
        if isinstance(view, TrackTable):
            view.select_at(pos)
        elif isinstance(view, (QListWidget, QTreeWidget)):
            it = view.itemAt(pos)
            if it is not None and it.isSelected():      # one of several: they all stay
                view.selectionModel().setCurrentIndex(view.indexAt(pos), QItemSelectionModel.SelectionFlag.NoUpdate)
            elif it is not None:
                view.setCurrentItem(it)

    def focus_main(self) -> None:
        """The keys into the page's list, on its row or on the first one: a
        row that is chosen, so what Enter acts on can be seen. (Qt makes some
        row current when a list gets the focus, without choosing it.)"""
        w = self.main_widget()
        if w is None:
            return
        chosen = w.selectionModel().hasSelection() if isinstance(w, QAbstractItemView) else True
        w.setFocus()
        if isinstance(w, TrackTable) and not chosen:
            w.select(max(0, w.current_row()) if w.current_row() >= 0 else 0)
        elif isinstance(w, QListWidget) and (not chosen or w.currentItem() is None or w.currentItem().isHidden()):
            rows = shown_rows(w)
            w.setCurrentRow(w.currentRow() if w.currentRow() in rows and w.currentRow() > 0 else rows[0] if rows else -1)
        elif isinstance(w, QTreeWidget) and (not chosen or w.currentItem() is None or w.currentItem().isHidden()):
            rows = shown_items(w)
            if rows:
                w.setCurrentItem(w.currentItem() if w.currentItem() in rows else rows[0])

    def load(self, client) -> None:
        self.client = client

    def fetch(self, path: str, callback, wait: bool = False, still=None) -> None:
        """GET through the client; the answer is dropped when this page was
        closed (deleted) before it came, instead of touching a dead widget.
        wait (a page's own load): the background player not running yet (it
        is being started: the connection is refused) is not an error to show;
        the page waits and loads again when it answers. Every other answer,
        a timeout included, goes to the callback as before. still: asked before
        the request goes out; False (another search was typed meanwhile): it
        is not sent at all."""
        import shiboken6
        from ..client import DaemonDown
        turn = self.turns.get(path, 0) + 1
        if wait:
            self.turns[path] = turn

        def done(r, e):
            if not shiboken6.isValid(self):
                return
            if wait:
                if turn < self.heard.get(path, 0):
                    return                      # asked before the answer that is shown already
                self.heard[path] = turn
            if wait and isinstance(e, DaemonDown) and e.refused:
                self.waiting = True
                self.set_message("Waiting for the player...")      # true whether it starts or is gone
                return
            callback(r, e)
        self.client.fetch(path, done, still=still)

    def refresh_marks(self, playing_uri, liked_ids, paused: bool = False) -> None:
        pass

    def selected(self):
        """(kind, object) under the cursor: track, album, artist, playlist,
        device, queue_item; or (None, None)."""
        return None, None

    def page_item(self):
        """(kind, object) the page itself is about (album, artist, playlist)."""
        return None, None

    def move(self, delta: int) -> bool:
        w = self.main_widget()
        if isinstance(w, TrackTable):
            return w.move(delta)
        if isinstance(w, QListWidget):
            rows = shown_rows(w)            # the rows the filter shows, wrapping
            if not rows:
                return False
            at = rows.index(w.currentRow()) if w.currentRow() in rows else (-1 if delta > 0 else 0)
            w.setCurrentRow(rows[(at + delta) % len(rows)])
            return True
        if isinstance(w, QTreeWidget):
            items = shown_items(w)          # visual order, hidden ones and closed folders' children left out
            if not items:
                return False
            cur = w.currentItem()
            at = items.index(cur) if cur in items else (-1 if delta > 0 else 0)
            w.setCurrentItem(items[(at + delta) % len(items)])
            return True
        return False

    def open_current(self):
        """Enter on the page: what to do. Returns ("play", command) /
        ("open", kind, obj) / None."""
        return None


def shown_rows(lst: QListWidget) -> list:
    """The rows the keys move through: not hidden by a filter, not a heading."""
    return [i for i in range(lst.count())
            if not lst.item(i).isHidden() and lst.item(i).flags() & Qt.ItemFlag.ItemIsSelectable]


def shown_items(tree: QTreeWidget) -> list:
    out = []
    for i in range(tree.topLevelItemCount()):
        node = tree.topLevelItem(i)
        if node.isHidden():
            continue
        out.append(node)
        if node.isExpanded():
            out += [node.child(j) for j in range(node.childCount()) if not node.child(j).isHidden()]
    return out


class TrackListPage(Page):
    """A track list from one daemon route; Enter plays the song in its context."""
    kind = "tracks"
    HEAD = True
    LOGIN_NEEDED = True
    sort_changed = Signal(str, object, bool)        # (which list, key, reversed): the window remembers it
    empty_text = "Nothing here yet."

    def __init__(self, title: str, path: str, context_uri=None, parent=None):
        super().__init__(title, parent)
        self.path = path
        self.context_uri = context_uri
        self.model = TrackModel(self)
        self.table = TrackTable(self.model)
        self.table.setAccessibleName(title)
        self.table.sorted_by.connect(lambda _w: self.sort_changed.emit(self.sort_id(), self.model.sort_key,
                                                                       self.model.sort_reverse))
        self.layout_.addWidget(self.table, 1)
        self.sort_keys = [None, "title", "artist", "album", "time", "added"]
        self.count_timer = QTimer(self)     # how many a filter leaves is said once the typing rests
        self.count_timer.setSingleShot(True)
        self.count_timer.setInterval(600)
        self.count_timer.timeout.connect(self.say_count)
        self.table.horizontalHeader().hide()            # names of columns come with their rows
        if context_uri:                                 # playable before its songs are here, and nothing jumps then
            self.set_actions([("play", "play"), ("shuffle", "shuffle")])

    def sort_id(self) -> str:
        """The list this is, for remembering how it is sorted."""
        return self.context_uri or self.path

    def main_widget(self):
        return self.table

    def can_filter(self) -> bool:
        return True

    def apply_filter(self, text: str) -> None:
        self.model.set_filter(text)
        if self.model.rowCount() and self.table.current_row() < 0:
            self.table.select(0)
        self.say_no_match()
        self.show_head()
        self.count_timer.start()

    def filter_words(self) -> str:
        n, of = self.model.rowCount(), len(self.model.tracks)
        return f"{n} of {of} songs" if self.filtering() and of else ""

    def say_count(self) -> None:
        if self.filter_words() and self.model.rowCount():       # (no match says itself)
            speech.say(self, self.filter_words())

    def say_no_match(self) -> None:
        if self.model.tracks and self.filtering() and not self.model.rowCount():
            text = self.filter.text().strip()
            self.set_message(f'No song here matches "{text}".',
                             [("clear", self.clear_filter),
                              ("search Spotify for it", lambda: self.action_requested.emit(f"search:{text}"))])
        elif self.loaded and self.model.tracks:
            self.set_message("")

    def load(self, client) -> None:
        self.client = client
        if not self.loaded:
            self.set_message("Loading...")     # a page shown again keeps its rows still until the new ones come
        self.fetch(self.path, self.populate, wait=True)

    def populate(self, result, error) -> None:
        if error is not None:
            self.failed("This list did not load.", error)
            return
        items = result.get("items") if isinstance(result, dict) else result
        self.set_tracks([t for t in (items or []) if isinstance(t, dict) and t.get("uri")])
        self.set_header(count_and_length(self.model.tracks) if self.model.tracks else "")
        if not self.model.tracks and self.library_words(result):
            self.set_message(self.library_words(result))

    def set_tracks(self, tracks: list, notes: list = None, note_label: str = None) -> None:
        """The rows. The same songs again change nothing on screen; changed
        ones keep the cursor on its song, what was chosen, and the scroll."""
        if self.loaded and tracks == self.model.tracks and note_label == self.model.note_label:
            if notes != self.model.notes:                   # "2 min ago" grew older
                self.model.notes = notes
                if self.model.rows:
                    self.model.dataChanged.emit(self.model.index(0, 4), self.model.index(len(self.model.rows) - 1, 4))
        else:
            place = self.table.place() if self.loaded else None
            self.model.set_tracks(tracks, notes, note_label)
            if place is not None:
                self.table.put_place(place)
        self.loaded = True
        self.set_message("") if tracks else self.say_empty(self.empty_text)
        self.set_actions([("play", "play"), ("shuffle", "shuffle")] if tracks or self.plays_unseen() else [])
        self.table.horizontalHeader().setVisible(bool(tracks))      # no column names and no box over nothing
        self.filter.setVisible(bool(tracks))
        if tracks and self.table.hasFocus() and self.table.current_row() < 0:
            self.table.select(0)            # the rows came after the focus did: a cursor from the start
        self.say_no_match()

    def plays_unseen(self) -> bool:
        """Whether it can play although no song of it shows (somebody else's playlist)."""
        return False

    def as_shown(self) -> bool:
        """The rows are not the list as Spotify has it: sorted, or narrowed
        by the filter. What shows is then what plays."""
        return bool(self.model.sort_key) or (self.filtering() and bool(self.model.rowCount()))

    def play_all(self, shuffle: bool):
        if self.as_shown():
            return play_all_of(self.model.shown(), None, shuffle)
        return play_all_of(self.model.tracks, self.context_uri, shuffle)

    def play_command(self, track: dict) -> dict:
        """This song, then the ones after it as they stand here: in the
        list's own order Spotify plays the list itself; sorted, the songs
        are sent in the order they show."""
        if self.context_uri and not self.as_shown():
            return {"context_uri": self.context_uri, "offset_uri": track["uri"]}
        return play_from(self.model.shown(), track)

    def open_current(self):
        t = self.table.current_track()
        return ("play", self.play_command(t), t) if t else None

    def selected(self):
        t = self.table.current_track()
        return ("track", t) if t else (None, None)

    def refresh_marks(self, playing_uri, liked_ids, paused: bool = False) -> None:
        self.model.set_marks(playing_uri, liked_ids, paused)

    def sort_next(self) -> str:
        keys = [k for k in self.sort_keys if k != "added" or self.model.has_added]
        at = keys.index(self.model.sort_key) if self.model.sort_key in keys else 0
        key = keys[(at + 1) % len(keys)]                # on from the sort a header click chose
        self.table.resort(key, key == "added")
        self.sort_changed.emit(self.sort_id(), key, self.model.sort_reverse)
        return self.table.sort_words()

    def sort_reverse(self) -> None:
        self.table.resort(self.model.sort_key, not self.model.sort_reverse)
        self.sort_changed.emit(self.sort_id(), self.model.sort_key, self.model.sort_reverse)

    def sort_as(self, key, reverse: bool) -> None:
        """As this list was sorted the last time (no word about it)."""
        if key in self.sort_keys and (key, reverse) != (self.model.sort_key, self.model.sort_reverse):
            self.table.resort(key, reverse)


class SearchPage(Page):
    """Search. While you type, what your library has shows at once; Enter
    asks Spotify: songs, albums, artists and playlists under their own
    headings in one tree, a "more" row at the end of a heading loads the
    next page of it. (Spotify is not asked on every letter: four requests a
    search, and it blocks this app for hours when it is asked too much.) An
    empty box shows the searches you came back from with something. A pasted
    Spotify link opens what it points to."""
    KINDS = [("track", "Songs"), ("album", "Albums"), ("artist", "Artists"), ("playlist", "Playlists")]
    LOCAL_MAX = {"track": 8, "album": 4, "artist": 4, "playlist": 4}
    KEEP = 30                               # answers kept while the app runs: an earlier search shows at once
    link_entered = Signal(str)
    forget_recent = Signal()

    def __init__(self, parent=None):
        super().__init__("Search", parent)
        self.box = QLineEdit()
        self.box.setObjectName("search-box")
        self.box.setPlaceholderText("a name, or a Spotify link")
        self.box.setAccessibleName("search")
        self.box.setClearButtonEnabled(True)
        self.layout_.insertWidget(1, self.box)
        self.box.returnPressed.connect(self.run)
        self.box.textChanged.connect(self.typed)
        self.tree = ResultTree(self)
        self.tree.setAccessibleName("results")
        self.tree.setColumnCount(5)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setItemsExpandable(False)
        self.tree.setItemDelegate(RowHeight(self.tree))
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        head = self.tree.header()
        head.setStretchLastSection(False)
        head.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.viewport().installEventFilter(self)
        self.layout_.addWidget(self.tree, 1)
        self.query = ""                 # what the results are for ("" while only the library's show)
        self.results = {}               # kind: {"items": [...], "total": n, "error"?}
        self.answers = {}               # folded query: results, the last KEEP of them
        self.context_of = None                  # the window's: the play command for a song of the library
        self.local = lambda text, most: {}      # the window's library lookup: {kind: [items]}
        self.recent = []                # earlier searches, the latest first (the window keeps them)
        self.asking = set()             # the kinds whose next answer is on its way: nothing is asked twice
        self.playing_uri, self.liked_ids = None, set()
        self.accent, self.muted = QColor("#e2a64a"), QColor("#777777")
        self.set_message("")
        self.show_recent()

    def main_widget(self):
        return self.tree

    def eventFilter(self, obj, event) -> bool:
        if obj is self.tree.viewport() and event.type() == event.Type.Resize:
            self.fit_columns()
        return super().eventFilter(obj, event)

    def fit_columns(self) -> None:
        """The columns share the width that is there (nothing runs off the
        right edge: there is no sideways scrolling): the title takes the
        most, the album goes when the tree is narrow."""
        w = self.tree.viewport().width()
        head = self.tree.header()
        em = max(1, self.tree.fontMetrics().horizontalAdvance("0"))
        time_w = 10 * em + 16
        narrow = w < 60 * em
        self.tree.setColumnHidden(3, narrow)
        rest = max(0, w - 3 * em - time_w - 8)
        head.resizeSection(0, 3 * em)               # the playing mark; three characters, as the steps are set in
        head.resizeSection(4, time_w)
        head.resizeSection(2, max(60, int(rest * (0.4 if narrow else 0.28))))
        head.resizeSection(3, max(60, int(rest * 0.27)))

    def set_colours(self, accent: str, muted: str) -> None:
        self.accent, self.muted = QColor(accent), QColor(muted)
        self.rebuild(keep=True)

    def load(self, client) -> None:
        self.client = client
        self.loaded = True

    # ---------- while typing ----------

    def typed(self, text: str) -> None:
        from .. import links
        text = text.strip()
        self.asking = set()                     # what an earlier search still asks for is dropped when it comes
        if not text:
            self.query = ""
            self.show_recent()
            return
        if links.parse(text) or links.is_short(text):
            return
        kept = self.answers.get(fold(text))
        if kept is not None:                    # asked before: that answer again, at once
            self.query, self.results = text, kept
            self.show_answer()
            return
        self.query = ""
        found = self.local(text, self.LOCAL_MAX)
        self.results = {k: {"items": found.get(k) or [], "total": len(found.get(k) or [])} for k, _ in self.KINDS}
        self.set_message("")
        self.set_header("In your library" if any(found.values()) else "Not in your library")
        self.rebuild()
        self.move(1)

    def show_recent(self) -> None:
        self.results = {}
        self.set_message("" if self.recent else "Songs, albums, artists and playlists of yours show as you type. The "
                                                "first row, or Enter, searches all of Spotify.")
        self.set_header("Searched before" if self.recent else "")
        self.rebuild()

    # ---------- asking Spotify ----------

    def run(self) -> None:
        from .. import links
        q = self.box.text().strip()
        if not q or self.client is None:
            return
        if links.parse(q) or links.is_short(q):
            self.link_entered.emit(q)
            return
        if self.query == q:
            if fold(q) in self.answers:
                self.focus_main()
                return
            if self.asking:
                return                      # on its way already: Enter again does not ask again
        self.query = q
        self.results = {}
        self.asking = {k for k, _ in self.KINDS}
        self.set_header(f"Searching Spotify for {q}...")
        self.set_message("")
        for kind, _ in self.KINDS:
            self.fetch(f"/api/search?q={quote(q)}&type={kind}",
                       lambda r, e, q=q, kind=kind: self.got(q, kind, r, e, 0), still=lambda q=q: q == self.query)

    def got(self, q: str, kind: str, result, error, offset: int) -> None:
        if q != self.query:
            return                      # an older search answering
        self.asking.discard(kind)
        if offset and offset != len((self.results.get(kind) or {}).get("items") or []):
            return                      # that page is here already
        if error is not None:
            r = self.results.setdefault(kind, {"items": [], "total": 0})
            r["error"] = str(error)
        else:
            items = [x for x in (result.get("items") or []) if isinstance(x, dict)]
            if offset:
                r = self.results.setdefault(kind, {"items": [], "total": 0})
                r["items"] += items
                r.pop("error", None)
            else:
                self.results[kind] = {"items": items, "total": int(result.get("total") or 0)}
        if all(k in self.results for k, _ in self.KINDS):
            if not any(r.get("error") for r in self.results.values()):
                self.answers.pop(fold(q), None)
                self.answers[fold(q)] = self.results
                while len(self.answers) > self.KEEP:
                    self.answers.pop(next(iter(self.answers)))
            self.show_answer(keep=offset > 0)
            if not offset and self.box.hasFocus() and self.box.text().strip() == q and self.rows():
                self.focus_main()           # not when the typing went on meanwhile

    def show_answer(self, keep: bool = False) -> None:
        errors = [r["error"] for r in self.results.values() if r.get("error")]
        found = any(r["items"] for r in self.results.values())
        if errors and not found:
            self.set_message(f"The search did not work. {errors[0]}", [("try again", self.again)])
        elif not found:
            self.set_message(f'Nothing found for "{self.query}". Check the spelling, or paste a Spotify link.')
        else:
            self.set_message("")
        self.set_header(f"Results for {self.query}" if found else "")
        self.rebuild(keep=keep)
        if self.tree.hasFocus() and self.tree.currentItem() is None:
            self.focus_main()                   # the keys were in the rows of the library: the first result now

    def again(self) -> None:
        self.query, self.asking = "", set()
        self.run()

    def show_linked_track(self, track_id: str) -> None:
        """A song from a pasted link, as a one-song result (Enter plays it)."""
        self.query = f"spotify:track:{track_id}"
        self.set_message("Opening the link...")
        self.fetch(f"/api/track/{track_id}", lambda r, e: self.got_linked(track_id, r, e))

    def got_linked(self, track_id: str, result, error) -> None:
        if self.query != f"spotify:track:{track_id}":
            return
        if error is not None:
            self.set_message(f"The link did not open. {error}")
            return
        self.results = {k: {"items": [], "total": 0} for k, _ in self.KINDS}
        self.results["track"] = {"items": [result], "total": 1}
        self.set_message("")
        self.set_header("From the link")
        self.rebuild()
        self.focus_main()

    # ---------- the rows ----------

    def row_texts(self, kind: str, x: dict) -> list:
        if kind == "track":
            mark = PLAYING if x.get("uri") == self.playing_uri else ""
            return [mark, x.get("name", ""), artist_names(x), (x.get("album") or {}).get("name", ""),
                    f"{fmt_ms(x.get('duration'))} {LIKED if liked_as(x, self.liked_ids) else ' '}"]
        if kind == "album":
            return ["", x.get("name", ""), artist_names(x), x.get("type") or "", f"{x.get('year') or ''}  "]
        if kind in ("show", "audiobook"):
            return ["", x.get("name", ""), artist_names(x), "", f"{x.get('total_tracks') or ''}  "]
        if kind == "artist":
            return ["", x.get("name", ""), ", ".join((x.get("genres") or [])[:3]), "", ""]
        owner = "yours" if x.get("own") else x.get("owner_name") or ""
        return ["", x.get("name", ""), owner, "", f"{x.get('total') or ''}  "]

    def paint_row(self, it, kind: str, x: dict) -> None:
        """A row's words and colours (again when a song starts or is liked)."""
        playing = kind == "track" and x.get("uri") == self.playing_uri
        ink = self.tree.palette().color(QPalette.ColorRole.Text)
        for c, text in enumerate(self.row_texts(kind, x)):
            if it.text(c) != text:
                it.setText(c, text)
            it.setForeground(c, self.accent if playing else ink if c == 1 else self.muted)
        it.setTextAlignment(4, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        by = artist_names(x) if kind in ("track", "album") else ""
        it.setData(0, Qt.ItemDataRole.AccessibleTextRole, ", ".join(w for w in (
            (x.get("name") or "") + (f" by {by}" if by else ""), "song" if kind == "track" else kind,
            "playing" if playing else "", "liked" if kind == "track" and liked_as(x, self.liked_ids) else "") if w))

    def word_row(self, parent, text: str, data: tuple, quiet: bool = True):
        """A row that is a step (search, more, forget), not a result: its
        words run over the columns, starting where the names do."""
        it = QTreeWidgetItem(["   " + text, text])
        for c in (0, 1):
            it.setForeground(c, self.muted if quiet else self.tree.palette().color(QPalette.ColorRole.Text))
        it.setData(0, Qt.ItemDataRole.UserRole, data)
        it.setData(0, Qt.ItemDataRole.AccessibleTextRole, text)
        if parent is not None:
            parent.addChild(it)
        else:
            self.tree.addTopLevelItem(it)
        it.setFirstColumnSpanned(True)
        return it

    def rebuild(self, keep: bool = False) -> None:
        """The tree from self.results; keep: the cursor and the scroll stay."""
        cur = self.tree.currentItem()
        keep_at = cur.data(0, Qt.ItemDataRole.UserRole) if (keep and cur) else None
        scroll = self.tree.verticalScrollBar().value() if keep else 0
        self.tree.clear()
        text = self.box.text().strip()
        if not self.results:
            if not text:
                for q in self.recent:
                    self.word_row(None, q, ("recent", q), quiet=False)
                if self.recent:
                    self.word_row(None, "forget these", ("forget", None))
            return
        back = None
        bold = QFont(self.tree.font())
        bold.setBold(True)
        if text and not self.query:                 # what the library has: Spotify is one step away
            self.word_row(None, f'search Spotify for "{text}"', ("go", text), quiet=False)
        first = not (text and not self.query)
        for kind, label in self.KINDS:
            r = self.results.get(kind)
            if r is None or not (r["items"] or (r.get("error") and any(x["items"] for x in self.results.values()))):
                continue                        # (nothing at all: the message says why, once)
            count = f"  {r['total']}" if self.query and r["items"] else ""
            head = QTreeWidgetItem([" " + label + count + ("" if r["items"] else "  did not load")])
            head.setFont(0, bold)
            head.setFlags(Qt.ItemFlag.ItemIsEnabled)
            head.setData(0, Qt.ItemDataRole.UserRole, ("header", kind))
            head.setData(0, RowHeight.AIR, not first)
            first = False
            self.tree.addTopLevelItem(head)
            head.setFirstColumnSpanned(True)
            for x in r["items"]:
                it = QTreeWidgetItem()
                it.setData(0, Qt.ItemDataRole.UserRole, (kind, x))
                self.paint_row(it, kind, x)
                head.addChild(it)
                if keep_at and keep_at[0] == kind and keep_at[1] is x:
                    back = it
            if self.query and len(r["items"]) < r["total"] and not self.query.startswith("spotify:"):
                more = self.word_row(head, f"more {label.lower()}...", ("more", kind))
                if keep_at and keep_at == ("more", kind):
                    back = more
            head.setExpanded(True)
        if back is not None:
            self.tree.setCurrentItem(back)
        if keep:
            self.tree.verticalScrollBar().setValue(scroll)

    def refresh_marks(self, playing_uri, liked_ids, paused: bool = False) -> None:
        """Another song plays, or one was liked: only those rows change."""
        if playing_uri == self.playing_uri and liked_ids == self.liked_ids:
            return
        touched = {playing_uri, self.playing_uri}
        likes = liked_ids != self.liked_ids
        self.playing_uri, self.liked_ids = playing_uri, set(liked_ids or ())
        for it in self.rows():
            kind, x = it.data(0, Qt.ItemDataRole.UserRole)
            if kind == "track" and (likes or x.get("uri") in touched):
                self.paint_row(it, kind, x)

    def rows(self) -> list:
        out = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if (top.data(0, Qt.ItemDataRole.UserRole) or ("header",))[0] != "header":
                out.append(top)
            out += [top.child(j) for j in range(top.childCount())]
        return out

    def move(self, delta: int) -> bool:
        """Down and up over the rows, skipping the headings, wrapping."""
        rows = self.rows()
        if not rows:
            return False
        cur = self.tree.currentItem()
        at = rows.index(cur) if cur in rows else (-1 if delta > 0 else 0)
        self.tree.setCurrentItem(rows[(at + delta) % len(rows)])
        return True

    def focus_main(self) -> None:
        if not self.rows():
            self.box.setFocus()             # nothing to move in yet: the box is where typing goes
            self.box.selectAll()
            return
        lit = self.tree.selectionModel().hasSelection()
        self.tree.setFocus()
        cur = self.tree.currentItem()
        if cur is None or cur.data(0, Qt.ItemDataRole.UserRole)[0] == "header":
            self.move(1)
        elif not lit:
            self.tree.setCurrentItem(cur)
            cur.setSelected(True)

    def selected(self):
        it = self.tree.currentItem()
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        return tuple(d) if d and d[0] in ("track", "album", "artist", "playlist", "show", "audiobook") else (None, None)

    def on_step(self) -> bool:
        """The cursor is on a row that is a word to press."""
        it = self.tree.currentItem()
        return it is not None and (it.data(0, Qt.ItemDataRole.UserRole) or ("",))[0] in ("go", "more", "recent", "forget")

    def chosen_tracks(self) -> list:
        """The songs among the chosen rows, from the top, when there are several."""
        rows = [it.data(0, Qt.ItemDataRole.UserRole) for it in self.rows() if it.isSelected()]
        tracks = [x for kind, x in rows if kind == "track"]
        return tracks if len(tracks) > 1 else []

    def load_more(self, kind: str) -> None:
        r = self.results.get(kind) or {}
        offset = len(r.get("items") or [])
        q = self.query
        if kind in self.asking:
            return
        self.asking.add(kind)
        it = self.tree.currentItem()
        if it is not None and it.data(0, Qt.ItemDataRole.UserRole) == ("more", kind):
            it.setText(0, "   loading...")
        self.fetch(f"/api/search?q={quote(q)}&type={kind}&offset={offset}",
                   lambda res, e, q=q, kind=kind, offset=offset: self.got(q, kind, res, e, offset))

    def open_current(self):
        it = self.tree.currentItem()
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not d:
            return None
        kind, x = d
        if kind == "more":
            self.load_more(x)
        elif kind == "go":
            self.run()
        elif kind == "recent":
            self.box.setText(x)
            self.run()
        elif kind == "forget":
            self.recent = []
            self.forget_recent.emit()
            self.show_recent()
            self.box.setFocus()
        elif kind == "track":
            if not self.query and self.context_of is not None:      # from the library: the list it is in goes on
                return ("play", self.context_of(x), x)
            return ("play", play_from(self.results["track"]["items"], x), x)
        elif kind in ("album", "artist", "playlist", "show", "audiobook"):
            return ("open", kind, x)
        return None


def paint_cursor_bar(tree, painter, option, index) -> None:
    """The accent bar at the left of the chosen row of a tree the keys are
    in, as the other lists have it."""
    if tree.hasFocus() and tree.selectionModel().isSelected(index):
        painter.fillRect(0, option.rect.top(), 3, option.rect.height(), tree.palette().color(QPalette.ColorRole.Accent))


class ResultTree(QTreeWidget):
    """The search results: several songs can be chosen (Ctrl, Shift) and
    dragged, as in every list of songs."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)

    def startDrag(self, actions) -> None:       # noqa: N802  (Qt's name)
        kind, x = self.page.selected()
        tracks = self.page.chosen_tracks() or ([x] if kind == "track" else [])
        if tracks:
            drag.start(self, tracks)

    def drawRow(self, painter, option, index) -> None:      # noqa: N802
        super().drawRow(painter, option, index)
        paint_cursor_bar(self, painter, option, index)

    def keyPressEvent(self, event) -> None:
        event.ignore()                          # the window's keymap decides


class RowHeight(QStyledItemDelegate):
    """The one row height of every list, from its font; a heading that
    follows other rows (AIR) stands a little apart from them."""
    AIR = int(Qt.ItemDataRole.UserRole) + 8

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        h = QFontMetrics(option.font).height()
        hint.setHeight(h + 6 + (h // 2 if index.siblingAtColumn(0).data(self.AIR) else 0))
        return hint

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        if index.siblingAtColumn(0).data(self.AIR):
            option.displayAlignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom


class PlaylistPage(TrackListPage):
    kind = "playlist"
    HEAD = True
    empty_text = "This playlist is empty. Choose Add to playlist in any song's menu ({how}), or drop songs here."

    def __init__(self, playlist: dict, parent=None):
        super().__init__(playlist.get("name") or "Playlist", f"/api/playlist/{playlist['id']}", parent=parent)
        self.playlist = playlist
        self.context_uri = playlist.get("uri")
        self.readable = True
        self.size = 0               # how many entries Spotify's list has, those this app leaves out counted too
        self.answered = False       # the fresh answer came (songs or an error): the kept copy is too late
        self.table.drag_source = lambda rows: {"kind": "playlist", "id": self.playlist.get("id"), "rows": rows}
        self.table.drop_rule = lambda source: self.can_place()
        self.set_actions([("play", "play"), ("shuffle", "shuffle")])
        self.show_facts()

    def plays_unseen(self) -> bool:
        return not self.readable

    def own_order(self) -> None:
        """Neither sorted nor filtered: as it is at Spotify, where songs can be moved."""
        self.clear_filter()
        self.table.resort(None, False)
        self.table.setFocus()

    def can_edit(self) -> bool:
        return bool(self.playlist.get("own") or self.playlist.get("collaborative")) and self.readable

    def can_place(self) -> bool:
        """May songs be put between these rows? Only where the rows show the
        playlist's own order, all of it."""
        return self.can_edit() and self.loaded and not self.model.sort_key and not self.filtering()

    def places(self, rows: list) -> list:
        """Rows (indexes into the songs) as places in Spotify's own list: they
        differ when it holds something this app leaves out (an episode)."""
        tracks = self.model.tracks
        n = len(tracks)
        end = max(self.size, tracks[-1].get("pos", n - 1) + 1 if n else 0)
        return [tracks[r].get("pos", r) if r < n else end for r in rows]

    def show_facts(self) -> None:
        p = self.playlist
        owner = "yours" if p.get("own") else f"by {p['owner_name']}" if p.get("owner_name") else ""
        if p.get("collaborative"):
            owner = f"{owner}, shared".strip(", ")
        facts = count_and_length(self.model.tracks) if self.model.tracks else \
            f"{p['total']} songs" if p.get("total") else ""
        about = plain(p.get("description"))
        self.set_header(", ".join(x for x in ("playlist", owner, facts) if x) + (f". {about}" if about else ""))

    def load(self, client) -> None:
        """The songs as the daemon last read them at once (no Spotify call),
        then the fresh answer, which changes the rows only when the playlist
        did. A daemon without the kept route answers 404: ignored."""
        self.client = client
        self.answered = False
        if not self.loaded:
            self.fetch(f"{self.path}/kept", self.show_kept)
        super().load(client)

    def show_kept(self, result, error) -> None:
        # the fresh answer came first (songs or an error): it stands
        if error is None and isinstance(result, dict) and result.get("playlist") and not self.loaded \
                and not self.answered:
            self.populate(result, None, kept=True)

    def populate(self, result, error, kept: bool = False) -> None:
        if not kept:
            self.answered = True
        if error is not None:
            if self.loaded:
                self.set_message(f"These are the songs as last read. {error}",
                                 [("try again", lambda: self.load(self.client))])
            else:
                self.failed("This playlist did not load.", error)
            return
        self.playlist = result.get("playlist") or self.playlist
        self.retitle(self.playlist.get("name"))
        self.context_uri = self.playlist.get("uri")
        self.readable = bool(result.get("readable", True))
        self.size = int(result.get("size") or 0)
        if not self.readable:
            self.loaded = True
            self.set_tracks([])
            self.filter.hide()
            self.set_message("Spotify does not let this app list other people's playlists, but it can play "
                             "them as a whole: press play, or Enter.")
        else:
            self.set_tracks(result.get("tracks") or [])     # the same songs: nothing moves (set_tracks)
        self.show_facts()
        self.show_cover(self.playlist.get("image"), self.model.tracks)

    def open_current(self):
        if not self.readable:
            return ("play", {"context_uri": self.playlist["uri"]}, None)
        return super().open_current()

    def page_item(self):
        return "playlist", self.playlist


class KeptPage:
    """For the pages of albums and artists: what the background player last
    read shows at once (no Spotify call), the fresh answer changes only what
    is different. A player without the kept route answers with an error:
    ignored."""

    def ask_kept(self) -> None:
        self.answered = False
        if not self.loaded:
            self.fetch(f"{self.path}/kept", self.show_kept)

    def show_kept(self, result, error) -> None:
        if error is None and isinstance(result, dict) and result.get(self.kind) and not self.answered:
            self.populate(result, None, kept=True)


class MixPage(TrackListPage):
    """A mix or a radio: songs that are here already, nothing is asked for."""
    kind = "mix"
    HEAD = True

    def __init__(self, mix: dict, parent=None):
        super().__init__(mix.get("name") or "Mix", "", parent=parent)
        self.mix = mix

    def load(self, client) -> None:
        self.client = client
        tracks = self.mix.get("tracks") or []
        self.set_tracks(tracks)
        self.set_header(f"{count_and_length(tracks)}. {self.mix.get('about') or ''}".rstrip(". "))
        self.show_cover("", tracks)

    def sort_id(self) -> str:
        return "mix"                            # not one remembered order for each day's mix

    def page_item(self):
        return "mix", self.mix


class AlbumPage(KeptPage, TrackListPage):
    kind = "album"
    HEAD = True

    def __init__(self, album: dict, parent=None):
        super().__init__(album.get("name") or "Album", f"/api/album/{album['id']}", context_uri=album.get("uri"),
                         parent=parent)
        self.album = album
        self.answered = False
        self.table.hide_same = True
        self.show_facts()

    def load(self, client) -> None:
        self.client = client
        self.ask_kept()
        super().load(client)
        self.show_cover(self.album.get("image"), [])        # known from where it was opened

    def show_facts(self) -> None:
        a = self.album
        n = a.get("total_tracks") or 0
        facts = count_and_length(self.model.tracks) if self.model.tracks else f"{n} songs" if n else ""
        by = artist_names(a)
        self.set_header(", ".join(x for x in ((a.get("type") or "album") + (f" by {by}" if by else ""),
                                              str(a.get("year") or ""), facts) if x))

    def populate(self, result, error, kept: bool = False) -> None:
        if not kept:
            self.answered = True
        if error is not None:
            if not self.loaded:
                self.failed("This album did not load.", error)
            return
        self.album = result.get("album") or self.album
        self.retitle(self.album.get("name"))
        self.context_uri = self.album.get("uri")
        self.set_tracks(result.get("tracks") or [])
        self.show_facts()
        self.show_cover(self.album.get("image"), self.model.tracks)

    def page_item(self):
        return "album", self.album


class Ordered:
    """Albums, artists and playlists in an order of the user's choice. A page
    that has `orders` shows it as a word in its head; a click takes the next
    one. The same names as a song list's sort, so the window treats and
    remembers both alike."""
    ORDERS = {
        "name": ("name", lambda x: fold(x.get("name"))),
        "artist": ("artist", lambda x: (fold(", ".join(a.get("name") or "" for a in x.get("artists") or [])),
                                        x.get("year") or "")),
        "year": ("year", lambda x: x.get("year") or ""),
        "owner": ("owner", lambda x: (not x.get("own"), fold(x.get("owner_name")), fold(x.get("name")))),
        "songs": ("songs", lambda x: x.get("total") or 0),
    }
    HIGH_FIRST = ("year", "songs")          # the newest and the longest first
    ORDER = "order: "                       # left out where the page is low and its words share a line
    orders = ()                             # the keys of ORDERS this page offers
    order, order_reverse = None, False      # None: as Spotify has them

    def in_order(self, items: list) -> list:
        if self.order is None:
            return items[::-1] if self.order_reverse else list(items)
        return sorted(items, key=self.ORDERS[self.order][1], reverse=self.order_reverse)

    def order_words(self) -> str:
        name = self.ORDERS[self.order][0] if self.order else "Spotify's"
        return name + (", reversed" if self.order_reverse != (self.order in self.HIGH_FIRST) else "")

    def order_names(self) -> list:
        return ["Spotify's", *(self.ORDERS[k][0] for k in self.orders)]

    def sort_id(self) -> str:
        return "page:" + self.page_title

    def sort_next(self) -> str:
        keys = [None, *self.orders]
        key = keys[(keys.index(self.order) + 1) % len(keys)]
        self.set_order(key, key in self.HIGH_FIRST)
        return self.ORDER + self.order_words()

    def sort_reverse(self) -> None:
        self.set_order(self.order, not self.order_reverse)

    def set_order(self, key, reverse: bool) -> None:
        self.sort_as(key, reverse)
        self.sort_changed.emit(self.sort_id(), key, reverse)

    def sort_as(self, key, reverse: bool) -> None:
        if (key is None or key in self.orders) and (key, reverse) != (self.order, self.order_reverse):
            self.order, self.order_reverse = key, reverse
            if self.loaded:
                self.reorder()

    def order_action(self) -> list:
        """The word in the head, for set_actions."""
        return [("sort", self.ORDER + self.order_words()), ("size", f"pictures: {RowDelegate.size}")]


class ListPage(Ordered, Page):
    """A list of named things: Albums, Artists, Queue, Devices. parts(x)
    gives a row's words as (name, quiet, right) (RowDelegate)."""
    HEAD = True
    LOGIN_NEEDED = True
    sort_changed = Signal(str, object, bool)

    def __init__(self, title: str, path: str, kind: str, parts, parent=None, view=None):
        super().__init__(title, parent)
        self.given = []                 # the rows in the order they came
        self.path = path
        self.kind = kind
        self.parts = parts
        self.list = view or QListWidget()
        self.list.setAccessibleName(title)
        self.list.setItemDelegate(RowDelegate(self.list))
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        if kind != "queue_item":
            self.list.setCursor(Qt.CursorShape.PointingHandCursor)      # one click opens
        self.layout_.addWidget(self.list, 1)
        self.items = []
        self.shown = None               # the rows as last drawn: the same again draw nothing
        self.empty_text = "Nothing here."
        self.unit = ""                  # "albums": the header counts them
        self.filter.show()

    def main_widget(self):
        return self.list

    def can_filter(self) -> bool:
        return True

    def apply_filter(self, text: str) -> None:
        words = fold(text).split()
        for i in range(self.list.count()):
            it = self.list.item(i)
            heading = not it.flags() & Qt.ItemFlag.ItemIsSelectable
            it.setHidden(bool(words) and (heading or not matches(words, fold(it.text()))))
        rows = shown_rows(self.list)
        if self.list.currentRow() not in rows:
            self.list.setCurrentRow(rows[0] if rows else -1)
        if words and not rows and self.items:
            self.set_message(f'Nothing here matches "{text.strip()}".', [("clear", self.clear_filter)])
        elif self.items:
            self.set_message("")

    def load(self, client) -> None:
        self.client = client
        if not self.loaded:
            self.set_message("Loading...")
        self.fetch(self.path, self.populate, wait=True)

    def populate(self, result, error) -> None:
        if error is not None:
            self.failed("This list did not load.", error)
            return
        items = result.get("items") if isinstance(result, dict) and "items" in result else \
            result.get("devices") if isinstance(result, dict) and "devices" in result else result
        self.set_items([x for x in (items or []) if isinstance(x, dict)])
        if not self.items and self.library_words(result):
            self.set_message(self.library_words(result))

    @staticmethod
    def identity(x: dict):
        """What an entry is, whatever row it stands on: the cursor follows it."""
        return x.get("role"), x.get("uri") or x.get("id")

    def said(self, x: dict) -> str:
        """A row for a screen reader, where its words are not enough."""
        return ""

    def set_items(self, items: list) -> None:
        """The rows. The same again change nothing; changed ones keep the
        cursor on its entry (or, gone, on the row it had) and the scroll."""
        if self.orders:
            self.given, items = items, self.in_order(items)
            self.set_actions(self.order_action() if len(items) > 1 else [])
        rows = [(tuple(self.parts(x)), x) for x in items]
        if self.loaded and rows == self.shown:
            if items and not self.filtering():
                self.set_message("")
            return
        self.shown = rows
        row, scroll = self.list.currentRow(), self.list.verticalScrollBar().value()
        cur = self.current()
        copy = 0                                # how many of the same stand above it
        if cur is not None:
            copy = sum(self.identity(self.list.item(r).data(Qt.ItemDataRole.UserRole) or {}) == self.identity(cur)
                       for r in range(max(0, row)))
        self.items = items
        self.list.blockSignals(True)
        self.list.clear()
        found = -1
        for parts, x in rows:
            it = list_item(parts, x)
            if self.said(x):
                it.setData(Qt.ItemDataRole.AccessibleTextRole, self.said(x))
            if x.get("role") == "heading":
                it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.list.addItem(it)
            if cur is not None and copy >= 0 and self.identity(x) == self.identity(cur):
                found, copy = self.list.count() - 1, copy - 1       # that copy, or the last one there is
        if cur is not None and self.list.count():
            self.list.setCurrentRow(found if found >= 0 else min(row, self.list.count() - 1))
        self.list.blockSignals(False)
        self.filter.setVisible(bool(items) and self.can_filter())
        if self.unit:
            self.set_header(f"{len(items)} {self.unit}" if items else "")
        self.loaded = True
        self.set_message("") if items else self.say_empty(self.empty_text)
        if self.filtering():
            self.apply_filter(self.filter.text())
        self.list.verticalScrollBar().setValue(scroll)
        if self.list.hasFocus() and not self.list.selectionModel().hasSelection():
            self.focus_main()                   # the rows came after the focus did

    def reorder(self) -> None:
        self.set_items(self.given)
        self.list.scrollToItem(self.list.currentItem() or self.list.item(0))    # the cursor went with its entry

    def land_on(self, kind: str, x: dict) -> None:
        for i in range(self.list.count()):
            if kind == self.kind and (self.list.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("id") == x.get("id"):
                self.list.setCurrentRow(i)
                return

    def current(self):
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None and not it.isHidden() \
            and it.flags() & Qt.ItemFlag.ItemIsSelectable else None

    def selected(self):
        x = self.current()
        return (self.kind, x) if x else (None, None)

    def open_current(self):
        x = self.current()
        return ("open", self.kind, x) if x else None


class QueueList(QListWidget):
    """The queue's rows: the app's own songs can be dragged to another place,
    and songs from anywhere dropped among them."""
    songs_dropped = Signal(list, dict, int)     # (tracks, where from, before which of the app's own songs)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.drop_row = -1
        self.roll = drag.EdgeRoll(self)

    def entry(self, row: int) -> dict:
        it = self.item(row)
        return (it.data(Qt.ItemDataRole.UserRole) or {}) if it is not None else {}

    def chosen(self, role: str = "mine") -> list:
        rows = sorted(i.row() for i in self.selectionModel().selectedRows())
        return [self.entry(r) for r in rows if self.entry(r).get("role") == role]

    def startDrag(self, actions) -> None:       # noqa: N802  (Qt's name)
        mine = self.chosen()
        tracks = mine or self.chosen("spotify")
        drag.start(self, [{k: v for k, v in t.items() if k not in ("role", "index", "at")} for t in tracks],
                   {"kind": "queue", "rows": [t["index"] for t in mine]} if mine else {})

    def drop_place(self, y: int) -> tuple:
        """(the row the line is drawn above, before which own song): anything
        dropped below the app's own songs goes to their end."""
        mine = [r for r in range(self.count()) if self.entry(r).get("role") == "mine"]
        for r in mine:
            if y < self.visualItemRect(self.item(r)).center().y():
                return r, self.entry(r)["index"]
        after = mine[-1] + 1 if mine else next((r for r in range(self.count()) if self.entry(r).get("id") == "then"),
                                               self.count())
        return after, len(mine)

    def dragEnterEvent(self, event) -> None:
        event.setAccepted(event.mimeData().hasFormat(drag.MIME))

    def dragMoveEvent(self, event) -> None:
        if not event.mimeData().hasFormat(drag.MIME):
            event.ignore()
            return
        y = event.position().toPoint().y()
        row = self.drop_place(y)[0]
        if row != self.drop_row:
            self.drop_row = row
            self.viewport().update()
        self.roll.at(y)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self.drop_row = -1
        self.roll.stop()
        self.viewport().update()

    def dropEvent(self, event) -> None:
        found = drag.read(event.mimeData())
        before = self.drop_place(event.position().toPoint().y())[1]
        self.dragLeaveEvent(event)
        if found and found[0]:
            event.acceptProposedAction()
            self.songs_dropped.emit(found[0], found[1], before)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.drop_row >= 0:
            it = self.item(min(self.drop_row, self.count() - 1))
            r = self.visualItemRect(it) if it is not None else QRect(0, 0, 0, 0)
            drag.draw_line(self, r.top() if self.drop_row < self.count() else r.bottom() + 1,
                           self.palette().color(QPalette.ColorRole.Accent))

    def keyPressEvent(self, event) -> None:
        event.ignore()                          # the window's keymap decides


class QueuePage(ListPage):
    """What plays now, the songs added here (they can be moved, taken out,
    dropped among), then what the list being played goes on with (Enter
    jumps to a song there; Spotify deals that part)."""

    def __init__(self, parent=None):
        super().__init__("Queue", "/api/queue", "queue_item", self.words, parent, view=QueueList())
        self.empty_text = "Nothing is queued. Choose Add to queue in any song's menu ({how}), or drop songs here."
        self.from_name = lambda: ""             # the window knows which list plays
        self.beside = False                     # True: in the side panel, the rows alone
        self.filter.hide()                      # what plays next is looked at, not searched

    def can_filter(self) -> bool:
        return False

    @staticmethod
    def words(x: dict) -> tuple:
        role = x.get("role")
        if role == "heading":
            return x["name"], "", x.get("right") or "", "heading"
        return x.get("name") or "", artist_names(x), fmt_ms(x.get("duration")), \
            "accent" if role == "now" else "quiet" if role == "spotify" else ""

    def populate(self, result, error) -> None:
        if error is not None:
            self.failed("The queue did not load.", error)
            return
        items = []
        now = result.get("now")
        if now and now.get("uri"):
            items += [self.heading("Playing"), {"uri": now["uri"], "id": now.get("id"), "name": now.get("name"),
                                                "artists": now.get("artists"), "duration": now.get("duration"),
                                                "album": now.get("album"), "role": "now"}]
        mine = result.get("items") or []
        handed = result.get("handed_over")
        if handed or mine:
            n = len(mine) + bool(handed)
            items.append(self.heading("Added by you", "1 song" if n == 1 else f"{n} songs"))
        if handed:                              # given to Spotify already: it plays next, whatever is moved below
            items.append({**handed, "role": "handed"})
        items += [{**t, "role": "mine", "index": i} for i, t in enumerate(mine)]
        then = result.get("then") or []
        if then:
            name = self.from_name()
            items.append({**self.heading(f"Next from {name}" if name else "Then"), "id": "then"})
            items += [{**t, "role": "spotify", "at": i} for i, t in enumerate(then)]
        self.set_items(items)
        if not self.beside:
            self.set_header("what plays, and what comes after" if items else "")
            self.set_actions([("clear_queue", "clear what you added")] if mine else [])
        if result.get("error"):
            self.set_message(f"What comes after could not be read. {result['error']}",
                             [("try again", lambda: self.load(self.client))])

    def said(self, x: dict) -> str:
        what = {"now": "playing", "handed": "added by you, plays next", "mine": "added by you",
                "spotify": "next from the list"}.get(x.get("role"))
        return ", ".join(w for w in (x.get("name"), artist_names(x), fmt_ms(x.get("duration")), what) if w) if what else ""

    @staticmethod
    def heading(name: str, right: str = "") -> dict:
        return {"role": "heading", "name": name, "right": right, "id": name}


def put_rows(model: TrackModel, tracks: list, notes: list, label: str) -> None:
    """The rows of a Home section; the same songs again only change their notes."""
    if tracks == model.tracks and label == model.note_label and model.rows:
        if notes != model.notes:
            model.notes = notes
            model.dataChanged.emit(model.index(0, 4), model.index(len(model.rows) - 1, 4))
    else:
        model.set_tracks(tracks, notes, note_label=label)


def land_in(lst: QListWidget, x: dict):
    """The cursor of this list on an album that was open: the list, or None."""
    for i in range(lst.count()):
        if x.get("id") and (lst.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("id") == x["id"]:
            lst.setCurrentRow(i)
            return lst
    return None


class SectionHeader(QWidget):
    """A Home section's title row: a click anywhere on it but its words
    folds the section away or opens it again."""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        event.accept()                  # the first click of it folded or opened already


make_button(SectionHeader, lambda w: getattr(w, "says", ""), lambda w: {"expanded": getattr(w, "is_open", True)})


def compact(view):
    """A list as tall as its rows: the page scrolls, not the list."""
    view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return view


def rows_height(view) -> int:
    """The height all of a list's rows need (their real height: the style may
    make them taller than asked)."""
    frame = 2 * view.frameWidth() + 2
    if isinstance(view, Shelf):
        return view.full_height() if view.count() else frame
    if isinstance(view, QListWidget):
        return sum(view.sizeHintForRow(i) for i in range(view.count())) + frame
    head = max(view.horizontalHeader().height(), view.horizontalHeader().sizeHint().height())
    return head + view.verticalHeader().length() + frame


class HomePage(Page):
    """Home: where the music of late came from (playlists, albums, as covers),
    what played most this month (play and shuffle play it), what the artists
    you follow released lately, also as covers, and what played last (a few;
    History has all of it, "see all" goes there). Each
    is a section; the keys move through them as through one list. A click
    on a section's title folds it away or opens it (remembered: folded)."""
    landed = None                           # the list the cursor comes back to
    kind = "home"
    HEAD = True
    LOGIN_NEEDED = True
    RECENT_ROWS = 8
    FOLD_MS = 160
    SECTIONS = (("lately", "Go on listening"), ("mixes", "Made from your plays"), ("top", "Most played this month"),
                ("releases", "New from artists you follow"), ("recent", "Recently played"))
    folded = Signal(str, bool)          # a section folded (True) or opened: the window remembers it

    def __init__(self, hidden=(), parent=None):
        super().__init__("Home", parent)
        self.hidden = set(hidden or ())         # the sections folded away
        self.heads = {}                         # key: (header, arrow, count label)
        self.full_h = {}                        # key: the height its rows need
        self.anims = {}
        self.path = "/api/home"
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 12)
        col.setSpacing(0)
        self.model = TrackModel(self)                   # recently played (named so for the tests and the window)
        self.table = self.compact(TrackTable(self.model))
        self.top_model = TrackModel(self)
        self.top_table = self.compact(TrackTable(self.top_model))
        self.table.setAccessibleName("recently played")
        self.top_table.setAccessibleName("most played this month")
        self.lately, self.releases = Shelf("go on listening"), Shelf("new releases")
        self.mixes, self.mix_items = Shelf("mixes made from your plays"), []
        self.lately_items, self.release_items = [], []
        col.addWidget(self.section("lately", []))
        col.addWidget(self.lately)
        col.addWidget(self.section("mixes", []))
        col.addWidget(self.mixes)
        self.heads["mixes"][0].hide()
        col.addWidget(self.section("top", [("play", "play"), ("shuffle", "shuffle")]))
        col.addWidget(self.top_table)
        self.releases_title = self.section("releases", [])
        col.addWidget(self.releases_title)
        col.addWidget(self.releases)
        col.addWidget(self.section("recent", [("see_all", "see all")]))
        col.addWidget(self.table)
        col.addStretch(1)
        self.scroll.setWidget(body)
        self.layout_.addWidget(self.scroll, 1)
        for w in (self.lately, self.mixes, self.table, self.top_table, self.releases):
            w.hide()                    # shown with their rows (show_home): no empty boxes while loading

    def share_columns(self) -> None:
        """Both tables' last columns as wide as the wider one, so titles,
        artists and albums stand in line down the page."""
        tables = [self.table, self.top_table]
        for t in tables:
            t.last_at_least, t._time_em = 0, None
            t.fit_columns()
        widest = max(t._time_w for t in tables)
        for t in tables:
            t.last_at_least, t._time_em = widest, None
            t.fit_columns()

    def compact(self, table):
        return compact(table)

    def refit(self) -> None:
        """The rows changed their height (the text size): every section again."""
        self.share_columns()
        for key, _ in self.SECTIONS:
            row = self.heads[key][0]
            row.setMinimumHeight(max([w.sizeHint().height() for w in row.findChildren(Word)] or
                                     [self.fontMetrics().height() + 8]) + 12)
            self.fit(key, self.count(self.body(key)))

    def section(self, key: str, words: list) -> QWidget:
        row = SectionHeader()
        row.says, row.is_open = dict(self.SECTIONS)[key], key not in self.hidden
        row.clicked.connect(lambda k=key: self.toggle(k))
        hl = QHBoxLayout(row)
        hl.setContentsMargins(0, 10, 8, 2)
        hl.setSpacing(4)
        row.setMinimumHeight(Word("play", "").sizeHint().height() + 12)     # with words or without
        arrow = QLabel("")
        arrow.setObjectName("section-arrow")
        lab = QLabel(dict(self.SECTIONS)[key])
        lab.setObjectName("section-title")
        count = QLabel("")
        count.setObjectName("page-header")              # muted: how much is folded away
        hl.addWidget(arrow)
        hl.addWidget(lab)
        hl.addWidget(count)
        for action, label in words:
            w = Word(label, action)
            w.clicked.connect(lambda _=False, a=action: self.action_requested.emit(a))
            hl.addWidget(w)
        hl.addStretch(1)
        self.heads[key] = (row, arrow, count)
        self.show_arrow(key)
        return row

    def body(self, key: str):
        return {"lately": self.lately, "mixes": self.mixes, "recent": self.table, "top": self.top_table, "releases": self.releases}[key]

    def show_arrow(self, key: str) -> None:
        """The arrow points down while open, right while folded (as the
        playlist folders do); folded, the count of what is inside shows."""
        _row, arrow, count = self.heads[key]
        folded = key in self.hidden
        arrow.setText("▸" if folded else "▾")
        n = self.count(self.body(key)) if hasattr(self, "releases") else 0
        unit = {"releases": "releases", "lately": "lists", "mixes": "mixes"}.get(key, "songs")
        count.setText(f"{n} {unit}" if folded and n else "")
        count.setVisible(bool(count.text()))            # an empty one would still push the words away

    def toggle(self, key: str) -> None:
        """Fold a section away, or open it, with a short slide."""
        self.set_folded(key, key not in self.hidden)

    def set_folded(self, key: str, fold: bool, animate: bool = True) -> None:
        if fold == (key in self.hidden):
            return
        (self.hidden.add if fold else self.hidden.discard)(key)
        self.show_arrow(key)
        if key in self.heads:
            self.heads[key][0].is_open = not fold
            state_said(self.heads[key][0], "expanded")
        self.folded.emit(key, fold)
        w = self.body(key)
        full = self.full_h.get(key, 0)
        old = self.anims.pop(key, None)
        if old is not None:
            old.stop()
        if not self.count(w) or not full:
            w.setVisible(not fold and bool(self.count(w)))
            return
        if fold and w.hasFocus():
            self.focus_main()                   # the keys go to the next open section
        if not animate or reduced_motion():
            w.setFixedHeight(full)
            w.setVisible(not fold)
            return
        start = w.height() if w.isVisible() else 0
        w.setFixedHeight(start)
        w.setVisible(True)
        anim = QVariantAnimation(self)
        anim.setDuration(self.FOLD_MS)
        anim.setStartValue(start)
        anim.setEndValue(0 if fold else full)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v, w=w: w.setFixedHeight(int(v)))
        anim.finished.connect(lambda k=key: self.slide_done(k))
        self.anims[key] = anim
        anim.start()

    def slide_done(self, key: str) -> None:
        """The end of a fold or open: the section at the height its rows need
        now (a reload during the slide may have changed it)."""
        self.anims.pop(key, None)
        w = self.body(key)
        w.setFixedHeight(self.full_h.get(key, w.height()))
        w.setVisible(key not in self.hidden and bool(self.count(w)))

    def fit(self, key: str, rows: int) -> None:
        """The height a section's rows need; folded, it stays hidden."""
        w = self.body(key)
        full = rows_height(w)
        self.full_h[key] = full
        anim = self.anims.get(key)
        if anim is not None:
            if key not in self.hidden:
                anim.setEndValue(full)          # opening: it slides to the new height
        else:
            w.setFixedHeight(full)
            w.setVisible(bool(rows) and key not in self.hidden)
        self.show_arrow(key)

    def cursor_place(self):
        """(section, row, what is on it) of the cursor, to put it back after a reload."""
        for key, _ in self.SECTIONS:
            w = self.body(key)
            if w.hasFocus():
                row = self.row_of(w)
                if isinstance(w, TrackTable):
                    x = w.track_model.track_at(row)
                    return key, row, (x or {}).get("uri")
                it = w.item(row) if row >= 0 else None
                return key, row, ((it.data(Qt.ItemDataRole.UserRole) or {}).get("id") if it else None)
        return None

    def put_cursor_back(self, place) -> None:
        key, row, what = place
        w = self.body(key)
        if key in self.hidden or not self.count(w):
            return
        if isinstance(w, TrackTable):
            rows = [w.track_model.track_at(r) for r in range(w.track_model.rowCount())]
            found = next((r for r, x in enumerate(rows) if x.get("uri") == what), None)
        else:
            found = next((r for r in range(w.count())
                          if (w.item(r).data(Qt.ItemDataRole.UserRole) or {}).get("id") == what), None)
        self.set_row(w, found if found is not None else min(row, self.count(w) - 1))
        w.setFocus()

    def show_mixes(self, items: list) -> None:
        """[{"id", "name", "about", "tracks"}]; none: the section is not there."""
        self.mixes.covers = self.covers
        if items != self.mix_items:
            self.mix_items = list(items)
            self.mixes.clear()
            for m in items:
                self.mixes.addItem(list_item((m["name"], m["about"], ""), m))
        self.fit("mixes", len(items))
        self.heads["mixes"][0].setVisible(bool(items))

    def show_home(self, recent: list, notes: list, most: list, most_notes: list, releases: list, lately: list = ()) -> None:
        """lately: [(name, quiet words, kind, what it is)]."""
        place = self.cursor_place()             # Home loads again on each song change: the cursor stays
        n = self.RECENT_ROWS
        put_rows(self.model, recent[:n], notes[:n], "played")
        put_rows(self.top_model, most, most_notes, "plays")
        self.lately.covers = self.releases.covers = self.covers
        if releases != self.release_items:
            self.release_items = list(releases)
            self.releases.clear()
            for a in self.release_items:
                self.releases.addItem(list_item(album_parts(a), a))
        if list(lately) != self.lately_items:
            self.lately_items = list(lately)
            self.lately.clear()
            for name, quiet, kind, x in self.lately_items:
                self.lately.addItem(list_item((name, quiet, ""), {**x, "opens": kind}))
        self.fit("lately", len(self.lately_items))
        self.share_columns()
        self.fit("recent", min(n, len(recent)))
        self.fit("top", len(most))
        self.fit("releases", len(releases))
        for key, there in (("lately", self.lately_items), ("recent", recent), ("top", most), ("releases", releases)):
            self.heads[key][0].setVisible(bool(there))
        if place is not None:
            self.put_cursor_back(place)
        self.loaded = True
        self.show_head()
        if recent or most or releases:
            self.set_message("")
        else:
            self.say_empty("Nothing here yet: songs show up once they have played. Liked Songs, a playlist or Search "
                           "is a good place to start.")

    def load(self, client) -> None:
        self.client = client
        if not self.loaded:
            self.set_message("Loading...")
        self.fetch(self.path, self.populate, wait=True)

    def populate(self, result, error) -> None:      # replaced by the window (it adds the song playing now)
        pass

    def tables(self) -> list:
        return [self.table, self.top_table]

    def mouse_widgets(self) -> list:
        return [self.lately, self.mixes, self.table, self.top_table, self.releases]

    def parts(self) -> list:
        """The sections that have rows and are open, in order."""
        return [self.body(k) for k, _ in self.SECTIONS if self.count(self.body(k)) and k not in self.hidden]

    @staticmethod
    def count(w) -> int:
        return w.track_model.rowCount() if isinstance(w, TrackTable) else w.count()

    @staticmethod
    def row_of(w) -> int:
        return w.current_row() if isinstance(w, TrackTable) else w.currentRow()

    def set_row(self, w, row: int) -> None:
        if isinstance(w, TrackTable):
            w.select(row)
            r = w.visualRect(w.track_model.index(row, 1))
        else:
            w.setCurrentRow(row)
            r = w.visualItemRect(w.item(row))
        p = w.viewport().mapTo(self.scroll.widget(), r.center())
        above = self.heads[next(k for k, _ in self.SECTIONS if self.body(k) is w)][0].height() if isinstance(w, Shelf) else 0
        self.scroll.ensureVisible(p.x(), p.y(), 0, max(40, r.height() // 2 + 12 + above // 2))      # a card whole, with its names

    def main_widget(self):
        parts = self.parts()
        return parts[0] if parts else self.table

    def more_words(self) -> list:
        return super().more_words() + ([
            ("play the most played this month", lambda: self.action_requested.emit("play")),
            ("shuffle the most played this month", lambda: self.action_requested.emit("shuffle"))]
            if self.top_model.tracks else [])

    def land_on(self, kind: str, x: dict) -> None:
        self.landed = next((w for key, w in (("lately", self.lately), ("mixes", self.mixes), ("releases", self.releases))
                            if key not in self.hidden and land_in(w, x)), None)

    def focus_main(self) -> None:
        parts = self.parts()
        if not parts:
            self.setFocus()                     # everything folded: the page itself takes the keys
            return
        w, self.landed = (self.landed if self.landed in parts else parts[0]), None
        lit = w.selectionModel().hasSelection()     # asked first: the focus makes a row current without lighting it
        w.setFocus()
        if not lit or self.row_of(w) < 0:
            self.set_row(w, max(0, self.row_of(w)))

    def move(self, delta: int) -> bool:
        parts = self.parts()
        if not parts:
            return False
        cur = next((w for w in parts if w.hasFocus()), None)
        if cur is None:
            parts[0].setFocus()
            self.set_row(parts[0], 0)
            return True
        row, n = self.row_of(cur), self.count(cur)
        if (delta > 0 and row >= n - 1) or (delta < 0 and row <= 0):    # past the end of a section: the next one
            nxt = parts[(parts.index(cur) + (1 if delta > 0 else -1)) % len(parts)]
            nxt.setFocus()
            self.set_row(nxt, 0 if delta > 0 else self.count(nxt) - 1)
            return True
        self.set_row(cur, row + delta)
        return True

    def selected(self):
        for t in self.tables():
            if t.hasFocus():
                x = t.current_track()
                return ("track", x) if x else (None, None)
        if self.releases.hasFocus():
            it = self.releases.currentItem()
            x = it.data(Qt.ItemDataRole.UserRole) if it else None
            return ("album", x) if x else (None, None)
        if self.mixes.hasFocus():
            it = self.mixes.currentItem()
            return ("mix", it.data(Qt.ItemDataRole.UserRole)) if it else (None, None)
        if self.lately.hasFocus():
            it = self.lately.currentItem()
            x = it.data(Qt.ItemDataRole.UserRole) if it else None
            return (x["opens"], x) if x else (None, None)
        return None, None

    def open_current(self):
        for t in self.tables():
            if t.hasFocus():
                x = t.current_track()
                if not x:
                    return None
                return ("play", play_from(t.track_model.tracks, x), x)
        kind, x = self.selected()
        if kind == "liked":
            return ("page", "liked")
        return ("open", kind, x) if kind in ("album", "playlist", "mix") else None

    def play_all(self, shuffle: bool):
        return play_all_of(self.top_model.tracks, None, shuffle)

    def refresh_marks(self, playing_uri, liked_ids, paused: bool = False) -> None:
        self.model.set_marks(playing_uri, liked_ids, paused)
        self.top_model.set_marks(playing_uri, liked_ids, paused)


class ArtistPage(KeptPage, Page):
    """The artist's songs (from search: Spotify gives this app no top
    tracks), the first few or all of them, or only those you like; then the
    releases. The page scrolls as one; up and down cross between the two."""
    kind = "artist"
    HEAD = True
    FEW = 5

    def __init__(self, artist: dict, parent=None):
        super().__init__(artist.get("name") or "Artist", parent)
        self.broken = {}                    # the half that did not load: its error
        self.artist = artist
        self.path = f"/api/artist/{artist['id']}"
        self.answered = False
        self.tracks = []                    # what Spotify's search gave
        self.liked = []                     # this artist's songs among Liked Songs (the window looks them up)
        self.find_liked = lambda artist: []
        self.shows = "few"                  # "few" | "all" | "liked"
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 12)
        col.setSpacing(0)
        self.songs_row = QWidget()
        hl = QHBoxLayout(self.songs_row)
        hl.setContentsMargins(12, 6, 8, 2)
        hl.setSpacing(4)
        self.songs_label = QLabel("Songs")
        self.songs_label.setObjectName("section-title")
        hl.addWidget(self.songs_label)
        self.which_words = {}
        for key in ("few", "all", "liked"):
            w = Word(key, key)
            w.clicked.connect(lambda _=False, k=key: self.show_songs(k))
            hl.addWidget(w)
            self.which_words[key] = w
        hl.addStretch(1)
        self.model = TrackModel(self)
        self.table = compact(TrackTable(self.model))
        self.table.setAccessibleName("songs")
        self.table.hide_same = True
        self.releases_label = QLabel("Releases")
        self.releases_label.setTextFormat(Qt.TextFormat.PlainText)
        self.releases_label.setObjectName("section-title")
        self.releases_label.setContentsMargins(12, 12, 8, 2)
        self.releases_label.setWordWrap(True)
        self.releases = compact(QListWidget())
        self.releases.setAccessibleName("releases")
        self.releases.setItemDelegate(RowDelegate(self.releases, like=self.table))
        self.releases.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.releases.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.releases.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for w in (self.songs_row, self.table, self.releases_label, self.releases):
            col.addWidget(w)
            w.hide()                        # shown with what they hold: no empty boxes while loading
        col.addStretch(1)
        self.scroll.setWidget(body)
        self.layout_.addWidget(self.scroll, 1)
        self.albums = []
        self.albums_total = 0
        self.albums_limited = None
        self.loading_more = False
        self.set_header("artist")

    def main_widget(self):
        return self.table if self.model.rowCount() else self.releases

    def play_all(self, shuffle: bool):
        return play_all_of(self.liked if self.shows == "liked" else self.tracks, None, shuffle)

    def mouse_widgets(self) -> list:
        return [self.table, self.releases]

    def load(self, client) -> None:
        self.client = client
        if not self.loaded:
            self.set_message("Loading...")
        self.ask_kept()
        self.show_cover(self.artist.get("image"), [])
        for part in ("songs", "releases"):              # each shows as soon as it is here
            self.fetch(f"{self.path}?part={part}", lambda r, e, part=part: self.populate(r, e, asked=part), wait=True)

    def populate(self, result, error, kept: bool = False, asked: str = None) -> None:
        if not kept:
            self.answered = True
        if error is not None:
            if asked is not None:               # remembered whichever half comes first: the other one hid it
                self.broken[asked] = error
            if self.loaded and self.broken:
                self.say_broken()
            else:
                self.failed("This artist did not load.", error)
            return
        self.artist = result.get("artist") or self.artist
        self.retitle(self.artist.get("name"))
        self.broken.pop(asked, None)
        part = result.get("part")               # half an answer: "songs" or "releases" (an older player: all of it)
        self.liked = self.find_liked(self.artist)
        if part != "releases":
            self.tracks = result.get("tracks") or []
            self.show_songs(self.shows if self.shows != "liked" or self.liked else "few")
        if part != "songs":
            albums = result.get("albums") or []
            more_shown = len(self.albums) > len(albums) and self.albums[:len(albums)] == albums
            if not more_shown:                  # pages loaded by "more" stay when the first page is unchanged
                self.albums = albums
            self.albums_total = result.get("albums_total") or len(self.albums)
            self.albums_limited = result.get("albums_limited")
            self.rebuild_releases(self.releases.currentRow() if self.releases.currentRow() >= 0 else None)
        genres = ", ".join(self.artist.get("genres") or [])
        self.set_header("artist" + (f": {genres}" if genres else ""))
        self.set_actions([("play", "play"), ("shuffle", "shuffle")] if self.tracks else [])
        self.show_cover(self.artist.get("image"), self.tracks)
        self.loaded = True
        self.halves = getattr(self, "halves", set()) | ({part} if part else {"songs", "releases"})
        self.set_message("" if self.tracks or self.albums or self.albums_limited else "Loading..." if len(self.halves) < 2
                         else "Spotify has nothing to show for this artist.")
        self.say_broken()

    def say_broken(self) -> None:
        for part, error in self.broken.items():
            self.failed({"songs": "The songs did not load.", "releases": "The releases did not load."}.get(
                part, "This artist did not load."), error)

    landed = None

    def land_on(self, kind: str, x: dict) -> None:
        self.landed = land_in(self.releases, x) if kind == "album" else None

    def focus_main(self) -> None:
        w, self.landed = self.landed, None
        if w is None:
            super().focus_main()
            return
        self.table.clearSelection()
        w.setFocus()
        w.scrollToItem(w.currentItem())

    def more_words(self) -> list:
        names = {"few": "a few songs", "all": f"the {len(self.tracks)} songs Spotify's search gives", "liked": f"the {len(self.liked)} you like"}
        return super().more_words() + [(f"Show {names[k]}", w.click) for k, w in self.which_words.items()
                                       if not w.isHidden() and k != self.shows]

    def show_songs(self, which: str) -> None:
        """A few, all of them, or the liked ones; the word of what shows is lit."""
        self.shows = which
        tracks = self.liked if which == "liked" else self.tracks if which == "all" else self.tracks[:self.FEW]
        place = self.table.place() if self.model.tracks else None
        if tracks != self.model.tracks:
            self.model.set_tracks(tracks)
            if place is not None:
                self.table.put_place(place)
        self.table.setFixedHeight(rows_height(self.table))
        self.table.setVisible(bool(tracks))
        self.songs_row.setVisible(bool(self.tracks or self.liked))
        few, every, liked = (self.which_words[k] for k in ("few", "all", "liked"))
        few.setText("a few")
        every.setText(f"more ({len(self.tracks)})")     # what a search gives: never all an artist has made
        liked.setText(f"liked by you ({len(self.liked)})")
        for w in (few, every):
            w.setVisible(len(self.tracks) > self.FEW)
        liked.setVisible(bool(self.liked))
        for key, w in self.which_words.items():
            w.set_on(key == which and (key == "liked" or len(self.tracks) > self.FEW))

    def rebuild_releases(self, keep_row: int = None) -> None:
        """The releases list from self.albums, with a "more releases" row at
        the end while Spotify has more than the page shows."""
        self.releases.clear()
        for a in self.albums:
            self.releases.addItem(list_item(album_parts(a, by=False), a))
        if self.albums_limited:
            until = time.strftime("%H:%M", time.localtime(time.time() + self.albums_limited))
            self.releases_label.setText(f"Releases: Spotify asks this app to wait with this list until {until}")
        else:
            self.releases_label.setText(f"Releases  {self.albums_total}")
        if len(self.albums) < self.albums_total and not self.albums_limited:
            left = self.albums_total - len(self.albums)
            text = "loading..." if self.loading_more else f"more releases ({left} more)..."
            self.releases.addItem(list_item((text, "", "", "quiet"), {"more": True}))
        self.releases_label.setVisible(bool(self.albums) or bool(self.albums_limited))
        self.releases.setVisible(bool(self.releases.count()))
        self.releases.setFixedHeight(rows_height(self.releases))
        if keep_row is not None and self.releases.count():
            self.releases.setCurrentRow(min(keep_row, self.releases.count() - 1))

    def refit(self) -> None:
        self.table.setFixedHeight(rows_height(self.table))
        self.releases.setFixedHeight(rows_height(self.releases))

    def load_more(self) -> None:
        """The next page of releases (GET /api/artist/<id>?offset=)."""
        if self.loading_more or len(self.albums) >= self.albums_total:
            return
        self.loading_more = True
        self.rebuild_releases(self.releases.currentRow())
        offset = len(self.albums)
        self.fetch(f"{self.path}?offset={offset}", lambda r, e, offset=offset: self.got_more(offset, r, e))

    def got_more(self, offset: int, result, error) -> None:
        self.loading_more = False
        if error is not None or offset != len(self.albums):
            self.rebuild_releases(self.releases.currentRow())
            if error is not None:
                self.releases_label.setText(f"Releases: no more could be read. {error}")
            return
        self.albums = self.albums + (result.get("albums") or [])
        self.albums_total = result.get("albums_total") or self.albums_total
        self.albums_limited = result.get("albums_limited")
        self.rebuild_releases(offset)           # the cursor on the first new release

    def refresh_marks(self, playing_uri, liked_ids, paused: bool = False) -> None:
        self.model.set_marks(playing_uri, liked_ids, paused)

    def show_row(self, view, row: int) -> None:
        """The cursor's row in the page's view (the page scrolls, not the list)."""
        r = view.visualRect(self.model.index(row, 1)) if view is self.table else view.visualItemRect(view.item(row))
        p = view.viewport().mapTo(self.scroll.widget(), r.center())
        self.scroll.ensureVisible(p.x(), p.y(), 0, 40)

    def move(self, delta: int) -> bool:
        n, m = self.model.rowCount(), self.releases.count()
        if not n + m:
            return False
        if self.table.hasFocus():
            at = max(0, self.table.current_row()) if self.table.current_row() >= 0 else -1
        elif self.releases.hasFocus():
            at = n + max(0, self.releases.currentRow())
        else:
            at = -1 if delta > 0 else 0
        at = (at + delta) % (n + m)
        if at < n:
            self.table.setFocus()
            self.table.select(at)
            self.show_row(self.table, at)
        else:
            self.releases.setFocus()
            self.releases.setCurrentRow(at - n)
            self.show_row(self.releases, at - n)
        return True

    def selected(self):
        if self.table.hasFocus():
            t = self.table.current_track()
            return ("track", t) if t else (None, None)
        it = self.releases.currentItem()
        d = it.data(Qt.ItemDataRole.UserRole) if it else None
        return ("album", d) if d and d.get("id") else (None, None)

    def on_more(self) -> bool:
        it = self.releases.currentItem()
        return it is not None and self.releases.hasFocus() and bool((it.data(Qt.ItemDataRole.UserRole) or {}).get("more"))

    def page_item(self):
        return "artist", self.artist

    def open_current(self):
        kind, x = self.selected()
        if kind == "track":
            return ("play", play_from(self.liked if self.shows == "liked" else self.tracks, x), x)
        if kind == "album":
            return ("open", "album", x)
        it = self.releases.currentItem()
        if it is not None and (it.data(Qt.ItemDataRole.UserRole) or {}).get("more"):
            self.load_more()
        return None


class DropOnRows:
    """For the lists of playlists: songs dropped on a playlist's row go into
    it. The row under the hand is lit; one that cannot take them is not."""

    def setup_drops(self) -> None:
        self.setAcceptDrops(True)
        self.drop_on = None                     # the rectangle of the row under the hand
        self.roll = drag.EdgeRoll(self)

    def playlist_at(self, pos):
        """(playlist, its row's rectangle) that takes songs here, or (None, None)."""
        raise NotImplementedError

    def set_drop_on(self, rect) -> None:
        if rect != self.drop_on:
            self.drop_on = rect
            self.viewport().update()

    def dragEnterEvent(self, event) -> None:
        event.setAccepted(event.mimeData().hasFormat(drag.MIME))

    def dragMoveEvent(self, event) -> None:
        if not event.mimeData().hasFormat(drag.MIME):
            event.ignore()
            return
        pos = event.position().toPoint()
        self.roll.at(pos.y())
        p, rect = self.playlist_at(pos)
        self.set_drop_on(rect)
        if p is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.set_drop_on(None)
        self.roll.stop()

    def dropEvent(self, event) -> None:
        p, _rect = self.playlist_at(event.position().toPoint())
        found = drag.read(event.mimeData())
        self.dragLeaveEvent(event)
        if p is not None and found and found[0]:
            event.acceptProposedAction()
            self.songs_dropped.emit(found[0], p)

    def paint_drop(self) -> None:
        if self.drop_on is not None:
            painter = QPainter(self.viewport())
            painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Accent), 1))
            painter.drawRect(self.drop_on.adjusted(1, 0, -2, -1))
            painter.end()


def takes_songs(p) -> bool:
    return bool(p and p.get("id") and (p.get("own") or p.get("collaborative")))


class PlaylistTree(DropOnRows, QTreeWidget):
    songs_dropped = Signal(list, dict)          # (tracks, the playlist they were let go on)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_drops()

    def playlist_at(self, pos):
        it = self.itemAt(pos)
        p = it.data(0, Qt.ItemDataRole.UserRole) if it is not None else None
        return (p, self.visualItemRect(it)) if takes_songs(p) else (None, None)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        self.paint_drop()

    def drawRow(self, painter, option, index) -> None:      # noqa: N802  (Qt's name)
        super().drawRow(painter, option, index)
        paint_cursor_bar(self, painter, option, index)


class PlaylistsPage(Ordered, Page):
    """Your playlists in a tree, with the local folders (config "folders")."""
    orders = ("name", "owner", "songs")
    sort_changed = Signal(str, object, bool)
    kind = "playlist"
    HEAD = True
    LOGIN_NEEDED = True
    changed = Signal()                      # the playlists were read (the sidebar shows them too)

    def __init__(self, folders: dict, parent=None):
        super().__init__("Playlists", parent)
        self.folders = folders
        self.closed = set()                 # the folders closed by hand: they stay closed over a reload
        self.playing_from = None            # the uri of the playlist that plays now: its name is lit
        self.tree = PlaylistTree()
        self.tree.setAccessibleName("playlists")
        self.tree.setItemDelegate(RowDelegate(self.tree))
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.itemCollapsed.connect(lambda it: self.note_folder(it, True))
        self.tree.itemExpanded.connect(lambda it: self.note_folder(it, False))
        self.tree.setHeaderHidden(True)
        self.tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.tree.setRootIsDecorated(True)
        self.layout_.addWidget(self.tree, 1)
        self.playlists = []
        self.filter.show()

    def main_widget(self):
        return self.tree

    def can_filter(self) -> bool:
        return True

    def note_folder(self, item, closed: bool) -> None:
        d = item.data(0, Qt.ItemDataRole.UserRole) or {}
        if "folder" in d and not self.filtering():
            (self.closed.add if closed else self.closed.discard)(d["folder"])

    def apply_filter(self, text: str) -> None:
        """Only the playlists whose name has the words, their folders open."""
        words = fold(text).split()
        for i in range(self.tree.topLevelItemCount()):
            node = self.tree.topLevelItem(i)
            d = node.data(0, Qt.ItemDataRole.UserRole) or {}
            if "folder" in d:
                shown = 0
                for j in range(node.childCount()):
                    child = node.child(j)
                    hide = bool(words) and not matches(words, fold(child.text(0)))
                    child.setHidden(hide)
                    shown += not hide
                node.setHidden(bool(words) and not shown)
                node.setExpanded(bool(shown) if words else d["folder"] not in self.closed)
            else:
                node.setHidden(bool(words) and not matches(words, fold(node.text(0))))
        found = self.visible_playlists()
        cur = self.tree.currentItem()
        if cur is None or cur.isHidden() or (words and self.current() is None):
            if found:
                self.tree.setCurrentItem(found[0])
        if words and not found and self.playlists:
            self.set_message(f'No playlist matches "{text.strip()}".', [("clear", self.clear_filter)])
        elif self.playlists:
            self.set_message("")

    def visible_playlists(self) -> list:
        out = []
        for i in range(self.tree.topLevelItemCount()):
            node = self.tree.topLevelItem(i)
            for item in [node] + [node.child(j) for j in range(node.childCount())]:
                d = item.data(0, Qt.ItemDataRole.UserRole) or {}
                if "id" in d and not item.isHidden() and not (item.parent() and item.parent().isHidden()):
                    out.append(item)
        return out

    def load(self, client) -> None:
        self.client = client
        if not self.loaded:
            self.set_message("Loading...")
        self.fetch("/api/library/playlists", self.populate, wait=True)

    def populate(self, result, error) -> None:
        if error is not None:
            self.failed("Your playlists did not load.", error)
            return
        playlists = [p for p in (result.get("items") or []) if isinstance(p, dict)]
        same = self.loaded and playlists == self.playlists
        self.playlists = playlists
        self.loaded = True
        if not same:
            self.rebuild()
        self.filter.setVisible(bool(playlists))
        reading = "" if playlists else self.library_words(result)
        if playlists or reading:
            self.set_message("" if playlists else reading)
        else:
            self.say_empty("No playlists yet.", [("make one", lambda: self.action_requested.emit("new_playlist"))])
        self.set_header(f"{len(playlists)} playlists" if len(playlists) != 1 else "1 playlist")
        self.show_actions()
        self.changed.emit()

    def show_actions(self) -> None:
        self.set_actions([("new_playlist", "new playlist")] * bool(self.playlists)
                         + (self.order_action() if len(self.playlists) > 1 else []))

    def in_folders(self, folders: dict, ordered: list) -> dict:
        """The folders with their playlists in the chosen order (none chosen: as they were put in)."""
        if self.order is None:
            return {name: ids[::-1] for name, ids in folders.items()} if self.order_reverse else folders
        place = {p["id"]: i for i, p in enumerate(ordered)}
        return {name: sorted(ids, key=lambda i: place.get(i, len(place))) for name, ids in folders.items()}

    def reorder(self) -> None:
        self.rebuild()
        self.tree.scrollToItem(self.tree.currentItem() or self.tree.topLevelItem(0))
        self.show_actions()

    def set_playing_from(self, uri) -> None:
        """The playlist that plays now: its name takes the accent."""
        if uri != self.playing_from:
            touched = {uri, self.playing_from}
            self.playing_from = uri
            for i in range(self.tree.topLevelItemCount()):
                node = self.tree.topLevelItem(i)
                for item in [node] + [node.child(j) for j in range(node.childCount())]:
                    d = item.data(0, Qt.ItemDataRole.UserRole) or {}
                    if d.get("uri") in touched:
                        item.setData(0, RowDelegate.PARTS, self.words(d))
                        item.setData(0, Qt.ItemDataRole.AccessibleTextRole, self.said(self.words(d)))

    @staticmethod
    def said(parts: tuple) -> str:
        return ", ".join(x for x in (*parts[:3], "playing" if parts[3] else "") if x)

    def item_for(self, p: dict) -> QTreeWidgetItem:
        parts = self.words(p)
        it = QTreeWidgetItem(["   ".join(x for x in parts[:3] if x)])
        it.setData(0, Qt.ItemDataRole.UserRole, p)
        it.setData(0, RowDelegate.PARTS, parts)
        it.setData(0, Qt.ItemDataRole.AccessibleTextRole, self.said(parts))
        return it

    def rebuild(self) -> None:
        current, scroll = self.current(), self.tree.verticalScrollBar().value()
        before = shown_items(self.tree)
        row = before.index(self.tree.currentItem()) if self.tree.currentItem() in before else -1
        self.tree.blockSignals(True)
        self.tree.clear()
        ordered = self.in_order(self.playlists)
        folders = self.in_folders(self.folders, ordered)
        by_id = {p["id"]: p for p in ordered}
        filed = set()
        for name in sorted(self.folders, key=str.lower):
            members = [by_id[i] for i in folders[name] if i in by_id]
            node = QTreeWidgetItem([f"{name}   {len(members)} playlists"])
            node.setData(0, Qt.ItemDataRole.UserRole, {"folder": name})
            node.setData(0, RowDelegate.PARTS, (name, "folder", f"{len(members)} playlists" if len(members) != 1
                                                else "1 playlist", ""))
            self.tree.addTopLevelItem(node)
            for p in members:
                node.addChild(self.item_for(p))
                filed.add(p["id"])
            node.setExpanded(name not in self.closed)
        for p in ordered:
            if p["id"] not in filed:
                self.tree.addTopLevelItem(self.item_for(p))
        self.tree.setRootIsDecorated(bool(filed) or bool(self.folders))
        if current:
            self.select_playlist(current.get("id"))
        if row >= 0 and self.current() is None and shown_items(self.tree):      # it is gone: the one in its place
            rows = shown_items(self.tree)
            self.tree.setCurrentItem(rows[min(row, len(rows) - 1)])
        self.tree.blockSignals(False)
        if self.filtering():
            self.apply_filter(self.filter.text())
        self.tree.verticalScrollBar().setValue(scroll)

    def words(self, p: dict) -> tuple:
        n = p.get("total")
        who = "" if p.get("own") else f"by {p.get('owner_name', '')}"
        return (p.get("name") or "", who, "" if n is None else "1 song" if n == 1 else f"{n} songs",
                "accent" if p.get("uri") and p.get("uri") == self.playing_from else "")

    def land_on(self, kind: str, x: dict) -> None:
        if kind == "playlist":
            for i in range(self.tree.topLevelItemCount()):
                folder = self.tree.topLevelItem(i)
                inside = [(folder.child(j).data(0, Qt.ItemDataRole.UserRole) or {}).get("id")
                          for j in range(folder.childCount())]
                if x.get("id") in inside and not folder.isExpanded():
                    self.tree.setCurrentItem(folder)    # it is in a folder the user closed
                    return
            self.select_playlist(x.get("id"))

    def select_playlist(self, pid) -> None:
        for i in range(self.tree.topLevelItemCount()):
            node = self.tree.topLevelItem(i)
            for item in [node] + [node.child(j) for j in range(node.childCount())]:
                d = item.data(0, Qt.ItemDataRole.UserRole) or {}
                if d.get("id") == pid:
                    self.tree.setCurrentItem(item)
                    return

    def current(self):
        it = self.tree.currentItem()
        d = it.data(0, Qt.ItemDataRole.UserRole) if it is not None and not it.isHidden() else None
        return d if d and "id" in d else None

    def current_folder(self):
        it = self.tree.currentItem()
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        return d.get("folder") if d and "folder" in d else None

    def selected(self):
        p = self.current()
        if p:
            return "playlist", p
        folder = self.current_folder()
        return ("folder", {"name": folder}) if folder else (None, None)

    def open_current(self):
        p = self.current()
        if p:
            return ("open", "playlist", p)
        it = self.tree.currentItem()
        if it is not None:
            it.setExpanded(not it.isExpanded())
        return None
