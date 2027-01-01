"""The photo editor's tools, panels and view in the corners test_photo_window.py leaves: the other gradients, crop by its handles
and ratios, the pen's curves, the lasso's keys, turning a transform by hand, arrow keys, cloning at a distance, text found by a
click, styles to the pixel, every form's part chooser, the curve editor's keys, zoom about a point. Each test says what a hand did
and checks the pixels (or the numbers) that came of it."""

from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("PySide6")
paint = pytest.importorskip("pixport.paint", exc_type=Exception)
filters = pytest.importorskip("pixport.filters", exc_type=Exception)

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox

from latheport.photo import adjust, document, effects, heal, whole
from latheport.photo import window as W
from latheport.photo.document import Selection

NONE, SHIFT, CTRL, ALT = Qt.NoModifier, Qt.ShiftModifier, Qt.ControlModifier, Qt.AltModifier


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make(app, monkeypatch):
    """Windows with a picture in them."""
    made = []
    monkeypatch.setattr(W, "_CLIPBOARD", {})

    def go(w=200, h=150, bits=8, paper=(1.0, 1.0, 1.0)):
        win = W.PhotoWindow()
        win.resize(1100, 700)
        win.show()
        if w:
            win.new(w, h, bits, paper)
        app.processEvents()
        made.append(win)
        return win
    yield go
    for win in made:
        win.dirty = False
        win.close()
    app.processEvents()
    W._hand_over()


def flat(win):
    return win.picture.flat()


def layer(win, number=None):
    return win.picture.layer(win.layer if number is None else number)


def names(win):
    return [n["name"] for n, _ in win.picture.layers() if '"made"' not in n["note"]]


def steps(win):
    return len(win.picture.canvas.steps()[0])


def go(win, tool, points, mods=NONE, pen=1.0, **options):
    """A drag with a tool through points of the picture."""
    t = win.tools[tool]
    win.use_tool(t)
    t.v.update(options)
    a, *rest = [QPointF(*p) for p in points]
    t.press(win.view, a, pen, mods)
    for p in rest:
        t.drag(win.view, p, pen, mods)
    t.release(win.view, rest[-1] if rest else a, mods)
    return t


def key(win, k, mods=NONE, text=""):
    return win.view.tool.key(win.view, QKeyEvent(QEvent.KeyPress, k, mods, text))


def noise(h, w, seed=1, low=0, high=256):
    x = np.random.default_rng(seed).integers(low, high, (h, w, 4), np.uint8)
    x[..., 3] = 255
    return x


def hand(win, tool, a, b, press=NONE, drag=NONE, **options):
    """One drag whose keys are not the same at its start and while it goes on."""
    t = win.tools[tool]
    win.use_tool(t)
    t.v.update(options)
    t.press(win.view, QPointF(*a), 1.0, press)
    t.drag(win.view, QPointF(*b), 1.0, drag)
    t.release(win.view, QPointF(*b), drag)
    return t


def click(win, tool, at, mods=NONE):
    t = win.tools[tool]
    t.press(win.view, QPointF(*at), 1.0, mods)
    t.release(win.view, QPointF(*at), mods)


def alpha(win, number=None):
    return win.picture.canvas.get(win.layer if number is None else number, 0, 0, *win.picture.size)[..., 3]


def where(win, number=None, level=0):
    """(left, top, right, bottom) of the pixels of a layer that show more than `level` (of 255)."""
    a = alpha(win, number) > level
    rows, cols = np.flatnonzero(a.any(1)), np.flatnonzero(a.any(0))
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def red_box(win, x=10, y=10, size=20):
    n = win.new_layer()
    win.picture.canvas.flood(n, (1, 0, 0), x, y, size, size)
    return n


def rect(r):
    return r.x(), r.y(), r.width(), r.height()


# ---------------------------------------------------------------- move

def test_a_drag_in_many_steps_moves_by_the_whole_distance(make):
    w = make()
    red_box(w)
    go(w, "Move", [(15, 15), (25, 15), (35, 20), (45, 25)])
    assert where(w) == (40, 20, 60, 40)
    w.undo()
    assert where(w) == (10, 10, 30, 30)


def test_shift_keeps_a_move_along_or_down(make):
    w = make()
    red_box(w)
    go(w, "Move", [(15, 15), (45, 20)], SHIFT)
    assert where(w) == (40, 10, 60, 30)
    w.undo()
    go(w, "Move", [(15, 15), (18, 45)], SHIFT)
    assert where(w) == (10, 40, 30, 60)


def test_arrow_keys_nudge_the_layer_by_one_and_by_ten_with_shift(make):
    w = make()
    red_box(w)
    w.use_tool(w.tools["Move"])
    for k, mods, want in ((Qt.Key_Right, NONE, (11, 10, 31, 30)), (Qt.Key_Down, NONE, (11, 11, 31, 31)), (Qt.Key_Left, SHIFT, (1, 11, 21, 31)),
                          (Qt.Key_Up, SHIFT, (1, 1, 21, 21))):
        assert key(w, k, mods)
        assert where(w) == want
    assert not key(w, Qt.Key_A, NONE, "a")


def test_arrow_keys_move_what_is_selected_and_its_outline(make):
    w = make()
    n = w.new_layer()
    x = noise(40, 40, 3)
    w.picture.canvas.put(n, 10, 10, x)
    go(w, "Rectangle", [(10, 10), (30, 30)], shape="Rectangle", how="New", feather=0)
    w.use_tool(w.tools["Move"])
    key(w, Qt.Key_Right)
    got = w.picture.canvas.get(n, 0, 0, 100, 100)
    assert w.picture.selection.box == (11, 10, 20, 20)
    assert (got[10:30, 11:31] == x[:20, :20]).all() and (got[10:30, 10, 3] == 0).all() and (got[30:50, 10:50] == noise(40, 40, 3)[20:, :]).all()
    key(w, Qt.Key_Down, SHIFT)
    assert w.picture.selection.box == (11, 20, 20, 20)
    assert (w.picture.canvas.get(n, 0, 0, 100, 100)[20:40, 11:31] == x[:20, :20]).all()


def test_the_pixels_of_a_soft_selection_move_by_their_share(make):
    w = make()
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 10, 10, 20, 20)
    w.select(Selection(10, 10, np.full((20, 20), 0.5, np.float32)), "Select")
    go(w, "Move", [(15, 15), (55, 15)])
    a = alpha(w, n).astype(int)
    assert abs(a[20, 60] - 128) <= 2  # half of it came along
    assert abs(a[20, 20] - 128) <= 2  # and half stayed
    assert a[20, 5] == 0 and a[20, 100] == 0


# ---------------------------------------------------------------- selecting: rectangle, ellipse

def test_alt_while_dragging_starts_the_rectangle_from_the_middle(make):
    w = make()
    hand(w, "Rectangle", (100, 75), (130, 95), drag=ALT, shape="Rectangle", how="New", feather=0)
    assert w.picture.selection.box == (70, 55, 60, 40)
    w.select(None, "x")
    hand(w, "Rectangle", (100, 75), (110, 80), drag=SHIFT | ALT)
    assert w.picture.selection.box == (90, 65, 20, 20)


def test_shift_while_dragging_keeps_the_rectangle_square_in_the_direction_dragged(make):
    w = make()
    hand(w, "Rectangle", (50, 50), (90, 70), drag=SHIFT, shape="Rectangle", how="New", feather=0)
    assert w.picture.selection.box == (50, 50, 40, 40)
    w.select(None, "x")
    hand(w, "Rectangle", (50, 50), (10, 20), drag=SHIFT)
    assert w.picture.selection.box == (10, 10, 40, 40)


def test_the_ellipse_is_soft_at_its_edge_unless_that_is_turned_off(make):
    w = make()
    go(w, "Rectangle", [(20, 20), (120, 120)], shape="Ellipse", smooth=True, feather=0, how="New")
    m = w.picture.selection.mask
    assert ((m > 0) & (m < 1)).any()
    w.select(None, "x")
    go(w, "Rectangle", [(20, 20), (120, 120)], smooth=False)
    assert set(np.unique(w.picture.selection.mask).tolist()) == {0.0, 1.0}


def test_a_feathered_rectangle_is_half_selected_at_its_edge(make):
    w = make()
    go(w, "Rectangle", [(50, 50), (100, 100)], shape="Rectangle", how="New", feather=8)
    s = w.picture.selection
    assert s.box[2] > 50 and s.box[3] > 50
    row = s.within(30, 75, 90, 1)[0]
    assert row[75 - 30] == pytest.approx(1) and row[0] < 0.1 and 0.3 < row[50 - 30] < 0.7 and 0.3 < row[99 - 30] < 0.7


def test_arrow_keys_nudge_the_selection_by_one_and_by_ten_with_shift(make):
    w = make()
    go(w, "Rectangle", [(50, 50), (80, 70)], shape="Rectangle", how="New", feather=0)
    for k, mods, want in ((Qt.Key_Right, NONE, (51, 50)), (Qt.Key_Down, NONE, (51, 51)), (Qt.Key_Left, SHIFT, (41, 51)), (Qt.Key_Up, SHIFT, (41, 41)),
                          (Qt.Key_Up, NONE, (41, 40))):
        assert key(w, k, mods)
        assert w.picture.selection.box[:2] == want
    w.select(None, "x")
    assert not key(w, Qt.Key_Right)


# ---------------------------------------------------------------- selecting: lasso

def corners(w, points):
    t = w.tools["Lasso"]
    w.use_tool(t)
    t.v["kind"] = "Corners"
    for p in points:
        click(w, "Lasso", p)
    return t


