"""The look and the motion of the desktop app, off screen: every theme's
words are readable (WCAG contrast), the stylesheet holds at every text size,
the row the keys act on is marked by more than its colour, lists glide to
the exact place and stop when something else moves them, and with less motion
nothing glides. Runs in a folder of its own: no settings, no daemon, no
Spotify calls."""

import gc
import os
import statistics
import sys
import tempfile
import time
import weakref
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
HOME = tempfile.TemporaryDirectory()
os.environ["TWISTEDPAIR_HOME"] = HOME.name
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from PySide6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPoint, QPointF, QRect, Qt,  # noqa: E402
                            qInstallMessageHandler)
from PySide6.QtGui import QColor, QFontMetrics, QImage, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QLabel, QLineEdit,  # noqa: E402
                               QDialog, QListWidget, QPushButton, QScrollArea, QSpinBox, QStyledItemDelegate,
                               QTableView, QToolTip, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from twistedpair import config  # noqa: E402
config.update = lambda **c: None
from twistedpair import themes  # noqa: E402
from twistedpair.gui import motion, theme  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {label:68} {detail}")


said = []                                       # what Qt complains about (a rule it cannot read, an unknown property)
NOISE = ("FT_New_Face", "propagateSizeHints", "raise()")      # the off-screen platform talking about itself
qInstallMessageHandler(lambda kind, where, text: any(n in text for n in NOISE) or said.append(text))
app = QApplication([])

# ---------- every theme can be read ----------

t0 = time.perf_counter()
every = [theme.colours(n) for n in theme.all_themes()]
each_ms = (time.perf_counter() - t0) * 1000 / len(every)
EVERYWHERE = ("background", "surface", "panel", "selection", "selection_quiet", "selection_panel", "hover")
RULES = [("foreground", EVERYWHERE, 4.5),
         ("muted", EVERYWHERE, 4.5),
         ("faint", ("background", "surface", "panel"), 3.0),
         ("accent", ("background", "surface", "panel"), 4.5),
         ("error", ("background", "surface", "panel"), 4.5),
         ("on_accent", ("accent_fill",), 4.5),
         ("on_trouble", ("trouble",), 4.5)]
for words, grounds, ratio in RULES:
    worst = min((theme.contrast(getattr(c, words), getattr(c, g)), c.name, g) for c in every for g in grounds)
    where = "every ground, selected rows too" if grounds is EVERYWHERE else ", ".join(grounds)
    check(f"{words}: at least {ratio}:1 on {where}", worst[0] >= ratio,
          f"worst {worst[0]:.2f} ({worst[1]}, {worst[2]})")
short = []
for c in every:
    reach = max(theme.contrast("#ffffff", c.background), theme.contrast("#000000", c.background))
    if theme.contrast(c.foreground, c.background) < min(7.0, reach) - 0.01:
        short.append(c.name)
check("the main text reaches 7:1 wherever black or white can", not short,
      f"{sum(theme.contrast(c.foreground, c.background) >= 7 for c in every)} of {len(every)}; short: {short[:3]}")


def turned(a: str, b: str) -> float:
    """By how many degrees the hue of a and b differ (grey has none)."""
    import math
    (_, x1, y1), (_, x2, y2) = theme.oklab(a), theme.oklab(b)
    if math.hypot(x1, y1) < 0.03 or math.hypot(x2, y2) < 0.03:
        return 0.0
    d = abs(math.degrees(math.atan2(y1, x1) - math.atan2(y2, x2))) % 360
    return min(d, 360 - d)


all_themes = theme.all_themes()
worst = max((turned(c.accent, c.accent_fill), c.name) for c in every)
check("an accent made readable keeps its hue", worst[0] <= 6, f"most turned: {worst[0]:.1f} degrees ({worst[1]})")
needless = [c.name for c in every if c.accent != c.accent_fill
            and min(theme.contrast(c.accent_fill, g) for g in (c.background, c.surface, c.panel)) >= 4.5]
