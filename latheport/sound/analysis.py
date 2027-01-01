"""Looking at sound without changing it: the mean spectrum of a stretch, and how alike its two sides are.

`spectrum` reads the stretch in half-overlapping Hann windows and averages their power, so a steady tone stands at
its level (0 dB for a full-scale sine) and noise lies flat. `Scope` draws the two sides against each other while they
play: an upright line is mono, a lying one is sides that cancel out when they are added."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from .. import theme
from ..chrome import Dialog
from . import model
from .spectral import Reader, _in_order

SIZE = 1 << 14  # frames a window: 2.9 Hz apart at 48 kHz
EACH = 16  # windows a thread takes at a time
FLOOR_DB, TOP_DB = -120.0, 0.0
LOW_HZ = 20.0
NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def spectrum(tl: model.Timeline, a: int, b: int, progress: Callable[[float], None] | None = None) -> np.ndarray:
    """(SIZE / 2 + 1, channels) dB of a full-scale sine for frames a..b, every rate / SIZE Hz from 0 on."""
    size = min(SIZE, b - a)  # a shorter stretch gets a shorter window, filled up with silence
    win = np.zeros(SIZE)
    win[:size] = np.hanning(size + 1)[:-1] if size > 1 else 1
    starts = [*range(a, b - size, SIZE // 2), b - size]  # the last one ends where the stretch does
    count = len(starts)
    reader = Reader(tl)

    def work(k: int) -> np.ndarray:
        x = np.stack([reader.window(at, SIZE) for at in starts[k * EACH:(k + 1) * EACH]]).astype(np.float64)
        s = np.fft.rfft(x * win[None, :, None], axis=1)
        return (s.real ** 2 + s.imag ** 2).sum(axis=0)
    total = np.zeros((SIZE // 2 + 1, tl.channels))
    parts = -(-count // EACH)
    for k, p in enumerate(_in_order(work, parts)):
        total += p
        if progress:
            progress((k + 1) / parts)
    return 10 * np.log10(np.maximum(total / count * (2 / win.sum()) ** 2, 10 ** (FLOOR_DB / 10 - 2)))


def peak_hz(db: np.ndarray, rate: int, near: float | None = None) -> tuple[float, float]:
    """(Hz, dB) of the highest point of one channel's spectrum, between the bins; `near`: within a third of an octave
    of it."""
    k = np.arange(len(db))
    ok = (k > 0) & (k < len(db) - 1)
    if near is not None:
        ok &= (k * rate / SIZE >= near * 2 ** (-1 / 6)) & (k * rate / SIZE <= near * 2 ** (1 / 6))
    if not ok.any():
        ok[min(max(round((near or 0) * SIZE / rate), 1), len(db) - 2)] = True
    i = int(np.where(ok, db, -np.inf).argmax())
    l, m, r = db[i - 1], db[i], db[i + 1]
    bend = l - 2 * m + r
    off = 0.5 * (l - r) / bend if bend < 0 else 0.0
    return (i + off) * rate / SIZE, float(m - 0.25 * (l - r) * off)


def note(hz: float) -> str:
    """The nearest note and how far off it is, in hundredths of a semitone: 'A4 +3'."""
    n = 69 + 12 * math.log2(hz / 440)
    k = round(n)
    return f"{NOTES[k % 12]}{k // 12 - 1} {round((n - k) * 100):+d}"


def alike(x: np.ndarray) -> float | None:
    """1 when the two sides are the same, 0 when they have nothing in common, -1 when one is the other upside down.
    None for silence, or when a side is silent."""
    x = x.astype(np.float64)
    power = (x * x).sum(axis=0)
    return float((x[:, 0] * x[:, 1]).sum() / math.sqrt(power[0] * power[1])) if power.min() > 1e-12 else None


class Scope(QWidget):
    """The last moments of two sides against each other."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(112)
        self.setToolTip("The two sides against each other: upright is the same on both, lying flat cancels out in mono")
        self.recent: deque[np.ndarray] = deque()
        self.value: float | None = None

    def clear(self):
        self.recent.clear()
        self.value = None
        self.update()

    def show_sound(self, chunks: list[np.ndarray], rate: int):
        self.recent.extend(np.asarray(c)[:, :2] for c in chunks if len(c))
        while len(self.recent) > 1 and sum(map(len, self.recent)) - len(self.recent[0]) > rate * 0.3:
            self.recent.popleft()
        self.value = alike(np.concatenate(self.recent)) if self.recent else None
        self.update()

    def paintEvent(self, e):
        t = theme.THEME
        p = QPainter(self)
        side = min(self.width(), self.height())
        x0, mid, half = (self.width() - side) / 2, side / 2, side / 2 - 2
        p.fillRect(self.rect(), QColor(t["bg"]))
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(t["border"]), 1))
        for dx in (-1, 1):  # only the left, only the right
            p.drawLine(QPointF(x0 + mid - dx * half * 0.7, mid - half * 0.7), QPointF(x0 + mid + dx * half * 0.7, mid + half * 0.7))
        p.setRenderHint(QPainter.Antialiasing, False)
        if self.recent:
            x = np.concatenate(self.recent)[-3000:].astype(np.float64)
            x /= max(np.abs(x).max(), 0.02)  # its shape is what counts: quiet sound is drawn as large
            across, up = (x[:, 1] - x[:, 0]) / 2, (x[:, 0] + x[:, 1]) / 2
            keep = (across != 0) | (up != 0)
            p.setPen(QPen(QColor(t["accent"]), 1))
            p.drawPoints(QPolygonF([QPointF(a, b) for a, b in zip((x0 + mid + across[keep] * half).tolist(),
                                                                  (mid - up[keep] * half).tolist(), strict=True)]))
        p.setPen(QColor(t["muted"]))
        f = p.font()
        f.setPointSizeF(7.5)
        p.setFont(f)
        p.drawText(self.rect().adjusted(4, 2, -4, -2), Qt.AlignLeft | Qt.AlignBottom,
                   "-" if self.value is None else f"{self.value:+.2f}")


