"""What the photo editor's forms are made of beside plain rows: the New picture window (usual sizes, a picture of the shape, what it takes
in memory) and the nine places a canvas can grow from."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..theme import THEME

# (words, width, height, pixels an inch); a name alone begins a group
SIZES: tuple[tuple[str, int, int, int] | str, ...] = (
    "Screen", ("Full HD", 1920, 1080, 72), ("4K", 3840, 2160, 72), ("Phone", 1080, 1920, 72),
    "Online", ("Square post", 1080, 1080, 72), ("Portrait post", 1080, 1350, 72), ("Video thumbnail", 1280, 720, 72),
    "Paper", ("A4", 2480, 3508, 300), ("Letter", 2550, 3300, 300), ("Photo 4 × 6 in", 1200, 1800, 300))
SIZE, MOST = Qt.UserRole, 300000


def memory(w: int, h: int, bits: int) -> str:
    """What the pixels of one layer take: "7.9 MB"."""
    mb = w * h * 4 * bits / 8 / (1 << 20)
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb:.0f} MB" if mb >= 10 else f"{mb:.1f} MB"


class Sizes(QStyledItemDelegate):
    """A usual size: its name, and its pixels at the right in grey."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(230, 29 if index.data(SIZE) else 32)

    def paint(self, p, option, index) -> None:
        super().paint(p, option, index)
        size = index.data(SIZE)
        if size:
            p.save()
            p.setPen(QColor(THEME["muted"]))
            p.drawText(option.rect.adjusted(0, 0, -10, 0), Qt.AlignRight | Qt.AlignVCenter, f"{size[0]} × {size[1]}")
            p.restore()


