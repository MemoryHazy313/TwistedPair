"""The Settings page: every setting the app has, saved the moment it changes.
Settings the background player owns (start with Windows, the media keys,
notifications) go to it through POST /api/settings; the rest go to
config.json and take effect at once.

One line per setting, in three columns: its name, its value in brackets,
and quiet words that say what it is. The brackets mark what can be changed,
as [x] on, [ ] off, [Desktop], [5 %]; plain words are pressed. The line the
keys are on has "> " before its name, in the accent and bold. In a narrow
page the quiet words go under the name, in a very narrow one the value does
too, so nothing is ever cut.

The controls are check boxes, lists and numbers to a screen reader, drawn by
hand. Everything else is painted by one widget, the body, which also places
the controls: a widget for each name and note made 153 of them, and a new
theme restyled every one.
"""

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAccessible, QAccessibleValueChangeEvent, QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QCheckBox, QLabel, QPushButton, QScrollArea, QSpinBox,
                               QWidget)

from .. import config, themes
from ..errors import BROWSER_FILES
from ..shell import BROWSER_EXES
from . import theme as thememod
from .dialogs import LEFT_MIDDLE, AskCard, ChoiceCard, breakable, colours_of, wrapped
from .panes import LAYOUTS
from .nowplaying import make_button
from .pages import Page, RowDelegate

LAYOUT_NAMES = LAYOUTS
MOTIONS = [("windows", "as Windows" if sys.platform == "win32" else "usual", "what Windows' own Animation effects switch says"
            if sys.platform == "win32" else "lists glide, lyrics slide"),
           ("full", "full", "lists glide, lyrics slide, pages fold"),
           ("less", "less", "everything changes at once")]
WINDOWS = sys.platform == "win32"
OFF_AT_FIRST = {"on_top", "notify_song_change", "start_with_windows"}       # the other switches start as on
NAME, VALUE, NOTE = 21, 19, 25          # the columns, in letters (the last: at least the longest note)


def settings_css(c, size: int = 11) -> str:
    """The rules for this page's quiet words (theme.EXTRA_CSS)."""
    return f"QLabel#setting-note {{ color: {c.muted}; }}"


if settings_css not in thememod.EXTRA_CSS:
    thememod.EXTRA_CSS.append(settings_css)


# ---------- the parts, drawn as text ----------

class Drawn:
    """What a control shows, as pieces of text one after the other; its
    size is theirs. parts() gives [(text, "mark" | "value" | "quiet")]:
    marks (brackets) are quiet and take the accent with the keys on them."""
    line = None                         # its Row, once it stands in one

    def set_up(self) -> None:
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.line.page.keys_on(self, True)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.line.page.keys_on(self, False)

    def parts(self) -> list:
        return []

    def widest(self) -> str:
        """The longest text it can show: the control keeps that width."""
        return "".join(t for t, _k in self.parts())

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        font = QFont(self.font())
        font.setBold(True)
        fm = QFontMetrics(font)
        return QSize(fm.horizontalAdvance(self.widest()) + 2, round(fm.height() * 1.4))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event) -> None:
        c, painter, font = colours_of(self), QPainter(self), QFont(self.font())
        on, x = self.hasFocus(), 0
        lit = on or self.underMouse()
        for text, kind in self.parts():
            font.setBold(on and kind != "quiet")
            painter.setFont(font)
            colour = {"mark": c.accent if lit else c.muted, "value": c.foreground, "quiet": c.muted,
                      "word": c.accent if lit else c.foreground}[kind]
            painter.setPen(QColor(colour if self.isEnabled() else c.faint))
            painter.drawText(self.rect().adjusted(x, 0, 0, 0), LEFT_MIDDLE, text)
            x += painter.fontMetrics().horizontalAdvance(text)

    def wheelEvent(self, event) -> None:
        event.ignore()                  # the wheel moves the page, never a value it passes over

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space and isinstance(self, (QCheckBox, QPushButton)):
            super().keyPressEvent(event)
        else:
            event.ignore()              # the page's


