"""Offline test of cover art safety: decoding (ui.decode_cover) and the
daemon's /api/cover address check. Nothing is fetched: refused addresses are
refused before any request, and decoding is fed images made here.
Usage: .venv\\Scripts\\python tools\\cover_test.py
"""

import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
os.environ["TWISTEDPAIR_HOME"] = tempfile.mkdtemp(prefix="twistedpair-test-")      # nothing of the user's, no login
from twistedpair import config  # noqa: E402

config.COVERS_DIR = Path(tempfile.mkdtemp(prefix="cover_test_"))
config.RECENT_FILE = config.COVERS_DIR / "recent.json"
config.LAST_SONG_FILE = config.COVERS_DIR / "last-song.json"
config.PLAYS_DB = config.COVERS_DIR / "plays.sqlite"
from PIL import Image  # noqa: E402

from twistedpair import daemon as dmod, ui  # noqa: E402
from twistedpair.client import KEY_HEADER  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:60} {detail}")


def encoded(fmt, size=(640, 640)):
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, fmt)
    return buf.getvalue()


im = ui.decode_cover(encoded("JPEG"))
check("a JPEG cover decodes, scaled down", im.mode == "RGB" and max(im.size) <= ui.COVER_PIXELS, f"{im.size}")
for fmt in ("PNG", "GIF", "TIFF", "BMP"):
    try:
        ui.decode_cover(encoded(fmt))
        ok = False
    except Exception:
        ok = True
    check(f"a {fmt} file is refused (only JPEG is read)", ok)
try:
    ui.decode_cover(encoded("JPEG", (2500, 2500)))          # 6.25 megapixels: over the 4 MP limit
    ok = False
except Exception as e:
    ok = "DecompressionBomb" in type(e).__name__ or "exceeds" in str(e)
check("a huge image is refused (decompression bomb guard)", ok)

d = dmod.Daemon({**config.DEFAULTS, "port": 5996, "tray": False})
headers = {"Host": "127.0.0.1:5996", KEY_HEADER: d.api_key}
for bad in ("http://i.scdn.co/image/ab67616d0000b273aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "https://i.scdn.co.evil.example/image/ab67616d0000b273",
            "https://evil.example/?https://i.scdn.co/image/ab67616d0000b273",
            "https://i.scdn.co/image/../../etc/passwd",
            "https://i.scdn.co/image/ab67616d0000b273?x=1",
            "file:///C:/Windows/win.ini", ""):
    st, _, _ = d.handle("GET", "/api/cover", {"url": bad}, b"", headers)
    check(f"refused: {bad[:52]}", st == 400, str(st))
cached = "ab67616d0000b273" + "0" * 24
(config.COVERS_DIR / f"{cached}.jpg").write_bytes(encoded("JPEG"))
st, body, ctype = d.handle("GET", "/api/cover", {"url": f"https://i.scdn.co/image/{cached}"}, b"", headers)
check("a cached cover is served as a JPEG", st == 200 and ctype == "image/jpeg" and body[:3] == b"\xff\xd8\xff")
st, _, _ = d.handle("GET", "/api/cover", {"url": f"https://i.scdn.co/image/{cached}"}, b"", {"Host": "127.0.0.1:5996"})
check("the route needs the key", st == 403)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
