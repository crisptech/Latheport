"""The player's window where reelport has none of its own (off Windows): a Qt window that paints the pictures
reelport hands over (RP_HOST_FRAMES), with the bar, the panels and the menus' windows as its children, for a system
may refuse to place windows that aren't (Wayland). Its keys, clicks and drops go to the player as reelport's INPUT
events do on Windows. LATHEPORT_QT_PLAYER=1 uses it on Windows too, so that it is tested there."""

from __future__ import annotations

import os
import sys

import reelport
from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QWidget

FIRST = (960, 540)  # the window before the first picture says its size
LARGEST = 0.8  # of the screen's free area, for a video's own size
SMALLEST = (360, 200)
LETTERS = {ord(c): ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"}
# Qt's keys as Windows' virtual keys, which the player's key() takes (they come so from reelport's window)
KEYS = {Qt.Key_Backspace: 0x08, Qt.Key_Return: 0x0D, Qt.Key_Enter: 0x0D, Qt.Key_Escape: 0x1B, Qt.Key_PageUp: 0x21,
        Qt.Key_PageDown: 0x22, Qt.Key_End: 0x23, Qt.Key_Home: 0x24, Qt.Key_Left: 0x25, Qt.Key_Up: 0x26,
        Qt.Key_Right: 0x27, Qt.Key_Down: 0x28, Qt.Key_Delete: 0x2E, Qt.Key_Equal: 0xBB, Qt.Key_Plus: 0xBB,
        Qt.Key_Comma: 0xBC, Qt.Key_Less: 0xBC, Qt.Key_Minus: 0xBD, Qt.Key_Period: 0xBE, Qt.Key_Greater: 0xBE,
        Qt.Key_BracketLeft: 0xDB, Qt.Key_BraceLeft: 0xDB, Qt.Key_BracketRight: 0xDD, Qt.Key_BraceRight: 0xDD,
        Qt.Key_MediaNext: 0xB0, Qt.Key_MediaPrevious: 0xB1, Qt.Key_MediaPlay: 0xB3, Qt.Key_MediaTogglePlayPause: 0xB3,
        Qt.Key_MediaPause: 0xB3}
SHIFT, CTRL, ALT = 1, 2, 4


def wanted() -> bool:
    """Whether the player's window is this one: always off Windows, where reelport opens none."""
    return sys.platform != "win32" or os.environ.get("LATHEPORT_QT_PLAYER") == "1"


def virtual_key(key: int) -> int:
    """Windows' virtual key for one of Qt's keys (0: none the player knows)."""
    return KEYS.get(key) or LETTERS.get(int(key), 0)


class Waiting(QObject):
    """`ready` whenever a new picture waits in a session opened with host_frames: reelport's frame event watched by
    this thread's event loop (a Windows event, elsewhere a file descriptor)."""
    ready = Signal()

    def __init__(self, session: reelport.Player, parent: QObject | None = None):
        super().__init__(parent)
        handle = session.frames_event
        if sys.platform == "win32":
            import shiboken6
            from PySide6.QtCore import QWinEventNotifier
            # PySide6 takes the HANDLE as a pointer, not an int
            self.notifier = QWinEventNotifier(shiboken6.VoidPtr(handle))
        else:
            from PySide6.QtCore import QSocketNotifier
            self.notifier = QSocketNotifier(handle, QSocketNotifier.Type.Read)
        # activated(HANDLE) can't reach Python (no conversion for HANDLE): signal to signal, the argument dropped
        self.notifier.activated.connect(self.ready)
        self.notifier.setEnabled(True)

    def stop(self) -> None:
        self.notifier.setEnabled(False)


class VideoWindow(QWidget):
    """The window itself. `player` is set by the Player it is given to; before that it only paints."""

    def __init__(self, session: reelport.Player):
        super().__init__(None, Qt.Window)
        self.setObjectName("playerWindow")
        self.setWindowTitle("Latheport")
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAcceptDrops(True)
        self.setMinimumSize(*SMALLEST)
        self.resize(*FIRST)
        self.session = session
        self.player = None
        self.image: QImage | None = None
        self.seconds = 0.0  # the picture's time
        self.taken = 0  # pictures taken so far
        self.sized = False  # the window has taken a video's size (later files keep the window as it is)
        self._size: tuple[int, int] | None = None
        self.was_maximised = False
        self.waiting = Waiting(session, self)
        self.waiting.ready.connect(self.take)
        QTimer.singleShot(0, self.take)  # one that came before the notifier

    # ---- the pictures ----
    def take(self) -> None:
        """The newest picture, copied straight into an image of its own (the one copy on the processor)."""
        s = self.session
        if s.closed:
            return
        for _ in range(3):
            if self._size is None:
                peek = s.take_frame_into(None)
                if peek is None:
                    return
                self._size = (peek.width, peek.height)
            image = QImage(*self._size, QImage.Format_RGB32)
            got = s.take_frame_into(image.bits())
            if got is None:
                return
            if got.copied and (got.width, got.height) == self._size:
                self.image, self.seconds = image, got.pts
                self.taken += 1
                self.fit_video()
                self.update()
                return
            size = (got.width, got.height)
            if got.copied:  # a smaller one, in rows of its own width
                self.image = QImage(image.constBits(), *size, size[0] * 4, QImage.Format_RGB32).copy()
                self.seconds = got.pts
                self.taken += 1
                self._size = size
                self.update()
                return
            self._size = size

    def fit_video(self) -> None:
        """The first video's own size, as far as the screen has room."""
        if self.sized or self.isFullScreen() or self.isMaximized():
            return
        shape = self.shape()
        if shape is None:
            return
        self.sized = True
        room = self.screen().availableGeometry()
        dpr = self.devicePixelRatioF()
        w, h = shape[0] / dpr, shape[1] / dpr
        k = min(1.0, room.width() * LARGEST / w, room.height() * LARGEST / h)
        k = max(k, min(1.0, SMALLEST[0] / w)) if w * k < SMALLEST[0] else k
        w, h = max(SMALLEST[0], round(w * k)), max(SMALLEST[1], round(h * k))
        middle = self.geometry().center()
        self.resize(w, h)
        if QGuiApplication.platformName() != "wayland":  # (a system that places windows itself)
            at = QRect(0, 0, w, h)
            at.moveCenter(middle)
            self.move(max(room.left(), min(at.left(), room.right() - w)), max(room.top(), min(at.top(), room.bottom() - h)))

    def shape(self) -> tuple[int, int] | None:
        """The size the video shows at, from the session, else its picture's."""
        try:
            st = self.session.stats()
            w, h = int(st.get("display_width") or 0), int(st.get("display_height") or 0)
        except (reelport.ReelportError, AttributeError, TypeError, ValueError):
            w = h = 0
        if w > 0 and h > 0:
            return w, h
        return (self.image.width(), self.image.height()) if self.image is not None else None

    def frame_lift(self, lift: int) -> int:
        """`lift` pixels up from this window's bottom, in the picture's own pixels up from its bottom (the subtitles
        are drawn into it)."""
        at = self.picture_rect()
        if self.image is None or at.height() <= 0:
            return 0
        over = lift - (self.height() - at.bottom() - 1)
        return max(0, round(over * self.image.height() / at.height()))

    def picture_rect(self) -> QRect:
        """Where the picture shows: as large as fits, its shape kept, in the middle."""
        if self.image is None:
            return QRect()
        size = self.image.size().scaled(self.size(), Qt.KeepAspectRatio)
        return QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2, size.width(), size.height())

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        at = self.picture_rect()
        if self.image is None or at.size() != self.size():
            p.fillRect(self.rect(), Qt.black)
        if self.image is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform, self.image.size() != at.size() * self.devicePixelRatioF())
            p.drawImage(at, self.image)
        p.end()

    def resizeEvent(self, e) -> None:
        dpr = self.devicePixelRatioF()
        if not self.session.closed:
            try:
                self.session.frames_size(round(self.width() * dpr), round(self.height() * dpr))
            except reelport.ReelportError:
                pass
        if self.player is not None:
            self.player.place()

    # ---- the window ----
    def showEvent(self, e) -> None:
        if self.player is not None:
            QTimer.singleShot(0, self.player.place)

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == e.Type.WindowStateChange and self.player is not None:
            self.player.fullscreen_is(self.isFullScreen())
            self.player.place()

    def set_fullscreen(self, on: bool) -> None:
        if on == self.isFullScreen():
            return
        if on:
            self.was_maximised = self.isMaximized()
            self.showFullScreen()
        elif self.was_maximised:
            self.showMaximized()
        else:
            self.showNormal()

    def set_on_top(self, on: bool) -> None:
        """Above other windows (the mini player). Changing the flag hides a window: it is shown again."""
        shown = self.isVisible()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        if shown:
            self.show()

    def closeEvent(self, e) -> None:
        e.accept()
        if self.player is not None:
            self.player.finish()

    def stop(self) -> None:
        self.waiting.stop()
        self.player = None
        self.hide()

    # ---- input, as reelport's window would send it ----
    def keyPressEvent(self, e) -> None:
        p = self.player
        if p is None:
            return
        if e.key() == Qt.Key_Space:  # (reelport's own, in its window)
            if not e.isAutoRepeat():
                p.activity()
                p.toggle()
            return
        vk = virtual_key(e.key())
        if not vk:
            super().keyPressEvent(e)
            return
        m = e.modifiers()
        p.key(vk, (SHIFT if m & Qt.ShiftModifier else 0) | (CTRL if m & Qt.ControlModifier else 0)
              | (ALT if m & Qt.AltModifier else 0))

    def mousePressEvent(self, e) -> None:
        self.setFocus()
        if self.player is not None:
            self.player.activity()

    def mouseDoubleClickEvent(self, e) -> None:
        if self.player is not None and e.button() == Qt.LeftButton:
            self.player.toggle_fullscreen()

    def mouseMoveEvent(self, e) -> None:
        if self.player is not None:
            self.player.activity()

    def wheelEvent(self, e) -> None:
        if self.player is not None:
            self.player.wheel(e.angleDelta().y() / 120)

    def contextMenuEvent(self, e) -> None:
        if self.player is not None:
            self.player.show_menu(e.globalPos())

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        got = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if got and self.player is not None:
            e.acceptProposedAction()
            self.player.open_dropped(got)
