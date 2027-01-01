"""Reading the screen's pixels: a rectangle of the desktop, in real pixels, as Windows composes it (GDI's BitBlt
from the screen, with layered windows included). Latheport's own overlay is left out of every grab by Windows
(SetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE), so the loupe and the pick see what is under it, at the
moment of the click.

No NumPy here unless grab() is asked for an array (tests, measurements): the overlay reads QImages and single
pixels, so picking never loads it (NumPy's start-up commits about 32 MB of private memory per CPU thread)."""

from __future__ import annotations

import contextlib
import ctypes
import sys

from .screens import per_monitor_aware

SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]


class Grabber:
    """Grabs rectangles of the screen into one reused bitmap (the loupe asks for one each time the pointer moves).
    Not thread-safe: one per thread."""

    def __init__(self):
        self.size = (0, 0)
        self._dc = self._bmp = self._old = None
        self._bits = None
        if sys.platform == "win32":
            self.gdi32, self.user32 = ctypes.windll.gdi32, ctypes.windll.user32
            for f in (self.gdi32.CreateCompatibleDC, self.gdi32.SelectObject, self.user32.GetDC):
                f.restype = ctypes.c_void_p
            self.gdi32.CreateDIBSection.restype = ctypes.c_void_p
            self.gdi32.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                                    ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint32]
            self.gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self.gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
            self.gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
            self.gdi32.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
            self.user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    def _ensure(self, w: int, h: int) -> None:
        if self.size == (w, h) and self._bmp:
            return
        self.close()
        info = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # top-down BGRA
        bits = ctypes.c_void_p()
        self._dc = self.gdi32.CreateCompatibleDC(None)
        self._bmp = self.gdi32.CreateDIBSection(self._dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
        if not self._dc or not self._bmp:
            self.close()
            raise OSError("couldn't make a bitmap to read the screen into")
        self._old = self.gdi32.SelectObject(self._dc, self._bmp)
        self._bits = bits.value
        self.size = (w, h)

    def _blit(self, x: int, y: int, w: int, h: int):
        """Copies the desktop's rectangle into the bitmap; its BGRA bytes, top row first."""
        if sys.platform != "win32":
            raise OSError("reading the screen is only done on Windows here")
        self._ensure(w, h)
        with per_monitor_aware():
            screen = self.user32.GetDC(None)
            try:
                ok = self.gdi32.BitBlt(self._dc, 0, 0, w, h, screen, x, y, SRCCOPY | CAPTUREBLT)
            finally:
                self.user32.ReleaseDC(None, screen)
        if not ok:
            raise OSError("couldn't read the screen")
        return (ctypes.c_uint8 * (w * h * 4)).from_address(self._bits)

    def grab(self, x: int, y: int, w: int, h: int):
        """Desktop pixels from (x, y), w by h, as an (h, w, 3) uint8 RGB NumPy array. Parts off every monitor are
        black."""
        import numpy as np
        bgra = np.frombuffer(self._blit(x, y, w, h), dtype=np.uint8).reshape(h, w, 4)
        return bgra[:, :, 2::-1].copy()

    def grab_image(self, x: int, y: int, w: int, h: int):
        """The same pixels as a QImage of its own (RGB32), for the loupe."""
        from PySide6.QtGui import QImage
        return QImage(bytes(self._blit(x, y, w, h)), w, h, 4 * w, QImage.Format_RGB32).copy()

    def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        b, g, r = self._blit(x, y, 1, 1)[:3]
        return int(r), int(g), int(b)

    def close(self) -> None:
        if self._dc:
            if self._old:
                self.gdi32.SelectObject(self._dc, self._old)
            if self._bmp:
                self.gdi32.DeleteObject(self._bmp)
            self.gdi32.DeleteDC(self._dc)
        self._dc = self._bmp = self._old = self._bits = None
        self.size = (0, 0)

    def __del__(self):
        with contextlib.suppress(Exception):  # at exit, GDI may be gone already
            self.close()


def exclude_from_capture(hwnd: int, on: bool = True) -> bool:
    """Leave this window out of every screen grab (Windows 10 2004 and later); False when Windows refused."""
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    return bool(user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(hwnd)), WDA_EXCLUDEFROMCAPTURE if on else WDA_NONE))
