"""The main window: the sidebar of pages on the left, the page (with pages
opened from it stacked on top: a playlist, an album, an artist), the
now-playing bar along the bottom with the device band under it, the hint
line; every key of the keymap handled here (the one-handed scheme), the
item and app menus as menus.

Where you are is a place: the sidebar's page plus the trail of pages opened
from it. Every move (a page from the sidebar, an item opened, a name
clicked) is a new place in the history; back and forward walk it (the
words in the navigation row, the mouse's back and forward buttons, the app
menu, the back key inside an opened page). Pages opened from a place are
kept for a while (PAGE_CACHE), so going back and forward shows them at
once without asking Spotify again.

What is pressed shows at once (shown.Shown holds it against older reports);
what is changed in the library or the queue shows at once too, and can be
undone (edits.Edits, undo.Changes). The menus are in menus.Menus; the finder
(palette.Finder) offers the same commands and everything in the library.
"""

import json
import logging
import sys
import time
from collections import OrderedDict, deque
from urllib.parse import quote

from PySide6.QtCore import QEventLoop, QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, QSize, Qt, QTimer
from PySide6.QtGui import (QAction, QColor, QCursor, QFont, QGuiApplication, QIcon, QPainter, QPalette, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QAbstractScrollArea, QApplication, QBoxLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMainWindow, QSizePolicy, QSplitter, QStackedWidget, QToolButton, QToolTip, QTreeWidget, QVBoxLayout,
                               QWidget)

from .. import config, errors, launch
from . import bare, drag, frame, keys as keymod, motion, theme as thememod
from .client import DaemonClient
from .covers import Covers
from .dialogs import AskCard, ChoiceCard, CreditsCard, KeysDialog, MessagesCard, QuestionCard, SetupDialog, ThemePicker
from .edits import Edits
from .head import Elided, larger
from .lyrics import CoverLyrics
from .menus import Menus
from .palette import AddToPlaylist, Entry, Finder, Index, palette_css, plain
from .nowplaying import REPEAT_NEXT, ClickLabel, Heart, NowPlaying, Word, like_state, repolish
from .settings import SettingsPage
from .panes import LAYOUTS, Board, Week
from .spoken import WORDS, ShowPage, show_parts
from .shown import HOLD_S, SONG_COMMANDS, SONG_S, Shown
from .speech import say
from .side import Library, SidePlaylists
from .undo import Changes
from .edits import NOT_IN_LISTS
from .pages import (is_spoken, PLAY_MAX, MixPage, play_all_of, AlbumPage, ArtistPage, HomePage, ListPage, Page, PlaylistPage, PlaylistsPage, QueuePage, RowDelegate, SearchPage,
                    TrackListPage, TrackTable, ago, album_parts, album_with_id, artist_names, liked_as, play_from, shown_items,
                    shown_rows)
from .zoom import Zoom

log = logging.getLogger(__name__)

PAGES = [("home", "Home"), ("liked", "Liked Songs"), ("playlists", "Playlists"), ("albums", "Albums"),
         ("artists", "Artists"), ("podcasts", "Podcasts"), ("audiobooks", "Audiobooks"), ("history", "History"), ("search", "Search"), ("top", "Top"),
         ("queue", "Queue"), ("devices", "Devices"), ("settings", "Settings")]
EXTRAS = {"podcasts": "with_podcasts", "audiobooks": "with_audiobooks"}     # pages the user can switch off
DAEMON_SETTINGS = {"start_with_windows", "media_keys", "notify_song_change", "browser"}      # applied by the background player
HINTS = (("toggle_play", "play or pause"), ("prev_track", "previous"), ("next_track", "next"), ("item_menu", "item menu"),
         ("app_menu", "app menu"), ("search", "search"), ("lyrics_view", "lyrics"), ("show_keys", "all keys"),
         ("toggle_hints", "hide"))
REFRESHING = {"history", "home", "top", "queue", "devices"}        # reloaded every time they are shown
HELD_KEYS = {"up", "down", "seek_back", "seek_forward", "volume_up", "volume_down"}     # a held key repeats only these
BURST_MS = 300                  # quick presses of next: this long after the last one, one jump to where they end
NOTE_S, ERROR_S, UNDO_S = 4, 9, 9      # how long the band says something: a word, trouble, a change with its undo
LYRICS_QUIET_MS = 300           # the lyrics are said to be looked for only when they take longer than this
LYRICS_RETRY_S = 60             # a lookup that failed is tried again after this
SIDE_WIDTH, SIDE_MIN = 190, 120
PAGE_MIN = 340                  # the list keeps at least this much beside the panels
SEARCHES_KEPT = 8
FINDS_KEPT = 40
SEEK_MS = 5000
FADE_IN_MS, FADE_OUT_MS = 180, 130     # the window's own open and close (Windows' do not play when cloaked)
LYRICS_LEAD_MS = 60             # a line is lit this much early: its fade-in is about this long
LYRICS_STEP_MS = 250
# (key, name, what it shows): the sidebar or the page names in a row, the lyrics panel, the big cover in it
LAYOUT_PARTS = {"panes": ("boxes", "bigcover", "wide"), "stage": ("sidebar", "lyrics", "bigcover", "wide"), "framed": ("sidebar", "lyrics"), "desktop": ("sidebar", "lyrics", "bigcover"),
                "classic": ("sidebar",), "tabs": ("tabs",)}
BOXES_SAID = "This layout has boxes: a click on a box's title shows, moves or removes it"
_KEY_PRESS, _FOCUS_IN, _FOCUS_OUT = QEvent.Type.KeyPress, QEvent.Type.FocusIn, QEvent.Type.FocusOut
_MOUSE_PRESS, _WHEEL = QEvent.Type.MouseButtonPress, QEvent.Type.Wheel
_MOUSE_DOUBLE = QEvent.Type.MouseButtonDblClick
LAST_PAGE_SAVE_MS = 1500        # the sidebar's page is saved once the cursor has rested, not per step
MINI_SIZE = (560, 132)
HISTORY_MAX = 60                # places remembered for back and forward
PAGE_CACHE = 12                 # opened pages kept alive (hidden) for back and forward
MIN_SIZE = (640, 400)           # the window cannot go below this (Qt clamps a resize to it)
MINI_MIN = (320, 56)            # the mini-player's smallest form: one row of words
# The F1 list: (action or None for a heading, what it does)
NEEDS_PLAYER = 6        # the background player's API_LEVEL (daemon.py) this window's changes need

KEY_HELP = [
    (None, "Hot keys"),
    ("up", "move up"), ("down", "move down"), ("back", "back; closes menus, ends a selection"),
    ("open", "open, or play the selected song"), ("toggle_play", "play or pause"),
    ("prev_track", "previous song"), ("next_track", "next song"),
    ("item_menu", "item menu: all about the selected row"),
    ("app_menu", "app menu; pressed twice: find or do anything"), ("search", "search"),
    ("like_playing", "like or unlike the playing song"), ("lyrics_view", "all lyrics of the playing song"),
    ("mini_player", "the mini-player, and back"), ("toggle_video", "the video where the cover is"),
    ("show_keys", "this list"), ("toggle_hints", "hide or show the key hints"),
    ("seek_back", "5 s back"), ("seek_forward", "5 s ahead"), ("volume_up", "louder"), ("volume_down", "quieter"),
    ("quit", "quit (the music keeps playing)"),
    (None, "Find or do anything (the word find, or the app menu's key twice): type a song, a playlist or what you want."),
    (None, "Several songs: Ctrl or Shift and a click, or Select songs in the item menu. The item menu then acts on all "
           "of them, and they can be dragged into a playlist or the queue."),
    (None, "In the mini-player A and D or the arrows seek, W and S or up and down change the volume, F or / is "
           "shuffle, R or M repeat."),
    (None, "Tab leaves a text box for the list under it."),
    (None, "The mouse's back and forward buttons go through the pages; Ctrl and the wheel change the text size."),
]


def band_css(c, size: int) -> str:
    """The status band's own rules (theme.EXTRA_CSS)."""
    edge = thememod.text_edge(size)
    return f"""
    QWidget#band {{ background: {c.accent_fill}; }}
    QWidget#band[tone="error"] {{ background: {c.trouble}; }}
    QPushButton#band-undo[tone="error"] {{ background: {c.trouble}; color: {c.on_trouble}; }}
    QPushButton#band-undo[tone="error"]:hover {{ background: {c.on_trouble}; color: {c.trouble}; }}
    QListWidget#sidebar, QListWidget#side-playlists, QLabel#side-heading {{ border-right: none; }}
    QSplitter::handle {{ margin: 0; }}
    QWidget#navbar QPushButton#word, QWidget#side-row QPushButton#word {{ padding-left: 6px; padding-right: 6px; }}
    QLabel#side-heading {{ padding-top: {max(4, edge // 2)}px; }}
    QPushButton#band-undo {{ padding-top: 1px; }}
    QWidget#head-words QPushButton#word[first="true"] {{ padding-left: 0; text-align: left; }}
    """


for part in (band_css, palette_css):
    if part not in thememod.EXTRA_CSS:
        thememod.EXTRA_CSS.append(part)


def rect_of(g, **extra) -> dict:
    """A window's place as the settings keep it."""
    return {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height(), **extra}


def plain_clear_mark(box: QLineEdit, colour: str) -> None:
    """The mark that empties a box as a thin x in the quiet colour, not Qt's
    white disc."""
    action = box.findChild(QAction, "_q_qlineeditclearaction")
    if action is None:
        return
    button = next((b for b in box.findChildren(QToolButton)), None)
    if button is not None:
        side = max(24, box.fontMetrics().height() + 6)
        button.setMinimumSize(side, side)
        button.setIconSize(QSize(side - 6, side - 6))
        button.setAccessibleName("clear")
        button.setToolTip("clear")
    pix = QPixmap(48, 48)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(colour), 4))
    p.drawLine(15, 15, 33, 33)
    p.drawLine(33, 15, 15, 33)
    p.end()
    action.setIcon(QIcon(pix))


def lyric_index(synced: list, pos_ms: float) -> int:
    import bisect
    return bisect.bisect_right([t for t, _ in synced], pos_ms) - 1


class WordRow(QWidget):
    """Words side by side. In a panel too narrow for all of them some are
    left out, in the order of first_to_go; none is ever cut."""

    def __init__(self, name: str):
        super().__init__(objectName=name)
        self.words, self.wanted, self.first_to_go = {}, None, ()

    def show_only(self, keys) -> None:
        self.wanted = tuple(keys)
        self.fit()

    def fit(self) -> None:
        keys = [k for k in self.words if self.wanted is None or k in self.wanted]
        row = self.layout()
        m = row.contentsMargins()
        room = self.width() - m.left() - m.right()
        wide = {k: self.words[k].sizeHint().width() + row.spacing() for k in keys}
        for k in self.first_to_go:
            if sum(wide.values()) <= room:
                break
            wide.pop(k, None)
        for k, w in self.words.items():
            w.setVisible(k in wide)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit()


