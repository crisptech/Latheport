"""The panel beside the picture: every setting of the chosen clip, with a button that gives it keyframes; or, with no clip
chosen, the track's and the sequence's. It shows values and says what is asked for: `asked(words, change, same)`, where
`change` takes a clip to a new one and steps in a row with one `same` are one step for Undo."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QPainter,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFontComboBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import resets, theme
from ..fields import plain
from ..photo import drawn
from ..photo.panels import CurveEdit, Swatch
from . import sequence as seq
from . import titles

SOFT = {"x": (-1000, 1000), "y": (-1000, 1000), "scale": (0, 300), "stretch": (20, 300), "turn": (-180, 180), "anchor_x": (0, 100), "anchor_y": (0, 100),
        "soft": (0, 200), "mask_x": (0, 100), "mask_y": (0, 100), "mask_w": (0.1, 150), "mask_h": (0.1, 150), "mask_turn": (-180, 180)}
FINE = {"exposure": 0.05, "x": 1, "y": 1, "scale": 0.5, "turn": 0.5, "level": 0.5}
BLENDS = ("normal", "dissolve", "darken", "multiply", "color-burn", "linear-burn", "darker-color", "lighten", "screen", "color-dodge", "linear-dodge",
          "lighter-color", "overlay", "soft-light", "hard-light", "vivid-light", "linear-light", "pin-light", "hard-mix", "difference", "exclusion",
          "subtract", "divide", "hue", "saturation", "color", "luminosity")
WAYS = (("Straight", seq.LINEAR), ("Slow at both ends", "ease"), ("Slow at the start", "ease-in"), ("Slow at the end", "ease-out"), ("Stay, then jump", seq.HOLD))


def spoken(blend: str) -> str:
    return blend.replace("-", " ").replace("color", "colour").capitalize()


class KeyButton(QToolButton):
    """A diamond: empty (no keys), outlined (keys elsewhere), full (one on this frame)."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.setObjectName("key")
        self.setFixedSize(20, 20)
        self.setToolTip("A keyframe here, so the value can change over time (right button: how it goes on)")
        self.setAccessibleName(f"Keyframe for {name}")
        self.state = 0

    def set(self, state: int) -> None:
        if state != self.state:
            self.state = state
            self.update()

    def paintEvent(self, e) -> None:
        t = theme.THEME
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QRectF(self.rect()).center()
        colour = QColor(t["accent"] if self.state else t["text"] if self.underMouse() else t["muted"])
        p.setPen(QPen(colour, 1.4))
        p.setBrush(colour if self.state == 2 else Qt.NoBrush)
        p.drawPolygon(QPolygonF([QPointF(c.x(), c.y() - 5), QPointF(c.x() + 5, c.y()), QPointF(c.x(), c.y() + 5), QPointF(c.x() - 5, c.y())]))


class Row(QWidget):
    """A setting: its name, a slider over the usual values, a number that takes any, and its keyframe button."""
    changed = Signal(str, float)
    keyed = Signal(str)
    ways = Signal(str, object)
    cleared = Signal(str)  # the default for all of the clip: its keyframes go
    STEPS = 1000

    def __init__(self, name: str, s: seq.Setting, keys: bool = True) -> None:
        super().__init__()
        self.name, self.s = name, s
        self.low, self.high = SOFT.get(name, (s.low, s.high))
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.label = QLabel(s.text.split(", ")[-1].capitalize() if s.group in ("Wheels", "Mask") else s.text)
        self.label.setFixedWidth(96)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, self.STEPS)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.setAccessibleName(s.text)
        step = FINE.get(name, 1)
        self.box = QDoubleSpinBox(minimum=s.low, maximum=s.high, singleStep=step, decimals=2 if step < 0.1 else 1)
        self.box.setObjectName("plain")
        self.box.setAlignment(Qt.AlignRight)
        self.box.setFixedWidth(70)
        self.box.setKeyboardTracking(False)
        self.box.setSuffix({"": "", "°": "°"}.get(s.unit, f" {s.unit}"))
        self.box.setAccessibleName(s.text)
        self.label.setToolTip("Right-click: back to its default")
        row.addWidget(self.label)
        row.addWidget(self.slider, 1)
        row.addWidget(self.box)
        self.key = KeyButton(s.text)
        row.addWidget(self.key)
        if not keys:  # shown before it is in the row, it would be a window of its own for a moment (20 ms each)
            self.key.hide()
        self.slider.valueChanged.connect(lambda v: self.changed.emit(self.name, self._snapped(self.low + (self.high - self.low) * v / self.STEPS)))
        self.box.valueChanged.connect(lambda v: self.changed.emit(self.name, v))
        self.key.clicked.connect(lambda: self.keyed.emit(self.name))
        self.key.setContextMenuPolicy(Qt.CustomContextMenu)
        self.key.customContextMenuRequested.connect(lambda at: self.ways.emit(self.name, self.key.mapToGlobal(at)))
        self.set(s.default, 0)
        resets.on(self.box, s.default, also=(self, self.slider), put=lambda v: self.changed.emit(self.name, v), more=self._more)

    def _more(self, m: QMenu) -> None:
        if self.key.state:
            m.actions()[0].setText(f"{m.actions()[0].text()} at this moment")
            m.addAction("Reset all of it: its keyframes go", lambda: self.cleared.emit(self.name))

    def _snapped(self, v: float) -> float:
        """The value it began with is easy to find again."""
        return self.s.default if abs(v - self.s.default) < (self.high - self.low) * 0.008 else v

    def set(self, v: float, state: int) -> None:
        with QSignalBlocker(self.box), QSignalBlocker(self.slider):
            if not self.box.hasFocus() or abs(self.box.value() - v) > 1e-6:
                self.box.setValue(v)
            if not self.slider.isSliderDown():
                self.slider.setValue(round((min(max(v, self.low), self.high) - self.low) / (self.high - self.low) * self.STEPS))
        self.key.set(state)

    def mouseDoubleClickEvent(self, e) -> None:
        self.changed.emit(self.name, self.s.default)


