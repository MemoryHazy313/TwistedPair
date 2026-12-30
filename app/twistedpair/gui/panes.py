"""The Panes layout: the window as boxes the user arranges, the way a tiling
desktop does. Columns side by side, boxes on top of each other in them; every
edge can be dragged. A box's title opens its menu: what it shows, where it
stands, taken away, a new one beside it. Everything can be done with the keys
in that menu, too. What each box holds are the window's own widgets, moved in
here and back out again when another layout is chosen (window.to_panes).
"""

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QSizePolicy, QSplitter, QVBoxLayout, QWidget

from . import keys
from .nowplaying import Word, set_mark
from .shelf import blank

# every layout: (key, name, what it shows). The menu and Settings both offer this list
LAYOUTS = [("desktop", "Shelves", "sidebar, the list, and cover, video or visuals over the lyrics"),
           ("stage", "Stage", "cover, video or visuals large at the top, the list under them"),
           ("panes", "Panes", "boxes you arrange: drag their edges, click a title for the rest"),
           ("framed", "Framed", "sidebar, the list, the lyrics on the right"),
           ("classic", "Classic", "sidebar and the list; no lyrics"),
           ("tabs", "Tabs", "page names along the top, the list full width")]
# (key, the title, what it is called in the menu)
KINDS = (("page", "music", "The pages and lists"), ("nav", "go to", "The names of the pages"),
         ("playlists", "playlists", "Your playlists"), ("picture", "picture", "Cover, video or visuals"),
         ("lyrics", "lyrics", "Lyrics"), ("queue", "next", "What plays next"), ("week", "this week", "How much you listened this week"))
NAMES = {k: name for k, _t, name in KINDS}
TITLES = {k: t for k, t, _n in KINDS}
USUAL = [[2, [["nav", 5], ["playlists", 6]]], [6, [["page", 8], ["week", 3]]], [5, [["picture", 6], ["lyrics", 3], ["queue", 3]]]]
MOST_COLUMNS, SMALL = 5, 60


def sound(plan) -> list:
    """The plan as it was saved, or the usual one when it makes no sense:
    [[width, [[what, height], ...]], ...], everything once, the page always."""
    try:
        out, seen = [], set()
        for wide, boxes in plan:
            kept = []
            for what, high in boxes:
                if what in TITLES and what not in seen:
                    seen.add(what)
                    kept.append([what, max(1, int(high))])
            if kept:
                out.append([max(1, int(wide)), kept])
        if "page" in seen and len(out) <= MOST_COLUMNS:
            return out
    except (TypeError, ValueError):
        pass
    return [[w, [list(b) for b in boxes]] for w, boxes in USUAL]


class Pane(QFrame):
    def __init__(self, board, what: str, content):
        super().__init__(board, objectName="pane")
        self.board, self.what, self.content = board, what, content
        col = QVBoxLayout(self)
        col.setContentsMargins(1, 0, 1, 1)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 4, 0)
        self.title = Word(TITLES[what], "pane")
        self.title.setProperty("main", "true")
        self.title.setToolTip("what this box shows and where it stands")
        self.title.setAccessibleName(f"box: {NAMES[what]}")
        self.title.clicked.connect(lambda _=False: board.open_menu(self))
        head.addWidget(self.title)
        head.addStretch(1)
        col.addLayout(head)
        col.addWidget(content, 1)
        content.show()
        self.setMinimumSize(SMALL, SMALL)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)