check("an accent that was readable is left alone", not needless,
      f"{sum(c.accent != c.accent_fill for c in every)} moved, {needless[:3]}")
check("the raw accent stays for fills", all(c.accent_fill == str(all_themes[c.name].accent) for c in every))
unseen = [c.name for c in every if theme.distance(c.selection, c.background) < 0.044
          or theme.distance(c.selection_panel, c.panel) < 0.044
          or theme.distance(c.selection_quiet, c.background) < 0.03]
check("a selected row shows on its list, in menus too", not unseen, f"{unseen[:4]}")
weak = [c.name for c in every if theme.distance(c.selection, c.background)
        < 1.15 * theme.distance(c.selection_quiet, c.background)
        or theme.distance(c.selection_quiet, c.background) <= theme.distance(c.hover, c.background)]
check("the keys' row stands out more than a quiet one, that more than hover", not weak, f"{weak[:4]}")
lost = [c.name for c in every if theme.contrast(c.rule_panel, c.panel) < 1.25]
check("a menu's lines can be seen on it", not lost, f"{sum(c.rule_panel != c.rule for c in every)} moved, {lost[:4]}")
alike = [c.name for c in every if theme.distance(c.trouble, c.accent_fill) < 0.15]
check("trouble never looks like the everyday band", not alike, f"{alike[:4]}")
names = "name dark background foreground accent primary surface panel muted faint rule selection soft_accent".split()
check("every name the other modules use is there", all(hasattr(every[0], n) for n in names))
check("a theme asked for again is not worked out again", theme.colours("midnight") is theme.colours("midnight"),
      f"{each_ms:.2f} ms per theme the first time")
check("an unknown theme is the default", theme.colours("no such theme").name == themes.DEFAULT)
odd = theme.Colours(themes.Theme(name="custom", primary="#abc", accent="tomato", foreground=None,
                                 background="#nonsense"))
check("a carelessly written theme.toml still gives colours",
      all(len(v) == 7 for k, v in vars(odd).items() if k not in ("name", "dark")),
      f"{odd.accent_fill} {odd.background}")

# ---------- the stylesheet, at every size ----------


class Rows(QAbstractTableModel):
    def __init__(self, n):
        super().__init__()
        self.n = n

    def rowCount(self, parent=QModelIndex()):
        return self.n

    def columnCount(self, parent=QModelIndex()):
        return 6

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        return "title" if role == Qt.ItemDataRole.DisplayRole else None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        return "title" if role == Qt.ItemDataRole.DisplayRole else None


def table(rows=200, cls=QTableView):
    t = cls()
    t.setModel(Rows(rows))
    t.keep = t.model()
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setShowGrid(False)
    t.verticalHeader().hide()
    t.horizontalHeader().setHighlightSections(False)
    t.verticalHeader().setDefaultSectionSize(theme.row_height())
    return t


class Sample(QWidget):
    """One of everything the sheet draws."""

    def __init__(self):
        super().__init__()
        col = QVBoxLayout(self)
        self.table, self.other = table(), table()
        self.list, self.side = QListWidget(), QListWidget()
        self.side.setObjectName("sidebar")
        for w in (self.list, self.side):
            w.addItems(["one", "two", "three"])
            w.setCurrentRow(1)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.addTopLevelItems([QTreeWidgetItem([n]) for n in ("one", "two")])
        self.combo, self.spin, self.edit = QComboBox(), QSpinBox(), QLineEdit("some words")
        self.combo.addItems(["Framed"])
        self.check = QCheckBox("shown")
        self.word = QPushButton("shuffle")
        self.word.setObjectName("word")
        self.head, self.status = QLabel("late night"), QLabel("Playing")
        self.head.setObjectName("head-title")
        self.status.setObjectName("status")
        for w in (self.table, self.other, self.list, self.side, self.tree, self.combo, self.spin, self.edit, self.check,
                  self.word, self.head, self.status):
            col.addWidget(w)
        self.resize(700, 1300)


