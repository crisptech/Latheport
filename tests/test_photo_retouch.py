"""Removing something and filling the gap, and the liquify tool."""

from __future__ import annotations

import time

import numpy as np
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pixport.paint", exc_type=Exception)
pytest.importorskip("pixport.retouch", exc_type=Exception)

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from latheport.photo import window as W
from latheport.photo.document import Selection


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make(app):
    made = []

    def go(x=None, bits=8):
        win = W.PhotoWindow()
        x = checks() if x is None else x
        win.new(x.shape[1], x.shape[0])
        if bits != 8:
            win.change_depth(bits)
            win.wait()
            x = x.astype(np.uint16) * 257 if bits == 16 else x.astype(np.float32) / 255
        win.picture.canvas.put(win.layer, 0, 0, np.ascontiguousarray(x))
        made.append(win)
        return win
    yield go
    for win in made:
        win.dirty = False
        win.close()
    app.processEvents()


def checks(h=240, w=320, n=16):
    y, x = np.mgrid[:h, :w]
    v = (x // n + y // n) % 2 * 160 + 40
    return np.dstack([v, x * 200 // w, y * 200 // h, np.full((h, w), 255)]).astype(np.uint8)


def pixels(w):
    return np.array(w.picture.canvas.get(w.layer, 0, 0, *w.picture.size))


def choose(w, x, y, wide, high):
    w.select(Selection(x, y, np.ones((high, wide), np.float32)), "Select")


def stroke(w, points, mods=Qt.NoModifier, **v):
    w.use_tool(w.tools["Liquify"])
    tool = w.view.tool
    tool.v.update(v)
    tool.press(w.view, QPointF(*points[0]), 1.0, mods)
    for p in points[1:]:
        tool.drag(w.view, QPointF(*p), 1.0, mods)
    tool.release(w.view, QPointF(*points[-1]), mods)
    return tool


def held(w, at, goes, mods=Qt.NoModifier, **v):
    """The button held still for so many goes."""
    w.use_tool(w.tools["Liquify"])
    tool = w.view.tool
    tool.v.update(v)
    tool.AGAIN, at = 10 ** 6, QPointF(*at)
    tool._timer.setInterval(10 ** 6)
    tool.press(w.view, at, 1.0, mods)
    for _ in range(goes - 1):
        tool._go(w.view, at)
    tool.release(w.view, at, mods)


# ---------------------------------------------------------------- the gap

@pytest.mark.parametrize("bits", [8, 16, 32])
def test_what_is_removed_is_gone_and_the_rest_is_as_it_was(make, bits):
    y, x = np.mgrid[:240, :320]
    v = (x + y) // 10 % 2 * 120 + 60
    a = np.dstack([v, v, v, np.full(v.shape, 255)]).astype(np.uint8)
    w = make(a, bits)
    was = pixels(w)
    b = was.copy()
    b[100:130, 140:180, :3] = 0
    w.picture.canvas.put(w.layer, 0, 0, b)
    choose(w, 138, 98, 44, 34)
    w.fill_gap()
    w.wait()
    now = pixels(w)
    far = np.ones((240, 320), bool)
    far[95:135, 135:185] = False
    assert (now[far] == was[far]).all() and (now[..., 0] > 0).all()
    assert (np.abs(now.astype(float) - was).max(2) == 0).mean() > 0.99
    assert w.picture.selection is not None and w.picture.canvas.steps()[0][-1] == "Remove and fill"
    w.undo()
    assert (pixels(w) == b).all()


def test_the_gap_is_never_filled_with_clear_pixels(make):
    a = checks()
    a[:, 200:] = 0
    w = make(a)
    choose(w, 150, 80, 40, 40)
    w.fill_gap()
    w.wait()
    assert (pixels(w)[80:120, 150:190, 3] == 255).all()


def test_why_a_gap_cant_be_filled_is_said(make):
    w = make()
    was = pixels(w)
    w.fill_gap()
    assert "Select what should go" in w.status.text()
    w.select_all()
    w.fill_gap()
    w.wait()
    assert "too little round it" in w.status.text() and (pixels(w) == was).all()


# ---------------------------------------------------------------- liquify

def middle(x, n=0):
    """Where the bright square of a picture is, and how many pixels it has."""
    y, at = np.nonzero(x[..., n] > 128)
    return at.mean(), y.mean(), len(at)


def spot(size=30):
    a = np.zeros((240, 320, 4), np.uint8)
    a[..., 3] = 255
    a[120 - size // 2:120 + size // 2, 160 - size // 2:160 + size // 2, 0] = 255
    return a


def test_push_moves_what_is_under_the_brush_along(make):
    w = make(spot())
    before = middle(pixels(w))
    stroke(w, [(160, 120), (175, 120), (190, 120)], size=120, strength=100, does="Push")
    x, y, n = middle(pixels(w))
    assert 15 < x - before[0] < 32 and abs(y - before[1]) < 0.5 and n == pytest.approx(before[2], rel=0.5)
    assert (pixels(w)[:, :60] == spot()[:, :60]).all() and w.picture.canvas.steps()[0][-1] == "Liquify"
    w.undo()
    assert (pixels(w) == spot()).all()


def test_alt_pushes_the_other_way(make):
    w = make(spot())
    stroke(w, [(160, 120), (190, 120)], Qt.AltModifier, size=120, strength=100, does="Push")
    assert middle(pixels(w))[0] < 150


@pytest.mark.parametrize(("does", "mods", "grows"), [("Bigger", Qt.NoModifier, True), ("Smaller", Qt.NoModifier, False),
                                                    ("Bigger", Qt.AltModifier, False), ("Smaller", Qt.AltModifier, True)])
def test_bigger_and_smaller(make, does, mods, grows):
    w = make(spot())
    held(w, (160, 120), 10, mods, size=160, strength=50, does=does)
    x, y, n = middle(pixels(w))
    assert (n > 1100) if grows else (n < 750)
    assert abs(x - 159.5) < 0.6 and abs(y - 119.5) < 0.6


@pytest.mark.parametrize(("mods", "down"), [(Qt.NoModifier, True), (Qt.AltModifier, False)])
def test_twirl_turns(make, mods, down):
    a = np.zeros((240, 320, 4), np.uint8)
    a[..., 3] = 255
    a[117:123, 160:200, 0] = 255  # a bar to the right of the middle
    w = make(a)
    held(w, (160, 120), 12, mods, size=200, strength=50, does="Twirl")
    _, y, n = middle(pixels(w))
    assert (y > 126 if down else y < 113) and n == pytest.approx(240, rel=0.2)


def test_put_back_finds_the_pixels_as_they_were(make):
    a = checks()
    w = make(a)
    for k in range(5):  # stroke after stroke
        stroke(w, [(120 + 20 * k, 120), (150 + 10 * k, 130)], size=100, strength=100, does="Push")
    assert np.abs(pixels(w).astype(int) - a).mean() > 3
    for x in range(60, 280, 30):
        for y in (60, 120, 180):
            held(w, (x, y), 12, size=200, strength=100, does="Put back")
    assert np.abs(pixels(w).astype(int) - a).mean() < 0.3


def test_stroke_after_stroke_stays_sharp(make):
    """Pushed to and fro, it is as sharp as it was: each stroke is drawn from the pixels as they were, not from the last."""
    w = make(checks())
    a = pixels(w)
    for k in range(40):
        s = 3 if k % 2 else -3
        stroke(w, [(160, 120), (160 + s, 120)], size=300, strength=100, does="Push")
    now = pixels(w)
    steep = [np.abs(np.diff(x[110:130, 130:190, 0].astype(int))).max(1).mean() for x in (a, now)]
    assert steep[1] > 0.8 * steep[0]


def test_a_change_in_between_is_kept(make):
    w = make(spot())
    stroke(w, [(160, 120), (170, 120)], size=100, does="Push")
    w.undo()
    w.picture.step("Other")
    w.picture.canvas.put(w.layer, 150, 110, np.full((20, 20, 4), 200, np.uint8))
    stroke(w, [(160, 120), (160.5, 120)], size=100, does="Push")
    assert (pixels(w)[115:125, 155:165, 1] == 200).all()


def test_a_selection_keeps_the_rest_still(make):
    a = checks()
    w = make(a)
    choose(w, 160, 0, 160, 240)
    stroke(w, [(160, 120), (185, 125)], size=150, strength=100, does="Push")
    now = pixels(w)
    assert (now[:, :160] == a[:, :160]).all() and (now[:, 160:] != a[:, 160:]).any()


@pytest.mark.parametrize("at", [(0, 0), (319, 239), (-30, 100), (400, 400)])
def test_at_the_border_and_outside(make, at):
    w = make(checks())
    for does in ("Push", "Bigger", "Twirl", "Put back"):
        stroke(w, [at, (at[0] + 20, at[1] + 10)], size=120, does=does)
    assert (pixels(w)[..., 3] == 255).all()


def test_it_says_when_it_cant(make):
    w = make()
    w.add_mask("all")
    w.use_layer(w.layer)
    w.on_mask = True
    n = len(w.picture.canvas.steps()[0])
    stroke(w, [(50, 50), (80, 50)], does="Push")
    assert len(w.picture.canvas.steps()[0]) == n and "Liquify" in w.status.text()


def test_held_still_it_goes_on_by_itself(make, app):
    w = make(spot())
    w.use_tool(w.tools["Liquify"])
    tool = w.view.tool
    tool.v.update(size=160, strength=50, does="Bigger")
    tool.press(w.view, QPointF(160, 120), 1.0, Qt.NoModifier)
    n = middle(pixels(w))[2]
    end = time.monotonic() + 5
    while middle(pixels(w))[2] < n + 200 and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    tool.release(w.view, QPointF(160, 120), Qt.NoModifier)
    assert middle(pixels(w))[2] >= n + 200 and not tool._timer.isActive()


# ---------------------------------------------------------------- added: found by planting mistakes that nothing noticed

def test_liquify_leaves_a_hidden_layer_alone(make):
    w = make(spot())
    w.picture.canvas.set(w.layer, shown=False)
    n = len(w.picture.canvas.steps()[0])
    stroke(w, [(160, 120), (190, 120)], size=120, strength=100, does="Push")
    assert len(w.picture.canvas.steps()[0]) == n and "hidden" in w.status.text() and (pixels(w) == spot()).all()


def test_another_layer_does_not_get_the_pixels_of_the_last_one(make):
    w = make(spot())
    first = w.layer
    stroke(w, [(160, 120), (175, 120)], size=100, strength=100, does="Push")
    other = w.new_layer()
    w.picture.canvas.put(other, 0, 0, np.dstack([np.zeros((240, 320), np.uint8), np.zeros((240, 320), np.uint8), np.full((240, 320), 255, np.uint8), np.full((240, 320), 255, np.uint8)]))
    w.use_layer(other)
    stroke(w, [(160, 120), (175, 120)], size=100, strength=100, does="Push")
    x = np.array(w.picture.canvas.get(other, 100, 70, 120, 100))
    assert (x[..., 2] == 255).all() and (x[..., 0] == 0).all() and first != other


def test_a_long_drag_is_made_of_short_goes_that_follow_the_pointer(make):
    w = make(spot())
    before = middle(pixels(w))
    stroke(w, [(160, 120), (240, 120)], size=60, strength=100, does="Push")
    x, y, n = middle(pixels(w))
    assert 25 < x - before[0] < 85 and abs(y - before[1]) < 0.5 and n > 0.5 * before[2]
    goes = []
    w2 = make(spot())
    w2.use_tool(w2.tools["Liquify"])
    tool = w2.view.tool
    tool.v.update(size=64, does="Push")
    tool._go = lambda view, at, by=None: goes.append((at.x(), by.x() if by is not None else None))
    tool.press(w2.view, QPointF(100, 100), 1.0, Qt.NoModifier)
    tool.drag(w2.view, QPointF(180, 100), 1.0, Qt.NoModifier)
    assert len(goes) == 10 and [g[0] for g in goes] == pytest.approx([100 + 8 * i for i in range(10)]) and {round(g[1], 6) for g in goes} == {8.0}
    assert tool._at.x() == 180


def test_a_push_goes_as_far_in_y_as_in_x(make):
    w = make(spot())
    before = middle(pixels(w))
    stroke(w, [(160, 120), (172, 132)], size=120, strength=30, does="Push")
    x, y, _ = middle(pixels(w))
    assert x - before[0] > 3 and (y - before[1]) == pytest.approx(x - before[0], rel=0.1)


def test_releasing_the_button_lets_go_of_the_clock_and_says_nothing_of_the_pixels(make, monkeypatch):
    w = make(spot())
    w.use_tool(w.tools["Liquify"])
    tool = w.view.tool
    tool.v.update(size=100, strength=50, does="Bigger")
    tool.AGAIN = 10 ** 6
    tool._timer.setInterval(10 ** 6)
    told = []
    monkeypatch.setattr(w, "changed", lambda *a, **k: told.append(k))
    calls = []
    for _ in range(2):
        tool.press(w.view, QPointF(160, 120), 1.0, Qt.NoModifier)
        tool.release(w.view, QPointF(160, 120), Qt.NoModifier)
    tool.press(w.view, QPointF(160, 120), 1.0, Qt.NoModifier)
    monkeypatch.setattr(tool, "_go", lambda *a, **k: calls.append(1))
    tool._timer.timeout.emit()
    assert calls == [1] and told == [{"pixels": False}, {"pixels": False}]  # one go for one tick, however often it was pressed before
    tool.release(w.view, QPointF(160, 120), Qt.NoModifier)


def test_the_room_kept_for_the_pixels_as_they_were_covers_the_next_stroke_too(make):
    w = make(spot())
    tool = stroke(w, [(160, 120), (165, 120)], size=40, strength=100, does="Push")
    box = tool._box
    assert box[0] <= 160 - 20 - 64 + 3 and box[1] <= 120 - 20 - 64 + 3 and box[0] + box[2] >= 160 + 20 + 64 - 3
    stroke(w, [(200, 120), (205, 120)], size=40, strength=100, does="Push")
    assert w.view.tool._box is box


def test_pixels_come_from_as_far_as_they_were_pushed_over_many_strokes(make):
    ramp = np.zeros((200, 640, 4), np.uint8)
    ramp[..., 0] = np.arange(640)[None, :] * 255 // 639
    ramp[..., 3] = 255
    w = make(ramp)
    w.use_tool(w.tools["Liquify"])
    for _ in range(12):
        stroke(w, [(320, 100), (350, 100)], size=300, strength=100, does="Push")
    tool = w.view.tool
    out = pixels(w).astype(float)
    bx, by, bw, bh = tool._box
    field = tool._field
    assert np.abs(field[..., 0]).max() > 100  # a long way: more than the room the box has on every side
    ys, xs = np.mgrid[by:by + bh, bx:bx + bw]
    src = np.clip(xs + field[..., 0], 0, 639)
    want = src * 255 / 639
    inside = (np.abs(field[..., 0]) > 80) & (xs > 150) & (xs < 480)
    assert inside.sum() > 100
    assert np.abs(out[ys, xs, 0] - want)[inside].max() < 6


def test_near_the_edge_with_a_selection_the_brush_box_is_cut_to_the_picture(make):
    a = checks()
    w = make(a)
    choose(w, 0, 0, 100, 240)
    stroke(w, [(5, 120), (30, 125)], size=100, strength=100, does="Push")
    assert (pixels(w)[:, 100:] == a[:, 100:]).all() and (pixels(w)[:, :100] != a[:, :100]).any()


@pytest.fixture
def fill_spy(monkeypatch):
    seen = []

    def fake(was, gap, source=None):
        seen.append((np.array(was), np.array(gap), None if source is None else np.array(source)))
        return np.array(was)
    import pixport.retouch
    monkeypatch.setattr(pixport.retouch, "fill_gap", fake)
    return seen


@pytest.mark.parametrize(("box", "window"), [((250, 180, 100, 60), (100, 30, 500, 390)),  # in the middle of a big picture: 1.5 times the larger side
                                              ((10, 10, 30, 20), (0, 0, 88, 78)),  # near a corner: at least 48, cut to the picture
                                              ((560, 400, 60, 70), (455, 295, 640, 480))])
def test_the_gap_is_made_up_from_a_window_round_it(make, fill_spy, box, window):
    w = make(np.dstack([np.full((480, 640), 90, np.uint8)] * 3 + [np.full((480, 640), 255, np.uint8)]))
    choose(w, *box[:2], box[2], box[3])
    w.fill_gap()
    w.wait()
    was, gap, source = fill_spy[0]
    x0, y0, x1, y1 = window
    assert was.shape[:2] == (y1 - y0, x1 - x0) == gap.shape == source.shape
    x, y, bw, bh = box
    assert gap[y - y0:y - y0 + bh, x - x0:x - x0 + bw].all()
    assert gap[y - y0 - 2, x - x0 + 1] and gap[y - y0 + bh + 1, x - x0 + 1] and gap[y - y0 + 1, x - x0 - 2]  # two pixels more on every side
    assert not gap[y - y0 - 3, x - x0 + 1] and not gap[y - y0 + bh + 2, x - x0 + 1] and gap.sum() == (bw + 4) * (bh + 4)


def test_the_gap_is_what_is_selected_and_a_little_more_and_only_whole_pixels_are_taken_from(make, fill_spy):
    a = checks()
    a[60:80, 60:80, 3] = 128  # half clear, and inside the window the gap is made up from
    w = make(a)
    mask = np.zeros((20, 20), np.float32)
    mask[5:15, 5:15] = 1
    w.select(Selection(100, 100, mask), "Select")
    w.fill_gap()
    w.wait()
    was, gap, source = fill_spy[0]
    x0 = y0 = 105 - 48  # the box of what is chosen is 10 wide, from (105, 105)
    assert gap[105 - y0, 105 - x0] and gap[103 - y0, 105 - x0] and not gap[102 - y0, 105 - x0]  # two pixels more at the sides
    assert gap[103 - y0, 103 - x0] and not gap[102 - y0, 102 - x0]  # a faint part of the corner is taken in too
    assert source.dtype == bool and not source[60 - y0:80 - y0, 60 - x0:80 - x0].any() and source[0, 0]
    assert source[0, 0] and (source == (was[..., 3] >= 255 * 0.999)).all()


def test_the_gap_in_a_mask_is_not_filled(make, monkeypatch):
    w = make()
    choose(w, 100, 100, 30, 30)
    w.add_mask("all")
    assert w.on_mask
    was = pixels(w)
    told = []
    monkeypatch.setattr(w, "changed", lambda *a, **k: told.append(1))
    w.fill_gap()
    w.wait()
    assert "not on its mask" in w.status.text() and (pixels(w) == was).all() and not told


def test_a_filled_gap_is_told_to_the_picture(make, monkeypatch):
    w = make()
    choose(w, 100, 100, 30, 30)
    w.dirty = False
    w.fill_gap()
    w.wait()
    assert w.dirty


def whole_picture_reference(monkeypatch, tool, w):
    """Every go of the tool is made again on the whole picture at once: the box it works in must not change what comes out."""
    import math

    import pixport_native
    real = pixport_native.retouch_push
    ph, pw = pixels(w).shape[:2]
    ref = {"field": np.zeros((ph, pw, 2), np.float32), "was": pixels(w), "shown": pixels(w)}

    def go(field, was, box, at, r, what, a, b, hold):
        out, most = real(field, was, box, at, r, what, a, b, hold)
        bx, by = tool._box[:2]
        ax, ay = at[0] + bx, at[1] + by
        x0, y0 = max(0, math.floor(ax - r)), max(0, math.floor(ay - r))
        x1, y1 = min(pw, math.ceil(ax + r) + 1), min(ph, math.ceil(ay + r) + 1)
        h = None if hold is None else hold
        full, _ = real(ref["field"], ref["was"], (x0, y0, x1 - x0, y1 - y0), (ax, ay), r, what, a, b, h)
        ref["shown"][y0:y1, x0:x1] = full
        return out, most
    monkeypatch.setattr(pixport_native, "retouch_push", go)
    return ref


@pytest.mark.parametrize(("does", "size", "at"), [("Push", 240, 0.0), ("Push", 200, 0.5), ("Bigger", 180, 0.5), ("Twirl", 150, 0.25)])
def test_the_box_the_tool_works_in_never_changes_the_result(make, monkeypatch, does, size, at):
    w = make(checks(480, 640, 8))
    w.use_tool(w.tools["Liquify"])
    tool = w.view.tool
    ref = whole_picture_reference(monkeypatch, tool, w)
    for k in range(14):  # the same way again and again: pixels come from further and further away
        stroke(w, [(200 + at + 4 * k, 240 + at), (300 + at + 4 * k, 245 + at), (400 + at + 4 * k, 240 + at)] if does == "Push" else [(320 + at, 240 + at), (324 + at, 240 + at)],
               size=size, strength=100, does=does)
        off = np.abs(pixels(w).astype(int) - ref["shown"])  # the sums are made from other starting points: a pixel may be one off
        assert off.max() <= 2 and (off > 0).mean() < 0.001, (does, k, off.max())
    assert tool._far > 0


def test_the_stroke_on_another_layer_is_made_on_that_layer(make):
    w = make(spot())
    first = w.layer
    stroke(w, [(160, 120), (175, 120)], size=100, strength=100, does="Push")
    pushed = pixels(w)
    other = w.new_layer()
    w.picture.canvas.put(other, 0, 0, np.dstack([np.zeros((240, 320), np.uint8), np.full((240, 320), 255, np.uint8), np.zeros((240, 320), np.uint8), np.full((240, 320), 255, np.uint8)]))
    w.use_layer(first)  # back to the first one with nothing changed in between: the field is its own
    before = np.array(w.picture.canvas.get(other, 0, 0, 320, 240))
    stroke(w, [(160, 120), (175, 120)], size=100, strength=100, does="Push")
    w.use_layer(other)
    stroke(w, [(100, 100), (120, 100)], size=100, strength=100, does="Push")
    assert w.view.tool._layer == other
    after = np.array(w.picture.canvas.get(other, 0, 0, 320, 240))
    assert (after[..., 0] == 0).all() and (after[..., 2] == 0).all() and (after[..., 1] == 255).all() and before.shape == after.shape
    assert (np.array(w.picture.canvas.get(first, 0, 0, 320, 240))[..., 1] == 0).all() and pushed.shape[2] == 4


def test_a_brush_bigger_than_the_room_kept_still_reaches_what_it_pushes(make, monkeypatch):
    w = make(checks(1500, 1800, 8))
    w.use_tool(w.tools["Liquify"])
    tool = w.view.tool
    ref = whole_picture_reference(monkeypatch, tool, w)
    for k in range(6):  # one go moves the picture by more than the 64 pixels kept round the box
        stroke(w, [(600, 750), (1200, 750), (600, 760)], size=600, strength=100, does="Push")
        off = np.abs(pixels(w).astype(int) - ref["shown"])
        assert off.max() <= 2 and (off > 0).mean() < 0.001, (k, off.max(), (off > 0).mean())
    assert tool._far > 100
