"""The effects rack's compressor, limiter and gate: latheport/sound/dynamics.py (ported from the tapeport draft)."""


import numpy as np
import pytest

from latheport.sound import dynamics

FIGURES = {}


def note(key, value):
    FIGURES[key] = max(FIGURES.get(key, 0.0), float(value))


def sine(level_db, seconds, rate, freq=1000.0, channels=1):
    t = np.arange(int(seconds * rate)) / rate
    return np.repeat((10 ** (level_db / 20) * np.sin(2 * np.pi * freq * t))[:, None], channels, axis=1)


def lin(db):
    return 10 ** (db / 20)


# ---- the paper's static curve ----

def paper_curve(x, T, R, W):
    """The three branches typed straight from the paper, one level at a time."""
    if 2 * (x - T) < -W:
        return x
    if 2 * abs(x - T) <= W:
        return x + (1 / R - 1) * (x - T + W / 2) ** 2 / (2 * W)
    return T + (x - T) / R


def test_gain_computer_is_the_papers_three_branches():
    worst = 0.0
    for T, R, W in ((-20, 4, 6), (-30, 2, 20), (-10, 10, 1), (-24, 8, 12), (-18, 100, 30)):
        levels = np.linspace(-90, 6, 961)
        got = dynamics.gain_computer(levels, T, R, W)
        want = np.array([paper_curve(x, T, R, W) for x in levels])
        worst = max(worst, np.abs(got - want).max())
    assert worst < 1e-12


def test_the_curve_is_continuous_at_both_knee_edges_and_hard_without_a_knee():
    T, R, W = -20.0, 4.0, 8.0
    lo, hi = T - W / 2, T + W / 2
    assert dynamics.gain_computer(lo, T, R, W) == pytest.approx(lo)
    assert dynamics.gain_computer(hi, T, R, W) == pytest.approx(T + (hi - T) / R)
    e = 1e-7
    for edge in (lo, hi):
        a, b = dynamics.gain_computer(np.array([edge - e, edge + e]), T, R, W)
        assert abs(b - a) < 3e-7
    assert dynamics.gain_computer(T - 10, T, R, 0.0) == T - 10
    assert dynamics.gain_computer(T + 10, T, R, 0.0) == pytest.approx(T + 10 / R)
    assert dynamics.gain_computer(np.array([T + 12.0]), T, np.inf, 0.0)[0] == pytest.approx(T)


def test_a_wider_knee_bends_the_curve_in_the_knee_only():
    T, R = -20.0, 4.0
    x = np.array([-40.0, -20.0, 0.0])
    assert dynamics.gain_computer(x, T, R, 10.0)[0] == -40.0 and dynamics.gain_computer(x, T, R, 10.0)[2] == -15.0
    # at the threshold the knee lowers the output by (1 - 1/R) W / 8
    assert dynamics.gain_computer(-20.0, T, R, 10.0) == pytest.approx(-20.0 + (1 / R - 1) * 25 / 20)


CURVES = [(-30.0, 4.0, 0.0), (-24.0, 8.0, 12.0), (-20.0, 2.0, 20.0), (-30.0, float("inf"), 6.0), (-12.0, 3.0, 6.0)]


@pytest.mark.parametrize("mode,attack,release", [("decoupled", 0.5, 1000.0), ("branching", 0.1, 500.0)])
def test_steady_sines_follow_the_static_curve_within_005_db(mode, attack, release):
    rate = 48000
    worst = 0.0
    for T, R, W in CURVES:
        for level in range(-60, 1, 3):
            x = sine(level, 4.0, rate)
            y = dynamics.Compressor(rate, T, R, W, attack, release, mode=mode).process(x)
            got = 20 * np.log10(np.abs(y[-4800:]).max() / np.abs(x[-4800:]).max())
            want = float(dynamics.gain_computer(level, T, R, W)) - level
            worst = max(worst, abs(got - want))
    assert worst < 0.05, worst
    note("static_curve_sine_db_worst_" + mode, worst)


@pytest.mark.parametrize("mode", ["decoupled", "branching"])
def test_steady_levels_follow_the_static_curve_to_1e_6_db(mode):
    # a constant level (no ripple from a sine's own shape) lets the smoothing settle exactly
    rate = 48000
    worst = 0.0
    for T, R, W in CURVES:
        for level in range(-60, 1, 3):
            x = np.full((rate * 2, 1), lin(level))
            y = dynamics.Compressor(rate, T, R, W, 5.0, 50.0, mode=mode).process(x)
            got = 20 * np.log10(y[-1, 0] / x[-1, 0])
            worst = max(worst, abs(got - (float(dynamics.gain_computer(level, T, R, W)) - level)))
    assert worst < 1e-6, worst
    note("static_curve_dc_db_worst_" + mode, worst)


