"""The picture of the video editor (latheport/video/viewer.py): the hand that moves, sizes and turns the chosen clip, what a click
chooses, the lines it draws, the picture thread and the small pictures of clips."""

from __future__ import annotations

import math
import time
from dataclasses import replace

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

pytest.importorskip("reelport")
from latheport.video import sequence as seq
from latheport.video import viewer as vw

SEQ_W, SEQ_H = 1920, 1080  # the widget is 960 x 540: one widget pixel is two of the sequence's, the picture fills the widget


def clip(at=0, length=100, scale=50.0, **kw):
    c = seq.Clip(at, length, kind=kw.pop("kind", seq.COLOUR), **kw).with_data(colour=(1.0, 0.0, 0.0))
    return c.with_setting("scale", scale)


def track(*clips, kind=seq.VIDEO, **kw):
    return seq.Track(kind=kind, clips=tuple(clips), **kw)


@pytest.fixture
def view():
    QApplication.instance() or QApplication([])
    v = vw.Viewer()
    v.resize(960, 540)
    v.show()
    v.frame = 10
    v.said = {"chosen": [], "adjusted": [], "sampled": [], "opened": [], "resized": 0}
    v.chosen.connect(v.said["chosen"].append)
    v.adjusted.connect(lambda i, d, done: v.said["adjusted"].append((i, dict(d), done)))
    v.sampled.connect(lambda x, y: v.said["sampled"].append((x, y)))
    v.opened.connect(v.said["opened"].append)
    v.resized.connect(lambda: v.said.__setitem__("resized", v.said["resized"] + 1))
    yield v
    v.deleteLater()


def lay(v, *tracks, chosen=None):
    v.sequence = replace(seq.new_sequence("s", SEQ_W, SEQ_H), tracks=tuple(tracks))
    v.clip = chosen


def at(x, y):
    """A place of the sequence's picture, in the widget."""
    return QPointF(x / 2, y / 2)


def send(v, kind, p, keys=Qt.NoModifier, button=Qt.LeftButton):
    held = Qt.NoButton if kind == QMouseEvent.MouseButtonRelease else button
    QApplication.sendEvent(v, QMouseEvent(kind, p, v.mapToGlobal(p), Qt.NoButton if kind == QMouseEvent.MouseMove else button, held, keys))


def press(v, x, y, **k):
    send(v, QMouseEvent.MouseButtonPress, at(x, y), **k)


def move(v, x, y, **k):
    send(v, QMouseEvent.MouseMove, at(x, y), **k)


def release(v, x, y, **k):
    send(v, QMouseEvent.MouseButtonRelease, at(x, y), **k)


def drag(v, a, b, keys=Qt.NoModifier):
    press(v, *a, keys=keys)
    move(v, *b, keys=keys)
    last = v.said["adjusted"][-1] if v.said["adjusted"] else None
    return last


def close(a, b, off=0.01):
    return all(abs(x - y) <= off for x, y in zip(a, b, strict=True))


# ---------------------------------------------------------------- the maths

def test_corners_are_the_pictures_four_corners_in_order():
    m = np.array([[2.0, 0, 5], [0, 3.0, 7], [0, 0, 1]])
    assert corners_of(m) == [(5, 7), (7, 7), (7, 10), (5, 10)]
    turned = np.array([[0.0, -1, 0], [1, 0, 0], [0, 0, 1]])  # a quarter turn: (x, y) -> (-y, x)
    assert corners_of(turned) == [(0, 0), (0, 1), (-1, 1), (-1, 0)]


def corners_of(m):
    return [tuple(float(v) for v in p) for p in vw.corners(m)]


def test_the_picture_is_fitted_into_the_widget_and_the_pointer_mapped_into_it(view):
    view.resize(800, 300)
    k, x, y = view._fit()
    assert k == pytest.approx(300 / 1080) and x == pytest.approx((800 - 1920 * 300 / 1080) / 2) and y == 0
    assert close(view.at(QPointF(400, 150)), (960, 540), 1e-6)
    assert close(view.at(QPointF(x, 0)), (0, 0), 1e-6)
    view.resize(400, 800)  # narrow: the width decides, the picture sits in the middle of the height
    k, x, y = view._fit()
    assert k == pytest.approx(400 / 1920) and x == 0 and y == pytest.approx((800 - 1080 * 400 / 1920) / 2)
    assert close(view.at(QPointF(0, y)), (0, 0), 1e-6)


