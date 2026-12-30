"""The video panel's engine, shared by the desktop app (the video where the
cover is) and the standalone window (`twistedpair video`): the panel in
its scaling host, the sound of the audio shell through the beat tracker,
the settings under config "video", the daemon's state (pause with the
music, the Bad Apple egg), the filter and group lists, and every frame as
a signal for the places that show a picture of the video (the bar's small
cover, the lyrics window).
"""

import logging
import os

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter, QTransform
from PySide6.QtWidgets import QFrame, QGraphicsScene, QGraphicsView

from .. import audiosession, config
from . import lists
from .audio_capture import AudioCapture
from .video_player import BG, PANEL_H, PANEL_W, VideoPanel

log = logging.getLogger(__name__)


class ScaledHost(QGraphicsView):
    """Hosts the base-size panel and scales it to fill the view : the host can be any size, the panel keeps its pixels."""

    FILL_MAX = 2.6

    def __init__(self, content, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._content = content
        self._base = (max(1, content.width()), max(1, content.height()))
        self._proxy = self._scene.addWidget(content)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setRenderHints(QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setOptimizationFlag(QGraphicsView.OptimizationFlag.DontSavePainterState, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet(f"QGraphicsView {{ background: {BG}; border: none; }}")
        self._scene.setSceneRect(0, 0, *self._base)
        self.setMinimumSize(1, 1)
        self.fill = False               # the mini-player: no bands, up to FILL_MAX of the picture cut off instead
        self.fit_width = False          # beside the lyrics: the height follows the width (16:9, no bands)

    def set_fit_width(self, on: bool) -> None:
        """On: the layout gives the host the height its width asks for
        (heightForWidth), so the picture fills it with no bands."""
        self.fit_width = on
        sp = self.sizePolicy()
        sp.setHeightForWidth(on)
        self.setSizePolicy(sp)
        if on:
            self.setMinimumHeight(1)
            self.setMaximumHeight(16777215)
        self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        return self.fit_width

    def heightForWidth(self, w: int) -> int:
        bw, bh = self._base
        return max(1, round(w * bh / bw))

    def scale_factor(self) -> float:
        return self.transform().m11()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.refit()

    def refit(self) -> None:
        bw, bh = self._base
        vw, vh = self.viewport().width(), self.viewport().height()
        sc = min(vw / bw, vh / bh) if vw > 0 and vh > 0 else 1.0
        if self.fill and vw > 0 and vh > 0:
            sc = min(max(vw / bw, vh / bh), sc * self.FILL_MAX)
        w, h = min(bw, vw / sc), min(bh, vh / sc)
        self._content.set_visible_part((bw - w) / 2, (bh - h) / 2, w, h)
        self.setTransform(QTransform.fromScale(sc, sc))
        self.centerOn(bw / 2, bh / 2)           # cut off evenly, not at one side
        self._content.set_render_scale(sc * (self.devicePixelRatioF() or 1.0))
        self.viewport().update()


class VideoController(QObject):
    frame = Signal(QImage)              # every frame the panel shows, filtered and beaten, at base size
    playing_changed = Signal(bool)      # the panel started or stopped (the word in the bar follows)
    beat_relay = Signal(dict)           # beat events, moved from the capture thread onto Qt's

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.vcfg = dict(cfg.get("video") or {})
        self.on = False
        self.seen = True                    # False: nobody can see the picture (set_seen)
        self.paused = None                  # unknown until the first state
        self.bad_apple_on = False
        self.filter_dialog = None
        self.group_dialog = None
        self.unsaved = False                # vcfg is not in the settings file yet
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(500)
        self.save_timer.timeout.connect(self.save_now)

        self.panel = VideoPanel()
        self.host = ScaledHost(self.panel)
        self.panel.groups_changed.connect(self.save_later)
        self.panel.filter_changed.connect(lambda _l: self.save_later())
        render = self.panel._render
        original = render.set_frame

        def set_frame(img, k=1.0):          # the picture goes where the cover was, too
            original(img, k)
            self.frame.emit(img)

        render.set_frame = set_frame
        self.restore_settings()

        self.beat_relay.connect(self.panel.on_beat)
        self.audio = AudioCapture()
        self.audio.on_beat = self.beat_relay.emit
        self.audio.on_error = lambda msg: log.warning("audio: %s", msg)

    # ---------- on and off ----------

    def set_on(self, on: bool) -> None:
        """On: the videos play (and the sound is listened to while the music
        plays). Off: the player and the capture stop; the host stays, hidden."""
        if on == self.on:
            return
        self.on = on
        if on:
            self.seen = True
            self.panel.start()
            self.panel.set_playing(not self.paused if self.paused is not None else True)
            if self.paused is False:
                self.start_listening()
        else:
            self.panel.set_playing(False)
            self.audio.stop()
        self.playing_changed.emit(on)

    def set_seen(self, seen: bool) -> None:
        """The window is minimised, or the visuals cover it: the clip and the listening rest until it is back."""
        if seen == self.seen:
            return
        self.seen = seen
        if self.on:
            goes = seen and self.paused is False
            self.panel.set_playing(goes if self.paused is not None else seen)
            self.start_listening() if goes else self.audio.stop()

    def start_listening(self) -> None:
        """The capture, and a moment later its row in Windows' volume mixer
        named after the app (the listening opens a session under python)."""
        self.audio.start()
        QTimer.singleShot(1500, lambda: audiosession.label_sessions({os.getpid()}, "TwistedPair video",
                                                                      audiosession.ICON_FILE))

    def shutdown(self) -> None:
        self.save_timer.stop()
        self.save_now()
        self.audio.stop()
        for d in (self.filter_dialog, self.group_dialog):
            if d is not None:
                d.close()
        self.panel.cleanup()

    # ---------- settings ----------

    def restore_settings(self) -> None:
        st = self.vcfg
        vp = self.panel
        vp.set_filter_list(st.get("filter_order"), st.get("filter_off"))
        saved = st.get("video_filter")
        if isinstance(saved, str):
            vp.preview_filter(saved)
            vp.end_preview()
        if st.get("video_beat", True) and not vp._beat_on:
            vp._toggle_beat()
        if st.get("video_loop") is True and not vp._loop_video:
            vp._toggle_loop_video()
            if isinstance(st.get("video_id"), str):
                vp.set_start_video(st["video_id"])
        vp.set_groups(st.get("video_groups"))
        vp.set_favourites(st.get("video_favs"))
        vp.set_group(st.get("video_group") or "[all]")

    def collect_settings(self) -> dict:
        vp = self.panel
        out = dict(self.vcfg)
        out.update({
            "video_filter": vp.current_filter(),
            "filter_order": vp.filter_list_state()[0],
            "filter_off": vp.filter_list_state()[1],
            "video_beat": vp._beat_on,
            "video_loop": vp._loop_video,
            "video_id": vp.current_video_id() or self.vcfg.get("video_id"),
            "video_group": vp.current_group(),
            "video_groups": vp.groups_state(),
            "video_favs": vp.favourites(),
        })
        return out

    def save_later(self) -> None:
        self.save_timer.start()

    def save_now(self, **extra) -> None:
        try:
            self.vcfg = self.collect_settings()
            self.vcfg.update(extra)
            config.update(video=self.vcfg)
            self.unsaved = False
        except config.Locked:               # the player holds the settings: in a moment, or with the window's last ones
            self.unsaved = True
            self.save_timer.start()
        except Exception as e:              # noqa: BLE001
            log.warning("could not save the video settings: %s", e)

    # ---------- the lists ----------

    def show_filters(self, parent, accent: str = lists.ACCENT, k: float = 1.0) -> None:
        if self.filter_dialog is not None:
            self.filter_dialog.raise_()
            self.filter_dialog.activateWindow()
            return
        self.filter_dialog = lists.show_filter_list(parent, self.panel, self.save_later, accent, k)
        self.filter_dialog.finished.connect(lambda _r: setattr(self, "filter_dialog", None))

    def show_groups(self, parent, accent: str = lists.ACCENT, k: float = 1.0) -> None:
        if self.group_dialog is not None:
            self.group_dialog.raise_()
            self.group_dialog.activateWindow()
            return
        self.group_dialog = lists.show_group_list(parent, self.panel, self.save_later, accent, k)
        self.group_dialog.finished.connect(lambda _r: setattr(self, "group_dialog", None))

    # ---------- the daemon ----------

    @staticmethod
    def shell_pid(st) -> int:
        """The audio shell's process: from the state when the daemon says, else
        found by its browser profile."""
        pid = (st or {}).get("shell_pid")
        if not pid:
            try:
                from .. import shell
                pid = shell.profile_owner_pid(config.SHELL_PROFILE_DIR)
            except Exception:               # noqa: BLE001
                pid = 0
        return int(pid or 0)

    def on_state(self, st) -> None:
        now = (st or {}).get("now") or {}
        paused = not now.get("uri") or bool(now.get("paused"))
        pid = self.shell_pid(st) if not paused else self.audio.target_pid
        if pid and pid != self.audio.target_pid:
            self.audio.target_pid = pid         # the shell was restarted: capture the new one
            if self.audio.is_running:
                self.audio.stop()
                self.start_listening()
        if paused != self.paused:
            self.paused = paused
            log.info("Video: the music %s%s", "paused" if paused else "plays", "" if self.on else " (video off)")
            if self.on and self.seen:
                self.panel.set_playing(not paused)
                if paused:
                    self.audio.stop()
                else:
                    self.start_listening()
        title = (now.get("name") or "").lower()
        if "bad apple" in title and not self.bad_apple_on and self.on:
            pos = now.get("position") or 0
            self.panel.start_bad_apple(int(max(0, pos / 1000 - 3.5) * 41.67))
            self.bad_apple_on = True
        elif ("bad apple" not in title or not self.on) and self.bad_apple_on:
            self.panel.stop_bad_apple()
            self.bad_apple_on = False


def video_missing() -> list:
    """The video extras that are not installed (app/requirements-video.lock)."""
    import importlib.util
    return [name for name, mod in (("numpy", "numpy"), ("PyAudioWPatch", "pyaudiowpatch"), ("yt-dlp", "yt_dlp"),
                                   ("PySide6-Addons", "PySide6.QtMultimedia"))
            if importlib.util.find_spec(mod) is None]


__all__ = ["VideoController", "ScaledHost", "video_missing", "PANEL_W", "PANEL_H"]
