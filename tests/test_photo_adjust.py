"""The photo editor's adjustments (latheport/photo/adjust.py): what each kind turns into, worked out by hand, its
Photoshop blocks, the LUT files, and hostile input. The canvas is used where pixport_native has it."""

import base64
import importlib
import itertools
import json
import os
import struct
import time
from pathlib import Path

import numpy as np
import pytest

A = importlib.import_module(os.environ.get("LATHEPORT_ADJUST_MODULE", "latheport.photo.adjust"))

try:
    import pixport_native
    Canvas = getattr(pixport_native, "Canvas", None)
except ImportError:  # pragma: no cover
    Canvas = None
needs_canvas = pytest.mark.skipif(Canvas is None, reason="pixport_native has no Canvas")

GRID = np.linspace(0.0, 1.0, 4097)


# ---------------------------------------------------------------- an evaluator written apart from the module

def tetra(cube, rgb):
    n = cube.shape[0]
    at = np.clip(rgb, 0, 1) * (n - 1)
    base = np.minimum(at.astype(int), n - 2)
    part = at - base
    order = np.argsort(-part, axis=1, kind="stable")
    rows = np.arange(len(rgb))
    p = np.take_along_axis(part, order, 1)
    cur = base.copy()
    out = (1 - p[:, :1]) * cube[cur[:, 2], cur[:, 1], cur[:, 0]]
    for k in range(3):
        cur[rows, order[:, k]] += 1
        w = p[:, k] - (p[:, k + 1] if k < 2 else 0)
        out = out + w[:, None] * cube[cur[:, 2], cur[:, 1], cur[:, 0]]
    return out


def ev(result, rgb):
    """What the canvas does with an engine result, in NumPy (as a float64 (N, 3) array)."""
    kind, v = result
    rgb = np.atleast_2d(np.asarray(rgb, float))
    if kind == "matrix":
        m = np.array(v, float).reshape(3, 4)
        return np.clip(rgb @ m[:, :3].T + m[:, 3], 0, 1)
    if kind == "tables":
        return np.stack([np.interp(np.clip(rgb[:, c], 0, 1), GRID, v[c]) for c in range(3)], -1)
    if kind == "mapped":
        return ev(("tables", v[1]), ev(("matrix", v[0]), rgb))
    if kind == "cube":
        return tetra(np.asarray(v, float), rgb)
    if kind == "hsl":
        return np.clip(A._hsl(rgb, *[np.array(x) for x in v]), 0, 1)
    raise AssertionError(kind)


def px(kind, params, *rgbs):
    return ev(A.engine(kind, params), rgbs)


def P(kind, **kw):
    return {**A.defaults(kind), **kw}


def level(v):
    return round(float(v) * 255)


def srgb(lin):
    return 12.92 * lin if lin <= 0.0031308 else 1.055 * lin ** (1 / 2.4) - 0.055


def close(a, b, tol=1e-6):
    np.testing.assert_allclose(a, b, atol=tol)


RNG = np.random.default_rng(7)
SAMPLES = np.vstack([RNG.random((300, 3)), [[0, 0, 0], [1, 1, 1], [1, 0, 0], [0, 1, 0], [0, 0, 1], [.5, .5, .5]]])


# ---------------------------------------------------------------- the table of kinds

def test_kinds_are_in_photoshops_menu_order_and_have_valid_fields():
    assert list(A.KINDS) == ["brightness", "levels", "curves", "exposure", "vibrance", "hue", "balance", "black_white",
                             "photo_filter", "mixer", "lut", "invert", "posterise", "threshold", "gradient_map", "selective"]
    for key, k in A.KINDS.items():
        assert k.title and isinstance(k.fields, tuple)
        for f in k.fields:
            assert f.low < f.high and f.low <= f.default <= f.high and f.step > 0, (key, f.name)
        assert len({f.name for f in k.fields}) == len(k.fields)


def test_defaults_are_json_and_survive_clean_unchanged():
    import json
    for key in A.KINDS:
        d = A.defaults(key)
        assert json.loads(json.dumps(d)) == d
        assert A.clean(key, d) == d, key
        assert A.defaults(key) is not A.defaults(key)


@pytest.mark.parametrize("kind", ["brightness", "levels", "curves", "exposure", "vibrance", "hue", "balance", "mixer",
                                  "lut", "selective"])
def test_default_params_change_nothing(kind):
    got = px(kind, A.defaults(kind), *SAMPLES)
    tol = 1e-3 if A.engine(kind, A.defaults(kind))[0] == "cube" else 1e-6
    close(got, SAMPLES, tol)


def test_photo_filter_with_no_density_changes_nothing():
    for keep in (True, False):
        close(px("photo_filter", P("photo_filter", density=0, preserve_luminosity=keep), *SAMPLES), SAMPLES)


def test_engine_kinds_match_what_each_adjustment_can_be():
    want = {"brightness": "tables", "levels": "tables", "curves": "tables", "exposure": "tables", "vibrance": "matrix",
            "hue": "hsl", "balance": "tables", "black_white": "cube", "photo_filter": "cube", "mixer": "matrix",
            "lut": "cube", "invert": "matrix", "posterise": "tables", "threshold": "mapped", "gradient_map": "mapped",
            "selective": "matrix"}
    for k, w in want.items():
        assert A.engine(k, A.defaults(k))[0] == w, k
    assert A.engine("vibrance", P("vibrance", vibrance=10))[0] == "cube"
    assert A.engine("hue", P("hue", colourise=True))[0] == "cube"
    assert A.engine("hue", P("hue", ranges={"reds": {"hue": 5}}))[0] == "cube"
    assert A.engine("vibrance", P("vibrance", saturation=10))[0] == "cube"
    assert A.engine("hue", P("hue", ranges={"reds": {"window": [1, 2, 3, 4]}}))[0] == "hsl"  # a range that does nothing
    assert A.engine("photo_filter", P("photo_filter", density=0))[0] == "matrix"
    assert A.engine("selective", P("selective", reds_cyan=5))[0] == "cube"


def test_engine_shapes_and_speed():
    for k in A.KINDS:
        p = A.defaults(k)
        if k in ("vibrance", "balance", "selective"):
            p = P(k, **{A.KINDS[k].fields[0].name: 20})
        if k == "hue":
            p["colourise"] = True
        ms = 1e9
        for _ in range(3):  # the best of three: one alone also measures whatever else the machine is doing
            t = time.perf_counter()
            kind, v = A.engine(k, p)
            ms = min(ms, (time.perf_counter() - t) * 1000)
        assert ms < (60 if kind == "cube" else 5), (k, ms)  # the brief's 30 ms has room on a busy machine
        if kind == "tables":
            assert v.shape == (3, 4097) and v.dtype == np.float32 and v.min() >= 0 and v.max() <= 1
        elif kind == "matrix":
            assert len(v) == 12 and all(isinstance(x, float) for x in v)
        elif kind == "mapped":
            assert len(v[0]) == 12 and v[1].shape == (3, 4097)
        elif kind == "cube":
            assert v.shape == ((2,) * 3 if k == "lut" else (33,) * 3) + (3,) and v.dtype == np.float32 and v.flags.c_contiguous
            assert v.min() >= 0 and v.max() <= 1
        else:
            assert kind == "hsl" and len(v) == 3


# ---------------------------------------------------------------- brightness, levels, curves, exposure

def test_brightness_by_hand():
    old = {"legacy": True}
    close(px("brightness", P("brightness", brightness=51, **old), [0.3] * 3), [[0.5] * 3], 2e-4)
    close(px("brightness", P("brightness", contrast=-50, **old), [1.0] * 3), [[(127 + 64) / 255] * 3], 1e-6)  # half as far from 127
    close(px("brightness", P("brightness", contrast=50, brightness=10, **old), [100 / 255] * 3), [[(127 - 2 * 17) / 255] * 3], 2e-4)
    close(px("brightness", P("brightness", contrast=-50, brightness=10, **old), [100 / 255] * 3), [[(127 - 13.5 + 10) / 255] * 3], 2e-4)
    close(px("brightness", P("brightness", brightness=-150, **old), [0.2] * 3), [[0.0] * 3])  # clamped, not wrapped
    close(px("brightness", P("brightness", contrast=100, **old), [126 / 255] * 3, [128 / 255] * 3), [[0] * 3, [1] * 3], 1e-6)  # a hard step
    # the newer curves keep black and white where they are
    for b, c in ((150, 0), (-150, 0), (0, 100), (0, -50), (70, 40)):
        close(px("brightness", P("brightness", brightness=b, contrast=c), [0] * 3, [1] * 3), [[0] * 3, [1] * 3], 1e-3)
    assert [level(v) for v in px("brightness", P("brightness", brightness=60), [64 / 255, 128 / 255, 192 / 255])[0]] == [93, 179, 232]


def test_brightness_between_the_measured_settings():
    """Each measured curve is taken out and found again from its neighbours, on average within 2.5 levels."""
    for name, table, most in (("_BRIGHT", A._BRIGHT, 2.5), ("_CONTRAST", A._CONTRAST, 0.3)):
        keys = sorted(table)
        for k in keys[1:-1]:
            left = A._between({q: v for q, v in table.items() if q != k}, k)
            assert np.abs(left - table[k]).mean() <= most, (name, k)
            assert (A._between(table, k) == table[k]).all()