class Switch(Drawn, QCheckBox):
    def __init__(self):
        super().__init__()
        self.set_up()

    def parts(self) -> list:
        on = self.isChecked()
        return [("[", "mark"), ("x" if on else " ", "word" if on else "value"), ("]", "mark"),
                (" on" if on else " off", "value" if on else "quiet")]

    def widest(self) -> str:
        return "[x] off"

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def press(self) -> None:
        self.toggle()


class Choice(Drawn, QPushButton):
    """One of a few things, a combo box to a screen reader. Opening it shows
    them on a card, each with what it is, and tries the one the cursor rests
    on. (Qt's own combo box comes with nine more widgets for the list it
    would open.)"""
    currentIndexChanged = Signal(int)

    def __init__(self, page, title: str, choices: list):
        super().__init__("")
        self.page, self.title = page, title
        self.choices = [(value, name, what[0] if what else "") for value, name, *what in choices]
        self.at = 0
        self.set_up()
        self.clicked.connect(lambda _checked=False: QTimer.singleShot(0, self.press))    # after this click is over

    def currentText(self) -> str:
        return self.choices[self.at][1]

    def currentData(self):
        return self.choices[self.at][0]

    def itemData(self, i: int):
        return self.choices[i][0]

    def findData(self, value) -> int:
        return next((i for i, c in enumerate(self.choices) if c[0] == value), -1)

    def setCurrentIndex(self, i: int) -> None:
        if 0 <= i < len(self.choices) and i != self.at:
            self.at = i
            self.update()
            if QAccessible.isActive():
                QAccessible.updateAccessibility(QAccessibleValueChangeEvent(self, self.currentText()))
            self.currentIndexChanged.emit(i)

    def parts(self) -> list:
        return [("[", "mark"), (self.currentText(), "value"), ("]", "mark")]

    def widest(self) -> str:
        return f"[{max((c[1] for c in self.choices), key=len)}]"

    def press(self) -> None:
        self.page.choose(self, self.title, self.choices, self.currentData(),
                         lambda key: self.setCurrentIndex(self.findData(key)))


make_button(Choice, Choice.accessibleName, role=QAccessible.Role.ComboBox, value_fn=Choice.currentText)


class Number(Drawn, QSpinBox):
    """A number. Opening it shows the ones worth having on a card."""

    def __init__(self, page, title: str, lo: int, hi: int, suffix: str, offers, what=None):
        super().__init__()
        self.page, self.title, self.offers, self.what = page, title, offers, what or {}
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.lineEdit().hide()
        self.setRange(lo, hi)
        self.setSuffix(suffix)
        self.set_up()

    def parts(self) -> list:
        return [("[", "mark"), (self.text(), "value"), ("]", "mark")]

    def widest(self) -> str:
        return f"[{self.maximum()}{self.suffix()}]"

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            QTimer.singleShot(0, self.press)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        event.accept()

    def press(self) -> None:
        numbers = sorted({*self.offers, self.value()})
        self.page.choose(self, self.title, [(n, f"{n}{self.suffix()}", self.what.get(n, "")) for n in numbers],
                         self.value(), self.setValue)


class Value(Drawn, QPushButton):
    """A text in brackets; pressing it does `run` (a card that asks for it)."""
    MOST = 18                           # letters: a longer one ends in dots, whole for a screen reader

    def __init__(self, run):
        super().__init__("")
        self.set_up()
        self.clicked.connect(lambda _checked=False: run())

    def parts(self) -> list:
        text = self.text()
        return [("[", "mark"), (text if len(text) <= self.MOST else text[:self.MOST - 3] + "...", "value"),
                ("]", "mark")]

    def press(self) -> None:
        self.click()


class Deed(Drawn, QPushButton):
    """Something to do, in plain words without brackets."""

    def __init__(self, text: str, run):
        super().__init__(text)
        self.set_up()
        self.clicked.connect(lambda _checked=False: run())

    def parts(self) -> list:
        return [(self.text(), "word")]

    def press(self) -> None:
        self.click()