def test_pixels_are_the_widgets_size_times_the_screens_scale(view):
    assert view.pixels() == (960, 540)
    view.resize(400, 300)
    assert view.pixels() == (400, 300)


def test_a_resize_is_said(view):
    n = view.said["resized"]
    view.resize(700, 400)
    QApplication.processEvents()
    assert view.said["resized"] == n + 1


def test_only_a_picture_clip_that_is_there_and_on_can_be_moved(view):
    c = clip(at=10, length=20)
    assert not view._movable(None)
    for frame, want in ((9, False), (10, True), (29, True), (30, False)):
        view.frame = frame
        assert view._movable(c) is want, frame
    view.frame = 15
    assert not view._movable(replace(c, kind=seq.ADJUST))
    assert not view._movable(replace(c, off=True))
    assert view._movable(replace(c, kind=seq.FILE))


# ---------------------------------------------------------------- lines

def test_the_chosen_clip_gets_an_outline_and_handles_in_the_sequences_pixels(view):
    c = clip()  # a picture of 960 x 540 in the middle: from (480, 270) to (1440, 810)
    lay(view, track(c), chosen=c)
    lines = view.lines()
    assert len(lines) == 4 + 8
    # the outline goes round the corners, back to where it began; 1.5 widget pixels wide are 3 of the sequence's
    ends = [((480, 270), (1440, 270)), ((1440, 270), (1440, 810)), ((1440, 810), (480, 810)), ((480, 810), (480, 270))]
    for (a, b, w, col), (ea, eb) in zip(lines[:4], ends, strict=True):
        assert close(a, ea, 1e-6) and close(b, eb, 1e-6) and w == pytest.approx(3.0) and col == vw.LINE
    # each corner has a dark square of 10 and a white one of 7 widget pixels on it
    for n, (x, y) in enumerate(((480, 270), (1440, 270), (1440, 810), (480, 810))):
        big, small = lines[4 + 2 * n], lines[5 + 2 * n]
        assert big == ((x - 10, y), (x + 10, y), 20.0, vw.LINE)
        assert small == ((x - 7, y), (x + 7, y), 14.0, vw.GRIP)


def test_lines_follow_the_size_of_the_widget(view):
    c = clip()
    lay(view, track(c), chosen=c)
    view.resize(480, 270)  # a pixel of the widget is now four of the sequence's
    assert view.lines()[0][2] == pytest.approx(1.5 * 4)
    assert view.lines()[4][2] == pytest.approx(10 * 4)


def test_without_a_clip_to_move_only_the_guides_are_drawn(view):
    c = clip()
    lay(view, track(c), chosen=None)
    view.guides = ("guide",)
    assert view.lines() == ("guide",)
    lay(view, track(c), chosen=replace(c, kind=seq.ADJUST))
    assert view.lines() == ("guide",)
    lay(view, track(c), chosen=c)
    assert view.lines()[-1] == "guide" and len(view.lines()) == 13


# ---------------------------------------------------------------- what is under the pointer

def test_the_top_clip_under_the_pointer_is_found(view):
    low, high = clip(scale=50.0), clip(scale=20.0)
    lay(view, track(low), track(high))
    assert view.under(960, 540) is high  # the last track is the top one
    assert view.under(480 + 20, 540) is low  # outside the small one
    assert view.under(100, 100) is None
    assert view.under(1440 + 1, 540) is None
    assert view.under(960, 270 - 1) is None and view.under(960, 810 + 1) is None


def test_hidden_locked_sound_and_absent_clips_are_not_under_the_pointer(view):
    c = clip()
    for kw in ({"hidden": True}, {"locked": True}):
        lay(view, track(c, **kw))
        assert view.under(960, 540) is None, kw
    lay(view, track(c, kind=seq.SOUND))
    assert view.under(960, 540) is None
    lay(view, track(clip(at=50)))
    assert view.under(960, 540) is None  # not there at frame 10
    lay(view, track(c))
    assert view.under(960, 540) is c


def test_a_picture_with_no_size_is_never_under_the_pointer(view):
    lay(view, track(clip(scale=0.0)))
    assert view.under(960, 540) is None


def test_the_outside_of_a_turned_picture_is_not_under_the_pointer(view):
    c = clip(scale=50.0).with_setting("turn", 90.0)  # still square-ish: 540 wide, 960 tall around the middle
    lay(view, track(c))
    assert view.under(960, 540 + 470) is c
    assert view.under(960 + 470, 540) is None
    assert view.under(960 - 470, 540) is None


