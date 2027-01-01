"""Layers made from settings: text and shapes, drawn again from them whenever they change, and layer styles (shadow, glow,
outline), which are layers of their own kept beside the one they belong to.

The settings are in the layer's note: {"text": {...}}, {"shape": {...}} or {"style": {...}}. A layer a style made says
{"made": {"of": layer, "as": "shadow"}}; `refresh` makes, moves and takes away such layers after every change."""

from __future__ import annotations

import json
import math
from typing import Any

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPolygonF,
    QTransform,
)

from .document import Picture, note_of, to_type

KINDS = ("text", "shape", "file")  # what a layer can be drawn from
MOST = 1 << 28  # pixels a text or shape may cover

TEXT = {"text": "Text", "font": "Segoe UI", "size": 48.0, "bold": False, "italic": False, "underline": False, "align": "left",
        "lines": 1.0, "letters": 0.0, "colour": [0.0, 0.0, 0.0], "at": [0.0, 0.0], "width": 0.0}
SHAPE: dict[str, Any] = {"kind": "rectangle", "box": [0.0, 0.0, 100.0, 100.0], "round": 0.0, "sides": 5, "fill": [0.0, 0.0, 0.0], "line": 0.0,
                         "line_colour": [0.0, 0.0, 0.0]}
STYLES: dict[str, dict[str, Any]] = {
    "shadow": {"colour": [0.0, 0.0, 0.0], "opacity": 50.0, "angle": 120.0, "distance": 10.0, "size": 10.0, "spread": 0.0},
    "glow": {"colour": [1.0, 0.95, 0.6], "opacity": 75.0, "size": 15.0, "spread": 0.0},
    "outline": {"colour": [0.0, 0.0, 0.0], "opacity": 100.0, "size": 3.0, "where": "outside"},
}
TITLES = {"shadow": "Shadow", "glow": "Glow", "outline": "Outline"}


# ---------------------------------------------------------------- paths

def shape_path(s: dict[str, Any]) -> QPainterPath:
    s = {**SHAPE, **s}
    path = QPainterPath()
    if s["kind"] == "path":
        parts = s["path"]
        i = 0
        while i < len(parts):
            kind, x, y = parts[i]
            if kind == 0:
                path.moveTo(x, y)
            elif kind == 1:
                path.lineTo(x, y)
            elif i + 2 < len(parts):
                path.cubicTo(x, y, parts[i + 1][1], parts[i + 1][2], parts[i + 2][1], parts[i + 2][2])
                i += 2
            i += 1
        return path
    x0, y0, x1, y1 = s["box"]
    r = QRectF(QPointF(min(x0, x1), min(y0, y1)), QPointF(max(x0, x1), max(y0, y1)))
    if s["kind"] == "line":
        path.moveTo(x0, y0)
        path.lineTo(x1, y1)
    elif s["kind"] == "ellipse":
        path.addEllipse(r)
    elif s["kind"] == "rounded":
        k = min(float(s["round"]), r.width() / 2, r.height() / 2)
        path.addRoundedRect(r, k, k)
    elif s["kind"] in ("polygon", "star"):
        n = min(60, max(3, int(s["sides"])))
        many = n * 2 if s["kind"] == "star" else n
        points = []
        for i in range(many):
            far = 0.45 if s["kind"] == "star" and i % 2 else 1.0
            a = 2 * math.pi * i / many - math.pi / 2
            points.append(QPointF(r.center().x() + r.width() / 2 * far * math.cos(a), r.center().y() + r.height() / 2 * far * math.sin(a)))
        path.addPolygon(QPolygonF(points))
        path.closeSubpath()
    else:
        path.addRect(r)
    return path