class MainWindow(Edits, Menus, QMainWindow):
    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.keymap = keymod.load_keymap()
        self.hand = "right"
        self.client = DaemonClient(int(cfg["port"]), self)
        self.covers = Covers(self.client, self)
        self.library = Library(self.client, self)
        self.changes = Changes(self.client, self)
        self.shown = Shown()                # what was pressed, held against older reports
        self.scroller = motion.SmoothScroll(self)
        self.scroller.scrolled.connect(lambda view: view.rows_moved() if isinstance(view, TrackTable) else None)
        self.state = None
        self.saved = {"tracks": set(), "albums": set(), "artists": set()}
        self.lyrics_cache = {}
        self.lyrics_loading = {}            # track id: when it was asked for
        self.cover_url = None
        self.cover_pixmap = None
        self.flash_until = 0.0
        self.flash_kind = "note"
        self.messages = deque(maxlen=50)    # what the band said, for "Messages" in the app menu
        self.band_do = None                 # what the word at the band's end does now
        self.source = None                  # the list a plain play came from: {"name", "root", "trail", "uris"}
        self.last_play = None               # (command, track, source) of the last play, for "try again"
        self.wanted = None                  # what was pressed while the player was still starting
        self.trouble = ""                   # why the last chosen song does not play, until something does
        self.burst_way = 0                  # how many of the quick presses went forward, less those back
        self.burst = None                   # the song quick presses of next have come to
        self.burst_timer = QTimer(self)
        self.burst_timer.setSingleShot(True)
        self.burst_timer.setInterval(BURST_MS)
        self.burst_timer.timeout.connect(self.end_burst)
        self.library_marks = None           # the daemon's change numbers the library was read at
        self.library_due = set()            # lists to read again once the changes under way are through
        self.focus_due = False
        self.lasting_said = ""              # the trouble in the band a screen reader has heard of
        self.lost_said = None               # what say_lost has said already
        self.reach = None                   # whether Spotify could be reached at the last report
        self.failed_command = None          # (name, argument) of what the trouble on screen is about
        self.last_asked = None              # the last command that was to bring a song
        self.side_by_hand = False           # the side panel shown in a layout that has none, until the layout changes
        self.account = None                 # (logged in, the last name known)
        self.unsaved = {}                   # settings that are still to be written (save_unsaved)
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(500)
        self.save_timer.timeout.connect(self.save_unsaved)
        self.confirmed = {}                 # player settings as the player last had them
        self.double_eaten = False
        self.deaf_until = 0.0               # the second half of a double click must not press what the first opened
        self.finder_index = None
        self.warm_timer = QTimer(self)      # the finder's words, once the library has settled
        self.warm_timer.setSingleShot(True)
        self.warm_timer.setInterval(1500)
        self.warm_timer.timeout.connect(self.warm_finder)
        self.add_card = None
        self.kept_rows = {}                 # playlist id: its songs as the add card saw them
        self.mixes_day, self.radios = None, 0
        self.dragged = set()                # the edges dragged since they were last saved
        self.changing = False               # the window is on its way to another size (in_one_step)
        self.stage = None                   # visuals.Stage, made when first wanted
        self.staged = False
        self.bare_sheet = None                  # over the mini-player while it is its picture alone (make_bare)
        self.was_full, self.in_front = False, None      # full screen when last looked at; whether it stands in front then
        self.full_timer = QTimer(self)
        self.full_timer.setInterval(250)
        self.full_timer.timeout.connect(self.over_taskbar)
        self.setup_card = None
        self.side_shows = cfg.get("side_shows") if cfg.get("side_shows") in ("lyrics", "queue") else "lyrics"
        self.queue_mark = None              # the state the queue on screen was read at
        self.holding = False                # the key now handled is held down, not pressed again
        self.last_now_uri = None
        self.opened = []                # pages opened on top of the sidebar's page (album, artist, playlist)
        self.history = []               # places: (sidebar page key, ((kind, item), ...) opened from it)
        self.history_at = -1
        self.navigating = False         # a place is being shown: the sidebar's change must not add another
        self.page_cache = OrderedDict() # (kind, id) -> page, kept for back and forward
        self.closing = False
        self.before_mini = None         # the window's place before the mini-player, for the settings
        self.mini = False
        self.normal_geometry = None     # the window before Mini
        self.layout_key = cfg.get("layout") if cfg.get("layout") in dict((k, n, d)[:2] for k, n, d in LAYOUTS) \
            else "desktop"
        self.setup_shown = False
        self.offset_timer = QTimer(self)
        self.offset_timer.setSingleShot(True)
        self.offset_timer.setInterval(400)
        self.offset_timer.timeout.connect(self.save_lyrics_offset)
        self.pending_offsets = {}           # song id: the lyrics' timing set a moment ago, not saved yet
        self.lyrics_dialog = None
        self.video = None                   # video.controller.VideoController once the video was turned on
        self.library_updated = None         # the daemon's library stamp the pages were loaded from
        self.setWindowTitle("TwistedPair")
        self.setMinimumSize(*MIN_SIZE)     # explicit: then the layout's own minimum does not block small forms
        self.resize(1100, 680)

        motion.set_override({"full": False, "less": True}.get(cfg.get("motion")))      # else as Windows says
        self.colours = thememod.colours(cfg.get("theme") or "")       # unknown or empty: the default
        self.apply_app_style(self.colours)     # before the widgets exist: each is styled once as it is made
        self.build()
        self.apply_theme(self.colours)
        self.apply_picture_size()
        self.apply_text_size()
        self.nowplaying.big.set_overlay(bool(cfg.get("mini_lyrics", True)))
        self.apply_layout(self.layout_key, save=False)
        if cfg.get("on_top") and not self.native_windows():     # Windows: done natively in show_first
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.restore_window()

        self.client.state.connect(self.on_state)
        self.client.command_failed.connect(self.on_refused)
        self.library.changed.connect(self.on_library)
        self.library.late.connect(self.read_again)
        self.library.missed.connect(self.library_due.add)
        self.changes.said.connect(lambda text, undo: self.flash(text, undo=undo, again=self.changes.again_here))
        self.changes.failed.connect(self.change_failed)
        self.changes.idle.connect(self.read_due)
        self.changes.idle.connect(self.look_again)
        self.client.start()
        self.library.load()                 # hearts, the sidebar's playlists, the finder: all from the start
        self.last_page_timer = QTimer(self)
        self.last_page_timer.setSingleShot(True)
        self.last_page_timer.setInterval(LAST_PAGE_SAVE_MS)
        self.last_page_timer.timeout.connect(lambda: self.save(last_page=self.cfg.get("last_page")))
        self.lyric_timer = QTimer(self)             # the next lyric line, on its timestamp
        self.lyric_timer.setSingleShot(True)
        self.lyric_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.lyric_timer.timeout.connect(self.render_lyric)
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(250)
        self.status_timer.timeout.connect(self.tick)
        self.status_timer.start()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(3000)
        self.refresh_timer.timeout.connect(self.refresh_live_page)
        self.refresh_timer.start()
        QTimer.singleShot(0, lambda: self.goto(cfg.get("last_page") if cfg.get("last_page") in dict(PAGES)
                                             and cfg.get(EXTRAS.get(cfg.get("last_page")), True) else "home"))
        # the video never starts by itself: the video word, V or the View menu turn it on

    # ---------- building ----------

    def build(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        column = QVBoxLayout(root)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setAccessibleName("pages")
        self.sidebar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sidebar.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for key, name in PAGES:
            self.sidebar.addItem(name)
        self.sidebar.currentRowChanged.connect(self.on_sidebar_row)
        self.sidebar.itemActivated.connect(lambda it: self.nav_activated(self.sidebar.row(it)))
        # a click on the page already chosen: back to its list from whatever was opened on top
        self.pressed_row = {}           # the row each page list had when the mouse went down on it
        self.sidebar.itemClicked.connect(lambda it: self.nav_clicked(self.sidebar, it))
        self.side = SidePlaylists()
        self.side.covers = self.covers
        # the playlists under the pages: a click opens, songs can be dropped on them
        self.side.open_folders = set(self.cfg.get("side_open") or [])
        self.side.opened.connect(self.open_from_side)
        self.side.songs_dropped.connect(self.dropped_on_playlist)
        self.side.folder_changed.connect(lambda names: self.save(side_open=names))
        self.side.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.side.customContextMenuRequested.connect(self.side_menu)
        self.side_head = QWidget()
        head = QHBoxLayout(self.side_head)
        head.setContentsMargins(0, 0, 4, 0)
        head.setSpacing(0)
        label = QLabel("Playlists")
        label.setObjectName("side-heading")
        head.addWidget(label, 1)
        self.new_word = Word("new", "new_playlist")
        self.new_word.setToolTip("make a new playlist")
        self.new_word.clicked.connect(lambda _=False: self.new_playlist())
        head.addWidget(self.new_word)
        self.sidew = QWidget()
        self.sidew.setObjectName("sidew")
        self.sidew.setMinimumWidth(SIDE_MIN)
        side_col = self.side_col = QVBoxLayout(self.sidew)
        side_col.setContentsMargins(0, 0, 0, 0)
        side_col.setSpacing(0)
        side_col.addWidget(self.sidebar)
        side_col.addWidget(self.side_head)
        side_col.addWidget(self.side, 1)
        self.middle = QSplitter(Qt.Orientation.Horizontal)      # the sidebar's edge can be dragged
        self.middle.setChildrenCollapsible(False)
        self.middle.setHandleWidth(3)
        self.middle.addWidget(self.sidew)
        pagecol = QVBoxLayout()
        pagecol.setContentsMargins(0, 0, 0, 0)
        pagecol.setSpacing(0)
        self.tabs = QListWidget()
        self.tabs.setObjectName("tabs")
        self.tabs.setAccessibleName("pages")
        self.tabs.setFlow(QListWidget.Flow.LeftToRight)
        self.tabs.setWrapping(True)             # a narrow window: the names go on in a second row
        self.tabs.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.tabs.setFixedHeight(28)
        self.tabs.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for key, name in PAGES:
            self.tabs.addItem(name)
        self.tabs.currentRowChanged.connect(self.on_tab_row)
        self.tabs.itemActivated.connect(lambda it: self.nav_activated(self.tabs.row(it)))
        self.tabs.itemClicked.connect(lambda it: self.nav_clicked(self.tabs, it))
        self.tabs.hide()
        pagecol.addWidget(self.tabs)
        self.navbar = QWidget()
        self.navbar.setObjectName("navbar")
        nav = QHBoxLayout(self.navbar)
        nav.setContentsMargins(4, 4, 8, 0)
        nav.setSizeConstraint(QHBoxLayout.SizeConstraint.SetNoConstraint)       # a long name never widens the page
        nav.setSpacing(0)
        self.back_word = Word("back", "history_back")
        self.back_word.clicked.connect(lambda _=False: self.history_back())
        self.forward_word = Word("forward", "history_forward")
        self.forward_word.clicked.connect(lambda _=False: self.history_forward())
        nav.addWidget(self.back_word)
        nav.addWidget(self.forward_word)
        self.crumbs = QHBoxLayout()
        self.crumbs.setContentsMargins(6, 0, 0, 0)
        self.crumbs.setSpacing(0)
        nav.addLayout(self.crumbs)
        nav.addStretch(1)
        self.find_word = Word("find", "find_anything")      # the finder for the mouse (the app menu's key twice)
        self.find_word.clicked.connect(lambda _=False: self.action_find_anything())
        nav.addWidget(self.find_word)
        self.menu_word = Word("menu", "app_menu")       # the app menu for the mouse
        self.menu_word.clicked.connect(lambda _=False: self.action_app_menu(at=QCursor.pos()))
        nav.addWidget(self.menu_word)
        self.crumb_widgets = []
        self.nav_title = None
        self.pagecol = pagecol
        self.stack = QStackedWidget()
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.listw = QWidget()                  # the page under its row of words; the panel stands beside both
        listcol = self.listcol = QVBoxLayout(self.listw)
        listcol.setContentsMargins(0, 0, 0, 0)
        listcol.setSpacing(0)
        listcol.addWidget(self.navbar)
        listcol.addWidget(self.stack, 1)
        self.split.addWidget(self.listw)
        # the panel: its picture and its words, one over the other or (Stage) side by side
        self.lyrics_side, self.screen_box, self.words_box = QWidget(), QWidget(), QWidget()
        self.wide = False                   # the panel lies over the list (arrange_panel)
        self.panel_box = QBoxLayout(QBoxLayout.Direction.TopToBottom, self.lyrics_side)
        self.panel_box.setContentsMargins(0, 0, 0, 0)
        self.panel_box.setSpacing(0)
        self.panel_box.addWidget(self.screen_box, 0)
        self.panel_box.addWidget(self.words_box, 1)
        side = QVBoxLayout(self.screen_box)
        side.setContentsMargins(0, 4, 0, 0)
        side.setSpacing(6)
        self.side_layout = side             # cover, video or visuals at the top (self.picture), their words over and under it
        self.picture = "cover"               # always at the start: video and visuals run only when somebody asks
        self.screen_row, self.screen_words = self.word_row("screen-row", (
            ("cover", "the album cover"), ("video", "videos to the music"), ("visuals", "the music as a picture")), self.show_screen)
        side.addWidget(self.screen_row)
        self.side_cover = ClickLabel("")
        self.side_cover.setMinimumSize(1, 1)    # the picture follows the panel, it does not hold it open
        self.side_cover.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.side_cover.clicked.connect(self.action_lyrics_view)
        self.side_cover.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.side_cover.customContextMenuRequested.connect(lambda _pos: self.playing_menu())
        self.side_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.side_cover.setAccessibleName("cover")
        self.side_cover.hide()
        side.addWidget(self.side_cover)
        self.foot_row, self.foot_words = self.word_row("foot-row", (
            ("back_one", "the one before"), ("name", "all of them"), ("on_one", "the next one"),
            ("colours", "colours from the cover, or the theme's"),
            ("playlist", "which videos play: a playlist, a folder, your favourites"), ("beat", "the video moves with the beat"),
            ("loop", "this video again and again"), ("fav", "one of your favourites, or no longer"),
            ("larger", "over the whole window")), self.foot_pressed)
        self.filter_row, self.filter_words = self.word_row("filter-row", (
            ("filter", "choose your filters"), ("before", "the filter before"), ("filter_name", "choose your filters"),
            ("after", "the next filter"), ("turns", "your filters take turns, with the beat")), self.filter_pressed)
        for key, text in (("before", "<"), ("after", ">"), ("turns", "loop"), ("filter_name", "no filter")):
            self.filter_words[key].setText(text)
            self.filter_words[key].setAccessibleName(self.filter_words[key].toolTip())
        self.foot_row.first_to_go = ("larger", "colours", "fav", "loop")
        self.filter_row.first_to_go = ("filter",)
        self.filter_row.hide()
        for key, text in (("back_one", "<"), ("on_one", ">")):
            self.foot_words[key].setText(text)
            self.foot_words[key].setAccessibleName(self.foot_words[key].toolTip())
        self.foot_row.hide()
        side.addWidget(self.foot_row)
        side.addWidget(self.filter_row)
        side.addStretch(0)                      # with no picture (nothing plays) the words stay at the top
        side = self.words_layout = QVBoxLayout(self.words_box)
        side.setContentsMargins(0, 4, 0, 0)
        side.setSpacing(6)
        self.side_row = QWidget(objectName="side-row")           # what the panel shows: the lyrics or the queue; "follow" after reading ahead
        row = QHBoxLayout(self.side_row)
        row.setContentsMargins(6, 0, 4, 0)
        row.setSpacing(2)
        self.side_words = {}
        for key in ("lyrics", "queue"):
            w = Word(key, f"side_{key}")
            w.setToolTip({"lyrics": "the lyrics beside the list", "queue": "what plays next, beside the list"}[key])
            w.clicked.connect(lambda _=False, k=key: self.show_side(k))
            row.addWidget(w)
            self.side_words[key] = w
        row.addStretch(1)
        self.follow_word = Word("follow", "follow")
        self.follow_word.setProperty("main", "true")
        self.follow_word.setToolTip("back to the line the song is on")
        self.follow_word.clicked.connect(lambda _=False: self.lyrics.follow_again())
        self.follow_word.hide()
        row.addWidget(self.follow_word)
        side.addWidget(self.side_row)
        self.lyrics = CoverLyrics()         # the side panel: the same spotlight look as the lyrics window
        self.lyrics.set_spotlight(True)
        self.lyrics.seek_to_ms.connect(self.seek_ms)
        self.lyrics.following_changed.connect(lambda on: self.follow_word.setVisible(not on and self.side_shows == "lyrics"))
        self.lyrics.word_clicked.connect(self.lyrics_again)
        side.addWidget(self.lyrics, 1)
        self.side_queue = QueuePage()
        self.side_queue.beside = True           # no room for a header row: its menu clears the queue
        self.side_queue.hide()
        side.addWidget(self.side_queue, 1)
        self.split.addWidget(self.lyrics_side)
        self.split.setStretchFactor(0, 7)
        self.split.setStretchFactor(1, 3)
        self.split.setHandleWidth(3)
        self.split.setSizes(self.kept_sizes("panel_sizes", [640, 420]))
        self.split.splitterMoved.connect(lambda *_: (self.show_side_cover(), self.fit_screen(), self.edge_moved("panel")))
        self.listw.setMinimumWidth(PAGE_MIN)
        pagecol.addWidget(self.split, 1)
        self.pagew = QWidget()
        self.pagew.setLayout(pagecol)
        self.middle.addWidget(self.pagew)
        self.middle.setStretchFactor(0, 0)
        self.middle.setStretchFactor(1, 1)
        self.middle.setSizes(self.kept_sizes("sidebar_sizes", [SIDE_WIDTH, 900]))
        self.middle.splitterMoved.connect(lambda *_: self.edge_moved("sidebar"))
        self.came_timer = QTimer(self)
        self.came_timer.setSingleShot(True)
        self.came_timer.setInterval(6000)
        self.came_timer.timeout.connect(self.nothing_came)
        self.wheel_steps = 0
        self.wheel_timer = QTimer(self)
        self.wheel_timer.setSingleShot(True)
        self.wheel_timer.setInterval(130)
        self.zoom = Zoom(self)
        self.wheel_timer.timeout.connect(self.wheel_rested)
        self.sizes_timer = QTimer(self)     # the panels' widths are remembered once the hand lets go of the edge
        self.sizes_timer.setSingleShot(True)
        self.sizes_timer.setInterval(600)
        self.sizes_timer.timeout.connect(self.save_sizes)
        self.middlew = self.middle              # what fills the window: this, or the boxes (to_panes)
        self.column, self.board = column, None
        column.addWidget(self.middlew, 1)

        self.nowplaying = NowPlaying()
        self.nowplaying.big.seek_to_ms.connect(self.seek_ms)        # the lyrics over the mini-player's picture
        self.nowplaying.big.word_clicked.connect(self.lyrics_again)
        self.nowplaying.action.connect(self.run_action)
        self.nowplaying.seek_to.connect(self.seek_fraction)
        self.nowplaying.seek_by.connect(self.seek_by)
        self.nowplaying.volume_to.connect(self.volume_to)
        self.nowplaying.volume_by.connect(lambda n: self.volume_by(int(self.cfg.get("volume_step", 5)) * n))
        self.nowplaying.mute_clicked.connect(self.action_toggle_mute)
        self.volume_before_mute = None
        self.nowplaying.song_clicked.connect(self.playing_menu)
        self.nowplaying.artists_clicked.connect(self.open_playing_artist)
        self.nowplaying.lyrics_clicked.connect(self.action_lyrics_view)
        self.nowplaying.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.nowplaying.customContextMenuRequested.connect(self.bar_menu)
        self.nowplaying.mini_clicked.connect(self.action_mini_player)
        self.nowplaying.like_clicked.connect(self.action_like_playing)
        self.nowplaying.songs_dropped.connect(self.queue_songs)
        column.addWidget(self.nowplaying)
        self.band = QWidget()               # the status band: what is going on, and a word for what can be done about it
        self.band.setObjectName("band")
        self.band.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        band = QHBoxLayout(self.band)
        band.setContentsMargins(0, 0, 0, 0)
        band.setSpacing(0)
        self.status = ClickLabel("")
        self.status.setObjectName("status")
        self.status.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.status.clicked.connect(self.status_clicked)
        self.status.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.status.customContextMenuRequested.connect(lambda pos: self.action_app_menu(at=QCursor.pos()))
        band.addWidget(self.status)
        self.band_word = Word("", "band")
        self.band_word.setObjectName("band-undo")
        self.band_word.clicked.connect(lambda _=False: self.band_do and self.band_do())
        self.band_word.hide()
        band.addWidget(self.band_word)
        self.band_again = Word("try again", "band")     # beside "undo", for a change that stopped half way
        self.band_again.setObjectName("band-undo")
        self.band_again.clicked.connect(self.action_change_again)
        self.band_again.hide()
        band.addWidget(self.band_again)
        band.addStretch(1)
        column.addWidget(self.band)
        self.sidebar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(lambda pos: self.action_app_menu(at=QCursor.pos()))
        self.hints = QLabel("")
        self.hints.setObjectName("hints")
        self.hints.setVisible(bool(self.cfg.get("show_hints", True)))
        column.addWidget(self.hints)

        self.roots = {
            "home": HomePage((self.cfg.get("home_hidden") or []) if self.cfg.get("home_shelves") else []),
            "liked": TrackListPage("Liked Songs", "/api/library/liked", context_uri="liked"),
            "playlists": PlaylistsPage(self.cfg.get("folders") or {}),
            "albums": ListPage("Albums", "/api/library/albums", "album", album_parts),
            "artists": ListPage("Artists", "/api/library/artists", "artist", self.artist_parts),
            "podcasts": ListPage("Podcasts", "/api/shows?type=show", "show", show_parts),
            "audiobooks": ListPage("Audiobooks", "/api/shows?type=audiobook", "audiobook", show_parts),
            "history": TrackListPage("History", "/api/history"),
            "search": SearchPage(),
            "top": TrackListPage("Top", "/api/top"),
            "queue": QueuePage(),
            "devices": ListPage("Devices", "/api/devices", "device", self.device_parts),
        }
        self.roots["home"].populate = self.populate_home
        self.roots["home"].folded.connect(self.home_folded)
        self.roots["top"].populate = self.populate_top
        self.roots["history"].populate = self.populate_history
        ks = [k for h in ("left", "right") for k in keymod.hand_keys(self.keymap, "item_menu", h)[:1]]
        how = ", ".join(dict.fromkeys(keymod.keycap(k) for k in ks)) + " or a right click"
        Page.MENU_HOW = how
        self.roots["liked"].empty_text = f"No liked songs yet. Play a song and click the heart beside its name, or open any song's menu ({how}) and choose Like."
        self.roots["history"].empty_text = "Songs you play show up here."
        self.roots["top"].empty_text = "Counted from what you play here; it fills up as you listen."
        self.roots["albums"].empty_text = f"No saved albums yet. Open an album's menu ({how}) and choose Save to your albums."
        self.roots["albums"].unit = "albums"
        self.roots["albums"].orders = ("name", "artist", "year")
        self.roots["artists"].orders = ("name",)
        self.roots["artists"].empty_text = f"You follow nobody yet. Open an artist's menu ({how}) and choose Follow."
        self.roots["artists"].unit = "artists"
        for key, unit in (("podcasts", "podcasts"), ("audiobooks", "audiobooks")):
            self.roots[key].unit, self.roots[key].orders = unit, ("name",)
            self.roots[key].empty_text = f"No saved {unit} yet. Search finds them; {how} on one, then Save to your {unit}."
        self.roots["devices"].empty_text = "No devices found. Open Spotify on a phone or a speaker and it appears here."
        self.roots["search"].local = self.library.find
        self.roots["search"].context_of = self.library.context_of
        self.roots["search"].recent = list(self.cfg.get("recent_searches") or [])
        self.roots["search"].forget_recent.connect(self.forget_searches)
        self.roots["search"].show_recent()
        for q in (self.roots["queue"], self.side_queue):
            q.from_name = lambda: self.source_of_now()[0]
            q.list.songs_dropped.connect(self.dropped_in_queue)
        self.roots["playlists"].tree.songs_dropped.connect(self.dropped_on_playlist)
        for page in self.roots.values():
            self.stack.addWidget(page)
        self.wire(*self.roots.values(), self.side_queue)
        self.show_extras()
        for view in (self.sidebar, self.side):
            self.glide(view)
        self.nowplaying.set_tips(self.key_words)
        self.set_tips()
        thememod.follow_focus(QApplication.instance())      # the list the keys are in is marked
        QApplication.instance().installEventFilter(self)
        self.filter_installed = True
        self.render_hints()

    def wire(self, *pages) -> None:
        for page in pages:
            page.title_label.hide()             # the navigation row above the page shows where we are
            page.covers = self.covers
            page.log_in = self.show_setup
            page.action_requested.connect(lambda a, p=page: self.page_action(p, a))
            page.retitled.connect(lambda p=page: p in self.opened and self.render_nav())
            for table in page.tables():         # every track table the same: links, hearts, numbers
                table.activated_track.connect(lambda t, row, p=page: self.open_result(p.open_current()))
                table.link_clicked.connect(self.open_item)
                table.like_clicked.connect(lambda t: self.toggle_saved("track", t))
                table.toggle_clicked.connect(self.action_toggle_play)
                table.sorted_by.connect(self.flash)
                table.chosen_changed.connect(self.on_chosen)
                table.songs_dropped.connect(lambda tracks, source, row, p=page: self.dropped_in_list(p, tracks, source, row))
                table.set_look(self.colours)
                table.set_row_height(thememod.row_height(self.text_size()))
            if self.sorts(page):
                kept = (self.cfg.get("sorts") or {}).get(page.sort_id())
                if kept:
                    page.sort_as(kept[0], bool(kept[1]))
                page.sort_changed.connect(self.remember_sort)
            if isinstance(page, ArtistPage):
                page.find_liked = self.library.liked_by
            for view in page.findChildren(QAbstractScrollArea):
                self.glide(view)
            lst = getattr(page, "list", None) or getattr(page, "releases", None)
            tree = getattr(page, "tree", None)
            if isinstance(page, (ListPage, PlaylistsPage)) and page.page_title in ("Albums", "Artists", "Playlists", "Podcasts", "Audiobooks"):
                (lst or tree).covers, (lst or tree).asked_for = self.covers, {}
            for view in (lst, tree, getattr(page, "lately", None), getattr(page, "mixes", None)):
                if view is None:
                    continue
                view.itemActivated.connect(lambda *_, p=page: self.open_activated(p))
                view.itemClicked.connect(lambda *_, p=page: self.row_clicked(p))
                if view is tree:
                    view.setExpandsOnDoubleClick(False)         # one click on a folder does it
            for view in page.mouse_widgets():
                view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                view.customContextMenuRequested.connect(
                    lambda pos, v=view, p=page: self.item_menu_at(p, v, pos))
            if isinstance(page, SearchPage):
                page.set_colours(self.colours.accent, self.colours.muted)
                page.link_entered.connect(self.open_link)

    def glide(self, view) -> None:
        """The wheel over a list glides instead of jumping (motion.SmoothScroll)."""
        if view.property("glides"):
            return
        view.setProperty("glides", True)
        view.viewport().setAutoFillBackground(True)     # opaque: a scroll moves the picture, not every row's paint
        self.scroller.install(view)

    def page_names(self) -> list:
        return [(key, name) for key, name in PAGES if self.cfg.get(EXTRAS.get(key), True)]

    @staticmethod
    def layout_names() -> list:
        return [(k, n) for k, n, _ in LAYOUTS]

    @staticmethod
    def artist_parts(a: dict) -> tuple:
        return a.get("name") or "", ", ".join((a.get("genres") or [])[:3]), ""

    @staticmethod
    def device_parts(d: dict) -> tuple:
        kind = (d.get("type") or "").lower()
        note = "does not accept remote control" if d.get("is_restricted") else ""
        return d.get("name") or "", ", ".join(x for x in (kind, note) if x), \
            "playing here" if d.get("is_active") else "", "accent" if d.get("is_active") else ""

    def current_song(self) -> dict:
        return (self.state or {}).get("now") or {}

    def key_words(self, action: str) -> str:
        """The key of an action for the hand in use, as a tooltip shows it."""
        ks = keymod.hand_keys(self.keymap, action, self.hand)[:1]
        return keymod.keycap(ks[0]) if ks else ""

    def set_tips(self) -> None:
        for w, text, action in ((self.back_word, "back", "back"), (self.forward_word, "forward", ""),
                                (self.find_word, "find or do anything: songs, playlists, every command", ""),
                                (self.menu_word, "the app menu: pages, playback, view, window", "app_menu")):
            key = self.key_words(action) if action else \
                f"{self.key_words('app_menu')} twice" if w is self.find_word and self.key_words("app_menu") else ""
            w.setToolTip(f"{text}   {key}".rstrip())

    # ---------- sizes ----------

    def text_size(self) -> int:
        """The text's size in points: the user's own, else as large as
        Windows' accessibility settings ask for."""
        size = self.cfg.get("text_size")
        if isinstance(size, int) and size in thememod.TEXT_SIZES:
            return size
        return frame.system_text_size(thememod.DEFAULT_SIZE, thememod.TEXT_SIZES)

    def resize_text(self, step: int) -> None:
        """Larger (1), smaller (-1), or as usual (0)."""
        size = self.text_size() + step if step else frame.system_text_size(thememod.DEFAULT_SIZE, thememod.TEXT_SIZES)
        size = max(thememod.TEXT_SIZES[0], min(thememod.TEXT_SIZES[-1], size))
        if step and size == self.text_size():
            self.flash("This is the largest text" if step > 0 else "This is the smallest text")
            return
        self.cfg["text_size"] = size if step else None
        self.save(text_size=self.cfg["text_size"])
        self.apply_theme(self.colours)
        self.apply_text_size()
        self.sync_settings()
        self.flash(f"Text size {size}")

    def apply_picture_size(self) -> None:
        """The covers in every list, and the rows that hold them."""
        size = self.cfg.get("picture_size")
        RowDelegate.size = size if size in RowDelegate.SCALES else "medium"
        for page in list(self.roots.values()) + list(self.page_cache.values()):
            for view in page.findChildren(QAbstractScrollArea):
                if isinstance(getattr(view, "itemDelegate", lambda: None)(), RowDelegate):
                    view.doItemsLayout()
            if "size" in page.action_words:
                page.set_actions([(a, f"pictures: {RowDelegate.size}" if a == "size" else w.label)
                                  for a, w in page.action_words.items()])
        self.side.doItemsLayout()

    def apply_text_size(self) -> None:
        """Every height that is counted in rows of text, for the size in use."""
        height = thememod.row_height(self.text_size())
        for page in list(self.roots.values()) + list(self.page_cache.values()) + [self.side_queue]:
            for table in page.tables():
                table.set_row_height(height)
            for view in page.findChildren(QAbstractScrollArea):
                if hasattr(view, "doItemsLayout"):
                    view.doItemsLayout()
            if hasattr(page, "refit"):
                page.refit()
            page.show_head()
        fm = self.sidebar.fontMetrics()
        if not self.mini:
            self.setMinimumSize(*self.smallest())
        self.sidew.setMinimumWidth(fm.horizontalAdvance("Playlists") + self.new_word.sizeHint().width()
                                   + 2 * thememod.text_edge(self.text_size()) + 8)
        if not self.cfg.get("sidebar_sizes"):       # until the user drags its edge it grows with the text
            wide = round(SIDE_WIDTH * self.text_size() / thememod.DEFAULT_SIZE)
            self.middle.setSizes([wide, max(PAGE_MIN, self.middle.width() - wide)])
        self.band.setFixedHeight(height + 1)            # with its word or without: nothing moves when it speaks
        self.side.doItemsLayout()
        self.fit_sidebar()
        self.fit_tabs()
        self.nowplaying.relayout()
        self.fit_hints()

    def fit_sidebar(self) -> None:
        """The pages take what their names need, the playlists the rest; a
        window too low for a few of them has the pages alone."""
        if self.boxed():
            return
        n = sum(not self.sidebar.isRowHidden(i) for i in range(self.sidebar.count()))
        row = max(1, self.sidebar.sizeHintForRow(0))
        full = row * n + 2 * self.sidebar.frameWidth() + round(row * 0.7)
        with_lists = bool(self.cfg.get("side_playlists", True)) and bool(self.library.data["playlists"]) and \
            self.sidew.height() - full >= 4 * row
        for w in (self.side_head, self.side):
            w.setVisible(with_lists)
        if with_lists:
            self.sidebar.setFixedHeight(full)
        else:
            self.sidebar.setMinimumHeight(0)
            self.sidebar.setMaximumHeight(16777215)

    def kept_sizes(self, key: str, usual: list) -> list:
        v = self.cfg.get(key)
        return v if isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and x > 0 for x in v) else usual

    def edge_moved(self, which: str) -> None:
        """An edge under the hand: "panel" or "sidebar"."""
        self.dragged.add(which)
        self.sizes_timer.start()

    def save_sizes(self) -> None:
        """The edges somebody dragged. (What nobody touched goes with the text and the window.)"""
        changes = {}
        self.sizes_timer.stop()
        dragged, self.dragged = self.dragged, set()
        if "panel" in dragged and self.lyrics_side.isVisible():
            changes["stage_sizes" if self.wide else "panel_sizes"] = self.split.sizes()
        if "sidebar" in dragged and self.sidew.isVisible():
            changes["sidebar_sizes"] = self.middle.sizes()
        changes = {k: v for k, v in changes.items() if all(v) and v != self.cfg.get(k)}
        if changes:
            self.cfg.update(changes)
            self.save(**changes)

    def remember_sort(self, which: str, key, reverse: bool) -> None:
        sorts = dict(self.cfg.get("sorts") or {})
        sorts.pop(which, None)
        if key or (reverse and which.startswith("page:")):        # (a song list's own order is not reversed)
            sorts[which] = [key, bool(reverse)]
        while len(sorts) > 200:
            sorts.pop(next(iter(sorts)))
        self.cfg["sorts"] = sorts
        self.save(sorts=sorts)
        if which == self.roots["playlists"].sort_id():
            self.show_side_playlists()          # the sidebar has them in the same order

    def apply_app_style(self, c: thememod.Colours) -> None:
        """The palette and the stylesheet of the window and all that belongs
        to it (theme.wear). Setting them again restyles every widget (about
        90 ms), so only when they change."""
        app = QApplication.instance()
        sheet = thememod.stylesheet(c, size=self.text_size())
        if self.styleSheet() != sheet:
            colours = thememod.palette(c)
            colours.setColor(QPalette.ColorRole.Accent, QColor(c.accent))      # RowDelegate's lit rows
            QToolTip.setFont(QFont("Cascadia Mono", max(8, self.text_size() - 1)))
            # a restyle sends thousands of events through the app: the key filter steps aside
            # for them (it cost a third of the time), and is back the moment it is done
            filtering = getattr(self, "filter_installed", False)
            if filtering:
                app.removeEventFilter(self)
            try:
                thememod.wear(self, sheet, colours)
            finally:
                if filtering:
                    app.installEventFilter(self)    # the only app-wide filter: its place among them does not matter
                    QTimer.singleShot(0, self.mark_inside)     # a focus change it missed meanwhile

    def apply_theme(self, c: thememod.Colours) -> None:
        self.colours = c
        self.apply_app_style(c)
        self.paint_frames()
        self.nowplaying.set_colours(c.accent, c.rule, c.selection, c.panel)
        self.nowplaying.big.set_colours(c.accent, c.foreground, c.muted, c.background)
        for box in self.findChildren(QLineEdit):
            plain_clear_mark(box, c.muted)
        self.lyrics.set_colours(c.accent, c.foreground, c.muted, c.background)
        for page in list(self.roots.values()) + list(self.page_cache.values()):
            for table in page.tables():
                table.set_look(c)
            if isinstance(page, SearchPage):
                page.set_colours(c.accent, c.muted)
        if self.stage is not None:
            self.stage.set_colours(c)
        if self.lyrics_dialog is not None:
            self.lyrics_dialog.panel.set_colours(c.accent, c.foreground, c.muted, c.background)

    # ---------- pages and places ----------

    def nav(self):
        """Where pages are switched in this layout: the sidebar or the tab row."""
        return self.tabs if self.tabs.isVisible() else self.sidebar

    def on_tab_row(self, row: int) -> None:
        if row >= 0 and self.sidebar.currentRow() != row:
            self.sidebar.setCurrentRow(row)

    def page_key(self):
        row = self.sidebar.currentRow()
        return PAGES[row][0] if 0 <= row < len(PAGES) else None

    def current_page(self):
        if self.opened:
            return self.opened[-1]
        key = self.page_key()
        return self.roots.get(key) if key else None     # (Settings: none until it is first shown)

    def page_in_use(self):
        """The page the keys are in: the queue beside the list when they are
        there, else the page shown."""
        if self.side_queue.isVisible() and self.side_queue.isAncestorOf(QApplication.focusWidget() or self):
            return self.side_queue
        return self.current_page()

    def goto(self, key: str) -> None:
        """A page from the sidebar: a new place with nothing opened on top."""
        self.visit(key, ())

    def trail(self) -> tuple:
        """What is opened on top of the sidebar's page, as (kind, item) pairs."""
        return tuple(p.page_item() for p in self.opened)

    def visit(self, root: str, trail: tuple) -> None:
        """Go somewhere: it becomes the latest place in the history (what
        was ahead of here is forgotten), unless we are there already."""
        trail = tuple(trail)
        w = QApplication.focusWidget()
        inside = bool(trail) or (w is not None and self.stack.isAncestorOf(w))      # the keys stay in the pages
        if 0 <= self.history_at < len(self.history) and self.same_place(self.history[self.history_at], (root, trail)):
            self.show_place(root, trail, focus=inside)
            return
        del self.history[self.history_at + 1:]
        self.history.append((root, trail))
        del self.history[:-HISTORY_MAX]
        self.history_at = len(self.history) - 1
        self.show_place(root, trail, focus=inside)     # the sidebar keeps the focus on its own pages

    @staticmethod
    def same_place(a, b) -> bool:
        if a[0] != b[0] or len(a[1]) != len(b[1]):
            return False
        return all(k1 == k2 and (x1 or {}).get("id") == (x2 or {}).get("id") for (k1, x1), (k2, x2) in zip(a[1], b[1]))

    def history_back(self) -> None:
        if self.history_at > 0:
            self.history_at -= 1
            self.show_place(*self.history[self.history_at], focus=True)
        else:
            self.flash("Nothing to go back to")

    def history_forward(self) -> None:
        if self.history_at < len(self.history) - 1:
            self.history_at += 1
            self.show_place(*self.history[self.history_at], focus=True)
        else:
            self.flash("Nothing ahead")

    def show_place(self, root: str, trail: tuple, focus: bool = False) -> None:
        """Show a place: the sidebar's page, then the opened pages of the
        trail (those already open stay, the rest come from the cache or are
        made), the last one on top."""
        self.navigating = True
        left = self.opened[-1].page_item() if self.opened and len(trail) < len(self.opened) else None
        try:
            row = [k for k, _ in PAGES].index(root)
            if self.sidebar.currentRow() != row:
                self.sidebar.setCurrentRow(row)         # on_sidebar_row shows the root page
            else:
                self.show_root(root)
            keep = 0
            while keep < min(len(trail), len(self.opened)) and \
                    self.same_place(("", (self.opened[keep].page_item(),)), ("", (trail[keep],))):
                keep += 1
            gone = self.opened[keep:]
            self.opened = self.opened[:keep]
            for kind, item in trail[keep:]:
                page = self.page_for(kind, item)
                self.opened.append(page)
                if self.stack.indexOf(page) < 0:
                    self.stack.addWidget(page)
            for page in gone:
                if page not in self.opened and self.stack.indexOf(page) >= 0:
                    self.stack.removeWidget(page)       # kept in the cache, hidden
            self.stack.setCurrentWidget(self.current_page())
        finally:
            self.navigating = False
        self.refresh_marks()
        self.render_nav()
        if left is not None and self.current_page() is not None:
            self.current_page().land_on(*left)          # the cursor on what was open a moment ago
        self.focus_due = focus
        if focus:
            QTimer.singleShot(0, self.focus_shown)

    def focus_shown(self) -> None:
        """The keys into the page just shown, unless a box of it was opened
        to type in meanwhile."""
        if self.focus_due:
            self.focus_due = False
            self.focus_page()

    def page_for(self, kind: str, item: dict):
        """The page for an album, artist or playlist: the one kept from
        before, else a new one that loads now."""
        key = (kind, item.get("id"))
        page = self.page_cache.pop(key, None)
        if page is not None and (getattr(page, "stale", False) or (kind in WORDS and time.time() - page.read_at > 600)):
            page.stale = False
            page.load(self.client)          # shown at once with its rows, the fresh ones follow
        if page is None:
            page = {"album": AlbumPage, "artist": ArtistPage, "playlist": PlaylistPage,
                    "show": ShowPage, "audiobook": ShowPage, "mix": MixPage}[kind](item)
            self.wire(page)
            now = (self.state or {}).get("now") or {}
            page.refresh_marks(now.get("uri"), self.saved["tracks"])     # the hearts show with the rows
            page.load(self.client)
        self.page_cache[key] = page                 # the newest at the end
        while len(self.page_cache) > PAGE_CACHE:
            old_key = next((k for k, p in self.page_cache.items() if p not in self.opened and p is not page), None)
            if old_key is None:
                break                       # every kept page is on the trail: keep them all
            old = self.page_cache.pop(old_key)
            if self.stack.indexOf(old) >= 0:
                self.stack.removeWidget(old)
            old.deleteLater()
        return page

    def nav_activated(self, row: int) -> None:
        if PAGES[row][0] == "search":
            self.action_search()                # its box, not its rows: what follows is typed
        else:
            self.focus_page()

    def nav_clicked(self, lst, item) -> None:
        """A click on a page's name: when it was the chosen page already, back
        to its own list (from whatever was opened on top); a click that chose
        a new page was handled by the row change."""
        row = lst.row(item)
        if self.pressed_row.get(lst) == row:
            self.goto(PAGES[row][0])
        self.pressed_row.pop(lst, None)
        if PAGES[row][0] == "search":           # clicked to type: the box takes it (letters are hot keys elsewhere)
            self.action_search()

    def on_sidebar_row(self, row: int) -> None:
        if row < 0:
            return
        if self.tabs.currentRow() != row:
            self.tabs.setCurrentRow(row)
        key = PAGES[row][0]
        if not self.navigating:
            self.visit(key, ())             # the sidebar itself was used: a new place
            return
        self.show_root(key)

    def settings_page(self) -> SettingsPage:
        """Made when it is first opened: its many controls cost the start and
        every change of theme more than all other pages together."""
        page = self.roots.get("settings")
        if page is None:
            page = self.roots["settings"] = SettingsPage(self.cfg)
            page.changed.connect(self.change_setting)
            page.pick_theme.connect(self.action_choose_theme)
            page.setup_again.connect(self.show_setup)
            page.log_out.connect(self.log_out)
            self.stack.addWidget(page)
            self.wire(page)
            if self.state is not None:
                page.show_account(self.state)
        return page

    def sync_settings(self) -> None:
        """The Settings page, if there is one, says what holds now."""
        if "settings" in self.roots:
            self.roots["settings"].show_settings(self.cfg)

    def show_root(self, key: str) -> None:
        page = self.settings_page() if key == "settings" else self.roots[key]
        self.stack.setCurrentWidget(page)
        if not page.loaded and key in self.library.read and self.library.data[key]:
            page.client = self.client           # read already: shown in this very frame
            page.populate({"items": self.library.data[key], "updated": 1}, None)
        elif not page.loaded or key in REFRESHING:
            page.load(self.client)
        if key == "settings":
            page.show_settings(self.cfg)
        if self.cfg.get("last_page") != key:
            self.cfg["last_page"] = key
            self.last_page_timer.start()

    def render_nav(self) -> None:
        """The navigation row: back and forward (quiet when there is nothing
        that way), then the places from the sidebar's page to here, each
        earlier one a word that goes there, the current one plain and bold."""
        self.back_word.setEnabled(self.history_at > 0)
        self.forward_word.setEnabled(self.history_at < len(self.history) - 1)
        for w in self.crumb_widgets:
            self.crumbs.removeWidget(w)
            w.hide()
            w.setParent(None)           # gone from the row now, not when the loop gets to deleting it
            w.deleteLater()
        self.crumb_widgets = []
        key = self.page_key()
        names = [dict(PAGES).get(key, "")] + [p.page_title for p in self.opened]
        for i, name in enumerate(names):
            last = i == len(names) - 1
            if last:
                w = Elided(name)
                w.setObjectName("page-title")
                self.nav_title = w
            else:
                w = Word(self.navbar.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 18 * self.navbar.
                                                              fontMetrics().horizontalAdvance("0")).replace("&", "&&"), "crumb")
                w.setToolTip(thememod.tip_text(f"back to {name}"))
                w.setAccessibleName(name)
                w.clicked.connect(lambda _=False, n=i: self.crumb_to(n))
            self.crumbs.addWidget(w)
            self.crumb_widgets.append(w)
            if not last:
                sep = QLabel(">")
                sep.setObjectName("crumb-sep")
                self.crumbs.addWidget(sep)
                self.crumb_widgets.append(sep)
        page = self.current_page()
        if page is not None:
            page.set_title("  >  ".join(n for n in names if n))
        self.side.mark(self.opened[-1].page_item()[1].get("id") if isinstance(page, PlaylistPage) else None)
        self.mark_inside()
        self.fit_nav()

    def fit_nav(self) -> None:
        """In a narrow window the way here gives up its earlier names first
        (back goes there too), so the page's own name can be read."""
        ws = self.crumb_widgets
        if not ws:
            return
        fixed = sum(w.sizeHint().width() for w in (self.back_word, self.forward_word, self.find_word,
                                                   self.menu_word)) + 24
        room = self.navbar.width() - fixed
        for w in ws[:-1]:
            w.setVisible(sum(x.sizeHint().width() for x in ws) <= room)

    def crumb_to(self, depth: int) -> None:
        """A word in the navigation row: back to that place (0: the sidebar's page)."""
        self.visit(self.page_key(), self.trail()[:depth])

    def open_result(self, result) -> None:
        """What a page said Enter means: play a command, or open an item."""
        if not result:
            return
        page = self.current_page()
        if isinstance(page, SearchPage) and page.query and not page.query.startswith("spotify:"):
            self.remember_search(page.query)        # it led somewhere: worth offering again
        if result[0] == "play":
            track = result[2] if len(result) > 2 else None
            self.play(result[1], track, self.source_page(page, result[1]))
            sent = len(result[1].get("uris") or ())
            table = next((t for t in page.tables() if t.hasFocus()), None) if sent == PLAY_MAX else None
            if table is not None and table.track_model.rowCount() > sent:
                self.flash(f"Playing {sent} of these {table.track_model.rowCount()} songs, around this one")
        elif result[0] == "open":
            self.open_item(result[1], result[2])
        elif result[0] == "page":
            self.goto(result[1])
            self.focus_page()

    CLICK_OPENS = {"playlist", "album", "artist", "folder", "device", "liked", "show", "audiobook", "mix"}

    def row_clicked(self, page) -> None:
        """One click opens what a row stands for, as the names in the song
        lists and the sidebar do; a song is only chosen by it (it plays on
        the second). With Ctrl or Shift a click chooses, whatever it is on."""
        if QApplication.keyboardModifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        if self.double_eaten:                   # the release that ends that double click
            return
        kind = page.selected()[0]
        step = isinstance(page, SearchPage) and page.on_step()
        if kind in self.CLICK_OPENS or step or (isinstance(page, ArtistPage) and page.on_more()):
            self.deaf_until = time.time() + QApplication.doubleClickInterval() / 1000
            self.open_result(page.open_current())

    def open_activated(self, page) -> None:
        """A double click or Qt's own Enter; what one click opened already is
        not opened twice."""
        if time.time() >= self.deaf_until:
            self.open_result(page.open_current())

    def remember_search(self, text: str) -> None:
        recent = [q for q in self.cfg.get("recent_searches") or [] if q.casefold() != text.casefold()]
        self.cfg["recent_searches"] = [text] + recent[:SEARCHES_KEPT - 1]
        self.roots["search"].recent = list(self.cfg["recent_searches"])
        self.save(recent_searches=self.cfg["recent_searches"])

    def forget_searches(self) -> None:
        self.cfg["recent_searches"] = []
        self.save(recent_searches=[])

    def open_from_side(self, p: dict) -> None:
        """A playlist in the sidebar: a place of its own under Playlists."""
        self.visit("playlists", (("playlist", p),))

    def side_menu(self, pos) -> None:
        it = self.side.itemAt(pos)
        if it is None:
            self.action_app_menu(at=QCursor.pos())
            return
        self.side.setCurrentItem(it)
        self.side.setFocus()
        self.action_item_menu(at=self.side.viewport().mapToGlobal(pos))

    def open_link(self, text: str) -> None:
        """What a pasted Spotify link points to: a song shows as a one-song
        result, the rest opens as a page; a short link is resolved first."""
        from .. import links
        found = links.parse(text)
        if found:
            self.open_linked(*found)
        elif links.is_short(text):
            self.flash("Opening the short link...")
            self.client.fetch(f"/api/resolve?url={quote(text.strip(), safe='')}",
                              lambda r, e: self.flash(f"The link did not open. {e}", "error") if e is not None
                              else self.open_linked(r.get("kind"), r.get("id")))

    def open_linked(self, kind: str, item_id: str) -> None:
        if kind == "track":
            self.goto("search")
            self.roots["search"].show_linked_track(item_id)
        elif kind in ("album", "artist", "playlist", "show", "audiobook"):
            self.open_item(kind, {"id": item_id, "uri": f"spotify:{kind}:{item_id}", "type": kind,
                                  "name": "Podcast" if kind == "show" else kind.capitalize()})

    def open_item(self, kind: str, x: dict) -> None:
        if kind in ("album", "artist", "playlist", "show", "audiobook", "mix"):
            if not (x or {}).get("id"):
                if (x or {}).get("resolve_track"):
                    self.resolve_and_open(kind, x)          # a name only: found through its song
                else:
                    self.flash(f"Spotify gives no page for this {kind}")
                return
            trail = self.trail()
            for i, (k, item) in enumerate(trail):
                if k == kind and (item or {}).get("id") == x.get("id"):
                    self.visit(self.page_key(), trail[:i + 1])      # already on the way here: back up to it
                    return
            self.visit(self.page_key(), trail + ((kind, x),))
        elif kind == "device":
            if x.get("is_restricted"):
                self.flash(f"{x.get('name')} does not accept remote control")
            else:
                self.client.send("transfer", x.get("id"))
                self.flash(f"Moving playback to {x.get('name')}")
        elif kind == "queue_item":
            self.play_queued(x)

    def resolve_and_open(self, kind: str, x: dict) -> None:
        """An artist or album known by name only (a song from the play log
        whose artist is not in the library): the song is looked up, once,
        and the page opens."""
        name = (x.get("name") or "").strip().lower()
        self.flash(f"Opening {x.get('name')}...")

        def got(r, e):
            if e is not None or not isinstance(r, dict):
                self.flash(f"{x.get('name')} did not open. {e}", "error")
                return
            if kind == "artist":
                arts = [a for a in r.get("artists") or [] if isinstance(a, dict) and a.get("id")]
                found = next((a for a in arts if (a.get("name") or "").strip().lower() == name), arts[0] if arts else None)
            else:
                found = album_with_id(r.get("album"))
                found = found if found.get("id") else None
            if found:
                self.open_item(kind, found)
            else:
                self.flash(f"Spotify gives no page for {x.get('name')}")
        self.client.fetch(f"/api/track/{quote(x['resolve_track'])}", got)

    def focus_page(self) -> None:
        page = self.current_page()
        if page is not None:
            page.focus_main()
        self.mark_inside()

    def mark_inside(self) -> None:
        page = self.current_page()
        if page:
            w = QApplication.focusWidget()
            inside = w is not None and page.isAncestorOf(w)
            page.set_inside(inside)
            if self.nav_title is not None and self.nav_title.property("inside") != ("true" if inside else "false"):
                self.nav_title.setProperty("inside", "true" if inside else "false")
                repolish(self.nav_title)

    def in_nav(self) -> bool:
        w = QApplication.focusWidget()
        page = self.current_page()
        return w is None or w is self.sidebar or w is self.tabs or page is None or not page.isAncestorOf(w)

    def refresh_live_page(self) -> None:
        key = self.page_key()
        if not self.opened and key == "devices" and self.isVisible() and not self.isMinimized():
            self.roots[key].load(self.client)
        self.follow_queue()
        self.read_due()

    def follow_queue(self) -> None:
        """The queue on screen is read again when what it shows has changed
        (the state says so), not on a clock."""
        st = self.state or {}
        now = self.current_song()
        mark = (now.get("uri"), now.get("context_uri"), st.get("queue_count"),
                tuple((t or {}).get("uri") for t in st.get("queue_upcoming") or []),
                tuple((t or {}).get("uri") for t in (st.get("spotify_upcoming") or [])[:3]))
        if mark == self.queue_mark or self.changes.busy or self.shown.expecting() or not self.isVisible():
            return
        if self.load_queue():
            self.queue_mark = mark

    def load_queue(self) -> bool:
        """Read the queue where it shows; False when it shows nowhere."""
        views = [q for q in (self.roots["queue"], self.side_queue) if q.isVisible()]
        for q in views:
            q.load(self.client)
        return bool(views)

    def queue_view_in_use(self):
        return self.side_queue if self.side_queue.isAncestorOf(QApplication.focusWidget() or self) else self.roots["queue"]

    # ---------- the play-log pages ----------

    def populate_home(self, result, error) -> None:
        page = self.roots["home"]
        if error is not None:
            page.failed("Home did not load.", error)
            return
        self.load_mixes()
        recent, seen = [], set()
        now = (self.state or {}).get("now") or {}
        for t in ([{**now, "played_at": time.time()}] if now.get("uri") else []) + (result.get("recent") or []):
            if t.get("uri") and t["uri"] not in seen:
                seen.add(t["uri"])
                recent.append(t)
        notes = ["now" if i == 0 and now.get("uri") else ago(t.get("played_at") or 0) for i, t in enumerate(recent)]
        most = [t for t in (result.get("most_played") or []) if t.get("uri")]
        page.show_home(recent, notes, most, [f"{t.get('count', 0)} plays" for t in most],
                       [a for a in (result.get("new_releases") or []) if isinstance(a, dict)], self.lately(recent))

    def load_mixes(self) -> None:
        """The day's mixes for Home: asked of the player once a day (it makes them of the user's own plays)."""
        home, day = self.roots["home"], time.strftime("%Y-%m-%d")
        if not self.cfg.get("with_mixes", True):
            self.mixes_day = None
            home.show_mixes([])
        elif self.mixes_day != day:
            self.mixes_day = day

            def here(result, error) -> None:
                items = [m for m in (result or {}).get("items") or [] if m.get("tracks")] if error is None else []
                if not items:
                    self.mixes_day = None       # too few plays yet, or no answer: the next look at Home asks again
                if self.cfg.get("with_mixes", True):
                    shown = set()               # each mix another picture
                    for m in items:
                        pictures = [p for p in ((t.get("album") or {}).get("image") for t in m["tracks"]) if p]
                        m["image"] = next((p for p in pictures if p not in shown), pictures[0] if pictures else None)
                        shown.add(m["image"])
                    home.show_mixes([{**m, "id": f"{day} {m['id']}"} for m in items])
            self.client.fetch("/api/mixes", here)

    def start_radio(self, t: dict) -> None:
        """This song and what goes with it, from the user's own plays and lists: opened and played."""
        self.flash(f"Making a radio from {t.get('name')}...")

        def here(result, error) -> None:
            tracks = (result or {}).get("tracks") or []
            if error is not None or len(tracks) < 2:
                self.flash(f"No radio from {t.get('name')}. " + (str(error) if error is not None else
                           "Nothing here goes with it yet: play it, or put it in a playlist"), "error")
                return
            self.radios += 1
            mix = {"id": f"radio {self.radios}", "name": f"Radio: {t.get('name')}", "about": "songs of yours that go with it",
                   "tracks": tracks}
            self.open_item("mix", mix)
            self.play_whole(play_all_of(tracks, None, False), False, mix["name"], self.current_page())
        self.client.fetch(f"/api/radio/{quote(t['id'])}", here)

    def lately(self, songs: list) -> list:
        """Where the last songs came from, each once: the playlist or Liked
        Songs they were played from, else their album."""
        lists = {p.get("uri"): p for p in self.library.data["playlists"]}
        out, seen = [], set()
        for t in songs:
            uri = t.get("context_uri") or ""
            album = album_with_id(t.get("album"))
            if uri in lists:
                p = lists[uri]
                key, card = uri, (p.get("name") or "", "playlist", "playlist", p)
            elif uri.endswith(":collection"):
                key, card = "liked", ("Liked Songs", f"{len(self.library.data['liked'])} songs", "liked", {"name": "Liked Songs"})
            elif album.get("id"):
                key, card = album["id"], (album.get("name") or "", artist_names(t), "album",
                                          {**album, "artists": t.get("artist_links") or []})
            else:
                continue
            if key not in seen:
                seen.add(key)
                out.append(card)
        return out[:12]

    def home_folded(self, key: str, fold: bool) -> None:
        """A Home section folded or opened: remembered for the next start."""
        hidden = sorted(self.roots["home"].hidden)
        if hidden != (self.cfg.get("home_hidden") or []) or not self.cfg.get("home_shelves"):
            self.cfg["home_hidden"], self.cfg["home_shelves"] = hidden, True     # (what was folded on the old Home does not count)
            self.save(home_hidden=hidden, home_shelves=True)

    def populate_history(self, result, error) -> None:
        page = self.roots["history"]
        if error is not None:
            page.failed("The history did not load.", error)
            return
        raw = result.get("items") if isinstance(result, dict) else result
        items = [t for t in (raw or []) if isinstance(t, dict) and t.get("uri")]
        page.set_tracks(items, [ago(t.get("played_at") or 0) for t in items], note_label="played")
        page.set_header(f"{len(items)} plays in the last 30 days, newest first")

    def populate_top(self, result, error) -> None:
        page = self.roots["top"]
        if error is not None:
            page.failed("The most played did not load.", error)
            return
        w = (result.get("windows") or {}).get("30") or {}
        tracks = w.get("tracks") or []
        page.set_tracks(tracks, [f"{t.get('count', 0)} plays" for t in tracks], note_label="plays")
        page.set_header("Most played, last 30 days (counted by this app)")

    # ---------- state ----------

    def on_state(self, st) -> None:
        if st is not None and st.get("quitting") and not self.closing:
            self.close()                # the player was quit (the tray, `stop`): the window goes with it
            return
        came_up = st is not None and self.state is None
        reach = st is not None and st.get("online") is not False and bool(st.get("logged_in"))
        back, self.reach = reach and self.reach is False, reach if st is not None else self.reach
        if st is not None:
            st = self.shown.lay_over(st)        # what was pressed stands until the report agrees
        self.state = st
        if st is None:
            self.clear_trouble()                # that the player is gone is the news now
        self.follow_account(st)
        self.say_lost(st)
        now = self.current_song()
        if now.get("uri") and not self.shown.expecting() and not now.get("paused"):
            self.clear_trouble()                # something plays
        self.nowplaying.show_state(st)
        if came_up:
            self.player_came_up()
        elif back:
            self.load_waiting()
        if self.video is not None:
            self.video.on_state(st)
        if st is not None:
            self.follow_library(st)
            if self.setup_card is not None:
                self.setup_card.follow(st)
            if "settings" in self.roots:
                self.roots["settings"].show_account(st)
        self.maybe_setup()
        out = st is not None and not st.get("logged_in")
        for page in self.roots.values():
            page.set_logged_out(out)
        self.song_changed()
        self.follow_queue()

    def say_lost(self, st) -> None:
        """Copies of a song that Spotify did not take back into a playlist,
        found out in the background: said once, by name."""
        lib = (st or {}).get("library")
        if not isinstance(lib, dict) or "lost" not in lib:
            return
        lost = [x for x in lib["lost"] if isinstance(x, dict)]
        new, self.lost_said = [x for x in lost if x not in (self.lost_said or [])], lost
        if new:
            names = {p["id"]: p.get("name") for p in self.library.data["playlists"]}
            more = f" and {len(new) - 1} more" if len(new) > 1 else ""
            self.flash(f"Spotify did not take {new[0].get('name') or 'a song'}{more} back into "
                       f"{names.get(new[0].get('playlist')) or 'its playlist'}", "error")

    def follow_account(self, st) -> None:
        """Logged out, or somebody else logged in: what could be undone, the
        pages and the library of the account before are gone with it."""
        if st is None:
            return
        logged, name = bool(st.get("logged_in")), (st.get("user") or {}).get("name")
        before = self.account
        known = before[1] if before is not None and logged else None    # a new login is told before its name is
        self.account = (logged, name or known)
        if before is None or (before[0] == logged and (not name or not before[1] or name == before[1])):
            return                              # the same, or the name was only learnt now
        if not before[0] and logged:
            self.library_marks = None           # a login: the library comes with the state's own numbers
        self.forget_account()
        self.came_timer.stop()
        if self.band_word.text() == "undo":     # of the account before
            self.flash_until = 0
        self.opened.clear()
        for page in self.page_cache.values():
            self.stack.removeWidget(page)
            page.deleteLater()
        self.page_cache.clear()
        self.history, self.history_at = [], -1
        self.source = self.last_play = None
        for kind in Library.KINDS:
            self.library.put(kind, [])
        self.library.read.clear()
        self.library_due |= set(Library.KINDS)
        for key in ("home", "history", "top"):
            self.roots[key].loaded = False
        self.goto("home")
        self.read_due()

    def song_changed(self) -> None:
        """Everything that shows the playing song, for the state as it is now
        (a report, or a song just chosen here)."""
        now = self.current_song()
        self.update_cover()
        self.refresh_marks()
        self.render_status()
        if now.get("uri") != self.last_now_uri and not self.shown.expecting():      # once it really plays
            self.last_now_uri = now.get("uri")
            if self.page_key() == "home" and not self.opened:
                self.roots["home"].load(self.client)
            self.look_ahead()
        self.render_lyric()
        if self.stage is not None and self.staged:
            self.feed_stage()

    def look_ahead(self) -> None:
        """The coming song's cover and lyrics, ready before it plays."""
        st, now = self.state or {}, self.current_song()
        coming = st.get("queue_next") or next(iter(now.get("next") or []), None)
        if not coming or self.shown.expecting():
            return
        image = (coming.get("album") or {}).get("image")
        if image:
            self.covers.get(larger(image), lambda *_: None)
        if coming.get("id") and coming["id"] not in self.lyrics_cache:
            self.fetch_lyrics(coming)

    def follow_library(self, st: dict) -> None:
        """Which of the library's lists changed since they were read (the
        background player counts the changes of each); an older player says
        only that something did."""
        lib = st.get("library")
        marks = dict(lib.get("changed") or {}) if isinstance(lib, dict) else {"all": st.get("library_updated")}
        if self.library_marks is None:
            self.library_marks = marks
            return
        changed = {k for k, v in marks.items() if v != self.library_marks.get(k)}
        self.library_marks = marks
        if changed:
            self.library_due |= set(Library.KINDS) | {"releases"} if "all" in changed else changed
            self.read_due()

    def read_due(self) -> None:
        """Read what changed, once no change of ours is on its way (a read in
        between would put the old rows back for a moment)."""
        if not self.library_due or self.changes.busy:
            return
        due, self.library_due = self.library_due, set()
        self.library.load([k for k in Library.KINDS if k in due])
        if due & {"liked", "releases"} and self.roots["home"].loaded:
            self.roots["home"].load(self.client)

    def read_again(self, kind: str) -> None:
        self.library_due.add(kind)
        QTimer.singleShot(400, self.read_due)

    def on_library(self, kind: str) -> None:
        """A list of the library is here, or is different now."""
        bucket = {"liked": "tracks", "albums": "albums", "artists": "artists"}.get(kind)
        if bucket:
            self.saved[bucket] = {x["id"] for x in self.library.data[kind] if x.get("id")}
            self.refresh_marks()
        if kind == "in_playlists":
            self.finder_index = None
            self.songs_read()
        else:
            self.library_moved(kind)
        self.warm_timer.start()

    def show_side_playlists(self) -> None:
        page = self.roots["playlists"]
        ordered = page.in_order(self.library.data["playlists"])
        self.side.show_playlists(ordered, page.in_folders(self.cfg.get("folders") or {}, ordered),
                                 self.cfg.get("pinned") or [])
        self.fit_sidebar()

    def player_came_up(self) -> None:
        """The background player answers (at the start, or after it was
        started again): what could not load without it loads now."""
        self.load_waiting()
        self.library.load([k for k in Library.KINDS if k not in self.library.read])
        wanted, self.wanted = self.wanted, None
        if wanted is not None and time.time() - wanted[1] < 30:     # pressed while the player was starting
            wanted[0]()

    def load_waiting(self) -> None:
        """The pages that failed for want of the player, the network or a
        login: that is back."""
        for page in list(self.roots.values()) + list(self.page_cache.values()):
            if getattr(page, "waiting", False):
                page.waiting = False
                page.load(self.client)

    def refresh_kept(self, which) -> None:
        """Opened pages kept for back and forward that `which` picks: the one
        on screen loads again now, the others when they are next shown."""
        for page in list(self.page_cache.values()):
            if which(page):
                if page is self.current_page():
                    page.load(self.client)
                else:
                    page.stale = True

    def refresh_marks(self) -> None:
        now = self.current_song()
        paused = bool(now.get("paused"))
        for page in list(self.roots.values()) + list(self.page_cache.values()):
            page.refresh_marks(now.get("uri"), self.saved["tracks"], paused)
            page.set_playing_here(self.plays_here(page), paused)
        uri = now.get("context_uri")
        self.side.set_playing_from(uri)
        self.roots["playlists"].set_playing_from(uri)

    # ---------- which list plays ----------

    def plays_here(self, page) -> bool:
        """Whether what plays now comes from this page."""
        now = self.current_song()
        if not now.get("uri"):
            return False
        ctx = now.get("context_uri")
        mine = getattr(page, "context_uri", None)
        if ctx:
            return bool(mine) and (ctx == mine or (mine == "liked" and str(ctx).endswith(":collection")))
        src = self.source
        if src is None or now["uri"] not in src["uris"] or src["page"] != self.page_id(page):
            return False
        if isinstance(page, HomePage):          # its play word is for the most played alone
            sent = page.play_all(False)
            return bool(sent) and src["uris"] == set(sent["uris"])
        return True

    def page_id(self, page):
        kind, x = page.page_item()
        if kind:
            return kind, (x or {}).get("id")
        return next((k for k, p in self.roots.items() if p is page), None)

    def source_page(self, page, cmd: dict):
        """Where a play came from, for the lists Spotify does not know (the
        history, a search, a sorted list): remembered here."""
        if page is None or not cmd.get("uris"):
            return None
        return {"page": self.page_id(page), "name": page.page_title, "root": self.page_key(), "trail": self.trail(),
                "uris": set(cmd["uris"]), "list": list(cmd["uris"])}

    def source_of_now(self) -> tuple:
        """(the name of the list that plays, how to go there) or ("", None)."""
        now = self.current_song()
        ctx = str(now.get("context_uri") or "")
        if not now.get("uri"):
            return "", None
        if ctx.endswith(":collection"):
            return "Liked Songs", ("liked", ())
        for kind, lst in (("playlist", "playlists"), ("album", "albums"), ("artist", "artists")):
            if ctx.startswith(f"spotify:{kind}:"):
                x = next((x for x in self.library.data[lst] if x.get("uri") == ctx), None)
                if x is None:
                    page = self.page_cache.get((kind, ctx.split(":")[-1]))
                    x = page.page_item()[1] if page is not None else None
                if x is None and kind == "album" and now.get("album"):
                    x = album_with_id(now["album"])
                if x is None or not x.get("name"):
                    return "", None
                root = {"playlist": "playlists", "album": "albums", "artist": "artists"}[kind]
                return x["name"], (root, ((kind, x),))
        src = self.source
        if not ctx and src is not None and now["uri"] in src["uris"]:
            return src["name"], (src["root"], src["trail"])
        return "", None

    def go_to_source(self) -> None:
        """The list that plays, the cursor on the playing song."""
        name, place = self.source_of_now()
        if not place:
            self.flash("This song plays on its own, not from a list")
            return
        self.visit(*place)
        self.focus_page()
        song = self.current_song()
        uri = song.get("uri")

        def find(tries: int = 20) -> None:
            page = self.current_page()
            table = next(iter(page.tables()), None) if page is not None else None
            if table is None or (page.page_item()[1] or {}).get("id") != (place[1][-1][1].get("id") if place[1] else None):
                return
            m = table.track_model
            if page.filtering() and any(t.get("uri") == uri for t in m.tracks):
                page.clear_filter()                 # it would hide the very song this is about
            row = next((r for r in range(m.rowCount()) if m.track_at(r).get("uri") == uri), None)
            if row is not None:
                table.select(row)
                table.scrollTo(m.index(row, 1), TrackTable.ScrollHint.PositionAtCenter)
            elif tries and not m.rowCount():
                QTimer.singleShot(150, lambda: find(tries - 1))     # still loading
            elif not page.plays_unseen():       # Spotify shows no songs of somebody else's list: nothing to say
                self.flash(f"{song.get('name')} was queued: it is not in this list")
        QTimer.singleShot(0, find)

    def now(self):
        """The playing song with its place in it at this moment (0 while a
        chosen one has not started yet)."""
        t = self.nowplaying.now()
        if t and self.shown.expecting():
            t["position"] = 0
        return t

    def tick(self) -> None:
        if self.shown.expecting():
            if self.shown.overdue():
                name = (self.shown.song or {}).get("name") or "The song"
                self.shown.refused("play_context", self.state)
                self.say_trouble(f"{name} did not start.")
                self.failed_command = self.last_asked
                self.nowplaying.show_state(self.state)
                self.song_changed()
            elif self.state is not None and self.current_song():
                self.position_is_now()          # it has not started: its clock stands at 0:00
                self.state["now"]["position"] = 0
                self.nowplaying.show_state(self.state)
        self.nowplaying.set_wait(self.shown.waiting())
        self.render_status()
        self.render_lyric()
        if self.staged or self.picture == "visuals" and self.stage is not None and not self.stage.isHidden():
            self.feed_stage()

    # ---------- the status band ----------

    def render_status(self) -> None:
        """What lasts (nobody logged in, no network, the player starting)
        before what is playing; a message covers it for a few seconds."""
        if time.time() < self.flash_until:
            return
        st = self.state
        text, word, do, tone = "", "", None, ""
        now = self.current_song()
        if st is None:
            text = self.client.starting()
            self.nowplaying.set_starting(text)      # the bar says the same
            if not text:
                text, word, do = "The player is not running.", "start it", self.action_toggle_play
        elif not st.get("logged_in") and st.get("reading_login"):
            text = "Reading the login: another program has its file open..."
        elif not st.get("logged_in"):
            text, word, do = st.get("login_error") or "Not logged in to Spotify.", "log in", self.show_setup
        elif st.get("online") is False:
            text, tone = "No connection to Spotify. Trying again by itself.", "error"
        elif self.player_is_old():              # it went on running while the app was brought up to date
            text, word, do = ("The player that is running is from before the last update: changes need the new one.",
                              "restart it", self.restart_player)
        elif (st.get("trouble") or {}).get("text") == errors.WORDS["setting_up"]:
            text = st["trouble"]["text"]        # the first start on this PC: nothing is wrong, it takes its time
        elif (st.get("trouble") or {}).get("text"):
            text, tone = st["trouble"]["text"], "error"
            word, do = ("settings", lambda: self.goto("settings")) if st["trouble"].get("kind") == "no_browser" else \
                ("try again", self.action_try_again)
        elif now.get("uri"):
            text = f"{'Paused' if now.get('paused') else 'Playing'} on {now.get('device_name') or 'another device'}"
            name, place = self.source_of_now()
            if place:
                word, do = f"from {name}", self.go_to_source
        elif st.get("ready") is False and st.get("shell_alive"):
            text = "Getting the player ready on this PC..."
        else:
            text = f"Ready to play on {self.cfg.get('device_name', '')}"
        lasting = text if tone or st is None or not st.get("logged_in") else ""
        if lasting != self.lasting_said:
            if lasting or self.lasting_said:        # a screen reader hears the trouble once, and that it is over
                say(self, text)
            self.lasting_said = lasting
        sleep = (st or {}).get("sleep") or {}
        if sleep and st.get("logged_in"):
            left = sleep.get("seconds_left")
            text += "   stops after this song" if left is None else \
                f"   stops in {max(1, round(left / 60))} min" if left >= 60 else f"   stops in {left} s"
        self.show_band(text, word, do, tone)

    def show_band(self, text: str, word: str = "", do=None, tone: str = "", again: bool = False) -> None:
        fm = self.status.fontMetrics()
        room = self.band.width() - 24
        self.band_do = do
        if word:
            shown = fm.elidedText(word, Qt.TextElideMode.ElideRight, max(80, room // 2)).replace("&", "&&")
            if self.band_word.text() != shown:
                self.band_word.setText(shown)
                self.band_word.setAccessibleName(word)
            room -= self.band_word.sizeHint().width()
        self.band_word.setVisible(bool(word))
        self.band_again.setVisible(again)
        if again:
            room -= self.band_again.sizeHint().width()
        two = tone == "error" and fm.horizontalAdvance(text) > room         # why something failed is worth a second line
        if two != self.status.wordWrap():
            self.status.setWordWrap(two)
            self.status.setSizePolicy(QSizePolicy.Policy.Expanding if two else QSizePolicy.Policy.Preferred,
                                      QSizePolicy.Policy.Preferred)
            self.band.layout().setStretch(0, 100 if two else 0)     # the words take the room, not the empty end
        row = thememod.row_height(self.text_size()) + 1
        if self.band.height() != (row + fm.height() if two else row):
            self.band.setFixedHeight(row + fm.height() if two else row)
        shown = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(60, room * (2 if two else 1) - 4 * two * fm.height()))
        if self.status.text() != shown:
            self.status.setText(shown)
        where = "where the music plays: a click opens Devices" if self.current_song().get("uri") else ""
        self.status.setToolTip(thememod.tip_text(text) if shown != text else where)
        for w in (self.band, self.status, self.band_word, self.band_again):
            if (w.property("tone") or "") != tone:
                w.setProperty("tone", tone)
                repolish(w)

    def status_clicked(self) -> None:
        if self.state is not None and not self.state.get("logged_in"):
            self.show_setup()
        else:
            self.goto("devices")
            self.focus_page()

    def flash(self, text: str, kind: str = "note", undo: bool = False, again: bool = False) -> None:
        """A message in the status band for a few seconds, then the playing
        state again. What went wrong stays longer, and no passing word covers
        it; a change comes with its undo, one that did not go through with
        "try again"."""
        text = str(text)
        t = time.time()
        self.messages.append((t, text, kind))
        say(self, text)
        if kind == "note" and not undo and self.flash_kind == "error" and t < self.flash_until:
            return
        self.flash_kind = kind
        self.flash_until = t + (ERROR_S if kind == "error" or again else UNDO_S if undo else NOTE_S)
        self.show_band(text, "undo" if undo else "", self.action_undo if undo else None, "error" if kind == "error" else "",
                       again)
        if self.staged or self.picture == "visuals" and self.stage is not None and not self.stage.isHidden():
            self.stage.say(text)                    # and there: its quiet line does
        if self.mini:
            self.nowplaying.flash(text)             # the band is hidden there: the lyric line says it

    def show_credits(self, t: dict) -> None:
        """Who made a song. Looked up now: MusicBrainz is asked for no song nobody opened the credits of."""
        self.flash(f"Looking up who made {t.get('name')}...")
        self.credits_for = t["id"]

        def here(result, error) -> None:
            if self.credits_for != t["id"] or self.closing:
                return                          # another song's were asked for meanwhile
            if error is not None:
                self.flash(f"No credits for {t.get('name')}. {error}", "error")
                return
            if self.changing:                   # on the way to another size, unseen: no card now
                QTimer.singleShot(50, lambda: here(result, error))
                return
            self.flash_until = 0
            self.render_status()
            CreditsCard(self, t.get("name") or "This song", (result or {}).get("rows") or []).exec()
        self.client.fetch(f"/api/credits/{quote(t['id'])}", here)

    def action_messages(self) -> None:
        MessagesCard(self, list(reversed(self.messages))).exec()

    # ---------- when something does not work ----------

    def on_refused(self, name: str, arg, error) -> None:
        """A command did not go through: what it changed goes back, and why
        is said in words. A song that does not play says so in the bar until
        something does, with the ways on beside it."""
        if self.shown.about_another(name, arg):
            log.info("%s was refused, another song was chosen since: %s", name, error)
            return
        self.shown.refused(name, self.state)
        self.came_timer.stop()                  # why nothing came is known
        if self.state is not None:
            self.nowplaying.show_state(self.state)
        if getattr(error, "kind", "") == "login" and self.state is not None and not self.state.get("logged_in"):
            self.flash_until = 0                    # the band says it already: the way on opens
            QTimer.singleShot(0, self.show_setup)
        elif name in SONG_COMMANDS:
            self.end_burst(send=False)
            self.say_trouble(str(error))
            self.failed_command = (name, arg)
        else:
            self.flash(f"That did not work. {error}", "error")
        self.song_changed()

    def say_trouble(self, text: str) -> None:
        self.trouble = text
        self.messages.append((time.time(), text, "error"))
        say(self, text)
        self.nowplaying.set_trouble(text, [("try_again", "try again"), ("next_track", "next"),
                                           ("clear_trouble", "all right")])

    def clear_trouble(self) -> None:
        self.failed_command = None
        if self.trouble:
            self.trouble = ""
            self.nowplaying.set_trouble("", [])

    def action_clear_trouble(self) -> None:
        self.clear_trouble()

    def action_try_again(self) -> None:
        """What did not go through, once more: the same song, the same skip."""
        name, arg = self.failed_command or (None, None)
        self.clear_trouble()
        if ((self.state or {}).get("trouble") or {}).get("kind") in ("no_browser", "not_ready", "auth"):
            self.client.send("retry_player")
        if name in ("next", "prev"):
            self.skip(name)
        elif name == "play_context" and self.last_play is not None and arg in (None, self.last_play[0]):
            self.play(*self.last_play)
        elif name == "play_queued":
            self.play_queued(arg)
        elif name is not None:
            self.ask(name, arg)
        elif self.current_song().get("uri") and self.current_song().get("paused"):
            self.client.send("play")            # nothing failed here: music that plays is left alone

    def ask(self, name: str, arg=None) -> None:
        """A command that brings a song: kept, in case the song never starts."""
        self.last_asked = self.shown.asked = (name, arg)
        self.client.send(name, arg)

    VERBS = {"Liked": "like", "Unliked": "unlike", "Added": "add", "Removed": "remove", "Moved": "move", "Made": "make",
             "Renamed": "rename", "Described": "describe", "Saved": "save", "Following": "follow", "Unfollowed": "unfollow", "Took": "take",
             "Cleared": "clear", "Put": "put", "Pinned": "pin", "Unpinned": "unpin", "Undo:": "undo:"}

    def player_is_old(self) -> bool:
        return self.state is not None and int(self.state.get("api") or 0) < NEEDS_PLAYER

    def restart_player(self) -> None:
        """The background player ends (this window stays) and starts again
        from the files as they are now."""
        now = self.current_song()
        if now.get("uri") and not now.get("paused") and not self.confirm(
                "Restart the player?", "The music stops for a few seconds. Press play to go on.", "restart it", "not now"):
            return
        self.flash_until = 0

        def told(result, error) -> None:
            if error is not None:
                self.flash(f"The player did not restart. {error}", "error")
                return
            self.flash("Restarting the player...")
            QTimer.singleShot(800, lambda: self.closing or self.start_player())     # the new one waits for the old one's port
        self.client.post("/api/shutdown", {"restart": True}, told)

    def change_failed(self, label: str, error) -> None:
        if self.player_is_old():                # why, and the word that helps, stand in the band
            self.flash_until = 0
            self.render_status()
            return
        first, _, rest = label.partition(" ")
        song = " plays next" in label or " play next" in label      # it starts with a song's name, whatever that is
        what = f"Could not {self.VERBS[first]} {rest}" if first in self.VERBS and not song else f"Not done: {label}"
        n = len(self.changes.trying) if self.changes.again_here else 0
        if n > 1:                               # "try again" is for all of them
            what = f"{n} changes did not go through. {what}"
        self.flash(f"{what}. {error}", "error", again=self.changes.again_here)

    def action_change_again(self) -> None:
        """The change that did not go through, or the rest of it, once more."""
        self.flash_until = 0
        if not self.changes.try_again():
            self.flash("There is nothing to try again")
        self.render_status()

    def action_undo(self, tries: int = 100) -> None:
        self.flash_until = 0                    # what went wrong before is not the news any more
        if self.changes.looking and tries:      # the change just asked for is about to be made: it is the one meant
            QTimer.singleShot(30, lambda: self.closing or self.action_undo(tries - 1))
            return
        if not self.changes.take_back():
            self.flash("Nothing to undo")

    def action_redo(self) -> None:
        self.flash_until = 0
        if not self.changes.make_again():
            self.flash("Nothing to do again")

    def update_cover(self) -> None:
        """The playing song's cover; one in memory shows in the same frame,
        else the old one stays until the new one is here."""
        url = (self.current_song().get("album") or {}).get("image")
        if url == self.cover_url:
            return
        self.cover_url = url
        if not url:
            self.put_cover(None)
            return

        def here(_u, pix, want=url) -> None:
            if self.cover_url == want:
                self.put_cover(pix)
                if pix is None:
                    self.cover_url = None       # it did not come: asked for again with the next report
        self.covers.get(larger(url), here)

    def put_cover(self, pixmap) -> None:
        self.cover_pixmap = pixmap
        self.nowplaying.set_cover(pixmap)
        self.show_side_cover()
        if self.lyrics_dialog is not None:
            self.lyrics_dialog.set_cover(pixmap)
        if self.stage is not None:
            self.stage.set_cover(pixmap)

    def picture_side(self) -> int:
        """How high the panel's picture is: the cover, and just as high the visuals."""
        if self.wide:                           # what the rows of words leave; the one under it keeps its room for the cover, too
            words = self.screen_row.sizeHint().height() + self.foot_row.sizeHint().height()
            return min(self.screen_box.width() - 16, self.screen_box.height() - words - 4 - 2 * self.side_layout.spacing())
        under = self.fontMetrics().height() * 9     # the words over the panel and a few lines of the lyrics
        return min(self.lyrics_side.width() - 16, int(self.height() * 0.4), self.lyrics_side.height() - under)

    def show_side_cover(self) -> None:
        pix = getattr(self, "cover_pixmap", None)
        if not self.side_cover.isVisible() or pix is None:
            self.side_cover.clear()
            return
        side = self.picture_side()
        if side < 48:
            self.side_cover.clear()
            return
        ratio = self.devicePixelRatioF()
        key = (pix.cacheKey(), side, ratio)
        if key == getattr(self, "side_cover_key", None) and not self.side_cover.pixmap().isNull():
            return
        self.side_cover_key = key
        px = round(side * ratio)
        scaled = pix.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        self.side_cover.setPixmap(scaled)

    # ---------- the panel's picture: cover, video or visuals ----------

    def word_row(self, name: str, words: tuple, pressed) -> tuple:
        """A row of words for the panel: (the row, {key: word})."""
        box = WordRow(name)
        row = QHBoxLayout(box)
        row.setContentsMargins(6, 0, 4, 0)
        row.setSpacing(2)
        out = {}
        for key, tip in words:
            w = out[key] = Word(key, f"{name}_{key}")
            w.setToolTip(tip)
            w.clicked.connect(lambda _=False, k=key: pressed(k))
            row.addWidget(w)
        row.addStretch(1)
        box.words = out
        box.setMinimumWidth(1)                  # the words give way before the list does
        box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        return box, out

    def show_screen(self, what: str) -> None:
        """What the panel's picture is. Leaving the video or the visuals stops them."""
        if not self.turn_video(what == "video") and what == "video":
            return                              # its parts are not installed: that was said
        self.picture = what
        if self.boxed() and not self.panel_seen():
            self.flash("No box shows the picture: a click on a box's title gives it one")
        elif not self.boxed() and self.lyrics_side.isHidden() and not self.mini:
            self.action_toggle_lyrics()
        self.place_pictures()

    def place_pictures(self) -> None:
        self.nowplaying.set_video_on(self.video is not None and self.video.on, self.picture == "video")
        self.nowplaying.visuals_word.set_on(self.picture == "visuals")
        self.mini_form()
        self.place_video()
        self.place_screen()
        self.watch_video()

    def place_screen(self) -> None:
        """The panel as `screen` has it: the picture, and the words under it."""
        here = not self.mini and not self.staged
        visuals = self.picture == "visuals"
        for key, w in self.screen_words.items():
            w.set_on(key == self.picture)
        if visuals and here and self.panel_seen():
            stage = self.make_stage()
            if stage.parent() is not self.screen_box:
                self.side_layout.insertWidget(1, stage)
            self.side_layout.setStretchFactor(stage, 1 if self.wide else 0)
            stage.set_small(True, "a click: over the whole window")
            self.fit_screen(stage)
            stage.show()
            self.feed_stage()
        elif self.stage is not None and not self.staged and self.nowplaying.video_host is not self.stage:
            self.stage.stop()
            self.stage.hide()
        keep = self.foot_row.sizePolicy()
        keep.setRetainSizeWhenHidden(bool(self.wide))       # else the cover would stand lower than the visuals do
        self.foot_row.setSizePolicy(keep)
        self.foot_row.setVisible(self.picture != "cover")
        self.foot_row.show_only(("back_one", "name", "on_one", "colours", "larger") if visuals else
                                ("back_one", "on_one", "playlist", "beat", "loop", "fav"))
        self.filter_row.setVisible(self.picture == "video")
        self.show_video_words()
        if visuals and self.stage is not None:
            self.foot_words["name"].set_texts(self.stage.form_names())      # < and > stay where the hand is
            self.foot_words["name"].setText(self.stage.form_name().replace("&", "&&"))
            self.foot_row.fit()
            self.foot_words["colours"].set_on(self.stage.from_cover)
        self.side_cover.setVisible(self.cover_beside())
        self.show_side_cover()

    def fit_screen(self, stage=None) -> None:
        if self.mini or stage is None and (self.picture != "visuals" or self.stage is None or self.staged or self.stage.isHidden()):
            return
        stage = stage or self.stage
        if self.wide:                           # it takes the height there is
            stage.setMinimumHeight(60)
            stage.setMaximumHeight(16777215)
        else:
            stage.setFixedHeight(self.screen_height())

    def arrange_panel(self, wide: bool) -> None:
        """Beside the list (the picture over the words), or over it (Stage: the picture large, the words at its side)."""
        if wide == self.wide:
            return
        if self.wide is not None:               # (from the boxes: these sizes were saved on the way in)
            self.save_sizes()
        self.wide = wide
        self.panel_box.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)
        self.panel_box.setStretch(0, 2 if wide else 0)
        self.panel_box.setStretch(1, 1)
        self.side_cover.setSizePolicy(QSizePolicy.Policy.Ignored,
                                      QSizePolicy.Policy.Ignored if wide else QSizePolicy.Policy.Preferred)
        self.side_layout.setStretchFactor(self.side_cover, 1 if wide else 0)
        self.split.setOrientation(Qt.Orientation.Vertical if wide else Qt.Orientation.Horizontal)
        self.split.insertWidget(0 if wide else 1, self.lyrics_side)
        if wide:                                # the picture comes first: the row of words stays at the top
            self.pagecol.insertWidget(1, self.navbar)
        else:
            self.listcol.insertWidget(0, self.navbar)
        self.split.setStretchFactor(self.split.indexOf(self.listw), 1 if wide else 7)
        self.split.setStretchFactor(self.split.indexOf(self.lyrics_side), 1 if wide else 3)
        self.listw.setMinimumWidth(PAGE_MIN)
        self.split.setSizes(self.kept_sizes("stage_sizes", [420, 400]) if wide else self.kept_sizes("panel_sizes", [640, 420]))
        self.side_cover_key = None

    def show_video_words(self) -> None:
        if self.video is not None and self.picture == "video":
            panel = self.video.panel
            for key, on in (("beat", panel._beat_on), ("loop", panel._loop_video),
                            ("fav", panel.current_video_id() in panel.favourites())):
                self.foot_words[key].set_on(bool(on))
            self.filter_words["filter_name"].set_texts(panel.all_filter_words())
            self.filter_words["filter_name"].setText(panel.filter_words().replace("&", "&&"))
            self.filter_row.fit()
            self.filter_words["turns"].set_on(panel.looping())

    def screen_height(self) -> int:
        """The visuals beside the list: as high as the cover there."""
        return max(80, self.picture_side())

    def cover_beside(self) -> bool:
        return self.picture == "cover" and not self.mini and \
            "bigcover" in (LAYOUT_PARTS.get(self.layout_key) or LAYOUT_PARTS["framed"])

    def foot_pressed(self, what: str) -> None:
        if self.picture == "video" and self.video is not None:
            panel = self.video.panel
            {"back_one": panel.go_prev, "on_one": panel.go_next, "beat": panel._toggle_beat, "loop": panel._toggle_loop_video,
             "playlist": lambda: self.video.show_groups(self, *self.video_look()), "fav": panel.toggle_favourite}.get(what, lambda: None)()
            self.show_video_words()
        elif self.stage is not None:
            {"back_one": lambda: self.stage.next_form(-1), "on_one": lambda: self.stage.next_form(1),
             "name": lambda: self.stage.open_menu(QCursor.pos()), "colours": self.stage.toggle_colours,
             "larger": self.action_visuals}.get(what, lambda: None)()

    def video_look(self) -> tuple:
        """The accent and the scale for the video's own lists: they are part of this window."""
        return self.colours.accent, 1.3 * self.text_size() / thememod.DEFAULT_SIZE

    def filter_pressed(self, what: str) -> None:
        if self.video is None:
            return
        panel = self.video.panel
        if what in ("filter", "filter_name"):
            self.video.show_filters(self, *self.video_look())
        elif what == "turns":
            if not panel.looping() and "[loop]" not in panel._filter_labels:
                self.flash("Tick some filters first: they are what takes turns")
            panel.set_looping(not panel.looping())
        else:
            panel.step_filter(1 if what == "after" else -1)
        self.show_video_words()

    def show_side(self, what: str) -> None:
        """The side panel shows the lyrics or the queue."""
        self.side_shows = what
        self.cfg["side_shows"] = what
        self.save(side_shows=what)
        if self.boxed():
            if what not in self.board.panes:
                self.board.add(what, "page")
            return
        if self.lyrics_side.isHidden():
            self.action_toggle_lyrics()
        self.place_side()

    def place_side(self) -> None:
        if self.boxed():                        # each has a box of its own, or none
            self.queue_mark = None
            QTimer.singleShot(0, self.follow_queue)
            self.fit_bar_lyric()
            return
        queue = self.side_shows == "queue"
        self.lyrics.setVisible(not queue)
        self.side_queue.setVisible(queue)
        for key, w in self.side_words.items():
            w.set_on(key == self.side_shows)
        self.follow_word.setVisible(not queue and not self.lyrics.following)
        if queue:
            self.queue_mark = None
            QTimer.singleShot(0, self.follow_queue)
        self.fit_bar_lyric()

    def fit_bar_lyric(self) -> None:
        """The lyric line in the bar: not while the panel beside the list
        shows the same line larger."""
        beside = ("lyrics" in self.board.panes if self.boxed() else
                  not self.lyrics_side.isHidden() and self.side_shows == "lyrics") and not self.mini
        self.nowplaying.set_lyric_line(bool(self.cfg.get("bar_lyric", True)) and not beside)

    # ---------- lyrics ----------

    def fetch_lyrics(self, t: dict) -> None:
        if t["id"] in self.lyrics_loading:
            return
        self.lyrics_loading[t["id"]] = time.time()
        artists = json.dumps([a.get("name", "") if isinstance(a, dict) else str(a) for a in t.get("artists") or []])
        path = (f"/api/lyrics?id={quote(t['id'])}&name={quote(t.get('name') or '')}&artists={quote(artists)}"
                f"&album={quote((t.get('album') or {}).get('name') or '')}&duration={int(t.get('duration') or 0)}")
        self.client.fetch(path, lambda r, err, tid=t["id"]: self.on_lyrics(tid, r, err))

    def lyrics_again(self) -> None:
        """The word "try again" in the lyrics' place."""
        t = self.now()
        if t and t.get("id"):
            self.lyrics_cache.pop(t["id"], None)
            self.render_lyric()

    def lyric_panels(self) -> list:
        return [p for p in (self.lyrics, self.nowplaying.big, self.lyrics_dialog.panel if self.lyrics_dialog else None,
                            self.stage.lyrics if self.staged else None)
                if p is not None]

    def render_lyric(self) -> None:
        t = self.now()
        if not t or not t.get("id"):
            self.nowplaying.set_lyric("")
            for panel in self.lyric_panels():
                panel.set_lines(("", "nothing"), [], "Play a song to see its lyrics." if self.state is not None else "")
            if self.staged:
                self.stage.set_lyric("", "")
            return
        if is_spoken(t):                        # no lyrics are asked for
            self.nowplaying.set_lyric("")
            for panel in self.lyric_panels():
                panel.set_lines((t["id"], "spoken"), [], "An episode has no lyrics.")
            if self.staged:
                self.stage.set_lyric("", "")
            return
        e = self.lyrics_cache.get(t["id"])
        if e is not None and e.get("status") == "error" and time.time() - e.get("at", 0) > LYRICS_RETRY_S:
            e = None                            # a lookup that failed a while ago is tried again
        if e is None:
            self.fetch_lyrics(t)
            waited = time.time() - self.lyrics_loading.get(t["id"], time.time())
            if waited * 1000 >= LYRICS_QUIET_MS or self.lyrics.key is None:
                for panel in self.lyric_panels():
                    panel.set_lines((t["id"], "loading"), [], "Looking for the lyrics...")
            elif self.lyrics.key[0] != t["id"]:
                for panel in self.lyric_panels():
                    panel.set_lines((t["id"], "soon"), [], "")
            self.nowplaying.set_lyric("")
            if self.staged:
                self.stage.set_lyric("", "")
            return
        synced = e.get("synced")
        idx = None
        after = ""
        if synced:
            at = t["position"] + (e.get("offset_ms") or 0) + LYRICS_LEAD_MS
            idx = lyric_index(synced, at)
            self.nowplaying.set_lyric((synced[idx][1] if idx >= 0 else "") or "...")
            after = synced[idx + 1][1] if idx + 1 < len(synced) else ""
            lines = [(ms, line) for ms, line in synced]
            if not t.get("paused") and idx + 1 < len(synced) and not self.shown.expecting():
                # the next line exactly when it is due (the 250 ms tick alone made
                # every line up to a quarter of a second late)
                self.lyric_timer.start(max(5, int(synced[idx + 1][0] - at) + 2))
        else:
            self.nowplaying.set_lyric("")
            lines = [(None, line) for line in (e.get("plain") or [])]
        message, word = "", ""
        if not lines:
            message = {"instrumental": "An instrumental.", "none": "No lyrics found for this song.",
                       "error": "The lyrics could not be looked up."}.get(e.get("status"), "")
            word = "try again" if e.get("status") == "error" else ""
        for panel in self.lyric_panels():
            panel.set_paused(bool(t.get("paused")))     # read ahead while paused, it stays where it was read to
            panel.set_lines((t["id"], e.get("status"), e.get("offset_ms")), lines, message, word)
            if idx is not None:
                panel.set_current(idx)
        if self.staged:
            self.stage.set_lyric(synced[idx][1] if synced and idx is not None and idx >= 0 else "", after)
        if self.lyrics_dialog is not None:
            self.lyrics_dialog.show_song(t, e)

    def seek_ms(self, ms: int) -> None:
        """To a line of the lyrics: where it is sung, the timing the user set
        for this song counted in; a paused song goes on from there."""
        t = self.now()
        if t and t.get("duration"):
            nudge = (self.lyrics_cache.get(t.get("id")) or {}).get("offset_ms") or 0
            self.seek_fraction((ms - nudge) / t["duration"])
            if t.get("paused"):
                self.action_toggle_play()

    def nudge_lyrics(self, delta: int) -> None:
        t = self.now()
        e = self.lyrics_cache.get(t["id"]) if t and t.get("id") else None
        if not e or not e.get("synced"):
            self.flash("No synced lyrics to adjust")
            return
        e["offset_ms"] = (e.get("offset_ms") or 0) + delta
        if self.lyrics_dialog is not None:
            self.lyrics_dialog.show_song(t, e)          # said where it was pressed, too
        self.flash(f"Lyrics {abs(delta) / 1000:g} s {'sooner' if delta > 0 else 'later'} "
                   f"(timing for this song {e['offset_ms'] / 1000:+.2f} s)")
        self.pending_offsets[t["id"]] = e["offset_ms"]
        self.offset_timer.start()
        self.render_lyric()

    def save_lyrics_offset(self) -> None:
        pending, self.pending_offsets = self.pending_offsets, {}
        for tid, offset in pending.items():
            self.client.post("/api/lyrics/offset", {"id": tid, "offset_ms": offset}, lambda r, e: None)

    def on_lyrics(self, tid, result, error) -> None:
        self.lyrics_loading.pop(tid, None)
        result = result if error is None and isinstance(result, dict) else {"status": "error"}
        if result.get("status") == "error":     # when, in any case: without it the same song was asked for without end
            result = {**result, "at": time.time()}
        self.lyrics_cache[tid] = result
        if (self.now() or {}).get("id") == tid:
            self.render_lyric()                 # in the frame they arrive, not at the next tick

    # ---------- keys ----------

    def eventFilter(self, obj, event) -> bool:
        """Sees every event of the app (installed on QApplication), so the
        ones it does not want leave after one identity check: comparing
        against QEvent.Type members looked up each time cost about 20 ms of
        the start and a little on every mouse move."""
        t = event.type()
        if t is not _KEY_PRESS and t is not _FOCUS_IN and t is not _FOCUS_OUT and t is not _MOUSE_PRESS \
                and t is not _WHEEL and t is not _MOUSE_DOUBLE:
            return False
        if t is _KEY_PRESS:
            if QApplication.activePopupWidget() is not None:
                return False            # an open menu takes its own keys (Down, Enter, Esc)
            if isinstance(obj, QWidget) and obj.window() is not self:
                return False            # a dialog's or the lyrics window's keys are its own
            focus = QApplication.focusWidget()
            active = QApplication.activeWindow()
            if (focus is not None and focus.window() is not self) or (active is not None and active is not self):
                return False            # also when nothing in the other window takes the focus
            if self.staged:
                return False            # the visuals take their own keys (and hand on the player's)
            name = keymod.key_name(event)
            page = self.current_page()
            if name in ("tab", "shift+tab") and isinstance(page, SettingsPage) and not self.mini \
                    and page.isAncestorOf(focus or self):
                page.step_focus(1 if name == "tab" else -1)         # a form: Tab goes through it
                return True
            if isinstance(focus, QLineEdit):
                if name == "escape" or (name == "backspace" and not focus.text() and not event.isAutoRepeat()):
                    self.leave_box(focus, clear=name == "backspace")
                    return True
                if name == "tab" and focus.objectName() in ("filter", "search-box") and page is not None \
                        and not (page.rows() if isinstance(page, SearchPage) else page.has_rows()):
                    return True                     # no row to go to
                if (focus.objectName() == "filter" and name in ("enter", "down", "tab")) or \
                        (focus.objectName() == "search-box" and name in ("down", "tab")):
                    self.leave_box(focus)           # into the list, the filter kept
                    return True
                if name in self.keymap.get("quit", []):
                    self.close()
                    return True
                return False
            if name:
                self.note_hand(name)
                action = keymod.action_for(self.keymap, name)
                self.holding = event.isAutoRepeat()
                if self.holding and action not in HELD_KEYS and not (self.mini and name in ("left", "right", "a", "d")):
                    return bool(action)         # held down: a switch does not flip back and forth
                if self.player_key(name, action):
                    return True
                if action:
                    self.run_action(action)
                    return True
        elif t is _FOCUS_IN or t is _FOCUS_OUT:
            QTimer.singleShot(0, self.mark_inside)
        elif t is _MOUSE_DOUBLE:
            # the second half of the double click whose first half opened something here (a click of its own
            # somewhere else is a press, and counts)
            if time.time() < self.deaf_until and event.button() == Qt.MouseButton.LeftButton \
                    and isinstance(obj, QWidget) and self.stack.isAncestorOf(obj):
                self.double_eaten = True
                return True
            return False
        elif t is _WHEEL:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier and isinstance(obj, QWidget) \
                    and obj.window() is self and not self.staged:
                self.wheel_text(event)
                return True
            if self.mini and self.nowplaying.form == "tall" and isinstance(obj, QWidget) and self.nowplaying.on_picture(obj):
                self.nowplaying.wheelEvent(event)       # the picture is most of this window: the wheel is the volume there
                return True
            return False
        elif self.double_eaten:
            self.double_eaten = False           # a new press
            return self.eventFilter(obj, event)
        elif event.button() == Qt.MouseButton.LeftButton and obj in (self.sidebar.viewport(), self.tabs.viewport()):
            lst = self.sidebar if obj is self.sidebar.viewport() else self.tabs
            self.pressed_row[lst] = lst.currentRow()     # nav_clicked tells a re-click from a new choice
        elif event.button() in (Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton) \
                and isinstance(obj, QWidget) and obj.window() is self:
            if event.button() == Qt.MouseButton.BackButton:        # the mouse's own back and forward buttons
                self.history_back()
            else:
                self.history_forward()
            return True
        return super().eventFilter(obj, event)

    def say_after(self, action: str) -> None:
        """What a key did to the player, for a screen reader (what the screen
        shows without words of its own)."""
        now = self.current_song()
        if action in ("next_track", "prev_track") and now.get("name"):
            say(self, f"{now['name']} by {artist_names(now)}")
        elif action == "toggle_play" and now.get("uri"):
            say(self, "paused" if now.get("paused") else "playing")
        elif action in ("volume_up", "volume_down") and now.get("volume") is not None:
            say(self, f"volume {now['volume']}")

    def wheel_text(self, event) -> None:
        """Ctrl and the wheel: the text size, one step a notch, not more than
        the restyling can follow."""
        self.wheel_sum = getattr(self, "wheel_sum", 0) + event.angleDelta().y()
        steps = int(self.wheel_sum / 120)
        if steps:
            self.wheel_sum -= steps * 120
            sizes = thememod.TEXT_SIZES
            want = max(sizes[0], min(sizes[-1], self.text_size() + self.wheel_steps + steps))
            self.wheel_steps = want - self.text_size()
            self.flash(f"Text size {want}")
            self.zoom.to(want, self.text_size(), self.zoom_parts, QColor(self.colours.background))
            self.wheel_timer.start()

    def zoom_parts(self) -> list:
        """What holds text, and whether it stands in the middle: the cover, the video and the visuals keep their size."""
        if self.mini:
            return []
        middle = [self.sidebar, self.side, self.pagew, self.lyrics, self.side_queue] if self.boxed() else \
            [self.sidew, self.tabs, self.listw, self.side_row, self.lyrics, self.side_queue]
        return [(w, w is self.lyrics) for w in (*middle, self.nowplaying)]

    def wheel_rested(self) -> None:
        try:
            self.text_by_wheel()
        finally:
            self.zoom.over_soon()

    def text_by_wheel(self) -> None:
        steps, self.wheel_steps = self.wheel_steps, 0
        if steps:
            self.resize_text(steps)

    def player_key(self, name: str, action) -> bool:
        """The mini-player has no list, so its keys act on the player: the
        move keys seek and change the volume, the search key switches
        shuffle, the item menu key cycles repeat, open plays or pauses, back
        leaves. True if the key was used. (The main window has no such mode:
        the mouse and Shift + the move keys seek and change the volume.)"""
        if not self.mini:
            return False
        if action in ("up", "down"):
            self.volume_by(int(self.cfg.get("volume_step", 5)) * (1 if action == "up" else -1))
            return True
        if action in ("back", "open") and name in ("left", "right", "a", "d"):
            self.seek_by(SEEK_MS if name in ("right", "d") else -SEEK_MS)
            return True
        if action in ("back", "mini_player"):
            self.leave_mini()
            return True
        if action == "search":
            self.action_toggle_shuffle()
            return True
        if action == "item_menu":
            self.action_cycle_repeat()
            return True
        if action == "open":
            self.action_toggle_play()
            return True
        return False

    def note_hand(self, name: str) -> None:
        hand = "left" if name in keymod.LEFT_KEYS - keymod.RIGHT_KEYS else \
            "right" if name in keymod.RIGHT_KEYS - keymod.LEFT_KEYS else None
        if hand and hand != self.hand:
            self.hand = hand
            self.render_hints()
            self.set_tips()                 # the tooltips name the keys of the hand in use
            self.nowplaying.set_tips(self.key_words)

    def render_hints(self) -> None:
        parts = []
        for action, label in HINTS:
            ks = keymod.hand_keys(self.keymap, action, self.hand)[:1]
            if ks:
                parts.append(f"{keymod.keycap(ks[0])}  {label}")
        self.hint_parts = parts
        self.fit_hints()

    def fit_hints(self) -> None:
        """As many hints as the row has room for, whole ones only."""
        parts = list(getattr(self, "hint_parts", []))
        fm = self.hints.fontMetrics()
        room = max(0, (self.centralWidget().width() if self.centralWidget() else self.width()) - 20)
        while len(parts) > 1 and fm.horizontalAdvance("     ".join(parts)) > room:
            parts.pop()
        self.hints.setText("     ".join(parts))

    def fit_tabs(self) -> None:
        """The tab row as tall as its names need when they wrap."""
        if not self.tabs.isVisible() or not self.tabs.count():
            return
        self.tabs.doItemsLayout()
        bottom = max(self.tabs.visualItemRect(self.tabs.item(i)).bottom() for i in range(self.tabs.count()))
        if self.tabs.height() != bottom + 2:
            self.tabs.setFixedHeight(bottom + 2)
            QTimer.singleShot(0, self.fit_tabs)         # its width settles with the layout: once more then

    def leave_box(self, box: QLineEdit, clear: bool = False) -> None:
        """Out of a text box, back to the list. The filter stays as typed
        (Esc on the list clears it); Backspace on an empty box clears it."""
        page = self.current_page()
        if box.objectName() == "filter" and page is not None and (clear or not box.text()):
            page.clear_filter()
        if box.objectName() == "search-box" and page is self.roots["search"] and not page.rows() and self.history_at > 0:
            self.history_back()         # nothing found to go to: back to where Search was called from
            return
        if page and page.main_widget() is not None and page.main_widget().isVisible():
            page.focus_main()
        if QApplication.focusWidget() is box or not page or page.main_widget() is None:
            self.nav().setFocus()       # nothing in the page to go to (an empty search): the page list
        self.mark_inside()

    def run_action(self, action: str) -> None:
        fn = getattr(self, f"action_{action}", None)
        if fn is None:
            self.flash(f"{action.replace('_', ' ')}: not built yet in the desktop app")
            return
        fn()
        self.say_after(action)

    # ---------- moving and opening ----------

    def action_up(self) -> None:
        self.move_in_focus(-1)

    def action_down(self) -> None:
        self.move_in_focus(1)

    def past_hidden(self, row: int, delta: int) -> int:
        """The next page's row from here, over those that are switched off."""
        while 0 <= row < self.sidebar.count() and self.sidebar.isRowHidden(row):
            row += delta
        return row

    def show_extras(self) -> None:
        """The pages beside music that are switched on; the search asks for the same kinds."""
        off = {page for page, key in EXTRAS.items() if not self.cfg.get(key, True)}
        for row, (key, _name) in enumerate(PAGES):
            for view in (self.sidebar, self.tabs):
                view.setRowHidden(row, key in off)
        self.roots["search"].KINDS = SearchPage.KINDS + [
            (kind, name) for page, kind, name in (("podcasts", "show", "Podcasts"), ("audiobooks", "audiobook", "Audiobooks"))
            if page not in off]
        search = self.roots["search"]
        search.answers.clear()
        kinds = {kind for kind, _name in search.KINDS}
        if set(search.results) - kinds:
            search.results = {k: r for k, r in search.results.items() if k in kinds}
            search.rebuild(keep=True)
        if self.page_key() in off and self.history:
            self.goto("home")
        gone = {"show" if "podcasts" in off else "", "audiobook" if "audiobooks" in off else ""}
        kept = [p for p in self.history if p[0] not in off and not any(k in gone for k, _x in p[1])]
        if len(kept) != len(self.history):      # back does not lead to them either
            here = self.history[self.history_at] if 0 <= self.history_at < len(self.history) else None
            self.history = kept
            self.history_at = next((i for i in range(len(kept) - 1, -1, -1) if kept[i] is here), len(kept) - 1)
            self.render_nav()
        self.fit_sidebar()
        self.fit_tabs()

    def move_in_focus(self, delta: int) -> None:
        """A row up or down where the keys are: the pages, the playlists under
        them (one goes on into the other), or the page's list. A held key
        stops at the ends; a press there goes round."""
        w = QApplication.focusWidget()
        page = self.page_in_use()
        if w is self.side:
            if not self.side.move(delta) and not self.holding:
                if not self.sidebar.isVisible():        # (boxes without the names of the pages): round again
                    self.side.setCurrentRow(self.side.count() - 1 if delta < 0 else 0)
                    return
                self.side.setCurrentRow(-1)
                self.sidebar.setFocus()
                self.sidebar.setCurrentRow(self.sidebar.count() - 1 if delta < 0 else 0)
            return
        if w is self.tabs:
            n = self.tabs.count()
            row = self.past_hidden(self.tabs.currentRow() + delta, delta)
            if 0 <= row < n or not self.holding:
                self.tabs.setCurrentRow(row % n)
            return
        if w is self.sidebar or w is None or page is None or not page.isAncestorOf(w):
            n, row = self.sidebar.count(), self.past_hidden(self.sidebar.currentRow() + delta, delta)
            self.sidebar.setFocus()
            if 0 <= row < n:
                self.sidebar.setCurrentRow(row)
            elif self.side.isVisible() and self.side.count():
                self.side.setFocus()
                self.side.setCurrentRow(0 if delta > 0 else self.side.count() - 1)
            elif not self.holding:
                self.sidebar.setCurrentRow(row % n)
            return
        if self.holding and self.at_end(page, w, delta):
            return
        if isinstance(w, QAbstractScrollArea):
            self.scroller.stop(w)               # a glide under way must not run on past the row chosen now
        page.move(delta)

    @staticmethod
    def at_end(page, w, delta: int) -> bool:
        """The cursor is on the last (first) row of a page that is one list."""
        if len(page.mouse_widgets()) != 1 or w is not page.main_widget():
            return False
        if isinstance(w, TrackTable):
            return w.current_row() == (w.track_model.rowCount() - 1 if delta > 0 else 0)
        if isinstance(w, QListWidget):
            rows = shown_rows(w)
            return bool(rows) and w.currentRow() == rows[-1 if delta > 0 else 0]
        if isinstance(w, QTreeWidget):
            items = page.rows() if isinstance(page, SearchPage) else shown_items(w)
            return bool(items) and w.currentItem() is items[-1 if delta > 0 else 0]
        return False

    def action_open(self) -> None:
        w = QApplication.focusWidget()
        page = self.page_in_use()
        if w is self.side:
            self.side.act_on()
            return
        if w is self.sidebar or w is None or page is None or not page.isAncestorOf(w):
            self.focus_page()
            return
        if isinstance(w, TrackTable) and w.selecting:
            w.flip(w.current_row())
            return
        if page.press_first_word():             # no rows: the first thing the page's message offers
            return
        self.open_result(page.open_current())

    def action_back(self) -> None:
        """One step out at a time: marking songs, several chosen ones, the
        filter, the opened page (back in the history, where it was opened
        from as a rule), Search (to where it was called from), then the
        sidebar, and at last the full screen."""
        w = QApplication.focusWidget()
        page = self.current_page()
        inside = page is not None and page.isAncestorOf(w or page)
        if isinstance(w, TrackTable) and (w.selecting or len(w.chosen_rows()) > 1):
            self.stop_selecting(w)
        elif inside and page.filtering():
            page.clear_filter()             # first the filter goes, then the page
            page.focus_main()
            self.flash("Filter cleared")
        elif self.opened and inside:
            up = (self.page_key(), self.trail()[:-1])
            if self.history_at > 0 and self.same_place(self.history[self.history_at - 1], up):
                self.history_back()     # the place before is the one above: forward stays possible
            else:
                self.visit(*up)         # else up the trail, never down into an older, deeper place
        elif inside and page is self.roots["search"] and self.history_at > 0:
            self.history_back()
        elif w is not self.nav():
            self.nav().setFocus()               # the page names: the sidebar, or the row along the top
            self.mark_inside()
        elif self.isFullScreen():
            self.action_full_screen()

    # ---------- choosing several songs ----------

    def start_selecting(self, table) -> None:
        """Marking songs by key: Enter marks, the item menu acts on them all."""
        table.setFocus()
        table.set_selecting(True)
        self.on_chosen(len(table.chosen_rows()), table)

    def stop_selecting(self, table) -> None:
        table.set_selecting(False)
        self.flash("Selection ended")

    def on_chosen(self, n: int, table=None) -> None:
        table = table or QApplication.focusWidget()
        if isinstance(table, TrackTable) and table.selecting:
            self.flash(f"{n} song{'' if n == 1 else 's'} marked. {self.key_words('open')} marks a song or takes the mark "
                       f"away, {self.key_words('item_menu')} opens the menu for all of them, {self.key_words('back')} "
                       "ends it")
        elif n > 1:
            self.flash(f"{n} songs chosen: right-click for what to do with them, or drag them somewhere")

    # ---------- playing a whole page ----------

    def page_action(self, page, action: str) -> None:
        if action == "play" and self.plays_here(page):
            self.action_toggle_play()           # this very list: pause, or go on where it was
        elif action in ("play", "shuffle"):
            self.play_all(page, action == "shuffle")
        elif action == "see_all":               # Home's recently played: all of it is History
            self.goto("history")
            self.focus_page()
        elif action == "clear_queue":
            self.queue_clear()
        elif action == "new_playlist":
            self.new_playlist()
        elif action == "older":
            page.load_more()
        elif action == "size":
            sizes = list(RowDelegate.SCALES)
            self.change_setting("picture_size", sizes[(sizes.index(RowDelegate.size) + 1) % len(sizes)])
        elif action == "sort":
            page.sort_next()                    # the word itself says the new order
        elif action.startswith("search:"):
            self.search_for(action[7:])

    def search_for(self, text: str) -> None:
        self.action_search()
        self.roots["search"].box.setText(text)
        self.roots["search"].run()

    def play_all(self, page, shuffle: bool) -> None:
        """The page's play or shuffle word: the whole list, as the page says
        (play_all), with the shuffle state to match."""
        cmd = page.play_all(shuffle)
        if not cmd or (page.loaded and page.tables() and not page.has_rows() and not getattr(page, "plays_unseen", bool)()):
            self.flash("Nothing to play here")
            return
        self.play_whole(cmd, shuffle, page.page_title, page)

    def play_whole(self, cmd: dict, shuffle: bool, what: str, page=None) -> None:
        """Start a list and set shuffle to match: the command carries the
        shuffle flag and the background player applies both at once."""
        cmd = {**cmd, "shuffle": shuffle}
        uri = cmd.get("offset_uri") or (cmd["uris"][cmd.get("offset") or 0] if cmd.get("uris") else None)
        first = None
        if uri:                                 # known here: it shows at once
            tables = page.tables() if page is not None else []
            songs = [t for tb in tables for t in tb.track_model.tracks] or self.library.data["liked"]
            first = next((t for t in songs if t.get("uri") == uri), None)
        source = self.source_page(page, cmd) if page is not None else None
        self.play(cmd, first, source)
        whole = 0
        if cmd.get("uris") and page is not None and page.tables():
            whole = len((page.top_model if isinstance(page, HomePage) else page.tables()[0].track_model).tracks)
        part = f", {len(cmd['uris'])} of its {whole} songs" if whole > len(cmd.get("uris") or ()) else ""
        self.flash_until = 0
        self.flash(f"{'Shuffling' if shuffle else 'Playing'} {what}{part}")

    def play(self, cmd: dict, track: dict = None, source: dict = None) -> None:
        """Start music. The chosen song shows in this frame; Spotify's answer
        follows (shown.Shown), and trouble is said in the bar."""
        self.last_play = (cmd, track, source)
        self.clear_trouble()
        if self.state is None:
            self.start_player(lambda: self.play(cmd, track, source))
            return
        self.end_burst(send=False)
        if source is not None or cmd.get("uris"):   # a few songs of their own: not from the list before them
            self.source = source
        self.ask("play_context", cmd)
        now = self.state.get("now")
        if now and "shuffle" in cmd:
            was, now["shuffle"] = bool(now.get("shuffle")), bool(cmd["shuffle"])
            self.shown.hold("shuffle", now["shuffle"], was, with_song=True)
        if track is not None:
            uris = cmd.get("uris") or []
            self.show_coming_song({**track, "context_uri": cmd.get("context_uri"),
                                   "next": [], "prev": [{}] if uris and (cmd.get("offset") or 0) > 0 else []})

    def start_player(self, then=None) -> None:
        """The background player is not running (yet): start it, and do what
        was pressed as soon as it answers."""
        if then is not None:
            self.wanted = (then, time.time())
        if not self.client.starting():
            self.client.start_daemon_again()
        self.render_status()

    # ---------- playback ----------

    def action_toggle_play(self) -> None:
        if self.state is None:
            self.start_player(lambda: self.client.send("play"))
            return
        if self.trouble and (self.failed_command or ("",))[0] in ("play_context", "play_queued"):
            self.action_try_again()         # the song that did not start is what is wanted, not the old one
            return
        self.clear_trouble()
        if not self.current_song().get("uri"):      # Spotify goes on where it was last, if it knows of anything
            self.client.send("toggle")
            self.flash("Starting...")
            self.came_timer.start()
            return
        now = (self.state or {}).get("now")
        resting = bool(now and now.get("resting"))      # where the music stopped last time: it takes a moment to start
        self.client.send(("play" if now.get("paused") else "pause")
                         if resting or self.shown.expecting() else "toggle")     # (on its way: what is meant, not "the other")
        if resting and now.get("paused"):
            self.flash("Starting...")
        if now and now.get("uri"):
            at = self.now()["position"]             # where it is at this moment, before the word changes
            now["paused"] = not now.get("paused")
            self.shown.hold("paused", now["paused"], not now["paused"], for_s=SONG_S if resting and not now["paused"] else HOLD_S)
            now["position"] = at
            self.position_is_now()
            self.nowplaying.show_state(self.state)
            self.refresh_marks()            # the playing row's mark follows at once
            if self.video is not None:
                self.video.on_state(self.state)     # the video stops (or goes on) with the press, too

    def nothing_came(self) -> None:
        if self.state is not None and self.state.get("logged_in") and not self.current_song().get("uri") \
                and not self.trouble and not self.closing:
            self.flash("Spotify has nothing to go on with: pick a song in Liked Songs, a playlist or Search", "error")

    def plays_something(self) -> bool:
        """For the words that change the playing song: without one they say so."""
        if self.current_song().get("uri"):
            return True
        self.flash("Nothing is playing yet")
        self.nowplaying.show_state(self.state, fresh=False)     # a bar that was dragged goes back
        return False

    def action_next_track(self) -> None:
        self.skip("next")

    def action_prev_track(self) -> None:
        self.skip("prev")

    def skip(self, which: str) -> None:
        """Next or previous. The first press skips at once. More presses soon
        after only move what is shown; when they stop, one jump goes to where
        they ended (every skip sent on its own made the player load each song
        on the way, and the bar flicker through them)."""
        self.clear_trouble()
        if not self.plays_something():
            return
        quick = self.burst_timer.isActive()
        self.burst_way = (self.burst_way if quick else 0) + (1 if which == "next" else -1)
        now = self.current_song()
        coming = self.coming_song(which)
        if coming is None:                      # beyond what is known here: a plain skip, shown as it comes
            self.end_burst(send=quick)
            self.ask(which)
            self.flash("Next song..." if which == "next" else "Previous song...")
            return
        jump = coming.pop("jump", None)
        self.show_coming_song(coming)
        if quick:
            self.burst = coming
        elif jump:
            self.ask("skip_to", {"uri": jump, "way": "prev"})
        else:
            self.ask(which)
        if now.get("uri"):
            self.burst_timer.start()

    def end_burst(self, send: bool = True) -> None:
        self.burst_timer.stop()
        target, self.burst = self.burst, None
        if target is None or not send:
            return
        src = self.source
        if not target.get("context_uri") and src is not None and target["uri"] in src["list"]:
            at = src["list"].index(target["uri"])       # a plain list: it goes on from there, not that one song alone
            self.ask("play_context", {"uris": src["list"], "offset": at})
        else:
            self.ask("skip_to", {"uri": target["uri"], "way": "next" if self.burst_way > 0 else "prev"})

    def coming_song(self, which: str):
        """The song a skip brings, as the bar will show it: the player knows
        the next and previous songs, the app its own queue. Previous after a
        few seconds into a song starts it again, as Spotify does; with
        nothing before it, the song heard last. None: not known here."""
        now = self.current_song()
        if not now.get("uri"):
            return None
        after, before = [t for t in now.get("next") or [] if t.get("uri")], \
            [t for t in now.get("prev") or [] if t.get("uri")]
        # the player itself knows only the next two; Spotify's own list, read once per song, goes on from there
        further = [t for t in self.state.get("spotify_upcoming") or [] if t and t.get("uri")]
        known = [t["uri"] for t in further]
        last = after[-1]["uri"] if after else now["uri"]
        if last in known:
            after += further[known.index(last) + 1:]
        if which == "prev" and (self.now() or {}).get("position", 0) > 3000:
            return dict(now)
        jump = None
        if which == "next":
            queued = self.state.get("queue_next")          # the app's own queue plays first
            if queued:
                coming = dict(queued)
                upcoming = list(self.state.get("queue_upcoming") or [])
                self.state["queue_next"] = upcoming[1] if len(upcoming) > 1 else None
                self.state["queue_upcoming"] = upcoming[1:]
            elif after:
                coming, after = dict(after[0]), after[1:]
            else:
                return None
            before = before + [now]
        else:
            if before:
                coming, before = dict(before[-1]), before[:-1]
            else:
                heard = [t for t in self.state.get("history") or [] if t.get("uri") and t["uri"] != now["uri"]]
                if not heard or now.get("prev"):
                    return None
                coming = dict(heard[-1])
                jump = coming["uri"]
            after = [now] + after
        coming.setdefault("context_uri", now.get("context_uri"))
        coming["next"], coming["prev"] = after, before      # a second quick press lands right too
        if jump:
            coming["jump"] = jump
        return coming

    def show_coming_song(self, coming: dict) -> None:
        """A song chosen or skipped to, in the bar and on its row before
        Spotify confirms it."""
        now = self.current_song()
        coming = dict(coming)
        album = dict(coming.get("album") or {})
        if not album.get("image"):              # no picture known: the old one stays until the real state
            album["image"] = (now.get("album") or {}).get("image")
        coming["album"] = album
        coming.update({k: now.get(k) for k in ("shuffle", "repeat_mode", "volume", "device_name", "device_id", "local")})
        if not now:
            coming.update(device_name=self.cfg.get("device_name"), local=True, volume=self.state.get("volume"),
                          shuffle=False, repeat_mode=0)
        coming.update(paused=False, position=0, fetched_at=time.time())
        coming["liked"] = bool(coming.get("liked")) or coming.get("id") in self.saved["tracks"]
        if coming.get("uri") != now.get("uri"):
            self.shown.expect(coming, now)
        elif now.get("paused"):
            self.shown.hold("paused", False, True)
        self.state["now"] = coming
        self.state["state_age"] = 0
        self.nowplaying.show_state(self.state)
        self.song_changed()

    def action_seek_forward(self) -> None:
        self.seek_by(SEEK_MS)

    def action_seek_back(self) -> None:
        self.seek_by(-SEEK_MS)

    def seek_by(self, delta: int) -> None:
        t = self.now()
        if t and t.get("duration"):
            self.seek_fraction((t["position"] + delta) / t["duration"])

    def seek_fraction(self, f: float) -> None:
        t = self.now()
        if not t or not t.get("duration"):
            return
        target = int(max(0, min(t["duration"] - 1000, f * t["duration"])))
        self.client.send("seek", target)
        self.shown.hold("position", (target, time.time()), t["position"], uri=t.get("uri"))
        self.state["now"]["position"] = target
        self.position_is_now()
        self.nowplaying.show_state(self.state)

    def position_is_now(self) -> None:
        """The playing song's position was just set to this moment: the
        daemon's age of it and the time it was fetched no longer apply."""
        self.state["state_age"] = 0
        if self.state.get("now"):
            self.state["now"]["fetched_at"] = time.time()

    def action_volume_up(self) -> None:
        self.volume_by(int(self.cfg.get("volume_step", 5)))

    def action_volume_down(self) -> None:
        self.volume_by(-int(self.cfg.get("volume_step", 5)))

    def volume_by(self, delta: int) -> None:
        level = self.volume_now()
        if level is not None:
            if level == 0 and delta > 0 and self.volume_before_mute:
                level = self.volume_before_mute         # louder ends the mute where the sound was
            self.volume_to(max(0, min(100, level + delta)))

    def volume_now(self):
        """The volume of what plays, or the one this PC starts with while nothing does; None: not known."""
        now = self.current_song()
        return now.get("volume") if now.get("uri") else (self.state or {}).get("volume")

    def volume_to(self, volume: int) -> None:
        if self.state is not None:              # (also before anything plays: then it starts at this volume)
            now = self.current_song()
            if now.get("uri"):
                self.shown.hold("volume", volume, now.get("volume"))
                now["volume"] = volume
            else:
                self.state["volume"] = volume
            if volume:
                self.volume_before_mute = None
                self.nowplaying.set_volume_muted(0)
            self.client.send("volume", volume)
            self.nowplaying.show_state(self.state, fresh=False)

    def action_toggle_mute(self) -> None:
        """The volume word: silent, and back to the volume it had."""
        level = self.volume_now()
        if level is None:
            return
        if level > 0:
            before = level
            self.volume_to(0)
            self.volume_before_mute = before
            self.nowplaying.set_volume_muted(before)
            self.flash("Muted: the volume word, or louder, brings the sound back")
        else:
            self.volume_to(self.volume_before_mute or 50)
            self.flash("Sound back")

    def action_toggle_shuffle(self) -> None:
        if not self.plays_something():
            return
        now = (self.state or {}).get("now")
        if now:
            now["shuffle"] = not now.get("shuffle")
            self.shown.hold("shuffle", now["shuffle"], not now["shuffle"])
            self.client.send("shuffle", now["shuffle"])
            say(self, "shuffle on" if now["shuffle"] else "shuffle off")
            self.nowplaying.show_state(self.state, fresh=False)

    def action_cycle_repeat(self) -> None:
        if not self.plays_something():
            return
        now = (self.state or {}).get("now")
        if now:
            mode = now.get("repeat_mode") or 0
            self.client.send("repeat", REPEAT_NEXT[mode])
            now["repeat_mode"] = (mode + 1) % 3
            self.shown.hold("repeat_mode", now["repeat_mode"], mode)
            say(self, ("repeat off", "repeat the list", "repeat this song")[now["repeat_mode"]])
            self.nowplaying.show_state(self.state, fresh=False)

    def action_search(self) -> None:
        self.goto("search")
        self.focus_due = False
        box = self.roots["search"].box
        box.setFocus()
        box.selectAll()                 # typing replaces the old search
        self.mark_inside()

    def action_filter(self) -> None:
        page = self.current_page()
        if page is not None and page.can_filter():
            self.focus_due = False
            page.show_filter()
            self.mark_inside()
        else:
            self.flash("This page has no filter")

    @staticmethod
    def sorts(page) -> bool:
        """The page's rows can be put in another order."""
        return isinstance(page, TrackListPage) or bool(getattr(page, "orders", ()))

    def action_sort_column(self) -> None:
        page = self.current_page()
        if self.sorts(page):
            self.flash(page.sort_next())

    def action_sort_reverse(self) -> None:
        page = self.current_page()
        if self.sorts(page):
            page.sort_reverse()

    def action_like_playing(self) -> None:
        now = (self.state or {}).get("now") or {}
        if now.get("uri"):
            self.toggle_saved("track", now)

    def action_toggle_hints(self) -> None:
        if self.mini:
            return                      # the mini-player has no hint line
        show = not self.hints.isVisible()
        self.hints.setVisible(show)
        self.cfg["show_hints"] = show
        self.save(show_hints=show)

    def action_toggle_sidebar(self) -> None:
        if self.boxed():
            self.flash(BOXES_SAID)
            return
        show = not self.sidebar.isVisible()
        self.cfg["show_sidebar"] = show
        self.save(show_sidebar=show)
        self.apply_layout(self.layout_key, save=False)      # no sidebar: the tab row, so pages stay reachable
        self.sync_settings()
        if not show:
            self.focus_page()

    # ---------- asking ----------

    def ask_text(self, title: str, label: str, text: str = "", ok: str = "save", **more):
        return AskCard.ask(self, title, label, text, ok, **more)

    def confirm(self, text: str, detail: str = "", yes: str = "yes", no: str = "no") -> bool:
        return QuestionCard.ask(self, text, detail, yes, no)

    # ---------- links, the queue's rows, adding to playlists ----------

    @staticmethod
    def artist_links(t: dict) -> list:
        """The song's artists as {id, name}, from whichever field has ids:
        library rows carry dicts, the player's state carries names and,
        since the artist_links field, the ids beside them."""
        links = [a for a in t.get("artist_links") or [] if isinstance(a, dict) and a.get("id")]
        return links or [a for a in t.get("artists") or [] if isinstance(a, dict) and a.get("id")]

    @staticmethod
    def show_of(t: dict) -> dict:
        """The podcast or audiobook an episode is of (the player's state names it by its address)."""
        show = dict(t.get("album") or {})
        uri = str(show.get("uri") or t.get("context_uri") or "")
        if not show.get("id") and uri.startswith(("spotify:show:", "spotify:audiobook:")):
            show["id"], show["uri"] = uri.split(":")[2], uri
        return {**show, "type": show.get("type") or "show"}

    def open_playing_artist(self) -> None:
        now = self.current_song()
        if is_spoken(now):
            self.open_item("show", self.show_of(now))
            return
        links = self.artist_links(now)
        if not links and now.get("uri") and now.get("id") and now.get("artists"):
            a = now["artists"][0]                       # a name only: found through the song
            self.open_item("artist", {"name": a.get("name") if isinstance(a, dict) else a, "resolve_track": now["id"]})
        elif not links:
            self.flash("Nothing playing" if not now.get("uri") else "Spotify has no page for this artist")
        elif len(links) == 1:
            self.open_item("artist", links[0])
        else:
            menu = self.new_menu()                      # several artists: which one
            for a in links:
                menu.addAction(a.get("name", ""), lambda a=a: self.open_item("artist", a))
            self.menu_at_cursor(menu, QCursor.pos())

    def copy_link(self, kind: str, xid) -> None:
        if xid:
            QGuiApplication.clipboard().setText(f"https://open.spotify.com/{kind}/{xid}")
            self.flash("Link copied")
        else:
            self.flash("This one has no link")

    def copy_links(self, tracks: list) -> None:
        ids = [t["id"] for t in tracks if t.get("id") and not t.get("is_local")]
        QGuiApplication.clipboard().setText("\n".join(f"https://open.spotify.com/track/{i}" for i in ids))
        self.flash(f"{len(ids)} links copied")

    def play_queued(self, x: dict) -> None:
        """Enter on a row of the queue: one added here plays now; one of the
        list being played, the list goes on from it (what was added here
        stays); the playing one pauses or goes on."""
        if self.state is None:                  # the player is not running: once it is (#128)
            self.start_player(lambda: self.play_queued(x))
            return
        role = x.get("role")
        clean = {k: v for k, v in x.items() if k not in ("role", "index", "at")}
        if role == "now":
            self.action_toggle_play()
        elif role == "handed":
            self.action_next_track()
        elif role == "mine":
            now = drag.find_rows(self.queue_mine(), [(x.get("uri"), x["index"])])
            if not now:                         # the queue moved on while its menu was open (#125)
                self.flash(f"{x.get('name')} is not in the queue any more")
                return
            rows = [t for i, t in enumerate(self.queue_mine()) if i != now[0]]
            self.last_asked = self.shown.asked = ("play_queued", x)
            self.show_coming_song(clean)
            self.client.post("/api/queue/action", {"op": "play_now", "index": now[0], "uri": x["uri"]}, self.queue_played)
            self.queue_put(rows)
        else:
            view = self.queue_view_in_use()
            ctx = self.current_song().get("context_uri")
            if ctx:
                self.play({"context_uri": ctx, "offset_uri": x["uri"]}, clean)
            else:
                rest = [t for t in view.items if t.get("role") == "spotify"]
                self.play(play_from(rest, x), clean, self.source)

    def queue_played(self, result, error) -> None:
        if error is not None:
            self.shown.refused("play_context", self.state)
            self.song_changed()
            self.flash(f"That did not work. {error}", "error")
        self.queue_mark = None
        if self.changes.busy_with("queue") or (self.changes.now and self.changes.now[0].about == "queue"):
            return                              # the last of those changes reads the queue when it is through
        for q in (self.side_queue, self.roots["queue"]):    # what was shown ahead is answered: reads count again
            self.hold_reads(q, False)
        self.load_queue()

    def action_add_to_playlist(self, tracks: list) -> None:
        """The card that puts songs into playlists and takes them out again:
        it says which have them already."""
        if any(map(is_spoken, tracks)):
            tracks = [t for t in tracks if not is_spoken(t)]
            if not tracks:
                self.flash(NOT_IN_LISTS)
                return
        tracks = [t for t in tracks if t and t.get("uri") and not t.get("is_local")]
        if not tracks:
            self.flash("Nothing playing" if not self.current_song().get("uri") else
                       "A file from this PC cannot go into a Spotify playlist")
            return
        own = [p for p in self.library.data["playlists"] if p.get("own") or p.get("collaborative")]
        last = self.cfg.get("added_to") or []       # where songs went lately: likely again
        own.sort(key=lambda p: last.index(p["id"]) if p["id"] in last else len(last))
        card = AddToPlaylist(self, tracks, own)
        self.add_card = card
        uris = {t["uri"] for t in tracks}

        def learn(p: dict, result, error) -> None:
            if self.add_card is card and error is None and isinstance(result, dict):
                rows = result.get("tracks") or []
                if result.get("playlist") or not p.get("total"):
                    self.kept_rows[p["id"]] = rows
                    card.set_membership(p["id"], {t["uri"] for t in rows if t.get("uri") in uris})
        for p in own:                           # the background player's own copies: no Spotify call
            page = self.playlist_page(p["id"])
            if page is not None:
                learn(p, {"playlist": p, "tracks": page.model.tracks}, None)
            else:
                self.client.fetch(f"/api/playlist/{p['id']}/kept", lambda r, e, p=p: learn(p, r, e))
        card.add.connect(self.add_from_card)
        card.remove.connect(self.drop_from_card)
        card.new_playlist.connect(lambda some, name: self.new_playlist(some, name, made=card.playlist_made,
                                                                       failed=card.playlist_failed))
        card.finished.connect(lambda _r: self.add_card_closed(card))
        card.open()

    def add_from_card(self, p: dict, tracks: list) -> None:
        last = [i for i in self.cfg.get("added_to") or [] if i != p["id"]]
        self.remember("added_to", [p["id"]] + last[:19])
        self.add_to_playlist(p, tracks)
        self.check_card(p["id"])                # (nothing to do turned out: the card hears that as well)

    def drop_from_card(self, p: dict, tracks: list) -> None:
        self.drop_from_playlist(p, tracks)
        self.check_card(p["id"])

    def check_card(self, pid: str) -> None:
        """What a playlist really holds of the card's songs, by the background
        player's copy (no Spotify call), once no change to it is under way."""
        def under_way() -> bool:
            about, now = self.list_name(pid), self.changes.now
            return bool(self.changes.busy_with(about) or self.changes.looking or (now and now[0].about == about))

        def heard(result, error) -> None:
            if self.add_card is card and error is None and isinstance(result, dict) and result.get("playlist") \
                    and not under_way():
                rows = result.get("tracks") or []
                uris = {t.get("uri") for t in card.tracks}
                card.truth(pid, result["playlist"].get("total"), {t["uri"] for t in rows if t.get("uri") in uris})
        card = self.add_card
        # (after a change's own end: until then it still counts as under way)
        QTimer.singleShot(0, lambda: None if self.closing or card is None or self.add_card is not card or under_way() else
                          self.client.fetch(f"/api/playlist/{pid}/kept", heard))

    def add_card_closed(self, card) -> None:
        if self.add_card is card:
            self.add_card = None
        self.kept_rows = {}
        card.deleteLater()

    # ---------- find or do anything ----------

    def action_find_anything(self) -> None:
        used = self.cfg.get("finder_used") or {}
        if self.finder_index is None:           # the library's part, kept until the library changes
            self.finder_index = self.library_entries()
        doing = [Entry(label, "", "command", self.key_words(action) if action else "", ("do", label, fn), words)
                 for label, words, action, fn in self.commands()]
        going = [Entry(name, "page", "page", "", ("page", key)) for key, name in PAGES if self.cfg.get(EXTRAS.get(key), True)]
        for e in doing + going + self.finder_index:
            e.used = float(used.get(self.find_key(e), 0.0))
        everything = doing + going + self.finder_index
        recent = sorted((e for e in everything if e.used), key=lambda e: -e.used)[:6]
        usual = [e for e in doing if e not in recent][:10 - len(recent)]
        card = Finder(self, Index(everything), recent + usual)
        card.picked.connect(lambda e, menu: self.found(card, e, menu))
        card.finished.connect(card.deleteLater)
        card.open()

    def library_entries(self) -> list:
        lib = self.library.data
        names = {p["id"]: p.get("name") or "" for p in lib["playlists"]}
        liked = {t.get("id") for t in lib["liked"]}
        return [Entry(t.get("name") or "", artist_names(t), "song", payload=("track", t)) for t in lib["liked"]] + \
            [Entry(p.get("name") or "", "playlist" + ("" if p.get("own") else f" by {p.get('owner_name')}"), "playlist",
                   payload=("playlist", p)) for p in lib["playlists"]] + \
            [Entry(a.get("name") or "", f"album, {artist_names(a)}", "album", payload=("album", a)) for a in lib["albums"]] + \
            [Entry(a.get("name") or "", "artist", "artist", payload=("artist", a)) for a in lib["artists"]] + \
            [Entry(t.get("name") or "", f"{artist_names(t)}, in {names[t['playlist']]}", "song", payload=("track", t))
             for t in lib["in_playlists"] if t.get("playlist") in names and t.get("id") not in liked]

    def warm_finder(self) -> None:
        """The words of the whole library as the finder compares them, worked
        out ahead on another thread (it keeps them), a little at a time so
        the window never waits for it."""
        texts = [x for e in self.library_entries() for x in (e.label, e.note)]

        def work() -> int:
            for i, text in enumerate(texts):
                plain(text)
                if i % 200 == 199:
                    time.sleep(0.002)
            return len(texts)
        self.client.fetch_job(work, None)

    @staticmethod
    def find_key(e) -> str:
        p = e.payload
        return f"{e.kind}:{p[1].get('uri') if isinstance(p[1], dict) else p[1]}" if isinstance(p, tuple) else ""

    def found(self, card, e, menu: bool) -> None:
        """What was picked in the finder: done, opened or played."""
        if e.kind == "search":
            self.search_for(e.payload)
            return
        used = dict(self.cfg.get("finder_used") or {})
        used[self.find_key(e)] = round(time.time())
        self.cfg["finder_used"] = dict(sorted(used.items(), key=lambda kv: -kv[1])[:FINDS_KEPT])
        self.save(finder_used=self.cfg["finder_used"])
        kind, x = e.payload[0], e.payload[1]
        if kind == "do":
            def run(fn=e.payload[2]) -> None:       # once the card is gone: a command may open another
                fn()
                self.say_after(getattr(fn, "__name__", "").removeprefix("action_"))
            QTimer.singleShot(0, run)
        elif kind == "page":
            self.goto(x)
            self.focus_page()
        elif menu:
            self.action_item_menu(at=card.at, item=(kind, x), by_key=True)
        elif kind == "track":                       # from the library: the list it is in goes on after it
            self.play(self.library.context_of(x), x)
        elif kind == "playlist":
            self.open_from_side(x)
        else:
            self.visit({"album": "albums", "artist": "artists"}[kind], ((kind, x),))

    def reload_library(self) -> None:
        self.client.post("/api/library/refresh", {},
                         lambda r, e: self.flash("Reading your library from Spotify...") if e is None
                         else self.flash(f"That did not work. {e}", "error"))

    def set_sleep(self, what) -> None:
        if what is None:
            return
        words = {"off": "Sleep timer off", "end_of_track": "The music stops after this song"}.get(
            what, f"The music stops in {what} minutes")
        self.client.post("/api/sleep", {"set": what},
                         lambda r, e: self.flash(words) if e is None else self.flash(f"Sleep timer: {e}", "error"))

    def choose_theme(self, name: str) -> None:
        self.apply_theme(thememod.colours(name))
        self.cfg["theme"] = name
        self.save(theme=name)
        self.sync_settings()

    def action_quit(self) -> None:
        self.close()

    def quit_and_stop(self) -> None:
        self.client.post("/api/shutdown", {}, lambda r, e: None)
        QTimer.singleShot(300, self.close)

    def action_video_window(self) -> None:
        """The video panel in a window of its own (twistedpair video)."""
        if launch.close_video():
            self.flash("Video window closed")
            return
        result = launch.open_video()
        if result.startswith("missing"):
            self.video_missing(result)
        else:
            self.flash("Video window " + result)

    def video_missing(self, what: str) -> None:
        """Video needs an extra download: how to get it, in words, the
        command on the clipboard when wanted."""
        log.info("video extras: %s", what)
        if QuestionCard.ask(self, "Video is not installed", "It needs an extra download (about 100 MB), installed with "
                            "one command from the app's folder.", "copy the command", "not now"):
            QGuiApplication.clipboard().setText(
                r".venv\Scripts\python -m pip install --require-hashes --only-binary=:all: --no-deps "
                r"-r app\requirements-video.lock" if sys.platform == "win32" else
                ".venv/bin/python -m pip install --require-hashes --only-binary=:all: --no-deps "
                "-r app/requirements-video-linux.lock")
            self.flash("The command is copied: paste it in a terminal in the app's folder, then open the app again")

    def action_toggle_video(self) -> None:
        """The video where the cover is, and the cover again: beside the
        lyrics, the mini-player's big picture with the lyrics over it, the
        small cover in the bar, the lyrics window's cover."""
        on = self.picture != "video"
        if not self.turn_video(on) and on:
            return
        self.picture = "video" if on else "cover"
        self.place_pictures()
        self.flash("Video on" if on else "Video off")

    def turn_video(self, on: bool) -> bool:
        """The clips run or stop, wherever they show. True: they run."""
        if self.video is None:
            if not on:
                return False
            try:
                from ..video.controller import VideoController, video_missing
                missing = video_missing()
            except ImportError as e:
                missing = [str(e)]
            if missing:
                self.video_missing(", ".join(missing))
                return False
            self.video = VideoController(self.cfg, self)
            self.video.frame.connect(self.on_video_frame)
            self.video.panel.filter_menu_requested.connect(lambda: self.video.show_filters(self, *self.video_look()))
            self.video.panel.group_menu_requested.connect(lambda: self.video.show_groups(self, *self.video_look()))
            self.video.host.hide()
            self.side_layout.insertWidget(1, self.video.host, 0)
            self.video.on_state(self.state)
            self.video.panel.video_changed.connect(self.show_video_words)
            self.video.panel.filter_changed.connect(lambda *_: self.show_video_words())
        self.video.set_on(on)
        return on

    def watch_video(self) -> None:
        """The video rests while nobody can see it: the window minimised, or covered by the visuals."""
        if self.video is not None:
            self.video.set_seen(not (self.isMinimized() or self.staged)
                                or (self.lyrics_dialog is not None and self.lyrics_dialog.isVisible()))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.ActivationChange, QEvent.Type.WindowStateChange) \
                and hasattr(self, "full_timer") and (self.was_full or self.isFullScreen()) and not self.changing:
            QTimer.singleShot(0, self.over_taskbar)     # once Windows says which window is in use now
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "video") and not self.changing:
            self.watch_video()

    def place_video(self) -> None:
        """Where the video shows now: the mini-player's big picture (the tall
        form), else beside the lyrics; hidden while off."""
        v = self.video
        tall = self.mini and self.nowplaying.form == "tall"
        if tall and self.picture == "visuals":
            stage = self.make_stage()
            if self.nowplaying.video_host is not stage:
                stage.setMinimumHeight(0)
                stage.setMaximumHeight(16777215)
                self.nowplaying.set_video(stage)
                stage.set_small(True, "a click: the next one; the right button: all of them")
            stage.show()
            self.feed_stage()
            return
        if self.nowplaying.video_host is not None and self.nowplaying.video_host is self.stage:
            self.nowplaying.set_video(None)
        if v is None:
            return
        host = v.host
        if self.picture == "video" and tall:
            self.video.panel.set_buttons(not self.nowplaying.bare)
            host.fill = True
            host.set_fit_width(False)
            self.nowplaying.set_video(host)
            host.show()
        else:
            if self.nowplaying.video_host is host:
                self.nowplaying.set_video(None)
            self.video.panel.set_buttons(False)         # words under the picture do it there
            host.fill = self.wide
            host.set_fit_width(not self.wide)
            if host.parent() is not self.screen_box:
                self.side_layout.insertWidget(1, host, 0)
            self.side_layout.setStretchFactor(host, 1 if self.wide else 0)
            host.setVisible(self.picture == "video" and self.panel_seen() and not self.mini)
            self.side_cover.setVisible(self.cover_beside())
            self.show_side_cover()
        host.refit()

    def on_video_frame(self, image) -> None:
        if self.video is None or not self.video.on:
            return
        self.nowplaying.show_video_frame(image)
        if self.lyrics_dialog is not None:
            self.lyrics_dialog.show_frame(image)

    # ---------- lyrics view, key list, theme picker ----------

    def action_toggle_bar_lyric(self) -> None:
        on = not self.cfg.get("bar_lyric", True)
        self.cfg["bar_lyric"] = on
        self.save(bar_lyric=on)
        self.fit_bar_lyric()
        self.sync_settings()
        beside = on and self.lyrics_side.isVisible() and self.side_shows == "lyrics"
        self.flash("Lyric line hidden" if not on else "Lyric line on: it shows while the lyrics are not beside the list"
                   if beside else "Lyric line shown")

    def action_toggle_mini_lyrics(self) -> None:
        on = not self.cfg.get("mini_lyrics", True)
        self.cfg["mini_lyrics"] = on
        self.save(mini_lyrics=on)
        self.nowplaying.big.set_overlay(on)
        self.sync_settings()
        self.flash("Lyrics over the video " + ("on" if on else "off"))

    def action_lyrics_view(self) -> None:
        if self.mini and self.nowplaying.form == "tall":
            self.action_toggle_mini_lyrics()
            return
        if self.lyrics_dialog is not None:
            if self.lyrics_dialog.isActiveWindow():
                self.lyrics_dialog.close()      # the key again from inside it: closed
            else:
                self.lyrics_dialog.raise_()     # from the window: brought in front, not closed
                self.lyrics_dialog.activateWindow()
            return
        self.lyrics_dialog = LyricsDialog(self)
        self.lyrics_dialog.set_cover(self.cover_pixmap)
        w = self.cfg.get("lyrics_window") or {}
        if all(isinstance(w.get(k), int) for k in ("x", "y", "w", "h")):
            rect = QRect(w["x"], w["y"], max(400, w["w"]), max(300, w["h"]))
            if QGuiApplication.screenAt(rect.center()) is not None:
                self.lyrics_dialog.setGeometry(rect)
        self.render_lyric()
        self.lyrics_dialog.show()
        self.lyrics_dialog.setFocus()
        self.paint_frames()

    def tell_dialog(self, action: str) -> None:
        """What a key changed, where the lyrics window shows it for a moment."""
        now, d = self.current_song(), self.lyrics_dialog
        if d is not None and now.get("uri"):
            if action == "like_playing":
                d.tell("liked" if liked_as(now, self.saved["tracks"]) is not None else "no longer liked")
            elif action in ("volume_up", "volume_down"):
                d.tell(f"volume {now.get('volume')}")

    def lyrics_dialog_closed(self, *_) -> None:
        if self.lyrics_dialog is not None and not self.closing:
            w = rect_of(self.lyrics_dialog.geometry())
            if w != self.cfg.get("lyrics_window"):
                self.cfg["lyrics_window"] = w
                self.save(lyrics_window=w)
        gone, self.lyrics_dialog = self.lyrics_dialog, None
        if gone is not None:
            gone.deleteLater()

    def action_toggle_lyrics(self) -> None:
        if self.mini:
            self.flash("There is no room for the side panel in the mini-player")
            return
        if self.boxed():
            self.flash(BOXES_SAID)
            return
        show = self.lyrics_side.isHidden()
        no_room = "There is no room for the side panel: make the window wider"
        if show and self.wants_side():
            self.flash(no_room)
            return
        own = "lyrics" in (LAYOUT_PARTS.get(self.layout_key) or LAYOUT_PARTS["framed"])
        if not own:                             # shown by hand: the wish for the layouts that have it stays
            self.side_by_hand = show
        if own or show:
            self.cfg["show_lyrics"] = show
            self.save(show_lyrics=show)
        self.lyrics_side.setVisible(show)
        self.fit_bar_lyric()
        self.place_video()
        self.place_screen()
        self.place_side()
        self.settle()
        self.sync_settings()
        QTimer.singleShot(0, self.settle)
        if show and self.lyrics_side.isHidden():
            self.flash(no_room)

    def action_show_keys(self) -> None:
        dlg = KeysDialog(self, self.keymap, KEY_HELP)
        dlg.run.connect(lambda a: QTimer.singleShot(0, lambda: self.run_action(a)))
        dlg.exec()

    def action_choose_theme(self) -> None:
        before = self.colours.name
        names = list(thememod.all_themes())
        dlg = ThemePicker(self, names, before, self.cfg.get("favourite_themes") or [])
        dlg.preview.connect(lambda n: self.apply_theme(thememod.colours(n)))
        dlg.starred.connect(self.star_theme)
        if dlg.exec() == ThemePicker.DialogCode.Accepted and dlg.chosen:
            self.choose_theme(dlg.chosen)
        else:
            self.apply_theme(thememod.colours(before))
        dlg.deleteLater()                       # gone with its timers (it is parented to the window)

    def star_theme(self, name: str, on: bool) -> None:
        favs = [n for n in (self.cfg.get("favourite_themes") or []) if n != name] + ([name] if on else [])
        self.cfg["favourite_themes"] = favs
        self.save(favourite_themes=favs)

    # ---------- layouts, the mini-player, the window ----------

    def apply_layout(self, key: str, save: bool = True) -> None:
        parts = LAYOUT_PARTS.get(key) or LAYOUT_PARTS["framed"]
        had = QApplication.focusWidget()        # moving the parts about takes the keys from it
        if key != self.layout_key:
            self.side_by_hand = False
        if ("boxes" in parts) != self.boxed():
            self.to_panes() if "boxes" in parts else self.from_panes()
        on_names = had in (self.sidebar, self.side, self.tabs)
        self.layout_key = key
        self.cfg["layout"] = key            # what the Settings page shows; written only with save
        sidebar = "sidebar" in parts and bool(self.cfg.get("show_sidebar", True))
        if self.boxed():
            sidebar = "nav" in self.board.panes
        else:
            self.sidebar.setVisible(sidebar)
            self.sidew.setVisible(sidebar)
        self.fit_sidebar()
        self.tabs.setVisible("tabs" in parts or not sidebar)    # the pages are always reachable: no sidebar, a tab row
        self.fit_tabs()
        if on_names:                            # else Qt hands them to the next box, where hot keys are typed
            self.nav().setFocus()
        if not self.boxed():
            self.arrange_panel("wide" in parts)
        self.lyrics_side.setVisible(self.wants_side())
        self.place_video()
        self.place_screen()
        self.place_side()
        self.fit_panels()
        if had is not None and had is not QApplication.focusWidget() and self.isAncestorOf(had):
            if had.isVisible():
                had.setFocus()
            elif not on_names:
                self.focus_page()
        QTimer.singleShot(0, self.settle)       # once the panels just shown have their real sizes
        if save:
            self.cfg["layout"] = key
            self.save(layout=key)
            self.sync_settings()
        if save:                            # chosen from the menu; not at the start, not from Settings
            self.flash(f"Layout: {dict((k, n) for k, n, _ in LAYOUTS).get(key, key)}"
                       + (". Drag the edges of the boxes; a click on a title does the rest" if self.boxed() else ""))

    # ---------- the boxes ----------

    def boxed(self) -> bool:
        return self.board is not None and self.middlew is self.board

    def to_panes(self) -> None:
        """The window's parts move into boxes (panes.Board)."""
        self.save_sizes()
        if self.board is None:
            self.board = Board(self.box_content, self.box_retire)
            self.board.changed.connect(self.boxes_changed)
            self.week = Week()
            self.week_timer = QTimer(self)
            self.week_timer.setInterval(60_000)
            self.week_timer.timeout.connect(self.load_week)
            self.column.insertWidget(self.column.indexOf(self.middle) + 1, self.board, 1)
        self.wide = True                        # the picture takes the room of its box
        self.middlew = self.board
        self.middle.hide()
        self.board.show_plan(self.cfg.get("panes"))
        self.board.setVisible(not self.mini and not self.staged)
        self.week_timer.start()
        self.load_week()

    def from_panes(self) -> None:
        self.week_timer.stop()
        self.board.settle_edges()
        self.board.clear()
        self.board.hide()
        self.middlew = self.middle
        self.middle.setVisible(not self.mini and not self.staged)
        self.wide = None                        # neither: the panel is arranged anew
        self.middle.setSizes(self.kept_sizes("sidebar_sizes", [SIDE_WIDTH, 900]))

    def box_content(self, what: str):
        if what == "nav":
            self.sidebar.setMinimumHeight(0)
            self.sidebar.setMaximumHeight(16777215)
        return {"nav": self.sidebar, "playlists": self.side, "page": self.pagew, "picture": self.screen_box,
                "lyrics": self.lyrics, "queue": self.side_queue, "week": self.week}[what]

    def box_retire(self, what: str, w) -> None:
        """Back to its place in the other layouts (out of sight until one is shown, or a box takes it again)."""
        if what == "nav":
            self.side_col.insertWidget(0, w)
        elif what == "playlists":
            self.side_col.addWidget(w, 1)
        elif what == "page":
            self.middle.insertWidget(1, w)
        elif what == "picture":
            self.panel_box.insertWidget(0, w)
        elif what in ("lyrics", "queue"):
            self.words_layout.insertWidget(1 if what == "lyrics" else self.words_layout.count(), w, 1)
        else:
            w.setParent(self)
            w.hide()

    def boxes_changed(self, plan: list) -> None:
        self.cfg["panes"] = plan
        self.save(panes=plan)
        self.apply_layout("panes", save=False)

    def load_week(self) -> None:
        if self.boxed() and "week" in self.board.panes:
            self.client.fetch("/api/week", lambda r, e: self.week.show_days(r["days"]) if e is None and isinstance(r, dict) else None)

    def panel_seen(self) -> bool:
        """The panel's picture has a place on the screen."""
        return "picture" in self.board.panes if self.boxed() else self.lyrics_side.isVisibleTo(self)

    def settle(self) -> None:
        """What is measured from the window's parts, measured again: the page
        row's height, the big cover, the sidebar's two lists, the names."""
        if self.closing or self.mini or self.staged:
            return
        self.fit_tabs()
        self.fit_panels()
        self.fit_sidebar()
        self.fit_nav()
        self.show_side_cover()
        self.fit_screen()                       # the visuals: the panel has its real width now

    def wants_side(self) -> bool:
        if self.boxed():
            return False
        has = self.side_by_hand or "lyrics" in (LAYOUT_PARTS.get(self.layout_key) or LAYOUT_PARTS["framed"])
        return has and bool(self.cfg.get("show_lyrics", True))

    def fit_panels(self) -> None:
        """In a window too narrow for all of it the panel beside the list
        goes, and in a low one the key hints: the list keeps the room. Both
        come back by themselves."""
        if self.mini:
            return
        if self.boxed():
            self.fit_low()
            return
        em = self.fontMetrics().horizontalAdvance("0")
        side = self.middle.sizes()[0] if not self.sidew.isHidden() else 0
        roomy = self.width() - side >= (38 + 24) * em if not self.wide else \
            self.height() >= 32 * self.fontMetrics().height()
        show = self.wants_side() and roomy
        if show == self.lyrics_side.isHidden():
            self.lyrics_side.setVisible(show)
            self.fit_bar_lyric()
            self.place_video()                  # it shows in that panel
            self.place_screen()
            QTimer.singleShot(0, self.show_side_cover)      # once the panel has its size
        self.fit_low()

    def fit_low(self) -> None:
        low = self.height() < 24 * self.fontMetrics().height()
        hints = bool(self.cfg.get("show_hints", True)) and not low
        if hints == self.hints.isHidden() and not self.staged:
            self.hints.setVisible(hints)

    def smallest(self) -> tuple:
        """The smallest window for the text size in use."""
        k = self.text_size() / thememod.DEFAULT_SIZE
        w, h = min(940, round(MIN_SIZE[0] * max(1.0, k))), min(480, round(MIN_SIZE[1] * max(1.0, k)))
        screen = self.screen()
        if screen is not None:                  # never larger than the screen it is on
            room = screen.availableGeometry()
            w, h = min(w, max(320, room.width() - 16)), min(h, max(240, room.height() - 40))
        return w, h

    def action_choose_layout(self) -> None:
        before = self.layout_key
        key = ChoiceCard.ask(self, "Layout", LAYOUTS, before, lambda k: self.apply_layout(k, save=False))
        self.apply_layout(key or before, save=bool(key) and key != before)

    def action_mini_player(self) -> None:
        if self.mini:
            self.leave_mini()
        else:
            self.enter_mini()

    def enter_mini(self) -> None:
        self.in_one_step(self.to_mini)

    def to_mini(self) -> None:
        self.leave_visuals()
        if self.isFullScreen():
            self.action_full_screen()
        self.mini = True
        self.normal_geometry = self.saveGeometry()
        self.was_maximized = self.isMaximized()
        g = self.normalGeometry() if self.was_maximized else self.geometry()
        self.before_mini = rect_of(g, maximized=self.was_maximized)
        if self.was_maximized:
            self.showNormal()
        for w in (self.middlew, self.hints, self.band):
            w.hide()
        self.nowplaying.set_mini(True)
        alone = bool(self.cfg.get("mini_bare"))
        least = bare.SMALLEST if alone else MINI_MIN
        self.setMinimumSize(*least)
        self.keep_on_top(True)
        m = (self.cfg.get("bare_window") if alone else None) or self.cfg.get("mini_window") or {}
        w, h = int(m.get("w") or MINI_SIZE[0]), int(m.get("h") or MINI_SIZE[1])
        size = QSize(max(least[0], w), max(least[1], h))
        if isinstance(m.get("x"), int) and isinstance(m.get("y"), int) \
                and QGuiApplication.screenAt(QRect(m["x"], m["y"], w, h).center()) is not None:
            self.setGeometry(QRect(QPoint(m["x"], m["y"]), size))       # (move() means the frame: it came lower every time)
        else:
            self.resize(size)
        self.onto_screen()
        if alone:
            self.make_bare(True)
        self.mini_form()
        self.place_video()
        self.place_screen()
        self.fit_bar_lyric()

    def action_mini_bare(self) -> None:
        """The mini-player as its picture alone, and with its controls again."""
        on = not (self.mini and self.nowplaying.bare)
        self.remember("mini_bare", on)
        if not self.mini:
            self.enter_mini()
        else:
            self.in_one_step(lambda: self.make_bare(on))

    def make_bare(self, on: bool) -> None:
        if on == self.nowplaying.bare:
            return
        if self.bare_sheet is None:
            sheet = self.bare_sheet = bare.Sheet(self)
            sheet.volume.connect(self.bare_volume)
            sheet.controls.connect(self.action_mini_bare)
            sheet.menu.connect(self.bare_menu)
        if self.isMaximized():
            self.showNormal()
        rect = self.geometry()                  # what it shows stays where it is, only the frame goes
        self.nowplaying.bare = on
        frame.without_frame(self, on)
        self.setMinimumSize(*(bare.SMALLEST if on else MINI_MIN))
        if on or (rect.width() >= MINI_MIN[0] and rect.height() >= MINI_MIN[1]):
            self.setGeometry(rect)
        else:
            self.setGeometry(QRect(rect.topLeft(), rect.size().expandedTo(QSize(*MINI_MIN))))
        self.onto_screen()
        self.keep_on_top(self.mini or bool(self.cfg.get("on_top")))
        self.paint_frames()
        self.nowplaying.relayout()
        self.place_video()
        self.bare_sheet.setGeometry(self.rect())
        self.bare_sheet.setVisible(on)
        self.bare_sheet.raise_()

    def bare_volume(self, notches: int) -> None:
        self.volume_by(int(self.cfg.get("volume_step", 5)) * notches)
        level = self.volume_now()
        if level is not None:
            self.nowplaying.flash(f"volume {level}")

    def onto_screen(self) -> None:
        """All of it where the mouse can reach it: the frame comes back around
        the picture, and would lie outside the screen where that was at its edge."""
        at, screen = self.frameGeometry(), QGuiApplication.screenAt(self.geometry().center()) or self.screen()
        if screen is None or self.nowplaying.bare:
            return
        room = screen.availableGeometry()
        x = max(room.left(), min(at.left(), room.right() - at.width() + 1))
        y = max(room.top(), min(at.top(), room.bottom() - at.height() + 1))
        if (x, y) != (at.left(), at.top()):
            self.move(x, y)

    def mini_place(self) -> str:
        """The setting that keeps the mini-player's place: each of its two forms has its own."""
        return "bare_window" if self.nowplaying.bare else "mini_window"

    def leave_mini(self) -> None:
        if self.mini:
            self.in_one_step(self.from_mini)

    def from_mini(self) -> None:
        key = self.mini_place()
        self.cfg[key] = rect_of(self.geometry())
        self.save(**{key: self.cfg[key]})
        self.make_bare(False)
        self.mini = False
        self.setMinimumSize(*self.smallest())
        self.keep_on_top(bool(self.cfg.get("on_top")))
        for w in (self.middlew,):
            w.show()
        self.band.show()
        self.hints.setVisible(bool(self.cfg.get("show_hints", True)))
        self.nowplaying.set_mini(False)
        self.place_video()
        self.place_screen()
        self.fit_bar_lyric()
        if self.normal_geometry is not None:
            self.restoreGeometry(self.normal_geometry)
        if getattr(self, "was_maximized", False):
            self.showMaximized()
        self.focus_page()
        QTimer.singleShot(0, self.settle)

    def mini_form(self) -> None:
        if self.mini:
            self.nowplaying.wants_picture = self.picture in ("video", "visuals")
            self.nowplaying.relayout()
            self.place_video()
            if self.nowplaying.bare:
                self.bare_sheet.setGeometry(self.rect())
                self.bare_sheet.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self.changing:
            self.fit_window()

    def in_one_step(self, change) -> None:
        """Into the full screen or the mini-player and back. Windows goes
        there by way of other sizes (full screen, the size before, maximized),
        and each was laid out and drawn. Unseen meanwhile, laid out once."""
        self.zoom.over()                        # (pictures of the look before)
        if self.changing:
            change()
            return
        unseen = self.isVisible() and frame.cloak(self, True)
        self.changing = True
        try:
            change()
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)    # the sizes on the way
        finally:
            self.changing = False
            try:
                self.fit_window()
                self.settle()
                self.watch_video()
                if unseen:
                    self.repaint()
            finally:                            # whatever went wrong: never an invisible window
                if unseen:
                    frame.cloak(self, False)
                self.over_taskbar()

    def over_taskbar(self) -> None:
        """In full screen the window stands in front of the taskbar for as
        long as nobody works in another window of that screen. Windows alone
        left the taskbar there until the user had changed to another window
        and back. Looked at four times a second while it lasts: a program
        opened from Start or with Alt+Tab says nothing to this window."""
        if not self.native_windows() or self.closing:
            return
        full, usual = self.isFullScreen(), bool(self.cfg.get("on_top")) or self.mini
        if full != self.was_full:
            self.was_full, self.in_front = full, None
            frame.fills_screen(self, full)
            self.full_timer.start() if full else self.full_timer.stop()
            if not full:
                self.keep_on_top(usual)
        if not full or self.isMinimized():
            return
        hwnd = int(self.winId())
        front = usual or not frame.gives_way(hwnd)
        if front and self.in_front and self.isActiveWindow() and frame.under_taskbar(hwnd):
            log.info("full screen: the taskbar came in front, put back")
            self.in_front = None
        if front != self.in_front:
            self.in_front = front
            self.keep_on_top(front)

    def on_top_changed(self) -> None:
        """The switch was pressed, wherever the window is."""
        self.keep_on_top(bool(self.cfg.get("on_top")) or self.mini)
        self.in_front = None
        self.over_taskbar()

    def fit_window(self) -> None:
        """Everything that depends on the window's size."""
        if self.mini:
            self.mini_form()
        if self.staged:
            self.stage.setGeometry(self.centralWidget().rect())
            return
        self.fit_panels()
        self.show_side_cover()
        self.fit_screen()
        self.fit_hints()
        self.fit_tabs()
        self.fit_sidebar()
        self.fit_nav()
        if time.time() >= self.flash_until:
            self.render_status()                # its words fit the new width

    # ---------- the visuals, the full screen ----------

    def action_visuals(self) -> None:
        """The music as a picture over the whole window, and back."""
        if self.staged:
            self.leave_visuals()
            return
        if self.mini:                           # there they take the cover's place, too
            self.show_screen("cover" if self.picture == "visuals" else "visuals")
            return
        self.zoom.over()
        stage = self.make_stage()
        if stage.parent() is not self.centralWidget():
            stage.setParent(self.centralWidget())
            stage.setMinimumHeight(0)
            stage.setMaximumHeight(16777215)
        stage.set_small(False)
        self.staged = True
        for w in (self.middlew, self.nowplaying, self.band, self.hints):
            w.hide()                            # nothing under the picture draws while it runs
        self.stage.setGeometry(self.centralWidget().rect())
        self.stage.show()
        self.stage.raise_()
        self.stage.setFocus()
        self.stage.start((self.state or {}).get("shell_pid"))
        self.stage.set_full(self.isFullScreen())
        self.feed_stage()
        self.render_lyric()
        self.watch_video()

    def make_stage(self):
        """The visuals, made when they are first wanted."""
        if self.stage is None:
            from .visuals import Stage
            self.stage = Stage(self.keymap, self.centralWidget())
            self.stage.hide()
            self.stage.set_colours(self.colours)
            self.stage.set_cover(self.cover_pixmap)
            self.stage.set_form(self.cfg.get("visual") or self.stage.form)
            self.stage.set_words(bool(self.cfg.get("visual_words", True)))
            self.stage.set_from_cover(bool(self.cfg.get("visual_cover", False)))
            self.stage.action.connect(self.stage_action)
            self.stage.seek_to.connect(self.seek_fraction)
            self.stage.closed.connect(self.leave_visuals)
            self.stage.fullscreen_clicked.connect(self.action_full_screen)
            self.stage.form_changed.connect(lambda k: self.remember("visual", k))
            self.stage.words_changed.connect(lambda on: self.remember("visual_words", on))
            self.stage.cover_colours_changed.connect(lambda on: self.remember("visual_cover", on))
            self.stage.larger_clicked.connect(self.small_visuals_clicked)
            for changed in (self.stage.form_changed, self.stage.cover_colours_changed):
                changed.connect(lambda *_: self.place_screen() if not self.staged else None)
        return self.stage

    def small_visuals_clicked(self) -> None:
        self.stage.next_form(1) if self.mini else self.action_visuals()

    def feed_stage(self) -> None:
        """The song and its place, for the visuals."""
        t = self.now()
        self.stage.start((self.state or {}).get("shell_pid"))       # a player started again is followed (the same: nothing)
        self.stage.set_song(t)
        self.stage.set_state(bool(not t or t.get("paused")), (t or {}).get("position") or 0, (t or {}).get("duration") or 0)

    def stage_action(self, action: str) -> None:
        if action in ("app_menu", "item_menu"):
            self.stage.open_menu()
        elif action == "lyrics_view":
            self.stage.toggle_words()
        elif action == "toggle_hints":
            pass                                # there is no hint line here
        elif action == "toggle_video":          # the video is what is asked for, also when it was there before
            self.leave_visuals()
            if self.picture != "video":
                self.run_action(action)
        elif action in ("search", "mini_player", "show_keys"):
            self.leave_visuals()
            self.run_action(action)
        else:
            self.run_action(action)
            volume = self.current_song().get("volume")
            if self.staged and action in ("volume_up", "volume_down") and volume is not None:
                self.stage.say(f"volume {volume}")

    def leave_visuals(self) -> None:
        if not self.staged:
            return
        self.in_one_step(self.put_visuals_away)
        self.focus_page()

    def put_visuals_away(self) -> None:
        self.staged = False
        self.stage.stop()
        self.stage.hide()
        for w in (self.middlew, self.nowplaying, self.band):
            w.show()
        self.hints.setVisible(bool(self.cfg.get("show_hints", True)))
        self.place_screen()                     # they go on in the panel when they were there before
        if self.isFullScreen() and not getattr(self, "full_before_visuals", False):
            self.action_full_screen()

    def remember(self, key: str, value) -> None:
        if self.cfg.get(key) != value:
            self.cfg[key] = value
            self.save(**{key: value})

    def action_full_screen(self) -> None:
        self.in_one_step(self.toggle_full_screen)

    def toggle_full_screen(self) -> None:
        if self.mini:
            self.leave_mini()
        if self.isFullScreen():
            self.showMaximized() if getattr(self, "full_was_maximized", False) else self.showNormal()
            self.paint_frames()
        else:
            self.full_was_maximized = self.isMaximized()
            self.full_before_visuals = not self.staged
            self.before_full = rect_of(self.normalGeometry() if self.isMaximized() else self.geometry(),
                                       maximized=self.isMaximized())
            self.showFullScreen()
        if self.staged:
            self.stage.set_full(self.isFullScreen())
            self.stage.setFocus()

    def action_toggle_on_top(self) -> None:
        on = not self.cfg.get("on_top")
        self.cfg["on_top"] = on
        self.save(on_top=on)
        self.on_top_changed()
        self.sync_settings()
        self.flash("Kept on top" if on else "Not kept on top")

    def restore_window(self) -> None:
        w = self.cfg.get("qt_window") or {}
        if all(isinstance(w.get(k), int) for k in ("x", "y", "w", "h")):
            rect = QRect(w["x"], w["y"], max(400, w["w"]), max(300, w["h"]))
            screen = QGuiApplication.screenAt(rect.center())
            if screen is not None:
                self.setGeometry(rect)
        # shown maximized by show_first (not here: showing in the middle of being
        # built put a half-made window on screen)
        self.start_maximized = bool(w.get("maximized"))

    def show_first(self) -> None:
        """The first show, once everything is built: maximized if it was.
        Windows shows a new window white until its first frame is drawn, and
        the title bar grey until the theme reaches it: the window stays
        cloaked (shown, but not drawn by Windows) until its first frame is
        done, so the first thing on screen is the finished window."""
        cloaked = frame.cloak(self, True)
        if getattr(self, "start_maximized", False):
            self.showMaximized()
        else:
            self.show()
        if self.cfg.get("on_top"):
            self.keep_on_top(True)
        if cloaked:
            QApplication.processEvents()        # the first frame, drawn while still hidden
            self.repaint()
            self.setWindowOpacity(0.0)
            QTimer.singleShot(0, self.fade_in)
            QTimer.singleShot(800, self.unhide)         # never left hidden, whatever happened to the fade

    def fade(self, start: float, end: float, ms: int, done=None) -> None:
        """The window's opacity from start to end (Windows' own open and close
        animations do not play for a cloaked window, so the app draws its own)."""
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(0 if motion.reduced_motion() else ms)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic if end > start else QEasingCurve.Type.InCubic)
        if done is not None:
            anim.finished.connect(done)
        self.fade_anim = anim
        anim.start()

    def fade_in(self) -> None:
        if self.closing or getattr(self, "fading_out", False):
            return                              # closed before its first frame showed: it stays gone
        frame.cloak(self, False)
        self.fade(0.0, 1.0, FADE_IN_MS, done=lambda: self.setWindowOpacity(1.0))

    def unhide(self) -> None:
        if not self.closing and not getattr(self, "fading_out", False):
            frame.cloak(self, False)
            if getattr(self, "fade_anim", None) is None or \
                    self.fade_anim.state() != QPropertyAnimation.State.Running:
                self.setWindowOpacity(1.0)

    @staticmethod
    def native_windows() -> bool:
        return QGuiApplication.platformName() == "windows"

    def keep_on_top(self, on: bool) -> None:
        """Above other windows, or not. On Windows natively: changing Qt's flag
        rebuilds the window (it vanished, flashed white and came back)."""
        if self.native_windows():
            from ..launch import set_topmost
            set_topmost(int(self.winId()), on)
        else:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
            self.show()
            self.activateWindow()

    def save_window(self) -> None:
        """The window's place for next time. In the mini-player, the place
        the big window had before it (and the mini-player's own)."""
        if self.mini:
            m = rect_of(self.geometry())
            changes = {}
            key = self.mini_place()
            if m != self.cfg.get(key):
                self.cfg[key] = changes[key] = m
            if self.before_mini and self.before_mini != self.cfg.get("qt_window"):
                self.cfg["qt_window"] = self.before_mini
                changes["qt_window"] = self.before_mini
            if changes:
                self.save(**changes)
            return
        if self.isMinimized():
            return                      # a minimized window has no place worth keeping
        if self.isFullScreen():
            if getattr(self, "before_full", None) and self.before_full != self.cfg.get("qt_window"):
                self.cfg["qt_window"] = self.before_full
                self.save(qt_window=self.before_full)
            return
        g = self.normalGeometry() if self.isMaximized() else self.geometry()
        w = rect_of(g, maximized=self.isMaximized())
        if w != self.cfg.get("qt_window"):
            self.cfg["qt_window"] = w
            self.save(qt_window=w)

    # ---------- the setup ----------

    def maybe_setup(self) -> None:
        if self.state is None or self.state.get("logged_in") or self.setup_shown or self.state.get("reading_login"):
            return
        self.show_setup()

    def show_setup(self) -> None:
        """The card that logs in: every step for a new account, only the last
        one when a login ran out."""
        self.setup_shown = True
        if self.setup_card is not None:
            self.setup_card.raise_()
            self.setup_card.activateWindow()
            return
        cid = self.cfg.get("client_id") or ""
        ran_out = bool(cid) and self.state is not None and not self.state.get("logged_in")
        card = SetupDialog(self, cid, step="login" if ran_out else None)
        self.setup_card = card
        card.submitted.connect(self.start_login)
        card.logged_in.connect(lambda: self.flash("Logged in. Reading your library from Spotify..."))
        card.finished.connect(lambda _r: self.setup_closed(card))
        card.show()
        if self.state is not None:
            card.follow(self.state)

    def setup_closed(self, card) -> None:
        if self.setup_card is card:
            self.setup_card = None
        card.deleteLater()

    def log_out(self) -> None:
        if self.confirm("Log out of Spotify?", "The music stops. Your settings and your play history stay on this PC.",
                        "log out", "stay"):
            if self.changes.busy or self.changes.looking:
                self.flash("Finishing your changes...")
            self.log_out_when_done(time.time() + 20)

    def log_out_when_done(self, until: float) -> None:
        """The changes made a moment ago go out first; what did not get
        through in time is named."""
        if self.closing:
            return
        if (self.changes.busy or self.changes.looking) and time.time() < until:
            QTimer.singleShot(100, lambda: self.log_out_when_done(until))
            return
        unsent = self.changes.unsent()
        words = f"Logged out. Not done before it: {', '.join(unsent[:3])}" + (
            f" and {len(unsent) - 3} more" if len(unsent) > 3 else "") if unsent else "Logged out"
        self.client.post("/api/logout", {}, lambda r, e: self.flash(words, "error" if unsent else "note") if e is None
                         else self.flash(f"That did not work. {e}", "error"))

    def change_setting(self, key: str, value) -> None:
        """A control on the Settings page changed: apply and save."""
        if self.cfg.get(key) == value:
            return
        self.confirmed.setdefault(key, self.cfg.get(key))
        self.cfg[key] = value

        def answered(r, e) -> None:
            if e is None:
                self.confirmed[key] = value
                return
            if self.cfg.get(key) == value:          # the switch goes back to what is true
                self.cfg[key] = self.confirmed[key]
                self.sync_settings()
            self.flash(f"That did not work. {e}", "error")
        if key in DAEMON_SETTINGS:
            self.client.post("/api/settings", {key: value}, answered)
        else:
            self.save(**{key: value})
        if key == "layout":
            self.apply_layout(value, save=False)
        elif key == "show_sidebar":
            self.apply_layout(self.layout_key, save=False)
        elif key == "show_lyrics":
            self.apply_layout(self.layout_key, save=False)
        elif key == "show_hints":
            self.hints.setVisible(bool(value))
        elif key == "bar_lyric":
            self.fit_bar_lyric()
        elif key == "text_size":
            self.apply_theme(self.colours)
            self.apply_text_size()
        elif key == "side_playlists":
            self.fit_sidebar()
        elif key == "picture_size":
            self.apply_picture_size()
        elif key == "motion":
            motion.set_override({"full": False, "less": True}.get(value))
        elif key == "with_mixes":
            self.load_mixes()
        elif key in EXTRAS.values():
            self.show_extras()
        elif key == "mini_lyrics":
            self.nowplaying.big.set_overlay(bool(value))
        elif key == "on_top":
            self.on_top_changed()
        self.sync_settings()

    def start_login(self, client_id: str) -> None:
        """The background player opens Spotify's page in the browser; how it
        ends comes with the state (SetupDialog.follow)."""
        self.cfg["client_id"] = client_id
        self.save(client_id=client_id)

        def got(result, error):
            if self.setup_card is not None and (error or not isinstance(result, dict) or not result.get("url")):
                self.setup_card.failed(f"The login could not start. {error or (result or {}).get('error') or ''}")

        def ask(tries: int = 50) -> None:           # the background player reads the ID from the settings
            if self.unsaved and tries and not self.closing:
                QTimer.singleShot(200, lambda: ask(tries - 1))
            else:
                self.client.fetch("/api/login", got)
        ask()

    # ---------- settings and closing ----------

    def save(self, **changes) -> None:
        self.unsaved.update(changes)
        self.save_unsaved()

    def save_unsaved(self) -> None:
        """What changed goes into the settings; held by the background player
        for longer than a moment, it goes a little later: a key press does
        not wait for a file."""
        if not self.unsaved:
            return
        try:
            config.update(**self.unsaved)
        except config.Locked:
            self.save_timer.start()
            return
        except OSError as e:
            log.warning("could not save settings: %s", e)
        self.unsaved = {}

    def paint_frames(self) -> None:
        """Windows' title bar and border in the theme's colours, on every
        window of the app (the main window, the lyrics window, the video)."""
        c = self.colours
        for w in (self, self.lyrics_dialog):
            if w is not None:
                frame.paint_frame(w, c.background, c.foreground, c.rule)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self.closing:
            self.paint_frames()
            QTimer.singleShot(0, self.settle)

    def closeEvent(self, event) -> None:
        """Closing (the title bar, the taskbar, the app menu, Ctrl+Q): the
        window's place is remembered and the app ends. Nothing here shows
        the window again or changes its flags: in the mini-player that used
        to rebuild the native window while Windows was closing it, and the
        window came back instead of going."""
        if self.native_windows() and self.isVisible() and not self.isMinimized() \
                and not getattr(self, "fading_out", False):
            # a short fade first, then the close for real (from the fade's end)
            self.fading_out = True
            event.ignore()
            self.fade(self.windowOpacity(), 0.0, FADE_OUT_MS, done=self.close)
            return
        frame.cloak(self, True)                     # gone, without a closing frame drawn by Windows
        if self.boxed():
            self.board.settle_edges()
        self.save_window()
        if self.last_page_timer.isActive():         # the page chosen a moment ago is saved, not lost
            self.last_page_timer.stop()
            self.save(last_page=self.cfg.get("last_page"))
        if self.lyrics_dialog is not None:
            self.lyrics_dialog.close()              # saves its place (lyrics_dialog_closed)
        self.closing = True
        if self.stage is not None:
            self.stage.stop()
        if self.sizes_timer.isActive():
            self.save_sizes()
        if self.offset_timer.isActive():
            self.offset_timer.stop()
            self.save_lyrics_offset()
        if self.video is not None:
            try:
                self.video.shutdown()
            except Exception:           # noqa: BLE001  the video must not keep the window open
                log.exception("video shutdown")
            if getattr(self.video, "unsaved", False):
                self.unsaved["video"] = self.video.vcfg     # written with the window's last ones (main)
        self.client.stop()
        super().closeEvent(event)
        QTimer.singleShot(0, QApplication.instance().quit)   # even if some other window of ours is still up