def test_brightness_sliders_are_monotone():
    xs = np.array([[0.1] * 3, [0.4] * 3, [0.6] * 3, [0.9] * 3])
    prev = None
    for b in range(-150, 151, 5):
        out = px("brightness", P("brightness", brightness=b), *xs)
        t = A.engine("brightness", P("brightness", brightness=b))[1][0]
        assert (np.diff(t) >= -1e-6).all()  # a curve stays monotone in x
        if prev is not None:
            assert (out >= prev - 1e-7).all()
        prev = out
    prev = None
    for c in range(-50, 101, 10):
        out = px("brightness", P("brightness", contrast=c), *xs)
        if prev is not None:
            assert out[0, 0] <= prev[0, 0] + 1e-7 and out[3, 0] >= prev[3, 0] - 1e-7  # darks darker, lights lighter
        prev = out


def test_levels_by_hand():
    lv = P("levels", in_black=51, in_white=204)
    # the tables have a point every 1/4096, so a kink between two of them is rounded off by up to 1e-4
    close(px("levels", lv, [0.2] * 3, [0.5] * 3, [0.8] * 3), [[0] * 3, [0.5] * 3, [1] * 3], 1e-4)
    close(px("levels", P("levels", gamma=2.0), [0.25] * 3), [[0.5] * 3], 1e-6)  # t^(1/2)
    close(px("levels", P("levels", out_white=128), [1.0] * 3), [[128 / 255] * 3], 1e-6)
    close(px("levels", P("levels", out_black=255, out_white=0), [0.25] * 3), [[0.75] * 3], 1e-6)  # may invert


def test_levels_channel_runs_before_the_master():
    p = P("levels", out_white=204, r={"in_white": 128})
    got = px("levels", p, [64 / 255, 64 / 255, 1])
    close(got, [[0.5 * 0.8, 64 / 255 * 0.8, 0.8]], 1e-3)
    p = P("levels", gamma=2.0, g={"out_white": 128})
    close(px("levels", p, [1, 1, 1]), [[1, (128 / 255) ** 0.5, 1]], 1e-6)


def test_levels_rules():
    with pytest.raises(ValueError):
        A.clean("levels", {"in_black": 200, "in_white": 100})
    with pytest.raises(ValueError):
        A.clean("levels", {"in_black": 253, "in_white": 2})
    with pytest.raises(ValueError):
        A.clean("levels", {"in_black": 100, "in_white": 100})
    c = A.clean("levels", {"gamma": 99, "in_black": -5, "out_white": 900})
    assert c["gamma"] == 9.99 and c["in_black"] == 0 and c["out_white"] == 255
    with pytest.raises(ValueError):
        A.clean("levels", {"r": 5})


def test_levels_gamma_and_output_are_monotone():
    prev = None
    for g in (0.2, 0.5, 1, 2, 5, 9):
        out = px("levels", P("levels", gamma=g), [0.3] * 3)[0, 0]
        assert prev is None or out > prev
        prev = out
    prev = None
    for w in range(10, 256, 40):
        out = px("levels", P("levels", out_white=w), [0.7] * 3)[0, 0]
        assert prev is None or out > prev
        prev = out


def test_curve_passes_through_its_points_and_is_flat_beyond_them():
    pts = [[0.0, 0.0], [0.25, 0.4], [0.5, 0.8], [1.0, 1.0]]
    got = px("curves", {"points": {"rgb": pts}}, *[[x] * 3 for x, _ in pts])
    close(got[:, 0], [y for _, y in pts], 1e-5)
    got = px("curves", {"points": {"rgb": [[0.25, 0.5], [0.75, 0.5]]}}, [0] * 3, [1] * 3)
    close(got, [[0.5] * 3] * 2, 1e-7)
    close(px("curves", {"points": {"rgb": [[0, 0.2], [1, 0.6]]}}, [0.5] * 3), [[0.4] * 3], 1e-6)  # two points: straight


def test_curve_is_the_natural_spline_worked_out_by_hand():
    # points (0,0) (.5,.8) (1,1): one inner bend m with 2 (.5 + .5) m = 6 (.4 - 1.6), so m = -3.6; half way along the
    # first stretch: (0 + .8) / 2 + ((.5^3 - .5) (0 + m)) .25 / 6 = .4 + .375 * 3.6 / 24 = .45625
    curve = {"points": {"rgb": [[0, 0], [0.5, 0.8], [1, 1]]}}
    close(px("curves", curve, [0.25] * 3, [0.5] * 3, [0.75] * 3), [[0.45625] * 3, [0.8] * 3, [0.95625] * 3], 1e-5)
    # beyond the end points a curve stays level, even where it is steep
    close(px("curves", {"points": {"rgb": [[0.25, 0.2], [0.75, 0.8]]}}, [0] * 3, [1] * 3), [[0.2] * 3, [0.8] * 3], 1e-7)


def test_a_curve_may_overshoot_its_points_but_not_black_and_white():
    out = px("curves", {"points": {"rgb": [[0, 0], [0.4, 0.9], [0.6, 0.9], [1, 1]]}}, [0.5] * 3)
    assert out[0, 0] > 0.92
    t = A.engine("curves", {"points": {"rgb": [[0, 0], [0.3, 1.0], [0.5, 1.0], [0.7, 0], [1, 0]]}})[1]
    assert t.min() == 0 and t.max() == 1


def test_curve_with_the_most_points_goes_through_them_all():
    rng = np.random.default_rng(2)
    pts = [[i / 18, float(v)] for i, v in enumerate(rng.uniform(0.2, 0.8, 19))]
    close(px("curves", {"points": {"rgb": pts}}, *[[x] * 3 for x, _ in pts])[:, 0], [y for _, y in pts], 1e-3)


def test_curve_channels_act_alone_and_the_master_comes_last():
    p = {"points": {"r": [[0, 0], [1, 0.5]]}}
    close(px("curves", p, [1, 1, 1]), [[0.5, 1, 1]])
    p = {"points": {"rgb": [[0.5, 0], [1, 1]], "g": [[0, 0], [1, 0.75]]}}
    close(px("curves", p, [1, 1, 1]), [[1, 0.5, 1]], 1e-6)  # green 1 -> 0.75, which the master takes to 0.5


def test_curve_errors():
    for bad in ([[0, 0]], [[0, 0], [0, 1]], [[0, 0]] * 2, [[i / 30, i / 30] for i in range(20)], [[0, 0], [1]],
                [[0, 0], ["a", 1]], "points", [[0, 0], [float("nan"), 1]]):
        with pytest.raises(ValueError):
            A.clean("curves", {"points": {"rgb": bad}})
    with pytest.raises(ValueError):
        A.clean("curves", {"points": [1]})
    c = A.clean("curves", {"points": {"rgb": [[1.5, -1], [0.5, 0.5]], "other": 3}})
    assert c == {"points": {"rgb": [[0.5, 0.5], [1.0, 0.0]]}}


def test_exposure_by_hand():
    def at(lin):
        return lin ** (1 / 2.2)
    close(px("exposure", P("exposure", exposure=1.0), [at(0.1)] * 3), [[at(0.2)] * 3], 2e-4)
    close(px("exposure", P("exposure", exposure=-2.0), [at(0.4)] * 3), [[at(0.1)] * 3], 2e-4)
    close(px("exposure", P("exposure", offset=0.1), [0] * 3), [[at(0.1)] * 3], 2e-4)
    close(px("exposure", P("exposure", gamma=2.0), [at(0.25)] * 3), [[at(0.5)] * 3], 2e-4)
    close(px("exposure", P("exposure", offset=-0.5), [0.3] * 3), [[0.0] * 3])  # below zero stays at zero


def test_exposure_is_monotone():
    prev = None
    for e in (-4, -2, -1, 0, 1, 2, 4):
        out = px("exposure", P("exposure", exposure=e), [0.3] * 3)[0, 0]
        assert prev is None or out > prev
        prev = out
    prev = None
    for g in (0.3, 0.7, 1, 1.5, 3):
        out = px("exposure", P("exposure", gamma=g), [0.3] * 3)[0, 0]
        assert prev is None or out > prev
        prev = out


# ---------------------------------------------------------------- the colour kinds

def test_saturation_is_in_linear_light():
    grey = srgb(0.288 * 0.2 + 0.712 * 0.5)
    c = [srgb(0.2), srgb(0.5), srgb(0.9)]
    close(px("vibrance", P("vibrance", saturation=-100), c), [[grey] * 3], 3e-3)
    y = 0.288 * 0.2 + 0.712 * 0.5
    close(px("vibrance", P("vibrance", saturation=-50), c), [[srgb(y + (v - y) / 2) for v in (0.2, 0.5, 0.9)]], 3e-3)


