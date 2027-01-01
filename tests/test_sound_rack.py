"""The effects rack (latheport/sound/rack.py): played from any point it sounds as a render of the whole file, the
limiter's delay is taken out, a knob moved while playing keeps the filters' memory, an effect turned off is
skipped, Save writes what is heard, and playback pushes the rack's output."""

from __future__ import annotations

import numpy as np
import pytest

from latheport import theme
from latheport.sound import eq, model
from latheport.sound import play as sp
from latheport.sound import rack as fx
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_play import FakeFeed, wait
from tests.test_sound_window import app, opened, pump  # noqa: F401 - fixtures

RATE = 48000
BOOST = fx.EQ((eq.Band("lowshelf", 120.0, 6.0), eq.Band("peaking", 60.0, 9.0, q=8.0),  # a slow, ringing band
               eq.Band("peaking", 3000.0, -4.0, q=1.0), eq.Band("highshelf", 9000.0, 3.0)))
SQUASH = fx.Compress(threshold_db=-30.0, ratio=6.0, attack_ms=5.0, release_ms=250.0, makeup_db=6.0)
LIMIT = fx.Limit(ceiling_db=-1.0, lookahead_ms=2.0, release_ms=80.0)
RACKS = {"eq": (BOOST,), "compressor": (SQUASH,), "limiter": (LIMIT,), "all": (BOOST, SQUASH, LIMIT)}