def test_the_lassos_backspace_takes_the_last_corner_back(make):
    w = make()
    t = corners(w, [(20, 20), (120, 20), (120, 120), (20, 120)])
    assert key(w, Qt.Key_Backspace)
    assert [(q.x(), q.y()) for q in t.points] == [(20, 20), (120, 20), (120, 120)]
    key(w, Qt.Key_Return)
    m = w.picture.selection
    assert abs(m.mask.sum() - 5000) < 80
    assert m.within(100, 30, 1, 1)[0, 0] > 0.9 and m.within(30, 100, 1, 1)[0, 0] < 0.1


def test_the_lassos_keys_do_nothing_with_no_corners(make):
    w = make()
    w.use_tool(w.tools["Lasso"])
    assert not key(w, Qt.Key_Backspace) and not key(w, Qt.Key_Escape) and not key(w, Qt.Key_Return)


def test_escape_puts_the_lassos_corners_away_and_selects_nothing(make):
    w = make()
    t = corners(w, [(20, 20), (120, 20), (120, 120)])
    assert key(w, Qt.Key_Escape)
    assert not t.points and w.picture.selection is None
    assert not key(w, Qt.Key_Return)
    assert w.picture.selection is None


def test_clicking_the_first_corner_closes_the_lasso(make):
    w = make()
    t = corners(w, [(20, 20), (120, 20), (120, 120)])
    click(w, "Lasso", (20, 20))
    assert not t.points and abs(w.picture.selection.mask.sum() - 5000) < 80


def test_double_click_closes_the_lasso_and_two_corners_are_no_selection(make):
    w = make()
    t = corners(w, [(20, 20), (120, 20), (120, 120)])
    t.double(w.view, QPointF(120, 120), NONE)
    assert not t.points and w.picture.selection is not None
    w.select(None, "x")
    n = steps(w)
    corners(w, [(20, 20), (120, 20)])
    key(w, Qt.Key_Return)
    assert w.picture.selection is None and steps(w) == n
    go(w, "Rectangle", [(10, 10), (50, 50)], shape="Rectangle", how="New", feather=0)
    n = steps(w)
    corners(w, [(20, 20), (120, 20)])
    key(w, Qt.Key_Return)
    assert w.picture.selection.box == (10, 10, 40, 40) and steps(w) == n  # two corners leave what is selected alone


def test_the_lasso_adds_with_shift_and_takes_away_with_alt(make):
    w = make()
    go(w, "Lasso", [(10, 10), (60, 10), (60, 60), (10, 60)], kind="Freehand", how="New", feather=0)
    first = w.picture.selection.mask.sum()
    go(w, "Lasso", [(100, 10), (150, 10), (150, 60), (100, 60)], SHIFT)
    assert w.picture.selection.mask.sum() > first * 1.8
    go(w, "Lasso", [(0, 0), (200, 0), (200, 30), (0, 30)], ALT)
    assert w.picture.selection.box[1] >= 29


def test_quick_selection_paints_a_brush_of_the_size_asked(make, monkeypatch):
    w = make(300, 200)
    seen = []
    real = filters.quick_select

    def spy(*a, **k):
        seen.append(float(a[1].sum()))
        return real(*a, **k)
    monkeypatch.setattr(filters, "quick_select", spy)
    go(w, "Quick selection", [(150, 100)], size=20)
    go(w, "Quick selection", [(150, 100)], size=40)
    assert abs(seen[0] - math.pi * 100) < 25 and abs(seen[1] - math.pi * 400) < 60


# ---------------------------------------------------------------- the pen

def lens(w, makes="Selection"):
    """Two smooth points whose curves bulge to a shape 100 across and 90 high."""
    t = w.tools["Pen"]
    w.use_tool(t)
    t.v["makes"] = makes
    for a, b in (((50, 100), (50, 40)), ((150, 100), (150, 160))):
        t.press(w.view, QPointF(*a), 1, NONE)
        t.drag(w.view, QPointF(*b), 1, NONE)
        t.release(w.view, QPointF(*b), NONE)
    return t


def test_dragging_a_pen_point_pulls_out_a_handle_and_the_other_goes_the_opposite_way(make):
    w = make()
    t = lens(w)
    a = t.points[0]
    assert (a[0].x(), a[0].y()) == (50, 100) and (a[2].x(), a[2].y()) == (50, 40) and (a[1].x(), a[1].y()) == (50, 160)
    b = t.points[1]
    assert (b[1].x(), b[1].y()) == (150, 40) and (b[2].x(), b[2].y()) == (150, 160)


def test_the_pens_curves_make_a_selection_with_the_area_they_enclose(make):
    w = make()
    t = lens(w)
    click(w, "Pen", (50, 100))
    assert t.closed
    key(w, Qt.Key_Return)
    s = w.picture.selection
    assert s.box == (50, 55, 100, 90) and abs(s.mask.sum() - 7200) < 120  # two arches of 3600 each
    assert s.within(100, 100, 1, 1)[0, 0] == 1 and s.within(60, 60, 1, 1)[0, 0] == 0 and not t.points


def test_the_pen_can_make_a_shape_of_one_colour_instead(make):
    w = make()
    w.set_colour([1, 0, 0])
    lens(w, "Shape")
    key(w, Qt.Key_Return)
    assert w.picture.selection is None and names(w)[0] == "Path" and "shape" in document.note_of(layer(w))
    x = flat(w)
    assert tuple(x[100, 100]) == (255, 0, 0, 255) and tuple(x[60, 60]) == (255, 255, 255, 255)
    assert abs((alpha(w) > 127).sum() - 7200) < 150
    w.change_drawn("shape", {"fill": [0.0, 0.0, 1.0]})  # it stays a shape
    assert tuple(flat(w)[100, 100]) == (0, 0, 255, 255)


def test_the_pens_backspace_opens_a_closed_path_and_then_takes_points_back(make):
    w = make()
    t = w.tools["Pen"]
    w.use_tool(t)
    for p in ((20, 20), (120, 20), (120, 120)):
        click(w, "Pen", p)
    click(w, "Pen", (20, 20))
    assert t.closed and len(t.points) == 3
    key(w, Qt.Key_Backspace)
    assert not t.closed and len(t.points) == 3
    key(w, Qt.Key_Backspace)
    assert [(q[0].x(), q[0].y()) for q in t.points] == [(20, 20), (120, 20)]
    key(w, Qt.Key_Delete)
    assert len(t.points) == 1


def test_the_pens_escape_leaves_the_path_and_enter_with_one_point_does_nothing(make):
    w = make()
    t = w.tools["Pen"]
    w.use_tool(t)
    assert not key(w, Qt.Key_Escape)
    click(w, "Pen", (20, 20))
    key(w, Qt.Key_Return)
    assert len(t.points) == 1 and w.picture.selection is None
    click(w, "Pen", (80, 20))
    key(w, Qt.Key_Escape)
    assert not t.points and not t.closed


def test_a_pen_point_is_moved_by_dragging_it_and_alt_makes_it_a_corner(make):
    w = make()
    t = lens(w)
    t.press(w.view, QPointF(150, 100), 1, NONE)
    t.drag(w.view, QPointF(170, 110), 1, NONE)
    t.release(w.view, QPointF(170, 110), NONE)
    b = t.points[1]
    assert [(q.x(), q.y()) for q in b] == [(170, 110), (170, 50), (170, 170)]  # its handles went along
    t.press(w.view, QPointF(170, 110), 1, ALT)
    t.release(w.view, QPointF(170, 110), ALT)
    assert b[1] == b[0] == b[2]


def test_dragging_a_handle_with_alt_moves_only_that_one(make):
    w = make()
    t = lens(w)
    a = t.points[0]
    t.press(w.view, QPointF(50, 40), 1, ALT)
    t.drag(w.view, QPointF(80, 30), 1, ALT)
    t.release(w.view, QPointF(80, 30), ALT)
    assert (a[2].x(), a[2].y()) == (80, 30) and (a[1].x(), a[1].y()) == (50, 160)


# ---------------------------------------------------------------- brushes, clone, heal, dodge

def test_the_square_brackets_and_number_keys_stay_within_their_limits(make):
    w = make()
    w.use_tool(w.tools["Brush"])
    w.set_option("size", 4999)
    key(w, Qt.Key_BracketRight, text="]")
    key(w, Qt.Key_BracketRight, text="]")
    assert w.view.tool.v["size"] == 5000
    w.set_option("size", 2)
    key(w, Qt.Key_BracketLeft, text="[")
    key(w, Qt.Key_BracketLeft, text="[")
    assert w.view.tool.v["size"] == 1
    w.set_option("size", 1000)
    key(w, Qt.Key_BracketLeft, text="[")
    assert w.view.tool.v["size"] == 900
    key(w, Qt.Key_3, CTRL, "3")
    assert w.view.tool.v["opacity"] == 100


def test_a_steady_hand_lags_behind_the_pointer_until_it_is_let_go(make):
    w = make()
    t = w.tools["Brush"]
    w.use_tool(t)
    t.v.update(size=10, hardness=100, steady=50)
    t.press(w.view, QPointF(20, 50), 1, NONE)
    t.drag(w.view, QPointF(180, 50), 1, NONE)
    x = flat(w)[50, :, 0]
    assert x[60] == 0 and x[150] == 255  # half way there
    t.release(w.view, QPointF(180, 50), NONE)
    assert flat(w)[50, 175, 0] == 0


def alt_click(w, tool, at):
    w.use_tool(w.tools[tool])
    w.tools[tool].press(w.view, QPointF(*at), 1, ALT)


