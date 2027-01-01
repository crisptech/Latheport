"""What the sound editor's and the multitrack window's tool bars share: a row of their own under the file's, in groups
with a line between them, drawn signs on what plays and records, and the time in figures big enough to read. Also the marker of the time, and what scrolls (with the video editor)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QScrollBar, QToolButton, QWidget

from .. import theme
from ..photo import icons as drawn
from ..video.icons import icon

drawn.LINES["video record"] = '<circle class="f" cx="10" cy="10" r="5.200"/>'
SIGN = 18


def tool(bar: QHBoxLayout, text: str, tip: str, slot: Callable, check: bool = False, sign: str = "") -> QToolButton:
    b = QToolButton()
    b.setObjectName("tool")
    b.setText(text)
    b.setToolTip(tip)
    if len(text) < 2:
        b.setAccessibleName(tip.split(" (")[0])
    b.setCheckable(check)
    b.clicked.connect(lambda _c=False: slot())
    b.sign = sign
    if sign and text:
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setProperty("signed", True)
    bar.addWidget(b)
    return b


def divider(bar: QHBoxLayout) -> None:
    line = QWidget()
    line.setObjectName("divider")
    line.setAttribute(Qt.WA_StyledBackground)
    line.setFixedSize(1, 20)
    bar.addSpacing(7)
    bar.addWidget(line)
    bar.addSpacing(7)


def row() -> tuple[QWidget, QHBoxLayout]:
    """The tools' row."""
    w = QWidget()
    w.setObjectName("tools")
    w.setAttribute(Qt.WA_StyledBackground)
    bar = QHBoxLayout(w)
    bar.setContentsMargins(10, 5, 10, 5)
    bar.setSpacing(2)
    return w, bar


def times(bar: QHBoxLayout) -> tuple[QLabel, QLabel]:
    """Where the cursor or the playing is, and how long it all is."""
    now, whole = QLabel("0:00.000"), QLabel("0:00.0")
    now.setObjectName("time")
    now.setAccessibleName("Time")
    now.setMinimumWidth(76)
    now.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    now.setToolTip("The cursor, or what is heard while it plays")
    whole.setObjectName("length")
    whole.setAccessibleName("Length")
    whole.setMinimumWidth(48)
    whole.setToolTip("How long it is")
    bar.addWidget(now)
    bar.addSpacing(8)
    bar.addWidget(whole)
    return now, whole


def steady(b: QToolButton, *texts: str) -> None:
    """As wide as its widest word, so that what is beside it stays put when Play becomes Stop."""
    was, wide = b.text(), 0
    b.setMinimumWidth(0)
    for t in texts:
        b.setText(t)
        wide = max(wide, b.sizeHint().width())
    b.setText(was)
    b.setMinimumWidth(wide)


def turn(b: QToolButton, text: str, sign: str) -> None:
    """Another word and sign on a button."""
    if (b.text(), b.sign) != (text, sign):
        b.setText(text)
        b.sign = sign
        draw(b)


def draw(b: QToolButton) -> None:
    t = theme.THEME
    b.setIconSize(QSize(SIGN, SIGN))
    b.setIcon(icon(b.sign, t["error" if b.sign == "record" else "text"], SIGN, dim=t["muted"]))


def draw_all(win: QWidget) -> None:
    for b in win.findChildren(QToolButton, "tool"):
        if getattr(b, "sign", ""):
            draw(b)


