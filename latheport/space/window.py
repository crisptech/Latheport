"""Space: what takes up a drive or folder, and getting it back. A window of its own (the tray's Disk space..., or
`Latheport.exe --space [folder]`): pick a drive or folder, diskport scans it, then a list on the left (Folders,
Biggest files, By kind, Old and large, Duplicates) and a map on the right, every file a tile sized by what it takes
on the drive and coloured by its kind; the kinds under the map filter it. Selected rows go to the Recycle Bin
(recycle.py: refused for Windows and program folders, asked first) or are shown in File Explorer.
The numbers are model.py's; nothing here is written to disk except through recycle.move."""

from __future__ import annotations

import os
import shutil
import string
import sys
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyledItemDelegate,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import reveal, textsize, theme
from ..chrome import CaptionButtons, Frameless
from ..fields import Rows
from . import model
from .kinds import KINDS

KIND_NAMES = {"video": "Video", "pictures": "Pictures", "sound": "Sound", "documents": "Documents",
              "archives": "Archives", "programs": "Programs", "system": "System files", "other": "Other"}
KIND_COLOURS = {"video": "#d9653b", "pictures": "#3f9e6e", "sound": "#c24f86", "documents": "#3c7fc4",
                "archives": "#c9a227", "programs": "#7a62c4", "system": "#8a8f98", "other": "#4fa3a3"}
TABS = ("Folders", "Biggest files", "By kind", "Old and large", "Duplicates")
ROW = Qt.UserRole + 1  # a list item's tree row (or a path, for duplicates)
POLL_MS = 120
_OPEN: list[SpaceWindow] = []


def drives() -> list[tuple[str, int, int]]:
    """(root, total, free) for each drive Windows has a letter for and can say the size of."""
    out = []
    for letter in string.ascii_uppercase if sys.platform == "win32" else ():
        root = f"{letter}:\\"
        if os.path.exists(root):
            try:
                u = shutil.disk_usage(root)
            except OSError:
                continue
            out.append((root, u.total, u.free))
    return out


def show_in_folder(path: str) -> None:
    if sys.platform == "win32":
        reveal.reveal(Path(os.path.normpath(path)))


class Finish(QThread):
    """The scan's arrays turned into a model.Tree, kinds included, off the window's thread."""
    made = Signal(object)

    def __init__(self, snap, root):
        super().__init__()
        self.snap, self.root = snap, root

    def run(self):
        try:
            tree = model.Tree(self.snap, self.root)
            tree.kind  # noqa: B018  (worked out here, not on the first paint)
            self.made.emit(tree)
        except Exception as e:  # noqa: BLE001  (shown in the window)
            self.made.emit(e)


class DupJob(QThread):
    progress = Signal(float, float)
    done = Signal(object)

    def __init__(self, entries):
        super().__init__()
        self.entries = entries
        self.stop = False

    def run(self):
        from .duplicates import find_duplicates
        self.done.emit(find_duplicates(self.entries, cancel=lambda: self.stop,
                                       progress=lambda a, b: self.progress.emit(float(a), float(b))))


def ink(back: QColor) -> str:
    """Black or white, whichever reads better on `back`."""
    def light(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    y = 0.2126 * light(back.redF()) + 0.7152 * light(back.greenF()) + 0.0722 * light(back.blueF())
    return "#000000" if (y + 0.05) / 0.05 >= 1.05 / (y + 0.05) else "#ffffff"


def sign(folder: bool, t: dict[str, str]) -> QIcon:
    """A folder or a file, drawn in the program's own lines."""
    pic = QPixmap(48, 48)
    pic.setDevicePixelRatio(3)
    pic.fill(Qt.transparent)
    p = QPainter(pic)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(t["accent"] if folder else t["muted"]), 1.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    corners = ((2, 13), (2, 3.5), (6.2, 3.5), (7.8, 5.2), (14, 5.2), (14, 13)) if folder else ((3.5, 1.8), (9.5, 1.8), (12.5, 4.8), (12.5, 14.2), (3.5, 14.2))
    p.drawPolygon([QPointF(x, y) for x, y in corners])
    if not folder:
        p.drawPolyline([QPointF(9.5, 1.8), QPointF(9.5, 4.8), QPointF(12.5, 4.8)])
    p.end()
    return QIcon(pic)


class Bar(QStyledItemDelegate):
    """A size column's share of the folder as a bar behind the number."""

    def paint(self, p, opt, index):
        share = index.data(Qt.UserRole + 2)
        if share is not None:
            t = theme.THEME
            r = QRectF(opt.rect).adjusted(4, 5, -4, -5)
            p.save()
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(t["border"]))
            p.drawRoundedRect(r, 3, 3)
            p.setBrush(QColor(t["accent"]))
            p.drawRoundedRect(QRectF(r.x(), r.y(), max(2.0, r.width() * share), r.height()), 3, 3)
            p.restore()
            return
        super().paint(p, opt, index)


