"""The photo editor's window, driven as a hand would: every tool, command and panel, checked by the pixels that come of it."""

from __future__ import annotations

import math
import os
import subprocess
import sys

import numpy as np
import pytest

pytest.importorskip("PySide6")
paint = pytest.importorskip("pixport.paint", exc_type=Exception)
filters = pytest.importorskip("pixport.filters", exc_type=Exception)

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox

from latheport.photo import adjust, document, effects
from latheport.photo import window as W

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
    return win.picture.layer(number or win.layer)


def names(win):
    return [n["name"] for n, _ in win.picture.layers() if '"made"' not in n["note"]]


def made(win):
    """The layers that styles and filters keep for themselves."""
    return [n for n, _ in win.picture.layers() if '"made"' in n["note"]]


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


# ---------------------------------------------------------------- tools

def test_brush_eraser_and_undo(make):
    w = make()
    w.set_colour([1, 0, 0])
    go(w, "Brush", [(50, 50), (100, 50)], size=20, hardness=100)
    x = flat(w)
    assert tuple(x[50, 75]) == (255, 0, 0, 255) and tuple(x[80, 75]) == (255, 255, 255, 255)
    go(w, "Eraser", [(75, 50)], size=10, hardness=100)
    assert flat(w)[50, 75, 3] == 0
    w.undo()
    assert flat(w)[50, 75, 3] == 255
    w.undo()
    assert (flat(w) == 255).all()
    w.redo()
    assert tuple(flat(w)[50, 75]) == (255, 0, 0, 255)
    assert w.dirty


def test_a_line_with_shift_and_the_number_and_bracket_keys(make):
    w = make()
    go(w, "Brush", [(20, 20)], size=10, hardness=100)
    go(w, "Brush", [(120, 20)], SHIFT)
    assert (flat(w)[20, 20:120, 0] == 0).all()
    key(w, Qt.Key_5, text="5")
    assert w.view.tool.v["opacity"] == 50 and w.options.parts["opacity"].value() == 50
    key(w, Qt.Key_0, text="0")
    assert w.view.tool.v["opacity"] == 100
    key(w, Qt.Key_BracketRight, text="]")
    assert w.view.tool.v["size"] == 11
    key(w, Qt.Key_BracketLeft, text="[")
    assert w.view.tool.v["size"] == 10


def test_pressure_thins_the_line(make):
    w = make()
    go(w, "Brush", [(20, 40), (180, 40)], size=40, hardness=100, thin=True, pen=1.0)
    go(w, "Brush", [(20, 100), (180, 100)], pen=0.25)
    dark = flat(w)[:, 100, 0] < 128
    assert 36 <= dark[:70].sum() <= 42 and 5 <= dark[70:].sum() <= 22


def test_alt_takes_a_colour_with_the_brush(make):
    w = make()
    w.picture.canvas.flood(w.layer, (0.2, 0.4, 0.6), 0, 0, 100, 150)
    go(w, "Brush", [(50, 50)], ALT)
    assert np.allclose(w.colours[0], (0.2, 0.4, 0.6), atol=0.003)
    go(w, "Eyedropper", [(150, 50)], ALT)
    assert np.allclose(w.colours[1], (1, 1, 1))


def test_rectangle_and_ellipse_select_what_is_drawn(make):
    w = make()
    go(w, "Rectangle", [(10, 20), (60, 50)], shape="Rectangle", how="New", feather=0)
    assert w.picture.selection.box == (10, 20, 50, 30) and (w.picture.selection.mask == 1).all()
    go(w, "Rectangle", [(50, 20), (80, 50)], SHIFT)
    assert w.picture.selection.box == (10, 20, 70, 30)
    go(w, "Rectangle", [(0, 0), (30, 150)], ALT)
    assert w.picture.selection.box == (30, 20, 50, 30)
    go(w, "Rectangle", [(70, 0), (200, 150)], SHIFT | ALT)
    assert w.picture.selection.box == (70, 20, 10, 30)
    go(w, "Rectangle", [(100, 100)])
    assert w.picture.selection is None
    go(w, "Rectangle", [(20, 20), (120, 120)], shape="Ellipse")
    m = w.picture.selection.within(0, 0, 200, 150)
    assert abs(m.sum() - math.pi * 2500) < 10 and m[70, 70] == 1 and m[22, 22] == 0
    go(w, "Rectangle", [(70, 70), (80, 75)])  # from the inside: the outline moves
    assert w.picture.selection.box == (30, 25, 100, 100)


def test_painting_stays_in_the_selection(make):
    w = make()
    go(w, "Rectangle", [(10, 20), (60, 50)])
    go(w, "Brush", [(0, 35), (199, 35)], size=100, hardness=100)
    black = flat(w)[..., 0] == 0
    assert black.sum() == 50 * 30 and black[20:50, 10:60].all()


def test_lasso_freehand_and_by_corners(make):
    w = make()
    go(w, "Lasso", [(10, 10), (110, 10), (110, 60), (10, 60)], kind="Freehand")
    assert abs(w.picture.selection.mask.sum() - 5000) < 1
    t = w.tools["Lasso"]
    t.v["kind"] = "Corners"
    for p in ((20, 20), (120, 20), (120, 120)):
        t.press(w.view, QPointF(*p), 1, NONE)
        t.release(w.view, QPointF(*p), NONE)
    key(w, Qt.Key_Return)
    assert abs(w.picture.selection.mask.sum() - 5000) < 60 and not t.points