class Curves(QWidget):
    """Spectra over 20 Hz to half the rate, a line a channel; the pointer reads the highest point near it."""

    def __init__(self, say: Callable[[str], None]):
        super().__init__()
        self.setMinimumSize(560, 280)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.db, self.rate, self.say = np.zeros((0, 1)), 48000, say
        self.at: float | None = None  # Hz under the pointer's nearest top

    def show_spectrum(self, db: np.ndarray, rate: int):
        self.db, self.rate, self.at = db, rate, None
        hz, top = peak_hz(db.max(axis=1), rate)
        self.say(f"Highest: {self._said(hz, top)}" if top > FLOOR_DB else "Silence")
        self.update()

    @staticmethod
    def _said(hz: float, db: float) -> str:
        return f"{hz:.1f} Hz ({note(hz)}), {db:.1f} dB" if hz > 8 else f"{hz:.1f} Hz, {db:.1f} dB"

    def x_of(self, hz: float) -> float:
        return math.log(max(hz, 1e-3) / LOW_HZ) / math.log(self.rate / 2 / LOW_HZ) * self.width()

    def hz_at(self, x: float) -> float:
        return LOW_HZ * (self.rate / 2 / LOW_HZ) ** (x / max(self.width(), 1))

    def y_of(self, db: float) -> float:
        return (TOP_DB - db) / (TOP_DB - FLOOR_DB) * self.height()

    def mouseMoveEvent(self, e):
        if len(self.db):
            self.at, top = peak_hz(self.db.max(axis=1), self.rate, self.hz_at(e.position().x()))
            self.say(self._said(self.at, top))
            self.update()

    def columns(self) -> np.ndarray:
        """(width, channels): the highest bin under each column, or between the bins where they are wider."""
        w = self.width()
        edge = self.hz_at(np.arange(w + 1) - 0.5) * SIZE / self.rate
        out = np.empty((w, self.db.shape[1]))
        k = np.arange(len(self.db))
        lo, hi = np.ceil(edge[:-1]).astype(int), np.ceil(edge[1:]).astype(int)
        for c in range(self.db.shape[1]):
            out[:, c] = np.interp(self.hz_at(np.arange(w)) * SIZE / self.rate, k, self.db[:, c])
            for x in np.flatnonzero((hi > lo) & (lo < len(k))):
                out[x, c] = max(out[x, c], self.db[lo[x]:hi[x], c].max())
        return out

    def paintEvent(self, e):
        t = theme.THEME
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(t["bg"]))
        f = p.font()
        f.setPointSizeF(7.5)
        p.setFont(f)
        for db in range(-20, int(FLOOR_DB), -20):
            y = round(self.y_of(db))
            p.setPen(QPen(QColor(t["border"]), 1))
            p.drawLine(0, y, w, y)
            p.setPen(QColor(t["muted"]))
            p.drawText(QPointF(4, y - 2), f"{db} dB")
        for hz in (50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            if hz < self.rate / 2 * 0.95:
                x = round(self.x_of(hz))
                p.setPen(QPen(QColor(t["border"]), 1))
                p.drawLine(x, 0, x, h)
                p.setPen(QColor(t["muted"]))
                p.drawText(QPointF(x + 3, h - 4), f"{hz // 1000}k" if hz >= 1000 else str(hz))
        if not len(self.db):
            return
        p.setRenderHint(QPainter.Antialiasing)
        shown = self.columns()
        for c in reversed(range(shown.shape[1])):
            path = QPainterPath()
            for x, v in enumerate(shown[:, c].tolist()):
                at = QPointF(x, self.y_of(v))
                path.moveTo(at) if x == 0 else path.lineTo(at)
            p.setPen(QPen(QColor(t["accent"] if c == 0 else t["text"]), 1.3))
            p.drawPath(path)
        if self.at is not None:
            p.setPen(QPen(QColor(t["muted"]), 1, Qt.DashLine))
            p.drawLine(QPointF(self.x_of(self.at), 0), QPointF(self.x_of(self.at), h))


class SpectrumWindow(Dialog):
    """The mean spectrum of what was selected, beside the editor (it stays open and is filled again when asked)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent, "Frequencies", theme.THEME, resizable=True)
        col = QVBoxLayout(self.body)
        col.setContentsMargins(16, 6, 16, 12)
        self.said = QLabel("")
        self.curves = Curves(self.said.setText)
        col.addWidget(self.curves, 1)
        row = QHBoxLayout()
        row.addWidget(self.said, 1)
        self.about = QLabel("")
        row.addWidget(self.about)
        col.addLayout(row)
        self.resize(720, 420)

    def show_spectrum(self, db: np.ndarray, rate: int, about: str):
        self.curves.show_spectrum(db, rate)
        self.about.setText(about + (" · left coloured, right plain" if db.shape[1] == 2 else ""))
