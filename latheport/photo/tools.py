"""The photo editor's tools. Each gets what the pen or mouse does in pixels of the picture (`press`, `drag`, `release`,
`hover`, `double`, `key`) and draws its own marks over the view (`paint`). What can be set about a tool is listed in
`options`, from which the window makes the bar above the picture; the values are in `self.v`.

`ed` is the window (latheport/photo/window.py): the picture, the layer in use, the two colours, and `changed` and `say`."""

from __future__ import annotations

import math
from typing import Any, ClassVar, NamedTuple

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)

from . import drawn, heal
from .document import Selection, combined, note_of, to_type


class Opt(NamedTuple):
    key: str
    label: str
    default: Any
    low: float = 0
    high: float = 100
    step: float = 1
    unit: str = ""
    choices: tuple[str, ...] = ()
    tip: str = ""


def check(key: str, label: str, default: bool, tip: str = "") -> Opt:
    return Opt(key, label, default, tip=tip)


def choice(key: str, label: str, choices: tuple[str, ...], tip: str = "") -> Opt:
    return Opt(key, label, choices[0] if choices else "normal", choices=choices, tip=tip)


class Tool:
    name = ""
    letter = ""
    tip = ""
    cursor = Qt.CrossCursor
    options: tuple[Opt, ...] = ()

    def __init__(self, ed) -> None:
        self.ed = ed
        self.v: dict[str, Any] = {o.key: o.default for o in self.options}

    def press(self, view, at: QPointF, pen: float, mods) -> None: ...
    def drag(self, view, at: QPointF, pen: float, mods) -> None: ...
    def release(self, view, at: QPointF, mods) -> None: ...

    def hover(self, view, at: QPointF, pen: float, mods) -> None: ...

    def double(self, view, at: QPointF, mods) -> None:
        self.press(view, at, 1.0, mods)

    def key(self, view, e) -> bool:
        return False

    def paint(self, p: QPainter, view) -> None: ...

    def leave(self, view) -> None:
        """Another tool is chosen, or the picture goes: what is half done is put away."""


def marked(p: QPainter, path: QPainterPath) -> None:
    """A line that shows on light and dark alike."""
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(0, 0, 0, 200), 1))
    p.drawPath(path)
    p.setPen(QPen(QColor(255, 255, 255, 230), 1, Qt.DashLine))
    p.drawPath(path)


def handle(p: QPainter, at: QPointF, full: bool = True) -> None:
    p.setPen(QPen(QColor(0, 0, 0), 1))
    p.setBrush(QColor(255, 255, 255) if full else Qt.NoBrush)
    p.drawRect(QRectF(at.x() - 3.5, at.y() - 3.5, 7, 7))


def near(view, a: QPointF, b: QPointF, reach: float = 8) -> bool:
    """Whether two points of the picture are within `reach` pixels on the screen."""
    d = view.to_view(a) - view.to_view(b)
    return math.hypot(d.x(), d.y()) <= reach


# ---------------------------------------------------------------- moving

class Move(Tool):
    name, letter, tip = "Move", "V", "Move the layer, or what is selected of it. Arrow keys move by a pixel, with Shift by ten"
    cursor = Qt.SizeAllCursor

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self._from: QPointF | None = None
        self._moved = (0, 0)
        self._lifted: tuple[int, int, np.ndarray, Any] | None = None  # (layer the pixels float on, the layer, them, selection)

    def press(self, view, at, pen, mods) -> None:
        self._from, self._moved = at, (0, 0)

    def drag(self, view, at, pen, mods) -> None:
        if self._from is None:
            return
        dx, dy = round(at.x() - self._from.x()), round(at.y() - self._from.y())
        if mods & Qt.ShiftModifier:  # straight along or down
            dx, dy = (dx, 0) if abs(dx) >= abs(dy) else (0, dy)
        self._to(dx, dy)

    def _to(self, dx: int, dy: int) -> None:
        if (dx, dy) == self._moved:
            return
        c = self.ed.picture.canvas
        if self._moved == (0, 0) and self._lifted is None and not self._start():
            self._from = None
            return
        number = self._lifted[0] if self._lifted else self.ed.layer
        c.shift(number, dx - self._moved[0], dy - self._moved[1])
        self._moved = (dx, dy)
        self.ed.changed()

    def _start(self) -> bool:
        p, n = self.ed.picture, self.ed.layer
        about = p.layer(n) if n is not None else None
        if about is None:
            self.ed.say("Choose a layer to move")
            return False
        if p.selection is None or about["kind"] != "pixels" or self.ed.on_mask:
            p.step("Move")
            return True
        if not self.ed.writable():
            return False
        box = p.selection.box
        x = p.canvas.get(n, *box)
        share = p.selection.mask[..., None]
        full = np.float32(1 if p.bits == 32 else np.iinfo(x.dtype).max)
        taken = x.copy()
        taken[..., 3:] = to_type(x[..., 3:] / full * share, p.bits)
        if not taken[..., 3].any():
            self.ed.say("Nothing of this layer is selected")
            return False
        p.step("Move")
        c = p.canvas
        c.flood(n, (0, 0, 0), *box, does="erase")
        group, index = p.place(n)
        top = c.add("pixels", name="", group=group, index=index + 1)
        c.put(top, box[0], box[1], taken)
        c.set(top, mode=about["mode"], opacity=about["opacity"], fill=about["fill"], clipped=about["clipped"])
        self._lifted = (top, n, taken, p.selection)
        return True

    def release(self, view, at, mods) -> None:
        self._from = None
        self._drop()

    def _drop(self) -> None:
        if self._lifted is None:
            return
        top, n, taken, sel = self._lifted
        self._lifted = None
        p = self.ed.picture
        dx, dy = self._moved
        p.canvas.remove(top)
        p._choose(None)  # the pixels land where the selection isn't yet
        p.canvas.mix(n, sel.x + dx, sel.y + dy, taken)
        p._choose(Selection(sel.x + dx, sel.y + dy, sel.mask).tidy(*p.size))
        self.ed.changed()
        self.ed.view.selection_changed()

    def key(self, view, e) -> bool:
        way = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}.get(e.key())
        if way is None:
            return False
        by = 10 if e.modifiers() & Qt.ShiftModifier else 1
        p = self.ed.picture
        if p.selection is None and self.ed.layer is not None:
            p.step("Move", f"nudge {self.ed.layer}")
            p.canvas.shift(self.ed.layer, way[0] * by, way[1] * by)
            self.ed.changed()
        else:
            self._moved = (0, 0)
            self._to(way[0] * by, way[1] * by)
            self._drop()
        return True

    def leave(self, view) -> None:
        self._drop()


# ---------------------------------------------------------------- selecting

HOW = ("New", "Add", "Subtract", "Both")


class Selecting(Tool):
    """What the selecting tools share: Shift adds, Alt takes away, both keep what is in both."""

    def how(self, mods) -> str:
        shift, alt = bool(mods & Qt.ShiftModifier), bool(mods & Qt.AltModifier)
        if shift or alt:
            return "both" if shift and alt else "add" if shift else "subtract"
        return self.v["how"].lower()

    def choose(self, got: Selection | None, how: str, said: str) -> None:
        p = self.ed.picture
        got = got and got.tidy(*p.size)
        if got is not None and self.v.get("feather"):
            got = feathered(got, self.v["feather"], p.size)
        p.select(combined(p.selection, got, how), said)
        self.ed.view.selection_changed()
        self.ed.changed(pixels=False)


def feathered(sel: Selection, radius: float, size: tuple[int, int]) -> Selection | None:
    from pixport import filters
    room = math.ceil(radius * 3) + 1
    x, y, w, h = sel.box
    grown = sel.within(x - room, y - room, w + 2 * room, h + 2 * room)
    return Selection(x - room, y - room, filters.feather(grown, float(radius))).tidy(*size)


