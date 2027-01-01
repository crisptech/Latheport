"""The video editor's window (latheport/video/window.py): files put on the timeline, the hand on the timeline and on the
picture, the panel, undo, playing, projects and what is left behind."""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import replace
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QLabel

pytest.importorskip("reelport")
from latheport import cancel, engines, reveal
from latheport.sound import session as ses
from latheport.video import captions, edits, media, picture, titles, window
from latheport.video import sequence as seq

pytestmark = pytest.mark.skipif(not engines.find("ffmpeg"), reason="the test clips are made by FFmpeg")


def make(path, *args):
    subprocess.run([engines.require("ffmpeg"), "-y", "-loglevel", "error", *args, str(path)], check=True, creationflags=engines.NO_WINDOW)
    return str(path)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")
    tone = ("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000")
    return {
        "red": make(d / "red.mp4", "-f", "lavfi", "-i", "color=red:size=320x180:rate=25", *tone, "-t", "4", "-pix_fmt", "yuv420p"),
        "blue": make(d / "blue.mp4", "-f", "lavfi", "-i", "color=blue:size=320x180:rate=25", *tone, "-t", "4", "-pix_fmt", "yuv420p"),
        "tall": make(d / "tall.mp4", "-f", "lavfi", "-i", "color=lime:size=180x320:rate=50", "-t", "2", "-pix_fmt", "yuv420p"),
        "tone": make(d / "tone.wav", *tone, "-t", "3"),
        "still": make(d / "still.png", "-f", "lavfi", "-i", "color=white:size=64x64", "-frames:v", "1"),
    }


