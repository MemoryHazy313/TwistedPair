"""Secrets at rest, encrypted with Windows DPAPI (CryptProtectData).

The key is derived from the user's Windows login, so the file can only be
decrypted by the same Windows user on the same machine. This is what
Spotify's own client and Chromium use for stored credentials. ctypes only.
"""

import ctypes
import json
import os
import time
from ctypes import wintypes
from pathlib import Path

crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

CRYPTPROTECT_UI_FORBIDDEN = 0x01
ENTROPY = b"TwistedPair secrets v1"   # ties the blob to this app on top of the user key


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))     # keep a reference alive
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))), buf


def _dpapi(fn, data: bytes) -> bytes:
    inp, _keep_in = _blob(data)
    ent, _keep_ent = _blob(ENTROPY)
    out = DATA_BLOB()
    if not fn(ctypes.byref(inp), None, ctypes.byref(ent), None, None,
              CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect(data: bytes) -> bytes:
    return _dpapi(crypt32.CryptProtectData, data)


def unprotect(data: bytes) -> bytes:
    return _dpapi(crypt32.CryptUnprotectData, data)


def write_whole(path: Path, data: bytes, tries: int = 12, sync: bool = True) -> None:
    """The file is the old one or the new one, never half of one: written
    under another name first, then renamed over it. The rename is tried again
    while another program (a virus scanner, a backup) has the file open.
    sync: on the disk before the rename, so a power cut leaves no empty file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        if sync:
            f.flush()
            os.fsync(f.fileno())
    replace(tmp, path, tries)


def replace(tmp: Path, path: Path, tries: int = 12) -> None:
    """The rename, tried again while another program has the file open (0.7 s in all)."""
    for again in range(1, tries + 1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if again == tries:
                raise
            time.sleep(0.01 * again)


def save_json(path: Path, obj) -> None:
    """In one piece: a login file cut off in the middle of its hourly write
    logged the user out."""
    write_whole(path, protect(json.dumps(obj).encode("utf-8")))


def load_json(path: Path):
    return json.loads(unprotect(path.read_bytes()).decode("utf-8"))
