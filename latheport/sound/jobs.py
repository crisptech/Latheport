"""Slow work of the sound windows, off their thread."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal


class Cancelled(Exception):
    pass


class Maker(QThread):
    """New sound (or anything slow) made off the window's thread by `make(progress)`."""
    progress = Signal(float)
    made = Signal(object)
    failed = Signal(str)

    def __init__(self, make):
        super().__init__()
        self.make = make

    def _progress(self, f: float):
        if self.isInterruptionRequested():  # the window is closing
            raise Cancelled
        self.progress.emit(f)

    def run(self):
        try:
            self.made.emit(self.make(self._progress))
        except Cancelled:
            pass
        except Exception as e:  # noqa: BLE001 - a full disk, say: said in the window
            self.failed.emit(str(e) or type(e).__name__)