def test_the_pictures_own_size_decides_where_it_lies(view):
    c = clip(scale=100.0)
    lay(view, track(c))
    view.size_of = lambda k: (960.0, 1080.0)  # a tall file: 960 wide in the middle of 1920
    assert view.under(960, 540) is c
    assert view.under(480 - 1, 540) is None and view.under(1440 + 1, 540) is None


# ---------------------------------------------------------------- what a press takes hold of

def test_a_press_takes_hold_of_a_corner_the_inside_or_the_air_around(view):
    c = clip()  # corners (480, 270) ...; 9 widget pixels are 18 of the sequence's, 30 are 60
    lay(view, track(c), chosen=c)
    assert view._grip(480 + 17, 270) == "size"
    assert view._grip(480 - 17, 270 - 1) == "size"
    assert view._grip(480 - 19, 270) == "turn"
    assert view._grip(480 - 59, 270) == "turn"
    assert view._grip(480 - 61, 270) == ""
    assert view._grip(960, 540) == "move"
    assert view._grip(1440 + 40, 540) == ""  # beside the middle of a side: far from every corner
    assert view._grip(1440 - 10, 810 - 10) == "size"  # inside, but near a corner
    assert view._grip(1440 - 30, 810 - 30) == "move"
    view.resize(480, 270)  # four of the sequence's pixels to a widget pixel: the reach is 36 and 120
    assert view._grip(480 + 35, 270) == "size" and view._grip(480 - 37, 270) == "turn" and view._grip(480 - 119, 270) == "turn"
    assert view._grip(480 - 121, 270) == ""


def test_nothing_is_held_when_there_is_nothing_to_move(view):
    c = clip()
    lay(view, track(c), chosen=None)
    assert view._grip(960, 540) == ""
    lay(view, track(c), chosen=replace(c, off=True))
    assert view._grip(960, 540) == ""


def test_the_cursor_tells_what_a_press_would_take_hold_of(view):
    c = clip()
    lay(view, track(c), chosen=c)
    for (x, y), shape in (((480, 270), Qt.SizeFDiagCursor), ((960, 540), Qt.SizeAllCursor), ((480 - 30, 270), Qt.PointingHandCursor), ((50, 50), Qt.ArrowCursor)):
        move(view, x, y)
        assert view.cursor().shape() == shape, (x, y)
    view.sampling = True
    move(view, 960, 540)
    assert view.cursor().shape() == Qt.CrossCursor
    move(view, 50, 50)
    assert view.cursor().shape() == Qt.CrossCursor


# ---------------------------------------------------------------- clicking

def test_a_click_while_sampling_says_where_in_the_picture_and_takes_hold_of_nothing(view):
    c = clip()
    lay(view, track(c), chosen=c)
    view.sampling = True
    press(view, 480, 270)
    assert view.said["sampled"] == [(0.25, 0.25)]
    assert view._drag is None and view.said["chosen"] == []
    press(view, 1920, 1080)
    assert view.said["sampled"][-1] == (1.0, 1.0)


def test_only_the_left_button_counts(view):
    c = clip()
    lay(view, track(c), chosen=c)
    view.sampling = True
    send(view, QMouseEvent.MouseButtonPress, at(960, 540), button=Qt.RightButton)
    assert view.said["sampled"] == [] and view._drag is None
    view.sampling = False
    send(view, QMouseEvent.MouseButtonPress, at(960, 540), button=Qt.RightButton)
    assert view._drag is None and view.said["chosen"] == []


def test_a_click_on_another_clip_chooses_it_and_empty_air_chooses_nothing(view):
    mine, other = clip(scale=20.0).with_setting("x", -600.0), clip(scale=20.0).with_setting("x", 600.0)
    lay(view, track(mine), track(other), chosen=mine)
    press(view, 960 + 600, 540)
    assert view.said["chosen"] == [other.id] and view._drag is None  # the window answers by showing it; this press moves nothing
    press(view, 960, 1050)
    assert view.said["chosen"] == [other.id, None] and view._drag is None


def test_a_click_on_the_chosen_clip_takes_hold_of_it_without_choosing_again(view):
    c = clip()
    lay(view, track(c), chosen=c)
    press(view, 960, 540)
    assert view.said["chosen"] == [] and view._drag["how"] == "move" and view._drag["id"] == c.id


