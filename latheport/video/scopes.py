"""The video editor's scopes: waveform, RGB parade, vectorscope and histogram of the picture on the stage.

Each takes a picture as the stage reads it back (height x width x 4, uint8, blue first, full range, BT.709 colours) and gives
a picture of the size asked for, BGRA, bright traces on a dark ground. The graticule (lines, labels, targets) is drawn on top
by `ScopesPanel`, so the same traces serve both themes. The `*_counts` functions give the numbers the pictures are made of.

Luma is BT.709's, taken from the coded values: 0 is black and 255 is 100 %. The vectorscope has Cb to the right and Cr up,
both over their whole range, so a primary at 100 % sits on the edge of the square."""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QComboBox, QFrame, QSizePolicy, QVBoxLayout, QWidget

from .. import resets, theme

KR, KB = 0.2126, 0.0722
KG = 1.0 - KR - KB
GROUND = (16, 18, 22)  # RGB: the scopes are dark in both themes, like every scope
TRACE = (225, 235, 225)
CHANNELS = ((255, 72, 72), (72, 255, 96), (90, 130, 255))  # red, green, blue
ROWS_MOST, COLS_MOST = 300, 640  # bigger pictures are read every few rows and columns
SKIN = 123.0  # degrees from the Cb axis towards Cr: the line skin tones fall near
# the colours of the six targets, as 75 % bars: (name, R, G, B)
TARGETS = (("R", 1, 0, 0), ("Y", 1, 1, 0), ("G", 0, 1, 0), ("C", 0, 1, 1), ("B", 0, 0, 1), ("M", 1, 0, 1))
AMPLITUDE = 0.75


