"""Number fields and lists as every window shows them: a number to type without arrows, and a list that says what goes in it
while it is empty."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QAbstractSpinBox, QListWidget, QTreeWidget

from .theme import THEME


def plain(*boxes: QAbstractSpinBox) -> None:
    """Boxes for a number to type (the arrow keys and the wheel step it), as wide of the edge as the lists around them."""
    for w in boxes:
        w.setObjectName("plain")  # the style takes the arrows out (NoButtons there leaves the number no room)
        w.lineEdit().setTextMargins(7, 0, 4, 0)


def draw_hint(view, words: str) -> None:
    """The words of an empty list, in its middle."""
    p = QPainter(view.viewport())
    p.setPen(QColor(THEME["muted"]))
    p.drawText(view.viewport().rect().adjusted(16, 0, -16, 0), Qt.AlignCenter | Qt.TextWordWrap, words)
    p.end()


class Filled(QListWidget):
    """A list; an empty one says what goes in it."""

    def __init__(self, hint: str = "") -> None:
        super().__init__()
        self.hint = hint

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.hint and not self.count():
            draw_hint(self, self.hint)


class Rows(QTreeWidget):
    """A list with columns; an empty one says why it is empty."""
    hint = ""

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.hint and not self.topLevelItemCount():
            draw_hint(self, self.hint)
