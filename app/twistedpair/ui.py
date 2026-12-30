"""Terminal UI (Textual).

Now-playing block on top (lyrics area toggleable), collapsible sidebar and a
content area below, a status line and key hints at the bottom. Talks to the
daemon over its local HTTP API and starts the daemon if it is not running.

Keys come from DEFAULT_KEYMAP; %APPDATA%\\TwistedPair\\keymap.toml can
override any action, e.g.

    [keys]
    toggle_play = ["space", "c"]
    next_track = "n"
"""

import bisect
import ctypes
import io
import re
import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
import tomllib
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import quote, urlencode

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.keys import _character_to_key
from textual.screen import ModalScreen
from textual.color import Color
from textual.css.query import NoMatches
from textual.widgets import Input, Label, ListItem, ListView, OptionList, Static
from textual.widgets.option_list import Option

from . import config, keylayout, launch, links, themes, views
from .client import DaemonDown, DaemonError
from .client import call as daemon_call
from .client import get_bytes as daemon_bytes
from .views import LIKED, fmt_ms

PAGES = [
    ("home", "Home"), ("liked", "Liked Songs"), ("playlists", "Playlists"),
    ("albums", "Albums"), ("artists", "Artists"), ("history", "History"), ("search", "Search"),
    ("top", "Top"), ("friends", "Friends"), ("queue", "Queue"), ("devices", "Devices"),
]

# sidebar entry -> page class; the rest are placeholders until their phase
PAGE_CLASSES = {
    "home": views.HomePage, "history": views.HistoryPage, "top": views.TopPage,
    "search": views.SearchPage, "liked": views.LikedPage, "playlists": views.PlaylistsPage,
    "albums": views.SavedAlbumsPage, "artists": views.FollowedArtistsPage,
    "queue": views.QueuePage, "devices": views.DevicesPage,
}

PAGE_TEXT = {
    "friends": "What your friends are playing.",
    "queue": "What plays next.",
    "devices": "Your Spotify Connect devices.",
}

# action -> keys. A key may be a Textual key name ("space", "right", "ctrl+q")
# or the literal character it types ("?", "+", "W"). A
# dozen hot keys, each hand complete on its own half of the keyboard - the left
# hand's keys first, then the right hand's; Space is the only shared key.
# Everything else is in the item menu and the app menu. Keys follow their
# position on every layout (keylayout.py).
DEFAULT_KEYMAP = {
    "up": ["w", "up"],
    "down": ["s", "down"],
    "back": ["a", "escape", "left", "backspace"],
    "open": ["d", "right", "enter"],
    "toggle_play": ["space"],
    "prev_track": ["q", ","],
    "next_track": ["e", "."],
    # Ctrl + down / up: the menus where a layout's key in the M or ; place is an
    # accent key that types nothing (Greek ;, Tamil); right Ctrl sits by the arrows
    "item_menu": ["r", "m", "ctrl+down"],
    "app_menu": ["g", ";", "ctrl+up"],
    "search": ["f", "/"],
    "like_playing": ["x", "'"],
    "lyrics_view": ["c", "l"],
    "player_mode": ["tab", "p"],
    "mini_player": ["shift+tab", "P"],  # in and out of the mini-player (inside it Tab / P / Esc leave too)
    "show_keys": ["f1", "\\"],
    "toggle_hints": ["h"],              # H for hidden: the hint line slides away and back (either hand)
    # shortcuts without player mode (Shift + the move / back / open keys)
    "seek_back": ["A", "shift+left"],
    "seek_forward": ["D", "shift+right"],
    "volume_up": ["W", "shift+up"],
    "volume_down": ["S", "shift+down"],
    "quit": ["ctrl+q"],
}
# The keys each hand uses (tools/layout_test.py checks each hand is complete).
LEFT_KEYS = {"w", "s", "a", "escape", "d", "space", "q", "e", "r", "g", "f", "x", "c", "tab", "f1", "A", "D", "W", "S",
             "ctrl+q", "h", "shift+tab"}
RIGHT_KEYS = {"up", "down", "left", "backspace", "right", "enter", "space", ",", ".", "m", ";", "/", "'", "l", "p", "\\",
              "shift+left", "shift+right", "shift+up", "shift+down", "ctrl+q", "ctrl+down", "ctrl+up", "h", "P"}
# Each hand must reach these directly on every everyday layout; everything
# else is also in the menus (search, like, the key list in the app menu).
CORE_ACTIONS = ("up", "down", "back", "open", "toggle_play", "prev_track", "next_track", "item_menu", "app_menu",
                "player_mode")

# The F1 list: (action or None for a heading / note, what it does). Actions
# without keys are reached through the menu named by the heading above them.
KEY_HELP = [
    (None, "Hot keys"),
    ("up", "move up"), ("down", "move down"), ("back", "back (also closes menus and player mode)"),
    ("open", "open, or play the selected song"), ("toggle_play", "play or pause"),
    ("prev_track", "previous song"), ("next_track", "next song"),
    ("item_menu", "item menu: actions for the selected row, or the playing song"),
    ("app_menu", "app menu: pages and switches"), ("search", "search Spotify"),
    ("like_playing", "like or unlike the playing song"),
    ("lyrics_view", "all lyrics of the playing song (again: close)"),
    ("player_mode", "player mode: arrows seek and change the volume"),
    ("mini_player", "the mini-player, a tiny window on top (inside it: Tab, P or Esc come back)"),
    ("show_keys", "this list (a menu: Enter runs a line)"),
    ("toggle_hints", "hide the key hint line (it slides away; again: back)"),
    ("seek_back", "5 s back"), ("seek_forward", "5 s ahead"), ("volume_up", "louder"), ("volume_down", "quieter"),
    ("quit", "quit (music keeps playing in the background)"),
    (None, ""),
    (None, "In the item menu"),
    ("play_next", "play the song next"), ("queue_add", "add the song to the end of your queue"),
    ("add_to_playlist", "add the song to one of your playlists"),
    ("toggle_saved", "like or unlike the song, save the album, follow the artist"),
    ("go_album", "go to the album"), ("go_artist", "go to the artist"), ("copy_link", "copy the link"),
    ("move_up", "move up in your playlist or queue"), ("move_down", "move down in your playlist or queue"),
    ("remove_from_playlist", "remove from your playlist or queue (asks first)"),
    ("clear_queue", "clear your queue (asks first)"), ("rename_playlist", "rename a playlist"),
    ("move_to_folder", "put a playlist in a folder"), ("new_playlist", "new playlist"),
    ("toggle_saved_page", "save or follow the album or artist of the page"),
    (None, ""),
    (None, "In the app menu"),
    ("page_home", "Home"), ("page_queue", "Queue"), ("page_devices", "Devices (Enter moves playback there)"),
    ("toggle_shuffle", "shuffle on or off"), ("cycle_repeat", "repeat: off, all, one"),
    ("sleep_timer", "sleep timer"), ("toggle_lyrics", "show or hide lyrics"),
    ("filter", "filter the list"), ("sort_column", "sort by the next column"), ("sort_reverse", "reverse the order"),
    ("refresh_library", "reload your library from Spotify"), ("undo", "undo the last removal from a playlist"),
    ("toggle_sidebar", "show or hide the sidebar"),
    ("choose_theme", "colour theme"), ("choose_layout", "layout: where the player, lists and lyrics go"), ("quit_and_stop", "quit and stop everything (music and background player)"),
    (None, ""),
    (None, "In player mode: Left and Right (A, D) seek, Up and Down (W, S) change the volume, faster when held; "
           "the search key (/ or F) switches shuffle, the item menu key (M or R) cycles repeat."),
    (None, "In the lyrics view: Up and Down (W, S) scroll and stop following the song, Enter (F) follows it "
           "again, Left and Right (A, D) change the timing."),
    (None, "Paste a Spotify link anywhere (outside a text box) or into Search to open it."),
    (None, "Keys follow their place on the keyboard on every layout (Russian, Georgian, AZERTY...)."),
]

# Layouts: one widget tree, a layout is a class on the main screen
# and CSS places, docks or hides the slots. (key, name, what it looks like)
LAYOUTS = [
    ("framed", "Framed", "player on top with cover and lyrics, sidebar, list"),
    ("desktop", "Desktop", "sidebar, list, cover and lyrics on the right, player along the bottom"),
    ("classic", "Classic", "sidebar, list, player along the bottom; no lyrics"),
    ("tabs", "Tabs", "page names along the top, the list full width, player at the bottom"),
    ("compact", "Compact", "a small window: player and the lyric line on top, page names, the list"),
    ("mini", "Mini", "a tiny window on top of others: the cover, the song, the lyric line, the controls"),
]
# Dropped after trying them (2026-11-12): Split (too close to Desktop), Stage
# (hard to move around in; the lyrics view is the big song screen). Mini came
# back as the mini-player: no list at all; a page, the
# search, the lyrics view or the key list leaves it for the layout before.
BAR_LAYOUTS = {"desktop", "classic", "tabs"}       # the player is a strip under the list
TAB_LAYOUTS = {"tabs", "compact"}                  # page names in a row instead of the sidebar
SIDE_LAYOUTS = {"desktop"}                         # big cover and lyrics in #side
COMPACT_SIZE = (72, 24)       # cells the Compact window is made; leaving it puts the old size back
MINI_SIZE = (52, 8)           # the mini-player: title row, six rows of player, the status row
MINI_COVER_ROWS = 6
SMALL_LAYOUTS = {"compact": COMPACT_SIZE, "mini": MINI_SIZE}     # layouts that size the window
# The smallest window (cells) each layout is held at: a resize below it grows
# back once the resize settles (the terminal reports sizes; it cannot be told a
# minimum). Measured headless 2026-11-12 (tools/size_probe): nothing overflows
# far below these, so they are about use, not about breaking.
TERMINAL_ROWS_OVER = 2        # Windows Terminal 1.23 gives two rows more than CSI 8 t asks (checked 2026-11-12)
MIN_SIZES = {"framed": (80, 24), "desktop": (100, 28), "classic": (80, 22), "tabs": (80, 22), "compact": (60, 16),
             "mini": (30, 3)}
SMALL_COVER_ROWS = 3          # the cover in a player strip
SIDE_LYRICS_ROWS = 8          # Desktop: the lyrics under the big cover get at least this many rows

# The hint line: what each hand's keys do, for the hand last used.
HINTS = (("toggle_play", "play"), ("prev_track", "previous"), ("next_track", "next"), ("item_menu", "item menu"),
         ("app_menu", "app menu"), ("player_mode", "player"), ("lyrics_view", "lyrics"), ("show_keys", "all keys"),
         ("toggle_hints", "hide"))

log = logging.getLogger(__name__)

SEEK_MS = 5000
SKIP_TTL = 6.0          # seconds a shown-ahead song waits for the player (skips through the queue take ~1 s each)
BURST_QUIET = 0.3       # a burst of n / p ends this long after the last press; then one jump is sent
PENDING_TTL = 3.0       # seconds an optimistic volume/seek value is shown before trusting the daemon again
# Rapid repeats of these collapse to the latest value: only the final choice
# is sent, so spamming s or r never leaves a backlog flipping it afterwards.
COALESCED = {"volume", "seek", "shuffle", "repeat", "play_context"}     # a newer one replaces a queued one
REPEAT_NAMES = ["off", "all", "one"]
REPEAT_NEXT = ["context", "track", "off"]     # Web API value to set after each mode
PAIR_WAIT = 0.03        # seconds a possible first of two letters from one key waits for the second
LYRICS_STEP_MS = 250    # one press of the lyrics timing keys
LYRICS_RETRY = 30       # seconds before lyrics that could not be loaded are asked for again
LYRICS_RECHECK = 300    # ... and "nothing found" or not-synced ones (the daemon looks again after as long)
LYRICS_KEEP = 40        # songs whose lyrics the UI keeps in memory (n then p shows them at once)
COVER_PIXELS = 640      # covers are decoded at up to this size: the big cover (Desktop, Stage) shows ~400 px,
                        # and the image widget scales down for the small one (160 made the big one blurry)
COVER_ROWS = 6          # the now-playing block's height inside its frame
PLAYER_VOLUME_STEPS = ((0.5, 1), (1.5, 2), (float("inf"), 5))     # (held up to seconds, % per press)
PLAYER_SEEK_STEPS = ((1.0, 5000), (float("inf"), 15000))           # (held up to seconds, ms per press)
REPEAT_GAP = 0.15       # a key repeat arrives within this; a longer gap is a new press
HINTS_SLIDE_S = 0.18    # how long the hint line takes to slide away or back (H)
CoverImage = None       # textual_image's widget, set in main() when the terminal can show images


def steady_sixel_covers() -> None:
    """Stop the cover blinking. textual-image 0.14.2 (pinned) paints the
    image's cells blank and then sends the picture on every redraw; any key
    that redraws the screen (Enter, n, p, a click) showed the blank for a
    moment. Covers are opaque and fill their cells, so the blank is not
    needed: the cells are skipped instead and the old picture stays until the
    new one replaces it."""
    from rich.control import Control, ControlType
    from rich.segment import Segment
    from textual.strip import Strip
    from textual_image.widget import sixel

    impl = getattr(sixel, "_ImageSixelImpl", None)
    if impl is None or getattr(impl.render_lines, "steady", False):
        return
    original = impl.render_lines

    def render_lines(self, crop):
        lines = original(self, crop)
        skip = Segment(Control((ControlType.CURSOR_FORWARD, crop.width)).segment.text)
        out = []
        for strip in lines:
            segments = list(strip)
            if segments and not segments[0].control and not segments[0].text.strip():
                segments[0] = skip              # the blanking segment
            out.append(Strip(segments, cell_length=crop.width))
        return out

    render_lines.steady = True
    impl.render_lines = render_lines

    # Sixel paints in bands of 6 pixel rows. Windows Terminal draws sixels on a
    # virtual 10 x 20 cell (the library's fallback, since the terminal answers
    # no cell-size query), so a picture of 4, 5, 7 or 8 rows is not a whole
    # number of bands tall: its last band ran into the row below, and at the
    # bottom edge of a small window that scrolled the terminal. The picture is
    # cut to whole bands (at most 5 pixels off its bottom) so it stays in its rows.
    original_scale = impl._scale_image

    def _scale_image(self, image_data, terminal_sizes):
        data = original_scale(self, image_data, terminal_sizes)
        whole = data.height - data.height % 6
        if 0 < whole < data.height:
            data = data.cropped(0, 0, data.width, whole)
        return data

    impl._scale_image = _scale_image


REAL_CELL_PX = None     # (width, height) of a cell in real pixels, measured from our window (main)


def measure_real_cell() -> None:
    """The real size of a cell, for sizing the window in pixels. Windows
    Terminal answers no cell-size query, so the picture library guesses 10 x
    20 (which is also the terminal's own sixel grid, so pictures keep using
    it); the window is a different matter: with a guessed 20 where the real
    cell is 20.4 an 8-row window came out 7 rows tall."""
    global REAL_CELL_PX
    import shutil
    try:
        cols, rows = shutil.get_terminal_size()
        REAL_CELL_PX = launch.measure_cell_px(launch.own_terminal_window(), cols, rows)
    except Exception:
        REAL_CELL_PX = None


def decode_cover(data: bytes):
    """A cover's JPEG bytes as a small RGB picture. Pillow reads JPEG only
    here (its other formats are where most of its past bugs were) and refuses
    anything over 4 megapixels (covers are 640 x 640); over the limit Pillow
    only warns, so the warning is made an error."""
    import warnings
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 2048 * 2048
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as im:
            im.draft("RGB", (COVER_PIXELS, COVER_PIXELS))     # JPEG decodes straight at a smaller size
            im = im.convert("RGB")
            im.thumbnail((COVER_PIXELS, COVER_PIXELS))
            return im.copy()


def lyric_index(synced: list, pos_ms: float) -> int:
    """Index of the line being sung at pos_ms, -1 before the first."""
    return bisect.bisect_right([t for t, _ in synced], pos_ms) - 1


def fmt_offset(ms: int) -> str:
    return f"{ms / 1000:+.2f} s"


def load_keymap() -> dict:
    keymap = {action: list(keys) for action, keys in DEFAULT_KEYMAP.items()}
    if config.KEYMAP_FILE.exists():
        with open(config.KEYMAP_FILE, "rb") as f:
            user = tomllib.load(f).get("keys", {})
        for action, keys in user.items():
            if action in keymap:
                keymap[action] = [keys] if isinstance(keys, str) else list(keys)
    return keymap


