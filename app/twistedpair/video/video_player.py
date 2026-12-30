"""
video_player.py: the video panel, clips that go with the music

Exports:
  VideoPanel        — embeddable QWidget (no chrome)
  VideoPlayerWindow — standalone wrapper with minimal bar, for testing
  PANEL_W, PANEL_H  — panel dimensions imported by main_window.py

Run standalone:  python video_player.py
"""

import logging
import os
import random
import re
import sys
import time
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse

# FFmpeg (it comes with PySide6): Windows' own engine cannot open what YouTube
# has now, files with the picture alone (no frame, or "Unable to play"; measured
# 2026-12-30). 80 quick switches between clips on this PC: none without a picture.
os.environ.setdefault('QT_MEDIA_BACKEND', 'ffmpeg')

import numpy as np

from .beat_fx import BeatFX
from .jsruntimes import js_runtimes
from .video_pack import is_packed, open_packed, pack_ids, pack_name_from

from . import video_filters
from PySide6.QtCore import Qt, QTimer, QUrl, QRectF, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

# ── Playlist ──────────────────────────────────────────────────────────────────
PLAYLIST_ID = "PLO8GtByrWvSFBjDpjbCGWmqbz15a2exYp"   # the built-in [all] group

# Video groups: the group button (bottom left) cycles them; each plays its own
# YouTube playlist, linked by the user in the group list (hold the button).
# [all] (first) is the built-in playlist unless relinked; [fav] (last) is the
# videos marked with the favourite button, kept locally. The groups between
# are the user's: added, renamed and removed in the group list. Groups without
# a source are skipped. A group's label is its short name, unique, saved by it.
ALL_GROUP, FAV_GROUP = "[all]", "[fav]"
ALL_NAME, FAV_NAME = "everything", "favourites"
# (name, short name, built-in link): what a new install starts with. Saved
# groups replace these, so changing a link here only reaches new installs.
DEFAULT_GROUPS = [("edits", "[edit]", "https://www.youtube.com/playlist?list=PLbmyeJPxrgIQ"),
                  ("my videos", "[own]", "videos"),              # the folder "videos" beside the app: whatever people put there
                  ("action", "[act]", ""), ("chill", "[chl]", "")]
SHORT_MAX = 4                            # letters in a short name (the button is sized for 4)
FAV_OFF, FAV_ON = "[+]", "[*]"           # favourite button: not marked / marked
GROUP_HOLD_MS = FILTER_HOLD_MS = 2000    # hold the group/filter button this long to open its list


# A group's link can also be a folder of video files: played straight from
# disk, no network. "videos" is the folder of that name beside the app.
# Their video "ids" are absolute paths; YouTube ids never are.
OWN_VIDEOS = Path(__file__).resolve().parents[3] / "videos"
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".wmv"}


def folder_from(link):
    """The folder a group's link names, or None (not a folder, or missing)."""
    p = (link or "").strip().strip('"')
    if p == OWN_VIDEOS.name:
        return str(OWN_VIDEOS) if OWN_VIDEOS.is_dir() else None
    if not p or not (os.path.isabs(os.path.expandvars(os.path.expanduser(p)))):
        return None
    p = os.path.normpath(os.path.expandvars(os.path.expanduser(p)))
    return p if os.path.isdir(p) else None


def scan_folder(path):
    """The video files directly inside a folder (sorted; [] if unreadable)."""
    try:
        with os.scandir(path) as it:
            return sorted(e.path for e in it
                          if e.is_file() and os.path.splitext(e.name)[1].lower() in VIDEO_EXTS)
    except OSError:
        return []


def is_local(video_id):
    return os.path.isabs(video_id or "")


def short_label(name, taken=()):
    """A group's button label from its name, the user's way: the first word's
    first letter, its next consonant and its last consonant (scene packs ->
    [scn], chill -> [chl], romance -> [rmc], atmospheric -> [atc]). Words of up
    to 4 letters stay whole. A label in `taken` gets a number instead."""
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    w = words[0] if words else "grp"
    if len(w) <= SHORT_MAX:
        base = w
    else:
        cons = []
        for c in w[1:]:
            if c not in "aeiouy" and (not cons or cons[-1] != c):   # chill: one l
                cons.append(c)
        base = w[0] + cons[0] + cons[-1] if len(cons) >= 2 else w[:3]
    return unique_label(base, taken)


def unique_label(base, taken=()):
    """[base], or [bas2], [bas3]... when that label is taken."""
    label, n = f"[{base}]", 2
    while label in taken or label in (ALL_GROUP, FAV_GROUP):
        label = f"[{base[:SHORT_MAX - 1]}{n}]"
        n += 1
    return label


def clean_short(text):
    """A short name typed by hand: letters and digits, at most SHORT_MAX."""
    return "".join(re.findall(r"[a-z0-9]", (text or "").lower().strip("[]")))[:SHORT_MAX]


def playlist_id_from(link):
    """A YouTube playlist ID from a playlist/watch link or a bare ID, or None."""
    link = (link or "").strip()
    if not link:
        return None
    if "://" in link or "youtube." in link or "youtu.be" in link:
        q = parse_qs(urlparse(link if "://" in link else "https://" + link).query)
        link = (q.get("list") or [""])[0]
    return link if re.fullmatch(r"[A-Za-z0-9_-]{12,64}", link) else None

# ── Exported dimensions ───────────────────────────────────────────────────────
# PANEL_W is the closest 16:9 width — KeepAspectRatioByExpanding handles any
# native aspect ratio, so these are the window dimensions, not the video crop.
BAD_FOR = 600     # s a clip that could not be loaded is passed over
PANEL_W = 276
PANEL_H = 155

# ── Palette ────────────────────────────────────────────────
BG         = "#0a0a0a"
BORDER     = "#1c1c1c"
TXT_BRIGHT = "#cccccc"
TXT_MID    = "#505050"
TXT_META   = "#383838"
FONT       = "Consolas"

_BAR_H = 21   # bar height used only by the standalone VideoPlayerWindow

log = logging.getLogger(__name__)

# Filter button order. [loop] must stay last (it cycles through the rest).
# Settings store the filter by NAME; LEGACY_FILTER_LABELS maps the index that
# versions <= 1.1.12 saved, so a saved [loop] doesn't become a new filter.
FILTER_LABELS = ["[F]", "[bw]", "[vhs]", "[mos]", "[asc]", "[crt]", "[srt]",
                 "[glt]", "[thm]", "[nv]", "[gb]", "[dot]", "[toon]", "[ech]",
                 "[1bit]", "[p8]", "[ansi]", "[slit]", "[eng]",
                 "[loop]"]
# The real filters (everything between [F] and [loop]), in default order.
REAL_FILTERS = FILTER_LABELS[1:-1]
# Plain names for the filter list window (hold the filter button).
FILTER_NAMES = {
    "[bw]": "black & white", "[vhs]": "VHS tape", "[mos]": "mosaic", "[asc]": "ASCII",
    "[crt]": "CRT screen", "[srt]": "pixel sort", "[glt]": "glitch", "[thm]": "thermal",
    "[nv]": "night vision", "[gb]": "Game Boy", "[dot]": "halftone", "[toon]": "cel shading",
    "[ech]": "echo trails", "[1bit]": "1-bit dither", "[p8]": "16-colour pixels",
    "[ansi]": "colour ASCII", "[slit]": "slit-scan", "[eng]": "engraving",
}
# Filters that don't depend on pixel size run at the window's resolution, like
# unfiltered video (black & white looked soft next to it). Pixel-art and heavy
# filters stay at base size: their cells, dots and scanlines are tuned in base
# pixels, and e.g. [eng] costs ~90 ms per frame at 3x.
FULL_RES_FILTERS = {"[F]", "[bw]", "[ech]", "[slit]"}
# Filters built from past frames spread a beat applied before them over time
# ([slit]: each row is an older frame, so the hit showed ~0.1 s late, smeared,
# at 4% of its strength). They get the beat look on top instead.
BEAT_AFTER_FILTER = {"[slit]"}
LEGACY_FILTER_LABELS = ["[F]", "[bw]", "[vhs]", "[mos]", "[asc]", "[crt]", "[srt]", "[loop]"]


# ── yt-dlp silent logger ──────────────────────────────────────────────────────
class _SilentLogger:
    def debug(self, _msg):   pass
    def info(self, _msg):    pass
    def warning(self, _msg): pass
    def error(self, _msg):   pass


# ── yt-dlp options ────────────────────────────────────────────────────────────
# The JavaScript runtime for YouTube's player challenges comes from
# jsruntimes.js_runtimes(): deno or node (sandboxed by yt-dlp), or the
# official qjs.exe at Low integrity. Worked out on the first call (a worker
# thread), so the options are built per call.
_YDL_FLAT = {
    'extract_flat': True,
    'quiet':        True,
    'no_warnings':  True,
    'logger':       _SilentLogger(),
}