class Marquee(Selecting):
    name, letter = "Rectangle", "M"
    tip = "Select a rectangle or an ellipse. Shift adds, Alt takes away; while dragging Shift keeps it square, Alt starts from the middle"
    options = (choice("how", "", HOW), choice("shape", "Shape", ("Rectangle", "Ellipse")),
               Opt("feather", "Feather", 0, 0, 250, 1, "px"), check("smooth", "Smooth edge", True, "Soft steps round an ellipse"))

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self._from: QPointF | None = None
        self._box: QRectF | None = None
        self._how = "new"
        self._said = Qt.NoModifier
        self._held: Selection | None = None  # the outline itself is moved

    def press(self, view, at, pen, mods) -> None:
        sel = self.ed.picture.selection
        self._how = self.how(mods)
        self._from, self._box, self._held, self._said = at, None, None, mods
        if sel is not None and self._how == "new" and sel.within(math.floor(at.x()), math.floor(at.y()), 1, 1)[0, 0] >= 0.5:
            self._held = sel
            self.ed.picture.step("Move selection")

    def drag(self, view, at, pen, mods) -> None:
        if self._from is None:
            return
        if self._held is not None:
            s, p = self._held, self.ed.picture
            moved = Selection(s.x + round(at.x() - self._from.x()), s.y + round(at.y() - self._from.y()), s.mask)
            p._choose(moved.tidy(*p.size))
            view.selection_changed()
            return
        self._said &= mods  # a key held from the start says how to combine; it shapes once it was let go
        mods ^= self._said
        a, dx, dy = self._from, at.x() - self._from.x(), at.y() - self._from.y()
        if mods & Qt.ShiftModifier:
            d = max(abs(dx), abs(dy))
            dx, dy = math.copysign(d, dx), math.copysign(d, dy)
        if mods & Qt.AltModifier:
            a, dx, dy = QPointF(a.x() - dx, a.y() - dy), 2 * dx, 2 * dy
        x0, x1 = sorted((round(a.x()), round(a.x() + dx)))
        y0, y1 = sorted((round(a.y()), round(a.y() + dy)))
        self._box = QRectF(x0, y0, x1 - x0, y1 - y0)
        self.ed.tell(f"{x1 - x0} x {y1 - y0}")
        view.update()

    def release(self, view, at, mods) -> None:
        box, self._box = self._box, None
        was, self._from = self._from, None
        if was is None or self._held is not None:
            self._held = None
            return
        if box is None or box.width() < 1 or box.height() < 1:
            if self._how == "new":
                self.choose(None, "new", "Select nothing")
            view.update()
            return
        x, y, w, h = (round(v) for v in (box.x(), box.y(), box.width(), box.height()))
        if self.v["shape"] == "Ellipse":
            from pixport import filters
            m = filters.ellipse(0.0, 0.0, float(w), float(h), w, h)
            m = m if self.v["smooth"] else (m >= 0.5).astype(np.float32)
        else:
            m = np.ones((h, w), np.float32)
        self.choose(Selection(x, y, m), self._how, f"Select {self.v['shape'].lower()}")

    def key(self, view, e) -> bool:
        way = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}.get(e.key())
        p = self.ed.picture
        if way is None or p.selection is None:
            return False
        by = 10 if e.modifiers() & Qt.ShiftModifier else 1
        p.step("Move selection", "nudge selection")
        s = p.selection
        p._choose(Selection(s.x + way[0] * by, s.y + way[1] * by, s.mask).tidy(*p.size))
        view.selection_changed()
        return True

    def paint(self, p, view) -> None:
        if self._box is None:
            return
        r = view.transform().mapRect(self._box)
        path = QPainterPath()
        (path.addEllipse if self.v["shape"] == "Ellipse" else path.addRect)(r)
        marked(p, path)

    def leave(self, view) -> None:
        self._from = self._box = self._held = None


class Lasso(Selecting):
    name, letter = "Lasso", "L"
    tip = "Draw round what to select. Corners: click from point to point, double-click or Enter closes, Backspace takes the last point back"
    options = (choice("how", "", HOW), choice("kind", "Kind", ("Freehand", "Corners")),
               Opt("feather", "Feather", 0, 0, 250, 1, "px"))

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.points: list[QPointF] = []
        self._how = "new"
        self._to: QPointF | None = None

    def press(self, view, at, pen, mods) -> None:
        if not self.points:
            self._how = self.how(mods)
        if self.v["kind"] == "Corners" and len(self.points) > 2 and near(view, at, self.points[0]):
            self._close(view)
            return
        self.points.append(at)
        view.update()

    def drag(self, view, at, pen, mods) -> None:
        if self.points and self.v["kind"] == "Freehand":
            self.points.append(at)
        self._to = at
        view.update()

    def hover(self, view, at, pen, mods) -> None:
        self._to = at
        if self.points:
            view.update()

    def release(self, view, at, mods) -> None:
        if self.v["kind"] == "Freehand":
            self._close(view)

    def double(self, view, at, mods) -> None:
        self._close(view)

    def key(self, view, e) -> bool:
        if not self.points:
            return False
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._close(view)
        elif e.key() == Qt.Key_Escape:
            self.leave(view)
            view.update()
        elif e.key() == Qt.Key_Backspace:
            self.points.pop()
            view.update()
        else:
            return False
        return True

    def _close(self, view) -> None:
        points, self.points = self.points, []
        if len(points) < 3:
            if self._how == "new" and self.v["kind"] == "Freehand":
                self.choose(None, "new", "Select nothing")
            view.update()
            return
        self.choose(inside(points, self.ed.picture.size), self._how, "Lasso")

    def paint(self, p, view) -> None:
        if not self.points:
            return
        line = [view.to_view(a) for a in self.points]
        if self.v["kind"] == "Corners" and self._to is not None:
            line.append(view.to_view(self._to))
        path = QPainterPath()
        path.addPolygon(QPolygonF(line))
        marked(p, path)

    def leave(self, view) -> None:
        self.points = []


def inside(points: list[QPointF], size: tuple[int, int]) -> Selection | None:
    """What lies within a closed line."""
    from pixport import filters
    xy = np.array([(a.x(), a.y()) for a in points], np.float32)
    x0, y0 = (max(0, math.floor(v)) for v in xy.min(0))
    x1, y1 = (min(s, math.ceil(v)) for v, s in zip(xy.max(0), size))
    if x1 <= x0 or y1 <= y0:
        return None
    return Selection(x0, y0, filters.polygon(xy, x1 - x0, y1 - y0, float(x0), float(y0)))


class Wand(Selecting):
    name, letter, tip = "Wand", "W", "Select what is like the colour clicked"
    options = (choice("how", "", HOW), Opt("tolerance", "Tolerance", 32, 0, 255), check("near", "Only touching", True),
               check("smooth", "Smooth edge", True), check("all", "All layers", False, "Look at the picture, not at this layer"))

    def press(self, view, at, pen, mods) -> None:
        from pixport import filters
        x, y = math.floor(at.x()), math.floor(at.y())
        w, h = self.ed.picture.size
        if not (0 <= x < w and 0 <= y < h):
            return
        look = self.ed.sample(self.v["all"])
        if look is None:
            return
        m = filters.flood(look, x, y, float(self.v["tolerance"]), self.v["near"], self.v["smooth"])
        self.choose(Selection(0, 0, m), self.how(mods), "Wand")