class Wheel(QWidget):
    """A colour wheel: how far the dot is from the middle is how much of that hue is added."""
    changed = Signal(float, float)

    def __init__(self, name: str) -> None:
        super().__init__()
        self.setFixedSize(92, 92)
        self.hue, self.much = 0.0, 0.0
        self.setAccessibleName(name)
        self.setToolTip(f"{name}: drag towards a colour. Right-click: none")
        resets.on(self, 0.0, now=lambda: self.much, put=self._none, words="no colour")

    def set(self, hue: float, much: float) -> None:
        if (hue, much) != (self.hue, self.much):
            self.hue, self.much = hue, much
            self.update()

    def paintEvent(self, e) -> None:
        t = theme.THEME
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        g = QConicalGradient(r.center(), 0)
        for k in range(13):
            g.setColorAt(k / 12, QColor.fromHsvF((k / 12) % 1.0, 0.75, 0.85))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(r)
        fade = QRadialGradient(r.center(), r.width() / 2)
        inner, outer = QColor(t["surface"]), QColor(t["surface"])
        outer.setAlpha(0)
        fade.setColorAt(0, inner)
        fade.setColorAt(0.82, inner)
        fade.setColorAt(0.9, outer)
        p.setBrush(fade)
        p.drawEllipse(r)
        p.setPen(QPen(QColor(t["border"]), 1))
        p.drawLine(QPointF(r.center().x(), r.top() + 10), QPointF(r.center().x(), r.bottom() - 10))
        p.drawLine(QPointF(r.left() + 10, r.center().y()), QPointF(r.right() - 10, r.center().y()))
        a, far = math.radians(self.hue), self.much / 100 * (r.width() / 2 - 7)
        at = QPointF(r.center().x() + math.cos(a) * far, r.center().y() - math.sin(a) * far)
        p.setPen(QPen(QColor(t["text"]), 1.6))
        p.setBrush(QColor.fromHsvF(self.hue % 360 / 360, min(1.0, self.much / 50), 0.95))
        p.drawEllipse(at, 5, 5)

    def _to(self, pos) -> None:
        c, full = QRectF(self.rect()).center(), self.width() / 2 - 10
        dx, dy = pos.x() - c.x(), c.y() - pos.y()
        much = min(100.0, math.hypot(dx, dy) / full * 100)
        self.set(math.degrees(math.atan2(dy, dx)) % 360, 0.0 if much < 4 else much)
        self.changed.emit(self.hue, self.much)

    def _none(self, _much: float = 0.0) -> None:
        self.set(self.hue, 0.0)
        self.changed.emit(self.hue, 0.0)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self._to(e.position())

    def mouseMoveEvent(self, e) -> None:
        if e.buttons() & Qt.LeftButton:
            self._to(e.position())

    def mouseDoubleClickEvent(self, e) -> None:
        self._none()


