"""Steps recorded in the photo editor and run again, on the open picture and on many files."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pixport.paint", exc_type=Exception)
pytest.importorskip("pixport.filters", exc_type=Exception)

from PIL import Image
from PySide6.QtWidgets import QApplication

from latheport.photo import steps
from latheport.photo import window as W


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Kept(dict):
    """Settings that are nobody's."""
    def value(self, key):
        return self.get(key)

    def setValue(self, key, v):
        self[key] = v


@pytest.fixture
def make(app, monkeypatch):
    made, box = [], Kept()
    monkeypatch.setattr(steps, "store", lambda: box)

    def go(w=200, h=150):
        win = W.PhotoWindow()
        if w:
            win.new(w, h)
        made.append(win)
        return win
    go.kept = box
    yield go
    for win in made:
        win.dirty = False
        win.close()
    app.processEvents()


def until(app, done, seconds=30):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "it took too long"
        app.processEvents()
        time.sleep(0.002)


def again(app, w, name="Look"):
    w.play(name)
    until(app, lambda: not w.playing and not w.at_work())


def picture(h=60, w=80, seed=1):
    x = np.random.default_rng(seed).integers(40, 220, (h, w, 3), np.uint8)
    return x


def test_what_was_recorded_gives_the_same_picture_again(make, app):
    x = np.dstack([picture(150, 200), np.full((150, 200), 255, np.uint8)])
    w, v = make(), make()
    for win in (w, v):
        win.picture.canvas.put(win.layer, 0, 0, x)
    w.record()
    w.add_adjustment("brightness")
    for b in range(1, 30):
        w.change_adjustment({"brightness": b})
    w.set_colour([1, 0, 0])
    w.set_colour([0, 0, 1])
    w.add_shape({"kind": "rectangle", "box": [20, 20, 60, 50]})
    w.change_drawn("shape", {"line": 3.0})
    w.add_style("shadow")
    w.change_style("shadow", {"size": 4.0})
    w.change_layer("Opacity", "opacity", opacity=0.5)
    w.use_layer(w.picture.canvas.layers()[0]["id"])
    w.add_filter("gaussian")
    w.wait()
    w.change_filter(0, {"radius": 2.0})
    w.wait()
    w.turn("right")
    w.change_size(100, 133, "bicubic", None, True)
    w.stop_recording("Look")
    got = json.loads(make.kept[steps.KEY])["Look"]
    assert [s[0] for s in got] == ["add_adjustment", "change_adjustment", "set_colours", "add_shape", "change_drawn", "add_style", "change_style",
                                   "change_layer", "use_named", "add_filter", "change_filter", "turn", "change_size"]
    assert got[1][1] == [{"brightness": 29}]
    again(app, v)
    assert v.picture.size == w.picture.size == (100, 133) and (v.picture.flat() == w.picture.flat()).all()
    assert [n["name"] for n, _ in v.picture.layers()] == [n["name"] for n, _ in w.picture.layers()] and v.recording is None


def test_steps_that_cant_be_done_are_told_and_the_rest_goes_on(make, app):
    w = make()
    steps.keep("Look", [["use_named", ["Nowhere"], {}], ["change_drawn", ["shape"], {}], ["add_adjustment", ["invert"], {}]])
    again(app, w)
    assert (w.picture.flat()[..., 0] == 0).all() and "no layer called Nowhere" in w.status.text() and "Change drawn" in w.status.text()


def test_only_recorded_methods_are_ever_run(make):
    assert steps.usable([["turn", ["right"], {}]])
    for bad in ([], "turn", [["close", [], {}]], [["save", ["C:\\x.png"], {}]], [["turn", ["right"]]], [["turn", {}, {}]], [["__init__", [], {}]]):
        assert not steps.usable(bad)
    make.kept[steps.KEY] = json.dumps({"Good": [["turn", ["right"], {}]], "Bad": [["save", ["x"], {}]]})
    assert list(steps.kept()) == ["Good"]
    make.kept[steps.KEY] = "{broken"
    assert steps.kept() == {}
    steps.keep("A", [["turn", ["left"], {}]])
    steps.forget("A")
    assert steps.kept() == {}