class Quick(Selecting):
    name, letter, tip = "Quick selection", "Q", "Paint over something to select all of it. Alt takes away"
    options = (choice("how", "", ("Add", "New", "Subtract")), Opt("size", "Size", 40, 1, 1000, 1, "px"), check("all", "All layers", True))

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.points: list[QPointF] = []
        self._how = "add"

    def press(self, view, at, pen, mods) -> None:
        self._how, self.points = self.how(mods), [at]
        view.update()

    def drag(self, view, at, pen, mods) -> None:
        if self.points:
            self.points.append(at)
            view.update()

    def hover(self, view, at, pen, mods) -> None:
        view.update()

    def release(self, view, at, mods) -> None:
        points, self.points = self.points, []
        if not points:
            return
        p = self.ed.picture
        w, h = p.size
        r = self.v["size"] / 2
        # looked at: a few brushes round what was painted over, at most a few megapixels by leaving pixels out
        far = max(6 * r, 300)
        x0 = max(0, math.floor(min(a.x() for a in points) - far))
        y0 = max(0, math.floor(min(a.y() for a in points) - far))
        x1 = min(w, math.ceil(max(a.x() for a in points) + far))
        y1 = min(h, math.ceil(max(a.y() for a in points) + far))
        if x1 <= x0 or y1 <= y0:
            return
        look = self.ed.sample(self.v["all"], (x0, y0, x1 - x0, y1 - y0))
        if look is None:
            return
        seeds = painted(points, r, x0, y0, x1 - x0, y1 - y0)
        if not seeds.any():
            return
        from pixport import filters
        take = self._how == "subtract"
        now = None if p.selection is None or self._how == "new" else p.selection.within(x0, y0, x1 - x0, y1 - y0)
        got = filters.quick_select(look, seeds, now, take)
        self.choose(Selection(x0, y0, np.ascontiguousarray(1 - got if take else got, np.float32)), self._how, "Quick selection")

    def paint(self, p, view) -> None:
        z = view.zoom / view.dpr
        if self.points:
            path = QPainterPath()
            path.addPolygon(QPolygonF([view.to_view(a) for a in self.points]))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 110), max(1.0, self.v["size"] * z), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path) if len(self.points) > 1 else p.drawPoint(view.to_view(self.points[0]))
        if view.pointer is not None:
            path = QPainterPath()
            path.addEllipse(view.to_view(view.pointer), self.v["size"] * z / 2, self.v["size"] * z / 2)
            marked(p, path)


def painted(points: list[QPointF], r: float, x: int, y: int, w: int, h: int) -> np.ndarray:
    """1 under a round brush of radius r drawn along the points."""
    img = QImage(w, h, QImage.Format_Grayscale8)
    img.fill(0)
    p = QPainter(img)
    p.translate(-x, -y)
    p.setPen(QPen(Qt.white, max(1.0, 2 * r), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if len(points) > 1:
        p.drawPolyline(QPolygonF(points))
    else:
        p.drawPoint(points[0])
    p.end()
    a = np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())[:, :w]
    return (a >= 128).astype(np.float32)


def near_by(a: QPointF, b: QPointF) -> bool:
    return abs(a.x() - b.x()) + abs(a.y() - b.y()) < 0.01


class Pen(Selecting):
    """A path of curves: click for a corner, drag for a smooth point. It becomes a selection, or a shape of one colour."""
    name, letter = "Pen", "P"
    tip = "Draw a path: click for corners, drag for curves, click the first point to close it. Enter makes it a selection"
    options = (choice("how", "", HOW), choice("makes", "Makes", ("Selection", "Shape", "Mask")))

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.points: list[list[QPointF]] = []  # [the point, the handle before it, the handle after it]
        self.closed = False
        self._held: tuple[int, int] | None = None
        self._new = False

    def press(self, view, at, pen, mods) -> None:
        self._new = False
        for i, three in enumerate(self.points):
            for k in (1, 2, 0):
                if near(view, at, three[k]) and (k == 0 or three[k] != three[0]):
                    if i == 0 and k == 0 and len(self.points) > 1 and not self.closed:
                        self.closed = True
                        view.update()
                        return
                    if k == 0 and mods & Qt.AltModifier:  # smooth to corner
                        three[1] = three[2] = three[0]
                    self._held = (i, k)
                    view.update()
                    return
        if self.closed:
            self.leave(view)
        self.points.append([at, at, at])
        self._held, self._new = (len(self.points) - 1, 2), True
        view.update()

    def drag(self, view, at, pen, mods) -> None:
        if self._held is None:
            return
        i, k = self._held
        three = self.points[i]
        if k == 0:
            d = at - three[0]
            self.points[i] = [q + d for q in three]
        else:
            three[k] = at
            if self._new or not mods & Qt.AltModifier:
                three[3 - k] = three[0] * 2 - at
        view.update()

    def release(self, view, at, mods) -> None:
        self._held = None

    def double(self, view, at, mods) -> None:
        self._done(view)

    def path(self) -> QPainterPath:
        path = QPainterPath()
        if self.points:
            path.moveTo(self.points[0][0])
            ring = self.points[1:] + (self.points[:1] if self.closed else [])
            for a, b in zip(self.points, ring):
                path.cubicTo(a[2], b[1], b[0])
        return path

    def take(self, path: QPainterPath) -> None:
        """Takes hold of a path's first part, to change it."""
        self.points, self.closed = [], True
        i, n = 0, path.elementCount()
        while i < n:
            e = path.elementAt(i)
            at = QPointF(e.x, e.y)
            if i and e.isMoveTo():
                break
            if e.isCurveTo():
                c, at = (QPointF(path.elementAt(k).x, path.elementAt(k).y) for k in (i + 1, i + 2))
                self.points[-1][2] = QPointF(e.x, e.y)
                self.points.append([at, c, at])
                i += 2
            else:
                self.points.append([at, at, at])
            i += 1
        if len(self.points) > 1 and near_by(self.points[0][0], self.points[-1][0]):  # its end is its start
            self.points[0][1] = self.points.pop()[1]

    def key(self, view, e) -> bool:
        if not self.points:
            return False
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._done(view)
        elif e.key() == Qt.Key_Escape:
            self.leave(view)
        elif e.key() in (Qt.Key_Backspace, Qt.Key_Delete):
            if self.closed:
                self.closed = False
            else:
                self.points.pop()
        else:
            return False
        view.update()
        return True

    def _done(self, view) -> None:
        if len(self.points) < 2:
            return
        self.closed = True
        path = self.path()
        self.leave(view)
        if self.v["makes"] == "Shape":
            self.ed.add_shape({"kind": "path", "path": [[e.type.value, e.x, e.y] for e in map(path.elementAt, range(path.elementCount()))]})
        elif self.v["makes"] == "Mask":
            self.ed.mask_from_path({"kind": "path", "path": [[e.type.value, e.x, e.y] for e in map(path.elementAt, range(path.elementCount()))]})
        else:
            # flattened finely: ten times as big, then brought back
            big = path.toSubpathPolygons(QTransform.fromScale(10, 10))
            points = [QPointF(q.x() / 10, q.y() / 10) for q in big[0]] if big else []
            self.choose(inside(points, self.ed.picture.size) if len(points) > 2 else None, self.how(Qt.NoModifier), "Path")
        view.update()

    def paint(self, p, view) -> None:
        if not self.points:
            return
        marked(p, view.transform().map(self.path()))
        for a, b, c in self.points:
            at = view.to_view(a)
            for q in (b, c):
                if q != a:
                    p.setPen(QPen(QColor(120, 120, 120), 1))
                    p.drawLine(at, view.to_view(q))
                    handle(p, view.to_view(q), False)
            handle(p, at)

    def leave(self, view) -> None:
        self.points, self.closed, self._held = [], False, None


# ---------------------------------------------------------------- painting

PEN = (check("thin", "Pen: size", True, "Pressing lightly draws thinner"), check("faint", "Pen: strength", False, "Pressing lightly draws fainter"),
       check("tilt", "Pen: tilt", False, "A pen held flat draws broader the way it leans"))
SIZE = Opt("size", "Size", 30, 1, 5000, 1, "px", tip="Also [ and ]")
SMOOTH = Opt("steady", "Steady", 0, 0, 95, 5, "%", tip="Evens out a shaky hand")


class Stroke(Tool):
    """What the brushes share. A subclass says what a stroke does in `how`."""
    cursor = Qt.CrossCursor
    said = "Brush"

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.on = False
        self._last: QPointF | None = None  # where the last stroke ended, for a line with Shift
        self._pen = QPointF()

    def how(self) -> dict[str, Any] | None:
        """More for Canvas.stroke, or None when it can't start (after saying why)."""
        return {}

    def press(self, view, at, pen, mods) -> None:
        if self.on or not self.ed.writable():
            return
        more = self.how()
        if more is None:
            return
        p = self.ed.picture
        p.step(self.said)
        share = {k: self.v[k] / 100 for k in ("hardness", "opacity", "flow") if k in self.v}
        args = {"size": float(self.v["size"]), "colour": self.ed.fore, "spacing": self.v.get("spacing", 10) / 100,
                "thin": self.v.get("thin", False), "faint": self.v.get("faint", False), "mask": self.ed.on_mask, **share, **more}
        p.canvas.stroke(self.ed.layer, args.pop("size"), args.pop("colour"), **args)
        self.on, self._pen = True, at
        line = [(self._last.x(), self._last.y(), pen)] if mods & Qt.ShiftModifier and self._last is not None else []
        self._through(view, [*line, (at.x(), at.y(), pen)])

    def _leans(self, view) -> dict[str, Any]:
        return {"leans": view.leans} if self.v.get("tilt") and any(view.leans) else {}

    def _through(self, view, points) -> None:
        box = self.ed.picture.canvas.stroke_to(points, **self._leans(view))
        if box is not None:
            view.touched(box)

    def drag(self, view, at, pen, mods) -> None:
        if self.on:
            share = 1 - self.v.get("steady", 0) / 100
            self._pen = self._pen + (at - self._pen) * share
            self._through(view, [(self._pen.x(), self._pen.y(), pen)])
        self._ring(view)

    def release(self, view, at, mods) -> None:
        if not self.on:
            return
        self._through(view, [(at.x(), at.y(), 1.0)] if self.v.get("steady") else [])
        self.on, self._last = False, self._pen
        self.finish(view)
        self.ed.changed(pixels=False)

    def finish(self, view) -> None:
        self.ed.picture.canvas.stroke_end()

    def leave(self, view) -> None:
        if self.on:
            self.release(view, self._pen, Qt.NoModifier)

    def hover(self, view, at, pen, mods) -> None:
        self._ring(view)

    def _ring(self, view) -> None:
        """The brush's outline follows the pointer: just its old and new places are drawn again."""
        r = self.v["size"] / 2 + 4 / view.zoom * view.dpr
        for q in (getattr(self, "_seen", None), view.pointer):
            if q is not None:
                a, b = view.to_view(QPointF(q.x() - r, q.y() - r)), view.to_view(QPointF(q.x() + r, q.y() + r))
                view.update(QRectF(a, b).toAlignedRect())
        self._seen = view.pointer

    def paint(self, p, view) -> None:
        if view.pointer is not None:
            r = self.v["size"] * view.zoom / view.dpr / 2
            path = QPainterPath()
            path.addEllipse(view.to_view(view.pointer), r, r)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 160), 2))
            p.drawPath(path)
            p.setPen(QPen(QColor(255, 255, 255, 230), 1))
            p.drawPath(path)

    def key(self, view, e) -> bool:
        if e.text() in ("[", "]"):
            s = self.v["size"]
            by = max(1, round(s * 0.1))
            self.ed.set_option("size", max(1, s - by) if e.text() == "[" else min(5000, s + by))
            view.update()
            return True
        if e.text().isdigit() and "opacity" in self.v and not e.modifiers() & ~Qt.KeypadModifier:
            self.ed.set_option("opacity", int(e.text()) * 10 or 100)
            return True
        return False