def test_wand_and_fill(make):
    w = make()
    w.picture.canvas.flood(w.layer, (1, 0, 0), 0, 0, 30, 150)
    w.picture.canvas.flood(w.layer, (1, 0, 0), 100, 0, 30, 150)
    go(w, "Wand", [(10, 10)], near=True, all=False, tolerance=20, smooth=False)
    assert w.picture.selection.box == (0, 0, 30, 150)
    go(w, "Wand", [(10, 10)], near=False)
    assert w.picture.selection.mask.sum() == 60 * 150
    w.select(None, "x")
    w.set_colour([0, 0, 1])
    go(w, "Fill", [(60, 60)], near=True, tolerance=20)
    x = flat(w)
    assert (x[:, 35:95] == (0, 0, 255, 255)).all() and (x[:, 135:] == 255).all() and (x[:, 5:25] == (255, 0, 0, 255)).all()


def test_quick_selection_takes_the_thing_painted_over(make):
    w = make(300, 200)
    y, x = np.mgrid[:200, :300]
    disc = (x - 150) ** 2 + (y - 100) ** 2 < 50 ** 2
    p = noise(200, 300, 1, 180, 220)
    p[disc] = noise(200, 300, 2, 20, 60)[disc]
    p[..., 3] = 255
    w.picture.canvas.put(w.layer, 0, 0, p)
    go(w, "Quick selection", [(130, 100), (170, 100)], size=20)
    got = w.picture.selection.within(0, 0, 300, 200) >= 0.5
    assert (got & disc).sum() / (got | disc).sum() > 0.97
    go(w, "Quick selection", [(150, 80), (150, 120)], ALT)
    left = 0 if w.picture.selection is None else (w.picture.selection.within(0, 0, 300, 200) >= 0.5).sum()
    assert left < 0.1 * disc.sum()


def test_pen_path_becomes_a_selection_or_a_shape(make):
    w = make()
    t = w.tools["Pen"]
    w.use_tool(t)
    for p in ((20, 20), (120, 20), (120, 120), (20, 120)):
        t.press(w.view, QPointF(*p), 1, NONE)
        t.release(w.view, QPointF(*p), NONE)
    t.press(w.view, QPointF(20, 20), 1, NONE)
    assert t.closed
    key(w, Qt.Key_Return)
    assert w.picture.selection.box == (20, 20, 100, 100) and (w.picture.selection.mask > 0.99).all()


def test_clone_and_heal(make):
    w = make()
    x = noise(150, 200)
    w.picture.canvas.put(w.layer, 0, 0, x)
    go(w, "Clone", [(50, 50)], hardness=100, size=20)  # no place chosen yet
    assert (flat(w) == x).all() and "Alt" in w.status.text()
    w.tools["Clone"].press(w.view, QPointF(30, 30), 1, ALT)
    go(w, "Clone", [(130, 80)])
    assert (flat(w)[75:85, 125:135] == x[25:35, 25:35]).all()

    # a dark spot on a slope of light with fine texture: healed, it has both
    yy, xx = np.mgrid[:150, :200]
    clean = np.zeros((150, 200, 4), np.uint8)
    clean[..., :3] = (80 + xx * 0.5 + ((xx + yy) % 4) * 4)[..., None]
    clean[..., 3] = 255
    r2 = (xx - 100) ** 2 + (yy - 75) ** 2
    spot = r2 < 36
    hurt = clean.copy()
    hurt[spot, :3] = 10
    w.picture.canvas.put(w.layer, 0, 0, hurt)
    before = steps(w)
    go(w, "Heal", [(100, 75)], size=20, hardness=100)
    got = flat(w)
    assert np.abs(got[spot][:, 0].astype(int) - clean[spot][:, 0]).mean() < 12
    assert np.abs(hurt[spot][:, 0].astype(int) - clean[spot][:, 0]).mean() > 80  # so the line above says something
    assert (got[r2 > 169] == hurt[r2 > 169]).all() and steps(w) == before + 1
    w.undo()
    assert (flat(w) == hurt).all()


def test_dodge_burn_and_colour(make):
    w = make(paper=(0.5, 0.4, 0.4))
    was = flat(w)[75, 100, :3].astype(int)
    for does, way in (("Lighter", 1), ("Darker", -1)):
        for where in ("Midtones", "Shadows", "Highlights"):
            for mods, way2 in ((NONE, way), (ALT, -way)):
                go(w, "Dodge and burn", [(100, 75)], mods, size=40, hardness=100, does=does, where=where)
                assert ((flat(w)[75, 100, :3].astype(int) - was) * way2 > 3).all(), (does, where, way2)
                w.undo()
    for does, way in (("More colour", 1), ("Less colour", -1)):
        go(w, "Dodge and burn", [(100, 75)], does=does)
        assert (int(np.ptp(flat(w)[75, 100, :3].astype(int))) - int(np.ptp(was))) * way > 3
        w.undo()


def test_gradients(make):
    w = make(200, 150)
    go(w, "Gradient", [(50, 75), (150, 75)], shape="Linear", to="Back colour")
    x = flat(w)[75, :, 0].astype(int)
    assert x[10] <= 2 and abs(x[100] - 128) <= 4 and x[190] >= 253
    w.undo()
    go(w, "Gradient", [(100, 75), (150, 75)], shape="Radial")
    x = flat(w)[..., 0].astype(int)
    assert x[75, 100] <= 4 and abs(x[75, 125] - 128) <= 4 and abs(x[50, 100] - 128) <= 4 and x[75, 160] >= 253


def test_gradient_to_clear_in_a_selection_and_on_a_mask(make):
    w = make()
    w.set_colour([1, 0, 0])
    go(w, "Rectangle", [(0, 0), (200, 50)])
    go(w, "Gradient", [(0, 10), (200, 10)], shape="Linear", to="Clear")
    x = flat(w)
    assert x[20, 2, 1] < 6 and x[20, 197, 1] > 249 and (x[50:] == 255).all()
    w.select(None, "x")
    w.add_mask("all")
    w.plain_colours()
    go(w, "Gradient", [(0, 10), (200, 10)], to="Back colour")
    a = flat(w)[100, :, 3].astype(int)
    assert a[2] < 6 and abs(a[100] - 128) < 4 and a[197] > 249


