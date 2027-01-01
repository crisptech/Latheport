"""The photo editor's panels: the bar of a tool's options, the two colours, the layers, and the settings of an adjustment,
text, shape, style or filter. They show what the window (`ed`) has and tell it what is asked for; they keep nothing."""

from __future__ import annotations

import colorsys
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import (
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFontComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import resets, theme
from ..fields import plain
from . import adjust, drawn, effects, icons, linked
from .document import note_of

NUMBER = Qt.UserRole
ROW = 40


def decimals(step: float) -> int:
    return 0 if step >= 1 else max(0, -math.floor(math.log10(step) + 1e-9))


class Slide(QWidget):
    """A name, a slider and a number that go together."""
    changed = Signal(float)
    BELOW = 1000  # steps of the slider

    def __init__(self, label: str, low: float, high: float, value: float, step: float = 1, unit: str = "", tip: str = "", wide: int = 96) -> None:
        super().__init__()
        self.low, self.high, self.start = low, high, value
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.label = QLabel(label)
        self.label.setFixedWidth(wide) if wide else self.label.setSizePolicy(self.label.sizePolicy())
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, self.BELOW)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.setMinimumWidth(60)
        self.box = QDoubleSpinBox(minimum=low, maximum=high, singleStep=step, decimals=decimals(step))
        self.box.setObjectName("plain")  # its buttons are hidden by the style: without any, a styled box has no room for its text
        self.box.setAlignment(Qt.AlignRight)
        self.box.setFixedWidth(62)
        self.box.setKeyboardTracking(False)
        self.box.setSuffix({"": "", "deg": "°", "%": " %"}.get(unit, f" {unit}"))
        self.box.setAccessibleName(label)
        self.slider.setAccessibleName(label)
        self.label.setBuddy(self.box)
        for w in (self.label, self.slider, self.box):
            w.setToolTip(tip)
        row.addWidget(self.label)
        row.addWidget(self.slider, 1)
        row.addWidget(self.box)
        # sizes go up fast: the slider gives small ones as much room as big ones
        self._curve = 3.0 if low >= 0 and high >= 250 and unit == "px" else 1.0
        self.slider.valueChanged.connect(lambda v: self.box.setValue(self.low + (self.high - self.low) * (v / self.BELOW) ** self._curve))
        self.box.valueChanged.connect(self._said)
        self.set(value)
        resets.on(self.box, lambda: self.start, also=(self, self.slider))

    def _said(self, v: float) -> None:
        self._follow(v)
        self.changed.emit(v)

    def _follow(self, v: float) -> None:
        with QSignalBlocker(self.slider):
            self.slider.setValue(round(((v - self.low) / (self.high - self.low)) ** (1 / self._curve) * self.BELOW))

    def set(self, v: float) -> None:
        with QSignalBlocker(self.box):
            self.box.setValue(v)
        self._follow(v)

    def mouseDoubleClickEvent(self, e) -> None:
        self.box.setValue(self.start)  # on its name: back to where it began

    def value(self) -> float:
        return self.box.value()

    def wide(self, slider: bool) -> int:
        """How wide it is with its slider or without."""
        return self.label.sizeHint().width() + self.box.width() + 6 + ((self.slider.minimumWidth() + 6) if slider else 0)


class Swatch(QToolButton):
    """A colour (sRGB 0..1) that opens a picker."""
    picked = Signal(list)

    def __init__(self, colour=(0.0, 0.0, 0.0), tip: str = "Colour", size: int = 24) -> None:
        super().__init__()
        self.colour = list(colour)
        self.setFixedSize(size + 8, size)
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.clicked.connect(self._ask)

    def goes_back(self, default, **how) -> None:
        """A right-click offers this colour (or what gives it)."""
        def put(c):
            self.set(c)
            self.picked.emit(list(c))
        resets.on(self, default, now=how.pop("now", lambda: self.colour), put=how.pop("put", put), words=how.pop("words", resets.colour_words), **how)

    def set(self, colour) -> None:
        self.colour = list(colour)
        self.update()

    def _ask(self) -> None:
        self._box = box = ColourBox(self, self.colour)
        box.changed.connect(self._got)
        box.adjustSize()
        at = self.mapToGlobal(self.rect().bottomLeft())
        room = self.screen().availableGeometry()
        box.move(min(at.x(), room.right() - box.width()), min(at.y() + 4, room.bottom() - box.height()))
        box.show()

    def _got(self, c) -> None:
        self.set(c)
        self.picked.emit(c)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(theme.THEME["accent" if self.hasFocus() else "muted"]), 1))
        p.setBrush(qcolour(self.colour))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 4, 4)


def qcolour(c) -> QColor:
    return QColor.fromRgbF(*(min(1.0, max(0.0, float(v))) for v in c[:3]))


class Field(QWidget):
    """Saturation across, brightness up, at one hue; a strip of hues below it."""
    changed = Signal(list)
    STRIP = 16

    def __init__(self, colour) -> None:
        super().__init__()
        self.setMinimumSize(200, 150)
        self.setAccessibleName("Colour field")
        self.hsv = list(colorsys.rgb_to_hsv(*colour[:3]))
        self._on: str | None = None

    def set(self, colour) -> None:
        h, s, v = colorsys.rgb_to_hsv(*(min(1.0, max(0.0, float(c))) for c in colour[:3]))
        self.hsv = [h if s > 0 and v > 0 else self.hsv[0], s if v > 0 else self.hsv[1], v]  # grey and black keep the hue chosen
        self.update()

    def colour(self) -> list[float]:
        return list(colorsys.hsv_to_rgb(*self.hsv))

    def _square(self) -> QRectF:
        return QRectF(0, 0, self.width(), self.height() - self.STRIP - 8)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self._square()
        h, s, v = self.hsv
        path = QPainterPath()
        path.addRoundedRect(r, 6, 6)
        across = QLinearGradient(r.topLeft(), r.topRight())
        across.setColorAt(0, QColor("white"))
        across.setColorAt(1, QColor.fromHsvF(min(h, 0.9999), 1, 1))
        p.fillPath(path, across)
        down = QLinearGradient(r.topLeft(), r.bottomLeft())
        down.setColorAt(0, QColor(0, 0, 0, 0))
        down.setColorAt(1, QColor(0, 0, 0))
        p.fillPath(path, down)
        strip = QRectF(0, self.height() - self.STRIP, self.width(), self.STRIP)
        hues = QLinearGradient(strip.topLeft(), strip.topRight())
        for i in range(7):
            hues.setColorAt(i / 6, QColor.fromHsvF(i / 6 if i < 6 else 0, 1, 1))
        path = QPainterPath()
        path.addRoundedRect(strip, 6, 6)
        p.fillPath(path, hues)
        for at in (QPointF(r.left() + s * r.width(), r.top() + (1 - v) * r.height()), QPointF(strip.left() + h * strip.width(), strip.center().y())):
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 180), 3))
            p.drawEllipse(at, 5, 5)
            p.setPen(QPen(QColor("white"), 1.5))
            p.drawEllipse(at, 5, 5)

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.LeftButton:
            return
        self._on = "hue" if e.position().y() > self._square().bottom() + 4 else "field"
        self.mouseMoveEvent(e)

    def mouseMoveEvent(self, e) -> None:
        r = self._square()
        x = min(1.0, max(0.0, e.position().x() / max(1, self.width())))
        if self._on == "hue":
            self.hsv[0] = min(x, 0.9999)
        elif self._on == "field":
            self.hsv[1:] = [x, 1 - min(1.0, max(0.0, e.position().y() / r.height()))]
        else:
            return
        self.update()
        self.changed.emit(self.colour())

    def mouseReleaseEvent(self, e) -> None:
        self._on = None


class ColourBox(QWidget):
    """The picker a swatch opens."""
    changed = Signal(list)

    def __init__(self, parent, colour) -> None:
        super().__init__(parent, Qt.Popup)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setObjectName("popup")
        self.setAttribute(Qt.WA_StyledBackground)
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 12, 12, 12)
        self.field = Field(colour)
        self.hex = HexLine(colour)
        col.addWidget(self.field)
        col.addWidget(self.hex)
        self.field.changed.connect(lambda c: (self.hex.set(c), self.changed.emit(c)))
        self.hex.changed.connect(lambda c: (self.field.set(c), self.changed.emit(c)))