class Brush(Stroke):
    name, letter, tip = "Brush", "B", "Paint with the front colour. Shift draws a line from the last stroke; Alt takes a colour from the picture"
    options = (SIZE, Opt("hardness", "Hardness", 80, 0, 100, 1, "%"), Opt("opacity", "Opacity", 100, 1, 100, 1, "%", tip="Also the number keys"),
               Opt("flow", "Flow", 100, 1, 100, 1, "%"), choice("mode", "Mode", ()), SMOOTH, *PEN)

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.v["mode"] = "normal"
        self._picking = False

    def how(self):
        return {"does": "normal" if self.ed.on_mask else self.v["mode"], "keep_alpha": self.ed.keeps_alpha()}

    def press(self, view, at, pen, mods) -> None:
        self._picking = bool(mods & Qt.AltModifier) and not self.on
        if self._picking:
            self.ed.pick(at)
        else:
            super().press(view, at, pen, mods)

    def drag(self, view, at, pen, mods) -> None:
        if self._picking:
            self.ed.pick(at)
        else:
            super().drag(view, at, pen, mods)


class Eraser(Stroke):
    name, letter, tip, said = "Eraser", "E", "Take paint away", "Erase"
    options = (SIZE, Opt("hardness", "Hardness", 80, 0, 100, 1, "%"), Opt("opacity", "Opacity", 100, 1, 100, 1, "%"),
               Opt("flow", "Flow", 100, 1, 100, 1, "%"), SMOOTH, *PEN)

    def how(self):
        if self.ed.on_mask:
            return {"colour": (0.0, 0.0, 0.0)}
        if self.ed.keeps_alpha():
            return {"colour": self.ed.back, "keep_alpha": True}
        return {"does": "erase"}


class Clone(Stroke):
    name, letter, tip, said = "Clone", "S", "Paint with another part of the picture: Alt-click it first", "Clone"
    options = (SIZE, Opt("hardness", "Hardness", 50, 0, 100, 1, "%"), Opt("opacity", "Opacity", 100, 1, 100, 1, "%"),
               Opt("flow", "Flow", 100, 1, 100, 1, "%"), check("follow", "Keeps its distance", True, "Off: every stroke starts from the same place"),
               *PEN)

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.source: tuple[int, QPointF] | None = None
        self._apart: QPointF | None = None  # from the place painted to the place it comes from

    def press(self, view, at, pen, mods) -> None:
        if mods & Qt.AltModifier:
            n = self.ed.layer
            about = self.ed.picture.layer(n) if n is not None else None
            if about is None or about["kind"] != "pixels":
                self.ed.say("Choose a layer with pixels to take from")
                return
            self.source, self._apart = (n, at), None
            view.update()
            return
        if self.source is not None and (self._apart is None or not self.v["follow"]):
            self._apart = self.source[1] - at
        super().press(view, at, pen, mods)

    def how(self):
        if self.ed.on_mask:
            self.ed.say("Cloning works on a layer's pixels, not on its mask")
            return None
        if self.source is None or self.ed.picture.layer(self.source[0]) is None:
            self.source = None
            self.ed.say("Alt-click the place to take from first")
            return None
        return {"clone": (self.source[0], round(self._apart.x()), round(self._apart.y())), "keep_alpha": self.ed.keeps_alpha()}

    def paint(self, p, view) -> None:
        super().paint(p, view)
        if self.source is None:
            return
        at = self.source[1]
        if self._apart is not None and view.pointer is not None and (self.on or self.v["follow"]):
            at = view.pointer + self._apart
        q = view.to_view(at)
        path = QPainterPath()
        path.moveTo(q.x() - 8, q.y())
        path.lineTo(q.x() + 8, q.y())
        path.moveTo(q.x(), q.y() - 8)
        path.lineTo(q.x(), q.y() + 8)
        marked(p, path)

    def _ring(self, view) -> None:
        super()._ring(view)
        if self.source is not None:
            view.update()


