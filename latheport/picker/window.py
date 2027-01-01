"""The Pick a colour window: the colour (picked, typed, or chosen from a list) in the nine formats with a copy
button each, its nearest name, where it was picked (each coordinate labelled for what it is, each copied with one
click as "x, y"), its contrast on white and black, and three lists: the history, harmonies and the colour index.

Keys, while the window has them: F12 picks from the screen, F10 clears, F9 the history, F8 the colour index,
F7 the harmonies, F6 Settings (ChromaClick's keys, kept to this window instead of taken from every program)."""

from __future__ import annotations

import weakref
from functools import lru_cache

from pixport import colour
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import ask
from ..chrome import Dialog
from ..fields import Filled
from ..theme import THEME
from .history import CHROMACLICK, HARMONY, INDEX, SCREEN, TYPED, Pick, chromaclick_path

INDEX_SHOWN = 400  # the colour index lists this many at most (the count says how many match)


@lru_cache(maxsize=4096)
def swatch_icon(hex_code: str, side: int = 18) -> QIcon:
    pm = QPixmap(side, side)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(128, 128, 128, 140), 1))
    p.setBrush(QColor(hex_code))
    p.drawRoundedRect(0.5, 0.5, side - 1, side - 1, 4, 4)
    p.end()
    return QIcon(pm)


class Swatch(QWidget):
    """The colour, big, with a thin border so white and black still show their edge."""

    def __init__(self, side: int = 96):
        super().__init__()
        self.rgb: tuple[int, int, int] | None = None
        self.setFixedSize(side, side)

    def set_rgb(self, rgb) -> None:
        self.rgb = rgb
        self.update()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect().adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(THEME["border"]), 1))
        if self.rgb is None:
            p.setBrush(QColor(THEME["surface"]))
            p.drawRoundedRect(r, 10, 10)
            p.setPen(QColor(THEME["muted"]))
            p.drawText(r, Qt.AlignCenter, "No colour")
        else:
            p.setBrush(QColor(*self.rgb))
            p.drawRoundedRect(r, 10, 10)
        p.end()


