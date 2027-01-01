"""Titles: text and shapes as a picture with a see-through ground.

A title is a list of items, each {"text": {...}} or {"shape": {...}} with the photo editor's settings for them (drawn.TEXT,
drawn.SHAPE), and on either "outline" (its width) with "outline_colour", and "shadow" (how far it falls, down to the right)
with "shadow_soft". Places and sizes are in a frame 1080 high whose middle is (0, 0), so a title fits any sequence; a text's
"align" (left, middle, right) says which part of
its first line's foot is at its place."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from ..photo import drawn

HIGH = 1080.0
LOOKS: dict[str, list[dict[str, Any]]] = {
    "Title": [{"text": {"text": "Title", "size": 130.0, "bold": True, "align": "middle", "colour": [1.0, 1.0, 1.0], "at": [0.0, 45.0]}, "shadow": 6.0, "shadow_soft": 12.0}],
    "Lower third": [
        {"shape": {"kind": "rectangle", "box": [-840.0, 290.0, 60.0, 440.0], "fill": [0.08, 0.1, 0.14]}, "opacity": 0.8},
        {"shape": {"kind": "rectangle", "box": [-840.0, 290.0, -828.0, 440.0], "fill": [0.16, 0.55, 0.95]}},
        {"text": {"text": "Name", "size": 58.0, "bold": True, "align": "left", "colour": [1.0, 1.0, 1.0], "at": [-800.0, 360.0]}},
        {"text": {"text": "What they do", "size": 36.0, "align": "left", "colour": [0.82, 0.86, 0.92], "at": [-800.0, 415.0]}}],
    "Caption": [{"text": {"text": "Caption", "size": 54.0, "align": "middle", "colour": [1.0, 1.0, 1.0], "at": [0.0, 440.0]},
                 "outline": 5.0, "outline_colour": [0.0, 0.0, 0.0]}],
}


def to_note(items: list[dict[str, Any]]) -> str:
    return json.dumps(items, separators=(",", ":"), sort_keys=True)


def from_note(text: str) -> list[dict[str, Any]]:
    """The items of a title; what isn't one is left out."""
    try:
        got = json.loads(text)
    except ValueError:
        return []
    return [i for i in got if isinstance(i, dict) and ("text" in i or "shape" in i)] if isinstance(got, list) else []


def path_of(item: dict[str, Any]) -> QPainterPath:
    if "shape" in item:
        return drawn.shape_path(item["shape"])
    return drawn.text_path(item["text"])


def _colour(c: Any, opacity: float = 1.0) -> QColor:
    return QColor.fromRgbF(*(min(max(float(v), 0.0), 1.0) for v in c[:3]), min(max(opacity, 0.0), 1.0))


def soften(a: np.ndarray, by: float) -> np.ndarray:
    """A picture blurred by three means in a row, which is as good as a Gauss blur of that size."""
    n = max(round(by * 0.94) | 1, 1)
    if n < 2:
        return a
    out = a.astype(np.float32)
    for axis in (0, 1):
        for _ in range(3):
            pad = [(n // 2 + 1, n // 2) if i == axis else (0, 0) for i in range(out.ndim)]
            s = np.cumsum(np.pad(out, pad), axis=axis, dtype=np.float64)
            hi, lo = [slice(None)] * out.ndim, [slice(None)] * out.ndim
            hi[axis], lo[axis] = slice(n, None), slice(None, -n)
            out = ((s[tuple(hi)] - s[tuple(lo)]) / n).astype(np.float32)
    return out


def _image(w: int, h: int) -> QImage:
    im = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    im.fill(Qt.transparent)
    return im


def _pixels(im: QImage) -> np.ndarray:
    return np.frombuffer(im.constBits(), np.uint8).reshape(im.height(), im.bytesPerLine() // 4, 4)[:, :im.width()]


def picture(note: str, width: int, height: int) -> np.ndarray:
    """The title at this size: height x width x 4, uint8, blue first, colours multiplied by the alpha."""
    k = height / HIGH
    place = QTransform().translate(width / 2.0, height / 2.0).scale(k, k)
    im = _image(width, height)
    for item in from_note(note):
        path = place.map(path_of(item))
        s = item.get("shape", item.get("text", {}))
        opacity = float(item.get("opacity", 1.0))
        outline = float(item.get("outline", 0.0)) * k
        fill = s.get("fill") if "shape" in item else s.get("colour", drawn.TEXT["colour"])
        far = float(item.get("shadow", 0.0)) * k
        if far > 0:
            shade = _image(width, height)
            q = QPainter(shade)
            q.setRenderHint(QPainter.Antialiasing)
            q.fillPath(path.translated(QPointF(far * 0.7, far * 0.7)), _colour((0.0, 0.0, 0.0), 0.75 * opacity))
            q.end()
            soft = soften(_pixels(shade)[..., 3], float(item.get("shadow_soft", 0.0)) * k)
            a = np.zeros((height, width, 4), np.uint8)
            a[..., 3] = np.clip(soft + 0.5, 0, 255)
            shade = QImage(a.data, width, height, width * 4, QImage.Format_ARGB32_Premultiplied).copy()
            q = QPainter(im)
            q.drawImage(0, 0, shade)
            q.end()
        q = QPainter(im)
        q.setRenderHint(QPainter.Antialiasing)
        if outline > 0:
            q.strokePath(path, QPen(_colour(item.get("outline_colour", (0.0, 0.0, 0.0)), opacity), outline * 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        line = float(s.get("line", 0.0)) * k if "shape" in item else 0.0
        if fill is not None and s.get("kind") != "line":
            q.fillPath(path, _colour(fill, opacity))
        if line > 0:
            q.strokePath(path, QPen(_colour(s.get("line_colour", (0.0, 0.0, 0.0)), opacity), line))
        q.end()
    return _pixels(im).copy()