def test_vibrance_moves_flat_colours_more_than_vivid_ones():
    got = px("vibrance", P("vibrance", vibrance=100), [1, 0, 0], [0, 0, 1], [0.4] * 3)
    close(got, [[1, 0, 0], [0, 0, 1], [0.4] * 3], 4e-3)  # nothing left to add, and a grey stays
    close(px("vibrance", P("vibrance", vibrance=-100), [0.4] * 3), [[0.4] * 3], 4e-3)

    def wider(c):
        out = px("vibrance", P("vibrance", vibrance=60), c)[0]
        return np.ptp(out) / np.ptp(c)
    assert wider([0.4, 0.45, 0.5]) > 1.15 > wider([0.1, 0.4, 0.9]) > 1
    assert wider([0.4, 0.45, 0.5]) > wider([0.5, 0.45, 0.4]) + 0.05  # skin colours are spared


def test_vibrance_sliders_are_monotone():
    prev = None
    for v in range(-100, 101, 25):
        out = px("vibrance", P("vibrance", vibrance=v), [0.6, 0.5, 0.5])[0]
        spread = out[0] - out[1]
        assert prev is None or spread >= prev - 1e-6
        prev = spread


def test_hue_master_goes_to_the_canvas_hsl():
    assert A.engine("hue", P("hue", hue=90, saturation=50, lightness=-25)) == ("hsl", (0.25, 0.5, -0.25))
    assert A.engine("hue", A.defaults("hue")) == ("hsl", (0.0, 0.0, 0.0))


def test_hue_ranges_by_hand():
    p = P("hue", ranges={"reds": {"saturation": -100}})
    got = px("hue", p, [1, 0, 0], [0, 0, 1], [0.5, 0.5, 0.5])
    close(got, [[0.5] * 3, [0, 0, 1], [0.5] * 3], 2e-3)  # red goes to grey (HSL saturation -1), blue stays
    got = px("hue", P("hue", ranges={"greens": {"hue": 120}}), [0, 1, 0])  # green turned 120 degrees: blue
    close(got, [[0, 0, 1]], 2e-3)
    got = px("hue", P("hue", ranges={"blues": {"lightness": 100}}), [0, 0, 1], [1, 0, 0])
    close(got, [[1, 1, 1], [1, 0, 0]], 2e-3)


def test_a_range_lightens_towards_the_pixels_own_largest_channel():
    p = P("hue", ranges={"reds": {"lightness": 50}})
    close(px("hue", p, [0.8, 0.2, 0.2], [0.2, 0.2, 0.8]), [[0.8, 0.5, 0.5], [0.2, 0.2, 0.8]], 3e-3)
    close(px("hue", P("hue", ranges={"reds": {"lightness": -50}}), [0.8, 0.2, 0.2]), [[0.5, 0.2, 0.2]], 3e-3)


def test_master_and_ranges_together():
    p = P("hue", hue=-120, ranges={"greens": {"hue": 120}})  # both turns: green stays, red goes to blue
    close(px("hue", p, [0, 1, 0], [1, 0, 0]), [[0, 1, 0], [0, 0, 1]], 3e-3)
    p = P("hue", saturation=-50, ranges={"reds": {"saturation": -50}})  # the two gains multiplied: a quarter is left
    close(px("hue", p, [0.9, 0.1, 0.1], [0.1, 0.1, 0.9]), [[0.6, 0.4, 0.4], [0.3, 0.3, 0.7]], 3e-3)


def test_a_colour_ranges_weight():
    def w(h, *window):
        return float(A._window(np.array(float(h)), *window))
    reds = (315, 345, 15, 45)
    assert [w(h, *reds) for h in (0, 345, 15, 30, 330, 45, 315, 180)] == pytest.approx([1, 1, 1, 0.5, 0.5, 0, 0, 0])
    assert [w(h, 30, 50, 70, 80) for h in (40, 60, 75, 90)] == pytest.approx([0.5, 1, 0.5, 0])
    assert w(50, 50, 50, 50, 50) in (0, 1) and np.isfinite(A._window(np.arange(360.0), 10, 10, 20, 20)).all()  # no width at the sides
    got = px("hue", P("hue", ranges={"reds": {"saturation": -100, "window": [195, 225, 255, 285]}}), [0, 0, 1], [1, 0, 0])
    close(got, [[0.5] * 3, [1, 0, 0]], 3e-3)  # the reds moved to where the blues are
    for bad in ([1, 2, 3], "1234", [0, 200, 100, 300], [0, 1, 2, float("nan")]):
        with pytest.raises(ValueError):
            A.clean("hue", {"ranges": {"reds": {"window": bad}}})


def test_colourise_by_hand():
    close(px("hue", P("hue", colourise=True, hue=0, saturation=100), [0.5] * 3), [[1, 0, 0]], 1e-3)
    close(px("hue", P("hue", colourise=True, hue=120, saturation=100), [0.5] * 3), [[0, 1, 0]], 1e-3)
    close(px("hue", P("hue", colourise=True, hue=-120, saturation=100), [0.5] * 3), [[0, 0, 1]], 1e-3)  # 240
    close(px("hue", P("hue", colourise=True, hue=0, saturation=0), [0.3, 0.6, 0.9]), [[0.6] * 3] * 1, 1e-3)  # mid of 0.3, 0.9
    close(px("hue", P("hue", colourise=True, hue=0, saturation=0, lightness=100), [0.2] * 3), [[1.0] * 3], 1e-3)


def test_balance_by_hand():
    plain = {"preserve_luminosity": False}
    close(px("balance", P("balance", midtones_red=100, **plain), [0.25] * 3), [[0.5, 0.25, 0.25]], 1e-4)  # power 1/2
    close(px("balance", P("balance", midtones_red=-100, **plain), [0.5] * 3), [[0.25, 0.5, 0.5]], 1e-4)
    close(px("balance", P("balance", shadows_red=-51, **plain), [0.2] * 3, [1] * 3), [[0, 0.2, 0.2], [1] * 3], 1e-3)  # a black point
    close(px("balance", P("balance", highlights_blue=51, **plain), [0.8] * 3, [0] * 3), [[0.8, 0.8, 1], [0] * 3], 1e-3)  # a white point
    # keeping the brightness: the same on all three does nothing, one alone is shared out
    for tone in ("shadows", "midtones", "highlights"):
        same = {f"{tone}_{c}": 70 for c in ("red", "green", "blue")}
        close(px("balance", P("balance", **same), [0.3, 0.5, 0.7]), [[0.3, 0.5, 0.7]], 1e-4)
    close(px("balance", P("balance", midtones_red=100), [0.25] * 3), [[0.25 ** 2 ** -0.5, 0.25 ** 2 ** 0.5, 0.25 ** 2 ** 0.5]], 1e-4)


def test_balance_clamps():
    p = P("balance", shadows_red=-100, preserve_luminosity=False)
    close(px("balance", p, [0, 0, 0]), [[0, 0, 0]], 1e-6)


def test_black_and_white_by_hand():
    d = A.defaults("black_white")
    got = px("black_white", d, [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 1, 1], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 0, 0], [.5] * 3)
    close(got[:, 0], [0.4, 0.6, 0.4, 0.6, 0.2, 0.8, 1, 0, 0.5], 1e-3)
    assert (got[:, 0] == got[:, 1]).all() and (got[:, 1] == got[:, 2]).all()
    close(px("black_white", P("black_white", reds=100), [1, 0, 0])[0, 0], 1.0, 1e-3)
    close(px("black_white", P("black_white", reds=-100), [1, 0, 0])[0, 0], 0.0, 1e-3)  # clamped
    # half way between red and yellow: the mean of their weights, on a colour with max 1, min 0
    close(px("black_white", d, [1, 0.5, 0])[0, 0], 0.5, 2e-3)


def test_black_and_white_tint():
    p = P("black_white", tint=[1.0, 0.0, 0.0])
    out = px("black_white", p, [0.5] * 3, [1, 1, 1], [0, 0, 0])
    close(out[1:], [[1] * 3, [0] * 3], 1e-3)
    assert out[0, 0] > out[0, 1] and abs(out[0, 1] - out[0, 2]) < 1e-3  # a red tint on a mid tone
    tint = np.array([0.8, 0.6, 0.4])  # L 0.638: moved by 0.5 - 0.638
    close(px("black_white", P("black_white", tint=tint.tolist()), [0.5] * 3), [tint + 0.5 - 0.638], 2e-3)
    rng = np.random.default_rng(4)
    for c in rng.random((20, 3)):
        out = px("black_white", P("black_white", tint=c.tolist()), [0.3] * 3, [0.8] * 3)
        close(out @ A.LUMA, [0.3, 0.8], 1e-2)


def test_photo_filter_by_hand():
    half = [srgb(0.5)] * 3  # a grey filter: every colour's linear light times it
    p = P("photo_filter", colour=half, density=100, preserve_luminosity=False)
    close(px("photo_filter", p, [srgb(0.6), srgb(0.2), srgb(0.4)]), [[srgb(0.3), srgb(0.1), srgb(0.2)]], 3e-3)
    close(px("photo_filter", {**p, "density": 50}, [srgb(0.8)] * 3), [[srgb(0.6)] * 3], 3e-3)
    white = px("photo_filter", P("photo_filter", colour=[0.9, 0.5, 0.1], density=100, preserve_luminosity=False), [1, 1, 1])
    close(white, [[0.9, 0.5, 0.1]], 1e-3)  # white through a filter is the filter's colour
    out = px("photo_filter", P("photo_filter", colour=[0.8, 0.5, 0.5], density=100), [0.5] * 3)[0]
    close(out @ A.LUMA, 0.5, 4e-3)
    assert out[0] > out[1] + 0.05


