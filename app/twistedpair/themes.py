"""Colour themes.

Two of our own (TwistedPair, the default, is MonkeyType's metaverse palette,
adopted as the app's own on 2026-11-21; and Midnight), MonkeyType's palettes
(palettes.json, kept for contrast),
Textual's built-in ones, and an
optional custom one from %APPDATA%\\TwistedPair\\theme.toml:

    [theme]
    background = "#15171c"
    foreground = "#d7dbe2"
    accent = "#e2a64a"
    primary = "#5b6475"      # frames and rules
    surface = "#1b1e24"      # menus
    panel = "#22262e"
    dark = true

Chosen in the app menu (View -> Theme, views.ThemePicker), saved in config
"theme"; starred ones in config "favourite_themes".
"""

import json
import logging
import tomllib
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

DEFAULT = "twistedpair"
MT_PREFIX = "mt-"
# MonkeyType's metaverse palette, TwistedPair's own theme:
# kept here rather than read from palettes.json, so the default never depends on that file,
# and left out of the MonkeyType list so it is not there twice
METAVERSE = {"bg": "#232323", "main": "#d82934", "sub": "#5e5e5e", "subAlt": "#1d1d1d", "text": "#e8e8e8",
             "error": "#da3333"}
ADOPTED = {"metaverse"}
PALETTES = Path(__file__).with_name("palettes.json")
CUSTOM_KEYS = ("primary", "secondary", "accent", "foreground", "background", "surface", "panel",
               "success", "warning", "error", "boost", "dark")

class Theme:
    """A theme's colours, with the fields Textual's Theme takes. Plain, so
    the desktop app starts without importing Textual (about 0.2 s); the
    terminal UI turns each into Textual's own (textual(), in register)."""
    FIELDS = ("primary", "secondary", "warning", "error", "success", "accent", "foreground", "background",
              "surface", "panel", "boost", "dark", "variables")

    def __init__(self, name: str, primary: str, secondary=None, warning=None, error=None, success=None,
                 accent=None, foreground=None, background=None, surface=None, panel=None, boost=None,
                 dark: bool = True, variables=None):
        self.name = name
        self.primary, self.secondary, self.warning, self.error = primary, secondary, warning, error
        self.success, self.accent, self.foreground, self.background = success, accent, foreground, background
        self.surface, self.panel, self.boost, self.dark = surface, panel, boost, dark
        self.variables = dict(variables or {})

    def textual(self):
        from textual.theme import Theme as TextualTheme
        return TextualTheme(name=self.name, **{k: getattr(self, k) for k in self.FIELDS
                                               if getattr(self, k) is not None})


def _rgb(c: str) -> tuple:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def mix(a: str, b: str, t: float) -> str:
    """a moved t of the way to b."""
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(_rgb(a), _rgb(b)))


def luminance(c: str) -> float:
    def lin(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(v) for v in _rgb(c))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def from_palette(name: str, p: dict) -> Theme:
    """A MonkeyType palette (bg, main, sub, subAlt, text, error) as a Textual
    theme: main is the accent, sub draws frames and rules, the list cursor is
    the background tinted towards main (sub alone is too faint in some)."""
    return Theme(name=MT_PREFIX + name, dark=luminance(p["bg"]) <= 0.5, primary=p["sub"], secondary=p["sub"],
                 accent=p["main"], foreground=p["text"], background=p["bg"], surface=p["subAlt"],
                 panel=mix(p["subAlt"], p["text"], 0.08), success=p["main"], warning=p["main"], error=p["error"],
                 variables={"block-cursor-background": mix(p["bg"], p["main"], 0.25),
                            "block-cursor-foreground": p["text"],
                            "block-cursor-blurred-background": mix(p["bg"], p["main"], 0.12)})


def ours() -> list:
    """Our own themes: TwistedPair (the metaverse palette, under our name) and Midnight."""
    twistedpair = from_palette("metaverse", METAVERSE)
    twistedpair.name = DEFAULT
    return [twistedpair,
            Theme(name="midnight", dark=True, primary="#3a4a66", secondary="#7f8ca3", accent="#5fb3d9",
                  foreground="#d5dde8", background="#0f1420", surface="#151c2b", panel="#1b2436",
                  success="#6cc0a0", warning="#e0b25a", error="#e07a7a")]


OURS = ours()


def monkeytype() -> list:
    try:
        palettes = json.loads(PALETTES.read_text(encoding="utf-8"))["themes"]
    except Exception as e:
        log.warning("palettes.json: %s", e)
        return []
    return [from_palette(name, p) for name, p in palettes.items() if name not in ADOPTED]


def custom():
    """The theme in theme.toml, or None (missing or unreadable: logged, ignored)."""
    if not config.THEME_FILE.exists():
        return None
    try:
        with open(config.THEME_FILE, "rb") as f:
            values = {k: v for k, v in (tomllib.load(f).get("theme") or {}).items() if k in CUSTOM_KEYS}
        values.setdefault("primary", "#5b6475")
        return Theme(name="custom", **values)
    except Exception as e:
        log.warning("theme.toml: %s", e)
        return None


def register(app) -> None:
    for theme in OURS + monkeytype() + [t for t in [custom()] if t]:
        app.register_theme(theme.textual())


def label(name: str) -> str:
    """How a theme is named on screen."""
    if name.startswith(MT_PREFIX):
        return name[len(MT_PREFIX):].replace("_", " ")
    return {DEFAULT: "TwistedPair", "midnight": "Midnight",
            "custom": "Your own (theme.toml)"}.get(name, name.replace("-", " "))


def groups(app) -> list:
    """[(heading, [theme names])] for the picker: ours (and the custom one),
    MonkeyType's, Textual's. Favourites are added by the picker."""
    names = set(app.available_themes)
    ours = [t.name for t in OURS] + (["custom"] if "custom" in names else [])
    mt = sorted(n for n in names if n.startswith(MT_PREFIX))
    rest = sorted(n for n in names if n not in ours and not n.startswith(MT_PREFIX) and n != "textual-ansi")
    return [("TwistedPair", ours), (f"MonkeyType ({len(mt)})", mt), ("Textual", rest)]
