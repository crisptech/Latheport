"""Full speed for work that runs behind other windows. Windows 11 moves a program with no window in front to slow cores at a
low clock ("efficiency mode"): the same FFmpeg encode took 59.6 s instead of 18.0. A program can say no to that, for
itself or for one it started; what it starts does not inherit it. Priority is left alone."""

from __future__ import annotations

import subprocess
import sys


def full_speed(proc: subprocess.Popen | None = None) -> bool:
    """Keeps this process, or one it started, out of efficiency mode. False where that can't be done (another system, an
    older Windows, a program that has ended): it then runs as Windows sees fit."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetProcessInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        handle = k32.GetCurrentProcess() if proc is None else int(proc._handle)
        state = (wintypes.ULONG * 3)(1, 1, 0)  # version 1; we decide about execution speed (1); throttled: no (0)
        return bool(k32.SetProcessInformation(handle, 4, state, ctypes.sizeof(state)))  # 4: ProcessPowerThrottling
    except (AttributeError, OSError, TypeError, ValueError):
        return False
