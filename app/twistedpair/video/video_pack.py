"""
video_pack.py — video packs

A pack is one file holding several compressed videos, scrambled so it is not a
playable .mp4 and no video player opens it (the way games keep their cutscenes).
A video is streamed straight out of the pack through a QIODevice; no plain
video is ever written to disk. This keeps casual copying out, nothing more: the
app has to unscramble its own packs, so a determined programmer could too.

Packs are read from the "packs" folder (NAME.sspk). The tool that builds them is
not part of this repository. A group plays a pack when its link is "pack:NAME"; a video in it has the
id "pack:NAME/VIDEO" (stable across rebuilds, so favourites survive).

Layout:  b"SSPK" | version (1 byte) | 3 reserved | index length (uint32 LE) |
         index (JSON, scrambled) | the videos (scrambled), at absolute offsets.
Every byte at file position p is XORed with KEY[p % len(KEY)].

A virus scanner cannot look inside a pack, and a pack file can come from
anywhere, so a pack is checked before anything in it
reaches the media decoder: every
entry must lie inside the file, after the index, and a video must start as
an MP4 does (an "ftyp" box). Anything else is refused, not played.
"""

import hashlib
import json
import logging
import os
import struct

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QIODevice

log = logging.getLogger(__name__)

MAGIC = b"SSPK"
VERSION = 1
EXT = ".sspk"
_HEADER = 12

# The scramble key: fixed, so packs built anywhere play everywhere (changing the text would break them).
KEY = np.frombuffer(b"".join(hashlib.sha256(b"songsync video pack %d" % i).digest()
                             for i in range(128)), np.uint8)          # 4096 bytes


def scramble(data, pos):
    """XOR `data` (which sits at file position `pos`) with the key; its own inverse."""
    a = np.frombuffer(data, np.uint8)
    if not len(a):
        return b""
    idx = (np.arange(len(a)) + pos) % len(KEY)
    return (a ^ KEY[idx]).tobytes()


def pack_dir():
    """Where the packs live: the app data folder (APPDATA/TwistedPair/video/packs); the ids are
    "pack:NAME/VIDEO"."""
    from .. import config
    return str(config.APP_DIR / "video" / "packs")


def is_packed(video_id):
    return isinstance(video_id, str) and video_id.startswith("pack:") and "/" in video_id


def pack_name_from(link):
    """"pack:NAME" -> NAME (or None)."""
    link = (link or "").strip()
    if link.startswith("pack:") and "/" not in link:
        name = link[5:].strip()
        return name or None
    return None


def write_pack(path, videos):
    """videos: [(name, bytes)]. Written to path + ".tmp", then swapped in."""
    rel, offset = [], 0
    for name, data in videos:
        rel.append((name, offset, len(data)))
        offset += len(data)
    # the index holds absolute offsets, which depend on the index's own length:
    # grow the guess until it fits (converges in a step or two)
    blob_len = 0
    while True:
        start = _HEADER + blob_len
        blob = json.dumps({"videos": [{"name": n, "offset": o + start, "size": s} for n, o, s in rel]},
                          separators=(",", ":")).encode()
        if len(blob) == blob_len:
            break
        blob_len = len(blob)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(MAGIC + bytes([VERSION, 0, 0, 0]) + struct.pack("<I", len(blob)))
        f.write(scramble(blob, _HEADER))
        pos = start
        for _name, data in videos:
            f.write(scramble(data, pos))
            pos += len(data)
    os.replace(tmp, path)


class Pack:
    """A pack file's index. open_video() gives a QIODevice for one video."""

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            head = f.read(_HEADER)
            if len(head) < _HEADER or head[:4] != MAGIC or head[4] != VERSION:
                raise ValueError(f"not a video pack: {path}")
            n = struct.unpack("<I", head[8:12])[0]
            index = json.loads(scramble(f.read(n), _HEADER))
        self.videos = {v["name"]: (int(v["offset"]), int(v["size"])) for v in index["videos"]}
        end, first = os.path.getsize(path), _HEADER + n
        for name, (offset, size) in self.videos.items():
            if offset < first or size <= 0 or offset + size > end:
                raise ValueError(f"video pack {path}: {name} lies outside the file")

    def names(self):
        return sorted(self.videos)

    def open_video(self, name):
        if name not in self.videos:
            return None
        dev = PackedVideo(self.path, *self.videos[name])
        if not dev.mp4:
            log.warning("video pack %s: %s is not an MP4; not played", self.path, name)
            return None
        dev.open(QIODevice.OpenModeFlag.ReadOnly)
        return dev


class PackedVideo(QBuffer):
    """One video out of a pack, unscrambled into memory when opened (a few
    MB), handed to the player as a plain C++ buffer. Read piece
    by piece through a Python QIODevice; with the media backend's reader
    thread calling back into Python, setting a new source while it read
    could deadlock the GUI thread. Nothing is
    written to disk."""

    def __init__(self, path, start, size):
        super().__init__()
        with open(path, "rb") as f:
            f.seek(start)
            data = scramble(f.read(size), start)
        self.mp4 = data[4:8] == b"ftyp"          # an MP4 starts with its ftyp box (Pack.open_video checks)
        self.setData(QByteArray(data if self.mp4 else b""))

    def close(self):
        super().close()
        self.setData(QByteArray())


_packs = {}      # name -> Pack (or None when missing/broken), loaded once


def get_pack(name):
    if name not in _packs:
        path = os.path.join(pack_dir(), name + EXT)
        try:
            _packs[name] = Pack(path) if os.path.isfile(path) else None
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            _packs[name] = None
    return _packs[name]


def open_packed(video_id):
    """QIODevice for "pack:NAME/VIDEO", or None if the pack or the video is missing."""
    if not is_packed(video_id):
        return None
    name, _, video = video_id[5:].partition("/")
    pack = get_pack(name)
    return pack.open_video(video) if pack else None


def pack_ids(name):
    """Every video id in a pack ([] if it isn't there)."""
    pack = get_pack(name)
    return [f"pack:{name}/{v}" for v in pack.names()] if pack else []