def test_makeup_gain_adds_db():
    x = sine(-40, 0.5, 48000)           # below the threshold: no reduction, only make-up
    y = dynamics.Compressor(48000, -10.0, 4.0, 0.0, 1.0, 10.0, makeup_db=6.0).process(x)
    assert 20 * np.log10(np.abs(y).max() / np.abs(x).max()) == pytest.approx(6.0, abs=1e-9)


# ---- time constants ----

def fit_tau(series, rate):
    """Time constant from the slope of ln(series) (a clean exponential), in ms."""
    n = np.arange(len(series))
    slope = np.polyfit(n, np.log(series), 1)[0]
    return -1.0 / slope / rate * 1000.0


def step_reduction(mode, rate, attack, release, T=-40.0, R=10.0, hi=-10.0, lo=-60.0, hold_s=2.0):
    """Gain reduction in dB for a level step up and back down, with the target the curve gives."""
    comp = dynamics.Compressor(rate, T, R, 0.0, attack, release, mode=mode)
    n = int(hold_s * rate)
    x = np.concatenate([np.full(n, lin(lo)), np.full(n, lin(hi)), np.full(n, lin(lo))])[:, None]
    yl = comp.gain_reduction(x)[:, 0]
    target = (hi - T) * (1 - 1 / R)
    return yl, target, n


@pytest.mark.parametrize("mode", ["decoupled", "branching"])
@pytest.mark.parametrize("rate", [44100, 48000])
def test_attack_and_release_time_constants_within_2_percent(mode, rate):
    worst_a = worst_r = 0.0
    for attack in (1.0, 5.0, 20.0, 100.0):
        for release in (50.0, 200.0, 1000.0):
            if mode == "decoupled" and release < 4 * attack:
                continue            # the tail fit below needs the attack stage well inside the release
            yl, target, n = step_reduction(mode, rate, attack, release, hold_s=3.0)
            up = yl[n:2 * n]
            m = int(2.5 * attack / 1000 * rate)                       # the first 2.5 time constants
            tau_a = fit_tau(1 - up[:m] / target, rate)
            down = yl[2 * n:3 * n]
            seg = down[(0 if mode == "branching" else int(4 * attack / 1000 * rate)):]
            seg = seg[seg > 0.001 * target]
            seg = seg[:int(2.5 * release / 1000 * rate)]
            tau_r = fit_tau(seg / target, rate)
            ea, er = abs(tau_a / attack - 1), abs(tau_r / release - 1)
            assert ea < 0.02 and er < 0.02, (mode, attack, release, tau_a, tau_r)
            worst_a, worst_r = max(worst_a, ea), max(worst_r, er)
    note(f"attack_error_{mode}", worst_a)
    note(f"release_error_{mode}", worst_r)


def test_the_gain_reduction_reaches_its_target_and_returns_to_zero():
    yl, target, n = step_reduction("decoupled", 48000, 10.0, 100.0, hold_s=3.0)
    assert yl[2 * n - 1] == pytest.approx(target, abs=1e-6)
    assert yl[-1] == pytest.approx(0.0, abs=1e-6)


def test_a_time_of_zero_is_instant():
    comp = dynamics.Compressor(48000, -40.0, 10.0, 0.0, 0.0, 0.0)
    yl = comp.gain_reduction(np.concatenate([np.full(10, 0.001), np.full(10, 0.3), np.full(10, 0.001)])[:, None])
    target = (20 * np.log10(0.3) + 40) * 0.9
    assert yl[10, 0] == pytest.approx(target) and yl[20, 0] == pytest.approx(0.0)


def reference_compressor(x, rate, T, R, W, attack, release, makeup, mode):
    """The paper's per sample recursion for a mono signal, one sample at a time, no arrays."""
    aa, ar = np.exp(-1 / (attack / 1000 * rate)), np.exp(-1 / (release / 1000 * rate))
    y1 = yl = 0.0
    out = np.empty_like(x)
    for i, v in enumerate(x):
        xg = 20 * np.log10(max(abs(v), 1e-8))
        xl = xg - paper_curve(xg, T, R, W)
        if mode == "decoupled":
            y1 = max(xl, ar * y1 + (1 - ar) * xl)
            yl = aa * yl + (1 - aa) * y1
        else:
            yl = aa * yl + (1 - aa) * xl if xl > yl else ar * yl + (1 - ar) * xl
        out[i] = v * 10 ** ((makeup - yl) / 20)
    return out