def text_path(s: dict[str, Any]) -> QPainterPath:
    """The outlines of a text; its first line's left end (or middle, or right end) stands at "at"."""
    s = {**TEXT, **s}
    f = QFont(str(s["font"]))
    f.setPixelSize(1000)  # drawn big and scaled: the same shapes at every size
    f.setBold(bool(s["bold"]))
    f.setItalic(bool(s["italic"]))
    f.setUnderline(bool(s["underline"]))
    f.setHintingPreference(QFont.PreferNoHinting)
    k = max(0.1, float(s["size"])) / 1000
    if s["letters"]:
        f.setLetterSpacing(QFont.AbsoluteSpacing, float(s["letters"]) / k)
    m = QFontMetricsF(f)
    lines: list[str] = []
    for line in str(s["text"]).split("\n"):
        lines += _wrapped(line, m, float(s["width"]) / k) if s["width"] > 0 else [line]
    path = QPainterPath()
    for i, line in enumerate(lines):
        w = m.horizontalAdvance(line)
        x = {"left": 0.0, "middle": -w / 2, "right": -w}.get(s["align"], 0.0)
        path.addText(QPointF(x, m.lineSpacing() * float(s["lines"]) * i), f, line)
    path.setFillRule(Qt.WindingFill)
    return (QTransform.fromScale(k, k) * QTransform.fromTranslate(*s["at"])).map(path)


def _wrapped(line: str, m: QFontMetricsF, width: float) -> list[str]:
    out, now = [], ""
    for word in line.split(" "):
        longer = f"{now} {word}" if now else word
        if now and m.horizontalAdvance(longer) > width:
            out.append(now)
            now = word
        else:
            now = longer
    return [*out, now]


# ---------------------------------------------------------------- pixels

def _coverage(path: QPainterPath, x: int, y: int, w: int, h: int) -> np.ndarray:
    """The share of each pixel a path covers."""
    img = QImage(w, h, QImage.Format_Alpha8)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(-x, -y)
    p.fillPath(path, Qt.black)
    p.end()
    return np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())[:, :w].astype(np.float32) / 255


def _over(path: QPainterPath, room: float = 0) -> tuple[int, int, int, int] | None:
    r = path.boundingRect().adjusted(-room - 1, -room - 1, room + 1, room + 1)
    if path.isEmpty():
        return None
    x, y = math.floor(r.left()), math.floor(r.top())
    w, h = math.ceil(r.right()) - x, math.ceil(r.bottom()) - y
    if w <= 0 or h <= 0 or w * h > MOST or max(abs(x), abs(y), w, h) > 300_000:
        return None
    return x, y, w, h


def pixels(what: str, s: dict[str, Any], bits: int, linear: bool = False) -> tuple[np.ndarray, int, int] | None:
    """(samples, left, top) of a text, shape or file; None when there is nothing to see of it."""
    m = matrix_of(s)
    if what == "file":
        from . import linked
        return warped(linked.pixels(s, bits, linear), m)
    if what == "text":
        path = m.map(text_path(s))
        box = _over(path)
        if box is None:
            return None
        out = np.empty((box[3], box[2], 4), np.float32)
        out[..., :3] = s.get("colour", TEXT["colour"])
        out[..., 3] = _coverage(path, *box)
        return to_type(out, bits), box[0], box[1]
    s = {**SHAPE, **s}
    path, width = shape_path(s), float(s["line"])
    if s["kind"] == "line" and width <= 0:
        width, s["line_colour"] = 1.0, s["fill"] or s["line_colour"]
    line = QPainterPath()
    if width > 0:
        pen = QPainterPathStroker()
        pen.setWidth(width)
        pen.setJoinStyle(Qt.MiterJoin if s["kind"] in ("rectangle", "polygon", "star") else Qt.RoundJoin)
        line = m.map(pen.createStroke(path))
        line.setFillRule(Qt.WindingFill)
    path = m.map(path)
    box = _over(path.united(line) if width > 0 and s["kind"] == "line" else path, width * 2 + 2)
    if box is None:
        return None
    fill = _coverage(path, *box) if s["fill"] is not None and s["kind"] != "line" else np.zeros((box[3], box[2]), np.float32)
    edge = _coverage(line, *box) if width > 0 else np.zeros_like(fill)
    a = edge + fill * (1 - edge)
    out = np.zeros((box[3], box[2], 4), np.float32)
    safe = np.maximum(a, 1e-6)[..., None]
    out[..., :3] = (np.array(s["line_colour"], np.float32) * edge[..., None]
                    + np.array(s["fill"] or (0, 0, 0), np.float32) * (fill * (1 - edge))[..., None]) / safe
    out[..., 3] = a
    return to_type(out, bits), box[0], box[1]