def test_every_recorded_name_is_a_method(make):
    for name in steps.RECORDED:
        assert callable(getattr(W.PhotoWindow, name))


def test_steps_on_many_files(make, app, tmp_path):
    files = []
    for i, size in enumerate(((80, 60), (60, 80), (200, 50))):
        f = tmp_path / f"p{i}.png"
        Image.fromarray(picture(size[1], size[0], i)).save(f)
        files.append(str(f))
    (tmp_path / "bad.png").write_bytes(b"nothing")
    files.insert(1, str(tmp_path / "bad.png"))
    (tmp_path / "Edited").mkdir()
    (tmp_path / "Edited" / "p0.png").write_bytes(b"already here")
    was = [Path(f).read_bytes() for f in files]
    todo = [["add_adjustment", ["invert"], {}], ["change_size", [40, 40, "bicubic", None, True], {}]]
    job = steps.Files(W.PhotoWindow, files, todo, str(tmp_path / "Edited"), "png")
    ended, seen = [], []
    job.over.connect(ended.append)
    job.moved.connect(lambda n, name: seen.append((n, name)))
    job.start()
    until(app, lambda: ended)
    assert (tmp_path / "Edited" / "p0.png").read_bytes() == b"already here"
    names = ["p0 (2).png", "p1.png", "p2.png"]
    assert [f.name for f in map(Path, job.made)] == names and len(seen) == 4
    made = [np.asarray(Image.open(tmp_path / "Edited" / n).convert("RGB"), int) for n in names]
    assert [(x.shape[1], x.shape[0]) for x in made] == [(40, 30), (30, 40), (40, 10)]
    assert abs(made[0].mean() - (255 - picture(60, 80, 0).mean())) < 3
    assert [name for name, _ in ended[0]] == ["bad.png"]
    assert [Path(f).read_bytes() for f in files] == was  # the files themselves are never changed


def test_the_box_for_many_files(make, app, tmp_path):
    Image.fromarray(picture()).save(tmp_path / "a.png")
    w = make(0)
    steps.keep("Look", [["add_adjustment", ["invert"], {}]])
    w.run_on_files()
    b = w.box
    b.run()
    assert "Add files first" in b.told.text()
    b.list.addItem(str(tmp_path / "a.png"))
    b.kind.setCurrentIndex(b.kind.findData("png"))
    b.run()
    assert b.go.text() == "Stop"
    until(app, lambda: b.work is None)
    assert "1 file made" in b.told.text() and (tmp_path / "Edited" / "a.png").exists() and b.go.text() == "Run"
    b.close()


def test_the_menu_follows(make):
    w = make()
    w._steps_menu()
    texts = [a.text() for a in w.menus["Steps"].actions() if a.text()]
    assert texts == ["Record", "Run", "Delete", "Run on files…"]
    w.record()
    w._steps_menu()
    assert w.menus["Steps"].actions()[0].text().startswith("Stop and keep")
    w.ask_keep()
    w.box.ok.click()
    assert w.recording is None and not steps.kept()  # nothing was done, so nothing is kept


# ---------------------------------------------------------------- added: found by planting mistakes that nothing noticed

def stand_in(monkeypatch, *names):
    """A window that is only what recording needs, with methods marked as steps under names of no other use."""
    for n in names:
        monkeypatch.setitem(steps.RECORDED, n, "")

    class Window:
        recording: ClassVar[list | None] = []
        deep = 0
        colours: ClassVar[list] = [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]]
        _told_colours = None
    return Window