class MapView(QWidget):
    """The map: tiles from model.layout, drawn once into a picture and only redrawn for a new folder, size or
    filter. Hover says what a tile is; a click selects it, a double-click on a folder goes in."""
    picked = Signal(int)
    entered = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setMinimumSize(240, 200)
        self.tree: model.Tree | None = None
        self.row = 0
        self.only: set[str] = set()  # kinds shown; empty: all
        self.selected = -1
        self.tiles: list[model.Tile] = []
        self._pic: QPixmap | None = None
        self.layout_ms = 0.0

    def show_folder(self, tree, row):
        self.tree, self.row = tree, row
        self._pic = None
        self.update()

    def set_filter(self, only):
        self.only = set(only)
        self._pic = None
        self.update()

    def select(self, row):
        self.selected = row
        self.update()

    def resizeEvent(self, e):
        self._pic = None
        super().resizeEvent(e)

    def _colour(self, tile) -> QColor:
        t = theme.THEME
        tree = self.tree
        if tree.folder[tile.row]:
            c = QColor(t["surface"])
            return c.lighter(108 + 6 * min(tile.depth, 4)) if theme.is_dark() else c.darker(100 + 4 * min(tile.depth, 4))
        kind = KINDS[tree.kind[tile.row]]
        c = QColor(KIND_COLOURS[kind])
        if self.only and kind not in self.only:
            c = QColor(t["border"])
        return c

    def _draw(self):
        ratio = self.devicePixelRatioF()
        pic = QPixmap(int(self.width() * ratio), int(self.height() * ratio))
        pic.setDevicePixelRatio(ratio)
        t = theme.THEME
        pic.fill(QColor(t["bg"]))
        if self.tree is None:
            self._pic = pic
            return
        t0 = time.perf_counter()
        self.tiles = model.layout(self.tree, self.row, self.width(), self.height())
        self.layout_ms = (time.perf_counter() - t0) * 1000
        p = QPainter(pic)
        edge = QColor(t["bg"])
        small = QFont(self.font())
        small.setPointSizeF(8)
        p.setFont(small)
        for tile in self.tiles:
            r = QRectF(tile.x, tile.y, tile.w, tile.h)
            p.fillRect(r, self._colour(tile))
            if tile.w > 4 and tile.h > 4:
                p.setPen(QPen(edge, 1))
                p.drawRect(r.adjusted(0, 0, -1, -1))
            if self.tree.folder[tile.row] and tile.w > 60 and tile.h > 42:
                p.setPen(QColor(t["text"]))
                fm = p.fontMetrics()
                size = model.size_text(self.tree.size[tile.row])
                room = int(tile.w - 8) - fm.horizontalAdvance(f"  {size}")
                name = fm.elidedText(self.tree.name(tile.row), Qt.ElideRight, room) if room > 24 else ""
                label = f"{name}  {size}" if name else size  # the size stays whole; only the name gives way
                if fm.horizontalAdvance(label) <= tile.w - 8:
                    p.drawText(r.adjusted(4, 1, -4, 0), Qt.AlignLeft | Qt.AlignTop, label)
            elif not self.tree.folder[tile.row] and tile.w > 60 and tile.h > 20:  # a file with room for its name
                back = self._colour(tile)
                p.setPen(QColor(ink(back)))
                fm = p.fontMetrics()
                name = fm.elidedText(self.tree.name(tile.row), Qt.ElideMiddle, int(tile.w - 10))
                p.drawText(r.adjusted(5, 3, -4, 0), Qt.AlignLeft | Qt.AlignTop, name)
                if tile.h > 38:
                    p.drawText(r.adjusted(5, 4 + fm.height(), -4, 0), Qt.AlignLeft | Qt.AlignTop, model.size_text(self.tree.size[tile.row]))
        p.end()
        self._pic = pic

    def paintEvent(self, e):
        if self._pic is None:
            self._draw()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._pic)
        hit = next((tl for tl in self.tiles if tl.row == self.selected), None)
        if hit is not None:
            p.setPen(QPen(QColor(theme.THEME["text"]), 2))
            p.drawRect(QRectF(hit.x, hit.y, hit.w, hit.h).adjusted(1, 1, -1, -1))
        p.end()

    def tile_at(self, pos: QPointF):
        """The smallest tile under the mouse (later tiles sit inside earlier ones)."""
        best = None
        for tl in self.tiles:
            inside = tl.x <= pos.x() < tl.x + tl.w and tl.y <= pos.y() < tl.y + tl.h
            if inside and (best is None or tl.depth >= best.depth):
                best = tl
        return best

    def mouseMoveEvent(self, e):
        tl = self.tile_at(e.position())
        if tl is not None and self.tree is not None:
            tr = self.tree
            what = "folder" if tr.folder[tl.row] else KIND_NAMES[KINDS[tr.kind[tl.row]]]
            self.setToolTip(f"{tr.name(tl.row)}\n{model.size_text(tr.size[tl.row])}, {what.lower()}")

    def mousePressEvent(self, e):
        tl = self.tile_at(e.position())
        if tl is not None:
            self.select(tl.row)
            self.picked.emit(tl.row)

    def mouseDoubleClickEvent(self, e):
        tl = self.tile_at(e.position())
        if tl is not None and self.tree is not None:
            row = tl.row if self.tree.folder[tl.row] else int(self.tree.parent[tl.row])
            self.entered.emit(row)


