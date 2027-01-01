"""The video editor's scopes (latheport/video/scopes.py): exact small pictures, the speed, and the panel in both themes."""

from __future__ import annotations

import time

import numpy as np
import pytest

from latheport import theme
from latheport.video import scopes


def plain(r, g, b, h=4, w=6):
    a = np.empty((h, w, 4), np.uint8)
    a[...] = (b, g, r, 255)
    return a


def ground(a):
    return np.array([scopes.GROUND[2], scopes.GROUND[1], scopes.GROUND[0], 255], np.uint8)


def lit(a):
    """Where a picture differs from the ground."""
    return (a != ground(a)).any(axis=2)


@pytest.mark.parametrize(("rgb", "want"), [((0, 0, 0), 0), ((255, 255, 255), 255), ((255, 0, 0), 54), ((0, 255, 0), 182),
                                           ((0, 0, 255), 18), ((128, 128, 128), 128), ((10, 200, 90), 152)])
def test_luma_is_bt709_of_the_coded_values(rgb, want):
    a = plain(*rgb, h=1, w=1)
    assert int(scopes.luma(a[..., 2], a[..., 1], a[..., 0])[0, 0]) == want
    assert abs(want - (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2])) <= 0.6


@pytest.mark.parametrize(("level", "row"), [(255, 0), (0, 100), (128, 50), (64, 75), (1, 100)])
def test_waveform_puts_a_level_on_its_row_with_100_percent_at_the_top(level, row):
    c = scopes.waveform_counts(plain(level, level, level), 6, 101)
    assert c.shape == (101, 6)
    assert (c[row] == 4).all()
    assert c.sum() == 24


def test_waveform_columns_follow_the_picture_wider_or_narrower_than_the_scope():
    a = plain(0, 0, 0, h=2, w=8)
    a[:, 4:, :3] = 255
    for w in (2, 4, 8, 16):
        c = scopes.waveform_counts(a, w, 11)
        half = w // 2
        assert (c[10, :half] > 0).all() and (c[0, half:] > 0).all(), w
        assert c[0, :half].sum() == 0 and c[10, half:].sum() == 0, w


def test_waveform_counts_every_pixel_once_when_the_scope_is_narrower():
    a = np.random.default_rng(3).integers(0, 256, (20, 64, 4), dtype=np.uint8)
    c = scopes.waveform_counts(a, 16, 64)
    assert c.sum() == 20 * 64
    assert (c.sum(axis=0) == 20 * 4).all()


