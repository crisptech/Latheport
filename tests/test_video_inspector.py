"""The panel beside the picture of the video editor (latheport/video/inspector.py): which settings a clip shows, what a change of one
asks for, keyframes, wheels, curves, titles and the buttons that start work. Then the sound effects rack: its settings as a value
(latheport/sound/rack.py), its cards (latheport/sound/rackpanel.py) and the way the editor's window shows and changes them; and the
colour tags of an HDR export."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMenu

pytest.importorskip("reelport")
from latheport.video import inspector as ins_mod
from latheport.video import sequence as seq
from latheport.video import titles


@pytest.fixture
def ins():
    QApplication.instance() or QApplication([])
    w = ins_mod.Inspector()
    w.resize(320, 900)
    w.show()
    w.said = []
    w.asked.connect(lambda words, change, same: w.said.append((words, change, same)))
    w.heard = {n: [] for n in ("rack_asked", "track_asked", "speed_asked", "sample", "range_shown", "job", "look_asked", "jumped")}
    w.track_asked.connect(lambda words, change, same: w.heard["track_asked"].append((words, change, same)))
    w.speed_asked.connect(lambda by, ripple: w.heard["speed_asked"].append((by, ripple)))
    for n in ("sample", "range_shown", "job", "jumped"):
        getattr(w, n).connect(w.heard[n].append)
    w.rack_asked.connect(lambda: w.heard["rack_asked"].append(1))
    w.look_asked.connect(lambda: w.heard["look_asked"].append(1))
    yield w
    w.deleteLater()


VIDEO_TRACK = seq.Track(kind=seq.VIDEO, name="Video 1")
SOUND_TRACK = seq.Track(kind=seq.SOUND, name="Sound 1")


def film(**kw):
    return seq.Clip(10, 100, kind=kw.pop("kind", seq.FILE), source=kw.pop("source", "a.mp4"), **kw)


def shown(w):
    return {n for n, s in w.sections.items() if s.isVisibleTo(w)}


def last(w):
    return w.said[-1]


def nth(w, n=-1):
    return w.said[n]


def make(w, c, track=VIDEO_TRACK, frame=20, **kw):
    w.show_clip(track, c, frame, **kw)
    return c


# ---------------------------------------------------------------- words

def test_blends_are_spoken_in_british_words():
    assert ins_mod.spoken("normal") == "Normal"
    assert ins_mod.spoken("color-burn") == "Colour burn"
    assert ins_mod.spoken("soft-light") == "Soft light"
    assert ins_mod.spoken("lighter-color") == "Lighter colour"


# ---------------------------------------------------------------- one setting

def row_of(name):
    QApplication.instance() or QApplication([])
    r = ins_mod.Row(name, seq.SETTINGS[name])
    r.heard = []
    r.changed.connect(lambda n, v: r.heard.append((n, v)))
    return r


def test_a_row_reaches_its_values_with_the_slider_and_takes_any_with_the_box():
    r = row_of("scale")  # the slider goes from 0 to 300, the box from 0 to 2000
    assert (r.low, r.high) == (0, 300) and r.box.maximum() == 2000
    r.slider.setValue(500)
    assert r.heard[-1] == ("scale", 150.0)
    r.slider.setValue(1000)
    assert r.heard[-1] == ("scale", 300.0)
    r.box.setValue(1500.0)
    assert r.heard[-1] == ("scale", 1500.0)


def test_the_slider_has_a_sticky_place_where_a_setting_began():
    r = row_of("scale")  # 100 is at 333.3 of 1000; 0.8 % of 300 is 2.4 either side
    for v in (331, 333, 335, 336):
        r.slider.setValue(v)
        assert r.heard[-1] == ("scale", 100.0), v
    r.slider.setValue(320)
    assert r.heard[-1][1] == pytest.approx(96.0)
    r.slider.setValue(345)
    assert r.heard[-1][1] == pytest.approx(103.5)


def test_a_row_shows_a_value_without_saying_anything_changed():
    r = row_of("scale")
    r.set(150.0, 1)
    assert r.heard == [] and r.box.value() == 150.0 and r.slider.value() == 500 and r.key.state == 1
    r.set(9000.0, 2)  # beyond the slider: it stops at the end, the box keeps the number
    assert r.slider.value() == 1000 and r.box.value() == 2000.0 and r.key.state == 2
    r.set(-5.0, 0)
    assert r.slider.value() == 0 and r.key.state == 0 and r.heard == []
    r = row_of("x")  # from -1000 to 1000
    r.set(-500.0, 0)
    assert r.slider.value() == 250 and r.box.value() == -500.0


def test_a_row_reads_its_label_unit_and_steps_from_the_setting():
    assert row_of("opacity").label.text() == "Opacity" and row_of("opacity").box.suffix() == " %"
    assert row_of("turn").box.suffix() == "°" and row_of("contrast").box.suffix() == ""
    assert row_of("x").box.suffix() == " px"
    assert row_of("lift_hue").label.text() == "Hue"  # a wheel's setting: what comes after the comma
    assert row_of("mask_w").label.text() == "Width"
    assert row_of("exposure").box.decimals() == 2 and row_of("exposure").box.singleStep() == 0.05
    assert row_of("scale").box.decimals() == 1 and row_of("scale").box.singleStep() == 0.5
    assert row_of("opacity").box.singleStep() == 1
    assert row_of("contrast").box.value() == 0 and row_of("opacity").box.value() == 100


def test_a_double_click_goes_back_to_where_a_setting_began():
    r = row_of("opacity")
    r.mouseDoubleClickEvent(None)
    assert r.heard == [("opacity", 100.0)]


def test_the_keyframe_button_asks_and_its_menu_says_where():
    r = row_of("opacity")
    keyed, ways = [], []
    r.keyed.connect(keyed.append)
    r.ways.connect(lambda n, p: ways.append((n, p)))
    r.key.click()
    r.key.customContextMenuRequested.emit(QPoint(3, 4))
    assert keyed == ["opacity"] and ways[0][0] == "opacity" and ways[0][1] == r.key.mapToGlobal(QPoint(3, 4))


def test_a_key_shows_none_elsewhere_or_here_and_a_row_without_keys_hides_the_button():
    k = ins_mod.KeyButton("x")
    assert k.state == 0
    k.set(2)
    assert k.state == 2
    r = ins_mod.Row("level", seq.SETTINGS["level"], False)
    r.show()
    assert not r.key.isVisibleTo(r)
    r = ins_mod.Row("level", seq.SETTINGS["level"])
    r.show()
    assert r.key.isVisibleTo(r)


# ---------------------------------------------------------------- colour wheels

def wheel():
    QApplication.instance() or QApplication([])
    w = ins_mod.Wheel("Dark parts")
    w.heard = []
    w.changed.connect(lambda h, m: w.heard.append((h, m)))
    return w


def press_at(w, x, y, kind=QMouseEvent.MouseButtonPress, buttons=Qt.LeftButton):
    p = QPointF(x, y)
    QApplication.sendEvent(w, QMouseEvent(kind, p, w.mapToGlobal(p), Qt.LeftButton, buttons, Qt.NoModifier))


def test_a_wheel_turns_a_place_into_a_hue_and_a_distance_into_how_much():
    w = wheel()  # 92 square: the middle is (46, 46) and the edge of what counts is 36 from it
    press_at(w, 46 + 36, 46)
    assert w.heard[-1] == (pytest.approx(0.0), pytest.approx(100.0))
    press_at(w, 46, 46 - 18)  # up
    assert w.heard[-1] == (pytest.approx(90.0), pytest.approx(50.0))
    press_at(w, 46 - 18, 46)
    assert w.heard[-1] == (pytest.approx(180.0), pytest.approx(50.0))
    press_at(w, 46, 46 + 36)  # down: 270, not -90
    assert w.heard[-1] == (pytest.approx(270.0), pytest.approx(100.0))
    press_at(w, 46 + 60, 46 - 60)  # beyond the edge: no more than all
    assert w.heard[-1][1] == 100.0 and w.heard[-1][0] == pytest.approx(45.0)
    assert (w.hue, w.much) == w.heard[-1]


def test_a_wheel_near_its_middle_is_no_colour_and_a_drag_goes_on_changing_it():
    w = wheel()
    press_at(w, 46 + 1.4, 46)  # 3.9 of 100
    assert w.heard[-1][1] == 0.0
    press_at(w, 46 + 1.5, 46)  # 4.2 of 100
    assert w.heard[-1][1] == pytest.approx(1.5 / 36 * 100)
    n = len(w.heard)
    press_at(w, 46, 46 - 18, QMouseEvent.MouseMove, Qt.LeftButton)
    assert len(w.heard) == n + 1 and w.heard[-1][0] == pytest.approx(90.0)
    press_at(w, 46 - 18, 46, QMouseEvent.MouseMove, Qt.NoButton)  # a move with no button down does nothing
    assert len(w.heard) == n + 1


def test_a_wheel_shown_says_nothing_and_a_double_click_takes_the_colour_away():
    w = wheel()
    w.set(120.0, 40.0)
    assert w.heard == [] and (w.hue, w.much) == (120.0, 40.0)
    w.mouseDoubleClickEvent(None)
    assert w.heard == [(120.0, 0.0)] and w.much == 0.0 and w.hue == 120.0


# ---------------------------------------------------------------- sections

def test_a_section_opens_and_shuts_and_can_put_it_all_back():
    QApplication.instance() or QApplication([])
    s = ins_mod.Section("Noise", True)
    s.show()
    said = []
    s.reset.connect(lambda: said.append(1))
    assert not s.body.isVisibleTo(s) and s.button.arrowType() == Qt.RightArrow and not s.button.isChecked()
    s.button.click()
    assert s.body.isVisibleTo(s) and s.button.arrowType() == Qt.DownArrow
    s.back.click()
    assert said == [1] and s.back.accessibleName() == "Reset Noise" and s.back.text() == "Reset"
    open_one = ins_mod.Section("Place")
    open_one.show()
    assert open_one.body.isVisibleTo(open_one) and open_one.button.isChecked()


# ---------------------------------------------------------------- which settings a clip has

COMMON = {"Place", "Colour", "Wheels", "Colour range", "Curves", "Look", "Mask"}
TABLE = [
    (seq.VIDEO, seq.FILE, COMMON | {"Crop", "Steady", "Noise", "Green screen", "Speed"}),
    (seq.VIDEO, seq.STILL, COMMON | {"Crop", "Noise", "Green screen"}),
    (seq.VIDEO, seq.TITLE, COMMON | {"Crop", "Green screen", "Text"}),
    (seq.VIDEO, seq.COLOUR, COMMON | {"Crop", "Fill"}),
    (seq.VIDEO, seq.ADJUST, COMMON),
    (seq.VIDEO, seq.SEQUENCE, COMMON | {"Crop", "Green screen", "Speed"}),
    (seq.SOUND, seq.FILE, {"Sound", "Speed"}),
    (seq.SOUND, seq.SEQUENCE, {"Sound", "Speed"}),
    (seq.SOUND, seq.STILL, {"Sound"}),
]


@pytest.mark.parametrize("track_kind,kind,want", TABLE, ids=lambda x: x if isinstance(x, str) else "")
def test_each_kind_of_clip_shows_the_sections_that_fit_it(ins, track_kind, kind, want):
    t = seq.Track(kind=track_kind, name="T")
    c = seq.Clip(10, 100, kind=kind, source="a.mp4").with_data(title="[]")
    ins.show_clip(t, c, 20)
    assert shown(ins) == want
    assert not ins.empty.isVisibleTo(ins)


def test_without_a_clip_a_sound_track_has_its_own_settings_and_nothing_else_is_shown(ins):
    ins.show_clip(None, None, 0, track=SOUND_TRACK)
    assert shown(ins) == {"Track"} and not ins.sections["Track"].back.isVisibleTo(ins)
    assert ins.empty.isVisibleTo(ins)
    ins.show_clip(None, None, 0, track=VIDEO_TRACK)
    assert shown(ins) == set() and ins.title.text() == "Video 1"
    ins.show_clip(None, None, 0)
    assert shown(ins) == set() and ins.title.text() == ""
    ins.show_clip(VIDEO_TRACK, film(), 20, track=SOUND_TRACK)  # a clip is chosen: the track's settings stay out
    assert "Track" not in shown(ins)


def test_a_sound_track_shows_its_level_pan_and_how_many_effects_are_on(ins):
    from latheport.sound import rack as rk
    t = replace(SOUND_TRACK, level=-6.0, pan=25.0, rack=(rk.EQ(on=False), rk.Compress(), rk.Limit()))
    ins.show_clip(None, None, 0, track=t)
    assert ins.title.text() == "Sound 1" and ins.track_rows["level"].box.value() == -6.0 and ins.track_rows["pan"].box.value() == 25.0
    assert ins.rack.text() == "Rack… (2 on)"
    ins.show_clip(None, None, 0, track=replace(t, rack=(rk.EQ(on=False),)))
    assert ins.rack.text() == "Rack…"
    ins.show_clip(None, None, 0, track=replace(t, rack=()))
    assert ins.rack.text() == "Rack…"
    ins.rack.click()
    assert ins.heard["rack_asked"] == [1]


def test_a_change_to_the_tracks_level_or_pan_is_asked_for_that_track(ins):
    ins.show_clip(None, None, 0, track=SOUND_TRACK)
    ins.track_rows["level"].changed.emit("level", -12.0)
    ins.track_rows["pan"].changed.emit("pan", 40.0)
    (w1, c1, s1), (w2, c2, s2) = ins.heard["track_asked"]
    assert (w1, s1, w2, s2) == ("Track's level", "track level", "Track's pan", "track pan")
    t = c2(c1(SOUND_TRACK))
    assert (t.level, t.pan) == (-12.0, 40.0) and t.name == "Sound 1"


def test_the_title_names_the_clip_and_how_many_are_chosen(ins):
    make(ins, film(name="Beach"))
    assert ins.title.text() == "Beach"
    make(ins, film(name="Beach"), many=3)
    assert ins.title.text() == "Beach  and 2 more"
    make(ins, film(name="Beach"), many=2)
    assert ins.title.text() == "Beach  and 1 more"
    for kind, words in ((seq.FILE, "Clip"), (seq.STILL, "Clip"), (seq.TITLE, "Title"), (seq.COLOUR, "Colour"), (seq.ADJUST, "Adjustment")):
        ins.show_clip(VIDEO_TRACK, seq.Clip(0, 10, kind=kind).with_data(title="[]"), 0)
        assert ins.title.text() == words, kind


def test_a_clip_that_cant_move_shows_no_place_rows(ins):
    make(ins, seq.Clip(10, 100, kind=seq.ADJUST))
    for n in ("x", "y", "scale", "stretch", "turn", "anchor_x", "anchor_y"):
        assert not ins.rows[n].isVisibleTo(ins), n
    assert ins.rows["opacity"].isVisibleTo(ins)
    make(ins, film())
    for n in ("x", "y", "scale", "stretch", "turn", "anchor_x", "anchor_y"):
        assert ins.rows[n].isVisibleTo(ins), n


def test_the_values_shown_are_those_at_the_frame_and_a_key_says_where_it_is(ins):
    c = film(skip=5).with_setting("opacity", 40.0).with_setting("x", (seq.Key(5, 0.0), seq.Key(105, 100.0)))
    # frame 20 is 10 into the clip, so 15 into its source
    make(ins, c, frame=20)
    assert ins.rows["opacity"].box.value() == 40.0 and ins.rows["opacity"].key.state == 0
    assert ins.rows["x"].box.value() == pytest.approx(10.0) and ins.rows["x"].key.state == 1
    ins.refresh(10)  # the first key is here: 5 of the source
    assert ins.rows["x"].key.state == 2 and ins.rows["x"].box.value() == pytest.approx(0.0)
    ins.refresh(11)
    assert ins.rows["x"].key.state == 1
    ins.refresh(110)  # the second key, one past the clip's last picture, whose value is the one shown
    assert ins.rows["x"].key.state == 2 and ins.rows["x"].box.value() == pytest.approx(99.0)
    assert ins.frame == 110


def test_before_or_after_the_clip_the_values_are_those_of_its_first_or_last_frame(ins):
    c = film(skip=0).with_setting("x", (seq.Key(0, 0.0), seq.Key(99, 99.0)))
    make(ins, c, frame=20)
    ins.refresh(0)
    assert ins.rows["x"].box.value() == pytest.approx(0.0)
    ins.refresh(5000)
    assert ins.rows["x"].box.value() == pytest.approx(99.0)
    ins.refresh(109)
    assert ins.rows["x"].box.value() == pytest.approx(99.0)
    ins.refresh(108)
    assert ins.rows["x"].box.value() == pytest.approx(98.0)


def test_refreshing_with_no_clip_does_nothing(ins):
    ins.refresh(30)
    assert ins.frame == 30


def test_wheels_show_the_hue_and_amount_at_the_frame(ins):
    c = film().with_setting("lift_hue", 200.0).with_setting("lift_much", 30.0).with_setting("gain_hue", (seq.Key(0, 10.0), seq.Key(100, 110.0)))
    make(ins, c, frame=60)
    assert (ins.wheels["lift"].hue, ins.wheels["lift"].much) == (200.0, 30.0)
    assert ins.wheels["gain"].hue == pytest.approx(60.0)
    assert (ins.wheels["gamma"].hue, ins.wheels["gamma"].much) == (0.0, 0.0)


def test_the_mixing_mask_look_and_the_rest_are_shown_from_the_clip(ins):
    c = film(blend="multiply", mask="rectangle", mask_turned=True, look="C:\\luts\\warm.cube", key=(0.2, 0.4, 0.6))
    make(ins, c)
    assert ins.blend.currentData() == "multiply" and ins.blend.currentText() == "Multiply"
    assert ins.mask.currentData() == "rectangle" and ins.turned.isChecked()
    assert ins.look_name.text() == "warm.cube" and ins.key_colour.colour == [0.2, 0.4, 0.6]
    make(ins, film(look="/home/luts/cool.cube"))
    assert ins.look_name.text() == "cool.cube" and not ins.turned.isChecked() and ins.mask.currentData() == "" and ins.blend.currentData() == "normal"
    make(ins, film())
    assert ins.look_name.text() == "None"
    assert len([i for i in range(ins.blend.count()) if ins.blend.itemData(i)]) == len(ins_mod.BLENDS) == 27


def test_a_colour_range_steady_and_a_mask_turn_their_controls_on_only_when_there_is_something(ins):
    make(ins, film())
    assert not ins.rows["only_near"].isEnabled() and not ins.rows["only_soft"].isEnabled() and not ins.only_show.isEnabled()
    assert not ins.rows["steady"].isEnabled() and ins.steady.text() == "Hold the picture still" and not ins.follow.isEnabled()
    assert ins.only_colour.colour == [0.5, 0.5, 0.5]
    make(ins, film(mask="ellipse").with_data(only=(0.1, 0.2, 0.3), steady="x"))
    assert ins.rows["only_near"].isEnabled() and ins.rows["only_soft"].isEnabled() and ins.only_show.isEnabled()
    assert ins.rows["steady"].isEnabled() and ins.steady.text() == "Look at the movement again" and ins.follow.isEnabled()
    assert ins.only_colour.colour == [0.1, 0.2, 0.3]
    make(ins, seq.Clip(10, 100, kind=seq.STILL, mask="ellipse"))
    assert not ins.follow.isEnabled()  # only a file can be followed


def test_the_speed_shows_as_a_percent_and_backwards_and_a_keyed_speed_is_left_alone(ins):
    make(ins, film(speed=0.5))
    assert ins.speed.value() == 50.0 and not ins.backwards.isChecked()
    make(ins, film(speed=-2.0))
    assert ins.speed.value() == 200.0 and ins.backwards.isChecked()
    make(ins, film(speed=(seq.Key(0, 1.0), seq.Key(50, 3.0))))
    assert ins.speed.value() == 200.0 and ins.backwards.isChecked()


def test_the_speed_button_asks_for_times_the_speed_and_whether_the_rest_moves_along(ins):
    make(ins, film())
    ins.speed.setValue(250.0)
    go = next(b for b in ins.findChildren(type(ins.steady)) if b.text() == "Set")
    go.click()
    assert ins.heard["speed_asked"] == [(2.5, True)]
    ins.backwards.setChecked(True)
    ins.ripple.setChecked(False)
    go.click()
    assert ins.heard["speed_asked"][-1] == (-2.5, False)


def test_a_colour_clip_shows_its_colour(ins):
    make(ins, seq.Clip(0, 10, kind=seq.COLOUR).with_data(colour=(0.3, 0.2, 0.1)))
    assert ins.fill.colour == [0.3, 0.2, 0.1]
    make(ins, seq.Clip(0, 10, kind=seq.COLOUR))
    assert ins.fill.colour == [0.0, 0.0, 0.0]


# ---------------------------------------------------------------- changing

def apply(w, c, n=-1):
    return w.said[n][1](c)


def test_a_value_set_goes_on_the_setting_and_on_the_key_here_when_there_are_keys(ins):
    c = make(ins, film(skip=5), frame=20)
    ins.rows["opacity"].box.setValue(30.0)
    words, change, same = last(ins)
    assert (words, same) == ("Opacity", "setting opacity")
    assert change(c).setting("opacity") == 30.0
    k = c.with_setting("opacity", (seq.Key(0, 100.0), seq.Key(15, 80.0)))
    ins.show_clip(VIDEO_TRACK, k, 20)  # 15 into the source: the second key
    ins.rows["opacity"].box.setValue(30.0)
    got = apply(ins, k).setting("opacity")
    assert [(x.at, x.value) for x in got] == [(0, 100.0), (15, 30.0)]
    ins.refresh(30)  # 25 into the source: a new key
    ins.rows["opacity"].box.setValue(10.0)
    got = apply(ins, k).setting("opacity")
    assert [(x.at, x.value) for x in got] == [(0, 100.0), (15, 80.0), (25, 10.0)]


def test_a_value_set_before_or_after_the_clip_goes_on_its_first_or_last_frame(ins):
    k = film(skip=0).with_setting("x", (seq.Key(0, 0.0), seq.Key(99, 9.0)))
    ins.show_clip(VIDEO_TRACK, k, 0)
    ins.refresh(0)
    ins.rows["x"].box.setValue(7.0)
    assert [(x.at, x.value) for x in apply(ins, k).setting("x")] == [(0, 7.0), (99, 9.0)]
    ins.refresh(900)
    ins.rows["x"].box.setValue(8.0)
    assert [(x.at, x.value) for x in apply(ins, k).setting("x")] == [(0, 0.0), (99, 8.0)]


def test_the_keyframe_button_puts_a_key_here_that_keeps_the_value_and_takes_it_away_again(ins):
    c = make(ins, film(skip=5).with_setting("opacity", 40.0), frame=20)
    ins.rows["opacity"].keyed.emit("opacity")
    words, change, same = last(ins)
    assert (words, same) == ("Keyframe", "")
    keyed = change(c)
    assert [(x.at, x.value) for x in keyed.setting("opacity")] == [(15, 40.0)]
    assert change(keyed).setting("opacity") == 40.0  # a key where there is one: gone, and what is left is its value
    longer = c.with_setting("opacity", (seq.Key(0, 0.0), seq.Key(100, 100.0)))
    more = change(longer).setting("opacity")
    assert [(x.at, x.value) for x in more] == [(0, 0.0), (15, 15.0), (100, 100.0)]


def test_a_key_at_the_ends_of_the_clip_is_where_the_clip_begins_or_ends(ins):
    c = make(ins, film(skip=5).with_setting("opacity", 40.0), frame=0)  # before the clip: its first frame
    ins.rows["opacity"].keyed.emit("opacity")
    assert [x.at for x in apply(ins, c).setting("opacity")] == [5]
    ins.refresh(1000)
    ins.rows["opacity"].keyed.emit("opacity")
    assert [x.at for x in apply(ins, c).setting("opacity")] == [5 + 99]


def test_the_ways_menu_has_the_ways_the_keys_before_and_after_and_a_way_to_clear_them(ins):
    c = film(skip=5).with_setting("opacity", (seq.Key(0, 0.0), seq.Key(10, 50.0, "ease"), seq.Key(40, 100.0)))
    ins.show_clip(VIDEO_TRACK, c, 30)  # 25 into the source: after the second key
    ins._ways("opacity", QPoint(5, 5))
    m = ins.findChildren(QMenu)[-1]
    acts = {a.text(): a for a in m.actions() if a.text()}
    assert list(acts) == ["Straight", "Slow at both ends", "Slow at the start", "Slow at the end", "Stay, then jump", "Keyframe before", "Keyframe after",
                          "Take all its keyframes away"]
    assert [a.isChecked() for a in list(acts.values())[:5]] == [False, True, False, False, False]  # the key before: ease
    assert all(a.isEnabled() for a in acts.values())
    acts["Slow at the end"].trigger()
    words, change, same = last(ins)
    assert (words, same) == ("Keyframe's way on", "")
    assert [x.how for x in change(c).setting("opacity")] == [seq.LINEAR, "ease-out", seq.LINEAR]
    acts["Keyframe before"].trigger()
    acts["Keyframe after"].trigger()
    assert ins.heard["jumped"] == [10 - 5 + 10, 40 - 5 + 10]
    acts["Take all its keyframes away"].trigger()
    words, change, _ = last(ins)
    assert words == "No keyframes" and change(c).setting("opacity") == pytest.approx(75.0, abs=0.01)  # what it is at this frame, now kept
    m.close()


def test_the_ways_menu_of_a_setting_with_no_keys_is_off(ins):
    c = make(ins, film().with_setting("opacity", 50.0), frame=20)
    ins._ways("opacity", QPoint(5, 5))
    m = ins.findChildren(QMenu)[-1]
    assert not any(a.isEnabled() for a in m.actions() if a.text())
    m.close()
    k = c.with_setting("opacity", (seq.Key(0, 0.0), seq.Key(10, 50.0)))
    ins.show_clip(VIDEO_TRACK, k, 20)
    ins._ways("opacity", QPoint(5, 5))
    m = ins.findChildren(QMenu)[-1]
    acts = {a.text(): a for a in m.actions() if a.text()}
    assert acts["Keyframe before"].isEnabled() and not acts["Keyframe after"].isEnabled()  # 10 into the source: the last key is at 10
    m.close()


def test_a_way_is_given_to_the_key_at_or_before_the_frame_and_none_when_before_the_first(ins):
    c = film(skip=0).with_setting("opacity", (seq.Key(10, 0.0), seq.Key(40, 100.0)))
    ins.show_clip(VIDEO_TRACK, c, 10 + 25)  # 25 into the source
    ins._ways("opacity", QPoint(1, 1))
    m = ins.findChildren(QMenu)[-1]
    next(a for a in m.actions() if a.text() == "Stay, then jump").trigger()
    assert [x.how for x in apply(ins, c).setting("opacity")] == [seq.HOLD, seq.LINEAR]
    m.close()
    ins.show_clip(VIDEO_TRACK, c, 10 + 40)  # on the second key
    ins._ways("opacity", QPoint(1, 1))
    m = ins.findChildren(QMenu)[-1]
    acts = {a.text(): a for a in m.actions() if a.text()}
    assert acts["Straight"].isChecked() and not acts["Keyframe after"].isEnabled()
    acts["Stay, then jump"].trigger()
    assert [x.how for x in apply(ins, c).setting("opacity")] == [seq.LINEAR, seq.HOLD]
    m.close()


def test_resetting_a_section_puts_back_every_setting_of_its_group_and_no_other(ins):
    c = film().with_setting("x", 50.0).with_setting("opacity", 20.0).with_setting("contrast", 30.0).with_setting("look_much", 40.0)
    ins.show_clip(VIDEO_TRACK, c, 20)
    ins.sections["Place"].back.click()
    words, change, _ = last(ins)
    got = change(c)
    assert words == "Reset" and got.setting("x") == 0.0 and got.setting("opacity") == 100.0 and got.setting("contrast") == 30.0
    ins.sections["Colour"].back.click()
    got = apply(ins, c)
    assert got.setting("contrast") == 0.0 and got.setting("x") == 50.0 and got.setting("look_much") == 40.0  # the look's own amount is kept
    ins.sections["Noise"].back.click()
    assert apply(ins, c.with_setting("clean", 5.0)).setting("clean") == 0.0
    ins.sections["Wheels"].back.click()
    names = {n for n, s in seq.SETTINGS.items() if s.group == "Wheels"}
    w = c
    for n in names:
        w = w.with_setting(n, 1.0)
    assert not {n for n, _ in apply(ins, w).settings} & names


def test_the_other_resets_take_back_what_they_name(ins):
    c = film(key=(0.1, 0.9, 0.1), look="a.cube", curves=(("rgb", ((0.0, 0.1), (1.0, 1.0))),), mask="ellipse").with_data(only=(0.5, 0.5, 0.5), steady="x")
    c = c.with_setting("key_near", 50.0).with_setting("mask_x", 10.0).with_setting("steady", 80.0).with_setting("look_much", 20.0)
    make(ins, c)
    ins.sections["Green screen"].back.click()
    got = apply(ins, c)
    assert got.key is None and got.setting("key_near") == 20.0 and got.setting("mask_x") == 10.0 and last(ins)[0] == "No green screen"
    ins.sections["Steady"].back.click()
    got = apply(ins, c)
    assert got.get("steady") is None and got.setting("steady") == 50.0 and got.get("only") == (0.5, 0.5, 0.5) and last(ins)[0] == "As it was filmed"
    ins.sections["Colour range"].back.click()
    got = apply(ins, c)
    assert got.get("only") is None and got.get("steady") == "x" and last(ins)[0] == "Every colour"
    ins.sections["Curves"].back.click()
    assert apply(ins, c).curves == () and last(ins)[0] == "Reset the curves"
    ins.sections["Look"].back.click()
    got = apply(ins, c)
    assert got.look == "" and got.setting("look_much") == 100.0 and last(ins)[0] == "Reset the look"
    ins.sections["Mask"].back.click()
    got = apply(ins, c)
    assert got.setting("mask_x") == 50.0 and got.mask == "ellipse"


def test_choosing_a_mixing_or_mask_asks_for_it_and_a_switch_for_its_side(ins):
    c = make(ins, film())
    ins.blend.setCurrentIndex(ins.blend.findData("screen"))
    ins.blend.activated.emit(ins.blend.currentIndex())
    assert last(ins)[0] == "Mixing" and apply(ins, c).blend == "screen" and last(ins)[2] == ""
    ins.mask.setCurrentIndex(2)
    ins.mask.activated.emit(2)
    assert last(ins)[0] == "Mask" and apply(ins, c).mask == "rectangle"
    ins.turned.click()
    assert apply(ins, c).mask_turned is True and last(ins)[0] == "Mask"
    ins.turned.click()
    assert apply(ins, c).mask_turned is False


def test_a_wheel_moved_sets_its_hue_and_amount_together_as_one_step(ins):
    c = make(ins, film())
    ins.wheels["gamma"].changed.emit(210.0, 55.0)
    words, change, same = last(ins)
    assert (words, same) == ("Colour wheels", "wheel gamma")
    got = change(c)
    assert got.setting("gamma_hue") == 210.0 and got.setting("gamma_much") == 55.0 and got.setting("lift_hue") == 0.0
    k = c.with_setting("gamma_hue", (seq.Key(5, 0.0), seq.Key(60, 60.0)))
    ins.show_clip(VIDEO_TRACK, k, 30)  # 20 into the source
    ins.wheels["gamma"].changed.emit(10.0, 5.0)
    got = apply(ins, k).setting("gamma_hue")
    assert [(x.at, x.value) for x in got] == [(5, 0.0), (20, 10.0), (60, 60.0)]


def test_the_curves_choose_a_channel_and_a_change_keeps_the_others(ins):
    c = film(curves=(("red", ((0.0, 0.0), (0.5, 0.7), (1.0, 1.0))),))
    make(ins, c)
    assert [tuple(p) for p in ins.curve.points] == [(0.0, 0.0), (1.0, 1.0)]
    ins.channel.setCurrentIndex(1)
    ins.channel.activated.emit(1)
    assert [tuple(p) for p in ins.curve.points] == [(0.0, 0.0), (0.5, 0.7), (1.0, 1.0)] and ins.curve.channel == "r"
    ins.channel.setCurrentIndex(3)
    ins.channel.activated.emit(3)
    assert ins.curve.channel == "b" and [tuple(p) for p in ins.curve.points] == [(0.0, 0.0), (1.0, 1.0)]
    ins.channel.setCurrentIndex(0)
    ins.channel.activated.emit(0)
    assert ins.curve.channel == "rgb"
    ins.curve.changed.emit([(0.0, 0.2), (1.0, 0.9)])
    words, change, same = last(ins)
    assert (words, same) == ("Curves", "curve rgb")
    got = change(c).curves
    assert got == (("red", ((0.0, 0.0), (0.5, 0.7), (1.0, 1.0))), ("rgb", ((0.0, 0.2), (1.0, 0.9))))  # sorted by name
    ins.curve.changed.emit([(0.0, 0.0), (1.0, 1.0)])  # straight again: no curve at all
    assert apply(ins, change(c)).curves == c.curves
    ins.channel.setCurrentIndex(3)
    ins.channel.activated.emit(3)
    ins.curve.changed.emit([(0.0, 0.1), (1.0, 1.0)])
    both = apply(ins, change(c))  # the blue one put with a red and a rgb one
    assert [n for n, _ in both.curves] == ["blue", "red", "rgb"]  # in the order of their names, whichever came first
    ins.channel.setCurrentIndex(1)
    ins.curve.changed.emit([(0.0, 0.0), (1.0, 1.0)])
    assert last(ins)[2] == "curve red" and change(c).curves != () and apply(ins, c).curves == ()


def test_the_swatches_ask_for_their_colours(ins):
    c = make(ins, seq.Clip(0, 10, kind=seq.COLOUR))
    ins.fill.picked.emit([0.1, 0.2, 0.3])
    words, change, same = last(ins)
    assert (words, same) == ("Colour", "colour") and change(c).get("colour") == (0.1, 0.2, 0.3)
    ins.only_colour.picked.emit([0.4, 0.5, 0.6])
    words, change, same = last(ins)
    assert (words, same) == ("Colour range", "only") and change(c).get("only") == (0.4, 0.5, 0.6)
    ins.key_colour.picked.emit([0.7, 0.8, 0.9])
    words, change, same = last(ins)
    assert (words, same) == ("Green screen", "key") and change(c).key == (0.7, 0.8, 0.9)


def test_the_buttons_that_start_work_or_ask_for_a_click_say_so(ins):
    make(ins, film(mask="ellipse"))
    ins.steady.click()
    ins.clean.click()
    ins.follow.click()
    assert ins.heard["job"] == ["steady", "clean", "follow"]
    ins.only_pick.click()
    ins.key_pick.click()
    assert ins.heard["sample"] == ["only", "key"]
    ins.only_show.setEnabled(True)
    ins.only_show.setChecked(True)
    ins.only_show.setChecked(False)
    assert ins.heard["range_shown"] == [True, False]
    next(b for b in ins.findChildren(type(ins.steady)) if b.text() == "Choose…").click()
    assert ins.heard["look_asked"] == [1]


# ---------------------------------------------------------------- titles

def title(*items):
    return seq.Clip(0, 50, kind=seq.TITLE).with_data(title=titles.to_note(list(items)))


def words(text="Hello", **kw):
    return {"text": {"text": text, **kw}}


def test_a_title_lists_its_parts_and_shows_the_first_with_words(ins):
    c = title({"shape": {"kind": "ellipse"}}, words("Second\nline", size=60.0, bold=True, align="right", colour=[1.0, 0.5, 0.0]), words("Third"))
    make(ins, c)
    assert [ins.which.itemText(i) for i in range(ins.which.count())] == ["1  Shape", "2  Second", "3  Third"]
    assert ins.which.currentIndex() == 1 and ins.which.isVisibleTo(ins)
    assert ins.text.toPlainText() == "Second\nline" and ins.size_box.value() == 60.0 and ins.bold.isChecked() and not ins.italic.isChecked()
    assert ins.align.currentIndex() == 2 and ins.ink.colour == [1.0, 0.5, 0.0]
    assert ins.text.isVisibleTo(ins) and ins.font_box.isVisibleTo(ins)
    assert ins.said == []  # showing says nothing changed


def test_a_title_of_one_part_has_no_list_and_a_long_first_line_is_cut(ins):
    make(ins, title(words("x" * 40)))
    assert not ins.which.isVisibleTo(ins) and ins.which.itemText(0) == "1  " + "x" * 24


def test_a_shape_part_shows_its_fill_and_not_the_text_controls(ins):
    c = title(words("A"), {"shape": {"fill": [0.2, 0.4, 0.6]}, "outline": 3.5, "shadow": 12.0})
    make(ins, c)
    ins.which.setCurrentIndex(1)
    ins.which.activated.emit(1)
    assert not ins.text.isVisibleTo(ins) and not ins.font_box.isVisibleTo(ins) and not ins.bold.isVisibleTo(ins) and not ins.align.isVisibleTo(ins)
    assert ins.ink.colour == [0.2, 0.4, 0.6] and ins.outline.value() == 3.5 and ins.shadow.value() == 12.0
    ins.which.setCurrentIndex(0)
    ins.which.activated.emit(0)
    assert ins.text.isVisibleTo(ins) and ins.outline.value() == 0.0 and ins.text.toPlainText() == "A"


def test_the_part_chosen_stays_when_the_same_title_is_shown_again_but_not_for_another(ins):
    c = title(words("A"), words("B"), words("C"))
    make(ins, c)
    ins.which.setCurrentIndex(2)
    ins.show_clip(VIDEO_TRACK, c, 25)
    assert ins.which.currentIndex() == 2
    make(ins, replace(c, id=seq.new_id()))
    assert ins.which.currentIndex() == 0


def test_a_change_to_the_text_goes_to_the_part_chosen(ins):
    c = title(words("A"), words("B", size=30.0))
    make(ins, c)
    ins.which.setCurrentIndex(1)
    ins.which.activated.emit(1)
    ins.said.clear()
    ins.text.setPlainText("Brand new")
    words_, change, same = last(ins)
    assert (words_, same) == ("Text", "title 1 text")
    got = titles.from_note(change(c).get("title"))
    assert got[1]["text"]["text"] == "Brand new" and got[1]["text"]["size"] == 30.0 and got[0]["text"]["text"] == "A"
    ins.size_box.setValue(72.0)
    assert last(ins)[0] == "Text size" and titles.from_note(apply(ins, c).get("title"))[1]["text"]["size"] == 72.0
    ins.bold.click()
    assert last(ins)[0] == "Bold" and titles.from_note(apply(ins, c).get("title"))[1]["text"]["bold"] is True and last(ins)[2] == "title 1 bold"
    ins.italic.click()
    assert titles.from_note(apply(ins, c).get("title"))[1]["text"]["italic"] is True
    ins.align.setCurrentIndex(1)
    ins.align.activated.emit(1)
    assert last(ins)[0] == "Alignment" and titles.from_note(apply(ins, c).get("title"))[1]["text"]["align"] == "middle"
    ins.align.setCurrentIndex(2)
    ins.align.activated.emit(2)
    assert titles.from_note(apply(ins, c).get("title"))[1]["text"]["align"] == "right"
    ins.font_box.setCurrentText("Arial")
    assert last(ins)[0] == "Font" and titles.from_note(apply(ins, c).get("title"))[1]["text"]["font"] == ins.font_box.currentFont().family()


def test_the_outline_and_shadow_belong_to_the_part_and_a_shadow_is_soft_by_twice_its_size(ins):
    c = title(words("A"))
    make(ins, c)
    ins.said.clear()
    ins.outline.setValue(4.0)
    assert last(ins)[0] == "Outline" and titles.from_note(apply(ins, c).get("title"))[0]["outline"] == 4.0
    ins.shadow.setValue(9.0)
    item = titles.from_note(apply(ins, c).get("title"))[0]
    assert last(ins)[0] == "Shadow" and item["shadow"] == 9.0 and item["shadow_soft"] == 18.0 and item["text"]["text"] == "A"


def test_the_colour_of_a_part_goes_to_its_text_or_its_fill(ins):
    c = title(words("A"), {"shape": {"fill": [0, 0, 0]}})
    make(ins, c)
    ins.said.clear()
    ins.ink.picked.emit([0.9, 0.8, 0.7])
    got = titles.from_note(apply(ins, c).get("title"))
    assert last(ins)[0] == "Colour" and got[0]["text"]["colour"] == [0.9, 0.8, 0.7] and got[1]["shape"]["fill"] == [0, 0, 0]
    ins.which.setCurrentIndex(1)
    ins.which.activated.emit(1)
    ins.ink.picked.emit([0.1, 0.2, 0.3])
    got = titles.from_note(apply(ins, c).get("title"))
    assert got[1]["shape"]["fill"] == [0.1, 0.2, 0.3] and got[0]["text"].get("colour") != [0.1, 0.2, 0.3]


def test_a_change_to_a_part_that_is_gone_changes_nothing(ins):
    c = title(words("A"), words("B"))
    make(ins, c)
    ins.which.setCurrentIndex(1)
    ins.said.clear()
    ins.text.setPlainText("late")
    gone = title(words("A"))
    assert apply(ins, gone) == gone
    one = title({"shape": {}})  # the part is of another kind: a text change has no text to change
    ins.which.setCurrentIndex(0)
    ins.text.setPlainText("again")
    assert apply(ins, one) == one


def test_the_angle_maths_of_a_wheel_is_the_same_both_ways():
    # the spot a wheel draws for a hue and amount is where a press would give that hue and amount back
    w = wheel()
    w.set(300.0, 60.0)
    r = w.rect()
    full = w.width() / 2 - 10
    a = math.radians(300.0)
    x, y = r.center().x() + 0.5 + math.cos(a) * 0.6 * full, r.center().y() + 0.5 - math.sin(a) * 0.6 * full
    press_at(w, x, y)
    assert w.heard[-1][0] == pytest.approx(300.0, abs=2) and w.heard[-1][1] == pytest.approx(60.0, abs=3)
    assert np.isfinite(w.hue)


# ---------------------------------------------------------------- the window: the rack under the timeline and the noise job

@pytest.fixture
def win(tmp_path, monkeypatch):
    from latheport.video import window
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(window.paths, "data_dir", lambda: str(tmp_path / "data"))
    window._CLIPBOARD.clear()
    w = window.VideoWindow()
    w.resize(1100, 900)
    w.show()
    yield w
    w.saved = w.project
    w.close()
    QApplication.processEvents()


@pytest.fixture(scope="module")
def red_file(tmp_path_factory):
    import subprocess

    from latheport import engines
    if not engines.find("ffmpeg"):
        pytest.skip("the test clip is made by FFmpeg")
    out = tmp_path_factory.mktemp("clips") / "red.mp4"
    subprocess.run([engines.require("ffmpeg"), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:size=320x180:rate=25", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000", "-t", "4", "-pix_fmt", "yuv420p", str(out)], check=True, creationflags=engines.NO_WINDOW)
    return str(out)


def sound_track(w):
    return next(t for t in w.sequence.tracks if t.kind == seq.SOUND)


def go_to_track(w, t):
    w.timeline.pick(set())
    w.timeline.track = t.id
    w._picked()


def test_the_rack_opens_under_the_picture_by_its_own_height_and_closes_again(win):
    go_to_track(win, sound_track(win))
    a0, b0 = win.split.sizes()
    win.toggle_rack()
    a1, b1 = win.split.sizes()
    tall = win.rack_panel.sizeHint().height()
    assert not win.rack_panel.isHidden() and a1 < a0 and b1 > b0 and a0 + b0 == a1 + b1
    least = win.split.widget(0).minimumSizeHint().height()  # in a small window the picture may not give it all
    assert a0 - a1 == b1 - b0 == min(tall, a0 - least)
    win.toggle_rack()
    assert win.rack_panel.isHidden() and win.split.sizes() == [a0, b0]


def test_the_rack_panel_is_for_sound_tracks_that_are_not_locked(win):
    win.toggle_rack()
    t = sound_track(win)
    go_to_track(win, t)
    assert win.rack_panel.isEnabled()
    win.step("Lock", lambda s: replace(s, tracks=tuple(replace(x, locked=True) if x.id == t.id else x for x in s.tracks)))
    go_to_track(win, t)
    assert not win.rack_panel.isEnabled()
    go_to_track(win, next(x for x in win.sequence.tracks if x.kind == seq.VIDEO))
    assert not win.rack_panel.isEnabled()


def test_the_rack_panel_takes_the_sequences_sound_rate_for_its_frequencies(win):
    from latheport.sound import rack as rk
    win.step("Rate", lambda s: replace(s, sound_rate=22050))
    t = sound_track(win)
    go_to_track(win, t)
    win.toggle_rack()
    assert win.rack_panel.rate == 22050
    assert win.rack_panel.card(rk.EQ).bands[0][0].maximum() == pytest.approx(22050 / 2 * 0.95, abs=1)


def test_a_change_in_the_panel_is_one_undoable_step_named_for_it_and_does_not_reload_the_panel(win):
    from latheport.sound import rack as rk
    t = sound_track(win)
    go_to_track(win, t)
    win.toggle_rack()
    n = len(win._undo)
    card = win.rack_panel.card(rk.Compress)
    win.rack_panel.comp["ratio"].setValue(8.0)
    win.rack_panel.comp["ratio"].setValue(9.0)
    assert len(win._undo) == n + 1 and win._undo[-1][0] == "Track's effects"  # two knob moves, one step
    assert win.sequence.track(t.id).rack[1].ratio == 9.0
    assert win.rack_panel.card(rk.Compress) is card
    win.undo()
    assert win.sequence.track(t.id).rack == () and win.rack_panel.comp["ratio"].value() == 4.0


def test_the_noise_is_looked_for_in_the_picture_here_in_the_clips_own_size(win, red_file, monkeypatch):
    from latheport.video import window
    asked = []
    monkeypatch.setattr(window.finding, "noise_of", lambda c, rate, size, frame: asked.append((c.id, rate, size, frame)) or 37.0)
    win._dropped([red_file], win.sequence.tracks[0].id, 40, False)
    win.wait()
    c = next(c for t, c in win.sequence.clips() if t.kind == seq.VIDEO)
    win.timeline.pick({c.id})
    win.go(60)
    win.inspector.clean.click()
    win.wait()
    assert asked == [(c.id, 25, (320, 180), 20)]  # frame 60 is 20 into the clip, that starts at 40
    assert win._undo[-1][0] == "Noise taken out"
    assert next(c for t, c in win.sequence.clips() if t.kind == seq.VIDEO).setting("clean") == 37.0
    win.go(10)  # before the clip: its first frame
    win.inspector.clean.click()
    win.wait()
    assert asked[-1][3] == 0


# ---------------------------------------------------------------- the rack as a value and its working filters

def test_a_rack_with_32_effects_is_read_and_one_with_33_is_refused():
    from latheport.sound import rack as rk
    rows = rk.to_data(tuple(rk.Limit() for _ in range(32)))
    assert len(rk.from_data(rows)) == 32
    with pytest.raises(ValueError, match="so many"):
        rk.from_data([*rows, rows[0]])


def test_a_graphic_equaliser_has_ten_bands_and_no_other_number_is_read():
    from latheport.sound import effects as ef
    from latheport.sound import rack as rk
    row = rk.to_data((ef.Graphic(),))[0]
    assert len(rk.from_data([row])[0].gains) == 10
    for gains in (row["gains"][:9], [*row["gains"], 0.0], []):
        with pytest.raises(ValueError, match="ten bands"):
            rk.from_data([{**row, "gains": gains}])


def test_a_pole_on_the_unit_circle_makes_the_memory_last_as_long_as_it_may(monkeypatch):
    from latheport.sound import eq
    from latheport.sound import rack as rk
    monkeypatch.setattr(rk.eq, "coefficients", lambda *a: ([1.0, 0.0, 0.0], [1.0, -1.0, 0.0]))
    assert rk.settling(48000, (eq.Band(),)) == rk.MAX_PREROLL_S * 48000
    monkeypatch.setattr(rk.eq, "coefficients", lambda *a: ([1.0, 0.0, 0.0], [1.0, -0.5, 0.0]))
    assert rk.settling(48000, (eq.Band(),)) == pytest.approx(rk.SETTLE / -math.log(0.5))


def test_the_preroll_of_very_slow_effects_stops_at_thirty_seconds():
    from latheport.sound import rack as rk
    c = rk.Chain(48000, (rk.Compress(attack_ms=5000.0, release_ms=10000.0),))
    assert c.preroll() == 30 * 48000
    assert rk.Chain(48000, (rk.Compress(attack_ms=1.0, release_ms=9.0),)).preroll() == math.ceil(rk.SETTLE * 10 / 1000 * 48000)


def test_two_effects_of_a_kind_each_keep_their_own_memory_when_the_rack_changes():
    from latheport.sound import rack as rk
    a, b = rk.Compress(ratio=2.0), rk.Compress(ratio=8.0)
    chain = rk.Chain(48000, (a, b))
    ua, ub = chain._units
    chain.update((a, rk.Compress(ratio=9.0)))
    assert chain._units[0] is ua and chain._units[1] is ub and ub.ratio == 9.0 and ua.ratio == 2.0
    chain.update((rk.Limit(), a, rk.Compress(ratio=9.0)))  # something put in before them
    assert chain._units[1] is ua and chain._units[2] is ub
    chain.update((a,))  # the second taken out
    assert chain._units == [ua]


def test_a_compressor_changed_takes_all_its_settings_in_place():
    from latheport.sound import rack as rk
    chain = rk.Chain(48000, (rk.Compress(),))
    unit = chain._units[0]
    new = rk.Compress(threshold_db=-30.0, ratio=7.0, knee_db=12.0, attack_ms=3.0, release_ms=250.0, makeup_db=4.0)
    chain.update((new,))
    assert chain._units[0] is unit
    assert (unit.threshold_db, unit.ratio, unit.knee_db, unit.attack_ms, unit.release_ms, unit.makeup_db) == (-30.0, 7.0, 12.0, 3.0, 250.0, 4.0)


def test_a_limiter_changed_keeps_its_unit_unless_its_delay_changes_and_the_delays_add_up():
    from latheport.sound import rack as rk
    chain = rk.Chain(48000, (rk.Limit(lookahead_ms=2.0),))
    unit = chain._units[0]
    assert chain.latency == 96
    chain.update((rk.Limit(ceiling_db=-6.0, release_ms=20.0, lookahead_ms=2.0),))
    assert chain._units[0] is unit and (unit.ceiling_db, unit.release_ms) == (-6.0, 20.0)
    chain.update((rk.Limit(lookahead_ms=5.0),))
    assert chain._units[0] is not unit and chain.latency == 240
    two = rk.Chain(48000, (rk.Limit(lookahead_ms=2.0), rk.EQ(on=False), rk.Limit(lookahead_ms=4.0)))
    assert two.latency == 96 + 192


def test_a_sample_that_is_not_a_number_counts_as_silence():
    from latheport.sound import effects as ef
    from latheport.sound import rack as rk
    chain = rk.Chain(48000, (ef.Stereo(),))
    x = np.full((6, 2), 0.25, np.float32)
    x[2, 0], x[4, 1], x[5, 0] = np.nan, np.inf, -np.inf
    y = chain.process(x)
    assert np.isfinite(y).all() and y[2, 0] == 0.0 and y[4, 1] == 0.0 and y[5, 0] == 0.0 and y[3, 0] == pytest.approx(0.25)
    assert rk.Chain(48000, ()).process(x) is x


def test_a_panel_given_an_equaliser_of_another_size_builds_new_cards():
    from latheport.sound import eq
    from latheport.sound import rack as rk
    from latheport.sound import rackpanel as rp
    QApplication.instance() or QApplication([])
    p = rp.RackPanel()
    p.show()
    six = rk.EQ(tuple(eq.Band("peaking", 200.0 * (k + 1), 1.0 * k, q=1.0) for k in range(6)))
    p.load((six, rk.Compress(on=False)), 48000)
    assert len(p.bands) == 6 and p.rack == (six, rk.Compress(on=False))
    p.load((rk.EQ(), rk.Compress(on=False)), 48000)
    assert len(p.bands) == 4
    p.close()


def test_what_the_panel_can_set_the_file_reader_accepts():
    """A rack the panel makes is one that a saved file can hold: no control goes past what the reader allows."""
    from latheport.sound import rack as rk
    from latheport.sound import rackpanel as rp
    for kind, (_title, _word, rows) in rp.CONTROLS.items():
        for name, _label, *number in rows:
            if number:
                low, high = number[0], number[1]
                limits = rk.LIMITS.get(name)
                assert limits is None or (limits[0] <= low and high <= limits[1]), (kind.__name__, name, low, high, limits)


# ---------------------------------------------------------------- the colour tags of an HDR export, and ten bits

def test_hdr_is_tagged_as_hlg_in_bt2020_in_tv_range_and_the_picture_filter_says_the_same():
    from latheport.video import export as ex
    matrix, tags, marked = ex._tags(1920, 1080, True)
    assert matrix == "bt2020nc"
    assert tags == ["-colorspace", "bt2020nc", "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-color_range", "tv"]
    assert marked == "setparams=colorspace=bt2020nc:color_primaries=bt2020:color_trc=arib-std-b67:range=tv"
    assert ex._tags(320, 180, True)[1] == tags  # at any size
    for w, h, name in ((1920, 1080, "bt709"), (640, 360, "smpte170m")):
        matrix, tags, marked = ex._tags(w, h)
        assert tags == ["-colorspace", name, "-color_primaries", name, "-color_trc", name, "-color_range", "tv"]
        assert marked == f"setparams=colorspace={name}:color_primaries={name}:color_trc={name}:range=tv" and matrix != "bt2020nc"


def test_only_the_hdr_preset_is_hdr_and_it_is_ten_bit():
    from latheport.video import export as ex
    hdr = [p for p in ex.PRESETS if p.hdr]
    assert len(hdr) == 1 and hdr[0].ten_bit and hdr[0].video == "hevc" and hdr[0].container == "mp4"
    assert not any(p.hdr for p in ex.PRESETS if p.video != "hevc")


@pytest.mark.graphics_card
def test_a_ten_bit_gif_is_fed_as_ordinary_bytes_and_a_ten_bit_file_as_half_floats(tmp_path, monkeypatch):
    import subprocess
    from dataclasses import replace as swap

    from latheport import engines
    from latheport.video import export as ex
    from tests.test_video_export import colour, preset_of, project_of
    if not engines.find("ffmpeg"):
        pytest.skip("no FFmpeg")
    seen = []
    real = subprocess.Popen
    monkeypatch.setattr(ex.subprocess, "Popen", lambda *a, **k: seen.append(a[0]) or real(*a, **k))
    p, s = project_of([colour(0, 3, (0.5, 0.5, 0.5))])
    ex.export(p, s, swap(preset_of("gif"), ten_bit=True, size=0), tmp_path / "a.gif", scratch=tmp_path)
    ex.export(p, s, swap(preset_of("png"), ten_bit=True), tmp_path / "b.png", scratch=tmp_path)
    ex.export(p, s, ex.Preset("t", "mp4", "hevc", 50, ten_bit=True, sound="none"), tmp_path / "c.mp4", scratch=tmp_path)
    gif, png, mp4 = seen
    assert gif[gif.index("-pix_fmt") + 1] == "bgra"
    assert png[png.index("-pix_fmt") + 1] == "rgbaf16le" and mp4[mp4.index("-pix_fmt") + 1] == "rgbaf16le"


def test_a_bar_under_the_timeline_scrolls_all_of_it(win):
    from latheport.video import timeline
    assert not win.along.isEnabled()  # nothing there yet
    s = win.sequence
    c = seq.Clip(0, 3000, kind=seq.COLOUR)
    v = next(t for t in s.tracks if t.kind == seq.VIDEO)
    win.step("test", lambda _s: replace(s, tracks=tuple(replace(t, clips=(c,)) if t is v else t for t in s.tracks)))
    tl = win.timeline
    tl.whole()
    assert not win.along.isEnabled()
    tl.zoom(20)
    assert win.along.isEnabled() and win.along.mapTo(win, win.along.rect().topLeft()).x() == tl.mapTo(win, tl.rect().topLeft()).x() + timeline.HEAD
    win.along.setValue(win.along.maximum())
    first, shown, _last = tl.view()
    assert first < 3000 < first + shown
    tl.follow(1)
    assert tl.view()[0] == first  # scrolled away while it plays: it stays
    win.go(0)
    assert tl.view()[0] == 0 and win.along.value() == 0