def test_a_step_that_makes_other_steps_is_one_step(monkeypatch):
    Window = stand_in(monkeypatch, "outer", "inner")

    class W(Window):
        @steps.recorded()
        def inner(self, a):
            return a

        @steps.recorded()
        def outer(self, a):
            return self.inner(a) + self.inner(a)
    w = W()
    assert w.outer(2) == 4 and w.recording == [["outer", [2], {}]] and w.deep == 0
    assert w.inner(5) == 5 and w.recording[-1] == ["inner", [5], {}] and len(w.recording) == 2
    w.recording = None
    assert w.outer(1) == 2


def test_the_rules_for_steps_that_count_as_one(monkeypatch):
    Window = stand_in(monkeypatch, "alone", "same_first", "last_one")

    class W(Window):
        @steps.recorded()
        def alone(self, *a, **k):
            pass

        @steps.recorded("first")
        def same_first(self, *a, **k):
            pass

        @steps.recorded("all")
        def last_one(self, *a, **k):
            pass
    w = W()
    w.alone(1)
    w.alone(1)
    w.same_first(1, {"a": 1}, x=1)
    w.same_first(1, {"b": 2}, y=2)  # the same first argument: one step with both
    w.same_first(2, {"c": 3})  # another: a step of its own
    w.last_one("a", {"p": 1}, k=1)
    w.last_one("b", {"q": 2}, k=2, j=3)  # always one: the later settings laid over the earlier
    w.alone(0)
    w.last_one({"r": 1})
    assert [s[0] for s in w.recording] == ["alone", "alone", "same_first", "same_first", "last_one", "alone", "last_one"]
    assert w.recording[2] == ["same_first", [1, {"a": 1, "b": 2}], {"x": 1, "y": 2}]
    assert w.recording[3] == ["same_first", [2, {"c": 3}], {}]
    assert w.recording[4] == ["last_one", ["b", {"p": 1, "q": 2}], {"k": 2, "j": 3}]
    assert w.recording[6] == ["last_one", [{"r": 1}], {}]


def test_dictionaries_in_steps_that_count_as_one_are_laid_over_each_other(monkeypatch):
    Window = stand_in(monkeypatch, "last_one")

    class W(Window):
        @steps.recorded("all")
        def last_one(self, *a, **k):
            pass
    w = W()
    w.last_one({"a": 1, "b": 1}, k=1)
    w.last_one({"b": 2, "c": 3}, k=2, j=3)
    assert w.recording == [["last_one", [{"a": 1, "b": 2, "c": 3}], {"k": 2, "j": 3}]]


def test_points_are_written_down_as_x_then_y(monkeypatch):
    from PySide6.QtCore import QPointF
    Window = stand_in(monkeypatch, "pointed")

    class W(Window):
        @steps.recorded()
        def pointed(self, at):
            pass
    w = W()
    w.pointed(QPointF(3.0, 4.5))
    assert w.recording == [["pointed", [[3.0, 4.5]], {}]]


def test_a_colour_step_is_made_when_the_colours_changed_and_joins_one_just_before(make):
    w = make()
    w.record()
    w.set_colours([1, 0, 0], [0, 0, 0])
    w.set_colour([0, 1, 0])
    w.add_shape({"kind": "rectangle", "box": [20, 20, 60, 50]})
    assert [s[0] for s in w.recording] == ["set_colours", "add_shape"] and w.recording[0][1][0] == [0.0, 1.0, 0.0]
    w.add_shape({"kind": "rectangle", "box": [30, 20, 60, 50]})  # nothing changed: nothing to tell
    assert [s[0] for s in w.recording] == ["set_colours", "add_shape", "add_shape"]


def test_each_recording_tells_the_colours_again(make):
    w = make()
    w.record()
    w.set_colour([1, 0, 0])
    w.add_shape({"kind": "rectangle", "box": [20, 20, 60, 50]})
    w.stop_recording("One")
    w.record()
    w.add_shape({"kind": "rectangle", "box": [20, 20, 60, 50]})
    assert [s[0] for s in w.recording] == ["set_colours", "add_shape"]


