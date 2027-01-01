"""A clip's sound on its way to the sound editor and back (latheport/video/sending.py and the windows on both sides)."""

from __future__ import annotations

import random
import time
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("reelport")
from PySide6.QtWidgets import QApplication

from latheport.sound import model
from latheport.sound import window as sw
from latheport.video import files, sending, window
from latheport.video import sequence as seq
from tests.test_video_sound import (  # noqa: F401 - `sounds` is a fixture
    heard,
    noise,
    one,
    sounds,
    wav,
)

R = 48000
RATE = Fraction(25)


def some_clip(rng):
    kind = rng.choice(("plain", "fast", "slow", "backwards", "ramp"))
    total = rng.randint(150, 400)
    skip = rng.randint(0, total - 40)
    n = rng.randint(10, total - skip)
    speed, start = {"plain": (1.0, 0.0), "fast": (1.7, 0.3), "slow": (0.5, 1.0), "backwards": (-1.0, total / 25),
                    "ramp": ((seq.Key(30, 0.5), seq.Key(90, 2.0, "ease"), seq.Key(140, 1.0)), 0.25)}[kind]
    level = (seq.Key(rng.randint(0, 60), -20.0, "ease"), seq.Key(rng.randint(61, 200), 3.0), seq.Key(rng.randint(201, 399), -6.0, seq.HOLD))
    return seq.Clip(rng.randint(0, 50), n, source="a.wav", skip=skip, total=total, speed=speed, start=start).with_setting("level", level)


@pytest.mark.parametrize("seed", range(60))
def test_counting_the_content_from_another_frame_changes_nothing_that_is_heard(seed):
    rng = random.Random(seed)
    c = some_clip(rng)
    new = sending.rebased(c, rng.randint(0, c.skip), RATE)
    assert (new.at, new.length, new.beyond) == (c.at, c.length, c.beyond)
    for f in range(c.at - new.skip, c.end + c.beyond):
        assert new.source_time(f, RATE) == pytest.approx(c.source_time(f, RATE), abs=1e-9)
        assert new.value("level", f) == pytest.approx(c.value("level", f), abs=1e-9)


def test_the_part_has_what_is_shown_and_two_seconds_on_each_side():
    c = seq.Clip(10, 100, source="a", skip=200, total=1000)
    p = sending.part_of(c, RATE, 40.0)
    assert (p.first, p.last, p.a, p.b) == (150, 350, 6.0, 14.0)
    p = sending.part_of(replace(c, skip=20, total=130), RATE, 5.2)  # less than that is there
    assert (p.first, p.last, p.a, p.b) == (0, 130, 0.0, 5.2)
    with pytest.raises(seq.CantDo):
        sending.part_of(replace(c, start=99.0), RATE, 40.0)


SPEEDS = {"plain": 1.0, "fast": 1.5, "backwards": -1.0, "ramp": (seq.Key(60, 1.0), seq.Key(120, 1.6), seq.Key(170, 0.8))}


