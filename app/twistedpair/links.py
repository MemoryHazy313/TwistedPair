"""Spotify links: reading pasted ones, making share links, the clipboard.

Forms read: https://open.spotify.com/<kind>/<id> (with or
without intl-xx/ and ?si=...), spotify:<kind>:<id>, and spotify.link short
links, which the daemon resolves (resolve_short, used by /api/resolve).
Clipboard through ctypes (CF_UNICODETEXT); no extra packages.
"""

import ctypes
import ctypes.wintypes as wt
import re
import sys

KINDS = ("track", "album", "artist", "playlist", "show", "audiobook")
_OPEN = re.compile(r"^(?:https?://)?open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?"
                   r"(track|album|artist|playlist|show|audiobook)/([A-Za-z0-9]{22})(?:[/?#].*)?$", re.I)
_URI = re.compile(r"^spotify:(track|album|artist|playlist|show|audiobook):([A-Za-z0-9]{22})$")
SHORT = re.compile(r"^(?:https?://)?(spotify\.link|spotify\.app\.link)/[A-Za-z0-9]{4,32}/?(?:\?.*)?$", re.I)


def parse(text: str):
    """(kind, id) for a Spotify link, or None."""
    text = (text or "").strip().strip("<>\"'")
    m = _OPEN.match(text) or _URI.match(text)
    return (m.group(1).lower(), m.group(2)) if m else None


def is_short(text: str) -> bool:
    return bool(SHORT.match((text or "").strip()))


def share_link(uri: str):
    """https://open.spotify.com/<kind>/<id> for a spotify: URI, or None
    (Liked Songs and local files have no public link)."""
    m = _URI.match(uri or "")
    return f"https://open.spotify.com/{m.group(1)}/{m.group(2)}" if m else None


def find_open_link(html: str):
    """The first open.spotify.com item link in a page (a short link's landing page)."""
    m = re.search(r"https://open\.spotify\.com/(?:intl-[a-z]{2}/)?(?:track|album|artist|playlist|show|audiobook)/"
                  r"[A-Za-z0-9]{22}", html or "")
    return m.group(0) if m else None


# ---------- the Windows clipboard ----------

if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wt.HWND]
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    user32.SetClipboardData.restype = wt.HANDLE
    user32.GetClipboardData.argtypes = [wt.UINT]
    user32.GetClipboardData.restype = wt.HANDLE
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wt.HGLOBAL
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002


def copy_text(text: str) -> bool:
    """Put text on the clipboard. False if the clipboard was busy (or on Linux, where the window does it through Qt)."""
    if sys.platform != "win32":
        return False
    data = (text + "\0").encode("utf-16-le")
    for _ in range(10):                         # another program may hold it for a moment
        if user32.OpenClipboard(None):
            break
        kernel32.Sleep(20)
    else:
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(CF_UNICODETEXT, h):
            kernel32.GlobalFree(h)              # still ours when Windows did not take it
            return False
        return True
    finally:
        user32.CloseClipboard()


def read_text():
    """The clipboard's text, or None (used by the tests)."""
    if sys.platform != "win32":
        return None
    if not user32.OpenClipboard(None):
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()