def test_steps_with_the_wrong_shape_are_not_usable():
    good = ["turn", ["right"], {}]
    assert steps.usable([good, good])
    assert not steps.usable([good, ["turn", ["right"], {}, "more"]])
    assert not steps.usable([good, ["turn", ["right"], "not a dictionary"]])
    assert not steps.usable([good, ["turn", "right", {}]])
    assert not steps.usable([good, "turn"])


def test_keeping_a_recording_leaves_the_others_and_forgetting_leaves_the_rest(make):
    steps.keep("A", [["turn", ["left"], {}]])
    steps.keep("B", [["turn", ["right"], {}]])
    steps.keep("C", [["turn", ["left"], {}]])
    assert list(steps.kept()) == ["A", "B", "C"]
    steps.forget("B")
    assert list(steps.kept()) == ["A", "C"]


def test_a_run_that_is_stopped_does_no_more(make, app):
    w = make()
    r = steps.Run(w, [["add_adjustment", ["invert"], {}], ["add_adjustment", ["invert"], {}]])
    ended = []
    r.over.connect(ended.append)
    n = len(list(w.picture.layers()))
    r.stop()
    r.start()
    until(app, lambda: ended)
    assert len(list(w.picture.layers())) == n and not w.playing


def test_the_files_that_cant_have_a_folder_are_left_alone(make, app, tmp_path):
    Image.fromarray(picture()).save(tmp_path / "a.png")
    (tmp_path / "Edited").write_bytes(b"a file where the folder should be")
    job = steps.Files(W.PhotoWindow, [str(tmp_path / "a.png")], [["add_adjustment", ["invert"], {}]], str(tmp_path / "Edited"), "png")
    ended = []
    job.over.connect(ended.append)
    job.start()
    until(app, lambda: ended)
    assert job.made == [] and len(ended[0]) == 1 and ended[0][0][0] == str(tmp_path / "Edited") and (tmp_path / "Edited").read_bytes().startswith(b"a file")


def box_on(make, tmp_path, good=0, bad=0):
    files = []
    for i in range(good):
        Image.fromarray(picture(seed=i)).save(tmp_path / f"g{i}.png")
        files.append(tmp_path / f"g{i}.png")
    for i in range(bad):
        (tmp_path / f"b{i}.png").write_bytes(b"nothing")
        files.append(tmp_path / f"b{i}.png")
    w = make(0)
    steps.keep("Look", [["add_adjustment", ["invert"], {}]])
    w.run_on_files()
    for f in files:
        w.box.list.addItem(str(f))
    w.box.kind.setCurrentIndex(w.box.kind.findData("png"))
    return w.box


def test_the_box_says_how_many_files_it_made(make, app, tmp_path):
    for good, bad, words in ((0, 2, "0 files made"), (1, 0, "1 file made"), (2, 0, "2 files made")):
        sub = tmp_path / f"{good}{bad}"
        sub.mkdir()
        b = box_on(make, sub, good, bad)
        b.run()
        until(app, lambda b=b: b.work is None)
        assert b.told.text().startswith(words), (words, b.told.text())
        b.close()


def test_the_box_tells_the_first_eight_reasons_and_how_many_more(make, app, tmp_path):
    b = box_on(make, tmp_path, 0, 10)
    b.run()
    until(app, lambda: b.work is None)
    lines = b.told.text().split("\n")
    assert len(lines) == 10 and lines[0].startswith("0 files made") and lines[-1] == "and 2 more" and lines[8].startswith("b7.png")
    sub = tmp_path / "nine"
    sub.mkdir()
    b = box_on(make, sub, 0, 9)
    b.run()
    until(app, lambda: b.work is None)
    assert b.told.text().split("\n")[-1] == "and 1 more"
    sub = tmp_path / "eight"
    sub.mkdir()
    b = box_on(make, sub, 0, 8)
    b.run()
    until(app, lambda: b.work is None)
    assert "more" not in b.told.text() and len(b.told.text().split("\n")) == 9


