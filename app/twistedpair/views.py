"""Content pages for the terminal UI: library lists, album, artist, playlist
and search pages, and the small dialogs they use.

Pages fetch from the daemon in worker threads and never talk to Spotify
directly. The app (ui.py) owns navigation, the global keys and the liked /
saved sets; pages expose `selected()` and a few actions the app calls.

Widgets here are built with their own short binding lists
(inherit_bindings=False): the app handles keys like left/right (seek) and
space (play) globally, and Textual would otherwise run the widget's binding
for the same key as well.
"""

import random
import time

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Input, ListView, OptionList, Static, Tree
from textual.widgets.option_list import Option

from textual.color import Color

from . import config, themes
from .client import DaemonDown, DaemonError

LIKED = "♥"
PLAYING = "▶"
ROW_BINDINGS = [
    Binding("enter", "select_cursor", show=False),
    Binding("up", "cursor_up", show=False),
    Binding("down", "cursor_down", show=False),
    Binding("pageup", "page_up", show=False),
    Binding("pagedown", "page_down", show=False),
    Binding("home", "scroll_top", show=False),
    Binding("end", "scroll_bottom", show=False),
]
SORTS = [None, "title", "artist", "album", "duration", "added"]    # None = the list's own order
SORT_NAMES = {None: "list order", "title": "title", "artist": "artist", "album": "album",
              "duration": "length", "added": "date added"}


def fmt_ms(ms) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"


def trunc(s: str, width: int) -> str:
    s = s or ""
    return s if len(s) <= width else s[:max(0, width - 1)] + "…"


def artist_names(x: dict) -> str:
    return ", ".join(a["name"] for a in x.get("artists") or [])


def list_width(width: int) -> int:
    """The width a list lays its columns out for."""
    return max(60, width or 100)