class Section(QLabel):
    """A section's name, and a thin rule from it to the end of the page."""

    def paintEvent(self, event) -> None:
        c, painter, font = colours_of(self), QPainter(self), QFont(self.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(c.foreground))
        painter.drawText(self.rect(), LEFT_MIDDLE, self.text())
        left = painter.fontMetrics().horizontalAdvance(self.text() + "  ")
        painter.fillRect(left, self.height() // 2, self.width() - left, 1, QColor(c.rule))


class Row:
    """One setting: its name, its controls, the quiet words, and under them
    what is wrong with it ("" while nothing is). Not a widget: the body
    paints the words where place() put them."""

    def __init__(self, page, name: str, controls: list, note: str):
        self.page, self.name, self.controls, self.note, self.wrong = page, name, controls, note, ""
        self.on = False                         # the keys are on one of its controls
        self.name_rect, self.note_rect, self.wrong_rect = QRect(), QRect(), QRect()
        self.laid = []                          # [(QTextLayout, its place, "note" | "wrong")]
        self.height = 0
        for w in controls:
            w.line = self
            w.setParent(page.body)

    def say(self, note: str = None, wrong: str = None) -> None:
        """Other quiet words, or what is wrong now; its controls say both to a screen reader."""
        if note is not None:
            self.note = note
        if wrong is not None:
            self.wrong = breakable(wrong)
        for w in self.controls:
            w.setAccessibleDescription(". ".join(x for x in (self.note, self.wrong.replace("\u200b", "")) if x))

    def shown(self) -> list:
        """The controls that are there now (log in, or log out)."""
        return [w for w in self.controls if not w.isHidden()]

    def cell_w(self, gap: int) -> int:
        sizes = [w.sizeHint().width() for w in self.shown()]
        return sum(sizes) + gap * (len(sizes) - 1)

    def put_words(self, text: str, kind: str, x: int, y: int, width: int) -> QRect:
        """The text wrapped into this width at this place."""
        if not text:
            return QRect(x, y, 0, 0)
        layout, high = wrapped(text, self.page.body.font(), width)
        self.laid.append((layout, QPointF(x, y), kind))
        return QRect(x, y, width, high)

    def place(self, shape: str, y: int, left: int, right: int, value: int) -> int:
        """Everything of this row to its place from y on, between left and
        right, the values at `value`; returns where the next row begins."""
        ch, line = self.page.ch, self.page.line_h
        high, top = round(line * 1.4), y
        self.laid = []
        self.name_rect = QRect(left, y, self.page.bold.horizontalAdvance("> " + self.name) + 2, high)
        under = left + 2 * ch
        if shape == "stacked":
            y, value = y + high, under
        x = value
        for w in self.shown():
            size = w.sizeHint()
            w.setGeometry(x, y, size.width(), high)
            x += size.width() + 2 * ch
        if shape == "wide":                     # beside the value, its first line level with it
            notes, air = self.page.notes_x, round(line * 0.2)
            self.note_rect = self.put_words(self.note, "note", notes, y + air, right - notes)
            y = max(y + high, self.note_rect.bottom() + 1 + air)
            self.wrong_rect = self.put_words(self.wrong, "wrong", value, y, right - value)
            y = self.wrong_rect.bottom() + 1 + air * bool(self.wrong)
        else:                                   # under the name, over the whole width: one line mostly
            self.note_rect = self.put_words(self.note, "note", under, y + high, right - under)
            self.wrong_rect = self.put_words(self.wrong, "wrong", under, self.note_rect.bottom() + 1, right - under)
            y = self.wrong_rect.bottom() + 1 + round(line * 0.5)
        self.top, self.height = top, y - top
        return y


class Body(QWidget):
    """What the page scrolls: it paints the names and the quiet words of its
    rows, and a click on a name is a click on the setting."""

    def __init__(self, page):
        super().__init__()
        self.page, self.pressed = page, None
        self.setMouseTracking(True)

    def paintEvent(self, event) -> None:
        c, painter = colours_of(self), QPainter(self)
        plain, bold = QFont(self.font()), QFont(self.font())
        bold.setBold(True)
        colours = {"note": QColor(c.muted), "wrong": QColor(c.error)}
        for r in self.page.rows:
            if not isinstance(r, Row) or r.top > event.rect().bottom() or r.top + r.height < event.rect().top():
                continue
            painter.setFont(bold if r.on else plain)
            painter.setPen(QColor(c.accent if r.on else c.foreground))
            painter.drawText(r.name_rect, LEFT_MIDDLE, ("> " if r.on else "  ") + r.name)
            for layout, at, kind in r.laid:
                painter.setPen(colours[kind])
                layout.draw(painter, at)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.page.arrange()

    def changeEvent(self, event) -> None:
        """Another text size: laid out anew once every part has it, before anything is painted."""
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            QApplication.postEvent(self, QEvent(QEvent.Type.LayoutRequest))

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self.page.refit()
        return super().event(event)

    def name_at(self, event):
        at = event.position().toPoint()
        return next((r for r in self.page.rows if isinstance(r, Row) and r.name_rect.contains(at)), None)

    def mouseMoveEvent(self, event) -> None:
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.name_at(event) else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event) -> None:
        self.pressed = self.name_at(event) if event.button() == Qt.MouseButton.LeftButton else None

    def mouseReleaseEvent(self, event) -> None:
        r, self.pressed = self.pressed, None
        w = next((w for w in r.shown() if w.isEnabled()), None) if r is not None and r is self.name_at(event) else None
        if w is not None:
            w.setFocus()
            QTimer.singleShot(0, w.press)