def dress(name, size=theme.DEFAULT_SIZE):
    c = theme.colours(name)
    app.setPalette(theme.palette(c))
    app.setStyleSheet(theme.stylesheet(c, size=size))
    app.processEvents()
    return c


def shade(w, x, y) -> str:
    return w.grab().toImage().pixelColor(x, y).name()


c = dress("twistedpair")
s = Sample()
s.show()
s.activateWindow()
app.processEvents()
wrong = []
for size in range(8, 21):
    dress("twistedpair", size)
    row, fm = theme.row_height(size), QFontMetrics(s.list.font())
    for what, w in (("list", s.list), ("sidebar", s.side), ("tree", s.tree)):
        got = w.sizeHintForRow(0)
        if got != row or row < fm.height() + 1:
            wrong.append(f"{size}: {what} row {got}, wanted {row}, text {fm.height()}")
    for w in (s.combo, s.spin, s.edit, s.check, s.word):
        if w.sizeHint().height() < fm.height() + 2:
            wrong.append(f"{size}: {type(w).__name__} {w.sizeHint().height()} high for {fm.height()} px of text")
    if abs(s.head.font().pointSizeF() / size - 1.7) > 0.08:
        wrong.append(f"{size}: head-title {s.head.font().pointSizeF()}")
check("rows, controls and titles fit their text from 8 to 20 points", not wrong, "; ".join(wrong[:3]))
check("the usual size has rows of 22 to 24", 22 <= theme.row_height(theme.DEFAULT_SIZE) <= 24
      and theme.DEFAULT_SIZE in theme.TEXT_SIZES and (theme.TEXT_SIZES[0], theme.TEXT_SIZES[-1]) == (9, 18),
      f"{theme.row_height()} px")
check("a size out of range is held to it, everywhere alike",
      theme.stylesheet(c, size=99) == theme.stylesheet(c, size=20)
      and (theme.row_height(99), theme.text_edge(0)) == (theme.row_height(20), theme.text_edge(8)))
dress("twistedpair", 14)
QToolTip.showText(QPoint(20, 20), "Ishaan Verma")
app.processEvents()
tip = next((w for w in app.topLevelWidgets() if w.metaObject().className() == "QTipLabel"), None)
check("a tooltip speaks in the app's own letters", tip is not None and tip.font().pointSize() == 14
      and "Cascadia" in tip.font().family(), f"{tip and (tip.font().family(), tip.font().pointSize())}")
QToolTip.hideText()
card, on_card = QDialog(), table(5)
card.setLayout(QVBoxLayout())
card.layout().addWidget(on_card)
card.resize(900, 300)
for name in ("mt-paper", "twistedpair"):
    c = dress(name)
    card.show()
    app.processEvents()
    head, rows = on_card.horizontalHeader().viewport(), on_card.viewport()
    got = {shade(w, w.width() - 3, w.height() - 3) for w in (head, rows)}  # beside the columns, under the rows
    check(f"{name}: a table on a card has the card's ground all over", got == {c.panel}, f"{got}, wanted {c.panel}")
card.close()
s.activateWindow()
check("Qt understands every rule", not said, f"{said[:2]}")
theme.EXTRA_CSS.append(lambda c, size: f"QLabel#extra {{ color: {c.accent}; padding: {size}px; }}")
check("other modules can add their rules", "QLabel#extra" in theme.stylesheet(c, size=13)
      and "padding: 13px" in theme.stylesheet(c, size=13))
theme.EXTRA_CSS.clear()

# ---------- the row the keys act on ----------