def song(tmp_path, seconds=4.0, ch=2, rate=RATE, name="a.wav"):
    """Noise whose level swings from quiet to loud every half second, so the compressor and limiter work."""
    n = int(seconds * rate)
    x = noise(n, ch).astype(np.float64)
    x *= np.where((np.arange(n) // (rate // 2)) % 2, 4.0, 0.25)[:, None]
    x = x.clip(-32768, 32767).astype(np.int16)
    return model.Timeline(model.open_source(wav(tmp_path / name, x, rate), tmp_path))


def render(tl, a, b, rack, chunk=fx.CHUNK, live=None):
    parts = list(fx.stream(tl, a, b, rack, chunk, live))
    return np.concatenate(parts) if parts else np.zeros((0, tl.channels), np.float32)


def test_with_nothing_on_the_stream_is_the_timeline_itself(tmp_path):
    tl = song(tmp_path)
    tl.delete(10000, 30000)
    for rack in ((), (fx.EQ(on=False), fx.Limit(on=False))):
        assert np.array_equal(render(tl, 500, 90000, rack), tl.frames(500, 90000))


@pytest.mark.parametrize("name", list(RACKS))
def test_played_from_anywhere_it_is_the_whole_render(tmp_path, name):
    tl = song(tmp_path)
    rack = RACKS[name]
    whole = render(tl, 0, len(tl), rack)
    assert whole.shape == (len(tl), 2)
    assert not np.allclose(whole, tl.frames(0, len(tl)), atol=1e-3)  # the rack does something
    for a, b in ((100, 5000), (24000, 60000), (100000, len(tl) - 3000), (len(tl) - 2000, len(tl))):
        part = render(tl, a, b, rack)
        assert part.shape == (b - a, 2)
        assert np.max(np.abs(part - whole[a:b])) < 1e-6, (name, a)


def test_without_the_preroll_a_seek_would_be_heard(tmp_path, monkeypatch):
    """Control: the slow band and the compressor's release need their past; starting cold differs."""
    tl = song(tmp_path)
    whole = render(tl, 0, len(tl), RACKS["all"])
    monkeypatch.setattr(fx.Chain, "preroll", lambda self: 0)
    cold = render(tl, 100000, 140000, RACKS["all"])
    assert np.max(np.abs(cold - whole[100000:140000])) > 1e-3


def test_the_preroll_grows_with_slow_filters_and_long_releases():
    quick = fx.Chain(RATE, (fx.EQ((eq.Band("peaking", 3000.0, 6.0, q=0.7),)),)).preroll()
    slow = fx.Chain(RATE, (fx.EQ((eq.Band("peaking", 40.0, 6.0, q=20.0),)),)).preroll()
    assert 0 < quick < slow
    short = fx.Chain(RATE, (fx.Compress(release_ms=50.0),)).preroll()
    long = fx.Chain(RATE, (fx.Compress(release_ms=1000.0),)).preroll()
    assert 0 < short < long <= fx.MAX_PREROLL_S * RATE


def test_chunk_sizes_do_not_change_the_sound(tmp_path):
    tl = song(tmp_path, seconds=2.0)
    a = render(tl, 3000, 90000, RACKS["all"], chunk=4096)
    b = render(tl, 3000, 90000, RACKS["all"], chunk=1 << 16)
    assert np.max(np.abs(a - b)) < 1e-6


def test_the_limiter_delay_is_taken_out_and_it_holds_its_ceiling(tmp_path):
    tl = song(tmp_path)
    x = tl.frames(0, len(tl))
    quiet = (fx.Limit(ceiling_db=1.0),)  # nothing in a 16-bit file reaches +1 dB, so the limiter only delays
    assert np.array_equal(render(tl, 777, 50000, quiet), x[777:50000])
    loud = (fx.EQ((eq.Band("peaking", 1000.0, 12.0, q=0.5),)), LIMIT)
    y = render(tl, 0, len(tl), loud)
    ceiling = 10 ** (-1.0 / 20)
    assert np.max(np.abs(y)) <= ceiling + 1e-6
    assert np.max(np.abs(render(tl, 0, len(tl), loud[:1]))) > 1.5  # without it the boost would clip


def test_a_knob_moved_while_playing_keeps_the_filters_memory(tmp_path):
    tl = song(tmp_path, seconds=2.0)
    whole = render(tl, 0, len(tl), RACKS["all"])
    calls = [0]

    def same_values_new_rack():  # equal settings, a new rack each chunk: must sound as one unchanged rack
        calls[0] += 1
        return tuple(type(f)(**f.__dict__) for f in RACKS["all"])

    got = render(tl, 0, len(tl), RACKS["all"], chunk=4096, live=same_values_new_rack)
    assert calls[0] > 10
    assert np.max(np.abs(got - whole)) < 1e-6


def test_a_change_while_playing_is_heard_from_the_next_chunk(tmp_path):
    tl = song(tmp_path, seconds=2.0)
    louder = (fx.Compress(**{**SQUASH.__dict__, "makeup_db": 12.0}),)
    state = {"rack": (SQUASH,), "n": 0}

    def live():
        state["n"] += 1
        if state["n"] == 6:
            state["rack"] = louder
        return state["rack"]

    got = render(tl, 0, len(tl), (SQUASH,), chunk=4096, live=live)
    before = render(tl, 0, len(tl), (SQUASH,))
    edge = 5 * 4096
    assert np.max(np.abs(got[:edge] - before[:edge])) < 1e-6
    ratio = np.abs(got[edge + 100:edge + 4000]).sum() / np.abs(before[edge + 100:edge + 4000]).sum()
    assert ratio == pytest.approx(10 ** (6 / 20), rel=1e-3)  # +6 dB at once, the compressor's gain kept


def test_an_effect_turned_off_is_skipped_and_starts_clean_when_back_on():
    chain = fx.Chain(RATE, (BOOST, LIMIT))
    assert chain.latency == round(0.002 * RATE)
    chain.process(np.ones((1000, 2), np.float32))
    eq_unit = chain._units[0]
    chain.update((fx.EQ(BOOST.bands, on=False), LIMIT))
    assert chain._units[0] is None and chain._units[1] is not None
    x = np.random.default_rng(3).standard_normal((500, 2)).astype(np.float32) * 0.01
    chain.update((BOOST, fx.Limit(**{**LIMIT.__dict__, "on": False})))
    assert chain.latency == 0 and chain._units[0] is not eq_unit
    fresh = eq.ParametricEQ(RATE, list(BOOST.bands))
    assert np.allclose(chain.process(x), fresh.process(x), atol=1e-7)


def test_a_band_above_half_the_rate_is_moved_under_it(tmp_path):
    tl = song(tmp_path, seconds=0.5, rate=16000)
    y = render(tl, 0, len(tl), (fx.EQ((eq.Band("highshelf", 12000.0, -6.0),)),))
    assert y.shape == (len(tl), 2) and np.isfinite(y).all()


@pytest.mark.parametrize("bits", [-32, 16])
def test_save_writes_what_is_heard(tmp_path, bits):
    tl = song(tmp_path)
    tl.delete(40000, 50000)
    out = tmp_path / "out.wav"
    model.save_wav(tl, out, bits=bits, rack=RACKS["all"])
    got = model.Timeline(model.open_source(out, tmp_path / "s2")).frames(0, len(tl))
    want = render(tl, 0, len(tl), RACKS["all"])
    assert got.shape == want.shape
    assert np.max(np.abs(got - want)) <= (1e-7 if bits == -32 else 1.5 / 32768)
    plain = tmp_path / "plain.wav"
    model.save_wav(tl, plain, bits=bits)
    assert np.max(np.abs(model.Timeline(model.open_source(plain, tmp_path / "s3")).frames(0, len(tl)) - want)) > 0.01


def test_playback_pushes_the_rack_and_hears_a_change_at_once(tmp_path):
    tl = song(tmp_path, seconds=3.0)
    p = sp.Playback(FakeFeed)
    p.rack = RACKS["all"]
    p.play(tl, 2000, 100000)
    assert wait(lambda: p.ended)
    got = np.concatenate(p.feed.pushed)
    assert np.max(np.abs(got - render(tl, 2000, 100000, RACKS["all"]))) < 1e-6
    p.rack = ()
    p.play(tl, 2000, 100000)
    assert wait(lambda: p.ended)
    assert np.array_equal(np.concatenate(p.feed.pushed), tl.frames(2000, 100000))
    p.close()


@pytest.mark.parametrize("which", ["eq", "limiter"])
def test_an_eq_or_limiter_change_while_playing_is_heard(tmp_path, which):
    tl = song(tmp_path, seconds=2.0)
    if which == "eq":
        old = (BOOST,)
        new = (fx.EQ(BOOST.bands[:2] + (eq.Band("peaking", 3000.0, 9.0, q=1.0),) + BOOST.bands[3:]),)
    else:
        old, new = (LIMIT,), (fx.Limit(**{**LIMIT.__dict__, "ceiling_db": -12.0}),)
    state = {"n": 0}

    def live():
        state["n"] += 1
        return old if state["n"] < 6 else new

    got = render(tl, 0, len(tl), old, chunk=4096, live=live)
    before = render(tl, 0, len(tl), old)
    edge = 5 * 4096
    assert np.max(np.abs(got[:edge - 200] - before[:edge - 200])) < 1e-6
    if which == "eq":
        assert np.max(np.abs(got[edge:] - before[edge:])) > 0.05
    else:
        assert np.max(np.abs(got[edge + 4000:])) <= 10 ** (-12 / 20) + 1e-6 < np.max(np.abs(before[edge + 4000:]))


# ---------------------------------------------------------------- the window's rack panel


def test_the_rack_starts_hidden_and_off_and_opening_it_changes_nothing(opened):  # noqa: F811
    win, _, _ = opened
    assert win.rack_panel.isHidden() and not fx.active(win.rack_panel.rack)
    win.rack_button.click()
    assert win.rack_panel.isVisible() and win.rack_button.isChecked()
    assert not fx.active(win.playback.rack) and "rack:" not in win.status.text()
    win.rack_button.click()
    assert win.rack_panel.isHidden() and not win.rack_button.isChecked()


def test_turning_effects_on_reaches_playback_the_status_and_the_curve(opened):  # noqa: F811
    win, _, _ = opened
    panel = win.rack_panel
    panel.eq_on.setChecked(True)
    panel.bands[1][1].setValue(9.0)
    panel.lim_on.setChecked(True)
    rack = win.playback.rack
    assert rack is panel.rack and rack[0].on and not rack[1].on and rack[2].on
    assert rack[0].bands[1].gain_db == 9.0 and rack[0].bands[1].freq == 400.0
    assert "rack: EQ, limiter" in win.status.text()
    assert panel.card(fx.EQ).curve.setting is rack[0]


def test_save_from_the_window_writes_the_rack(app, opened, tmp_path):  # noqa: F811
    win, x, _ = opened
    panel = win.rack_panel
    panel.comp_on.setChecked(True)
    panel.comp["threshold_db"].setValue(-30.0)
    panel.comp["makeup_db"].setValue(6.0)
    out = tmp_path / "racked.wav"
    win.save(str(out))
    assert pump(app, lambda: win._job is None and out.exists())
    got = model.Timeline(model.open_source(out, tmp_path / "s")).frames(0, len(x))
    want = render(win.tl, 0, len(x), panel.rack)
    assert np.max(np.abs(got - want)) <= 1.5 / 32768
    assert np.max(np.abs(got - x / 32768)) > 0.05


def test_frequencies_stop_under_half_a_low_rate(app, tmp_path):  # noqa: F811
    win = sw.SoundWindow(str(wav(tmp_path / "low.wav", noise(16000), 16000)))
    try:
        assert pump(app, lambda: win.tl is not None and win._job is None)
        assert win.rack_panel.bands[3][0].maximum() == pytest.approx(7600.0)
    finally:
        win.close()


def test_the_rack_panel_follows_light_and_dark(opened):  # noqa: F811
    win, _, _ = opened
    win.set_dark(True)
    assert theme.DARK["surface"] in win.styleSheet()
    win.set_dark(False)
    assert theme.LIGHT["surface"] in win.styleSheet()


def test_apply_makes_the_rack_part_of_the_sound_as_one_undoable_edit(app, opened):  # noqa: F811
    win, x, src = opened
    before = src.read_bytes()
    panel = win.rack_panel
    assert not panel.apply_button.isEnabled()  # nothing on yet
    panel.eq_on.setChecked(True)
    panel.bands[0][1].setValue(9.0)
    panel.lim_on.setChecked(True)
    assert panel.apply_button.isEnabled()
    a, b = 100_003, 290_001
    win.wave.sel = (a, b)
    want = render(win.tl, a, b, panel.rack)
    panel.apply_button.click()
    assert win._job is not None and not panel.apply_button.isEnabled()
    assert pump(app, lambda: win._job is None)
    assert len(win.tl) == len(x) and "Rack applied" in win.status.text()
    assert np.max(np.abs(win.tl.frames(a, b) - want)) < 1e-6
    assert np.array_equal(win.tl.frames(0, a), x[:a] / np.float32(32768))
    assert np.array_equal(win.tl.frames(b, len(x)), x[b:] / np.float32(32768))
    assert not fx.active(panel.rack) and not fx.active(win.playback.rack)  # not heard twice
    assert panel.bands[0][1].value() == 9.0  # the settings stay
    win.undo()
    assert np.array_equal(win.tl.frames(0, len(x)), x / np.float32(32768))
    win.redo()
    assert np.max(np.abs(win.tl.frames(a, b) - want)) < 1e-6
    assert src.read_bytes() == before


def test_a_rendered_source_has_the_right_peaks_and_a_failed_one_leaves_no_file(tmp_path):
    tl = song(tmp_path, seconds=30.0)
    rack, scratch = RACKS["all"], tmp_path / "scratch"
    s = model.render(tl, 5001, 1_400_000, rack, scratch)
    x = np.asarray(s.frames)
    assert np.max(np.abs(x - render(tl, 5001, 1_400_000, rack))) < 1e-6
    assert np.array_equal(s.fine, model.peaks(x, 1.0)) and np.array_equal(s.coarse, model.coarsen(s.fine))
    assert len(list(scratch.iterdir())) == 1

    def stop(f):
        if f > 0.5:
            raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        model.render(tl, 0, len(tl), rack, scratch, stop)
    assert len(list(scratch.iterdir())) == 1


def test_an_edit_while_the_rack_is_applied_wins(app, opened):  # noqa: F811
    win, x, _ = opened
    win.rack_panel.comp_on.setChecked(True)
    win.apply_rack()
    win.tl.delete(0, 1000)
    assert pump(app, lambda: win._job is None)
    assert len(win.tl) == len(x) - 1000 and "nothing done" in win.status.text()
    assert fx.active(win.rack_panel.rack)


def test_closing_while_the_rack_is_applied_stops_it_and_leaves_nothing(app, tmp_path):  # noqa: F811
    win = sw.SoundWindow(str(wav(tmp_path / "long.wav", noise(48000 * 300))))
    assert pump(app, lambda: win.tl is not None and win._job is None)
    win.rack_panel.lim_on.setChecked(True)
    scratch, seen = win.scratch, []
    win.apply_rack()
    win._job.progress.connect(seen.append)
    assert pump(app, lambda: bool(seen))
    win.close()
    assert not scratch.exists() and max(seen) < 1.0


@pytest.mark.parametrize("racked", [False, True])
def test_an_edit_while_saving_does_not_reach_the_file(app, tmp_path, racked):  # noqa: F811
    x = noise(48000 * 120)
    win = sw.SoundWindow(str(wav(tmp_path / "two.wav", x)))
    try:
        assert pump(app, lambda: win.tl is not None and win._job is None)
        win.tl.amplify(0, len(x), 0.5)  # so nothing is copied as stored
        win.tl.amplify(48000 * 60, len(x), 0.5)
        win.rack_panel.lim_on.setChecked(racked)
        want = render(win.tl, 0, len(x), win.rack_panel.rack)
        out, seen = tmp_path / "out.wav", []
        win.save(str(out))
        win._job.progress.connect(seen.append)
        assert not win.save_button.isEnabled()
        assert pump(app, lambda: bool(seen))
        win.tl.delete(48000 * 30, 48000 * 100)
        assert pump(app, lambda: win._job is None)
        got = model.Timeline(model.open_source(out, tmp_path / "s")).frames(0, len(x))
        assert got.shape == want.shape and np.max(np.abs(got - want)) <= 1.5 / 32768
    finally:
        win.close()