class Shape(QWidget):
    """The picture to be, drawn to its shape on the background it starts with."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(132)
        self.size_, self.paper = (1920, 1080), QColor("white")
        self.setAccessibleName("Shape")

    def show_shape(self, w: int, h: int, paper: QColor | None) -> None:
        self.size_, self.paper = (w, h), paper
        self.update()

    def paintEvent(self, e) -> None:
        w, h = self.size_
        k = min((self.width() - 2) / w, (self.height() - 2) / h)
        r = QRectF(0, 0, max(3.0, w * k), max(3.0, h * k))
        r.moveCenter(QRectF(self.rect()).center())
        p = QPainter(self)
        if self.paper is None:  # clear: the editor's own squares
            p.fillRect(r, QColor("#ffffff"))
            p.setClipRect(r)
            for y in range(int(r.height() // 8) + 1):
                for x in range(y % 2, int(r.width() // 8) + 1, 2):
                    p.fillRect(QRectF(r.x() + 8 * x, r.y() + 8 * y, 8, 8), QColor("#d4d4d8"))
            p.setClipping(False)
        else:
            p.fillRect(r, self.paper)
        p.setPen(QPen(QColor(THEME["muted"]), 1))
        p.drawRect(r.adjusted(0.5, 0.5, -0.5, -0.5))
        p.end()


def pair(grid: Any, w: int, h: int, least: int = 1, most: int = MOST, between: QWidget | None = None) -> tuple[QSpinBox, QSpinBox]:
    """A row "Size" with the width and the height beside each other, and `between` or a × between them."""
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    boxes = []
    for name, v in (("Width", w), ("Height", h)):
        b = QSpinBox(minimum=least, maximum=most, value=v, suffix=" px")
        b.setAccessibleName(name)
        b.setToolTip(name)
        boxes.append(b)
    lay.addWidget(boxes[0], 1)
    lay.addWidget(between or QLabel("×"))
    lay.addWidget(boxes[1], 1)
    grid.put("Size", row)
    row.setFocusProxy(boxes[0])
    return boxes[0], boxes[1]


class NewBox:
    """The rows of New picture in `grid`, the usual sizes beside them in `side`."""

    def __init__(self, side: QVBoxLayout, grid: Any, back: list[float]) -> None:
        self.back, self.filling = QColor.fromRgbF(*back[:3]), False
        self.sizes = QListWidget()
        self.sizes.setObjectName("sizes")
        self.sizes.setAccessibleName("Usual sizes")
        self.sizes.setItemDelegate(Sizes(self.sizes))
        self.sizes.setFixedWidth(250)
        side.addWidget(self.sizes)
        clip = QGuiApplication.clipboard().image()
        for s in ((("What you copied", clip.width(), clip.height(), 72),) if not clip.isNull() else ()) + SIZES:
            item = QListWidgetItem(s if isinstance(s, str) else s[0])
            if isinstance(s, str):
                item.setFlags(Qt.NoItemFlags)
                bold = self.sizes.font()
                bold.setBold(True)
                item.setFont(bold)
            else:
                item.setData(SIZE, s[1:])
            self.sizes.addItem(item)
        self.shape = Shape()
        grid.put("", self.shape)
        turn = QPushButton("⇄")
        turn.setObjectName("swap")
        turn.setToolTip("Swap the width and the height")
        turn.setAccessibleName("Swap the width and the height")
        turn.setAutoDefault(False)
        turn.clicked.connect(self._turn)
        self.w, self.h = pair(grid, 1920, 1080, between=turn)
        self.dpi = grid.put("Resolution", QDoubleSpinBox(minimum=1, maximum=9600, value=72, decimals=0, suffix=" pixels per inch"))
        self.depth = grid.put("Colour depth", QComboBox())
        for b, words in ((8, "8 bits, for most pictures"), (16, "16 bits, for heavy editing"), (32, "32 bits, for HDR")):
            self.depth.addItem(words, b)
        self.paper = grid.put("Background", QComboBox())
        for words, what in (("White", (1.0, 1.0, 1.0)), ("The back colour", "back"), ("Transparent", None)):
            self.paper.addItem(words, what)
        self.said = QLabel()
        self.said.setObjectName("muted")
        grid.put("", self.said)
        self.sizes.currentItemChanged.connect(self._chosen)
        for b in (self.w, self.h, self.dpi):
            b.valueChanged.connect(self._changed)
        self.depth.currentIndexChanged.connect(self._changed)
        self.paper.currentIndexChanged.connect(self._changed)
        self._changed()

    def _chosen(self, item: QListWidgetItem | None) -> None:
        size = item.data(SIZE) if item and not self.filling else None
        if size:
            self.filling = True
            for b, v in zip((self.w, self.h, self.dpi), size, strict=True):
                b.setValue(v)
            self.filling = False
            self._changed()

    def _turn(self) -> None:
        w, h = self.h.value(), self.w.value()
        self.filling = True
        self.w.setValue(w)
        self.h.setValue(h)
        self.filling = False
        self._changed()

    def _changed(self, *_a) -> None:
        if self.filling:
            return
        w, h, dpi = self.w.value(), self.h.value(), round(self.dpi.value())
        self.filling = True  # the usual size it is now, if any
        there = next((i for i in range(self.sizes.count()) if tuple(self.sizes.item(i).data(SIZE) or ()) == (w, h, dpi)), -1)
        self.sizes.setCurrentRow(there)
        self.filling = False
        paper = self.paper.currentData()
        self.shape.show_shape(w, h, self.back if paper == "back" else None if paper is None else QColor("white"))
        self.said.setText(f"{w * h / 1e6:.1f} megapixels, {w / dpi:.1f} × {h / dpi:.1f} inches in print, {memory(w, h, self.depth.currentData())} a layer")


class Anchor(QWidget):
    """Nine buttons: which part of the picture stays where it is when the canvas changes."""
    WORDS = ("Top left", "Top", "Top right", "Left", "The middle", "Right", "Bottom left", "Bottom", "Bottom right")

    def __init__(self, changed: Callable[[], None]) -> None:
        super().__init__()
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.group = QButtonGroup(self)
        for k, words in enumerate(self.WORDS):
            b = QToolButton()
            b.setObjectName("place")
            b.setCheckable(True)
            b.setToolTip(words)
            b.setAccessibleName(words)
            self.group.addButton(b, k)
            lay.addWidget(b, k // 3, k % 3)
        lay.setColumnStretch(3, 1)
        self.group.button(4).setChecked(True)
        self.group.idClicked.connect(lambda _k: changed())

    def spot(self) -> tuple[float, float]:
        k = self.group.checkedId()
        return k % 3 / 2, k // 3 / 2