for name in ("twistedpair", "mt-paper"):
    c = dress(name)
    for t in (s.table, s.other):
        t.selectRow(2)
    s.table.setFocus()
    app.processEvents()
    y, right = theme.row_height() * 2 + 3, s.table.columnViewportPosition(5) + 90
    vp, other = s.table.viewport(), s.other.viewport()
    check(f"{name}: the row the keys act on is tinted, with a bar",
          (shade(vp, right, y), shade(vp, 1, y)) == (c.selection, c.accent), f"{shade(vp, right, y)} {shade(vp, 1, y)}")
    check(f"{name}: in a list without the keys it is quiet, without a bar",
          (shade(other, right, y), shade(other, 1, y)) == (c.selection_quiet, c.selection_quiet), shade(other, 1, y))
    s.other.setFocus()
    app.processEvents()
    check(f"{name}: the mark follows the keys", shade(vp, 1, y) == c.selection_quiet and shade(other, 1, y) == c.accent)
    s.list.setFocus()
    app.processEvents()
    vp = s.list.viewport()
    y = theme.row_height() + 3
    check(f"{name}: a plain list is marked the same way",
          (shade(vp, vp.width() - 5, y), shade(vp, 1, y)) == (c.selection, c.accent), shade(vp, 1, y))


class Barred(QStyledItemDelegate):
    """How a tree's delegate gives its row the bar of every other list."""

    def __init__(self, tree, look):
        super().__init__(tree)
        self.look = look

    def paint(self, p, option, index):
        super().paint(p, option, index)
        if index.column() == 0 and self.parent().currentIndex() == index and theme.keys_in(self.parent()):
            r = option.rect
            theme.paint_row_bar(p, QRect(0, r.top(), r.width(), r.height()), self.look)


for look in ("colours", "palette"):
    c = dress("mt-paper" if look == "palette" else "twistedpair")
    s.tree.setItemDelegate(Barred(s.tree, c if look == "colours" else theme.palette(c)))
    s.tree.setCurrentItem(s.tree.topLevelItem(0))
    s.tree.setFocus()
    app.processEvents()
    r, vp = s.tree.visualItemRect(s.tree.topLevelItem(0)), s.tree.viewport()
    with_keys = [shade(vp, x, r.center().y()) for x in range(theme.ROW_BAR + 1)]
    s.list.setFocus()
    app.processEvents()
    check(f"a tree's row gets the same bar with the {look}, only while the keys are in it",
          with_keys[:theme.ROW_BAR] == [c.accent] * theme.ROW_BAR and with_keys[-1] == c.selection
          and shade(vp, 0, r.center().y()) == c.selection_quiet, f"{with_keys}")
s.tree.setItemDelegate(QStyledItemDelegate(s.tree))


def first_ink(image, y0, y1, x0, ground) -> int:
    """The leftmost column from x0 on where something is drawn."""
    for x in range(x0, image.width()):
        if any(image.pixelColor(x, y) != ground for y in range(y0, y1)):
            return x
    return -1


c = dress("twistedpair")
apart = []
for size in (9, 11, 14, 18):
    dress("twistedpair", size)
    s.table.verticalHeader().setDefaultSectionSize(theme.row_height(size))
    s.table.scrollToTop()
    app.processEvents()
    head, cells = s.table.horizontalHeader().viewport().grab().toImage(), s.table.viewport().grab().toImage()
    for col in range(3):
        x = s.table.columnViewportPosition(col)
        a = first_ink(head, 2, head.height() - 2, x, QColor(c.background))
        b = first_ink(cells, 2, theme.row_height(size) - 2, x, QColor(c.background))
        if a != b:
            apart.append(f"{size}/{col}: {a} {b}")
        if col == 0 and abs(b - theme.text_edge(size)) > 1:
            apart.append(f"{size}: text starts at {b}, the edge is {theme.text_edge(size)}")
check("column titles stand exactly over their columns, on the page's edge", not apart, "; ".join(apart[:4]))
dress("twistedpair")
plain = shade(s.status, s.status.width() - 3, 3)
s.status.setProperty("tone", "error")
s.status.style().unpolish(s.status)
s.status.style().polish(s.status)
app.processEvents()
check("trouble turns the status band", (plain, shade(s.status, s.status.width() - 3, 3)) == (c.accent_fill, c.trouble))
s.close()

# ---------- putting the sheet on ----------