@pytest.mark.parametrize("mode", ["decoupled", "branching"])
def test_matches_the_papers_recursion_sample_for_sample(mode):
    rng = np.random.default_rng(21)
    x = rng.standard_normal(30000) * np.repeat(rng.uniform(0.01, 1.0, 30), 1000)
    want = reference_compressor(x, 48000, -26.0, 5.0, 9.0, 3.0, 80.0, 2.0, mode)
    got = dynamics.Compressor(48000, -26.0, 5.0, 9.0, 3.0, 80.0, 2.0, mode=mode).process(x[:, None])[:, 0]
    diff = np.abs(got - want).max()
    assert diff < 1e-9
    note("recursion_vs_paper_worst", diff)


# ---- stereo link ----

def test_stereo_link_shares_one_gain_and_no_link_does_not():
    rate = 48000
    left, right = sine(-6, 1.0, rate)[:, 0], sine(-40, 1.0, rate)[:, 0]
    x = np.stack([left, right], axis=1)
    linked = dynamics.Compressor(rate, -30.0, 8.0, 0.0, 1.0, 50.0, link=1.0).process(x)
    free = dynamics.Compressor(rate, -30.0, 8.0, 0.0, 1.0, 50.0, link=0.0).process(x)
    half = dynamics.Compressor(rate, -30.0, 8.0, 0.0, 1.0, 50.0, link=0.5).process(x)

    def gain_db(y, c):
        return 20 * np.log10(np.abs(y[-4800:, c]).max() / np.abs(x[-4800:, c]).max())

    assert gain_db(linked, 0) == pytest.approx(gain_db(linked, 1), abs=1e-6) and gain_db(linked, 0) < -8
    assert gain_db(free, 1) == pytest.approx(0.0, abs=1e-6) and gain_db(free, 0) < -8
    assert gain_db(free, 0) == pytest.approx(gain_db(linked, 0), abs=0.2)
    assert gain_db(linked, 1) < gain_db(half, 1) < gain_db(free, 1)


def test_the_loudest_channel_drives_the_link_whichever_side_it_is_on():
    rate = 48000
    a = np.stack([sine(-6, 0.5, rate)[:, 0], sine(-40, 0.5, rate)[:, 0]], axis=1)
    ya = dynamics.Compressor(rate, -20.0, 8.0, 0.0, 1.0, 50.0).process(a)
    yb = dynamics.Compressor(rate, -20.0, 8.0, 0.0, 1.0, 50.0).process(a[:, ::-1])
    assert np.abs(ya[:, ::-1] - yb).max() < 1e-12


# ---- blocks equal one call ----

def random_blocks(proc, x, rng):
    parts, i = [], 0
    while i < len(x):
        s = int(rng.integers(1, 3000)) if rng.random() < 0.8 else int(rng.integers(1, 9))
        parts.append(proc.process(x[i:i + s]))
        i += s
    return np.concatenate(parts)