def _rgb(bgra: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Red, green and blue of a picture, read every few rows if it is tall."""
    if bgra.ndim != 3 or bgra.shape[2] != 4 or bgra.dtype != np.uint8:
        raise ValueError("a picture is height x width x 4, uint8")
    a = bgra[::max(1, bgra.shape[0] // ROWS_MOST), ::max(1, bgra.shape[1] // COLS_MOST)]
    return a[..., 2], a[..., 1], a[..., 0]


_LUMA = tuple(np.rint(np.arange(256) * k * 256).astype(np.uint16) for k in (KR, KG, KB))


def luma(r: np.ndarray, g: np.ndarray, b: np.ndarray) -> np.ndarray:
    """BT.709 luma of full range codes, rounded: 0 to 255."""
    return ((_LUMA[0][r] + _LUMA[1][g] + _LUMA[2][b] + 128) >> 8).astype(np.uint8)


@lru_cache(maxsize=16)
def _rows(h: int, w: int) -> np.ndarray:
    """Where a level of 0 to 255 starts in a picture `w` wide: its row (255 at the top) times the width."""
    return (((h - 1) - (np.arange(256) * (h - 1) + 127) // 255) * w).astype(np.int32)


@lru_cache(maxsize=8)
def _colours(colour: tuple[int, int, int]) -> np.ndarray:
    """The pixel (blue, green, red, alpha as one number) for each strength of a colour over the ground."""
    k = np.arange(256)[:, None] / 255
    rgb = np.minimum(np.array(GROUND) + k * np.array(colour), 255).round().astype(np.uint32)
    return rgb[:, 2] | rgb[:, 1] << 8 | rgb[:, 0] << 16 | np.uint32(255) << 24


def _paint(strength: np.ndarray, colour: tuple[int, int, int]) -> np.ndarray:
    """A BGRA picture of the colour at the strengths (0 to 255) over the ground."""
    return np.ascontiguousarray(_colours(colour)[strength]).view(np.uint8).reshape(*strength.shape, 4)


def _ground(w: int, h: int) -> np.ndarray:
    return _paint(np.zeros((h, w), np.uint8), TRACE)


def _trace(v: np.ndarray, w: int, h: int) -> tuple[np.ndarray, int]:
    """Counts of the levels `v` (rows x columns) at each of `w` columns of the output and `h` rows, and how many values land
    in a column at most (the same for each)."""
    rows, cols = v.shape
    if w <= 0:
        return np.zeros((h, 0), np.int64), 1
    if cols >= w:
        x = (np.arange(cols) * w) // cols
    else:
        x = np.arange(w)
        v = v[:, (x * cols) // w]
    idx = _rows(h, w)[v] + x.astype(np.int32)
    n = rows * max(1, cols // w)
    return np.bincount(idx.ravel(), minlength=w * h).reshape(h, w), n


def _glow(counts: np.ndarray, n: int) -> np.ndarray:
    """0 to 255 for how many values are in a cell: a column all at one level is full, a few values still show."""
    q = np.minimum((counts.astype(np.int32) * (255 * 16 * 256 // max(n, 1))) >> 8, 255)
    return _GLOW[q]


_GLOW = np.rint(255 * (np.arange(256) / 255) ** 0.55).astype(np.uint8)
_GLOW[1:] = np.maximum(_GLOW[1:], 40)


# ---- waveform

def waveform_counts(bgra: np.ndarray, w: int, h: int) -> np.ndarray:
    """How many pixels of each column of the picture have each luma, `h` rows by `w` columns, the brightest at the top."""
    return _trace(luma(*_rgb(bgra)), w, h)[0]


def waveform(bgra: np.ndarray, w: int, h: int) -> np.ndarray:
    v = luma(*_rgb(bgra))
    c, n = _trace(v, w, h)
    return _paint(_glow(c, n), TRACE)


# ---- RGB parade

def parade_counts(bgra: np.ndarray, w: int, h: int) -> list[np.ndarray]:
    """The same for red, green and blue, each in a third of the width."""
    third = _thirds(w)
    return [_trace(ch, third[i], h)[0] for i, ch in enumerate(_rgb(bgra))]


def _thirds(w: int) -> list[int]:
    return [w // 3 + (1 if i < w % 3 else 0) for i in range(3)]


def parade(bgra: np.ndarray, w: int, h: int) -> np.ndarray:
    parts = []
    for i, ch in enumerate(_rgb(bgra)):
        c, n = _trace(ch, _thirds(w)[i], h)
        parts.append(_paint(_glow(c, n), CHANNELS[i]))
    return np.concatenate(parts, axis=1)


# ---- vectorscope

@lru_cache(maxsize=8)
def _chroma_tables(side: int) -> tuple[np.ndarray, ...]:
    """Per code of red, green and blue: its share of Cb and of Cr in sixteenths of a cell, plus the half cell."""
    k = (side - 1) * 16 / 255
    codes = np.arange(256, dtype=np.float64)
    cb = ((-KR / 1.8556 * codes) * k, (-KG / 1.8556 * codes) * k, ((1 - KB) / 1.8556 * codes) * k)
    cr = (((1 - KR) / 1.5748 * codes) * k, (-KG / 1.5748 * codes) * k, (-KB / 1.5748 * codes) * k)
    mid = (side - 1) * 8 + 8
    return tuple(np.rint(t).astype(np.int32) for t in (*cb, *cr)) + (np.int32(mid),)  # type: ignore[return-value]


def vector_counts(bgra: np.ndarray, side: int) -> np.ndarray:
    """How many pixels fall in each cell of a `side` x `side` plane of Cb (to the right) and Cr (up)."""
    r, g, b = _rgb(bgra)
    t = _chroma_tables(side)
    mid = t[6]
    cb = (t[0][r] + t[1][g] + t[2][b] + mid) >> 4
    cr = (t[3][r] + t[4][g] + t[5][b] + mid) >> 4
    np.clip(cb, 0, side - 1, out=cb)
    np.clip(cr, 0, side - 1, out=cr)
    idx = (side - 1 - cr) * np.int32(side) + cb
    return np.bincount(idx.ravel(), minlength=side * side).reshape(side, side)


def vector_box(w: int, h: int) -> tuple[int, int, int]:
    """Where the square plane lies in a picture of w x h: its left, top and side."""
    side = max(1, min(w, h))
    return (w - side) // 2, (h - side) // 2, side


def vectorscope(bgra: np.ndarray, w: int, h: int) -> np.ndarray:
    x, y, side = vector_box(w, h)
    c = vector_counts(bgra, side)
    n = max(1, int(c.sum()))
    cap = max(8, n // 400)
    k = np.arange(cap + 1)
    lut = np.where(k > 0, 90 + 165 * np.log1p(k) / math.log1p(cap), 0).astype(np.uint8)
    out = _ground(w, h)
    out[y:y + side, x:x + side] = _paint(lut[np.minimum(c, cap)], TRACE)
    return out


def target_at(name: str, side: int, amplitude: float = AMPLITUDE) -> tuple[float, float]:
    """Where a colour bar of the target's colour falls in a plane of `side` pixels: (x to the right, y down)."""
    r, g, b = next((r, g, b) for n, r, g, b in TARGETS if n == name)
    r, g, b = r * amplitude, g * amplitude, b * amplitude
    y = KR * r + KG * g + KB * b
    cb, cr = (b - y) / 1.8556, (r - y) / 1.5748
    return (cb + 0.5) * (side - 1), (0.5 - cr) * (side - 1)


# ---- histogram

def histogram_counts(bgra: np.ndarray) -> np.ndarray:
    """How many pixels have each code of red, green, blue and luma: 4 x 256."""
    r, g, b = _rgb(bgra)
    return np.stack([np.bincount(c.ravel(), minlength=256) for c in (r, g, b, luma(r, g, b))])


def histogram(bgra: np.ndarray, w: int, h: int) -> np.ndarray:
    c = histogram_counts(bgra)[:3].astype(np.float64)
    inner = c[:, 1:255].max() if c.size else 0.0
    if inner <= 0:
        return _ground(w, h)
    x = (np.arange(w) * 256) // w
    tall = np.minimum(np.sqrt(c[:, x] / inner), 1.0) * h  # a clipped end is no taller than the picture
    rows = np.arange(h)[:, None]
    code = np.zeros((h, w), np.uint8)
    for i in range(3):
        code |= (rows >= h - np.ceil(tall[i])[None, :]).astype(np.uint8) << i
    return _MIXES[code].view(np.uint8).reshape(h, w, 4)


def _mixes() -> np.ndarray:
    """The pixel for each combination of red, green and blue being filled in at a place of the histogram."""
    out = np.empty(8, np.uint32)
    for m in range(8):
        rgb = np.array(GROUND) + sum((np.array(CHANNELS[i]) * 130 // 255 for i in range(3) if m >> i & 1), np.zeros(3, int))
        rgb = np.minimum(rgb, 255)
        out[m] = int(rgb[2]) | int(rgb[1]) << 8 | int(rgb[0]) << 16 | 255 << 24
    return out


_MIXES = _mixes()

SCOPES: dict[str, Callable[[np.ndarray, int, int], np.ndarray]] = {
    "Waveform": waveform, "RGB parade": parade, "Vectorscope": vectorscope, "Histogram": histogram,
}


# ---- the panel

def _colour(c: tuple[int, int, int], alpha: int = 255) -> QColor:
    return QColor(c[0], c[1], c[2], alpha)


class _Plot(QWidget):
    """The traces of one scope and its graticule."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(160, 110)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.kind = "Waveform"
        self.bgra: np.ndarray | None = None
        self._made: tuple[QImage, np.ndarray, str, tuple[int, int]] | None = None

    def set_picture(self, bgra: np.ndarray | None) -> None:
        self.bgra = bgra
        self._made = None
        self.update()

    def set_kind(self, kind: str) -> None:
        self.kind = kind
        self._made = None
        self.update()

    def _image(self, w: int, h: int) -> QImage:
        if self._made is None or self._made[2:] != (self.kind, (w, h)):
            a = np.ascontiguousarray(SCOPES[self.kind](self.bgra, w, h)) if self.bgra is not None else _ground(w, h)
            self._made = (QImage(a.data, w, h, w * 4, QImage.Format_ARGB32), a, self.kind, (w, h))  # a stays: the image points at it
        return self._made[0]

    def paintEvent(self, e) -> None:
        t = theme.THEME
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.fillRect(0, 0, w, h, QColor(t["surface"]))
        left, top, right, bottom = 28, 6, 6, 6
        box = QRectF(left, top, max(1, w - left - right), max(1, h - top - bottom))
        iw, ih = int(box.width()), int(box.height())
        p.drawImage(int(box.left()), int(box.top()), self._image(iw, ih))
        f = p.font()
        f.setPointSizeF(7.5)
        p.setFont(f)
        line = QPen(_colour((255, 255, 255), 46))
        text = _colour((170, 178, 190))
        if self.kind in ("Waveform", "RGB parade"):
            self._levels(p, box, line, text)
            if self.kind == "RGB parade":
                at = 0
                p.setPen(line)
                for k in _thirds(iw)[:2]:
                    at += k
                    p.drawLine(QPointF(box.left() + at, box.top()), QPointF(box.left() + at, box.bottom()))
        elif self.kind == "Histogram":
            self._ticks(p, box, line, text)
        else:
            self._vector(p, box, line, text)
        p.setPen(QPen(QColor(t["border"]), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(box.adjusted(-0.5, -0.5, 0.5, 0.5))
        p.end()

    def _levels(self, p: QPainter, box: QRectF, line: QPen, text: QColor) -> None:
        """Lines at every quarter, labelled 0 and 100 %."""
        for k, label in enumerate(("100", "75", "50", "25", "0")):
            y = box.top() + (box.height() - 1) * k / 4
            p.setPen(line)
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
            if label in ("100", "50", "0"):
                p.setPen(text)
                p.drawText(QRectF(0, y - 7, box.left() - 4, 14), Qt.AlignRight | Qt.AlignVCenter, label)

    def _ticks(self, p: QPainter, box: QRectF, line: QPen, text: QColor) -> None:
        for k, label in enumerate(("0", "25", "50", "75", "100")):
            x = box.left() + (box.width() - 1) * k / 4
            p.setPen(line)
            p.drawLine(QPointF(x, box.top()), QPointF(x, box.bottom()))
            if label in ("0", "100"):
                p.setPen(text)
                p.drawText(QRectF(x - 14, box.bottom() - 14, 28, 13), Qt.AlignCenter, label)

    def _vector(self, p: QPainter, box: QRectF, line: QPen, _text: QColor) -> None:
        x, y, side = vector_box(int(box.width()), int(box.height()))
        ox, oy = box.left() + x, box.top() + y
        c = QPointF(ox + (side - 1) / 2, oy + (side - 1) / 2)
        p.setPen(line)
        p.setRenderHint(QPainter.Antialiasing)
        p.drawLine(QPointF(ox, c.y()), QPointF(ox + side - 1, c.y()))
        p.drawLine(QPointF(c.x(), oy), QPointF(c.x(), oy + side - 1))
        radius = (side - 1) / 2
        for k in (0.75, 0.5):
            p.drawEllipse(c, radius * k, radius * k)
        a = math.radians(SKIN)
        p.setPen(QPen(_colour((255, 190, 120), 130), 1, Qt.DashLine))
        p.drawLine(c, QPointF(c.x() + radius * math.cos(a), c.y() - radius * math.sin(a)))
        shades = {"R": CHANNELS[0], "G": CHANNELS[1], "B": CHANNELS[2], "C": (90, 220, 230), "M": (230, 100, 230), "Y": (240, 230, 90)}
        size = max(7.0, side / 18)
        for name, *_ in TARGETS:
            tx, ty = target_at(name, side)
            at = QPointF(ox + tx, oy + ty)
            p.setPen(QPen(_colour(shades[name], 230), 1))
            p.drawRect(QRectF(at.x() - size / 2, at.y() - size / 2, size, size))
            p.setPen(_colour(shades[name]))
            p.drawText(QRectF(at.x() - 10, at.y() - size / 2 - 13, 20, 12), Qt.AlignCenter, name)


class ScopesPanel(QFrame):
    """The scopes of the picture on show, one at a time."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("scopes")
        col = QVBoxLayout(self)
        col.setContentsMargins(8, 6, 8, 8)
        col.setSpacing(6)
        self.choice = QComboBox()
        self.choice.addItems(list(SCOPES))
        self.choice.setToolTip("Which scope to show")
        self.choice.currentTextChanged.connect(self._chosen)
        resets.on(self.choice, 0)
        col.addWidget(self.choice)
        self.plot = _Plot()
        col.addWidget(self.plot, 1)

    def _chosen(self, name: str) -> None:
        self.plot.set_kind(name)

    def set_picture(self, bgra: np.ndarray | None) -> None:
        """Shows the scope of this picture (a copy is kept, so the caller's buffer can be drawn into again)."""
        self.plot.set_picture(None if bgra is None else np.array(bgra, np.uint8, copy=True, order="C"))

    def style_for(self, t: dict) -> str:
        return (f" QFrame#scopes {{ background: {t['surface']}; border-left: 1px solid {t['border']}; }}"
                f" QFrame#scopes QComboBox {{ font-size: 8.5pt; min-height: 24px; }}")