class Styled(QWidget):
    count = 0

    def changeEvent(self, event):
        super().changeEvent(event)
        Styled.count += event.type() == QEvent.Type.StyleChange


root = Styled()
inner, n = root, 1
for _ in range(12):                             # as deep as the pages of the window
    inner = Styled(inner)
    n += 1
deep = QLabel("words", inner)
root.show()
app.processEvents()
c, other_ = theme.colours("twistedpair"), theme.colours("mt-paper")
theme.wear(root, theme.stylesheet(other_), theme.palette(other_))
Styled.count = 0
changed = theme.wear(root, theme.stylesheet(c, size=14), theme.palette(c))
check("a new sheet reaches every widget once or twice, not once for every widget it is in", changed
      and n <= Styled.count <= 2 * n, f"{Styled.count} for {n} widgets")
Styled.count = 0
check("the same sheet again costs nothing", not theme.wear(root, theme.stylesheet(c, size=14), theme.palette(c))
      and Styled.count == 0)
under = QDialog(root)
under.setLayout(QVBoxLayout())
under.layout().addWidget(QLabel("a card", under))
under.show()
app.processEvents()
check("what opens over the window wears it too", under.grab().toImage().pixelColor(2, 2).name() == c.panel
      and deep.font().pointSize() == under.font().pointSize() == 14, f"{deep.font().pointSize()} pt")
root.close()
app.setStyleSheet(theme.stylesheet(c))

# ---------- less motion ----------

asked = []
real = motion.windows_reduces
motion.windows_reduces = lambda: asked.append(1) or True
motion._asked = (None, 0.0)
answers = [motion.reduced_motion() for _ in range(50)]
check("Windows is asked once, not at every notch", all(answers) and len(asked) == 1,
      f"asked {len(asked)} time(s) for 50")
motion.set_override(False)
check("the app's own setting comes first", motion.reduced_motion() is False and motion.duration(120) == 120)
motion.set_override(None)
check("and can leave it to Windows again", motion.reduced_motion() is True and motion.duration(120) == 0)
motion.windows_reduces, motion._asked = real, (None, 0.0)
check("Windows' setting can be read here", isinstance(motion.reduced_motion(), bool),
      f"reduced: {motion.reduced_motion()}")

# ---------- the wheel ----------

motion.set_override(False)
smooth = motion.SmoothScroll()
steps, settled = [], []
smooth.scrolled.connect(lambda v: steps.append((time.perf_counter(), v.verticalScrollBar().value())))
smooth.settled.connect(settled.append)


class Deaf(QTableView):
    """A table with a wheelEvent of its own, as a page may have."""
    asked = 0

    def wheelEvent(self, event):
        Deaf.asked += 1
        super().wheelEvent(event)

    def paintEvent(self, event):
        self.painted = event.rect().height()
        super().paintEvent(event)


big = table(10_000, Deaf)
big.resize(900, 640)
big.show()
big.activateWindow()
smooth.install(big)
smooth.install(big)                             # twice does no harm
app.processEvents()
bar = big.verticalScrollBar()
NOTCH = QApplication.wheelScrollLines() * bar.singleStep()


def wheel(view, notches=0.0, pixels=0, mods=Qt.KeyboardModifier.NoModifier) -> None:
    vp = view.viewport()
    p = QPointF(vp.rect().center())
    app.sendEvent(vp, QWheelEvent(p, QPointF(vp.mapToGlobal(p.toPoint())), QPoint(0, pixels),
                                  QPoint(0, round(120 * notches)), Qt.MouseButton.NoButton, mods,
                                  Qt.ScrollPhase.NoScrollPhase, False))


def run(ms=400, until=None) -> float:
    t = time.perf_counter()
    while (time.perf_counter() - t) * 1000 < ms and not (until and until()):
        app.processEvents()
        time.sleep(0.0005)
    return (time.perf_counter() - t) * 1000


def rest(view=big) -> float:
    return run(600, lambda: not smooth.gliding(view))