def start_daemon() -> None:
    """Starts the daemon detached and windowless, so it keeps playing after the
    UI closes. pythonw: with python.exe, the venv launcher's child got its own
    console, which showed up as an extra terminal tab."""
    pkg_parent = Path(__file__).resolve().parent.parent
    env = launch.child_env()
    env["PYTHONPATH"] = str(pkg_parent) + os.pathsep + env.get("PYTHONPATH", "")
    exe = Path(sys.executable).with_name("pythonw.exe")
    if not exe.exists():
        exe = Path(sys.executable)
    subprocess.Popen([str(exe), "-m", "twistedpair", "daemon"], cwd=pkg_parent, env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


# ---------- screens ----------

class KeysScreen(ModalScreen):
    """Every action with its keys, and a menu of them: up and down choose an
    action, Enter runs it. F1, the arrows and Enter type the same on every
    keyboard layout, so every action can be reached even where a layout
    cannot type its shortcut (see keylayout.py, tools/layout_test.py)."""
    DEFAULT_CSS = """
    KeysScreen { align: center middle; }
    #keys-box { width: 108; height: auto; }
    #keys-title { color: $accent; text-style: bold; margin-bottom: 1; }
    #keys-foot { color: $text-muted; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", show=False), Binding("backspace", "dismiss", show=False),
                Binding("left", "dismiss", show=False), Binding("a", "dismiss", show=False),
                Binding("f1", "dismiss", show=False), Binding("backslash", "dismiss", show=False),
                Binding("w", "move(-1)", show=False), Binding("s", "move(1)", show=False),
                Binding("d", "pick", show=False), Binding("right", "pick", show=False)]

    def __init__(self, title: str, rows: list, foot):
        """rows: [(action or None for a note, Text)]; foot: the key line"""
        super().__init__()
        self.title_text, self.rows, self.foot = title, rows, foot

    def compose(self) -> ComposeResult:
        with Vertical(id="keys-box"):
            yield Static(self.title_text, id="keys-title")
            yield OptionList(*[Option(text, id=action, disabled=action is None) for action, text in self.rows],
                             id="keys")
            yield Static(self.foot, id="keys-foot")

    def on_mount(self) -> None:
        views.fit_list(self, 6)

    def on_resize(self, event) -> None:
        views.fit_list(self, 6)

    def action_move(self, step: int) -> None:
        keys = self.query_one(OptionList)
        keys.action_cursor_down() if step > 0 else keys.action_cursor_up()

    def action_pick(self) -> None:
        self.query_one(OptionList).action_select()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class SetupScreen(ModalScreen):
    """First run: what to make on Spotify's developer site, then the Client ID
    and the login. Closes by itself once the daemon is logged in; Esc closes it
    until the next start."""
    DEFAULT_CSS = """
    SetupScreen { align: center middle; }
    #setup-box { width: 90; height: auto; }
    #setup-status { color: $text-muted; height: auto; }
    """
    BINDINGS = [Binding("escape", "dismiss", show=False)]

    def compose(self) -> ComposeResult:
        port = self.app.port
        text = (
            "Set up TwistedPair (once)\n\n"
            "TwistedPair talks to Spotify through a developer app of your own.\n\n"
            "1. Open https://developer.spotify.com/dashboard and log in with your Spotify account.\n"
            "2. Create an app. Name and description: anything.\n"
            f"   Redirect URI, exactly:  http://127.0.0.1:{port}/callback\n"
            "   APIs used: Web API and Web Playback SDK. Save.\n"
            "3. In the app's settings, copy the Client ID, paste it below and press Enter.\n"
            "4. Your browser asks you to allow access. After that this window closes by itself.\n\n"
            "Playback needs Spotify Premium. Esc closes this window until the next start.")
        with Vertical(id="setup-box"):
            yield Static(Text(text))
            yield Input(placeholder="Client ID (32 letters and digits)", id="setup-id")
            yield Static(id="setup-status")

    def on_mount(self) -> None:
        self.query_one("#setup-id", Input).focus()
        self.set_interval(1.0, self.check_done)

    def check_done(self) -> None:
        if (self.app.daemon or {}).get("logged_in"):
            self.dismiss()

    def status(self, msg: str) -> None:
        self.query_one("#setup-status", Static).update(Text(msg))

    def on_input_submitted(self, event) -> None:
        event.stop()
        client_id = event.value.strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}", client_id):
            self.status("A Client ID is 32 letters and digits (0-9, a-f). Copy it from the app's settings.")
            return
        config.update(client_id=client_id)
        self.app.cfg["client_id"] = client_id
        self.status("Opening the Spotify login in your browser...")
        self.login()

    @work(thread=True, group="setup-login")
    def login(self) -> None:
        try:
            url = self.app.start_login()
            msg = f"Allow access in the browser window. If none opened, go to:\n{url}"
        except (DaemonDown, DaemonError) as e:
            msg = f"The login could not start: {e}"
        try:
            self.app.call_from_thread(self.status, msg)
        except Exception:
            pass


class LyricsScreen(ModalScreen):
    """All of the song's lyrics, the current line highlighted and kept in the
    middle. Scrolling by hand (keys, mouse wheel, scrollbar) stops the
    following until the follow key or the next song; playback and lyrics
    timing keys keep working (TwistedPairApp.on_key)."""
    DEFAULT_CSS = """
    LyricsScreen { align: center middle; }
    #lyrics-box { width: 90%; height: 90%; padding: 1 2; layout: horizontal; }
    /* the left column: the cover, the song under it, where the lyrics came from, the time */
    #lyrics-left { width: 30; height: 1fr; margin-right: 3; }
    #lyrics-cover { height: 12; width: 24; }
    #lyrics-cover.empty { display: none; }
    #lyrics-title { color: $accent; text-style: bold; margin-top: 1; }
    #lyrics-title, #lyrics-by { height: auto; text-wrap: nowrap; text-overflow: ellipsis; }
    #lyrics-album, #lyrics-source { color: $text-muted; height: auto; }
    #lyrics-source { margin-top: 1; }
    #lyrics-time { margin-top: 1; height: auto; }
    #lyrics-right { width: 1fr; height: 1fr; }
    #lyrics-scroll { height: 1fr; }
    #lyrics-foot { height: auto; color: $text-muted; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", show=False), Binding("backspace", "dismiss", show=False),
                Binding("s", "scroll(1)", show=False), Binding("down", "scroll(1)", show=False),
                Binding("w", "scroll(-1)", show=False), Binding("up", "scroll(-1)", show=False),
                Binding("pagedown", "scroll(10)", show=False), Binding("pageup", "scroll(-10)", show=False),
                Binding("d", "nudge(1)", show=False), Binding("right", "nudge(1)", show=False),
                Binding("a", "nudge(-1)", show=False), Binding("left", "nudge(-1)", show=False),
                Binding("enter", "follow", show=False), Binding("f", "follow", show=False)]
    OWN_KEYS = {"escape", "backspace", "s", "w", "up", "down", "pagedown", "pageup", "d", "a", "right", "left",
                "enter", "f"}

    def __init__(self):
        super().__init__()
        self.shown = None
        self.following = True
        self.auto_y = None          # where the view was put by following; anything else is the user's scroll

    def compose(self) -> ComposeResult:
        with Vertical(id="lyrics-box"):
            with Vertical(id="lyrics-left"):
                if CoverImage is not None:
                    yield CoverImage(id="lyrics-cover")
                yield Static(id="lyrics-title")
                yield Static(id="lyrics-by")
                yield Static(id="lyrics-album")
                yield Static(id="lyrics-source")
                yield Static(id="lyrics-time")
            with Vertical(id="lyrics-right"):
                with VerticalScroll(id="lyrics-scroll"):
                    yield Static(id="lyrics-text")
                yield Static(id="lyrics-foot")

    def on_mount(self) -> None:
        self.size_cover()
        self.set_cover(self.app.cover_image)
        self.render_foot()
        self.refresh_view()
        self.set_interval(0.1, self.refresh_view)

    def size_cover(self) -> None:
        """The cover square, about a third of the box wide, never taller than
        leaves room for the song under it; the column is as wide as the cover."""
        app = self.app
        if not app.image_cell or not self.query("#lyrics-cover"):
            return
        box_w, box_h = int(app.size.width * 0.9) - 4, int(app.size.height * 0.9) - 2
        cw, ch = app.image_cell
        rows = max(4, min(box_h - 9, int(box_w * 0.32 * cw / ch)))
        cols = max(8, int(rows * ch / cw))
        cover = self.query_one("#lyrics-cover")
        cover.styles.height, cover.styles.width = rows, cols
        self.query_one("#lyrics-left").styles.width = cols

    def set_cover(self, image) -> None:
        for cover in self.query("#lyrics-cover"):
            cover.image = image
            cover.set_class(image is None, "empty")

    def on_resize(self, event) -> None:
        self.size_cover()

    def render_foot(self) -> None:
        app = self.app
        follow = [k for k in ("enter", "f") if k in (RIGHT_KEYS if app.hand == "right" else LEFT_KEYS)]
        items = [(app.hand_keys("up")[:1] + app.hand_keys("down")[:1], "scroll"),
                 (app.hand_keys("back")[:1] + app.hand_keys("open")[:1], "timing"),
                 (app.hand_keys("lyrics_view")[:1], "close")]
        if not self.following:
            items.insert(1, (follow, "follow the song again"))
        self.query_one("#lyrics-foot", Static).update(views.key_line(app, items))

    def set_following(self, on: bool) -> None:
        if on != self.following:
            self.following = on
            self.auto_y = None
            self.render_foot()

    def action_nudge(self, direction: int) -> None:
        self.app.nudge_lyrics(direction * LYRICS_STEP_MS)

    def action_scroll(self, rows: int) -> None:
        self.set_following(False)
        self.query_one("#lyrics-scroll").scroll_relative(y=rows, animate=False)

    def action_follow(self) -> None:
        self.set_following(True)
        self.refresh_view()

    def refresh_view(self) -> None:
        app = self.app
        t = app.now()
        e = app.lyrics_for(t)
        synced = (e or {}).get("synced")
        idx = lyric_index(synced, t["position"] + e.get("offset_ms", 0)) if synced and t else None
        key = (t and t.get("id"), e and e.get("status"), idx, e and e.get("offset_ms"))
        scroll = self.query_one("#lyrics-scroll")
        # moved by anything but the following (mouse wheel, scrollbar): stop following
        if self.following and self.auto_y is not None and abs(scroll.scroll_y - self.auto_y) >= 1:
            self.set_following(False)
        if self.shown and key[0] != self.shown[0]:
            self.set_following(True)        # a new song starts at its top line
        if t:
            left = self.query_one("#lyrics-left")
            self.query_one("#lyrics-time", Static).update(
                app.progress_line(t, max(16, left.content_size.width), with_toggles=False))
        if key != self.shown:
            self.shown = key
            if t:
                name = Text(t["name"], no_wrap=True, overflow="ellipsis")
                if t.get("liked"):
                    name.append(f"  {LIKED}")
                self.query_one("#lyrics-title", Static).update(name)
                self.query_one("#lyrics-by", Static).update(Text(", ".join(t["artists"]), no_wrap=True,
                                                                 overflow="ellipsis"))
                album = t["album"]["name"] + (f" ({t['album']['year']})" if t["album"].get("year") else "")
                self.query_one("#lyrics-album", Static).update(Text(album))
            else:
                self.query_one("#lyrics-title", Static).update(Text("Nothing playing"))
                for part in ("#lyrics-by", "#lyrics-album", "#lyrics-time"):
                    self.query_one(part, Static).update("")
            self.query_one("#lyrics-source", Static).update(Text(app.lyrics_label(e) or ""))
            text = Text(no_wrap=True, overflow="ellipsis")
            hot = f"bold {views.accent(app)}"
            if synced:
                for i, (_, line) in enumerate(synced):
                    text.append((line or "...") + "\n", style=hot if i == idx else "dim" if idx is not None and i < idx else "")
            elif e and e.get("plain"):
                text.append("\n".join(e["plain"]))
            else:
                text.append(app.lyrics_message(t, e), style="dim")
            self.query_one("#lyrics-text", Static).update(text)
        if idx is not None and self.following:
            scroll.scroll_to(y=max(0, idx - scroll.size.height // 2), animate=False, immediate=True)
            self.auto_y = scroll.scroll_y


class TitleBar(Static):
    """The window's own title row: it opens in focus mode, without Windows
    Terminal's tabs and title bar (launch.open_ui). Drag it to move the
    window, double-click to maximize or restore; the words on the right do
    what they say."""
    ALLOW_SELECT = False                # a press here moves the window; it must not start selecting text

    def __init__(self, **kw):
        super().__init__(**kw)
        self.spans = []                 # [(start, end, action)] of the words, for clicks

    def draw(self, maximized: bool) -> None:
        width = max(30, self.size.width - 2)
        words = [("minimize", "minimize"), ("restore" if maximized else "maximize", "maximize"), ("close", "close")]
        right = "   ".join(w for w, _ in words)
        line = Text(" TwistedPair", style="bold")
        line.append(" " * max(2, width - len(line.plain) - len(right)))
        self.spans = []
        for i, (label, action) in enumerate(words):
            if i:
                line.append("   ")
            self.spans.append((len(line.plain), len(line.plain) + len(label), action))
            line.append(label)
        self.update(line)

    def on_resize(self, event) -> None:
        self.app.draw_titlebar()

    def word_at(self, x: int):
        return next((a for start, end, a in self.spans if start <= x - 1 < end), None)    # 1: the padding

    def on_mouse_down(self, event) -> None:
        if event.button == 1 and not self.word_at(event.x):
            threading.Thread(target=launch.drag_window, args=(self.app.own_window,), daemon=True).start()

    def on_click(self, event) -> None:
        action = self.word_at(event.x)
        if action:
            self.app.window_action(action)
        elif event.chain == 2:
            self.app.window_action("maximize")


class StripPart(Static):
    """A part of the player strip (Desktop, Classic, Tabs) that answers
    clicks: the renderer records (row, start, end, handler) in content
    columns; a click inside runs handler(how far along it, 0 to 1), so a
    word runs its action and the bar or the volume slider jumps there."""
    ALLOW_SELECT = False

    def __init__(self, **kw):
        super().__init__(**kw)
        self.hot = []

    def on_click(self, event) -> None:
        x, y = event.screen_x - self.content_region.x, event.screen_y - self.content_region.y
        for row, start, end, handler in self.hot:
            if row == y and start <= x < end:
                handler((x - start + 0.5) / max(1, end - start))
                return


class TwistedPairApp(App):
    TITLE = "TwistedPair"
    # The "Framed" look: one thin frame around the player;
    # sidebar and page without boxes, a faint rule between them; quiet colours.
    CSS = """
    Screen { layout: vertical; background: $background; }
    /* Dialogs: one flat card over the dimmed app, no outlines, no boxes in boxes */
    ModalScreen { background: $background 60%; }
    TextPrompt > Vertical, ConfirmDialog > Static, MenuScreen > Vertical, ListPicker > Vertical,
    ThemePicker > Vertical, LayoutPicker > Vertical, #keys-box, #setup-box { border: none; background: $panel;
                                                                          padding: 1 2; }
    #lyrics-box { border: none; background: $panel; }
    ModalScreen OptionList, ModalScreen OptionList:focus { border: none; padding: 0; background: $panel; }
    ModalScreen * { scrollbar-background: $panel; scrollbar-background-hover: $panel;
                    scrollbar-background-active: $panel; }
    #top { height: 8; border: round $primary 60%; padding: 0 1; }
    #top.compact { height: 4; }
    #top.player { border: round $accent; }
    #np { width: 1fr; padding: 0 2; }
    #cover { height: 1fr; width: 12; }
    #top.compact #cover { display: none; }
    #np-title { color: $accent; text-style: bold; padding-top: 1; }
    /* one row each, cut with "...": a long title must not push the progress line out */
    #np-title, #np-sub { height: auto; text-wrap: nowrap; text-overflow: ellipsis; }
    #np-sub, #np-toggles { color: $text-muted; }
    #np-progress { padding-top: 1; }
    #lyrics { width: 1fr; height: 1fr; padding: 1 2 0 2; border-left: vkey $primary 30%; }
    #top.compact #lyrics, #top.compact #np-sub, #top.compact #np-toggles { display: none; }
    #top.compact #np-title, #top.compact #np-progress { padding-top: 0; }
    #middle { height: 1fr; }
    #sidebar { width: 18; height: 1fr; border: none; border-right: vkey $primary 30%; background: $background;
               padding: 1 0; }
    #sidebar > ListItem { background: $background; color: $text-muted; padding: 0 1; }
    #sidebar Label { background: transparent; }
    #sidebar > ListItem.-highlight { color: $accent; text-style: bold; background: $boost; }
    #sidebar.hidden { display: none; }
    #content { width: 1fr; border: none; border-top: hkey $primary 30%; padding: 0 1; background: $background;
               border-title-color: $foreground; border-title-style: bold; }
    #content > .page-hidden { display: none; }
    /* inside a page (the focus is in its list or box) its title takes the accent colour */
    #content.inside { border-title-color: $accent; }
    #status { height: 1; background: $background; color: $text-muted; padding: 0 1; }
    #hints { height: auto; color: $text-muted; padding: 0 1; border-top: hkey $primary 30%; }
    #hints.hidden { display: none; }
    DataTable { background: $background; }
    DataTable > .datatable--header { color: $text-muted; background: $background; text-style: none; }
    ListView:focus, DataTable:focus, OptionList:focus, Tree:focus { background-tint: $foreground 0%; }
    * { scrollbar-background: $background; scrollbar-background-hover: $background;
        scrollbar-background-active: $background; }
    DataTable:focus > .datatable--header { background-tint: $foreground 0%; }

    /* our own title row, and the layouts (classes on the main screen) */
    #titlebar { height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    #titlebar.hidden { display: none; }
    #tabs { display: none; }
    #side { display: none; width: 30%; min-width: 28; max-width: 48; height: 1fr; padding: 1 2;
            border-left: vkey $primary 30%; }
    #side-art { height: auto; }
    #cover-side { width: 16; height: 8; }
    #side-info { height: auto; margin-top: 1; }
    #lyrics-side { height: 1fr; margin-top: 1; scrollbar-size-vertical: 1; }
    #lyrics-side-text { height: auto; }
    .lyrics-off #lyrics-side { display: none; }

    #strip-time, #strip-switches { display: none; }
    /* the player strip (Desktop, Classic, Tabs), laid out like Spotify's bottom
       bar: the cover and the song on the left, shuffle / previous / play / next /
       repeat in the middle with the time and the bar under them, lyrics / queue /
       devices and the volume on the right, a hairline above, and the device
       line (#status) as a band in the accent colour under it */
    .bar #top, .bar #top.compact { height: 5; border: none; border-top: hkey $primary 30%; padding: 0 1;
                                   border-title-align: center; }
    .bar #top.player { border-top: hkey $accent; }
    .bar #lyrics, .bar #np-toggles, .bar #np-progress { display: none; }
    .bar #np { width: 1fr; min-width: 12; height: 4; border: none; padding: 1 1 0 2; margin: 0; }
    .bar #np-sub { display: block; }
    .bar #np-title { padding-top: 0; color: $foreground; text-style: bold; }
    .bar #np-sub { color: $text-muted; text-style: none; }
    .bar #strip-time { display: block; width: 2fr; min-width: 30; height: 4; border: none; padding: 1 1 0 1; }
    .bar #strip-switches { display: block; width: 1fr; min-width: 12; height: 4; border: none; padding: 1 1 0 3;
                           text-align: right; color: $text-muted; }
    .bar #status.on-device { background: $accent; color: $text; }
    /* under the title row a list starts without a line of its own: the line drawn
       against the title row looked uneven next to it */
    .bar #content { border-top: blank; }
    .tabbed #content { border-top: blank; }

    .layout-desktop #side { display: block; }
    .tabbed #tabs { display: block; }
    .tabbed #sidebar { display: none; }

    /* Compact: the player as a strip on top (song, the lyric line, progress), page names, the list */
    .layout-compact #top, .layout-compact #top.compact { height: 4; border: none;
                                                         border-bottom: hkey $primary 30%; padding: 0 1; }
    .layout-compact #top.player { border-bottom: hkey $accent; }
    .layout-compact #lyrics, .layout-compact #np-toggles { display: none; }
    .layout-compact #np-sub { display: block; }
    .layout-compact #np-title, .layout-compact #np-progress { padding-top: 0; }
    .layout-compact #np { padding: 0 1; }
    .layout-compact #content { border-top: none; }

    /* Mini: a tiny window on top of others whose look follows its size (apply_mini_form):
       a strip of one or two rows, a card with the cover on the left, or a tall card with
       the cover on top. The cover never reaches the bottom row: the picture spills a
       few pixels past its rows, and at the bottom edge that scrolled the terminal. */
    Screen.main { overflow: hidden hidden; }      /* a window too small clips; the screen never scrolls */
    .layout-mini #top, .layout-mini #top.compact { height: 1fr; border: none; padding: 0 1; }
    .layout-mini #top.compact #cover { display: block; }
    .layout-mini #lyrics, .layout-mini #strip-time, .layout-mini #strip-switches, .layout-mini #middle,
    .layout-mini #hints, .layout-mini #tabs, .layout-mini #status { display: none; }
    .layout-mini #np-sub.off, .layout-mini #np-progress.off, .layout-mini #np-toggles.off { display: none; }
    .layout-mini #np { width: 1fr; height: auto; padding: 0 0 0 2; }
    .layout-mini #np-title { padding-top: 0; color: $foreground; text-style: bold; height: 1; }
    .layout-mini #np-sub, .layout-mini #np-toggles, .layout-mini #top.compact #np-sub,
    .layout-mini #top.compact #np-toggles { display: block; height: auto; color: $text-muted; text-wrap: nowrap;
                                            text-overflow: ellipsis; }
    .layout-mini #np-progress { padding-top: 0; height: 1; }
    .mini-strip #cover, .mini-nocover #cover { display: none; }
    .mini-strip #np, .mini-nocover #np { padding: 0; }
    .mini-tall #top { layout: vertical; align-horizontal: center; }
    .mini-tall #np { width: 100%; padding: 0 1; margin-top: 1; }
    /* tall and wide: the cover and the lyrics side by side, the song under both */
    .mini-wide #top { layout: grid; grid-size: 2 2; grid-columns: auto 1fr; grid-rows: auto auto; grid-gutter: 0 2;
                      align-horizontal: left; }
    .mini-wide #lyrics { display: block; height: auto; padding: 0; border: none; }
    .mini-wide #np { column-span: 2; margin-top: 1; }

    #cover.empty, #cover-side.empty { display: none; }
    """

    def __init__(self, framed: bool = False):
        super().__init__()
        self.framed = framed            # opened by launch.open_ui in focus mode: we draw the title row
        self.cfg = config.load()
        self.port = int(self.cfg["port"])
        self.keymap = load_keymap()
        self.daemon = None              # last /api/state, or None while unreachable
        self.state_version = 0          # of the state applied last: an older answer arriving later is dropped
        self.state_time = 0.0           # when self.daemon was received
        self.daemon_started = False
        self.connected_once = False     # after the first contact, never restart the daemon on our own
        self.stopping_daemon = False    # "Quit and stop" (app menu): never restart the daemon on the way out
        self.flash_text = ""
        self.flash_until = 0.0
        # Commands go out one at a time, in order, from a single sender thread.
        self.outbox = deque()
        self.outbox_lock = threading.Lock()
        self.outbox_event = threading.Event()
        # Shown immediately on a key press, until the daemon reports the change.
        self.pending_volume = None      # (volume, set_at)
        self.pending_seek = None        # (position_ms, set_at)
        self.pending_track = None       # (track shown at once after n / p / Enter, set_at)
        self.skip_plan = None           # a run of quick n / p presses: timeline of songs, position in it
        self.sending = False            # a command is on its way to the daemon
        self.last_cmd_done = 0.0
        self.burst_target = None        # where a burst of n / p presses ends (sent once they stop)
        self.last_play = (None, 0.0)    # the last play sent and when: a held key's repeats are dropped
        self.size_request = None        # a window size being made (window_small): checked after the resize
        self.hold_timer = None          # fires once a resize has settled (hold_min_size)
        self.burst_timer = None
        self.pending_toggles = {}       # {"shuffle" | "repeat_mode": (value, set_at)}
        self.fast_poll_until = 0.0      # poll every 0.1 s until then, right after a key press
        # What is in the library, for liked / saved / followed markers.
        self.saved = {"tracks": set(), "albums": set(), "artists": set()}
        # Pages: one cached root page per sidebar entry, and the stack of the
        # section on screen (root first; albums, artists, playlists pushed on top).
        self.roots = {}
        self.root_key = None
        self.stack = []
        self.last_now_uri = None
        self.last_removal = None        # what ctrl+z puts back (see TrackListPage.remove_selected)
        # Lyrics: per track id, as the daemon returned them (its cache is the
        # lasting one); the pane is redrawn only when what it shows changes.
        self.lyrics_cache = OrderedDict()
        self.lyrics_loading = set()
        self.lyrics_shown = None
        self.side_following = True      # Desktop's lyrics pane keeps the current line in view
        self.side_auto_y = None         # where the following put that pane; anything else is the user's scroll
        self.side_rows = []             # the first row of each lyric line in that pane (lines wrap)
        self.side_was_visible = False   # the current line was in view at the last redraw
        self.lyrics_timer = None        # fires exactly when the next line starts
        self.offset_timer = None        # sends the timing nudge once the presses stop
        self.held_key = None            # (key event, timer): maybe the first of two letters one key types
        self.cover_url = None           # the cover on screen (or being fetched)
        self.cover_image = None         # its picture, for a view opened later (the lyrics view)
        self.setup_shown = False        # the first-run window was shown in this run
        self.player_mode = False        # Tab / P: the move keys seek and change the volume
        self.held = {}                  # player mode: key -> (first press, last press) of a held key
        self.menu_target = None         # (kind, item) the item menu acts on while it runs an entry
        self.layout = "framed"
        self.committed_layout = "framed"    # the last layout chosen for real (previews in the picker do not count)
        self.main_screen = None         # the screen the layouts style (dialogs are other screens)
        self.cell_px = None             # (width, height) of a cell in real pixels: sizing the window
        self.image_cell = None          # the terminal's picture grid (Windows Terminal: a virtual 10 x 20): cover shapes
        self.own_window = None
        self.hand = "right"             # the hand last used: the hint line shows its keys

    # ---------- layout ----------

    def compose(self) -> ComposeResult:
        yield TitleBar(id="titlebar")
        yield views.NavTabs(PAGES, id="tabs")
        with Horizontal(id="top"):
            if CoverImage is not None:
                yield CoverImage(id="cover")
            with Vertical(id="np"):
                yield StripPart(id="np-title")         # Mini's strip form: the controls share this row
                yield Static(id="np-sub")
                yield Static(id="np-progress")
                yield StripPart(id="np-toggles")        # Mini: the controls and the volume answer clicks
            yield Static(id="lyrics")
            yield StripPart(id="strip-time")       # the player strip's middle and right parts
            yield StripPart(id="strip-switches")
        with Horizontal(id="middle"):
            yield views.WrapListView(*[ListItem(Label(name), id=f"nav-{key}") for key, name in PAGES], id="sidebar")
            yield views.ContentPane(id="content")
            with Vertical(id="side"):
                with Vertical(id="side-art"):
                    if CoverImage is not None:
                        yield CoverImage(id="cover-side")
                    yield Static(id="side-info")
                with VerticalScroll(id="lyrics-side"):       # all the lines; the wheel reads ahead or back
                    yield Static(id="lyrics-side-text")
        yield Static(id="status")
        yield Static(id="hints")

    def on_mount(self) -> None:
        if CoverImage is not None:
            # square: as many columns as the block's rows are tall in pixels
            from textual_image._terminal import get_cell_size
            cell = get_cell_size()
            self.image_cell = (cell.width, cell.height)
            self.cell_px = REAL_CELL_PX or self.image_cell
            self.query_one("#cover").styles.width = max(6, math.ceil(COVER_ROWS * cell.height / cell.width))   # picture grid
        themes.register(self)
        self.theme = self.cfg.get("theme") if self.cfg.get("theme") in self.available_themes else themes.DEFAULT
        self.theme_changed_signal.subscribe(self, self.theme_changed)
        self.query_one("#top").set_class(not self.cfg["show_lyrics"], "compact")
        self.query_one("#sidebar").set_class(not self.cfg["show_sidebar"], "hidden")
        self.query_one("#hints").set_class(not self.cfg["show_hints"], "hidden")
        start = self.cfg.get("last_page") if self.cfg.get("last_page") in dict(PAGES) else "home"
        self.query_one("#sidebar", ListView).index = [k for k, _ in PAGES].index(start)
        self.show_page(start)
        self.main_screen = self.screen
        self.main_screen.add_class("main")
        self.main_screen.set_class(not self.cfg["show_lyrics"], "lyrics-off")
        layout = self.cfg.get("layout") if self.cfg.get("layout") in dict((k, n) for k, n, _ in LAYOUTS) else "framed"
        if layout == "mini":                # never start in the mini-player (a quit in it saves the layout before)
            layout = self.cfg.get("layout_before_mini") or "framed"
        self.apply_layout(layout, startup=True)
        self.render_hints()
        self.call_after_refresh(self.focus_nav)
        self.set_interval(2.0, self.poll)           # the fallback: changes arrive through events_loop
        self.set_interval(0.1, self.fast_poll)
        threading.Thread(target=self.events_loop, name="events", daemon=True).start()
        self.set_interval(0.25, self.render_now)
        self.own_window = launch.own_terminal_window()
        self.query_one("#titlebar").set_class(not (self.framed and self.own_window), "hidden")
        self.draw_titlebar()
        self.brand_window()
        self.set_timer(3.0, self.brand_window)      # again, past the terminal's own start-up
        if self.cfg.get("on_top"):
            launch.set_topmost(self.own_window, True)
        w = self.cfg.get("window") or {}
        if self.own_window and not w.get("maximized") and isinstance(w.get("x"), int) and isinstance(w.get("y"), int):
            launch.move_frame_to(self.own_window, w["x"], w["y"])
        self.set_interval(2.0, self.save_window)
        threading.Thread(target=self.sender, name="sender", daemon=True).start()
        self.poll()
        self.load_saved()
        self.set_interval(60, self.load_saved)

    def hand_keys(self, action: str, hand: str = None) -> list:
        """The action's keys for one hand (the last used by default), Ctrl
        fallbacks left out; another hand's key if this one has none."""
        keys = self.keymap.get(action) or []
        own = LEFT_KEYS if (hand or self.hand) == "left" else RIGHT_KEYS
        return [k for k in keys if k in own and not k.startswith("ctrl+")] or keys[:1]

    def note_hand(self, event) -> None:
        """A key only one hand has switches the hints to that hand (by its
        name or, for punctuation like "backslash", the character it types)."""
        names = {event.key, event.character}
        hand = "left" if names & (LEFT_KEYS - RIGHT_KEYS) else "right" if names & (RIGHT_KEYS - LEFT_KEYS) else None
        if hand and hand != self.hand:
            self.hand = hand
            self.render_hints()

    def nav_foot(self, pick: str = "open") -> Text:
        """The key line under a menu or list dialog, for the hand last used."""
        return views.key_line(self, [(self.hand_keys("up")[:1] + self.hand_keys("down")[:1], "choose"),
                                     (self.hand_keys("open")[:1], pick), (self.hand_keys("back")[:1], "close")])

    def hint_items(self) -> list:
        return views.key_items(self, [(self.hand_keys(a)[:1], label) for a, label in HINTS])

    def hint_text(self, width: int = 10_000) -> Text:
        """Key hints packed into lines of at most `width`, breaking only between hints."""
        lines, line = [], None
        for item in self.hint_items():
            if line is not None and len(line.plain) + 2 + len(item.plain) > width:
                lines.append(line)
                line = None
            line = item if line is None else line + Text("  ") + item
        lines.append(line or Text(""))
        return Text("\n").join(lines)

    def theme_changed(self, theme) -> None:
        """Colours the app draws itself (keycaps, the playing title, lyrics) follow the theme."""
        self.render_hints()
        self.lyrics_shown = None
        self.render_now()
        self.terminal_background()

    def terminal_background(self, reset: bool = False) -> None:
        """Windows Terminal pads the cells with its own background colour (a
        darker strip at the right and bottom edges): set it to the theme's
        (OSC 11), and back to the profile's when the UI quits (OSC 111)."""
        if not self.framed or self._driver is None:
            return
        try:
            bg = Color.parse(self.get_css_variables()["background"]).hex
            self._driver.write("]111" if reset else f"]11;{bg}")
        except Exception:
            pass

    def on_resize(self, event) -> None:
        self.render_hints()
        self.draw_titlebar()
        self.size_side_cover()
        self.check_size_request()
        if self.layout == "mini":
            self.apply_mini_form()
            self.render_now()
        if self.hold_timer is not None:
            self.hold_timer.stop()
        self.hold_timer = self.set_timer(0.4, self.hold_min_size)      # once the resize has settled

    def hold_min_size(self) -> None:
        """A window smaller than the layout's minimum grows back to it."""
        self.hold_timer = None
        if not self.own_window or launch.is_maximized(self.own_window) or self.size_request:
            return
        min_w, min_h = MIN_SIZES.get(self.layout, (40, 12))
        if self.size.width < min_w or self.size.height < min_h:
            self.request_size(max(self.size.width, min_w), max(self.size.height, min_h))

    def render_hints(self) -> None:
        hints = self.query_one("#hints", Static)
        width = (hints.size.width or self.size.width) - 2      # minus padding
        hints.update(self.hint_text(max(20, width)))

    # ---------- daemon state ----------

    @work(thread=True, exclusive=True, group="poll")
    def poll(self) -> None:
        try:
            st = daemon_call(self.port, "GET", "/api/state", timeout=3)
        except DaemonDown:
            # Start it only when the UI opens without one. Once connected, a
            # missing daemon was stopped on purpose (tray Quit, the app menu's
            # "Quit and stop the music", the stop command);
            # the user restarts it with the play key.
            if not self.daemon_started and not self.connected_once and not self.stopping_daemon:
                self.daemon_started = True
                start_daemon()
            st = None
        except DaemonError:
            st = None
        try:
            self.call_from_thread(self.apply_state, st)
        except Exception:
            log.exception("applying the player's state")      # a bad state must not take the UI down

    def save_window(self) -> None:
        """Remember this window's position and size for the next open (see
        launch.py). Runs every 2 s, so closing with the window's X still keeps it."""
        if not self.own_window:
            return
        g = launch.window_geometry(self.own_window)
        if g is None:
            return
        w = dict(self.cfg.get("window") or {})
        if g["maximized"]:
            w["maximized"] = True       # keep the last normal position for un-maximizing
        else:
            if self.layout != "mini":   # Mini's place and size are not where the full player comes back
                w.update(x=g["x"], y=g["y"], cols=self.size.width, rows=self.size.height, maximized=False)
            else:
                w["maximized"] = False
        if w != self.cfg.get("window"):
            self.cfg["window"] = w
            try:
                config.update(window=w)
            except OSError as e:
                log.warning("could not save the window: %s", e)    # the daemon may hold the file; next tick

    def exit(self, *args, **kwargs):
        try:
            self.save_window()
            if self.layout == "mini":   # the next start opens the full player, not the mini one
                config.update(layout=self.cfg.get("layout_before_mini") or "framed")
        except Exception:
            pass
        self.terminal_background(reset=True)
        return super().exit(*args, **kwargs)

    def events_loop(self) -> None:
        """Long polls GET /api/events: every change of the player's state
        arrives the moment the daemon sees it. The 2 s poll stays as the
        fallback, and is all an older daemon without the route gets."""
        since = 0
        while True:
            try:
                st = daemon_call(self.port, "GET", f"/api/events?since={since}&wait=25", timeout=40)
            except DaemonDown:
                time.sleep(1.0)
                continue
            except DaemonError:
                time.sleep(5.0)                 # an older daemon: no such route
                continue
            except Exception:
                time.sleep(1.0)
                continue
            if not isinstance(st, dict):
                time.sleep(1.0)
                continue
            since = st.get("version") or since
            try:
                self.call_from_thread(self.apply_state, st)
            except Exception:
                return                          # the app is shutting down

    def apply_state(self, st) -> None:
        if isinstance(st, dict) and st.get("version") is not None:
            if st["version"] < self.state_version:
                return                          # a slow poll's answer arriving after a newer state
            self.state_version = st["version"]
        if st is not None and st.get("quitting"):
            self.exit()                 # the user quit everything (tray Quit, the app menu, stop)
            return
        reconnected = st is not None and self.daemon is None
        trouble = ((st or {}).get("trouble") or {}).get("text")
        if trouble and trouble != ((self.daemon or {}).get("trouble") or {}).get("text"):
            self.flash(trouble)             # a play that never came: its answer said only that it waits
        self.daemon = st
        if st is not None and not st.get("logged_in") and not self.setup_shown \
                and not isinstance(self.screen, ModalScreen):
            self.setup_shown = True                 # once per start: Esc closes it for this time
            self.push_screen(SetupScreen())
        self.state_time = time.time()
        if st is not None:
            self.connected_once = True
            self.daemon_started = False
        if reconnected:
            self.load_saved()               # liked markers missed while the player was starting
        self.sync_markers()
        self.render_now()

    def sync_markers(self) -> None:
        """Move the playing-row marker when the playing song (or the one shown
        ahead of the player after n / p / Enter) changes."""
        uri = self.now_uri()
        if uri != self.last_now_uri:
            self.last_now_uri = uri
            page = self.current_page()
            if page is not None:
                page.refresh_markers()

    def now_uri(self):
        t = self.now()
        return t.get("uri") if t else None

    def now(self):
        """The current track with its position advanced to this moment and any
        not-yet-confirmed volume or seek applied, or None."""
        if not self.daemon or not (self.daemon.get("now") or {}).get("uri"):
            return None                 # no state, or a state without a song (the player just went quiet)
        t = dict(self.daemon["now"])
        now_t = time.time()
        if not t.get("paused"):
            if t.get("local"):              # the position was read state_age seconds before the daemon answered
                base = self.state_time - (self.daemon.get("state_age") or 0)
            else:
                base = t.get("fetched_at") or self.state_time
            t["position"] = min(t.get("duration") or 0, (t.get("position") or 0) + (now_t - base) * 1000)
        if self.pending_volume:
            vol, at = self.pending_volume
            if t.get("volume") == vol or now_t - at > PENDING_TTL:
                self.pending_volume = None
            else:
                t["volume"] = vol
        if self.pending_seek:
            pos, at = self.pending_seek
            expected = pos + (0 if t.get("paused") else (now_t - at) * 1000)
            if abs((t.get("position") or 0) - expected) < 1500 or now_t - at > PENDING_TTL:
                self.pending_seek = None
            else:
                t["position"] = min(t.get("duration") or 0, expected)
        if self.pending_track:
            track, at = self.pending_track
            # Shown until the player has really settled on it: it must report
            # this song after every sent command has finished (n then p passes
            # through the next song on the way back). In-between songs are
            # never shown; they made the screen jump back and forth.
            settled = t.get("uri") == track["uri"] and self.commands_idle()
            if settled or now_t - at > SKIP_TTL:
                self.pending_track = None
                self.skip_plan = None
            elif t.get("uri") == track["uri"]:
                pass                            # there already; keep its real position
            else:
                t.update(uri=track["uri"], id=track.get("id"), name=track["name"], artists=track["artists"],
                         album=track["album"], duration=track.get("duration") or t.get("duration"),
                         position=min((now_t - at) * 1000, 2000), paused=False,
                         liked=track.get("id") in self.saved["tracks"])
        for key, (value, at) in list(self.pending_toggles.items()):
            if t.get(key) == value or now_t - at > PENDING_TTL:
                del self.pending_toggles[key]
            else:
                t[key] = value
        return self.whole_track(t)

    @staticmethod
    def whole_track(t: dict) -> dict:
        """The track with every key the renderers index, filled in: a state
        or a history entry from another version can lack some (a KeyError on
        the name was seen once)."""
        t.setdefault("name", "")
        t["name"] = t["name"] or ""
        t["artists"] = [a.get("name", "") if isinstance(a, dict) else str(a) for a in (t.get("artists") or [])]
        album = t.get("album")
        t["album"] = album if isinstance(album, dict) else {"name": str(album or ""), "uri": None, "image": None}
        t["album"]["name"] = t["album"].get("name") or ""      # a podcast's album has none
        t["duration"] = t.get("duration") or 0
        t["position"] = t.get("position") or 0
        t["paused"] = bool(t.get("paused"))
        if not isinstance(t.get("repeat_mode"), int) or not 0 <= t["repeat_mode"] <= 2:
            t["repeat_mode"] = 0
        return t

    def show_pending_track(self, track: dict, from_skip: bool = False) -> None:
        """Show `track` as playing right away, until the player reaches it."""
        if not (self.daemon or {}).get("now") or not track:
            return
        if not from_skip:
            self.skip_plan = None               # e.g. Enter on a song: not part of a run of skips
        artists = [a["name"] if isinstance(a, dict) else a for a in track.get("artists") or []]
        album = track.get("album") or {}
        self.pending_track = ({"uri": track["uri"], "id": track.get("id"), "name": track["name"],
                               "artists": artists, "album": {"name": album.get("name") or "",
                                                             "uri": album.get("uri"), "image": None},
                               "duration": track.get("duration")}, time.time())
        self.sync_markers()
        self.render_now()

    def pending_active(self) -> bool:
        self.now()                              # drops a pending song that has arrived or expired
        return self.pending_track is not None

    def commands_idle(self) -> bool:
        """No command waiting, on its way or still to be sent at the end of a
        burst, and the last one finished a moment ago (the player reports its
        new state shortly after accepting it)."""
        with self.outbox_lock:
            waiting = bool(self.outbox)
        return not waiting and not self.sending and self.burst_target is None \
            and time.time() - self.last_cmd_done > 0.4

    def plan_skip(self, direction: int):
        """Where this press of n (+1) or p (-1) lands, counting earlier quick
        presses in either direction the player has not caught up with yet.
        One timeline: recent songs, the current one, then what comes next.
        None if the press goes beyond what is known."""
        real = (self.daemon or {}).get("now")
        if not real or not real.get("uri"):
            return None
        p = self.skip_plan
        if not (p and self.pending_track is not None):
            d = self.daemon or {}
            # next: the app's queue first, then Spotify's upcoming list (fetched
            # once per song, so it may still start with songs already passed)
            upcoming, seen = [], {real["uri"]}
            listed = (d.get("queue_upcoming") or []) + (d.get("spotify_upcoming") or real.get("next") or [])
            uris = [x["uri"] for x in listed]
            if real["uri"] in uris:
                listed = listed[uris.index(real["uri"]) + 1:]
            for x in listed:
                if x["uri"] not in seen:
                    seen.add(x["uri"])
                    upcoming.append(x)
            # back: the daemon's history of played songs (Spotify's own player
            # remembers only one or two, and fast p then cycled between them)
            prev = list(d.get("history") or real.get("prev") or [])     # oldest first
            if not real.get("name"):
                return None                 # a state without a song to plan around
            timeline = [x for x in prev + [real] + upcoming if isinstance(x, dict) and x.get("uri") and x.get("name")]
            p = self.skip_plan = {"timeline": timeline, "pos": timeline.index(real)}
        p["pos"] += direction
        return p["timeline"][p["pos"]] if 0 <= p["pos"] < len(p["timeline"]) else None

    def fast_poll(self) -> None:
        if time.time() < self.fast_poll_until:
            self.poll()

    # ---------- rendering ----------

    def render_now(self) -> None:
        try:
            self.render_now_()
        except NoMatches:
            return                  # shutting down: a timer landed while the screen's widgets were going

    def render_now_(self) -> None:
        if not self.query("#np-title"):
            return                  # shutting down: a timer or a reply landed after the screen went
        title = self.query_one("#np-title", Static)
        sub = self.query_one("#np-sub", Static)
        progress = self.query_one("#np-progress", Static)
        toggles = self.query_one("#np-toggles", Static)
        bar = self.layout in BAR_LAYOUTS or self.layout == "compact"
        compact = self.query_one("#top").has_class("compact") and not bar
        inline_toggles = compact or bar         # no row of its own: shuffle, repeat, volume follow the progress
        t = self.now()

        if self.daemon is None:
            if self.daemon_started:
                title.update("Starting the background player...")
                sub.update("")
            elif self.connected_once:
                title.update("The background player is not running")
                sub.update(f"Press {self.keymap['toggle_play'][0]} to start it, or "
                           f"{self.keymap['quit'][0]} to close this window")
            else:
                title.update("Connecting to the background player...")
                sub.update("")
            for w in (progress, toggles):
                w.update("")
        elif not self.daemon.get("logged_in"):
            title.update("Not logged in")
            sub.update("Finish the setup in the window shown (it opens again when TwistedPair starts)")
            progress.update("")
            toggles.update("")
        elif t is None:
            title.update("Nothing playing")
            hint = f"Press {self.keymap['toggle_play'][0]} to start playing on this PC"
            sub.update(hint if self.layout in BAR_LAYOUTS else "")   # the strip has no progress row
            progress.update("" if self.layout in BAR_LAYOUTS else hint)
            toggles.update("")
        else:
            # one row each, cut with "...": a long title must not push the progress line out
            title.update(Text(f"{t['name']} - {', '.join(t['artists'])}" if compact else t["name"],
                              no_wrap=True, overflow="ellipsis"))
            if self.layout == "compact":
                title.update(Text(f"{t['name']} - {', '.join(t['artists'])}", no_wrap=True, overflow="ellipsis"))
                sub.update(self.lyric_line(t))
            elif self.layout == "mini":
                self.render_mini(t, title, sub, progress, toggles)
                return self.finish_render(t)
            elif self.layout in BAR_LAYOUTS:
                self.render_strip(t, title, sub)
                return self.finish_render(t)
            else:
                sub.update(Text(f"{', '.join(t['artists'])} - {t['album']['name']}", no_wrap=True,
                                overflow="ellipsis"))
            progress.update(self.progress_line(t, progress.size.width, with_toggles=inline_toggles))
            title.hot = toggles.hot = []        # Mini's click spans must not linger in another layout
            toggles.update(self.toggles_text(t))
        if self.layout in BAR_LAYOUTS:
            for part in self.query("#strip-time, #strip-switches"):     # not the title: it carries the message
                part.hot = []
                part.update("")
        self.finish_render(t)

    def finish_render(self, t) -> None:
        self.render_lyrics(t if self.daemon and self.daemon.get("logged_in") else None)
        self.render_side(t)
        self.update_cover(t)
        self.render_status(t)

    def render_strip(self, t, title, sub) -> None:
        """The player strip of Desktop, Classic and Tabs, laid out like
        Spotify's bottom bar. Left: the cover, the song in bold with the liked
        mark, the artists under it. Middle: shuffle, previous, play or pause,
        next, repeat (what is on in the accent colour), the time and the bar
        under them. Right: lyrics, queue, devices, and the volume as a slider.
        Every word answers a click; so do the bar and the slider."""
        accent = views.accent(self)
        name = Text(t["name"], no_wrap=True, overflow="ellipsis")
        if t.get("liked"):
            name.append(f"  {LIKED}", style=accent)
        title.update(name)
        sub.update(Text(", ".join(t["artists"]), no_wrap=True, overflow="ellipsis"))

        # the middle: the controls row centred, the time row across the width
        mid = self.query_one("#strip-time", StripPart)
        w = max(20, mid.content_size.width)
        mid.hot = []
        line = self.controls_text(t, w, mid, row=0)
        line.append("\n")
        left, right = f"{fmt_ms(t['position'])} ", f" {fmt_ms(t['duration'])}"
        bar_w = max(4, w - len(left) - len(right))
        filled = int(bar_w * t["position"] / t["duration"]) if t.get("duration") else 0
        line.append(left, style="dim")
        line.append("━" * filled, style=f"bold {accent}")
        line.append("─" * (bar_w - filled), style="dim")
        line.append(right, style="dim")
        mid.hot.append((1, len(left), len(left) + bar_w, self.seek_to_fraction))
        mid.update(line)

        # the right: page words, then the volume slider, both against the right edge
        side = self.query_one("#strip-switches", StripPart)
        w = max(10, side.content_size.width)
        side.hot = []
        pages = [("lyrics", "lyrics_view"), ("queue", "page_queue"), ("devices", "page_devices")]
        gap = 3
        while pages and sum(len(p) for p, _ in pages) + gap * (len(pages) - 1) > w:
            if gap > 2:
                gap -= 1
            else:
                pages.pop()
        line = Text(no_wrap=True)
        x = w - (sum(len(p) for p, _ in pages) + gap * (len(pages) - 1))
        for i, (word, action) in enumerate(pages):
            if i:
                line.append(" " * gap)
                x += gap
            line.append(word)
            side.hot.append((0, x, x + len(word), self.run_word(action)))
            x += len(word)
        line.append("\n")
        line.append_text(self.volume_text(t, w, side, row=1, right=True))
        side.update(line)

    def run_word(self, action: str):
        """The click handler of a control word (run_action is a coroutine: it
        must be scheduled, not just called)."""
        return lambda _where, a=action: self.call_later(self.run_action, a)

    def controls_text(self, t, w: int, part, row: int, centre: bool = True, x0: int = 0, few: bool = False) -> Text:
        """shuffle / previous / play or pause / next / repeat in `w` columns
        (what is on in the accent colour), centred with room at both ends or
        from the left; their click spans go on `part` at `row`, `x0` columns
        in. `few` (or a narrow w): previous, play or pause, next only."""
        accent = views.accent(self)
        on, off = f"bold {accent}", "dim"
        words = [("shuffle", "toggle_shuffle", on if t.get("shuffle") else off),
                 ("previous", "prev_track", ""), ("play" if t["paused"] else "pause", "toggle_play", "bold"),
                 ("next", "next_track", ""),
                 ("repeat one" if (t.get("repeat_mode") or 0) == 2 else "repeat", "cycle_repeat",
                  on if t.get("repeat_mode") else off)]
        margin = 8 if centre else 0

        def fits(gap):
            return sum(len(x[0]) for x in words) + gap * (len(words) - 1) + margin <= w

        if few:
            words = words[1:4]
        for gap in (4, 3, 2):           # with room left at both ends, so the row reads as its own group
            if fits(gap):
                break
        else:
            words[1 if len(words) == 5 else 0] = ("prev", "prev_track", "")
            if len(words) == 5 and not fits(2):
                words = words[1:4]      # previous, play or pause, next: what a narrow row has room for
            gap = 2
        total = sum(len(x[0]) for x in words) + gap * (len(words) - 1)
        x = max(0, (w - total) // 2) if centre else 0
        line = Text(" " * x, no_wrap=True)
        for i, (word, action, style) in enumerate(words):
            if i:
                line.append(" " * gap)
                x += gap
            line.append(word, style=style)
            part.hot.append((row, x0 + x, x0 + x + len(word), self.run_word(action)))
            x += len(word)
        return line

    def volume_text(self, t, w: int, part, row: int, right: bool) -> Text:
        """"volume", a slider and the number; the slider's click span goes on
        `part` at `row`, placed for a right-aligned or a left-aligned line."""
        accent = views.accent(self)
        vol = t.get("volume")
        tail = "   ?" if vol is None else f" {vol}%".rjust(5)
        slider_w = max(3, min(12, w - len("volume ") - len(tail)))
        filled = 0 if vol is None else round(slider_w * vol / 100)
        x = w - (len("volume ") + slider_w + len(tail)) if right else 0
        line = Text(no_wrap=True)
        line.append("volume ")
        line.append("━" * filled, style=f"bold {accent}")
        line.append("─" * (slider_w - filled), style="dim")
        line.append(tail)
        part.hot.append((row, x + len("volume "), x + len("volume ") + slider_w, self.volume_to_fraction))
        return line

    def render_mini(self, t, title, sub, progress, toggles) -> None:
        """Mini, by form (apply_mini_form). Strip: one row with the song, the
        bar and previous / play / next (two rows: the bar on its own). Card
        and tall: the song with the liked mark, the artists, the lyric line
        when there is room, the bar, the controls, the volume when there is
        room. The words, the bar and the slider answer clicks."""
        form, rows = getattr(self, "mini_form", ("card", 7))
        accent = views.accent(self)
        title.hot, toggles.hot = [], []
        name = Text(t["name"], no_wrap=True, overflow="ellipsis")
        if form == "strip":
            w = max(16, title.content_size.width)
            song = Text(f"{t['name']} - {', '.join(t['artists'])}", no_wrap=True, overflow="ellipsis")
            probe = StripPart()                     # only to measure the words
            words_w = len(self.controls_text(t, 40, probe, 0, centre=False, few=True).plain)
            if rows >= 2:
                song_w = max(8, w - words_w - 2)
                song.truncate(song_w, overflow="ellipsis", pad=True)
                song.append("  ")
                song.append_text(self.controls_text(t, words_w, title, row=0, centre=False, x0=song_w + 2, few=True))
                progress.update(self.progress_line(t, w, with_toggles=False))
            else:
                # progress_line is at least 23 columns (the times and a 10-column bar)
                rest = w - words_w - 4
                bar_w = max(23, int(rest * 0.5))
                song_w = rest - bar_w
                if song_w < 8:                  # too narrow for all three: the song and the words
                    song_w = max(8, w - words_w - 2)
                    song.truncate(song_w, overflow="ellipsis", pad=True)
                    song.append("  ")
                    song.append_text(self.controls_text(t, words_w, title, row=0, centre=False, x0=song_w + 2,
                                                        few=True))
                else:
                    song.truncate(song_w, overflow="ellipsis", pad=True)
                    song.append("  ")
                    song.append_text(self.progress_line(t, bar_w, with_toggles=False))
                    song.append("  ")
                    song.append_text(self.controls_text(t, words_w, title, row=0, centre=False,
                                                        x0=song_w + 2 + bar_w + 2, few=True))
            title.update(song)
            return
        if t.get("liked"):
            name.append(f"  {LIKED}", style=accent)
        title.update(name)
        line = Text(", ".join(t["artists"]), no_wrap=True, overflow="ellipsis")
        if form == "tall" or rows >= 5:
            line.append("\n")
            line.append_text(self.lyric_line(t))
        sub.update(line)
        w = max(20, progress.content_size.width)
        progress.update(self.progress_line(t, w, with_toggles=False))
        text = self.controls_text(t, w, toggles, row=0, centre=False)
        if form == "tall" or rows >= 6:
            text.append("\n")
            text.append_text(self.volume_text(t, w, toggles, row=1, right=False))
        toggles.update(text)

    def seek_to_fraction(self, where: float) -> None:
        """Jump to a point of the song (a click on the strip's bar)."""
        t = self.now()
        if t and t.get("duration"):
            self.seek_by(int(max(0.0, min(1.0, where)) * t["duration"]) - t["position"])

    def volume_to_fraction(self, where: float) -> None:
        """Set the volume (a click on the strip's slider)."""
        t = self.now()
        if t and t.get("volume") is not None:
            self.volume_by(round(max(0.0, min(1.0, where)) * 100) - t["volume"])

    def progress_line(self, t: dict, width: int, with_toggles: bool) -> Text:
        icon = "||" if t["paused"] else "|>"
        left = f"{icon} {fmt_ms(t['position'])} "
        right = f" {fmt_ms(t['duration'])}"
        if with_toggles:
            right += "   " + self.toggles_text(t)
        bar_w = max(10, width - len(left) - len(right))
        filled = int(bar_w * (t["position"] / t["duration"])) if t.get("duration") else 0
        line = Text(left)
        line.append("━" * filled, style=f"bold {views.accent(self)}")
        line.append("─" * (bar_w - filled), style="dim")
        line.append(right)
        return line

    @staticmethod
    def toggles_text(t: dict) -> str:
        vol = "?" if t.get("volume") is None else f"{t['volume']}%"
        return (f"shuffle {'on' if t.get('shuffle') else 'off'}   "
                f"repeat {REPEAT_NAMES[t.get('repeat_mode') or 0]}   vol {vol}")

    def render_status(self, t) -> None:
        status = self.query_one("#status", Static)
        if time.time() < self.flash_until:
            left = self.flash_text
        else:
            left = ""
        # The device line: in the strip layouts a band in the accent colour under
        # the player, like Spotify's "Playing on ..." bar.
        status.set_class(bool(t) and self.layout in BAR_LAYOUTS, "on-device")
        if self.player_mode and self.layout == "mini" and not left:
            left = self.player_title().plain.strip()            # the frame that would show it is not there
        if t:
            device = t.get("device_name") or "?"
            if self.layout == "mini":
                right = ""                                      # no room: the song itself is right above
            elif self.layout in BAR_LAYOUTS:
                right = f"{'Paused' if t['paused'] else 'Playing'} on {device}"     # liked shows by the title
            else:
                right = f"device: {device}{' (this PC)' if t.get('local') else ''}"
                if t.get("liked"):
                    right += f"   {LIKED}"
        elif self.daemon and self.daemon.get("ready"):
            right = f"device: {self.cfg['device_name']} ready"
        else:
            right = ""
        extras = []
        if self.daemon and self.daemon.get("queue_count"):
            extras.append(f"queue {self.daemon['queue_count']}")
        sleep = (self.daemon or {}).get("sleep")
        if sleep:
            left_s = sleep.get("seconds_left")
            extras.append("sleep: end of track" if left_s is None else
                          f"sleep {max(1, round(left_s / 60))}m" if left_s >= 60 else f"sleep {left_s}s")
        if extras:
            right = "   ".join(extras) + ("   " + right if right else "")
        width = max(0, status.size.width - 2)
        pad = max(1, width - len(left) - len(right))
        status.update(Text(left + " " * pad + right))

    # ---------- lyrics ----------

    # ---------- cover art ----------

    def update_cover(self, t) -> None:
        """Show the playing song's album cover (the real song, not one shown
        ahead after n / p: those come without a cover)."""
        if CoverImage is None:
            return
        real = (self.daemon or {}).get("now") or {}
        url = (real.get("album") or {}).get("image")
        if url == self.cover_url:
            return
        self.cover_url = url
        if not url:
            self.show_cover(None, None)
            return
        self.fetch_cover(url)

    @work(thread=True, exclusive=True, group="cover")
    def fetch_cover(self, url: str) -> None:
        try:
            image = decode_cover(daemon_bytes(self.port, f"/api/cover?url={quote(url, safe='')}"))
        except Exception:
            image = None                    # no cover is better than a broken one
        try:
            self.call_from_thread(self.show_cover, url, image)
        except Exception:
            pass                            # the app is shutting down

    def show_cover(self, url, image) -> None:
        """Hidden when there is no cover: covers are drawn without blanking
        first (steady_sixel_covers), so an old one would otherwise stay."""
        if url == self.cover_url:
            self.cover_image = image
            # the main screen's covers (looked up there: a dialog may be on top), and the lyrics view's
            for cover in (self.main_screen or self.screen).query("#cover, #cover-side"):
                cover.image = image
                cover.set_class(image is None, "empty")
            if isinstance(self.screen, LyricsScreen):
                self.screen.set_cover(image)

    def lyrics_for(self, t):
        """The lyrics entry for track t, or None while it is being looked up
        (the lookup starts here)."""
        if not t or not t.get("id"):
            return None
        e = self.lyrics_cache.get(t["id"])
        age = time.time() - e["_at"] if e is not None else 0
        stale = e is not None and ((e["status"] == "error" and age > LYRICS_RETRY) or (
            (e["status"] == "none" or (e["status"] == "found" and not e.get("synced"))) and age > LYRICS_RECHECK))
        if (e is None or stale) and t["id"] not in self.lyrics_loading:
            self.lyrics_loading.add(t["id"])
            self.fetch_lyrics(t)
        return e

    @work(thread=True, group="lyrics")
    def fetch_lyrics(self, t: dict) -> None:
        album = t.get("album")
        q = urlencode({"id": t["id"], "name": t.get("name") or "",
                       "artists": json.dumps([a["name"] if isinstance(a, dict) else a for a in t.get("artists") or []]),
                       "album": ((album or {}).get("name") or "") if isinstance(album, dict) else (album or ""),
                       "duration": int(t.get("duration") or 0)})
        try:
            e = daemon_call(self.port, "GET", f"/api/lyrics?{q}", timeout=45)
        except (DaemonDown, DaemonError) as ex:
            e = {"status": "error", "error": str(ex)}
        e["_at"] = time.time()
        try:
            self.call_from_thread(self.got_lyrics, t["id"], e)
        except Exception:
            pass        # the app is shutting down

    def got_lyrics(self, track_id: str, e: dict) -> None:
        self.lyrics_loading.discard(track_id)
        self.lyrics_cache[track_id] = e
        self.lyrics_cache.move_to_end(track_id)
        while len(self.lyrics_cache) > LYRICS_KEEP:
            self.lyrics_cache.popitem(last=False)
        self.render_lyrics(self.now())

    def lyrics_message(self, t, e) -> str:
        if not t:
            return ""
        if e is None:
            return "Looking for lyrics..."
        return {"none": "No lyrics found for this song", "instrumental": "Instrumental",
                "error": "Lyrics could not be loaded; trying again shortly"}.get(e["status"], "")

    @staticmethod
    def lyrics_label(e) -> str:
        """Where the lyrics came from and the timing nudge, for a border."""
        if not e or e["status"] != "found":
            return ""
        label = f"lyrics: {e['source']}, " + ("synced" if e.get("synced") else "not synced")
        if e.get("synced") and e.get("offset_ms"):
            label += f", timing {fmt_offset(e['offset_ms'])}"
        return label

    def render_lyrics(self, t) -> None:
        """The lyrics pane: the line before, the current line (wrapped onto a
        second row if it is long), then what comes next. Redrawn only when
        that changes; a timer catches each new line the moment it starts."""
        e = self.lyrics_for(t)
        top = self.query_one("#top")
        pane = self.lyrics_pane()
        side = self.query_one("#lyrics-side", VerticalScroll)
        if pane is None:
            top.border_subtitle = ""
            self.lyrics_shown = None
            return
        if pane is side:
            width = max(1, side.scrollable_content_region.width)
            height = max(1, side.content_size.height)
        else:
            width, height = max(1, pane.content_size.width), max(1, pane.content_size.height)
        synced = (e or {}).get("synced")
        offset = (e or {}).get("offset_ms", 0)
        idx = lyric_index(synced, t["position"] + offset) if synced and t else None
        if idx is not None and not t.get("paused") and idx + 1 < len(synced):
            wait = (synced[idx + 1][0] - offset - t["position"]) / 1000
            if 0 < wait < 0.3:              # sooner than the next regular redraw
                if self.lyrics_timer is not None:
                    self.lyrics_timer.stop()
                self.lyrics_timer = self.set_timer(wait + 0.01, lambda: self.render_lyrics(self.now()))
        key = (pane.id, t and t.get("id"), e and e.get("status"), idx, offset, width, height)
        if pane is side:
            top.border_subtitle = ""
            self.render_side_lyrics(t, e, synced, idx, key, width)
            return
        if key == self.lyrics_shown:
            return
        self.lyrics_shown = key
        self.side_lyrics_label = ""
        top.border_subtitle = self.lyrics_label(e)
        before = 1 if height < 10 else height // 3     # a tall pane keeps the current line a third down
        rows = []

        def add(line: str, style: str = "", wrap: int = 1) -> None:
            for part in (Text(line).wrap(self.console, width)[:wrap] if line else [Text("")]):
                part.truncate(width, overflow="ellipsis")
                part.stylize(style)
                rows.append(part)

        if synced:
            hot = f"bold {views.accent(self)}"
            if idx < 0:
                add("")
            for i in range(max(0, idx - before), len(synced)):
                if i == idx:
                    add(synced[i][1] or "...", hot, wrap=2)
                else:
                    add(synced[i][1] or "...", "dim" if idx is not None and i < idx else "")
                if len(rows) >= height:
                    break
        elif e and e.get("plain"):
            add(f"Not synced. All lyrics: menu ({self.keymap.get('app_menu', ['g'])[0]}), Lyrics", "dim")
            for line in e["plain"][:height]:
                add(line)
        else:
            add(self.lyrics_message(t, e), "dim")
        pane.update(Text("\n").join(rows[:height]))

    def render_side_lyrics(self, t, e, synced, idx, key, width: int) -> None:
        """Desktop's lyrics pane: every line, wrapped to the pane, in a
        scrolling pane that keeps the current line a third of the way down.
        The mouse wheel or the scrollbar reads ahead or back: the pane then
        stops following until the song has gone through the lines in view
        and left them behind, or the next song starts."""
        scroll = self.query_one("#lyrics-side", VerticalScroll)
        if self.side_auto_y is not None and abs(scroll.scroll_y - self.side_auto_y) >= 1:
            self.side_following = False             # moved by the user
            self.side_auto_y = None
        changed = key != self.lyrics_shown
        row_of = []                                 # the first row of each line (lines wrap)
        if changed:
            if not self.lyrics_shown or key[1] != self.lyrics_shown[1]:
                self.side_following = True          # a new song starts followed
            self.lyrics_shown = key
            self.side_lyrics_label = self.lyrics_label(e)
            rows = []

            def add(line: str, style: str = "") -> None:
                row_of.append(len(rows))
                for part in (Text(line).wrap(self.console, width) if line else [Text("")]):
                    part.stylize(style)
                    rows.append(part)

            if synced:
                hot = f"bold {views.accent(self)}"
                for i, (_, line) in enumerate(synced):
                    add(line or "...", hot if i == idx else "dim" if idx is not None and i < idx else "")
            elif e and e.get("plain"):
                for line in e["plain"]:
                    add(line)
            else:
                add(self.lyrics_message(t, e), "dim")
            self.query_one("#lyrics-side-text", Static).update(Text("\n").join(rows))
            self.side_rows = row_of
        if idx is None or idx < 0 or idx >= len(self.side_rows):
            return
        row, height = self.side_rows[idx], max(1, scroll.size.height)
        visible = scroll.scroll_y <= row < scroll.scroll_y + height
        if not self.side_following and changed and self.side_was_visible and not visible \
                and row >= scroll.scroll_y + height:
            self.side_following = True              # the song itself went through what was in view and left it below
        self.side_was_visible = visible
        if self.side_following and (changed or self.side_auto_y is None):
            y = max(0, row - height // 3)

            def go():
                scroll.scroll_to(y=y, animate=False, immediate=True)
                self.side_auto_y = scroll.scroll_y  # as clamped: near the end the pane cannot go further

            self.side_auto_y = None
            self.call_after_refresh(go)             # once the new text has its size

    def nudge_lyrics(self, delta: int) -> None:
        t = self.now()
        e = self.lyrics_cache.get(t["id"]) if t and t.get("id") else None
        if not e or not e.get("synced"):
            self.flash("No synced lyrics to adjust")
            return
        e["offset_ms"] = e.get("offset_ms", 0) + delta
        self.flash(f"Lyrics {abs(delta) / 1000:g} s {'sooner' if delta > 0 else 'later'}"
                   f" (timing for this song {fmt_offset(e['offset_ms'])})")
        self.render_lyrics(t)
        if self.offset_timer is not None:
            self.offset_timer.stop()
        track_id, offset = t["id"], e["offset_ms"]
        self.offset_timer = self.set_timer(0.4, lambda: self.save_lyrics_offset(track_id, offset))

    @work(thread=True, group="lyrics-offset")
    def save_lyrics_offset(self, track_id: str, offset_ms: int) -> None:
        try:
            daemon_call(self.port, "POST", "/api/lyrics/offset", {"id": track_id, "offset_ms": offset_ms})
        except (DaemonDown, DaemonError) as ex:
            self.call_from_thread(self.flash, f"Lyrics timing not saved: {ex}")

    def action_lyrics_view(self) -> None:
        if isinstance(self.screen, LyricsScreen):
            self.pop_screen()
        else:
            self.leave_mini()
            self.push_screen(LyricsScreen())

    def flash(self, msg: str) -> None:
        self.flash_text = msg
        self.flash_until = time.time() + 4
        self.render_now()

    # ---------- pages ----------

    def current_page(self):
        return self.stack[-1] if self.stack else None

    def update_breadcrumb(self) -> None:
        self.query_one("#content").border_title = "  >  ".join(p.page_title for p in self.stack)

    def show_page(self, key: str) -> None:
        """Show the root page of a sidebar entry (created once, then kept)."""
        content = self.query_one("#content")
        for page in self.stack[1:]:             # leaving a section drops its opened pages
            page.remove()
        for page in self.roots.values():
            page.add_class("page-hidden")
        if key not in self.roots:
            cls = PAGE_CLASSES.get(key)
            page = cls() if cls else views.TextPage(dict(PAGES)[key], PAGE_TEXT[key])
            self.roots[key] = page
            content.mount(page)
        page = self.roots[key]
        page.remove_class("page-hidden")
        self.stack = [page]
        self.root_key = key
        self.query_one("#tabs", views.NavTabs).show(key)
        self.update_breadcrumb()
        self.page_shown(page)
        if self.cfg.get("last_page") != key:      # reopen where the user was
            self.cfg["last_page"] = key
            config.update(last_page=key)

    def page_shown(self, page) -> None:
        """A page comes back on screen. While hidden it missed song changes and
        likes: bring its markers (and the queue's contents) up to date at once."""
        if not page.loaded:
            return
        page.refresh_markers()
        if isinstance(page, views.Refreshing):
            page.load()

    def push_page(self, page) -> None:
        current = self.current_page()
        if current is not None:
            current.add_class("page-hidden")
        self.stack.append(page)
        self.query_one("#content").mount(page)
        self.update_breadcrumb()
        self.call_after_refresh(page.focus_main)

    def go_back(self) -> None:
        if len(self.stack) > 1:
            self.stack.pop().remove()
            page = self.current_page()
            page.remove_class("page-hidden")
            self.page_shown(page)
            self.update_breadcrumb()
            self.call_after_refresh(page.focus_main)
        else:
            nav = self.nav_widget()
            if nav is not None and self.focused is not nav:
                nav.focus()

    def goto(self, key: str) -> None:
        self.leave_mini()
        sidebar = self.query_one("#sidebar", ListView)
        sidebar.index = [k for k, _ in PAGES].index(key)
        self.show_page(key)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        # Only a different section switches pages. The event arrives a moment
        # after goto() changed the highlight; reacting to it for the same
        # section would drop a page opened in between.
        if event.item is not None and event.item.id:
            key = event.item.id.removeprefix("nav-")
            if key != self.root_key:
                self.show_page(key)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Enter on a sidebar entry moves into its page."""
        page = self.current_page()
        if page is not None:
            if isinstance(page, views.SearchPage):
                page.focus_input()
            else:
                page.focus_main()

    # ---------- talking to the daemon about the library ----------

    def api_get(self, path: str):
        """Blocking GET to the daemon; call from worker threads only."""
        return daemon_call(self.port, "GET", path, timeout=60)

    @work(thread=True, exclusive=True, group="saved")
    def load_saved(self) -> None:
        try:
            s = daemon_call(self.port, "GET", "/api/library/saved", timeout=10)
        except (DaemonDown, DaemonError):
            return
        self.call_from_thread(self.apply_saved, {k: set(v) for k, v in s.items()})

    def apply_saved(self, saved: dict) -> None:
        if saved != self.saved:
            self.saved = saved
            page = self.current_page()
            if page is not None:
                page.refresh_markers()

    def queue_action(self, payload: dict, done_msg: str = "") -> None:
        """Change the app-managed queue, then refresh a queue page on screen."""
        def then(_):
            page = self.current_page()
            if isinstance(page, views.QueuePage):
                page.load()
            self.poll()
        self.library_action(payload, then=then, done_msg=done_msg, path="/api/queue/action")

    def library_action(self, payload: dict, then=None, on_error=None, done_msg: str = "",
                       path: str = "/api/library/action") -> None:
        """Send a library (or queue) change to the daemon in the background."""
        def run():
            try:
                result = daemon_call(self.port, "POST", path, payload, timeout=30)
            except DaemonDown:
                err = "the background player is not running"
            except DaemonError as e:
                err = f"failed: {e}"
            else:
                def ok():
                    if done_msg:
                        self.flash(done_msg)
                    if then:
                        then(result)
                self.call_from_thread(ok)
                return
            self.call_from_thread(on_error or self.flash, err)
        self.run_worker(run, thread=True, group="library-action")

    def reload_root(self, key: str) -> None:
        page = self.roots.get(key)
        if page is not None:
            page.load()

    # ---------- keys ----------

    async def on_event(self, event) -> None:
        """Make shortcuts work in any keyboard layout and with Caps Lock on
        (see keylayout.py). Text typed into a search box, filter or prompt is
        left as typed. This runs before Textual dispatches the key, so bindings
        in dialogs and widgets see the translated key too.
        A key typing two letters at once (Arabic lam-alef on B) arrives as two
        key events; a letter that may be the first of such a pair waits
        PAIR_WAIT for the second (they arrive together) before it counts alone."""
        if not (isinstance(event, events.Key) and not getattr(event, "is_forwarded", False)
                and event.character and not isinstance(self.focused, Input)):
            await self.deliver(event)
            return
        active = keylayout.active_layout()
        held, self.held_key = self.held_key, None
        if held is not None:
            held[1].stop()
            pair = keylayout.shortcut_char(held[0].character + event.character, active)
            if len(pair) == 1:                  # both letters came from one key
                await self.deliver(events.Key(_character_to_key(pair), pair))
                return
            await self.dispatch_shortcut(held[0], active)
        if keylayout.starts_pair(event.character, active):
            self.held_key = (event, self.set_timer(PAIR_WAIT, self.release_held))
            return
        await self.dispatch_shortcut(event, active)

    async def dispatch_shortcut(self, event, active) -> None:
        us = keylayout.shortcut_char(event.character, active)
        if us != event.character:
            event = events.Key(_character_to_key(us), us)
        await self.deliver(event)

    async def deliver(self, event) -> None:
        """Hand an event on, unless it is a key player mode or Tab takes first:
        lists and Textual's focus keys (Tab) would otherwise act on it."""
        if isinstance(event, events.Key):
            if not isinstance(self.focused, Input):
                self.note_hand(event)
            if self.player_key(event):
                event.stop()
                return
        await super().on_event(event)

    def player_key(self, event) -> bool:
        """Tab toggles player mode; while it is on, the move keys seek and
        change the volume and back leaves it. True if the key was used."""
        if isinstance(self.screen, ModalScreen) or isinstance(self.focused, Input):
            return False
        key = event.key
        mini = self.layout == "mini"            # the mini-player has no list: it is player mode throughout
        if mini and (key in ("tab", "shift+tab") or event.character in ("p", "P")):
            self.leave_mini()                   # the keys that would toggle player mode come back instead
            return True
        if key == "tab":
            self.action_player_mode()
            return True
        if not self.player_mode and not mini:
            return False
        if key in ("up", "w", "down", "s"):
            self.volume_by((1 if key in ("up", "w") else -1) * self.held_step(key, PLAYER_VOLUME_STEPS))
            return True
        if key in ("left", "a", "right", "d"):
            self.seek_by((1 if key in ("right", "d") else -1) * self.held_step(key, PLAYER_SEEK_STEPS))
            return True
        if key in ("escape", "backspace") or (mini and {key, event.character} & set(self.keymap.get("back", []))
                                                 and key not in ("left", "a")):
            if mini:
                self.leave_mini()
            else:
                self.set_player_mode(False)
            return True
        if mini and key == "enter":
            self.action_toggle_play()           # nothing to open here: the obvious thing is play / pause
            return True
        names = {key, event.character}
        if names & set(self.keymap.get("search", [])):          # F or /: shuffle
            self.action_toggle_shuffle()
            return True
        if names & set(self.keymap.get("item_menu", [])) - {"ctrl+down"}:     # R or M: repeat
            self.action_cycle_repeat()
            return True
        return False

    def held_step(self, key: str, steps) -> int:
        """The step for this press: bigger the longer the key is held (repeats
        arrive every ~30 ms; a gap over REPEAT_GAP is a fresh press)."""
        now = time.monotonic()
        first, last = self.held.get(key, (now, 0.0))
        if now - last > REPEAT_GAP:
            first = now
        self.held[key] = (first, now)
        return next(step for limit, step in steps if now - first < limit)

    async def release_held(self) -> None:
        held, self.held_key = self.held_key, None
        if held is not None:
            await self.dispatch_shortcut(held[0], keylayout.active_layout())

    async def on_key(self, event) -> None:
        if isinstance(self.screen, LyricsScreen):
            if event.key in LyricsScreen.OWN_KEYS:
                return                  # scrolling and closing the popup
        elif isinstance(self.screen, ModalScreen):     # dialogs handle their own keys
            return
        if isinstance(self.focused, Input):
            # typing in a search box, filter or prompt: only the quit keys stay global
            if event.key not in self.keymap.get("quit", []):
                return
        for action, keys in self.keymap.items():
            if event.key in keys or (event.character and event.character in keys):
                event.stop()
                event.prevent_default()
                await self.run_action(action)
                return

    def send(self, name: str, arg=None) -> None:
        """Queue a command. Order is kept; a newer volume or seek replaces an
        older one that has not gone out yet, so spamming a key never piles up."""
        if name == "play_context":
            # a held open key repeats every 30 ms: the same play within a second is one press
            last, at = self.last_play
            if last == arg and time.time() - at < 1.0:
                return
            self.last_play = (arg, time.time())
        with self.outbox_lock:
            if name in COALESCED:
                self.outbox = deque(c for c in self.outbox if c[0] != name)
            self.outbox.append((name, arg))
        self.outbox_event.set()
        self.fast_poll_until = time.time() + 2.5        # catch the real change quickly

    def sender(self) -> None:
        while True:
            self.outbox_event.wait()
            with self.outbox_lock:
                if not self.outbox:
                    self.outbox_event.clear()
                    continue
                name, arg = self.outbox.popleft()
                self.sending = True
            try:
                daemon_call(self.port, "POST", "/api/cmd", {"name": name, "arg": arg}, timeout=15)
                result = None
            except DaemonDown:
                result = "the daemon is not running"
            except DaemonError as e:
                result = f"{name}: {e}"
            finally:
                self.last_cmd_done = time.time()
                self.sending = False
            try:
                if result:
                    self.call_from_thread(self.flash, result)
                else:
                    self.call_from_thread(self.poll)
            except Exception:
                return      # the app is shutting down

    def action_toggle_play(self) -> None:
        if self.daemon is None and self.connected_once and not self.daemon_started:
            self.daemon_started = True          # stopped on purpose earlier; play brings it back
            start_daemon()
            self.render_now()
            return
        self.send("toggle")

    def skip(self, direction: int) -> None:
        """n / p. The first press of a burst skips at once. Further quick presses
        only move what is shown; when they stop, one jump goes straight to that
        song. Sending every press made the player load every song in between,
        which froze playback for seconds."""
        first = self.pending_track is None
        target = self.plan_skip(direction)
        if target:
            self.show_pending_track(target, from_skip=True)
        else:                                   # beyond what is known: plain skips, shown as they come
            self.pending_track = self.skip_plan = None
            if self.burst_timer is not None:    # and no jump to an earlier target later
                self.burst_timer.stop()
                self.burst_timer = None
            self.burst_target = None
        if first or target is None:
            self.send("next" if direction > 0 else "prev")
            return
        self.burst_target = target
        if self.burst_timer is not None:
            self.burst_timer.stop()
        self.burst_timer = self.set_timer(BURST_QUIET, self.flush_burst)

    def flush_burst(self) -> None:
        self.burst_timer = None
        target, self.burst_target = self.burst_target, None
        if target:
            self.send("skip_to", {"uri": target["uri"]})

    def action_next_track(self) -> None:
        self.skip(1)

    def action_prev_track(self) -> None:
        # Late in a song, "previous" may restart it instead of going back, so a
        # run starting with p is only shown ahead of time early in a song.
        t = self.now()
        if self.pending_track is None and (not t or (t.get("position") or 0) >= 3000):
            self.send("prev")
            return
        self.skip(-1)

    # Seek and volume start from what is on screen (including presses not yet
    # confirmed), show the result immediately, and let the daemon catch up.

    def seek_by(self, delta_ms: int) -> None:
        t = self.now()
        if not t:
            return
        target = int(max(0, min(t["duration"] - 1000, t["position"] + delta_ms)))
        self.pending_seek = (target, time.time())
        self.send("seek", target)
        self.render_now()

    def volume_by(self, delta: int) -> None:
        t = self.now()
        if not t or t.get("volume") is None:
            return
        target = max(0, min(100, t["volume"] + delta))
        self.pending_volume = (target, time.time())
        self.send("volume", target)
        self.render_now()

    def action_seek_forward(self) -> None:
        self.seek_by(SEEK_MS)

    def action_seek_back(self) -> None:
        self.seek_by(-SEEK_MS)

    def action_volume_up(self) -> None:
        self.volume_by(int(self.cfg["volume_step"]))

    def action_volume_down(self) -> None:
        self.volume_by(-int(self.cfg["volume_step"]))

    def action_toggle_shuffle(self) -> None:
        t = self.now()
        if t:
            self.pending_toggles["shuffle"] = (not t.get("shuffle"), time.time())
            self.send("shuffle", not t.get("shuffle"))
            self.render_now()

    def action_cycle_repeat(self) -> None:
        t = self.now()
        if t:
            mode = t.get("repeat_mode") or 0
            self.pending_toggles["repeat_mode"] = ((mode + 1) % 3, time.time())
            self.send("repeat", REPEAT_NEXT[mode])
            self.render_now()

    def action_toggle_lyrics(self) -> None:
        top = self.query_one("#top")
        top.toggle_class("compact")
        self.main_screen.set_class(top.has_class("compact"), "lyrics-off")
        config.update(show_lyrics=not top.has_class("compact"))
        self.lyrics_shown = None
        self.render_now()

    def action_toggle_sidebar(self) -> None:
        sidebar = self.query_one("#sidebar")
        sidebar.toggle_class("hidden")
        config.update(show_sidebar=not sidebar.has_class("hidden"))
        if sidebar.has_class("hidden") and self.focused is sidebar:
            self.focus_page()               # not set_focus(None): keys would go nowhere
        elif not sidebar.has_class("hidden"):
            sidebar.focus()

    def action_toggle_hints(self) -> None:
        """H: the hint line slides down out of the window and the player (or
        the list) takes its place; H again slides it back up."""
        hints = self.query_one("#hints", Static)
        # the direction comes from the last request, not from the class: during the
        # slide the class is still the old one, and a quick second H hid them again
        show = not getattr(self, "hints_wanted", not hints.has_class("hidden"))
        self.hints_wanted = show
        self.cfg["show_hints"] = show
        config.update(show_hints=show)
        if show:
            hints.remove_class("hidden")
            rows = len(self.hint_text(max(20, self.size.width - 2)).plain.split("\n")) + 1    # plus its top line
            hints.styles.height = 0
            hints.styles.animate("height", value=rows, duration=HINTS_SLIDE_S, easing="out_quad",
                                 on_complete=lambda: setattr(hints.styles, "height", None))
        else:
            hints.styles.height = hints.outer_size.height

            def gone():
                if not self.hints_wanted:       # unless a second press asked for them back meanwhile
                    hints.add_class("hidden")
                hints.styles.height = None

            hints.styles.animate("height", value=0, duration=HINTS_SLIDE_S, easing="in_quad", on_complete=gone)

    def action_down(self) -> None:
        if self.focused is not None and hasattr(self.focused, "action_cursor_down"):
            self.focused.action_cursor_down()

    def action_up(self) -> None:
        if self.focused is not None and hasattr(self.focused, "action_cursor_up"):
            self.focused.action_cursor_up()

    def action_open(self) -> None:
        """Enter, wherever the focus is: plays a song, opens an album / artist /
        playlist / section, moves from the sidebar into its page."""
        if self.focused is not None and hasattr(self.focused, "action_select_cursor"):
            self.focused.action_select_cursor()

    def action_player_mode(self) -> None:
        self.set_player_mode(not self.player_mode)

    def set_player_mode(self, on: bool) -> None:
        self.player_mode = on
        self.held.clear()
        top = self.query_one("#top")
        top.set_class(on, "player")
        top.border_title = self.player_title() if on else ""      # on the frame, or the strip's top line

    def player_title(self) -> Text:
        """The player frame's title in player mode: its keys as keycaps, for the hand last used."""
        keys = (["left", "right"], ["up", "down"]) if self.hand == "right" else (["a", "d"], ["w", "s"])
        line = views.key_line(self, [(keys[0], "seek"), (keys[1], "volume"),
                                     (self.hand_keys("search")[:1], "shuffle"),
                                     (self.hand_keys("item_menu")[:1], "repeat"),
                                     (self.hand_keys("player_mode")[:1], "leave")])
        return Text(" player mode   ", style="bold") + line + Text(" ")

    def playing_item(self, t: dict = None):
        """The playing song (the daemon's, or `t`: now() includes a song shown
        ahead of the player) in the shape lists use (library.norm_track), or None."""
        if t is None:
            t = (self.daemon or {}).get("now")
        if not t or not t.get("uri"):
            return None
        album = t.get("album") or {}
        return {"id": t.get("id"), "uri": t["uri"], "name": t.get("name") or "",
                "artists": [a if isinstance(a, dict) else {"id": None, "name": a} for a in t.get("artists") or []],
                "album": {"id": album.get("id") or (album.get("uri") or "").rsplit(":", 1)[-1] or None,
                          "uri": album.get("uri"), "name": album.get("name") or "", "image": album.get("image"),
                          "year": ""},
                "duration": t.get("duration") or 0, "explicit": False, "is_local": False,
                "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def action_like_playing(self) -> None:
        song = self.playing_item()
        if song is None:
            self.flash("Nothing is playing")
            return
        self.toggle_saved("track", song)

    # ---------- the two menus ----------

    def focus_in_page(self):
        """The current page if the focus is inside it (a list), else None."""
        page = self.current_page()
        if page is not None and self.focused is not None and page in self.focused.ancestors_with_self:
            return page
        return None

    def run_menu(self, title: str, sections: list, close_keys) -> None:
        def chosen(entry) -> None:
            if entry is None:
                return
            target, fn = entry
            self.menu_target = target
            fn()
            self.set_timer(1.0, lambda: setattr(self, "menu_target", None))
        self.push_screen(views.MenuScreen(title, sections, close_keys, self.nav_foot("run")), chosen)

    def action_item_menu(self) -> None:
        page = self.focus_in_page()
        kind, x = page.selected() if page is not None else (None, None)
        playing = x is None
        if playing:
            kind, x = "track", self.playing_item()
        if x is None:
            self.flash("Select a song, album, artist or playlist, or play something")
            return
        target = (kind, x)

        def run(action):
            return lambda: self.call_after_refresh(self.run_action, action)
        entries = []
        if kind == "track":
            liked = x.get("id") in self.saved["tracks"]
            if not playing:
                entries.append(("Play", run("open")))
            entries += [("Play next", run("play_next")), ("Add to queue", run("queue_add")),
                        ("Add to a playlist...", run("add_to_playlist")),
                        ("Unlike" if liked else "Like", run("toggle_saved")),
                        ("Go to the album", run("go_album")), ("Go to the artist", run("go_artist")),
                        ("Copy link", run("copy_link"))]
            if isinstance(page, views.PlaylistPage) and page.editable:
                entries += [("Move up", run("move_up")), ("Move down", run("move_down")),
                            ("Remove from this playlist", run("remove_from_playlist"))]
            if isinstance(page, views.QueuePage):
                entries += [("Move up", run("move_up")), ("Move down", run("move_down")),
                            ("Remove from the queue", run("remove_from_playlist")),
                            ("Clear the queue", run("clear_queue"))]
        elif kind == "album":
            saved = x.get("id") in self.saved["albums"]
            entries = [("Open", run("open")), ("Remove from library" if saved else "Save to library",
                                               run("toggle_saved")),
                       ("Go to the artist", run("go_artist")), ("Copy link", run("copy_link"))]
        elif kind == "artist":
            following = x.get("id") in self.saved["artists"]
            entries = [("Open", run("open")), ("Unfollow" if following else "Follow", run("toggle_saved")),
                       ("Copy link", run("copy_link"))]
        elif kind == "playlist":
            entries = [("Open", run("open")), ("Copy link", run("copy_link"))]
            if x.get("own") or x.get("collaborative"):
                entries.insert(1, ("Rename...", run("rename_playlist")))
            if isinstance(page, views.PlaylistsPage):
                entries += [("Put in a folder...", run("move_to_folder")), ("New playlist...", run("new_playlist"))]
        sections = [(None, [(label, (target, fn)) for label, fn in entries])]
        here = self.current_page()
        kind_p, item_p = here.page_item() if here is not None else (None, None)
        if kind_p in ("album", "artist") and item_p:
            bucket = "albums" if kind_p == "album" else "artists"
            on = item_p.get("id") in self.saved[bucket]
            label = {("album", False): "Save this album", ("album", True): "Remove this album from library",
                     ("artist", False): "Follow this artist", ("artist", True): "Unfollow this artist"}[(kind_p, on)]
            sections.append(("This page", [(label, ((kind_p, item_p), run("toggle_saved_page")))]))
        title = ("Playing: " if playing else "") + (x.get("name") or kind)
        self.run_menu(title, sections, self.keymap.get("item_menu", []))

    def action_app_menu(self) -> None:
        t = self.now() or {}

        def run(action):
            return (None, lambda: self.call_after_refresh(self.run_action, action))

        def go(key):
            return (None, lambda: self.open_page(key) if key in PAGE_CLASSES and key != "search"
                    else self.goto(key) if key != "search" else self.action_search())
        sleep = (self.daemon or {}).get("sleep")
        shown = lambda sel, cls: "shown" if not self.query_one(sel).has_class(cls) else "hidden"   # noqa: E731
        sections = [
            ("Go to", [(name, go(key)) for key, name in PAGES]),
            ("Playback", [(f"Shuffle: {'on' if t.get('shuffle') else 'off'}", run("toggle_shuffle")),
                          (f"Repeat: {REPEAT_NAMES[t.get('repeat_mode') or 0]}", run("cycle_repeat")),
                          (f"Sleep timer{': on' if sleep else ''}...", run("sleep_timer")),
                          (f"Player mode: {'on' if self.player_mode else 'off'}", run("player_mode"))]),
            ("Lyrics", [(f"Lyrics: {shown('#top', 'compact')}", run("toggle_lyrics")),
                        ("All lyrics", run("lyrics_view"))]),
        ]
        if isinstance(self.current_page(), views.TrackListPage):
            sections.append(("This list", [("Filter...", run("filter")), ("Sort by the next column", run("sort_column")),
                                           ("Reverse the order", run("sort_reverse"))]))
        library = [("Reload from Spotify", run("refresh_library")), ("New playlist...", run("new_playlist"))]
        if self.last_removal:
            library.insert(1, (f"Undo removing {self.last_removal['track']['name']}", run("undo")))
        sections += [
            ("Library", library),
            ("View", [(f"Sidebar: {shown('#sidebar', 'hidden')}", run("toggle_sidebar")),
                      (f"Key hints: {shown('#hints', 'hidden')}", run("toggle_hints")),
                      (f"Theme: {themes.label(self.theme)}...", run("choose_theme")),
                      (f"Layout: {dict((k, n) for k, n, _ in LAYOUTS)[self.layout]}...", run("choose_layout"))]),
        ]
        if self.own_window:
            sections.append(("Window", [("Leave the mini-player" if self.layout == "mini" else "Mini-player",
                                         (None, self.leave_mini if self.layout == "mini"
                                          else lambda: self.apply_layout("mini"))),
                                        ("Minimize", (None, lambda: self.window_action("minimize"))),
                                        ("Restore" if launch.is_maximized(self.own_window) else "Maximize",
                                         (None, lambda: self.window_action("maximize"))),
                                        (f"Keep on top: {'on' if self.cfg.get('on_top') else 'off'}",
                                         (None, self.toggle_on_top))]))
        sections += [
            ("TwistedPair", [("All keys", run("show_keys")), ("Quit (music keeps playing)", run("quit")),
                               ("Quit and stop the music", run("quit_and_stop"))]),
        ]
        self.run_menu("Menu", sections, self.keymap.get("app_menu", []))

    def action_choose_theme(self) -> None:
        def chosen(name):
            if name:
                self.cfg["theme"] = name
                config.update(theme=name)
        foot = Text("\n").join([
            views.key_line(self, [(self.hand_keys("up")[:1] + self.hand_keys("down")[:1], "try on")]),
            views.key_line(self, [(self.hand_keys("open")[:1], "keep"), (self.hand_keys("back")[:1], "cancel")]),
            views.key_line(self, [(self.hand_keys("like_playing")[:1], "favourite"),
                                  (self.hand_keys("search")[:1], "filter")])])
        self.push_screen(views.ThemePicker(foot, self.keymap.get("like_playing", []), self.keymap.get("search", [])),
                         chosen)

    # ---------- layouts and the window ----------

    def apply_layout(self, key: str, startup: bool = False, preview: bool = False) -> None:
        """Show a layout (see LAYOUTS). Pages are kept, so the list, its cursor
        and the open page stay as they were. Kept (not a preview): saved, and
        Compact makes the window small (leaving it puts the old size back)."""
        screen = self.main_screen
        if screen is None:
            return
        before = self.committed_layout          # not a layout only tried on in the picker
        for k, _, _ in LAYOUTS:
            screen.remove_class(f"layout-{k}")
        screen.add_class(f"layout-{key}")
        screen.set_class(key in BAR_LAYOUTS, "bar")
        screen.set_class(key in TAB_LAYOUTS, "tabbed")
        self.layout = key
        top, middle = self.query_one("#top"), self.query_one("#middle")
        if key in BAR_LAYOUTS:
            screen.move_child(top, after=middle)
        else:
            screen.move_child(top, before=middle)
        screen.move_child(self.query_one("#tabs"), before=middle)     # the page names sit right above the list
        if self.image_cell and self.query("#cover"):
            rows = {"compact": SMALL_COVER_ROWS, "mini": MINI_COVER_ROWS}.get(key, 4 if key in BAR_LAYOUTS else COVER_ROWS)
            cover = self.query_one("#cover")
            cover.styles.width = max(3, math.ceil(rows * self.image_cell[1] / self.image_cell[0]))
            cover.styles.height = None          # Mini sets it per form; elsewhere the CSS has it
        for part in ("#np-sub", "#np-progress", "#np-toggles"):
            self.query_one(part).remove_class("off")
        for form in ("strip", "card", "tall", "nocover", "wide"):
            screen.remove_class(f"mini-{form}")
        if key != "mini" and self.query("#cover"):
            self.query_one("#top").move_child(self.query_one("#np"), after=self.query_one("#cover"))
            self.query_one("#lyrics").styles.height = None
        if key == "mini":
            if self.player_mode:
                self.set_player_mode(False)     # Mini is player mode throughout; the switch has no place in it
            self.apply_mini_form()
        self.lyrics_shown = None
        self.size_side_cover()
        self.call_after_refresh(self.render_now)
        if not startup:
            self.call_after_refresh(self.refocus_if_lost)   # judged once the new layout is laid out
        if preview:
            return
        self.committed_layout = key
        if not startup and self.cfg.get("layout") != key:
            self.cfg["layout"] = key
            config.update(layout=key)
        if key == "mini" and before != "mini" and not startup:
            self.cfg["layout_before_mini"] = before            # where leaving Mini goes back to
            config.update(layout_before_mini=before)
        if key in SMALL_LAYOUTS or before in SMALL_LAYOUTS:
            self.window_small(before, key)

    def window_small(self, before: str, key: str) -> None:
        """Compact and Mini make the window small (SMALL_LAYOUTS); leaving them
        puts back the size it had. Mini also stays on top of other windows
        while it lasts (the "Keep on top" setting is back afterwards)."""
        if not self.own_window or not self.cell_px or launch.is_maximized(self.own_window):
            return
        if key in SMALL_LAYOUTS:
            if before not in SMALL_LAYOUTS and (self.size.width, self.size.height) not in SMALL_LAYOUTS.values():
                self.cfg["window_before_compact"] = [self.size.width, self.size.height]
                config.update(window_before_compact=self.cfg["window_before_compact"])
            cols, rows = SMALL_LAYOUTS[key]
        else:
            cols, rows = self.cfg.get("window_before_compact") or (120, 34)
        self.request_size(cols, rows)
        if key == "mini" or before == "mini":
            launch.set_topmost(self.own_window, key == "mini" or bool(self.cfg.get("on_top")))

    def request_size(self, cols: int, rows: int) -> None:
        """Make the window cols x rows cells. The terminal is asked in cells
        (CSI 8 t, which Windows Terminal honours for a single-tab window;
        no pixel arithmetic, no cell size to guess), the result is checked
        once the terminal has resized, and a miss is corrected by the
        difference seen (Windows Terminal 1.23 lands two rows over). If the
        terminal ignores the sequence, the window is sized in pixels from the
        measured cell as before."""
        if (self.size.width, self.size.height) == (cols, rows):
            return
        ask = (cols, rows - TERMINAL_ROWS_OVER)      # Windows Terminal lands two rows over; the check corrects any other miss
        self.size_request = {"cols": cols, "rows": rows, "ask": ask, "cells": (self.size.width, self.size.height),
                             "tries": 0, "px": launch.window_size_px(self.own_window)}
        self.ask_size(*ask)
        self.set_timer(0.7, self.size_request_fallback)
        self.set_timer(2.5, self.drop_size_request)

    def drop_size_request(self) -> None:
        self.size_request = None

    def ask_size(self, cols: int, rows: int) -> None:
        if self._driver is not None:
            self._driver.write(f"\x1b[8;{max(1, rows)};{max(1, cols)}t")

    def size_request_fallback(self) -> None:
        """No resize came from the cell request: size the window in pixels."""
        q = self.size_request
        if q and q["tries"] == 0 and (self.size.width, self.size.height) == q["cells"] and self.own_window and self.cell_px:
            q["tries"] = 1
            launch.resize_cells(self.own_window, q["cols"], q["rows"], self.size.width, self.size.height, self.cell_px)

    def check_size_request(self) -> None:
        q = self.size_request
        if not q:
            return
        cells = (self.size.width, self.size.height)
        if cells == (q["cols"], q["rows"]) or q["tries"] >= 2 or cells == q["cells"]:
            if cells != q["cells"]:
                self.size_request = None
            return
        # ask once more, shifted by the miss; an axis that did not move at all is one the terminal
        # holds (it keeps a minimum width), so it is left alone
        ask = list(q["ask"])
        for axis, want in ((0, q["cols"]), (1, q["rows"])):
            if cells[axis] != q["cells"][axis] or q["tries"] == 0:
                ask[axis] += want - cells[axis]
        q.update(tries=q["tries"] + 1, cells=cells, ask=tuple(ask))
        self.ask_size(*ask)

    def action_mini_player(self) -> None:
        """Shift+Tab / Shift+P: into the mini-player, and out of it again."""
        if self.layout == "mini":
            self.leave_mini()
        else:
            self.apply_layout("mini")

    def apply_mini_form(self) -> None:
        """Mini's look follows the window (like Spotify's mini-player): with
        one or two rows under the title row a strip (the song, the bar, a few
        controls on one line); up to nine rows a card with the cover on the
        left; taller, the cover on top as big as fits and the song under it.
        The cover never reaches the bottom row: the picture spills a few
        pixels past its rows, and at the bottom edge that scrolled the
        terminal."""
        if self.layout != "mini" or self.main_screen is None:
            return
        width, rows = self.size.width, max(1, self.size.height - 1)      # rows under the title row
        form = "strip" if rows <= 2 else "card" if rows <= 9 else "tall"
        for f in ("strip", "card", "tall"):
            self.main_screen.set_class(form == f, f"mini-{f}")
        cover_rows = 0
        if self.image_cell and self.query("#cover"):
            cw, ch = self.image_cell
            if form == "card" and width >= 36:
                cover_rows = max(2, rows - 1)
            elif form == "tall":
                cover_rows = max(3, min(rows - 7, int((width - 6) * cw / ch)))
            cover = self.query_one("#cover")
            cover.styles.height = cover_rows or None
            cover.styles.width = max(4, math.ceil(cover_rows * ch / cw)) if cover_rows else 4
        self.main_screen.set_class(not cover_rows, "mini-nocover")
        # tall and wide: room beside the cover for the lyrics (the song goes under both)
        cover_cols = max(4, math.ceil(cover_rows * ch / cw)) if cover_rows and self.image_cell else 0
        wide = form == "tall" and cover_rows > 0 and width - cover_cols >= 36
        self.main_screen.set_class(wide, "mini-wide")
        top, np, lyrics = self.query_one("#top"), self.query_one("#np"), self.query_one("#lyrics")
        if wide:
            lyrics.styles.height = cover_rows
            top.move_child(np, after=lyrics)        # the grid places children in order: cover, lyrics, then the song
        else:
            lyrics.styles.height = None
            top.move_child(np, after=self.query_one("#cover")) if self.query("#cover") else None
        self.lyrics_shown = None
        self.mini_form = (form, rows)
        # which rows of text there is room for
        self.query_one("#np-sub").set_class(form == "strip" or rows < 4, "off")
        self.query_one("#np-progress").set_class(form == "strip" and rows < 2, "off")
        self.query_one("#np-toggles").set_class(form == "strip", "off")

    def leave_mini(self) -> None:
        """A page, the search, the lyrics view and the key list need a full
        window: Mini gives way to the layout used before it."""
        if self.layout == "mini":
            self.apply_layout(self.cfg.get("layout_before_mini") or "framed")

    def refocus_if_lost(self) -> None:
        """After a layout change (or a hidden sidebar) the focus can be on
        nothing, or on a widget that is no longer on screen: keys then do
        nothing. Put it where this layout takes keys."""
        if self.focused is None or not self.focused.region.area:
            self.focus_nav()

    def nav_widget(self):
        """Where page switching happens in this layout: the sidebar or the tab row."""
        if self.layout == "mini":
            return None                 # no pages on screen: a page key leaves Mini first
        if self.layout in TAB_LAYOUTS:
            return self.query_one("#tabs")
        sidebar = self.query_one("#sidebar")
        return None if sidebar.has_class("hidden") else sidebar

    def focus_nav(self) -> None:
        nav = self.nav_widget()
        if nav is not None:
            nav.focus()
        else:
            self.focus_page()

    def focus_page(self) -> None:
        page = self.current_page()
        if page is not None:
            page.focus_main()

    def size_side_cover(self) -> None:
        """The big cover (Desktop): square, as wide as its panel, but leaving
        the lyrics under it at least SIDE_LYRICS_ROWS rows. Worked out from
        the window size (the panel's own size can still be the old one right
        after maximizing or restoring)."""
        if not self.image_cell or not self.query("#cover-side"):
            return
        panel = min(48, max(28, int(self.size.width * 0.3)))         # #side: 30%, min 28, max 48
        width = max(4, panel - 5)                                     # its padding and border
        # the rows around the cover: title row, player strip, status, hints,
        # the panel's padding, the song under the cover and the margins
        taken = 18 + (SIDE_LYRICS_ROWS if self.main_screen is not None
                      and not self.main_screen.has_class("lyrics-off") else 0)
        cw, ch = self.image_cell
        rows = max(3, min(self.size.height - taken, int(width * cw / ch)))
        cover = self.query_one("#cover-side")
        cover.styles.height = rows
        cover.styles.width = max(4, int(rows * ch / cw))

    def render_side(self, t) -> None:
        """The song under the big cover (Desktop)."""
        if self.layout not in SIDE_LAYOUTS or not self.query("#side-info"):
            return
        info = self.query_one("#side-info", Static)
        if not t:
            info.update(Text("Nothing playing", style="dim"))
            return
        lines = Text()
        lines.append(t["name"], style=f"bold {views.accent(self)}")
        lines.append("\n" + ", ".join(t["artists"]))
        album = t["album"]["name"] + (f" ({t['album']['year']})" if t["album"].get("year") else "")
        lines.append("\n" + album, style="dim")
        if t.get("liked"):
            lines.append(f"\n{LIKED} liked", style="dim")
        if getattr(self, "side_lyrics_label", ""):
            lines.append(f"\n\n{self.side_lyrics_label}", style="dim")
        info.update(lines)

    def lyric_line(self, t) -> Text:
        """The line being sung, for Compact's player strip."""
        e = self.lyrics_for(t)
        synced = (e or {}).get("synced")
        if synced:
            idx = lyric_index(synced, t["position"] + e.get("offset_ms", 0))
            line = synced[idx][1] if idx >= 0 else ""
            return Text(line or "...", style=f"italic {views.accent(self)}", no_wrap=True, overflow="ellipsis")
        return Text(f"{', '.join(t['artists'])} - {t['album']['name']}", style="dim", no_wrap=True,
                    overflow="ellipsis")

    def lyrics_pane(self):
        """The lyrics pane this layout shows, or None."""
        if self.layout in SIDE_LAYOUTS:
            return None if self.main_screen.has_class("lyrics-off") else self.query_one("#lyrics-side", VerticalScroll)
        if (self.layout == "framed" and not self.query_one("#top").has_class("compact")) or                 (self.layout == "mini" and self.main_screen.has_class("mini-wide")):
            panes = self.main_screen.query("#lyrics")       # on the main screen even while a dialog is up
            return panes.first() if panes else None
        return None

    def action_choose_layout(self) -> None:
        def chosen(key):
            if key:
                self.apply_layout(key)
        foot = Text("\n").join([
            views.key_line(self, [(self.hand_keys("up")[:1] + self.hand_keys("down")[:1], "try on")]),
            views.key_line(self, [(self.hand_keys("open")[:1], "keep"), (self.hand_keys("back")[:1], "cancel")])])
        self.push_screen(views.LayoutPicker(LAYOUTS, self.layout, lambda k: self.apply_layout(k, preview=True), foot),
                         chosen)

    def brand_window(self) -> None:
        """The window's icon (Alt-Tab, the thumbnail) and its taskbar identity
        (the button's icon and name): TwistedPair's, not the terminal's."""
        launch.set_window_icon(self.own_window)
        launch.set_taskbar_identity(self.own_window)

    def draw_titlebar(self) -> None:
        bar = self.query_one("#titlebar", TitleBar)
        if not bar.has_class("hidden"):
            bar.draw(launch.is_maximized(self.own_window))

    def toggle_on_top(self) -> None:
        self.cfg["on_top"] = not self.cfg.get("on_top")
        config.update(on_top=self.cfg["on_top"])
        launch.set_topmost(self.own_window, self.cfg["on_top"])
        self.flash("The window stays on top of others" if self.cfg["on_top"] else "The window no longer stays on top")

    def window_action(self, action: str) -> None:
        if action == "minimize":
            launch.minimize(self.own_window)
        elif action == "maximize":
            launch.toggle_maximize(self.own_window)
            self.set_timer(0.2, self.draw_titlebar)
        elif action == "close":
            self.exit()                     # run_action is a coroutine: unawaited here, it did nothing

    def action_page_home(self) -> None:
        self.goto("home")

    def open_page(self, key: str) -> None:
        """Go to a sidebar page and move into its list."""
        self.goto(key)
        self.call_after_refresh(self.roots[key].focus_main)

    def action_page_queue(self) -> None:
        self.open_page("queue")

    def action_page_friends(self) -> None:
        self.goto("friends")

    def action_page_devices(self) -> None:
        self.open_page("devices")

    def action_quit_and_stop(self) -> None:
        """Shut the daemon down (which stops the player and the music), then quit."""
        self.stopping_daemon = True
        try:
            daemon_call(self.port, "POST", "/api/shutdown", timeout=3)
        except (DaemonDown, DaemonError):
            pass
        self.exit()

    def action_show_keys(self) -> None:
        if isinstance(self.screen, KeysScreen):
            self.pop_screen()
            return
        self.leave_mini()
        hot = [(a, views.keycaps(self, [k for k in self.keymap[a] if k in LEFT_KEYS]),
                views.keycaps(self, [k for k in self.keymap[a] if k in RIGHT_KEYS]))
               for a, _ in KEY_HELP if a in self.keymap]
        lw = max(len(left.plain) for _, left, _ in hot) + 3
        rw = max(len(right.plain) for _, _, right in hot) + 3
        caps = {a: (left, right) for a, left, right in hot}
        rows = []
        for action, desc in KEY_HELP:
            if action is None:
                heading = desc.startswith(("Hot keys", "In the "))
                rows.append((None, Text(desc, style="bold" if heading else "")))
                if desc == "Hot keys":
                    rows.append((None, Text("left hand".ljust(lw) + "right hand", style="dim")))
            elif action in caps:
                left, right = caps[action]
                rows.append((action, left + Text(" " * (lw - len(left.plain))) + right
                             + Text(" " * (rw - len(right.plain))) + Text(desc)))
            else:
                rows.append((action, Text("  " + desc)))

        def chosen(action) -> None:
            if action:
                self.call_after_refresh(self.run_action, action)

        title = Text("All keys") + Text("   change them in %APPDATA%\\TwistedPair\\keymap.toml",
                                        style="not bold dim")
        self.push_screen(KeysScreen(title, rows, self.nav_foot("run")), chosen)

    # ---------- list and page actions ----------

    def page_call(self, method: str, *args, need=None) -> None:
        """Call a page method if the current page has it (and is of type `need`)."""
        page = self.current_page()
        if page is not None and (need is None or isinstance(page, need)) and hasattr(page, method):
            getattr(page, method)(*args)

    def action_search(self) -> None:
        self.goto("search")
        self.call_after_refresh(self.roots["search"].focus_input)

    def action_filter(self) -> None:
        self.page_call("show_filter", need=views.TrackListPage)

    def action_sort_column(self) -> None:
        self.page_call("cycle_sort", need=views.TrackListPage)

    def action_sort_reverse(self) -> None:
        self.page_call("toggle_reverse", need=views.TrackListPage)

    def action_back(self) -> None:
        self.go_back()

    def selected(self):
        """(kind, item) an action works on: the item menu's target while it runs
        an entry, otherwise the row under the cursor."""
        if self.menu_target is not None:
            return self.menu_target
        page = self.current_page()
        return page.selected() if page is not None else (None, None)

    # ---------- links ----------

    def action_copy_link(self) -> None:
        """The selected row's link while in a list, the playing song's otherwise."""
        page, x = self.focus_in_page(), None
        if self.menu_target is not None:
            x = self.menu_target[1]
        elif page is not None:
            x = page.selected()[1]
        if not x:
            x = self.now()
        link = links.share_link((x or {}).get("uri"))
        if not link:
            self.flash("Nothing with a Spotify link is selected or playing")
            return
        self.flash(f"Link copied: {x.get('name')}" if links.copy_text(link) else "Could not copy: the clipboard is busy")

    def on_paste(self, event: events.Paste) -> None:
        """A Spotify link pasted outside a text box opens it."""
        if isinstance(self.focused, Input) or isinstance(self.screen, ModalScreen):
            return
        event.stop()
        if not self.open_link(event.text):
            self.flash("That is not a Spotify link")

    def open_link(self, text: str) -> bool:
        """Open what a Spotify link points to. False if it is not one."""
        text = (text or "").strip()
        found = links.parse(text)
        if found:
            self.open_item(*found)
            return True
        if links.is_short(text):
            self.flash("Opening the short link...")
            self.resolve_short(text)
            return True
        return False

    @work(thread=True, group="links")
    def resolve_short(self, url: str) -> None:
        from urllib.parse import quote
        try:
            d = self.api_get(f"/api/resolve?url={quote(url, safe='')}")
            self.call_from_thread(self.open_item, d["kind"], d["id"])
        except (DaemonDown, DaemonError) as e:
            self.call_from_thread(self.flash, f"Could not open the link: {e}")

    def open_item(self, kind: str, item_id: str) -> None:
        item = {"id": item_id, "uri": f"spotify:{kind}:{item_id}", "name": kind.capitalize()}
        if kind == "album":
            self.push_page(views.AlbumPage(item))
        elif kind == "artist":
            self.push_page(views.ArtistPage(item))
        elif kind == "playlist":
            self.push_page(views.PlaylistPage(item))
        else:                                       # a song: shown in Search, Enter plays it
            self.goto("search")
            self.roots["search"].show_linked_track(item_id)

    def start_login(self) -> str:
        """Ask the daemon to open the Spotify login in the browser (the first-run
        window calls this; the UI test replaces it)."""
        return self.api_get("/api/login")["url"]

    def action_queue_add(self) -> None:
        kind, x = self.selected()
        if kind != "track":
            self.flash("select a track to queue")
            return
        self.queue_action({"op": "add", "track": x}, done_msg=f"queued: {x['name']}")

    def action_play_next(self) -> None:
        kind, x = self.selected()
        if kind != "track":
            self.flash("select a track to play next")
            return
        self.queue_action({"op": "play_next", "track": x}, done_msg=f"plays next: {x['name']}")

    def action_clear_queue(self) -> None:
        self.page_call("clear_queue", need=views.QueuePage)

    def action_sleep_timer(self) -> None:
        sleep = (self.daemon or {}).get("sleep")
        options = [("End of this track", "end_of_track")] + \
                  [(f"{m} minutes", str(m)) for m in (15, 30, 45, 60, 90)]
        if sleep:
            options.insert(0, ("Turn the sleep timer off", "off"))

        def set_timer(choice):
            try:
                daemon_call(self.port, "POST", "/api/sleep", {"set": choice}, timeout=10)
            except (DaemonDown, DaemonError) as e:
                self.call_from_thread(self.flash, f"sleep timer: {e}")
                return
            label = dict((v, k) for k, v in options)[choice]
            self.call_from_thread(self.flash, "sleep timer off" if choice == "off" else f"sleep timer: {label.lower()}")
            self.call_from_thread(self.poll)

        def chosen(choice):
            if choice:
                self.run_worker(lambda: set_timer(choice), thread=True, group="sleep")
        self.push_screen(views.ListPicker("Pause playback after:", options), chosen)

    def toggle_saved(self, kind, x) -> None:
        if kind not in ("track", "album", "artist"):
            self.flash("select a track, album or artist")
            return
        bucket = {"track": "tracks", "album": "albums", "artist": "artists"}[kind]
        was = x["id"] in self.saved[bucket]
        if kind == "track" and not was and x.get("liked"):
            # the daemon says liked: Spotify plays a relinked copy of a liked song;
            # unliking takes the copy that is in Liked Songs
            was = True
            if x.get("liked_id") and x["liked_id"] != x["id"]:
                x = {**x, "id": x["liked_id"], "uri": f"spotify:track:{x['liked_id']}"}
        verbs = {"track": ("liked", "unliked"), "album": ("saved", "removed"), "artist": ("following", "unfollowed")}
        msg = f"{verbs[kind][1 if was else 0]}: {x['name']}"
        root = {"track": "liked", "album": "albums", "artist": "artists"}[kind]
        # show it at once; the daemon confirms or the next sync corrects it
        (self.saved[bucket].discard if was else self.saved[bucket].add)(x["id"])
        page = self.current_page()
        if page is not None:
            page.refresh_markers()

        def done(_):
            if self.current_page() is not self.roots.get(root):
                self.reload_root(root)
        self.library_action({"op": "unsave" if was else "save", "uri": x["uri"], "item": None if was else x},
                            then=done, done_msg=msg)

    def action_toggle_saved(self) -> None:
        self.toggle_saved(*self.selected())

    def action_toggle_saved_page(self) -> None:
        page = self.current_page()
        kind, x = page.page_item() if page is not None else (None, None)
        if kind not in ("album", "artist"):
            self.flash("open an album or artist page first (Y saves or follows it)")
            return
        self.toggle_saved(kind, x)

    @work(thread=True, exclusive=True, group="picker")
    def action_add_to_playlist(self) -> None:
        kind, x = self.call_from_thread(self.selected)
        if kind != "track":
            self.call_from_thread(self.flash, "select a track to add")
            return
        try:
            playlists = self.api_get("/api/library/playlists")["items"]
        except (DaemonDown, DaemonError) as e:
            self.call_from_thread(self.flash, f"could not load playlists: {e}")
            return
        mine = [p for p in playlists if p["own"] or p["collaborative"]]
        if not mine:
            self.call_from_thread(self.flash, "you have no playlists of your own yet (ctrl+n creates one)")
            return

        def picked(p):
            if p:
                self.library_action({"op": "add_items", "id": p["id"], "uris": [x["uri"]]},
                                    done_msg=f"added to {p['name']}: {x['name']}",
                                    then=lambda _: self.reload_root("playlists"))
        self.call_from_thread(self.push_screen,
                              views.ListPicker(f"Add \"{x['name']}\" to which playlist?",
                                               [(p["name"], p) for p in mine]), picked)

    def pick_artist(self, artists: list, title: str) -> None:
        artists = [a for a in artists if a.get("id")]
        if len(artists) == 1:
            self.push_page(views.ArtistPage(artists[0]))
        elif artists:
            self.push_screen(views.ListPicker(title, [(a["name"], a) for a in artists]),
                             lambda a: a and self.push_page(views.ArtistPage(a)))

    def action_go_album(self) -> None:
        kind, x = self.selected()
        if kind == "track" and x["album"].get("id"):
            self.push_page(views.AlbumPage(x["album"]))
        elif kind == "album":
            self.push_page(views.AlbumPage(x))
        else:
            self.flash("select a track or album")

    def action_go_artist(self) -> None:
        kind, x = self.selected()
        if kind in ("track", "album"):
            self.pick_artist(x["artists"], "Which artist?")
        elif kind == "artist":
            self.push_page(views.ArtistPage(x))
        else:
            self.flash("select a track, album or artist")

    def action_remove_from_playlist(self) -> None:
        self.page_call("remove_selected", need=(views.PlaylistPage, views.QueuePage))

    def action_undo(self) -> None:
        r = self.last_removal
        if not r:
            self.flash("nothing to undo")
            return
        self.last_removal = None                # one undo per removal

        def done(_):
            page = r["page"]
            if page in self.stack:              # the playlist is still on screen: show it back
                page.restore(r["track"], r["positions"])
            self.reload_root("playlists")
        self.library_action({"op": "insert_item", "id": r["id"], "uri": r["uri"], "positions": r["positions"]},
                            then=done, done_msg=f"put back in {r['playlist']}: {r['track']['name']}")

    def action_move_down(self) -> None:
        self.page_call("move_selected", 1, need=(views.PlaylistPage, views.QueuePage))

    def action_move_up(self) -> None:
        self.page_call("move_selected", -1, need=(views.PlaylistPage, views.QueuePage))

    def action_new_playlist(self) -> None:
        def named(name):
            if name:
                self.library_action({"op": "create_playlist", "name": name}, done_msg=f"created playlist {name}",
                                    then=lambda _: self.reload_root("playlists"))
        self.push_screen(views.TextPrompt("New playlist name (private):"), named)

    def action_rename_playlist(self) -> None:
        page = self.current_page()
        kind, p = page.selected() if isinstance(page, views.PlaylistsPage) else \
            (page.page_item() if page is not None else (None, None))
        if kind != "playlist":
            self.flash("select one of your playlists to rename")
            return
        if not (p["own"] or p["collaborative"]):
            self.flash("only your own playlists can be renamed")
            return

        def named(name):
            if name and name != p["name"]:
                def done(_):
                    if isinstance(page, views.PlaylistPage):
                        page.page_title = name
                        page.playlist["name"] = name
                        self.update_breadcrumb()
                    self.reload_root("playlists")
                self.library_action({"op": "rename_playlist", "id": p["id"], "name": name},
                                    done_msg=f"renamed to {name}", then=done)
        self.push_screen(views.TextPrompt("Rename playlist:", p["name"]), named)

    def action_move_to_folder(self) -> None:
        page = self.current_page()
        if not isinstance(page, views.PlaylistsPage):
            self.flash("folders are arranged on the Playlists page")
            return
        kind, p = page.selected()
        if kind != "playlist":
            self.flash("select a playlist")
            return
        folders = dict(self.cfg.get("folders") or {})
        options = [(f"folder: {name}", ("folder", name)) for name in sorted(folders, key=str.lower)]
        options += [("New folder...", ("new", None)), ("(no folder)", ("none", None))]

        def place(folder_name):
            for members in folders.values():
                if p["id"] in members:
                    members.remove(p["id"])
            if folder_name:
                folders.setdefault(folder_name, []).append(p["id"])
            cleaned = {k: v for k, v in folders.items() if v}
            self.cfg["folders"] = cleaned
            config.update(folders=cleaned)
            page.rebuild()

        def chosen(choice):
            if not choice:
                return
            what, name = choice
            if what == "new":
                self.push_screen(views.TextPrompt("New folder name:"), lambda n: n and place(n))
            else:
                place(name if what == "folder" else None)
        self.push_screen(views.ListPicker(f"Put \"{p['name']}\" in which folder?", options), chosen)

    @work(thread=True, exclusive=True, group="refresh")
    def action_refresh_library(self) -> None:
        try:
            over = lambda d: d.get("refreshes", d["updated"])       # noqa: E731  how many refreshes are over
            before = over(self.api_get("/api/library/liked"))
            daemon_call(self.port, "POST", "/api/library/refresh", timeout=10)
        except (DaemonDown, DaemonError) as e:
            self.call_from_thread(self.flash, f"refresh failed: {e}")
            return
        self.call_from_thread(self.flash, "reloading your library from Spotify...")
        for _ in range(120):
            time.sleep(0.5)
            try:
                d = self.api_get("/api/library/liked")
            except (DaemonDown, DaemonError):
                return
            if over(d) != before and not d["refreshing"]:
                break

        def reload_all():
            for key in ("liked", "playlists", "albums", "artists"):
                self.reload_root(key)
            self.load_saved()
            self.flash("library reloaded")
        self.call_from_thread(reload_all)


def main(framed: bool = False) -> None:
    # Window positions are read and restored in physical pixels.
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # per-monitor v2
    except (AttributeError, OSError):
        pass
    # Name the terminal tab/window; otherwise it shows the python.exe path.
    if sys.stdout is not None and sys.stdout.isatty():
        sys.stdout.write("\x1b]0;TwistedPair\x07")
        sys.stdout.flush()
        # Cover art. textual_image asks the terminal what it can show when it is
        # imported, which only works before Textual takes over the input.
        global CoverImage
        try:
            from textual_image.widget import Image as CoverImage
            steady_sixel_covers()
        except Exception:
            CoverImage = None
        measure_real_cell()
    TwistedPairApp(framed=framed).run()
