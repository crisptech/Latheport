"""Where the keyboard is: a ring round the button, tick box or slider that Tab (or an arrow) moved to, in the text's
colour, so it is seen on a filled button too. A click doesn't draw it, as in Windows' own programs. One ring for every
window, over whatever style a window has."""

from __future__ import annotations

import ctypes

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QAbstractSlider,
    QApplication,
    QCheckBox,
    QTabBar,
    QWidget,
)

from . import theme

KINDS = (QAbstractButton, QAbstractSlider, QTabBar)  # boxes to type in and lists show it themselves
WIDTH, AWAY = 2.0, 3  # how wide, and how far out from the button's edge


class Ring(QWidget):
    """Made for one widget and gone with the next one: a sibling over it (Qt's own QFocusFrame moves between windows
    behind Python's back), or a child of an outer box where the widget's own would cut it off."""

    def __init__(self, target: QWidget) -> None:
        self.target = target
        self.boxes = [target]  # whose moves move it
        home = target.parentWidget()
        while (not home.isWindow() and not isinstance(home.parentWidget(), QAbstractScrollArea)
               and not home.rect().contains(self._around(home))):
            self.boxes.append(home)
            home = home.parentWidget()
        super().__init__(home)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        for w in self.boxes:
            w.installEventFilter(self)
        self.follow()

    def _around(self, home: QWidget) -> QRect:
        w = self.target
        box = QRect(w.mapTo(home, QPoint(0, 0)), w.size())
        if isinstance(w, QCheckBox):  # its words, not the rest of the line
            box.setWidth(min(box.width(), w.sizeHint().width() + 4))
        return box.adjusted(-AWAY, -AWAY, AWAY, AWAY)

    def follow(self) -> None:
        self.setGeometry(self._around(self.parentWidget()))
        self.setVisible(self.target.isVisible())
        self.raise_()

    def eventFilter(self, o, e) -> bool:
        if e.type() in (QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide):
            self.follow()
        return False

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(theme.THEME["text"]), WIDTH))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(WIDTH / 2, WIDTH / 2, -WIDTH / 2, -WIDTH / 2), 9, 9)


def pressing() -> bool:
    """Whether a mouse button is down. Qt goes on thinking so after Windows moved a window by its header (it never sees
    the button come up), until the mouse moves again; so there Windows is asked."""
    if QGuiApplication.mouseButtons() == Qt.NoButton:
        return False
    if QGuiApplication.platformName() != "windows":
        return True
    return any(ctypes.windll.user32.GetAsyncKeyState(key) & 0x8000 for key in (1, 2, 4))


class Watch(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self.ring: Ring | None = None
        app.focusChanged.connect(self.moved)

    def moved(self, old: QWidget | None, new: QWidget | None) -> None:
        ring, self.ring = self.ring, None
        if ring is not None and shiboken6.isValid(ring):  # else it went with its window
            ring.hide()
            ring.deleteLater()
        if (isinstance(new, KINDS) and not new.isWindow() and old is not None and old.window() is new.window()
                and not pressing()):
            self.ring = Ring(new)


def watch(app: QApplication) -> None:
    """Once for the program, however often the theme is applied."""
    if app.findChild(Watch, options=Qt.FindDirectChildrenOnly) is None:
        Watch(app)


def shown_on(w: QWidget) -> bool:
    app = QApplication.instance()
    watching = app.findChild(Watch, options=Qt.FindDirectChildrenOnly) if app is not None else None
    ring = watching.ring if watching is not None else None
    return ring is not None and shiboken6.isValid(ring) and ring.target is w and ring.isVisible()