@pytest.fixture
def win(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(window.paths, "data_dir", lambda: str(tmp_path / "data"))
    window._CLIPBOARD.clear()
    made = []

    def open_one(*a):
        w = window.VideoWindow(*a)
        w.show()
        made.append(w)
        return w
    monkeypatch.setattr(window, "open_video", open_one)
    w = open_one()
    yield w
    for x in made:
        if x in window._OPEN:
            x.saved = x.project
            x.close()
    QApplication.processEvents()


def put(w, *paths, at=0, insert=False, track=0):
    """Files on the timeline, as a drop does it."""
    w._dropped(list(paths), w.sequence.tracks[track].id, at, insert)
    w.wait()
    return w.sequence


def row(w, name):
    return next(t for t in w.sequence.tracks if t.name == name)


def shape(w, name="Video 1"):
    return [(c.at, c.end) for c in row(w, name).clips]


def mouse(widget, kind, x, y, keys=Qt.NoModifier, button=Qt.LeftButton):
    at = QPointF(x, y)
    held = Qt.NoButton if kind == QMouseEvent.MouseButtonRelease else button
    QApplication.sendEvent(widget, QMouseEvent(kind, at, widget.mapToGlobal(at), Qt.NoButton if kind == QMouseEvent.MouseMove else button, held, keys))


def drag(widget, a, b, keys=Qt.NoModifier, stay=False):
    mouse(widget, QMouseEvent.MouseButtonPress, *a, keys)
    for k in (0.3, 0.7, 1.0):
        mouse(widget, QMouseEvent.MouseMove, a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, keys)
    if not stay:
        mouse(widget, QMouseEvent.MouseButtonRelease, *b, keys)


def spot(w, frame, name="Video 1"):
    """Where a frame of a track is in the timeline widget."""
    _, top, h = next(r for r in w.timeline.rows() if r[0].name == name)
    return w.timeline.x_of(frame), top + h * 0.6


def colour(w, frame=None, x=0.5, y=0.5):
    im = w.renderer.grab(w.project, w.sequence, w.head if frame is None else frame)
    c = im.pixelColor(int(x * im.width()), int(y * im.height()))
    return c.red(), c.green(), c.blue()


def near(a, b, off=12):
    return all(abs(x - y) <= off for x, y in zip(a, b, strict=True))


# ---------------------------------------------------------------- files

@pytest.mark.graphics_card
def test_the_first_file_gives_the_sequence_its_size_and_rate(win, clips):
    s = put(win, clips["red"], clips["blue"])
    assert (s.width, s.height, s.rate, s.end) == (320, 180, 25, 200)
    assert shape(win) == shape(win, "Sound 1") == [(0, 100), (100, 200)]
    v, a = row(win, "Video 1").clips[0], row(win, "Sound 1").clips[0]
    assert v.group and v.group == a.group
    assert win.project.files == (clips["red"], clips["blue"])
    assert near(colour(win, 50), (254, 0, 0)) and near(colour(win, 150), (0, 0, 254))
    put(win, clips["tall"], at=200)
    assert win.sequence.rate == 25 and shape(win)[-1] == (200, 250)  # 50 pictures a second: the same two seconds


@pytest.mark.graphics_card
def test_sound_and_pictures_go_where_they_belong(win, clips):
    put(win, clips["red"])
    put(win, clips["tone"], at=100)
    put(win, clips["still"], at=100)
    assert shape(win) == [(0, 100), (100, 100 + media.STILL_SECONDS * 25)]
    assert shape(win, "Sound 1") == [(0, 100), (100, 175)]
    assert near(colour(win, 110), (255, 255, 255))


def test_files_that_cant_be_read_are_said_and_nothing_changes(win, tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    put(win, str(f), str(tmp_path / "gone.mp4"))
    assert not win.sequence.end and not win._undo
    assert "notes.txt" in win.status.text() and "1 more" in win.status.text()


def test_a_drop_that_makes_room(win, clips):
    put(win, clips["red"])
    put(win, clips["blue"], at=40, insert=True)
    assert shape(win) == [(0, 40), (40, 140), (140, 200)] == shape(win, "Sound 1")


def test_locked_tracks_are_left_alone(win, clips):
    put(win, clips["red"])
    win.step("Lock", lambda s: edits.with_track(s, s.tracks[0].id, locked=True))
    before = win.project
    win.timeline.pick({c.id for _, c in win.sequence.clips()})
    win.timeline.track = row(win, "Video 1").id
    win.delete()
    assert shape(win) == [(0, 100)] and before.sequence.track(before.sequence.tracks[0].id) == win.sequence.tracks[0]


# ---------------------------------------------------------------- the hand on the timeline

def test_a_drag_moves_a_clip_with_its_sound(win, clips):
    put(win, clips["red"])
    win.timeline.snapping = False
    x, y = spot(win, 50)
    drag(win.timeline, (x, y), (x + 30 * win.timeline.per, y))
    assert shape(win) == [(30, 130)] == shape(win, "Sound 1")
    win.undo()
    assert shape(win) == [(0, 100)]
    drag(win.timeline, (x, y), (x + 30 * win.timeline.per, y), Qt.AltModifier)  # the picture alone
    assert shape(win) == [(30, 130)] and shape(win, "Sound 1") == [(0, 100)]


def test_a_drag_snaps_to_the_play_head_unless_told_not_to(win, clips):
    put(win, clips["red"])
    win.go(60)
    x, y = spot(win, 50)
    close = 2 / win.timeline.per  # two pixels off
    drag(win.timeline, (x, y), (x + (60 - close) * win.timeline.per, y))
    assert shape(win) == [(60, 160)]
    win.undo()
    win.toggle_snap()
    drag(win.timeline, (x, y), (x + round(60 - close - 1) * win.timeline.per, y))
    assert shape(win) == [(round(60 - close - 1),) * 1 + (round(60 - close - 1) + 100,)]


def test_an_edge_trims_and_esc_takes_it_back(win, clips):
    put(win, clips["red"])
    win.timeline.snapping = False
    x, y = spot(win, 100)
    drag(win.timeline, (x - 2, y), (x - 2 - 20 * win.timeline.per, y), stay=True)
    assert shape(win) == [(0, 100)] and win.timeline.shown.end == 80  # shown, not done
    win._escape()
    mouse(win.timeline, QMouseEvent.MouseButtonRelease, x - 20, y)
    assert shape(win) == [(0, 100)] and not win._undo[1:]
    drag(win.timeline, (x - 2, y), (x - 2 - 20 * win.timeline.per, y))
    assert shape(win) == [(0, 80)] == shape(win, "Sound 1")
    x, y = spot(win, 80)
    drag(win.timeline, (x - 2, y), (x - 2 + 300 * win.timeline.per, y))
    assert shape(win) == [(0, 100)]  # no farther than the file goes


@pytest.mark.parametrize("tool,want", [("ripple", [(0, 80), (80, 180)]), ("roll", [(0, 80), (80, 200)])])
def test_the_trimming_tools(win, clips, tool, want):
    put(win, clips["red"], clips["blue"])
    win.timeline.snapping = False
    win.step("Trim", lambda s: edits.trimmed(s, {c.id for c in (s.tracks[0].clips[1], s.tracks[2].clips[1])} if len(s.tracks) > 3 else
                                             {t.clips[1].id for t in s.tracks if t.clips}, s.tracks[0].clips[1].id, True, 25, True))
    put_there = shape(win)
    assert put_there == [(0, 100), (100, 175)]
    win.use_tool(tool)
    x, y = spot(win, 100)
    drag(win.timeline, (x - 2, y), (x - 2 - 20 * win.timeline.per, y))
    want = [(0, 80), (80, 155)] if tool == "ripple" else [(0, 80), (80, 175)]
    assert shape(win) == want == shape(win, "Sound 1")


def test_slip_and_slide(win, clips):
    put(win, clips["red"], clips["blue"], clips["red"])
    win.timeline.snapping = False
    mid = {t.clips[1].id for t in win.sequence.tracks if t.clips}
    cid = row(win, "Video 1").clips[1].id
    win.step("Trim", lambda s: edits.trimmed(edits.trimmed(s, mid, cid, True, 20, True), mid, cid, False, -20, True))
    assert shape(win) == [(0, 100), (100, 160), (160, 260)]
    win.use_tool("slip")
    x, y = spot(win, 130)
    drag(win.timeline, (x, y), (x - 10 * win.timeline.per, y))
    assert shape(win) == [(0, 100), (100, 160), (160, 260)]
    assert [row(win, n).clips[1].skip for n in ("Video 1", "Sound 1")] == [30, 30]
    win.use_tool("slide")
    drag(win.timeline, (x, y), (x - 10 * win.timeline.per, y))
    assert shape(win) == [(0, 100), (100, 160), (160, 260)]  # the next clip has nothing before its first picture
    last = next(i for i, t in enumerate(win.sequence.tracks) if t.name == "Video 1")
    win.step("Room", lambda s: edits.trimmed(s, {t.clips[2].id for t in s.tracks if t.clips}, s.tracks[last].clips[2].id, True, 20, True))
    drag(win.timeline, (x, y), (x - 10 * win.timeline.per, y))
    assert shape(win) == [(0, 90), (90, 150), (150, 240)] == shape(win, "Sound 1")
    assert row(win, "Video 1").clips[1].skip == 30  # the same pictures, elsewhere


def test_the_cutting_tool_and_the_keys(win, clips):
    put(win, clips["red"])
    win.use_tool("blade")
    win.timeline.snapping = False
    x, y = spot(win, 40)
    QTest.mouseClick(win.timeline, Qt.LeftButton, Qt.NoModifier, QPoint(round(x), round(y)))
    cut = shape(win)[0][1]
    assert abs(cut - 40) <= max(1, 1 / win.timeline.per) and shape(win, "Sound 1") == shape(win) == [(0, cut), (cut, 100)]
    win.timeline.pick(set())
    win.go(70)
    win.cut()
    assert shape(win) == [(0, cut), (cut, 70), (70, 100)]
    groups = [c.group for c in row(win, "Video 1").clips]
    assert len(set(groups)) == 3 and groups == [c.group for c in row(win, "Sound 1").clips]
    win.go(80)
    win.trim_to_head(True)
    assert shape(win)[-1] == (70, 90) and win.head == 70


def test_an_empty_place_and_a_box_choose(win, clips):
    put(win, clips["red"], clips["blue"])
    x, y = spot(win, 50)
    QTest.mouseClick(win.timeline, Qt.LeftButton, Qt.NoModifier, QPoint(round(x), round(y)))
    assert len(win.timeline.chosen) == 2  # the picture and its sound
    bottom = win.timeline.rows()[-1]
    drag(win.timeline, (win.timeline.x_of(150), bottom[1] + bottom[2] - 4), (win.timeline.x_of(190), spot(win, 150)[1]))
    assert {c.at for _, c in win.sequence.clips() if c.id in win.timeline.chosen} == {100}
    assert not [w for w, _ in win._undo if "ove" in w]


# ---------------------------------------------------------------- the keyboard's and the menus' edits

def test_delete_and_closing_gaps(win, clips):
    put(win, clips["red"], clips["blue"], clips["red"])
    win.timeline.pick({t.clips[1].id for t in win.sequence.tracks if t.clips})
    win.delete()
    assert shape(win) == [(0, 100), (200, 300)]
    win.go(150)
    win.timeline.track = row(win, "Video 1").id
    win.close_gap()
    assert shape(win) == [(0, 100), (100, 200)] == shape(win, "Sound 1")


def test_copy_and_paste_also_into_another_window(win, clips):
    put(win, clips["red"], clips["blue"])
    win.timeline.pick({t.clips[1].id for t in win.sequence.tracks if t.clips})
    win.copy()
    win.go(250)
    win.paste()
    assert shape(win) == [(0, 100), (100, 200), (250, 350)] == shape(win, "Sound 1")
    ids = [c.id for _, c in win.sequence.clips()]
    assert len(set(ids)) == len(ids) and win.head == 350
    new = row(win, "Video 1").clips[2]
    assert new.group == row(win, "Sound 1").clips[2].group != row(win, "Video 1").clips[1].group
    other = window.open_video()
    other.paste()
    assert shape(other) == [(0, 100)]


def test_undo_steps_have_words_and_a_slider_is_one_step(win, clips):
    put(win, clips["red"])
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    n = len(win._undo)
    for v in (90, 80, 70, 60):
        win.inspector.rows["opacity"].changed.emit("opacity", v)
    assert len(win._undo) == n + 1 and win._undo[-1][0] == "Opacity"
    assert row(win, "Video 1").clips[0].setting("opacity") == 60
    win._enable()
    assert win.actions_["Undo"][0].text() == "Undo opacity"
    win.undo()
    assert row(win, "Video 1").clips[0].setting("opacity") == 100
    win.redo()
    assert row(win, "Video 1").clips[0].setting("opacity") == 60
    while win._undo:
        win.undo()
    assert win.project == win.saved


@pytest.mark.graphics_card
def test_keyframes_from_the_panel(win, clips):
    put(win, clips["red"])
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    r = win.inspector.rows["opacity"]
    win.go(0)
    r.keyed.emit("opacity")
    win.go(50)
    r.changed.emit("opacity", 0.0)
    c = row(win, "Video 1").clips[0]
    assert [(k.at, k.value) for k in c.setting("opacity")] == [(0, 100), (50, 0)]
    assert r.key.state == 2
    win.go(25)
    assert r.key.state == 1 and abs(r.box.value() - 50) < 0.11
    assert near(colour(win), (127, 0, 0), 14)
    win.go(50)
    r.keyed.emit("opacity")
    assert len(row(win, "Video 1").clips[0].setting("opacity")) == 1


def test_keys_stay_with_the_picture_when_the_clip_starts_later(win, clips):
    put(win, clips["red"], at=40)
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    win.step("Trim", lambda s: edits.trimmed(s, {t.clips[0].id for t in s.tracks if t.clips}, s.tracks[0].clips[0].id, True, 10))
    win.go(60)
    win.inspector.rows["x"].keyed.emit("x")
    assert [k.at for k in row(win, "Video 1").clips[0].setting("x")] == [20]
    assert win.inspector.rows["x"].key.state == 2


@pytest.mark.graphics_card
def test_speed_moves_what_comes_after(win, clips):
    put(win, clips["red"], clips["blue"])
    win.timeline.pick({t.clips[0].id for t in win.sequence.tracks if t.clips})
    win.set_speed(2.0, True)
    assert shape(win) == [(0, 50), (50, 150)] == shape(win, "Sound 1")
    win.set_speed(0.5, True)
    assert shape(win) == [(0, 200), (200, 300)] == shape(win, "Sound 1")
    assert near(colour(win, 199), (254, 0, 0)) and near(colour(win, 200), (0, 0, 254))


@pytest.mark.graphics_card
def test_transitions(win, clips):
    put(win, clips["red"], clips["blue"])
    win.go(100)
    win.timeline.pick(set())
    win.add_change("dissolve")
    j = row(win, "Video 1").joins
    assert len(j) == 1 and j[0].kind == "dissolve" and win.status.text().startswith("A clip has no hidden frames")
    r, g, b = colour(win, 100)
    assert 90 < r < 165 and 90 < b < 165 and g < 20
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    win.step("No transition", lambda s: seq.unjoin(s, j[0].left))
    assert not row(win, "Video 1").joins
    put(win, clips["red"], at=300)
    win.timeline.pick({row(win, "Video 1").clips[-1].id})
    win.timeline.track = -1
    win.step("Empty", lambda s: seq.remove(s, {c.id for t, c in s.clips() if c.at < 300}))
    win.add_change("wipe")
    assert "between two clips" in win.status.text()


@pytest.mark.graphics_card
def test_titles_colours_and_adjustments_go_above(win, clips):
    put(win, clips["red"])
    win.go(10)
    win.add_title("Lower third")
    assert shape(win, "Video 2") == [(10, 135)]
    assert win.inspector.sections["Text"].isVisibleTo(win.inspector)
    k = next(i for i, x in enumerate(win.inspector._items()) if "text" in x)
    assert win.inspector.which.currentIndex() == k
    win.inspector.text.setPlainText("A new name")
    c = row(win, "Video 2").clips[0]
    assert titles.from_note(c.get("title"))[k]["text"]["text"] == "A new name"
    win.go(20)
    win.add_adjustment()
    assert row(win, "Video 3").clips[0].kind == seq.ADJUST
    win.inspector.rows["saturation"].changed.emit("saturation", -100.0)
    r, g, b = colour(win, 30, 0.9, 0.1)
    assert abs(r - g) < 4 and abs(g - b) < 4


@pytest.mark.graphics_card
def test_a_sequence_in_a_sequence(win, clips):
    put(win, clips["red"], clips["blue"])
    ids = {t.clips[1].id for t in win.sequence.tracks if t.clips}
    win.timeline.pick(ids)
    win.nest()
    assert len(win.project.sequences) == 2 and shape(win) == [(0, 100), (100, 200)]
    inner = row(win, "Video 1").clips[1]
    assert inner.kind == seq.SEQUENCE and near(colour(win, 150), (0, 0, 254))
    outer = win.sequence.id
    win._open_clip(inner.id)
    assert win.sequence.id == int(inner.source) and shape(win) == [(0, 100)]
    win._place_sequence(outer, win.sequence.tracks[0].id, 0, False)
    assert "into itself" in win.status.text() and shape(win) == [(0, 100)]
    win.undo()
    assert len(win.project.sequences) == 1 and win.sequence.id == outer


@pytest.mark.graphics_card
def test_another_rate_keeps_every_cut_in_time(win, clips):
    put(win, clips["red"], clips["blue"])
    s = edits.at_rate(win.sequence, Fraction(50))
    win.step_project("Rate", win.project.with_sequence(s))
    assert shape(win) == [(0, 200), (200, 400)] == shape(win, "Sound 1")
    assert near(colour(win, 199), (254, 0, 0)) and near(colour(win, 200), (0, 0, 254))


def test_markers_and_marks(win, clips):
    put(win, clips["red"])
    win.go(30)
    win.mark()
    assert [m.at for m in win.sequence.markers] == [30]
    win.mark()  # on a marker: its words
    win.box.reject()
    win.set_mark(0)
    win.go(59)
    win.set_mark(1)
    assert win.marks() == (30, 60)
    win.go(10)
    win.set_mark(1)  # before the start: the start goes
    assert win.marks() == (0, 11)


# ---------------------------------------------------------------- the hand on the picture

@pytest.mark.graphics_card
def test_the_hand_moves_the_picture(win, clips):
    put(win, clips["red"])
    put(win, clips["still"], at=0, track=0)
    win.undo()
    cid = row(win, "Video 1").clips[0].id
    win.timeline.pick({cid})
    n = len(win._undo)
    k, ox, oy = win.viewer._fit()
    dpr = win.viewer.devicePixelRatioF()
    a = ((ox + 160 * k) / dpr, (oy + 90 * k) / dpr)
    b = ((ox + 240 * k) / dpr, (oy + 130 * k) / dpr)
    drag(win.viewer, a, b)
    c = row(win, "Video 1").clips[0]
    assert abs(c.setting("x") - 80) <= 2 and abs(c.setting("y") - 40) <= 2
    assert len(win._undo) == n + 1
    assert near(colour(win, 0, 0.1, 0.1), (0, 0, 0)) and near(colour(win, 0, 0.9, 0.9), (254, 0, 0))


@pytest.mark.graphics_card
def test_a_colour_is_taken_out_by_a_click(win, clips):
    put(win, clips["blue"])
    win.step("Above", lambda s: seq.add_track(s, seq.VIDEO) if sum(t.kind == seq.VIDEO for t in s.tracks) < 2 else s)
    top = next(i for i, t in enumerate(win.sequence.tracks) if t.name == "Video 2")
    put(win, clips["tall"], track=top)
    c = row(win, "Video 2").clips[0]
    win.timeline.pick({c.id})
    assert near(colour(win, 10), (0, 255, 0))
    win._sample()
    win._sampled(0.5, 0.5)
    assert near(row(win, "Video 2").clips[0].key, (0, 1, 0), 0.05)
    assert near(colour(win, 10), (0, 0, 254), 16)


def test_a_click_takes_the_mean_of_an_unevenly_lit_screen():
    def screen(low, high):
        a = np.array([0.1, 0.5, 0.2]) * np.linspace(low, high, 160)[None, :, None] * np.ones((90, 1, 1))
        mean = a.mean((0, 1))
        a[30:60, 60:100] = (0.7, 0.5, 0.4)  # who is in front
        return a, a[5, 2].copy(), mean
    a, spot, mean = screen(0.75, 1.25)
    assert np.abs(picture.screen_colour(a, tuple(spot)) - mean).max() < 0.01  # clicked in the dark corner
    assert np.abs(spot - mean).max() > 0.1  # the control: the spot itself is far from it
    a, spot, mean = screen(0.6, 1.4)  # more than twice as bright on one side: nearer by half at least
    assert np.abs(picture.screen_colour(a, tuple(spot)) - mean).max() < 0.5 * np.abs(spot - mean).max()
    assert picture.screen_colour(a, (0.5, 0.5, 0.5)) == (0.5, 0.5, 0.5)  # a grey is taken as it is
    assert picture.screen_colour(a, (0.1, 0.1, 0.9)) == (0.1, 0.1, 0.9)  # nothing is like it


@pytest.mark.graphics_card
@pytest.mark.parametrize("much", [0.5, 1.0, 1.5])
def test_a_green_screen_goes_at_once_however_strong_its_green(win, clips, tmp_path, much):
    """With nothing set by hand: a dark, a usual and a bright screen, lit unevenly, clicked on in the dark corner."""
    y, x = np.mgrid[:180, :320]
    screen = np.array([0.1, 0.55, 0.2]) * much * (0.85 + 0.3 * x / 319)[..., None]
    there = np.clip((60 - np.hypot(x - 160, y - 90)) / 6 + 0.5, 0, 1)[..., None]
    a = np.array([0.7, 0.5, 0.4]) * there + screen * (1 - there)
    path = str(tmp_path / "screen.png")
    b = np.ascontiguousarray((a * 255 + 0.5).astype(np.uint8))
    assert QImage(b.data, 320, 180, 960, QImage.Format.Format_RGB888).save(path)
    put(win, clips["blue"])
    win.step("Above", lambda s: seq.add_track(s, seq.VIDEO) if sum(t.kind == seq.VIDEO for t in s.tracks) < 2 else s)
    put(win, path, track=next(i for i, t in enumerate(win.sequence.tracks) if t.name == "Video 2"))
    win.timeline.pick({row(win, "Video 2").clips[0].id})
    win._sample()
    win._sampled(0.03, 0.05)
    for px, py in ((0.03, 0.05), (0.5, 0.08), (0.97, 0.95)):
        assert near(colour(win, 10, px, py), (0, 0, 254), 4), (px, py)  # nothing of the screen is left
    assert near(colour(win, 10), (178, 128, 102), 8)  # who is in front is as before


# ---------------------------------------------------------------- playing

def test_it_plays_in_time_without_a_sound_output(win, clips):
    put(win, clips["red"], clips["blue"])
    win.shuttle(1)
    win.shuttle(1)  # twice the speed: no sound
    assert win.silent.speed == 2
    t = time.perf_counter()
    a = win._now()
    while time.perf_counter() - t < 0.6:
        QApplication.processEvents()
        time.sleep(0.005)
    b = win._now()
    assert abs((b - a) - 2 * 25 * 0.6) <= 4
    win.stop()
    assert not win.playing and win.head >= b
    win.shuttle(-1)
    while win.playing and time.perf_counter() - t < 20:
        QApplication.processEvents()
        time.sleep(0.005)
    assert win.head == 0 and not win.playing


def test_closing_while_it_plays_leaves_nothing(win, clips):
    put(win, clips["red"])
    scratch = win.scratch
    assert scratch.is_dir()
    win.play()
    win.saved = win.project
    win.close()
    assert not scratch.exists() and not win.renderer._thread.is_alive()


# ---------------------------------------------------------------- several cameras, movement, colour range

def concert(tmp_path, clips):
    """Three films of one event that began at other moments: red (first), blue (0.73 s later), lime (1.5 s before red)."""
    import numpy as np

    from latheport.sound import model
    rng = np.random.default_rng(4)
    r = 48000
    x = rng.normal(0, 0.02, r * 12)
    for at in np.sort(rng.uniform(0, 11.8, 40)):  # claps
        i = int(at * r)
        x[i:i + 4000] += rng.normal(0, 0.5, 4000)[:len(x) - i] * np.exp(-np.arange(4000) / 700)[:len(x) - i]
    out = []
    for name, began, loud in (("red", 2.0, 0.6), ("blue", 2.73, 0.2), ("lime", 0.5, 0.9)):
        i = round(began * r)
        own = x[i:i + 6 * r] * loud + rng.normal(0, 0.01, 6 * r)
        src = model.record([own[:, None].astype(np.float32)], len(own), r, 1, tmp_path)
        wav = tmp_path / f"{name}.wav"
        model.save_wav(model.Timeline(src), wav, -32)
        out.append(make(tmp_path / f"{name}.mp4", "-f", "lavfi", "-i", f"color={name}:size=320x180:rate=25", "-i", str(wav), "-t", "6", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "192k"))
    return out


@pytest.mark.graphics_card
def test_cameras_are_put_in_step_by_their_sound_and_cut_by_the_keys(win, clips, tmp_path):
    films = concert(tmp_path, clips)
    win.add(films)
    win.wait()
    win.cameras(films)
    win.wait()
    inner = next(s for s in win.project.sequences if s.name == "Cameras")
    starts = {t.clips[0].name[:4].strip("."): float(t.clips[0].at / inner.rate) - t.clips[0].start for t in inner.tracks if t.kind == seq.VIDEO}
    for name, want in (("red", 1.5), ("blue", 2.23), ("lime", 0.0)):
        assert abs(starts[name] - want) < 0.003, starts
    assert [t.name for t in inner.tracks] == ["Camera 1", "Camera 2", "Camera 3", "Sound 1", "Sound 2", "Sound 3"]
    assert win.grid and len(win._there) == 3
    win.toggle_grid()
    f = 3 * 25
    assert near(colour(win, f), (254, 0, 0))
    win.go(f)
    QTest.keyClick(win, Qt.Key_2)
    win.go(f + 25)
    win.switch(2)
    assert shape(win) == [(0, f), (f, f + 25), (f + 25, win.sequence.end)]
    assert [c.name for c in row(win, "Video 1").clips] == ["Camera 1", "Camera 2", "Camera 3"]
    assert len(row(win, "Sound 1").clips) == 1  # the sound goes on
    assert near(colour(win, f - 1), (254, 0, 0)) and near(colour(win, f), (0, 0, 254)) and near(colour(win, f + 25), (0, 255, 0))
    n = len(win._undo)
    win.switch(2)  # it is on already
    win.switch(5)
    assert len(win._undo) == n and "only 3" in win.status.text()
    # every camera at once, and a click on one
    win.toggle_grid()
    im = win.renderer.grab(*win._seen(), win.head)
    for (x, y), want in (((0.25, 0.25), (254, 0, 0)), ((0.75, 0.25), (0, 0, 254)), ((0.25, 0.75), (0, 255, 0)), ((0.75, 0.75), (0, 0, 0))):
        c = im.pixelColor(int(x * im.width()), int(y * im.height()))
        assert near((c.red(), c.green(), c.blue()), want)
    win._sampled(0.25, 0.25)
    assert row(win, "Video 1").clips[-1].name == "Camera 1"
    win._sampled(0.75, 0.25)
    assert row(win, "Video 1").clips[-1].name == "Camera 2"
    win._sampled(0.25, 0.25)
    win._sampled(0.9, 0.9)  # nobody there
    assert row(win, "Video 1").clips[-1].name == "Camera 1"


def test_cameras_that_heard_something_else_begin_together(win, clips, monkeypatch):
    from latheport.video import sync
    monkeypatch.setattr(sync, "offset", lambda a, b: (3.0, sync.SURE - 1))
    win.add([clips["red"], clips["blue"]])
    win.wait()
    win.cameras([clips["red"], clips["blue"]])
    win.wait()
    inner = next(s for s in win.project.sequences if s.name == "Cameras")
    assert {c.at for _, c in inner.clips()} == {0} and "no sound in common" in win.status.text()


def test_a_camera_change_while_it_plays_doesnt_stop_it(win, clips, tmp_path):
    win.add([clips["red"], clips["tall"]])
    win.wait()
    win.cameras([clips["red"], clips["tall"]])  # the second is silent, so both begin together
    win.wait()
    assert "no sound in common" in win.status.text()
    win.go(0)
    win._silent(1.0)
    end = time.perf_counter() + 0.5
    while time.perf_counter() < end:
        QApplication.processEvents()
    win.switch(1)
    assert win.playing
    win.stop()
    cut = shape(win)[0][1]
    assert 8 < cut < 25 and row(win, "Video 1").clips[1].name == "Camera 2"


@pytest.mark.graphics_card
def test_holding_still_and_following_from_the_panel(win, clips, tmp_path):
    f = make(tmp_path / "move.mp4", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25", "-vf", "crop=480:270:80+12*sin(n*1.9):45+9*cos(n*2.3)", "-t", "2",
             "-pix_fmt", "yuv420p")
    put(win, f)
    c = row(win, "Video 1").clips[0]
    win.timeline.pick({c.id})
    assert not win.inspector.rows["steady"].isEnabled()
    win.inspector.steady.click()
    win.wait()
    assert win._undo[-1][0] == "Hold still" and win.inspector.rows["steady"].isEnabled()
    assert len(str(row(win, "Video 1").clips[0].get("steady"))) > 100
    win.inspector.mask.setCurrentIndex(2)
    win.inspector.mask.activated.emit(2)
    win.inspector.follow.click()
    win.wait()
    assert win._undo[-1][0] == "Follow" and isinstance(row(win, "Video 1").clips[0].setting("mask_x"), tuple)


def test_effects_on_a_sound_track_are_heard_and_undone(win, clips, tmp_path):
    from latheport.sound import effects as ef
    from latheport.video import files
    put(win, clips["tone"])
    sound = next(t for t in win.sequence.tracks if t.kind == seq.SOUND and t.clips)
    win.timeline.pick(set())
    win.timeline.track = sound.id
    win._picked()
    assert win.rack_panel.isHidden() and win.inspector.rack.isVisibleTo(win)
    win.inspector.rack.click()
    win.rack_panel.add(ef.Stereo)
    win.rack_panel.card(ef.Stereo).fields["gain_db"].setValue(-20)

    def loud():
        st, whole = win.sounds.state(win.project, win.sequence)
        assert whole
        return float(np.abs(ses.Mixer(lambda: st, win.sequence.sound_rate).frames(9600, 14400)).max())
    end = time.monotonic() + 10
    while not win.sounds.state(win.project, win.sequence)[1] and time.monotonic() < end:
        QTest.qWait(20)
    quiet = loud()
    assert win.sequence.track(sound.id).rack[-1] == ef.Stereo(gain_db=-20)
    assert "(1 on)" in win.inspector.rack.text()
    # kept in the file
    p = tmp_path / "racks.lpvideo"
    files.save(win.project, p)
    assert files.load(p).find(win.sequence.id).track(sound.id).rack == win.sequence.track(sound.id).rack
    while win.sequence.track(sound.id).rack:
        win.undo()
    assert quiet == pytest.approx(loud() / 10, rel=0.02)
    assert not any(c.on.isChecked() for c in win.rack_panel.cards), "the panel went back too"
    win.inspector.rack.click()
    assert win.rack_panel.isHidden()


@pytest.mark.graphics_card
def test_noise_is_measured_and_taken_out(win, clips, tmp_path):
    f = make(tmp_path / "noisy.mkv", "-f", "lavfi", "-i", "gradients=size=640x360:rate=25:c0=0x406080:c1=0xa08060:n=2:x0=0:y0=0:x1=640:y1=360:speed=0.00001", "-t", "0.4",
             "-vf", "format=gbrp,noise=alls=40:allf=t,format=yuv444p10le,format=yuv420p10le", "-c:v", "libx265", "-crf", "4", "-x265-params", "log-level=error")
    put(win, f)
    win.step("Size", lambda s: replace(s, width=640, height=360))
    win.timeline.pick({row(win, "Video 1").clips[0].id})

    def rough():
        im = win.renderer.grab(win.project, win.sequence, 5).convertToFormat(QImage.Format_RGB32)
        a = np.frombuffer(im.constBits(), np.uint8).reshape(im.height(), im.width(), 4)[..., 1].astype(float)
        return np.diff(a[20:-20, 20:-20], axis=1).std() / 2 ** 0.5
    before = rough()
    assert win.inspector.sections["Noise"].isVisibleTo(win)
    win.inspector.clean.click()
    win.wait()
    v = row(win, "Video 1").clips[0].value("clean", 5)
    assert win._undo[-1][0] == "Noise taken out" and v > 10, (v, before)
    assert rough() < 0.25 * before


@pytest.mark.graphics_card
def test_a_phones_frame_goes_after_what_is_clicked_on(win, clips, tmp_path):
    f = make(tmp_path / "ball.mp4", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=25", "-f", "lavfi", "-i", "color=gray:size=640x360:rate=25", "-filter_complex",
             "[1][0]overlay=x=40+8*n:y=150:shortest=1", "-t", "2", "-pix_fmt", "yuv420p")
    put(win, f)
    win.step("Size", lambda s: replace(s, width=360, height=640))
    c = row(win, "Video 1").clips[0]
    win.timeline.pick({c.id})
    win.go(25)
    win.ask_framing()
    win._sampled((40 + 200 + 32) / 640, 0.5 + (182 - 180) / 360 * 0.5625 ** 2)  # on the ball, in the picture as it lies now
    win.wait()
    c = row(win, "Video 1").clips[0]
    assert win._undo[-1][0] == "Keep in the frame", win.status.text()
    for at in (0, 12, 25, 37, 49):
        x = (picture.place(c, at, (640, 360), win.sequence) @ ((40 + 8 * at + 32) / 640, 182 / 360, 1.0))[0] / 360
        assert 0.12 < x < 0.88, (at, x)


@pytest.mark.graphics_card
def test_a_colour_range_is_picked_and_shown(win, clips):
    put(win, clips["red"])
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    win.inspector.only_pick.click()
    win._sampled(0.5, 0.5)
    assert near(row(win, "Video 1").clips[0].get("only"), (1, 0, 0), 0.05)
    win.inspector.rows["saturation"].changed.emit("saturation", 0.0)
    r, g, b = colour(win, 5)
    assert abs(r - g) < 4 and abs(g - b) < 4
    put(win, clips["blue"], at=100)
    both = {c.id for c in row(win, "Video 1").clips}
    win.step("Both", lambda s: seq.change(s, both, lambda c: c.with_data(only=(1.0, 0.0, 0.0)).with_setting("saturation", 0.0)))
    assert near(colour(win, 150), (0, 0, 254))  # not like red: as it was
    win.timeline.pick({row(win, "Video 1").clips[1].id})
    win.inspector.only_show.setChecked(True)
    p, s = win._seen()
    c = win.renderer.grab(p, s, 150).pixelColor(10, 10)
    assert abs(c.red() - c.blue()) < 4 and near(colour(win, 150), (0, 0, 254))  # only while one looks


# ---------------------------------------------------------------- cuts, silences, captions

@pytest.mark.graphics_card
def test_cuts_are_found_and_made(win, clips, tmp_path):
    f = make(tmp_path / "three.mp4", "-f", "lavfi", "-i", "color=red:size=320x180:rate=25:d=1.2", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:d=1",
             "-f", "lavfi", "-i", "color=blue:size=320x180:rate=25:d=1", "-f", "lavfi", "-i", "sine=duration=3.2", "-filter_complex", "[0][1][2]concat=n=3[v]",
             "-map", "[v]", "-map", "3", "-pix_fmt", "yuv420p", "-c:a", "aac")
    put(win, f, at=10)
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    win.cut_scenes()
    win.wait()
    assert shape(win) == [(10, 40), (40, 65), (65, 90)] and [(c.at, c.end) for c in row(win, "Sound 1").clips] == shape(win)
    assert near(colour(win, 39), (254, 0, 0)) and near(colour(win, 65), (0, 0, 254)) and "2 cuts" in win.status.text()
    win.undo()
    assert shape(win) == [(10, 90)]
    # played backwards at double speed: where they are on the timeline
    win.step("Speed", lambda s: edits.sped(s, [c.id for c in row(win, "Video 1").clips], -2.0))
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    win.cut_scenes()
    win.wait()
    got = [a for a, _ in shape(win)]
    assert len(got) == 3 and abs(got[1] - 22) <= 1 and abs(got[2] - 35) <= 1, got


def test_silences_are_counted_then_cut_out_on_every_track(win, clips, tmp_path):
    f = make(tmp_path / "talk.mp4", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:d=6", "-f", "lavfi", "-i",
             "aevalsrc='0.3*sin(2*PI*300*t)*(lt(t,1.5)+between(t,3,4)+gt(t,5.5))+0.001*random(0)':d=6", "-pix_fmt", "yuv420p", "-c:a", "aac")
    put(win, f)
    win.go(0)
    win.add_title()
    win.timeline.pick({row(win, "Video 1").clips[0].id})
    win.cut_silences()
    win.wait()
    assert hasattr(win, "box"), win.status.text()
    boxes = win.box.findChildren(QDoubleSpinBox)
    assert "2 silences" in " ".join(x.text() for x in win.box.findChildren(QLabel))
    boxes[1].setValue(5.0)
    assert not win.box.ok.isEnabled()
    boxes[1].setValue(0.5)
    boxes[2].setValue(0.1)
    win.box.ok.click()
    got = shape(win)
    assert len(got) == 3 and [(c.at, c.end) for c in row(win, "Sound 1").clips] == got
    assert all(a[1] == b[0] for a, b in pairwise(got))
    cut_away = 150 - got[-1][1]
    assert abs(cut_away - 25 * (1.3 + 1.3)) <= 3
    assert row(win, "Video 2").clips[-1].end <= got[-1][1]  # the title gave up the same stretches
    win.undo()
    assert shape(win) == [(0, 150)]


@pytest.mark.graphics_card
def test_captions_come_in_and_go_out(win, clips, tmp_path):
    put(win, clips["red"])
    f = tmp_path / "a.srt"
    f.write_text("1\n00:00:00,400 --> 00:00:01,200\nHello <i>there</i>\n\n2\n00:00:02,000 --> 00:00:03,000\nTwo\nrows\n", encoding="utf-8")
    win.add_captions(str(f))
    t = row(win, "Captions")
    assert [(c.at, c.end) for c in t.clips] == [(10, 30), (50, 75)]

    def light(frame):  # on red: only the letters have green
        im = win.renderer.grab(win.project, win.sequence, frame)
        return sum(im.pixelColor(x, y).green() > 120 for x in range(im.width()) for y in range(int(im.height() * 0.8), im.height()))
    assert light(20) > 50 and light(40) == 0  # between the two lines
    out = tmp_path / "b.vtt"
    win.save_captions(str(out))
    text = out.read_text(encoding="utf-8")
    assert "00:00:00.400 --> 00:00:01.200\nHello there" in text and "Two\nrows" in text
    win.add_captions(str(tmp_path / "none.srt"))
    assert len([t for t in win.sequence.tracks if t.name.startswith("Captions")]) == 1


def test_captions_from_speech(win, clips, monkeypatch):
    from latheport import smart
    put(win, clips["red"], at=25)
    monkeypatch.setattr(smart, "runtime_found", lambda: False)
    win.ask_speech()
    assert "Smart tools" in win.status.text()
    heard = []

    def say(x, language, progress):
        heard.append((len(x), x.dtype.name, float(np.abs(x[:15000]).max()), float(np.abs(x[17000:]).max()), language))
        progress(1, 2)
        return [captions.Line(1.0, 3.0, "One two three.")]
    monkeypatch.setattr(captions, "heard", say)
    win.caption_speech("en")
    win.wait()
    n, kind, before, after, language = heard[0]
    assert (n, kind, language) == (5 * 16000, "float32", "en") and before < 0.001 and after > 0.05  # the timeline's sound, in its place
    assert [(c.at, c.end) for c in row(win, "Captions").clips] == [(25, 75)]


# ---------------------------------------------------------------- projects

def test_a_project_is_saved_and_opened(win, clips, tmp_path):
    put(win, clips["red"], clips["blue"])
    win.add_change("wipe")
    f = tmp_path / "film.lpvideo"
    assert win.save(str(f)) and win.status.text() == "Saved." and "•" not in win.title.text()
    win.open(str(f))  # there is one here already: in a new window
    other = window._OPEN[-1]
    other.wait()
    assert other is not win and shape(other) == [(0, 100), (100, 200)] and len(row(other, "Video 1").joins) == 1
    assert other.path == f and other.project == other.saved and set(other.facts) == {clips["red"], clips["blue"]}


@pytest.mark.graphics_card
def test_missing_files_are_found_again(win, clips, tmp_path):
    there = tmp_path / "a" / "red.mp4"
    there.parent.mkdir()
    there.write_bytes(Path(clips["red"]).read_bytes())
    put(win, str(there))
    f = tmp_path / "film.lpvideo"
    win.save(str(f))
    win.close()
    moved = tmp_path / "b"
    there.parent.rename(moved)
    w = window.open_video(str(f))
    w.wait()
    assert "red.mp4" in w.box.text()
    w.box.reject()
    assert near(colour(w, 5), (0, 0, 0))
    w.relink({str(there): str(moved / "red.mp4")})
    w.wait()
    assert near(colour(w, 5), (254, 0, 0)) and w.project.files == (str(moved / "red.mp4"),)


def test_unsaved_work_is_kept_aside_until_it_is_saved(win, clips, tmp_path):
    put(win, clips["red"])
    win.autosave()
    kept = win._kept
    assert kept.is_file() and win.left_behind() == []  # this window looks after it
    win._kept = None  # as after a crash
    assert win.left_behind() == [kept]
    other = window.open_video()
    other.recover()
    other.box.ok.click()
    other.wait()
    assert shape(other) == [(0, 100)] and other.project != other.saved
    other.save(str(tmp_path / "again.lpvideo"))
    assert not kept.exists()


@pytest.mark.graphics_card
def test_an_edl_goes_out_and_comes_back(win, clips, tmp_path):
    put(win, clips["red"], clips["blue"])
    from latheport.video import exchange
    f = tmp_path / "cut.otio"
    exchange.write(win.project, win.sequence.id, f)
    win.open_exchange(str(f))
    win.wait()
    other = window._OPEN[-1]
    other.wait()
    assert other is not win and shape(other) == [(0, 100), (100, 200)]
    assert near(colour(other, 150), (0, 0, 254))


@pytest.mark.graphics_card
def test_export_makes_the_file(win, clips, tmp_path):
    put(win, clips["red"], clips["blue"])
    from latheport.video import export
    out = tmp_path / "out.mp4"
    win.export(export.Preset("Test", "mp4", sound="aac"), str(out), 80, 120)
    win.wait(120000)
    assert "out.mp4 is ready" in win.status.text(), win.status.text()
    a = media.about(str(out))
    assert (a.width, a.height) == (320, 180) and abs(a.seconds - 40 / 25) < 0.06


@pytest.fixture
def opened(monkeypatch):
    """The files whose folder would be opened."""
    got = []
    monkeypatch.setattr(reveal, "reveal", lambda p: got.append((Path(p), Path(p).exists())))
    return got


def ask_and_export(win, out, monkeypatch, tick=None):
    """Through the Export window, as a person does it; the tick as it was found."""
    monkeypatch.setattr(window.QFileDialog, "getSaveFileName", lambda *_a: (str(out), ""))
    win.ask_export()
    was = win.box.then.isChecked()
    if tick is not None and tick != was:
        win.box.then.click()
    win.box.ok.click()
    win.wait(120000)
    return was


@pytest.mark.graphics_card
def test_the_folder_opens_after_an_export_when_asked_and_the_tick_is_remembered(win, clips, tmp_path, monkeypatch, opened):
    put(win, clips["red"])
    win.settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    one, two, three, four = (tmp_path / f"{n}.mp4" for n in "abcd")
    assert ask_and_export(win, one, monkeypatch) is False and one.is_file() and opened == []  # off until it is ticked
    assert ask_and_export(win, two, monkeypatch, True) is False and opened == [(two, True)]  # the file is there by then
    assert ask_and_export(win, three, monkeypatch) is True and opened[1:] == [(three, True)]
    assert ask_and_export(win, four, monkeypatch, False) is True and len(opened) == 2
    win.ask_export()
    assert not win.box.then.isChecked()
    win.box.reject()


@pytest.mark.graphics_card
def test_numbered_pictures_open_their_own_folder(win, clips, tmp_path, opened):
    from latheport.video import export
    put(win, clips["red"])
    win.export(export.Preset("x", "png", "none", 100, sound="none"), str(tmp_path / "shots.png"), 0, 3, folder=True)
    win.wait(120000)
    assert opened == [(tmp_path / "shots" / "shots-00001.png", True)]


@pytest.mark.parametrize("how", ["stopped", "failed"])
def test_no_folder_opens_after_an_export_that_did_not_finish(win, clips, tmp_path, monkeypatch, opened, how):
    from latheport.video import export
    put(win, clips["red"])

    def broken(*a):
        if how == "failed":
            raise export.ExportError("The disk is full.")
        while not a[-1]():
            time.sleep(0.01)
        raise cancel.Cancelled()
    monkeypatch.setattr(export, "export", broken)
    win.export(export.Preset("x", "mp4"), str(tmp_path / "x.mp4"), folder=True)
    if how == "stopped":
        win.stop_jobs()
    win.wait(20000)
    assert opened == []


def test_the_export_window_grows_with_what_it_says(win, clips, tmp_path):
    """Qt itself stops at two thirds of the screen (533 of 800 here), which cut the last line off."""
    put(win, clips["red"])
    win.settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    win.ask_export()
    win.box.setStyleSheet("QWidget { font-size: 13pt; }")
    r = win.box.rows
    for box, data in ((r.video, "vvc"), (r.by, True)):
        box.setCurrentIndex(box.findData(data))
        box.activated.emit(box.currentIndex())
    r.mbit.setValue(30)
    r.rate.setEditText("120")
    for _ in range(10):
        QApplication.processEvents()
    assert "slower still" in r.said.text() and "more than once" in r.said.text()
    assert r.said.height() >= r.said.heightForWidth(r.said.width()), (r.said.height(), win.box.height())
    tall = win.box.height()
    r.which.setCurrentIndex(0)
    r.which.activated.emit(0)
    for _ in range(10):
        QApplication.processEvents()
    assert win.box.height() < tall
    win.box.reject()


def test_settings_paste_onto_another_clip(win, clips):
    put(win, clips["red"], clips["blue"])
    a, b = row(win, "Video 1").clips
    win.timeline.pick({a.id})
    win.step("Dress", lambda s: seq.change(s, [a.id], lambda c: replace(c, blend="screen").with_setting("opacity", 40.0)))
    win.copy()
    win.timeline.pick({b.id})
    win.paste_settings()
    got = row(win, "Video 1").clips[1]
    assert (got.blend, got.setting("opacity"), got.source) == ("screen", 40.0, clips["blue"])


def test_the_export_window_asks_for_the_encoders_ahead(win, clips, tmp_path, monkeypatch):
    from latheport.video import export
    asked = threading.Event()
    monkeypatch.setattr(export, "encoders", lambda *_a: asked.set() or set())
    monkeypatch.setattr(window.Dialog, "exec", lambda _self: 0)
    put(win, clips["red"])
    win.settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    win.ask_export()
    assert asked.wait(5)


def test_a_project_brought_back_or_from_another_editor_is_asked_about_before_it_goes(win, clips, tmp_path, monkeypatch):
    """Neither has a step to undo, and the copy brought back is the only one there is."""
    from latheport.video import exchange
    put(win, clips["red"])
    win.autosave()
    kept, win._kept = win._kept, None  # as after a crash
    f = tmp_path / "cut.otio"
    exchange.write(win.project, win.sequence.id, f)
    back = window.open_video()
    back.recover()
    back.box.ok.click()
    back.wait()
    came = window.open_video()
    came.open_exchange(str(f))
    came.wait()
    asked = []
    monkeypatch.setattr(window.VideoWindow, "_leave", lambda self: (asked.append(self), False)[1])
    for w in (back, came):
        assert shape(w) == [(0, 100)] and not w._undo
        assert not w.close() and asked[-1] is w and w in window._OPEN
        n = len(window._OPEN)
        w.open_exchange(str(f))  # and another project doesn't take its place
        w.wait()
        assert shape(w) == [(0, 100)] and len(window._OPEN) == n + 1
    assert len(asked) == 2 and kept.is_file()
    empty = window.open_video()
    assert empty.close() and len(asked) == 2  # nothing in it, nothing asked


@pytest.mark.graphics_card
def test_an_opened_projects_files_have_their_pictures(win, clips, tmp_path):
    """Each file in the list got an empty picture before it had been read, and kept it."""
    put(win, clips["red"])
    out = tmp_path / "trip.lpvideo"
    assert win.save(str(out))
    again = window.open_video()
    again.open(str(out))
    again.wait()

    def drawn():
        im = again.media.item(0).icon().pixmap(72, 41).toImage() if again.media.count() else None
        return im is not None and not im.isNull() and im.pixelColor(im.width() // 2, im.height() // 2).alpha() == 255
    end = time.monotonic() + 10
    while not drawn() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert drawn()