def settled(n: dict) -> dict[str, Any]:
    """A layer's note with a move since it was drawn taken into the settings."""
    note = note_of(n)
    if "vector" in note:  # the same for the outline its mask is made from
        was, now = note.pop("vector_at", [0, 0]), n.get("mask_at", (0, 0))
        if was[0] != now[0] or was[1] != now[1]:
            note["vector"]["matrix"] = numbers(matrix_of(note["vector"]) * QTransform.fromTranslate(now[0] - was[0], now[1] - was[1]))
    what = kind_of(note)
    if what is None:
        return note
    was, now = note.get("at", [0, 0]), n.get("at", (0, 0))
    dx, dy = now[0] - was[0], now[1] - was[1]
    if dx or dy:
        note[what]["matrix"] = numbers(matrix_of(note[what]) * QTransform.fromTranslate(dx, dy))
    note.pop("at", None)
    return note


def kind_of(note: dict[str, Any]) -> str | None:
    """What a layer with this note is drawn from."""
    return next((k for k in KINDS if k in note), None)


def matrix_of(s: dict[str, Any]) -> QTransform:
    return QTransform(*s["matrix"]) if s.get("matrix") else QTransform()


def numbers(m: QTransform) -> list[float]:
    return [m.m11(), m.m12(), m.m13(), m.m21(), m.m22(), m.m23(), m.m31(), m.m32(), m.m33()]


def draw(p: Picture, number: int, what: str, settings: dict[str, Any]) -> None:
    """Gives a layer these settings and draws it from them."""
    put(p, number, what, settings, pixels(what, settings, p.bits, p.linear))


def put(p: Picture, number: int, what: str, settings: dict[str, Any], got: tuple[np.ndarray, int, int] | None) -> None:
    """Gives a layer settings and the pixels that were drawn from them."""
    c, n = p.canvas, p.layer(number)
    note = {k: v for k, v in note_of(n).items() if k not in (*KINDS, "at", "psd")}
    c.clear(number)
    if got is not None:
        c.put(number, got[1], got[2], got[0])
    c.set(number, note=json.dumps({**note, what: settings, "at": list(p.layer(number)["at"])}))


def warped(x: np.ndarray, m: QTransform, how: str = "bicubic", size: tuple[int, int] | None = None) -> tuple[np.ndarray, int, int] | None:
    """(pixels, left, top) of samples put through `m`, from their corner to the picture. None when nothing would be left.
    size: the picture's; what falls farther outside it than it is big is let go."""
    h, w = x.shape[:2]
    if m.type() in (QTransform.TxNone, QTransform.TxTranslate) and m.dx() == round(m.dx()) and m.dy() == round(m.dy()):
        return x, round(m.dx()), round(m.dy())
    r = m.mapRect(QRectF(0, 0, w, h))
    pw, ph = size or (MOST, MOST)
    x0, y0 = math.floor(max(r.left(), -pw)), math.floor(max(r.top(), -ph))
    x1, y1 = math.ceil(min(r.right(), 2 * pw)), math.ceil(min(r.bottom(), 2 * ph))
    if not m.inverted()[1] or x1 <= x0 or y1 <= y0 or (x1 - x0) * (y1 - y0) > MOST:
        return None
    from pixport import filters
    # from the middles of its pixels to the middles of the picture's
    k = QTransform.fromTranslate(0.5, 0.5) * m * QTransform.fromTranslate(-x0 - 0.5, -y0 - 0.5)
    t = [[k.m11(), k.m21(), k.m31()], [k.m12(), k.m22(), k.m32()], [k.m13(), k.m23(), k.m33()]]
    return filters.transform(x, np.array(t, np.float64), x1 - x0, y1 - y0, how), x0, y0


# ---------------------------------------------------------------- masks

