"""The effects rack's equaliser: latheport/sound/eq.py (ported from the tapeport draft)."""


import numpy as np
import pytest

from latheport.sound import eq

# Worst figures seen in the last run, filled in by the tests (read by report_figures.py)
FIGURES = {}


def note(key, value):
    FIGURES[key] = max(FIGURES.get(key, 0.0), float(value))


def analog(kind, a_lin, q, s):
    """The cookbook's analog prototypes H(s), typed from the note, independent of the coefficient formulas."""
    den = s * s + s / q + 1
    if kind == "lowpass":
        return 1 / den
    if kind == "highpass":
        return s * s / den
    if kind == "bandpass_skirt":
        return s / den
    if kind == "bandpass":
        return (s / q) / den
    if kind == "notch":
        return (s * s + 1) / den
    if kind == "allpass":
        return (s * s - s / q + 1) / den
    if kind == "peaking":
        return (s * s + s * a_lin / q + 1) / (s * s + s / (a_lin * q) + 1)
    r = np.sqrt(a_lin)
    if kind == "lowshelf":
        return a_lin * (s * s + (r / q) * s + a_lin) / (a_lin * s * s + (r / q) * s + 1)
    if kind == "highshelf":
        return a_lin * (a_lin * s * s + (r / q) * s + 1) / (s * s + (r / q) * s + a_lin)
    raise AssertionError(kind)


def analytic(kind, rate, f0, gain_db, q, freqs):
    """Digital response from the analog prototype: s = j tan(w/2) / tan(w0/2) (the bilinear map the cookbook uses)."""
    w = 2 * np.pi * np.asarray(freqs) / rate
    w0 = 2 * np.pi * f0 / rate
    s = 1j * np.tan(w / 2) / np.tan(w0 / 2)
    return analog(kind, 10 ** (gain_db / 40), q, s)


def measured_response(b, a, rate, freqs):
    """Complex H measured from the fit: y = |H| sin(wt + phi) = |H| (cos phi sin + sin phi cos) -> H = c_s + j c_c."""
    n = int(rate * 1.4)
    t = np.arange(n) / rate
    f = np.asarray(freqs)
    x = np.sin(2 * np.pi * f[None, :] * t[:, None])
    y = eq.Biquad(b, a).process(x)
    win = int(rate * 0.1)
    tt = t[-win:, None]
    ws = 2 * np.pi * f[None, :] * tt
    h = np.empty(len(f), dtype=complex)
    for i in range(len(f)):
        m = np.stack([np.sin(ws[:, i]), np.cos(ws[:, i])], axis=1)
        c, *_ = np.linalg.lstsq(m, y[-win:, i], rcond=None)
        h[i] = c[0] + 1j * c[1]
    return h


def db(v):
    return 20 * np.log10(np.abs(v))


CASES = [  # (kind, f0, gain_db, q)
    ("peaking", 1000.0, 9.0, 0.7), ("peaking", 200.0, -12.0, 2.0), ("peaking", 8000.0, 6.0, 4.0),
    ("lowshelf", 300.0, 8.0, 0.7071), ("lowshelf", 120.0, -10.0, 1.5), ("lowshelf", 5000.0, 12.0, 0.5),
    ("highshelf", 4000.0, 8.0, 0.7071), ("highshelf", 9000.0, -10.0, 1.5), ("highshelf", 700.0, 12.0, 0.5),
    ("lowpass", 1000.0, 0.0, 0.7071), ("lowpass", 250.0, 0.0, 4.0), ("lowpass", 9000.0, 0.0, 1.0),
    ("highpass", 1000.0, 0.0, 0.7071), ("highpass", 80.0, 0.0, 3.0), ("highpass", 9000.0, 0.0, 1.0),
    ("bandpass", 1000.0, 0.0, 2.0), ("bandpass", 150.0, 0.0, 5.0), ("bandpass", 7000.0, 0.0, 0.8),
    ("bandpass_skirt", 1000.0, 0.0, 2.0), ("bandpass_skirt", 400.0, 0.0, 6.0),
    ("notch", 1000.0, 0.0, 1.0), ("notch", 60.0, 0.0, 8.0), ("notch", 10000.0, 0.0, 0.7),
    ("allpass", 1000.0, 0.0, 0.7), ("allpass", 300.0, 0.0, 4.0), ("allpass", 12000.0, 0.0, 2.0),
]


