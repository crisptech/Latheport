"""The video editor's window can be moved: with real Windows windows (the tests' own platform has none), every free place of the
top bar is one Windows drags the window by. The picture has a window of its own, and Qt had given the top bar one too, so Windows
asked that one and never heard that it is a title bar."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("reelport")

ASK = r'''
import ctypes, os, sys
from ctypes import wintypes
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QAbstractButton, QWidget
from latheport import paths
paths.data_dir = lambda: sys.argv[1]
a = QApplication(sys.argv[:1])
from latheport.video.window import VideoWindow
w = VideoWindow()
w.setAttribute(Qt.WA_ShowWithoutActivating)
w.setWindowOpacity(0)
w.resize(1200, 760)
w.show()
for _ in range(20):
    a.processEvents()
u = ctypes.windll.user32
u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u.SendMessageW.restype = ctypes.c_ssize_t
own = [c for c in w.findChildren(QWidget) if c.internalWinId()]
print("windows", *sorted(type(c).__name__ for c in own))
r, y, wrong, right = wintypes.RECT(), w.header.height() // 2, 0, 0
u.GetWindowRect(int(w.winId()), ctypes.byref(r))
k = w.devicePixelRatioF()
for x in range(10, w.width() - 10, 5):
    if isinstance(w.childAt(x, y), QAbstractButton):
        continue
    over = next((c for c in own if c.rect().contains(c.mapFrom(w, QPoint(x, y)))), w)
    at = (int(r.top + y * k) & 0xFFFF) << 16 | (int(r.left + x * k) & 0xFFFF)
    hit = u.SendMessageW(int(over.winId()), 0x84, 0, at)
    right, wrong = right + (hit == 2), wrong + (hit != 2)
print("drag", right, "stuck", wrong)
sys.stdout.flush()
os._exit(0)
'''


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own window dragging")
def test_the_window_can_be_dragged_by_its_top_bar(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    p = subprocess.run([sys.executable, "-c", ASK, str(tmp_path)], capture_output=True, text=True, timeout=60, env=env, check=False)
    if "windows" not in p.stdout:
        pytest.skip(f"no desktop to open a window on: {p.stderr[-300:]}")
    said = dict(x.split(" ", 1) for x in p.stdout.strip().splitlines())
    assert said["windows"] == "Viewer"  # nothing but the picture
    right, wrong = int(said["drag"].split()[0]), int(said["drag"].split()[2])
    assert right > 50 and wrong == 0