def ago(t: float, now: float = None) -> str:
    """'just now', '5 min ago', '3 h ago', 'yesterday', '4 days ago'."""
    s = max(0, (time.time() if now is None else now) - t)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    days = int(s // 86400)
    return "yesterday" if days == 1 else f"{days} days ago"


def when(t: float, now: float = None) -> str:
    """Short time of a play: '14:05' today, 'Tue' this week, '9 Nov' before."""
    now = time.time() if now is None else now
    lt, ln = time.localtime(t), time.localtime(now)
    if lt[:3] == ln[:3]:
        return time.strftime("%H:%M", lt)
    if now - t < 6 * 86400:
        return time.strftime("%a", lt)
    return f"{lt.tm_mday} {time.strftime('%b', lt)}"


def released(date: str, now: float = None) -> str:
    """'today', '3 days ago' for a release date 'YYYY-MM-DD' (or 'YYYY-MM')."""
    try:
        t = time.mktime(time.strptime(date[:10], "%Y-%m-%d" if len(date) >= 10 else "%Y-%m"))
    except ValueError:
        return date
    days = int(max(0, (time.time() if now is None else now) - t) // 86400)
    return "today" if days == 0 else "yesterday" if days == 1 else f"{days} days ago"


def plays(n: int) -> str:
    return f"{n} play" + ("" if n == 1 else "s")


# ---------- widgets ----------

class Accelerated:
    """Up/down (or j/k) in lists:
    - holding the key speeds up the longer it is held (key repeats arrive
      every ~30 ms, so a gap under REPEAT_GAP means "still held");
    - a fresh press at the last row goes to the first, and vice versa. A held
      key stops at the end instead of spinning round the list."""
    REPEAT_GAP = 0.15
    SPEEDS = ((0.6, 1), (1.5, 3), (3.0, 8), (float("inf"), 20))     # (held up to seconds, rows per press)

    _held_since = 0.0
    _last_press = 0.0

    def accel_step(self):
        """(rows to move, whether this is a fresh press rather than a repeat)"""
        now = time.monotonic()
        fresh = now - self._last_press > self.REPEAT_GAP
        if fresh:
            self._held_since = now
        self._last_press = now
        held = now - self._held_since
        return next(step for limit, step in self.SPEEDS if held < limit), fresh

    def step_position(self, pos: int, count: int, direction: int) -> int:
        """The new position after one press or repeat in `direction` (+1 down, -1 up)."""
        if count <= 0:
            return pos
        step, fresh = self.accel_step()
        if fresh and direction > 0 and pos >= count - 1:
            return 0
        if fresh and direction < 0 and pos <= 0:
            return count - 1
        return max(0, min(count - 1, pos + direction * step))


class WrapListView(Accelerated, ListView):
    """The sidebar: the same speed-up and wrap-around as the lists."""

    def action_cursor_down(self) -> None:
        if len(self.children):
            self.index = self.step_position(self.index or 0, len(self.children), 1)

    def action_cursor_up(self) -> None:
        if len(self.children):
            self.index = self.step_position(self.index or 0, len(self.children), -1)


class RowTable(Accelerated, DataTable, inherit_bindings=False):
    """The cursor bar shows only while the list has focus, so it is never
    mistaken for the playing track (which is marked in the accent colour)."""
    BINDINGS = ROW_BINDINGS

    def __init__(self, **kw):
        super().__init__(cursor_type="row", zebra_stripes=False, show_cursor=False, **kw)

    def on_focus(self) -> None:
        self.show_cursor = True

    def on_blur(self) -> None:
        self.show_cursor = False

    def action_cursor_down(self) -> None:
        self.move_cursor(row=self.step_position(self.cursor_row, self.row_count, 1))

    def action_cursor_up(self) -> None:
        self.move_cursor(row=self.step_position(self.cursor_row, self.row_count, -1))

    def keep_view(self, row: int, scroll_y: float) -> None:
        """After a redraw: cursor back on `row` and the list scrolled exactly
        where it was, instead of wherever the cursor would pull it."""
        if self.row_count:
            # Settle the new rows' size now (DataTable does it on idle, textual
            # 8.2.8), so the scroll lands in the same frame as the rows: scrolling
            # after the next refresh showed the list at the top for a moment.
            if self._require_update_dimensions:
                self._require_update_dimensions = False
                new_rows = self._new_rows.copy()
                self._new_rows.clear()
                self._update_dimensions(new_rows)
            self.move_cursor(row=min(max(row, 0), self.row_count - 1), animate=False, scroll=False)
            self.scroll_to(y=scroll_y, animate=False, immediate=True)


KEY_NAMES = {"space": "Space", "escape": "Esc", "enter": "Enter", "backspace": "Backspace", "tab": "Tab",
             "up": "Up", "down": "Down", "left": "Left", "right": "Right"}


def key_name(key: str) -> str:
    """A key as its keycap reads: "shift+left" -> "Shift Left", "A" -> "Shift A"."""
    mods, _, base = key.rpartition("+")
    if len(base) == 1 and base.isalpha() and base.isupper():
        mods = (mods + "+shift").strip("+")
    return " ".join([m.capitalize() for m in mods.split("+") if m] + [KEY_NAMES.get(base) or base.upper()])


def keycap_style(app) -> Style:
    """Keys are drawn as small caps: the page colour lifted towards the text."""
    cached = getattr(app, "_keycap", None)
    if cached and cached[0] == app.theme:
        return cached[1]
    v = app.get_css_variables()
    bg, fg = Color.parse(v["background"]), Color.parse(v["foreground"])
    style = Style(color=fg.hex, bgcolor=bg.blend(fg, 0.2).hex, bold=True)
    app._keycap = (app.theme, style)
    return style


def keycaps(app, keys) -> Text:
    t = Text()
    for i, k in enumerate(keys):
        if i:
            t.append(" ")
        t.append(f" {key_name(k)} ", style=keycap_style(app))
    return t


def key_items(app, items) -> list:
    """[(keys, what they do)] as Texts: the keycaps, then the words."""
    return [keycaps(app, keys) + Text(f" {label}") for keys, label in items if keys]


def key_line(app, items, gap: str = "   ") -> Text:
    return Text(gap).join(key_items(app, items))


def accent(app) -> str:
    """The theme's accent colour as a Rich colour (the now-playing title uses it too)."""
    theme = getattr(app, "current_theme", None)
    return getattr(theme, "accent", None) or "#ffa62b"


def _theme_colour(app, name: str, fallback: str) -> str:
    return getattr(getattr(app, "current_theme", None), name, None) or fallback


def section_colours(app) -> tuple:
    """(rows, playing) inside an open section (Home, Top): the section's
    title is the brightest accent, its rows are greyish (the foreground
    faded towards the background), and the playing song is the accent faded
    a little, so it sits between the two."""
    bg, fg = _theme_colour(app, "background", "#15171c"), _theme_colour(app, "foreground", "#d7dbe2")
    try:
        back = Color.parse(bg)
        return (Color.parse(fg).blend(back, 0.45).hex, Color.parse(accent(app)).blend(back, 0.3).hex)
    except Exception:
        return fg, accent(app)


class PlainTree(Accelerated, Tree, inherit_bindings=False):
    """A tree whose cursor line shows only while it has the focus (Textual
    keeps a faded cursor on a blurred tree: it read as a stale highlight after
    leaving the page)."""
    DEFAULT_CSS = """
    PlainTree > .tree--cursor { background: transparent; text-style: none; }
    """
    BINDINGS = [Binding("enter", "select_cursor", show=False), Binding("up", "cursor_up", show=False),
                Binding("down", "cursor_down", show=False)]

    def action_cursor_down(self) -> None:
        self.cursor_line = self.step_position(self.cursor_line, self.last_line + 1, 1)

    def action_cursor_up(self) -> None:
        self.cursor_line = self.step_position(self.cursor_line, self.last_line + 1, -1)


class FilterInput(Input):
    """The list filter: Esc clears and closes it (so does Backspace once it is
    empty), Enter goes back to the list."""
    BINDINGS = [Binding("escape", "close", show=False), Binding("backspace", "back_or_delete", show=False)]

    def action_close(self) -> None:
        self.value = ""
        self.display = False
        self.parent.focus_main()

    def action_back_or_delete(self) -> None:
        if self.value:
            self.action_delete_left()
        else:
            self.action_close()

    def on_input_submitted(self, event) -> None:
        event.stop()
        self.parent.focus_main()


# ---------- dialogs ----------

class TextPrompt(ModalScreen):
    DEFAULT_CSS = """
    TextPrompt { align: center middle; }
    TextPrompt > Vertical { width: 60; height: auto; }
    TextPrompt > Vertical > Static { color: $accent; text-style: bold; margin-bottom: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, title: str, value: str = ""):
        super().__init__()
        self.prompt_title, self.value = title, value

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text(self.prompt_title))
            yield Input(value=self.value)

    def on_input_submitted(self, event) -> None:
        self.dismiss(event.value.strip() or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmDialog(ModalScreen):
    """Yes/no question. y or Enter answers yes; n or Esc answers no."""
    DEFAULT_CSS = """
    ConfirmDialog { align: center middle; }
    ConfirmDialog > Static { width: 64; height: auto; }
    """
    BINDINGS = [Binding("y", "answer(True)", show=False), Binding("enter", "answer(True)", show=False),
                Binding("n", "answer(False)", show=False), Binding("escape", "answer(False)", show=False)]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        yield Static(Text(self.question + "\n\ny or Enter: yes      n or Esc: no"))

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)


def fit_list(screen, chrome: int) -> None:
    """Give a dialog's list a fixed height: all its rows, or as many as fit in
    90% of the window (then it scrolls and keeps the cursor in view; with
    height: auto it grew past the window and the cursor walked off screen).
    `chrome`: the rows the dialog uses around the list."""
    options = screen.query_one(OptionList)
    room = max(3, int(screen.app.size.height * 0.9) - chrome)
    options.styles.height = min(max(options.option_count, 1), room)
    if options.highlighted is not None:
        options.scroll_to_highlight()


MOVE_KEYS = {"w": -1, "up": -1, "s": 1, "down": 1}
PICK_KEYS = {"d", "right", "enter"}
CLOSE_KEYS = {"a", "left", "escape", "backspace"}


def menu_key(screen, event, close_keys=()) -> bool:
    """The hot keys inside a list dialog: W / S move, D / right pick, A /
    left / Esc / Backspace close, and the key that opened it closes it again.
    True if the key was used."""
    options = screen.query_one(OptionList)
    if event.key in ("w", "s"):
        options.action_cursor_up() if event.key == "w" else options.action_cursor_down()
    elif event.key in ("d", "right"):
        options.action_select()
    elif event.key in CLOSE_KEYS or event.key in close_keys or (event.character and event.character in close_keys):
        screen.dismiss(None)
    else:
        return False
    event.stop()
    event.prevent_default()
    return True


class MenuScreen(ModalScreen):
    """The item menu and the app menu: headings and entries. Dismissed with
    the chosen entry's value, or None."""
    DEFAULT_CSS = """
    MenuScreen { align: center middle; }
    MenuScreen > Vertical { width: 54; height: auto; }
    MenuScreen #menu-title { color: $accent; text-style: bold; margin-bottom: 1; }
    MenuScreen #menu-foot { color: $text-muted; margin-top: 1; }
    """

    def __init__(self, title: str, sections: list, close_keys=(), foot=None):
        """sections: [(heading or None, [(label, value)])]; foot: the key line"""
        super().__init__()
        self.menu_title = title
        self.sections = sections
        self.close_keys = set(close_keys)
        self.foot = foot
        self.values = []

    def compose(self) -> ComposeResult:
        options = []
        for heading, entries in self.sections:
            if heading:
                options.append(Option(Text(heading, style="bold"), disabled=True))
            for label, value in entries:
                options.append(Option(Text(("  " if heading else "") + label), id=str(len(self.values))))
                self.values.append(value)
        with Vertical():
            yield Static(Text(self.menu_title), id="menu-title")
            yield OptionList(*options)
            yield Static(self.foot or Text(""), id="menu-foot")

    CHROME = 6                  # padding, title, foot and the gaps between them

    def on_mount(self) -> None:
        options = self.query_one(OptionList)
        options.focus()
        options.highlighted = next((i for i in range(options.option_count)
                                    if not options.get_option_at_index(i).disabled), None)
        fit_list(self, self.CHROME)

    def on_resize(self, event) -> None:
        fit_list(self, self.CHROME)

    def on_option_list_option_selected(self, event) -> None:
        self.dismiss(self.values[int(event.option.id)])

    def on_key(self, event) -> None:
        menu_key(self, event, self.close_keys)


class ListPicker(ModalScreen):
    DEFAULT_CSS = """
    ListPicker { align: center middle; }
    ListPicker > Vertical { width: 60; height: auto; }
    ListPicker > Vertical > Static { color: $accent; text-style: bold; margin-bottom: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, title: str, options: list):
        """options: [(label, value)]"""
        super().__init__()
        self.picker_title = title
        self.values = [v for _, v in options]
        self.labels = [label for label, _ in options]

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text(self.picker_title))
            yield OptionList(*[Option(Text(label)) for label in self.labels])

    def on_mount(self) -> None:
        fit_list(self, 4)

    def on_resize(self, event) -> None:
        fit_list(self, 4)

    def on_option_list_option_selected(self, event) -> None:
        self.dismiss(self.values[event.option_index])

    def on_key(self, event) -> None:
        menu_key(self, event)

    def action_cancel(self) -> None:
        self.dismiss(None)


class NavTabs(Static, can_focus=True):
    """The page names in one row, for the layouts without a sidebar. Left /
    right (A / D) switch the page at once, down or open goes into its list;
    a click on a name opens that page. The app does the switching (goto,
    focus_page), so the sidebar stays the one record of the page shown."""
    DEFAULT_CSS = """
    NavTabs { height: 1; padding: 0 1; background: $background; }
    """
    SWITCH = {"left": -1, "a": -1, "right": 1, "d": 1}
    ENTER = {"down", "s", "enter"}

    def __init__(self, pages, **kw):
        super().__init__(**kw)
        self.pages = list(pages)          # [(key, name)]
        self.current = None
        self.spans = []                   # [(start, end, key)] of the names, for clicks

    def show(self, key: str) -> None:
        self.current = key
        self.draw()

    def draw(self) -> None:
        t, self.spans = Text(no_wrap=True, overflow="ellipsis"), []
        # in a narrow window, start further right so the current page stays in view
        width = max(10, self.size.width - 2)
        keys = [k for k, _ in self.pages]
        cur = keys.index(self.current) if self.current in keys else 0
        first = 0
        while first < cur and sum(len(n) + 3 for _, n in self.pages[first:cur + 1]) > width:
            first += 1
        for key, name in self.pages[first:]:
            if key == self.current:
                style = f"bold {accent(self.app)}" + (" underline" if self.has_focus else "")
            else:
                style = "dim"
            self.spans.append((len(t.plain), len(t.plain) + len(name) + 2, key))
            t.append(f" {name} ", style=style)
            t.append(" ")
        self.update(t)

    def on_focus(self) -> None:
        self.draw()

    def on_blur(self) -> None:
        self.draw()

    def on_resize(self, event) -> None:
        self.draw()

    def on_key(self, event) -> None:
        if event.key in self.SWITCH:
            keys = [k for k, _ in self.pages]
            i = keys.index(self.current) if self.current in keys else 0
            self.app.goto(keys[(i + self.SWITCH[event.key]) % len(keys)])
        elif event.key in self.ENTER:
            self.app.focus_page()
        else:
            return
        event.stop()
        event.prevent_default()

    def on_click(self, event) -> None:
        x = event.x - 1                    # minus the left padding
        key = next((k for start, end, k in self.spans if start <= x < end), None)
        if key:
            self.app.goto(key)
            self.focus()


class LayoutPicker(ModalScreen):
    """Every layout, tried on as the cursor reaches it: open keeps it, back
    puts the old one back. Docked on the right so the layout shows beside it."""
    DEFAULT_CSS = """
    LayoutPicker { align: right top; background: $background 0%; }
    LayoutPicker > Vertical { width: 46; height: 100%; }
    LayoutPicker #layout-title { color: $accent; text-style: bold; margin-bottom: 1; }
    LayoutPicker OptionList { height: 1fr; }
    LayoutPicker #layout-foot { color: $text-muted; margin-top: 1; }
    """
    PREVIEW_WAIT = 0.03

    def __init__(self, layouts, current: str, try_on, foot):
        """layouts: [(key, name, what it looks like)]; try_on(key) shows one."""
        super().__init__()
        self.layouts = layouts
        self.original = current
        self.try_on = try_on
        self.foot = foot
        self.preview_timer = None

    def compose(self) -> ComposeResult:
        options = []
        for key, name, desc in self.layouts:
            options.append(Option(Text(name, style="bold") + Text("\n" + desc, style="dim"), id=key))
        with Vertical():
            yield Static(Text("Layout"), id="layout-title")
            yield OptionList(*options)
            yield Static(self.foot, id="layout-foot")

    def on_mount(self) -> None:
        ol = self.query_one(OptionList)
        ol.focus()
        ol.highlighted = next((i for i, (k, _, _) in enumerate(self.layouts) if k == self.original), 0)

    def on_option_list_option_highlighted(self, event) -> None:
        key = event.option.id
        if self.preview_timer:
            self.preview_timer.stop()
        self.preview_timer = self.set_timer(self.PREVIEW_WAIT, lambda: self.try_on(key))

    def on_option_list_option_selected(self, event) -> None:
        if self.preview_timer:
            self.preview_timer.stop()
        self.dismiss(event.option.id)

    def on_key(self, event) -> None:
        ol = self.query_one(OptionList)
        if event.key in ("w", "s"):
            ol.action_cursor_up() if event.key == "w" else ol.action_cursor_down()
        elif event.key in ("d", "right"):
            ol.action_select()
        elif event.key in CLOSE_KEYS:
            if self.preview_timer:
                self.preview_timer.stop()
            self.try_on(self.original)
            self.dismiss(None)
        else:
            return
        event.stop()
        event.prevent_default()


class ThemePicker(ModalScreen):
    """Every theme, tried on as the cursor reaches it: open keeps it, back
    puts the old one back. The like key stars a theme into Favourites, the
    search key types a filter, Random tries any theme (or a favourite)."""
    DEFAULT_CSS = """
    ThemePicker { align: right top; background: $background 0%; }
    ThemePicker > Vertical { width: 44; height: 100%; }
    ThemePicker #theme-title { color: $accent; text-style: bold; }
    ThemePicker Input, ThemePicker Input:focus { border: none; height: 1; padding: 0; margin-bottom: 1;
                                                 background: $panel; }
    ThemePicker OptionList { height: 1fr; }
    ThemePicker #theme-foot { color: $text-muted; margin-top: 1; }
    """
    PREVIEW_WAIT = 0.03         # a held key only shows the theme it stops on

    def __init__(self, foot, like_keys=(), search_keys=()):
        super().__init__()
        self.foot = foot
        self.like_keys = set(like_keys)
        self.search_keys = set(search_keys)
        self.favourites = []
        self.original = None
        self.preview_timer = None

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text("Theme"), id="theme-title")
            yield Input(placeholder="filter by name")
            yield OptionList()
            yield Static(self.foot, id="theme-foot")

    def on_mount(self) -> None:
        self.original = self.app.theme
        self.favourites = [n for n in self.app.cfg.get("favourite_themes", []) if n in self.app.available_themes]
        self.build(keep=self.app.theme)
        self.query_one(OptionList).focus()

    def build(self, keep=None) -> None:
        """The rows for the filter typed, the cursor on `keep` (a theme name)."""
        q = self.query_one(Input).value.strip().lower()
        match = (lambda n: q in themes.label(n).lower()) if q else (lambda n: True)
        options = [Option(Text("Random theme"), id="random:all")]
        if self.favourites:
            options.append(Option(Text("Random favourite"), id="random:fav"))
        sections = ([("Favourites", self.favourites)] if self.favourites else []) + themes.groups(self.app)
        for heading, names in sections:
            shown = [n for n in names if match(n)]
            if not shown:
                continue
            options.append(Option(Text(heading, style="bold"), disabled=True))
            fav_section = heading == "Favourites"
            for n in shown:
                label = Text("  " + themes.label(n))
                if n in self.favourites and not fav_section:
                    label.append("  favourite", style="dim")
                options.append(Option(label, id=("fav:" if fav_section else "theme:") + n))
        ol = self.query_one(OptionList)
        ol.clear_options()
        ol.add_options(options)
        target = next((i for i, o in enumerate(options) if o.id == f"theme:{keep}"), None)
        if target is None:
            target = next((i for i, o in enumerate(options) if o.id and o.id.startswith(("theme:", "fav:"))), 0)
        ol.highlighted = target
        ol.scroll_to_highlight(top=False)

    def theme_at(self, index):
        if index is None:
            return None
        oid = self.query_one(OptionList).get_option_at_index(index).id or ""
        return oid.split(":", 1)[1] if oid.startswith(("theme:", "fav:")) else None

    def on_option_list_option_highlighted(self, event) -> None:
        name = self.theme_at(event.option_index)
        if name and name != self.app.theme:
            if self.preview_timer:
                self.preview_timer.stop()
            self.preview_timer = self.set_timer(self.PREVIEW_WAIT, lambda: self.try_on(name))

    def try_on(self, name: str) -> None:
        self.preview_timer = None
        self.app.theme = name

    def on_option_list_option_selected(self, event) -> None:
        oid = event.option.id or ""
        if oid.startswith("random:"):
            pool = self.favourites if oid == "random:fav" else [n for _, names in themes.groups(self.app)
                                                                 for n in names]
            pool = [n for n in pool if n != self.app.theme] or pool
            name = random.choice(pool)
            self.app.theme = name
            self.build(keep=name)
            return
        name = self.theme_at(event.option_index)
        if name:
            if self.preview_timer:
                self.preview_timer.stop()
            self.app.theme = name
            self.dismiss(name)

    def toggle_favourite(self) -> None:
        name = self.theme_at(self.query_one(OptionList).highlighted)
        if not name:
            return
        if name in self.favourites:
            self.favourites.remove(name)
        else:
            self.favourites.append(name)
        self.app.cfg["favourite_themes"] = list(self.favourites)
        config.update(favourite_themes=list(self.favourites))
        self.build(keep=name)

    def cancel(self) -> None:
        if self.preview_timer:
            self.preview_timer.stop()
        self.app.theme = self.original
        self.dismiss(None)

    def on_input_changed(self, event) -> None:
        self.build(keep=self.app.theme)

    def on_input_submitted(self, event) -> None:
        self.query_one(OptionList).focus()

    def on_key(self, event) -> None:
        box = self.query_one(Input)
        k, c = event.key, event.character
        if box.has_focus:
            if k == "escape":
                if box.value:
                    box.value = ""
                else:
                    self.query_one(OptionList).focus()
            elif k in ("down", "up"):
                self.query_one(OptionList).focus()
            else:
                return
        elif k in ("w", "s"):
            ol = self.query_one(OptionList)
            ol.action_cursor_up() if k == "w" else ol.action_cursor_down()
        elif k in ("d", "right"):
            self.query_one(OptionList).action_select()
        elif k in CLOSE_KEYS:
            self.cancel()
        elif k in self.like_keys or (c and c in self.like_keys):
            self.toggle_favourite()
        elif k in self.search_keys or (c and c in self.search_keys):
            box.focus()
        else:
            return
        event.stop()
        event.prevent_default()


# ---------- pages ----------

class ContentPane(Vertical):
    """The pane the pages live in. While the focus is inside it (a list, a
    search box) it carries the class "inside", and its title (the page name on
    its top line) takes the accent colour: the way to see you are in the page
    rather than on the page names."""

    def mark(self) -> None:
        # from the real focus: the blur of one child and the focus of the next
        # arrive in either order
        focused = self.app.focused
        self.set_class(focused is not None and self in focused.ancestors, "inside")

    def on_descendant_focus(self, event) -> None:
        self.mark()

    def on_descendant_blur(self, event) -> None:
        self.mark()


class Page(Vertical):
    """Base page: optional header line, message line, and a main widget."""
    DEFAULT_CSS = """
    Page { height: 1fr; }
    Page .header { color: $text-muted; height: auto; }
    Page .message { color: $text-muted; height: auto; padding: 1 0; }
    Page DataTable, Page Tree { height: 1fr; }
    """

    def __init__(self, title: str):
        super().__init__()
        self.page_title = title
        self.loaded = False

    def rebuild_quietly(self) -> None:
        """Rebuild for a new width with the screen held still, so the list
        changes in one frame (minimizing or maximizing made it blink)."""
        with self.app.batch_update():
            self.rebuild()

    def compose(self) -> ComposeResult:
        yield Static(classes="header")
        yield Static(classes="message")
        yield from self.compose_main()

    def compose_main(self):
        return []

    def on_mount(self) -> None:
        self.set_header("")
        self.set_message("Loading...")
        self.load()

    def set_header(self, text) -> None:
        h = self.query_one(".header", Static)
        h.update(text if isinstance(text, Text) else Text(text or ""))
        h.display = bool(text)

    def set_message(self, text: str) -> None:
        m = self.query_one(".message", Static)
        m.update(Text(text or ""))
        m.display = bool(text)

    # loading runs in a thread; populate() runs on the UI thread
    def load(self) -> None:
        self.run_worker(self._load, thread=True, exclusive=True, group="load")

    def _load(self) -> None:
        try:
            data = self.fetch()
        except DaemonDown:
            # Usually it is starting up (the app starts it when it opens).
            # Try again until it answers; the page fills in by itself.
            self.app.call_from_thread(self.set_message, "Waiting for the background player...")
            self.app.call_from_thread(self.set_timer, 1.0, self.load)
        except DaemonError as e:
            self.app.call_from_thread(self.set_message, f"Could not load this page: {e}")
        else:
            self.app.call_from_thread(self._populated, data)

    def _populated(self, data) -> None:
        self.loaded = True
        self.set_message("")
        self.populate(data)
        if self in self.app.stack:
            self.app.update_breadcrumb()        # album / artist names arrive with the data

    def fetch(self):
        return None

    def populate(self, data) -> None:
        pass

    def daemon_get(self, path: str):
        return self.app.api_get(path)

    # hooks the app calls
    def main_widget(self):
        return None

    def focus_main(self) -> None:
        w = self.main_widget()
        if w is not None:
            w.focus()

    def selected(self):
        """(kind, object) under the cursor: kind is track, album, artist, playlist; or (None, None)."""
        return None, None

    def page_item(self):
        """(kind, object) the page itself is about (album, artist, playlist), or (None, None)."""
        return None, None

    def refresh_markers(self) -> None:
        pass


class TextPage(Page):
    def __init__(self, title: str, text: str):
        super().__init__(title)
        self.text = text

    def on_mount(self) -> None:
        self.set_header("")
        self.set_message(self.text)


# ---------- track lists ----------

class TrackListPage(Page):
    """A sortable, filterable track list. Subclasses supply fetch() returning
    the tracks, and optionally a context URI (playlist, album, Liked Songs)."""
    DEFAULT_CSS = """
    TrackListPage FilterInput { height: 3; display: none; }
    """

    TIME_LABEL, TIME_WIDTH = "time", 5      # the last column: a song's length unless a subclass says otherwise

    def __init__(self, title: str):
        super().__init__(title)
        self.tracks = []
        self.view = []              # indices into self.tracks, in display order
        self.context_uri = None
        self.editable = False       # own playlist: remove and reorder allowed
        self.sort = None
        self.reverse = False
        self._rebuild_timer = None

    def compose_main(self):
        yield FilterInput(placeholder="filter: type to narrow the list, Esc clears")
        yield RowTable()

    def main_widget(self):
        return self.query_one(RowTable)

    def set_tracks(self, tracks: list) -> None:
        self.tracks = tracks
        self.rebuild()
        if not tracks:
            self.set_message("Nothing here yet.")

    # ----- view -----

    def filter_text(self) -> str:
        f = self.query_one(FilterInput)
        return f.value.strip().lower() if f.display else ""

    def is_reordered(self) -> bool:
        return self.sort is not None or bool(self.filter_text())

    def compute_view(self) -> list:
        q = self.filter_text()
        idx = [i for i, t in enumerate(self.tracks)
               if not q or q in f"{t['name']} {artist_names(t)} {t['album']['name']}".lower()]
        if self.sort:
            keyf = {
                "title": lambda i: self.tracks[i]["name"].lower(),
                "artist": lambda i: artist_names(self.tracks[i]).lower(),
                "album": lambda i: self.tracks[i]["album"]["name"].lower(),
                "duration": lambda i: self.tracks[i]["duration"],
                "added": lambda i: self.tracks[i].get("added_at") or "",
            }[self.sort]
            idx.sort(key=keyf, reverse=self.reverse)
        elif self.reverse:
            idx.reverse()
        return idx

    def rebuild(self) -> None:
        table = self.query_one(RowTable)
        keep = self.view[table.cursor_row] if self.view and 0 <= table.cursor_row < len(self.view) else None
        scroll = table.scroll_y
        self.view = self.compute_view()
        width = self._built_width = list_width(self.size.width)
        rest = max(30, width - 26)
        w_title, w_artist = int(rest * 0.40), int(rest * 0.27)
        w_album = rest - w_title - w_artist
        arrow = " ▼" if self.reverse else " ▲"

        def label(name, key):
            return name + (arrow if self.sort == key else "")

        self._widths = (w_title, w_artist, w_album)
        table.clear(columns=True)
        table.add_column("#", width=4, key="num")
        table.add_column(label("title", "title"), width=w_title, key="title")
        table.add_column(label("artist", "artist"), width=w_artist, key="artist")
        table.add_column(label("album", "album"), width=w_album, key="album")
        table.add_column(label(self.TIME_LABEL, "duration"), width=self.TIME_WIDTH, key="time")
        table.add_column(LIKED, width=1, key="liked")
        liked = self.app.saved["tracks"]
        playing = self.app.now_uri()
        playing_row = None
        self._shown = {}
        for row, i in enumerate(self.view):
            state = self.marker_state(i, playing, liked)
            self._shown[i] = state
            if state[0]:
                playing_row = row
            table.add_row(*self.cells(i, *state), key=str(i))
        if not table.has_focus and playing_row is not None:
            # not browsing this list: bring the playing track into view
            table.move_cursor(row=playing_row, animate=False)
            self.center_row(playing_row)
        elif keep is not None and keep in self.view:
            # browsing: stay exactly where the user is (a song change must not scroll the list)
            table.keep_view(self.view.index(keep), scroll)
        self._sort_note = "" if not self.sort and not self.reverse else \
            f"sorted by {SORT_NAMES[self.sort]}{' (reversed)' if self.reverse else ''}"
        self.update_sort_note(self._sort_note)

    def update_sort_note(self, note: str) -> None:
        pass

    COLUMNS = ("num", "title", "artist", "album", "time", "liked")

    def marker_state(self, i: int, playing, liked) -> tuple:
        t = self.tracks[i]
        return t["uri"] == playing, t["id"] in liked

    def cells(self, i: int, is_playing: bool, is_liked: bool) -> list:
        t = self.tracks[i]
        w_title, w_artist, w_album = self._widths
        if is_playing:
            hot = f"bold {accent(self.app)}"
            num, s_main, s_dim = PLAYING, hot, hot
        else:
            num, s_main, s_dim = str(i + 1), "dim" if t.get("is_local") else "", "dim"
        return [Text(num, style=s_dim), Text(trunc(t["name"], w_title), style=s_main),
                Text(trunc(artist_names(t), w_artist), style=s_main),
                Text(trunc(t["album"]["name"], w_album), style=s_dim),
                Text(self.time_cell(t), style=s_dim), Text(LIKED if is_liked else "")]

    def time_cell(self, t: dict) -> str:
        return fmt_ms(t["duration"])

    def update_markers(self) -> None:
        """A song change or a like: rewrite only the rows whose marker changed,
        in place. A full rebuild would redraw every row and flicker."""
        table = self.query_one(RowTable)
        liked, playing = self.app.saved["tracks"], self.app.now_uri()
        playing_row = None
        for row, i in enumerate(self.view):
            state = self.marker_state(i, playing, liked)
            if state[0]:
                playing_row = row
            if self._shown.get(i) != state:
                self._shown[i] = state
                for col, cell in zip(self.COLUMNS, self.cells(i, *state)):
                    table.update_cell(str(i), col, cell)
        if not table.has_focus and playing_row is not None and playing_row != table.cursor_row:
            table.move_cursor(row=playing_row, animate=False)       # not browsing: follow the song
            self.center_row(playing_row)
        self.update_sort_note(getattr(self, "_sort_note", ""))      # e.g. the album's "saved" mark

    def center_row(self, row: int) -> None:
        """Scroll so `row` sits in the middle of the list (rows are one line tall)."""
        table = self.query_one(RowTable)

        def scroll():
            table.scroll_to(y=max(0, row - max(1, table.size.height - 1) // 2), animate=False)
        self.call_after_refresh(scroll)

    def refresh_markers(self) -> None:
        if self.loaded and getattr(self, "_shown", None) is not None:
            self.update_markers()

    def on_resize(self, event) -> None:
        # Only a new width changes the columns. A page shown again gets a resize
        # at the same width (hidden pages have none), and rebuilding then made
        # the list blink every time it came into view.
        if self.loaded and event.size.width and list_width(event.size.width) != getattr(self, "_built_width", None):
            self.rebuild_quietly()

    def on_input_changed(self, event) -> None:
        if isinstance(event.input, FilterInput):
            self.rebuild()

    # ----- actions the app calls -----

    def show_filter(self) -> None:
        f = self.query_one(FilterInput)
        f.display = True
        f.focus()

    def cycle_sort(self) -> None:
        self.sort = SORTS[(SORTS.index(self.sort) + 1) % len(SORTS)]
        self.rebuild()

    def toggle_reverse(self) -> None:
        self.reverse = not self.reverse
        self.rebuild()

    def current_index(self):
        table = self.query_one(RowTable)
        if self.view and 0 <= table.cursor_row < len(self.view):
            return self.view[table.cursor_row]
        return None

    def selected(self):
        i = self.current_index()
        return ("track", self.tracks[i]) if i is not None else (None, None)

    def on_data_table_row_selected(self, event) -> None:
        event.stop()
        i = self.current_index()
        if i is not None:
            self.play_from(i)

    def play_from(self, i: int) -> None:
        t = self.tracks[i]
        if t.get("is_local"):
            self.app.flash("local files cannot be played here")
            return
        self.app.show_pending_track(t)          # on screen at once; the player follows in about a second
        if self.context_uri and not self.is_reordered():
            self.app.send("play_context", {"context_uri": self.context_uri, "offset_uri": t["uri"]})
            return
        # sorted or filtered: play exactly what is on screen, from this row (by
        # position: the same song can be on the list twice, e.g. in History)
        playable = [j for j in self.view if not self.tracks[j].get("is_local")]
        start = playable.index(i)
        self.app.send("play_context", {"uris": [self.tracks[j]["uri"] for j in playable[start:start + 100]],
                                       "offset": 0})

    def remove_selected(self) -> None:
        i = self.current_index()
        if not self.editable or i is None:
            self.app.flash("only tracks in your own playlists can be removed")
            return
        track = self.tracks[i]
        uri, name = track["uri"], track["name"]
        positions = [k for k, t in enumerate(self.tracks) if t["uri"] == uri]
        copies = f"\nIt is in this playlist {len(positions)} times; Spotify removes every copy." \
            if len(positions) > 1 else ""
        pid = self.page_item()[1]["id"]

        def done(_):
            self.tracks = [t for t in self.tracks if t["uri"] != uri]
            self.rebuild()
            self.app.last_removal = {"page": self, "id": pid, "uri": uri, "track": track,
                                     "positions": positions, "playlist": self.page_title}
            menu = self.app.keymap.get("app_menu", ["g"])[0]
            self.app.flash(f"removed from {self.page_title}: {name}   (undo it in the menu: {menu})")

        def confirmed(yes):
            if yes:
                self.app.library_action({"op": "remove_items", "id": pid, "uris": [uri]}, then=done)
        self.app.push_screen(ConfirmDialog(f"Remove \"{name}\" from {self.page_title}?{copies}"), confirmed)

    def restore(self, track: dict, positions: list) -> None:
        """Put an undone removal back into the list on screen."""
        for pos in sorted(positions):
            self.tracks.insert(min(pos, len(self.tracks)), track)
        self.rebuild()

    def move_selected(self, delta: int) -> None:
        i = self.current_index()
        if not self.editable or i is None:
            self.app.flash("only tracks in your own playlists can be moved")
            return
        if self.is_reordered():
            self.app.flash("clear the sort and filter first (, cycles back to list order)")
            return
        j = i + delta
        if not 0 <= j < len(self.tracks):
            return
        self.tracks[i], self.tracks[j] = self.tracks[j], self.tracks[i]     # show it at once
        self.rebuild()
        self.query_one(RowTable).move_cursor(row=self.view.index(j), animate=False)

        def failed(msg):
            self.tracks[i], self.tracks[j] = self.tracks[j], self.tracks[i]
            self.rebuild()
            self.app.flash(msg)
        self.app.library_action({"op": "move_item", "id": self.page_item()[1]["id"], "from": i, "to": j},
                                on_error=failed)


class LikedPage(TrackListPage):
    def __init__(self):
        super().__init__("Liked Songs")
        self.context_uri = "liked"          # the daemon turns this into the collection context

    def fetch(self):
        return self.daemon_get("/api/library/liked")["items"]

    def populate(self, tracks) -> None:
        self.set_header(f"{len(tracks)} songs")
        self.set_tracks(tracks)

    def update_sort_note(self, note: str) -> None:
        self.set_header(f"{len(self.tracks)} songs" + (f"   ({note})" if note else ""))


class PlaylistPage(TrackListPage):
    def __init__(self, playlist: dict):
        super().__init__(playlist["name"])
        self.playlist = playlist
        self.readable = True

    def fetch(self):
        return self.daemon_get(f"/api/playlist/{self.playlist['id']}")

    def populate(self, d) -> None:
        self.playlist = d["playlist"] or self.playlist
        self.page_title = self.playlist["name"]
        self.context_uri = self.playlist["uri"]
        self.editable = self.playlist["own"] or self.playlist["collaborative"]
        self.readable = d["readable"]
        self.update_sort_note("")
        if not self.readable:
            self.set_message("Spotify does not let this app list other people's playlists, "
                             "but it can play them as a whole.")
            table = self.query_one(RowTable)
            table.clear(columns=True)
            table.add_column("", width=40)
            table.add_row(Text(f"{PLAYING}  Play the whole playlist", style="bold"))
            return
        self.set_tracks(d["tracks"])

    def rebuild(self) -> None:
        if self.readable:
            super().rebuild()

    def on_data_table_row_selected(self, event) -> None:
        if self.readable:
            super().on_data_table_row_selected(event)
        else:
            event.stop()
            self.play_whole()

    def selected(self):
        return super().selected() if self.readable else (None, None)

    def update_sort_note(self, note: str) -> None:
        p = self.playlist
        owner = "yours" if p.get("own") else f"by {p.get('owner_name')}"
        self.set_header(f"Playlist, {owner}, {len(self.tracks) if self.readable else p.get('total') or '?'} tracks"
                        + (f"   ({note})" if note else ""))

    def play_whole(self) -> None:
        self.app.send("play_context", {"context_uri": self.playlist["uri"]})

    def page_item(self):
        return "playlist", self.playlist


class AlbumPage(TrackListPage):
    def __init__(self, album: dict):
        super().__init__(album.get("name") or "Album")
        self.album = album

    def fetch(self):
        return self.daemon_get(f"/api/album/{self.album['id']}")

    def populate(self, d) -> None:
        self.album = d["album"]
        self.page_title = self.album["name"]
        self.context_uri = self.album["uri"]
        self.update_sort_note("")
        self.set_tracks(d["tracks"])

    def update_sort_note(self, note: str) -> None:
        a = self.album
        saved = f"   {LIKED} saved" if a.get("id") in self.app.saved["albums"] else ""
        self.set_header(f"{a.get('type', 'album').capitalize()} by {artist_names(a)}, {a.get('year')}, "
                        f"{a.get('total_tracks')} tracks{saved}" + (f"   ({note})" if note else ""))

    def page_item(self):
        return "album", self.album


# ---------- mixed lists: albums, artists, search results, artist page ----------

class EntityListPage(Page):
    """Rows of different kinds: ("header", text), ("more", section), ("track" |
    "album" | "artist" | "playlist", object), ("text", {"name", "note"}) shown
    but not openable, ("choice", {"label", "do"}) where Enter calls do(),
    ("section", {"key", "title", "size", "open"}): a heading Enter opens and
    closes (see section_rows). An object's "note" replaces the last column
    (e.g. "2 min ago", "31 plays"). Enter on a song plays its own section (the
    songs between two headings)."""

    def __init__(self, title: str):
        super().__init__(title)
        self.rows = []
        self._rebuild_timer = None
        self.open_sections = set()      # keys of the open sections; all start closed
        self.sections = []              # the last section_rows() input, redrawn when one opens or closes

    def compose_main(self):
        yield RowTable()

    def section_rows(self, sections: list) -> None:
        """Show collapsible sections: [(key, title, size text, item rows, text
        when empty)]. Each is one heading row; its items show only while it is
        open."""
        self.sections = sections
        rows = []
        self.section_items = set()      # row numbers inside an open section: drawn with the tint
        for key, title, size, items, empty in sections:
            is_open = key in self.open_sections
            rows.append(("section", {"key": key, "title": title, "size": size if items else "empty",
                                     "open": is_open}))
            if is_open:
                self.section_items.update(range(len(rows), len(rows) + len(items)))
                rows += items or [("message", empty)]
        self.set_rows(rows)

    def toggle_section(self, key) -> None:
        self.open_sections ^= {key}
        self.section_rows(self.sections)

    def main_widget(self):
        return self.query_one(RowTable)

    def rebuild(self) -> None:
        table = self.query_one(RowTable)
        keep, scroll = table.cursor_row, table.scroll_y
        width = self._built_width = list_width(self.size.width)
        rest = max(30, width - 20)
        w_name = int(rest * 0.45)
        self._widths = (w_name, int(rest * 0.35), rest - w_name - int(rest * 0.35))
        table.clear(columns=True)
        for key, label, w in zip(self.COLUMNS, ("", "name", "", "", LIKED), (1, *self._widths, 1)):
            table.add_column(label, width=w, key=key)
        self._shown = {}
        for n in range(len(self.rows)):
            state = self.marker_state(n)
            self._shown[n] = state
            table.add_row(*self.cells(n, *state), key=str(n))
        table.keep_view(keep, scroll)

    COLUMNS = ("mark", "name", "by", "extra", "liked")

    def marker_state(self, n: int) -> tuple:
        """(playing, in the library) for row n; changes here are drawn in place."""
        kind, x = self.rows[n]
        bucket = {"track": "tracks", "album": "albums", "artist": "artists"}.get(kind)
        playing = kind == "track" and x["uri"] == self.app.now_uri()
        return playing, bool(bucket) and x["id"] in self.app.saved[bucket]

    def cells(self, n: int, is_playing: bool, is_liked: bool) -> list:
        kind, x = self.rows[n]
        w_name, w_by, w_extra = self._widths
        if kind == "header":
            return ["", Text(x, style="bold"), "", "", ""]
        if kind == "section":           # the brightest thing in its group (see section_colours)
            hot = f"bold {accent(self.app)}"
            return [Text("▾" if x["open"] else "▸", style=hot), Text(trunc(x["title"], w_name), style=hot),
                    Text(x["size"], style="dim"), Text("Enter closes" if x["open"] else "Enter opens", style="dim"),
                    ""]
        if kind == "more":
            return ["", Text("more...", style="italic dim"), "", "", ""]
        if kind == "choice":
            return ["", Text(trunc(x["label"], w_name + w_by), style="italic"), "", "", ""]
        if kind == "message":
            return ["", Text(trunc(x, w_name + w_by), style="dim italic"), "", "", ""]
        by, extra = "", ""
        if n in getattr(self, "section_items", ()):
            rows_colour, playing_colour = section_colours(self.app)
            style = f"bold {playing_colour}" if is_playing else rows_colour
        else:
            style = f"bold {accent(self.app)}" if is_playing else ""
        if kind == "track":
            by, extra = artist_names(x), fmt_ms(x["duration"])
        elif kind == "album":
            by, extra = artist_names(x), f"{x.get('year') or ''} {x.get('type') or ''}".strip()
        elif kind == "artist":
            by = ", ".join(x.get("genres") or [])[:200]
        elif kind == "playlist":
            by = f"by {x.get('owner_name')}"
            extra = f"{x['total']} tracks" if x.get("total") is not None else ""
        if x.get("note") is not None:
            extra = x["note"]
        return [Text(PLAYING if is_playing else "", style=style or "bold"), Text(trunc(x["name"], w_name), style=style),
                Text(trunc(by, w_by), style=style or "dim"), Text(trunc(extra, w_extra), style=style or "dim"),
                Text(LIKED if is_liked else "")]

    def refresh_markers(self) -> None:
        """Song change or like: rewrite only the rows whose marker changed."""
        if not self.loaded or getattr(self, "_shown", None) is None:
            return
        table = self.query_one(RowTable)
        for n in range(len(self.rows)):
            state = self.marker_state(n)
            if self._shown.get(n) != state:
                self._shown[n] = state
                for col, cell in zip(self.COLUMNS, self.cells(n, *state)):
                    table.update_cell(str(n), col, cell)

    def on_resize(self, event) -> None:
        # Only a new width changes the columns. A page shown again gets a resize
        # at the same width (hidden pages have none), and rebuilding then made
        # the list blink every time it came into view.
        if self.loaded and event.size.width and list_width(event.size.width) != getattr(self, "_built_width", None):
            self.rebuild_quietly()

    def current_row(self):
        table = self.query_one(RowTable)
        return self.rows[table.cursor_row] if 0 <= table.cursor_row < len(self.rows) else (None, None)

    def selected(self):
        kind, x = self.current_row()
        return (kind, x) if kind in ("track", "album", "artist", "playlist") else (None, None)

    def on_data_table_row_selected(self, event) -> None:
        event.stop()
        kind, x = self.current_row()
        if kind == "track":
            n = self.query_one(RowTable).cursor_row
            heads = ("header", "section")
            lo = max((i for i in range(n) if self.rows[i][0] in heads), default=-1) + 1
            hi = next((i for i in range(n + 1, len(self.rows)) if self.rows[i][0] in heads), len(self.rows))
            section = [i for i in range(lo, hi) if self.rows[i][0] == "track"]
            start = section.index(n)
            self.app.show_pending_track(x)
            self.app.send("play_context", {"uris": [self.rows[i][1]["uri"] for i in section[start:start + 100]],
                                           "offset": 0})
        elif kind == "choice":
            x["do"]()
        elif kind == "section":
            self.toggle_section(x["key"])
        elif kind == "album":
            self.app.push_page(AlbumPage(x))
        elif kind == "artist":
            self.app.push_page(ArtistPage(x))
        elif kind == "playlist":
            self.app.push_page(PlaylistPage(x))
        elif kind == "more":
            self.load_more(x)

    def load_more(self, section) -> None:
        pass

    @staticmethod
    def _ident(row) -> tuple:
        kind, x = row
        if kind == "section":
            return kind, x["key"], x["open"]
        return kind, (x.get("uri") or x.get("name") or x.get("label")) if isinstance(x, dict) else x

    def set_rows(self, rows: list) -> None:
        """Show rows; when only their notes changed (a page reloading itself),
        rewrite those cells in place instead of redrawing the list."""
        same = getattr(self, "_shown", None) is not None and len(rows) == len(self.rows) and \
            all(self._ident(a) == self._ident(b) for a, b in zip(rows, self.rows))
        old, self.rows = self.rows, rows
        if not same:
            self.rebuild()
            return
        table = self.query_one(RowTable)
        for n, (a, b) in enumerate(zip(old, rows)):
            if a != b:
                state = self.marker_state(n)
                self._shown[n] = state
                for col, cell in zip(self.COLUMNS, self.cells(n, *state)):
                    table.update_cell(str(n), col, cell)


class SavedAlbumsPage(EntityListPage):
    def __init__(self):
        super().__init__("Albums")

    def fetch(self):
        return self.daemon_get("/api/library/albums")["items"]

    def populate(self, albums) -> None:
        self.set_header(f"{len(albums)} saved albums")
        self.rows = [("album", a) for a in albums]
        self.rebuild()
        if not albums:
            self.set_message("No saved albums yet. y on an album saves it.")


class FollowedArtistsPage(EntityListPage):
    def __init__(self):
        super().__init__("Artists")

    def fetch(self):
        return self.daemon_get("/api/library/artists")["items"]

    def populate(self, artists) -> None:
        self.set_header(f"{len(artists)} artists you follow")
        self.rows = [("artist", a) for a in artists]
        self.rebuild()


class ArtistPage(EntityListPage):
    def __init__(self, artist: dict):
        super().__init__(artist.get("name") or "Artist")
        self.artist = artist
        self.albums_total = 0

    def fetch(self):
        return self.daemon_get(f"/api/artist/{self.artist['id']}")

    def populate(self, d) -> None:
        self.artist = d["artist"]
        self.page_title = self.artist["name"]
        self.albums_total = d["albums_total"]
        self.update_header()
        self.rows = []
        if d["tracks"]:
            self.rows += [("header", "Tracks (from search; Spotify gives this app no top tracks)")]
            self.rows += [("track", t) for t in d["tracks"]]
        if d.get("albums_limited"):
            hours = max(1, round(d["albums_limited"] / 3600))
            self.rows += [("header", "Releases"),
                          ("message", f"Spotify is limiting this list for this app right now; "
                                      f"try again in about {hours} h. The songs above work.")]
        else:
            self.rows += [("header", f"Releases ({self.albums_total})")] + [("album", a) for a in d["albums"]]
            if len(d["albums"]) < self.albums_total:
                self.rows.append(("more", "albums"))
        self.rebuild()

    def update_header(self) -> None:
        genres = ", ".join(self.artist.get("genres") or [])
        following = f"   {LIKED} following" if self.artist["id"] in self.app.saved["artists"] else ""
        self.set_header(f"Artist{': ' + genres if genres else ''}{following}")

    def refresh_markers(self) -> None:
        if self.loaded:
            self.update_header()
        super().refresh_markers()

    def load_more(self, section) -> None:
        offset = sum(1 for k, _ in self.rows if k == "album")

        def run():
            try:
                d = self.daemon_get(f"/api/artist/{self.artist['id']}?offset={offset}")
            except (DaemonDown, DaemonError) as e:
                self.app.call_from_thread(self.app.flash, f"could not load more: {e}")
                return
            self.app.call_from_thread(self._more, d["albums"])
        self.run_worker(run, thread=True)

    def _more(self, albums) -> None:
        self.rows = [r for r in self.rows if r[0] != "more"] + [("album", a) for a in albums]
        if sum(1 for k, _ in self.rows if k == "album") < self.albums_total and albums:
            self.rows.append(("more", "albums"))
        self.rebuild()

    def page_item(self):
        return "artist", self.artist


class SearchInput(Input):
    """Esc leaves the box; so does Backspace once it is empty (a hand on the
    right has no Esc). It goes to the results, or to the page names when
    there are none yet."""
    BINDINGS = [Binding("escape", "leave", show=False), Binding("backspace", "back_or_delete", show=False)]

    def action_leave(self) -> None:
        if self.parent.query_one(RowTable).display:
            self.parent.focus_main()
        else:
            self.app.focus_nav()

    def action_back_or_delete(self) -> None:
        if self.value:
            self.action_delete_left()
        else:
            self.action_leave()


class SearchPage(EntityListPage):
    KINDS = [("track", "Tracks"), ("album", "Albums"), ("artist", "Artists"), ("playlist", "Playlists")]
    DEFAULT_CSS = """
    SearchPage SearchInput { height: 3; }
    """

    def __init__(self):
        super().__init__("Search")
        self.query_text = ""
        self.totals = {}

    def compose_main(self):
        yield SearchInput(placeholder="search Spotify, then Enter (Esc goes to the results)")
        yield RowTable()

    def on_mount(self) -> None:
        self.set_header("")
        self.set_message("")
        self.loaded = True
        self.rebuild()
        self.query_one(RowTable).display = False        # no empty table before the first search

    def focus_input(self) -> None:
        self.query_one(SearchInput).focus()

    def on_input_submitted(self, event) -> None:
        if not isinstance(event.input, SearchInput):
            return
        event.stop()
        q = event.value.strip()
        if not q or self.app.open_link(q):         # a pasted Spotify link opens instead
            return
        self.query_text = q
        self.set_message(f"Searching for {q}...")

        def run():
            from urllib.parse import quote
            results = {}
            for kind, _ in self.KINDS:
                try:
                    results[kind] = self.daemon_get(f"/api/search?q={quote(q)}&type={kind}")
                except (DaemonDown, DaemonError) as e:
                    results[kind] = {"items": [], "total": 0, "error": str(e)}
            self.app.call_from_thread(self._results, q, results)
        self.run_worker(run, thread=True, exclusive=True, group="search")

    def show_linked_track(self, track_id: str) -> None:
        """A song from a pasted link, as a one-song result (Enter plays it)."""
        self.query_text = f"spotify:track:{track_id}"
        self.set_message("Opening the link...")

        def run():
            try:
                t = self.daemon_get(f"/api/track/{track_id}")
            except (DaemonDown, DaemonError) as e:
                self.app.call_from_thread(self.set_message, f"Could not open the link: {e}")
                return
            self.app.call_from_thread(self._linked, track_id, t)
        self.run_worker(run, thread=True, exclusive=True, group="search")

    def _linked(self, track_id: str, t: dict) -> None:
        if self.query_text != f"spotify:track:{track_id}":
            return
        self.set_message("")
        self.rows, self.totals = [("header", "From the link"), ("track", t)], {}
        self.query_one(RowTable).display = True
        self.rebuild()
        self.focus_main()
        self.query_one(RowTable).move_cursor(row=1)

    def _results(self, q, results) -> None:
        if q != self.query_text:
            return
        self.set_message("")
        self.rows, self.totals = [], {}
        for kind, label in self.KINDS:
            r = results[kind]
            self.totals[kind] = r["total"]
            self.rows.append(("header", f"{label} ({r['total']})" + (f"  error: {r['error']}" if r.get("error") else "")))
            self.rows += [(kind, x) for x in r["items"]]
            if len(r["items"]) < r["total"]:
                self.rows.append(("more", kind))
        self.set_header(f"Results for \"{q}\"")
        self.query_one(RowTable).display = True
        self.rebuild()
        self.focus_main()

    def load_more(self, kind) -> None:
        offset = sum(1 for k, _ in self.rows if k == kind)
        q = self.query_text

        def run():
            from urllib.parse import quote
            try:
                r = self.daemon_get(f"/api/search?q={quote(q)}&type={kind}&offset={offset}")
            except (DaemonDown, DaemonError) as e:
                self.app.call_from_thread(self.app.flash, f"could not load more: {e}")
                return
            self.app.call_from_thread(self._more, kind, r["items"])
        self.run_worker(run, thread=True)

    def _more(self, kind, items) -> None:
        at = next(n for n, (k, x) in enumerate(self.rows) if k == "more" and x == kind)
        new = [(kind, x) for x in items]
        have = sum(1 for k, _ in self.rows if k == kind) + len(new)
        tail = [("more", kind)] if items and have < self.totals.get(kind, 0) else []
        self.rows = self.rows[:at] + new + tail + self.rows[at + 1:]
        self.rebuild()


# ---------- queue and devices ----------

class Refreshing:
    """Mixin for a Page: reloads itself every REFRESH seconds while on screen
    (and the app reloads it each time it is shown again, see ui.page_shown)."""
    REFRESH = 2.0

    def on_mount(self) -> None:
        super().on_mount()
        self.set_interval(self.REFRESH, self.auto_reload)

    def visible(self) -> bool:
        return self.is_mounted and self.screen is self.app.screen and not self.has_class("page-hidden")

    def auto_reload(self) -> None:
        if self.loaded and self.visible():
            self.load()


class AutoRefreshPage(Refreshing, Page):
    """A Page of one RowTable that reloads itself while on screen."""

    def main_widget(self):
        return self.query_one(RowTable)

    def compose_main(self):
        yield RowTable()


# ---------- History, Home, Top (from the daemon's play log) ----------

class HistoryPage(Refreshing, TrackListPage):
    """Every play of the last 30 days, newest first, on any device. The last
    column says when it was played; the date sort sorts by that."""
    REFRESH = 30.0
    TIME_LABEL, TIME_WIDTH = "played", 6

    def __init__(self):
        super().__init__("History")
        self.sig = None

    def fetch(self):
        return self.daemon_get("/api/history")

    def populate(self, d) -> None:
        items = d["items"]
        self.days = int(d.get("days") or 30)
        sig = (len(items), items[0]["played_at"] if items else None, time.strftime("%Y%m%d"))   # day: "Tue" ages
        if sig == self.sig:
            return                              # nothing new: keep the list as it is
        self.sig = sig
        self.set_tracks(items)
        if not items:
            self.set_message("Nothing played yet. Songs show here once they have played for 30 seconds.")

    def time_cell(self, t: dict) -> str:
        return when(t["played_at"])

    def update_sort_note(self, note: str) -> None:
        n = len(self.tracks)
        head = f"{plays(n)} in the last {getattr(self, 'days', 30)} days, newest first"
        self.set_header(Text(head + (f"   ({note})" if note else ""), style="dim"))


class HomePage(Refreshing, EntityListPage):
    """Recently played, most played this month, new from artists you follow
    (exactly these three), each a section Enter opens."""
    REFRESH = 30.0

    def __init__(self):
        super().__init__("Home")

    def fetch(self):
        return self.daemon_get("/api/home")

    def populate(self, d) -> None:
        self.data = d
        self.show_sections()

    def show_sections(self) -> None:
        """The sections from the last load. Recently played starts with the
        song playing now, marked "now": the log records a song only after 30
        seconds of play, so without this the current song was missing (or
        sat there as "just now")."""
        d = self.data
        recent, seen = [], set()
        for t in d["recent"]:                   # each song once, at its latest play
            if t["uri"] not in seen:
                seen.add(t["uri"])
                recent.append(("track", {**t, "note": ago(t["played_at"])}))
        now = self.app.playing_item(self.app.now())
        self.shown_now = now["uri"] if now else None
        if now:
            if recent and recent[0][1]["uri"] == now["uri"]:
                recent[0] = ("track", {**recent[0][1], "note": "now"})
            else:
                recent.insert(0, ("track", {**now, "note": "now"}))
        most = [("track", {**t, "note": plays(t["count"])}) for t in d["most_played"]]
        new = [("album", {**a, "note": released(a.get("release_date") or "")}) for a in d["new_releases"]]
        self.section_rows([
            ("recent", "Recently played", f"{len(recent)} songs", recent,
             "Nothing yet: songs show here once they have played for 30 seconds."),
            ("most", "Most played, last 30 days", f"{len(most)} songs", most, "Nothing yet."),
            ("new", "New from artists you follow", f"{len(new)} releases", new,
             "Nothing in the last 60 days (each artist is checked once a day)."),
        ])

    def refresh_markers(self) -> None:
        """A song change moves the "now" row at the top of Recently played."""
        super().refresh_markers()
        now = self.app.now_uri()
        if self.loaded and getattr(self, "data", None) is not None and now != getattr(self, "shown_now", None):
            self.show_sections()


TOP_WINDOWS = [("7", "last 7 days"), ("30", "last 30 days"), ("all", "all time")]


class TopPage(Refreshing, EntityListPage):
    """The songs and artists you played most, counted from the play log, for
    three time windows; each list is a section Enter opens. (Spotify's own
    top lists were dropped 2026-11-11: they rank by Spotify's taste score, not
    by plays.)"""
    REFRESH = 60.0

    def __init__(self):
        super().__init__("Top")

    def fetch(self):
        return self.daemon_get("/api/top")

    def populate(self, d) -> None:
        since = time.strftime("%d %b", time.localtime(d["since"])).lstrip("0") if d.get("since") else None
        sections = []
        for kind, label in (("tracks", "Songs"), ("artists", "Artists")):
            for key, window in TOP_WINDOWS:
                if key == "all" and since:
                    window = f"all time (since {since})"
                items = [(("track" if kind == "tracks" else "artist" if x.get("id") else "text"),
                          {**x, "note": plays(x["count"])}) for x in d["windows"][key][kind]]
                noun = "songs" if kind == "tracks" else "artists"
                sections.append((f"{kind}-{key}", f"{label}, {window}", f"top {len(items)} {noun}",
                                 items, "Nothing played in this time yet."))
        self.set_header(Text("What you played most, counted by this app" +
                             (f" since {since}" if since else "") + ", on any device", style="dim"))
        self.section_rows(sections)


class QueuePage(AutoRefreshPage):
    """The app-managed queue (daemon playqueue.py) and what Spotify plays after it.

    rows: (role, object, index) with role now | header | handed | item | then | note
    """

    def __init__(self):
        super().__init__("Queue")
        self.rows = []

    def fetch(self):
        return self.daemon_get("/api/queue")

    def populate(self, d, local: bool = False) -> None:
        if not local and self.app.pending_active():
            # The player is still working through quick skips; its in-between
            # view would make the page jump. Look again once it has caught up.
            self.set_timer(0.6, self.load)
            return
        self.data = d
        rows = [("header", "Now playing", None)]
        now = d.get("now")
        rows.append(("now", now, None) if now else ("note", "Nothing playing", None))
        mine = len(d["items"]) + (1 if d["handed_over"] else 0)
        rows.append(("header", (f"Next from you ({mine})", "first one is locked:", "already sent")
                     if d["handed_over"] else f"Next from you ({mine})", None))
        if d["handed_over"]:
            rows.append(("handed", d["handed_over"], None))
        rows += [("item", t, i) for i, t in enumerate(d["items"])]
        if not mine:
            item = self.app.keymap.get("item_menu", ["r"])[0]
            rows.append(("note", ("Empty", f"{item} on any song: add to queue, play next"), None))
        rows.append(("header", "Then, from Spotify", None))
        rows += [("then", t, None) for t in d.get("then") or []]
        if d.get("error"):
            rows.append(("note", ("Could not read Spotify's part", d["error"]), None))
        item = " or ".join(self.app.keymap.get("item_menu", ["r"])[:2])
        self.set_header(f"open plays now   {item}: remove, move, clear   (songs come from the item menu "
                        f"in any list)")
        # The page reloads every 2 s; redraw only when what it shows has changed
        # (a redraw of the whole list flickers).
        sig = [(role, x if isinstance(x, (str, tuple)) else (x.get("uri"), x.get("liked"), x.get("device_name")))
               for role, x, _ in rows]
        if sig == getattr(self, "_sig", None):
            return
        self._sig = sig
        self.rows = rows
        self.rebuild()

    def rebuild(self) -> None:
        table = self.query_one(RowTable)
        keep = table.cursor_row
        scroll = table.scroll_y         # the page reloads every 2 s; keep the view where it was
        width = max(60, (self.size.width or 100))
        rest = max(30, width - 22)
        w_name, w_by = int(rest * 0.48), int(rest * 0.34)
        w_extra = rest - w_name - w_by
        liked = self.app.saved["tracks"]
        hot = f"bold {accent(self.app)}"
        table.clear(columns=True)
        table.show_header = False               # the sections label themselves
        for label, w in (("", 1), ("", w_name), ("", w_by), ("", w_extra), (LIKED, 1)):
            table.add_column(label, width=w)
        for n, (role, x, _) in enumerate(self.rows):
            if role == "header":                # a title, or (title, note, more note) over the columns
                title, note, more = x if isinstance(x, tuple) else (x, "", "")
                table.add_row("", Text(title, style="bold"), Text(trunc(note, w_by), style="dim italic"),
                              Text(trunc(more, w_extra), style="dim italic"), "", key=str(n))
            elif role == "note":                # (short label, longer text in the next column)
                head, tail = x if isinstance(x, tuple) else (x, "")
                table.add_row("", Text(trunc(head, w_name), style="dim italic"),
                              Text(trunc(tail, w_by + w_extra), style="dim italic"), "", "", key=str(n))
            elif role == "now":
                table.add_row(Text(PLAYING, style=hot), Text(trunc(x["name"], w_name), style=hot),
                              Text(trunc(", ".join(x.get("artists") or []), w_by), style=hot),
                              Text(trunc(x.get("device_name") or "", w_extra), style="dim"),
                              Text(LIKED if x.get("liked") else ""), key=str(n))
            else:
                # the handed-over song is already in Spotify's queue and cannot be taken back
                extra = "locked" if role == "handed" else fmt_ms(x.get("duration"))
                style = "dim" if role == "then" else ""
                table.add_row("", Text(trunc(x["name"], w_name), style=style),
                              Text(trunc(artist_names(x), w_by), style="dim"),
                              Text(trunc(extra, w_extra), style="italic" if role == "handed" else "dim"),
                              Text(LIKED if x.get("id") in liked else ""), key=str(n))
        table.keep_view(keep, scroll)

    def refresh_markers(self) -> None:
        """Song change (shown the instant n / p / Enter is pressed) or a like.
        Update the page from what the app already knows: the new song moves
        into "Now playing" and leaves the list it came from. The daemon's view
        follows a moment later."""
        if not self.loaded or not getattr(self, "data", None):
            return
        t = self.app.now()
        d = {**self.data, "items": list(self.data["items"]), "then": list(self.data.get("then") or [])}
        old_now = (d.get("now") or {}).get("uri")
        if t and t.get("uri") != old_now:
            # Skipping forward consumes every song up to the new one (several
            # quick presses skip several); going back changes only "Now playing".
            seq = ([("handed", d["handed_over"])] if d["handed_over"] else []) + \
                  [("item", x) for x in d["items"]] + [("then", x) for x in d["then"]]
            hit = next((k for k, (_, x) in enumerate(seq) if x["uri"] == t["uri"]), None)
            if hit is not None:
                rest = seq[hit + 1:]
                d["handed_over"] = None
                d["items"] = [x for role, x in rest if role in ("handed", "item")]
                d["then"] = [x for role, x in rest if role == "then"]
            d["now"] = t
            self.set_timer(1.2, self.load)      # then the real queue
        self._sig = None                        # draw now, even if only a like changed
        self.populate(d, local=True)

    def current(self):
        table = self.query_one(RowTable)
        return self.rows[table.cursor_row] if 0 <= table.cursor_row < len(self.rows) else (None, None, None)

    def selected(self):
        role, x, _ = self.current()
        return ("track", x) if role in ("handed", "item", "then") else (None, None)

    def on_data_table_row_selected(self, event) -> None:
        event.stop()
        role, x, i = self.current()
        if role == "item":
            self.app.queue_action({"op": "play_now", "index": i}, done_msg=f"playing {x['name']}")
        elif role == "handed":
            self.app.flash("already with Spotify: it plays next (n skips to it)")
        elif role == "then":
            self.app.flash("this part belongs to Spotify; n skips through it")

    def remove_selected(self) -> None:
        role, x, i = self.current()
        if role == "item":
            self.app.queue_action({"op": "remove", "index": i}, done_msg=f"removed from the queue: {x['name']}")
        elif role == "handed":
            self.app.flash("already handed to Spotify, which cannot take it back; n skips it")
        else:
            self.app.flash("only songs you queued can be removed")

    def move_selected(self, delta: int) -> None:
        role, _, i = self.current()
        n_items = sum(1 for r in self.rows if r[0] == "item")
        if role != "item" or not 0 <= i + delta < n_items:
            return
        self.app.queue_action({"op": "move", "from": i, "to": i + delta})
        table = self.query_one(RowTable)
        table.move_cursor(row=table.cursor_row + delta, animate=False)

    def clear_queue(self) -> None:
        if not any(r[0] == "item" for r in self.rows):
            self.app.flash("nothing to clear")
            return

        def answer(yes):
            if yes:
                self.app.queue_action({"op": "clear"}, done_msg="queue cleared")
        self.app.push_screen(ConfirmDialog("Clear your queue?\n(A song already handed to Spotify still plays.)"),
                             answer)


class DevicesPage(AutoRefreshPage):
    REFRESH = 3.0

    def __init__(self):
        super().__init__("Devices")
        self.devices = []

    def fetch(self):
        return self.daemon_get("/api/devices").get("devices") or []

    def populate(self, devices) -> None:
        active = next((d["name"] for d in devices if d.get("is_active")), None)
        self.set_header(f"Playing on {active}" if active else "Nothing playing; Enter starts playback on a device")
        here_volume = (self.app.daemon or {}).get("volume")
        sig = ([(d.get("id"), d.get("is_active"), d.get("volume_percent")) for d in devices], here_volume)
        if sig == getattr(self, "_sig", None):
            return                          # reloads every 3 s; redraw only on a change
        self._sig = sig
        self.devices = devices
        self.rebuild()
        if not devices:
            self.set_message("No devices found. Open Spotify on a phone or speaker and it appears here.")

    def rebuild(self) -> None:
        table = self.query_one(RowTable)
        keep, scroll = table.cursor_row, table.scroll_y
        here = (self.app.daemon or {}).get("device_id")
        here_volume = (self.app.daemon or {}).get("volume")
        hot = f"bold {accent(self.app)}"
        table.clear(columns=True)
        for label, w in (("", 1), ("device", 34), ("type", 14), ("volume", 7), ("", 12)):
            table.add_column(label, width=w)
        for n, d in enumerate(self.devices):
            mine = d.get("id") == here
            vol = here_volume if mine else d.get("volume_percent")
            style = hot if d.get("is_active") else ""
            table.add_row(Text(PLAYING if d.get("is_active") else "", style=style),
                          Text(trunc(d["name"], 34), style=style), Text(d.get("type") or "", style="dim"),
                          Text("" if vol is None or not d.get("supports_volume", True) else f"{vol}%", style="dim"),
                          Text("this PC" if mine else ("restricted" if d.get("is_restricted") else ""), style="dim"),
                          key=str(n))
        table.keep_view(keep, scroll)

    def on_data_table_row_selected(self, event) -> None:
        event.stop()
        table = self.query_one(RowTable)
        if 0 <= table.cursor_row < len(self.devices):
            d = self.devices[table.cursor_row]
            if d.get("is_restricted"):
                self.app.flash(f"{d['name']} does not accept remote control")
                return
            self.app.send("transfer", d["id"])
            self.app.flash(f"moving playback to {d['name']}")


# ---------- playlists with local folders ----------

class PlaylistsPage(Page):
    def __init__(self):
        super().__init__("Playlists")
        self.playlists = []

    def compose_main(self):
        tree = PlainTree("Playlists")
        tree.show_root = False
        yield tree

    def main_widget(self):
        return self.query_one(PlainTree)

    def fetch(self):
        return self.daemon_get("/api/library/playlists")["items"]

    def populate(self, playlists) -> None:
        self.playlists = playlists
        self.rebuild()

    def rebuild(self) -> None:
        tree = self.query_one(PlainTree)
        cursor = tree.cursor_node.data if tree.cursor_node is not None else None
        tree.clear()
        folders = self.app.cfg.get("folders") or {}
        by_id = {p["id"]: p for p in self.playlists}
        filed = set()
        target = None
        for name in sorted(folders, key=str.lower):
            members = [by_id[i] for i in folders[name] if i in by_id]
            node = tree.root.add(Text(f"{name}  ({len(members)})", style="bold"), data=("folder", name), expand=True)
            for p in members:
                leaf = node.add_leaf(self.label(p), data=("playlist", p))
                filed.add(p["id"])
                if cursor and cursor[0] == "playlist" and cursor[1]["id"] == p["id"]:
                    target = leaf
        for p in self.playlists:
            if p["id"] not in filed:
                leaf = tree.root.add_leaf(self.label(p), data=("playlist", p))
                if cursor and cursor[0] == "playlist" and cursor[1]["id"] == p["id"]:
                    target = leaf
        own = sum(1 for p in self.playlists if p["own"])
        self.set_header(f"{len(self.playlists)} playlists ({own} yours)"
                        + (f", {len(folders)} folders" if folders else ""))
        if target is not None:
            self.call_after_refresh(tree.move_cursor, target)

    @staticmethod
    def label(p: dict) -> Text:
        t = Text(p["name"])
        if p.get("total") is not None:
            t.append(f"  {p['total']}", style="dim")
        if not p["own"]:
            t.append(f"  by {p['owner_name']}", style="dim italic")
        return t

    def selected(self):
        node = self.query_one(PlainTree).cursor_node
        if node is not None and node.data and node.data[0] == "playlist":
            return node.data
        return None, None

    def on_tree_node_selected(self, event) -> None:
        event.stop()
        data = event.node.data
        if data and data[0] == "playlist":
            self.app.push_page(PlaylistPage(data[1]))