wheel(big, -1)
first = bar.value()
took = rest()
seen = [v for _, v in steps]
check("the first step comes with the notch itself", 0 < first < NOTCH, f"{first} of {NOTCH} px at once")
check("a glide ends exactly where the notch points", bar.value() == NOTCH and settled == [big], f"{bar.value()} px")
check("in about 140 ms", 90 <= took <= 230, f"{took:.0f} ms, {len(seen)} steps")
check("without running past or back", seen == sorted(seen) and max(seen) == NOTCH and len(seen) >= 4, f"{seen}")
check("the view's own wheelEvent is not asked meanwhile", Deaf.asked == 0)
big.verticalScrollBar().setValue(0)
steps.clear()
for _ in range(6):
    wheel(big, -1)
    run(25)
rest()
seen = [v for _, v in steps]
check("fast notches add up, exactly", bar.value() == 6 * NOTCH and seen == sorted(seen), f"{bar.value()} = 6 x {NOTCH}")
wheel(big, -3)
run(30)
here = bar.value()
wheel(big, 1)
rest()
check("a notch the other way counts from here", bar.value() == max(0, here - NOTCH), f"{here} -> {bar.value()}")
wheel(big, -4)
run(30)
bar.setValue(5000)
run(200)
check("something else moving the bar ends the glide at once", bar.value() == 5000 and not smooth.gliding(big),
      f"{bar.value()}")
wheel(big, -4)
run(20)
big.scrollTo(big.model().index(9_000, 0))
there = bar.value()
run(200)
check("so does a key that brings another row into view", bar.value() == there and not smooth.gliding(big))
wheel(big, -4)
run(20)
smooth.stop(big)
there = bar.value()
run(150)
check("and stop()", bar.value() == there)
bar.setValue(0)
big.selectRow(3)
wheel(big, -3)
run(20)
there = bar.value()
big.setCurrentIndex(big.model().index(9, 0))    # by key, and in view already: the bar has no reason to move
run(200)
check("a key that chooses a row in view keeps it there", 0 < there == bar.value() and not smooth.gliding(big),
      f"{there} -> {bar.value()}")
wheel(big, -2)
run(20)
big.model().n = 100
big.model().beginResetModel()
big.model().endResetModel()
run(250)
check("a list that got shorter meanwhile stays within its end", bar.value() <= bar.maximum()
      and not smooth.gliding(big))
big.model().beginResetModel()
big.model().n = 10_000
big.model().endResetModel()
app.processEvents()
bar.setValue(0)
steps.clear()
for _ in range(8):
    wheel(big, -0.25)
check("a fine wheel leads directly and loses no pixel", bar.value() == 2 * NOTCH and not smooth.gliding(big),
      f"{bar.value()}")
bar.setValue(0)
wheel(big, -2)
run(20)
wheel(big, -0.5)
rest()
check("a fine bit during a glide does not cut it short", abs(bar.value() - 2.5 * NOTCH) <= 1,
      f"{bar.value()} of {2.5 * NOTCH}")
Deaf.asked = 0
wheel(big, -0.1, pixels=-17)
check("a touchpad's pixels go straight to Qt", Deaf.asked == 1 and not smooth.gliding(big))
bar.setValue(0)
Deaf.asked = 0
wheel(big, 1)
check("at its end a list leaves the wheel to what is around it", Deaf.asked == 1 and bar.value() == 0)
wheel(big, -1, mods=Qt.KeyboardModifier.ControlModifier)
check("the wheel with Ctrl is not ours", not smooth.gliding(big))
bar.setValue(0)
motion.set_override(True)
steps.clear()
settled.clear()
wheel(big, -2)
check("with less motion the list is there at once", bar.value() == 2 * NOTCH and len(steps) == 1 and len(settled) == 1)
motion.set_override(False)

