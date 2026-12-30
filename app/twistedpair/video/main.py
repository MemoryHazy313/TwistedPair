"""`twistedpair video`: the video panel in a window of its own (the
desktop app shows the same video where the cover is; this is for a second
screen or for running it without the app). Its own process: a crash never
takes the app down. It follows the daemon through the push stream: the
video pauses with the music, the Bad Apple egg plays on that song, and the
sound it reacts to is the audio shell's alone (see controller.py).
"""

import logging
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import config
from ..launch import APP_ID, ICON_FILE
from ..gui.client import DaemonClient
from .controller import VideoController
from .video_player import BG, BORDER, PANEL_H, PANEL_W, TXT_META, _btn, _f

log = logging.getLogger(__name__)
TITLE = "TwistedPair video"
BAR_H = 21


class VideoWindow(QWidget):
    def __init__(self, cfg: dict):
        super().__init__(None, Qt.WindowType.Window)
        self.cfg = cfg
        self.setWindowTitle(TITLE)
        self.setStyleSheet(f"background: {BG};")
        if ICON_FILE.exists():
            self.setWindowIcon(QIcon(str(ICON_FILE)))
        self.video = VideoController(cfg, self)
        self.video.panel.filter_menu_requested.connect(lambda: self.video.show_filters(self))
        self.video.panel.group_menu_requested.connect(lambda: self.video.show_groups(self))
        self.video.panel._sig_playlist_ready.connect(lambda *_: self.status.setText("playing"))

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        bar = QWidget()
        bar.setFixedHeight(BAR_H)
        bar.setStyleSheet(f"background: {BG}; border-bottom: 1px solid {BORDER};")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(4, 0, 4, 0)
        bl.setSpacing(4)
        prev_btn, next_btn = _btn("[<]"), _btn("[>]")
        prev_btn.clicked.connect(self.video.panel.go_prev)
        next_btn.clicked.connect(self.video.panel.go_next)
        bl.addWidget(prev_btn)
        bl.addWidget(next_btn)
        self.status = QLabel("loading...")
        self.status.setFont(_f(9))
        self.status.setStyleSheet(f"color: {TXT_META}; border: none;")
        bl.addWidget(self.status)
        bl.addStretch()
        top_btn = _btn("[top]")
        top_btn.clicked.connect(self.toggle_on_top)
        bl.addWidget(top_btn)
        close_btn = _btn("[x]")
        close_btn.clicked.connect(self.close)
        bl.addWidget(close_btn)
        column.addWidget(bar)
        column.addWidget(self.video.host, 1)

        self.client = DaemonClient(int(cfg["port"]), self)
        self.client.state.connect(self.video.on_state)
        self.client.start()
        self.restore_window()

    @property
    def panel(self):
        return self.video.panel

    def restore_window(self) -> None:
        w = self.video.vcfg.get("window") or {}
        if all(isinstance(w.get(k), int) for k in ("x", "y", "w", "h")):
            self.setGeometry(w["x"], w["y"], max(200, w["w"]), max(120, w["h"]))
        else:
            self.resize(PANEL_W * 2, PANEL_H * 2 + BAR_H)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self.video.vcfg.get("on_top", True))

    def window_settings(self) -> dict:
        g = self.geometry()
        return {"window": {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height()},
                "on_top": bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)}

    def toggle_on_top(self) -> None:
        on = not bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
        self.show()
        self.video.vcfg.update(self.window_settings())
        self.video.save_later()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.video.set_on(True)
        self.video.host.refit()
        from ..gui.frame import paint_frame
        paint_frame(self, BG, TXT_META, BORDER)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.video.vcfg.update(self.window_settings())
        self.video.save_later()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self.video.vcfg.update(self.window_settings())
        self.video.save_later()

    def closeEvent(self, event) -> None:
        self.video.vcfg.update(self.window_settings())
        self.video.shutdown()
        self.client.stop()
        super().closeEvent(event)


def main(argv=None) -> int:
    config.APP_DIR.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(config.APP_DIR / "video.log", encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)
    sys.excepthook = lambda t, v, tb: log.error("unhandled", exc_info=(t, v, tb))
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID + ".Video")
        except (AttributeError, OSError):
            pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("TwistedPair video")
    if ICON_FILE.exists():
        app.setWindowIcon(QIcon(str(ICON_FILE)))
    window = VideoWindow(config.load())
    window.show()
    return app.exec()