def test_clone_keeps_its_distance_from_stroke_to_stroke(make):
    w = make()
    x = noise(150, 200, 8)
    w.picture.canvas.put(w.layer, 0, 0, x)
    alt_click(w, "Clone", (30, 30))
    go(w, "Clone", [(130, 80)], size=20, hardness=100, follow=True)
    assert (flat(w)[76:84, 126:134] == x[26:34, 26:34]).all()
    go(w, "Clone", [(160, 110)])  # the same distance: it takes from 100 left and 50 above
    assert (flat(w)[106:114, 156:164] == x[56:64, 56:64]).all()


def test_clone_can_start_every_stroke_from_the_same_place(make):
    w = make()
    x = noise(150, 200, 8)
    w.picture.canvas.put(w.layer, 0, 0, x)
    alt_click(w, "Clone", (30, 30))
    go(w, "Clone", [(130, 80)], size=20, hardness=100, follow=False)
    assert (flat(w)[76:84, 126:134] == x[26:34, 26:34]).all()
    go(w, "Clone", [(160, 110)])  # again from the first place
    assert (flat(w)[106:114, 156:164] == x[26:34, 26:34]).all()


def test_clone_says_why_it_cant_take_from_a_layer_without_pixels_or_a_mask(make):
    w = make()
    w.add_adjustment("invert")
    alt_click(w, "Clone", (30, 30))
    assert "pixels" in w.status.text() and w.tools["Clone"].source is None


def test_heal_from_a_place_chosen_with_alt_takes_that_texture(make):
    w = make()
    yy, xx = np.mgrid[:150, :200]
    clean = np.zeros((150, 200, 4), np.uint8)
    clean[..., :3] = (100 + xx * 0.3 + ((xx + yy) % 4) * 3)[..., None]
    clean[..., 3] = 255
    hurt = clean.copy()
    hurt[(xx - 100) ** 2 + (yy - 75) ** 2 < 36, :3] = 10
    blob = (xx - 140) ** 2 + (yy - 75) ** 2 < 10  # something there to be taken: it must come, not the clean ground below
    hurt[blob, :3] = 220
    w.picture.canvas.put(w.layer, 0, 0, hurt)
    alt_click(w, "Heal", (140, 75))
    assert w.tools["Heal"].v["auto"] is False
    n = steps(w)
    go(w, "Heal", [(100, 75)], size=20, hardness=100)
    got = flat(w).astype(int)
    assert got[75, 100, 0] - clean[75, 100, 0] > 50  # the blob's brightness came across
    assert abs(got[75, 120, 0] - int(clean[75, 120, 0])) <= 2 and steps(w) == n + 1


def test_dodge_and_burn_on_a_mask_lightens_and_darkens_it(make):
    w = make()
    w.add_mask("none")  # hides everything
    assert flat(w)[75, 100, 3] == 0
    go(w, "Dodge and burn", [(100, 75)], size=40, hardness=100, does="Lighter")
    assert 20 <= flat(w)[75, 100, 3] <= 60
    w.undo()
    go(w, "Dodge and burn", [(100, 75)], ALT, size=40, hardness=100, does="Lighter")  # Alt: the other way
    assert flat(w)[75, 100, 3] == 0
    w.drop_mask()
    w.add_mask("all")
    go(w, "Dodge and burn", [(100, 75)], size=40, hardness=100, does="Darker")
    assert 195 <= flat(w)[75, 100, 3] <= 235


# ---------------------------------------------------------------- fill and gradients

def test_fill_leaves_the_selection_as_it_was_and_fills_by_its_opacity(make):
    w = make()
    w.set_colour([1, 0, 0])
    go(w, "Fill", [(60, 60)], tolerance=20, opacity=50)
    assert w.picture.selection is None
    assert np.abs(flat(w)[60, 60, :3].astype(int) - (255, 128, 128)).max() <= 1
    w.undo()
    go(w, "Rectangle", [(10, 20), (60, 50)], shape="Rectangle", how="New", feather=0)
    go(w, "Fill", [(20, 30)], tolerance=20, opacity=100)
    assert w.picture.selection.box == (10, 20, 50, 30)
    x = flat(w)
    assert (x[20:50, 10:60] == (255, 0, 0, 255)).all() and (x[:20] == 255).all() and (x[:, 60:] == 255).all()


def test_gradient_reflected_runs_the_same_both_ways_from_its_start(make):
    w = make()
    go(w, "Gradient", [(100, 75), (150, 75)], shape="Reflected", to="Back colour")
    x = flat(w)[75, :, 0].astype(int)
    assert x[100] <= 6 and abs(x[75] - 128) <= 6 and abs(x[125] - 128) <= 6 and x[50] >= 252 and x[10] >= 252 and x[190] >= 252


def test_gradient_angle_goes_round_the_start(make):
    w = make()
    go(w, "Gradient", [(100, 75), (150, 75)], shape="Angle", to="Back colour")
    x = flat(w)[..., 0].astype(int)
    for (px, py), want in (((160, 75), 0), ((100, 125), 63), ((50, 75), 127), ((100, 25), 192)):  # right, below, left, above: 0, a quarter, a half, 3 quarters
        assert abs(x[py, px] - want) <= 5, (px, py, x[py, px])


def test_gradient_diamond_has_the_same_value_all_round_a_square(make):
    w = make()
    go(w, "Gradient", [(100, 75), (150, 125)], shape="Diamond", to="Back colour")
    x = flat(w)[..., 0].astype(int)
    assert x[75, 100] <= 6
    for px, py in ((125, 75), (125, 50), (100, 100), (75, 100), (100, 50), (75, 75)):  # a quarter of a diagonal off the centre, on the sides of its square
        assert abs(x[py, px] - 128) <= 7, (px, py, x[py, px])
    assert x[0, 0] >= 250


def test_gradient_turned_round_and_to_the_back_colour_runs_the_other_way(make):
    w = make()
    go(w, "Gradient", [(50, 75), (150, 75)], shape="Linear", to="Back colour", swap=True)
    x = flat(w)[75, :, 0].astype(int)
    assert x[10] >= 253 and x[190] <= 2 and abs(x[100] - 128) <= 4


def test_shift_snaps_a_gradient_to_steps_of_45_degrees(make):
    w = make()
    go(w, "Gradient", [(100, 75), (150, 105)], SHIFT, shape="Linear", to="Back colour")  # 31 degrees: a diagonal
    x = flat(w)[..., 0].astype(int)
    assert abs(x[75, 120] - x[95, 100]) <= 2 and abs(x[75, 120] - x[75, 100]) > 20
    w.undo()
    go(w, "Gradient", [(100, 75), (150, 85)], SHIFT, shape="Linear")  # 11 degrees: flat along
    x = flat(w)[..., 0].astype(int)
    assert abs(x[75, 120] - x[135, 120]) <= 2


# ---------------------------------------------------------------- crop

def test_crop_handles_pull_every_side_and_corner_and_the_inside_moves_the_box(make):
    w = make(200, 150)
    for press, to, want in (((65, 30), (65, 10), (20, 10, 90, 80)), ((65, 90), (65, 120), (20, 30, 90, 90)), ((20, 60), (0, 60), (0, 30, 110, 60)),
                            ((110, 60), (150, 60), (20, 30, 130, 60)), ((20, 30), (10, 10), (10, 10, 100, 80)), ((110, 30), (130, 40), (20, 40, 110, 50)),
                            ((110, 90), (100, 100), (20, 30, 80, 70)), ((20, 90), (30, 100), (30, 30, 80, 70)), ((60, 50), (70, 70), (30, 50, 90, 60)),
                            ((110, 60), (5, 60), (5, 30, 15, 60))):
        t = go(w, "Crop", [(20, 30), (110, 90)], ratio="Any")
        assert rect(t.box) == (20, 30, 90, 60)
        t.press(w.view, QPointF(*press), 1, NONE)
        t.drag(w.view, QPointF(*to), 1, NONE)
        t.release(w.view, QPointF(*to), NONE)
        assert rect(t.box) == want, (press, to)
        key(w, Qt.Key_Escape)


def test_crop_by_the_handles_and_enter_cuts_what_the_box_holds(make):
    w = make(200, 150)
    x = noise(150, 200)
    w.picture.canvas.put(w.layer, 0, 0, x)
    t = go(w, "Crop", [(20, 30), (110, 90)], ratio="Any")
    for press, to in (((65, 30), (65, 40)), ((110, 60), (100, 60))):
        t.press(w.view, QPointF(*press), 1, NONE)
        t.drag(w.view, QPointF(*to), 1, NONE)
        t.release(w.view, QPointF(*to), NONE)
    key(w, Qt.Key_Return)
    assert w.picture.size == (80, 50) and (flat(w) == x[40:90, 20:100]).all()


def test_crop_keeps_to_a_ratio_chosen(make):
    w = make(200, 150)
    for ratio, drag, want in (("1 : 1", (80, 40), (20, 30, 60, 60)), ("3 : 2", (80, 40), (20, 30, 60, 40)), ("2 : 3", (80, 40), (20, 30, 60, 90)),
                              ("As it is", (108, 50), (20, 30, 88, 66)), ("Any", (80, 40), (20, 30, 60, 10))):
        t = go(w, "Crop", [(20, 30), drag], ratio=ratio)
        assert rect(t.box) == want, ratio
        key(w, Qt.Key_Escape)