def test_a_click_where_another_clip_lies_on_top_chooses_that_one(view):
    mine, top = clip(scale=50.0), clip(scale=30.0)
    lay(view, track(mine), track(top), chosen=mine)
    press(view, 960, 540)
    assert view.said["chosen"] == [top.id] and view._drag is None
    lay(view, track(top), track(mine), chosen=mine)  # mine on top: no change of choice
    press(view, 960, 540)
    assert view.said["chosen"] == [top.id] and view._drag is not None


def test_a_click_with_no_clip_chosen_chooses_the_one_under_it(view):
    c = clip()
    lay(view, track(c), chosen=None)
    press(view, 960, 540)
    assert view.said["chosen"] == [c.id] and view._drag is None


def test_a_press_remembers_what_the_clip_was_and_where_it_turns_about(view):
    c = clip().with_setting("x", 100.0).with_setting("y", -50.0).with_setting("turn", 20.0).with_setting("anchor_x", 0.0).with_setting("anchor_y", 100.0)
    lay(view, track(c), chosen=c)
    m = vw.picture.place(c, view.frame, (1920.0, 1080.0), view.sequence)
    inside = [float(v) for v in (m @ (0.5, 0.5, 1.0))[:2]]
    press(view, *inside)
    d = view._drag
    assert d["was"] == {"x": 100.0, "y": -50.0, "scale": 50.0, "turn": 20.0}
    corner = m @ (0.0, 1.0, 1.0)  # anchor 0 across, 100 % down
    assert close(d["about"], (float(corner[0]), float(corner[1])), 1e-6)
    assert close((d["x"], d["y"]), inside, 1e-6)


def test_a_double_click_opens_what_is_under_it(view):
    c = clip()
    lay(view, track(c), chosen=None)
    send(view, QMouseEvent.MouseButtonDblClick, at(960, 540))
    send(view, QMouseEvent.MouseButtonDblClick, at(100, 100))
    assert view.said["opened"] == [c.id]


# ---------------------------------------------------------------- moving, sizing, turning

def test_a_drag_in_the_middle_moves_by_the_distance_in_the_sequences_pixels(view):
    c = clip().with_setting("x", 100.0).with_setting("y", -30.0)
    lay(view, track(c), chosen=c)
    cx, cy = 960 + 100, 540 - 30
    press(view, cx, cy, keys=Qt.AltModifier)
    move(view, cx + 120, cy - 50, keys=Qt.AltModifier)
    assert view.said["adjusted"][-1] == (c.id, {"x": pytest.approx(220.0), "y": pytest.approx(-80.0)}, False)
    move(view, cx - 40, cy + 70, keys=Qt.AltModifier)  # the distance is from where the press was, not from the last move
    assert view.said["adjusted"][-1][1] == {"x": pytest.approx(60.0), "y": pytest.approx(40.0)}


def test_shift_keeps_a_move_to_the_longer_way(view):
    c = clip()
    lay(view, track(c), chosen=c)
    press(view, 960, 540, keys=Qt.AltModifier)
    move(view, 960 + 80, 540 + 30, keys=Qt.ShiftModifier | Qt.AltModifier)
    assert view.said["adjusted"][-1][1] == {"x": pytest.approx(80.0), "y": pytest.approx(0.0)}
    move(view, 960 + 30, 540 - 80, keys=Qt.ShiftModifier | Qt.AltModifier)
    assert view.said["adjusted"][-1][1] == {"x": pytest.approx(0.0), "y": pytest.approx(-80.0)}


def test_a_move_near_the_middle_or_an_edge_of_the_frame_is_pulled_there(view):
    c = clip()  # the picture's middle is at (960, 540), exactly on the middle of the frame
    lay(view, track(c), chosen=c)
    press(view, 960, 540)
    move(view, 960 + 10, 540 - 12)  # 14 or less is within reach (7 widget pixels)
    new = view.said["adjusted"][-1][1]
    assert new == {"x": pytest.approx(0.0), "y": pytest.approx(0.0)}
    middle, side = view.guides
    assert middle[0] == (960, 0) and middle[1] == (960, 1080) and middle[3] == vw.LINE and middle[2] == pytest.approx(2.4)
    assert side[0] == (0, 540) and side[1] == (1920, 540)
    move(view, 960 + 16, 540)  # out of reach on x: stays where it is put, y is still pulled
    assert view.said["adjusted"][-1][1]["x"] == pytest.approx(16.0)
    assert len(view.guides) == 1 and view.guides[0][0][1] == 540
    move(view, 960 + 16, 540 + 16, keys=Qt.AltModifier)  # Alt: free
    assert view.said["adjusted"][-1][1] == {"x": pytest.approx(16.0), "y": pytest.approx(16.0)} and view.guides == ()


