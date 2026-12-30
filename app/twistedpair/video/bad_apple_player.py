"""
bad_apple_player.py — Frameless ASCII art player for the Bad Apple easter egg.

Loaded when that song plays. The frames come from bad_apple.gz, which is not part
of this repository (without it nothing happens). Plays at 41.67 fps (24ms/frame), loops.
"""

import gzip
import os
import logging

from PySide6.QtWidgets import QWidget, QLabel, QVBoxLayout
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont, QFontMetrics

log = logging.getLogger(__name__)

PIXEL_SIZE = 8   # font pixel height — resize window is based on font metrics
FRAME_MS   = 24  # ~41.67 fps, matching the source video

_frames_cache = None


def _asset_path():
    """bad_apple.gz in the app's data folder (without it
    the egg stays off)."""
    from .. import config
    return str(config.APP_DIR / "video" / "bad_apple.gz")


def _load_frames():
    global _frames_cache
    if _frames_cache is not None:
        return _frames_cache
    path = _asset_path()
    if not os.path.exists(path):
        log.warning("bad_apple.gz not found — Bad Apple easter egg unavailable")
        _frames_cache = []
        return _frames_cache
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = f.read()
        _frames_cache = data.split("\x00")
        log.info(f"Bad Apple: loaded {len(_frames_cache)} frames from bad_apple.gz")
    except Exception as e:
        log.error(f"Bad Apple: failed to load frames: {e}")
        _frames_cache = []
    return _frames_cache


class BadApplePlayer(QWidget):
    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool,
        )
        self.setStyleSheet("background: #000000;")

        self._label = QLabel(self)
        font = QFont("Consolas")
        font.setPixelSize(PIXEL_SIZE)
        self._label.setFont(font)
        self._label.setStyleSheet("color: #ffffff; background: #000000;")
        self._label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._label.setTextFormat(Qt.TextFormat.PlainText)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(0)
        layout.addWidget(self._label)

        self._frames = []
        self._idx    = 0
        self._timer  = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._next_frame)

    def start(self):
        if self._timer.isActive():
            return   # already playing
        self._frames = _load_frames()
        if not self._frames:
            return
        self._idx = 0
        self._size_to_content()
        self._label.setText(self._frames[0])
        self.show()
        self._timer.start()

    def stop(self):
        self._timer.stop()
        self.hide()

    def _size_to_content(self):
        fm = QFontMetrics(self._label.font())
        # Use a frame with actual content to measure real line widths
        sample = next((f for f in self._frames if f.strip()), self._frames[0])
        lines  = sample.split("\n")
        w = max((fm.horizontalAdvance(line) for line in lines), default=200) + 8
        h = fm.height() * len(lines) + 8
        self.resize(w, h)
        # Center on the screen the parent window is on
        screen = (self.parent().screen() if self.parent() else None) or self.screen()
        if screen:
            sg = screen.geometry()
            self.move(sg.center().x() - w // 2, sg.center().y() - h // 2)

    def _next_frame(self):
        if not self._frames:
            return
        self._label.setText(self._frames[self._idx])
        self._idx = (self._idx + 1) % len(self._frames)