def draw_mask(p: Picture, number: int, settings: dict[str, Any]) -> None:
    """Gives a layer a mask that shows what is inside an outline: a shape's settings, which stay changeable."""
    c = p.canvas
    path = matrix_of(settings).map(shape_path(settings))
    box = _over(path)
    c.set_mask(number, 0.0)
    c.clear(number, mask=True)
    if box is not None:
        c.put(number, box[0], box[1], np.ascontiguousarray(to_type(_coverage(path, *box), p.bits)[..., None]), mask=True)
    n = p.layer(number)
    c.set(number, note=json.dumps({**{k: v for k, v in note_of(n).items() if k != "psd"}, "vector": settings, "vector_at": list(n["mask_at"])}))


def warp_mask(p: Picture, number: int, m: QTransform) -> None:
    """Puts a layer's mask through `m`, from the picture to the picture."""
    c, n = p.canvas, p.layer(number)
    if "vector" in note_of(n):
        s = settled(n)["vector"]
        draw_mask(p, number, {**s, "matrix": numbers(matrix_of(s) * m)})
        return
    box = c.bounds(number, mask=True)
    outside = n["mask_outside"]
    if box is None or outside not in (0, 1):
        return
    x = c.get(number, *box, mask=True)[..., 0].astype(np.float32) / (1 if p.bits == 32 else np.iinfo(to_type(np.zeros(1, np.float32), p.bits).dtype).max)
    y = np.zeros((*x.shape, 4), np.float32)
    y[..., 3] = np.abs(x - outside)  # how far it is from what it is outside its pixels
    got = warped(y, QTransform.fromTranslate(box[0], box[1]) * m, size=p.size)
    c.clear(number, mask=True)
    if got is not None:
        z = np.clip(got[0][..., 3], 0, 1)
        c.put(number, got[1], got[2], np.ascontiguousarray(to_type(1 - z if outside else z, p.bits)[..., None]), mask=True)


# ---------------------------------------------------------------- styles

def refresh(p: Picture) -> None:
    """Brings every style's layer up to date with the layer it belongs to. Part of the step being made."""
    todo, made, every = {}, {}, {}
    for n, _ in p.layers():
        every[n["id"]] = n
        if '"made"' in n["note"]:
            m = note_of(n)["made"]
            made[m["of"], m["as"]] = (n, m)
        elif '"style"' in n["note"]:
            todo[n["id"]] = (n, note_of(n)["style"])
    for (of, kind), (n, about) in list(made.items()):
        if kind == "source" and of in every and "filters" in note_of(every[of]):
            base = every[of]
            dx, dy = (base["at"][k] + about["at"][k] - n["at"][k] for k in (0, 1))
            if dx or dy:
                p.canvas.shift(n["id"], dx, dy)
            _beside(p, of, n["id"], above=False)
            continue
        if of not in todo or kind not in todo[of][1]:
            p.canvas.remove(n["id"])
            del made[of, kind]
    for number, (n, style) in todo.items():
        for kind in ("shadow", "glow", "outline"):
            if kind in style:
                _styled(p, n, kind, {**STYLES[kind], **style[kind]}, made.get((number, kind)))


def _styled(p: Picture, n: dict, kind: str, s: dict[str, Any], was: tuple[dict, dict] | None) -> None:
    c = p.canvas
    off = n["mask_at"] if n["mask"] and n["masked"] else [0, 0]
    source = [n["stamp"], n["mask_stamp"] if n["mask"] and n["masked"] else None, off[0] - n["at"][0], off[1] - n["at"][1]]
    if was is None or was[1]["for"] != [source, s]:
        if was is None:
            group, index = p.place(n["id"])
            old = c.add("pixels", name=f"{TITLES[kind]} of {n['name']}", group=group, index=index)
        else:
            old = was[0]["id"]
            c.clear(old)
        got = _style_pixels(p, n, kind, s)
        if got is not None:
            c.put(old, got[1], got[2], got[0])
        now = p.layer(old)
        was = now, {"of": n["id"], "as": kind, "for": [source, s], "at": [now["at"][0] - n["at"][0], now["at"][1] - n["at"][1]]}
        c.set(old, note=json.dumps({"made": was[1]}), name=f"{TITLES[kind]} of {n['name']}")
    m, about = was
    dx, dy = n["at"][0] + about["at"][0] - m["at"][0], n["at"][1] + about["at"][1] - m["at"][1]
    if dx or dy:
        c.shift(m["id"], dx, dy)
    want = {"shown": n["shown"], "clipped": n["clipped"], "opacity": n["opacity"]}
    if any(m[k] != v for k, v in want.items()):
        c.set(m["id"], **want)
    _beside(p, n["id"], m["id"], above=kind == "outline")