def test_the_edges_of_the_picture_are_pulled_to_the_edges_of_the_frame(view):
    c = clip(scale=40.0)  # 768 wide: from 576 to 1344
    lay(view, track(c), chosen=c)
    press(view, 960, 540)
    move(view, 960 - 576 + 8, 540 + 250)  # the left edge 8 from the frame's edge: pulled to it; nothing is near on the other way
    assert view.said["adjusted"][-1][1] == {"x": pytest.approx(-576.0), "y": pytest.approx(250.0)}
    assert len(view.guides) == 1
    a, b, wide, col = view.guides[0]
    # the line is kept inside the frame: half its width in from the edge
    assert close(a, (1.2, 0), 1e-6) and close(b, (1.2, 1080), 1e-6) and wide == pytest.approx(2.4) and col == vw.LINE
    move(view, 960 + 576 - 8, 540 + 250)  # the right edge: the same on the far side
    assert view.said["adjusted"][-1][1]["x"] == pytest.approx(576.0)
    assert close(view.guides[0][0], (1920 - 1.2, 0), 1e-6)


def test_the_nearer_of_two_pulls_wins(view):
    c = clip(scale=99.0)  # 1900.8 wide: from 9.6 to 1910.4, so its left edge is near the frame's and its middle too, when moved by -4
    lay(view, track(c), chosen=c)
    press(view, 960, 540)
    move(view, 960 - 4, 540)  # the left edge is 5.6 off the side, the middle 4 off the middle: the middle is the nearer
    assert view.said["adjusted"][-1][1]["x"] == pytest.approx(0.0) and view.said["adjusted"][-1][1]["y"] == pytest.approx(0.0)
    assert view.guides[0][0][0] == 960 and view.guides[0][1][0] == 960
    move(view, 960 - 8, 540)  # now the left edge (1.6 from the side) is nearer than the middle (8 from the middle)
    assert view.said["adjusted"][-1][1]["x"] == pytest.approx(-9.6)


def test_a_drag_on_a_corner_sizes_by_the_distance_from_the_pivot(view):
    c = clip(scale=50.0)
    lay(view, track(c), chosen=c)
    pivot = (960.0, 540.0)
    press(view, 480, 270)  # a corner, 550.7 from the pivot
    far = math.dist((480, 270), pivot)
    move(view, 960 - 480 * 1.5, 540 - 270 * 1.5)
    assert view.said["adjusted"][-1][1] == {"scale": pytest.approx(75.0)}
    move(view, 960 - 480 * 0.5, 540 - 270 * 0.5)
    assert view.said["adjusted"][-1][1] == {"scale": pytest.approx(25.0)}
    assert far == pytest.approx(math.hypot(480, 270))


def test_a_size_near_a_hundred_percent_is_pulled_to_it_unless_alt_is_down(view):
    c = clip(scale=50.0)
    lay(view, track(c), chosen=c)
    press(view, 480, 270)
    for ratio, want in ((1.99, 100.0), (2.02, 100.0), (1.96, 98.0), (2.04, 102.0)):
        move(view, 960 - 480 * ratio, 540 - 270 * ratio)
        assert view.said["adjusted"][-1][1]["scale"] == pytest.approx(want), ratio
    move(view, 960 - 480 * 1.99, 540 - 270 * 1.99, keys=Qt.AltModifier)
    assert view.said["adjusted"][-1][1]["scale"] == pytest.approx(99.5)


def test_sizing_from_the_pivots_own_place_does_not_divide_by_nothing(view):
    c = clip(scale=50.0).with_setting("anchor_x", 0.0).with_setting("anchor_y", 0.0)  # the pivot is the corner that is held
    lay(view, track(c), chosen=c)
    corner = vw.corners(vw.picture.place(c, view.frame, (1920.0, 1080.0), view.sequence))[0]
    press(view, *corner)
    assert view._drag["how"] == "size" and close(view._drag["about"], corner, 1e-6)
    move(view, corner[0] + 100, corner[1])
    assert math.isfinite(view.said["adjusted"][-1][1]["scale"])


def turned_to(centre, start, degrees):
    """Where `start` is after going `degrees` round `centre` on the screen."""
    a = math.radians(degrees)
    dx, dy = start[0] - centre[0], start[1] - centre[1]
    return (centre[0] + dx * math.cos(a) - dy * math.sin(a), centre[1] + dx * math.sin(a) + dy * math.cos(a))