def test_the_name_asked_for_counts_up_and_a_recording_of_nothing_is_not_kept(make):
    from PySide6.QtWidgets import QLineEdit
    w = make()
    w.record()
    w.ask_keep()
    assert w.box.findChild(QLineEdit).text() == "Steps 1"
    w.box.reject()
    steps.keep("Steps 1", [["turn", ["left"], {}]])
    w.ask_keep()
    assert w.box.findChild(QLineEdit).text() == "Steps 2"
    w.box.reject()
    w.stop_recording("Name")
    assert "Nothing was recorded" in w.status.text() and list(steps.kept()) == ["Steps 1"]


def test_nothing_is_played_when_there_is_no_picture(make):
    w = make(0)
    steps.keep("Look", [["add_adjustment", ["invert"], {}]])
    w.play("Look")
    assert not w.playing and getattr(w, "run_steps", None) is None


def test_choosing_layers_is_recorded_as_one_step_and_not_inside_other_steps(make):
    w = make()
    a = w.picture.canvas.layers()[0]["id"]
    b = w.new_layer()
    w.picture.canvas.set(a, name="First")
    w.picture.canvas.set(b, name="Second")
    w.record()
    w.use_layer(a)
    w.use_layer(b)
    w.use_layer(a)
    assert w.recording == [["use_named", ["First"], {}]]
    w.deep = 1
    w.use_layer(b)
    w.deep = 0
    assert w.recording == [["use_named", ["First"], {}]]


def test_the_steps_menu_runs_and_deletes_what_is_asked(make, monkeypatch):
    w = make()
    steps.keep("First", [["turn", ["left"], {}]])
    steps.keep("Second", [["turn", ["right"], {}]])
    played = []
    monkeypatch.setattr(w, "play", played.append)
    w._steps_menu()
    menu = {a.text(): a for a in w.menus["Steps"].actions() if a.text()}
    run, away = menu["Run"].menu(), menu["Delete"].menu()
    assert run.isEnabled() if hasattr(run, "isEnabled") else True
    for a in run.actions():
        a.trigger()
    assert played == ["First", "Second"]
    away.actions()[0].trigger()
    assert list(steps.kept()) == ["Second"]


@pytest.mark.parametrize(("names", "picture_on", "recording", "playing", "run", "delete"), [
    (True, True, False, False, True, True),
    (False, True, False, False, False, False),
    (True, False, False, False, False, True),
    (True, True, True, False, False, True),
    (True, True, False, True, False, True),
])
def test_the_steps_menu_is_on_only_when_it_can_be_used(make, names, picture_on, recording, playing, run, delete):
    w = make(200 if picture_on else 0)
    if names:
        steps.keep("First", [["turn", ["left"], {}]])
    w.recording = [] if recording else None
    w.playing = playing
    w._steps_menu()
    menu = {a.text(): a for a in w.menus["Steps"].actions() if a.text()}
    assert menu["Run"].isEnabled() == run and menu["Delete"].isEnabled() == delete


def test_stopping_the_files_leaves_the_one_at_work_and_drops_the_rest(make, app, tmp_path):
    names = []
    for i in range(3):
        Image.fromarray(picture(seed=i)).save(tmp_path / f"s{i}.png")
        names.append(str(tmp_path / f"s{i}.png"))
    job = steps.Files(W.PhotoWindow, names, [["add_adjustment", ["invert"], {}]], str(tmp_path / "Out"), "png")
    ended = []
    job.over.connect(ended.append)
    job.start()
    until(app, lambda: job.win is not None)
    job.stop()
    assert len(job.files) == job.done + 1 == 1
    until(app, lambda: ended)
    assert len(job.made) == 1 and len(list((tmp_path / "Out").glob("*.png"))) == 1