class Heal(Clone):
    name, letter = "Heal", "J"
    tip, said = "Paint over a spot or a scratch: it is filled with texture from close by. Alt-click to choose where from", "Heal"
    options = (SIZE, Opt("hardness", "Hardness", 60, 0, 100, 1, "%"), check("auto", "Finds the place", True, "Off: Alt-click chooses where from"))

    def press(self, view, at, pen, mods) -> None:
        if mods & Qt.AltModifier:
            self.ed.set_option("auto", False)
        super().press(view, at, pen, mods)

    def how(self):
        if self.ed.on_mask:
            self.ed.say("Healing works on a layer's pixels, not on its mask")
            return None
        if self.v["auto"]:
            return {"colour": (0.5, 0.5, 0.5), "opacity": 0.5, "keep_alpha": True}  # shows where, until it is let go
        return super().how()

    def finish(self, view) -> None:
        p, n = self.ed.picture, self.ed.layer
        c = p.canvas
        box = self._reach
        if box is None:
            c.stroke_end()
            return
        x, y, w, h = box
        cov = np.array(c.covered(x, y, w, h))[..., 0]
        c.stroke_end()
        p.undo()
        full = np.float32(1 if p.bits == 32 else np.iinfo(to_type(np.zeros(1, np.float32), p.bits).dtype).max)

        def look(*at):
            return np.asarray(c.get(n, *at), np.float32) / full
        if self.v["auto"]:
            apart = heal.best_offset(look, box, cov, p.size)
        else:
            apart = round(self._apart.x()), round(self._apart.y())
        p.step(self.said)
        if apart is None:
            self.ed.say("No room to take texture from: paint smaller, or Alt-click a place")
            view.touched(box)
            return
        source = n if self.v["auto"] else self.source[0]
        there = look(x, y, w, h)
        texture = np.asarray(c.get(source, x + apart[0], y + apart[1], w, h), np.float32) / full
        out = heal.healed(there, texture, cov)
        out[..., 3] = cov * texture[..., 3]
        c.mix(n, x, y, to_type(out, p.bits), keep_alpha=True)
        view.touched(box)

    _reach: tuple[int, int, int, int] | None = None

    def _through(self, view, points) -> None:
        box = self.ed.picture.canvas.stroke_to(points, **self._leans(view))
        if box is None:
            return
        view.touched(box)
        w, h = self.ed.picture.size
        a = (max(0, box[0] - 2), max(0, box[1] - 2), min(w, box[0] + box[2] + 2), min(h, box[1] + box[3] + 2))
        if self._reach is not None:
            b = self._reach
            a = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[0] + b[2]), max(a[3], b[1] + b[3]))
        self._reach = (a[0], a[1], a[2] - a[0], a[3] - a[1]) if a[2] > a[0] and a[3] > a[1] else self._reach

    def release(self, view, at, mods) -> None:
        super().release(view, at, mods)
        self._reach = None

    def paint(self, p, view) -> None:
        (Stroke if self.v["auto"] else Clone).paint(self, p, view)


class Dodge(Stroke):
    name, letter = "Dodge and burn", "O"
    tip, said = "Make parts lighter or darker, more or less colourful. Alt does the opposite", "Dodge and burn"
    options = (SIZE, Opt("hardness", "Hardness", 0, 0, 100, 1, "%"), choice("does", "", ("Lighter", "Darker", "More colour", "Less colour")),
               choice("where", "Mostly", ("Midtones", "Shadows", "Highlights")), Opt("flow", "Strength", 15, 1, 100, 1, "%"), *PEN)
    _other = False
    LIGHT: ClassVar = {"Midtones": "soft-light", "Shadows": "screen", "Highlights": "color-dodge"}
    DARK: ClassVar = {"Midtones": "soft-light", "Shadows": "color-burn", "Highlights": "multiply"}

    def press(self, view, at, pen, mods) -> None:
        self._other = bool(mods & Qt.AltModifier)
        super().press(view, at, pen, mods & ~Qt.AltModifier)

    def how(self):
        does = self.v["does"]
        if self._other:
            does = {"Lighter": "Darker", "Darker": "Lighter", "More colour": "Less colour", "Less colour": "More colour"}[does]
        if self.ed.on_mask:
            return {"colour": (1.0,) * 3 if does == "Lighter" else (0.0,) * 3}
        if does == "Lighter":
            v = 1.0 if self.v["where"] == "Midtones" else 0.5
            return {"colour": (v,) * 3, "does": self.LIGHT[self.v["where"]], "keep_alpha": True}
        if does == "Darker":
            v = 0.0 if self.v["where"] == "Midtones" else 0.5
            return {"colour": (v,) * 3, "does": self.DARK[self.v["where"]], "keep_alpha": True}
        return {"colour": (1.0, 0.0, 0.0) if does == "More colour" else (0.5,) * 3, "does": "saturation", "keep_alpha": True}


# ---------------------------------------------------------------- filling

class Liquify(Stroke):
    """Pushes the layer's pixels about. How far each is moved is kept beside the pixels as they were, so stroke after stroke
    stays sharp and "Put back" finds them again, until the layer is changed some other way."""
    name, letter = "Liquify", "Y"
    tip, said = "Push the picture about, or make parts bigger, smaller or twirled. Alt does the opposite. A selection keeps the rest still", "Liquify"
    options = (SIZE._replace(default=150), Opt("strength", "Strength", 50, 1, 100, 1, "%"), choice("does", "", ("Push", "Bigger", "Smaller", "Twirl", "Put back")))
    AGAIN = 30  # milliseconds between two goes while the button is held

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self._now: object = None
        self._at = QPointF()
        self._back = False
        self._pressed = 1.0
        self._timer = QTimer()
        self._timer.setInterval(self.AGAIN)

    def press(self, view, at, pen, mods) -> None:
        if self.on or not self.ed.writable():
            return
        if self.ed.on_mask:
            self.ed.say("Liquify works on a layer's pixels, not on its mask")
            return
        p = self.ed.picture
        if p.now is not self._now or self._layer != self.ed.layer:
            self._box, self._layer, self._far = None, self.ed.layer, 0.0
        p.step(self.said)
        self._now = p.now
        self.on, self._at, self._back, self._pressed = True, at, bool(mods & Qt.AltModifier), pen
        if self.v["does"] != "Push":
            self._go(view, at)
            self._held = self._timer.timeout.connect(lambda: self._go(view, self._at))
            self._timer.start()

    _layer: int | None = None
    _box: tuple[int, int, int, int] | None = None
    _far = 0.0  # the furthest a pixel comes from

    def drag(self, view, at, pen, mods) -> None:
        if self.on:
            self._pressed = pen
            if self.v["does"] == "Push":
                by = at - self._at
                n = math.ceil(math.hypot(by.x(), by.y()) / max(1.0, self.v["size"] / 8)) or 1
                for _ in range(n):  # in short goes: a long one would fold the picture over
                    self._go(view, self._at, by / n)
                    self._at += by / n
            self._at = at
        self._ring(view)

    def release(self, view, at, mods) -> None:
        if self.on:
            self._timer.stop()
            if self.v["does"] != "Push":
                self._timer.timeout.disconnect(self._held)
            self.on = False
            self.ed.changed(pixels=False)

    def _need(self, x: int, y: int, w: int, h: int) -> None:
        """The pixels as they were, and how far each has been moved, reach over this box."""
        pw, ph = self.ed.picture.size
        a = (max(0, x), max(0, y), min(pw, x + w), min(ph, y + h))
        if self._box is not None:
            bx, by, bw, bh = self._box
            if bx <= a[0] and by <= a[1] and bx + bw >= a[2] and by + bh >= a[3]:
                return
            a = (min(a[0], bx), min(a[1], by), max(a[2], bx + bw), max(a[3], by + bh))
        a = (max(0, a[0] - 64), max(0, a[1] - 64), min(pw, a[2] + 64), min(ph, a[3] + 64))
        box = (a[0], a[1], a[2] - a[0], a[3] - a[1])
        was = np.array(self.ed.picture.canvas.get(self._layer, *box))  # nothing outside the old box has been moved yet
        field = np.zeros((box[3], box[2], 2), np.float32)
        if self._box is not None:
            at = (slice(by - a[1], by - a[1] + bh), slice(bx - a[0], bx - a[0] + bw))
            was[at], field[at] = self._was, self._field
        self._box, self._was, self._field = box, was, field

    def _go(self, view, at: QPointF, by: QPointF | None = None) -> None:
        """One go of the brush: `by` is how far it was pushed."""
        from pixport_native import retouch_push
        p, r = self.ed.picture, self.v["size"] / 2
        pw, ph = p.size
        x0, y0 = max(0, math.floor(at.x() - r)), max(0, math.floor(at.y() - r))
        w, h = min(pw, math.ceil(at.x() + r) + 1) - x0, min(ph, math.ceil(at.y() + r) + 1) - y0
        if w <= 0 or h <= 0:
            return
        does, k = self.v["does"], self.v["strength"] / 100 * self._pressed
        way = -1 if self._back else 1
        a = b = 0.0
        if does == "Push":
            what, a, b = "push", by.x() * way * min(1, 2 * k), by.y() * way * min(1, 2 * k)
            most = math.hypot(a, b)
        elif does == "Twirl":
            what, a = "turn", 0.12 * k * way
            most = r * abs(a)
        elif does == "Put back":
            what, a, most = "back", 0.3 * k, 0
        else:
            what, a = "scale", 0.1 * k * (way if does == "Bigger" else -way)
            most = r * abs(a)
        far = math.ceil(self._far + most) + 3  # as far as a pixel can come from after this
        self._need(x0 - far, y0 - far, w + 2 * far, h + 2 * far)
        bx, by_ = self._box[:2]
        hold = None if p.selection is None else p.selection.within(x0, y0, w, h)
        out, most = retouch_push(self._field, self._was, (x0 - bx, y0 - by_, w, h), (at.x() - bx, at.y() - by_), r, what, a, b, hold)
        self._far = max(self._far, most)
        p.canvas.put(self._layer, x0, y0, out)
        view.touched((x0, y0, w, h))


