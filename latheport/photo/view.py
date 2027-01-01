"""The photo editor's canvas on screen: any part of the picture at any zoom, the selection's moving outline, and the pen,
mouse and wheel handed to the tool in use.

The engine shows the picture at full size, a half, a quarter...; the size that fits just over the zoom is asked for and
drawn at most half as big again smaller. Only what changed is asked for: `touched(box)` marks a box of the picture."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QTabletEvent,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from .. import theme

if TYPE_CHECKING:
    from .document import Picture
    from .tools import Tool

SMALLEST, BIGGEST = 1 / 128, 64.0
GRID_FROM = 12.0  # zoom from which single pixels get lines between them
SIZES = (1 / 128, 1 / 64, 1 / 32, 1 / 16, 1 / 8, 1 / 6, 1 / 4, 1 / 3, 1 / 2, 2 / 3, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0, 32.0, 48.0, 64.0)


def checks(dark: bool) -> QPixmap:
    """The squares that stand for clear pixels."""
    a, b = (QColor("#3a3a3e"), QColor("#2c2c30")) if dark else (QColor("#ffffff"), QColor("#dcdce0"))
    pm = QPixmap(16, 16)
    pm.fill(a)
    p = QPainter(pm)
    p.fillRect(8, 0, 8, 8, b)
    p.fillRect(0, 8, 8, 8, b)
    p.end()
    return pm


class View(QWidget):
    moved = Signal()  # the zoom or the place changed
    pointed = Signal(float, float)  # where the pointer is, in pixels of the picture

    def __init__(self) -> None:
        super().__init__()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WA_InputMethodEnabled, False)
        self.setMinimumSize(200, 150)
        self.setAccessibleName("Picture")
        self.picture: Picture | None = None
        self.tool: Tool | None = None
        self.zoom = 1.0  # pixels of the screen for one of the picture
        self.at = QPointF(0, 0)  # the picture's point in the view's corner
        self.pointer: QPointF | None = None  # in pixels of the picture
        self._fit = True  # the whole picture stays in view while the window changes size
        self._pan: QPointF | None = None
        self._space = False
        self._pen_down = False
        self.leans = (0.0, 0.0)  # how far a pen leans to the right and down, 0 upright .. 1 lying down
        self._checks = checks(theme.is_dark())
        self._edge: tuple[np.ndarray, np.ndarray] | None = None  # the selection's outline in this view
        self._ants = QTimer(self, interval=120)
        self._ants.timeout.connect(self._march)
        self._phase = 0

    # ---------------------------------------------------------------- where things are

    @property
    def dpr(self) -> float:
        return self.devicePixelRatioF()

    def to_picture(self, at: QPointF) -> QPointF:
        return QPointF(self.at.x() + at.x() * self.dpr / self.zoom, self.at.y() + at.y() * self.dpr / self.zoom)

    def to_view(self, at: QPointF) -> QPointF:
        return QPointF((at.x() - self.at.x()) * self.zoom / self.dpr, (at.y() - self.at.y()) * self.zoom / self.dpr)

    def transform(self) -> QTransform:
        """From pixels of the picture to the widget's."""
        z = self.zoom / self.dpr
        return QTransform(z, 0, 0, z, -self.at.x() * z, -self.at.y() * z)

    def seen(self) -> QRect:
        """The part of the picture in view, whole pixels."""
        if self.picture is None:
            return QRect()
        w, h = self.picture.size
        a, b = self.to_picture(QPointF(0, 0)), self.to_picture(QPointF(self.width(), self.height()))
        x0, y0 = max(0, math.floor(a.x())), max(0, math.floor(a.y()))
        return QRect(x0, y0, max(0, min(w, math.ceil(b.x())) - x0), max(0, min(h, math.ceil(b.y())) - y0))

    # ---------------------------------------------------------------- moving about

    def show_picture(self, picture: Picture | None) -> None:
        self.picture = picture
        self._fit = True
        self._moved(whole=True)

    def whole(self) -> None:
        """The whole picture in view, and kept so."""
        self._fit = True
        self._moved()

    def zoom_to(self, zoom: float, about: QPointF | None = None) -> None:
        """Zooms, keeping what is under `about` (in the widget; the middle when None) where it is."""
        if self.picture is None:
            return
        about = about or QPointF(self.width() / 2, self.height() / 2)
        at = self.to_picture(about)
        self.zoom = min(BIGGEST, max(SMALLEST, zoom))
        self.at = QPointF(at.x() - about.x() * self.dpr / self.zoom, at.y() - about.y() * self.dpr / self.zoom)
        self._fit = False
        self._moved()

    def step_zoom(self, way: int, about: QPointF | None = None) -> None:
        bigger = [z for z in SIZES if z > self.zoom * 1.001]
        smaller = [z for z in SIZES if z < self.zoom * 0.999]
        self.zoom_to((bigger[0] if bigger else BIGGEST) if way > 0 else (smaller[-1] if smaller else SMALLEST), about)

    def pan(self, dx: float, dy: float) -> None:
        """Moves the picture by widget pixels."""
        self.at = QPointF(self.at.x() - dx * self.dpr / self.zoom, self.at.y() - dy * self.dpr / self.zoom)
        self._fit = False
        self._moved()

    def _moved(self, whole: bool = False) -> None:
        if self.picture is not None:
            w, h = self.picture.size
            vw, vh = self.width() * self.dpr, self.height() * self.dpr
            if self._fit:
                self.zoom = max(SMALLEST, min(1.0, (vw - 48) / w, (vh - 48) / h))
            # a side that fits is in the middle; one that doesn't can't be pushed out of sight
            def placed(at: float, size: int, room: float) -> float:
                inside = room / self.zoom
                if size <= inside:
                    return (size - inside) / 2
                spare = inside * 0.25
                return min(max(at, -spare), size - inside + spare)
            self.at = QPointF(placed(self.at.x(), w, vw), placed(self.at.y(), h, vh))
        self._edge = None
        self.update()
        self.moved.emit()

    def resizeEvent(self, e) -> None:
        self._moved()

    # ---------------------------------------------------------------- what changed

    def touched(self, box: tuple[int, int, int, int] | None = None) -> None:
        """The picture changed in (x, y, width, height), or anywhere."""
        if box is None:
            self.update()
            return
        x, y, w, h = box
        far = 2 ** max(0, self.level()) + 1  # smaller levels take in their neighbours
        a = self.to_view(QPointF(x - far, y - far))
        b = self.to_view(QPointF(x + w + far, y + h + far))
        self.update(QRectF(a, b).toAlignedRect().adjusted(-2, -2, 2, 2))

    def selection_changed(self) -> None:
        self._edge = None
        self.update()

    # ---------------------------------------------------------------- drawing

    def level(self) -> int:
        most = self.picture.canvas.LEVELS - 1 if self.picture else 0
        return min(most, max(0, math.floor(math.log2(1 / self.zoom) + 1e-9)))

    def paintEvent(self, e) -> None:
        t = theme.THEME
        p = QPainter(self)
        r = e.rect()
        p.fillRect(r, QColor("#0f0f11") if theme.is_dark() else QColor("#e4e4e7"))
        if self.picture is None:
            p.setPen(QColor(t["muted"]))
            p.drawText(self.rect().translated(0, 32), Qt.AlignCenter, "or drop a picture here")  # under the window's New and Open
            return
        self._draw_picture(p, r)
        self._draw_outline(p)
        if self.tool is not None:
            p.setRenderHint(QPainter.Antialiasing)
            self.tool.paint(p, self)

    def _draw_picture(self, p: QPainter, r: QRect) -> None:
        c = self.picture.canvas
        dpr, level = self.dpr, self.level()
        s = self.zoom * 2 ** level  # of the level's pixels on the screen's
        # the view in device pixels, where the level's pixels start; whole numbers where nothing is scaled
        ox, oy = -self.at.x() * self.zoom, -self.at.y() * self.zoom
        if s == 1 or s >= 2:
            ox, oy = round(ox), round(oy)
        x0, y0, x1, y1 = r.left() * dpr, r.top() * dpr, (r.right() + 1) * dpr, (r.bottom() + 1) * dpr
        w, h = ((c.width - 1) >> level) + 1, ((c.height - 1) >> level) + 1
        lx0, ly0 = max(0, math.floor((x0 - ox) / s) - 1), max(0, math.floor((y0 - oy) / s) - 1)
        lx1, ly1 = min(w, math.ceil((x1 - ox) / s) + 1), min(h, math.ceil((y1 - oy) / s) + 1)
        if lx0 >= lx1 or ly0 >= ly1:
            return
        a = np.empty((ly1 - ly0, lx1 - lx0, 4), np.uint8)
        c.show(level, lx0, ly0, a)
        img = QImage(a.data, a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format_ARGB32_Premultiplied)
        p.save()
        p.setClipRect(r)
        p.scale(1 / dpr, 1 / dpr)
        whole = QRectF(ox, oy, c.width * self.zoom, c.height * self.zoom)
        p.setClipRect(whole, Qt.IntersectClip)
        if (a[..., 3] != 255).any():
            p.setBrushOrigin(QPointF(ox, oy))
            p.fillRect(QRectF(x0, y0, x1 - x0, y1 - y0), QBrush(self._checks))
        p.setRenderHint(QPainter.SmoothPixmapTransform, s != 1 and s < 2)
        p.drawImage(QRectF(ox + lx0 * s, oy + ly0 * s, a.shape[1] * s, a.shape[0] * s), img)
        if self.zoom >= GRID_FROM:
            p.setPen(QPen(QColor(128, 128, 128, 90), 1))
            for x in range(lx0, lx1 + 1):
                p.drawLine(QPointF(ox + x * s, y0), QPointF(ox + x * s, y1))
            for y in range(ly0, ly1 + 1):
                p.drawLine(QPointF(x0, oy + y * s), QPointF(x1, oy + y * s))
        p.restore()

    # -- the selection's outline: the screen's pixels whose neighbour is on the other side of half selected

    def _outline(self) -> tuple[np.ndarray, np.ndarray]:
        sel = self.picture.selection
        w, h = round(self.width() * self.dpr), round(self.height() * self.dpr)
        if sel is None or not sel.mask.size:
            return np.empty(0, np.int64), np.empty(0, np.int64)
        # the mask's row and column under the middle of each of the screen's pixels, one more on every side
        cols = np.floor((np.arange(-1, w + 1) + 0.5) / self.zoom + self.at.x()).astype(np.int64) - sel.x
        rows = np.floor((np.arange(-1, h + 1) + 0.5) / self.zoom + self.at.y()).astype(np.int64) - sel.y
        mh, mw = sel.mask.shape
        cok, rok = (cols >= 0) & (cols < mw), (rows >= 0) & (rows < mh)
        inside = np.zeros((h + 2, w + 2), bool)
        if cok.any() and rok.any():
            c0, c1 = np.flatnonzero(cok)[[0, -1]]
            r0, r1 = np.flatnonzero(rok)[[0, -1]]
            part = sel.mask[rows[r0:r1 + 1]]
            inside[r0:r1 + 1, c0:c1 + 1] = part[:, cols[c0:c1 + 1]] >= 0.5
        m = inside[1:-1, 1:-1]
        edge = m & ~(inside[:-2, 1:-1] & inside[2:, 1:-1] & inside[1:-1, :-2] & inside[1:-1, 2:])
        y, x = np.nonzero(edge)
        return x, y

    def _draw_outline(self, p: QPainter) -> None:
        if self.picture.selection is None:
            self._ants.stop()
            return
        if self._edge is None:
            self._edge = self._outline()
        x, y = self._edge
        if not len(x):
            self._ants.stop()
            return
        if not self._ants.isActive():
            self._ants.start()
        x0, y0, x1, y1 = x.min(), y.min(), x.max() + 1, y.max() + 1
        a = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
        on = ((x + y + self._phase) >> 2) & 1
        a[y - y0, x - x0] = np.where(on[:, None] == 1, (255, 255, 255, 255), (0, 0, 0, 255))
        img = QImage(a.data, a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(self.dpr)
        p.drawImage(QPointF(x0 / self.dpr, y0 / self.dpr), img)

    def _march(self) -> None:
        self._phase = (self._phase + 1) % 8
        if self.isVisible():
            self.update()

    # ---------------------------------------------------------------- pointer, pen and keys

    def _hand(self, button) -> bool:
        return button == Qt.MiddleButton or (button == Qt.LeftButton and self._space)

    def mousePressEvent(self, e) -> None:
        self.setFocus()
        if self.picture is None or self._pen_down:
            return
        if self._hand(e.button()):
            self._pan = e.position()
            self.setCursor(Qt.ClosedHandCursor)
        elif e.button() == Qt.LeftButton and self.tool is not None:
            self.tool.press(self, self.to_picture(e.position()), 1.0, e.modifiers())

    def mouseMoveEvent(self, e) -> None:
        if self._pan is not None:
            d = e.position() - self._pan
            self._pan = e.position()
            self.pan(d.x(), d.y())
            return
        if not self._pen_down:
            self._point(e.position(), 1.0, e.modifiers(), bool(e.buttons() & Qt.LeftButton))

    def _point(self, at: QPointF, pen: float, mods, down: bool) -> None:
        if self.picture is None:
            return
        self.pointer = self.to_picture(at)
        self.pointed.emit(self.pointer.x(), self.pointer.y())
        if self.tool is not None:
            (self.tool.drag if down else self.tool.hover)(self, self.pointer, pen, mods)

    def mouseReleaseEvent(self, e) -> None:
        if self._pan is not None:
            self._pan = None
            self.use_cursor()
        elif e.button() == Qt.LeftButton and self.tool is not None and self.picture is not None and not self._pen_down:
            self.tool.release(self, self.to_picture(e.position()), e.modifiers())

    def mouseDoubleClickEvent(self, e) -> None:
        if self.picture is not None and self.tool is not None and e.button() == Qt.LeftButton and not self._space:
            self.tool.double(self, self.to_picture(e.position()), e.modifiers())

    def tabletEvent(self, e: QTabletEvent) -> None:
        if self.picture is None or self.tool is None or self._space:
            e.ignore()  # it then comes as the mouse
            return
        e.accept()
        at, pen = self.to_picture(e.position()), e.pressure()
        self.leans = (e.xTilt() / 60, e.yTilt() / 60)  # 60 degrees is as flat as tablets tell
        if e.type() == QEvent.TabletPress and e.button() == Qt.LeftButton:
            self._pen_down = True
            self.setFocus()
            self.tool.press(self, at, pen, e.modifiers())
        elif e.type() == QEvent.TabletMove:
            self._point(e.position(), pen, e.modifiers(), self._pen_down)
        elif e.type() == QEvent.TabletRelease and self._pen_down:
            self._pen_down = False
            self.tool.release(self, at, e.modifiers())
            self.leans = (0.0, 0.0)  # what a mouse does

    def wheelEvent(self, e) -> None:
        if self.picture is None:
            return
        d = e.angleDelta()
        if e.modifiers() & Qt.ControlModifier or e.modifiers() & Qt.AltModifier:
            turn = d.y() or d.x()  # Alt turns the wheel sideways
            self.zoom_to(self.zoom * 2 ** (turn / 360), e.position())
        elif e.modifiers() & Qt.ShiftModifier:
            self.pan(d.y() / 2, 0)
        else:
            self.pan(d.x() / 2, d.y() / 2)
        e.accept()

    def leaveEvent(self, e) -> None:
        self.pointer = None
        self.update()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space = True
            self.setCursor(Qt.OpenHandCursor)
        elif self.tool is None or self.picture is None or not self.tool.key(self, e):
            super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space = False
            self.use_cursor()
        else:
            super().keyReleaseEvent(e)

    def focusOutEvent(self, e) -> None:
        self._space = False
        self.use_cursor()
        super().focusOutEvent(e)

    def use_cursor(self) -> None:
        self.setCursor(self.tool.cursor if self.tool is not None and self.picture is not None else Qt.ArrowCursor)

    def use_tool(self, tool: Tool | None) -> None:
        if self.tool is not None:
            self.tool.leave(self)
        self.tool = tool
        self.use_cursor()
        self.update()

    def set_dark(self, dark: bool) -> None:
        self._checks = checks(dark)
        self.update()
