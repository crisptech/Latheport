"""WinDirStat 2.x has no command-line export, so its scan is timed from outside. Started with the folder, it first
asks whether to run elevated: the probe answers No (as diskport and WizTree run, not as administrator), starts the
clock at that click, then reads the main window's title and status bar every 20 ms. Each change is printed with its
time, so what "finished" looks like can be checked by eye; the scan counts as done at the last change before the
text stays the same for SETTLE seconds. The process is ended through its own handle.

    python benchmarks/space/wds_probe.py WINDIRSTAT.EXE FOLDER [SETTLE_S]
"""

import ctypes
import subprocess
import sys
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
BM_CLICK = 0x00F5


def _text(h):
    n = user32.GetWindowTextLengthW(h)
    b = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(h, b, n + 1)
    c = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, c, 256)
    return c.value, b.value


def _windows(pid):
    out = []

    def each(h, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(h):
            out.append(h)
        return True

    user32.EnumWindows(EnumProc(each), 0)
    return out


def _children(h):
    kids = []
    user32.EnumChildWindows(h, EnumProc(lambda k, _: kids.append(k) or True), 0)
    return kids


def _answer_no(pid, limit=20.0):
    """Click No on the elevation question; True once clicked."""
    end = time.perf_counter() + limit
    while time.perf_counter() < end:
        for top in _windows(pid):
            if _text(top)[0] == "#32770":
                for k in _children(top):
                    if _text(k) == ("Button", "&No"):
                        user32.SendMessageW(k, BM_CLICK, 0, 0)
                        return True
        time.sleep(0.01)
    return False


def _state(pid):
    """The main window's title and its status bar's text."""
    parts = []
    for top in _windows(pid):
        cls, title = _text(top)
        if cls.startswith(("WdsWindow", "Afx")):
            parts.append(title)
            parts += [t for c, t in map(_text, _children(top)) if "statusbar" in c.lower() and t]
    return " | ".join(parts)


def run(exe, folder, settle=3.0, limit=600.0):
    """(seconds from the No click to the last change, [(t, text)])."""
    proc = subprocess.Popen([exe, folder])
    try:
        if not _answer_no(proc.pid):
            raise RuntimeError("WinDirStat's elevation question never came")
        t0 = time.perf_counter()
        seen, last, changed = [], None, t0
        while time.perf_counter() - t0 < limit:
            now = time.perf_counter()
            cur = _state(proc.pid)
            if cur != last:
                seen.append((round(now - t0, 3), cur))
                last, changed = cur, now
            elif cur and now - changed > settle:
                break
            time.sleep(0.02)
        return round(changed - t0, 3), seen
    finally:
        proc.terminate()  # this process only, by its own handle
        proc.wait(10)



def timed(exe, folder, limit=600.0):
    """(seconds from the No click to the end of the scan, seconds the title said Scanning): the scan is over when
    the title, having said "Scanning", no longer does."""
    proc = subprocess.Popen([exe, folder])
    try:
        if not _answer_no(proc.pid):
            raise RuntimeError("WinDirStat's elevation question never came")
        t0 = time.perf_counter()
        began = None
        while time.perf_counter() - t0 < limit:
            title = _state(proc.pid)
            now = time.perf_counter()
            if "Scanning" in title and began is None:
                began = now
            elif began is not None and "Scanning" not in title and title:
                return now - t0, now - began
            time.sleep(0.005)
        raise RuntimeError("WinDirStat did not finish in time")
    finally:
        proc.terminate()
        proc.wait(10)


if __name__ == "__main__":
    exe, folder = sys.argv[1], sys.argv[2]
    settle = float(sys.argv[3]) if len(sys.argv) > 3 else 3.0
    took, seen = run(exe, folder, settle)
    for t, text in seen:
        print(f"{t:8.3f}  {text[-120:]}")
    print("last change at", took, "s")
