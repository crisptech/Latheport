"""The sound editor's rack panel: a card for each effect, in the order the sound goes through them, each with its own
On switch. It starts with an equaliser (four bands and their curve), a compressor and a limiter; Add effect puts in
more, and a card's name opens a menu to move it or take it out. Every change makes a new rack
(latheport/sound/rack.py) and sends it out with `changed`, so playback hears it at its next chunk. Everything starts
off: opening the panel changes nothing. Apply asks the window to make the rack's sound part of the edit (`apply`),
after which the rack is off again (`all_off`)."""

from __future__ import annotations

import dataclasses
import math

import numpy as np
from PySide6.QtCore import QPoint, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import resets, theme
from . import effects as ef
from . import eq, presets
from . import rack as fx

LOW_HZ, HIGH_HZ, RANGE_DB = 20.0, 20000.0, 18.0
BANDS = (("Low", "lowshelf"), ("Low mid", "peaking"), ("High mid", "peaking"), ("High", "highshelf"))


class Curve(QWidget):
    """The equaliser's response from 20 Hz to 20 kHz, ±18 dB, on a log scale."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(220, 90)
        self.setting: fx.EQ | None = None
        self.rate = 48000

    def show_eq(self, setting: fx.EQ, rate: int):
        self.setting, self.rate = setting, rate
        self.update()

    def paintEvent(self, e):
        t = theme.THEME
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(QPen(QColor(t["border"]), 1))
        grid, label = QColor(t["border"]), QColor(t["muted"])
        f = p.font()
        f.setPointSizeF(7.5)
        p.setFont(f)
        for db in (-12, 0, 12):
            y = h / 2 - db / RANGE_DB * h / 2
            p.setPen(QPen(grid, 1))
            p.drawLine(0, round(y), w, round(y))
            p.setPen(label)
            p.drawText(QPointF(3, y - 2), f"{db:+d} dB" if db else "0 dB")
        for hz, text in ((100, "100"), (1000, "1k"), (10000, "10k")):
            x = math.log(hz / LOW_HZ) / math.log(HIGH_HZ / LOW_HZ) * w
            p.setPen(QPen(grid, 1))
            p.drawLine(round(x), 0, round(x), h)
            p.setPen(label)
            p.drawText(QPointF(x + 3, h - 3), text)
        if self.setting is None:
            return
        top = min(HIGH_HZ, self.rate / 2 * 0.999)
        freqs = LOW_HZ * (HIGH_HZ / LOW_HZ) ** (np.arange(w) / max(1, w - 1))
        freqs = np.minimum(freqs, top)
        bands = [fx._usable(self.rate, b) for b in self.setting.bands]
        db = 20 * np.log10(np.maximum(np.abs(eq.ParametricEQ(self.rate, bands).response(freqs)), 1e-9))
        path = QPainterPath()
        for i, v in enumerate(np.clip(db, -RANGE_DB, RANGE_DB)):
            pt = QPointF(i, h / 2 - v / RANGE_DB * h / 2)
            path.moveTo(pt) if i == 0 else path.lineTo(pt)
        p.setPen(QPen(QColor(t["accent"] if self.setting.on else t["muted"]), 2))
        p.drawPath(path)


def _spin(lo: float, hi: float, value: float, suffix: str, step: float, decimals: int = 1) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.lineEdit().setTextMargins(4, 0, 0, 0)
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setValue(value)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)  # typed numbers count when Enter or focus-out, not at every digit
    return s


# per effect: its name, a word for the status line, and (setting, label, lowest, highest, unit, step, decimals) for
# each number, or (setting, label) for a switch
CONTROLS: dict[type[fx.Effect], tuple[str, str, tuple]] = {
    fx.EQ: ("Equaliser", "EQ", ()),
    fx.Compress: ("Compressor", "compressor", (
        ("threshold_db", "Threshold", -60, 0, " dB", 1, 1), ("ratio", "Ratio", 1, 20, ":1", 0.5, 1),
        ("attack_ms", "Attack", 0.1, 200, " ms", 1, 1), ("release_ms", "Release", 5, 2000, " ms", 10, 0),
        ("makeup_db", "Make-up", -12, 24, " dB", 0.5, 1))),
    fx.Limit: ("Limiter", "limiter", (
        ("ceiling_db", "Ceiling", -24, 0, " dB", 0.1, 1), ("release_ms", "Release", 5, 1000, " ms", 5, 0))),
    ef.Graphic: ("Graphic equaliser", "graphic EQ", ()),
    ef.Gate: ("Noise gate", "gate", (
        ("threshold_db", "Threshold", -90, 0, " dB", 1, 1), ("range_db", "Quieter by", -100, 0, " dB", 5, 0),
        ("attack_ms", "Attack", 0.1, 100, " ms", 1, 1), ("hold_ms", "Hold", 0, 1000, " ms", 10, 0),
        ("release_ms", "Release", 5, 2000, " ms", 10, 0))),
    ef.DeEss: ("De-esser", "de-esser", (
        ("freq", "Above", 2000, 12000, " Hz", 250, 0), ("threshold_db", "Threshold", -70, 0, " dB", 1, 1))),
    ef.Delay: ("Delay", "delay", (
        ("time_ms", "Time", 1, 2000, " ms", 10, 0), ("feedback", "Repeats", 0, 95, " %", 5, 0),
        ("level_db", "Level", -60, 0, " dB", 1, 1), ("high_hz", "Duller above", 500, 20000, " Hz", 500, 0),
        ("ping_pong", "From side to side"))),
    ef.Reverb: ("Reverb", "reverb", (
        ("decay_s", "Fades in", 0.1, 10, " s", 0.1, 1), ("level_db", "Level", -60, 6, " dB", 1, 1),
        ("damping", "Soft walls", 0, 100, " %", 5, 0), ("before_ms", "Starts after", 0, 200, " ms", 5, 0))),
    ef.Stereo: ("Stereo", "stereo", (
        ("gain_db", "Level", -60, 24, " dB", 0.5, 1), ("balance", "Balance", -100, 100, " %", 5, 0),
        ("width", "Width", 0, 200, " %", 10, 0), ("swap", "Swap the sides"), ("turn_left", "Invert the left"),
        ("turn_right", "Invert the right"))),
}
START = (fx.EQ(on=False), fx.Compress(on=False), fx.Limit(on=False))


class Card(QWidget):
    """One effect's controls. `changed` goes out at every change; `setting(...)` is the effect as they stand."""
    changed = Signal()
    asked = Signal(QPoint)  # its menu, at a place on the screen

    def __init__(self, effect: fx.Effect, rate: int):
        super().__init__()
        self.kind = type(effect)
        title, self.word, rows = CONTROLS[self.kind]
        self.setObjectName("card")  # a line to its right sets it apart from the next
        self.setAttribute(Qt.WA_StyledBackground)
        self.g = g = QGridLayout(self)
        g.setContentsMargins(0, 0, 14, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(3)
        self.on = QCheckBox(title)
        self.on.setObjectName("fxon")
        self.on.setToolTip(f"Turn the {title.lower()} on or off (right-click to move it or take it out)")
        g.addWidget(self.on, 0, 0, 1, 3)
        self.fields: dict[str, QDoubleSpinBox | QCheckBox] = {}
        self.bands: list[tuple[QDoubleSpinBox, QDoubleSpinBox]] = []
        self.sliders: list[QSlider] = []
        self.curve: Curve | None = None
        self.kept = effect  # settings with no control (a knee, a look-ahead) stay as they are
        line = 1
        for name, label, *number in rows:
            if number:
                lo, hi, unit, step, decimals = number
                w: QDoubleSpinBox | QCheckBox = _spin(lo, hi, lo, unit, step, decimals)
                g.addWidget(QLabel(label), line, 0)
                g.addWidget(w, line, 1)
                w.valueChanged.connect(self.changed)
            else:
                w = QCheckBox(label)
                g.addWidget(w, line, 0, 1, 2)
                w.toggled.connect(self.changed)
            self.fields[name] = w
            resets.on(w, getattr(self.kind(), name))
            line += 1
        if self.kind is fx.EQ:
            self._equaliser(effect.bands)
        elif self.kind is ef.Graphic:
            self._graphic()
        g.setRowStretch(max(6, line), 1)
        self.show_effect(effect, rate)
        self.on.toggled.connect(self.changed)

    def _equaliser(self, bands: tuple):
        count, usual = len(bands), self.kind().bands
        for k in range(count):
            self.g.addWidget(QLabel(BANDS[k][0] if count == len(BANDS) else f"Band {k + 1}"), k + 1, 0)
            freq, gain = _spin(20, 20000, 1000, " Hz", 10, 0), _spin(-18, 18, 0.0, " dB", 0.5)
            self.g.addWidget(freq, k + 1, 1)
            self.g.addWidget(gain, k + 1, 2)
            freq.valueChanged.connect(self.changed)
            gain.valueChanged.connect(self.changed)
            self.bands.append((freq, gain))
            resets.on(freq, (usual if count == len(usual) else bands)[k].freq)
            resets.on(gain, 0.0)
        self.curve = Curve()
        self.g.addWidget(self.curve, 0, 3, max(6, count + 1), 1)
        self.g.setColumnStretch(3, 1)

    def _graphic(self):
        box = QWidget()
        lay = QGridLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setHorizontalSpacing(2)
        lay.setVerticalSpacing(0)
        for k, hz in enumerate(ef.CENTRES):
            s = QSlider(Qt.Vertical)
            s.setRange(-120, 120)
            s.setPageStep(10)
            s.setFixedSize(28, 96)
            name = f"{hz / 1000:g}k" if hz >= 1000 else f"{hz:.0f}"
            s.valueChanged.connect(lambda v, s=s, n=name: (s.setToolTip(f"{n} Hz: {v / 10:+.1f} dB (right-click: back to 0)"),
                                                            self.changed.emit()))
            s.mouseDoubleClickEvent = lambda _e, s=s: s.setValue(0)
            resets.on(s, 0, words="0 dB")
            lay.addWidget(s, 0, k, Qt.AlignHCenter)
            text = QLabel(name)
            text.setAlignment(Qt.AlignHCenter)
            lay.addWidget(text, 1, k)
            self.sliders.append(s)
        self.g.addWidget(box, 1, 0, 5, 3)

    def holds(self, effect: fx.Effect) -> bool:
        """Can it show this effect as it is built?"""
        return type(effect) is self.kind and (self.kind is not fx.EQ or len(effect.bands) == len(self.bands))

    def show_effect(self, effect: fx.Effect, rate: int):
        """Puts the controls where `effect` is, without saying anything changed."""
        self.blockSignals(True)
        self.kept = effect
        self.on.setChecked(effect.on)
        for name, w in self.fields.items():
            w.setChecked(getattr(effect, name)) if isinstance(w, QCheckBox) else w.setValue(getattr(effect, name))
        if self.bands:
            for (freq, gain), band in zip(self.bands, effect.bands, strict=True):
                freq.setMaximum(min(20000.0, rate / 2 * 0.95))  # what is above can't be filtered
                freq.setValue(band.freq)
                gain.setValue(band.gain_db)
            self.curve.show_eq(effect, rate)
        for s, db in zip(self.sliders, getattr(effect, "gains", ()), strict=True):
            s.setValue(round(db * 10))
        self.blockSignals(False)

    def usual(self) -> fx.Effect:
        """The effect as a new one is, on or off as it is now."""
        new = dataclasses.replace(self.kind(), on=self.on.isChecked())
        if self.bands and len(new.bands) != len(self.bands):
            new = dataclasses.replace(new, bands=tuple(dataclasses.replace(b, gain_db=0.0) for b in self.kept.bands))
        return new

    def setting(self) -> fx.Effect:
        now = {name: w.isChecked() if isinstance(w, QCheckBox) else w.value() for name, w in self.fields.items()}
        if self.bands:
            now["bands"] = tuple(dataclasses.replace(b, freq=f.value(), gain_db=g.value())
                                 for b, (f, g) in zip(self.kept.bands, self.bands, strict=True))
        if self.sliders:
            now["gains"] = tuple(s.value() / 10 for s in self.sliders)
        return dataclasses.replace(self.kept, on=self.on.isChecked(), **now)

    def contextMenuEvent(self, e):
        self.asked.emit(e.globalPos())


class RackPanel(QFrame):
    changed = Signal(object)  # the new rack (a tuple)
    apply = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("rack")
        self.setAttribute(Qt.WA_StyledBackground)
        self.rate = 48000
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(12)
        self.shelf = QWidget()
        self.shelf.setObjectName("shelf")
        self.line = QHBoxLayout(self.shelf)
        self.line.setContentsMargins(0, 0, 0, 0)
        self.line.setSpacing(14)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("shelf")
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.shelf)
        row.addWidget(self.scroll, 1)
        side = QVBoxLayout()
        side.setSpacing(6)
        self.add_button = QPushButton("Add effect ▾")
        self.add_button.setObjectName("add")
        self.add_button.setToolTip("Put another effect after these")
        self.add_button.clicked.connect(
            lambda: self.add_menu().popup(self.add_button.mapToGlobal(self.add_button.rect().bottomLeft())))
        side.addWidget(self.add_button)
        self.kept_button = QPushButton("Presets ▾")
        self.kept_button.setObjectName("add")
        self.kept_button.setToolTip("Racks kept by name")
        self.kept_button.clicked.connect(
            lambda: self.kept_menu().popup(self.kept_button.mapToGlobal(self.kept_button.rect().bottomLeft())))
        side.addWidget(self.kept_button)
        self.settings = None  # Latheport's own, from the first time it is needed
        self.ask_name = self._ask_name
        self.apply_button = QPushButton("Apply rack")
        self.apply_button.setObjectName("apply")
        self.apply_button.setToolTip("Make the rack part of the sound, on the selection or all of it (Undo takes it back)")
        self.apply_button.clicked.connect(self.apply)
        side.addWidget(self.apply_button)
        side.addStretch(1)
        row.addLayout(side)
        self.cards: list[Card] = []
        self.rack: fx.Rack = ()
        self._show(START)

    # ---- the cards

    def _show(self, rack: fx.Rack):
        """Cards for `rack`: those there are used again where they fit."""
        old = self.cards
        if len(old) == len(rack) and all(c.holds(f) for c, f in zip(old, rack, strict=True)):
            for c, f in zip(old, rack, strict=True):
                c.show_effect(f, self.rate)
        else:
            self._lay([self._card(f) for f in rack])
            for c in old:
                c.hide()
                c.deleteLater()
        self.rack = self._make()

    def _card(self, effect: fx.Effect) -> Card:
        c = Card(effect, self.rate)
        c.changed.connect(self._emit)
        c.asked.connect(lambda at, c=c: self.card_menu(c).popup(at))
        return c

    def _lay(self, cards: list[Card]):
        while self.line.count():
            self.line.takeAt(0)
        self.cards = cards
        for c in cards:
            self.line.addWidget(c, 1 if c.curve is not None else 0)
            c.show()
        if not any(c.curve is not None for c in cards):
            self.line.addStretch(1)
        tall = max([c.sizeHint().height() for c in cards], default=0)
        self.scroll.setFixedHeight(max(tall, 150) + self.scroll.horizontalScrollBar().sizeHint().height() + 2)

    def add(self, kind: type[fx.Effect]):
        """Puts a new effect, on, after the others."""
        self._lay([*self.cards, self._card(kind())])
        self._emit()
        QTimer.singleShot(0, lambda c=self.cards[-1]: self.scroll.ensureWidgetVisible(c))

    def take_out(self, card: Card):
        self._lay([c for c in self.cards if c is not card])
        card.hide()
        card.deleteLater()
        self._emit()

    def shift(self, card: Card, by: int):
        """Moves a card earlier (-1) or later (1): the sound goes through it before or after its neighbour."""
        k = self.cards.index(card)
        cards = [c for c in self.cards if c is not card]
        cards.insert(min(max(k + by, 0), len(cards)), card)
        self._lay(cards)
        self._emit()

    def add_menu(self) -> QMenu:
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        for kind, (title, _word, _rows) in CONTROLS.items():
            m.addAction(title, lambda k=kind: self.add(k))
        return m

    def kept_menu(self) -> QMenu:
        """The racks kept by name: Latheport's, then the user's."""
        if self.settings is None:
            self.settings = presets.store()
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        for name, rack in presets.ours().items():
            m.addAction(name, lambda r=rack: self.use(r))
        own = presets.read(self.settings)
        if own:
            m.addSeparator()
            for name, rack in own.items():
                m.addAction(name, lambda r=rack: self.use(r))
        m.addSeparator()
        m.addAction("Keep this rack…", self.keep).setEnabled(fx.active(self.rack))
        if own:
            gone = m.addMenu("Forget")
            for name in own:
                gone.addAction(name, lambda n=name: presets.forget(self.settings, n))
        return m

    def use(self, rack: fx.Rack):
        self._show(rack)
        self._emit()

    def keep(self):
        name = self.ask_name()
        if name in presets.OURS:
            name += " (mine)"
        if name:
            presets.keep(self.settings, name, self.rack)

    def _ask_name(self) -> str:
        from ..gui import ask_text
        name, yes = ask_text(self, "Keep this rack", "Its name (a name already used is written over):", answer="Keep")
        return name.strip() if yes else ""

    def card_menu(self, card: Card) -> QMenu:
        k = self.cards.index(card)
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        m.addAction("Move earlier", lambda: self.shift(card, -1)).setEnabled(k > 0)
        m.addAction("Move later", lambda: self.shift(card, 1)).setEnabled(k + 1 < len(self.cards))
        m.addAction("Reset its settings", lambda: self.reset(card)).setEnabled(card.setting() != card.usual())
        m.addSeparator()
        m.addAction("Take it out", lambda: self.take_out(card))
        return m

    def reset(self, card: Card):
        card.show_effect(card.usual(), self.rate)
        self._emit()

    # ---- the first equaliser, compressor and limiter by name

    def card(self, kind: type[fx.Effect]) -> Card:
        return next(c for c in self.cards if c.kind is kind)

    @property
    def eq_on(self) -> QCheckBox:
        return self.card(fx.EQ).on

    @property
    def bands(self) -> list[tuple[QDoubleSpinBox, QDoubleSpinBox]]:
        return self.card(fx.EQ).bands

    @property
    def comp_on(self) -> QCheckBox:
        return self.card(fx.Compress).on

    @property
    def comp(self) -> dict:
        return self.card(fx.Compress).fields

    @property
    def lim_on(self) -> QCheckBox:
        return self.card(fx.Limit).on

    @property
    def lim(self) -> dict:
        return self.card(fx.Limit).fields

    # ---- the rack

    def set_rate(self, rate: int):
        """Frequencies above half the file's rate can't be filtered: the boxes stop there."""
        self.rate = rate
        self._show(self.rack)
        self.changed.emit(self.rack)

    def load(self, rack: fx.Rack, rate: int):
        """Shows `rack` (an empty one as a fresh panel) without saying it changed."""
        self.rate = rate
        self._show(rack or START)

    def _make(self) -> fx.Rack:
        return tuple(c.setting() for c in self.cards)

    def _emit(self, *_args):
        self.rack = self._make()
        for c, f in zip(self.cards, self.rack, strict=True):
            if c.curve is not None:
                c.curve.show_eq(f, self.rate)
        self.changed.emit(self.rack)

    def all_off(self):
        """Switches every effect off, keeping the settings, as one change."""
        self._show(tuple(dataclasses.replace(f, on=False) for f in self.rack))
        self._emit()

    def summary(self) -> str:
        """Which effects are on, for the status line ("" when none)."""
        names = [c.word for c, f in zip(self.cards, self.rack, strict=True) if f.on]
        return "rack: " + ", ".join(names) if names else ""

    def style_for(self, t: dict) -> str:
        return (f"QPushButton#apply {{ color: {t['accent_text']}; background: {t['accent']}; border: none;"
                f" border-radius: 4px; padding: 3px 10px; font-weight: 600; }}"
                f" QPushButton#apply:disabled {{ color: {t['muted']}; background: {t['border']}; }} "
                f"QFrame#rack {{ background: {t['surface']}; border-top: 1px solid {t['border']}; }}"
                f" QScrollArea#shelf, QWidget#shelf {{ background: transparent; border: none; }}"
                f" QWidget#card {{ background: transparent; border-right: 1px solid {t['border']}; }}"
                f" QPushButton#add {{ color: {t['text']}; background: {t['bg']}; border: 1px solid {t['border']};"
                f" border-radius: 4px; padding: 3px 10px; }} QPushButton#add:hover {{ border-color: {t['accent']}; }}"
                f" QFrame#rack QCheckBox {{ color: {t['text']}; font-size: 9pt; }}"
                f" QFrame#rack QLabel {{ color: {t['muted']}; font-size: 9pt; background: transparent; }}"
                f" QFrame#rack QCheckBox#fxon {{ color: {t['text']}; font-weight: 600; font-size: 9.5pt; }}"
                f" QFrame#rack QDoubleSpinBox {{ color: {t['text']}; background: {t['bg']};"
                f" border: 1px solid {t['border']}; border-radius: 4px; padding: 1px 6px; min-width: 68px; }}"
                # their arrows are drawn as stray lines once the box has a border of its own; the wheel and the keys stay
                " QFrame#rack QDoubleSpinBox::up-button, QFrame#rack QDoubleSpinBox::down-button { width: 0; border: none; }")