class Fill(Tool):
    name, letter, tip = "Fill", "K", "Fill what is like the colour clicked with the front colour"
    options = (Opt("tolerance", "Tolerance", 32, 0, 255), check("near", "Only touching", True), check("all", "All layers", False),
               Opt("opacity", "Opacity", 100, 1, 100, 1, "%"), choice("mode", "Mode", ()))

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.v["mode"] = "normal"

    def press(self, view, at, pen, mods) -> None:
        from pixport import filters
        p = self.ed.picture
        x, y = math.floor(at.x()), math.floor(at.y())
        if not (0 <= x < p.size[0] and 0 <= y < p.size[1]) or not self.ed.writable():
            return
        look = self.ed.sample(self.v["all"])
        if look is None:
            return
        was = p.selection
        here = combined(was, Selection(0, 0, filters.flood(look, x, y, float(self.v["tolerance"]), self.v["near"], True)),
                        "both" if was is not None else "new").tidy(*p.size)
        if here is None:
            self.ed.say("That is outside the selection")
            return
        p.step("Fill")
        p._choose(here)
        try:
            p.canvas.flood(self.ed.layer, self.ed.fore, *here.box, opacity=self.v["opacity"] / 100, mask=self.ed.on_mask,
                           does="normal" if self.ed.on_mask else self.v["mode"], keep_alpha=self.ed.keeps_alpha())
        finally:
            p._choose(was)
        self.ed.changed()


class Gradient(Tool):
    name, letter, tip = "Gradient", "G", "Drag from where the front colour is to where the back colour is. Shift keeps to 45 degrees"
    options = (choice("shape", "Shape", ("Linear", "Radial", "Reflected", "Angle", "Diamond")), choice("to", "To", ("Back colour", "Clear")),
               check("swap", "Turned round", False), Opt("opacity", "Opacity", 100, 1, 100, 1, "%"), choice("mode", "Mode", ()))

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.v["mode"] = "normal"
        self._from: QPointF | None = None
        self._to = QPointF()

    def press(self, view, at, pen, mods) -> None:
        if self.ed.writable():
            self._from = self._to = at

    def drag(self, view, at, pen, mods) -> None:
        if self._from is None:
            return
        d = at - self._from
        if mods & Qt.ShiftModifier:
            far, turn = math.hypot(d.x(), d.y()), round(math.atan2(d.y(), d.x()) / (math.pi / 4)) * math.pi / 4
            d = QPointF(far * math.cos(turn), far * math.sin(turn))
        self._to = self._from + d
        view.update()

    def release(self, view, at, mods) -> None:
        a, self._from = self._from, None
        view.update()
        if a is None or math.hypot(self._to.x() - a.x(), self._to.y() - a.y()) < 0.5:
            return
        ed, p = self.ed, self.ed.picture
        p.step("Gradient")
        x0, y0, w, h = p.selection.box if p.selection is not None else (0, 0, *p.size)
        first, last = np.array([*ed.fore, 1], np.float32), np.array([*ed.back, 1], np.float32)
        if self.v["to"] == "Clear":
            last = np.array([*ed.fore, 0], np.float32)
        if self.v["swap"]:
            first, last = last, first
        rng = np.random.default_rng(1)
        for y in range(y0, y0 + h, 256):
            n = min(256, y0 + h - y)
            t = along(self.v["shape"], a, self._to, x0, y, w, n)[..., None]
            x = first + (last - first) * t
            if p.bits == 8:
                x[..., :3] += (rng.random((n, w, 1), np.float32) - 0.5) / 255  # no steps to see
            if ed.on_mask:
                now = np.asarray(p.canvas.get(ed.layer, x0, y, w, n, mask=True), np.float32) / (1 if p.bits == 32 else 2 ** p.bits - 1)
                grey = x[..., :3] @ np.array((0.2126, 0.7152, 0.0722), np.float32)
                share = x[..., 3] * self.v["opacity"] / 100
                if p.selection is not None:
                    share = share * p.selection.within(x0, y, w, n)
                p.canvas.put(ed.layer, x0, y, to_type((now[..., 0] + (grey - now[..., 0]) * share)[..., None], p.bits), mask=True)
            else:
                p.canvas.mix(ed.layer, x0, y, to_type(x, p.bits), opacity=self.v["opacity"] / 100, does=self.v["mode"],
                             keep_alpha=ed.keeps_alpha())
        ed.changed()

    def paint(self, p, view) -> None:
        if self._from is not None:
            path = QPainterPath(view.to_view(self._from))
            path.lineTo(view.to_view(self._to))
            marked(p, path)
            handle(p, view.to_view(self._from))
            handle(p, view.to_view(self._to))

    def leave(self, view) -> None:
        self._from = None


def along(shape: str, a: QPointF, b: QPointF, x0: int, y0: int, w: int, h: int) -> np.ndarray:
    """How far each pixel of a box is from a (0) to b (1)."""
    x = np.arange(w, dtype=np.float32) + np.float32(x0 + 0.5 - a.x())
    y = (np.arange(h, dtype=np.float32) + np.float32(y0 + 0.5 - a.y()))[:, None]
    dx, dy = b.x() - a.x(), b.y() - a.y()
    far = math.hypot(dx, dy)
    if shape == "Radial":
        return np.clip(np.hypot(x, y) / far, 0, 1)
    if shape == "Angle":
        return ((np.arctan2(y, x) - math.atan2(dy, dx)) / (2 * math.pi)).astype(np.float32) % 1
    u = (x * dx + y * dy) / far ** 2
    if shape == "Reflected":
        return np.clip(np.abs(u), 0, 1)
    if shape == "Diamond":
        return np.clip(np.abs(u) + np.abs(y * dx - x * dy) / far ** 2, 0, 1)
    return np.clip(u, 0, 1)


# ---------------------------------------------------------------- the rest

class Eyedropper(Tool):
    name, letter, tip = "Eyedropper", "I", "Take the front colour from the picture; with Alt the back colour"
    options = (choice("size", "Mean of", ("1 pixel", "3 x 3", "5 x 5", "11 x 11", "31 x 31")),)

    def press(self, view, at, pen, mods) -> None:
        self.ed.pick(at, bool(mods & Qt.AltModifier), int(self.v["size"].split()[0]))

    drag = press