def test_crop(make):
    w = make(200, 150)
    x = noise(150, 200)
    w.picture.canvas.put(w.layer, 0, 0, x)
    t = go(w, "Crop", [(20, 30), (110, 90)])
    key(w, Qt.Key_Return)
    assert w.picture.size == (90, 60) and (flat(w) == x[30:90, 20:110]).all()
    w.undo()
    assert w.picture.size == (200, 150) and (flat(w) == x).all()
    go(w, "Crop", [(20, 30), (110, 90)])
    key(w, Qt.Key_Escape)
    assert t.box is None and w.picture.size == (200, 150)


def test_move_a_layer_and_what_is_selected(make):
    w = make()
    w.new_layer()
    w.picture.canvas.flood(w.layer, (1, 0, 0), 10, 10, 20, 20)
    go(w, "Move", [(15, 15), (45, 25)])
    assert tuple(flat(w)[21, 41]) == (255, 0, 0, 255) and tuple(flat(w)[12, 12]) == (255, 255, 255, 255)
    go(w, "Rectangle", [(40, 20), (50, 40)], shape="Rectangle")  # its left half
    go(w, "Move", [(45, 30), (145, 60)])
    a = w.picture.canvas.get(w.layer, 0, 0, 200, 150)[..., 3] == 255
    want = np.zeros_like(a)
    want[20:40, 50:60] = want[50:70, 140:150] = True
    assert (a == want).all() and w.picture.selection.box == (140, 50, 10, 20)
    w.undo()
    assert w.picture.selection.box == (40, 20, 10, 20)


def test_transform_sizes_and_turns(make):
    w = make(200, 150)
    w.new_layer()
    w.picture.canvas.flood(w.layer, (1, 0, 0), 50, 50, 40, 20)
    w.transform()
    t = w.view.tool
    assert t is w.tools["Transform"]
    t.press(w.view, QPointF(90, 70), 1, NONE)  # the right bottom corner: twice as big
    t.drag(w.view, QPointF(130, 90), 1, NONE)
    t.release(w.view, QPointF(130, 90), NONE)
    key(w, Qt.Key_Return)
    a = w.picture.canvas.get(w.layer, 0, 0, 200, 150)[..., 3].astype(float) / 255
    assert abs(a.sum() - 3200) < 70 and a[52:88, 52:128].min() > 0.99 and a[:49].max() < 0.1
    assert w.view.tool is not t
    w.undo()
    assert w.picture.canvas.get(w.layer, 0, 0, 200, 150)[..., 3].astype(bool).sum() == 800
    w.transform()
    n = steps(w)
    key(w, Qt.Key_Escape)
    assert steps(w) <= n and (w.picture.canvas.get(w.layer, 0, 0, 200, 150)[..., 3] > 128).sum() == 800


def test_a_transform_that_changes_nothing_changes_no_pixel(make):
    w = make()
    x = noise(150, 200)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.transform()
    key(w, Qt.Key_Return)
    assert (flat(w) == x).all()
    w.transform()
    t = w.view.tool
    t.press(w.view, QPointF(100, 75), 1, NONE)
    t.drag(w.view, QPointF(110, 80), 1, NONE)
    t.release(w.view, QPointF(110, 80), NONE)
    w.use_tool(w.tools["Brush"])  # another tool takes it as done
    assert (flat(w)[5:, 10:] == x[:-5, :-10]).all()


def test_shapes_and_text_stay_editable(make):
    w = make(400, 300)
    w.set_colour([0, 0, 1])
    go(w, "Shape", [(50, 50), (150, 100)], kind="Rectangle", filled=True, line=0)
    assert (flat(w)[50:100, 50:150] == (0, 0, 255, 255)).all() and flat(w)[49, 100, 0] == 255
    w.change_drawn("shape", {"fill": [1.0, 0.0, 0.0], "line": 4.0, "line_colour": [0.0, 0.0, 0.0]})
    x = flat(w)
    assert tuple(x[75, 100]) == (255, 0, 0, 255) and tuple(x[49, 100]) == (0, 0, 0, 255) and tuple(x[47, 100]) == (255, 255, 255, 255)
    go(w, "Move", [(100, 75), (120, 85)])
    w.change_drawn("shape", {"line": 0.0})  # drawn anew where it was moved to
    assert (flat(w)[60:110, 70:170] == (255, 0, 0, 255)).all() and flat(w)[75, 60, 1] == 255
    go(w, "Text", [(40, 200)])
    assert "text" in document.note_of(layer(w)) and w.settings.parts["text"].toPlainText() == "Text"
    small = (w.picture.canvas.get(w.layer, 0, 0, 400, 300)[..., 3] > 128).sum()
    n = steps(w)
    for words in ("H", "He", "Hello\nthere"):
        w.settings.parts["text"].setPlainText(words)
    w.change_drawn("text", {"size": 60.0})
    assert layer(w)["name"] == "Hello" and steps(w) == n + 1  # typing is one step
    assert (w.picture.canvas.get(w.layer, 0, 0, 400, 300)[..., 3] > 128).sum() > small * 2
    go(w, "Brush", [(100, 100)])
    assert "Turn into pixels" in w.status.text() and steps(w) == n + 1
    w.to_pixels()
    go(w, "Brush", [(100, 100)], size=20)
    assert w.picture.canvas.get(w.layer, 100, 100, 1, 1)[0, 0, 3] == 255


def test_text_is_transformed_sharp(make):
    w = make(800, 600)
    go(w, "Text", [(40, 100)])
    w.change_drawn("text", {"text": "III", "size": 60.0})
    was = w.picture.canvas.get(w.layer, 0, 0, 800, 600)[..., 3]
    before = was.astype(float).sum()
    w.transform()
    t = w.view.tool
    a, b = QPointF(t.corners[0]), QPointF(t.corners[2])
    t.press(w.view, b, 1, NONE)
    t.drag(w.view, b + (b - a), 1, NONE)
    t.release(w.view, b + (b - a), NONE)
    key(w, Qt.Key_Return)
    x = w.picture.canvas.get(w.layer, 0, 0, 800, 600)[..., 3]
    assert abs(x.astype(float).sum() / before - 4) < 0.1
    # drawn again as outlines: twice the length of soft edge. Blown up as pixels it would be four times the soft pixels
    assert ((x > 0) & (x < 255)).sum() < 2.6 * ((was > 0) & (was < 255)).sum()
    assert "text" in document.note_of(layer(w))