area, inner = QScrollArea(), QWidget()
inner.setLayout(QVBoxLayout())
small = table(3)
small.setFixedHeight(200)
inner.layout().addWidget(small)
inner.layout().addSpacing(3000)
area.setWidget(inner)
area.setWidgetResizable(True)
area.resize(500, 400)
area.show()
smooth.install(area)
smooth.install(small)
app.processEvents()
# as Windows sends it, through the window: a list that does not want the wheel hands it on
QTest.wheelEvent(area.windowHandle(), QPointF(small.viewport().mapTo(area, QPoint(50, 50))), QPoint(0, -120))
rest(area)
check("over a list that does not scroll, the page around it glides", area.verticalScrollBar().value() > 0
      and small.verticalScrollBar().value() == 0, f"{area.verticalScrollBar().value()} px")
wheel(area, -1)
gone = [weakref.ref(area), weakref.ref(small), weakref.ref(area.wheel_glide)]
area.close()
area.deleteLater()                              # in the middle of its glide, as a page that is closed
settled.clear()
steps.clear()
del area, inner, small
run(20)
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
run(180)
gc.collect()
check("a view that goes away takes its glide with it", not any(r() for r in gone), f"{[r() for r in gone if r()]}")


def alive() -> int:
    gc.collect()
    return sum(isinstance(o, (motion._Glide, QTableView)) for o in gc.get_objects())


before = alive()
for _ in range(50):
    brief = table(500)
    brief.resize(300, 300)
    smooth.install(brief)
    brief.show()
    brief.setFocus()
    app.processEvents()
    wheel(brief, -3)                            # still gliding, and with the keys, when it is closed
    brief.close()
    brief.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
del brief
check("50 lists opened and closed leave nothing behind", alive() == before, f"{alive() - before} left")

# ---------- what it costs ----------


def as_drawn(w) -> bool:
    """What is on the (off-screen) screen is what a full repaint would draw."""
    a, b = app.primaryScreen().grabWindow(w.winId()).toImage(), w.grab().toImage()
    rgb = QImage.Format.Format_RGB32
    return a.convertToFormat(rgb) == b.convertToFormat(rgb)


bar.setValue(0)
run(50)
strips, right = [], []
for name in ("midnight", "mt-paper", "twistedpair"):    # each undoes the ground's fill; the first move sees to it
    dress(name)
    theme.mark_focus(None, big)
    for i in range(8):
        bar.setValue(bar.value() + 17)
        app.processEvents()
        if i > 1:
            strips.append(big.painted)
    right.append(as_drawn(big))
    theme.mark_focus(big, None)
check("a scroll draws the strip that came into view, not the list", max(strips) <= 17,
      f"{max(strips)} px of {big.height()}")
check("and leaves exactly what a full repaint would", all(right))
bar.setValue(bar.value() + 1)
app.processEvents()
costs = []
for i in range(120):
    t = time.perf_counter()
    bar.setValue(bar.value() + 17)
    app.processEvents()
    costs.append((time.perf_counter() - t) * 1000)
full = []
for i in range(30):
    t = time.perf_counter()
    big.viewport().repaint()
    full.append((time.perf_counter() - t) * 1000)
t = time.perf_counter()
for _ in range(300):
    theme.stylesheet(c)
built = (time.perf_counter() - t) * 1000 / 300
marks = []
for i in range(40):
    t = time.perf_counter()
    theme.mark_focus(big if i % 2 else None, None if i % 2 else big)
    marks.append((time.perf_counter() - t) * 1000)
check("a frame of a glide over 10,000 rows fits a 60 Hz screen easily", statistics.median(costs) < 8,
      f"median {statistics.median(costs):.2f} ms, slowest {max(costs):.2f}; all of it {statistics.median(full):.2f}")
check("marking the list the keys are in costs next to nothing", statistics.median(marks) < 2,
      f"{statistics.median(marks):.2f} ms; the sheet's text {built:.2f} ms")
check("Qt had nothing to complain about", not said, f"{said[:3]}")
big.close()

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.stdout.flush()
os._exit(1 if failed else 0)