def test_every_filter_type_is_covered():
    assert {c[0] for c in CASES} == set(eq.KINDS)


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
def test_measured_response_matches_the_cookbook_at_20_frequencies(rate):
    freqs = np.geomspace(35.0, 0.45 * rate, 20)
    worst = 0.0
    for kind, f0, g, q in CASES:
        b, a = eq.coefficients(kind, rate, f0, g, q=q)
        got = measured_response(b, a, rate, freqs)
        want = analytic(kind, rate, f0, g, q, freqs)
        err = np.abs(db(got) - db(want)).max()
        assert err < 0.01, (kind, f0, g, q, err)
        worst = max(worst, err)
        # the analytic function and the biquad's own transfer function agree too (the coefficients are the same filter)
        assert np.abs(db(eq.frequency_response(b, a, freqs, rate)) - db(want)).max() < 1e-9
    note("response_db_worst", worst)


def test_phase_matches_the_cookbook_too():
    rate = 48000
    freqs = np.geomspace(35.0, 20000.0, 20)
    worst = 0.0
    for kind, f0, g, q in CASES:
        b, a = eq.coefficients(kind, rate, f0, g, q=q)
        got = measured_response(b, a, rate, freqs)
        want = analytic(kind, rate, f0, g, q, freqs)
        worst = max(worst, np.abs(np.angle(got / want, deg=True)).max())
    assert worst < 0.05
    note("phase_deg_worst", worst)


@pytest.mark.parametrize("f0", [100.0, 1000.0, 7000.0])
def test_gain_at_f0(f0):
    rate = 48000
    for g in (-18.0, -6.0, 3.0, 12.0):
        b, a = eq.coefficients("peaking", rate, f0, g, q=1.3)
        got = db(measured_response(b, a, rate, [f0]))[0]
        assert abs(got - g) < 0.01, (f0, g, got)
        note("peaking_gain_at_f0_db_worst", abs(got - g))
        for kind in ("lowshelf", "highshelf"):
            b, a = eq.coefficients(kind, rate, f0, g, q=0.9)
            got = db(measured_response(b, a, rate, [f0]))[0]
            assert abs(got - g / 2) < 0.01, (kind, f0, g, got)   # the cookbook's shelf is at half the gain at f0
            note("shelf_gain_at_f0_db_worst", abs(got - g / 2))


def test_shelves_reach_the_full_gain_far_from_f0():
    rate = 48000
    g = 10.0
    lo = db(measured_response(*eq.coefficients("lowshelf", rate, 1000, g, q=0.7071), rate, [20.0, 20000.0]))
    hi = db(measured_response(*eq.coefficients("highshelf", rate, 1000, g, q=0.7071), rate, [20.0, 20000.0]))
    assert abs(lo[0] - g) < 0.05 and abs(lo[1]) < 0.05
    assert abs(hi[1] - g) < 0.05 and abs(hi[0]) < 0.05


def test_bandwidth_and_slope_forms_equal_the_q_form():
    rate = 48000
    freqs = np.geomspace(40.0, 20000.0, 20)
    f0 = 1500.0
    w0 = 2 * np.pi * f0 / rate
    for kind in ("peaking", "lowpass", "notch", "bandpass"):
        for bw in (0.5, 1.0, 2.0):
            b, a = eq.coefficients(kind, rate, f0, 6.0, bw=bw)
            inv_q = 2 * np.sinh(np.log(2) / 2 * bw * w0 / np.sin(w0))      # alpha = sin/(2Q) = sin sinh(...)
            want = analytic(kind, rate, f0, 6.0, 1 / inv_q, freqs)
            assert np.abs(db(eq.frequency_response(b, a, freqs, rate)) - db(want)).max() < 1e-9
    for kind in ("lowshelf", "highshelf"):
        for s in (0.5, 1.0):
            for g in (-9.0, 9.0):
                b, a = eq.coefficients(kind, rate, f0, g, slope=s)
                A = 10 ** (g / 40)
                inv_q = np.sqrt((A + 1 / A) * (1 / s - 1) + 2)             # alpha = sin/2 sqrt(...) = sin/(2Q)
                want = analytic(kind, rate, f0, g, 1 / inv_q, freqs)
                assert np.abs(db(eq.frequency_response(b, a, freqs, rate)) - db(want)).max() < 1e-9