def test_photo_filter_density_is_monotone():
    prev = None
    for d in range(0, 101, 20):
        out = px("photo_filter", P("photo_filter", density=d, preserve_luminosity=False, colour=[1, 0, 0]), [0.5] * 3)[0, 2]
        assert prev is None or out <= prev
        prev = out


def test_mixer_by_hand():
    p = P("mixer", red_red=0, red_green=100)
    close(px("mixer", p, [0.2, 0.7, 0.1]), [[0.7, 0.7, 0.1]], 1e-6)
    p = P("mixer", green_constant=25, blue_blue=50)
    close(px("mixer", p, [0.2, 0.3, 0.8]), [[0.2, 0.55, 0.4]], 1e-6)
    p = P("mixer", monochrome=True)
    close(px("mixer", p, [1, 0, 0], [0.5, 0.5, 0.5], [1, 1, 1]), [[0.4] * 3, [0.5] * 3, [1.0] * 3], 1e-6)
    p = P("mixer", red_red=200, red_green=200)
    close(px("mixer", p, [0.8, 0.8, 0]), [[1, 0.8, 0]], 1e-6)  # clamped
    assert A.engine("mixer", A.defaults("mixer")) == ("matrix", [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0])


def test_invert_posterise_threshold_by_hand():
    close(px("invert", {}, [0.2, 0.5, 0.75]), [[0.8, 0.5, 0.25]], 1e-7)
    close(px("posterise", P("posterise", levels=4), [0.0] * 3, [0.3] * 3, [0.6] * 3, [0.8] * 3, [1.0] * 3),
          [[0] * 3, [1 / 3] * 3, [2 / 3] * 3, [1] * 3, [1] * 3], 1e-6)
    close(px("posterise", P("posterise", levels=2), [127 / 255] * 3, [128 / 255] * 3), [[0] * 3, [1] * 3], 1e-6)
    seven = px("posterise", P("posterise", levels=7), *[[v / 255] * 3 for v in range(256)])[:, 0] * 255
    close(seven, [min(6, v * 7 // 256) * 255 // 6 for v in range(256)], 1e-3)  # every level, by whole numbers
    t = P("threshold", level=128)
    close(px("threshold", t, [0.6] * 3, [0.4] * 3, [1, 0, 0], [0, 1, 0]), [[1] * 3, [0] * 3, [0] * 3, [1] * 3], 1e-6)
    close(px("threshold", t, [127.4 / 255] * 3, [127.6 / 255] * 3), [[0] * 3, [1] * 3], 1e-6)  # rounded to a level first
    close(px("threshold", P("threshold", level=255), [0.99] * 3, [1.0] * 3), [[0] * 3, [1] * 3], 1e-6)
    close(px("threshold", P("threshold", level=1), [0.0] * 3, [0.01] * 3), [[0] * 3, [1] * 3], 1e-6)


def test_threshold_level_is_monotone():
    prev = 10 ** 9
    for lv in (1, 30, 80, 128, 200, 250):
        n = px("threshold", P("threshold", level=lv), *[[x] * 3 for x in np.linspace(0, 1, 101)])[:, 0].sum()
        assert n <= prev
        prev = n


def test_gradient_map_by_hand():
    stops = [{"at": 0, "colour": [0, 0, 0]}, {"at": 0.5, "colour": [1, 0, 0]}, {"at": 1, "colour": [1, 1, 1]}]
    p = P("gradient_map", stops=stops)
    close(px("gradient_map", p, [0.25] * 3, [0.5] * 3, [0.75] * 3, [0, 1, 0]), [[0.5, 0, 0], [1, 0, 0], [1, 0.5, 0.5],
                                                                              [1, 0.18, 0.18]], 2e-3)
    p = P("gradient_map", stops=stops, reverse=True)
    close(px("gradient_map", p, [0.25] * 3, [0] * 3), [[1, 0.5, 0.5], [1, 1, 1]], 2e-3)
    close(px("gradient_map", A.defaults("gradient_map"), [0.2, 0.5, 0.9]),
          [[0.2 * 0.3 + 0.5 * 0.59 + 0.9 * 0.11] * 3], 1e-4)


def test_a_smooth_gradient_map():
    ends = [{"at": 0, "colour": [0, 0.2, 1]}, {"at": 1, "colour": [1, 0.6, 0]}]
    got = px("gradient_map", P("gradient_map", stops=ends, smooth=1.0), *[[x] * 3 for x in (0, 0.25, 0.5, 1)])
    # half way between a straight line and 3 x^2 - 2 x^3: at a quarter (0.25 + 0.15625) / 2
    close(got, [[0, 0.2, 1], [0.203125, 0.28125, 0.796875], [0.5, 0.4, 0.5], [1, 0.6, 0]], 1e-4)
    half = px("gradient_map", P("gradient_map", stops=ends, smooth=0.5), [0.25] * 3)
    close(half[0, 0], (0.25 + 0.203125) / 2, 1e-4)
    same = [{"at": 0.5, "colour": [0, 0, 0]}, {"at": 0.5, "colour": [1, 1, 1]}]
    assert np.isfinite(A.engine("gradient_map", P("gradient_map", stops=same, smooth=1.0))[1][1]).all()


def test_gradient_stops_are_sorted_and_checked():
    c = A.clean("gradient_map", {"stops": [{"at": 1, "colour": [1, 1, 1]}, {"at": 0, "colour": [0, 0, 5]}]})
    assert [s["at"] for s in c["stops"]] == [0.0, 1.0] and c["stops"][0]["colour"] == [0, 0, 1.0]
    for bad in ([], [{"at": 0, "colour": [0, 0, 0]}], [{"at": 0, "colour": [0, 0]}] * 2, ["a", "b"], [{"colour": [0] * 3}] * 2,
                [{"at": 0, "colour": [0] * 3}] * 33):
        with pytest.raises(ValueError):
            A.clean("gradient_map", {"stops": bad})


def test_selective_by_hand():
    s = P("selective", reds_cyan=100, method="absolute")
    close(px("selective", s, [1, 0, 0], [0, 0, 1]), [[0, 0, 0], [0, 0, 1]], 1e-6)
    s = P("selective", reds_cyan=100, method="relative")
    close(px("selective", s, [1, 0, 0]), [[1, 0, 0]], 1e-6)  # nothing of that ink to scale
    s = P("selective", neutrals_cyan=100, method="absolute")
    close(px("selective", s, [0.5] * 3), [[0, 0.5, 0.5]], 1e-6)
    s = P("selective", blacks_black=-100, method="absolute")
    close(px("selective", s, [0, 0, 0], [1, 1, 1]), [[1, 1, 1], [1, 1, 1]], 1e-6)
    s = P("selective", whites_yellow=100, method="absolute")
    close(px("selective", s, [1, 1, 1], [0, 0, 0]), [[1, 1, 0], [0, 0, 0]], 1e-6)
    s = P("selective", whites_yellow=40, method="absolute")  # a smallest value of 3/4 is half a white
    close(px("selective", s, [1, 0.75, 0.75]), [[1, 0.75, 0.55]], 1e-6)
    s = P("selective", yellows_magenta=50, method="relative")  # half as much again of green's ink, by how yellow it is
    close(px("selective", s, [1, 0.75, 0]), [[1, 0.75 - 0.5 * 0.25 * 0.75, 0]], 2e-3)
    s = P("selective", yellows_black=100, method="absolute")
    close(px("selective", s, [1, 1, 0]), [[0, 0, 0]], 1e-6)


def test_selective_sliders_are_monotone():
    prev = None
    for v in range(-100, 101, 25):
        out = px("selective", P("selective", greens_cyan=v, method="absolute"), [0.2, 0.8, 0.3])[0, 0]
        assert prev is None or out <= prev + 1e-9  # more cyan ink, less red
        prev = out


def test_selective_method_must_be_known():
    with pytest.raises(ValueError):
        A.clean("selective", {"method": "extreme"})


# ---------------------------------------------------------------- cubes against the direct maths

@pytest.mark.parametrize("kind,extra,tol", [
    ("vibrance", {"vibrance": 60, "saturation": 20}, 0.02),
    ("hue", {"ranges": {"reds": {"hue": 20, "saturation": 30}, "blues": {"lightness": -40}}}, 0.06),
    ("hue", {"colourise": True, "hue": 30, "saturation": 60}, 0.02),
    ("black_white", {"tint": [0.9, 0.7, 0.4]}, 0.02),
    ("photo_filter", {}, 0.02),
    ("selective", {"reds_cyan": 40, "whites_black": -30, "neutrals_yellow": 20}, 0.04),
])
def test_33_point_cubes_stay_close_to_a_much_finer_cube(kind, extra, tol, monkeypatch):
    p = P(kind, **extra)
    coarse = ev(A.engine(kind, p), SAMPLES)
    monkeypatch.setattr(A, "CUBE_SIDE", 97)
    fine = ev(A.engine(kind, p), SAMPLES)
    err = np.abs(coarse - fine)
    assert err.max() < tol and err.mean() < tol / 5


# ---------------------------------------------------------------- lut files

IDENT2 = "LUT_3D_SIZE 2\n" + "\n".join(f"{r} {g} {b}" for b in (0, 1) for g in (0, 1) for r in (0, 1)) + "\n"


def test_cube_identity_reads_and_applies():
    p = A.read_cube(IDENT2)
    assert p["dims"] == 3 and p["size"] == 2 and p["strength"] == 100
    close(px("lut", p, *SAMPLES), SAMPLES, 1e-6)


def test_cube_3d_order_is_red_fastest():
    rows = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1)]
    swapped = "LUT_3D_SIZE 2\nTITLE \"swap\"\n# a comment\n" + "\n".join(f"{b} {g} {r}" for r, g, b in rows)
    p = A.read_cube(swapped)
    assert p["title"] == "swap"
    close(px("lut", p, [1, 0, 0], [0, 0, 1], [0.3, 0.6, 0.9]), [[0, 0, 1], [1, 0, 0], [0.9, 0.6, 0.3]], 1e-6)
    assert A.engine("lut", p)[1][0, 0, 1].tolist() == [0.0, 0.0, 1.0]  # [blue][green][red]: red 1 is the second


def test_cube_1d_makes_tables_and_strength_mixes():
    text = "LUT_1D_SIZE 3\n1 1 1\n0.5 0.5 0.5\n0 0 0\n"
    p = A.read_cube(text)
    assert A.engine("lut", p)[0] == "tables"
    close(px("lut", p, [0.25] * 3, [0.0] * 3), [[0.75] * 3, [1] * 3], 1e-6)
    p["strength"] = 50
    close(px("lut", p, [0.0] * 3, [0.25] * 3), [[0.5] * 3, [0.5] * 3], 1e-6)
    q = A.read_cube(IDENT2.replace("LUT_3D_SIZE 2", "LUT_3D_SIZE 2\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1"))
    assert q["size"] == 2
    inv = A.read_cube("LUT_3D_SIZE 2\n" + "\n".join(f"{1 - r} {1 - g} {1 - b}" for b in (0, 1) for g in (0, 1) for r in (0, 1)))
    inv["strength"] = 50
    close(px("lut", inv, *SAMPLES[:20]), np.full((20, 3), 0.5), 1e-6)


def test_cube_write_read_round_trip():
    rng = np.random.default_rng(1)
    a = rng.random((5, 5, 5, 3)).astype(np.float32)
    text = A.write_cube(a, 'A "quoted"\ntitle')
    assert text.startswith('TITLE "A  quoted  title"\nLUT_3D_SIZE 5\n')
    p = A.read_cube(text)
    assert p["size"] == 5 and p["dims"] == 3
    assert np.abs(A.lut_values(p) - a).max() < 1e-7
    b = rng.random((7, 3)).astype(np.float32)
    p = A.read_cube(A.write_cube(b, "one"))
    assert p["dims"] == 1 and np.abs(A.lut_values(p) - b).max() < 1e-7
    json_ok = __import__("json").loads(__import__("json").dumps(p))
    assert A.clean("lut", json_ok) == p


def test_cube_files_that_cannot_be_used():
    bad = ["", "TITLE x", "LUT_3D_SIZE 2\n0 0 0\n", "LUT_3D_SIZE 2\n" + "0 0 0\n" * 9, "LUT_3D_SIZE 1\n0 0 0",
           "LUT_3D_SIZE 130\n", "LUT_3D_SIZE 2\nLUT_1D_SIZE 2\n" + "0 0 0\n" * 8, "0 0 0\nLUT_3D_SIZE 2\n",
           "LUT_1D_SIZE 2\nDOMAIN_MAX 2 2 2\n0 0 0\n1 1 1", "LUT_1D_SIZE 2\n0 0 0\n1 1", "LUT_1D_SIZE 2\n0 0 x\n1 1 1",
           "LUT_1D_SIZE 2\n0 0 nan\n1 1 1", "LUT_1D_SIZE 2\n0 0 inf\n1 1 1", "LUT_1D_SIZE -2\n", "LUT_1D_SIZE 99999999999\n",
           "LUT_1D_SIZE 2\nLUT_1D_INPUT_RANGE 0 1\n0 0 0\n1 1 1", "LUT_1D_SIZE 20000\n" + "0 0 0\n" * 20000]
    for text in bad:
        with pytest.raises(ValueError):
            A.read_cube(text)
    with pytest.raises(ValueError):
        A.read_cube(None)
    with pytest.raises(ValueError):
        A.write_cube(np.zeros((3, 4)), "")
    with pytest.raises(ValueError):
        A.write_cube(np.full((2, 3), np.nan), "")


def test_lut_params_are_checked_by_clean():
    p = A.read_cube(IDENT2)
    for key, v in (("size", 3), ("size", True), ("dims", 2), ("data", "AAAA"), ("data", None), ("data", "!" * len(p["data"])),
                   ("size", 1)):
        with pytest.raises(ValueError):
            A.clean("lut", {**p, key: v})
    nan = np.full((2, 2, 2, 3), np.nan, "<f4")
    with pytest.raises(ValueError):
        A.clean("lut", {**p, "data": base64.b64encode(nan.tobytes()).decode()})
    assert A.clean("lut", {**p, "strength": 500})["strength"] == 100
    with pytest.raises(ValueError):
        A.engine("lut", {**p, "dims": 1})


# ---------------------------------------------------------------- clean

def test_clean_clamps_fills_in_and_drops_unknown_keys():
    c = A.clean("brightness", {"brightness": 900, "contrast": -900, "junk": 1})
    assert c == {"brightness": 150, "contrast": -50, "legacy": False}
    assert A.clean("brightness", {}) == A.defaults("brightness")
    assert A.clean("brightness", {"brightness": 2.6})["brightness"] == 3
    assert isinstance(A.clean("brightness", {})["contrast"], int)
    assert A.clean("exposure", {"exposure": 99})["exposure"] == 20
    assert A.clean("hue", {"ranges": {"reds": {"hue": 999}, "pink": {}}})["ranges"] == {"reds": {"hue": 180, "saturation": 0,
                                                                                                "lightness": 0}}


@pytest.mark.parametrize("kind", list(A.KINDS))
def test_clean_refuses_what_is_not_a_number_or_a_whole_settings_set(kind):
    with pytest.raises(ValueError):
        A.clean(kind, [])
    with pytest.raises(ValueError):
        A.clean(kind, None)
    for f in A.KINDS[kind].fields[:1]:
        for bad in ("x", None, float("nan"), float("inf"), True, [1]):
            with pytest.raises(ValueError):
                A.clean(kind, {f.name: bad})


def test_unknown_kind_and_flags_are_refused():
    for fn in (A.defaults, lambda k: A.clean(k, {}), lambda k: A.engine(k, {}), lambda k: A.to_psd(k, {})):
        with pytest.raises(ValueError):
            fn("sepia")
    with pytest.raises(ValueError):
        A.clean("hue", {"colourise": 1})
    with pytest.raises(ValueError):
        A.clean("balance", {"preserve_luminosity": "yes"})
    with pytest.raises(ValueError):
        A.clean("black_white", {"tint": [1, 2]})
    with pytest.raises(ValueError):
        A.clean("photo_filter", {"colour": "red"})
    with pytest.raises(ValueError):
        A.clean("mixer", {"monochrome": 0})
    with pytest.raises(ValueError):
        A.clean("gradient_map", {"reverse": 1})


def test_clean_is_idempotent_for_everything_engine_makes():
    rng = np.random.default_rng(3)
    for kind, k in A.KINDS.items():
        for _ in range(5):
            p = A.defaults(kind)
            for f in k.fields:
                p[f.name] = float(rng.uniform(f.low, f.high))
            if kind == "levels":
                p["in_black"], p["in_white"] = sorted((p["in_black"], p["in_white"]))
                p["in_white"] += 3
            c = A.clean(kind, p)
            assert A.clean(kind, c) == c
            A.engine(kind, c)


# ---------------------------------------------------------------- the real canvas

def _canvas_colour(adj_kind, values, rgb):
    c = Canvas(4, 1, 32)
    n = c.add("pixels")
    c.put(n, 0, 0, np.array([[[*rgb, 1.0]] * 4], np.float32))
    c.add(adj_kind, values)
    return c.flat(0, 0, 1, 1)[0, 0, :3]


@needs_canvas
@pytest.mark.parametrize("kind,extra", [
    ("brightness", {"brightness": 40, "contrast": 20}), ("levels", {"gamma": 1.8, "in_black": 20}),
    ("curves", {"points": {"rgb": [[0, 0], [0.4, 0.6], [1, 1]]}}), ("exposure", {"exposure": 0.7}),
    ("invert", {}), ("mixer", {"red_green": 30, "monochrome": False}), ("threshold", {"level": 100}),
    ("gradient_map", {"reverse": True}), ("posterise", {"levels": 5}), ("vibrance", {"saturation": 30}),
    ("vibrance", {"vibrance": 50}), ("hue", {"hue": 40, "saturation": 20, "lightness": -10}),
    ("hue", {"ranges": {"greens": {"hue": 30}}}), ("balance", {"midtones_red": 40}),
    ("black_white", {}), ("photo_filter", {}), ("selective", {"reds_cyan": 30}), ("lut", {}),
])
def test_the_canvas_does_what_the_evaluator_says(kind, extra):
    result = A.engine(kind, P(kind, **extra))
    colours = [[0.8, 0.3, 0.2], [0.2, 0.7, 0.3], [0.5, 0.5, 0.5], [0.1, 0.2, 0.9]]
    for rgb in colours:
        got = _canvas_colour(result[0], result[1], rgb)
        if result[0] == "hsl":
            want = A._hsl(np.array([rgb]), *[np.array(v) for v in result[1]])[0]
        else:
            want = ev(result, [rgb])[0]
        close(got, np.clip(want, 0, 1), 3e-3 if kind in ("posterise", "threshold") else 5e-4)


@needs_canvas
def test_the_canvas_hsl_matches_the_numpy_twin_the_cubes_use():
    rng = np.random.default_rng(5)
    for turn, sat, light in ((0.1, 0.3, 0.0), (-0.3, -0.6, 0.2), (0.0, 0.9, -0.4), (0.5, 0.0, 0.7)):
        for rgb in rng.random((12, 3)):
            got = _canvas_colour("hsl", (turn, sat, light), rgb)
            want = A._hsl(rgb[None], np.array([turn]), np.array([sat]), np.array([light]))[0]
            close(got, np.clip(want, 0, 1), 2e-4)


@needs_canvas
def test_canvas_whole_cases_by_hand():
    close(_canvas_colour(*A.engine("invert", {}), [0.2, 0.5, 1]), [0.8, 0.5, 0])
    close(_canvas_colour(*A.engine("hue", P("hue", hue=120)), [1, 0, 0]), [0, 1, 0], 1e-5)
    close(_canvas_colour(*A.engine("threshold", P("threshold", level=128)), [0.6, 0.6, 0.6]), [1, 1, 1])
    close(_canvas_colour(*A.engine("balance", P("balance", shadows_red=100, preserve_luminosity=False)), [0, 0, 0]),
          [0, 0, 0], 1e-4)
    close(_canvas_colour(*A.engine("brightness", P("brightness", brightness=51, legacy=True)), [0.3] * 3), [0.5] * 3, 2e-4)


# ---------------------------------------------------------------- Photoshop blocks

def brit_block(b, c, mean=127, lab=0):
    return struct.pack(">hhhB", b, c, mean, lab)


def levl_block(records, version=2):
    recs = list(records) + [(0, 255, 0, 255, 100)] * (29 - len(records))
    return struct.pack(">H", version) + b"".join(struct.pack(">5H", *r) for r in recs)


def curv_block(curves, version=1, which=None, drawn=0):
    out = struct.pack(">BHI", drawn, version, (1 << len(curves)) - 1 if which is None else which)
    for pts in curves:
        out += struct.pack(">H", len(pts)) + b"".join(struct.pack(">HH", o, i) for o, i in pts)
    return out


def hue2_block(mode=0, colourise=(0, 0, 0), master=(0, 0, 0), sets=None, version=2):
    std = A._HUE_RANGES
    sets = sets or [(0, 0, 0)] * 6
    out = struct.pack(">HBB3h3h", version, mode, 0, *colourise, *master)
    for rng, s in zip(std, sets):
        out += struct.pack(">4h3h", *rng, *s)
    return out


def test_brit_block_by_hand():
    def old(b, c):
        return "brightness", {"brightness": b, "contrast": c, "legacy": True}
    assert A.from_psd(b"brit", brit_block(50, -20)) == old(50, -20)
    assert A.from_psd(b"brit", brit_block(50, -20) + b"\0") == old(50, -20)
    assert A.from_psd(b"brit", brit_block(-150, 100, 3000)) == old(-150, 100)
    assert A.from_psd(b"brit", brit_block(-60, -70)) == old(-60, -70)
    for bad in (brit_block(151, 0), brit_block(0, -101), brit_block(0, 101), brit_block(1, 1, lab=1), brit_block(1, 1)[:6], b""):
        assert A.from_psd(b"brit", bad) is None
    assert A.to_psd("brightness", P("brightness", brightness=-30, contrast=40, legacy=True)) == [(b"brit", struct.pack(">hhhBB", -30, 40, 127, 0, 0))]
    assert A.clean("brightness", {"contrast": -90}) == P("brightness", contrast=-50)


def test_the_newer_brightness_is_two_blocks():
    """Photoshop writes an empty old block and the settings in CgEd."""
    first, second = A.to_psd("brightness", P("brightness", brightness=-30, contrast=40))
    assert first == (b"brit", bytes(8)) and second[0] == b"CgEd"
    assert A.from_psd(*second) == ("brightness", P("brightness", brightness=-30, contrast=40))


def test_expa_block_by_hand():
    blk = struct.pack(">Hfff", 1, 1.5, -0.25, 2.0)
    got = A.from_psd(b"expA", blk)
    assert got == ("exposure", {"exposure": 1.5, "offset": -0.25, "gamma": 2.0})
    for bad in (struct.pack(">Hfff", 2, 1, 0, 1), struct.pack(">Hfff", 1, 30, 0, 1), struct.pack(">Hfff", 1, float("nan"), 0, 1),
                struct.pack(">Hfff", 1, 0, 0, 0.0), blk[:-1]):
        assert A.from_psd(b"expA", bad) is None
    assert A.to_psd("exposure", P("exposure", exposure=1.5, offset=-0.25, gamma=2.0)) == [(b"expA", blk + bytes(2))]


def test_levl_block_by_hand():
    blk = levl_block([(10, 240, 5, 250, 150), (0, 255, 0, 255, 100), (20, 200, 0, 255, 50), (0, 255, 0, 128, 100)])
    kind, p = A.from_psd(b"levl", blk)
    assert kind == "levels"
    assert p["in_black"] == 10 and p["in_white"] == 240 and p["out_black"] == 5 and p["out_white"] == 250 and p["gamma"] == 1.5
    assert "r" not in p and p["g"] == {"in_black": 20, "in_white": 200, "out_black": 0, "out_white": 255, "gamma": 0.5}
    assert p["b"]["out_white"] == 128
    for bad in (levl_block([(10, 5, 0, 255, 100)]), levl_block([(0, 255, 0, 255, 9)]), levl_block([(0, 255, 0, 255, 1000)]),
                levl_block([(0, 255, 0, 256, 100)]), levl_block([(0, 255, 0, 255, 100)], version=3), blk[:-1], blk[:100],
                levl_block([(0, 255, 0, 255, 100), (0, 255, 0, 255, 100), (0, 255, 0, 255, 100), (254, 255, 0, 255, 100)])):
        assert A.from_psd(b"levl", bad) is None
    made = P("levels", in_black=10, in_white=240, out_black=5, out_white=250, gamma=1.5, g=p["g"], b=p["b"])
    assert A.to_psd("levels", made) == [(b"levl", blk)]


def test_curv_block_by_hand():
    blk = curv_block([[(0, 0), (200, 128), (255, 255)], [(0, 0), (255, 255)], [(255, 0), (0, 255)], [(0, 0), (255, 255)]])
    kind, p = A.from_psd(b"curv", blk)
    assert kind == "curves"
    assert p["points"]["rgb"] == [[0.0, 0.0], [128 / 255, 200 / 255], [1.0, 1.0]]
    assert p["points"]["g"] == [[0.0, 1.0], [1.0, 0.0]] and set(p["points"]) == {"rgb", "g"}
    assert A.from_psd(b"curv", curv_block([[(0, 0), (255, 255)]])) == ("curves", {"points": {"rgb": [[0.0, 0.0], [1.0, 1.0]]}})
    for bad in (curv_block([[(0, 0), (255, 255)]], version=2), curv_block([[(0, 0), (255, 255)]], drawn=1), curv_block([[(0, 0)]]), curv_block([[(0, 0), (256, 255)]]),
                curv_block([[(0, 5), (255, 5)]]), curv_block([[(0, 9), (255, 9), (0, 3)]]), curv_block([[(0, 0)] * 20]),
                blk[:-1], blk[:3], struct.pack(">BHI", 0, 1, 9),
                struct.pack(">HH", 4, 1) + curv_block([[(0, 0), (255, 255)]])[7:]):  # an .acv file is not a layer's block
        assert A.from_psd(b"curv", bad) is None
    only = A.from_psd(b"curv", curv_block([[(51, 0), (255, 255)]], which=4))  # a curve of the green alone
    assert only == ("curves", {"points": {"g": [[0.0, 0.2], [1.0, 1.0]]}})
    ((key, data),) = A.to_psd("curves", {"points": p["points"]})
    assert key == b"curv" and A.from_psd(key, data) == (kind, p)


def test_hue2_block_by_hand():
    sets = [(0, 0, 0), (0, 0, 0), (10, -20, 30), (0, 0, 0), (0, 0, 0), (0, 0, -5)]
    blk = hue2_block(0, (0, 0, 0), (30, -20, 10), sets)
    kind, p = A.from_psd(b"hue2", blk)
    assert kind == "hue" and (p["hue"], p["saturation"], p["lightness"]) == (30, -20, 10) and p["colourise"] is False
    assert p["ranges"] == {"greens": {"hue": 10, "saturation": -20, "lightness": 30}, "magentas": {"hue": 0, "saturation": 0,
                                                                                                     "lightness": -5}}
    moved = bytearray(blk)  # a range someone moved keeps its place in the list and takes its hues along
    moved[16 + 14 * 2:16 + 14 * 2 + 8] = struct.pack(">4h", 30, 50, 70, 80)
    got = A.from_psd(b"hue2", bytes(moved))
    assert got[1]["ranges"]["greens"] == {"hue": 10, "saturation": -20, "lightness": 30, "window": [30, 50, 70, 80]}
    ((_, again),) = A.to_psd(*got)
    assert A.from_psd(b"hue2", again) == got
    for hue in (200, -160):  # Photoshop writes a hue past half way round as a negative one
        c = A.from_psd(b"hue2", hue2_block(1, (hue, 40, -10), (5, 5, 5)))
        assert c == ("hue", {"hue": -160, "saturation": 40, "lightness": -10, "colourise": True, "ranges": {}})
    for bad in (hue2_block(2), hue2_block(0, master=(181, 0, 0)), hue2_block(0, master=(0, 101, 0)), hue2_block(1, (361, 0, 0)),
                hue2_block(1, (0, -1, 0)), hue2_block(0, version=1), blk[:99],
                hue2_block(0, sets=[(0, 0, 0)] * 5 + [(0, 0, 101)]),
                hue2_block(0, sets=[(181, 0, 0)] + [(0, 0, 0)] * 5)):
        assert A.from_psd(b"hue2", bad) is None
    for window in ((30, 20, 70, 80), (-5, 10, 20, 30), (0, 10, 20, 361)):
        moved[16 + 14 * 2:16 + 14 * 2 + 8] = struct.pack(">4h", *window)
        assert A.from_psd(b"hue2", bytes(moved)) is None, window


def _round_trip_cases():
    yield "brightness", P("brightness", brightness=-77, contrast=33)
    yield "exposure", P("exposure", exposure=-3.25, offset=0.125, gamma=1.5)
    yield "levels", P("levels", in_black=3, in_white=250, out_black=9, out_white=240, gamma=0.73, r={
        "in_black": 5, "in_white": 100, "out_black": 0, "out_white": 255, "gamma": 2.5})
    yield "curves", {"points": {"rgb": [[0.0, 0.1], [51 / 255, 0.5], [1.0, 0.9]], "b": [[0.0, 1.0], [1.0, 0.0]]}}
    yield "hue", P("hue", hue=-45, saturation=12, lightness=-8, ranges={"yellows": {"hue": 5, "saturation": -3, "lightness": 2},
                                                                         "blues": {"hue": -7, "saturation": 0, "lightness": 0}})
    yield "hue", P("hue", hue=-100, saturation=40, lightness=-20, colourise=True)
    yield "brightness", P("brightness", brightness=-77, contrast=-93, legacy=True)
    yield "vibrance", P("vibrance", vibrance=-40, saturation=25)
    yield "balance", P("balance", shadows_red=-7, midtones_blue=99, highlights_green=-100, preserve_luminosity=False)
    yield "black_white", P("black_white", reds=-200, magentas=300, tint=[0.2, 0.4, 0.6])
    yield "black_white", P("black_white", yellows=12)
    yield "photo_filter", P("photo_filter", density=81, colour=[0.0, 0.4, 1.0], preserve_luminosity=False)
    yield "mixer", P("mixer", red_green=-150, blue_constant=33)
    yield "mixer", P("mixer", monochrome=True, grey_red=-20, grey_constant=5)
    yield "invert", {}
    yield "posterise", P("posterise", levels=9)
    yield "threshold", P("threshold", level=200)
    yield "gradient_map", P("gradient_map", reverse=True, smooth=0.25, stops=[
        {"at": 0.0, "colour": [0.0, 0.2, 1.0]}, {"at": 0.375, "colour": [1.0, 1.0, 0.0]}, {"at": 1.0, "colour": [0.4, 0.0, 0.6]}])
    yield "selective", P("selective", reds_cyan=-50, neutrals_black=30, blacks_yellow=7, method="absolute")


@pytest.mark.parametrize("kind,params", list(_round_trip_cases()))
def test_psd_round_trip(kind, params):
    params = A.clean(kind, params)
    key, data = A.to_psd(kind, params)[-1]
    assert isinstance(key, bytes) and len(key) == 4 and isinstance(data, bytes) and len(data) % 4 == 0
    got = A.from_psd(key, data)
    assert got is not None and got[0] == kind
    if kind == "hue" and params["colourise"]:
        params = {**params, "ranges": {}}
    for k, v in params.items():
        if k in ("colour", "tint") and v is not None:
            np.testing.assert_allclose(got[1][k], v, atol=2e-3)  # a filter's colour is kept as Lab, in hundredths
        elif k == "stops":
            for a, b in zip(got[1][k], v, strict=True):
                assert a["at"] == b["at"]
                np.testing.assert_allclose(a["colour"], b["colour"], atol=1e-5)
        elif isinstance(v, float):
            assert got[1][k] == pytest.approx(v, abs=1e-6), k
        elif k == "points":
            for ch in v:
                np.testing.assert_allclose(got[1][k][ch], v[ch], atol=1 / 255)
        else:
            assert got[1][k] == v, k


def test_other_blocks_are_not_read_or_written():
    for key in (b"hue ", b"clrL", b"junk"):
        for data in (b"", b"\0" * 7, bytes(range(200)) * 3):
            assert A.from_psd(key, data) is None
    for key in (b"vibA", b"blwh", b"phfl", b"mixr", b"grdm", b"selc", b"blnc", b"CgEd", b"curv"):
        for data in (b"", b"\0" * 7, bytes(range(200)) * 3):
            assert A.from_psd(key, data) is None, key
    assert A.to_psd("lut", A.defaults("lut")) is None
    for key, data in ((None, b""), ("brit", b"1234567"), (b"brit", "text"), (b"brit", None), (123, 4)):
        assert A.from_psd(key, data) is None
    assert A.from_psd(bytearray(b"brit"), bytearray(brit_block(1, 2)))[1]["contrast"] == 2


def test_a_gradient_we_would_show_wrong_is_left_alone():
    ((_, data),) = A.to_psd("gradient_map", A.defaults("gradient_map"))
    assert A.from_psd(b"grdm", data)[0] == "gradient_map"
    start = 12 + 2 * 9 + 2  # version, way of mixing, name, count
    noise = start + 2 * 20 + 2 + 2 * 10 + 6
    for at, new in ((4, b"Perc"), (start + 20 + 4, struct.pack(">I", 30)), (start + 8, struct.pack(">H", 2)), (noise, struct.pack(">H", 1))):
        wrong = bytearray(data)
        wrong[at:at + len(new)] = new
        assert A.from_psd(b"grdm", bytes(wrong)) is None, at


# ---------------------------------------------------------------- against Photoshop itself

MEASURED = json.loads((Path(__file__).parent / "data" / "photoshop_adjustments.json").read_text("utf-8"))


@pytest.mark.parametrize("name", list(MEASURED["layers"]))
def test_layers_made_in_photoshop_look_the_same(name):
    """Blocks Photoshop 24.2 wrote, and the colours it showed for them: read, worked out, written and read again."""
    layer = MEASURED["layers"][name]
    block = bytes.fromhex(layer["data"]).ljust(layer["size"], b"\0")
    got = A.from_psd(layer["key"].encode(), block)
    assert got is not None
    shown = np.floor(px(*got, *(np.array(MEASURED["colours"]) / 255)) * 255 + 0.5)
    off = np.abs(shown - np.array(layer["shown"]))
    if got[0] == "vibrance":
        assert off.mean() <= 0.5 and off.max() <= 12  # the cube is coarse for very dark colours in linear light
    elif got[0] == "threshold":
        assert (off > 0).mean() < 0.05
    else:
        assert off.mean() <= 1 and off.max() <= 6, (off.mean(), off.max())
    again = A.from_psd(*A.to_psd(*got)[-1])
    close(px(*again, *SAMPLES), px(*got, *SAMPLES), 2e-3)


VIBRANCE = json.loads((Path(__file__).parent / "data" / "photoshop_vibrance.json").read_text("utf-8"))


@pytest.mark.parametrize("setting", list(VIBRANCE["shown"]))
def test_vibrance_is_photoshops_to_a_fifth_of_a_level(setting):
    """Random colours, very dark ones and reds, as Photoshop 24.2 showed them at 16 bits."""
    v, s = (int(x) / 100 for x in setting.split())
    want = np.array(VIBRANCE["shown"][setting]) / 65535
    got = np.clip(A._vibrance_fn(v, s)(np.array(VIBRANCE["colours"]) / 65535), 0, 1)
    assert np.abs(got - want).max() * 255 < 0.2


def test_photoshops_layers_are_not_all_alike():
    """The check above can fail: one layer's colours are not another's."""
    layers = MEASURED["layers"]
    a, b = (np.array(layers[n]["shown"]) for n in ("curves", "curves 5"))
    assert np.abs(a - b).mean() > 10


# ---------------------------------------------------------------- hostile blocks

def _valid_blocks():
    out = {}
    for kind, params in _round_trip_cases():
        key, data = A.to_psd(kind, params)[-1]
        out.setdefault(key, data)
    out[b"hue2"] = hue2_block(0, (0, 0, 0), (30, -20, 10), [(1, 2, 3)] * 6)
    return out


def _fine(got):
    if got is None:
        return
    kind, params = got
    assert kind in A.KINDS and A.clean(kind, params) == params
    A.engine(kind, params)


def test_a_block_cut_short_is_refused_or_still_means_the_same():
    """What Photoshop needs zeros at the end for says nothing; everything else must be there."""
    for key, data in _valid_blocks().items():
        whole = A.from_psd(key, data)
        assert whole is not None
        for n in range(len(data)):
            assert A.from_psd(key, data[:n]) in (None, whole), (key, n)
        assert len(data) < 12 or A.from_psd(key, data[:len(data) - 12]) is None or key in (b"curv", b"grdm"), key


def test_random_byte_flips_never_raise_and_never_give_bad_params(monkeypatch):
    monkeypatch.setattr(A, "CUBE_SIDE", 5)  # what is made matters here, not how fine it is
    rng = np.random.default_rng(11)
    for key, data in _valid_blocks().items():
        if not data:
            continue
        tally = 0
        for _ in range(2000):
            b = bytearray(data)
            for _ in range(int(rng.integers(1, 5))):
                b[int(rng.integers(len(b)))] = int(rng.integers(256))
            got = A.from_psd(key, bytes(b))
            _fine(got)
            tally += got is not None
        assert tally > 0, key  # not every flip is refused: the check is not simply "always None"


def test_random_garbage_never_raises(monkeypatch):
    monkeypatch.setattr(A, "CUBE_SIDE", 5)
    rng = np.random.default_rng(13)
    for key in A._READ:
        for _ in range(300):
            _fine(A.from_psd(key, bytes(rng.integers(0, 256, int(rng.integers(0, 400)), dtype=np.uint8))))


# ---------------------------------------------------------------- descriptors

def sample_descriptor():
    inner = A.Descriptor("Inner", "inRt", {"nest": ("bool", True)})
    return A.Descriptor("Vibrance", "vibr", {
        "vibrance": ("long", -25), "Strt": ("doub", 0.5), "Unit": ("UntF", ("#Prc", 12.5)), "Name": ("TEXT", "Grün ☃"),
        "Enmr": ("enum", ("Md  ", "Nrml")), "Big ": ("comp", 2 ** 40), "flag": ("bool", False), "raw ": ("tdta", b"\0\1\2"),
        "list": ("VlLs", [("long", 1), ("doub", 2.5), ("Objc", inner)]), "Obj ": ("Objc", inner),
        "cls ": ("type", ("Cls", "clsI")),
        "long key name": ("long", 7)})


def test_descriptor_round_trips():
    d = sample_descriptor()
    raw = A.write_descriptor(d)
    got, end = A.read_descriptor(raw + b"tail")
    assert got == d and end == len(raw)
    assert A.read_descriptor(b"xx" + raw, 2)[0] == d


def test_descriptor_by_hand():
    # class name "" (length 1: just the terminator), class id 'null', one item 'abcd' of type long = 7
    raw = struct.pack(">I", 1) + b"\0\0" + struct.pack(">I", 0) + b"null" + struct.pack(">I", 1)
    raw += struct.pack(">I", 0) + b"abcd" + b"long" + struct.pack(">i", 7)
    assert A.read_descriptor(raw) == (A.Descriptor("", "null", {"abcd": ("long", 7)}), len(raw))
    # an id longer than four characters is spelled out
    raw = struct.pack(">I", 1) + b"\0\0" + struct.pack(">I", 6) + b"vibran" + struct.pack(">I", 0)
    assert A.read_descriptor(raw)[0].class_id == "vibran"


def test_descriptor_reader_is_bounded():
    raw = A.write_descriptor(sample_descriptor())
    for n in range(len(raw)):
        with pytest.raises(ValueError):
            A.read_descriptor(raw[:n])
    rng = np.random.default_rng(17)
    for _ in range(2000):
        b = bytearray(raw)
        for _ in range(int(rng.integers(1, 5))):
            b[int(rng.integers(len(b)))] = int(rng.integers(256))
        try:
            A.read_descriptor(bytes(b))
        except ValueError:
            pass
    deep = A.Descriptor("", "null", {})
    for _ in range(12):
        deep = A.Descriptor("", "null", {"x": ("Objc", deep)})
    with pytest.raises(ValueError):
        A.read_descriptor(_nested(5000))
    huge_count = struct.pack(">I", 1) + b"\0\0" + struct.pack(">I", 0) + b"null" + struct.pack(">I", 0xFFFFFFFF)
    with pytest.raises(ValueError):
        A.read_descriptor(huge_count)
    huge_text = struct.pack(">I", 0x7FFFFFFF) + b"\0\0"
    with pytest.raises(ValueError):
        A.read_descriptor(huge_text)
    huge_list = (struct.pack(">I", 1) + b"\0\0" + struct.pack(">I", 0) + b"null" + struct.pack(">I", 1) + struct.pack(">I", 0)
                 + b"abcd" + b"VlLs" + struct.pack(">I", 0xFFFFFFF0))
    with pytest.raises(ValueError):
        A.read_descriptor(huge_list)
    with pytest.raises(ValueError):
        A.read_descriptor(b"\0" * 50 + struct.pack(">I", 0), 9999)
    with pytest.raises(ValueError):
        A.read_descriptor("text")


def _nested(depth):
    head = struct.pack(">I", 1) + b"\0\0" + struct.pack(">I", 0) + b"null" + struct.pack(">I", 1)
    head += struct.pack(">I", 0) + b"abcd" + b"Objc"
    return head * depth


def test_descriptor_references_and_aliases_are_refused_and_the_writer_checks_too():
    raw = (struct.pack(">I", 1) + b"\0\0" + struct.pack(">I", 0) + b"null" + struct.pack(">I", 1) + struct.pack(">I", 0)
           + b"abcd" + b"obj " + struct.pack(">I", 0))
    with pytest.raises(ValueError):
        A.read_descriptor(raw)
    for bad in (A.Descriptor("n", "null", {"a": ("obj ", 1)}), A.Descriptor("n", "null", {"a": ("long", 2 ** 40)}),
                A.Descriptor("n", "null", {"a": ("long", "x")}), A.Descriptor("n", "null", {"a": ("lo", 1)}),
                A.Descriptor("n", "n☃ll", {}), A.Descriptor("n", "null", {"a": ("doub", None)})):
        with pytest.raises(ValueError):
            A.write_descriptor(bad)
    deep = A.Descriptor("", "null", {})
    for _ in range(20):
        deep = A.Descriptor("", "null", {"x": ("Objc", deep)})
    with pytest.raises(ValueError):
        A.write_descriptor(deep)


# ---------------------------------------------------------------- hostile settings and files from elsewhere

def test_settings_from_a_file_cannot_make_a_huge_or_broken_engine_result():
    huge = {"points": {"rgb": [[i / 1000, i / 1000] for i in range(1000)]}}
    with pytest.raises(ValueError):
        A.engine("curves", huge)
    with pytest.raises(ValueError):
        A.engine("lut", {"dims": 3, "size": 10 ** 9, "data": "AAAA"})
    with pytest.raises(ValueError):
        A.engine("gradient_map", {"stops": [{"at": 0, "colour": [0, 0, 0]}] * 10 ** 5})
    for kind in A.KINDS:
        for bad in ({"x": object()}, {"brightness": 1e308 * 10}):
            try:
                A.engine(kind, bad)
            except ValueError:
                pass


def test_read_cube_survives_random_text_damage():
    rng = np.random.default_rng(19)
    base = IDENT2.replace("LUT_3D_SIZE 2", 'TITLE "t"\nLUT_3D_SIZE 2')
    for _ in range(500):
        s = list(base)
        for _ in range(int(rng.integers(1, 6))):
            s[int(rng.integers(len(s)))] = chr(int(rng.integers(32, 127)))
        try:
            p = A.read_cube("".join(s))
            A.clean("lut", p)
        except ValueError:
            pass
    for a, b in itertools.product(range(0, len(base), 7), (1, 5)):
        try:
            A.read_cube(base[:a] + base[a + b:])
        except ValueError:
            pass
