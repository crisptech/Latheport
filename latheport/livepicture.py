"""A moving picture painted by Qt: for a camera and for the visualizer where reelport has no window to draw into (Mac and
Linux, and the tests). `Feed` asks for the pictures one after another on a thread of its own, since each call waits for
the next one, and hands the newest over to the window's thread; what comes while that one is busy is left out."""
from __future__ import annotations

import threading
from collections.abc import Callable

import reelport
from PySide6.QtCore import QObject, QRect, QSize, Qt, Signal, Slot
from PySide6.QtGui import QImage


def fitted(box: QRect, w: int, h: int) -> QRect:
    """Where a `w` x `h` picture goes in `box`: as large as fits, in the middle."""
    size = QSize(w, h).scaled(box.size(), Qt.KeepAspectRatio)
    r = QRect(box.topLeft(), size)
    r.moveCenter(box.center())
    return r


class Feed(QObject):
    """`take()` gives the next picture (width, height, BGRA octets) and may wait for it; it is asked while `wanted()` says so
    (both are called on the feed's thread). `changed` comes on the thread that made the feed, with `image` the picture."""
    changed = Signal()
    _came = Signal()

    def __init__(self, take: Callable[[], tuple[int, int, bytes | memoryview]], wanted: Callable[[], bool], parent: QObject | None = None):
        super().__init__(parent)
        self.image: QImage | None = None
        self.shown = 0  # pictures handed over so far
        self._take, self._wanted = take, wanted
        self._lock = threading.Lock()
        self._next: tuple[int, int, bytes | memoryview] | None = None
        self._over = False
        self._look = threading.Event()
        self._came.connect(self._arrived, Qt.QueuedConnection)
        self._thread = threading.Thread(target=self._run, name="live picture", daemon=True)
        self._thread.start()

    def kick(self) -> None:
        """Something changed: `wanted` is asked again now."""
        self._look.set()

    def _run(self) -> None:
        while not self._over:
            self._look.clear()
            if not self._wanted():
                self._look.wait(0.2)
                continue
            try:
                picture = self._take()
            except (reelport.ReelportError, OSError):  # gone, closed or late: whoever opened it finds out why
                self._look.wait(0.2)
                continue
            with self._lock:
                told, self._next = self._next is not None, picture
            if not told and not self._over:
                self._came.emit()

    @Slot()
    def _arrived(self) -> None:
        with self._lock:
            picture, self._next = self._next, None
        if picture is None or self._over:
            return
        w, h, data = picture
        self.image = QImage(data, w, h, 4 * w, QImage.Format_RGB32)  # (it keeps `data`)
        self.shown += 1
        self.changed.emit()

    def stop(self) -> None:
        """No more pictures: returns once the thread has ended (the call it waits in gives up after 2 s at most)."""
        self._over = True
        self._look.set()
        if self._thread is not threading.current_thread():
            self._thread.join(5.0)
        self.image = None
