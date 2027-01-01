"""Keeps the PC from going to sleep during long work, and the screen on during a film.

    with awake.hold("Converting 12 files"): ...
    playing = awake.Hold("Playing a video", screen=True); ...; playing.release()

Windows: a power request (`powercfg /requests` lists it with its reason). macOS: caffeinate, part of the system.
Linux: the desktop's org.freedesktop.ScreenSaver, else nothing. Any thread may ask; a system that refuses changes
nothing else, and all of it ends with the process however that ends."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys

DISPLAY, SYSTEM = 0, 1  # POWER_REQUEST_TYPE


class Hold:
    """The PC stays awake (and the screen on, with `screen`) until release()."""

    def __init__(self, reason: str, screen: bool = False):
        self.reason, self.screen = reason, screen
        self._end = None
        with contextlib.suppress(Exception):  # sleep as usual where the system has no such thing, or refuses
            self._end = {"win32": _windows, "darwin": _mac}.get(sys.platform, _linux)(reason, screen)

    @property
    def held(self) -> bool:
        return self._end is not None

    def release(self) -> None:
        end, self._end = self._end, None
        if end is not None:
            with contextlib.suppress(Exception):
                end()


@contextlib.contextmanager
def hold(reason: str, screen: bool = False):
    h = Hold(reason, screen)
    try:
        yield h
    finally:
        h.release()


def _windows(reason: str, screen: bool):
    import ctypes
    from ctypes import wintypes

    class Context(ctypes.Structure):  # REASON_CONTEXT with a simple reason string
        _fields_ = [("Version", wintypes.ULONG), ("Flags", wintypes.DWORD), ("SimpleReasonString", wintypes.LPWSTR),
                    ("_rest", ctypes.c_void_p * 2)]  # (the union's other member is longer)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.PowerCreateRequest.restype = wintypes.HANDLE
    k.PowerCreateRequest.argtypes = [ctypes.POINTER(Context)]
    k.PowerSetRequest.argtypes = k.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.PowerCreateRequest(ctypes.byref(Context(0, 1, f"Latheport: {reason}")))
    if not h or h == wintypes.HANDLE(-1).value:
        return None
    kinds = [kind for kind in ((SYSTEM, DISPLAY) if screen else (SYSTEM,)) if k.PowerSetRequest(h, kind)]

    def end() -> None:
        for kind in kinds:
            k.PowerClearRequest(h, kind)
        k.CloseHandle(h)
    if not kinds:
        end()
        return None
    return end


def _mac(reason: str, screen: bool):
    # -w: it ends with this process, whatever happens to it
    p = subprocess.Popen(["/usr/bin/caffeinate", "-d" if screen else "-i", "-w", str(os.getpid())],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def end() -> None:
        p.terminate()
        p.wait(2)
    return end


def _linux(reason: str, screen: bool):
    """The desktop's inhibitor, which keeps the screen on and with it the PC awake; it ends with the connection."""
    from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        return None
    saver = QDBusInterface("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "org.freedesktop.ScreenSaver", bus)
    answer = saver.call("Inhibit", "Latheport", reason)
    if answer.type() != QDBusMessage.MessageType.ReplyMessage or not answer.arguments():
        return None
    cookie = answer.arguments()[0]

    def end() -> None:
        from PySide6.QtCore import QMetaType
        from PySide6.QtDBus import QDBusArgument
        number = QDBusArgument()
        number.add(cookie, QMetaType.Type.UInt.value)  # (a plain int would go as a signed one, which is refused)
        saver.call("UnInhibit", number)
    return end
