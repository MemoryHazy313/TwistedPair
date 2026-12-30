r"""Build app/twistedpair/assets/icon.ico (the tray, the Start menu entry and
the startup shortcut use it) from assets/icon.jpg, the user's TwistedPair
headphones (pixel art on black), at the sizes Windows asks for.

Usage: .venv\Scripts\python tools\make_icon.py
"""

from pathlib import Path

from PIL import Image

ASSETS = Path(__file__).resolve().parent.parent / "app" / "twistedpair" / "assets"
SOURCE = ASSETS / "icon.jpg"
OUT = ASSETS / "icon.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def main() -> None:
    with Image.open(SOURCE) as im:
        im = im.convert("RGBA")
        side = min(im.size)
        left, top = (im.width - side) // 2, (im.height - side) // 2
        im = im.crop((left, top, left + side, top + side))       # square, centred
        im.save(OUT, format="ICO", sizes=[(s, s) for s in SIZES])
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes, sizes {SIZES}) from {SOURCE.name}")


if __name__ == "__main__":
    main()