def program(rate, seconds, rng):
    n = int(rate * seconds)
    env = np.repeat(rng.uniform(0.002, 2.0, n // 2000 + 1), 2000)[:n]
    return (rng.standard_normal((n, 2)) * env[:, None] * 0.4)


@pytest.mark.parametrize("mode,link", [("decoupled", 1.0), ("branching", 1.0), ("decoupled", 0.4)])
def test_compressor_blocks_equal_one_call(mode, link):
    rng = np.random.default_rng(31)
    x = program(48000, 3.0, rng)
    whole = dynamics.Compressor(48000, -22.0, 4.0, 6.0, 4.0, 90.0, 1.0, link, mode).process(x)
    parts = random_blocks(dynamics.Compressor(48000, -22.0, 4.0, 6.0, 4.0, 90.0, 1.0, link, mode), x, rng)
    diff = np.abs(whole - parts).max()
    assert diff < 1e-9 and np.abs(whole - x).max() > 0.01
    note("dynamics_blocks_vs_one_call_worst", diff)


def test_limiter_blocks_equal_one_call():
    rng = np.random.default_rng(32)
    x = program(48000, 3.0, rng) * 2
    whole = dynamics.Limiter(48000, -3.0, 2.0, 60.0).process(x)
    parts = random_blocks(dynamics.Limiter(48000, -3.0, 2.0, 60.0), x, rng)
    diff = np.abs(whole - parts).max()
    assert diff < 1e-9
    note("dynamics_blocks_vs_one_call_worst", diff)


def test_gate_blocks_equal_one_call():
    rng = np.random.default_rng(33)
    n = 48000 * 3
    env = np.repeat(rng.choice([0.0003, 0.05], n // 12000 + 1), 12000)[:n]
    x = rng.standard_normal((n, 2)) * env[:, None]
    g1, m1 = dynamics.Gate(48000, -40.0, 6.0, 2.0, 30.0, 80.0).process(x, return_mask=True)
    gate = dynamics.Gate(48000, -40.0, 6.0, 2.0, 30.0, 80.0)
    ys, ms, i = [], [], 0
    while i < len(x):
        s = int(rng.integers(1, 2500))
        y, m = gate.process(x[i:i + s], return_mask=True)
        ys.append(y), ms.append(m)
        i += s
    assert np.abs(np.concatenate(ys) - g1).max() < 1e-9 and np.array_equal(np.concatenate(ms), m1)
    assert 0.05 < m1.mean() < 0.95          # the signal really does open and close it
    note("dynamics_blocks_vs_one_call_worst", np.abs(np.concatenate(ys) - g1).max())


def test_float32_in_float32_out():
    x = sine(-6, 0.2, 48000, channels=2).astype(np.float32)
    assert dynamics.Compressor(48000).process(x).dtype == np.float32
    assert dynamics.Limiter(48000).process(x).dtype == np.float32
    assert dynamics.Gate(48000).process(x).dtype == np.float32


# ---- limiter ----

def sliding_max_brute(a, w):
    return np.array([a[i:i + w].max() for i in range(len(a) - w + 1)])


def test_sliding_max_equals_brute_force():
    rng = np.random.default_rng(41)
    a = rng.standard_normal(500)
    for w in (1, 2, 3, 5, 8, 17, 64, 97, 300):
        assert np.array_equal(dynamics._sliding_max(a, w), sliding_max_brute(a, w))


def transient_set(rate, rng):
    """Loud things a limiter has to catch. Peaks run up to +20 dBFS."""
    n = rate * 2
    sets = {}
    clicks = np.zeros((n, 2))
    clicks[rng.integers(0, n, 40), :] = rng.uniform(-10, 10, (40, 2))
    sets["single sample clicks to +20 dBFS"] = clicks
    noise = rng.standard_normal((n, 2)) * 1.5
    sets["noise at about +3 dBFS rms"] = noise
    t = np.arange(n) / rate
    sweep = 4.0 * np.sin(2 * np.pi * (50 * t + (9000 / 4) * t * t))
    sets["sweep at +12 dBFS"] = np.stack([sweep, -sweep], axis=1)
    drums = np.zeros((n, 2))
    for k in range(0, n - 4000, 6000):
        e = np.exp(-np.arange(4000) / 400.0)
        drums[k:k + 4000, 0] = 6 * e * rng.standard_normal(4000)
        drums[k:k + 4000, 1] = 5 * e * rng.standard_normal(4000)
    sets["decaying noise bursts at +15 dBFS"] = drums
    steps = np.zeros((n, 2))
    steps[rate // 2:rate, :] = 3.0
    steps[rate:, 0] = -8.0
    sets["square steps, +10 to +18 dBFS"] = steps
    sets["full scale square"] = np.sign(np.sin(2 * np.pi * 440 * t))[:, None] * np.ones((1, 2))
    return sets


@pytest.mark.parametrize("lookahead,release,ceiling", [(2.0, 50.0, -1.0), (0.5, 5.0, -6.0), (5.0, 500.0, -0.1),
                                                       (1.0, 1.0, -20.0), (0.0, 50.0, -1.0)])
def test_the_limiter_never_exceeds_its_ceiling(lookahead, release, ceiling):
    rate = 48000
    rng = np.random.default_rng(51)
    worst = 0.0
    for name, x in transient_set(rate, rng).items():
        lim = dynamics.Limiter(rate, ceiling, lookahead, release)
        y = np.concatenate([lim.process(x), lim.flush()])
        assert len(y) == len(x) + lim.latency
        peak = np.abs(y).max()
        assert peak <= lin(ceiling), (name, peak, lin(ceiling))
        worst = max(worst, peak / lin(ceiling))
        assert np.abs(x).max() > lin(ceiling)               # the set really is over the ceiling
    note("limiter_worst_over_ceiling_ratio", worst)
    FIGURES.setdefault("limiter_worst_sample_db", -999.0)
    FIGURES["limiter_worst_sample_db"] = max(FIGURES["limiter_worst_sample_db"] - 0, 20 * np.log10(worst) + ceiling)


def test_the_limiter_leaves_quiet_signals_alone_apart_from_the_delay():
    rate = 48000
    x = sine(-12, 0.5, rate, channels=2)
    lim = dynamics.Limiter(rate, -1.0, 2.0, 50.0)
    y = lim.process(x)
    d = lim.latency
    assert d == 96
    assert np.abs(y[d:] - x[:-d]).max() < 1e-12 and np.abs(y[:d]).max() == 0.0


def test_the_limiter_keeps_loud_sustained_sound_near_the_ceiling_not_below_it():
    rate = 48000
    x = sine(6, 1.0, rate)            # +6 dBFS sine
    lim = dynamics.Limiter(rate, -1.0, 2.0, 50.0)
    y = lim.process(x)
    peak_db = 20 * np.log10(np.abs(y[-4800:]).max())
    assert -1.05 < peak_db <= -1.0 + 1e-6
    note("limiter_sustained_gap_db", -1.0 - peak_db)


def test_the_limiter_recovers_after_a_click():
    rate = 48000
    x = np.zeros((rate, 1))
    x[:, 0] = lin(-20) * np.sin(2 * np.pi * 300 * np.arange(rate) / rate)
    x[1000, 0] = 8.0
    lim = dynamics.Limiter(rate, -1.0, 2.0, 20.0)
    y = lim.process(x)
    d = lim.latency
    assert np.abs(y).max() <= lin(-1.0)
    # 20 ms release: after 10 time constants the sound is back to its level
    late = slice(1000 + d + int(0.2 * rate), None)
    assert np.abs(y[late] - np.roll(x, d, axis=0)[late]).max() < 1e-3


# ---- gate ----

def burst_signal(rate, plan, freq=997.0):
    """plan: list of (level dBFS peak or None for silence, seconds). Returns signal and the sample of each change."""
    parts, marks, n = [], [], 0
    for level, secs in plan:
        marks.append(n)
        m = int(secs * rate)
        t = (np.arange(m) + n) / rate
        parts.append(np.zeros(m) if level is None else lin(level) * np.sin(2 * np.pi * freq * t))
        n += m
    return np.concatenate(parts)[:, None], marks


def first(mask, start, value):
    idx = np.nonzero(mask[start:] == value)[0]
    return start + idx[0] if len(idx) else None


def test_the_gate_opens_above_the_threshold_and_not_below():
    rate = 48000
    for level, opens in ((-50.0, False), (-41.0, False), (-39.0, True), (-20.0, True)):
        x, _ = burst_signal(rate, [(None, 0.2), (level, 0.5)])
        _, mask = dynamics.Gate(rate, -40.0, 6.0, 1.0, 50.0, 100.0, detector_ms=2.0).process(x, return_mask=True)
        assert bool(mask[-1]) == opens, (level, opens)
        assert bool(mask[int(0.25 * rate):].any()) == opens


def test_hysteresis_keeps_an_open_gate_open_and_a_closed_gate_closed_between_the_thresholds():
    rate = 48000
    # threshold -40, hysteresis 6: close below -46. -43 sits between the two.
    plan = [(None, 0.3), (-43.0, 0.5), (-30.0, 0.5), (-43.0, 0.8)]
    x, marks = burst_signal(rate, plan)
    gate = dynamics.Gate(rate, -40.0, 6.0, 1.0, 20.0, 50.0, detector_ms=2.0)
    _, mask = gate.process(x, return_mask=True)
    assert not mask[marks[1]:marks[2]].any()                    # never opened at -43
    assert mask[marks[2] + int(0.05 * rate):marks[3]].all()     # open at -30
    assert mask[marks[3]:].all()                                # stays open at -43 (inside the band)
    # without hysteresis the same -43 closes it
    _, mask0 = dynamics.Gate(rate, -40.0, 0.0, 1.0, 20.0, 50.0, detector_ms=2.0).process(x, return_mask=True)
    assert not mask0[marks[3] + int(0.1 * rate):].any()


def test_hold_keeps_the_gate_open_for_hold_ms_after_the_level_falls():
    rate = 48000
    worst = 0.0
    for hold in (0.0, 25.0, 80.0, 300.0):
        plan = [(None, 0.2), (-20.0, 0.3), (-70.0, 1.0)]
        x, marks = burst_signal(rate, plan)
        _, mask = dynamics.Gate(rate, -40.0, 6.0, 1.0, hold, 50.0, detector_ms=2.0).process(x, return_mask=True)
        closed_at = first(mask, marks[2], False)
        delay_ms = (closed_at - marks[2]) / rate * 1000.0
        # hold, plus the time the peak follower needs to fall from -20 dBFS to -46 dBFS (2 ms constant: 26 dB)
        follower_ms = 2.0 * np.log(10 ** (26 / 20))
        assert hold + follower_ms - 0.5 <= delay_ms <= hold + follower_ms + 1.5, (hold, delay_ms)
        worst = max(worst, abs(delay_ms - hold - follower_ms))
    note("gate_hold_error_ms", worst)


def test_a_dip_shorter_than_the_hold_does_not_close_the_gate_and_a_longer_one_does():
    rate = 48000
    for dip, closes in ((0.04, False), (0.15, True)):
        plan = [(None, 0.1), (-20.0, 0.3), (-70.0, dip), (-20.0, 0.4)]
        x, marks = burst_signal(rate, plan)
        _, mask = dynamics.Gate(rate, -40.0, 6.0, 1.0, 80.0, 50.0, detector_ms=2.0).process(x, return_mask=True)
        assert bool(~mask[marks[1] + 100:marks[3] + int(0.01 * rate)].all()) == closes
        assert mask[-1]


def test_gate_attack_and_release_time_constants_within_2_percent():
    rate = 48000
    worst_a = worst_r = 0.0
    for attack in (1.0, 5.0, 20.0):
        for release in (30.0, 100.0, 400.0):
            gate = dynamics.Gate(rate, -40.0, 6.0, attack, 10.0, release, range_db=-60.0, detector_ms=1.0)
            n = int(3 * rate)
            x = np.concatenate([np.full(n, 1e-6), np.full(n, 0.1), np.full(n, 1e-6)])[:, None]
            g = gate.process(x)[:, 0] / x[:, 0]
            floor = 10 ** (-60 / 20)
            up = g[n:2 * n]
            m = int(2.5 * attack / 1000 * rate)
            tau_a = fit_tau((1 - up[:m]) / (1 - floor), rate)
            down = g[2 * n + int(0.01 * rate) + 1:]       # after the 10 ms hold and the follower
            seg = (down - floor) / (1 - floor)
            seg = seg[:int(2.5 * release / 1000 * rate)]
            tau_r = fit_tau(seg, rate)
            ea, er = abs(tau_a / attack - 1), abs(tau_r / release - 1)
            assert ea < 0.02 and er < 0.02, (attack, release, tau_a, tau_r)
            worst_a, worst_r = max(worst_a, ea), max(worst_r, er)
    note("gate_attack_error", worst_a)
    note("gate_release_error", worst_r)


def test_a_closed_gate_attenuates_by_the_range():
    rate = 48000
    x = np.full((rate, 1), lin(-70.0))           # below the threshold all the time
    y = dynamics.Gate(rate, -40.0, 6.0, 1.0, 50.0, 100.0, range_db=-30.0).process(x)
    assert 20 * np.log10(y[-1, 0] / x[-1, 0]) == pytest.approx(-30.0, abs=1e-9)


def test_the_gate_is_linked_across_channels():
    rate = 48000
    left = sine(-20, 0.5, rate)[:, 0]
    x = np.stack([left, 0.001 * left], axis=1)
    y, mask = dynamics.Gate(rate, -40.0, 6.0, 1.0, 50.0, 100.0, detector_ms=2.0).process(x, return_mask=True)
    assert mask[-1] and np.abs(y[-4800:, 1] - x[-4800:, 1]).max() < 1e-12


def test_short_dips_do_not_add_up_towards_the_hold():
    rate = 48000
    plan = [(None, 0.1), (-20.0, 0.3)] + [(-70.0, 0.05), (-20.0, 0.1)] * 4
    x, marks = burst_signal(rate, plan)
    _, mask = dynamics.Gate(rate, -40.0, 6.0, 1.0, 80.0, 50.0, detector_ms=2.0).process(x, return_mask=True)
    assert mask[marks[1] + 100:].all()           # 4 dips of 50 ms (200 ms in all) against a hold of 80 ms
