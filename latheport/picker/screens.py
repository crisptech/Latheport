"""Where a pixel is: the monitors as Windows lays them out, and a point's place on the whole desktop and on its
monitor, always in real (physical) pixels.

Windows puts the main monitor's top-left corner at (0, 0) of the desktop; a monitor to its left or above has
negative coordinates. Each monitor has its own scaling (its DPI: 96 is 100%), but a program that is aware of
each monitor's DPI (Latheport is) sees every monitor at its real size in pixels, so the desktop is one plane of
real pixels and nothing here needs the scaling to locate a point. The scaling is kept to draw the overlay at the
right size and to say what it was when a pick was made.

The monitor's number is Windows' own, from its device name (\\\\.\\DISPLAY2 is 2), not the order Windows happens to
list the monitors in (which ChromaClick used, and which can change).
"""

from __future__ import annotations

import ctypes
import re
import sys
from dataclasses import dataclass

from .. import textsize


@dataclass(frozen=True)
class Monitor:
    number: int          # Windows' display number
    left: int            # its top-left corner on the desktop, real pixels (negative left of or above the main one)
    top: int
    width: int           # its size in real pixels
    height: int
    dpi: int = 96        # 96 is 100%, 144 is 150%
    primary: bool = False
    device: str = ""

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    @property
    def scale(self) -> float:
        return self.dpi / 96 * textsize.factor()

    @property
    def percent(self) -> int:
        return round(self.dpi * 100 / 96)

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True)
class Place:
    """A pixel's place: on the whole desktop, and on its monitor (number, position from its top-left corner)."""
    x: int
    y: int
    monitor: int
    mx: int
    my: int
    percent: int = 100  # that monitor's scaling when the place was taken

    def desktop_text(self) -> str:
        return f"{self.x}, {self.y}"

    def monitor_text(self) -> str:
        return f"{self.mx}, {self.my}"


def display_number(device: str, fallback: int) -> int:
    """2 for \\\\.\\DISPLAY2; the fallback for a name without a number."""
    m = re.search(r"DISPLAY(\d+)\s*$", device or "", re.IGNORECASE)
    return int(m.group(1)) if m else fallback


def locate(monitors: list[Monitor], x: int, y: int) -> Place | None:
    """The place of desktop pixel (x, y), or None when no monitor shows it (the gaps of an uneven layout)."""
    for m in monitors:
        if m.contains(x, y):
            return Place(x, y, m.number, x - m.left, y - m.top, m.percent)
    return None


def to_desktop(monitors: list[Monitor], number: int, mx: int, my: int) -> tuple[int, int] | None:
    """Monitor `number`'s pixel (mx, my) on the desktop, or None when there's no such monitor or pixel."""
    for m in monitors:
        if m.number == number:
            if 0 <= mx < m.width and 0 <= my < m.height:
                return m.left + mx, m.top + my
            return None
    return None


def bounds(monitors: list[Monitor]) -> tuple[int, int, int, int]:
    """The whole desktop's rectangle (left, top, width, height) in real pixels."""
    left = min(m.left for m in monitors)
    top = min(m.top for m in monitors)
    return left, top, max(m.right for m in monitors) - left, max(m.bottom for m in monitors) - top


def at_logical(m: Monitor, lx: float, ly: float) -> tuple[int, int]:
    """The desktop pixel under logical point (lx, ly) of a window covering monitor m exactly (what Qt gives a
    window's mouse events: real pixels divided by the scaling)."""
    return m.left + int(lx * m.scale), m.top + int(ly * m.scale)


def logical(m: Monitor, x: int, y: int) -> tuple[float, float]:
    """Desktop pixel (x, y) as a logical point of a window covering monitor m exactly (its top-left corner)."""
    return (x - m.left) / m.scale, (y - m.top) / m.scale


# ---------------------------------------------------------------- what Windows says

def per_monitor_aware():
    """A context manager that makes this thread aware of each monitor's DPI while it's inside (Latheport's windows
    already are; a test or a helper thread may not be), so Windows gives real pixels, not scaled ones."""
    import contextlib

    @contextlib.contextmanager
    def ctx():
        if sys.platform != "win32":
            yield
            return
        user32 = ctypes.windll.user32
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        old = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        try:
            yield
        finally:
            if old:
                user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
    return ctx()


def monitors() -> list[Monitor]:
    """The monitors now, as Windows lists them (real pixels, each with its DPI), the main one first."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes
    user32, shcore = ctypes.windll.user32, ctypes.windll.shcore

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    found: list[Monitor] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                   wintypes.LPARAM)

    def each(handle, _dc, _rect, _data):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            return True
        dx, dy = wintypes.UINT(96), wintypes.UINT(96)
        try:
            shcore.GetDpiForMonitor(handle, 0, ctypes.byref(dx), ctypes.byref(dy))  # MDT_EFFECTIVE_DPI
        except OSError:
            pass
        r = info.rcMonitor
        found.append(Monitor(display_number(info.szDevice, len(found) + 1), r.left, r.top, r.right - r.left,
                             r.bottom - r.top, int(dx.value) or 96, bool(info.dwFlags & 1), info.szDevice))
        return True

    callback = proc_type(each)
    with per_monitor_aware():
        user32.EnumDisplayMonitors(None, None, callback, 0)
    found.sort(key=lambda m: (not m.primary, m.number))
    return found


def cursor() -> tuple[int, int]:
    """The pointer's desktop pixel (real pixels)."""
    from ctypes import wintypes
    pt = wintypes.POINT()
    with per_monitor_aware():
        ctypes.windll.user32.GetPhysicalCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def move_cursor(x: int, y: int) -> None:
    with per_monitor_aware():
        ctypes.windll.user32.SetPhysicalCursorPos(int(x), int(y))


def place_window(hwnd: int, m: Monitor, topmost: bool = True) -> bool:
    """Puts a window exactly over monitor m, in real pixels (and above every other window when topmost)."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, wintypes.UINT]
    after = wintypes.HWND(-1 if topmost else 0)  # HWND_TOPMOST, a whole pointer wide (a bare -1 isn't)
    with per_monitor_aware():
        return bool(user32.SetWindowPos(int(hwnd), after, m.left, m.top, m.width, m.height, 0x0010))  # NOACTIVATE


def qt_screen(m: Monitor):
    """Qt's screen for monitor m. Qt names screens by model, not device, so it's told by place: on Windows Qt keeps
    each screen's top-left corner in real pixels."""
    from PySide6.QtGui import QGuiApplication
    screens_ = QGuiApplication.screens()
    for s in screens_:
        g = s.geometry()
        if (g.x(), g.y()) == (m.left, m.top):
            return s
    return QGuiApplication.screenAt(QGuiApplication.primaryScreen().geometry().center()) if not screens_ else min(
        screens_, key=lambda s: abs(s.geometry().x() - m.left) + abs(s.geometry().y() - m.top))
