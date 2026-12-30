"""The colour themes (themes.py: ours, MonkeyType's palettes, theme.toml) as
a Qt palette plus a stylesheet. One accent, muted text for the quiet parts,
the playing row in the accent, section titles plain and bold, no boxes in
boxes: the same look the terminal UI settled on.

A palette is a taste, not a promise that its words can be read: of the 142
MonkeyType ones and ours, 42 had an accent too weak for text and nearly all
a muted text too weak for the selected row. So Colours takes the theme's
colours and moves the ones that carry text just far enough to be read
(WCAG contrast, the ratios below), in lightness only: the hue stays, and
the untouched accent is still there for fills (accent_fill).

The stylesheet stands on one grid of 4 pixels at the usual text size (px in
stylesheet()); every measure that belongs to text grows with it. Marks are
drawn from borders and fills, never from pictures or symbol fonts. A state
is never said by colour alone: the selected row has a bar at its left, a
word that is on is bold, a focused control has an outline or a thicker line.
"""

import html
import math
import re

from PySide6.QtGui import QColor, QPalette, Qt as GuiQt
from PySide6.QtWidgets import QApplication, QTableView, QTreeView

from .. import themes


def tip_text(*lines) -> str:
    """Lines of a tooltip, shown letter for letter. Qt takes one that looks
    like HTML for HTML and loads its pictures, from another computer too: a
    stranger's playlist name must never get that far."""
    text = "\n".join(line for line in lines if line)
    return "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>" if GuiQt.mightBeRichText(text) else text

TEXT_SIZES = tuple(range(9, 19))        # what the app offers, in points; the sheet holds from 8 to 20
DEFAULT_SIZE = 11
EXTRA_CSS = []          # callables(c: Colours, size: int) -> str: rules other modules bring for their own widgets

TEXT = 4.5              # WCAG AA for text: everything that is there to be read
STRONG = 7.0            # AAA: the main text on the background, where black or white can reach it
DIM = 3.0               # words that cannot be used now, outlines of controls
LINE = 1.25             # a hairline that separates two parts, on the ground it is drawn on
SEEN = 0.045            # how far apart (OKLab) two grounds must be for a selected row to show on its list


# ---------- colour arithmetic ----------

def contrast(a: str, b: str) -> float:
    """The WCAG contrast of two colours, 1 to 21."""
    x, y = themes.luminance(a), themes.luminance(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


def _hex(value, default: str) -> str:
    """A colour from a theme as #rrggbb; theme.toml is written by hand, so
    a missing or misspelled one reads as the default instead of raising."""
    s = str(value or "")
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s
    q = QColor(s) if s else QColor()
    return q.name() if q.isValid() else default


def _linear(v: int) -> float:
    v /= 255
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _byte(v: float) -> int:
    v = 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055
    return min(255, max(0, round(v * 255)))


def oklab(c: str) -> tuple:
    """(lightness, a, b) in OKLab, where equal steps look equal: moving the
    lightness there keeps a red red (in HSL it would turn salmon)."""
    r, g, b = (_linear(int(c[i:i + 2], 16)) for i in (1, 3, 5))
    lo = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * lo + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * lo - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * lo + 0.7827717662 * m - 0.8086757660 * s)


def _from_oklab(light: float, a: float, b: float) -> str:
    """The nearest colour a screen has: too vivid for its lightness, it
    gives up strength, not hue."""
    keep = 1.0
    for _ in range(12):
        x, y = a * keep, b * keep
        lo = (light + 0.3963377774 * x + 0.2158037573 * y) ** 3
        m = (light - 0.1055613458 * x - 0.0638541728 * y) ** 3
        s = (light - 0.0894841775 * x - 1.2914855480 * y) ** 3
        rgb = (4.0767416621 * lo - 3.3077115913 * m + 0.2309699292 * s,
               -1.2684380046 * lo + 2.6097574011 * m - 0.3413193965 * s,
               -0.0041960863 * lo - 0.7034186147 * m + 1.7076147010 * s)
        if min(rgb) >= -0.002 and max(rgb) <= 1.002:
            break
        keep -= 1 / 12
    return "#" + "".join(f"{_byte(v):02x}" for v in rgb)


