"""Covers for the pages and the bar: fetched through the background player
(which keeps them on disk), decoded off the main thread, the last ones kept
in memory, so going back to a page or on to the next song shows its cover
in the same frame."""

import logging
from collections import OrderedDict
from urllib.parse import quote

from PySide6.QtCore import QObject
from PySide6.QtGui import QImage, QPixmap

from ..client import get_bytes

log = logging.getLogger(__name__)

KEEP = 120


class Covers(QObject):
    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.client = client
        self.kept = OrderedDict()       # url -> QPixmap, the latest used at the end
        self.asked = {}                 # url -> [callbacks waiting]

    def have(self, url: str):
        """The cover if it is in memory, else None."""
        pix = self.kept.get(url)
        if pix is not None:
            self.kept.move_to_end(url)
        return pix

    def get(self, url: str, callback) -> None:
        """callback(url, pixmap or None): at once when it is in memory."""
        if not url:
            callback(url, None)
            return
        pix = self.have(url)
        if pix is not None:
            callback(url, pix)
            return
        waiting = self.asked.setdefault(url, [])
        waiting.append(callback)
        if len(waiting) == 1:
            self.client.fetch_job(lambda: self.load(url), lambda image, error: self.arrived(url, image, error))

    def load(self, url: str) -> QImage:
        """On a worker thread: the bytes, decoded (a QImage may be made there)."""
        image = QImage.fromData(get_bytes(self.client.port, f"/api/cover?url={quote(url, safe='')}", timeout=20))
        if image.isNull():
            raise ValueError("not a picture")
        return image

    def arrived(self, url: str, image, error) -> None:
        pix = None
        if error is None and image is not None:
            pix = QPixmap.fromImage(image)
            self.kept[url] = pix
            while len(self.kept) > KEEP:
                self.kept.popitem(last=False)
        elif error is not None:
            log.info("cover: %s", error)
        for callback in self.asked.pop(url, []):
            try:
                callback(url, pix)
            except RuntimeError:            # the page that asked is closed
                pass

    def get_all(self, urls: list, callback) -> None:
        """callback([pixmaps]) once all of these are here (or have failed)."""
        found, left = {}, set(urls)
        if not left:
            callback([])
            return

        def one(url, pix):
            found[url] = pix
            left.discard(url)
            if not left:
                callback([found[u] for u in urls if found.get(u) is not None])
        for url in list(urls):
            self.get(url, one)
