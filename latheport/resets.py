"""A right-click (or the menu key) on a value offers to put it back to its default: "Reset to 0.0 dB".

`on(widget, default)` gives a slider, number, list, tick box or anything with a `now` and a `put` that menu. What it changes goes the
way a person's own change goes (the same signals), so Undo takes it back. A dialog (chrome.Dialog) gives it to every value in it that
has none yet, with what the dialog opened with as the default."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Any

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSlider,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QLabel,
    QMenu,
    QScrollBar,
    QWidget,
)

VALUES = (QAbstractSlider, QAbstractSpinBox, QComboBox, QCheckBox)
MARK = "resets"  # the property of a widget that has the menu
_NOTHING = object()


def _choose(w: QComboBox, v: Any) -> None:
    """As if a person had chosen it. A list that can be typed in goes by its words, another by its row."""
    i = w.findText(v) if isinstance(v, str) else v
    if i < 0:
        w.setEditText(v)
        w.lineEdit().editingFinished.emit()
        return
    w.setCurrentIndex(i)
    w.activated.emit(i)
    w.textActivated.emit(w.itemText(i))


def _click(w: QAbstractButton, on: bool) -> None:
    if w.isChecked() != on:
        w.click()


class Reset:
    """What one value goes back to, and how."""

    def __init__(self, w: QWidget, default: Any, now: Callable[[], Any] | None, put: Callable[[Any], None] | None,
                 words: str | Callable[[Any], str] | None, more: Callable[[QMenu], None] | None, show: Callable[[QMenu, QPoint], None] | None) -> None:
        self.w, self.more, self.show = w, more, show
        if isinstance(w, QComboBox):
            self.now = now or (w.currentText if w.isEditable() else w.currentIndex)
            self.put = put or (lambda v: _choose(w, v))
        elif isinstance(w, QAbstractButton):
            self.now, self.put = now or w.isChecked, put or (lambda v: _click(w, v))
        else:
            self.now, self.put = now or w.value, put or w.setValue
        self.words = words
        self.default = self.now() if default is _NOTHING else default

    def value(self) -> Any:
        return self.default() if callable(self.default) else self.default

    def same(self) -> bool:
        a, b = self.now(), self.value()
        if isinstance(self.w, QAbstractSpinBox) and not isinstance(b, (str, type(None))):
            return self.w.textFromValue(a) == self.w.textFromValue(b)
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            return len(a) == len(b) and all(math.isclose(x, y, abs_tol=0.002) if isinstance(x, (int, float)) else list(x) == list(y) for x, y in zip(a, b, strict=True))
        return math.isclose(a, b, abs_tol=1e-6) if isinstance(a, float) and isinstance(b, (int, float)) else a == b

    def said(self) -> str:
        """The default in words, as the control itself writes it."""
        v, w = self.value(), self.w
        if self.words is not None:
            return self.words(v) if callable(self.words) else self.words
        if isinstance(w, QAbstractSpinBox):
            return f"{w.prefix()}{w.textFromValue(v)}{w.suffix()}".strip()
        if isinstance(w, QComboBox):
            return v if isinstance(v, str) else w.itemText(v)
        if isinstance(w, QAbstractButton):
            return "on" if v else "off"
        return "" if isinstance(v, (list, tuple, type(None))) else str(v)

    def go(self) -> None:
        """Puts it back, as a step of its own for Undo: not part of the drag before it, nor of the next one."""
        apart = getattr(self.w.window(), "apart", lambda: None)
        apart()
        self.put(self.value())
        apart()

    def menu(self) -> QMenu:
        m = QMenu(self.w.window())
        said = self.said().replace("&", "&&")
        a = m.addAction(f"Reset to {said}" if said else "Reset", self.go)
        a.setEnabled(self.w.isEnabled() and not self.same())
        if self.more is not None:
            self.more(m)
        line = self.w.lineEdit() if isinstance(self.w, (QAbstractSpinBox, QComboBox)) else self.w if hasattr(self.w, "createStandardContextMenu") else None
        if line is not None:  # copy, paste and the rest of what a field to type in has
            m.addSeparator()
            m.usual = line.createStandardContextMenu()
            m.addActions(m.usual.actions())
            m.aboutToHide.connect(m.usual.deleteLater)
        m.aboutToHide.connect(m.deleteLater)  # later: what was clicked is heard after this
        return m

    def share(self, x: QWidget) -> None:
        """Right-clicking `x` (the value itself, or its name) opens the menu."""
        w = self.w
        if not x.property(MARK):
            x.setProperty(MARK, True)
            x.setContextMenuPolicy(Qt.CustomContextMenu)
            x.customContextMenuRequested.connect(lambda at: w.resets.ask(x.mapToGlobal(at)))

    def ask(self, at: QPoint) -> None:
        m = self.menu()
        self.show(m, at) if self.show is not None else m.popup(at)


def on(w: QWidget, default: Any = _NOTHING, *, also: Iterable[QWidget] = (), now: Callable[[], Any] | None = None,
       put: Callable[[Any], None] | None = None, words: str | Callable[[Any], str] | None = None, more: Callable[[QMenu], None] | None = None,
       show: Callable[[QMenu, QPoint], None] | None = None) -> Reset:
    """Gives `w` (and `also`: its name, its row) the menu. `default`: the value, or what gives it when asked; left out, as it is now.
    `now` and `put` read and set it where it isn't one of Qt's; `words` say the default; `more` adds to the menu; `show` opens it."""
    r = w.resets = Reset(w, default, now, put, words, more, show)
    for x in (w, *also):
        r.share(x)
    if isinstance(w, QComboBox) and w.isEditable():
        w.lineEdit().setContextMenuPolicy(Qt.NoContextMenu)  # its field leaves the click to the list
    return r


def row_of(w: QComboBox, data: Any) -> Callable[[], int]:
    """The default of a list by what its row stands for."""
    return lambda: max(0, w.findData(data))


def colour_words(c: Any) -> str:
    return QColor.fromRgbF(*(min(1.0, max(0.0, float(v))) for v in c[:3])).name().upper()


def all_in(window: QWidget) -> None:
    """The menu for every value in a window that has none, with its value now as the default; its name (a label's buddy) has it too."""
    names = {label.buddy(): label for label in window.findChildren(QLabel) if label.buddy() is not None}
    for kind in VALUES:
        for w in window.findChildren(kind):
            if not w.property(MARK) and not isinstance(w, QScrollBar):
                on(w, also=(names[w],) if w in names else ())