def readable(colour: str, on: tuple, ratio: float) -> str:
    """The colour, moved in lightness only as far as it takes to stand out
    `ratio` to 1 from every colour in `on`; the shorter way when both
    lighter and darker would do. Out of reach (a middling background): the
    end that comes closest, black or white. It also works the other way
    round, for a ground under given texts."""
    lums = [themes.luminance(o) for o in on]
    lum = themes.luminance(colour)
    top, low = ratio * (max(lums) + 0.05) - 0.05, (min(lums) + 0.05) / ratio - 0.05
    if lum >= top or lum <= low:
        return colour
    start, a, b = oklab(colour)
    ways = []
    if top <= 1:
        ways.append((1.0, lambda c: themes.luminance(c) >= top))
    if low >= 0:
        ways.append((0.0, lambda c: themes.luminance(c) <= low))
    if not ways:
        return max("#ffffff", "#000000", key=lambda c: min(contrast(c, o) for o in on))
    found = []
    for end, enough in ways:
        near, far, best = start, end, "#ffffff" if end else "#000000"
        for _ in range(9):              # 1/500 of the way: finer than a step of the screen's colours
            mid = (near + far) / 2
            c = _from_oklab(mid, a, b)
            if enough(c):
                far, best = mid, c
            else:
                near = mid
        found.append((abs(far - start), best))
    return min(found)[1]


def distance(a: str, b: str) -> float:
    """How different two colours look; 0.02 is just visible side by side."""
    return math.dist(oklab(a), oklab(b))


def apart(ground: str, base: str, text: str, step: float = SEEN) -> str:
    """A ground that is to show on `base`: when making it readable left it
    too near, it steps away from the text instead (lighter under dark
    words, darker under light ones)."""
    if distance(ground, base) >= step:
        return ground
    light, _a, _b = oklab(base)
    _light, a, b = oklab(ground)
    way = 1 if themes.luminance(text) < themes.luminance(base) else -1
    return _from_oklab(min(1.0, max(0.0, light + way * step * 1.1)), a, b)