class HexLine(QLineEdit):
    changed = Signal(list)

    def __init__(self, colour) -> None:
        super().__init__()
        self.setAccessibleName("Colour as #rrggbb")
        self.setMaxLength(32)
        self.set(colour)
        self.editingFinished.connect(self._read)

    def set(self, c) -> None:
        self._is = list(c)
        self.setText(qcolour(c).name())

    def _read(self) -> None:
        text = self.text().strip()
        q = QColor(text if text.startswith("#") or not all(ch in "0123456789abcdefABCDEF" for ch in text) else f"#{text}")
        if q.isValid() and q.name() != qcolour(self._is).name():
            self._is = [q.redF(), q.greenF(), q.blueF()]
            self.changed.emit(list(self._is))
        self.setText(qcolour(self._is).name())


class ColourPanel(QWidget):
    """The front and back colours, and the field that sets the front one."""

    def __init__(self, ed) -> None:
        super().__init__()
        self.ed = ed
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.front = Swatch(ed.colours[0], "Front colour", 28)
        self.back = Swatch(ed.colours[1], "Back colour", 28)
        self.swap = QToolButton()
        self.swap.setToolTip("Swap the two (X). Black and white: D")
        self.swap.setAccessibleName("Swap the colours")
        self.swap.clicked.connect(ed.swap_colours)
        self.hex = HexLine(ed.colours[0])
        self.hex.setFixedWidth(92)
        row.addWidget(self.front)
        row.addWidget(self.back)
        row.addWidget(self.swap)
        row.addStretch(1)
        row.addWidget(self.hex)
        self.field = Field(ed.colours[0])
        self.field.setMinimumHeight(118)
        self.field.setMaximumHeight(118)
        col.addLayout(row)
        col.addWidget(self.field)
        self.front.picked.connect(lambda c: ed.set_colour(c))
        self.back.picked.connect(lambda c: ed.set_colour(c, True))
        self.field.changed.connect(lambda c: ed.set_colour(c))
        self.hex.changed.connect(lambda c: ed.set_colour(c))
        self.front.goes_back((0.0, 0.0, 0.0), also=(self.field,))
        self.back.goes_back((1.0, 1.0, 1.0))

    def refresh(self) -> None:
        a, b = self.ed.colours
        self.front.set(a)
        self.back.set(b)
        self.hex.set(a)
        if self.field._on is None:
            self.field.set(a)

    def set_dark(self, t: dict) -> None:
        self.swap.setIcon(icons.icon("swap", t["muted"]))