# ---------- the page ----------

class SettingsPage(Page):
    """changed(key, value) for every control; the window applies and saves.
    pick_theme opens the theme picker, setup_again the setup card (a login
    too), log_out is asked and done by the window. show_account(state) tells
    who is logged in."""
    kind = "settings"
    changed = Signal(str, object)
    pick_theme = Signal()
    setup_again = Signal()
    log_out = Signal()

    def __init__(self, cfg: dict, parent=None):
        super().__init__("Settings", parent)
        self.cfg = cfg
        self.loading = False
        self.last = None                # the control the keys were on last: the page opens there again
        self.shape = None               # how the columns stand: "wide", "under", "stacked"
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.controls = {}
        self.rows = []                  # Row, or a label over the whole width (Section, a note)
        self.measured = None            # what the columns were made for
        self.body = Body(self)
        self.build()
        self.scroll.setWidget(self.body)
        self.layout_.addWidget(self.scroll, 1)
        self.loaded = True
        self.set_message("")
        self.show_account(None)
        self.arrange()

    # ---------- building ----------

    def heading(self, text: str) -> None:
        self.rows.append(Section(text, self.body))

    def words(self, text: str) -> None:
        """A quiet note over the whole width."""
        lab = QLabel(text, self.body)
        lab.setObjectName("setting-note")
        lab.setWordWrap(True)
        self.rows.append(lab)

    def row(self, name: str, controls, note: str = "") -> Row:
        controls = controls if isinstance(controls, list) else [controls]
        r = Row(self, name, controls, note)
        for w in controls:
            w.setAccessibleName(name if not isinstance(w, Deed) else f"{name}: {w.text()}")
        r.say(note)
        self.rows.append(r)
        return r

    def check(self, key: str, name: str, note: str = "") -> Row:
        box = self.controls[key] = Switch()
        box.toggled.connect(lambda on, k=key: self.emit(k, on))
        return self.row(name, box, note)

    def combo(self, key: str, name: str, choices: list, note: str = "") -> Row:
        c = self.controls[key] = Choice(self, name, choices)
        c.currentIndexChanged.connect(lambda i, k=key, c=c: self.emit(k, c.itemData(i)))
        return self.row(name, c, note)

    def spin(self, key: str, name: str, lo: int, hi: int, suffix: str, offers, note: str = "", what=None,
             extra=()) -> Row:
        s = self.controls[key] = Number(self, name, lo, hi, suffix, offers, what)
        s.valueChanged.connect(lambda v, k=key: self.emit(k, int(v)))
        return self.row(name, [s, *extra], note)

    def text(self, key: str, name: str, run, note: str = "") -> Row:
        v = self.controls[key] = Value(run)
        return self.row(name, v, note)

    def build(self) -> None:
        usual = thememod.DEFAULT_SIZE
        sizes = thememod.TEXT_SIZES
        self.heading("Look")
        self.theme_value = Value(self.pick_theme.emit)
        self.row("Theme", self.theme_value, "every colour of the app")
        self.combo("layout", "Layout", LAYOUT_NAMES, "what stands where")
        self.usual = Deed("as usual", self.usual_size)
        self.spin("text_size", "Text size", sizes[0], sizes[-1], " pt", sizes, "all words and rows",
                  {usual: "the usual size"}, [self.usual])
        self.combo("picture_size", "Pictures", [(k, k, "") for k in RowDelegate.SCALES], "covers in the lists")
        self.check("show_sidebar", "Sidebar", "the pages at the left")
        self.check("side_playlists", "Sidebar playlists", "yours, under the pages")
        self.check("show_lyrics", "Lyrics panel", "words beside the list")
        self.check("bar_lyric", "Lyric line", "in the bar, panel hidden")
        self.check("show_hints", "Key hints", "the keys at the bottom")
        self.check("on_top", "On top", "above all other windows")
        self.combo("motion", "Movement", MOTIONS, "gliding and sliding")

        self.heading("Video")
        self.check("mini_lyrics", "Lyrics over video", "in the tall mini-player")
        self.words("The video never starts by itself: the video word, V, or View in the app menu turn it on.")

        self.heading("Beside music")
        self.check("with_podcasts", "Podcasts", "a page, and in the search")
        self.check("with_audiobooks", "Audiobooks", "a page, and in the search")
        self.check("with_mixes", "Mixes and radio", "from your own plays")
        self.check("with_credits", "Credits", "who made a song")
        self.words("Credits come from MusicBrainz, asked only when you open them: it gets the recording's code, "
                   "not who you are.")
        self.words("What is off shows nowhere and asks Spotify for nothing.")

        self.heading("Playback")
        self.text("device_name", "Device name", self.ask_device_name, "this PC, in Spotify")
        self.spin("volume_step", "Volume step", 1, 25, " %", (1, 2, 5, 10, 15, 20, 25), "per press of louder")
        self.check("media_keys", "Media keys", "when off, Windows decides" if WINDOWS else "the desktop decides (MPRIS)")
        self.check("notify_song_change", "Notifications", "a new song while away")
        self.words("A new device name counts from the next start of the background player "
                   "(Quit in the tray, then open the app).")

        self.heading("Account")
        self.log_out_word = Deed("log out", self.log_out.emit)
        self.log_in_word = Deed("log in", self.setup_again.emit)
        self.account = self.row("Spotify", [self.log_out_word, self.log_in_word])
        self.app_word = Deed("set up again", self.setup_again.emit)
        self.app_row = self.row("Spotify app", self.app_word)

        self.heading("System")
        self.check("start_with_windows", "Start with Windows" if WINDOWS else "Start at login", "ready when you log in")
        self.browser_row = self.text("browser", "Browser", self.ask_browser, "plays the sound, unseen")

    # ---------- the columns ----------

    def letter(self) -> int:
        self.body.ensurePolished()
        return self.body.fontMetrics().horizontalAdvance("0")

    def shape_for(self, width: int) -> str:
        letters = (width - 2 * self.edge()) / max(1, self.letter())
        return "wide" if letters >= NAME + VALUE + NOTE else "under" if letters >= NAME + VALUE else "stacked"

    def edge(self) -> int:
        """The margin at both sides: the names stand where every list's text does."""
        return thememod.text_edge(self.body.font().pointSize())

    def arrange(self) -> None:
        """Every row to its place for the width and the text size of now."""
        self.ch, self.line_h = ch, line = self.letter(), self.body.fontMetrics().height()
        width, edge = self.body.width(), self.edge()
        self.measured = (width, ch, line)
        self.shape = self.shape_for(width)
        font = QFont(self.body.font())
        font.setBold(True)
        self.bold = QFontMetrics(font)
        right, value = width - edge, edge + NAME * ch
        widest = max(r.cell_w(2 * ch) for r in self.rows if isinstance(r, Row))
        self.notes_x = value + max(VALUE * ch, widest + ch)
        y = round(line * 0.5)
        for i, r in enumerate(self.rows):
            if isinstance(r, Section):
                y += line * bool(i)
                r.setGeometry(edge, y, right - edge, round(line * 1.5))
                y += r.height() + round(line * 0.3)
            elif isinstance(r, QLabel):
                r.setGeometry(edge + 2 * ch, y + round(line * 0.4), right - edge - 2 * ch, line)
                r.resize(r.width(), r.heightForWidth(r.width()))
                y = r.geometry().bottom() + 1
            else:
                y = r.place(self.shape, y, edge, right, value)
        self.body.setMinimumHeight(y + line)
        self.body.update()

    def refit(self) -> None:
        """The text size changed, or a value."""
        if (self.body.width(), self.letter(), self.body.fontMetrics().height()) != self.measured:
            self.arrange()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refit()

    # ---------- which line the keys are on ----------

    def keys_on(self, control, on: bool) -> None:
        """A control got the keys, or lost them: its line is marked, or not."""
        control.line.on = on
        self.last = control if on else self.last
        self.body.update(control.line.name_rect)

    def stops(self) -> list:
        """What the keys can be on, from top to bottom."""
        return [w for r in self.rows if isinstance(r, Row) for w in r.shown() if w.isEnabled()]

    # ---------- state ----------

    def show_settings(self, cfg: dict) -> None:
        """The controls from the settings, without firing changes."""
        self.cfg = cfg
        self.loading = True
        try:
            for key, w in self.controls.items():
                value = cfg.get(key)
                if isinstance(w, QCheckBox):
                    w.setChecked(key not in OFF_AT_FIRST if value is None else bool(value))
                elif isinstance(w, QSpinBox):
                    w.setValue(self.size_now() if key == "text_size" else value if isinstance(value, (int, float))
                               else config.DEFAULTS.get(key, w.minimum()))
                elif isinstance(w, Choice):
                    w.setCurrentIndex(max(0, w.findData(value if value is not None else config.DEFAULTS.get(key, w.itemData(0)))))
            self.usual.setEnabled(cfg.get("text_size") is not None)
            self.show_value(self.theme_value, "Theme", themes.label(str(cfg.get("theme") or themes.DEFAULT)))
            self.show_value(self.controls["device_name"], "Device name", str(cfg.get("device_name") or "TwistedPair"))
            path = str(cfg.get("browser") or "")
            self.show_value(self.controls["browser"], "Browser", Path(path).name if path else "found by itself")
            wrong = self.no_browser(path)
            self.browser_row.say(wrong=wrong and f"{wrong} Another one is looked for.")
            cid = str(cfg.get("client_id") or "")
            self.app_row.say(f"Client ID {cid[:6]}...{cid[-4:]}" if len(cid) >= 12 else "not set up yet")
            self.app_word.setText("set up again" if len(cid) >= 12 else "set up")
            self.app_word.setAccessibleName(f"Spotify app: {self.app_word.text()}")
        finally:
            self.loading = False
        self.arrange()

    @staticmethod
    def show_value(w: Value, name: str, text: str) -> None:
        w.setText(text)
        w.setAccessibleName(f"{name}: {text}")

    def show_account(self, state) -> None:
        """Who is logged in, from the background player's state
        ({"logged_in", "user": {"name"}}; None: it has not answered yet)."""
        user = (state or {}).get("user")
        name = user.get("name") if isinstance(user, dict) else user
        logged_in = bool((state or {}).get("logged_in"))
        text = "asking the player" if state is None else \
            (f"logged in as {name}" if name else "logged in") if logged_in else "nobody is logged in"
        now = (text, state is not None and logged_in, state is not None and not logged_in)
        if now == getattr(self, "account_shown", None):
            return                      # the state comes with every song and every second
        self.account_shown = now
        had = self.log_out_word.hasFocus() or self.log_in_word.hasFocus()
        self.account.say(text)
        self.log_out_word.setVisible(now[1])
        self.log_in_word.setVisible(now[2])
        self.arrange()
        if had:                         # the word under the keys went: they are on the one that took its place
            (self.log_out_word if now[1] else self.log_in_word if now[2] else self.app_word).setFocus()

    def emit(self, key: str, value) -> None:
        if not self.loading:
            self.changed.emit(key, value)

    # ---------- the values that are asked for ----------

    def size_now(self) -> int:
        """The text size in use, also while the user has not chosen one."""
        size = self.cfg.get("text_size")
        if not isinstance(size, int):
            of_window = getattr(self.window(), "text_size", None)
            size = of_window() if callable(of_window) else thememod.DEFAULT_SIZE
        return int(size)

    def usual_size(self) -> None:
        """As Windows' own text size asks for; the word is done with after that."""
        self.controls["text_size"].setFocus()
        self.emit("text_size", None)
        self.show_settings({**self.cfg, "text_size": None})

    def choose(self, w, title: str, choices: list, current, take) -> None:
        """A card with the choices; the one the cursor rests on is tried in
        the app, and Esc puts back what was there, also "not chosen yet"."""
        key = next(k for k, c in self.controls.items() if c is w)
        before = self.cfg.get(key)
        tried = []

        def try_it(value):
            tried.append(value)
            if value == current:
                self.emit(key, before)
                self.show_settings(self.cfg if self.cfg.get(key) == before else {**self.cfg, key: before})
            else:
                take(value)
        chosen = ChoiceCard.ask(self.window(), title, choices, current, try_it)
        if chosen is not None and chosen != (tried[-1] if tried else current):
            (try_it if chosen == current else take)(chosen)     # back on the old one before it was shown again
        w.setFocus()

    def ask_device_name(self) -> None:
        w, old = self.controls["device_name"], str(self.cfg.get("device_name") or "TwistedPair")
        name = AskCard.ask(self.window(), "Device name", "This PC in Spotify's list of devices", old)
        if name and name != old:
            self.show_value(w, "Device name", name)
            self.arrange()
            self.emit("device_name", name)
        w.setFocus()

    @staticmethod
    def clean_path(text: str) -> str:
        return text.strip().strip('"').strip()      # Explorer's "Copy as path" puts quotes around it

    def no_browser(self, text: str) -> str:
        """What is wrong with this path to a browser, or ""."""
        path = self.clean_path(text)
        if not path:
            return ""
        try:
            there = Path(path).is_file()
        except (OSError, ValueError):
            there = False
        if not there:
            return f"There is no file at {path}."
        return "" if Path(path).name.lower() in BROWSER_EXES else f"That is not {BROWSER_FILES}."

    def ask_browser(self) -> None:
        w, old = self.controls["browser"], str(self.cfg.get("browser") or "")
        text = AskCard.ask(self.window(), "Browser", f"The path to {BROWSER_FILES}. Empty: found by itself.",
                           old, check=self.no_browser, may_be_empty=True)
        if text is not None and self.clean_path(text) != old:
            path = self.clean_path(text)
            self.show_value(w, "Browser", Path(path).name if path else "found by itself")
            self.browser_row.say(wrong="")
            self.arrange()
            self.emit("browser", path)
        w.setFocus()

    # ---------- the keys ----------

    def main_widget(self):
        return self.scroll

    def focus_main(self) -> None:
        stops = self.stops()
        if stops:
            (self.last if self.last in stops else stops[0]).setFocus()

    def move(self, delta: int) -> bool:
        """Up and down walk everything that can be changed or pressed."""
        stops = self.stops()
        w = self.window().focusWidget()
        if w in stops:
            at = stops.index(w) + delta
        elif self.last in stops:
            at = stops.index(self.last)
        else:
            at = 0 if delta > 0 else -1
        nxt = stops[at % len(stops)]
        nxt.setFocus()
        self.keep_in_view(nxt, stops)
        return True

    def step_focus(self, delta: int) -> bool:
        """Tab and Shift+Tab, as in any form."""
        return self.move(delta)

    def keep_in_view(self, w, stops: list) -> None:
        """The whole line in view with room around it; the first one with
        its section's name, the last one with what stands under it."""
        bar, line = self.scroll.verticalScrollBar(), self.body.fontMetrics().height()
        if w is stops[0]:
            bar.setValue(bar.minimum())
        elif w is stops[-1]:
            bar.setValue(bar.maximum())
        else:
            r = w.line
            self.scroll.ensureVisible(0, r.top + r.height // 2, 0, r.height // 2 + 3 * line)

    def open_current(self):
        """Enter on a control: a switch flips, a card opens, a word is pressed."""
        w = self.window().focusWidget()
        if w in self.stops():
            QTimer.singleShot(0, w.press)   # a card has its own loop: not inside this key press
        return None