class Colours:
    """One theme's colours, ready to use. Text: foreground, muted (quiet),
    faint (cannot be used now), accent, error; each is readable on
    background, surface and panel, and foreground and muted on the selected
    row too. Fills: accent_fill with on_accent for words on it, selection
    (the row the keys act on), selection_quiet (the row of a list the keys
    are not in), selection_panel (the same in menus and dialogs), hover,
    scroll, rule (rule_panel on menus), and trouble with on_trouble for the band that reports an error."""

    def __init__(self, theme):
        self.name = theme.name
        self.dark = bool(theme.dark)
        dark = self.dark
        self.background = bg = _hex(theme.background, "#232323" if dark else "#f4f4f4")
        self.accent_fill = fill = _hex(theme.accent, "#d82934")
        self.primary = _hex(theme.primary, "#5e5e5e")
        self.foreground = fg = readable(_hex(theme.foreground, "#e8e8e8" if dark else "#202020"), (bg,), STRONG)
        # how far the main text stands out decides how much of it the quiet text may give away and
        # still leave room for grounds a shade nearer to it (a menu, the selected row)
        most = contrast(fg, bg)
        self.muted = muted = readable(themes.mix(fg, bg, 0.4), (bg,), min(6.3, TEXT + max(0.0, most - TEXT) * 0.42))
        texts = (fg, muted)
        surface = _hex(theme.surface, bg)
        self.surface = readable(surface, texts, TEXT)
        self.panel = readable(_hex(theme.panel, surface), texts, TEXT)
        self.selection = apart(readable(themes.mix(bg, fill, 0.3), texts, TEXT), bg, fg)
        self.selection_quiet = apart(readable(themes.mix(bg, fg, 0.07), texts, TEXT), bg, fg, SEEN * 0.7)
        self.hover = readable(themes.mix(bg, fg, 0.04), texts, TEXT)       # weaker than any selection
        self.selection_panel = apart(readable(themes.mix(self.panel, fill, 0.3), texts, TEXT), self.panel, fg)
        grounds = (bg, self.surface, self.panel)
        self.accent = readable(fill, grounds, TEXT)
        self.faint = readable(themes.mix(fg, bg, 0.65), grounds, DIM)
        self.error = readable(_hex(getattr(theme, "error", None), "#e05050"), grounds, TEXT)
        self.rule = themes.mix(self.primary, bg, 0.5)
        # the same line on a menu; in some themes it is the panel's own colour, and was not there at all
        self.rule_panel = self.rule if contrast(self.rule, self.panel) >= LINE else \
            readable(themes.mix(muted, self.panel, 0.6), (self.panel,), LINE)
        self.scroll = themes.mix(muted, bg, 0.6)
        self.soft_accent = themes.mix(self.accent, bg, 0.3)
        self.on_accent = self.ink(fill)
        # trouble must not look like the everyday accent band: the theme's own error colour where it
        # differs (in ours both are red), else the text and background swapped, else a plain red or amber
        self.trouble = next(c for c in (_hex(getattr(theme, "error", None), fg), fg, "#c62828", "#ffb300")
                            if distance(c, fill) >= 0.15)
        self.on_trouble = self.ink(self.trouble)

    def ink(self, fill: str) -> str:
        """Words on a filled band: the theme's own colours before plain black or white."""
        return next((c for c in (self.background, self.foreground) if contrast(c, fill) >= TEXT),
                    max("#000000", "#ffffff", key=lambda c: contrast(c, fill)))


# ---------- the themes ----------

_themes_cache = (None, None)        # (theme.toml's mtime, {name: theme})
_colours_cache = {}                 # name: (its theme, Colours); about 0.4 ms each, asked for once per picker row


def all_themes() -> dict:
    """{name: theme} in picker order: ours, the custom one, MonkeyType's.
    Built once (141 palettes from a file); again only when theme.toml changed."""
    global _themes_cache
    from .. import config
    try:
        stamp = config.THEME_FILE.stat().st_mtime if config.THEME_FILE.exists() else 0
    except OSError:
        stamp = 0
    if _themes_cache[0] == stamp and _themes_cache[1] is not None:
        return _themes_cache[1]
    out = {t.name: t for t in themes.OURS}
    c = themes.custom()
    if c:
        out["custom"] = c
    for t in themes.monkeytype():
        out[t.name] = t
    _themes_cache = (stamp, out)
    return out


def colours(name: str) -> Colours:
    """The colours of a theme by name (unknown: the default). The same
    object each time, so nobody may write to it."""
    all_ = all_themes()
    theme = all_.get(name) or all_[themes.DEFAULT]
    known = _colours_cache.get(theme.name)
    if known is None or known[0] is not theme:
        known = _colours_cache[theme.name] = (theme, Colours(theme))
    return known[1]


def palette(c: Colours) -> QPalette:
    p = QPalette()
    group, role = QPalette.ColorGroup, QPalette.ColorRole
    bg, fg, muted = QColor(c.background), QColor(c.foreground), QColor(c.muted)
    for g in (group.Active, group.Inactive, group.Disabled):
        for r, colour in ((role.Window, bg), (role.Base, bg), (role.AlternateBase, QColor(c.surface)),
                          (role.WindowText, fg), (role.Text, fg), (role.ButtonText, fg),
                          (role.Button, QColor(c.panel)), (role.Highlight, QColor(c.selection)),
                          (role.HighlightedText, fg), (role.ToolTipBase, QColor(c.panel)), (role.ToolTipText, fg),
                          (role.PlaceholderText, muted), (role.Link, QColor(c.accent)),
                          (role.LinkVisited, QColor(c.accent)), (role.Accent, QColor(c.accent_fill))):
            p.setColor(g, r, colour)
    for r in (role.Text, role.WindowText, role.ButtonText):
        p.setColor(group.Disabled, r, QColor(c.faint))
    return p


