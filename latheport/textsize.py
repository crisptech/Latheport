"""Windows' own text size (Settings > Accessibility > Text size): Latheport's windows grow by it, words, buttons and
icons alike, so nothing is cut off. As far as the screen has room: the editors need NEED of it.

follow() goes before the QApplication is made (Qt reads its scale once); at 100 % it is one look in the registry."""

from __future__ import annotations

import os
import sys

NEED = (1000.0, 640.0)  # the room the largest window's smallest size needs, in logical pixels
SCALE = "QT_SCALE_FACTOR"
_factor = 1.0
_ours = False  # SCALE is set by follow(), not by someone


def factor() -> float:
    """What Qt's units are multiplied by on top of the screen's own scale."""
    return _factor


def wanted(percent: float, space: tuple[float, float] | None) -> float:
    grown = max(1.0, min(2.25, percent / 100))
    if space is not None:
        grown = min(grown, max(1.0, min(space[0] / NEED[0], space[1] / NEED[1])))
    return round(grown, 2)


def windows_percent() -> int:
    if sys.platform != "win32":
        return 100
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Accessibility") as key:
            return int(winreg.QueryValueEx(key, "TextScaleFactor")[0])
    except (OSError, ValueError, TypeError):
        return 100


def room() -> tuple[float, float] | None:
    """The main screen without the taskbar, in logical pixels."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    r = wintypes.RECT()
    if not user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
        return None
    k = (user32.GetDpiForSystem() or 96) / 96
    return (r.right - r.left) / k, (r.bottom - r.top) / k


def follow() -> None:
    global _factor, _ours
    made = sys.modules.get("PySide6.QtCore")
    if made is not None and made.QCoreApplication.instance() is not None:
        return
    if SCALE in os.environ:
        return
    percent = windows_percent()
    if percent <= 100:
        return
    grown = wanted(percent, room())
    if grown > 1.0:
        _factor, _ours = grown, True
        os.environ[SCALE] = str(grown)


def made() -> None:
    """The QApplication is there and has read the scale: programs this one opens are not to grow by it."""
    global _ours
    if _ours:
        _ours = False
        os.environ.pop(SCALE, None)