def test_a_drag_beside_a_corner_turns_by_the_angle_it_goes_round_the_pivot(view):
    c = clip(scale=50.0)
    lay(view, track(c), chosen=c)
    start = (480 - 30, 270 - 20)  # outside, near the top left corner
    assert view._grip(*start) == "turn"
    centre = (960, 540)
    press(view, *start, keys=Qt.AltModifier)
    for degrees, want in ((30.0, 30.0), (-50.0, -50.0), (120.0, 120.0), (-120.0, -120.0), (200.0, -160.0), (-200.0, 160.0)):  # always the short way round
        move(view, *turned_to(centre, start, degrees), keys=Qt.AltModifier)
        assert view.said["adjusted"][-1][1] == {"turn": pytest.approx(want, abs=1e-6)}, degrees


def test_a_turn_adds_to_the_turn_the_clip_has_and_goes_the_short_way_round(view):
    c = clip(scale=10.0).with_setting("turn", 40.0)  # a small picture, so the left of it is a place to turn from
    lay(view, track(c), chosen=c)
    m = vw.picture.place(c, view.frame, (1920.0, 1080.0), view.sequence)
    start = (960 - 130.0, 540.0)  # left of the picture, round the pivot: 180 degrees
    far = min(math.dist(start, p) for p in vw.corners(m))
    assert 18 < far < 60 and view._grip(*start) == "turn" and not view._inside(c, *start)
    press(view, *start, keys=Qt.AltModifier)
    move(view, 960 - 130.0, 540.0 - 10.0, keys=Qt.AltModifier)  # a little up, over the line where the angle turns from 180 to -180
    # the angle went from 180 to -175.6 degrees: that is 4.4 more, not 355.6 less
    assert view.said["adjusted"][-1][1]["turn"] == pytest.approx(40.0 + math.degrees(math.atan(10 / 130)), abs=1e-6)


def test_a_turn_sticks_to_quarter_turns_and_shift_to_fifteen_degrees(view):
    c = clip(scale=50.0)
    lay(view, track(c), chosen=c)
    start, centre = (480 - 30, 270 - 20), (960, 540)
    press(view, *start)
    move(view, *turned_to(centre, start, 89.0))  # within 2 of a quarter turn: 90
    assert view.said["adjusted"][-1][1] == {"turn": pytest.approx(90.0)}
    move(view, *turned_to(centre, start, 87.0))  # 3 away: free
    assert view.said["adjusted"][-1][1] == {"turn": pytest.approx(87.0)}
    move(view, *turned_to(centre, start, 91.0), keys=Qt.AltModifier)
    assert view.said["adjusted"][-1][1] == {"turn": pytest.approx(91.0)}
    move(view, *turned_to(centre, start, 38.0), keys=Qt.ShiftModifier)
    assert view.said["adjusted"][-1][1] == {"turn": pytest.approx(45.0)}
    move(view, *turned_to(centre, start, 36.0), keys=Qt.ShiftModifier | Qt.AltModifier)  # shift decides even with alt
    assert view.said["adjusted"][-1][1] == {"turn": pytest.approx(30.0)}
    move(view, *turned_to(centre, start, -20.0), keys=Qt.ShiftModifier)
    assert view.said["adjusted"][-1][1] == {"turn": pytest.approx(-15.0)}


def test_letting_go_says_where_the_hand_ended_and_clears_the_guides(view):
    c = clip()
    lay(view, track(c), chosen=c)
    press(view, 960, 540)
    move(view, 960 + 100, 540 + 80)
    assert view.said["adjusted"][-1][2] is False
    release(view, 960 + 100, 540 + 80)
    assert view.said["adjusted"][-1] == (c.id, {"x": pytest.approx(100.0), "y": pytest.approx(80.0)}, True)
    assert view._drag is None and view.guides == ()
    press(view, 960, 540)
    move(view, 960 + 4, 540 + 3)  # pulled to the middle: the guides are up
    assert view.guides
    release(view, 960 + 4, 540 + 3)
    assert view.guides == ()
    n = len(view.said["adjusted"])
    release(view, 0, 0)
    assert len(view.said["adjusted"]) == n


def test_a_press_and_release_without_a_move_changes_nothing(view):
    c = clip()
    lay(view, track(c), chosen=c)
    press(view, 960, 540)
    release(view, 960, 540)
    assert view.said["adjusted"] == [] and view._drag is None