def _beside(p: Picture, base: int, other: int, above: bool) -> None:
    """A shadow goes right below its layer, an outline above it and whatever is clipped onto it."""
    group, i = p.place(base)
    g2, j = p.place(other)
    row = p.canvas.layers()
    if group is not None:
        row = p.layer(group)["layers"]
    if above:
        k = i + 1
        if not row[i]["clipped"]:
            while k < len(row) and (row[k]["clipped"] or row[k]["id"] == other):
                k += 1
        want = range(k - 1, k + 1) if g2 == group and j > i else ()
        if j not in want or any(not r["clipped"] and r["id"] != other for r in row[i + 1:j] if g2 == group):
            p.canvas.put_at(other, k - (1 if g2 == group and j < k else 0), group)
        return
    k = i
    while k > 0 and '"made"' in row[k - 1]["note"] and note_of(row[k - 1])["made"]["of"] == base:
        k -= 1
    if g2 != group or not k <= j < i:
        p.canvas.put_at(other, i - (1 if g2 == group and j < i else 0), group)


def _style_pixels(p: Picture, n: dict, kind: str, s: dict[str, Any]) -> tuple[np.ndarray, int, int] | None:
    from pixport import filters
    box = p.canvas.bounds(n["id"])
    if box is None:
        return None
    x = p.canvas.get(n["id"], *box)
    a = x[..., 3].astype(np.float32) / (1 if p.bits == 32 else np.iinfo(x.dtype).max)
    if n["mask"] and n["masked"]:
        m = p.canvas.get(n["id"], *box, mask=True)[..., 0]
        a *= m.astype(np.float32) / (1 if p.bits == 32 else np.iinfo(m.dtype).max)
    rows, cols = np.flatnonzero(a.any(1)), np.flatnonzero(a.any(0))
    if not len(rows):
        return None
    a = a[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    size = max(0.0, float(s["size"]))
    room = math.ceil(size * 2) + 2
    a = np.ascontiguousarray(np.pad(a, room))
    left, top = box[0] + int(cols[0]) - room, box[1] + int(rows[0]) - room
    if kind == "outline":
        where = s["where"]
        out = filters.grow(a, size if where == "outside" else size / 2) if where != "inside" else a
        into = a if where == "outside" else filters.shrink(a, size if where == "inside" else size / 2)
        share = np.clip(out - into, 0, 1)
    else:
        spread = size * float(s["spread"]) / 100
        share = filters.grow(a, spread) if spread > 0 else a
        if size > spread:
            share = filters.feather(np.ascontiguousarray(share), size - spread)
        if kind == "shadow":
            turn = math.radians(float(s["angle"]))  # where the light comes from, 90 is above
            left -= round(math.cos(turn) * float(s["distance"]))
            top += round(math.sin(turn) * float(s["distance"]))
    px = np.empty((*share.shape, 4), np.float32)
    px[..., :3] = s["colour"]
    px[..., 3] = share * float(s["opacity"]) / 100
    return to_type(px, p.bits), left, top


def relink(p: Picture, numbers_now: dict[int, int]) -> None:
    """After layers were copied or read from a file: what a style or filter made belongs to the layer with its new number."""
    for n, _ in list(p.layers()):
        if '"made"' in n["note"] and n["id"] in numbers_now.values():
            note = note_of(n)
            of = numbers_now.get(note["made"]["of"])
            if of is None:
                p.canvas.remove(n["id"])
            else:
                note["made"]["of"] = of
                p.canvas.set(n["id"], note=json.dumps(note))
