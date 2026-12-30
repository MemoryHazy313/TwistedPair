"""The video panel's two lists: the filter list
(hold the filter button: tick which filters the button cycles through,
drag them into order, select one to preview it) and the group list (hold
the group button: a YouTube playlist link or a folder per group, a click
plays it). Both apply and save live and stay open beside the video.
"""

import os

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

from .video_player import (ALL_GROUP, BG, BORDER, FAV_GROUP, FAV_OFF, FILTER_NAMES, FONT, REAL_FILTERS, SHORT_MAX,
                           TXT_BRIGHT, TXT_META, TXT_MID, clean_short)

TXT_DIM = "#2a2a2a"
ACCENT = "#7ec8c4"


def show_filter_list(parent, vp, save, accent: str = ACCENT, k: float = 1.0):
    """Returns the dialog (non-modal, already shown)."""
    fpx = max(8, round(10 * k))
    dlg = QDialog(parent)
    dlg.setWindowTitle("filters")
    dlg.setStyleSheet(f"""
        QDialog {{ background: {BG}; }}
        QLabel {{ color: {TXT_MID}; background: {BG}; font-family: {FONT}; font-size: {fpx}px; }}
        QListWidget {{
            background: {BG}; color: {TXT_BRIGHT}; border: 1px solid {BORDER};
            font-family: {FONT}; font-size: {fpx}px; outline: none;
        }}
        QListWidget::item {{ padding: 0px {round(4 * k)}px; }}
        QScrollBar:vertical {{ background: {BG}; width: {round(6 * k)}px; margin: 0; }}
        QScrollBar::handle:vertical {{ background: {BORDER}; min-height: {round(20 * k)}px; }}
        QScrollBar::handle:vertical:hover {{ background: {TXT_MID}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: {BG}; }}
        QListWidget::item:selected {{ background: {BORDER}; color: {TXT_BRIGHT}; }}
        QListWidget::item:hover {{ background: #141414; }}
        QListWidget::indicator, QCheckBox::indicator {{
            width: {round(9 * k)}px; height: {round(9 * k)}px;
            border: 1px solid {TXT_MID}; background: {BG};
        }}
        QListWidget::indicator:checked, QCheckBox::indicator:checked {{
            background: {accent}; border-color: {accent};
        }}
        QCheckBox {{ color: {TXT_BRIGHT}; font-family: {FONT}; font-size: {fpx}px; background: {BG}; }}
        QPushButton {{
            background: {BG}; color: {TXT_META}; border: 1px solid {BORDER};
            font-family: {FONT}; font-size: {fpx}px; padding: {round(2 * k)}px {round(6 * k)}px;
        }}
        QPushButton:hover {{ color: {TXT_BRIGHT}; border-color: {TXT_MID}; }}
    """)
    outer = QVBoxLayout(dlg)
    pad = round(10 * k)
    outer.setContentsMargins(pad, pad, pad, pad)
    outer.setSpacing(round(6 * k))
    outer.addWidget(QLabel("click: look at it  ·  tick: one of yours  ·  drag: its place"))

    lst = QListWidget()
    lst.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
    lst.setDefaultDropAction(Qt.DropAction.MoveAction)
    lst.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    lst.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    outer.addWidget(lst, 1)

    loop_cb = QCheckBox("loop: the ticked ones take turns, with the beat")
    outer.addWidget(loop_cb)

    row = QHBoxLayout()
    row.setSpacing(round(6 * k))
    b_up, b_down = QPushButton("[up]"), QPushButton("[down]")
    b_all, b_reset, b_done = QPushButton("[all]"), QPushButton("[reset]"), QPushButton("[done]")
    for b in (b_up, b_down, b_all, b_reset):
        row.addWidget(b)
    row.addStretch()
    row.addWidget(b_done)
    outer.addLayout(row)

    state = {"loading": False}
    row_h = round(19 * k)
    lst.setUniformItemSizes(True)

    def fill(order, off, _loop=True):
        state["loading"] = True
        lst.clear()
        for label in order:
            it = QListWidgetItem(f"{label:<7} {FILTER_NAMES.get(label, '')}")
            it.setData(Qt.ItemDataRole.UserRole, label)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                        | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsDragEnabled)
            it.setCheckState(Qt.CheckState.Unchecked if label in off else Qt.CheckState.Checked)
            it.setSizeHint(QSize(0, row_h))
            lst.addItem(it)
        state["loading"] = False

    def apply():
        if state["loading"]:
            return
        order, off = [], []
        for i in range(lst.count()):
            it = lst.item(i)
            label = it.data(Qt.ItemDataRole.UserRole)
            order.append(label)
            if it.checkState() != Qt.CheckState.Checked:
                off.append(label)
        vp.set_filter_list(order, off)
        show_loop()
        save()

    def show_loop(*_):
        """It may also be switched by the words under the video, or by choosing one filter."""
        loop_cb.blockSignals(True)
        loop_cb.setChecked(vp.looping())
        loop_cb.setEnabled("[loop]" in vp._filter_labels)
        loop_cb.blockSignals(False)

    def move(step):
        r = lst.currentRow()
        if r < 0 or not 0 <= r + step < lst.count():
            return
        state["loading"] = True
        it = lst.takeItem(r)
        lst.insertItem(r + step, it)
        lst.setCurrentRow(r + step)
        state["loading"] = False
        apply()

    def all_on():
        state["loading"] = True
        for i in range(lst.count()):
            lst.item(i).setCheckState(Qt.CheckState.Checked)
        state["loading"] = False
        apply()

    def reset():
        fill(list(REAL_FILTERS), [])
        apply()

    def select_shown(label):
        state["syncing"] = True
        match = [i for i in range(lst.count()) if lst.item(i).data(Qt.ItemDataRole.UserRole) == label]
        if match:
            lst.setCurrentRow(match[0])
        else:
            lst.clearSelection()
            lst.setCurrentItem(None)
        state["syncing"] = False

    def on_current(cur, _prev):
        if cur is not None and not state["loading"] and not state.get("syncing"):
            vp.preview_filter(cur.data(Qt.ItemDataRole.UserRole))

    fill(*vp.filter_list_state())
    select_shown(vp.shown_filter())
    lst.currentItemChanged.connect(on_current)
    vp.filter_changed.connect(select_shown)
    lst.itemChanged.connect(lambda _it: apply())
    lst.model().rowsMoved.connect(lambda *_a: QTimer.singleShot(0, apply))
    lst.model().rowsInserted.connect(lambda *_a: QTimer.singleShot(0, apply))
    show_loop()
    vp.filter_changed.connect(show_loop)
    loop_cb.toggled.connect(lambda on: (vp.set_looping(on), save()))
    b_up.clicked.connect(lambda: move(-1))
    b_down.clicked.connect(lambda: move(1))
    b_all.clicked.connect(all_on)
    b_reset.clicked.connect(reset)
    b_done.clicked.connect(dlg.accept)

    scr = parent.screen().availableGeometry() if parent is not None and parent.screen() else None
    rows_h = round(len(REAL_FILTERS) * 19 * k + 118 * k)
    if scr is not None:
        rows_h = min(rows_h, scr.height() - 80)
    dlg.resize(round(330 * k), rows_h)

    def closed(_result=0):
        try:
            vp.filter_changed.disconnect(select_shown)
            vp.filter_changed.disconnect(show_loop)
        except (TypeError, RuntimeError):
            pass
        vp.end_preview()

    dlg.finished.connect(closed)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    dlg.setModal(False)
    b_done.setDefault(True)
    b_done.setFocus()
    dlg.show()
    b_done.setFocus()
    return dlg