def test_the_clip_is_moved_by_the_values_it_had_at_the_press(view):
    """With keys on a setting the hand moves the value at the frame, and the window puts it on the key there."""
    c = clip().with_setting("x", (seq.Key(0, 0.0), seq.Key(100, 200.0)))
    lay(view, track(c), chosen=c)
    view.frame = 50
    press(view, 960 + 100, 540)
    move(view, 960 + 100 + 30, 540, keys=Qt.AltModifier)
    assert view.said["adjusted"][-1][1]["x"] == pytest.approx(130.0)


# ---------------------------------------------------------------- the picture thread

@pytest.fixture
def picture_thread():
    QApplication.instance() or QApplication([])
    r = vw.Renderer()
    heard = {"drawn": [], "scoped": [], "failed": [], "died": []}
    r.drawn.connect(heard["drawn"].append)
    r.scoped.connect(heard["scoped"].append)
    r.failed.connect(heard["failed"].append)
    r.died.connect(heard["died"].append)
    r.heard = heard
    yield r
    r.close()


def little(*clips, w=64, h=36):
    s = replace(seq.new_sequence("s", w, h, 25), tracks=(seq.Track(clips=tuple(clips)),))
    return seq.Project((s,), s.id), s


def waits(test, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if test():
            return True
        QTest.qWait(10)
    return False


def red(at=0, n=100, **kw):
    return seq.Clip(at, n, kind=seq.COLOUR).with_data(colour=(1.0, 0.0, 0.0))


@pytest.mark.graphics_card
def test_a_frame_grabbed_is_the_pictures_colours_at_full_size(picture_thread):
    p, s = little(red(0, 10), seq.Clip(10, 10, kind=seq.COLOUR).with_data(colour=(0.0, 0.0, 1.0)))
    im = picture_thread.grab(p, s, 5)
    assert (im.width(), im.height()) == (64, 36)
    c = im.pixelColor(30, 18)
    assert (c.red(), c.green(), c.blue()) == (255, 0, 0) or (c.red() > 240 and c.green() < 15 and c.blue() < 15)
    c = picture_thread.grab(p, s, 15, 0.5).pixelColor(10, 10)
    assert c.blue() > 240 and c.red() < 15


@pytest.mark.graphics_card
def test_what_is_shown_is_drawn_and_said_with_its_frame(picture_thread):
    p, s = little(red())
    picture_thread.show(p, s, 7)
    assert waits(lambda: 7 in picture_thread.heard["drawn"])
    picture_thread.show(p, s, 9)
    assert waits(lambda: 9 in picture_thread.heard["drawn"])


@pytest.mark.graphics_card
def test_the_scopes_get_a_picture_only_when_they_ask_for_one(picture_thread):
    p, s = little(red())
    picture_thread.show(p, s, 1)
    assert waits(lambda: 1 in picture_thread.heard["drawn"])
    assert picture_thread.heard["scoped"] == []
    picture_thread.wants_scope = True
    picture_thread.show(p, s, 2)
    assert waits(lambda: picture_thread.heard["scoped"])
    a = picture_thread.heard["scoped"][0]
    assert a.shape == (36, 64, 4) and a.dtype == np.uint8
    assert int(a[18, 30, 2]) > 240 and int(a[18, 30, 0]) < 15  # BGRA: the red is in the third place


@pytest.mark.graphics_card
def test_a_file_that_cant_be_opened_is_said_once(picture_thread, tmp_path):
    gone = str(tmp_path / "gone.mp4")
    p, s = little(seq.Clip(0, 50, kind=seq.FILE, source=gone))
    picture_thread.show(p, s, 3)
    assert waits(lambda: picture_thread.heard["failed"])
    for f in (4, 5, 6):
        picture_thread.show(p, s, f)
        assert waits(lambda f=f: f in picture_thread.heard["drawn"])
    assert picture_thread.heard["failed"] == [gone]


@pytest.mark.graphics_card
def test_frames_that_came_late_while_playing_are_counted_from_the_start_of_each_play(picture_thread):
    p, s = little(red())
    now = [0]
    picture_thread.show(p, s, 0)
    picture_thread.play(lambda: now[0])
    assert waits(lambda: 0 in picture_thread.heard["drawn"])
    for frame in (1, 2, 12, 112, 113, 213):  # steps of 1, 1, 10 (9 late), 100 (too long to be a late one), 1, 100
        now[0] = frame
        assert waits(lambda f=frame: f in picture_thread.heard["drawn"])
    assert picture_thread.late == 9
    now[0] = 114
    assert waits(lambda: 114 in picture_thread.heard["drawn"])
    now[0] = 116  # one late
    assert waits(lambda: 116 in picture_thread.heard["drawn"])
    assert picture_thread.late == 10
    picture_thread.stop()
    picture_thread.play(lambda: now[0])
    assert picture_thread.late == 0


@pytest.mark.graphics_card
def test_a_clock_decides_the_frame_shown_and_stop_gives_it_back(picture_thread):
    p, s = little(red())
    picture_thread.show(p, s, 20)
    assert waits(lambda: 20 in picture_thread.heard["drawn"])
    picture_thread.play(lambda: 33)
    assert waits(lambda: 33 in picture_thread.heard["drawn"])
    picture_thread.stop()
    n = len(picture_thread.heard["drawn"])
    picture_thread.show(p, s, 21)
    assert waits(lambda: 21 in picture_thread.heard["drawn"][n:])


@pytest.mark.graphics_card
def test_work_is_done_on_the_picture_thread_and_its_mistakes_come_back_to_who_asked(picture_thread):
    import threading
    assert picture_thread.ask(lambda painter: threading.current_thread().name) == "video picture"

    def bad(painter):
        raise ValueError("no")
    with pytest.raises(ValueError, match="no"):
        picture_thread.ask(bad)
    assert picture_thread.ask(lambda painter: 5) == 5  # still working


def test_nothing_is_asked_of_a_thread_that_is_closed(picture_thread):
    picture_thread.close()
    assert picture_thread.ask(lambda painter: 5) is None
    assert not picture_thread._thread.is_alive()


# ---------------------------------------------------------------- the small pictures

@pytest.fixture
def thumbs():
    QApplication.instance() or QApplication([])
    t = vw.Thumbs()
    t.arrived = []
    t.came.connect(lambda: t.arrived.append(1))
    yield t
    t.close()


def got(t, c, at=0.0, shape=(16, 9)):
    """What the thumbnails give for a clip, waiting for it to be made."""
    pm = t.get(c, at, shape)
    if pm is None:
        n = len(t.arrived)
        assert waits(lambda: len(t.arrived) > n), "it never came"
        pm = t.get(c, at, shape)
    return pm


@pytest.mark.graphics_card
def test_a_small_picture_comes_later_and_is_then_there_at_once(thumbs):
    c = red()
    assert thumbs.get(c, 0.0, (16, 9)) is None
    pm = got(thumbs, c)
    assert isinstance(pm, QPixmap) and (pm.width(), pm.height()) == (114, 64)
    px = pm.toImage().pixelColor(50, 30)
    assert px.red() > 240 and px.green() < 15 and px.blue() < 15
    assert thumbs.get(c, 0.0, (16, 9)) is not None


@pytest.mark.graphics_card
def test_a_small_picture_is_as_wide_to_high_as_asked_and_not_narrower_than_eight(thumbs):
    pm = got(thumbs, red(), shape=(1, 1))
    assert (pm.width(), pm.height()) == (64, 64)
    pm = got(thumbs, red(), shape=(1, 20))
    assert (pm.width(), pm.height()) == (8, 64)
    pm = got(thumbs, red(), shape=(4, 1))
    assert (pm.width(), pm.height()) == (256, 64)


@pytest.mark.graphics_card
def test_pictures_of_a_file_are_kept_for_each_half_second_of_it_and_other_clips_for_one_moment(thumbs):
    f = seq.Clip(0, 100, kind=seq.FILE, source="")  # a file that isn't there: black, but kept all the same
    got(thumbs, f, 0.0)
    assert thumbs.get(f, 0.4, (16, 9)) is not None  # the same half second
    assert thumbs.get(f, 0.5, (16, 9)) is None  # the next one
    assert thumbs.get(f, -3.0, (16, 9)) is not None  # before the start is the start
    c = red()
    got(thumbs, c, 0.0)
    assert thumbs.get(c, 9.0, (16, 9)) is not None  # a colour is one picture
    assert thumbs.get(c, 0.0, (16, 9)) is not None and thumbs.get(c, 0.0, (4, 3)) is None  # another shape is another picture


@pytest.mark.graphics_card
def test_the_picture_of_a_clip_is_by_what_it_shows(thumbs):
    blue = seq.Clip(0, 100, kind=seq.COLOUR).with_data(colour=(0.0, 0.0, 1.0))
    a, b = got(thumbs, red()), got(thumbs, blue)
    assert a.toImage().pixelColor(5, 5).red() > 240 and b.toImage().pixelColor(5, 5).blue() > 240