def flag(p: QPainter, x: float) -> None:
    """The marker of the time, on a ruler: the part to take hold of."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(theme.TIME))
    p.drawPolygon(QPolygonF([QPointF(x - 6, 3), QPointF(x + 6, 3), QPointF(x + 6, 11), QPointF(x, 18), QPointF(x - 6, 11)]))
    p.restore()


def time_line(p: QPainter, x: float, top: int, bottom: int, faint: bool = False) -> None:
    """Its line through the tracks; `faint` where the cursor waits while something plays."""
    p.setPen(QPen(QColor(theme.THEME["muted"] if faint else theme.TIME), 1 if faint else 2))
    p.drawLine(int(x), top, int(x), bottom)


def furthest(shown: float, n: float) -> float:
    """The last place to scroll to: the end in the middle of the window, or the start when all of it fits."""
    return 0.0 if shown >= n else n - shown / 2


def along_style(t: dict) -> str:
    return (f" QScrollBar#along {{ background: {t['bg']}; height: 14px; border: none; border-top: 1px solid {t['border']}; margin: 0; }}"
            f" QScrollBar#along::handle {{ background: {t['muted']}; border-radius: 4px; min-width: 32px; margin: 3px 4px 2px 4px; }}"
            f" QScrollBar#along::handle:hover, QScrollBar#along::handle:pressed {{ background: {t['text']}; }}"
            " QScrollBar#along::handle:disabled { background: transparent; }"
            " QScrollBar#along::add-line, QScrollBar#along::sub-line { width: 0; border: none; }"
            " QScrollBar#along::add-page, QScrollBar#along::sub-page { background: none; }")


class Along(QScrollBar):
    """The bar under a timeline. The view says what it shows; `slid` says where it is wanted instead."""
    slid = Signal(float)
    STEPS = 2 ** 30  # of the whole length, however long or short that is

    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setObjectName("along")
        self.setAccessibleName("Scroll through time")
        self.setToolTip("Scroll through time (or the mouse wheel)")
        self.setFocusPolicy(Qt.NoFocus)
        self.unit = 1.0
        self.valueChanged.connect(lambda v: self.slid.emit(v * self.unit))

    def show_view(self, start: float, shown: float, last: float) -> None:
        """`last`: the furthest start there is to scroll to."""
        if self.isSliderDown():
            return
        last = max(last, start)
        self.unit = max(last + shown, 1e-9) / self.STEPS
        self.blockSignals(True)
        self.setRange(0, round(last / self.unit))
        self.setPageStep(max(1, round(shown / self.unit)))
        self.setSingleStep(max(1, round(shown / self.unit / 10)))
        self.setValue(round(start / self.unit))
        self.blockSignals(False)
        self.setEnabled(last > 0)


class Pull(QTimer):
    """A drag along a view: `to(x)` at every move, and while it is held past an edge the view slides on under it."""

    def __init__(self, view: QWidget, to: Callable[[float], None]):
        super().__init__(view)
        self.view, self.to, self.x = view, to, 0.0
        self.setInterval(30)
        self.timeout.connect(self._on)

    def _over(self) -> float:
        return self.x if self.x < 0 else max(0.0, self.x - self.view.width())

    def at(self, x: float) -> None:
        self.x = x
        if not self._over():
            self.stop()
        elif not self.isActive():
            self.start()
        self.to(min(max(x, 0), self.view.width()))

    def _on(self) -> None:
        most = self.view.width() / 10
        self.view.slide(min(max(self._over() / 3, -most), most))
        self.to(min(max(self.x, 0), self.view.width()))


def style_for(t: dict) -> str:
    return (f" QWidget#tools {{ background: {t['surface']}; border-top: 1px solid {t['border']}; border-bottom: 1px solid {t['border']}; }}"
            f" QWidget#divider {{ background: {t['border']}; }}"
            f" QToolButton#tool {{ font-size: 9.5pt; color: {t['text']}; background: transparent; padding: 3px 7px;"
            f" border: 1px solid transparent; border-radius: 6px; }}"
            " QToolButton#tool[signed=\"true\"] { padding-right: 0; }"  # Qt leaves room of its own after the word
            f" QToolButton#tool:hover {{ background: {t['accent_soft']}; }}"
            f" QToolButton#tool:pressed {{ color: {t['accent']}; background: {t['accent_soft']}; }}"
            f" QToolButton#tool:checked {{ background: {t['accent_soft']}; border-color: {t['accent']}; }}"
            f" QToolButton#tool:disabled {{ color: {t['muted']}; }}"
            " QToolButton#tool::menu-indicator { image: none; width: 0; }"
            + along_style(t) +
            f" QLabel#time {{ font-size: 12pt; font-weight: 600; color: {t['text']}; background: transparent; }}"
            f" QLabel#length {{ font-size: 9.5pt; color: {t['muted']}; background: transparent; }}"
            f" QLabel#title {{ font-size: 9.5pt; color: {t['text']}; font-weight: 600; background: transparent; }}"
            f" QLabel#status {{ font-size: 9pt; font-weight: 400; color: {t['muted']}; background: {t['bg']};"
            f" border-top: 1px solid {t['border']}; }}")