class Board(QWidget):
    """content(what) gives the widget for a box, retire(what, widget) takes it back."""
    changed = Signal(list)              # the plan, to be remembered

    def __init__(self, content, retire, parent=None):
        super().__init__(parent)
        self.content, self.retire = content, retire
        self.plan, self.panes, self.columns, self.menu = [], {}, None, None
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(6, 6, 6, 6)
        self.resting = QTimer(self)     # the edges are remembered once the hand lets go of them
        self.resting.setSingleShot(True)
        self.resting.setInterval(500)
        self.resting.timeout.connect(self.measure)
        QApplication.instance().focusChanged.connect(self.show_focus)

    # ---------- building ----------

    def show_plan(self, plan, tell: bool = False) -> None:
        plan = sound(plan)
        had = QApplication.focusWidget()
        self.setUpdatesEnabled(False)
        try:
            self.clear()
            self.plan = plan
            self.columns = QSplitter(Qt.Orientation.Horizontal)
            for _w, boxes in plan:
                column = QSplitter(Qt.Orientation.Vertical)
                for what, _h in boxes:
                    self.panes[what] = Pane(self, what, self.content(what))
                    column.addWidget(self.panes[what])
                self.columns.addWidget(column)
            for s in self.splitters():
                s.setChildrenCollapsible(False)
                s.setHandleWidth(6)
                s.splitterMoved.connect(lambda *_: self.resting.start())
            self.box.addWidget(self.columns)
            self.columns.show()                 # now and with its size, not a moment later
            self.box.activate()
            self.share()
        finally:
            self.setUpdatesEnabled(True)
        if had is not None and self.isAncestorOf(had) and had.isVisible():
            had.setFocus()
        QTimer.singleShot(0, self.share)        # once it has its real size
        if tell:
            self.changed.emit(self.plan)

    def settle_edges(self) -> None:
        """An edge dragged a moment ago counts, too (another layout, the end)."""
        if self.resting.isActive():
            self.resting.stop()
            self.measure()

    def clear(self) -> None:
        for what, pane in self.panes.items():
            self.retire(what, pane.content)
        self.panes = {}
        if self.columns is not None:
            self.box.removeWidget(self.columns)
            self.columns.setParent(None)
            self.columns.deleteLater()
            self.columns = None

    def splitters(self) -> list:
        return [self.columns] + [self.columns.widget(i) for i in range(self.columns.count())] if self.columns is not None else []

    def share(self) -> None:
        """The room, by the plan's shares."""
        if self.columns is None:
            return
        for s, parts in zip(self.splitters(), [[w for w, _b in self.plan]] + [[h for _k, h in b] for _w, b in self.plan]):
            room = max(1, s.width() if s.orientation() == Qt.Orientation.Horizontal else s.height())
            s.setSizes([max(1, room * p // sum(parts)) for p in parts])

    def measure(self) -> None:
        """The edges as they were dragged."""
        if self.columns is None or not self.isVisible():
            return
        sizes = [s.sizes() for s in self.splitters()]
        plan = [[max(1, w), [[what, max(1, h)] for (what, _), h in zip(boxes, highs)]]
                for (_, boxes), w, highs in zip(self.plan, sizes[0], sizes[1:])]
        if plan != self.plan:
            self.plan = plan
            self.changed.emit(plan)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self.resting.isActive():
            self.share()

    def show_focus(self, _old, new) -> None:
        for pane in self.panes.values():
            set_mark(pane, "inside", new is not None and pane.isAncestorOf(new))

    # ---------- changing ----------

    def place(self, what: str) -> tuple:
        return next((c, r) for c, (_w, boxes) in enumerate(self.plan) for r, (k, _h) in enumerate(boxes) if k == what)

    def edit(self, change) -> None:
        self.measure()
        plan = [[w, [list(b) for b in boxes]] for w, boxes in self.plan]
        change(plan)
        self.show_plan([p for p in plan if p[1]], tell=True)

    def fill(self, what: str, other: str) -> None:
        """This box shows something else; is that in another box, the two change places."""
        def change(plan):
            for _w, boxes in plan:
                for b in boxes:
                    b[0] = {what: other, other: what}.get(b[0], b[0]) if other in self.panes else other if b[0] == what else b[0]
        self.edit(change)

    def move(self, what: str, way: str) -> None:
        def change(plan):
            c, r = self.place(what)
            boxes = plan[c][1]
            if way in ("up", "down"):
                to = r + (1 if way == "down" else -1)
                boxes[r], boxes[to] = boxes[to], boxes[r]
                return
            box, to = boxes.pop(r), c + (1 if way == "right" else -1)
            if 0 <= to < len(plan):
                plan[to][1].insert(min(r, len(plan[to][1])), box)
            else:
                plan.insert(0 if to < 0 else len(plan), [max(1, plan[c][0] // 2), [box]])
        self.edit(change)

    def can_move(self, what: str, way: str) -> bool:
        c, r = self.place(what)
        alone = len(self.plan[c][1]) == 1
        if way == "up":
            return r > 0
        if way == "down":
            return r < len(self.plan[c][1]) - 1
        at_edge = c == (0 if way == "left" else len(self.plan) - 1)
        return not at_edge or (not alone and len(self.plan) < MOST_COLUMNS)

    def take_away(self, what: str) -> None:
        self.edit(lambda plan: [p.__setitem__(1, [b for b in p[1] if b[0] != what]) for p in plan])

    def add(self, what: str, under: str) -> None:
        def change(plan):
            c, r = self.place(under)
            boxes = plan[c][1]
            boxes[r][1] = max(1, boxes[r][1] // 2)
            boxes.insert(r + 1, [what, boxes[r][1]])
        self.edit(change)

    def open_menu(self, pane, at=None) -> None:
        what = pane.what
        menu = keys.Menu(self)
        shows = menu.addMenu("Show here")
        for key, _t, name in KINDS:
            if key != what and (what != "page" or key in self.panes):       # the pages always have a box
                shows.addAction(name + (" (the two change places)" if key in self.panes else ""), lambda k=key: self.fill(what, k))
        away = [k for k, _t, _n in KINDS if k not in self.panes]
        more = menu.addMenu("Add a box under it")
        for key in away:
            more.addAction(NAMES[key], lambda k=key: self.add(k, what))
        more.menuAction().setEnabled(bool(away))
        menu.addSeparator()
        for way in ("left", "right", "up", "down"):
            menu.addAction(f"Move it {way}", lambda w=way: self.move(what, w)).setEnabled(self.can_move(what, way))
        menu.addSeparator()
        menu.addAction("Take this box away", lambda: self.take_away(what)).setEnabled(what != "page")
        menu.addAction("All boxes as they were at first", lambda: self.show_plan(USUAL, tell=True))
        self.menu = menu
        menu.popup(at or pane.title.mapToGlobal(pane.title.rect().bottomLeft()))


class Week(QWidget):
    """How long music played on each of the last seven days, as bars."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.days = []                  # [(day, minutes)], today last
        self.setAccessibleName("how much you listened this week")

    def show_days(self, days: list) -> None:
        self.days = [(str(d), max(0, int(m))) for d, m in days]
        self.setAccessibleDescription(", ".join(f"{d} {self.words(m)}" for d, m in self.days))
        self.update()

    @staticmethod
    def words(minutes: int) -> str:
        return f"{minutes // 60} h {minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"

    def paintEvent(self, _event) -> None:
        if not self.days:
            return
        p, fm, pal = QPainter(self), QFontMetrics(self.font()), self.palette()
        em, n = fm.horizontalAdvance("0"), len(self.days)
        high = min(self.height() / n, fm.height() * 1.6)
        left, right = 5 * em, 9 * em
        room, most = self.width() - left - right - em, max(1, *(m for _d, m in self.days))
        middle = int(Qt.AlignmentFlag.AlignVCenter)
        for i, (day, minutes) in enumerate(self.days):
            y, today = int(i * high), i == n - 1
            if high < fm.height() * 0.9 and i % 2:
                words = False                   # a low box: every bar, every other word
            else:
                words = True
            p.setPen(pal.color(QPalette.ColorRole.Text if today else QPalette.ColorRole.PlaceholderText))
            if words:
                p.drawText(QRect(em, y, left, int(high)), middle, day)
                p.drawText(QRect(self.width() - right, y, right - em, int(high)), middle | int(Qt.AlignmentFlag.AlignRight), self.words(minutes))
            thick = max(3, int(high * 0.55))
            bar = QRect(left, y + (int(high) - thick) // 2, max(0, room), thick)
            p.fillRect(bar, blank(pal))
            p.fillRect(bar.adjusted(0, 0, -round(bar.width() * (1 - minutes / most)), 0), pal.color(QPalette.ColorRole.Accent))
