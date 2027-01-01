"""The sound editor window (latheport/sound/window.py) on generated WAV files in pytest's temp space: a file opens
to its waveform, a mouse drag selects, Delete takes the selection out, undo and redo put it back and out again,
Save as writes the edited sound (never the file opened), and zooming keeps the frame under the pointer still."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest

from latheport.sound import window as sw
from tests.test_sound_model import noise, wav


@pytest.fixture
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


def pump(app, until, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return until()


@pytest.fixture
def opened(app, tmp_path):
    x = noise(48000 * 10)
    src = wav(tmp_path / "ten.wav", x)
    win = sw.SoundWindow(str(src))
    win.resize(1000, 500)
    win.show()
    assert pump(app, lambda: win.tl is not None and win._job is None)
    pump(app, lambda: False, 0.1)
    yield win, x, src
    win.close()


def drag(w, x0, x1, y=120):
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(x0, y))
    QTest.mouseMove(w, QPoint((x0 + x1) // 2, y))
    QTest.mouseMove(w, QPoint(x1, y))
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(x1, y))


def test_a_file_opens_to_its_whole_waveform(opened):
    win, x, _ = opened
    assert len(win.tl) == len(x) and win.title.text() == "ten.wav"
    assert win.wave.frames_shown() == pytest.approx(len(x), rel=1e-6)
    assert "0:10.0 long" in win.status.text() and "48000 Hz" in win.status.text()
    assert not win.undo_button.isEnabled()


def test_a_drag_selects_and_delete_undo_redo_edit_it(app, opened, tmp_path):
    win, x, src = opened
    w = win.wave
    drag(w, 100, 300)
    a, b = w.sel
    assert a == w.frame_at(100) and b == w.frame_at(300)
    assert "selected" in win.status.text()
    QTest.keyClick(win, Qt.Key_Delete)
    assert len(win.tl) == len(x) - (b - a) and w.sel is None and w.cursor == a
    win.undo()
    assert len(win.tl) == len(x)
    win.redo()
    assert len(win.tl) == len(x) - (b - a)
    out = tmp_path / "edited.wav"
    win.save(str(out))
    assert pump(app, lambda: win._job is None and out.exists())
    assert "Saved edited.wav" in win.status.text()
    from latheport.sound.model import open_source
    saved = open_source(out, tmp_path)
    assert np.array_equal(np.asarray(saved.frames), np.concatenate([x[:a], x[b:]]))
    assert src.read_bytes()[-100:] == wav(tmp_path / "again.wav", x).read_bytes()[-100:]  # the source untouched


def test_the_file_opened_is_never_saved_over(app, opened):
    win, _, src = opened
    before = src.stat().st_mtime_ns
    win.save(str(src))
    pump(app, lambda: False, 0.2)
    assert "never written over" in win.status.text() and src.stat().st_mtime_ns == before


def test_zooming_keeps_the_frame_under_the_pointer_still(opened):
    win, x, _ = opened
    w = win.wave
    at = 377
    pinned = w.start + at * w.per
    w.zoom(8, at)
    assert w.start + at * w.per == pytest.approx(pinned, abs=1)
    assert w.frames_shown() == pytest.approx(len(x) / 8, rel=1e-6)
    w.zoom(1e9, at)  # in as far as it goes: 64 pixels a frame
    assert w.per == pytest.approx(1 / 64)
    w.fit()
    assert w.start == 0 and w.frames_shown() == pytest.approx(len(x), rel=1e-6)


def test_a_file_that_is_not_sound_says_so(app, tmp_path):
    bad = tmp_path / "not.wav"
    bad.write_bytes(b"this is not a sound file at all")
    win = sw.SoundWindow(str(bad))
    try:
        assert pump(app, lambda: win._job is None and "Can't open" in win.status.text())
        assert win.tl is None and not win.save_button.isEnabled()
    finally:
        win.close()


def test_clock_text():
    assert sw.clock(3723.46) == "1:02:03.5" and sw.clock(2.0) == "0:02.0" and sw.clock(0.0123, fine=True) == "0:00.012" and sw.clock(300, whole=True) == "5:00"


def test_the_tray_opens_the_sound_editor_from_open_editors():
    from puretech_tray import Menu
    from puretech_tray.menu import resolve

    from latheport import tray
    from tests.test_tray8 import FakeApp

    app_ = FakeApp()
    editors = next(e for e in resolve(Menu(*tray.items(app_, None))) if e.text == "Open editors")
    assert [c.text for c in editors.children] == ["Sound editor", "Multitrack", "Photo editor", "Video editor"]
    for c in editors.children:
        c.item.action()
    assert app_.done == ["open_sound_editor", "open_multitrack", "open_photo_editor", "open_video_editor"]


def test_sound_starts_the_sound_editor_alone():
    from latheport import instance
    assert instance.MODES["--sound"] == "sound"


def test_the_main_window_opens_a_sound_editor_on_a_file(app, tmp_path):
    from latheport import gui
    src = wav(tmp_path / "s.wav", noise(4800))
    got = gui.Window.open_sound(None, str(src))
    try:
        assert isinstance(got, sw.SoundWindow) and got.isVisible()
        assert pump(app, lambda: got.tl is not None and len(got.tl) == 4800)
    finally:
        got.close()


def test_the_waveform_is_drawn_once_while_only_the_head_moves(opened, monkeypatch):
    win, x, _ = opened
    drawn = []
    real = sw.WaveView._draw_wave
    monkeypatch.setattr(sw.WaveView, "_draw_wave", lambda self, *a: drawn.append(1) or real(self, *a))
    first = win.wave.grab().toImage()
    for f in (1000, 100_000, 200_000):
        win.wave.follow(f)
        win.wave.grab()
    assert len(drawn) <= 1
    win.wave.head = None
    assert win.wave.grab().toImage() == first
    drawn.clear()
    for change in (lambda: win.tl.amplify(0, len(x), 0.2), lambda: win.wave.zoom(2), lambda: win.undo(),
                   lambda: win.set_dark(not sw.theme.is_dark()), lambda: win.wave.scroll(40)):
        change()
        seen = win.wave.grab().toImage()
        assert len(drawn) == 1 and seen != first  # every change of sound, view or colours shows
        drawn.clear()


WIDTHS = """
from latheport.qtdraw import app
from latheport.sound.mixwindow import MixWindow
from latheport.sound.window import SoundWindow
from PySide6.QtGui import QFontInfo, QGuiApplication
a = app()
for kind in (SoundWindow, MixWindow):
    w = kind()
    w.ensurePolished()
    print(kind.__name__, w.minimumSizeHint().width(), QFontInfo(QGuiApplication.font()).family())
    w.close()