class SpaceWindow(Frameless, QWidget):
    def __init__(self, folder: str | None = None, recycle_mover=None, ask=None, convert=None):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Space - Latheport")
        self.resize(1280, 820)
        self.setMinimumSize(880, 480)  # the lists' buttons beside the map
        self.scan = None
        self.tree: model.Tree | None = None
        self.row = 0
        self.only: set[str] = set()
        self.recycle_mover = recycle_mover  # replaced in tests
        self.ask = ask or self._ask  # (text, info, answer) -> bool; replaced in tests
        # Make smaller...: the picked files to Latheport's main window, where compressing is (the open Latheport's
        # window takes them; Latheport's own window replaces this with a direct call, as for the Markdown window)
        self.convert = convert or _to_main_window
        self.scan_s = 0.0
        self.dups = None
        self._dup_job = None
        self._finish = None
        self._running = []  # threads at work, each kept until it has ended: one let go sooner takes the program down
        self._return_to = None
        self.scan_root = ""
        self.errors = 0
        self.partial = False
        self.kinds_here = []
        self.legend_buttons = {}
        self.last_outcome = None
        self._build()
        self.frameless(self.header, self.caption)
        self.set_dark(theme.is_dark())
        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._progress)
        _OPEN.append(self)
        self.destroyed.connect(lambda *_: _OPEN.remove(self) if self in _OPEN else None)
        if folder:
            self.start(folder)
        else:
            self.show_start()

    # ---------------------------------------------------------------- building it

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.header = QWidget()
        self.header.setObjectName("header")
        bar = QHBoxLayout(self.header)
        bar.setContentsMargins(14, 6, 6, 4)
        bar.setSpacing(6)
        self.home = QToolButton()
        self.home.setObjectName("tool")
        self.home.setText("Drives")
        self.home.setToolTip("Pick another drive or folder")
        self.home.clicked.connect(self.show_start)
        bar.addWidget(self.home)
        self.crumbs = QHBoxLayout()
        self.crumbs.setSpacing(0)
        bar.addLayout(self.crumbs)
        bar.addStretch(1)
        self.rescan = QToolButton()
        self.rescan.setObjectName("tool")
        self.rescan.setText("Scan again")
        self.rescan.clicked.connect(lambda: self.start(self.tree.root if self.tree else self.scan_root))
        bar.addWidget(self.rescan)
        self.caption = CaptionButtons(theme.THEME)
        self.caption.closing.connect(self.close)
        bar.addWidget(self.caption)
        root.addWidget(self.header)

        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        # the start page: drives with how full they are, and a folder button
        self.start_page = QWidget()
        sp = QVBoxLayout(self.start_page)
        sp.setContentsMargins(40, 30, 40, 30)
        sp.setSpacing(10)
        title = QLabel("What takes up space?")
        title.setObjectName("answer")
        sp.addWidget(title)
        self.drive_list = QTreeWidget()
        self.drive_list.setObjectName("spaceList")
        self.drive_list.setHeaderLabels(["Drive", "Used", "Full", "Free"])
        self.drive_list.setRootIsDecorated(False)
        self.drive_list.setItemDelegateForColumn(2, Bar())
        self.drive_list.itemActivated.connect(lambda it, _c: self.start(it.data(0, ROW)))
        self.drive_list.itemClicked.connect(lambda it, _c: self.start(it.data(0, ROW)))
        sp.addWidget(self.drive_list, 1)
        pick = QPushButton("Choose a folder...")
        pick.clicked.connect(self.choose_folder)
        sp.addWidget(pick, 0, Qt.AlignLeft)
        self.pages.addWidget(self.start_page)
        # scanning
        self.scan_page = QWidget()
        scl = QVBoxLayout(self.scan_page)
        scl.addStretch(1)
        self.scan_text = QLabel()
        self.scan_text.setObjectName("answer")
        self.scan_text.setAlignment(Qt.AlignCenter)
        scl.addWidget(self.scan_text)
        self.scan_note = QLabel()
        self.scan_note.setObjectName("muted")
        self.scan_note.setAlignment(Qt.AlignCenter)
        scl.addWidget(self.scan_note)
        stop = QPushButton("Stop")
        stop.clicked.connect(self.stop_scan)
        scl.addWidget(stop, 0, Qt.AlignCenter)
        scl.addStretch(2)
        self.pages.addWidget(self.scan_page)
        # the result: list on the left, map on the right
        self.result = QWidget()
        rl = QVBoxLayout(self.result)
        rl.setContentsMargins(12, 6, 12, 10)
        rl.setSpacing(8)
        self.summary = QLabel()
        self.summary.setObjectName("muted")
        rl.addWidget(self.summary)
        split = QSplitter(Qt.Horizontal)
        split.setObjectName("split")
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(6)
        tabs = QHBoxLayout()
        tabs.setSpacing(4)
        self.tab_buttons = []
        for i, name in enumerate(TABS):
            b = QPushButton(name)
            b.setObjectName("pill")
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.clicked.connect(lambda _c=False, i=i: self.show_tab(i))
            tabs.addWidget(b)
            self.tab_buttons.append(b)
        tabs.addStretch(1)
        ll.addLayout(tabs)
        self.lists = QStackedWidget()
        self.folders = self._list(["Name", "Size", "Share", "Files", "Changed"], bar=2)
        self.biggest = self._list(["Name", "Size", "Folder", "Changed"])
        self.by_kind = self._list(["Kind", "Size", "Share", "Files"], bar=2)
        self.old = self._list(["Name", "Size", "Folder", "Changed"])
        self.biggest.hint = "No files here"
        self.old.hint = "No file of 10 MB or more here has gone a year without changes"
        self.dup_page = QWidget()
        dl = QVBoxLayout(self.dup_page)
        dl.setContentsMargins(0, 0, 0, 0)
        drow = QHBoxLayout()
        self.dup_button = QPushButton("Find duplicates here")
        self.dup_button.clicked.connect(self.find_duplicates)
        drow.addWidget(self.dup_button)
        self.dup_note = QLabel("Files of 1 MB and more that are identical byte for byte.")
        self.dup_note.setObjectName("muted")
        drow.addWidget(self.dup_note, 1)
        dl.addLayout(drow)
        self.dup_list = self._list(["Copies", "Size", "Frees"])
        dl.addWidget(self.dup_list, 1)
        for w in (self.folders, self.biggest, self.by_kind, self.old, self.dup_page):
            self.lists.addWidget(w)
        ll.addWidget(self.lists, 1)
        actions = QHBoxLayout()
        self.picked_text = QLabel()
        self.picked_text.setObjectName("muted")
        actions.addWidget(self.picked_text, 1)
        self.show_button = QPushButton("Show in folder")
        self.show_button.clicked.connect(self.show_selected)
        actions.addWidget(self.show_button)
        self.smaller_button = QPushButton("Make smaller...")
        self.smaller_button.setToolTip("Open the picked files in Latheport to compress or convert them")
        self.smaller_button.clicked.connect(self.make_smaller)
        actions.addWidget(self.smaller_button)
        self.bin_button = QPushButton("Move to Recycle Bin...")
        self.bin_button.clicked.connect(self.recycle_selected)
        actions.addWidget(self.bin_button)
        ll.addLayout(actions)
        split.addWidget(left)
        right = QWidget()
        rr = QVBoxLayout(right)
        rr.setContentsMargins(0, 0, 0, 0)
        rr.setSpacing(6)
        self.map = MapView()
        self.map.picked.connect(self._picked_on_map)
        self.map.entered.connect(self.go)
        rr.addWidget(self.map, 1)
        legend_row = QWidget()  # its size never follows its buttons, so refilling it never makes the map jump
        legend_row.setFixedHeight(QPushButton("Xy").sizeHint().height())
        legend_row.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)  # too many kinds go under More
        self.legend = QHBoxLayout(legend_row)
        self.legend.setContentsMargins(0, 0, 0, 0)
        self.legend.setSpacing(4)
        self.legend_row = legend_row
        self.legend_more = QPushButton("More", legend_row)  # the kinds with no room for a button of their own
        self.legend_more.setMenu(QMenu(self.legend_more))
        self.legend_more.hide()
        self.legend_more_actions = {}
        legend_row.resizeEvent = lambda _e: self.lay_legend()
        rr.addWidget(legend_row)
        split.addWidget(right)
        split.setHandleWidth(8)
        split.setSizes([520, 740])
        rl.addWidget(split, 1)
        self.pages.addWidget(self.result)
        self.tab_buttons[0].setChecked(True)
        self._selection_changed()

    def _list(self, headers, bar=None) -> QTreeWidget:
        w = Rows()
        w.setObjectName("spaceList")
        w.setHeaderLabels(headers)
        for c, words in enumerate(headers):  # over their numbers
            if words in ("Size", "Files", "Frees"):
                w.headerItem().setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        w.setRootIsDecorated(False)
        w.setUniformRowHeights(True)
        w.setSelectionMode(QTreeWidget.ExtendedSelection)
        w.header().setSectionResizeMode(0, QHeaderView.Stretch)
        w.header().setStretchLastSection(False)
        w.setTextElideMode(Qt.ElideMiddle)
        if bar is not None:
            w.setItemDelegateForColumn(bar, Bar(w))
        w.itemSelectionChanged.connect(self._selection_changed)
        w.itemDoubleClicked.connect(self._open_item)
        return w

    def set_dark(self, dark: bool):
        t = theme.palette(dark)
        theme.THEME.update(t)
        self.setStyleSheet(
            f"SpaceWindow {{ background: {t['bg']}; }}"
            f" QToolButton#tool {{ font-size: 9.5pt; color: {t['text']}; padding: 3px 9px; border-radius: 6px; }}"
            f" QToolButton#tool:hover {{ background: {t['accent_soft']}; }} QToolButton#tool:pressed {{ color: {t['accent']}; background: {t['accent_soft']}; }}"
            f" QToolButton#crumb {{ font-size: 9.5pt; color: {t['muted']}; padding: 3px 4px; }}"
            f" QToolButton#crumb:hover {{ color: {t['text']}; }}"
            f" QToolButton#here {{ font-size: 9.5pt; color: {t['text']}; font-weight: 600; padding: 3px 4px; }}"
            f" QTreeWidget#spaceList {{ background: {t['surface']}; border: 1px solid {t['border']};"
            f" border-radius: 8px; }}"
            f" QTreeWidget#spaceList::item {{ padding: 3px 2px; }}"
            f" QTreeWidget#spaceList::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}"
            f" QTreeWidget#spaceList QHeaderView {{ background: transparent; border: none; }}"
            f" QTreeWidget#spaceList QHeaderView::section {{ background: transparent; color: {t['muted']}; border: none; border-bottom: 1px solid {t['border']}; padding: 5px 4px; }}"
            f" QSplitter#split::handle {{ background: {t['bg']}; width: 10px; }}")

    # ---------------------------------------------------------------- start and scan

    def show_start(self):
        self.stop_scan(quiet=True)
        self.drive_list.clear()
        for root, total, free in drives():
            used = total - free
            it = QTreeWidgetItem([root, model.size_text(used), "", model.size_text(free)])
            it.setData(0, ROW, root)
            it.setData(2, Qt.UserRole + 2, used / total if total else 0.0)
            self.drive_list.addTopLevelItem(it)
        for c in (1, 3):
            self.drive_list.resizeColumnToContents(c)
        self.drive_list.setColumnWidth(2, 220)
        self._crumbs([])
        self.rescan.setVisible(False)
        self.pages.setCurrentWidget(self.start_page)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose a folder to look into")
        if folder:
            self.start(folder)

    def _run(self, job: QThread) -> None:
        self._running.append(job)
        job.finished.connect(lambda: self._running.remove(job))
        job.start()

    def start(self, folder: str):
        self.stop_scan(quiet=True)
        self._finish = None  # what the scan before found isn't wanted any more
        self.scan_root = os.path.abspath(folder)
        self.pages.setCurrentWidget(self.scan_page)
        try:
            import diskport
            self.scan = diskport.Scan(self.scan_root)
        except (ImportError, OSError, RuntimeError) as e:  # no diskport here, or a folder it can't open
            self.scan = None
            missing = isinstance(e, ImportError) or "dll" in str(e).lower()
            self.scan_text.setText("Space needs Latheport's disk scanner, which isn't in this copy" if missing
                                   else f"{self.scan_root} couldn't be looked through")
            self.scan_note.setText(str(e))
            return
        self._t0 = time.perf_counter()
        self.scan_text.setText(f"Looking through {self.scan_root}")
        self.scan_note.setText("")
        self._poll.start()

    def stop_scan(self, quiet=False):
        self._poll.stop()
        if self.scan is not None:
            self.scan.cancel()
            if not quiet and self.scan.progress().rows:  # what was found so far is still worth showing
                self._finish_scan(partial=True)
                return
            self.scan.close()
            self.scan = None
        if not quiet:
            self.show_start()

    def _progress(self):
        pr = self.scan.progress()
        self.scan_note.setText(f"{pr.files:,} files in {pr.folders:,} folders, {model.size_text(pr.bytes)}")
        if pr.done:
            self._poll.stop()
            self.scan_s = time.perf_counter() - self._t0
            self._finish_scan()

    def _finish_scan(self, partial=False):
        scan = self.scan
        self._poll.stop()
        snap = scan.wait() if not partial else scan.snapshot()
        self.errors = scan.progress().errors
        self.partial = partial
        scan.close()
        self.scan = None
        self.scan_text.setText("Sorting it out")
        job = self._finish = Finish(snap, self.scan_root)
        job.made.connect(lambda tree: self._made(tree) if job is self._finish else None)
        self._run(job)

    def _made(self, tree):
        self._finish = None
        if isinstance(tree, Exception):
            self.scan_text.setText("This folder couldn't be read")
            self.scan_note.setText(str(tree))
            return
        self.tree = tree
        self.dups = None
        self.dup_list.clear()
        self.rescan.setVisible(True)
        self.pages.setCurrentWidget(self.result)
        back, self._return_to = self._return_to, None
        row = None
        while back and row is None:
            row = tree.row_of(back)
            up = os.path.dirname(back)
            back = None if up == back else up
        self.go(row or 0)

    # ---------------------------------------------------------------- showing a folder

    def go(self, row: int):
        tree = self.tree
        self.row = int(row)
        files = int(tree.files[self.row])
        what = f"{model.size_text(tree.size[self.row])} in {files:,} file{'s' if files != 1 else ''}"
        if self.row == 0:
            what += f", looked through in {self.scan_s:.1f} s" if self.scan_s else ""
            if getattr(self, "errors", 0):
                what += f"; {self.errors:,} folder{'s' if self.errors != 1 else ''} couldn't be read"
            if getattr(self, "partial", False):
                what += " (stopped early: only what was found so far)"
        self.summary.setText(what)
        self._crumbs(tree.chain(self.row))
        self._fill_folders()
        self._fill_kinds()
        self._fill_files(self.biggest, tree.biggest_files(self.row))
        self._fill_files(self.old, tree.old_and_large(self.row))
        self.map.show_folder(tree, self.row)
        self._legend()
        self._selection_changed()

    def _crumbs(self, chain):
        while self.crumbs.count():
            w = self.crumbs.takeAt(0).widget()
            if w is not None:
                w.hide()  # out of the layout is not off the screen: it would paint until deleted
                w.deleteLater()
        for i, r in enumerate(chain):
            if i:
                sep = QLabel("\u203a")
                sep.setObjectName("muted")
                self.crumbs.addWidget(sep)
            b = QToolButton()
            b.setObjectName("here" if i == len(chain) - 1 else "crumb")
            b.setText(self.tree.name(r).rstrip("\\") if r else self.tree.root.rstrip("\\"))
            b.clicked.connect(lambda _c=False, r=r: self.go(r))
            self.crumbs.addWidget(b)

    def _when(self, row) -> str:
        t = self.tree.modified(row)
        return time.strftime("%Y-%m-%d", time.localtime(t)) if t > 0 else ""

    def _fill_folders(self):
        tree, w = self.tree, self.folders
        w.clear()
        icons = (sign(False, theme.THEME), sign(True, theme.THEME))
        total = max(1, int(tree.size[self.row]))
        items = []
        for r in tree.children(self.row)[:2000].tolist():
            name = tree.name(r) + ("\\" if tree.folder[r] else "")
            files = f"{int(tree.files[r]):,}" if tree.folder[r] else ""
            it = QTreeWidgetItem([name, model.size_text(tree.size[r]), "", files, self._when(r)])
            it.setData(0, ROW, r)
            it.setData(2, Qt.UserRole + 2, tree.size[r] / total)
            it.setIcon(0, icons[bool(tree.folder[r])])
            for c in (1, 3):
                it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
            items.append(it)
        w.addTopLevelItems(items)
        w.setColumnWidth(1, 90)
        w.setColumnWidth(2, 110)
        w.setColumnWidth(3, 70)
        w.setColumnWidth(4, 90)

    def _fill_files(self, w, rows):
        tree = self.tree
        w.clear()
        items = []
        here = tree.path(self.row)
        for r in rows:
            folder = os.path.dirname(tree.path(r))
            inside = folder[len(here):].strip("\\/") or os.path.basename(here.rstrip("\\/")) or here  # from the folder looked at; the tip has all of it
            it = QTreeWidgetItem([tree.name(r), model.size_text(tree.size[r]), inside, self._when(r)])
            it.setData(0, ROW, r)
            it.setToolTip(2, folder)
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            items.append(it)
        w.addTopLevelItems(items)
        w.header().setSectionResizeMode(0, QHeaderView.Interactive)
        w.header().setSectionResizeMode(2, QHeaderView.Stretch)
        w.setColumnWidth(0, 200)
        w.setColumnWidth(1, 80)
        w.setColumnWidth(3, 82)

    def _fill_kinds(self):
        tree, w = self.tree, self.by_kind
        w.clear()
        self.kinds_here = tree.kinds_in(self.row)
        total = max(1, int(tree.size[self.row]))
        for kind, size, count in self.kinds_here:
            it = QTreeWidgetItem([KIND_NAMES[kind], model.size_text(size), "", f"{count:,}"])
            it.setData(0, ROW, kind)
            it.setData(2, Qt.UserRole + 2, size / total)
            dot = QPixmap(10, 10)
            dot.fill(QColor(KIND_COLOURS[kind]))
            it.setIcon(0, dot)
            for c in (1, 3):
                it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
            w.addTopLevelItem(it)
        w.setColumnWidth(1, 90)
        w.setColumnWidth(2, 140)

    def _legend(self):
        while self.legend.count():
            w = self.legend.takeAt(0).widget()
            if w is not None and w is not self.legend_more:
                w.hide()  # out of the layout is not off the screen: it would paint until deleted
                w.deleteLater()
        self.legend_buttons = {}
        for kind, size, _n in self.kinds_here:
            b = QPushButton(f"{KIND_NAMES[kind]}  {model.size_text(size)}")
            b.setCheckable(True)
            b.setChecked(kind in self.only)
            dot = QPixmap(16, 16)  # a square with some room before the words
            dot.fill(Qt.transparent)
            p = QPainter(dot)
            p.fillRect(0, 3, 10, 10, QColor(KIND_COLOURS[kind]))
            p.end()
            b.setIcon(dot)
            b.said = b.text(), KIND_NAMES[kind]  # with its size, and without where there is less room
            b.setToolTip(f"{b.text()}. Show only this kind on the map (click more to add them)")
            b.toggled.connect(lambda on, k=kind: self.filter_kind(k, on))
            self.legend.addWidget(b)
            self.legend_buttons[kind] = b
        self.legend.addWidget(self.legend_more)
        self.legend.addStretch(1)
        self.lay_legend()

    def lay_legend(self):
        """Every kind with its size where there is room, else by name, and what still has none under More."""
        room, gap = self.legend_row.width(), self.legend.spacing()
        buttons = list(self.legend_buttons.items())

        def wide(which):
            return sum(b.sizeHint().width() + gap for _k, b in which) - gap
        for k in (0, 1):
            for _kind, b in buttons:
                b.setText(b.said[k])
            if wide(buttons) <= room:
                break
        shown = buttons
        if wide(buttons) > room:
            room -= self.legend_more.sizeHint().width() + gap
            while shown and wide(shown) > room:
                shown = shown[:-1]
        self.legend_more.menu().clear()
        self.legend_more_actions = {}
        for kind, b in buttons:
            b.setVisible((kind, b) in shown)
            if (kind, b) not in shown:
                a = self.legend_more.menu().addAction(b.icon(), b.said[0])
                a.setCheckable(True)
                a.setChecked(b.isChecked())
                a.toggled.connect(b.setChecked)
                self.legend_more_actions[kind] = a
        self.legend_more.setVisible(len(shown) < len(buttons))

    def filter_kind(self, kind, on):
        (self.only.add if on else self.only.discard)(kind)
        self.map.set_filter(self.only)

    def show_tab(self, i):
        self.tab_buttons[i].setChecked(True)
        self.lists.setCurrentIndex(i)
        self._selection_changed()

    # ---------------------------------------------------------------- picking and acting

    def _current_list(self) -> QTreeWidget:
        w = self.lists.currentWidget()
        return self.dup_list if w is self.dup_page else w

    def selected_paths(self) -> list[str]:
        w = self._current_list()
        out = []
        for it in w.selectedItems():
            v = it.data(0, ROW)
            if isinstance(v, str) and w is self.dup_list:
                out.append(v)
            elif isinstance(v, int) and self.tree is not None:
                out.append(self.tree.path(v))
        return out

    def _selection_changed(self):
        paths = self.selected_paths() if self.tree is not None else []
        self.show_button.setEnabled(len(paths) == 1)
        self.bin_button.setEnabled(bool(paths))
        self.smaller_button.setEnabled(any(os.path.isfile(p) for p in paths))
        if not paths:
            self.picked_text.setText("Pick something to free its space")
            self.picked_text.setMinimumWidth(self.picked_text.sizeHint().width())  # fewer words later don't move the map
            return
        w = self._current_list()
        size = 0
        for it in w.selectedItems():
            v = it.data(0, ROW)
            if isinstance(v, int):
                size += int(self.tree.size[v])
            elif isinstance(v, str):
                size += int(it.data(1, ROW) or 0)
        self.picked_text.setText(f"{len(paths):,} picked, {model.size_text(size)}")
        rows = [it.data(0, ROW) for it in w.selectedItems()]
        if len(rows) == 1 and isinstance(rows[0], int):
            self.map.select(rows[0])

    def _open_item(self, it, _col):
        v = it.data(0, ROW)
        w = self._current_list()
        if w is self.by_kind:  # a kind: its biggest files, and only it on the map
            for k, b in self.legend_buttons.items():
                b.setChecked(k == v)
            self._fill_files(self.biggest, self.tree.biggest_files(self.row, kind=v))
            self.show_tab(1)
        elif isinstance(v, int) and self.tree.folder[v]:
            self.go(v)
        elif isinstance(v, (int, str)):
            show_in_folder(self.tree.path(v) if isinstance(v, int) else v)

    def _picked_on_map(self, row):
        if self.lists.currentIndex() != 0:
            self.show_tab(0)
        for i in range(self.folders.topLevelItemCount()):  # the tile, or the folder holding it, in the list
            it = self.folders.topLevelItem(i)
            r = it.data(0, ROW)
            if r in self.tree.chain(row):
                self.folders.setCurrentItem(it)
                self.folders.scrollToItem(it)
                break
        self.map.select(row)

    def make_smaller(self):
        files = [p for p in self.selected_paths() if os.path.isfile(p)]
        if files:
            self.convert(files)

    def show_selected(self):
        paths = self.selected_paths()
        if paths:
            show_in_folder(paths[0])

    def _ask(self, text, info, answer) -> bool:
        from PySide6.QtWidgets import QMessageBox

        from ..ask import Message
        return Message(self, "Recycle Bin", text, info, answer=answer, cancel="Cancel").exec() == QMessageBox.Yes

    def recycle_selected(self):
        from . import recycle
        paths = self.selected_paths()
        if not paths:
            return
        plan = recycle.plan(paths)
        refused = "\n".join(f"{os.path.basename(i.path)}: {i.reason}" for i in plan.refused[:8])
        if not plan.ok_items:
            self.ask("Nothing here can go to the Recycle Bin.", refused, "OK")
            return
        info = "You can put them back from the Recycle Bin until it is emptied."
        if refused:
            info += "\n\nLeft alone:\n" + refused
        if not self.ask(f"Move {plan.summary().split(';')[0]}?", info, "Move to Recycle Bin"):
            return
        done = recycle.move(plan, mover=self.recycle_mover)
        self.last_outcome = done
        if done.failed:
            self.ask(f"{len(done.failed):,} couldn't be moved.",
                     "\n".join(f"{os.path.basename(p)}: {why}" for p, why in done.failed[:8]), "OK")
        here = self.tree.path(self.row)
        self.start(self.tree.root)
        self._return_to = here  # the rescan comes back to this folder (or the nearest one left)

    def find_duplicates(self):
        if self._dup_job is not None:
            self._dup_job.stop = True
            return
        entries = self.tree.duplicate_entries(self.row)
        self.dup_list.clear()
        self.dup_button.setText("Stop")
        self.dup_note.setText(f"Comparing {len(entries):,} files...")
        job = self._dup_job = DupJob(entries)
        job.progress.connect(lambda a, b: self.dup_note.setText(
            f"Read {model.size_text(a)} of up to {model.size_text(b)}"))
        job.done.connect(self._dups_found)
        self._run(job)

    def _dups_found(self, result):
        self._dup_job = None
        self.dup_button.setText("Find duplicates here")
        self.dups = result
        freed = sum(g.freed for g in result.groups)
        note = f"{len(result.groups):,} sets of copies; removing the spares frees {model.size_text(freed)}"
        if result.cancelled:
            note += " (stopped early)"
        self.dup_note.setText(note)
        self.dup_list.setRootIsDecorated(True)
        for g in result.groups:
            top = QTreeWidgetItem([f"{len(g.paths)} copies of {os.path.basename(g.paths[0])}",
                                   model.size_text(g.size), model.size_text(g.freed)])
            top.setFlags(top.flags() & ~Qt.ItemIsSelectable)
            for p in g.paths:
                kid = QTreeWidgetItem([p, model.size_text(g.size), ""])
                kid.setData(0, ROW, p)
                kid.setData(1, ROW, g.size)
                top.addChild(kid)
            self.dup_list.addTopLevelItem(top)
        self.dup_list.expandAll()

    def closeEvent(self, e):
        self.stop_scan(quiet=True)
        if self._dup_job is not None:
            self._dup_job.stop = True
        self._finish = None
        for job in list(self._running):
            job.wait(10000)
        super().closeEvent(e)


def _to_main_window(files: list[str]) -> None:
    from ..instance import open_in_window
    open_in_window(files, "convert")


def open_space(folder: str | None = None, convert=None) -> SpaceWindow:
    """The Space window, brought to the front (one is enough: a second ask with a folder scans it there)."""
    win = _OPEN[0] if _OPEN else SpaceWindow(convert=convert)
    if folder:
        win.start(folder)
    win.show()
    win.setWindowState(win.windowState() & ~Qt.WindowMinimized)
    win.raise_()
    win.activateWindow()
    return win


def main(argv=None) -> int:
    """`python -m latheport.space.window [folder]`: the window alone, for trying it."""
    textsize.follow()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    theme.apply_theme(app)
    args = sys.argv[1:] if argv is None else argv
    open_space(args[0] if args else None)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
