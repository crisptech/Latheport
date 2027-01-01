"""Save as...: every kind the dialog offers holds the sound, a failed save leaves what was there, and the repairs in
the Effects menu work from the window."""

from __future__ import annotations

import numpy as np
import pytest

from latheport.sound import mixwindow as mw
from latheport.sound import model, saving
from latheport.sound import rack as fx
from latheport.sound import window as sw
from tests.test_av_tools import needs_ffmpeg
from tests.test_sound_model import noise, wav
from tests.test_sound_window import app, pump  # noqa: F401 - fixture

R = 48000


def tone(seconds=2.0, hz=1000.0, peak=0.3):
    t = np.arange(int(R * seconds)) / R
    return (peak * np.sin(2 * np.pi * hz * t))[:, None] * [1, 0.5]


def made(x, tmp_path):
    x = np.asarray(x, np.float32)
    return model.Timeline(model.record([x], len(x), R, x.shape[1], tmp_path / "s"))


def back(path, tmp_path):
    s = model.open_source(path, tmp_path / "s")
    return s, np.asarray(s.frames, np.float64) * s.scale


def test_the_kind_follows_the_choice_and_the_name():
    flt = {k.name: k for k in saving.KINDS}
    of = saving.kind_of
    assert of("a.wav") == flt["WAV, 16-bit"] and of("a.WAV", bits=-32) == flt["WAV, 32-bit float"]
    assert of("a.flac", bits=24) == flt["FLAC, 24-bit"] and of("a.flac", bits=-32) == flt["FLAC, 24-bit"]
    assert of("a.flac", flt["FLAC, 16-bit"].filter, 24) == flt["FLAC, 16-bit"]
    assert of("a.mp3", flt["FLAC, 16-bit"].filter) == flt["MP3"]  # the ending typed wins
    with pytest.raises(ValueError, match="xyz"):
        of("a.xyz")
    assert saving.named("C:/x/a", flt["Opus"].filter) == "C:/x/a.opus" and saving.named("a.wav", flt["Opus"].filter) == "a.wav"
    assert saving.named("v1.2", "") == "v1.2.wav" and saving.FILTERS.count(";;") == len(saving.KINDS) - 1


@pytest.mark.parametrize("kind", [k for k in saving.KINDS if k.bits], ids=lambda k: k.name)
def test_wav_and_flac_hold_the_sound(tmp_path, kind):
    x = tone()
    saving.write(made(x, tmp_path), tmp_path / f"a.{kind.ext}", kind, tmp_path / "s")
    s, got = back(tmp_path / f"a.{kind.ext}", tmp_path)
    assert (s.rate, s.channels, len(s)) == (R, 2, len(x))
    assert np.abs(got - x).max() <= {16: 1.6 / 32768, 24: 1.1 / 2 ** 23, 32: 1e-7, -32: 1e-7}[kind.bits]
    assert not list(tmp_path.glob(".saving-*"))
    louder = fx.Compress(threshold_db=0, ratio=1, makeup_db=6.0)
    saving.write(made(x, tmp_path), tmp_path / f"b.{kind.ext}", kind, tmp_path / "s", (louder,))
    assert np.abs(back(tmp_path / f"b.{kind.ext}", tmp_path)[1] - x * 10 ** 0.3).max() < 2 / 32768


@needs_ffmpeg
@pytest.mark.parametrize("kind", [k for k in saving.KINDS if not k.bits], ids=lambda k: k.name)
def test_the_other_formats_hold_the_sound_with_the_rack(tmp_path, kind):
    x = tone(3)
    half = fx.Compress(threshold_db=0, ratio=1, makeup_db=6.0206)
    said = []
    saving.write(made(x, tmp_path), tmp_path / f"a.{kind.ext}", kind, tmp_path / "s", (half,), said.append)
    s, got = back(tmp_path / f"a.{kind.ext}", tmp_path)
    assert s.channels == 2 and len(s) / s.rate == pytest.approx(3, abs=0.06)
    mid = got[s.rate:s.rate * 2]
    assert np.sqrt((mid ** 2).mean(0)) == pytest.approx(np.array([0.6, 0.3]) / np.sqrt(2), rel=0.04)
    assert said[-1] == 1.0 and said == sorted(said)
    assert not list((tmp_path / "s").glob("saving-*"))


def test_a_save_that_fails_leaves_the_old_file(tmp_path):
    out = tmp_path / "a.wav"
    out.write_bytes(b"old")

    def stop(f):
        raise OSError("disk full")
    with pytest.raises(OSError, match="disk full"):
        saving.write(made(tone(), tmp_path), out, saving.kind_of(out), tmp_path / "s", progress=stop)
    assert out.read_bytes() == b"old" and [p.name for p in tmp_path.glob("*.wav")] == ["a.wav"]