class Frame(Tool):
    """A box with handles on its corners and sides; what it is for is up to the subclass."""
    box: QRectF | None = None
    _held: str | None = None
    _from = QPointF()
    _was = QRectF()
    ratio: float | None = None

    def spots(self) -> dict[str, QPointF]:
        b = self.box
        mx, my = b.center().x(), b.center().y()
        return {"lt": b.topLeft(), "t": QPointF(mx, b.top()), "rt": b.topRight(), "r": QPointF(b.right(), my), "rb": b.bottomRight(),
                "b": QPointF(mx, b.bottom()), "lb": b.bottomLeft(), "l": QPointF(b.left(), my)}

    def held_at(self, view, at: QPointF) -> str | None:
        if self.box is None:
            return None
        return next((k for k, q in self.spots().items() if near(view, at, q)), "in" if self.box.contains(at) else None)

    def pulled(self, at: QPointF) -> QRectF:
        """The box with the held handle at `at`."""
        b, k = QRectF(self._was), self._held
        d = at - self._from
        if k == "in":
            return b.translated(d)
        x0, y0, x1, y1 = b.left(), b.top(), b.right(), b.bottom()
        x0, x1 = (x0 + d.x(), x1) if "l" in k else (x0, x1 + d.x()) if "r" in k else (x0, x1)
        y0, y1 = (y0 + d.y(), y1) if "t" in k else (y0, y1 + d.y()) if "b" in k else (y0, y1)
        if self.ratio:
            w, h = abs(x1 - x0), abs(y1 - y0)
            if k in ("l", "r") or (len(k) == 2 and w / self.ratio >= h):
                h = w / self.ratio
            else:
                w = h * self.ratio
            if len(k) == 1:  # a side grows the box both ways
                if k in "lr":
                    y0, y1 = b.center().y() - h / 2, b.center().y() + h / 2
                else:
                    x0, x1 = b.center().x() - w / 2, b.center().x() + w / 2
            else:
                x0, x1 = (x1 - math.copysign(w, x1 - x0), x1) if "l" in k else (x0, x0 + math.copysign(w, x1 - x0))
                y0, y1 = (y1 - math.copysign(h, y1 - y0), y1) if "t" in k else (y0, y0 + math.copysign(h, y1 - y0))
        return QRectF(QPointF(min(x0, x1), min(y0, y1)), QPointF(max(x0, x1), max(y0, y1)))


class Crop(Frame):
    name, letter = "Crop", "C"
    tip = "Drag out the part to keep, Enter cuts the picture to it, Escape leaves it. The box may be bigger than the picture"
    options = (choice("ratio", "Shape", ("Any", "As it is", "1 : 1", "3 : 2", "2 : 3", "4 : 3", "3 : 4", "16 : 9", "9 : 16", "5 : 4", "4 : 5")),)

    def press(self, view, at, pen, mods) -> None:
        r = self.v["ratio"]
        w, h = self.ed.picture.size
        self.ratio = None if r == "Any" else w / h if r == "As it is" else int(r.split()[0]) / int(r.split()[2])
        if mods & Qt.ShiftModifier and self.ratio is None:
            self.ratio = 1.0
        self._held = self.held_at(view, at)
        if self._held is None:
            self.box, self._held = QRectF(at, at), "rb"
        self._from, self._was = at, QRectF(self.box)

    def drag(self, view, at, pen, mods) -> None:
        if self._held is None:
            return
        b = self.pulled(at)
        self.box = QRectF(round(b.x()), round(b.y()), round(b.width()), round(b.height()))
        self.ed.tell(f"{self.box.width():.0f} x {self.box.height():.0f}. Enter cuts")
        view.update()

    def release(self, view, at, mods) -> None:
        self._held = None
        if self.box is not None and (self.box.width() < 1 or self.box.height() < 1):
            self.box = None
        view.update()

    def double(self, view, at, mods) -> None:
        self._cut(view)

    def key(self, view, e) -> bool:
        if self.box is None:
            return False
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._cut(view)
        elif e.key() == Qt.Key_Escape:
            self.leave(view)
        else:
            return False
        view.update()
        return True

    def _cut(self, view) -> None:
        b, self.box = self.box, None
        if b is not None:
            self.ed.resize_canvas(*(round(v) for v in (b.x(), b.y(), b.width(), b.height())), said="Crop")

    def paint(self, p, view) -> None:
        if self.box is None:
            return
        r = view.transform().mapRect(self.box)
        shade = QPainterPath()
        shade.addRect(QRectF(view.rect()))
        hole = QPainterPath()
        hole.addRect(r)
        p.fillPath(shade - hole, QColor(0, 0, 0, 130))
        path = QPainterPath()
        path.addRect(r)
        marked(p, path)
        p.setPen(QPen(QColor(255, 255, 255, 90), 1))
        for k in (1, 2):
            p.drawLine(QPointF(r.left() + r.width() * k / 3, r.top()), QPointF(r.left() + r.width() * k / 3, r.bottom()))
            p.drawLine(QPointF(r.left(), r.top() + r.height() * k / 3), QPointF(r.right(), r.top() + r.height() * k / 3))
        for q in self.spots().values():
            handle(p, view.to_view(q))

    def leave(self, view) -> None:
        self.box = self._held = None


class Shape(Tool):
    name, letter, tip = "Shape", "U", "Draw a shape on a layer of its own. Shift keeps it regular"
    options = (choice("kind", "", ("Rectangle", "Rounded", "Ellipse", "Polygon", "Star", "Line")), Opt("round", "Corner", 20, 0, 2000, 1, "px"),
               Opt("sides", "Sides", 5, 3, 60), check("filled", "Filled", True), Opt("line", "Line", 0, 0, 500, 1, "px", tip="In the back colour; 0 is none"))
    _from: QPointF | None = None
    _to = QPointF()

    def press(self, view, at, pen, mods) -> None:
        self._from = self._to = at

    def drag(self, view, at, pen, mods) -> None:
        if self._from is None:
            return
        d = at - self._from
        if mods & Qt.ShiftModifier:
            if self.v["kind"] == "Line":
                far, turn = math.hypot(d.x(), d.y()), round(math.atan2(d.y(), d.x()) / (math.pi / 4)) * math.pi / 4
                d = QPointF(far * math.cos(turn), far * math.sin(turn))
            else:
                far = max(abs(d.x()), abs(d.y()))
                d = QPointF(math.copysign(far, d.x()), math.copysign(far, d.y()))
        self._to = self._from + d
        view.update()

    def settings(self) -> dict[str, Any]:
        a, b = self._from, self._to
        return {"kind": self.v["kind"].lower(), "box": [a.x(), a.y(), b.x(), b.y()], "round": self.v["round"], "sides": self.v["sides"]}

    def release(self, view, at, mods) -> None:
        a = self._from
        view.update()
        if a is not None and (abs(self._to.x() - a.x()) >= 1 or abs(self._to.y() - a.y()) >= 1):
            self.ed.add_shape(self.settings(), self.v["filled"], self.v["line"])
        self._from = None

    def paint(self, p, view) -> None:
        if self._from is not None:
            from .drawn import shape_path
            marked(p, view.transform().map(shape_path(self.settings())))

    def leave(self, view) -> None:
        self._from = None


class Text(Tool):
    name, letter, tip = "Text", "T", "Click where the text goes, or on text to change it"
    cursor = Qt.IBeamCursor

    def press(self, view, at, pen, mods) -> None:
        for n, _ in self.ed.picture.layers():
            note = note_of(n)
            if "text" in note and n["shown"] and (box := self.ed.picture.canvas.bounds(n["id"])) is not None:
                seen = self.ed.picture.canvas.get(n["id"], *box)
                rows, cols = np.flatnonzero(seen[..., 3].any(1)), np.flatnonzero(seen[..., 3].any(0))
                if len(rows) and QRectF(box[0] + cols[0], box[1] + rows[0], cols[-1] - cols[0] + 1, rows[-1] - rows[0] + 1).contains(at):
                    self.ed.use_layer(n["id"])
                    self.ed.edit_text()
                    return
        self.ed.add_text(at)