def test_a_crop_ratio_holds_when_a_side_or_a_corner_is_pulled(make):
    w = make(200, 150)
    t = go(w, "Crop", [(20, 30), (110, 90)], ratio="Any")
    t.v["ratio"] = "3 : 2"
    t.press(w.view, QPointF(110, 60), 1, NONE)  # a side: it grows both ways
    t.drag(w.view, QPointF(140, 60), 1, NONE)
    t.release(w.view, QPointF(140, 60), NONE)
    assert rect(t.box) == (20, 20, 120, 80)
    key(w, Qt.Key_Escape)
    t = go(w, "Crop", [(20, 30), (110, 90)], ratio="Any")
    t.v["ratio"] = "1 : 1"
    t.press(w.view, QPointF(110, 90), 1, NONE)  # a corner pulled further down than across
    t.drag(w.view, QPointF(115, 150), 1, NONE)
    t.release(w.view, QPointF(115, 150), NONE)
    assert rect(t.box) == (20, 30, 120, 120)


def test_shift_makes_a_crop_square_and_a_click_without_a_drag_leaves_no_box(make):
    w = make(200, 150)
    t = go(w, "Crop", [(20, 30), (110, 50)], SHIFT, ratio="Any")
    assert rect(t.box) == (20, 30, 90, 90)
    key(w, Qt.Key_Escape)
    t = go(w, "Crop", [(40, 40)], ratio="Any")
    assert t.box is None and not key(w, Qt.Key_Return)


def test_a_crop_may_reach_past_the_edges_and_the_new_parts_are_clear(make):
    w = make(200, 150)
    x = noise(150, 200)
    w.picture.canvas.put(w.layer, 0, 0, x)
    go(w, "Crop", [(-20, -10), (230, 170)], ratio="Any")
    key(w, Qt.Key_Return)
    assert w.picture.size == (250, 180)
    got = flat(w)
    assert (got[10:160, 20:220] == x).all() and (got[:10, :, 3] == 0).all() and (got[:, :20, 3] == 0).all()
    assert (got[160:, :, 3] == 0).all() and (got[:, 220:, 3] == 0).all()
    w.undo()
    assert w.picture.size == (200, 150) and (flat(w) == x).all()


def test_double_click_cuts_the_crop(make):
    w = make(200, 150)
    t = go(w, "Crop", [(20, 30), (110, 90)], ratio="Any")
    t.double(w.view, QPointF(50, 50), NONE)
    assert w.picture.size == (90, 60) and t.box is None


# ---------------------------------------------------------------- shapes

def test_shift_makes_a_shape_regular_in_the_direction_dragged(make):
    w = make(300, 200)
    go(w, "Shape", [(50, 50), (150, 80)], SHIFT, kind="Rectangle", filled=True, line=0)
    assert where(w) == (50, 50, 150, 150)
    w.undo()
    go(w, "Shape", [(150, 50), (100, 70)], SHIFT)
    assert where(w) == (100, 50, 150, 100)


def test_a_line_is_two_pixels_wide_and_shift_keeps_it_to_a_diagonal_or_straight(make):
    w = make(300, 200)
    go(w, "Shape", [(50, 50), (150, 60)], SHIFT, kind="Line", line=0)
    a = alpha(w)
    assert (a[49:51, 60:140] == 255).all() and a[48, 60:140].max() == 0 and a[51, 60:140].max() == 0
    w.undo()
    go(w, "Shape", [(50, 50), (150, 120)], SHIFT)
    a = alpha(w) > 0
    assert a[50 + 60, 50 + 60] and not a[50 + 60, 50 + 20]


def test_rounded_rectangles_polygons_and_stars_have_their_shapes(make):
    w = make(300, 200)
    w.set_colour([0, 0, 0])
    go(w, "Shape", [(50, 50), (150, 100)], kind="Rounded", round=20, filled=True, line=0)
    a = alpha(w)
    assert a[51, 51] == 0 and a[75, 51] == 255 and a[51, 75] == 255 and a[75, 100] == 255
    w.undo()
    go(w, "Shape", [(50, 50), (150, 70)], kind="Rounded", round=20, filled=True, line=0)  # too round for its height: it is a pill, its ends half circles
    assert abs(float((alpha(w) / 255.0).sum()) - (math.pi * 100 + 80 * 20)) < 8
    w.undo()
    go(w, "Shape", [(50, 50), (150, 150)], kind="Polygon", sides=3)
    a = alpha(w)
    assert a[60, 100] == 255 and a[120, 100] == 255 and a[140, 100] == 0 and a[120, 55] == 0  # the point is up and the base at 125
    w.undo()
    go(w, "Shape", [(50, 50), (150, 150)], kind="Star", sides=5)
    a = alpha(w)
    assert a[58, 100] == 255 and a[67, 123] == 0 and a[86, 142] > 100 and a[100, 100] == 255


def test_an_outline_has_sharp_corners_on_a_rectangle(make):
    w = make(300, 200)
    w.set_colour([1, 0, 0])
    w.set_colour([0, 0, 1], True)
    go(w, "Shape", [(50, 50), (150, 100)], kind="Rectangle", filled=True, line=10)
    x = flat(w)
    assert tuple(x[45, 45]) == (0, 0, 255, 255) and tuple(x[104, 154]) == (0, 0, 255, 255)  # the corners are filled up to the edge
    assert tuple(x[75, 52]) == (0, 0, 255, 255) and tuple(x[75, 60]) == (255, 0, 0, 255) and tuple(x[75, 44]) == (255, 255, 255, 255)


# ---------------------------------------------------------------- text

def make_text(w, at, **settings):
    go(w, "Text", [at])
    w.change_drawn("text", {"text": "Hello", "size": 60.0, **settings})
    return w.layer