class ToolStrip(QWidget):
    """The tools down the left side: in one column, or in two where the window is too short for one."""
    CELL, GAP, EDGE = QSize(34, 32), 2, 6

    def __init__(self) -> None:
        super().__init__()
        self.tools: list[QWidget] = []
        self.across = 1
        self.setFixedWidth(self._wide(1))

    def add(self, b: QWidget) -> None:
        b.setParent(self)
        self.tools.append(b)
        self.lay()

    def _wide(self, across: int) -> int:
        return 2 * self.EDGE + across * (self.CELL.width() + self.GAP) - self.GAP

    def _high(self, across: int) -> int:
        return 2 * self.EDGE + -(-len(self.tools) // across) * (self.CELL.height() + self.GAP) - self.GAP

    def lay(self) -> None:
        self.across = 1 if self.height() >= self._high(1) else 2
        self.setFixedWidth(self._wide(self.across))
        for i, b in enumerate(self.tools):
            b.move(self.EDGE + i % self.across * (self.CELL.width() + self.GAP), self.EDGE + i // self.across * (self.CELL.height() + self.GAP))

    def resizeEvent(self, e) -> None:
        self.lay()

    def minimumSizeHint(self) -> QSize:
        return QSize(self._wide(self.across), self._high(2))

    def sizeHint(self) -> QSize:
        return QSize(self._wide(self.across), self._high(1))


class OptionBar(QWidget):
    """The options of the tool in use, above the picture. What has no room is behind More."""

    def __init__(self, ed) -> None:
        super().__init__()
        self.ed = ed
        self.parts: dict[str, QWidget] = {}
        self.hidden_parts: list[QWidget] = []
        self.more = QToolButton(self)
        self.more.setObjectName("tool")
        self.more.setText("More")
        self.more.setToolTip("The options there is no room for here")
        self.more.clicked.connect(self._open_more)
        self.more.hide()
        self.box = QWidget(self, Qt.Popup)  # holds them while it is open
        QVBoxLayout(self.box).setSpacing(8)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(14, 4, 14, 4)
        self.row.setSpacing(12)
        self.setFixedHeight(40)

    def show_tool(self, tool) -> None:
        self.box.hide()
        for w in self.hidden_parts:  # not in the row while they are behind More
            w.hide()
            w.deleteLater()
        self.hidden_parts = []
        while self.row.count():
            w = self.row.takeAt(0).widget()
            if w is not None:
                w.hide()
                if w is not self.more:
                    w.deleteLater()
        self.parts.clear()
        if tool is None:
            return
        name = QLabel(tool.name)
        name.setObjectName("toolname")
        self.row.addWidget(name)
        for o in tool.options:
            w = self._part(o, tool)
            self.parts[o.key] = w
            self.row.addWidget(w)
        if not tool.options:
            said = QLabel(tool.tip)
            said.setObjectName("muted")
            self.row.addWidget(said)
        self.row.addWidget(self.more)
        self.row.addStretch(1)
        self.fit()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 40)  # it never holds the window open

    def resizeEvent(self, e) -> None:
        self.fit()

    def fit(self) -> None:
        """Where the bar is too short for everything, the last sliders go: their numbers can still be typed. Then the
        last options go behind More."""
        if self.box.isVisible() or not self.parts:
            return
        for w in self.hidden_parts:
            self.row.insertWidget(self.row.indexOf(self.more), w)
        self.hidden_parts = []
        slides = [w for w in self.parts.values() if isinstance(w, Slide)]
        others = [w.sizeHint().width() for w in self.parts.values() if not isinstance(w, Slide)]
        name = self.row.itemAt(0)
        need = 40 + (name.sizeHint().width() if name else 0) + sum(others) + 12 * (len(self.parts) + 1) + sum(w.wide(True) for w in slides)
        for w in reversed(slides):
            show = need <= self.width()
            need -= 0 if show else w.wide(True) - w.wide(False)
            w.slider.setVisible(show)
            w.setFixedWidth(w.wide(show))
        room = self.width() - 28
        used = [name.sizeHint().width() if name else 0] + [w.width() if isinstance(w, Slide) else w.sizeHint().width() for w in self.parts.values()]
        parts, gap = list(self.parts.values()), self.row.spacing()
        n = len(parts)
        if sum(used) + gap * n > room:
            room -= self.more.sizeHint().width() + gap
            while n and sum(used[:n + 1]) + gap * n > room:
                n -= 1
        for w in parts[:n]:
            w.show()
        for w in parts[n:]:
            self.row.removeWidget(w)
            w.hide()
        self.hidden_parts = parts[n:]
        self.more.setVisible(bool(self.hidden_parts))

    def _open_more(self) -> None:
        lay = self.box.layout()
        for w in self.hidden_parts:
            lay.addWidget(w)
            w.show()
        self.box.adjustSize()
        self.box.move(self.more.mapToGlobal(self.more.rect().bottomRight()) - QPoint(self.box.width(), -4))
        self.box.hideEvent = lambda _e: self._shut_more()
        self.box.show()

    def _shut_more(self) -> None:
        for w in self.hidden_parts:
            self.box.layout().removeWidget(w)
            w.setParent(self)
            w.hide()

    def _part(self, o, tool) -> QWidget:
        def put(v, key=o.key):
            tool.v[key] = v
            self.ed.view.update()
        if isinstance(o.default, bool):
            w = QCheckBox(o.label)
            w.setChecked(tool.v[o.key])
            w.setToolTip(o.tip)
            w.toggled.connect(put)
            resets.on(w, o.default)
            return w
        if isinstance(o.default, (int, float)):
            w = Slide(o.label, o.low, o.high, tool.v[o.key], o.step, o.unit, o.tip, 0)
            w.start = o.default
            w.slider.setFixedWidth(64)
            w.box.setFixedWidth(58)
            whole = o.step >= 1
            w.changed.connect(lambda v: put(round(v) if whole else v))
            return w
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        if o.label:
            row.addWidget(QLabel(o.label))
        box = QComboBox()
        box.setAccessibleName(o.label or o.key)
        box.setToolTip(o.tip)
        if o.key == "mode":
            fill_modes(box)
            box.setCurrentIndex(box.findData(tool.v[o.key]))
            box.activated.connect(lambda _: put(box.currentData()))
        else:
            box.addItems(o.choices)
            box.setCurrentText(tool.v[o.key])
            box.textActivated.connect(put)
        resets.on(box, lambda: max(0, box.findData(o.default) if o.key == "mode" else box.findText(o.default)), also=(w,))
        row.addWidget(box)
        w.box = box
        return w

    def refresh(self, key: str, value) -> None:
        w = self.parts.get(key)
        if isinstance(w, Slide):
            w.set(value)
        elif isinstance(w, QCheckBox):
            with QSignalBlocker(w):
                w.setChecked(value)


GROUPS = (("normal", "dissolve"), ("darken", "multiply", "color-burn", "linear-burn", "darker-color"),
          ("lighten", "screen", "color-dodge", "linear-dodge", "lighter-color"),
          ("overlay", "soft-light", "hard-light", "vivid-light", "linear-light", "pin-light", "hard-mix"),
          ("difference", "exclusion", "subtract", "divide"), ("hue", "saturation", "color", "luminosity"))


def fill_modes(box: QComboBox) -> None:
    """Every blend mode, grouped by what it does."""
    from .document import canvas_type
    names = [n for n, _ in canvas_type().modes()]
    first = True
    for group in (*GROUPS, tuple(n for n in names if not any(n in g for g in GROUPS))):
        here = [n for n in group if n in names]
        if here and not first:
            box.insertSeparator(box.count())
        for n in here:
            box.addItem(n.replace("-", " ").replace("color", "colour").capitalize(), n)
            first = False
    box.setMaxVisibleItems(30)


# ---------------------------------------------------------------- layers

class LayerRow(QStyledItemDelegate):
    """One layer: an eye, small pictures of it and its mask, its name and what is special about it."""

    def __init__(self, tree: LayerTree) -> None:
        super().__init__(tree)
        self.tree = tree

    def sizeHint(self, option, index) -> QSize:
        return QSize(100, ROW)

    @staticmethod
    def places(r: QRect, n: dict) -> dict[str, QRect]:
        out = {"eye": QRect(r.left(), r.top(), 26, r.height())}
        x = r.left() + 28 + (14 if n["clipped"] else 0)
        out["thumb"] = QRect(x, r.top() + 5, 38, r.height() - 10)
        x += 44
        if n["mask"]:
            out["mask"] = QRect(x, r.top() + 5, 38, r.height() - 10)
            x += 44
        out["name"] = QRect(x, r.top(), max(0, r.right() - x - 4), r.height())
        return out

    def paint(self, p, option, index) -> None:
        n = self.tree.known.get(index.data(NUMBER))
        if n is None:
            return
        t = theme.THEME
        r = option.rect
        ed = self.tree.ed
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        if option.state & QStyle.State_Selected:
            p.fillRect(r, QColor(t["accent_soft"]))
        elif option.state & QStyle.State_MouseOver:
            p.fillRect(r, QColor(t["bg"]))
        at = self.places(r, n)
        dpr = self.tree.devicePixelRatioF()
        faint = 1.0 if n["shown"] else 0.45
        if n["shown"]:
            p.drawPixmap(at["eye"].center().x() - 8, at["eye"].center().y() - 8, icons.picture("eye", t["muted"], 17, dpr))
        else:
            p.setPen(QPen(QColor(t["border"]), 1.5))
            p.drawEllipse(at["eye"].center(), 2, 2)
        if n["clipped"]:
            p.setPen(QPen(QColor(t["muted"]), 1.5))
            x, y = at["thumb"].left() - 9, r.center().y()
            p.drawPolyline([QPointF(x + 5, y - 7), QPointF(x, y - 7), QPointF(x, y + 5)])
            p.drawPolyline([QPointF(x - 3, y + 2), QPointF(x, y + 5), QPointF(x + 3, y + 2)])
        p.setOpacity(faint)
        for what in ("thumb", "mask"):
            if what not in at:
                continue
            box = at[what]
            pm = ed.thumbs.of(n, what == "mask", dpr)
            if pm is not None:
                size = pm.size() / pm.devicePixelRatio()
                p.drawPixmap(box.center().x() - int(size.width() / 2) + 1, box.center().y() - int(size.height() / 2) + 1, pm)
            else:
                name = {"group": "group", "pass": "group", "fill": "Fill"}.get(n["kind"], "adjust")
                p.drawPixmap(box.center().x() - 9, box.center().y() - 9, icons.picture(name, t["text"], 19, dpr))
            now = n["id"] == ed.layer and (what == "mask") == ed.on_mask and n["mask"]
            if now:
                p.setPen(QPen(QColor(t["accent"]), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(QRectF(box).adjusted(-1, -1, 1, 1), 3, 3)
            if what == "mask" and not n["masked"]:
                p.setPen(QPen(QColor(t["error"]), 2))
                p.drawLine(box.topLeft(), box.bottomRight())
                p.drawLine(box.topRight(), box.bottomLeft())
        name = at["name"]
        note = note_of(n)
        marks = [w for w, has in (("fx", "style" in note), ("filter", "filters" in note), ("locked", note.get("keep"))) if has]
        p.setPen(QColor(t["text"]))
        second = " · ".join([x for x in ([] if n["mode"] in ("normal", "pass") else [n["mode"].replace("-", " ").replace("color", "colour")])
                             + ([] if n["opacity"] > 0.995 else [f"{n['opacity']:.0%}"]) + marks])
        fm = p.fontMetrics()
        if second:
            p.drawText(name.adjusted(0, 3, 0, -ROW // 2 + 2), Qt.AlignVCenter, fm.elidedText(n["name"], Qt.ElideRight, name.width()))
            f = QFont(p.font())
            f.setPointSizeF(f.pointSizeF() * 0.85)
            p.setFont(f)
            p.setPen(QColor(t["muted"]))
            p.drawText(name.adjusted(0, ROW // 2 - 3, 0, -3), Qt.AlignVCenter, p.fontMetrics().elidedText(second, Qt.ElideRight, name.width()))
        else:
            p.drawText(name, Qt.AlignVCenter, fm.elidedText(n["name"], Qt.ElideRight, name.width()))
        p.restore()

    def createEditor(self, parent, option, index):
        w = QLineEdit(parent)
        w.setMaxLength(200)
        return w

    def setEditorData(self, w, index) -> None:
        w.setText(self.tree.known[index.data(NUMBER)]["name"])
        w.selectAll()

    def setModelData(self, w, model, index) -> None:
        self.tree.ed.rename(index.data(NUMBER), w.text())

    def updateEditorGeometry(self, w, option, index) -> None:
        w.setGeometry(self.places(option.rect, self.tree.known[index.data(NUMBER)])["name"].adjusted(-6, 3, 0, -3))


class LayerTree(QTreeWidget):
    def __init__(self, ed) -> None:
        super().__init__()
        self.ed = ed
        self.known: dict[int, dict] = {}
        self._shape: tuple = ()
        self.setHeaderHidden(True)
        self.setAccessibleName("Layers")
        self.setItemDelegate(LayerRow(self))
        self.setIndentation(14)
        self.setUniformRowHeights(True)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setEditTriggers(QAbstractItemView.EditKeyPressed)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.currentItemChanged.connect(self._current)

    def drawBranches(self, p, rect, index) -> None:
        """Just an arrow beside a group: everything else is the row's."""
        i = self.itemFromIndex(index)
        t = theme.THEME
        if i is not None and i.isSelected():
            p.fillRect(rect, QColor(t["accent_soft"]))
        if i is None or "layers" not in self.known.get(i.data(0, NUMBER), {}):
            return
        x, y = rect.right() - 7, rect.center().y()
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(t["muted"]), 1.6))
        p.drawPolyline([QPointF(x - 3, y - 2), QPointF(x, y + 2), QPointF(x + 3, y - 2)] if i.isExpanded()
                       else [QPointF(x - 1, y - 4), QPointF(x + 2, y), QPointF(x - 1, y + 4)])
        p.restore()

    def refresh(self) -> None:
        """Shows the layers as they are; what is open, chosen and scrolled to stays."""
        p = self.ed.picture
        nodes = p.canvas.layers() if p else []

        def shape(nodes):
            return tuple((n["id"], shape(n["layers"]) if "layers" in n else None) for n in reversed(nodes) if '"made"' not in n["note"])
        self.known = {n["id"]: n for n, _ in p.layers()} if p else {}
        now = shape(nodes)
        if now != self._shape:
            closed = {i.data(0, NUMBER) for i in self._items() if i.childCount() and not i.isExpanded()}
            at = self.verticalScrollBar().value()
            with QSignalBlocker(self):
                self.clear()
                self._fill(self.invisibleRootItem(), now, closed)
            self._shape = now
            self.verticalScrollBar().setValue(at)
        self._mark()
        self.viewport().update()

    def _fill(self, parent, rows, closed) -> None:
        for number, inside in rows:
            i = QTreeWidgetItem(parent)
            i.setData(0, NUMBER, number)
            i.setData(0, Qt.AccessibleTextRole, self.known[number]["name"])
            i.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled | Qt.ItemIsEditable
                       | (Qt.ItemIsDropEnabled if inside is not None else Qt.NoItemFlags))
            if inside is not None:
                self._fill(i, inside, closed)
                i.setExpanded(number not in closed)

    def _items(self):
        todo = [self.topLevelItem(k) for k in range(self.topLevelItemCount())]
        while todo:
            i = todo.pop()
            yield i
            todo += [i.child(k) for k in range(i.childCount())]

    def item(self, number: int | None) -> QTreeWidgetItem | None:
        return next((i for i in self._items() if i.data(0, NUMBER) == number), None)

    def _mark(self) -> None:
        now = self.currentItem()
        if now is None or now.data(0, NUMBER) != self.ed.layer:
            with QSignalBlocker(self):
                i = self.item(self.ed.layer)
                self.clearSelection()
                self.setCurrentItem(i)
                if i is not None:
                    i.setSelected(True)

    def _current(self, now, _before) -> None:
        if now is not None:
            self.ed.use_layer(now.data(0, NUMBER))

    def chosen(self) -> list[int]:
        """The numbers of the layers chosen, from the bottom up."""
        order = [n["id"] for n, _ in self.ed.picture.layers()][::-1] if self.ed.picture else []
        have = {i.data(0, NUMBER) for i in self.selectedItems()}
        return [n for n in order if n in have]

    def mousePressEvent(self, e) -> None:
        i = self.itemAt(e.position().toPoint())
        if i is not None and e.button() == Qt.LeftButton:
            n = self.known.get(i.data(0, NUMBER))
            at = LayerRow.places(self.visualItemRect(i), n) if n else {}
            spot = next((k for k, r in at.items() if r.contains(e.position().toPoint())), None)
            if spot == "eye":
                self.ed.toggle_shown(n["id"], bool(e.modifiers() & Qt.AltModifier))
                return
            if spot == "mask" and e.modifiers() & Qt.ShiftModifier:
                self.ed.toggle_mask(n["id"])
                return
            if spot in ("thumb", "mask"):
                if e.modifiers() & Qt.ControlModifier:
                    self.ed.select_layer_shape(n["id"], spot == "mask")
                    return
                super().mousePressEvent(e)
                self.ed.use_mask(spot == "mask")
                return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e) -> None:
        i = self.itemAt(e.position().toPoint())
        if i is None:
            return
        at = LayerRow.places(self.visualItemRect(i), self.known[i.data(0, NUMBER)])
        if at["name"].contains(e.position().toPoint()):
            self.editItem(i)

    def dropEvent(self, e) -> None:
        i = self.itemAt(e.position().toPoint())
        where = {QAbstractItemView.AboveItem: "above", QAbstractItemView.BelowItem: "below", QAbstractItemView.OnItem: "in"}.get(self.dropIndicatorPosition())
        moving = self.chosen()
        e.setDropAction(Qt.IgnoreAction)  # the tree is made again from the picture
        e.accept()
        self.ed.move_layers(moving, i.data(0, NUMBER) if i is not None else None, where or "below")


class Thumbs:
    """Small pictures of layers, made when first asked for and again when their pixels changed."""
    SIZE = 34

    def __init__(self, ed) -> None:
        self.ed = ed
        self.kept: dict[tuple, tuple[Any, QPixmap]] = {}

    def clear(self) -> None:
        self.kept.clear()

    def of(self, n: dict, mask: bool, dpr: float) -> QPixmap | None:
        if not mask and n["kind"] != "pixels":
            return None
        key, stamp = (n["id"], mask), (n["mask_stamp" if mask else "stamp"], tuple(n["mask_at" if mask else "at"]), self.ed.picture.size, dpr)
        old = self.kept.get(key)
        if old is None or old[0] != stamp:
            old = (stamp, self._make(n, mask, dpr))
            self.kept[key] = old
        return old[1]

    def _make(self, n: dict, mask: bool, dpr: float) -> QPixmap:
        c = self.ed.picture.canvas.snapshot()
        w, h = c.width, c.height
        most = round(self.SIZE * dpr)
        level = 0
        while max(w, h) >> (level + 1) >= most * 2 and level + 1 < c.LEVELS:
            level += 1
        lw, lh = ((w - 1) >> level) + 1, ((h - 1) >> level) + 1
        if mask:  # a white layer behind the mask, over black
            group, index = self.ed.picture.place(n["id"])
            c.set(n["id"], clipped=False)
            white = c.add("fill", (1.0, 1.0, 1.0, 1.0), group=group, index=index)
            out = c.snapshot()
            box = c.bounds(n["id"], mask=True)
            out.set_mask(white, n["mask_outside"])
            if box is not None:
                out.put(white, box[0], box[1], c.get(n["id"], *box, mask=True), mask=True)
            x = out.flat(0, 0, lw, lh, level, [white])
            x = x[..., :3] * x[..., 3:]
        else:
            c.set(n["id"], shown=True, opacity=1.0, fill=1.0, mode="normal", masked=False, clipped=False)
            x = c.flat(0, 0, lw, lh, level, [n["id"]])
            y, k = np.indices((lh, lw))
            back = np.where(((y // 4 + k // 4) & 1)[..., None], np.float32(0.8), np.float32(1.0))
            x = self.ed.shown(x[..., :3]) * x[..., 3:] + back * (1 - x[..., 3:])
        a = np.ascontiguousarray((np.clip(x, 0, 1) * 255 + 0.5).astype(np.uint8))
        img = QImage(a.data, lw, lh, lw * 3, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img.scaled(most + 2, most - 6, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        pm.setDevicePixelRatio(dpr)
        return pm


class LayersPanel(QWidget):
    def __init__(self, ed) -> None:
        super().__init__()
        self.ed = ed
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Blend mode")
        self.mode.setToolTip("How the layer mixes with what is below it")
        fill_modes(self.mode)
        self.mode.activated.connect(lambda _: ed.change_layer("Blend mode", mode=self.mode.currentData()))
        self.keep = QCheckBox("Keep clear")
        self.keep.setToolTip("Painting leaves the clear parts of this layer clear (/)")
        self.keep.toggled.connect(ed.set_keep)
        resets.on(self.mode, resets.row_of(self.mode, "normal"))
        resets.on(self.keep, False)
        row.addWidget(self.mode, 1)
        row.addWidget(self.keep)
        col.addLayout(row)
        self.opacity = Slide("Opacity", 0, 100, 100, 1, "%", wide=52)
        self.fill = Slide("Fill", 0, 100, 100, 1, "%", "The layer without its styles", wide=52)
        self.opacity.changed.connect(lambda v: ed.change_layer("Opacity", "opacity", opacity=v / 100))
        self.fill.changed.connect(lambda v: ed.change_layer("Fill", "fill", fill=v / 100))
        col.addWidget(self.opacity)
        col.addWidget(self.fill)
        self.tree = LayerTree(ed)
        col.addWidget(self.tree, 1)
        self.buttons: dict[str, QToolButton] = {}
        row = QHBoxLayout()
        row.setSpacing(2)
        for name, tip, slot in (("add", "New layer (Ctrl+Shift+N)", ed.new_layer), ("group", "Group the chosen layers (Ctrl+G)", ed.group),
                                ("mask", "Add a mask: what is selected shows", lambda: ed.add_mask()), ("adjust", "New adjustment", None),
                                ("style", "Layer style", None), ("bin", "Delete the chosen layers", ed.delete_layers)):
            b = QToolButton()
            b.setObjectName("tool")
            b.setIconSize(QSize(18, 18))
            b.setFixedSize(34, 30)
            b.setToolTip(tip)
            b.setAccessibleName(tip.split(" (")[0])
            if slot is not None:
                b.clicked.connect(slot)
            else:
                b.setPopupMode(QToolButton.InstantPopup)
            self.buttons[name] = b
            row.addWidget(b)
            if name == "style":
                row.addStretch(1)
        menu = QMenu(self)
        for kind, about in adjust.KINDS.items():
            menu.addAction(title_of(about.title).replace("&", "&&"), lambda k=kind: ed.add_adjustment(k))
        self.buttons["adjust"].setMenu(menu)
        menu = QMenu(self)
        for kind, title in drawn.TITLES.items():
            menu.addAction(title, lambda k=kind: ed.add_style(k))
        self.buttons["style"].setMenu(menu)
        col.addLayout(row)

    def refresh(self) -> None:
        self.tree.refresh()
        n = self.tree.known.get(self.ed.layer)
        for w in (self.mode, self.opacity, self.fill, *self.buttons.values()):
            w.setEnabled(n is not None)
        self.buttons["add"].setEnabled(self.ed.picture is not None)
        self.buttons["adjust"].setEnabled(self.ed.picture is not None)
        self.keep.setEnabled(n is not None and n["kind"] == "pixels")
        if n is None:
            return
        self.mode.setCurrentIndex(self.mode.findData(n["mode"]))
        self.opacity.set(n["opacity"] * 100)
        self.fill.set(n["fill"] * 100)
        with QSignalBlocker(self.keep):
            self.keep.setChecked(bool(note_of(n).get("keep")))

    def set_dark(self, t: dict) -> None:
        for name, b in self.buttons.items():
            b.setIcon(icons.icon(name, t["text"], 18, t["border"]))
        self.tree.viewport().update()


def title_of(title: str) -> str:
    """An adjustment's name as the rest of the app spells."""
    return title.replace("Color", "Colour").replace("Posterize", "Posterise").replace("Gray", "Grey").capitalize()


# ---------------------------------------------------------------- settings

class CurveEdit(QWidget):
    """A curve by its points over the picture's histogram: click adds a point, dragging it far out takes it away."""
    changed = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(190)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Curve")
        self.setToolTip("Click to add a point, drag it out of the box to take it away")
        self.points = [[0.0, 0.0], [1.0, 1.0]]
        self.channel = "rgb"
        self.bars: np.ndarray | None = None  # 256 x 3
        self._on: int | None = None

        def straight(new):
            self.points, self._on = [list(p) for p in new], None
            self._tell()
        resets.on(self, ((0.0, 0.0), (1.0, 1.0)), now=lambda: self.points, put=straight, words="a straight line")

    def set(self, points, channel: str) -> None:
        self.points, self.channel = [list(p) for p in points], channel
        if self._on is not None and self._on >= len(self.points):
            self._on = None
        self.update()

    def _box(self) -> QRectF:
        return QRectF(self.rect()).adjusted(6, 6, -6, -6)

    def _at(self, p) -> QPointF:
        b = self._box()
        return QPointF(b.left() + p[0] * b.width(), b.bottom() - p[1] * b.height())

    def paintEvent(self, e) -> None:
        t = theme.THEME
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        b = self._box()
        p.fillRect(b, QColor(t["bg"]))
        draw_bars(p, b, self.bars, self.channel)
        p.setPen(QPen(QColor(t["border"]), 1))
        p.drawRect(b)
        for k in (1, 2, 3):
            p.drawLine(QPointF(b.left() + b.width() * k / 4, b.top()), QPointF(b.left() + b.width() * k / 4, b.bottom()))
            p.drawLine(QPointF(b.left(), b.top() + b.height() * k / 4), QPointF(b.right(), b.top() + b.height() * k / 4))
        table = np.asarray(adjust.engine("curves", {"points": {"rgb": self.points}})[1]).reshape(3, -1)[0]
        path = QPainterPath()
        for i in range(0, len(table), 16):
            q = self._at((i / (len(table) - 1), float(np.clip(table[i], 0, 1))))
            path.lineTo(q) if i else path.moveTo(q)
        colour = {"r": "#ef4444", "g": "#22c55e", "b": "#3b82f6"}.get(self.channel, t["text"])
        p.setPen(QPen(QColor(colour), 1.8))
        p.drawPath(path)
        for i, q in enumerate(self.points):
            p.setPen(QPen(QColor(colour), 1.5))
            p.setBrush(QColor(colour if i == self._on else t["surface"]))
            p.drawEllipse(self._at(q), 4, 4)

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.LeftButton:
            return
        b = self._box()
        self._on = next((i for i, q in enumerate(self.points) if (self._at(q) - e.position()).manhattanLength() < 12), None)
        if self._on is None and len(self.points) < adjust.MAX_POINTS:
            x = min(1.0, max(0.0, (e.position().x() - b.left()) / b.width()))
            if any(abs(q[0] - x) < 0.01 for q in self.points):
                return
            y = min(1.0, max(0.0, (b.bottom() - e.position().y()) / b.height()))
            self.points.append([x, y])
            self.points.sort()
            self._on = next(i for i, q in enumerate(self.points) if q[0] == x)
            self._tell()
        self.update()

    def mouseMoveEvent(self, e) -> None:
        if self._on is None or not e.buttons() & Qt.LeftButton:
            return
        b, i = self._box(), self._on
        if len(self.points) > 2 and not b.adjusted(-30, -30, 30, 30).contains(e.position()):
            del self.points[i]
            self._on = None
            self._tell()
            return
        low = self.points[i - 1][0] + 0.004 if i else 0.0
        high = self.points[i + 1][0] - 0.004 if i + 1 < len(self.points) else 1.0
        self.points[i] = [min(high, max(low, (e.position().x() - b.left()) / b.width())), min(1.0, max(0.0, (b.bottom() - e.position().y()) / b.height()))]
        self._tell()

    def keyPressEvent(self, e) -> None:
        i = self._on
        way = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, 1), Qt.Key_Down: (0, -1)}.get(e.key())
        if i is None or (way is None and e.key() != Qt.Key_Delete):
            super().keyPressEvent(e)
            return
        if way is None:
            if len(self.points) > 2:
                del self.points[i]
                self._on = None
        else:
            low = self.points[i - 1][0] + 0.004 if i else 0.0
            high = self.points[i + 1][0] - 0.004 if i + 1 < len(self.points) else 1.0
            q = self.points[i]
            self.points[i] = [min(high, max(low, q[0] + way[0] / 255)), min(1.0, max(0.0, q[1] + way[1] / 255))]
        self._tell()

    def _tell(self) -> None:
        self.update()
        self.changed.emit([list(q) for q in self.points])


def draw_bars(p: QPainter, b: QRectF, bars: np.ndarray | None, channel: str) -> None:
    """The histogram behind a curve or above the levels."""
    if bars is None or not bars.size:
        return
    which = {"r": (0,), "g": (1,), "b": (2,)}.get(channel, (0, 1, 2))
    top = max(1.0, float(np.sort(bars[:, which].ravel())[-6]))  # a few full bars don't flatten the rest
    for k in which:
        path = QPainterPath(b.bottomLeft())
        for i in range(256):
            path.lineTo(b.left() + (i + 0.5) / 256 * b.width(), b.bottom() - min(1.0, bars[i, k] / top) * b.height() * 0.95)
        path.lineTo(b.bottomRight())
        c = QColor(("#ef4444", "#22c55e", "#3b82f6")[k])
        c.setAlpha(70)
        p.fillPath(path, c)


class Bars(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(80)
        self.setAccessibleName("Histogram")
        self.bars: np.ndarray | None = None
        self.channel = "rgb"

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        b = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.fillRect(b, QColor(theme.THEME["bg"]))
        draw_bars(p, b, self.bars, self.channel)
        p.setPen(QPen(QColor(theme.THEME["border"]), 1))
        p.drawRect(b)


class SettingsPanel(QScrollArea):
    """What can be set about the layer in use: of its adjustment, text, shape, styles and filters. A form is made when the
    kind of layer changes and filled in whenever its settings do, so a slider being dragged is never replaced."""

    def __init__(self, ed) -> None:
        super().__init__()
        self.ed = ed
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._key: tuple | None = None
        self._fills: list[Callable[[dict], None]] = []
        self.parts: dict[str, QWidget] = {}
        self.part = ""  # which channel, range or tone the form shows
        self.setWidget(QWidget())

    # -- what is shown

    def refresh(self) -> None:
        n = self.ed.picture.layer(self.ed.layer) if self.ed.picture and self.ed.layer is not None else None
        note = note_of(n) if n else {}
        key = self._kind(n, note)
        if key != self._key:
            if self._key is None or key[:2] != self._key[:2]:
                self.part = ""
            self._key = key
            self._make(n, note)
        for fill in self._fills:
            fill(note)

    @staticmethod
    def _kind(n: dict | None, note: dict) -> tuple:
        """What decides which form there is."""
        if n is None:
            return (None, None)
        return (n["id"], (note.get("adjust") or [None])[0], "text" in note, "shape" in note and note["shape"].get("kind"),
                "file" in note and (note["file"]["path"], note["file"].get("raw") is not None), tuple(note.get("style", {})),
                tuple(f[0] for f in note.get("filters", ())), n["kind"])

    def refresh_with(self, part: str) -> None:
        """The form anew, for another channel, range or tone."""
        n = self.ed.picture.layer(self.ed.layer)
        note = note_of(n)
        self.part = part
        self._key = self._kind(n, note)
        self._make(n, note)
        for fill in self._fills:
            fill(note)

    def _make(self, n: dict | None, note: dict) -> None:
        body = QWidget()
        self.col = QVBoxLayout(body)
        self.col.setContentsMargins(0, 0, 4, 0)
        self.col.setSpacing(6)
        self._fills, self.parts = [], {}
        if n is not None:
            if "adjust" in note:
                self._adjust(note["adjust"][0])
            elif n["kind"] == "fill":
                self._fill_colour()
            if "text" in note:
                self._text()
            if "shape" in note:
                self._shape()
            if "file" in note:
                self._file(note["file"])
            for i, (name, _) in enumerate(note.get("filters", ())):
                self._filter(i, name)
            for kind in note.get("style", {}):
                self._style(kind)
        if not self._fills:
            none = title_of(adjust.KINDS[note["adjust"][0]].title) if "adjust" in note else effects.FILTERS[note["filters"][0][0]].title if note.get("filters") else ""
            hint = QLabel(f"{none} has nothing to set." if none else "Adjustments, text, shapes, styles and filters of the layer in use are set here.")
            hint.setWordWrap(True)
            hint.setObjectName("muted")
            self.col.addWidget(hint)
        self.col.addStretch(1)
        self.setWidget(body)

    # -- pieces of a form

    def _title(self, text: str, away: Callable | None = None, tip: str = "") -> None:
        row = QHBoxLayout()
        label = QLabel(text)
        label.setObjectName("sideTitle")
        row.addWidget(label)
        row.addStretch(1)
        if away is not None:
            b = QPushButton("Remove")
            b.setObjectName("link")
            b.setToolTip(tip)
            b.clicked.connect(away)
            row.addWidget(b)
        self.col.addLayout(row)

    def _slide(self, name: str, field: adjust.Field, get: Callable[[dict], float], put: Callable[[float], None], label: str = "") -> Slide:
        w = Slide(label or field.label, field.low, field.high, field.default, field.step, field.unit)
        w.changed.connect(put)
        self.parts[name] = w
        self._fills.append(lambda note: w.set(get(note)) if not w.slider.isSliderDown() and not w.box.hasFocus() else None)
        self.col.addWidget(w)
        return w

    def _check(self, name: str, label: str, get: Callable[[dict], bool], put: Callable[[bool], None]) -> QCheckBox:
        w = QCheckBox(label)
        w.toggled.connect(put)
        self.parts[name] = w

        def fill(note):
            with QSignalBlocker(w):
                w.setChecked(bool(get(note)))
        self._fills.append(fill)
        resets.on(w, lambda: bool(get({})))  # nothing written about the layer: the defaults
        self.col.addWidget(w)
        return w

    def _colour(self, name: str, label: str, get: Callable[[dict], Any], put: Callable[[list], None], default: Any = None) -> Swatch:
        w = Swatch((0, 0, 0), label)
        w.picked.connect(put)
        w.goes_back(default or (lambda: get({}) or (0, 0, 0)))
        self.parts[name] = w
        self._fills.append(lambda note: w.set(get(note) or (0, 0, 0)))
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addWidget(w)
        row.addStretch(1)
        self.col.addLayout(row)
        return w

    def _choice(self, name: str, label: str, items: list[tuple[str, Any]], get: Callable[[dict], Any], put: Callable[[Any], None]) -> QComboBox:
        w = QComboBox()
        w.setAccessibleName(label)
        for text, data in items:
            w.addItem(text, data)
        w.activated.connect(lambda _: put(w.currentData()))
        resets.on(w, lambda: max(0, w.findData(get({}))))
        self.parts[name] = w
        self._fills.append(lambda note: w.setCurrentIndex(max(0, w.findData(get(note)))))
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addWidget(w, 1)
        self.col.addLayout(row)
        return w

    def _part(self, label: str, items: list[tuple[str, str]]) -> str:
        """A choice of which part of the settings the form shows."""
        if self.part not in [d for _, d in items]:
            self.part = items[0][1]
        w = self._choice("part", label, items, lambda note: self.part, self.refresh_with)
        resets.on(w, 0)
        w.setCurrentIndex(w.findData(self.part))
        return self.part

    # -- adjustments

    def _set(self, **new: Any) -> None:
        self.ed.change_adjustment(new)

    def _adjust(self, kind: str) -> None:
        about = adjust.KINDS[kind]
        self._title(title_of(about.title))

        def of(note):
            return note["adjust"][1] if "adjust" in note else adjust.defaults(kind)
        if kind == "curves":
            self._curves(of)
            return
        if kind == "levels":
            self._levels(of, about)
            return
        fields = about.fields
        if kind == "hue":
            self._hue(of, fields)
            return
        if kind in ("balance", "selective", "mixer"):
            parts = list(dict.fromkeys(f.name.split("_")[0] for f in fields))
            if kind == "mixer":
                self._check("monochrome", "Grey", lambda n: of(n).get("monochrome"), lambda v: self._set(monochrome=v))
            if kind == "balance":
                parts = ["midtones", "shadows", "highlights"]
            here = self._part({"mixer": "Output", "balance": "Tones", "selective": "Colours"}[kind], [(p.title(), p) for p in parts])
            fields = tuple(f for f in fields if f.name.startswith(f"{here}_"))
        for f in fields:
            label = f.label.split(": ")[-1]
            self._slide(f.name, f, lambda n, k=f.name: of(n)[k], lambda v, k=f.name: self._set(**{k: v}), label)
        if kind in ("balance", "photo_filter"):
            self._check("preserve_luminosity", "Keep the brightness", lambda n: of(n).get("preserve_luminosity"), lambda v: self._set(preserve_luminosity=v))
        if kind == "photo_filter":
            self._colour("colour", "Colour", lambda n: of(n)["colour"], lambda c: self._set(colour=c))
        if kind == "black_white":
            self._check("tinted", "Tint", lambda n: of(n).get("tint"), lambda v: self._set(tint=[0.9, 0.82, 0.7] if v else None))
            self._colour("tint", "Tint colour", lambda n: of(n).get("tint") or (0.9, 0.82, 0.7), lambda c: self._set(tint=c))
        if kind == "selective":
            self._choice("method", "Method", [("Relative", "relative"), ("Absolute", "absolute")], lambda n: of(n)["method"], lambda v: self._set(method=v))
        if kind == "brightness":
            self._check("legacy", "Straight lines, as in older files", lambda n: of(n).get("legacy"), lambda v: self._set(legacy=v))
        if kind == "gradient_map":
            self._gradient(of)
        if kind == "lut":
            self._lut(of)

    def _curves(self, of) -> None:
        here = self._part("Channel", [("All colours", "rgb"), ("Red", "r"), ("Green", "g"), ("Blue", "b")])
        w = CurveEdit()
        w.bars = self.ed.histogram()
        self.parts["curve"] = w

        def points(note):
            return of(note)["points"].get(here) or [[0.0, 0.0], [1.0, 1.0]]

        def put(new):
            now = dict(of(note_of(self.ed.picture.layer(self.ed.layer)))["points"])
            now[here] = new
            self._set(points=now)
        w.changed.connect(put)
        self._fills.append(lambda note: w.set(points(note), here))
        self.col.addWidget(w)
        b = QPushButton("Straight again")
        b.setObjectName("link")
        b.setMinimumHeight(b.sizeHint().height())  # a link has no least height of its own: a short column pressed it flat
        b.clicked.connect(lambda: put([[0.0, 0.0], [1.0, 1.0]]))
        self.col.addWidget(b, 0, Qt.AlignLeft)

    def _levels(self, of, about) -> None:
        here = self._part("Channel", [("All colours", "rgb"), ("Red", "r"), ("Green", "g"), ("Blue", "b")])
        bars = Bars()
        bars.bars, bars.channel = self.ed.histogram(), here
        self.parts["bars"] = bars
        self.col.addWidget(bars)

        def values(note):
            now = of(note)
            return now if here == "rgb" else {**{f.name: f.default for f in about.fields}, **(now.get(here) or {})}

        def put(k, v):
            if here == "rgb":
                self._set(**{k: v})
            else:
                now = values(note_of(self.ed.picture.layer(self.ed.layer)))
                self._set(**{here: {f.name: now[f.name] for f in about.fields} | {k: v}})
        for f in about.fields:
            self._slide(f.name, f, lambda n, k=f.name: values(n)[k], lambda v, k=f.name: put(k, v))
        b = QPushButton("Stretch to what is there")
        b.setObjectName("link")
        b.setToolTip("Black and white points at the darkest and lightest 0.1 % of the picture")
        b.clicked.connect(lambda: self.ed.stretch_levels(here))
        self.col.addWidget(b, 0, Qt.AlignLeft)

    def _hue(self, of, fields) -> None:
        here = self._part("Colours", [("All", "all"), *((c.title(), c) for c in adjust.COLOURS)])

        def put(k, v):
            if here == "all":
                self._set(**{k: v})
            else:
                now = of(note_of(self.ed.picture.layer(self.ed.layer)))
                ranges = {c: dict(r) for c, r in now.get("ranges", {}).items()}
                ranges[here] = {"hue": 0, "saturation": 0, "lightness": 0, **ranges.get(here, {}), k: v}
                self._set(ranges=ranges)
        for f in fields:
            self._slide(f.name, f, lambda n, k=f.name: of(n)[k] if here == "all" else of(n).get("ranges", {}).get(here, {}).get(k, 0),
                        lambda v, k=f.name: put(k, v))
        if here == "all":
            self._check("colourise", "One colour", lambda n: of(n).get("colourise"),
                        lambda v: self._set(colourise=v, **({"hue": 30, "saturation": 25} if v else {"hue": 0, "saturation": 0})))

    def _gradient(self, of) -> None:
        def stops(note):
            return of(note)["stops"]

        def put(i, c):
            now = [dict(s) for s in stops(note_of(self.ed.picture.layer(self.ed.layer)))]
            now[min(i, len(now) - 1)]["colour"] = c
            self._set(stops=now)
        self._colour("dark", "Dark parts", lambda n: stops(n)[0]["colour"], lambda c: put(0, c))
        self._colour("light", "Light parts", lambda n: stops(n)[-1]["colour"], lambda c: put(99, c))
        self._check("middle", "A colour in the middle", lambda n: len(stops(n)) > 2, self._middle(of))
        self._colour("mid", "Middle", lambda n: stops(n)[len(stops(n)) // 2]["colour"] if len(stops(n)) > 2 else (0.5, 0.5, 0.5),
                     lambda c: put(1, c) if len(stops(note_of(self.ed.picture.layer(self.ed.layer)))) > 2 else None)
        self._check("smooth", "Smooth between colours", lambda n: of(n).get("smooth"), lambda v: self._set(smooth=1.0 if v else 0.0))
        self._check("reverse", "Turned round", lambda n: of(n).get("reverse"), lambda v: self._set(reverse=v))

    def _middle(self, of):
        def put(on):
            now = [dict(s) for s in of(note_of(self.ed.picture.layer(self.ed.layer)))["stops"]]
            ends = [now[0], now[-1]]
            mid = {"at": 0.5, "colour": [(a + b) / 2 for a, b in zip(now[0]["colour"], now[-1]["colour"])]}
            self._set(stops=[ends[0], mid, ends[1]] if on else ends)
        return put

    def _lut(self, of) -> None:
        name = QLabel("")
        name.setObjectName("muted")
        name.setWordWrap(True)
        self._fills.append(lambda note: name.setText(of(note).get("title") or "No table loaded"))
        b = QPushButton("Load a .cube…")

        def load():
            f, _ = QFileDialog.getOpenFileName(self, "Load a colour table", "", "Colour tables (*.cube)")
            if f:
                self.ed.load_lut(f)
        b.clicked.connect(load)
        self.col.addWidget(name)
        self.col.addWidget(b, 0, Qt.AlignLeft)

    def _fill_colour(self) -> None:
        self._title("Colour fill")
        self._colour("colour", "Colour", lambda n: self.ed.shown(np.array(self.ed.picture.layer(self.ed.layer)["values"][:3], np.float32)).tolist(),
                     self.ed.change_fill, (0.0, 0.0, 0.0))

    # -- text, shapes, styles, filters

    def _text(self) -> None:
        self._title("Text")

        def get(note):
            return {**drawn.TEXT, **note.get("text", {})}

        def put(**new):
            self.ed.change_drawn("text", new)
        words = QPlainTextEdit()
        words.setAccessibleName("Text")
        words.setFixedHeight(72)
        words.setTabChangesFocus(True)
        self.parts["text"] = words

        def fill(note):
            if words.toPlainText() != get(note)["text"]:
                with QSignalBlocker(words):
                    words.setPlainText(get(note)["text"])
        self._fills.append(fill)
        words.textChanged.connect(lambda: put(text=words.toPlainText()))
        self.col.addWidget(words)
        font = QFontComboBox()
        font.setAccessibleName("Font")
        font.setSizePolicy(font.sizePolicy().horizontalPolicy().Ignored, font.sizePolicy().verticalPolicy())
        self._fills.append(lambda note: font.setCurrentFont(QFont(get(note)["font"])) if font.currentFont().family() != get(note)["font"] else None)
        font.textActivated.connect(lambda f: put(font=f))
        resets.on(font, drawn.TEXT["font"])
        self.parts["font"] = font
        self.col.addWidget(font)
        self._slide("size", adjust.Field("size", "Size", 1, 2000, 48, 1, "px"), lambda n: get(n)["size"], lambda v: put(size=v))
        self._slide("lines", adjust.Field("lines", "Line height", 0.5, 3, 1, 0.05), lambda n: get(n)["lines"], lambda v: put(lines=v))
        self._slide("letters", adjust.Field("letters", "Letter space", -20, 100, 0, 0.5, "px"), lambda n: get(n)["letters"], lambda v: put(letters=v))
        self._slide("width", adjust.Field("width", "Wrap at", 0, 8000, 0, 1, "px"), lambda n: get(n)["width"], lambda v: put(width=v))
        row = QHBoxLayout()
        for k, label in (("bold", "Bold"), ("italic", "Italic"), ("underline", "Underline")):
            self._check(k, label, lambda n, k=k: get(n)[k], lambda v, k=k: put(**{k: v}))
            row.addWidget(self.parts[k])
        row.addStretch(1)
        self.col.addLayout(row)
        self._choice("align", "Lines", [("Left", "left"), ("Middle", "middle"), ("Right", "right")], lambda n: get(n)["align"], lambda v: put(align=v))
        self._colour("colour", "Colour", lambda n: self.ed.shown(np.array(get(n)["colour"], np.float32)).tolist(),
                     lambda c: put(colour=self.ed.working(c)))

    def _shape(self) -> None:
        self._title("Shape")

        def get(note):
            return {**drawn.SHAPE, **note.get("shape", {})}

        def put(**new):
            self.ed.change_drawn("shape", new)
        kind = get(note_of(self.ed.picture.layer(self.ed.layer)))["kind"]
        if kind != "line":
            self._check("filled", "Filled", lambda n: get(n)["fill"] is not None, lambda v: put(fill=self.ed.fore_list() if v else None))
            self._colour("fill", "Colour", lambda n: self.ed.shown(np.array(get(n)["fill"] or (0, 0, 0), np.float32)).tolist(),
                         lambda c: put(fill=self.ed.working(c)))
        self._slide("line", adjust.Field("line", "Line", 0, 500, 0, 1, "px"), lambda n: get(n)["line"], lambda v: put(line=v))
        self._colour("line_colour", "Line colour", lambda n: self.ed.shown(np.array(get(n)["line_colour"], np.float32)).tolist(),
                     lambda c: put(line_colour=self.ed.working(c)))
        if kind == "rounded":
            self._slide("round", adjust.Field("round", "Corner", 0, 2000, 20, 1, "px"), lambda n: get(n)["round"], lambda v: put(round=v))
        if kind in ("polygon", "star"):
            self._slide("sides", adjust.Field("sides", "Sides", 3, 60, 5, 1), lambda n: get(n)["sides"], lambda v: put(sides=round(v)))

    def _file(self, s: dict) -> None:
        self._title("Developing" if s.get("raw") is not None else "Linked picture")
        name = QLabel(Path(s["path"]).name)
        name.setObjectName("muted")
        name.setWordWrap(True)
        name.setToolTip(s["path"])
        self.col.addWidget(name)
        self._fills.append(lambda note: None)
        if s.get("raw") is None:
            row = QHBoxLayout()
            for words, slot in (("Update", lambda: self.ed.update_links(True)), ("Another file…", self.ed.choose_link)):
                b = QPushButton(words)
                b.clicked.connect(slot)
                row.addWidget(b)
            row.addStretch(1)
            self.col.addLayout(row)
            return

        def get(note):
            return {**linked.defaults(), **((note.get("file") or {}).get("raw") or {})}
        self._choice("white", "White", [(words, key) for key, words in linked.WHITE], lambda n: get(n)["white"], lambda v: self.ed.change_raw({"white": v}))
        for f in linked.FIELDS:
            self._slide(f.name, f, lambda n, k=f.name: get(n)[k], lambda v, k=f.name: self.ed.change_raw({k: v}))

    def _style(self, kind: str) -> None:
        self._title(drawn.TITLES[kind], lambda: self.ed.remove_style(kind), f"Take the {drawn.TITLES[kind].lower()} away")

        def get(note):
            return {**drawn.STYLES[kind], **note.get("style", {}).get(kind, {})}

        def put(**new):
            self.ed.change_style(kind, new)
        names = {"opacity": ("Opacity", 0, 100, 1, "%"), "angle": ("Light from", 0, 360, 1, "deg"), "distance": ("Distance", 0, 500, 1, "px"),
                 "size": ("Size", 0, 250, 1, "px"), "spread": ("Spread", 0, 100, 1, "%")}
        self._colour(f"{kind}.colour", "Colour", lambda n: self.ed.shown(np.array(get(n)["colour"], np.float32)).tolist(), lambda c: put(colour=self.ed.working(c)))
        for k, (label, low, high, step, unit) in names.items():
            if k in drawn.STYLES[kind]:
                self._slide(f"{kind}.{k}", adjust.Field(k, label, low, high, drawn.STYLES[kind][k], step, unit), lambda n, k=k: get(n)[k],
                            lambda v, k=k: put(**{k: v}))
        if kind == "outline":
            self._choice("outline.where", "Where", [("Outside", "outside"), ("Middle", "middle"), ("Inside", "inside")], lambda n: get(n)["where"],
                         lambda v: put(where=v))

    def _filter(self, i: int, name: str) -> None:
        from . import effects
        about = effects.FILTERS[name]
        self._title(about.title, lambda: self.ed.remove_filter(i), "Take this filter off the layer")

        def get(note):
            now = note.get("filters", [])
            return {**effects.defaults(name), **(now[i][1] if i < len(now) else {})}

        def put(**new):
            self.ed.change_filter(i, new)
        for f in about.fields:
            self._slide(f"{i}.{f.name}", f, lambda n, k=f.name: get(n)[k], lambda v, k=f.name: put(**{k: v}))
        for key, label, items in about.choices:
            self._choice(f"{i}.{key}", label, [(t, d) for d, t in items], lambda n, k=key: get(n)[k], lambda v, k=key: put(**{k: v}))


def form_style(t: dict[str, str]) -> str:
    """A form's own look, whatever the editor around it does to its panels: every field 32 pixels high with the same corners."""
    return (f"QDialog QAbstractSpinBox#plain, QDialog QComboBox, QDialog QLineEdit {{ min-height: 30px; border: 1px solid {t['border']}; border-radius: 8px; background: {t['surface']}; }}"
            " QDialog QAbstractSpinBox#plain { padding: 0 3px; min-height: 27px; } QDialog QComboBox { padding: 0 10px; } QDialog QComboBox:editable { padding-left: 4px; } QDialog QLineEdit { padding: 0 10px; }"
            " QDialog QAbstractSpinBox QLineEdit, QDialog QComboBox QLineEdit { padding: 0; border: none; background: transparent; min-height: 0; }"
            f" QDialog QAbstractSpinBox#plain:focus, QDialog QComboBox:focus, QDialog QComboBox:on, QDialog QLineEdit:focus {{ border-color: {t['accent']}; }}"
            f" QDialog QLabel#part {{ font-weight: 600; padding: 6px 0 0 0; }}"
            f" QDialog QListWidget#sizes {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; padding: 4px; outline: none; }}"
            f" QListWidget#sizes::item {{ padding: 0 6px; border-radius: 6px; color: {t['text']}; }} QListWidget#sizes::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}"
            f" QListWidget#sizes::item:disabled {{ color: {t['text']}; font-weight: 600; background: transparent; }}"
            " QPushButton#swap { padding: 0; min-width: 32px; max-width: 32px; }"
            f" QToolButton#place {{ min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px; padding: 0; border: 1px solid {t['border']}; border-radius: 6px; background: {t['surface']}; }}"
            f" QToolButton#place:hover {{ border-color: {t['accent']}; }} QToolButton#place:checked {{ background: {t['accent']}; border-color: {t['accent']}; }}")


class AskGrid(QGridLayout):
    """Rows of a name and a widget for a small dialog."""
    WIDE = 400  # no form is narrower: one as wide as its longest word looked like a leftover

    def __init__(self, parent: QWidget, wide: int = WIDE) -> None:
        super().__init__(parent)
        self.setContentsMargins(20, 10, 20, 20)
        self.setHorizontalSpacing(16)
        self.setVerticalSpacing(10)
        self.setColumnMinimumWidth(0, 96)
        self.setColumnStretch(1, 1)
        self.rows = 0
        parent.setMinimumWidth(wide)
        parent.window().setStyleSheet(form_style(theme.THEME))

    def part(self, words: str) -> QLabel:
        """A heading over the rows that come next."""
        label = QLabel(words)
        label.setObjectName("part")
        label.setIndent(0)
        self.addWidget(label, self.rows, 0, 1, 2)
        self.rows += 1
        return label

    def buttons(self, box: Any, words: str, do: Callable[[], None]) -> None:
        """Cancel and the button that does it, under everything and apart from it; the first number is ready to be typed over."""
        plain(*box.findChildren(QAbstractSpinBox))
        row = QHBoxLayout()
        row.setContentsMargins(0, 10, 0, 0)
        row.setSpacing(8)
        cancel, ok = QPushButton("Cancel"), QPushButton(words)
        ok.setObjectName("primary")
        ok.setDefault(True)
        cancel.setAutoDefault(False)
        for b in (cancel, ok):
            b.setMinimumWidth(88)
        cancel.clicked.connect(box.reject)
        ok.clicked.connect(lambda: (box.accept(), do()))
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(ok)
        self.addLayout(row, self.rows, 0, 1, 2)
        box.ok = ok
        first = next((w for w in box.findChildren(QWidget) if isinstance(w, (QAbstractSpinBox, QComboBox, QLineEdit, QListWidget)) and not w.isHidden()), None)
        if isinstance(first, QAbstractSpinBox):
            first.setFocus()
            first.selectAll()

    def put(self, name: str, w: QWidget) -> QWidget:
        if name:
            label = QLabel(name)
            label.setBuddy(w)
            w.setAccessibleName(name)
            self.addWidget(label, self.rows, 0)
            self.addWidget(w, self.rows, 1)
        else:
            self.addWidget(w, self.rows, 0, 1, 2)
        self.rows += 1
        return w