def show_group_list(parent, vp, save, accent: str = ACCENT, k: float = 1.0):
    """Returns the dialog (non-modal, already shown)."""
    fpx = max(8, round(10 * k))
    dlg = QDialog(parent)
    dlg.setWindowTitle("video playlists")
    dlg.setStyleSheet(f"""
        QDialog {{ background: {BG}; }}
        QLabel {{ color: {TXT_MID}; background: {BG}; font-family: {FONT}; font-size: {fpx}px; }}
        QLineEdit {{
            background: {BG}; color: {TXT_BRIGHT}; border: 1px solid {BORDER};
            font-family: {FONT}; font-size: {fpx}px; padding: {round(2 * k)}px {round(4 * k)}px;
            selection-background-color: {TXT_MID};
        }}
        QLineEdit:focus {{ border-color: {TXT_MID}; }}
        QPushButton {{
            background: {BG}; color: {TXT_META}; border: 1px solid {BORDER};
            font-family: {FONT}; font-size: {fpx}px; padding: {round(2 * k)}px {round(6 * k)}px;
            text-align: left;
        }}
        QPushButton:hover {{ color: {TXT_BRIGHT}; border-color: {TXT_MID}; }}
        QPushButton:disabled {{ color: {TXT_DIM}; }}
    """)
    outer = QVBoxLayout(dlg)
    pad = round(10 * k)
    outer.setContentsMargins(pad, pad, pad, pad)
    outer.setSpacing(round(8 * k))
    outer.addWidget(QLabel("click one to play it  ·  name  ·  short name (empty = from the name)"
                           "  ·  YouTube playlist link or a folder of videos"))
    host = {"w": None}
    rows = []
    holder = QVBoxLayout()
    outer.addLayout(holder)

    def field(text, width, placeholder=""):
        e = QLineEdit(text)
        e.setPlaceholderText(placeholder)
        e.setMinimumWidth(round(width * k))
        return e

    def build(focus_label=None):
        for r in rows:
            commit_row(r)
            for key in ("name", "short", "link"):
                if r[key] is not None:
                    r[key].blockSignals(True)
        rows.clear()
        if host["w"] is not None:
            host["w"].hide()
            host["w"].deleteLater()
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(round(6 * k))
        grid.setVerticalSpacing(round(4 * k))
        for i, label in enumerate(vp.group_labels()):
            fixed = label in (ALL_GROUP, FAV_GROUP)
            r = {"label": label, "name": None, "short": None, "link": None}
            r["play"] = QPushButton(label)
            r["play"].setAutoDefault(False)
            r["play"].clicked.connect(lambda _c=False, r=r: vp.set_group(r["label"]))
            grid.addWidget(r["play"], i, 0)
            if fixed:
                grid.addWidget(QLabel(vp.group_name(label)), i, 1, 1, 2)
            else:
                r["name"] = field(vp.group_name(label), 110)
                r["short"] = field(label.strip("[]"), 44, "auto")
                r["short"].setMaxLength(SHORT_MAX)
                grid.addWidget(r["name"], i, 1)
                grid.addWidget(r["short"], i, 2)
            if label == FAV_GROUP:
                grid.addWidget(QLabel(f"mark videos with {FAV_OFF} on the video"), i, 3)
            else:
                r["link"] = field(vp.group_link(label), 220,
                                  "built-in playlist" if label == ALL_GROUP
                                  else "youtube.com/playlist?list=...  or a folder")
                grid.addWidget(r["link"], i, 3)
                pick = QPushButton("[folder]")
                pick.setAutoDefault(False)
                pick.clicked.connect(lambda _c=False, r=r: pick_folder(r))
                grid.addWidget(pick, i, 4)
            r["status"] = QLabel()
            r["status"].setMinimumWidth(round(120 * k))
            grid.addWidget(r["status"], i, 5)
            if not fixed:
                rm = QPushButton("[x]")
                rm.setAutoDefault(False)
                rm.clicked.connect(lambda _c=False, r=r: remove(r))
                grid.addWidget(rm, i, 6)
            for key in ("name", "short", "link"):
                if r[key] is not None:
                    r[key].editingFinished.connect(lambda r=r: commit_row(r))
            rows.append(r)
        grid.setColumnStretch(3, 1)
        holder.addWidget(w)
        host["w"] = w
        refresh()
        focus = next((r for r in rows if r["label"] == focus_label), None)
        if focus is not None and focus["name"] is not None:
            focus["name"].setFocus()
            focus["name"].selectAll()

    def commit_row(r):
        changed = False
        if r["name"] is not None:
            before = r["label"]
            name = " ".join(r["name"].text().split())
            if name and name != vp.group_name(r["label"]):
                r["label"] = vp.rename_group(r["label"], name=name)
                changed = True
            short = clean_short(r["short"].text())
            if short != before.strip("[]"):
                r["label"] = vp.rename_group(r["label"], short=short)
                changed = True
        if r["link"] is not None and r["link"].text().strip() != vp.group_link(r["label"]):
            vp.set_group_link(r["label"], r["link"].text())
            changed = True
        if changed:
            refresh()
            save()

    def remove(r):
        vp.remove_group(r["label"])
        build()

    def pick_folder(r):
        start = vp.group_folder(r["label"]) or os.path.join(os.path.expanduser("~"), "Downloads")
        path = QFileDialog.getExistingDirectory(dlg, "folder of videos", start)
        if path:
            r["link"].setText(os.path.normpath(path))
            commit_row(r)

    def add():
        build(focus_label=vp.add_group())

    def refresh():
        cur = vp.current_group()
        for r in rows:
            label = r["label"]
            r["play"].setText(label)
            r["play"].setEnabled(vp.group_available(label))
            on = label == cur
            r["play"].setStyleSheet(f"color: {accent}; border-color: {accent};" if on else "")
            r["status"].setText(vp.group_status(label) + ("  · playing" if on else ""))
            if r["short"] is not None and not r["short"].hasFocus():
                r["short"].setText(label.strip("[]"))
            if r["name"] is not None and not r["name"].hasFocus():
                r["name"].setText(vp.group_name(label))

    row = QHBoxLayout()
    b_add = QPushButton("[+ group]")
    row.addWidget(b_add)
    row.addStretch()
    b_done = QPushButton("[done]")
    row.addWidget(b_done)
    outer.addLayout(row)

    def on_change():
        refresh()
        save()

    build()
    vp.groups_changed.connect(on_change)
    b_add.clicked.connect(add)
    b_done.clicked.connect(dlg.accept)

    def closed(_result=0):
        for r in rows:
            commit_row(r)
        try:
            vp.groups_changed.disconnect(on_change)
        except (TypeError, RuntimeError):
            pass

    dlg.finished.connect(closed)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    dlg.setModal(False)
    dlg.resize(round(660 * k), dlg.sizeHint().height())
    for w in (b_done, b_add):
        w.setAutoDefault(False)
        w.setDefault(False)
    dlg.show()
    b_done.setFocus()
    return dlg