def test_a_slope_of_one_is_q_of_one_over_root_two():
    for kind in ("lowshelf", "highshelf"):
        b1, a1 = eq.coefficients(kind, 48000, 1000, 6.0, slope=1.0)
        b2, a2 = eq.coefficients(kind, 48000, 1000, 6.0, q=1 / np.sqrt(2))
        assert np.allclose(b1, b2, atol=1e-12) and np.allclose(a1, a2, atol=1e-12)


def test_poles_stay_inside_the_unit_circle():
    worst = 0.0
    count = 0
    for rate in (8000, 44100, 48000, 96000, 192000):
        for kind in eq.KINDS:
            for f0 in np.geomspace(10.0, 0.499 * rate, 20):
                for q in (0.1, 0.5, 1.0, 5.0, 30.0):
                    for g in (-24.0, -6.0, 0.0, 6.0, 24.0):
                        _b, a = eq.coefficients(kind, rate, f0, g, q=q)
                        radius = np.abs(np.roots(a)).max()
                        assert radius < 1.0, (rate, kind, f0, q, g, radius)
                        worst = max(worst, radius)
                        count += 1
    note("pole_radius_worst", worst)
    FIGURES["pole_settings"] = count


def test_a_filter_is_stable_for_a_long_run():
    b, a = eq.coefficients("peaking", 48000, 30.0, 24.0, q=30.0)
    y = eq.Biquad(b, a).process(np.random.default_rng(3).standard_normal((200000, 1)))
    assert np.isfinite(y).all() and np.abs(y).max() < 1e3


def reference_filter(b, a, x):
    """Per sample transposed direct form II, straight from the equations (no matrices)."""
    z1 = np.zeros(x.shape[1])
    z2 = np.zeros(x.shape[1])
    y = np.empty_like(x)
    for i in range(len(x)):
        y[i] = b[0] * x[i] + z1
        z1 = b[1] * x[i] - a[1] * y[i] + z2
        z2 = b[2] * x[i] - a[2] * y[i]
    return y


@pytest.mark.parametrize("kind", eq.KINDS)
def test_block_algorithm_equals_the_plain_recursion(kind):
    x = np.random.default_rng(5).standard_normal((3001, 3))
    b, a = eq.coefficients(kind, 48000, 2500.0, 7.0, q=3.0)
    diff = np.abs(eq.Biquad(b, a).process(x) - reference_filter(b, a, x)).max()
    assert diff < 1e-9
    note("block_vs_recursion_worst", diff)


def random_eq(rate, rng):
    bands = []
    for i in range(10):
        kind = eq.KINDS[rng.integers(len(eq.KINDS))]
        bands.append(eq.Band(kind, float(rng.uniform(40, 0.4 * rate)), float(rng.uniform(-12, 12)),
                             q=float(rng.uniform(0.4, 4))))
    return bands


def test_blocks_of_random_sizes_equal_one_call_for_ten_bands():
    rng = np.random.default_rng(11)
    for rate in (44100, 48000):
        x = rng.standard_normal((90000, 2)) * 0.3
        bands = random_eq(rate, rng)
        whole = eq.ParametricEQ(rate, bands).process(x)
        e = eq.ParametricEQ(rate, bands)
        parts, i = [], 0
        sizes = list(rng.integers(1, 700, 400)) + [1, 1, 1, 127, 128, 129, 5000, 31]
        for s in sizes:
            if i >= len(x):
                break
            parts.append(e.process(x[i:i + s]))
            i += s
        if i < len(x):
            parts.append(e.process(x[i:]))
        diff = np.abs(np.concatenate(parts) - whole).max()
        assert diff < 1e-9, diff
        note("blocks_vs_one_call_worst", diff)