"""


def test_both_windows_can_be_narrow():
    """In a process of its own, with Windows' fonts: the offscreen platform of other tests has none, so every letter
    there is as wide as a box."""
    env = {**os.environ, "QT_QPA_PLATFORM": "windows"}
    p = subprocess.run([sys.executable, "-c", WIDTHS], env=env, capture_output=True, text=True, timeout=120, check=False)
    rows = [line.split(None, 2) for line in p.stdout.splitlines()]
    assert [r[0] for r in rows] == ["SoundWindow", "MixWindow"], p.stderr
    for name, width, font in rows:
        assert font.strip() and 300 < int(width) <= 960, (name, width, font)  # half of a 1920-pixel screen



@pytest.mark.parametrize("how", ["key", "button"])
def test_there_is_a_way_back_to_the_start_and_to_the_end(app, opened, how):
    win, x, _ = opened
    win.activateWindow()
    win.wave.setFocus()
    app.processEvents()

    def go(key, button):
        QTest.keyClick(win.wave, key) if how == "key" else getattr(win, button).click()
        app.processEvents()
    win.wave.zoom(8)
    drag(win.wave, 300, 500)
    go(Qt.Key_Home, "start_button")
    assert (win.wave.cursor, win.wave.sel, win.wave.start) == (0, None, 0)
    assert win.time.text() == "0:00.000" and win.length.text() == "0:10.0"
    go(Qt.Key_End, "end_button")
    assert win.wave.cursor == len(x) and 0 <= win.wave.x_of(len(x)) <= win.wave.width()


def test_the_tools_are_in_groups_under_the_file_row(opened):
    from PySide6.QtWidgets import QWidget
    win = opened[0]
    assert win.tools.y() >= win.header.y() + win.header.height()
    lines = sorted(d.x() for d in win.tools.findChildren(QWidget, "divider"))
    of = [sum(x < b.x() for x in lines) for b in (win.play_button, win.edit_button, win.rack_button, win.zoom_in)]
    assert len(set(of)) == 4, of
    assert of[1] == sum(x < win.effects_button.x() for x in lines)


def test_on_the_ruler_the_left_button_moves_the_time_and_the_right_one_selects(app, opened):
    win = opened[0]
    w, menus = win.wave, []
    w.customContextMenuRequested.disconnect()
    w.customContextMenuRequested.connect(lambda at: menus.append(w.wants_menu()))
    drag(w, 100, 400, y=8)
    assert w.sel is None and abs(w.cursor - w.frame_at(400)) < 2 and not w.held
    QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, QPoint(200, 8))
    QTest.mouseMove(w, QPoint(300, 8))
    e = QMouseEvent(QEvent.MouseMove, QPointF(500, 8), w.mapToGlobal(QPointF(500, 8)), Qt.NoButton, Qt.RightButton, Qt.NoModifier)
    app.sendEvent(w, e)
    QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, QPoint(500, 8))
    assert w.sel == (w.frame_at(200), w.frame_at(500)) and w.band is None
    assert True not in menus  # the drag was no click
    app.processEvents()
    assert w.wants_menu()
    drag(w, 100, 400)  # on the sound itself the left button selects, as before
    assert w.sel == (w.frame_at(100), w.frame_at(400))


def test_zoomed_in_a_bar_scrolls_all_of_it(app, opened):
    win, x, _ = opened
    assert win.along.isVisible() and not win.along.isEnabled()
    win.wave.zoom(10)
    assert win.along.isEnabled()
    win.along.setValue(win.along.maximum())
    assert abs(win.wave.start + win.wave.frames_shown() - len(x)) < 2
    win.along.setValue(0)
    assert win.wave.start == 0
    win.wave.scroll(300)
    assert win.along.value() > 0