# ---------------------------------------------------------------- layers

def test_layers_are_added_moved_grouped_and_mixed(make):
    w = make()
    a = w.layer
    b = w.new_layer()
    w.picture.canvas.flood(b, (1, 0, 0), 0, 0, 100, 150)
    c = w.new_layer()
    w.picture.canvas.flood(c, (0, 0, 1), 50, 0, 100, 150)
    assert names(w) == ["Layer 2", "Layer 1", "Background"]
    w.step_layer(-1)
    assert names(w) == ["Layer 1", "Layer 2", "Background"] and tuple(flat(w)[0, 75, :3]) == (255, 0, 0)
    w.move_layers([c], b, "above")
    assert names(w) == ["Layer 2", "Layer 1", "Background"]
    before = flat(w)
    w._refresh()
    tree = w.layers_panel.tree
    tree.item(b).setSelected(True)
    tree.item(c).setSelected(True)
    w.group()
    assert names(w) == ["Group", "Layer 2", "Layer 1", "Background"] and (flat(w) == before).all()
    g = w.layer
    w._refresh()
    w.move_layers([a], g, "in")
    assert names(w) == ["Group", "Background", "Layer 2", "Layer 1"]
    w.move_layers([g], b, "above")  # into itself: refused, and nothing changes
    assert names(w) == ["Group", "Background", "Layer 2", "Layer 1"]
    w.undo()
    assert names(w) == ["Group", "Layer 2", "Layer 1", "Background"]
    w.use_layer(g)
    w._refresh()
    w.merge_down()
    assert names(w) == ["Group", "Background"] and (flat(w) == before).all()
    w.undo()
    w.use_layer(g)
    w._refresh()
    w.ungroup()
    assert names(w) == ["Layer 2", "Layer 1", "Background"]
    w.use_layer(c)
    w._refresh()
    w.merge_down()
    assert names(w) == ["Layer 1", "Background"] and (flat(w) == before).all()
    w._refresh()
    w.duplicate()
    w._refresh()
    assert names(w) == ["Layer 1 copy", "Layer 1", "Background"]
    w.delete_layers()
    assert names(w) == ["Layer 1", "Background"] and w.layer is not None
    w.flatten()
    assert names(w) == ["Background"] and (flat(w) == before).all()
    while steps(w):
        w.undo()
    assert names(w) == ["Background"] and (flat(w) == 255).all()


def test_the_list_shows_and_changes_layers(make):
    w = make()
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 0, 0, 200, 150)
    w.changed()
    w._refresh()
    tree = w.layers_panel.tree
    assert tree.topLevelItemCount() == 2 and tree.currentItem().data(0, W.panels.NUMBER) == n
    r = tree.visualItemRect(tree.item(n))
    QTest.mouseClick(tree.viewport(), Qt.LeftButton, NONE, QPoint(r.left() + 12, r.center().y()))
    assert not layer(w, n)["shown"] and (flat(w) == 255).all()
    QTest.mouseClick(tree.viewport(), Qt.LeftButton, NONE, QPoint(r.left() + 12, r.center().y()))
    assert layer(w, n)["shown"]
    w.layers_panel.opacity.box.setValue(50)
    assert abs(layer(w, n)["opacity"] - 0.5) < 1e-6 and abs(int(flat(w)[0, 0, 1]) - 128) <= 1
    w.rename(n, "  Red  ")
    assert names(w)[0] == "Red"
    w.toggle_shown(n, alone=True)
    assert [x["shown"] for x, _ in w.picture.layers()] == [True, False]
    w.toggle_shown(n, alone=True)
    assert [x["shown"] for x, _ in w.picture.layers()] == [True, True]
    w.grab()  # every row is drawn


def test_masks(make):
    w = make()
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 0, 0, 200, 150)
    go(w, "Rectangle", [(0, 0), (100, 150)], shape="Rectangle")
    w.add_mask()
    assert w.on_mask and tuple(flat(w)[5, 5, :3]) == (255, 0, 0) and tuple(flat(w)[5, 150, :3]) == (255, 255, 255)
    w.select(None, "x")
    go(w, "Brush", [(50, 75)], size=40, hardness=100)  # black hides
    assert tuple(flat(w)[75, 50, :3]) == (255, 255, 255)
    w.swap_colours()
    go(w, "Brush", [(50, 75)])
    assert tuple(flat(w)[75, 50, :3]) == (255, 0, 0)
    w.toggle_mask(n)
    assert (flat(w)[..., 1] == 0).all()
    w.toggle_mask(n)
    before = flat(w)
    w.apply_mask()
    assert not layer(w)["mask"] and (flat(w) == before).all()
    w.undo()
    w.drop_mask()
    assert (flat(w)[..., 1] == 0).all()


def test_keeping_clear_parts_clear(make):
    w = make()
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 0, 0, 100, 150)
    w.set_keep(True)
    w.set_colour([0, 1, 0])
    go(w, "Brush", [(100, 75)], size=60, hardness=100)
    x = w.picture.canvas.get(n, 0, 0, 200, 150)
    assert tuple(x[75, 90]) == (0, 255, 0, 255) and x[75, 110, 3] == 0
    w.set_keep(None)
    go(w, "Brush", [(100, 75)])
    assert w.picture.canvas.get(n, 110, 75, 1, 1)[0, 0, 3] == 255


# ---------------------------------------------------------------- adjustments, styles, filters