def test_without_kept_state_blocks_would_differ():
    # the check above can fail: a fresh filter per block gives a clearly different signal
    rng = np.random.default_rng(12)
    x = rng.standard_normal((4000, 1))
    bands = [eq.Band("lowpass", 300.0, 0.0, q=2.0)]
    whole = eq.ParametricEQ(48000, bands).process(x)
    cut = np.concatenate([eq.ParametricEQ(48000, bands).process(x[i:i + 500]) for i in range(0, 4000, 500)])
    assert np.abs(cut - whole).max() > 0.01


def test_channels_are_independent():
    rng = np.random.default_rng(13)
    x = rng.standard_normal((2000, 2))
    bands = [eq.Band("peaking", 1000.0, 8.0, q=1.0), eq.Band("highshelf", 5000.0, -4.0, q=0.7)]
    both = eq.ParametricEQ(48000, bands).process(x)
    left = eq.ParametricEQ(48000, bands).process(x[:, :1])
    assert np.abs(both[:, :1] - left).max() < 1e-12


def test_float32_in_float32_out_and_close_to_float64():
    rng = np.random.default_rng(14)
    x = (rng.standard_normal((20000, 2)) * 0.2)
    bands = random_eq(48000, rng)
    y64 = eq.ParametricEQ(48000, bands).process(x)
    y32 = eq.ParametricEQ(48000, bands).process(x.astype(np.float32))
    assert y32.dtype == np.float32 and y64.dtype == np.float64
    assert np.abs(y32 - y64).max() < 1e-4 * max(1.0, np.abs(y64).max())


def test_a_zero_gain_band_is_the_identity():
    x = np.random.default_rng(15).standard_normal((1000, 2))
    y = eq.ParametricEQ(48000, [eq.Band("peaking", 1000.0, 0.0), eq.Band("lowshelf", 100.0, 0.0)]).process(x)
    assert np.abs(y - x).max() < 1e-12


def test_a_disabled_band_does_nothing_and_eleven_bands_are_refused():
    x = np.random.default_rng(16).standard_normal((500, 1))
    e = eq.ParametricEQ(48000, [eq.Band("lowpass", 200.0, 0.0, q=1.0, enabled=False)])
    assert np.array_equal(e.process(x), x)
    with pytest.raises(ValueError):
        eq.ParametricEQ(48000, [eq.Band() for _ in range(11)])


def test_the_parametric_response_is_the_product_of_its_bands():
    bands = [eq.Band("peaking", 500.0, 6.0, q=1.0), eq.Band("highshelf", 6000.0, -5.0, q=0.7)]
    e = eq.ParametricEQ(48000, bands)
    f = np.geomspace(30, 20000, 30)
    want = 1
    for b in bands:
        want = want * eq.frequency_response(*eq.coefficients(b.kind, 48000, b.freq, b.gain_db, b.q), f, 48000)
    assert np.allclose(e.response(f), want)
    # and the measured combined response matches
    got = measured_response_chain(e, f)
    assert np.abs(db(got) - db(e.response(f))).max() < 0.01


def measured_response_chain(e, freqs):
    rate = 48000
    n = int(rate * 1.4)
    t = np.arange(n) / rate
    f = np.asarray(freqs)
    y = e.process(np.sin(2 * np.pi * f[None, :] * t[:, None]))
    win = int(rate * 0.1)
    ws = 2 * np.pi * f[None, :] * t[-win:, None]
    h = np.empty(len(f), dtype=complex)
    for i in range(len(f)):
        c, *_ = np.linalg.lstsq(np.stack([np.sin(ws[:, i]), np.cos(ws[:, i])], axis=1), y[-win:, i], rcond=None)
        h[i] = c[0] + 1j * c[1]
    return h


def test_bad_arguments_are_refused():
    with pytest.raises(ValueError):
        eq.coefficients("wobble", 48000, 1000.0)
    with pytest.raises(ValueError):
        eq.coefficients("peaking", 48000, 24000.0)
    with pytest.raises(ValueError):
        eq.coefficients("peaking", 48000, 1000.0, q=1.0, bw=1.0)
    with pytest.raises(ValueError):
        eq.coefficients("lowpass", 48000, 1000.0, slope=1.0)