class Transform(Frame):
    """Size, turn, slant and perspective of the layer (or of its selected pixels), tried out on a picture of it and worked
    out once at the end, so that quality is lost only once."""
    name, letter, tip = "Transform", "", "Corners size it (Shift: freely), outside turns it, Ctrl on a corner slants it. Enter does it, Escape leaves it"
    cursor = Qt.ArrowCursor
    options = (choice("how", "Pixels", ("Smooth", "Sharpest", "Nearest")),)
    WAYS: ClassVar = {"Smooth": "bicubic", "Sharpest": "lanczos", "Nearest": "nearest"}

    def __init__(self, ed) -> None:
        super().__init__(ed)
        self.corners: list[QPointF] = []  # left top, right top, right bottom, left bottom
        self._image: QImage | None = None
        self._pixels: np.ndarray | None = None
        self._layer = 0
        self._at = (0, 0)
        self._shown = True
        self._sel: Selection | None = None
        self._mode, self._start = "", []

    def begin(self, view) -> bool:
        """Takes hold of the layer; False (after saying why) when there is nothing to transform."""
        p, n = self.ed.picture, self.ed.layer
        if not self.ed.writable(remade=True):
            return False
        box = p.canvas.bounds(n)
        if p.selection is not None:
            box = p.selection.box
        if box is None:
            self.ed.say("This layer is empty")
            return False
        x = np.array(p.canvas.get(n, *box))
        if p.selection is not None:
            full = np.float32(1 if p.bits == 32 else np.iinfo(x.dtype).max)
            x[..., 3] = to_type(x[..., 3] / full * p.selection.mask, p.bits)
        rows, cols = np.flatnonzero(x[..., 3].any(1)), np.flatnonzero(x[..., 3].any(0))
        if not len(rows):
            self.ed.say("This layer is empty" if p.selection is None else "Nothing of this layer is selected")
            return False
        x = np.ascontiguousarray(x[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1])
        self._pixels, self._layer, self._sel = x, n, p.selection
        self._at = (box[0] + int(cols[0]), box[1] + int(rows[0]))
        h, w = x.shape[:2]
        r = QRectF(*self._at, w, h)
        self.corners = [r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft()]
        step = max(1, math.ceil(max(w, h) / 2000))  # the picture tried out is at most this big
        small = x[::step, ::step]
        f = small.astype(np.float32) / (1 if p.bits == 32 else np.iinfo(x.dtype).max)
        a = to_type(f, 8)
        self._image = QImage(np.ascontiguousarray(a).tobytes(), a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format_RGBA8888).copy()
        p.step("Transform")
        # what is transformed is out of the picture until it is done
        if self._sel is not None:
            p.canvas.flood(n, (0, 0, 0), *self._sel.box, does="erase")
        else:
            p.canvas.clear(n)
        self.ed.changed()
        return True

    def matrix(self) -> QTransform:
        """From the pixels taken to the picture."""
        h, w = self._pixels.shape[:2]
        return QTransform.quadToQuad(QPolygonF([QPointF(0, 0), QPointF(w, 0), QPointF(w, h), QPointF(0, h)]), QPolygonF(self.corners)) or QTransform()

    def press(self, view, at, pen, mods) -> None:
        if not self.corners:
            return
        self._from, self._start = at, list(self.corners)
        k = next((i for i, q in enumerate(self.corners) if near(view, at, q)), None)
        sides = [(self.corners[i] + self.corners[(i + 1) % 4]) / 2 for i in range(4)]
        s = next((i for i, q in enumerate(sides) if near(view, at, q)), None)
        if k is not None:
            self._mode = f"{'pull' if mods & Qt.ControlModifier else 'size'} {k}"
        elif s is not None:
            self._mode = f"{'slant' if mods & Qt.ControlModifier else 'side'} {s}"
        elif QPolygonF(self.corners).containsPoint(at, Qt.OddEvenFill):
            self._mode = "move"
        else:
            self._mode = "turn"

    def drag(self, view, at, pen, mods) -> None:
        if not self.corners or not self._mode:
            return
        what, _, k = self._mode.partition(" ")
        c, d = self._start, at - self._from
        middle = (c[0] + c[1] + c[2] + c[3]) / 4
        if what == "move":
            self.corners = [q + d for q in c]
        elif what == "turn":
            turn = math.atan2(at.y() - middle.y(), at.x() - middle.x()) - math.atan2(self._from.y() - middle.y(), self._from.x() - middle.x())
            if mods & Qt.ShiftModifier:
                turn = round(turn / math.radians(15)) * math.radians(15)
            m = QTransform().translate(middle.x(), middle.y()).rotateRadians(turn).translate(-middle.x(), -middle.y())
            self.corners = [m.map(q) for q in c]
            self.ed.tell(f"Turned by {math.degrees(turn):.1f} degrees. Enter does it")
        elif what == "pull":
            self.corners = [q + d if i == int(k) else q for i, q in enumerate(c)]
        elif what == "slant":
            i, j = int(k), (int(k) + 1) % 4
            self.corners = [q + d if n in (i, j) else q for n, q in enumerate(c)]
        else:
            self.corners = self._sized(c, what, int(k), at, mods)
        view.update()

    def _sized(self, c, what, k, at, mods) -> list[QPointF]:
        """The corners with a corner or a side pulled to `at`, along the box's own directions."""
        across, down = c[1] - c[0], c[3] - c[0]
        m = QTransform(across.x(), across.y(), down.x(), down.y(), c[0].x(), c[0].y())
        back, fine = m.inverted()
        if not fine:
            return c
        u = back.map(at)
        x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0
        if what == "size":
            if k in (0, 3):
                x0 = u.x()
            else:
                x1 = u.x()
            if k in (0, 1):
                y0 = u.y()
            else:
                y1 = u.y()
            if not mods & Qt.ShiftModifier:  # as wide for its height as it was
                w, h = x1 - x0, y1 - y0
                f = max(abs(w), abs(h), 1e-3)
                w, h = math.copysign(f, w), math.copysign(f, h)
                x0, x1 = (x1 - w, x1) if k in (0, 3) else (x0, x0 + w)
                y0, y1 = (y1 - h, y1) if k in (0, 1) else (y0, y0 + h)
        else:
            x0, y0, x1, y1 = [(0, u.y(), 1, 1), (0, 0, u.x(), 1), (0, 0, 1, u.y()), (u.x(), 0, 1, 1)][k]
        if abs(x1 - x0) < 1e-3 or abs(y1 - y0) < 1e-3:
            return self.corners
        h, w = self._pixels.shape[:2]
        self.ed.tell(f"{math.hypot(across.x(), across.y()) * abs(x1 - x0) / w:.1%} x "
                     f"{math.hypot(down.x(), down.y()) * abs(y1 - y0) / h:.1%}. Enter does it")
        return [m.map(QPointF(x, y)) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]

    def release(self, view, at, mods) -> None:
        self._mode = ""

    def double(self, view, at, mods) -> None:
        self.done(view)

    def key(self, view, e) -> bool:
        if not self.corners:
            return False
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.done(view)
        elif e.key() == Qt.Key_Escape:
            self.cancel()
        else:
            return False
        return True

    def cancel(self) -> None:
        self.corners, self._image, self._pixels = [], None, None
        self.ed.picture.undo()
        self.ed.changed()
        self.ed.view.selection_changed()
        self.ed.tool_done()

    def done(self, view) -> None:
        if not self.corners:
            return
        p, m, x = self.ed.picture, self.matrix(), self._pixels
        h, w = x.shape[:2]
        self.corners = []
        self._image = self._pixels = None
        got = drawn.warped(x, m, self.WAYS[self.v["how"]], p.size)
        if got is None:
            self.ed.say("That would leave nothing of it")
            p.undo()
        else:
            out, x0, y0 = got
            if self._sel is not None:
                p._choose(None)
                p.canvas.mix(self._layer, x0, y0, out)
                full = 1 if p.bits == 32 else np.iinfo(out.dtype).max
                p._choose(Selection(x0, y0, (out[..., 3] / np.float32(full)).astype(np.float32)).tidy(*p.size))
            else:
                p.canvas.put(self._layer, x0, y0, out)
            self.ed.remade(self._layer, m, (w, h), self._at)
        self._sel = None
        self.ed.changed()
        self.ed.view.selection_changed()
        self.ed.tool_done()

    def paint(self, p, view) -> None:
        if not self.corners:
            return
        h, w = self._pixels.shape[:2]
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setTransform(QTransform.fromScale(w / self._image.width(), h / self._image.height()) * self.matrix() * view.transform(), True)
        p.drawImage(0, 0, self._image)
        p.restore()
        path = QPainterPath()
        path.addPolygon(QPolygonF([view.to_view(q) for q in (*self.corners, self.corners[0])]))
        marked(p, path)
        for i, q in enumerate(self.corners):
            handle(p, view.to_view(q))
            handle(p, view.to_view((q + self.corners[(i + 1) % 4]) / 2))

    def leave(self, view) -> None:
        if self.corners:
            self.done(view)


TOOLS = (Move, Marquee, Lasso, Wand, Quick, Crop, Eyedropper, Heal, Brush, Clone, Eraser, Gradient, Fill, Dodge, Liquify, Pen, Text, Shape)