@pytest.fixture
def opened(app, tmp_path):  # noqa: F811
    wins = []

    def make(x):
        win = sw.SoundWindow(str(wav(tmp_path / f"a{len(wins)}.wav", np.round(np.asarray(x) * 32767).astype(np.int16))))
        wins.append(win)
        win.show()
        assert pump(app, lambda: win.tl is not None)
        return win
    yield make
    for w in wins:
        w.close()


def test_the_dialog_offers_every_kind(app, opened, tmp_path, monkeypatch):  # noqa: F811
    win = opened(tone())
    asked = []
    flac = next(k.filter for k in saving.KINDS if k.name == "FLAC, 24-bit")
    monkeypatch.setattr(sw.QFileDialog, "getSaveFileName",
                        lambda *a: asked.append(a) or (str(tmp_path / "out"), flac))
    win.choose_save()
    assert asked[0][3] == saving.FILTERS and asked[0][4] == "WAV, 16-bit (*.wav)"
    assert pump(app, lambda: win._job is None) and "Saved out.flac" in win.status.text()
    assert back(tmp_path / "out.flac", tmp_path)[0].bits == 24
    win.save(str(tmp_path / "x.doc"))
    assert win._job is None and "Can't save" in win.status.text() and not (tmp_path / "x.doc").exists()


def test_the_mix_is_written_as_chosen(app, tmp_path, monkeypatch):  # noqa: F811
    m = mw.MixWindow()
    m.show()
    try:
        m.add_sounds([str(wav(tmp_path / "a.wav", noise(R)))])
        assert pump(app, lambda: len(m.session) and not m._busy())
        flac = next(k.filter for k in saving.KINDS if k.name == "FLAC, 16-bit")
        monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", lambda *_a: (str(tmp_path / "Mix.flac"), flac))
        m.choose_mix()
        assert pump(app, lambda: not m._busy())
        s, got = back(tmp_path / "Mix.flac", tmp_path)
        assert s.bits == 16 and np.abs(got - noise(R) / 32768).max() < 1.6 / 32768
    finally:
        m.saved = m.session.state
        m.close()


def test_repairs_from_the_menu(app, opened):  # noqa: F811
    rng = np.random.default_rng(4)
    x = tone(6, 220) + rng.standard_normal((R * 6, 2)) * 0.002
    clicks = rng.integers(R, R * 5, 25)
    y = x.copy()
    y[clicks] += 0.5
    win = opened(y)
    win._refresh()
    act = win.fx_actions["mend_clicks"]
    assert act.isEnabled()  # with nothing selected: all of it
    act.trigger()
    assert pump(app, lambda: win._job is None) and "Clicks taken out" in win.status.text()
    left = np.abs(win.tl.frames(0, len(win.tl))[clicks] - x[clicks]).max()
    assert left < 0.03
    win.undo()
    assert np.abs(win.tl.frames(0, len(win.tl)) - y).max() < 1e-4
    win.wave.sel = (0, R // 2)  # no click there
    act.trigger()
    assert pump(app, lambda: win._job is None) and "no clicks found" in win.status.text() and not win.tl.can_undo()
    win.wave.sel = None
    win.fx_actions["mend_hum"].trigger()
    assert pump(app, lambda: win._job is None) and "no hum found" in win.status.text()


def test_rebuilt_peaks_over_full_scale_are_said(app, opened):  # noqa: F811
    t = np.arange(R * 4) / R
    x = np.stack([sum(np.sin(2 * np.pi * f * t) for f in (110, 173, 291, 407)) * 0.35] * 2, 1)
    win = opened(x.clip(-0.98, 0.98))
    win.fx_actions["mend_clipping"].trigger()
    assert pump(app, lambda: win._job is None) and "Clipped peaks rebuilt; they reach +" in win.status.text()
    assert np.abs(win.tl.frames(0, len(win.tl))).max() > 1.05
    hum = tone(8, 333, 0.1) + (0.02 * np.sin(2 * np.pi * 50 * np.arange(R * 8) / R))[:, None]
    win = opened(hum)
    win.fx_actions["mend_hum"].trigger()
    assert pump(app, lambda: win._job is None) and "Mains hum taken out" in win.status.text()
    s = np.abs(np.fft.rfft(win.tl.frames(R * 3, R * 7)[:, 0] * np.hanning(R * 4)))
    assert s[200] < s[333 * 4] * 10 ** (-40 / 20) < s[333 * 4]