class PickerWindow(Dialog):
    def __init__(self, picker):
        super().__init__(None, "Pick a colour", THEME, resizable=True)
        self._picker = weakref.ref(picker)
        self.setObjectName("pickerWindow")
        self.setWindowFlag(Qt.WindowMinimizeButtonHint, True)
        self.pick: Pick | None = None
        self.hidden_for_pick = False
        self.values: dict[str, QLabel] = {}
        self.copy_buttons: dict[str, QPushButton] = {}
        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(20, 4, 20, 16)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(16)
        self.swatch = Swatch()
        top.addWidget(self.swatch, 0, Qt.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(3)
        self.name = QLabel("Pick a colour from the screen, or type one")
        self.name.setObjectName("dialogName")
        self.name.setWordWrap(True)
        self.detail = QLabel("")
        self.detail.setObjectName("muted")
        info.addWidget(self.name)
        info.addWidget(self.detail)
        self.place_rows = []
        for key in ("xy", "monitor_xy"):
            row = QHBoxLayout()
            row.setSpacing(6)
            label = QLabel("")
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            btn = QPushButton("Copy x, y")
            btn.setObjectName("link")
            btn.clicked.connect(lambda _=False, k=key: self.copy_place(k))
            row.addWidget(label)
            row.addWidget(btn)
            row.addStretch(1)
            info.addLayout(row)
            self.place_rows.append((key, label, btn))
        self.contrast = QLabel("")
        self.contrast.setObjectName("muted")
        info.addWidget(self.contrast)
        info.addStretch(1)
        top.addLayout(info, 1)
        lay.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.pick_btn = QPushButton("Pick from the screen")
        self.pick_btn.setObjectName("primary")
        self.pick_btn.clicked.connect(lambda: self.picker.pick())
        self.typed = QLineEdit()
        self.typed.setPlaceholderText("Or type a colour: #C2410C, rgb(…), hsl(…), a name…")
        self.typed.returnPressed.connect(self.type_colour)
        row.addWidget(self.pick_btn)
        row.addWidget(self.typed, 1)
        lay.addLayout(row)

        self.formats = QWidget()  # shown once there is a colour to write in them
        grid = QGridLayout(self.formats)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(4)
        keys = list(colour.FORMATS)
        for i, key in enumerate(keys):
            cell = QHBoxLayout()
            cell.setSpacing(6)
            name = QLabel(colour.FORMATS[key])
            name.setObjectName("muted")
            name.setFixedWidth(96)
            value = QLabel("–")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setStyleSheet("font-family: Consolas, 'Cascadia Mono', monospace;")
            btn = QPushButton("⧉")
            btn.setToolTip(f"Copy the {colour.FORMATS[key]} value")
            btn.setAccessibleName(f"Copy {colour.FORMATS[key]}")
            btn.setStyleSheet("padding: 0;")  # a button's own would leave the sign no room
            btn.setFixedWidth(34)
            btn.setEnabled(False)
            btn.clicked.connect(lambda _=False, k=key: self.copy_format(k))
            cell.addWidget(name)
            cell.addWidget(value, 1)
            cell.addWidget(btn)
            last_alone = i == len(keys) - 1 and len(keys) % 2 == 1
            grid.addLayout(cell, i // 2, 0 if last_alone else i % 2, 1, 2 if last_alone else 1)
            self.values[key] = value
            self.copy_buttons[key] = btn
        lay.addWidget(self.formats)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        lay.addWidget(self.status)

        tabs = QHBoxLayout()
        tabs.setSpacing(6)
        self.tab_buttons = []
        for i, text in enumerate(("History", "Harmonies", "Colour index")):
            b = QPushButton(text)
            b.setObjectName("pill")
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, n=i: self.show_tab(n))
            tabs.addWidget(b)
            self.tab_buttons.append(b)
        tabs.addStretch(1)
        lay.addLayout(tabs)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)

        # history
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)
        self.history_search = QLineEdit()
        self.history_search.setPlaceholderText("Search the history: a name, #code, numbers, a place")
        self.history_search.textChanged.connect(lambda _t: self.fill_history())
        self.history_list = Filled()
        self.history_list.setObjectName("queue")
        self.history_list.setIconSize(QSize(18, 18))
        self.history_list.itemClicked.connect(self._history_clicked)
        self.history_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.history_list.customContextMenuRequested.connect(self._history_menu)
        row = QHBoxLayout()
        self.import_btn = QPushButton("Copy in ChromaClick's picks")
        self.import_btn.clicked.connect(self.import_chromaclick)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.clicked.connect(self.delete_selected)
        self.clear_btn = QPushButton("Clear…")
        self.clear_btn.clicked.connect(self.clear_history)
        row.addWidget(self.import_btn)
        row.addStretch(1)
        row.addWidget(self.delete_btn)
        row.addWidget(self.clear_btn)
        pl.addWidget(self.history_search)
        pl.addWidget(self.history_list, 1)
        pl.addLayout(row)
        self.stack.addWidget(page)

        # harmonies
        self.harmony_area = QScrollArea()
        self.harmony_area.setWidgetResizable(True)
        self.harmony_area.setFrameShape(QScrollArea.NoFrame)
        self.harmony_body = QWidget()
        self.harmony_area.setWidget(self.harmony_body)
        self.harmony_layout = QVBoxLayout(self.harmony_body)
        self.harmony_layout.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self.harmony_area)

        # colour index
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)
        self.index_search = QLineEdit()
        self.index_search.setPlaceholderText("A name (teal, zürich), a code (#fade or 194, 65, 12)")
        self.index_timer = QTimer(self)
        self.index_timer.setSingleShot(True)
        self.index_timer.setInterval(120)
        self.index_timer.timeout.connect(self.fill_index)
        self.index_search.textChanged.connect(lambda _t: self.index_timer.start())
        self.index_count = QLabel("")
        self.index_count.setObjectName("muted")
        self.index_list = QListWidget()
        self.index_list.setObjectName("queue")
        self.index_list.setIconSize(QSize(18, 18))
        self.index_list.itemClicked.connect(self._index_clicked)
        pl.addWidget(self.index_search)
        pl.addWidget(self.index_count)
        pl.addWidget(self.index_list, 1)
        self.stack.addWidget(page)

        for key, f in (("F12", lambda: self.picker.pick()), ("F10", self.clear_display), ("F9", lambda: self.show_tab(0)),
                       ("F8", lambda: self.show_tab(2)), ("F7", lambda: self.show_tab(1)),
                       ("F6", lambda: self.picker.open_settings())):
            QShortcut(QKeySequence(key), self, f)
        picker.changed.connect(self._changed)
        self.index_filled = False
        self.show_tab(0)
        self.refresh_shortcut()
        self.show_pick(None)
        self.resize(640, 760)

    @property
    def picker(self):
        return self._picker()

    # ---- showing ----
    def present(self) -> None:
        self.refresh_shortcut()
        self.fill_history()
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def hide_for_pick(self) -> None:
        """Out of the way while the overlay is up, so what's under it can be picked too."""
        self.hidden_for_pick = True
        self.hide()

    def back_from_pick(self) -> None:
        if self.hidden_for_pick:
            self.hidden_for_pick = False
            self.present()

    def refresh_shortcut(self) -> None:
        p = self.picker
        if p is None:
            return
        tip = (f"{p.shortcut} anywhere, or F12 here" if p.shortcut_on and p.shortcut_id is not None
               else "F12 here" + (f" ({p.shortcut_error})" if p.shortcut_error else ""))
        self.pick_btn.setText(f"Pick from the screen  ({p.shortcut})" if p.shortcut_on and p.shortcut_id is not None
                              else "Pick from the screen")
        self.pick_btn.setToolTip(tip)
        self.import_btn.setVisible(chromaclick_path().is_file() and not p.history.imported_chromaclick())

    def show_pick(self, pick: Pick | None) -> None:
        self.hidden_for_pick = False
        self.pick = pick
        self.swatch.set_rgb(pick.rgb if pick else None)
        self.formats.setVisible(pick is not None)
        for key, label in self.values.items():
            label.setText(colour.format(pick.rgb, key) if pick else "–")
            self.copy_buttons[key].setEnabled(pick is not None)
        if pick is None:
            self.name.setText("Pick a colour from the screen, or type one")
            self.detail.setText("")
            self.contrast.setText("")
            for _key, label, btn in self.place_rows:
                label.setText("")
                btn.hide()
            self.fill_harmonies()
            return
        from pixport.colour import names
        near = names.nearest(pick.rgb)
        exact = near.delta_e < 0.005
        self.name.setText(near.name if exact else f"Near {near.name}")
        self.detail.setText(f"{pick.hex} · " + (f"named in {names.SOURCES.get(near.source, near.source)}" if exact else
                            f"{near.hex}, a difference of {near.delta_e:.1f} (CIEDE2000)"))
        rows = self._place_texts(pick)
        for (key, label, btn), text in zip(self.place_rows, rows):
            label.setText(text)
            copyable = key == "xy" and pick.has_place or key == "monitor_xy" and bool(pick.monitor_xy())
            btn.setVisible(bool(text) and copyable)
        on_white = colour.contrast(pick.rgb, (255, 255, 255))
        on_black = colour.contrast(pick.rgb, (0, 0, 0))
        self.contrast.setText(f"Contrast {on_white:.2f}:1 on white, {on_black:.2f}:1 on black (text wants 4.5)")
        self.fill_harmonies()

    @staticmethod
    def _place_texts(pick: Pick) -> list[str]:
        if pick.source == SCREEN and pick.has_place:
            mon = ""
            if pick.monitor is not None and pick.mx is not None:
                mon = f"On monitor {pick.monitor}: {pick.mx}, {pick.my}" + (
                    f" (at {pick.percent}%)" if pick.percent and pick.percent != 100 else "")
            return [f"On the desktop: {pick.x}, {pick.y}", mon]
        if pick.source == CHROMACLICK and pick.has_place:
            return [f"On the desktop: {pick.x}, {pick.y} (as ChromaClick saved it)",
                    f"Monitor {pick.monitor}" if pick.monitor is not None else ""]
        return [pick.where_text(), ""]

    def clear_display(self) -> None:
        self.show_pick(None)

    # ---- copying ----
    def _copy(self, text: str, what: str) -> None:
        if text:
            QApplication.clipboard().setText(text)
            self.status.setText(f"Copied {what}: {text}")

    def copy_format(self, key: str) -> None:
        if self.pick is not None:
            self._copy(colour.format(self.pick.rgb, key), colour.FORMATS[key])

    def copy_place(self, key: str) -> None:
        if self.pick is not None:
            if key == "xy":
                self._copy(self.pick.xy(), "the desktop's x, y" if self.pick.source == SCREEN else "x, y")
            else:
                self._copy(self.pick.monitor_xy(), f"monitor {self.pick.monitor}'s x, y")

    # ---- typed ----
    def type_colour(self) -> None:
        text = self.typed.text().strip()
        if not text:
            return
        try:
            rgb = colour.parse(text)
        except ValueError:
            from pixport.colour import names
            hits, _n = names.search(text, limit=1)
            if not hits:
                self.status.setText(f"“{text}” isn't a colour or a colour's name")
                return
            rgb = hits[0].rgb
        self.picker.take(Pick(rgb, TYPED), record=True, show=False)
        self.show_pick(self.picker.last)

    # ---- tabs ----
    def show_tab(self, n: int) -> None:
        self.stack.setCurrentIndex(n)
        for i, b in enumerate(self.tab_buttons):
            b.setChecked(i == n)
        if n == 2 and not self.index_filled:
            self.fill_index()
        if n == 0:
            self.fill_history()

    def _changed(self) -> None:
        if self.isVisible():
            self.fill_history()

    def fill_history(self) -> None:
        p = self.picker
        if p is None:
            return
        picks = p.history.all(self.history_search.text())
        lst = self.history_list
        lst.clear()
        lst.hint = "Nothing in the history matches" if self.history_search.text().strip() else "The colours you pick are kept here"
        for pick in picks:
            r, g, b = pick.rgb
            item = QListWidgetItem(swatch_icon(pick.hex), f"{pick.hex}  {r}, {g}, {b}  {pick.name}\n{pick.where_text()}")
            item.setData(Qt.UserRole, pick)
            item.setToolTip(pick.when)
            lst.addItem(item)
        self.tab_buttons[0].setText(f"History ({p.history.count()})")
        self.delete_btn.setEnabled(bool(picks))
        self.clear_btn.setEnabled(bool(picks))

    def _history_clicked(self, item: QListWidgetItem) -> None:
        pick = item.data(Qt.UserRole)
        if pick is not None:
            self.show_pick(pick)  # with its place, labelled as it was taken

    def _history_menu(self, pos) -> None:
        item = self.history_list.itemAt(pos)
        if item is None:
            return
        pick = item.data(Qt.UserRole)
        m = QMenu(self)
        m.addAction("Show it", lambda: self.show_pick(pick))
        m.addAction(f"Copy {pick.hex}", lambda: self._copy(pick.hex, "HEX"))
        if pick.has_place:
            m.addAction(f"Copy {pick.xy()}", lambda: self._copy(pick.xy(), "x, y"))
        if pick.monitor_xy():
            m.addAction(f"Copy {pick.monitor_xy()} (monitor {pick.monitor})",
                        lambda: self._copy(pick.monitor_xy(), f"monitor {pick.monitor}'s x, y"))
        m.addSeparator()
        m.addAction("Delete", lambda: self._delete(pick))
        self._menu = m
        m.popup(self.history_list.viewport().mapToGlobal(pos))

    def _delete(self, pick: Pick) -> None:
        if pick.id is not None:
            self.picker.history.delete(pick.id)
            self.fill_history()

    def delete_selected(self) -> None:
        item = self.history_list.currentItem()
        if item is not None:
            self._delete(item.data(Qt.UserRole))

    def clear_history(self) -> None:
        n = self.picker.history.count()
        if ask.choose(self, "Clear the history", f"Delete all {n} picks from the history? This can't be undone.",
                      (("Cancel", "cancel"), ("Delete them", "delete"))) == "delete":
            self.picker.history.clear()
            self.picker.changed.emit()
            self.fill_history()

    def import_chromaclick(self) -> None:
        try:
            n = self.picker.history.import_chromaclick()
        except Exception as exc:  # noqa: BLE001 - a damaged or locked file: say so, change nothing
            self.status.setText(f"Couldn't read ChromaClick's picks: {exc}")
            return
        self.status.setText(f"Copied in {n} of ChromaClick's picks (its own file is left as it was)")
        self.picker.changed.emit()
        self.refresh_shortcut()
        self.fill_history()

    # ---- harmonies ----
    def fill_harmonies(self) -> None:
        lay = self.harmony_layout
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        if self.pick is None:
            empty = QLabel("Pick or type a colour first.")
            empty.setObjectName("empty")
            lay.addWidget(empty)
            lay.addStretch(1)
            return
        for title, items in colour.harmonies(self.pick.rgb):
            label = QLabel(title)
            label.setObjectName("section")
            lay.addWidget(label)
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(6)
            for text, rgb in items:
                hx = colour.to_hex(rgb)
                b = QPushButton(swatch_icon(hx, 16), f"{hx}  {text}")
                b.setToolTip(f"Use {hx} ({colour.format(rgb, 'rgb')})")
                b.clicked.connect(lambda _=False, c=rgb: self._use(c, HARMONY))
                rl.addWidget(b)
            rl.addStretch(1)
            lay.addWidget(row)
        lay.addStretch(1)

    def _use(self, rgb, source: str) -> None:
        self.picker.take(Pick(tuple(rgb), source), record=False, show=False)
        self.show_pick(self.picker.last)

    # ---- the colour index ----
    def fill_index(self) -> None:
        from pixport.colour import names
        hits, n = names.search(self.index_search.text(), limit=INDEX_SHOWN)
        self.index_filled = True
        self.index_list.clear()
        for h in hits:
            item = QListWidgetItem(swatch_icon(h.hex), f"{h.name}  ·  {h.hex}  {colour.format(h.rgb, 'rgb')}  "
                                                       f"({names.SOURCES.get(h.source, h.source)})")
            item.setData(Qt.UserRole, h.rgb)
            self.index_list.addItem(item)
        self.index_count.setText(f"{n:,} colours" + (f" (the first {INDEX_SHOWN} shown)" if n > INDEX_SHOWN else ""))

    def _index_clicked(self, item: QListWidgetItem) -> None:
        rgb = item.data(Qt.UserRole)
        if rgb is not None:
            self._use(rgb, INDEX)
