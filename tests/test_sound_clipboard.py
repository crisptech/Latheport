"""Cut, copy, paste, keep and silence in the sound editor: exact to the frame, one step each for Undo, within a window
and between two, and refused plainly when the sounds don't match."""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from latheport.sound import model
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_window import app, opened, pump  # noqa: F401 - fixtures


@pytest.fixture(autouse=True)
def empty_clipboard():
    sw._CLIPBOARD.clear()
    yield
    sw._CLIPBOARD.clear()


def all_of(win):
    return win.tl.frames(0, len(win.tl)) * 32768


def key(win, k):
    QTest.keyClick(win, k, Qt.ControlModifier)


def test_cut_and_paste_move_the_sound_to_the_frame(opened):  # noqa: F811
    win, x, _ = opened
    win.wave.sel = (1000, 5001)
    key(win, Qt.Key_X)
    assert np.array_equal(all_of(win), np.concatenate([x[:1000], x[5001:]])) and win.wave.sel is None
    win.wave.cursor = 200_000
    key(win, Qt.Key_V)
    rest = np.concatenate([x[:1000], x[5001:]])
    want = np.concatenate([rest[:200_000], x[1000:5001], rest[200_000:]])
    assert np.array_equal(all_of(win), want) and win.wave.sel == (200_000, 204_001)  # what came in is selected
    key(win, Qt.Key_V)  # over the selection: the same again
    assert np.array_equal(all_of(win), want)
    win.undo()
    win.undo()
    win.undo()
    assert np.array_equal(all_of(win), x) and not win.tl.can_undo()


def test_copy_leaves_the_sound_and_says_how_much(opened):  # noqa: F811
    win, x, _ = opened
    win.wave.sel = (0, 24000)
    key(win, Qt.Key_C)
    assert len(win.tl) == len(x) and not win.tl.can_undo() and "Copied 0:00.500" in win.status.text()
    win.wave.sel, win.wave.cursor = None, len(x)
    key(win, Qt.Key_V)
    assert np.array_equal(all_of(win), np.concatenate([x, x[:24000]]))


def test_keep_only_this_silence_and_select_all(opened):  # noqa: F811
    win, x, _ = opened
    key(win, Qt.Key_A)
    assert win.wave.sel == (0, len(x))
    win.wave.sel = (300, 900)
    win.silence()
    want = x.copy()
    want[300:900] = 0
    assert np.array_equal(all_of(win), want)
    win.wave.sel = (100, 50_000)
    win.keep_selection()
    assert np.array_equal(all_of(win), want[100:50_000]) and win.wave.sel is None
    assert win.wave.frames_shown() == pytest.approx(49_900, rel=1e-6)
    win.undo()
    assert np.array_equal(all_of(win), want)


def test_the_edit_menu_offers_what_applies(opened):  # noqa: F811
    win, _, _ = opened
    m = QMenu()

    def on():
        win.fill_edit_menu(m)
        return {a.text().split("\t")[0] for a in m.actions() if a.text() and a.isEnabled()}

    assert on() == {"Select all", "Frequencies…", "Sample rate", "Channels"}
    win.wave.sel = (10, 20)
    assert on() == {"Cut", "Copy", "Delete", "Heal", "Keep only the selection", "Silence", "Select all", "Frequencies…", "Sample rate", "Channels"}
    win.copy()
    win.wave.sel = None
    assert on() == {"Paste", "Select all", "Frequencies…", "Sample rate", "Channels"}


def test_sound_pasted_from_another_window_outlives_it(app, opened, tmp_path):  # noqa: F811
    win, x, _ = opened
    y = noise(48000 * 3, seed=9)
    other = sw.SoundWindow(str(wav(tmp_path / "other.wav", y)))
    assert pump(app, lambda: other.tl is not None and other._job is None)
    other.tl.amplify(0, 48000, 0.5)
    other.wave.sel = (24000, 100_000)
    want = other.tl.frames(24000, 100_000)
    other.copy()
    win.wave.cursor = 5000
    win.paste()
    assert pump(app, lambda: win._job is None)
    other.close()
    app.processEvents()
    got = win.tl.frames(0, len(win.tl))
    assert np.array_equal(got[5000:81_000], want) and np.array_equal(got[81_000:] * 32768, x[5000:])
    assert all(c.source is win.source or win.scratch in c.source.path.parents for c in win.tl.clips)
    n = len(win.tl)
    win.paste()  # the window it was copied in is gone: nothing to paste
    assert len(win.tl) == n and not sw._CLIPBOARD


def test_a_sound_at_another_rate_is_refused_and_says_so(app, opened, tmp_path):  # noqa: F811
    win, x, _ = opened
    other = sw.SoundWindow(str(wav(tmp_path / "mono.wav", noise(44100, 1), 44100)))
    try:
        assert pump(app, lambda: other.tl is not None and other._job is None)
        other.select_all()
        other.copy()
        win.paste()
        assert len(win.tl) == len(x) and "the copied sound is 44100 Hz with 1 channel" in win.status.text()
    finally:
        other.close()


def test_replace_refuses_another_format_and_keeps_undo_to_one_step(tmp_path):
    tl = model.Timeline(model.open_source(wav(tmp_path / "a.wav", noise(5000)), tmp_path))
    mono = model.open_source(wav(tmp_path / "b.wav", noise(100, 1)), tmp_path)
    with pytest.raises(ValueError):
        tl.replace(0, 10, mono.whole())
    other = model.open_source(wav(tmp_path / "c.wav", noise(100), 44100), tmp_path)
    with pytest.raises(ValueError):
        tl.replace(0, 10, other.whole())
    assert not tl.can_undo()
    tl.keep(0, 5000)  # all of it: nothing to do, nothing to undo
    tl.replace(50, 50, ())
    assert not tl.can_undo()