# ---------- the stylesheet ----------

def _held(size) -> int:
    """A text size the sheet holds for."""
    return max(8, min(20, int(size)))


def row_height(size: int = DEFAULT_SIZE) -> int:
    """How high a row of a list is at this text size: 24 at 11, the grid's
    six steps. The lists get it from the sheet; a table's rows are set by
    its vertical header (setDefaultSectionSize)."""
    return 2 * round(12 * _held(size) / DEFAULT_SIZE)


ROW_BAR = 3             # the bar at the left of the selected row (Qt adds 3 more between a cell's edge and its text)


def text_edge(size: int = DEFAULT_SIZE) -> int:
    """Where text starts, from the left of a page: 12 at 11. Rows, column
    headers, titles, the search line and the status band all keep to it."""
    return round(6 * _held(size) / DEFAULT_SIZE) + ROW_BAR + 3


def keys_in(view) -> bool:
    """Whether the keys are in this table or tree: its selected row then has
    the strong ground and the bar (mark_focus says so to the sheet as well)."""
    return view is not None and view.property("focused") == "true"


def paint_row_bar(painter, rect, look) -> None:
    """The bar at the left end of the row the keys are on, for a view whose
    rows the sheet can not give one: a tree's cells begin after the indent,
    so its delegate draws the bar at the row's own left end, after the row:

        if column == 0 and selected and theme.keys_in(view):
            theme.paint_row_bar(painter, QRect(0, r.top(), r.width(), r.height()), colours)

    look: the theme's Colours, or the app's palette."""
    colour = look.accent if isinstance(look, Colours) else look.color(QPalette.ColorRole.Link)
    painter.fillRect(rect.left(), rect.top(), ROW_BAR, rect.height(), QColor(colour))


def triangle(way: str, colour: str, ground: str, half: int) -> str:
    """A small filled triangle made of borders (no picture needed); its
    sides are the ground's colour, since Qt slants no transparent ones."""
    side, flat = {"up": ("bottom", ("left", "right")), "down": ("top", ("left", "right")),
                  "right": ("left", ("top", "bottom"))}[way]
    slants = " ".join(f"border-{f}: {half}px solid {ground};" for f in flat)
    return f"width: 0; height: 0; {slants} border-{side}: {half + 1}px solid {colour};"