_YDL_STREAM = {
    # The picture alone: the sound is never played here, and YouTube has no
    # files with both in one any more (2026-12-30: every clip failed with
    # "Requested format is not available"). H.264 first, Windows plays it
    # without an extra; the old files with both as the last choice.
    'format':      'bestvideo[height<=720][vcodec^=avc1][protocol^=http]/bestvideo[height<=720][protocol^=http]/22/18/best',
    'quiet':       True,
    'no_warnings': True,
    'logger':      _SilentLogger(),
}

# ── yt-dlp helpers ────────────────────────────────────────────────────────────
# Both run on worker threads; yt-dlp is imported there, not with this module:
# its import (~0.35 s) held up the video word even for the clips on this PC.
def _fetch_playlist(playlist_id=PLAYLIST_ID):
    import yt_dlp
    t0 = time.monotonic()
    with yt_dlp.YoutubeDL({**_YDL_FLAT, 'js_runtimes': js_runtimes()}) as ydl:
        info = ydl.extract_info(
            f'https://www.youtube.com/playlist?list={playlist_id}',
            download=False,
        )
    ids = [e['id'] for e in info.get('entries', []) if e.get('id')]
    random.shuffle(ids)
    log.info("Video: playlist %s fetched, %d entries in %.2fs",
             playlist_id, len(ids), time.monotonic() - t0)
    return ids


def _resolve_stream(video_id):
    t0 = time.monotonic()
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({**_YDL_STREAM, 'js_runtimes': js_runtimes()}) as ydl:
            info = ydl.extract_info(
                f'https://www.youtube.com/watch?v={video_id}',
                download=False,
            )
        log.info("Video: resolved %s in %.2fs (format=%s, %sx%s, dur=%ss)",
                 video_id, time.monotonic() - t0, info.get('format_id'),
                 info.get('width'), info.get('height'), info.get('duration'))
        return info.get('url')
    except Exception as e:
        log.warning("Video: resolve %s FAILED after %.2fs: %s: %s",
                    video_id, time.monotonic() - t0, type(e).__name__, str(e)[:200])
        return None


# ── UI helpers ────────────────────────────────────────────────────────────────
def _f(size, bold=False):
    f = QFont(FONT, size)
    f.setBold(bold)
    return f


def _btn(text):
    b = QPushButton(text)
    b.setFont(_f(9))
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFixedHeight(16)
    b.setStyleSheet(f"""
        QPushButton {{
            background: {BG}; color: {TXT_MID};
            border: 1px solid {BORDER};
            font-family: {FONT}; font-size: 9pt;
            padding: 0 5px;
        }}
        QPushButton:hover {{
            color: {TXT_BRIGHT}; border-color: {TXT_MID};
        }}
    """)
    return b


