"""The sound editor's level column: while it plays, each channel's level with its recent peak, and the loudness as it
is heard (400 ms and 3 s); on request, the readings of the whole sound or the selection (latheport/sound/meters.py),
with the effects rack in when it is on. Readings belong to the sound they were taken of: an edit, another rack or
another selection clears them."""

from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from . import meters
from .analysis import Scope

FLOOR_DB = -60.0
FALL_DB = 20.0  # a second: how fast a bar falls back, so a short peak can be seen
HOLD_S = 1.5  # how long the peak line stays
NONE = "-"  # a reading that can't be given
LIVE = (("momentary", "Now (0.4 s)", "LUFS"), ("short_term", "Last 3 s", "LUFS"), ("true_peak_max", "True peak", "dBTP"))
READINGS = (("integrated", "Loudness", "LUFS"), ("range_lu", "Range", "LU"), ("momentary_max", "Loudest 0.4 s", "LUFS"),
            ("short_term_max", "Loudest 3 s", "LUFS"), ("true_peak", "True peak", "dBTP"))


def said(v: float | None, unit: str) -> str:
    return NONE if v is None else f"{v:.1f} {unit}"


class Bars(QWidget):
    """One bar a channel from FLOOR_DB to 0 dB, with a line at its recent peak, red from the first full-scale sample."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(90, 60)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.level: list[float] = []
        self.peak: list[float] = []
        self.age: list[float] = []
        self.over: list[bool] = []
        self.clear(2)

    def clear(self, channels: int):
        self.level, self.peak = [-math.inf] * channels, [-math.inf] * channels
        self.age, self.over = [0.0] * channels, [False] * channels
        self.update()

    def show_peaks(self, peaks: tuple[float, ...], seconds: float):
        """`peaks` is each channel's largest sample in dBFS over the last `seconds`."""
        for c, v in enumerate(peaks):
            self.level[c] = max(v, self.level[c] - FALL_DB * seconds)
            self.age[c] += seconds
            if v >= self.peak[c] or self.age[c] > HOLD_S:
                self.peak[c], self.age[c] = v, 0.0
            self.over[c] = self.over[c] or v >= -1e-3
        self.update()

    def paintEvent(self, e):
        t = theme.THEME
        p = QPainter(self)
        f = p.font()
        f.setPointSizeF(7.5)
        p.setFont(f)
        pad, scale, h = 6, 26, self.height() - 12
        n = len(self.level)
        each = max(2.0, (self.width() - scale - 2) / max(n, 1))

        def y(db: float) -> float:
            return pad + min(max(db / FLOOR_DB, 0.0), 1.0) * h

        for c in range(n):
            x = scale + c * each
            p.fillRect(QRectF(x, pad, each - 2, h), QColor(t["bg"]))
            if self.level[c] > FLOOR_DB:
                p.fillRect(QRectF(x, y(self.level[c]), each - 2, pad + h - y(self.level[c])), QColor(t["accent"]))
            if self.peak[c] > FLOOR_DB:
                p.setPen(QPen(QColor(t["error"] if self.over[c] else t["text"]), 2))
                p.drawLine(round(x), round(y(self.peak[c])), round(x + each - 3), round(y(self.peak[c])))
        p.setPen(QColor(t["muted"]))
        step = 12 if h >= 110 else 24
        for db in range(0, int(FLOOR_DB) - 1, -step):
            p.drawText(QRectF(0, y(db) - 7, scale - 5, 14), Qt.AlignRight | Qt.AlignVCenter, str(db))


class LevelsPanel(QFrame):
    measure = Signal()  # the button

    def __init__(self):
        super().__init__()
        self.setObjectName("levels")
        self.setFixedWidth(190)
        self.live: meters.Live | None = None
        self._two = True
        self._of: tuple | None = None  # what the readings were taken of: (clips, selection, rack)
        col = QVBoxLayout(self)
        col.setContentsMargins(10, 6, 10, 8)
        col.setSpacing(4)
        self.bars = Bars()
        col.addWidget(self.bars, 1)
        self.scope = Scope()
        col.addWidget(self.scope)
        self.values: dict[str, QLabel] = {}
        col.addLayout(self._rows(LIVE, "live "))
        self.about = QLabel("")
        self.about.setObjectName("about")
        self.about.setWordWrap(True)
        col.addWidget(self.about)
        col.addLayout(self._rows(READINGS, ""))
        self.measure_button = QPushButton("Measure")
        self.measure_button.setObjectName("apply")
        self.measure_button.setToolTip("Read the loudness of the selection, or of all of it")
        self.measure_button.clicked.connect(self.measure)
        col.addWidget(self.measure_button)
        self.clear_readings()

    def _rows(self, rows, prefix: str) -> QGridLayout:
        g = QGridLayout()
        g.setHorizontalSpacing(6)
        g.setVerticalSpacing(1)
        for k, (name, text, _) in enumerate(rows):
            g.addWidget(QLabel(text), k, 0)
            v = self.values[prefix + name] = QLabel(NONE)
            v.setObjectName("reading")
            v.setAlignment(Qt.AlignRight)
            g.addWidget(v, k, 1)
        return g

    def _fit_scope(self):
        """Two sides are drawn against each other where there is room for that beside the bars."""
        self.scope.setVisible(self._two and self.height() >= 440)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_scope()

    # ---- while it plays

    def start(self, rate: int, channels: int):
        self.live = meters.Live(rate, channels)
        self.bars.clear(channels)
        self.scope.clear()
        self._two = channels == 2
        self._fit_scope()

    def hear(self, chunks: list):
        """Takes the sound just played."""
        if self.live is None or not chunks:
            return
        tops, n = None, 0
        for x in chunks:
            self.live.push(x)
            n += len(x)
            tops = self.live.peaks if tops is None else tuple(map(max, tops, self.live.peaks))
        self.bars.show_peaks(tops, n / self.live.rate)
        if self._two:
            self.scope.show_sound(chunks, self.live.rate)
        for name, _, unit in LIVE:
            self.values["live " + name].setText(said(getattr(self.live, name), unit))

    # ---- on request

    def show_readings(self, r: meters.Readings, about: str, of: tuple):
        self._of = of
        self.about.setText(about)
        for name, _, unit in READINGS:
            self.values[name].setText(said(getattr(r, name), unit))

    def clear_readings(self):
        self._of = None
        self.about.setText("Not measured")
        for name, _, _ in READINGS:
            self.values[name].setText(NONE)

    def still(self, of: tuple):
        """Clears the readings unless they were taken of `of`. Any edit makes a new tuple of clips."""
        if self._of is not None and (not of or self._of[0] is not of[0] or self._of[1:] != of[1:]):
            self.clear_readings()

    def style_for(self, t: dict) -> str:
        return (f" QFrame#levels {{ background: {t['surface']}; border-left: 1px solid {t['border']}; }}"
                f" QFrame#levels QLabel {{ color: {t['muted']}; font-size: 8.5pt; background: transparent; }}"
                f" QFrame#levels QLabel#reading {{ color: {t['text']}; }}"
                f" QFrame#levels QLabel#about {{ color: {t['text']}; font-weight: 600; margin-top: 6px; }}")