def stylesheet(c: Colours, font: str = "Cascadia Mono", size: int = DEFAULT_SIZE) -> str:
    """The sheet for the whole app; it goes with palette(c), which gives all
    plain text its colour (said here too, it would cost every restyle 6 %)."""
    follow_focus(QApplication.instance())
    size = _held(size)
    font = font.replace('"', "")

    def px(n: int) -> int:              # a measure on the 11-point grid, at this size
        return max(1, round(n * size / DEFAULT_SIZE))
    row, edge, pad, bar = row_height(size), text_edge(size), px(6), ROW_BAR
    tick = px(8)                        # the inside of a check box
    sheet = f"""
    QWidget {{ font-family: "{font}", "Consolas", monospace; font-size: {size}pt;
               background: {c.background}; }}

    QWidget#titlebar {{ background: {c.panel}; color: {c.muted}; }}
    QLabel#title-name {{ font-weight: bold; color: {c.foreground}; }}
    QLabel#titlebar-word {{ color: {c.muted}; padding: 0 {px(6)}px; }}
    QLabel#titlebar-word:hover {{ color: {c.foreground}; }}

    QTableView, QTreeView, QListView {{ border: none; outline: none; background: {c.background};
        alternate-background-color: {c.background}; gridline-color: transparent;
        selection-background-color: {c.selection_quiet}; selection-color: {c.foreground}; }}
    QTableView[focused="true"], QTreeView[focused="true"] {{ selection-background-color: {c.selection}; }}
    QTableView::item {{ padding: 0 {pad}px; border: none; }}
    QTableView::item:first {{ border-left: {bar}px solid transparent; padding-right: {pad - bar}px; }}
    QTableView[focused="true"]::item:selected:first {{ border-left: {bar}px solid {c.accent}; }}
    QTreeView::item {{ min-height: {row}px; padding: 0 {pad}px 0 0; border: none; }}
    QTreeView::item:selected, QTreeView::branch:selected {{ background: {c.selection_quiet}; }}
    QTreeView[focused="true"]::item:selected, QTreeView[focused="true"]::branch:selected
        {{ background: {c.selection}; }}
    QListView::item {{ min-height: {row}px; padding: 0 {pad}px; border: none;
                       border-left: {bar}px solid transparent; }}
    QListView::item:selected {{ background: {c.selection_quiet}; color: {c.foreground}; }}
    QListView::item:selected:focus {{ background: {c.selection}; border-left-color: {c.accent}; }}
    QTableView::item:hover:!selected, QListView::item:hover:!selected, QTreeView::item:hover:!selected
        {{ background: {c.hover}; }}
    QHeaderView {{ qproperty-defaultAlignment: "AlignLeft|AlignVCenter"; border: none; }}
    QHeaderView::section {{ background: {c.background}; color: {c.muted}; border: none; font-weight: normal;
                            padding: {px(3)}px {pad + 3}px; }}
    QHeaderView::section:first {{ border-left: {bar}px solid {c.background}; padding-right: {pad}px; }}
    QHeaderView::section:hover {{ color: {c.foreground}; }}
    QHeaderView::up-arrow, QHeaderView::down-arrow {{ subcontrol-position: center left;
        margin-right: -{px(8)}px; }}
    QHeaderView::up-arrow {{ {triangle("up", c.accent, c.background, px(3))} }}
    QHeaderView::down-arrow {{ {triangle("down", c.accent, c.background, px(3))} }}

    QListWidget#sidebar, QListWidget#side-playlists {{ color: {c.muted}; }}
    QListWidget#sidebar {{ padding: {px(8)}px 0; }}
    QListWidget#side-playlists {{ padding: 0 0 {px(8)}px 0; }}
    QListWidget#sidebar::item:selected, QListWidget#side-playlists::item:selected
        {{ color: {c.accent}; background: {c.surface}; border-left-color: {c.accent}; }}
    QListWidget#sidebar::item:selected:focus, QListWidget#side-playlists::item:selected:focus
        {{ color: {c.foreground}; background: {c.selection}; }}
    QListWidget#sidebar::item:hover:!selected, QListWidget#side-playlists::item:hover:!selected
        {{ color: {c.foreground}; }}
    QLabel#side-heading {{ color: {c.foreground}; font-weight: bold;
                           padding: {px(12)}px {edge}px {px(4)}px {edge}px; }}
    QListWidget#tabs {{ color: {c.muted}; border-bottom: 1px solid {c.rule}; padding: 0; }}
    QListWidget#tabs::item {{ padding: 0 {px(9)}px; border-left: none; border-bottom: 2px solid transparent; }}
    QListWidget#tabs::item:selected {{ color: {c.accent}; background: transparent;
                                       border-bottom-color: {c.accent}; }}
    QListWidget#tabs::item:selected:focus {{ color: {c.foreground}; background: {c.selection}; }}
    QListWidget#tabs::item:hover:!selected {{ color: {c.foreground}; }}

    QLabel#side-heading, QLabel#page-title, QLabel#page-header, QLabel#page-message, QLabel#status, QLabel#hints
        {{ qproperty-indent: 0; }}
    QLabel#page-title {{ font-weight: bold; padding: {px(12)}px 0 {px(2)}px 0; }}
    QLabel#page-title[inside="true"] {{ color: {c.accent}; }}
    QWidget#navbar QLabel#page-title {{ padding: {px(2)}px {px(8)}px; }}
    QLabel#crumb-sep {{ color: {c.faint}; padding: 0 {px(2)}px; }}
    QLabel#page-header {{ color: {c.muted}; padding: 0 {px(8)}px 0 {edge}px; }}
    QLabel#page-message {{ color: {c.muted}; padding: {px(12)}px {edge}px; }}
    QLabel#form-note {{ color: {c.muted}; padding: 0 0 {px(4)}px 0; }}
    QLabel#section-title {{ font-weight: bold; padding: 0; }}
    QLabel#section-arrow {{ color: {c.muted}; padding: 0 0 0 {px(8)}px; min-width: {px(12)}px; }}
    QLabel#head-kind, QLabel#head-sub {{ color: {c.muted}; padding: 0; }}
    QLabel#head-title {{ font-weight: bold; font-size: {round(size * 1.7)}pt; padding: 0; }}
    QLabel#head-cover {{ background: {c.surface}; }}

    QPushButton {{ background: transparent; border: 1px solid {c.faint}; border-radius: 3px;
                   padding: {px(4)}px {px(14)}px; }}
    QPushButton:hover {{ background: {c.hover}; border-color: {c.muted}; }}
    QPushButton:focus, QPushButton:default {{ border-color: {c.accent}; }}
    QPushButton:focus {{ background: {c.selection}; }}
    QPushButton:disabled {{ color: {c.faint}; border-color: {c.rule}; }}
    QPushButton#word[left="true"] {{ text-align: left; }}
    QPushButton#word {{ border: 1px solid transparent; background: transparent; color: {c.muted};
                        padding: {px(1)}px {px(7)}px; }}
    QPushButton#word:hover {{ color: {c.foreground}; }}
    QPushButton#word[main="true"] {{ color: {c.foreground}; font-weight: bold; }}
    QPushButton#word[on="true"] {{ color: {c.accent}; font-weight: bold; }}
    QPushButton#word:focus {{ color: {c.foreground}; border-color: {c.accent}; }}
    QPushButton#word:pressed, QPushButton#word[glow="true"] {{ color: {c.accent}; }}
    QPushButton#word:disabled {{ color: {c.faint}; }}

    QLineEdit, QComboBox, QAbstractSpinBox {{ border: none; border-bottom: 1px solid {c.faint};
        background: {c.background}; padding: {px(3)}px {edge - 2}px {px(3) + 1}px {edge - 2}px;
        selection-background-color: {c.selection}; selection-color: {c.foreground}; }}
    QComboBox {{ padding-left: {edge}px; }}
    QLineEdit {{ placeholder-text-color: {c.muted}; }}
    QLineEdit#filter, QLineEdit#search-box {{ border-bottom-color: {c.rule}; }}
    QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover {{ border-bottom-color: {c.muted}; }}
    QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus
        {{ border-bottom: 2px solid {c.accent}; padding-bottom: {px(3)}px; }}
    QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{ color: {c.faint}; }}
    QComboBox::drop-down, QSpinBox::up-button, QSpinBox::down-button
        {{ border: none; background: transparent; width: {px(20)}px; }}
    QComboBox::down-arrow, QSpinBox::down-arrow {{ {triangle("down", c.muted, c.background, px(4))} }}
    QSpinBox::up-arrow {{ {triangle("up", c.muted, c.background, px(4))} }}
    QComboBox::down-arrow:hover, QSpinBox::down-arrow:hover {{ border-top-color: {c.foreground}; }}
    QSpinBox::up-arrow:hover {{ border-bottom-color: {c.foreground}; }}
    QComboBox::down-arrow:disabled, QSpinBox::down-arrow:disabled {{ border-top-color: {c.faint}; }}
    QSpinBox::up-arrow:disabled {{ border-bottom-color: {c.faint}; }}
    QComboBox QAbstractItemView {{ background: {c.panel}; border: none;
                                   selection-background-color: {c.selection_panel}; }}
    QCheckBox {{ spacing: {px(8)}px; padding: {px(2)}px {px(6)}px {px(2)}px {edge - 1}px;
                 border: 1px solid transparent; border-radius: 3px; }}
    QCheckBox:focus {{ border-color: {c.accent}; }}
    QCheckBox:disabled {{ color: {c.faint}; }}
    QCheckBox::indicator {{ width: {tick}px; height: {tick}px; padding: 2px; border: 1px solid {c.muted}; }}
    QCheckBox::indicator:hover {{ border-color: {c.foreground}; }}
    QCheckBox::indicator:checked {{ background: {c.accent}; background-clip: content; background-origin: content; }}
    QCheckBox::indicator:disabled {{ border-color: {c.faint}; }}
    QCheckBox::indicator:checked:disabled {{ background: {c.faint}; }}

    QFrame#pane {{ border: 1px solid {c.rule}; }}
    QFrame#pane[inside="true"] {{ border-color: {c.accent}; }}
    QFrame#pane[inside="true"] QPushButton#word[main="true"] {{ color: {c.accent}; }}

    QWidget#nowplaying {{ border-top: 1px solid {c.rule}; }}
    QLabel#bare-note {{ color: {c.foreground}; background: {c.panel}; padding: {px(4)}px {px(10)}px; }}
    QWidget#nowplaying QLabel, QWidget#nowplaying QPushButton {{ background: transparent; }}
    QLabel#np-title {{ font-weight: bold; }}
    QLabel#np-sub, QLabel#np-time, QLabel#np-volume-label {{ color: {c.muted}; }}
    QLabel#np-lyric {{ color: {c.accent}; font-style: italic; }}
    QLabel#np-big {{ color: {c.accent}; font-size: {size + 4}pt; padding: {px(12)}px; }}
    QLabel#status {{ background: {c.accent_fill}; color: {c.on_accent}; font-weight: bold; padding: 0 {edge}px; }}
    QLabel#status[tone="error"] {{ background: {c.trouble}; color: {c.on_trouble}; }}
    QPushButton#band-undo {{ background: {c.accent_fill}; color: {c.on_accent}; border: none; border-radius: 0;
                             font-weight: bold; padding: 0 {edge}px; }}
    QPushButton#band-undo:hover, QPushButton#band-undo:focus {{ background: {c.on_accent}; color: {c.accent_fill}; }}
    QWidget#band[tone="error"] QPushButton#band-undo {{ background: {c.trouble}; color: {c.on_trouble}; }}
    QLabel#hints {{ color: {c.muted}; border-top: 1px solid {c.rule}; padding: {px(3)}px {edge}px; }}

    QDialog {{ background: {c.panel}; }}
    QDialog QLabel, QDialog QCheckBox {{ background: transparent; }}
    QDialog QAbstractItemView, QDialog QLineEdit, QDialog QHeaderView::section,
    QDialog QScrollBar:vertical {{ background: {c.panel}; }}
    QDialog QHeaderView::section:first {{ border-left-color: {c.panel}; }}
    QDialog QListView::item:hover:!selected, QDialog QTableView::item:hover:!selected {{ background: {c.background}; }}
    QDialog QListView::item:selected {{ background: {c.selection_panel}; }}
    QDialog QTableView, QDialog QTableView[focused="true"]
        {{ selection-background-color: {c.selection_panel}; }}
    QDialog QTableView::item:selected:first {{ border-left-color: {c.accent}; }}
    QMenu {{ background: {c.panel}; border: 1px solid {c.rule_panel}; padding: {px(6)}px 0; }}
    QMenu::item {{ background: transparent; padding: {px(4)}px {px(28)}px {px(4)}px {px(12)}px;
                   border-left: {bar}px solid transparent; }}
    QMenu::item:selected {{ background: {c.selection_panel}; border-left-color: {c.accent}; }}
    QMenu::item:disabled {{ color: {c.faint}; }}
    QMenu::item:disabled:selected {{ background: transparent; border-left-color: {c.faint}; }}
    QMenu::indicator {{ width: {tick}px; height: {tick}px; margin-left: {px(2)}px; }}
    QMenu::indicator:checked {{ background: {c.accent}; }}
    QMenu::indicator:checked:disabled {{ background: {c.faint}; }}
    QMenu::right-arrow {{ {triangle("right", c.muted, c.panel, px(4))} margin-right: {px(10)}px; }}
    QMenu::right-arrow:selected {{ {triangle("right", c.foreground, c.selection_panel, px(4))} }}
    QMenu::separator {{ height: 1px; background: {c.rule_panel}; margin: {px(6)}px {px(12) + bar}px; }}
    QToolTip {{ font-family: "{font}", "Consolas", monospace; font-size: {size}pt;
                background: {c.panel}; color: {c.foreground}; border: 1px solid {c.rule_panel};
                padding: {px(2)}px {px(4)}px; }}

    QScrollBar:vertical {{ background: {c.background}; width: 10px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {c.scroll}; min-height: {px(28)}px; border-radius: 2px;
                                   margin: 0 2px 0 4px; }}
    QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed
        {{ background: {c.muted}; border-radius: 4px; margin: 0 1px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QScrollBar:horizontal {{ height: 0; }}
    QSplitter::handle {{ background: {c.background}; border-right: 1px solid {c.rule}; }}
    QSplitter::handle:vertical {{ border-right: none; border-bottom: 1px solid {c.rule}; }}
    """
    return sheet + "\n".join(part(c, size) for part in EXTRA_CSS)