# ── VideoPanel ────────────────────────────────────────────────────────────────
class _FrameView(QWidget):
    """Paints the current video frame scaled into its rect.

    Replaces a QLabel: Qt 6 QLabel stores pixmaps as icons and redraws them
    at the *screen's* pixel density, discarding any extra resolution. Inside
    a scaling view the screen density is 1x while the content is
    drawn at the window scale, so a label would always show a base-size
    frame. drawImage into a logical rect lets the view sample the full image.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._img = None
        self._k = 1.0
        self._fill = Qt.GlobalColor.black
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def set_fill(self, color):
        self._fill = color
        self.update()

    def set_frame(self, img, k=1.0):
        self._img, self._k = img, k
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), self._fill)
        if self._img is not None and not self._img.isNull():
            w = self._img.width() / self._k
            h = self._img.height() / self._k
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self._k > 1.0)
            p.drawImage(QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), self._img)
        p.end()


class VideoPanel(QWidget):
    """
    Embeddable AMV panel — no chrome, just the video.
    Call start() once when the panel is first made visible.
    """

    video_changed = Signal()            # another clip
    _sig_playlist_ready = Signal(str, list)    # playlist id, video ids ([] = failed)
    filter_menu_requested = Signal()   # filter button held for FILTER_HOLD_MS
    filter_changed = Signal(str)       # label now on screen (cycle or preview)
    group_menu_requested = Signal()    # group button held for GROUP_HOLD_MS
    groups_changed = Signal()          # group, links, favourites or a load status changed
    _sig_stream_ready   = Signal(str, str)
    _sig_stream_failed  = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(PANEL_W, PANEL_H)
        self.setStyleSheet("background: #000;")

        self._playlist   = []
        self._index      = 0
        self._group      = ALL_GROUP
        self._playing_group = self._group   # whose playlist is loaded (differs while one loads)
        # [all] then the user's groups, in button order ([fav] is implicit, last):
        # {"name", "short" (the label), "link", "auto" (short follows the name)}
        self._groups     = self._default_groups()
        self._favs       = []     # favourite video ids, oldest first
        self._fetched    = {}     # playlist id -> video ids (this session)
        self._fetching   = set()  # playlist ids being fetched
        self._failed     = set()  # playlist ids whose last fetch failed
        self._prefetched = {}   # video_id → resolved URL (capped at 4)
        self._source_dev = None # the QIODevice a pack video plays from
        self._retired_devs = [] # pack devices the player has moved on from, closed once it has let go
        self._next_source = None    # (video_id, url) set on the event loop's next turn (_set_source)
        self._source_timer = QTimer(self)
        self._source_timer.setSingleShot(True)
        self._source_timer.setInterval(0)
        self._source_timer.timeout.connect(self._set_source)
        self._wanted = True       # set_playing(): the player should be running
        self._retire_timer = QTimer(self)
        self._retire_timer.setSingleShot(True)
        self._retire_timer.setInterval(4000)
        self._retire_timer.timeout.connect(self._close_retired)
        self._resolving  = set()  # video_ids currently being resolved — prevents duplicate threads
        self._started    = False
        self._with_buttons = True
        self._part = (0, 0, PANEL_W, PANEL_H)       # what of the panel can be seen (set_visible_part)
        self._start_video_id = None   # set_start_video(): played first on load
        self._retry_timer = QTimer(self)        # the next try after a clip that failed
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._retry)
        self._bad = {}            # video id -> until when it is passed over (it could not be loaded)
        self._fail_streak = 0     # consecutive failed resolves of the *current* video
        self._render_scale = 1.0  # on-screen pixels per base pixel (window scale x DPR)
        self._inverted = False    # 313 egg inversion: frames and letterbox inverted

        # Timing diagnostics
        self._t_source        = None   # monotonic time of last setSource()
        self._t_play_request  = None   # monotonic time _play_index() asked for the current video
        self._first_frame_due = False  # True until the first frame after setSource arrives
        self._t_due           = None   # since when a frame is expected (None: no source set yet)
        self._t_frame         = 0.0    # monotonic time of the last frame
        self._reloads         = 0      # watchdog reloads since the last frame (_stall_tick)
        self._frame_times     = []     # per-frame handler cost (ms), flushed every 300 frames
        self._stall_last      = time.monotonic()
        self._stall_timer     = QTimer(self)
        self._stall_timer.setInterval(200)
        self._stall_timer.timeout.connect(self._stall_tick)
        self._stall_timer.start()

        self._render = _FrameView(self)
        self._render.setGeometry(0, 0, PANEL_W, PANEL_H)

        self._player = QMediaPlayer()

        self._sink = QVideoSink(self)
        self._player.setVideoOutput(self._sink)
        self._sink.videoFrameChanged.connect(self._on_video_frame)

        self._filter_idx    = 0
        # The cycle the filter button walks through: [F], the user's enabled
        # filters in the user's order, then [loop] (see set_filter_list).
        self._filter_order  = list(REAL_FILTERS)
        self._filter_off    = set()
        self._loop_enabled  = True
        self._filter_labels = list(FILTER_LABELS)
        self._loop_sub      = REAL_FILTERS[0]   # which real filter [loop] is showing
        self._preview       = None              # filter shown from the filter list (any, ticked or not)

        self._ascii_filter_font = QFont("Consolas")
        self._ascii_filter_font.setPixelSize(7)

        # Mosaic animation frame counter
        self._mosaic_t = 0

        # Filter dispatch by label. The video_filters module holds the newer
        # filters (and the rebuilt [vhs]); they share one FxState.
        self._fx = video_filters.FxState()
        self._filter_funcs = {
            "[bw]":  self._filter_bw,
            "[mos]": self._filter_mosaic,
            "[asc]": self._filter_ascii,
            "[srt]": self._filter_pixelsort,
        }
        for _label, _fn in video_filters.FILTERS.items():
            self._filter_funcs[_label] = (lambda img, f=_fn: f(img, self._fx))

        # Beat-reactive state
        self._beat_on       = False
        self._beat_fx       = BeatFX()   # what the video does on each beat (beat_fx.py)
        self._loop_adv_t    = 0.0        # last [loop] switch (a beat and a roll hit can coincide)

        # Overlay buttons are sized to their longest label ("[B:on]", "[loop]")
        # so the text never spills past the button frame.
        def _fit(labels):
            fm = QFontMetrics(QFont(FONT, 9))
            return max(fm.horizontalAdvance(t) for t in labels) + 2 * 5 + 2 + 2   # padding, border, slack

        self._beat_btn = _btn("[B]")
        self._beat_btn.setParent(self)
        _bw = _fit(("[B]", "[B:on]"))
        self._beat_btn.setGeometry(2, 2, _bw, 16)
        self._beat_btn.raise_()
        self._beat_btn.clicked.connect(self._toggle_beat)

        # [L] — loop the current video instead of advancing at EndOfMedia
        self._loop_video = False
        self._loop_btn = _btn("[L]")
        self._loop_btn.setParent(self)
        _lw = _fit(("[L]", "[L:on]"))
        self._loop_btn.setGeometry(2 + _bw + 2, 2, _lw, 16)
        self._loop_btn.raise_()
        self._loop_btn.clicked.connect(self._toggle_loop_video)

        self._filter_btn = _btn(self._filter_labels[0])
        self._filter_btn.setParent(self)
        _fw = _fit(FILTER_LABELS)
        self._filter_btn.setGeometry(PANEL_W - 2 - _fw, 2, _fw, 16)
        self._filter_btn.raise_()
        self._filter_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        # Click = next, right-click = previous, hold = open the filter list.
        # The click is handled on release so a completed hold never also cycles.
        self._filter_btn.mousePressEvent = self._filter_btn_mouse
        self._filter_btn.mouseReleaseEvent = self._filter_btn_release

        # Group button (bottom left): click = next group, right-click =
        # previous, hold = the group list (playlist links). Favourite button
        # (bottom right): marks / unmarks the video that is playing.
        self._group_btn = _btn(self._group)
        self._group_btn.setParent(self)
        _gw = _fit(["[" + "w" * SHORT_MAX + "]"])
        self._group_btn.setGeometry(2, PANEL_H - 2 - 16, _gw, 16)
        self._group_btn.raise_()
        self._group_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self._group_btn.mousePressEvent = self._group_btn_mouse
        self._group_btn.mouseReleaseEvent = self._group_btn_release
        self._fav_btn = _btn(FAV_OFF)
        self._fav_btn.setParent(self)
        _vw = _fit((FAV_OFF, FAV_ON))
        self._fav_btn.setGeometry(PANEL_W - 2 - _vw, PANEL_H - 2 - 16, _vw, 16)
        self._fav_btn.raise_()
        self._fav_btn.clicked.connect(self.toggle_favourite)
        self._prev_btn, self._next_btn = _btn("[<]"), _btn("[>]")
        for b, fn in ((self._prev_btn, self.go_prev), (self._next_btn, self.go_next)):
            b.setParent(self)
            b.raise_()
            b.clicked.connect(lambda _=False, f=fn: f())
        self._step_w = _fit(("[<]", "[>]"))
        self._place_buttons()

        for b, tip in ((self._beat_btn, "the picture moves with the beat: on or off"),
                       (self._loop_btn, "stay on this video: on or off"),
                       (self._filter_btn, "how the picture is coloured: click for the next, right-click for the one "
                                          "before, hold for the list"),
                       (self._group_btn, "which videos play: click for the next group, right-click for the one before, "
                                         "hold for the list"),
                       (self._fav_btn, "mark this video as a favourite"),
                       (self._prev_btn, "the video before"), (self._next_btn, "the next video")):
            b.setToolTip(tip)
            b.setAccessibleName(tip.split(":")[0])
        self._hold_btn = None       # the button being held (filter or group)
        self._hold_fired = False
        self._hold_t0 = 0.0
        self._hold_frac = 0.0
        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(40)
        self._hold_timer.timeout.connect(self._hold_tick)

        self._loop_timer = QTimer(self)
        self._loop_timer.setInterval(1000)
        self._loop_timer.timeout.connect(self._loop_tick)

        self._btn_theme = None    # None = default palette (see set_button_theme)
        self._btns_shown = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._dim_filter_btn)
        self._dim_filter_btn()  # start hidden/dim

        # Bad Apple ASCII overlay — renders each frame to a pixmap scaled to fill
        # the panel exactly, same as video frames. No blank edges.
        self._ascii_label = QLabel(self)
        self._ascii_label.setGeometry(0, 0, PANEL_W, PANEL_H)
        self._ascii_label.setStyleSheet("background: #000;")
        self._ascii_label.hide()
        self._ascii_font   = QFont("Consolas")
        self._ascii_font.setPixelSize(5)   # natural render size — will be scaled to panel
        self._ascii_nat_w  = 0             # natural pixmap width (computed on first start)
        self._ascii_nat_h  = 0
        self._ascii_color  = QColor(255, 255, 255)  # follows visualizer [C] color
        self._ascii_frames = None
        self._ascii_idx    = 0
        self._ascii_timer  = QTimer(self)
        self._ascii_timer.setInterval(24)
        self._ascii_timer.timeout.connect(self._ascii_tick)

        self.setMouseTracking(True)

        self._sig_playlist_ready.connect(self._on_playlist_ready)
        self._sig_stream_ready.connect(self._on_stream_ready)
        self._sig_stream_failed.connect(self._on_stream_failed)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_player_error)

    def set_inverted(self, inverted):
        """313 easter egg: invert every frame (and the letterbox) while on."""
        self._inverted = bool(inverted)
        self._render.set_fill(Qt.GlobalColor.white if self._inverted else Qt.GlobalColor.black)

    def set_render_scale(self, k):
        """Called by the host window when its scale changes."""
        self._render_scale = max(1.0, float(k))

    # ── Timing diagnostics ────────────────────────────────────────────────────
    def _since_source(self):
        return (time.monotonic() - self._t_source) if self._t_source else -1.0

    def _stall_tick(self):
        """GUI-thread stall detector: a 200ms timer that fires late means the
        event loop was blocked (filters, beat shake, Bad Apple, lyrics paint)."""
        now = time.monotonic()
        gap = now - self._stall_last
        self._stall_last = now
        if gap > 0.5:
            log.warning("Video: GUI thread stalled %.0fms (200ms timer fired late)", gap * 1000)
        # Watchdog: a clip that should be playing but has shown no frame for a
        # while (the backend wedged on a switch, a stream that died) is loaded
        # again, then skipped; before this only a restart of the app helped.
        # Clips on this PC show a frame in ~0.2 s, YouTube streams within ~2 s.
        if not self._wanted or self._t_due is None or not self._playlist:
            return
        vid = self.current_video_id()
        limit = 4.0 if is_local(vid) or is_packed(vid) else 15.0
        idle = now - max(self._t_due, self._t_frame)
        if idle > limit:
            self._reloads += 1
            log.warning("Video: no picture for %.1fs (status %s), %s", idle,
                        self._player.mediaStatus().name,
                        "loading the clip again" if self._reloads == 1 else "next clip")
            if self._reloads > 1:
                self._reloads = 0
                self._on_stream_failed(vid)
            else:
                self._play_index(self._index)

    def _on_player_error(self, err, msg):
        log.warning("Video: player error %s at +%.2fs: %s", err, self._since_source(), msg)

    def set_playing(self, active):
        """Resume or pause the clip with the music. A pause, not a stop: stop()
        rewinds, so every resume started the clip over (2026-11-21). (Letting
        go of the clip on pause was tried for standby memory, 2026-11-12:
        about 10 MB back for a half-second reload on resume; not worth it.)"""
        self._wanted = bool(active)
        if active:
            if self._t_due is not None:
                self._t_due = time.monotonic()   # the watchdog counts from the resume
            self._player.play()
        else:
            self._player.pause()

    # ── Bad Apple easter egg ──────────────────────────────────────────────────

    def start_bad_apple(self, start_frame: int = 0):
        """Show ASCII Bad Apple animation in the panel, starting at start_frame."""
        from .bad_apple_player import _load_frames
        if self._ascii_frames is None:
            self._ascii_frames = _load_frames()
        if not self._ascii_frames:
            return
        # Compute natural render dimensions once from a content frame
        if self._ascii_nat_w == 0:
            fm = QFontMetrics(self._ascii_font)
            sample = next((f for f in self._ascii_frames if f.strip()), self._ascii_frames[0])
            lines = sample.split("\n")
            self._ascii_nat_w = max(fm.horizontalAdvance(l) for l in lines)
            self._ascii_nat_h = fm.height() * len(lines)
        self._ascii_idx = start_frame % len(self._ascii_frames)
        self._ascii_label.setPixmap(self._render_ascii_frame(self._ascii_frames[self._ascii_idx]))
        self._ascii_label.raise_()
        self._ascii_label.show()
        self._ascii_timer.start()

    def stop_bad_apple(self):
        self._ascii_timer.stop()
        self._ascii_label.hide()

    def _ascii_tick(self):
        if not self._ascii_frames:
            return
        self._ascii_idx = (self._ascii_idx + 1) % len(self._ascii_frames)
        self._ascii_label.setPixmap(self._render_ascii_frame(self._ascii_frames[self._ascii_idx]))

    def set_ascii_color(self, hex_color):
        """Called when the visualizer [C] color changes. None = default white."""
        self._ascii_color = QColor(hex_color) if hex_color else QColor(255, 255, 255)

    def _render_ascii_frame(self, text):
        """Render an ASCII frame to a pixmap scaled to fill PANEL_W × PANEL_H."""
        pix = QPixmap(self._ascii_nat_w, self._ascii_nat_h)
        pix.fill(QColor(0, 0, 0))
        painter = QPainter(pix)
        painter.setFont(self._ascii_font)
        painter.setPen(self._ascii_color)
        fm = QFontMetrics(self._ascii_font)
        y = fm.ascent()
        for line in text.split("\n"):
            painter.drawText(0, y, line)
            y += fm.height()
        painter.end()
        return pix.scaled(PANEL_W, PANEL_H, Qt.AspectRatioMode.IgnoreAspectRatio,
                          Qt.TransformationMode.FastTransformation)

    # ─────────────────────────────────────────────────────────────────────────

    def cleanup(self):
        """Release Qt multimedia resources explicitly. Call before app close."""
        self._stall_timer.stop()
        self._source_timer.stop()
        self._retry_timer.stop()
        self._wanted = False
        self._player.stop()
        self._player.setSource(QUrl())
        if self._source_dev is not None:
            self._source_dev.close()
            self._source_dev = None
        self._player.setVideoOutput(None)
        self._sink.videoFrameChanged.disconnect()
        self._sink.deleteLater()
        self._player.deleteLater()

    def start(self):
        """Kick off playlist fetch — call once when panel is first shown."""
        if not self._started:
            self._started = True
            self._load_group()

    def go_next(self):
        if self._playlist:
            self._play_index(self._beside(1))

    def go_prev(self):
        if self._playlist:
            self._play_index(self._beside(-1))

    # ── Groups ────────────────────────────────────────────────────────────────
    @staticmethod
    def _default_groups():
        return [{"name": ALL_NAME, "short": ALL_GROUP, "link": "", "auto": False}] + [
            {"name": n, "short": s, "link": link, "auto": True} for n, s, link in DEFAULT_GROUPS]

    def _find(self, label):
        return next((g for g in self._groups if g["short"] == label), None)

    def group_labels(self):
        """Every group in button order: [all], the user's groups, [fav]."""
        return [g["short"] for g in self._groups] + [FAV_GROUP]

    def group_name(self, label):
        if label == FAV_GROUP:
            return FAV_NAME
        g = self._find(label)
        return g["name"] if g else ""

    def group_link(self, label):
        g = self._find(label)
        return g["link"] if g else ""

    def group_playlist_id(self, label):
        """The playlist a link group plays ([all] falls back to the built-in one;
        None for a folder or pack group)."""
        if self.group_folder(label) or self.group_pack(label):
            return None
        pid = playlist_id_from(self.group_link(label))
        return pid or (PLAYLIST_ID if label == ALL_GROUP else None)

    def group_folder(self, label):
        """The folder a group plays, if its link is one."""
        return None if label == FAV_GROUP else folder_from(self.group_link(label))

    def group_pack(self, label):
        """The bundled video pack a group plays ("pack:NAME"), if its link is one."""
        return None if label == FAV_GROUP else pack_name_from(self.group_link(label))

    def _local_ids(self, label):
        """The videos of a folder or pack group (read fresh), or None for other groups."""
        folder = self.group_folder(label)
        if folder:
            return scan_folder(folder)
        name = self.group_pack(label)
        return pack_ids(name) if name else None

    def group_available(self, label):
        if label == FAV_GROUP:
            return bool(self._favs)
        ids = self._local_ids(label)
        if ids is not None:
            return bool(ids)
        return self.group_playlist_id(label) is not None

    def group_status(self, label):
        """Short status for the group list: video count, loading, failed."""
        if label == FAV_GROUP:
            n = len(self._favs)
            return f"{n} video{'s' * (n != 1)}"
        ids = self._local_ids(label)
        if ids is not None:
            n, kind = len(ids), "folder" if self.group_folder(label) else "built in"
            if n:
                return f"{n} video{'s' * (n != 1)} ({kind})"
            return "no videos in folder" if kind == "folder" else "pack not in this build"
        pid = self.group_playlist_id(label)
        if pid is None:
            link = self.group_link(label)
            if not link:
                return "no link"
            looks_like_path = "\\" in link or (len(link) > 1 and link[1] == ":")
            return "folder not found" if looks_like_path else "not a playlist link"
        if pid in self._fetching:
            return "loading..."
        if pid in self._failed:
            return "failed to load"
        if pid in self._fetched:
            n = len(self._fetched[pid])
            return f"{n} video{'s' * (n != 1)}"
        return "not loaded yet"

    def current_group(self):
        return self._group

    def groups_state(self):
        """The groups for settings: [all]'s link and the user's groups in order."""
        return [{"name": g["name"], "short": g["short"], "link": g["link"], "auto": g["auto"]}
                for g in self._groups]

    def favourites(self):
        return list(self._favs)

    def set_groups(self, saved, legacy_links=None):
        """Restore the saved groups. Bad entries are dropped, labels made unique;
        [all] always comes first. `legacy_links` ({label: link}, saved by the
        first group build) fills the default groups when nothing newer is saved."""
        groups = self._default_groups()
        if isinstance(saved, list):
            groups = groups[:1]
            for e in saved:
                if not isinstance(e, dict):
                    continue
                link = e.get("link") if isinstance(e.get("link"), str) else ""
                if e.get("short") == ALL_GROUP:
                    groups[0]["link"] = link.strip()
                    continue
                name = e.get("name") if isinstance(e.get("name"), str) else ""
                name = " ".join(name.split()) or "group"
                taken = [g["short"] for g in groups]
                short = clean_short(e.get("short")) if isinstance(e.get("short"), str) else ""
                label = unique_label(short, taken) if short else short_label(name, taken)
                groups.append({"name": name, "short": label, "link": link.strip(),
                               "auto": e.get("auto") is True})
        elif isinstance(legacy_links, dict):
            for g in groups:
                v = legacy_links.get(g["short"])
                if isinstance(v, str):
                    g["link"] = v.strip()
        self._groups = groups

    def add_group(self, name="new group"):
        """A new group at the end of the user's groups; returns its label."""
        name = " ".join((name or "").split()) or "new group"
        label = short_label(name, self.group_labels())
        self._groups.append({"name": name, "short": label, "link": "", "auto": True})
        self.groups_changed.emit()
        return label

    def rename_group(self, label, name=None, short=None):
        """Rename a user group. A new name re-derives the short name while it
        is automatic; a short name typed by hand (short="") goes back to auto.
        Returns the group's (possibly new) label."""
        g = self._find(label)
        if g is None or label == ALL_GROUP:
            return label
        if name is not None:
            g["name"] = " ".join(name.split()) or g["name"]
        taken = [x["short"] for x in self._groups if x is not g]
        if short is not None:
            short = clean_short(short)
            g["auto"] = not short
            g["short"] = unique_label(short, taken) if short else short_label(g["name"], taken)
        elif g["auto"]:
            g["short"] = short_label(g["name"], taken)
        if g["short"] != label:
            if self._playing_group == label:
                self._playing_group = g["short"]
            if self._group == label:
                self._group = g["short"]
                self._group_btn.setText(self._group)
            log.info("Video: group %s renamed to %s", label, g["short"])
        self.groups_changed.emit()
        return g["short"]

    def remove_group(self, label):
        g = self._find(label)
        if g is None or label == ALL_GROUP:
            return
        on_screen = label == self._group
        if on_screen:
            self._cycle_group(1)                 # moves off it first
            if self._group == label:             # nothing else available
                self.set_group(ALL_GROUP)
        self._groups.remove(g)
        if self._playing_group == label:
            self._playing_group = self._group
        log.info("Video: group %s removed", label)
        self.groups_changed.emit()

    def set_group_link(self, label, link):
        """Link (or unlink, with "") a group's playlist from the group list."""
        g = self._find(label)
        if g is None:
            return
        before = (self.group_folder(label), self.group_playlist_id(label))
        g["link"] = (link or "").strip()
        pid = self.group_playlist_id(label)
        if pid is not None:
            self._failed.discard(pid)           # a re-entered link gets another try
        if label == self._group and (self.group_folder(label), pid) != before:
            if not self.group_available(label):
                self._cycle_group(1)            # unlinked the group on screen
            else:
                self._load_group()
        elif pid is not None and pid not in self._fetched and self._started:
            self._fetch(pid)                    # count its videos for the list
        self.groups_changed.emit()

    def set_favourites(self, ids):
        ids = ids if isinstance(ids, list) else []
        self._favs = list(dict.fromkeys(v for v in ids if isinstance(v, str) and v))
        self._update_fav_btn()

    def set_group(self, label):
        """Switch to a group (from the group list, or a saved setting)."""
        if label not in self.group_labels() or not self.group_available(label):
            label = ALL_GROUP
        if label == self._group and self._playlist:
            return
        self._group = label
        self._group_btn.setText(label)
        log.info("Video: group %s", label)
        self._load_group()
        self.groups_changed.emit()

    def _cycle_group(self, step):
        labels = self.group_labels()
        i = labels.index(self._group) if self._group in labels else 0
        for k in range(1, len(labels) + 1):
            label = labels[(i + step * k) % len(labels)]
            if self.group_available(label):
                break
        self._show_filter_btn()
        self._hide_timer.start(1500)
        if label != self._group:
            self.set_group(label)

    def _load_group(self):
        """Play the current group: favourites at once, a playlist once fetched.
        The video on screen keeps playing while a playlist loads."""
        if not self._started:
            return
        if self._group == FAV_GROUP:
            ids = list(self._favs)
            random.shuffle(ids)
            self._use_playlist(ids)
            return
        ids = self._local_ids(self._group)      # read fresh: files added since show up
        if ids is not None:
            random.shuffle(ids)
            self._use_playlist(ids)
            return
        pid = self.group_playlist_id(self._group)
        if pid in self._fetched:
            ids = list(self._fetched[pid])
            random.shuffle(ids)
            self._use_playlist(ids)
        elif pid is not None:
            self._fetch(pid)

    def _fetch(self, pid):
        if pid in self._fetching:
            return
        self._fetching.add(pid)
        Thread(target=self._load_playlist, args=(pid,), daemon=True).start()
        self.groups_changed.emit()

    def toggle_favourite(self):
        vid = self.current_video_id()
        if not vid:
            return
        if vid in self._favs:
            # stays in a running [fav] shuffle until it wraps (removing it
            # from under the index would skip or repeat a video)
            self._favs.remove(vid)
        else:
            self._favs.append(vid)
        log.info("Video: %s %s favourites (%d)", vid,
                 "added to" if vid in self._favs else "removed from", len(self._favs))
        self._update_fav_btn()
        self._show_filter_btn()
        self._hide_timer.start(1500)
        self.groups_changed.emit()

    def _update_fav_btn(self):
        self._fav_btn.setText(FAV_ON if self.current_video_id() in self._favs else FAV_OFF)

    # ── Playlist loading ───────────────────────────────────────────────────────
    def _load_playlist(self, pid):
        try:
            ids = _fetch_playlist(pid)
        except Exception as e:
            log.warning("Video: playlist %s fetch FAILED: %s: %s", pid, type(e).__name__, str(e)[:200])
            ids = []
        self._sig_playlist_ready.emit(pid, ids)

    def _on_playlist_ready(self, pid, ids):
        self._fetching.discard(pid)
        if ids:
            self._fetched[pid] = list(ids)
            self._failed.discard(pid)
        else:
            self._failed.add(pid)
        self.groups_changed.emit()
        if self._group == FAV_GROUP or self.group_playlist_id(self._group) != pid:
            return                              # the user has moved on to another group
        if ids:
            self._use_playlist(ids)
        elif self._playlist:
            # the group's playlist failed: the button goes back to the group
            # whose videos are still playing (the group list says it failed)
            self._group = self._playing_group
            self._group_btn.setText(self._group)
            self.groups_changed.emit()
        elif self._group != ALL_GROUP:
            self.set_group(ALL_GROUP)           # nothing playing yet: fall back to [all]

    def _use_playlist(self, ids):
        # A remembered video (saved while [L] was on) plays first; the rest of
        # the shuffled playlist follows. Ignored if it isn't in this playlist.
        start = self._start_video_id
        self._start_video_id = None
        if start and start in ids:
            ids = [start] + [v for v in ids if v != start]
            log.info("Video: resuming remembered video %s (loop)", start)
        elif ids and not (is_local(ids[0]) or is_packed(ids[0])):
            # a mixed list ([fav]) starts with a clip on this PC when it has
            # one: a picture at once instead of ~5 s of resolving, while the
            # YouTube neighbours resolve behind it
            first = next((v for v in ids if is_local(v) or is_packed(v)), None)
            if first:
                ids = [first] + [v for v in ids if v != first]
        self._playlist = list(ids)
        self._playing_group = self._group
        self._index    = 0
        self._play_index(0)

    def set_start_video(self, video_id):
        """Play this video first when the playlist loads (used to restore a
        looped video across restarts)."""
        self._start_video_id = video_id

    def current_video_id(self):
        return self._playlist[self._index] if self._playlist else None

    # ── Playback flow ─────────────────────────────────────────────────────────
    def _ready(self, video_id):
        """It can start at once: on this PC, or its address is known."""
        return not self._is_bad(video_id) and (is_local(video_id) or is_packed(video_id) or video_id in self._prefetched)

    def _is_bad(self, video_id):
        return time.monotonic() < self._bad.get(video_id, 0)

    def _beside(self, step):
        """The nearest clip that way which is not known to fail (a press of < or >)."""
        n = len(self._playlist)
        return next((i for i in (self._index + step * k for k in range(1, n + 1)) if not self._is_bad(self._playlist[i % n])),
                    self._index + step)

    def _after(self):
        """The place to go on to when nobody chose a clip: the next one in
        this round that can start now. A YouTube clip takes seconds to be
        looked up; until then the last picture stood still, which looked like
        a hang. None ready before the round ends: simply the next good one."""
        ahead = range(self._index + 1, len(self._playlist))
        return next((i for i in ahead if self._ready(self._playlist[i])), self._beside(1))

    def _play_index(self, idx):
        if not self._playlist:
            return
        # Reshuffle when wrapping around so order is different each cycle
        # ([fav] re-reads the favourites: unmarked videos leave here)
        if idx >= len(self._playlist):
            if self._group == FAV_GROUP:
                if not self._favs:
                    self.set_group(ALL_GROUP)
                    return
                self._playlist = list(self._favs)
            else:
                self._playlist = self._local_ids(self._group) or self._playlist
            random.shuffle(self._playlist)
            self._playlist.sort(key=lambda v: (self._is_bad(v), not self._ready(v)))    # begin with one that can start now
            idx = 0
        self._retry_timer.stop()                # a wait after failures is over with whatever is chosen now
        self._index  = idx % len(self._playlist)
        video_id     = self._playlist[self._index]
        self.video_changed.emit()
        self._update_fav_btn()

        self._t_play_request = time.monotonic()
        self._t_due = None      # the watchdog waits for this clip's source (a resolve has its own retries)
        if is_local(video_id) or is_packed(video_id):   # on this PC: no resolving
            log.info("Video: play #%d %s (%s)", self._index, os.path.basename(video_id),
                     "pack" if is_packed(video_id) else "local file")
            if is_packed(video_id) or os.path.isfile(video_id):
                self._start_playback(video_id, QUrl.fromLocalFile(video_id).toString())
                self._prefetch_neighbours()      # [fav] can mix in YouTube videos
            else:
                self._on_stream_failed(video_id)     # moved or deleted since
            return
        log.info("Video: play #%d %s (%s; resolving=%d, cached=%d)",
                 self._index, video_id,
                 "cached" if video_id in self._prefetched
                 else ("already resolving" if video_id in self._resolving else "resolve"),
                 len(self._resolving), len(self._prefetched))

        if video_id in self._prefetched:
            self._resolving.discard(video_id)
            self._start_playback(video_id, self._prefetched.pop(video_id))
            # Prefetch both directions so [<] and [>] are instant
            self._prefetch_neighbours()
        elif video_id not in self._resolving:
            self._resolving.add(video_id)
            Thread(target=self._resolve, args=(video_id,), daemon=True).start()
            # Neighbours are prefetched once this resolve finishes (see
            # _on_stream_ready): three cold yt-dlp runs at once share CPU
            # and roughly double the time until the first picture.

    def _prefetch_neighbours(self):
        self._prefetch(self._index + 1)
        self._prefetch(self._index - 1)

    def _prefetch(self, idx):
        if not self._playlist:
            return
        nxt_id = self._playlist[idx % len(self._playlist)]
        if is_local(nxt_id) or is_packed(nxt_id):
            return
        if nxt_id not in self._prefetched and nxt_id not in self._resolving and not self._is_bad(nxt_id):
            self._resolving.add(nxt_id)
            Thread(target=self._resolve, args=(nxt_id,), daemon=True).start()

    def _resolve(self, video_id):
        url = _resolve_stream(video_id)
        self._resolving.discard(video_id)
        if url:
            self._sig_stream_ready.emit(video_id, url)
        else:
            self._sig_stream_failed.emit(video_id)

    def _on_stream_ready(self, video_id, url):
        current_id = self._playlist[self._index] if self._playlist else None
        if video_id == current_id:
            self._start_playback(video_id, url)
            self._prefetch_neighbours()
        else:
            # Cap cache at 4 — discard oldest entry if full
            if len(self._prefetched) >= 4:
                self._prefetched.pop(next(iter(self._prefetched)))
            self._prefetched[video_id] = url

    def _on_stream_failed(self, video_id):
        self._bad[video_id] = time.monotonic() + BAD_FOR
        current_id = self._playlist[self._index] if self._playlist else None
        if video_id == current_id:
            self._t_due = None                  # nothing is due during the wait: the watchdog must not cut it short
            # Skip immediately for a one-off bad video; once failures pile up
            # (no JS runtime, rate limit, offline) slow down to 2/5/15/30 s so
            # we stop hammering YouTube and give the condition time to clear.
            self._fail_streak += 1
            delay_s = (0, 0, 2, 5, 15)[min(self._fail_streak - 1, 4)] \
                      if self._fail_streak <= 5 else 30
            log.warning("Video: %d consecutive resolve failures, next attempt in %ds",
                        self._fail_streak, delay_s)
            if any(self._ready(v) for v in self._playlist):
                delay_s = 0                     # nothing of YouTube's is asked for: no need to wait
            # always by the timer: a list where every clip fails must not call itself without end
            self._retry_timer.start(delay_s * 1000)

    def _retry(self):
        if self._playlist:
            self._play_index(self._after())

    def _start_playback(self, video_id, url):
        # stopped before the switch: a new source set over one still playing
        # from a pack device blocked the GUI thread for good (off screen, 1 in
        # ~150 switches); stopped first, 120 quick switches never took > 125 ms.
        # Then the old source is let go and the new one set on the event
        # loop's next turn: a source set just as a YouTube stream had loaded
        # or buffered (the old wait for the load to end did exactly that) left
        # the player "playing" with no frame for good; stopping alone did not
        # help (Windows Media Foundation, off screen: 6 of 6 such switches
        # froze, 0 of 15 with the clearing turn). Switching mid-load needs no
        # wait: the backend lets go in ~0.2 s, where the wait held a clip on
        # this PC back for up to 3 s.
        self._player.stop()
        self._player.setSource(QUrl())
        old_dev = self._source_dev
        self._source_dev = None
        if old_dev is not None:
            # closed once the player reports the new source's status: closing
            # it while the backend was still loading from it (quick [>] [>]
            # presses) could block the GUI thread for good (TwistedPair)
            self._retired_devs.append(old_dev)
            self._retire_timer.start()
        self._next_source = (video_id, url)   # quick switches: only the last one is set
        self._source_timer.start()

    def _set_source(self):
        if self._next_source is None:
            return
        (video_id, url), self._next_source = self._next_source, None
        wait = (time.monotonic() - self._t_play_request) if self._t_play_request else -1.0
        self._t_source        = time.monotonic()
        self._first_frame_due = True
        log.info("Video: setSource %s (%.2fs after play request)", video_id, wait)
        if is_packed(video_id):
            # streamed out of the pack (video_pack.py): no plain video on disk
            dev = open_packed(video_id)
            if dev is None:
                log.warning("Video: %s is not in any bundled pack", video_id)
                self._on_stream_failed(video_id)
                return
            self._source_dev = dev
            self._player.setSourceDevice(dev, QUrl("video.mp4"))
        else:
            self._player.setSource(QUrl(url))
        self._t_due = self._t_source
        if self._wanted:                    # paused with the music: set_playing() starts it
            self._player.play()
        log.info("Video: setSource+play returned in %.0fms", self._since_source() * 1000)

    def enterEvent(self, event):
        self._hide_timer.stop()
        self._show_filter_btn()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hide_timer.start(1500)
        super().leaveEvent(event)

    # Overlay buttons: visible only while hovered (or briefly after a click),
    # coloured by the active theme. Visibility is live state, so callers (eggs)
    # never write these stylesheets directly — they set a theme instead.
    def overlay_buttons(self):
        return (self._filter_btn, self._beat_btn, self._loop_btn, self._group_btn, self._fav_btn, self._prev_btn,
                self._next_btn)

    def set_visible_part(self, x=0, y=0, w=None, h=None):
        """The part of the panel its host shows (it may cut the edges off):
        the buttons keep to its corners."""
        part = (max(0, int(x)), max(0, int(y)), min(PANEL_W, int(w or PANEL_W)), min(PANEL_H, int(h or PANEL_H)))
        if part != self._part:
            self._part = part
            self._place_buttons()

    def set_buttons(self, on):
        """The buttons over the picture (off: its host has words for them)."""
        self._with_buttons = bool(on)
        self._place_buttons()

    def _place_buttons(self):
        x, y, w, h = self._part
        right, low = x + w - 2, y + h - 18
        self._beat_btn.move(x + 2, y + 2)
        self._loop_btn.move(x + 2 + self._beat_btn.width() + 2, y + 2)
        self._filter_btn.move(right - self._filter_btn.width(), y + 2)
        self._group_btn.move(x + 2, low)
        self._fav_btn.move(right - self._fav_btn.width(), low)
        # a narrow or flat part has no room for all of them: the steps and the group stay longest
        on = self._with_buttons
        self._beat_btn.setVisible(on and w >= 200 and h >= 60)
        self._loop_btn.setVisible(on and w >= 200 and h >= 60)
        self._filter_btn.setVisible(on and h >= 60)
        self._fav_btn.setVisible(on and w >= 200)
        self._group_btn.setVisible(on and w >= 150)
        self._prev_btn.setVisible(on)
        self._next_btn.setVisible(on)
        left = x + 2 + (self._group_btn.width() if w >= 150 else 0)
        mid = (left + right - (self._fav_btn.width() if w >= 200 else 0)) // 2
        self._prev_btn.setGeometry(mid - self._step_w - 1, low, self._step_w, 16)
        self._next_btn.setGeometry(mid + 1, low, self._step_w, 16)

    def _overlay_style(self, visible):
        bg, fg, border, hover_fg, hover_border = self._btn_theme or (
            BG, TXT_MID, BORDER, TXT_BRIGHT, TXT_MID)
        if not visible:
            return f"""
            QPushButton {{
                background: transparent; color: transparent;
                border: 1px solid transparent;
                font-family: {FONT}; font-size: 9pt;
                padding: 0 5px;
            }}
        """
        return f"""
            QPushButton {{
                background: {bg}; color: {fg};
                border: 1px solid {border};
                font-family: {FONT}; font-size: 9pt;
                padding: 0 5px;
            }}
            QPushButton:hover {{
                color: {hover_fg}; border-color: {hover_border};
            }}
        """

    def _apply_overlay_style(self):
        style = self._overlay_style(self._btns_shown)
        for b in self.overlay_buttons():
            b.setStyleSheet(style)
        if self._hold_timer.isActive():
            # hover enter/leave while the filter button is held must not wipe the fill
            self._hold_paint(self._hold_frac)

    def _show_filter_btn(self):
        self._btns_shown = True
        self._apply_overlay_style()

    def _dim_filter_btn(self):
        self._btns_shown = False
        self._apply_overlay_style()

    def _filter_btn_mouse(self, event):
        self._hold_press(self._filter_btn, event, self._cycle_filter_prev)

    def _filter_btn_release(self, event):
        self._hold_release(self._filter_btn, event, self._cycle_filter)

    def _group_btn_mouse(self, event):
        self._hold_press(self._group_btn, event, lambda: self._cycle_group(-1))

    def _group_btn_release(self, event):
        self._hold_release(self._group_btn, event, lambda: self._cycle_group(1))

    # A held button (filter or group): right-click = previous, click = next,
    # hold = open its list. The click is handled on release so a completed
    # hold never also cycles.
    def _hold_press(self, btn, event, prev_fn):
        if event.button() == Qt.MouseButton.RightButton:
            prev_fn()
        elif event.button() == Qt.MouseButton.LeftButton:
            self._hold_btn = btn
            self._hold_fired = False
            self._hold_t0 = time.monotonic()
            self._hide_timer.stop()
            self._hold_timer.start()
            self._hold_paint(0.0)

    def _hold_release(self, btn, event, next_fn):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        held = self._hold_timer.isActive()
        self._hold_timer.stop()
        self._apply_overlay_style()
        if self._hold_fired or not held:
            return
        if btn.rect().contains(event.position().toPoint()):
            next_fn()
        else:
            self._hide_timer.start(1500)

    def _hold_tick(self):
        self._hide_timer.stop()                 # never auto-hide the buttons mid-hold
        group = self._hold_btn is self._group_btn
        frac = (time.monotonic() - self._hold_t0) * 1000.0 / (GROUP_HOLD_MS if group else FILTER_HOLD_MS)
        if frac >= 1.0:
            self._hold_timer.stop()
            self._hold_fired = True
            self._apply_overlay_style()
            (self.group_menu_requested if group else self.filter_menu_requested).emit()
            return
        self._hold_paint(frac)

    def _hold_paint(self, frac):
        """Fill the held button left-to-right while it is being held."""
        bg, fg, border, hover_fg, hover_border = self._btn_theme or (
            BG, TXT_MID, BORDER, TXT_BRIGHT, TXT_MID)
        self._hold_frac = frac
        # Both stops at the same precision with a clear gap: mixed precision
        # (".3f" vs ".4f") made them round to the same value for ~5% of
        # progress values, and a gradient with duplicate stops made the fill
        # jump back and forth while holding.
        f = max(0.0, min(0.994, frac))
        (self._hold_btn or self._filter_btn).setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {hover_border}, stop:{f:.4f} {hover_border},
                    stop:{f + 0.005:.4f} {bg}, stop:1 {bg});
                color: {hover_fg}; border: 1px solid {hover_fg};
                font-family: {FONT}; font-size: 9pt; padding: 0 5px;
            }}
        """)

    # ── filter cycle (user list) ──────────────────────────────────────────────
    def looping(self):
        """The ticked filters take turns: with the beat, or by the clock while the beat is off."""
        return self._filter_labels[self._filter_idx] == "[loop]"

    def set_looping(self, on):
        """Off: the filter that is on right now stays."""
        if on == self.looping() or on and "[loop]" not in self._filter_labels:
            return
        self._preview = None
        label = "[loop]" if on else self._loop_sub
        self._filter_idx = self._filter_labels.index(label) if label in self._filter_labels else 0
        self._update_filter_state()

    def step_filter(self, step):
        """The next of the ticked filters, or the one before, "no filter" among them; that ends the turns."""
        names = [l for l in self._filter_labels if l != "[loop]"]
        on = self._preview or (self._loop_sub if self.looping() else self.current_filter())
        at = names.index(on) if on in names else 0
        self._preview = None
        self._filter_idx = self._filter_labels.index(names[(at + step) % len(names)])
        self._update_filter_state()

    def filter_words(self):
        """What is on, in words (the desktop app's word for it)."""
        if self._preview is None and self.looping():
            return "taking turns"
        return FILTER_NAMES.get(self.shown_filter(), "no filter")

    @staticmethod
    def all_filter_words():
        return ["no filter", "taking turns", *FILTER_NAMES.values()]

    def set_filter_list(self, order=None, off=None, loop_enabled=True):
        """Apply the user's filter list. Unknown names are dropped, filters the
        list doesn't mention yet (new in this version) are appended enabled.
        Returns the sanitised (order, off, loop_enabled)."""
        order = [l for l in (order or []) if l in REAL_FILTERS]
        order = list(dict.fromkeys(order)) + [l for l in REAL_FILTERS if l not in order]
        off = {l for l in (off or []) if l in REAL_FILTERS}
        current = self._filter_labels[self._filter_idx] if self._filter_labels else "[F]"
        self._filter_order, self._filter_off, self._loop_enabled = order, off, bool(loop_enabled)
        enabled = [l for l in order if l not in off]
        self._filter_labels = ["[F]"] + enabled + (["[loop]"] if self._loop_enabled and enabled else [])
        if self._loop_sub not in enabled:
            self._loop_sub = enabled[0] if enabled else REAL_FILTERS[0]
        self._filter_idx = self._filter_labels.index(current) if current in self._filter_labels else 0
        self._filter_btn.setText(self.shown_filter())
        self._update_loop_timer()
        self.filter_changed.emit(self.shown_filter())
        return list(order), sorted(off), self._loop_enabled

    def filter_list_state(self):
        return list(self._filter_order), sorted(self._filter_off), self._loop_enabled

    def current_filter(self):
        """The cycle's current filter (what gets saved; ignores a preview)."""
        return self._filter_labels[self._filter_idx]

    def shown_filter(self):
        return self._preview or self.current_filter()

    def preview_filter(self, label):
        """Show a filter picked in the filter list. A ticked one simply becomes
        the current filter; an unticked one is shown until the list closes or
        the filter button is used."""
        if label in self._filter_labels and not self.looping():     # (looked at while they take turns: those go on after it)
            self._preview = None
            self._filter_idx = self._filter_labels.index(label)
        elif label in REAL_FILTERS:
            self._preview = label
        else:
            return
        self._update_filter_state()

    def end_preview(self):
        if self._preview is not None:
            self._preview = None
            self._update_filter_state()

    def _cycle_filter(self):
        self._preview = None
        self._filter_idx = (self._filter_idx + 1) % len(self._filter_labels)
        self._update_filter_state()

    def _cycle_filter_prev(self):
        self._preview = None
        self._filter_idx = (self._filter_idx - 1) % len(self._filter_labels)
        self._update_filter_state()

    def _update_filter_state(self):
        self._filter_btn.setText(self.shown_filter())
        self._update_loop_timer()
        self._show_filter_btn()
        self._hide_timer.start(1500)
        self.filter_changed.emit(self.shown_filter())

    def _in_loop_mode(self):
        return self._preview is None and self._filter_labels[self._filter_idx] == "[loop]"

    def _update_loop_timer(self):
        """[loop] advances on beats while [B] is on; the timer only runs as a
        fallback when [B] is off (no beat source) and [loop] is selected."""
        if self._in_loop_mode() and not self._beat_on:
            self._loop_timer.start()
        else:
            self._loop_timer.stop()

    def _advance_loop_filter(self):
        enabled = [l for l in self._filter_labels if l not in ("[F]", "[loop]")]
        if not enabled:
            return
        i = enabled.index(self._loop_sub) if self._loop_sub in enabled else -1
        self._loop_sub = enabled[(i + 1) % len(enabled)]

    def _loop_tick(self):
        self._advance_loop_filter()

    def _toggle_loop_video(self):
        self._loop_video = not self._loop_video
        self._loop_btn.setText("[L:on]" if self._loop_video else "[L]")
        self._show_filter_btn()
        self._hide_timer.start(1500)

    def _toggle_beat(self):
        self._beat_on = not self._beat_on
        self._beat_btn.setText("[B:on]" if self._beat_on else "[B]")
        self._update_loop_timer()
        if not self._beat_on:
            self._beat_fx.reset()
        self._show_filter_btn()
        self._hide_timer.start(1500)

    def on_beat(self, ev):
        """A beat event from beat_tracker (relayed by MainWindow): BeatFX picks
        the reaction from what kind of hit it is."""
        if not self._beat_on:
            return
        self._beat_fx.on_beat(ev)

        # [loop] mode: switch to the next real filter on every beat, and on
        # every roll tick: a filter switch is instant, so it can follow a roll
        # the pulse is too slow to show
        now = time.monotonic()
        if self._in_loop_mode() and now - self._loop_adv_t >= 0.04:   # beat + roll hit together: once
            self._loop_adv_t = now
            self._advance_loop_filter()

    def _on_video_frame(self, frame):
        if not frame.isValid():
            return
        t_frame = time.monotonic()
        self._t_frame = t_frame
        self._reloads = 0
        if self._first_frame_due:
            self._first_frame_due = False
            self._fail_streak = 0               # it shows: now it has worked
            log.info("Video: FIRST FRAME %dx%d at +%.2fs after setSource",
                     frame.width(), frame.height(), self._since_source())
        img = frame.toImage()
        if img.isNull():
            return
        img = img.convertToFormat(QImage.Format.Format_ARGB32)

        label = self.shown_filter()
        if label == "[loop]":                    # [loop] — use the sub-filter
            label = self._loop_sub

        # Scale down to panel size first — filters run on ~43K px not ~921K px.
        # Unfiltered video and the FULL_RES_FILTERS are instead rendered at the
        # window's on-screen scale (capped at the source resolution) so they
        # stay sharp when the window is enlarged. Other filters stay at base
        # size: their scanlines, mosaic blocks and ASCII cells are tuned in
        # base pixels.
        k = 1.0
        if label in FULL_RES_FILTERS and self._render_scale > 1.0:
            k = max(1.0, min(self._render_scale, img.width() / PANEL_W, img.height() / PANEL_H))
        # always a smooth scale: the fast one left jagged, shimmering edges in
        # every filtered frame (~1 ms at base size)
        img = img.scaled(
            round(PANEL_W * k), round(PANEL_H * k),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        # Beat pulse UNDER the filter: the video pulses, then the filter draws
        # it. Grid filters ([asc], [1bit], [gb], [dot]...) keep their
        # characters/dots locked in place and the beat shows through them,
        # instead of the finished text shimmering and colour-fringing.
        after = label in BEAT_AFTER_FILTER
        black = False
        if self._beat_on:
            img = self._beat_fx.frame(img)          # time tricks pick the frame to show
            black = self._beat_fx.flicker()
            if not after and not black:
                img = self._beat_fx.render(img, k)  # this beat's look

        # a roll flicker is black whatever the filter: the filter is skipped,
        # so it can't redraw the black or keep it in its frame history
        if black:
            img = QImage(img.width(), img.height(), QImage.Format.Format_ARGB32)
            img.fill(QColor(0, 0, 0))
        else:
            fn = self._filter_funcs.get(label)
            if fn is not None:
                img = fn(img)
            if self._beat_on and after:
                img = self._beat_fx.render(img, k)

        # 313 inversion last. The pulse's contrast pop and RGB split are
        # symmetric, and its dark vignette turns light here, so the pulse
        # still looks the same in normal and inverted mode.
        if self._inverted:
            img = img.copy()             # may wrap a temporary numpy buffer
            img.invertPixels()
        self._render.set_frame(img, k)   # drawn at PANEL_W x PANEL_H logical

        self._frame_times.append((time.monotonic() - t_frame) * 1000)
        if len(self._frame_times) >= 300:
            ft = self._frame_times
            log.info("Video: frame handler filter=%s avg %.1fms max %.1fms over %d frames",
                     self._filter_labels[self._filter_idx], sum(ft) / len(ft), max(ft), len(ft))
            self._frame_times = []


    def _img_to_arr(self, img):
        """Return a writable (h, stride_w, 4) uint8 numpy array from a Format_ARGB32 QImage."""
        ptr = img.bits()
        return np.frombuffer(ptr, dtype=np.uint8).reshape(
            (img.height(), img.bytesPerLine() // 4, 4)
        ).copy()

    def _arr_to_img(self, arr, img):
        """Wrap a numpy array back into a QImage with the same dimensions/stride as img."""
        return QImage(arr.tobytes(), img.width(), img.height(),
                      img.bytesPerLine(), QImage.Format.Format_ARGB32)

    def _filter_bw(self, img):
        arr = self._img_to_arr(img)
        w   = img.width()
        b = arr[:, :w, 0].astype(np.uint16)
        g = arr[:, :w, 1].astype(np.uint16)
        r = arr[:, :w, 2].astype(np.uint16)
        gray = ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)
        arr[:, :w, 0] = gray
        arr[:, :w, 1] = gray
        arr[:, :w, 2] = gray
        return self._arr_to_img(arr, img)

    def _filter_mosaic(self, img):
        self._mosaic_t += 1
        arr = self._img_to_arr(img)
        w, h = img.width(), img.height()
        B = 6

        # Steady drift — grid scrolls right 1px every 2 frames, down 1px every 3 frames
        ox = (self._mosaic_t // 2) % B
        oy = (self._mosaic_t // 3) % B

        # Work on the offset region so blocks always fill edge-to-edge
        src = arr[:, :w, :]
        x0, y0   = ox, oy
        cw = ((w - x0) // B) * B
        ch = ((h - y0) // B) * B

        region = src[y0:y0+ch, x0:x0+cw, :]
        block  = region.reshape(ch // B, B, cw // B, B, 4)
        means  = block.mean(axis=(1, 3), keepdims=True).astype(np.uint8)
        block[:] = means
        src[y0:y0+ch, x0:x0+cw, :] = block.reshape(ch, cw, 4)

        # Fill edge strips (top, left, bottom, right) from nearest mosaic block
        if y0 > 0:
            src[:y0, :, :] = src[y0:y0+1, :, :]
        if x0 > 0:
            src[:, :x0, :] = src[:, x0:x0+1, :]
        if y0 + ch < h:
            src[y0+ch:, :, :] = src[y0+ch-1:y0+ch, :, :]
        if x0 + cw < w:
            src[:, x0+cw:, :] = src[:, x0+cw-1:x0+cw, :]

        return self._arr_to_img(arr, img)

    def _filter_ascii(self, img):
        RAMP = ' .,:;i1tfLCG08@#'
        fm   = QFontMetrics(self._ascii_filter_font)
        cw   = max(1, fm.averageCharWidth())
        ch   = max(1, fm.height())
        iw   = img.width()
        ih   = img.height()
        cols = max(1, iw // cw)
        rows = max(1, ih // ch)

        arr = self._img_to_arr(img)
        scw = max(1, iw // cols)
        sch = max(1, ih // rows)

        b    = arr[:, :iw, 0].astype(np.uint16)
        g    = arr[:, :iw, 1].astype(np.uint16)
        r    = arr[:, :iw, 2].astype(np.uint16)
        gray = ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)

        gray_crop = gray[:rows * sch, :cols * scw]
        cell_avg  = gray_crop.reshape(rows, sch, cols, scw).mean(axis=(1, 3)).astype(np.int32)

        n        = len(RAMP)
        char_idx = (cell_avg * n / 256.0).astype(np.int32).clip(0, n - 1)

        lines = [''.join(RAMP[char_idx[row, col]] for col in range(cols))
                 for row in range(rows)]

        out     = QImage(iw, ih, QImage.Format.Format_ARGB32)
        out.fill(QColor(0, 0, 0))
        painter = QPainter(out)
        painter.setFont(self._ascii_filter_font)
        painter.setPen(self._ascii_color)
        for row_idx, line in enumerate(lines):
            painter.drawText(0, row_idx * ch + fm.ascent(), line)
        painter.end()
        return out

    def _filter_pixelsort(self, img):
        """Pixelsort: sort only bright pixel runs in each column, dark pixels stay put."""
        arr = self._img_to_arr(img)
        w   = img.width()
        a   = arr[:, :w, :]

        luma = ((a[:, :, 2].astype(np.uint16) * 77 +
                 a[:, :, 1].astype(np.uint16) * 150 +
                 a[:, :, 0].astype(np.uint16) * 29) >> 8).astype(np.uint8)  # (h, w)

        # For each column, find rows where luma exceeds threshold and sort only those.
        # Dark pixels are left in their original positions — this creates the classic
        # "bright streaks against intact dark areas" glitch-art look.
        THRESH = 80
        for col in range(w):
            col_luma = luma[:, col]
            idx = np.where(col_luma > THRESH)[0]
            if len(idx) > 1:
                sorted_idx = idx[np.argsort(col_luma[idx], kind='stable')]
                a[idx, col, :] = a[sorted_idx, col, :]

        return self._arr_to_img(arr, img)

    def set_button_theme(self, bg, fg, border, hover_fg, hover_border=None):
        """Easter-egg colours for the overlay buttons. Only the colours change;
        the buttons still appear only while the panel is hovered."""
        self._btn_theme = (bg, fg, border, hover_fg, hover_border or hover_fg)
        self._apply_overlay_style()

    def reset_button_theme(self):
        """Back to the default colours, hidden until hovered."""
        self._btn_theme = None
        self._dim_filter_btn()

    def _close_retired(self):
        for dev in self._retired_devs:
            try:
                dev.close()
            except RuntimeError:
                pass
        self._retired_devs = []

    def _on_media_status(self, status):
        log.info("Video: media status %s at +%.2fs", status.name, self._since_source())
        loading = status == QMediaPlayer.MediaStatus.LoadingMedia
        if not loading and status != QMediaPlayer.MediaStatus.NoMedia and self._retired_devs:
            self._close_retired()
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._loop_video:
                self._player.setPosition(0)
                if self._wanted:            # a pause that came with the clip's end stays a pause
                    self._player.play()
            else:
                # from inside the backend's own status callback a new source
                # was ignored (the video stayed on its last frame until the
                # player was stopped and started by hand): the next clip
                # starts once this callback has returned
                QTimer.singleShot(0, self._retry)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            QTimer.singleShot(0, lambda v=self.current_video_id(): v and self._on_stream_failed(v))


# ── VideoPlayerWindow — standalone wrapper ────────────────────────────────────
class VideoPlayerWindow(QWidget):
    """
    Frameless window wrapping VideoPanel for standalone testing.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("amv player")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.Window |
            Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFixedSize(PANEL_W + 2, PANEL_H + _BAR_H + 2)
        self.setStyleSheet(f"background: {BG}; border: 1px solid {BORDER};")

        self._drag_pos = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)

        # ── Minimal bar: [<] [>]  status  [x] ─────────────────────
        bar = QWidget()
        bar.setFixedHeight(_BAR_H)
        bar.setStyleSheet(f"background: {BG}; border-bottom: 1px solid {BORDER};")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(4, 0, 4, 0)
        bl.setSpacing(4)

        prev_btn = _btn("[<]")
        next_btn = _btn("[>]")
        bl.addWidget(prev_btn)
        bl.addWidget(next_btn)

        self._status = QLabel("loading...")
        self._status.setFont(_f(9))
        self._status.setStyleSheet(f"color: {TXT_META}; border: none;")
        bl.addWidget(self._status)
        bl.addStretch()

        close_btn = _btn("[x]")
        close_btn.clicked.connect(self.close)
        bl.addWidget(close_btn)

        layout.addWidget(bar)

        # ── Video panel ────────────────────────────────────────────
        self.panel = VideoPanel()
        self.panel._sig_playlist_ready.connect(self._on_panel_ready)
        layout.addWidget(self.panel)

        prev_btn.clicked.connect(self.panel.go_prev)
        next_btn.clicked.connect(self.panel.go_next)

        bar.mousePressEvent   = self._drag_start
        bar.mouseMoveEvent    = self._drag_move
        bar.mouseReleaseEvent = self._drag_end

        self.panel.start()

    def _on_panel_ready(self, *_args):
        self._status.setText("playing")

    def closeEvent(self, event):
        self.panel.cleanup()
        event.accept()

    def _drag_start(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )

    def _drag_move(self, event):
        if self._drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def _drag_end(self, _event):
        self._drag_pos = None


# ── Standalone entry point ────────────────────────────────────────────────────
if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = VideoPlayerWindow()
    w.show()
    sys.exit(app.exec())