class LyricsDialog(QWidget):
    """All of the song's lyrics beside the cover: a window of its own over
    the app. The move keys read ahead, open plays from the line in the
    middle, back closes, and Shift with the seek keys changes the timing
    (nothing pressed by habit does)."""

    def __init__(self, parent: MainWindow):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Lyrics")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)     # its keys come here (nothing inside takes the focus)
        self.main = parent
        self.resize(900, 600)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 16, 16, 16)
        row.setSpacing(24)
        left = QVBoxLayout()
        self.cover = QLabel()
        self.cover.setAccessibleName("cover")
        self.cover.setScaledContents(True)
        left.addWidget(self.cover)
        self.title = QLabel("")
        self.title.setObjectName("np-title")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.by = ClickLabel("")            # the artists: a click opens the artist's page in the window
        self.by.clicked.connect(self.open_artist)
        self.album = ClickLabel("")         # the album likewise
        self.album.setObjectName("np-sub")
        self.album.clicked.connect(self.open_album)
        self.track = None
        self.source = QLabel("")
        self.source.setTextFormat(Qt.TextFormat.PlainText)
        self.source.setObjectName("np-sub")
        k = parent.key_words
        self.foot = QLabel(f"{k('up')} and {k('down')} read ahead, {k('open')} plays from the line in the middle, "
                           f"{k('back')} closes. Too early or late? {k('seek_back')} and {k('seek_forward')} move the timing.")
        self.foot.setObjectName("np-sub")
        self.foot.setWordWrap(True)
        self.told = ""                      # what tell() says now
        self.told_timer = QTimer(self)
        self.told_timer.setSingleShot(True)
        self.told_timer.timeout.connect(self.told_enough)
        self.heart = Heart()                # as in the bar: whether it is liked, and a click changes it
        self.heart.clicked.connect(lambda: (parent.run_action("like_playing"), parent.tell_dialog("like_playing")))
        name = QHBoxLayout()
        name.setSpacing(0)
        name.addWidget(self.title)
        name.addWidget(self.heart)
        name.addStretch(1)
        left.addLayout(name)
        for w in (self.by, self.album, self.source):
            left.addWidget(w)
        left.addStretch(1)
        left.addWidget(self.foot)
        self.source.setWordWrap(True)
        self.leftw = QWidget()
        self.leftw.setLayout(left)
        row.addWidget(self.leftw)
        self.panel = CoverLyrics()          # the spotlight look, as the mini-player's picture has
        self.panel.set_spotlight(True)
        c = parent.colours
        self.panel.set_colours(c.accent, c.foreground, c.muted, c.background)
        self.panel.seek_to_ms.connect(parent.seek_ms)
        self.panel.word_clicked.connect(parent.lyrics_again)
        row.addWidget(self.panel, 1)
        self.fit()

    def fit(self) -> None:
        """The column beside the lyrics as wide as its words need at this
        text size; the cover takes what height they leave, the help goes
        first."""
        fm = self.fontMetrics()
        wide = max(200, 28 * fm.horizontalAdvance("0"))
        self.leftw.setFixedWidth(wide)
        self.setMinimumSize(wide * 2, 14 * fm.height())
        help_h = self.foot.heightForWidth(wide) + fm.height()
        self.foot.setVisible(self.height() >= 5 * fm.height() + help_h + 160)
        room = self.height() - 32 - 7 * fm.height() - (help_h if not self.foot.isHidden() else 0)
        side = max(0, min(wide - 20, room))
        self.cover.setVisible(side >= 48)
        self.cover.setFixedSize(max(48, side), max(48, side))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit()

    def open_artist(self) -> None:
        self.main.open_playing_artist()
        self.main.raise_()
        self.main.activateWindow()

    def open_album(self) -> None:
        album = album_with_id((self.track or {}).get("album"))
        if album.get("id"):
            self.main.open_item("album", album)
            self.main.raise_()
            self.main.activateWindow()

    def set_cover(self, pixmap) -> None:
        if self.main.video is not None and self.main.video.on:
            return                          # the video's frames show here instead
        self.cover.setPixmap(pixmap if pixmap is not None else QPixmap())

    def show_frame(self, image) -> None:
        side = self.cover.width()
        self.cover.setPixmap(QPixmap.fromImage(image.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                            Qt.TransformationMode.FastTransformation)))

    def show_song(self, t: dict, e: dict) -> None:
        self.track = t
        has_artist = bool(self.main.artist_links(t))
        has_album = bool(album_with_id(t.get("album")).get("id"))
        self.by.setCursor(Qt.CursorShape.PointingHandCursor if has_artist else Qt.CursorShape.ArrowCursor)
        self.album.setCursor(Qt.CursorShape.PointingHandCursor if has_album else Qt.CursorShape.ArrowCursor)
        name = t.get("name") or ""
        liked = like_state(t)
        self.heart.set_liked(liked)
        self.heart.setVisible(liked is not None)
        room = self.cover.width() - (self.heart.room() if liked is not None else 0)
        self.title.setText(self.title.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, room))
        self.title.setToolTip(thememod.tip_text(name))
        self.by.setText(", ".join(a.get("name", "") if isinstance(a, dict) else str(a) for a in t.get("artists") or []))
        album = (t.get("album") or {}).get("name") or ""
        self.album.setText(self.album.fontMetrics().elidedText(album, Qt.TextElideMode.ElideRight, self.cover.width()))
        self.album.setToolTip(thememod.tip_text(album))
        if self.told:
            self.source.setText(self.told)          # a word of tell() stays its two seconds, whatever is drawn anew
        elif e and e.get("status") == "found":
            kind = "synced" if e.get("synced") else "not synced"
            off = e.get("offset_ms") or 0
            self.source.setText(f"lyrics: {e.get('source')}, {kind}" + (f", timing {off / 1000:+.2f} s" if off else ""))
        else:
            self.source.setText("")

    def tell(self, text: str) -> None:
        """For two seconds, where the lyrics' source stands."""
        self.told = text
        self.source.setText(text)
        self.told_timer.start(2000)

    def told_enough(self) -> None:
        self.told = ""
        t = self.main.now()
        if t:
            self.show_song(t, self.main.lyrics_cache.get(t.get("id")) or {})

    def keyPressEvent(self, event) -> None:
        name = keymod.key_name(event)
        action = keymod.action_for(self.main.keymap, name)
        if action in ("lyrics_view", "back") or name == "escape":
            self.close()
        elif action == "up":
            self.panel.scroll_by(-1)
        elif action == "down":
            self.panel.scroll_by(1)
        elif name in ("pageup", "pagedown"):
            self.panel.scroll_by(-10 if name == "pageup" else 10)
        elif action == "open":
            if self.panel.word:                 # what the panel offers: ask for them again
                self.main.lyrics_again()
            elif not self.panel.play_from_middle():
                self.panel.follow_again()
        elif action in ("seek_back", "seek_forward"):
            self.main.nudge_lyrics(LYRICS_STEP_MS if action == "seek_forward" else -LYRICS_STEP_MS)
        elif action in ("toggle_play", "next_track", "prev_track", "like_playing", "volume_up", "volume_down"):
            self.main.run_action(action)
            self.main.tell_dialog(action)
        elif action in ("app_menu", "item_menu", "search", "show_keys", "mini_player"):
            self.close()
            self.main.activateWindow()
            self.main.run_action(action)
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self.main.lyrics_dialog_closed()
        super().closeEvent(event)