@pytest.mark.parametrize("kind", list(adjust.KINDS))
def test_every_adjustment_has_a_form_that_works(make, kind):
    w = make(paper=(0.6, 0.4, 0.3))
    before = flat(w)
    w.add_adjustment(kind)
    w._refresh()
    sliders = {k: s for k, s in w.settings.parts.items() if isinstance(s, W.panels.Slide)}
    tried = 0
    for k, s in sliders.items():
        now = flat(w)
        for v in (s.low, s.high):
            s.box.setValue(v)
            assert w.settings.parts[k] is s  # the form stays while its sliders move
            tried += (flat(w) != now).any()
        s.box.setValue(s.start)
    assert tried or not sliders or kind == "lut"  # a strength of no table changes nothing
    choices = w.settings.parts.get("part")
    if isinstance(choices, QComboBox):
        assert choices.count() > 1
    w.settings.grab()
    while steps(w):
        w.undo()
    assert (flat(w) == before).all()


def test_an_adjustment_keeps_to_the_selection_and_counts_as_one_step(make):
    w = make(paper=(0.5, 0.5, 0.5))
    go(w, "Rectangle", [(0, 0), (100, 150)], shape="Rectangle")
    w.add_adjustment("invert")
    w.select(None, "x")
    n = steps(w)
    w.add_adjustment("brightness")
    for v in range(1, 60):
        w.change_adjustment({"brightness": v})
    assert steps(w) == n + 2
    w.undo()
    w.undo()
    x = flat(w)
    assert (x[:, :100, 0] == 127).all() and (x[:, 100:, 0] == 128).all()


