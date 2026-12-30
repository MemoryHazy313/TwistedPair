"""The tray icon on Linux: a small process of its own (trayicon.py, with Qt), so
the background player itself needs no Qt. Notifications go through notify-send."""

import html
import logging
import os
import shutil
import subprocess

from . import launch
from .launch import ICON_FILE

log = logging.getLogger(__name__)


class Tray:
    def __init__(self, daemon):
        self.daemon = daemon
        self.proc = None
        self.said = "0"             # the last notification's number: the next one takes its place

    def start(self) -> None:
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            log.info("no desktop here: no tray icon")
            return
        try:
            self.proc = launch._start("tray")
        except OSError as e:
            log.warning("no tray icon: %s", e)

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()

    def show_notification(self, title: str, text: str) -> None:
        exe = shutil.which("notify-send")
        if exe is None:
            return
        try:                        # "--": a song may be called --help; the text is read as markup
            r = subprocess.run([exe, "--app-name=TwistedPair", f"--icon={ICON_FILE}", "--print-id", f"--replace-id={self.said}",
                                "--", title or " ", html.escape(text, quote=False)], capture_output=True, text=True, timeout=5)
            self.said = r.stdout.strip() if r.stdout.strip().isdigit() else self.said
        except (OSError, subprocess.TimeoutExpired) as e:
            log.debug("notification: %s", e)
