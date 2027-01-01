"""The sound editor's level column: the bars and numbers follow what is heard, Measure reads what meters.py reads of
the same part with the same rack, and readings go as soon as they no longer belong to the sound."""

from __future__ import annotations

import math

import numpy as np
import pytest

from latheport.sound import levels, meters
from latheport.sound import play as sp
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_play import FakeFeed
from tests.test_sound_window import app, pump  # noqa: F401 - fixture


@pytest.fixture
def win(app, tmp_path):  # noqa: F811
    w = sw.SoundWindow(str(wav(tmp_path / "ten.wav", noise(48000 * 10))))
    w.playback = sp.Playback(FakeFeed)
    w.resize(1000, 600)
    w.show()
    assert pump(app, lambda: w.tl is not None and w._job is None)
    w.toggle_levels()
    yield w
    w.close()


def shown(win, name):
    return win.levels.values[name].text()


def measured(app, win):  # noqa: F811
    win.measure()
    assert pump(app, lambda: win._job is None)
    return {k: shown(win, k) for k, _, _ in levels.READINGS}


def want(r):
    return {k: levels.said(getattr(r, k), unit) for k, _, unit in levels.READINGS}


def test_measure_reads_all_of_it_then_the_selection_then_the_rack(app, win):  # noqa: F811
    assert shown(win, "integrated") == "-" and win.levels.about.text() == "Not measured"
    assert measured(app, win) == want(meters.of_timeline(win.tl)) and win.levels.about.text() == "All of it"
    win.tl.amplify(0, 200_000, 0.3)
    win._refresh()
    assert shown(win, "integrated") == "-"  # the sound is another now
    win.wave.sel = (10_000, 220_000)
    part = measured(app, win)
    assert part == want(meters.of_timeline(win.tl, 10_000, 220_000)) and win.levels.about.text() == "The selection"
    win.rack_panel.lim_on.setChecked(True)
    assert win.levels.about.text() == "Not measured"
    win.rack_panel.comp_on.setChecked(True)
    ruled = measured(app, win)
    assert ruled == want(meters.of_timeline(win.tl, 10_000, 220_000, win.rack_panel.rack)) != part
    assert win.levels.about.text() == "The selection, with the rack"
    win.wave.sel = None
    win.wave.changed.emit()
    assert win.levels.about.text() == "Not measured"


def test_the_bars_and_numbers_follow_what_is_heard(app, win):  # noqa: F811
    win.tl.amplify(0, len(win.tl), 0.5)
    metered = []

    class Feed(FakeFeed):
        """Its clock waits 2 s past what was metered: only the last 5 s are kept, which at this speed pass in 0.3 s."""

        def now(self):
            return min(super().now(), sum(metered) / self.rate + 2)

    win.playback = sp.Playback(Feed)
    hear = win.levels.hear
    win.levels.hear = lambda chunks: (metered.extend(map(len, chunks)), hear(chunks))
    win.play()
    assert pump(app, lambda: not win.playback.playing, 10)
    assert sum(metered) == len(win.tl)  # to the last frame
    live = win.levels.live
    x = win.tl.frames(0, len(win.tl))
    whole = meters.of_timeline(win.tl)
    assert live.true_peak_max == pytest.approx(whole.true_peak, abs=1e-6)  # every frame was metered
    assert shown(win, "live true_peak_max") == f"{whole.true_peak:.1f} dBTP"
    assert live.short_term == pytest.approx(meters.of_timeline(win.tl, len(x) - 144_000).integrated, abs=0.1)
    assert all(levels.FLOOR_DB < v < 0 for v in win.levels.bars.level)


def test_a_bar_jumps_up_falls_back_and_remembers_a_full_scale_sample(app):  # noqa: F811
    b = levels.Bars()
    b.show_peaks((-6.0, -math.inf), 0.1)
    assert b.level == [-6.0, -math.inf] and b.peak[0] == -6.0
    b.show_peaks((-40.0, -math.inf), 0.1)
    assert b.level[0] == pytest.approx(-8.0) and b.peak[0] == -6.0  # 20 dB a second; the line stays
    for _ in range(20):
        b.show_peaks((-40.0, 0.0), 0.1)
    assert b.level[0] == -40.0 and b.peak[0] == -40.0 and b.over == [False, True]
    b.clear(1)
    assert b.level == [-math.inf] and b.over == [False]
    b.grab()


def test_silence_reads_as_nothing_to_give(app, win):  # noqa: F811
    win.tl.amplify(0, len(win.tl), 0.0)
    assert set(measured(app, win).values()) == {"-"}


def test_an_edit_while_measuring_leaves_no_stale_reading(app, win):  # noqa: F811
    win.measure()
    win.tl.delete(0, 1000)
    assert pump(app, lambda: win._job is None)
    assert shown(win, "integrated") == "-" and win.levels.about.text() == "Not measured"


def test_another_file_with_one_channel_meters_one(app, win, tmp_path):  # noqa: F811
    win.open(str(wav(tmp_path / "mono.wav", noise(48000, 1))))
    assert pump(app, lambda: win._job is None and win.tl.channels == 1)
    win.play()
    assert len(win.levels.bars.level) == 1 and pump(app, lambda: not win.playback.playing, 10)
    assert np.isfinite(win.levels.bars.level[0])