def test_parade_has_red_green_and_blue_in_their_thirds():
    c = scopes.parade_counts(plain(255, 128, 0, h=3, w=9), 9, 21)
    assert [x.shape for x in c] == [(21, 3)] * 3
    assert (c[0][0] == 9).all() and c[0].sum() == 27 and (c[1][10] == 9).all() and (c[2][20] == 9).all()
    for a in (scopes.parade(plain(255, 0, 0), 9, 21), scopes.parade(plain(255, 0, 0), 10, 21)):
        mark = lit(a)
        w = a.shape[1]
        third = [w // 3 + (i < w % 3) for i in range(3)]
        assert mark[0, :third[0]].all() and mark[20, third[0]:].all() and not mark[0, third[0]:].any(), w
        assert a[0, 0, 2] > 200 > a[0, 0, 1]  # a red trace, in the red third


def test_parade_widths_add_up_to_the_width_asked_for():
    a = np.random.default_rng(1).integers(0, 256, (30, 50, 4), dtype=np.uint8)
    for w in (3, 4, 5, 100, 101, 102):
        assert scopes.parade(a, w, 20).shape == (20, w, 4)


def test_vectorscope_puts_grey_in_the_middle_and_the_primaries_where_the_standard_has_them():
    side = 256
    c = scopes.vector_counts(plain(128, 128, 128), side)
    y, x = np.argwhere(c)[0]
    assert c.sum() == 24 and c[y, x] == 24 and abs(x - 127.5) <= 1 and abs(y - 127.5) <= 1
    for name, (r, g, b) in {"R": (255, 0, 0), "G": (0, 255, 0), "B": (0, 0, 255), "C": (0, 255, 255), "M": (255, 0, 255),
                            "Y": (255, 255, 0)}.items():
        c = scopes.vector_counts(plain(r, g, b), side)
        y, x = np.argwhere(c)[0]
        # the formulas written out by hand: Cb = (B - Y) / 1.8556, Cr = (R - Y) / 1.5748, over 0..1
        yy = 0.2126 * r / 255 + 0.7152 * g / 255 + 0.0722 * b / 255
        cb, cr = (b / 255 - yy) / 1.8556, (r / 255 - yy) / 1.5748
        assert abs(x - (cb + 0.5) * 255) <= 1.0, name
        assert abs(y - (0.5 - cr) * 255) <= 1.0, name


def test_vector_targets_lie_in_the_directions_of_the_colours():
    side = 201
    mid = (side - 1) / 2
    angle = {}
    for name in "RYGCBM":
        x, y = scopes.target_at(name, side)
        angle[name] = np.degrees(np.arctan2(mid - y, x - mid)) % 360
    assert {k: round(v) for k, v in angle.items()} == {"R": 103, "Y": 175, "G": 230, "C": 283, "B": 355, "M": 50}
    x, y = scopes.target_at("R", side, 1.0)
    assert abs(y) < 1e-9  # a primary at 100 % is on the edge
    assert scopes.target_at("R", side)[1] > y + 10  # at 75 % it is inside


def test_vectorscope_picture_is_a_square_in_the_middle_of_the_asked_size():
    a = scopes.vectorscope(plain(255, 0, 0, h=8, w=8), 80, 50)
    assert a.shape == (50, 80, 4)
    mark = lit(a)
    assert mark.sum() == 1 and not mark[:, :15].any() and not mark[:, 65:].any()
    assert mark[:, 15:65].any()
    x = np.argwhere(mark)[0]
    assert x[0] <= 1  # red's Cr is the highest of the primaries, at the top


def test_histogram_counts_each_code_and_the_luma():
    a = plain(10, 20, 30, h=2, w=3)
    c = scopes.histogram_counts(a)
    assert c.shape == (4, 256)
    assert c[0, 10] == c[1, 20] == c[2, 30] == 6 and c.sum() == 24
    assert c[3, int(scopes.luma(a[..., 2], a[..., 1], a[..., 0])[0, 0])] == 6


def test_histogram_picture_stands_over_the_codes_present_and_keeps_clipping_in_bounds():
    a = np.concatenate([plain(0, 0, 255, h=10, w=10), plain(255, 255, 255, h=10, w=10), plain(100, 100, 100, h=10, w=10)], axis=1)
    p = scopes.histogram(a, 256, 40)
    mark = lit(p)
    assert mark[:, 0].any() and mark[:, 255].any() and mark[:, 100].any() and not mark[:, 50].any() and not mark[:, 200].any()
    assert mark[0, 100] and not mark[0, 50]  # the code that is most there is as tall as the scope
    assert p[39, 0, 2] > p[39, 0, 0] - 1 and p[39, 255, 0] > p[39, 0, 0]  # red and green stand at 0, all three at 255
    assert p.shape == (40, 256, 4)
    assert (scopes.histogram(plain(5, 5, 5, h=1, w=1), 30, 10)[..., 3] == 255).all()


def test_every_scope_gives_the_size_asked_for_a_dark_ground_and_survives_tiny_sizes():
    a = np.random.default_rng(2).integers(0, 256, (27, 48, 4), dtype=np.uint8)
    for name, f in scopes.SCOPES.items():
        for w, h in ((1, 1), (2, 3), (3, 2), (64, 40), (301, 123)):
            p = f(a, w, h)
            assert p.shape == (h, w, 4) and p.dtype == np.uint8 and (p[..., 3] == 255).all(), (name, w, h)
        p = f(a, 200, 100)
        assert p[0, 0, :3].max() < 40, name  # a corner nothing reaches: dark
        assert p[..., :3].max() > 150, name  # the traces are bright


def test_a_picture_that_is_not_bgra_8_bit_is_refused():
    for bad in (np.zeros((4, 4, 3), np.uint8), np.zeros((4, 4, 4), np.float32), np.zeros((4, 4), np.uint8)):
        with pytest.raises(ValueError, match="uint8"):
            scopes.waveform(bad, 8, 8)


def test_a_black_picture_and_a_white_one_look_different_and_the_trace_lies_on_the_edge_rows():
    black = scopes.waveform(plain(0, 0, 0), 20, 50)
    white = scopes.waveform(plain(255, 255, 255), 20, 50)
    assert lit(black)[49].all() and lit(black).sum() == 20
    assert lit(white)[0].all() and lit(white).sum() == 20


def test_each_scope_reads_a_480_by_270_picture_in_under_6_ms():
    a = np.random.default_rng(1).integers(0, 256, (270, 480, 4), dtype=np.uint8)  # noise: the most cells in use
    for name, f in scopes.SCOPES.items():
        f(a, 512, 256)
        best = min(_took(f, a) for _ in range(15))
        assert best < 6e-3, (name, best)


def _took(f, a):
    t = time.perf_counter()
    f(a, 512, 256)
    return time.perf_counter() - t


def test_a_big_picture_is_read_a_few_rows_at_a_time_and_stays_quick():
    a = np.random.default_rng(1).integers(0, 256, (2160, 3840, 4), dtype=np.uint8)
    for name, f in scopes.SCOPES.items():
        f(a, 512, 256)
        assert min(_took(f, a) for _ in range(5)) < 25e-3, name


# ---- the panel

@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


def bars():
    a = np.zeros((270, 480, 4), np.uint8)
    a[..., 3] = 255
    cols = [(255, 255, 255), (191, 191, 0), (0, 191, 191), (0, 191, 0), (191, 0, 191), (191, 0, 0), (0, 0, 191), (0, 0, 0)]
    for i, (r, g, b) in enumerate(cols):
        a[:, i * 60:(i + 1) * 60, :3] = (b, g, r)
    return a


@pytest.fixture
def themes():
    was = dict(theme.THEME)
    yield
    theme.THEME.clear()
    theme.THEME.update(was)


def grab(panel, t):
    theme.THEME.update(t)
    panel.setStyleSheet(panel.style_for(t))
    panel.resize(420, 300)
    return panel.grab().toImage()


def pixel(img, x, y):
    c = img.pixelColor(x, y)
    return c.red(), c.green(), c.blue()


def test_the_panel_draws_every_scope_in_both_themes_with_a_dark_ground(app, themes):
    panel = scopes.ScopesPanel()
    panel.set_picture(bars())
    grabs = {}
    for look, t in (("dark", theme.DARK), ("light", theme.LIGHT)):
        for name in scopes.SCOPES:
            panel.choice.setCurrentText(name)
            img = grab(panel, t)
            grabs[look, name] = img
    for (look, name), img in grabs.items():
        box = panel.plot.geometry()
        inside = pixel(img, box.left() + 80, box.top() + 20)  # past the labels, in the scope
        assert max(inside) < 90, (look, name, inside)  # dark in both
    for name in scopes.SCOPES:
        d, l = grabs["dark", name], grabs["light", name]
        a, b = np.array([[pixel(d, x, y) for x in range(0, 420, 7)] for y in range(0, 300, 7)]), \
            np.array([[pixel(l, x, y) for x in range(0, 420, 7)] for y in range(0, 300, 7)])
        assert (a != b).any(), name  # the surroundings follow the theme


def test_the_vectorscope_panel_marks_the_six_targets_and_the_skin_line(app, themes):
    panel = scopes.ScopesPanel()
    panel.set_picture(bars())
    panel.choice.setCurrentText("Vectorscope")
    img = grab(panel, theme.DARK)
    plot = panel.plot
    box_w, box_h = plot.width() - 28 - 6, plot.height() - 12
    x, y, side = scopes.vector_box(box_w, box_h)
    origin = plot.mapTo(panel, plot.rect().topLeft())
    ox, oy = origin.x() + 28 + x, origin.y() + 6 + y
    for name in "RGBCMY":
        tx, ty = scopes.target_at(name, side)
        size = max(7.0, side / 18)
        corner = (round(ox + tx - size / 2), round(oy + ty))  # the left side of the target's box
        hits = max(max(pixel(img, corner[0] + dx, corner[1] + dy)) for dx in (-1, 0, 1) for dy in (-2, 0, 2))
        assert hits > 80, name
    plain_img = grab(panel, theme.DARK)
    assert plain_img == img
    skin = (round(ox + (side - 1) / 2 + 0.4 * side * np.cos(np.radians(scopes.SKIN))),
            round(oy + (side - 1) / 2 - 0.4 * side * np.sin(np.radians(scopes.SKIN))))
    assert max(pixel(img, *skin)) > 40  # dashed: look around the point
    near = [pixel(img, skin[0] + dx, skin[1] + dy) for dx in range(-2, 3) for dy in range(-2, 3)]
    assert any(p[0] > p[2] + 20 for p in near)  # the warm line


def test_the_panel_keeps_its_own_copy_and_redraws_for_the_next_picture(app):
    panel = scopes.ScopesPanel()
    a = bars()
    panel.set_picture(a)
    a[...] = 0
    a[..., 3] = 255
    first = panel.grab().toImage()
    panel.set_picture(a)
    second = panel.grab().toImage()
    assert first != second
    panel.set_picture(None)
    assert panel.grab().toImage() != first  # nothing to show: an empty scope, not an error


def test_the_style_names_the_theme_colours(app):
    s = scopes.ScopesPanel().style_for(theme.LIGHT)
    assert theme.LIGHT["surface"] in s and theme.LIGHT["border"] in s
    assert s != scopes.ScopesPanel().style_for(theme.DARK)