def test_levels_stretch_and_histogram(make):
    w = make(256, 100)
    x = np.zeros((100, 256, 4), np.uint8)
    x[..., :3] = (50 + np.arange(256) * 100 // 255)[None, :, None]
    x[..., 3] = 255
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.add_adjustment("levels")
    bars = w.histogram()
    assert bars.sum() == 3 * 25600 and bars[:50].sum() == bars[151:].sum() == 0
    w.stretch_levels("rgb")
    got = flat(w)[..., 0]
    assert got.min() <= 2 and got.max() >= 253


def test_lut_files(make, tmp_path):
    w = make(paper=(0.2, 0.4, 0.8))
    w.add_adjustment("lut")
    swap = np.array([[[[b, g, r] for r in (0, 1)] for g in (0, 1)] for b in (0, 1)], np.float32)  # red and blue swapped
    (tmp_path / "swap.cube").write_text(adjust.write_cube(swap, "Swap"))
    w.load_lut(str(tmp_path / "swap.cube"))
    assert np.abs(flat(w)[0, 0, :3].astype(int) - (204, 102, 51)).max() <= 1
    (tmp_path / "bad.cube").write_text("nothing")
    w.load_lut(str(tmp_path / "bad.cube"))
    assert "Can't use bad.cube" in w.status.text()


def test_styles_follow_their_layer(make):
    w = make(300, 200)
    n = w.new_layer()
    w.picture.canvas.flood(n, (1, 0, 0), 100, 60, 50, 50)
    w.changed()
    first, *rest = W.drawn.STYLES
    for kind in (first, *rest):
        w.add_style(kind)
    assert names(w) == ["Layer 1", "Background"] and made(w)
    before, count = flat(w), len(made(w))
    go(w, "Move", [(110, 70), (130, 80)])
    assert (flat(w)[40:, 60:280] == before[30:-10, 40:260]).all()
    w.change_layer("x", opacity=0.5)
    assert all(m["opacity"] <= 0.5 for m in made(w))
    w.change_layer("x", opacity=1.0)
    w._refresh()
    w.duplicate()
    assert len(made(w)) == 2 * count
    w._refresh()
    w.delete_layers()
    assert len(made(w)) == count
    w.use_layer(n)
    for kind in (first, *rest):
        w.remove_style(kind)
    assert not made(w)


@pytest.mark.parametrize("name", list(effects.FILTERS))
def test_every_filter_runs_changes_and_comes_off(make, name):
    w = make(200, 150)
    x = noise(150, 200, 5, 60, 190)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.add_filter(name)
    w.wait()
    w._refresh()
    assert "filters" in document.note_of(layer(w)) and names(w) == ["Background"], w.status.text()
    for k, s in [(k, s) for k, s in w.settings.parts.items() if isinstance(s, W.panels.Slide)]:
        s.box.setValue(s.low + (s.high - s.low) * 0.3 if abs(s.start) < 1e-9 else min(s.high, s.start * 1.5))
        w.wait()
        assert w.settings.parts[k] is s
    assert (flat(w) != x).any() and (flat(w)[..., 3] == 255).all(), w.status.text()
    w.remove_filter(0)
    w.wait()
    assert (flat(w) == x).all() and len(w.picture.canvas.layers()) == 1


def test_filters_stay_editable_in_a_selection_and_stack(make):
    w = make(200, 150)
    x = noise(150, 200, 5)
    w.picture.canvas.put(w.layer, 0, 0, x)
    go(w, "Rectangle", [(0, 0), (100, 150)], shape="Rectangle")
    w.add_filter("gaussian")
    w.wait()
    w.change_filter(0, {"radius": 1.0})
    w.wait()
    w.select(None, "x")
    one = filters.gaussian(x, 1.0)
    got = flat(w)
    assert (got[:, 100:] == x[:, 100:]).all() and np.abs(got[:, :100].astype(int) - one[:, :100]).max() <= 1
    w.add_filter("mosaic")
    w.wait()
    cell = round(document.note_of(layer(w))["filters"][1][1]["cell"])
    assert np.abs(flat(w)[:, :100].astype(int) - filters.mosaic(one, cell)[:, :100]).max() <= 1
    go(w, "Brush", [(50, 50)])
    assert "filters" in w.status.text()
    w.undo()
    assert np.abs(flat(w)[:, :100].astype(int) - one[:, :100]).max() <= 1
    w.to_pixels()
    assert len(w.picture.canvas.layers()) == 1
    go(w, "Brush", [(50, 50)], size=20)
    assert tuple(flat(w)[50, 50, :3]) == (0, 0, 0)


def test_the_newest_filter_setting_wins(make):
    w = make(600, 500)
    x = noise(500, 600, 5)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.add_filter("gaussian")
    for r in (2.0, 9.0, 30.0, 3.0):
        w.change_filter(0, {"radius": r})
    for _ in range(6):
        w.wait()
    assert np.abs(flat(w).astype(int) - filters.gaussian(x, 3.0)).max() <= 1


# ---------------------------------------------------------------- selecting by commands, copying, the whole picture

def test_selection_commands(make):
    w = make()
    w.select_all()
    assert w.picture.selection.mask.sum() == 30000
    w.select_rest()
    assert w.picture.selection is None
    go(w, "Rectangle", [(50, 50), (100, 100)], shape="Rectangle")
    w.select_rest()
    assert w.picture.selection.mask.sum() == 30000 - 2500
    w.select_rest()
    for how, px, low, high in (("grow", 10, 4700, 4900), ("shrink", 10, 890, 910), ("border", 10, 1700, 2300), ("feather", 10, 2490, 2510), ("smooth", 5, 2380, 2500)):
        w.change_selection(how, px)
        w.wait()
        assert low <= w.picture.selection.mask.sum() <= high, (how, w.picture.selection.mask.sum())
        w.undo()
        assert w.picture.selection.mask.sum() == 2500
    w.select(None, "x")
    w.picture.canvas.flood(w.layer, (0, 0.5, 0), 0, 0, 30, 150)
    w.set_colour([0, 0.5, 0])
    w.select_range(20)
    w.wait()
    assert w.picture.selection.box == (0, 0, 30, 150)
    n = w.new_layer()
    w.picture.canvas.put(n, 50, 50, np.full((10, 10, 4), 255, np.uint8))
    w.select_layer_shape(n)
    assert w.picture.selection.box == (50, 50, 10, 10)


def test_copy_cut_paste_between_windows_and_programs(make, app):
    w = make()
    x = noise(150, 200)
    w.picture.canvas.put(w.layer, 0, 0, x)
    go(w, "Rectangle", [(20, 30), (70, 60)], shape="Rectangle")
    w.cut()
    assert (flat(w)[30:60, 20:70, 3] == 0).all() and (flat(w)[:30] == x[:30]).all()
    w.select(None, "x")
    w.paste()
    assert names(w) == ["Pasted", "Background"] and (flat(w) == x).all()
    v = make(0)
    v.paste()
    assert v.picture.size == (50, 30) and (flat(v) == x[30:60, 20:70]).all()
    img = QImage(12, 8, QImage.Format_RGB32)
    img.fill(Qt.red)
    app.clipboard().setImage(img)
    w.paste()
    a = w.picture.canvas.get(w.layer, 0, 0, 200, 150)
    assert a[..., 3].astype(bool).sum() == 96 and tuple(a[75, 100]) == (255, 0, 0, 255)


@pytest.mark.parametrize("how,back", [("right", "left"), ("half", "half"), ("across", "across"), ("down", "down")])
def test_turning_moves_every_pixel_and_comes_back(make, how, back):
    w = make(200, 150)
    w.picture.canvas.put(w.layer, 0, 0, noise(150, 200))
    n = w.new_layer()
    w.picture.canvas.put(n, -20, 100, noise(40, 60, 4))
    go(w, "Rectangle", [(10, 20), (60, 50)], shape="Rectangle")
    w.add_mask()
    w.add_shape({"kind": "rectangle", "box": [100, 10, 150, 30]})
    before, sel = flat(w), w.picture.selection.box
    w.turn(how)
    want = {"right": lambda: np.rot90(before, -1), "half": lambda: np.rot90(before, 2), "across": lambda: before[:, ::-1], "down": lambda: before[::-1]}[how]()
    assert (flat(w) == want).all() and "shape" in document.note_of(layer(w))
    w.turn(back)
    assert (flat(w) == before).all() and w.picture.selection.box == sel
    w.undo()
    w.undo()
    assert (flat(w) == before).all() and w.picture.size == (200, 150)


def test_another_size(make):
    w = make(200, 150)
    yy, xx = np.mgrid[:150, :200].astype(np.float32)
    x = np.dstack([xx, yy, 100 + 50 * np.sin(xx / 9), np.full_like(xx, 255)]).astype(np.uint8)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.change_size(400, 300)
    got = flat(w)
    assert w.picture.size == (400, 300) and (got[..., 3] == 255).all()  # no soft edge round the picture
    back = filters.resample(np.ascontiguousarray(got), 200, 150, "area")
    assert np.abs(back[..., :3].astype(int) - x[..., :3]).max() <= 3
    w.undo()
    w.change_size(100, 75)
    assert (flat(w)[..., 3] == 255).all()
    want = filters.resample(x, 100, 75, "area")
    assert np.abs(flat(w)[..., :3].astype(int) - want[..., :3]).max() <= 3


def test_canvas_size_and_crop_to_selection(make):
    w = make(200, 150)
    x = noise(150, 200)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.resize_canvas(-10, -20, 220, 190)
    assert w.picture.size == (220, 190) and (flat(w)[20:170, 10:210] == x).all() and (flat(w)[:20, :, 3] == 0).all()
    go(w, "Rectangle", [(30, 40), (80, 90)], shape="Rectangle")
    w.crop_to_selection()
    assert w.picture.size == (50, 50) and (flat(w) == x[20:70, 20:70]).all() and w.picture.selection.box == (0, 0, 50, 50)


def test_depth(make):
    w = make(paper=(0.6, 0.4, 0.2))
    go(w, "Shape", [(50, 50), (100, 100)], kind="Rectangle")
    before = flat(w)
    for bits in (16, 32, 8):
        w.change_depth(bits)
        w.wait()
        p = w.picture
        assert p.bits == bits and p.linear == (bits == 32), w.status.text()
        x = document.encoded(p, p.flat(), 8)
        assert np.abs(x.astype(int) - before).max() <= 1


def test_light_pictures_are_shown_with_the_curve(make):
    w = make(bits=32, paper=(0.5, 0.5, 0.5))
    assert w.picture.linear
    out = np.zeros((1, 1, 4), np.uint8)
    w.picture.canvas.show(0, 5, 5, out)
    assert out[0, 0, 0] == 188  # 0.5 of the light
    w.set_colour([0.5, 0.5, 0.5])
    go(w, "Brush", [(50, 50)], size=20, hardness=100)
    w.picture.canvas.show(0, 50, 50, out)
    assert abs(int(out[0, 0, 0]) - 128) <= 1


def test_closing_after_a_copy_ends_well():
    """What was copied is let go before Python is: it used to crash the program at its end."""
    code = ("from PySide6.QtWidgets import QApplication\napp = QApplication([])\nfrom latheport.photo import window as W\n"
            "w = W.PhotoWindow()\nw.new(50, 50)\nassert w.copy()\nw.dirty = False\nw.close()\napp.processEvents()\n")
    done = subprocess.run([sys.executable, "-c", code], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------- files

@pytest.mark.parametrize("ext", ["lpphoto", "psd", "png"])
def test_open_change_save_open(make, tmp_path, ext):
    w = make()
    go(w, "Brush", [(50, 50), (100, 80)], size=20)
    w.new_layer()
    w.set_colour([0, 0, 1])
    go(w, "Brush", [(100, 100)], size=40)
    go(w, "Text", [(20, 120)])
    w.add_adjustment("brightness")
    w.change_adjustment({"brightness": 20})
    path = tmp_path / f"a.{ext}"
    saved = flat(w)
    w.save(str(path))
    w.use_layer(w.picture.canvas.layers()[0]["id"])
    go(w, "Brush", [(150, 20)], size=10)  # it goes on meanwhile
    w.wait()
    assert path.exists() and w.dirty, w.status.text()
    v = make(0)
    v.open(str(path))
    v.wait()
    assert v.picture.size == (200, 150), v.status.text()
    assert np.abs(flat(v).astype(int) - saved).max() <= 1  # the picture as it was when Save was chosen
    assert names(v) == (["Background"] if ext == "png" else names(w))
    if ext == "lpphoto":
        assert "text" in document.note_of(next(n for n, _ in v.picture.layers() if n["name"] == "Text"))


def test_styles_and_filters_stay_editable_in_the_own_file(make, tmp_path):
    w = make()
    x = noise(150, 200, 5)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.add_filter("gaussian")
    w.wait()
    w.add_shape({"kind": "ellipse", "box": [50, 50, 100, 100]})
    go(w, "Move", [(75, 75), (85, 95)])
    w.add_style("shadow")
    before = flat(w)
    w.save(str(tmp_path / "a.lpphoto"))
    w.wait()
    v = make(0)
    v.open(str(tmp_path / "a.lpphoto"))
    v.wait()
    assert (flat(v) == before).all() and names(v) == names(w)
    v.change_drawn("shape", {"fill": [1.0, 0.0, 0.0]})
    assert tuple(flat(v)[95, 85, :3]) == (255, 0, 0)
    v.remove_style("shadow")
    v.use_layer(next(n["id"] for n, _ in v.picture.layers() if n["name"] == "Background"))
    v.remove_filter(0)
    v.wait()
    assert (flat(v)[:40] == x[:40]).all()


def test_a_picture_that_cant_be_opened_is_said(make, tmp_path):
    (tmp_path / "bad.png").write_bytes(b"no picture")
    w = make(0)
    w.open(str(tmp_path / "bad.png"))
    w.wait()
    assert w.picture is None and w.status.text()
    w.new(50, 50)
    w.place_file(str(tmp_path / "bad.png"))
    w.wait()
    assert names(w) == ["Background"] and not w._busy


def test_a_picture_put_in_as_a_layer(make, tmp_path):
    from PIL import Image
    Image.new("RGB", (40, 20), (255, 0, 0)).save(tmp_path / "Red.png")
    w = make(bits=16)
    w.place_file(str(tmp_path / "Red.png"))
    w.wait()
    assert names(w) == ["Red", "Background"] and tuple(flat(w)[75, 100]) == (65535, 0, 0, 65535) and (flat(w)[..., 1] == 0).sum() == 800


# ---------------------------------------------------------------- the view and the window

def test_the_view_shows_the_picture_where_it_says(make, app):
    w = make(200, 150)
    x = np.full((150, 200, 4), 255, np.uint8)
    x[40:60, 100:130] = (255, 0, 0, 255)
    w.picture.canvas.put(w.layer, 0, 0, x)
    w.changed()
    v = w.view
    w.use_tool(w.tools["Move"])
    for zoom in (0.5, 1.0, 1.5, 4.0):
        v.zoom_to(zoom)
        app.processEvents()
        img = v.grab().toImage()
        seen = 0
        for px, py, red in ((115, 50, True), (102, 42, True), (96, 50, False), (115, 36, False), (134, 50, False)):
            at = v.to_view(QPointF(px + 0.5, py + 0.5))
            if 0 <= at.x() < v.width() - 1 and 0 <= at.y() < v.height() - 1:
                c = img.pixelColor(round(at.x() * v.dpr), round(at.y() * v.dpr))
                assert (c.red() > 200 and c.green() < 90) == red, (zoom, px, py, c.name())
                seen += 1
        assert seen
        there = v.to_picture(v.to_view(QPointF(12.5, 33.25)))
        assert abs(there.x() - 12.5) < 1e-6 and abs(there.y() - 33.25) < 1e-6


def test_the_mouse_paints(make):
    w = make(200, 150)
    w.use_tool(w.tools["Brush"])
    w.tools["Brush"].v.update(size=20, hardness=100)
    v = w.view
    a = v.to_view(QPointF(50, 50)).toPoint()
    QTest.mousePress(v, Qt.LeftButton, NONE, a)
    QTest.mouseRelease(v, Qt.LeftButton, NONE, a)
    assert tuple(flat(w)[50, 50, :3]) == (0, 0, 0) and steps(w) == 1


def test_commands_know_when_they_can(make):
    w = make(0)
    w._enable()
    on = {k for k, (a, _) in w.actions_.items() if a.isEnabled()}
    assert on == {"New…", "Open…", "Close", "Paste"}
    w.new(50, 50)
    w._enable()
    assert w.actions_["Transform"][0].isEnabled() and not w.actions_["Feather…"][0].isEnabled() and not w.actions_["Undo"][0].isEnabled()
    go(w, "Brush", [(10, 10)])
    w._enable()
    assert w.actions_["Undo"][0].isEnabled() and w.actions_["Undo"][0].text() != "Undo"
    keys = [a.shortcut().toString() for a, _ in w.actions_.values() if not a.shortcut().isEmpty()]
    assert len(keys) == len(set(keys))


def test_hidden_layers_and_adjustments_arent_painted_on(make):
    w = make()
    w.toggle_shown(w.layer)
    go(w, "Brush", [(50, 50)])
    assert "hidden" in w.status.text()
    w.toggle_shown(w.layer)
    w.add_adjustment("invert")
    go(w, "Brush", [(50, 50)])
    assert "no pixels" in w.status.text() and (flat(w)[..., 0] == 0).all()


def test_a_random_hand_breaks_nothing(make):
    """Many commands in any order; undoing all of them gives the first picture back."""
    w = make(160, 120)
    w.picture.canvas.keep_steps(1000)
    first = flat(w)
    rng = np.random.default_rng(11)

    def at():
        return tuple(float(v) for v in rng.integers(-10, 150, 2))
    acts = {
        "brush": lambda: go(w, "Brush", [at(), at()], size=int(rng.integers(1, 60))), "eraser": lambda: go(w, "Eraser", [at(), at()], size=20),
        "rectangle": lambda: go(w, "Rectangle", [at(), at()]), "lasso": lambda: go(w, "Lasso", [at() for _ in range(5)], kind="Freehand"),
        "wand": lambda: go(w, "Wand", [at()]), "move": lambda: go(w, "Move", [at(), at()]), "gradient": lambda: go(w, "Gradient", [at(), at()]),
        "fill": lambda: go(w, "Fill", [at()]), "heal": lambda: go(w, "Heal", [at()], size=15), "shape": lambda: go(w, "Shape", [at(), at()]),
        "text": lambda: go(w, "Text", [at()]), "new": lambda: w.new_layer(), "duplicate": lambda: w.duplicate(), "group": lambda: w.group(),
        "ungroup": lambda: w.ungroup(), "merge": lambda: w.merge_down(), "delete": lambda: w.delete_layers(), "mask": lambda: w.add_mask("all"),
        "unmask": lambda: layer(w)["mask"] and w.drop_mask(), "clip": lambda: w.toggle_clip(), "up": lambda: w.step_layer(1), "down": lambda: w.step_layer(-1),
        "shadow": lambda: w.add_style("shadow"), "hue": lambda: w.add_adjustment("hue"), "opacity": lambda: w.change_layer("Opacity", opacity=float(rng.random())),
        "pixels": lambda: w.to_pixels(), "filter": lambda: w.add_filter("gaussian"), "turn": lambda: w.turn("right"), "none": lambda: w.select(None, "x"),
        "rest": lambda: w.select_rest(), "erase": lambda: w.erase(), "flood": lambda: w.fill_with(0), "undo": lambda: w.undo(), "redo": lambda: w.redo(),
        "size": lambda: w.change_size(120, 100), "canvas": lambda: w.resize_canvas(5, 5, 140, 130), "copy": lambda: w.copy(), "paste": lambda: w.paste(),
    }
    did = []
    for i in range(300):
        if w.layer is None:
            w.new_layer()
        name = list(acts)[int(rng.integers(len(acts)))]
        did.append(name)
        try:
            acts[name]()
            w.wait()
        except Exception as e:
            raise AssertionError(f"step {i}: {did[-12:]}") from e
        rows = [n for n, _ in w.picture.layers()]
        ids = {n["id"] for n in rows}
        for n in rows:  # no shadow without its layer
            note = document.note_of(n)
            assert "made" not in note or note["made"]["of"] in ids, did[-12:]
        if i % 10 == 0:
            if len(rows) > 14:
                w.flatten()
            w._refresh()
            own = [n["id"] for n, _ in w.picture.layers() if '"made"' not in n["note"]]
            if own:
                w.use_layer(own[int(rng.integers(len(own)))])
    w._refresh()
    while w.picture.undo() is not None:
        pass
    assert (flat(w) == first).all()


# ---------------------------------------------------------------- how it is opened

def test_the_app_opens_it_on_a_picture(make, tmp_path):
    from PIL import Image

    from latheport import gui, instance
    Image.new("RGB", (40, 20), (255, 0, 0)).save(tmp_path / "Red.png")
    assert instance.MODES["--photo"] == "photo" and instance.parse_message(f"--photo\n{tmp_path / 'Red.png'}") == ([tmp_path / "Red.png"], "photo")
    w = gui.Window.open_photo(None, str(tmp_path / "Red.png"))
    try:
        w.wait()
        assert isinstance(w, W.PhotoWindow) and w.isVisible() and w.picture.size == (40, 20)
        v = gui.Window.open_photo(None)
        assert v is not w and v.picture is None
        v.close()
    finally:
        w.close()