# ---------- putting it on ----------

def wear(window, sheet: str, colours: QPalette = None) -> bool:
    """The sheet (and palette) for a window and everything in it, its cards,
    menus and tooltips too; False when it has them already.

    On the window, not on the app: QApplication.setStyleSheet looks up every
    widget it ever styled and restyles each one together with all that is
    inside it, so a widget ten levels deep was styled ten times (3,500 times
    for 400 widgets, 300 ms). A window's own sheet reaches each one once:
    75 ms, and the same picture to the pixel. A window that is not a child
    of this one needs its own call."""
    app = QApplication.instance()
    if colours is not None and app.palette() != colours:
        app.setPalette(colours)
    if window.styleSheet() == sheet:
        return False
    if app.styleSheet():
        app.setStyleSheet("")
    window.setStyleSheet(sheet)
    return True


# ---------- which list the keys are in ----------

def mark_focus(old, new) -> None:
    """The table or tree the keys left goes quiet, the one they came to
    takes the strong selection with the accent bar. (A stylesheet's :focus
    reaches a list's rows by itself, but of a table only one cell.)"""
    for w, on in ((old, "false"), (new, "true")):
        try:
            if isinstance(w, (QTableView, QTreeView)) and (w.property("focused") or "false") != on:
                w.setProperty("focused", on)
                w.style().unpolish(w)           # this one widget only: 0.1 ms
                w.style().polish(w)
        except RuntimeError:                    # the page it was on is closed
            pass


_following = None               # the app that mark_focus is connected to


def follow_focus(app) -> None:
    """Keeps mark_focus told, from the app's first stylesheet on: the sheet
    draws what it marks, so whoever uses the one has the other."""
    global _following
    if app is not None and _following is not app:
        app.focusChanged.connect(mark_focus)
        _following = app