class Section(QWidget):
    """A heading that opens and shuts what is below it, with a button that puts it all back."""
    reset = Signal()

    def __init__(self, title: str, shut: bool = False) -> None:
        super().__init__()
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 4)
        col.setSpacing(5)
        head = QHBoxLayout()
        self.button = QToolButton()
        self.button.setObjectName("section")
        self.button.setText(title)
        self.button.setCheckable(True)
        self.button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.back = QToolButton()
        self.back.setObjectName("quiet")
        self.back.setText("Reset")
        self.back.setAccessibleName(f"Reset {title}")
        self.back.clicked.connect(self.reset)
        head.addWidget(self.button)
        head.addStretch(1)
        head.addWidget(self.back)
        col.addLayout(head)
        self.body = QWidget()
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(0, 0, 0, 6)
        self.rows.setSpacing(5)
        col.addWidget(self.body)
        self.button.toggled.connect(self._open)
        self.button.setChecked(not shut)
        self._open(not shut)

    def _open(self, on: bool) -> None:
        self.body.setVisible(on)
        self.button.setArrowType(Qt.DownArrow if on else Qt.RightArrow)


class Inspector(QScrollArea):
    asked = Signal(str, object, str)  # words, Clip -> Clip, same
    rack_asked = Signal()
    track_asked = Signal(str, object, str)  # words, Track -> Track, same
    speed_asked = Signal(float, bool)  # times the speed, whether what comes after moves along
    sample = Signal(str)  # the next click on the picture says which colour: "key" is taken out, "only" is changed
    range_shown = Signal(bool)
    job = Signal(str)  # "steady" or "follow": a button that starts some work
    look_asked = Signal()
    jumped = Signal(int)  # to a keyframe

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("inspector")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QScrollArea.NoFrame)
        self.clip: seq.Clip | None = None
        self.track: seq.Track | None = None
        self.frame = 0
        self.rows: dict[str, Row] = {}
        self.sections: dict[str, Section] = {}
        inside = QWidget()
        inside.setObjectName("inspectorBody")
        self.col = QVBoxLayout(inside)
        self.col.setContentsMargins(12, 10, 10, 10)
        self.col.setSpacing(4)
        self.title = QLabel("")
        self.title.setObjectName("sideTitle")
        self.title.setWordWrap(True)
        self.col.addWidget(self.title)
        self.empty = QLabel("Choose a clip on the timeline to change it.")
        self.empty.setObjectName("muted")
        self.empty.setWordWrap(True)
        self.col.addWidget(self.empty)
        self._title()
        self._colour()
        self._place()
        self._grade()
        self._more()
        self.col.addStretch(1)
        self.setWidget(inside)
        self.show_clip(None, None, 0)

    # ---- building

    def _section(self, title: str, shut: bool = False) -> Section:
        s = self.sections[title] = Section(title, shut)
        self.col.addWidget(s)
        return s

    def _group(self, section: Section, group: str, leave: tuple[str, ...] = ()) -> None:
        names = [n for n, s in seq.SETTINGS.items() if s.group == group and n not in leave]
        for n in names:
            self._row(section, n)
        section.reset.connect(lambda: self._reset(names))

    def _row(self, section: Section, name: str) -> Row:
        r = self.rows[name] = Row(name, seq.SETTINGS[name])
        r.changed.connect(self._set)
        r.keyed.connect(self._key)
        r.ways.connect(self._ways)
        r.cleared.connect(lambda n: self._reset([n]))
        section.rows.addWidget(r)
        return r

    def _title(self) -> None:
        s = self._section("Text")
        s.back.hide()
        self.which = QComboBox()
        self.which.setAccessibleName("Which part of the title")
        self.which.activated.connect(lambda _i: self._show_title())
        s.rows.addWidget(self.which)
        self.text = QPlainTextEdit()
        self.text.setFixedHeight(64)
        self.text.setAccessibleName("The title's words")
        self.text.textChanged.connect(lambda: self._item("Text", "text", text=self.text.toPlainText()))
        s.rows.addWidget(self.text)
        row = QHBoxLayout()
        self.font_box = QFontComboBox()
        self.font_box.setAccessibleName("Font")
        self.font_box.setMinimumWidth(60)
        self.font_box.currentFontChanged.connect(lambda f: self._item("Font", "text", font=f.family()))
        self.size_box = QDoubleSpinBox(minimum=4, maximum=2000, decimals=0, singleStep=4)
        self.size_box.setObjectName("plain")
        self.size_box.setFixedWidth(56)
        self.size_box.setAccessibleName("Text size")
        self.size_box.valueChanged.connect(lambda v: self._item("Text size", "text", size=v))
        row.addWidget(self.font_box, 1)
        row.addWidget(self.size_box)
        s.rows.addLayout(row)
        row = QHBoxLayout()
        self.bold, self.italic = QToolButton(), QToolButton()
        for b, text, key in ((self.bold, "B", "bold"), (self.italic, "I", "italic")):
            b.setObjectName("tool")
            b.setText(text)
            b.setCheckable(True)
            b.setAccessibleName(key.capitalize())
            b.setToolTip(key.capitalize())
            b.clicked.connect(lambda on, k=key: self._item(k.capitalize(), "text", **{k: on}))
            row.addWidget(b)
        self.align = QComboBox()
        self.align.setAccessibleName("Alignment")
        self.align.addItems(["Left", "Middle", "Right"])
        self.align.activated.connect(lambda i: self._item("Alignment", "text", align=("left", "middle", "right")[i]))
        row.addWidget(self.align)
        row.addStretch(1)
        self.ink = Swatch([1.0, 1.0, 1.0], "Colour", 24)
        self.ink.picked.connect(self._ink)
        row.addWidget(self.ink)
        s.rows.addLayout(row)
        row = QHBoxLayout()
        self.outline = QDoubleSpinBox(minimum=0, maximum=100, decimals=1)
        self.shadow = QDoubleSpinBox(minimum=0, maximum=200, decimals=0)
        for words, box, key in (("Outline", self.outline, "outline"), ("Shadow", self.shadow, "shadow")):
            box.setObjectName("plain")
            box.setFixedWidth(52)
            box.setAccessibleName(words)
            box.valueChanged.connect(lambda v, k=key, w=words: self._item(w, "", **({k: v} if k == "outline" else {k: v, "shadow_soft": v * 2})))
            row.addWidget(QLabel(words))
            row.addWidget(box)
        row.addStretch(1)
        s.rows.addLayout(row)
        for w, key in ((self.font_box, "font"), (self.size_box, "size"), (self.outline, "outline"), (self.shadow, "shadow")):
            resets.on(w, lambda k=key: self._began(k))
        resets.on(self.align, lambda: ("left", "middle", "right").index(self._began("align")))
        self.ink.goes_back(lambda: self._began("colour"))

    def _began(self, key: str) -> Any:
        """What the chosen part of the title had when it was added: as in the look it is made after, or as any new text has it."""
        items, k = self._items(), self.which.currentIndex()
        look = next((x for x in titles.LOOKS.values() if [set(i) & {"text", "shape"} for i in x] == [set(i) & {"text", "shape"} for i in items]
                     and (len(x) > 1 or ("outline" in x[0]) == ("outline_colour" in items[0]))), None)
        item = look[k] if look and 0 <= k < len(look) else {"text": {}} if self.text.isVisibleTo(self) else {"shape": {}}
        if key in ("outline", "shadow"):
            return float(item.get(key, 0.0))
        s = {**drawn.TEXT, "colour": [1.0, 1.0, 1.0], **item["text"]} if "text" in item else {**drawn.TEXT, **item["shape"], "colour": item["shape"].get("fill", drawn.SHAPE["fill"])}
        return s[key]

    def _colour(self) -> None:
        s = self._section("Fill")
        s.back.hide()
        self.fill = Swatch([0.0, 0.0, 0.0], "Colour", 28)
        self.fill.picked.connect(lambda c: self.asked.emit("Colour", lambda k: k.with_data(colour=tuple(c)), "colour"))
        self.fill.goes_back((0.0, 0.0, 0.0))
        s.rows.addWidget(self.fill)

    def _place(self) -> None:
        s = self._section("Place")
        self._group(s, "Place")
        row = QHBoxLayout()
        row.addWidget(QLabel("Mixing"))
        self.blend = QComboBox()
        self.blend.setAccessibleName("How it mixes with what is below")
        for b in BLENDS:
            self.blend.addItem(spoken(b), b)
        self.blend.activated.connect(lambda _i: self._choose("Mixing", "blend", self.blend.currentData()))
        resets.on(self.blend, resets.row_of(self.blend, "normal"))
        row.addWidget(self.blend, 1)
        s.rows.addLayout(row)
        s = self._section("Sound")
        self._group(s, "Sound")
        s = self._section("Speed", True)
        s.back.hide()
        row = QHBoxLayout()
        self.speed = QDoubleSpinBox(minimum=1, maximum=10000, decimals=1, value=100)
        self.speed.setSuffix(" %")
        self.speed.setAccessibleName("Speed")
        plain(self.speed)
        self.backwards = QCheckBox("Backwards")
        self.ripple = QCheckBox("What comes after moves along")
        self.ripple.setChecked(True)
        for w, v in ((self.speed, 100.0), (self.backwards, False), (self.ripple, True)):
            resets.on(w, v)
        go = QPushButton("Set")
        go.clicked.connect(lambda: self.speed_asked.emit(self.speed.value() / 100 * (-1 if self.backwards.isChecked() else 1), self.ripple.isChecked()))
        row.addWidget(self.speed, 1)
        row.addWidget(self.backwards)
        row.addWidget(go)
        s.rows.addLayout(row)
        s.rows.addWidget(self.ripple)
        s = self._section("Steady", True)
        self.steady = QPushButton("Hold the picture still")
        self.steady.setToolTip("Looks at how the camera moves and takes the shaking out. The picture gets a little larger, so no edge shows")
        self.steady.clicked.connect(lambda: self.job.emit("steady"))
        s.rows.addWidget(self.steady)
        self._row(s, "steady")
        s.reset.connect(lambda: self.asked.emit("As it was filmed", lambda c: _without(c, "Steady").with_data(steady=None), ""))
        s = self._section("Noise", True)
        self.clean = QPushButton("Measure the noise")
        self.clean.setToolTip("Looks at the picture here and takes out as much as there is of noise")
        self.clean.clicked.connect(lambda: self.job.emit("clean"))
        s.rows.addWidget(self.clean)
        self._row(s, "clean")
        s.reset.connect(lambda: self._reset(["clean"]))
        s = self._section("Crop", True)
        self._group(s, "Crop")

    def _grade(self) -> None:
        s = self._section("Colour", True)
        self._group(s, "Colour", ("look_much",))
        s = self._section("Colour range", True)
        row = QHBoxLayout()
        self.only_pick = QPushButton("Only colours like…")
        self.only_pick.setToolTip("Click a colour in the picture: the settings above and below then change only what is like it")
        self.only_pick.clicked.connect(lambda: self.sample.emit("only"))
        self.only_colour = Swatch([0.5, 0.5, 0.5], "The colour", 24)
        self.only_colour.picked.connect(lambda c: self.asked.emit("Colour range", lambda k: k.with_data(only=tuple(c)), "only"))
        self.only_show = QCheckBox("Show it")
        self.only_show.setToolTip("Everything else is shown in grey while this is on")
        self.only_show.toggled.connect(self.range_shown)
        self.only_colour.goes_back(None, words="every colour", now=lambda: self.clip.get("only") if self.clip else None, put=lambda _c: self.asked.emit("Every colour", lambda c: c.with_data(only=None), ""))
        resets.on(self.only_show, False)
        row.addWidget(self.only_pick, 1)
        row.addWidget(self.only_colour)
        row.addWidget(self.only_show)
        s.rows.addLayout(row)
        self._group(s, "Colour range")
        s.reset.connect(lambda: self.asked.emit("Every colour", lambda c: c.with_data(only=None), ""))
        s = self._section("Wheels", True)
        self.wheels: dict[str, Wheel] = {}
        row = QHBoxLayout()
        for key, words in (("lift", "Dark"), ("gamma", "Middle"), ("gain", "Bright")):
            col = QVBoxLayout()
            col.setSpacing(2)
            w = self.wheels[key] = Wheel(f"{words} parts")
            w.changed.connect(lambda hue, much, k=key: self.asked.emit("Colour wheels", lambda c: self._put(self._put(c, f"{k}_hue", hue), f"{k}_much", much), f"wheel {k}"))
            col.addWidget(w, 0, Qt.AlignHCenter)
            col.addWidget(QLabel(words), 0, Qt.AlignHCenter)
            row.addLayout(col)
        s.rows.addLayout(row)
        for key, words in (("lift", "Dark"), ("gamma", "Middle"), ("gain", "Bright")):
            self._row(s, key).label.setText(words)
        s.reset.connect(lambda: self._reset([n for n, x in seq.SETTINGS.items() if x.group == "Wheels"]))
        s = self._section("Curves", True)
        self.channel = QComboBox()
        self.channel.setAccessibleName("Which curve")
        for words, name in (("All colours", "rgb"), ("Red", "red"), ("Green", "green"), ("Blue", "blue")):
            self.channel.addItem(words, name)
        self.channel.activated.connect(lambda _i: self._show_curve())
        resets.on(self.channel, 0)
        s.rows.addWidget(self.channel)
        self.curve = CurveEdit()
        self.curve.setFixedHeight(190)
        self.curve.changed.connect(self._curved)
        s.rows.addWidget(self.curve)
        s.reset.connect(lambda: self.asked.emit("Reset the curves", lambda c: replace(c, curves=()), ""))
        s = self._section("Look", True)
        row = QHBoxLayout()
        self.look_name = QLabel("None")
        load = QPushButton("Choose…")
        load.setToolTip("A .cube file: a look made by another program or a camera's maker")
        load.clicked.connect(self.look_asked)
        row.addWidget(self.look_name, 1)
        row.addWidget(load)
        s.rows.addLayout(row)
        self._row(s, "look_much").label.setText("How much")
        s.reset.connect(lambda: self.asked.emit("Reset the look", lambda c: replace(c, look="").with_setting("look_much", 100.0), ""))

    def _more(self) -> None:
        s = self._section("Green screen", True)
        row = QHBoxLayout()
        self.key_pick = QPushButton("Take the colour from the picture")
        self.key_pick.clicked.connect(lambda: self.sample.emit("key"))
        self.key_colour = Swatch([0.1, 0.7, 0.2], "Colour taken out", 24)
        self.key_colour.picked.connect(lambda c: self.asked.emit("Green screen", lambda k: replace(k, key=tuple(c)), "key"))
        self.key_colour.goes_back(None, words="no green screen", now=lambda: self.clip.key if self.clip else None, put=lambda _c: self.asked.emit("No green screen", lambda c: replace(c, key=None), ""))
        row.addWidget(self.key_pick, 1)
        row.addWidget(self.key_colour)
        s.rows.addLayout(row)
        for n in ("key_near", "key_far", "key_spill"):
            self._row(s, n)
        s.reset.connect(lambda: self.asked.emit("No green screen", lambda c: replace(_without(c, "Green screen"), key=None), ""))
        s = self._section("Mask", True)
        row = QHBoxLayout()
        self.mask = QComboBox()
        self.mask.setAccessibleName("Mask")
        for words, name in (("No mask", ""), ("Ellipse", "ellipse"), ("Rectangle", "rectangle")):
            self.mask.addItem(words, name)
        self.mask.activated.connect(lambda _i: self._choose("Mask", "mask", self.mask.currentData()))
        self.turned = QCheckBox("Outside of it")
        self.turned.clicked.connect(lambda on: self._choose("Mask", "mask_turned", on))
        resets.on(self.mask, 0)
        resets.on(self.turned, False)
        row.addWidget(self.mask, 1)
        row.addWidget(self.turned)
        s.rows.addLayout(row)
        self._group(s, "Mask")
        self.follow = QPushButton("Follow what is under it")
        self.follow.setToolTip("Gives the mask keyframes that keep it on what it covers now")
        self.follow.clicked.connect(lambda: self.job.emit("follow"))
        s.rows.addWidget(self.follow)
        s = self._section("Track")
        s.back.hide()
        self.track_rows = {"level": Row("level", seq.SETTINGS["level"], False), "pan": Row("pan", seq.SETTINGS["pan"], False)}
        for r in self.track_rows.values():
            r.changed.connect(lambda n, v: self.track_asked.emit(f"Track's {n}", lambda t: replace(t, **{n: v}), f"track {n}"))
            s.rows.addWidget(r)
        self.rack = QPushButton("Rack…")
        self.rack.setToolTip("Equaliser, compressor, reverb and more for everything on this track, heard as it plays")
        self.rack.clicked.connect(self.rack_asked)
        s.rows.addWidget(self.rack)

    # ---- showing

    def show_clip(self, t: seq.Track | None, c: seq.Clip | None, frame: int, many: int = 1, track: seq.Track | None = None) -> None:
        """The settings of a clip at a frame of the sequence; None: those of `track`, if it is a sound track."""
        fresh = c is None or self.clip is None or c.id != self.clip.id
        self.clip, self.track, self.frame = c, t, frame
        video, has = t is not None and t.kind == seq.VIDEO, c is not None
        moving = has and c.kind != seq.ADJUST
        picture = {"Place": video, "Crop": video and moving, "Colour": video, "Wheels": video, "Colour range": video, "Steady": video and c.kind == seq.FILE, "Noise": video and c.kind in (seq.FILE, seq.STILL), "Curves": video, "Look": video, "Mask": video,
                   "Green screen": video and moving and c.kind != seq.COLOUR, "Text": video and c.kind == seq.TITLE, "Fill": video and c.kind == seq.COLOUR,
                   "Sound": has and not video, "Speed": has and c.kind in (seq.FILE, seq.SEQUENCE),
                   "Track": not has and track is not None and track.kind == seq.SOUND} if has else {"Track": track is not None and track.kind == seq.SOUND}
        for name, s in self.sections.items():
            s.setVisible(bool(picture.get(name)))
        self.empty.setVisible(not has)
        if track is not None and not has:
            self.title.setText(track.name)
            self.track_rows["level"].set(track.level, 0)
            self.track_rows["pan"].set(track.pan, 0)
            on = sum(fx.on for fx in track.rack)
            self.rack.setText(f"Rack… ({on} on)" if on else "Rack…")
        if c is None:
            if track is None:
                self.title.setText("")
            return
        self.title.setText((c.name or {seq.TITLE: "Title", seq.COLOUR: "Colour", seq.ADJUST: "Adjustment"}.get(c.kind, "Clip")) + (f"  and {many - 1} more" if many > 1 else ""))
        for n in ("x", "y", "scale", "stretch", "turn", "anchor_x", "anchor_y"):
            self.rows[n].setVisible(moving)
        self.refresh(frame)
        for b, v in ((self.blend, c.blend), (self.mask, c.mask)):
            b.setCurrentIndex(max(0, b.findData(v)))
        self.turned.setChecked(c.mask_turned)
        self.look_name.setText(c.look.replace("\\", "/").rsplit("/", 1)[-1] or "None")
        if c.key:
            self.key_colour.set(list(c.key))
        self.only_colour.set(list(c.get("only") or (0.5, 0.5, 0.5)))
        for n in ("only_near", "only_soft"):
            self.rows[n].setEnabled(bool(c.get("only")))
        self.only_show.setEnabled(bool(c.get("only")))
        self.rows["steady"].setEnabled(bool(c.get("steady")))
        self.steady.setText("Look at the movement again" if c.get("steady") else "Hold the picture still")
        self.follow.setEnabled(bool(c.mask) and c.kind == seq.FILE)
        if not isinstance(c.speed, tuple):
            self.speed.setValue(abs(c.speed) * 100)
            self.backwards.setChecked(c.speed < 0)
        if c.kind == seq.COLOUR:
            self.fill.set(list(c.get("colour", (0.0, 0.0, 0.0))))
        if c.kind == seq.TITLE:
            self._fill_which(fresh)
            self._show_title()
        self._show_curve()

    def refresh(self, frame: int) -> None:
        """The values at another frame."""
        self.frame, c = frame, self.clip
        if c is None:
            return
        at = min(max(frame, c.at), c.end - 1)
        for n, r in self.rows.items():
            v = c.setting(n)
            state = 0 if not isinstance(v, tuple) else 2 if any(k.at == frame - c.at + c.skip for k in v) else 1
            r.set(c.value(n, at), state)
        for k, w in self.wheels.items():
            w.set(c.value(f"{k}_hue", at), c.value(f"{k}_much", at))

    def _show_curve(self) -> None:
        name = self.channel.currentData()
        points = dict(self.clip.curves).get(name, ((0.0, 0.0), (1.0, 1.0))) if self.clip else ((0.0, 0.0), (1.0, 1.0))
        if [tuple(p) for p in self.curve.points] != [tuple(p) for p in points] or self.curve.channel != {"rgb": "rgb"}.get(name, name[0]):
            self.curve.set(points, {"rgb": "rgb"}.get(name, name[0]))

    # ---- changing

    def _put(self, c: seq.Clip, name: str, v: float) -> seq.Clip:
        """The setting with this value: on the key here, or a new one, when it has keys."""
        was = c.setting(name)
        if isinstance(was, tuple):
            at = min(max(self.frame, c.at), c.end - 1) - c.at + c.skip
            return c.with_setting(name, seq.with_key(was, at, v))
        return c.with_setting(name, v)

    def _choose(self, words: str, name: str, v: Any) -> None:
        self.asked.emit(words, lambda c: replace(c, **{name: v}), "")

    def _set(self, name: str, v: float) -> None:
        self.asked.emit(seq.SETTINGS[name].text, lambda c: self._put(c, name, v), f"setting {name}")

    def _key(self, name: str) -> None:
        """A key here; or, where there is one, none."""
        def change(c: seq.Clip) -> seq.Clip:
            at = min(max(self.frame, c.at), c.end - 1) - c.at + c.skip
            v = c.setting(name)
            if isinstance(v, tuple) and any(k.at == at for k in v):
                return c.with_setting(name, seq.without_key(v, at))
            return c.with_setting(name, seq.with_key(v, at, seq.value_at(v, at)))
        self.asked.emit("Keyframe", change, "")

    def _ways(self, name: str, where: Any) -> None:
        c = self.clip
        v = c.setting(name) if c else 0.0
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        keyed = isinstance(v, tuple)
        at = self.frame - c.at + c.skip if c else 0
        i = max((k for k, x in enumerate(v) if x.at <= at), default=0) if keyed else 0

        def way(how: str) -> Callable:
            def change(k: seq.Clip) -> seq.Clip:
                w = k.setting(name)
                return k.with_setting(name, tuple(replace(x, how=how) if n == i else x for n, x in enumerate(w))) if isinstance(w, tuple) else k
            return change
        for words, how in WAYS:
            a = m.addAction(words, lambda h=how: self.asked.emit("Keyframe's way on", way(h), ""))
            a.setCheckable(True)
            a.setChecked(keyed and v[i].how == how)
            a.setEnabled(keyed)
        m.addSeparator()
        for words, k in (("Keyframe before", max((x.at for x in v if x.at < at), default=None) if keyed else None),
                         ("Keyframe after", min((x.at for x in v if x.at > at), default=None) if keyed else None)):
            m.addAction(words, lambda f=k: self.jumped.emit(f - c.skip + c.at)).setEnabled(k is not None)
        m.addAction("Take all its keyframes away", lambda: self.asked.emit("No keyframes", lambda k: k.with_setting(name, k.value(name, self.frame)), "")).setEnabled(keyed)
        m.popup(where)

    def _reset(self, names: list[str]) -> None:
        def change(c: seq.Clip) -> seq.Clip:
            return replace(c, settings=tuple(p for p in c.settings if p[0] not in names))
        self.asked.emit("Reset", change, "")

    def _curved(self, points: list) -> None:
        name = self.channel.currentData()
        new = tuple((float(x), float(y)) for x, y in points)

        def change(c: seq.Clip) -> seq.Clip:
            rest = [p for p in c.curves if p[0] != name]
            return replace(c, curves=tuple(sorted([*rest, (name, new)] if new != ((0.0, 0.0), (1.0, 1.0)) else rest)))
        self.asked.emit("Curves", change, f"curve {name}")

    # ---- titles

    def _items(self) -> list[dict]:
        return titles.from_note(str(self.clip.get("title", "[]"))) if self.clip else []

    def _fill_which(self, fresh: bool) -> None:
        was = 0 if fresh else self.which.currentIndex()
        items = self._items()
        with QSignalBlocker(self.which):
            self.which.clear()
            for k, i in enumerate(items):
                words = i["text"].get("text", "Text").split("\n")[0][:24] if "text" in i else "Shape"
                self.which.addItem(f"{k + 1}  {words}")
            if fresh:
                was = next((k for k, i in enumerate(items) if "text" in i), 0)
            self.which.setCurrentIndex(min(max(was, 0), len(items) - 1))
        self.which.setVisible(len(items) > 1)

    def _show_title(self) -> None:
        items, k = self._items(), self.which.currentIndex()
        if not 0 <= k < len(items):
            return
        item = items[k]
        words = "text" in item
        for w in (self.text, self.font_box, self.size_box, self.bold, self.italic, self.align):
            w.setVisible(words)
        s = {**(drawn.TEXT if words else drawn.SHAPE), **item["text" if words else "shape"]}
        both = (self.text, self.font_box, self.size_box, self.outline, self.shadow)
        for w in both:
            w.blockSignals(True)
        if words:
            if self.text.toPlainText() != s["text"]:
                self.text.setPlainText(s["text"])
            self.font_box.setCurrentText(s["font"])
            self.size_box.setValue(s["size"])
            self.bold.setChecked(s["bold"])
            self.italic.setChecked(s["italic"])
            self.align.setCurrentIndex(("left", "middle", "right").index(s["align"]) if s["align"] in ("left", "middle", "right") else 0)
        self.outline.setValue(item.get("outline", 0.0))
        self.shadow.setValue(item.get("shadow", 0.0))
        for w in both:
            w.blockSignals(False)
        self.ink.set(list(s["colour"] if words else s["fill"]))

    def _ink(self, c: list) -> None:
        items, k = self._items(), self.which.currentIndex()
        if 0 <= k < len(items):
            self._item("Colour", "text", colour=list(c)) if "text" in items[k] else self._item("Colour", "shape", fill=list(c))

    def _item(self, words: str, part: str, **what: Any) -> None:
        """Changes the chosen part of the title: its text's or shape's settings, or (part "") its own."""
        k = self.which.currentIndex()

        def change(c: seq.Clip) -> seq.Clip:
            items = titles.from_note(str(c.get("title", "[]")))
            if not 0 <= k < len(items) or part and part not in items[k]:
                return c
            items[k] = {**items[k], part: {**items[k][part], **what}} if part else {**items[k], **what}
            return c.with_data(title=titles.to_note(items))
        self.asked.emit(words, change, f"title {k} {' '.join(what)}")


def _without(c: seq.Clip, group: str) -> seq.Clip:
    return replace(c, settings=tuple(p for p in c.settings if seq.SETTINGS[p[0]].group != group))