@pytest.mark.parametrize("name", SPEEDS)
def test_a_sound_that_comes_back_as_it_went_is_heard_as_before(tmp_path, sounds, name):  # noqa: F811
    x = noise(R * 12)
    path = wav(tmp_path / "long.wav", x)
    speed = SPEEDS[name]
    c = seq.Clip(5, 100, source=str(path), skip=80, total=250, speed=speed, start=10.0 if name == "backwards" else 0.5)
    c = c.with_setting("level", (seq.Key(90, -12.0), seq.Key(150, 0.0)))
    was = heard(sounds, *one(c))
    out = tmp_path / "part.wav"
    p = sending.send(c, RATE, model.open_source(path, tmp_path), out)
    n = len(model.open_source(out, tmp_path))
    assert n < len(x) * 0.95  # a part, not all of it
    new = sending.back(c, p, str(out), n / R)
    assert (new.at, new.length, new.source, new.id) == (c.at, c.length, str(out), c.id) and new.skip == 50
    now = heard(sounds, *one(new))
    assert len(now) == len(was) and np.abs(was).max() > 0.05
    if name in ("plain", "backwards"):
        assert np.abs(now - was).max() < 2e-4  # places are whole samples
    else:  # the stretcher cuts its grains elsewhere: the same loudness at every tenth of a second
        a, b = (np.sqrt((y[: len(y) // 4800 * 4800].reshape(-1, 4800 * y.shape[1]).astype(float) ** 2).mean(1)) for y in (was, now))
        assert np.abs(20 * np.log10((b[3:-3] + 1e-4) / (a[3:-3] + 1e-4))).max() < 1.5
    # the control: one frame off is heard
    off = heard(sounds, *one(replace(new, start=new.start + 0.04)))
    assert np.abs(off - was).max() > 0.05


def sent(**k):
    c = seq.Clip(0, 100, source="a.wav", skip=200, total=1000, **k)
    return c, sending.part_of(c, RATE, 40.0)  # 6 to 14 s


def test_the_clip_may_have_been_moved_and_trimmed_meanwhile():
    c, p = sent()
    now = replace(c, at=70, skip=160, length=180)
    new = sending.back(now, p, "b.wav", 8.0)
    assert (new.at, new.length, new.skip, new.total, new.start) == (70, 180, 10, 200, 0.0)
    for bad in (replace(c, skip=149), replace(c, length=151)):  # more than went over
        with pytest.raises(seq.CantDo):
            sending.back(bad, p, "b.wav", 8.0)
    with pytest.raises(seq.CantDo):  # another file by now
        sending.back(replace(c, source="c.wav"), p, "b.wav", 8.0)


def test_it_can_come_back_again_and_again():
    c, p = sent()
    one_ = sending.back(c, p, "b 1.wav", 8.0)
    two_ = sending.back(one_, p, "b 2.wav", 8.0, {"b 1.wav"})
    assert two_ == replace(one_, source="b 2.wav")
    with pytest.raises(seq.CantDo):
        sending.back(one_, p, "b 2.wav", 8.0, {"x.wav"})
    short = sending.back(one_, p, "b 2.wav", 4.0, {"b 1.wav"})  # 100 frames: 50 before the clip, 50 of it
    assert (short.total, short.length) == (100, 50)
    assert sending.back(short, p, "b 3.wav", 8.0, {"b 2.wav"}).total == 200
    with pytest.raises(seq.CantDo):
        sending.back(one_, p, "b 2.wav", 1.5, {"b 1.wav"})  # it ends before the clip begins


def test_names_are_never_used_twice_and_can_be_files(tmp_path):
    project = tmp_path / "My film.lpvideo"
    a = sending.new_file(project, 'Take: "1"?')
    assert a.parent == tmp_path / "My film sounds" and a.name == "Take_ _1__ 1.wav"
    a.touch()
    assert sending.new_file(project, 'Take: "1"?').name == "Take_ _1__ 2.wav"
    assert sending.new_file(project, " . ").name == "Sound 1.wav"


# ---- the windows


def wait(until, seconds=20.0):
    end = time.monotonic() + seconds
    while not until() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert until()


@pytest.fixture
def both(tmp_path, monkeypatch):
    """A saved project with a clip of a ten second sound, and the sound editor opened on it."""
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(window.paths, "data_dir", lambda: str(tmp_path / "data"))
    x = noise(R * 10)
    path = wav(tmp_path / "long.wav", x)
    v = window.VideoWindow()
    v.show()
    v._dropped([str(path)], next(t.id for t in v.sequence.tracks if t.kind == seq.SOUND), 0, False)
    v.wait()
    c = next(c for _, c in v.sequence.clips())
    v.step("Trim", lambda s: seq.trim(seq.trim(s, c.id, True, 100)[0], c.id, False, -50)[0])
    assert v.save(str(tmp_path / "film.lpvideo"))
    v.timeline.choose({c.id}) if hasattr(v.timeline, "choose") else setattr(v.timeline, "chosen", {c.id})
    had = list(sw._OPEN)
    v.edit_sound()
    v.wait()
    s = next(w for w in sw._OPEN if w not in had)
    wait(lambda: s.tl is not None and s._job is None)
    yield v, s, c.id, x
    if s in sw._OPEN:
        s._saved = s._state()
        s.close()
    if v in window._OPEN:
        v.saved = v.project
        v.close()
    QApplication.processEvents()


def clip(v, cid):
    return v.sequence.find(cid)[1]


def test_the_clips_sound_goes_to_the_sound_editor_and_back(both, tmp_path):
    v, s, cid, x = both
    rate = v.sequence.rate
    was = clip(v, cid)
    spare = round(2 * rate)
    assert (was.skip, was.beyond) == (100, 50)  # less than two seconds are left after it
    assert len(s.tl) == pytest.approx((spare + was.length + 50) * R / rate, abs=2)
    assert s.back_button.isVisibleTo(s) and not s.back_button.isHidden()
    s.tl.amplify(0, len(s.tl), 0.5)
    s.back_button.click()
    wait(lambda: s._job is None)
    now = clip(v, cid)
    assert now.source == str(tmp_path / "film sounds" / "long 1.wav") and now.source in v.project.files
    assert (now.at, now.length) == (was.at, was.length) and "The video uses" in s.status.text()
    got = model.Timeline(model.open_source(now.source, tmp_path)).frames(0, 4800)
    a = round((was.skip - spare) * R / rate)
    assert np.abs(got - x[a:a + 4800] / 2).max() < 1e-3
    v.undo()
    assert clip(v, cid) == was
    s.back_button.click()  # again, after Undo: a file of its own
    wait(lambda: s._job is None)
    assert clip(v, cid).source.endswith("long 2.wav")
    assert v.save(str(v.path)) and files.load(v.path) is not None


def test_what_cannot_go_back_is_kept_and_said(both):
    v, s, cid, _ = both
    v.step("Remove", lambda q: seq.remove(q, {cid}))
    s.use_back()
    wait(lambda: s._job is None)
    assert "isn't there any more" in s.status.text() and Path(s.status.text().split("kept as ")[1].split(" · ")[0]).exists()
    v.undo()
    v.saved = v.project
    v.close()
    s.use_back()
    wait(lambda: s._job is None)
    assert "The video editor is closed" in s.status.text()


def test_another_file_opened_there_is_not_for_the_video(both, tmp_path):
    _, s, _, _ = both
    s.open(str(wav(tmp_path / "other.wav", noise(R))))
    wait(lambda: s._job is None and s.title.text() == "other.wav")
    assert not s.back_button.isVisibleTo(s)


def test_closing_the_sound_editor_asks_whether_the_video_uses_the_changes(both, monkeypatch):
    v, s, cid, _ = both
    was, asked = clip(v, cid), []
    monkeypatch.setattr(sw, "ask_save", lambda _w, words, save="Save": asked.append((words, save)) or "save")
    s.tl.amplify(0, 1000, 0.0)
    s.close()
    assert asked == [("Use the changes in the video?", "Use in the video")]
    assert s not in sw._OPEN or not s.isVisible()
    assert clip(v, cid).source != was.source


def test_a_project_has_to_be_saved_first(both, monkeypatch):
    v, _, _, _ = both
    v.path = None
    monkeypatch.setattr(v, "choose_save", lambda: None)
    had = len(sw._OPEN)
    v.edit_sound()
    v.wait()
    assert "Save the project first" in v.status.text() and len(sw._OPEN) == had


# ---- the sound editor asks before it lets changes go


@pytest.fixture
def editor(tmp_path):
    QApplication.instance() or QApplication([])
    w = sw.SoundWindow(str(wav(tmp_path / "a.wav", noise(R * 2))))
    w.show()
    wait(lambda: w.tl is not None and w._job is None)
    yield w
    if w in sw._OPEN:
        w._saved = w._state()
        w.close()


def test_closing_or_opening_over_changes_asks(editor, tmp_path, monkeypatch):
    answers, asked = [], []
    monkeypatch.setattr(sw, "ask_save", lambda _w, words, save="Save": asked.append(words) or answers.pop(0))
    other = str(wav(tmp_path / "b.wav", noise(R)))
    editor.tl.delete(0, 1000)
    answers[:] = ["cancel", "cancel"]
    editor.close()
    assert editor.isVisible() and len(editor.tl) == R * 2 - 1000
    editor.open(other)
    assert editor._job is None and len(editor.tl) == R * 2 - 1000 and len(asked) == 2
    editor.undo()
    editor.close()  # nothing is lost: no question
    assert len(asked) == 2 and not editor.isVisible()


def test_what_is_saved_isnt_asked_about_and_a_failed_save_keeps_the_window(editor, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(sw, "ask_save", lambda _w, words, save="Save": asked.append(words) or "save")
    editor.tl.delete(0, 1000)
    monkeypatch.setattr(sw.QFileDialog, "getSaveFileName", lambda *_a: ("", ""))  # the dialog closed again
    editor.close()
    assert editor.isVisible() and len(asked) == 1
    monkeypatch.setattr(sw.QFileDialog, "getSaveFileName", lambda *_a: (str(tmp_path / "gone" / "c.wav"), ""))
    editor.close()
    assert editor.isVisible() and len(asked) == 2 and "Can't save" in editor.status.text()
    out = tmp_path / "c.wav"
    monkeypatch.setattr(sw.QFileDialog, "getSaveFileName", lambda *_a: (str(out), ""))
    editor.close()
    assert not editor.isVisible() and len(asked) == 3 and len(model.open_source(out, tmp_path)) == R * 2 - 1000


def test_keyframes_before_a_clips_first_frame_survive_a_project_file(tmp_path):
    """Settings pasted from a clip that begins later in its file have their first keys there."""
    c = seq.Clip(0, 50, seq.COLOUR).with_setting("opacity", (seq.Key(-40, 10.0), seq.Key(20, 90.0)))
    s = seq.Sequence("", 64, 36, RATE, (seq.Track(clips=(c,)),))
    files.save(seq.Project((s,), s.id), tmp_path / "p.lpvideo")
    got = files.load(tmp_path / "p.lpvideo")
    got = got[0] if isinstance(got, tuple) else got
    assert next(k for _, k in got.sequences[0].clips()).setting("opacity") == c.setting("opacity")


def test_another_length_is_counted_from_where_the_content_begins():
    c, p = sent(start=1.0)  # the part begins a second later in the file, and so does what comes back
    new = sending.back(c, p, "b.wav", 6.0)
    assert new.start == 0.0 and new.total == 150 and new.length == 100
    c, p = sent()
    with pytest.raises(seq.CantDo):
        sending.back(c, p, "b.wav", 2.0)  # it ends exactly where the clip begins
    c, p = sent(speed=(seq.Key(0, 0.5), seq.Key(400, 0.5)), stream=3)
    new = sending.back(c, p, "b.wav", 3.0)
    assert new.length == 100 and new.stream == 0  # the new file has one sound track


def test_a_sound_of_one_channel_stays_one(tmp_path):
    x = noise(R * 6, ch=1)
    c = seq.Clip(0, 50, source="m.wav", skip=60, total=150)
    sending.send(c, RATE, model.open_source(wav(tmp_path / "m.wav", x), tmp_path), tmp_path / "o.wav")
    got = model.open_source(tmp_path / "o.wav", tmp_path)
    assert got.channels == 1 and len(got) == 140 * R // 25  # 50 + 50 + 40 frames
    assert np.abs(model.Timeline(got).frames(0, 1000)[:, 0] - np.ravel(x)[10 * R // 25:][:1000]).max() < 1e-3


def test_a_second_time_in_a_row_and_a_locked_track(both):
    v, s, cid, _ = both
    for n in (1, 2):
        s.tl.amplify(0, len(s.tl), 0.5)
        s.use_back()
        wait(lambda: s._job is None)
        assert clip(v, cid).source.endswith(f"long {n}.wav") and "The video uses" in s.status.text()
    tid = v.sequence.find(cid)[0].id
    v.step("Lock", lambda q: window.edits.with_track(q, tid, locked=True))
    was = clip(v, cid)
    s.use_back()
    wait(lambda: s._job is None)
    assert "locked" in s.status.text() and clip(v, cid) == was
    had = len(sw._OPEN)
    v.edit_sound()
    v.wait()
    assert "locked" in v.status.text() and len(sw._OPEN) == had


def test_effects_count_as_changes_and_a_hidden_window_asks_nothing(editor, monkeypatch):
    from latheport.sound import rack
    asked = []
    monkeypatch.setattr(sw, "ask_save", lambda _w, words, save="Save": asked.append(words) or "cancel")
    editor.rack_panel.rack = (rack.Limit(on=True),)
    editor.close()
    assert len(asked) == 1 and editor.isVisible()
    editor.hide()
    editor.close()
    assert len(asked) == 1