def test_a_click_on_text_finds_it_and_a_click_beside_it_makes_another(make):
    w = make(600, 300)
    t = make_text(w, (40, 150))
    left, top, right, bottom = where(w, t)
    w.new_layer()
    assert w.layer != t
    n = len(names(w))
    go(w, "Text", [((left + right) // 2, (top + bottom) // 2)])
    assert w.layer == t and len(names(w)) == n
    go(w, "Text", [((left + right) // 2, bottom + 40)])  # below it
    assert w.layer != t and len(names(w)) == n + 1
    go(w, "Text", [(left - 30, (top + bottom) // 2)])  # left of it
    assert len(names(w)) == n + 2


def test_a_click_on_the_top_and_the_bottom_rows_of_the_text_finds_it(make):
    w = make(600, 300)
    t = make_text(w, (40, 150))
    left, top, _, bottom = where(w, t)
    w.new_layer()
    n = len(names(w))
    for y in (top + 1, bottom - 2):
        go(w, "Text", [(left + 4, y)])
        assert w.layer == t and len(names(w)) == n
        w.new_layer()
        n += 1


def test_text_is_aligned_by_its_settings(make):
    w = make(800, 300)
    t = make_text(w, (400, 150), text="MMMM", align="left")
    left, _, right, _ = where(w, t)
    assert abs(left - 400) <= 10 and right - left > 120
    w.change_drawn("text", {"align": "middle"})
    left, _, right, _ = where(w, t)
    assert abs((left + right) / 2 - 400) <= 10
    w.change_drawn("text", {"align": "right"})
    left, _, right, _ = where(w, t)
    assert abs(right - 400) <= 10


def test_text_lines_are_spaced_by_the_setting_and_long_lines_are_wrapped(make):
    w = make(800, 400)
    t = make_text(w, (50, 100), text="I\nI", size=40.0, lines=1.0)
    one = where(w, t)
    w.change_drawn("text", {"lines": 2.0})
    two = where(w, t)
    assert (two[3] - two[1]) - (one[3] - one[1]) > 30
    w.change_drawn("text", {"text": "HI HI HI HI HI HI", "lines": 1.0, "width": 0.0})
    row = where(w, t)
    w.change_drawn("text", {"width": 120.0})
    wrapped = where(w, t)
    assert wrapped[3] - wrapped[1] > 2 * (row[3] - row[1]) and wrapped[2] - wrapped[0] < row[2] - row[0]


def test_a_new_text_is_sized_by_the_height_of_the_picture(make):
    w = make(200, 300)
    go(w, "Text", [(20, 100)])
    assert document.note_of(layer(w))["text"]["size"] == 20.0
    v = make(600, 150)
    go(v, "Text", [(20, 100)])
    assert document.note_of(layer(v))["text"]["size"] == 12.0


# ---------------------------------------------------------------- transform

def two_halves(w):
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 50, 50, 20, 20)
    w.picture.canvas.flood(n, (0, 0, 1), 70, 50, 20, 20)
    return n


def pull(w, press, to, mods=NONE):
    t = w.view.tool
    t.press(w.view, QPointF(*press), 1, mods)
    t.drag(w.view, QPointF(*to), 1, mods)
    t.release(w.view, QPointF(*to), mods)
    return t


def test_dragging_outside_a_transform_turns_it_clockwise(make):
    w = make(200, 150)
    two_halves(w)
    w.transform()
    t = pull(w, (130, 60), (70, 120))  # from the right of the middle to below it: a quarter turn
    c = t.corners
    assert abs(math.degrees(math.atan2(c[1].y() - c[0].y(), c[1].x() - c[0].x())) - 90) < 0.01
    key(w, Qt.Key_Return)
    x = flat(w)
    assert tuple(x[50, 70]) == (255, 0, 0, 255) and tuple(x[70, 70]) == (0, 0, 255, 255)  # the red half is on top now
    assert tuple(x[60, 55]) == (255, 255, 255, 255) and tuple(x[100, 70]) == (255, 255, 255, 255)
    assert where(w, level=127) == (60, 40, 80, 80)


def test_shift_turns_a_transform_in_steps_of_15_degrees(make):
    w = make(200, 150)
    two_halves(w)
    w.transform()
    middle = QPointF(70, 60)
    to = middle + QPointF(60 * math.cos(math.radians(20)), 60 * math.sin(math.radians(20)))
    t = pull(w, (130, 60), (to.x(), to.y()), SHIFT)
    c = t.corners
    assert abs(math.degrees(math.atan2(c[1].y() - c[0].y(), c[1].x() - c[0].x())) - 15) < 0.01
    t.press(w.view, QPointF(130, 60), 1, NONE)  # and freely without it: 20 more
    t.drag(w.view, to, 1, NONE)
    t.release(w.view, to, NONE)
    c = t.corners
    assert abs(math.degrees(math.atan2(c[1].y() - c[0].y(), c[1].x() - c[0].x())) - 35) < 0.01


def test_escape_puts_a_transformed_layer_back_as_it_was(make):
    w = make(200, 150)
    n = w.new_layer()
    x = noise(20, 40, 6)
    w.picture.canvas.put(n, 50, 50, x)
    before, now = flat(w), steps(w)
    w.transform()
    pull(w, (90, 70), (130, 90))
    pull(w, (190, 70), (90, 170))
    key(w, Qt.Key_Escape)
    assert (flat(w) == before).all() and steps(w) == now and w.view.tool is not w.tools["Transform"]
    assert (w.picture.canvas.get(n, 50, 50, 40, 20) == x).all()


@pytest.mark.parametrize("press,to,want", [((70, 50), (70, 30), (50, 30, 90, 70)), ((70, 70), (70, 90), (50, 50, 90, 90)),
                                          ((90, 60), (120, 60), (50, 50, 120, 70)), ((50, 60), (30, 60), (30, 50, 90, 70)),
                                          ((70, 60), (100, 70), (80, 60, 120, 80))])
def test_a_transforms_sides_move_one_edge_and_its_inside_moves_it_all(make, press, to, want):
    w = make(200, 150)
    two_halves(w)
    w.transform()
    pull(w, press, to)
    key(w, Qt.Key_Return)
    assert where(w, level=127) == want


def test_a_transforms_corner_keeps_its_shape_unless_shift_is_held(make):
    w = make(200, 150)
    two_halves(w)
    w.transform()
    pull(w, (90, 70), (130, 80), SHIFT)
    key(w, Qt.Key_Return)
    assert where(w, level=127) == (50, 50, 130, 80)
    w.undo()
    w.transform()
    pull(w, (90, 70), (130, 80))
    key(w, Qt.Key_Return)
    assert where(w, level=127) == (50, 50, 130, 90)


def test_a_moved_text_is_drawn_again_where_it_was_moved_to(make):
    w = make(600, 300)
    t = make_text(w, (40, 150))
    start = where(w, t, 127)
    w.transform()
    c = w.view.tool.corners
    mid = (c[0] + c[2]) / 2
    pull(w, (mid.x(), mid.y()), (mid.x() + 80, mid.y() + 30))
    key(w, Qt.Key_Return)
    moved = where(w, t, 127)
    assert all(abs(m - (s + d)) <= 2 for m, s, d in zip(moved, start, (80, 30, 80, 30))), (start, moved)
    w.change_drawn("text", {"colour": [1.0, 0.0, 0.0]})
    again = where(w, t, 127)
    assert all(abs(a - b) <= 1 for a, b in zip(moved, again)), (moved, again)


# ---------------------------------------------------------------- styles to the pixel

def styled(w, kind, **settings):
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 100, 60, 40, 40)
    w.add_style(kind)
    w.change_style(kind, settings)
    return n


def px(w, x, y):
    return tuple(int(v) for v in flat(w)[y, x])


RED, WHITE, BLACK = (255, 0, 0, 255), (255, 255, 255, 255), (0, 0, 0, 255)


@pytest.mark.parametrize("angle,black,white", [
    (90.0, [(120, 110), (100, 110), (139, 110), (120, 119)], [(99, 110), (140, 110), (120, 120), (120, 130)]),
    (0.0, [(85, 80), (80, 80), (99, 60), (99, 99)], [(79, 80), (80, 100), (140, 80), (85, 59)]),
    (180.0, [(150, 80), (159, 80), (140, 60), (140, 99)], [(160, 80), (161, 80), (145, 100), (145, 59)]),
    (270.0, [(120, 50), (120, 40), (101, 59), (139, 59)], [(120, 39), (99, 50), (140, 50), (120, 30)])])
def test_a_shadow_falls_exactly_where_the_light_says(make, angle, black, white):
    w = make(300, 200)
    styled(w, "shadow", angle=angle, distance=20.0, size=0.0, opacity=100.0)
    for at in black:
        assert px(w, *at) == BLACK, (angle, at)
    for at in white:
        assert px(w, *at) == WHITE, (angle, at)
    assert px(w, 120, 80) == RED  # the layer is over its shadow


def test_a_soft_shadow_is_fainter_than_its_layer_and_follows_its_distance(make):
    w = make(300, 200)
    styled(w, "shadow", angle=90.0, distance=20.0, size=10.0, opacity=50.0)
    below = px(w, 120, 110)
    assert 100 <= below[0] <= 135 and below[0] == below[1] == below[2]  # about half black
    assert px(w, 120, 145) == WHITE and px(w, 120, 60) == RED
    edge = px(w, 120, 120)
    assert 130 < edge[0] < 255


@pytest.mark.parametrize("where_,black,white", [
    ("outside", [(99, 80), (97, 80), (141, 80), (120, 58), (120, 101), (120, 103)], [(92, 80), (120, 51), (150, 80), (120, 108)]),
    ("inside", [(101, 80), (102, 80), (138, 80), (120, 61), (120, 98)], [(99, 80), (120, 105)]),
    ("centred", [(98, 80), (99, 80), (100, 80), (101, 80), (120, 98), (120, 99), (120, 100), (120, 101)], [(96, 80), (97, 80), (120, 104)])])
def test_an_outline_is_as_wide_as_asked_and_sits_outside_inside_or_both(make, where_, black, white):
    w = make(300, 200)
    styled(w, "outline", size=4.0, opacity=100.0, where=where_)
    for at in black:
        assert px(w, *at) == BLACK, (where_, at, px(w, *at))
    for at in white:
        assert px(w, *at) in (WHITE, RED), (where_, at)
    assert px(w, 120, 80) == RED
    row = [px(w, x, 80) for x in range(90, 111)]
    dark = [i + 90 for i, c in enumerate(row) if c == BLACK]
    assert len(dark) == 4, dark


def test_a_glow_reaches_as_far_as_its_size_less_its_spread_and_no_further(make):
    w = make(300, 200)
    styled(w, "glow", size=10.0, spread=50.0, opacity=100.0, colour=[0.0, 0.0, 1.0])
    near = px(w, 96, 80)
    assert near[2] == 255 and near[0] < 120  # strongly blue
    assert px(w, 80, 80) == WHITE and px(w, 120, 40) == WHITE  # 20 from the edge: none


def test_changing_one_style_setting_with_another_unchanged_still_counts(make):
    w = make(300, 200)
    styled(w, "shadow")
    n = steps(w)
    w.change_style("shadow", {"opacity": 50.0, "distance": 30.0})  # the opacity is what it was
    assert document.note_of(layer(w))["style"]["shadow"]["distance"] == 30.0 and steps(w) == n + 1
    w.change_style("shadow", {"distance": 30.0})
    assert steps(w) == n + 1
    w.change_style("shadow", {"distance": 31.0})
    w.change_style("shadow", {"distance": 32.0})  # typing in one box is one step
    assert steps(w) == n + 1 and document.note_of(layer(w))["style"]["shadow"]["distance"] == 32.0
    w.undo()
    assert "style" not in document.note_of(layer(w)) or document.note_of(layer(w))["style"]["shadow"]["distance"] == 10.0


# ---------------------------------------------------------------- panels

def sliders(w):
    return {k: s for k, s in w.settings.parts.items() if isinstance(s, W.panels.Slide)}


def choose_part(w, i):
    """Picks the i-th part in the form's chooser; the form is made anew, so the chooser is looked up again."""
    chooser = w.settings.parts["part"]
    chooser.setCurrentIndex(i)
    chooser.activated.emit(i)  # what a click on the item does
    QApplication.instance().processEvents()
    c = w.settings.parts["part"]
    assert c.currentIndex() == i and w.settings.part == c.currentData()
    return c


@pytest.mark.parametrize("kind", ["balance", "selective", "mixer"])
def test_each_part_of_a_form_shows_its_own_sliders_and_sets_them(make, kind):
    w = make(paper=(0.5, 0.4, 0.3))
    w.add_adjustment(kind)
    w._refresh()
    fields = adjust.KINDS[kind].fields
    parts = ["midtones", "shadows", "highlights"] if kind == "balance" else list(dict.fromkeys(f.name.split("_")[0] for f in fields))
    chooser = w.settings.parts["part"]
    assert isinstance(chooser, QComboBox) and [chooser.itemData(i) for i in range(chooser.count())] == parts
    for i, part in enumerate(parts):
        choose_part(w, i)
        got = sliders(w)
        assert sorted(got) == sorted(f.name for f in fields if f.name.startswith(part + "_")), part
        name = next(iter(got))
        s = got[name]
        s.box.setValue(s.high if s.high != s.start else s.low)
        assert note(w)[name] == pytest.approx(s.high if s.high != s.start else s.low), (part, name)
        assert w.settings.parts["part"].currentData() == part  # the form keeps showing the part
        assert sliders(w)[name].value() == pytest.approx(note(w)[name])
    for i, part in enumerate(parts):  # going back shows what was set there
        choose_part(w, i)
        assert any(abs(s.value() - s.start) > 0 for s in sliders(w).values()), part


def note(w):
    return document.note_of(layer(w))["adjust"][1]


def test_the_hue_forms_colour_chooser_sets_that_colours_range(make):
    w = make(paper=(0.5, 0.4, 0.3))
    w.add_adjustment("hue")
    w._refresh()
    chooser = w.settings.parts["part"]
    assert [chooser.itemData(i) for i in range(chooser.count())] == ["all", *adjust.COLOURS]
    choose_part(w, 1)
    sliders(w)["hue"].box.setValue(30)
    choose_part(w, 5)
    sliders(w)["saturation"].box.setValue(-40)
    got = note(w)
    assert got["ranges"]["reds"]["hue"] == 30 and got["ranges"]["blues"]["saturation"] == -40 and got["ranges"]["blues"]["hue"] == 0
    assert set(got["ranges"]) == {"reds", "blues"} and got.get("hue", 0) == 0 and got.get("saturation", 0) == 0
    choose_part(w, 1)
    assert sliders(w)["hue"].value() == 30 and sliders(w)["saturation"].value() == 0
    choose_part(w, 0)
    assert sliders(w)["hue"].value() == 0 and "colourise" in w.settings.parts


def test_the_levels_forms_channel_chooser_sets_that_channels_levels(make):
    w = make(paper=(0.5, 0.4, 0.3))
    w.add_adjustment("levels")
    w._refresh()
    chooser = w.settings.parts["part"]
    assert [chooser.itemData(i) for i in range(chooser.count())] == ["rgb", "r", "g", "b"]
    choose_part(w, 1)
    sliders(w)["in_black"].box.setValue(40)
    choose_part(w, 3)
    sliders(w)["gamma"].box.setValue(2.0)
    got = note(w)
    assert got["r"]["in_black"] == 40 and got["b"]["gamma"] == 2.0 and got["b"]["in_black"] == 0 and got.get("in_black", 0) == 0 and got.get("gamma", 1.0) == 1.0
    choose_part(w, 1)
    assert sliders(w)["in_black"].value() == 40
    choose_part(w, 0)
    assert sliders(w)["in_black"].value() == 0 and "g" not in got


def click_curve(curve, point):
    QTest.mouseClick(curve, Qt.LeftButton, NONE, curve._at(point).toPoint())


def test_the_curve_editor_moves_a_point_by_its_arrow_keys_and_takes_it_away_with_delete(make):
    w = make(paper=(0.5, 0.4, 0.3))
    w.add_adjustment("curves")
    w._refresh()
    curve = w.settings.parts["curve"]
    assert curve.points == [[0.0, 0.0], [1.0, 1.0]]
    click_curve(curve, [0.5, 0.5])
    assert len(curve.points) == 3 and abs(curve.points[1][0] - 0.5) < 0.01
    x0, y0 = curve.points[1]
    for k in (Qt.Key_Up,) * 5:
        QTest.keyClick(curve, k)
    assert curve.points[1] == pytest.approx([x0, y0 + 5 / 255])
    for k in (Qt.Key_Right,) * 3 + (Qt.Key_Down,) * 8 + (Qt.Key_Left,):
        QTest.keyClick(curve, k)
    assert curve.points[1] == pytest.approx([x0 + 2 / 255, y0 - 3 / 255])
    assert note(w)["points"]["rgb"][1] == pytest.approx(curve.points[1])  # the picture follows
    QTest.keyClick(curve, Qt.Key_Delete)
    assert len(curve.points) == 2 and len(note(w)["points"]["rgb"]) == 2
    click_curve(curve, [1.0, 1.0])  # an end point: with two there is nothing to take away
    QTest.keyClick(curve, Qt.Key_Delete)
    assert len(curve.points) == 2
    QTest.keyClick(curve, Qt.Key_Left, NONE)
    assert curve.points[1][0] < 1 and curve.points[1][0] == pytest.approx(1 - 1 / 255)
    for _ in range(300):
        QTest.keyClick(curve, Qt.Key_Left)
    assert curve.points[1][0] == pytest.approx(0.004)  # it stops short of the point before it
    for _ in range(300):
        QTest.keyClick(curve, Qt.Key_Down)
    assert curve.points[1][1] == 0.0


def test_the_curves_channel_chooser_gives_each_channel_its_own_curve(make):
    w = make(paper=(0.5, 0.4, 0.3))
    w.add_adjustment("curves")
    w._refresh()
    chooser = w.settings.parts["part"]
    assert [chooser.itemData(i) for i in range(chooser.count())] == ["rgb", "r", "g", "b"]
    choose_part(w, 1)
    curve = w.settings.parts["curve"]
    click_curve(curve, [0.5, 0.5])
    QTest.keyClick(curve, Qt.Key_Up)
    assert len(note(w)["points"]["r"]) == 3 and note(w)["points"]["rgb"] == [[0.0, 0.0], [1.0, 1.0]]
    choose_part(w, 0)
    assert len(w.settings.parts["curve"].points) == 2
    choose_part(w, 1)
    assert len(w.settings.parts["curve"].points) == 3
    w.settings.grab()


# ---------------------------------------------------------------- the view

def test_zoom_keeps_the_point_under_the_pointer_where_it_is(make):
    w = make(2000, 1500)
    v = w.view
    for about in (QPointF(300, 200), QPointF(500, 350), QPointF(60, 400)):
        for zoom in (3.0, 0.5, 1.5):
            v.zoom_to(1.0)
            v.at = QPointF(700, 500)
            v._moved()
            before = v.to_picture(about)
            v.zoom_to(zoom, about)
            after = v.to_picture(about)
            assert v.zoom == zoom and abs(before.x() - after.x()) < 1e-6 and abs(before.y() - after.y()) < 1e-6, (about, zoom)
    v.zoom_to(1000.0)
    assert v.zoom == 64.0
    v.zoom_to(0.0001)
    assert v.zoom == 1 / 128


def test_the_zoom_steps_go_to_the_next_size_about_a_point(make):
    w = make(2000, 1500)
    v = w.view
    v.zoom_to(1.0)
    v.pan(-300, -250)
    about = QPointF(400, 300)
    seen = v.to_picture(about)
    for way, want in ((1, 1.5), (1, 2.0), (-1, 1.5), (-1, 1.0), (-1, 2 / 3)):
        v.step_zoom(way, about)
        assert v.zoom == pytest.approx(want)
        now = v.to_picture(about)
        assert abs(now.x() - seen.x()) < 1e-6 and abs(now.y() - seen.y()) < 1e-6


def wheel(v, at, dy=0, dx=0, mods=NONE):
    e = QWheelEvent(QPointF(at), QPointF(at), QPoint(0, 0), QPoint(dx, dy), Qt.NoButton, mods, Qt.NoScrollPhase, False)
    v.wheelEvent(e)


def test_the_wheel_pans_zooms_with_ctrl_and_pans_across_with_shift(make):
    w = make(2000, 1500)
    v = w.view
    v.zoom_to(2.0)
    v.pan(-300, -250)
    x, y = v.at.x(), v.at.y()
    wheel(v, QPointF(300, 200), dy=120)
    assert v.at.x() == pytest.approx(x) and v.at.y() == pytest.approx(y - 60 / 2.0)
    wheel(v, QPointF(300, 200), dy=120, mods=SHIFT)
    assert v.at.x() == pytest.approx(x - 60 / 2.0) and v.at.y() == pytest.approx(y - 60 / 2.0)
    x, y = v.at.x(), v.at.y()
    wheel(v, QPointF(300, 200), dx=-120)
    assert v.at.x() == pytest.approx(x + 30) and v.at.y() == pytest.approx(y)
    about = QPointF(300, 200)
    seen = v.to_picture(about)
    wheel(v, about, dy=360, mods=CTRL)
    assert v.zoom == pytest.approx(4.0)
    assert abs(v.to_picture(about).x() - seen.x()) < 1e-6 and abs(v.to_picture(about).y() - seen.y()) < 1e-6
    wheel(v, about, dy=-720, mods=CTRL)
    assert v.zoom == pytest.approx(1.0)


def test_panning_moves_the_picture_with_the_hand_and_cant_lose_it(make):
    w = make(2000, 1500)
    v = w.view
    v.zoom_to(1.0)
    v.pan(-300, -250)
    x, y = v.at.x(), v.at.y()
    v.pan(40, 0)
    assert v.at.x() == pytest.approx(x - 40) and v.at.y() == pytest.approx(y)
    v.pan(0, -25)
    assert v.at.y() == pytest.approx(y + 25)
    v.pan(100000, 100000)  # the picture can't be pushed out of sight: a quarter of the view is the most it may go past
    assert v.at.x() == pytest.approx(-0.25 * v.width()) and v.at.y() == pytest.approx(-0.25 * v.height())
    v.pan(-1000000, -1000000)
    assert v.at.x() == pytest.approx(2000 - 0.75 * v.width()) and v.at.y() == pytest.approx(1500 - 0.75 * v.height())


def test_undoing_a_selection_draws_the_outline_of_the_selection_now_there(make):
    w = make()
    go(w, "Rectangle", [(20, 20), (80, 80)], shape="Rectangle", how="New", feather=0)
    w.view.grab()
    first = w.view._edge
    assert first is not None and len(first[0])
    w.select(None, "x")
    go(w, "Rectangle", [(100, 20), (180, 100)], shape="Rectangle", how="New")
    w.view.grab()
    w.undo()
    w.undo()
    assert w.picture.selection.box == (20, 20, 60, 60)
    w.view.grab()
    x, y = w.view._edge
    fresh = w.view._outline()
    assert (x == fresh[0]).all() and (y == fresh[1]).all()


# ---------------------------------------------------------------- the window's commands

def test_the_eyedropper_takes_the_mean_of_a_square_round_the_point(make):
    w = make()
    w.picture.canvas.flood(w.layer, (1, 0, 0), 49, 49, 3, 3)
    go(w, "Eyedropper", [(50.5, 50.5)], size="3 x 3")
    assert np.allclose(w.colours[0], (1, 0, 0), atol=0.01)
    go(w, "Eyedropper", [(51.5, 50.5)], size="3 x 3")  # a column of white in it now
    assert np.allclose(w.colours[0], (1, 1 / 3, 1 / 3), atol=0.01)
    go(w, "Eyedropper", [(50.5, 52.5)], size="3 x 3")  # a row of the red and two of white
    assert np.allclose(w.colours[0], (1, 2 / 3, 2 / 3), atol=0.01)
    go(w, "Eyedropper", [(50.5, 50.5)], ALT, size="1 pixel")
    assert np.allclose(w.colours[1], (1, 0, 0), atol=0.01) and np.allclose(w.colours[0], (1, 2 / 3, 2 / 3), atol=0.01)
    go(w, "Eyedropper", [(53.5, 50.5)], size="5 x 5")  # 25 pixels, 3 of them red
    assert np.allclose(w.colours[0], (1, 1 - 3 / 25, 1 - 3 / 25), atol=0.01)


def test_a_paste_from_another_program_lands_in_the_middle(make, app):
    w = make()
    img = QImage(12, 8, QImage.Format_RGB32)
    img.fill(Qt.red)
    app.clipboard().setImage(img)
    w.paste()
    assert where(w) == (94, 71, 106, 79)
    v = make(61, 41)
    v.paste()
    assert where(v) == (24, 16, 36, 24)


def test_fill_with_the_front_or_the_back_colour_keeps_to_the_selection(make):
    w = make()
    w.set_colour([1, 0, 0])
    w.set_colour([0, 0, 1], True)
    go(w, "Rectangle", [(10, 20), (60, 50)], shape="Rectangle", how="New", feather=0)
    w.fill_with(0)
    x = flat(w)
    assert (x[20:50, 10:60] == (255, 0, 0, 255)).all() and (x[:20] == 255).all() and (x[:, 60:] == 255).all()
    w.fill_with(1)
    assert (flat(w)[20:50, 10:60] == (0, 0, 255, 255)).all()
    w.undo()
    w.undo()
    assert (flat(w) == 255).all()


def test_a_canvas_size_moves_the_selection_with_the_picture(make):
    w = make()
    go(w, "Rectangle", [(50, 40), (80, 70)], shape="Rectangle", how="New", feather=0)
    w.resize_canvas(-10, -20, 220, 190)
    assert w.picture.size == (220, 190) and w.picture.selection.box == (60, 60, 30, 30)
    w.resize_canvas(5, 10, 100, 100)
    assert w.picture.selection.box == (55, 50, 30, 30)
    w.undo()
    assert w.picture.selection.box == (60, 60, 30, 30)


def test_renaming_a_layer_to_its_own_name_or_to_nothing_changes_nothing(make):
    w = make()
    n = w.new_layer()
    before = steps(w)
    w.rename(n, layer(w)["name"])
    w.rename(n, "   ")
    assert steps(w) == before
    w.rename(n, " Sky ")
    assert names(w)[0] == "Sky" and steps(w) == before + 1


def test_selecting_what_a_layer_covers_selects_by_its_share(make):
    w = make()
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 20, 30, 40, 10)
    w.select_layer_shape(n)
    s = w.picture.selection
    assert s.box == (20, 30, 40, 10) and float(s.mask.max()) == 1.0 and float(s.mask.sum()) == 400
    w.select(None, "x")
    w.picture.canvas.put(n, 20, 30, np.full((10, 40, 4), (255, 0, 0, 128), np.uint8))
    w.select_layer_shape(n)
    assert abs(float(w.picture.selection.mask.max()) - 128 / 255) < 0.01


def test_the_colour_panel_follows_the_colours_set(make):
    w = make()
    w.set_colour([1, 0, 0])
    assert w.colour_panel.hex.text() == "#ff0000"
    assert w.colour_panel.front.colour == [1.0, 0.0, 0.0]
    w.set_colour([0, 0, 1], True)
    assert w.colour_panel.back.colour == [0.0, 0.0, 1.0] and w.colour_panel.front.colour == [1.0, 0.0, 0.0]
    w.swap_colours()
    assert w.colour_panel.hex.text() == "#0000ff" and w.colour_panel.front.colour == [0.0, 0.0, 1.0] and w.colour_panel.back.colour == [1.0, 0.0, 0.0]


def test_a_line_drawn_without_a_width_is_two_pixels_wide(make):
    w = make(300, 200)
    w.set_colour([1, 0, 0])
    w.add_shape({"kind": "line", "box": [20, 50, 120, 50]})
    a = alpha(w)
    assert (a[49:51, 40:100] == 255).all() and a[48, 40:100].max() == 0 and a[51, 40:100].max() == 0
    assert tuple(flat(w)[49, 70]) == (255, 0, 0, 255)


# ---------------------------------------------------------------- the filters, the healing and the whole picture, by the numbers

def test_a_filter_reaches_past_the_layer_as_far_as_it_draws(make):
    w = make(300, 200)
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 100, 80, 20, 20)
    box = effects.applied(w.picture.canvas, n, [("gaussian", {"radius": 5.0})], w.picture.size)[2]
    assert box == (85, 65, 50, 50)
    box = effects.applied(w.picture.canvas, n, [("gaussian", {"radius": 5.0}), ("mosaic", {"cell": 12.0})], w.picture.size)[2]
    assert box == (73, 53, 74, 74)


def test_mosaic_squares_keep_to_the_pictures_grid_wherever_the_layer_is(make):
    w = make(200, 150)
    n = w.new_layer()
    w.picture.canvas.put(n, 30, 25, noise(40, 40, 3))
    full = w.picture.canvas.get(n, 0, 0, 200, 150)
    _, out, box = effects.applied(w.picture.canvas, n, [("mosaic", {"cell": 12.0})], w.picture.size)
    want = filters.mosaic(np.ascontiguousarray(full), 12, (0, 0))
    x, y, bw, bh = box
    assert (np.abs(out.astype(int) - want[y:y + bh, x:x + bw].astype(int)) <= 1).all()


def test_the_filters_middle_is_a_share_of_the_pictures_width_and_height(make):
    w = make(200, 100)
    x = noise(100, 200, 2)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.add_filter("zoom")
    w.wait()
    w.change_filter(0, {"x": 80.0, "y": 20.0, "amount": 30.0})
    w.wait()
    want = filters.radial_zoom(np.ascontiguousarray(x), (160.0, 20.0), 0.3, (0, 0))
    assert np.abs(flat(w).astype(int) - want.astype(int)).max() <= 1
    w.remove_filter(0)
    w.wait()
    w.add_filter("spin")
    w.wait()
    w.change_filter(0, {"x": 25.0, "y": 75.0, "amount": 12.0})
    w.wait()
    want = filters.radial_spin(np.ascontiguousarray(x), (50.0, 75.0), 12.0, (0, 0))
    assert np.abs(flat(w).astype(int) - want.astype(int)).max() <= 1


@pytest.mark.parametrize("name,settings,call", [
    ("offset", {"dx": 30.0, "dy": 5.0}, lambda f, x: f.offset(x, 30, 5, True)),
    ("emboss", {"angle": 45.0, "height": 5.0, "amount": 150.0}, lambda f, x: f.emboss(x, 45.0, 5.0, 150.0)),
    ("unsharp", {"amount": 250.0, "radius": 2.0, "threshold": 3.0}, lambda f, x: f.unsharp(x, 2.0, 2.5, 3.0)),
    ("motion", {"angle": 30.0, "length": 12.0}, lambda f, x: f.motion(x, 30.0, 12.0)),
    ("box", {"radius": 4.0}, lambda f, x: f.box(x, 4)),
    ("high_pass", {"radius": 6.0}, lambda f, x: f.high_pass(x, 6.0)),
    ("vignette", {"amount": -60.0, "midpoint": 30.0}, lambda f, x: f.vignette(x, -0.6, 0.3, size=(x.shape[1], x.shape[0]), origin=(0, 0))),
    ("distort", {"k1": 40.0, "k2": -20.0}, lambda f, x: f.distort(x, 0.2, -0.1, size=(x.shape[1], x.shape[0]), origin=(0, 0))),
    ("fringe", {"red": 20.0, "blue": -10.0}, lambda f, x: f.fringe(x, 1.002, 0.999, size=(x.shape[1], x.shape[0]), origin=(0, 0)))])
def test_a_filter_hands_each_setting_to_pixport_in_its_own_units(name, settings, call):
    x = np.ascontiguousarray(noise(60, 80, 4))
    got = effects.run(x, [(name, settings)])
    assert np.abs(got.astype(int) - call(filters, x).astype(int)).max() <= 1


def test_a_cleaned_filter_setting_is_kept_within_its_limits():
    assert effects.clean("gaussian", {"radius": 9999})["radius"] == 250
    assert effects.clean("gaussian", {"radius": -5})["radius"] == 0.1
    with pytest.raises(ValueError):
        effects.clean("gaussian", {"radius": float("nan")})
    with pytest.raises(ValueError):
        effects.clean("noise", {"kind": "plaid"})


def test_the_membrane_carries_a_ramp_across_a_hole():
    ramp = np.tile(np.linspace(0, 1, 48, dtype=np.float32), (48, 1))[..., None]
    known = np.zeros((48, 48), bool)
    known[:3] = known[-3:] = known[:, :3] = known[:, -3:] = True
    got = heal.membrane(ramp, known)
    assert np.abs(got - ramp).max() < 0.02
    assert (got[known] == ramp[known]).all()
    assert (heal.membrane(ramp, np.zeros((48, 48), bool)) == 0).all()


def test_the_membrane_fills_a_hole_with_the_curved_surface_its_edge_describes():
    yy, xx = np.mgrid[:64, :64].astype(np.float32)
    saddle = (((xx - 32) ** 2 - (yy - 32) ** 2) / 1024.0)[..., None].astype(np.float32)  # a surface that needs the fine sweeps, not just the coarse answer
    known = np.zeros((64, 64), bool)
    known[:2] = known[-2:] = known[:, :2] = known[:, -2:] = True
    got = heal.membrane(saddle, known)
    assert np.abs(got - saddle).max() < 0.002


def test_the_membrane_of_a_hole_in_a_flat_surround_is_flat():
    values = np.full((30, 30, 3), 0.7, np.float32)
    known = np.ones((30, 30), bool)
    known[10:20, 10:20] = False
    got = heal.membrane(values, known)
    assert np.abs(got - 0.7).max() < 1e-3


def test_the_doubled_picture_is_linear_between_the_middles_of_the_pixels():
    x = np.arange(4, dtype=np.float32)[None, :, None] * np.ones((1, 1, 1), np.float32)
    got = heal._doubled(x, 1, 8)[0, :, 0]
    assert np.allclose(got, [0, 0.25, 0.75, 1.25, 1.75, 2.25, 2.75, 3.0])
    y = np.arange(3, dtype=np.float32)[:, None, None] * np.ones((1, 1, 1), np.float32)
    assert np.allclose(heal._doubled(y, 6, 1)[:, 0, 0], [0, 0.25, 0.75, 1.25, 1.75, 2.0])


def test_the_healed_patch_has_the_texture_and_the_edges_of_what_is_round_it():
    rng = np.random.default_rng(3)
    texture = rng.random((40, 40, 4)).astype(np.float32)
    there = texture.copy() + 0.3  # the same texture, lighter all round
    there[..., 3] = 1
    texture[..., 3] = 1
    cov = np.zeros((40, 40), np.float32)
    cov[10:30, 10:30] = 1
    got = heal.healed(there, texture, cov)
    assert np.abs(got[0, :, :3] - there[0, :, :3]).max() < 1e-5  # untouched outside the patch's reach
    assert np.abs(got[..., :3] - there[..., :3]).max() < 0.02  # the offset between them is carried right across


def test_where_to_take_texture_from_is_the_place_that_fits_best_and_never_a_clear_one():
    rng = np.random.default_rng(5)
    img = rng.random((300, 300, 4)).astype(np.float32)
    img[..., 3] = 1
    box = (100, 100, 40, 40)
    cov = np.zeros((40, 40), np.float32)
    yy, xx = np.mgrid[:40, :40]
    cov[(xx - 20) ** 2 + (yy - 20) ** 2 < 144] = 1
    here = img[100:140, 100:140].copy()
    img[12:52, 100:140] = here + rng.random((40, 40, 4)).astype(np.float32) * 0.01  # nearly the same, 88 above: far 2.2 at the angle 3 / 2 pi
    img[12:52, 100:140, 3] = 1
    img[160:200, 100:140] = here  # exactly the same, 60 below, but clear
    img[160:200, 100:140, 3] = 0.5

    def look(x, y, w, h):
        return img[y:y + h, x:x + w]
    assert heal.best_offset(look, box, cov, (300, 300)) == (0, -88)
    assert heal.best_offset(look, (0, 0, 40, 40), cov, (50, 50)) is None  # no room anywhere in a picture this small


def test_the_merged_pixels_fill_the_box_of_the_layers_boxes_and_no_more(make):
    w = make(600, 500)
    a = w.new_layer()
    w.picture.canvas.flood(a, (1, 0, 0), 10, 20, 300, 30)  # wide
    b = w.new_layer()
    w.picture.canvas.flood(b, (0, 0, 1), 400, 100, 30, 380)  # and tall
    for numbers in ([a, b], [a], [b]):
        boxes = [w.picture.canvas.bounds(n) for n in numbers]
        left, top = min(x[0] for x in boxes), min(x[1] for x in boxes)
        right, bottom = max(x[0] + x[2] for x in boxes), max(x[1] + x[3] for x in boxes)
        got = whole.merged(w.picture, numbers)
        assert got[1:] == (left, top) and got[0].shape[:2] == (bottom - top, right - left), numbers
    assert whole.merged(w.picture, [w.new_layer()]) is None


def test_a_turned_selection_is_where_the_turn_puts_it(make):
    w = make(200, 150)
    go(w, "Rectangle", [(10, 20), (60, 50)], shape="Rectangle", how="New", feather=0)
    for how, want in (("right", (100, 10, 30, 50)), ("left", (20, 140, 30, 50)), ("half", (140, 100, 50, 30)), ("across", (140, 20, 50, 30)),
                      ("down", (10, 100, 50, 30))):
        w.turn(how)
        assert w.picture.selection.box == want, how
        w.undo()


def test_a_picture_made_smaller_keeps_its_edges_hard(make):
    w = make(200, 150)
    yy, xx = np.mgrid[:150, :200].astype(np.float32)
    x = np.dstack([xx, yy, 100 + 50 * np.sin(xx / 9), np.full_like(xx, 255)]).astype(np.uint8)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.change_size(40, 30)
    got = flat(w)
    want = filters.resample(x, 40, 30, "area")
    assert (got[..., 3] == 255).all() and np.abs(got[..., :3].astype(int) - want[..., :3]).max() <= 4
    w.undo()
    w.change_size(600, 450)
    assert (flat(w)[..., 3] == 255).all()


def test_a_mask_is_sized_with_its_picture(make):
    w = make(200, 150)
    w.add_mask("all")  # shows everything
    w.set_colour([0, 0, 0])
    go(w, "Brush", [(100, 75)], size=40, hardness=100)
    assert flat(w)[75, 100, 3] == 0 and flat(w)[75, 140, 3] == 255
    w.change_size(400, 300)
    a = flat(w)[..., 3].astype(int)
    assert a[150, 200] == 0 and a[150, 200 + 30] == 0 and a[150, 200 - 30] == 0 and a[150, 200 + 50] == 255 and a[150 - 50, 200] == 255
    assert a[0, 0] == 255 and a[299, 399] == 255


def test_a_depth_change_keeps_a_masks_switch_and_a_layers_clipping(make):
    w = make(100, 80)
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 10, 10, 30, 30)
    w.add_mask("all")
    w.toggle_mask(n)  # the mask is off
    w.toggle_clip()
    assert not layer(w, n)["masked"] and layer(w, n)["clipped"]
    w.change_depth(16)
    w.wait()
    top = next(n for n, _ in w.picture.layers() if n["name"] == "Layer 1")
    assert top["mask"] and not top["masked"] and top["clipped"]
    w.change_depth(32)
    w.wait()
    top = next(n for n, _ in w.picture.layers() if n["name"] == "Layer 1")
    assert top["mask"] and not top["masked"] and top["clipped"]


def test_a_depth_change_turns_the_colours_to_the_new_light(make):
    w = make(40, 30, paper=(0.5, 0.5, 0.5))
    go(w, "Shape", [(5, 5), (30, 20)], kind="Rectangle")
    before = document.encoded(w.picture, w.picture.flat(), 8)
    w.change_depth(32)
    w.wait()
    assert w.picture.linear
    out = np.zeros((1, 1, 4), np.uint8)
    w.picture.canvas.show(0, 2, 2, out)
    assert abs(int(out[0, 0, 0]) - int(before[2, 2, 0])) <= 1
    assert abs(float(w.picture.flat()[2, 2, 0]) - 0.2140) < 0.003  # 0.5 of the light in sRGB is 0.214 in linear


# ---- pens


def pen_event(w, kind, at, pressure=1.0, tilt=(0, 0), down=True):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QPointingDevice, QTabletEvent
    p = w.view.to_view(QPointF(*at))
    button = Qt.NoButton if kind == QEvent.TabletMove else Qt.LeftButton
    e = QTabletEvent(kind, QPointingDevice.primaryPointingDevice(), p, p, pressure, tilt[0], tilt[1], 0.0, 0.0, 0.0, Qt.NoModifier,
                     button, Qt.LeftButton if down else Qt.NoButton)
    w.view.tabletEvent(e)


def test_a_pen_held_flat_draws_broader_the_way_it_leans(make):
    """The same stroke down the picture with the pen upright, leaning across it and leaning along it."""
    from PySide6.QtCore import QEvent
    w = make(400, 300)
    t = w.tools["Brush"]
    w.use_tool(t)
    t.v |= {"size": 20, "hardness": 100, "thin": False, "faint": False}

    def wide(tilt, on=True):
        t.v["tilt"] = on
        before = np.array(flat(w))
        pen_event(w, QEvent.TabletPress, (200, 60), tilt=tilt)
        for y in range(80, 241, 20):
            pen_event(w, QEvent.TabletMove, (200, y), tilt=tilt)
        pen_event(w, QEvent.TabletRelease, (200, 240), tilt=tilt, down=False)
        n = (np.array(flat(w))[150] != before[150]).any(-1).sum()
        w.undo()
        return n
    up = wide((0, 0))
    assert abs(up - 20) <= 2
    assert abs(wide((60, 0)) - 60) <= 3 and abs(wide((-30, 0)) - 40) <= 3
    assert abs(wide((0, 60)) - 20) <= 2  # along the stroke it is no broader
    assert wide((60, 0), on=False) == up  # only when it is asked for
    assert w.view.leans == (0.0, 0.0)  # a mouse after it doesn't lean
