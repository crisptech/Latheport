"""The multitrack model: where parts land, what covers what, the mix against sums worked out here, effects staying in
step, playing from the middle, and the session file."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from latheport.sound import model
from latheport.sound import rack as fxrack
from latheport.sound import session as ses
from tests.test_sound_model import noise, wav

RATE = 48000


def source(tmp_path, n, ch=2, seed=1, rate=RATE, name=None):
    x = (noise(n, ch, seed) / 32768 * 0.5).astype(np.float32)
    return model.open_source(wav(tmp_path / (name or f"{seed}-{n}-{ch}-{rate}.wav"), x, rate, bits=-32), tmp_path)


def mix(s, tmp_path, a=0, b=None, **kw):
    return np.array(ses.mixdown(s.state, s.rate, tmp_path / "scratch", a, b, **kw).frames)


def spans(s, k=0):
    return [(p.at, p.end) for p in s.state.tracks[k].parts]


@pytest.fixture
def two(tmp_path):
    """Two tracks with a part each: 0..60,000 and 30,000..90,000."""
    s = ses.Session(RATE)
    a, b = s.add_track(), s.add_track("Voice")
    s.place(a.id, 0, source(tmp_path, 60_000, seed=1).whole())
    s.place(b.id, 30_000, source(tmp_path, 60_000, seed=2).whole())
    return s


def sounds(s):
    return [np.concatenate([c.samples(0, c.length) for p in t.parts for c in p.clips]) for t in s.state.tracks]


# ---- the mix

def test_the_mix_is_the_sum_where_the_parts_are(two, tmp_path):
    x, y = sounds(two)
    want = np.zeros((90_000, 2), np.float32)
    want[:60_000] += x
    want[30_000:] += y
    assert [t.name for t in two.state.tracks] == ["Track 1", "Voice"]
    assert np.array_equal(mix(two, tmp_path), want) and np.array_equal(mix(two, tmp_path, threads=1), want)
    assert np.array_equal(mix(two, tmp_path, 12_345, 70_001), want[12_345:70_001])


def test_volume_pan_mute_and_solo(two, tmp_path):
    x, y = sounds(two)
    a, b = two.state.tracks
    two.change_track(a.id, volume_db=-6.0, pan=1.0)
    want = np.zeros((90_000, 2))
    want[:60_000, 1] = x[:, 1] * 10 ** (-6 / 20) * math.sqrt(2)
    assert np.allclose(mix(two, tmp_path)[:30_000], want[:30_000], atol=1e-6)
    two.change_track(b.id, mute=True)
    assert np.allclose(mix(two, tmp_path), want, atol=1e-6)
    two.change_track(b.id, mute=False, solo=True)
    only = mix(two, tmp_path)
    assert not only[:30_000].any() and np.array_equal(only[30_000:], y)
    two.change_track(b.id, mute=True)
    assert not mix(two, tmp_path).any()  # muted wins over solo, and the other is not soloed
    two.change_track(b.id, mute=False, solo=False, volume_db=ses.SILENT_DB)
    two.change_track(a.id, mute=True)
    assert not mix(two, tmp_path).any()  # a fader at the bottom is silence


def test_one_channel_sounds_the_same_on_both_sides(tmp_path):
    s = ses.Session(RATE)
    src = source(tmp_path, 5000, ch=1)
    s.place(s.add_track().id, 100, src.whole())
    m = mix(s, tmp_path)
    assert np.array_equal(m[100:, 0], src.frames[:, 0]) and np.array_equal(m[:, 0], m[:, 1]) and not m[:100].any()


def test_curves_move_volume_and_pan_between_their_points(tmp_path):
    s = ses.Session(RATE)
    t = s.add_track()
    src = model.open_source(wav(tmp_path / "ones.wav", np.full((100_000, 2), 0.5, np.float32), bits=-32), tmp_path)
    s.place(t.id, 0, src.whole())
    s.change_track(t.id, volume_db=-2.0, volume_curve=((20_000, 0.0), (80_000, -12.0)))
    m = mix(s, tmp_path)
    for f, db in ((0, -2), (20_000, -2), (50_000, -8), (80_000, -14), (99_999, -14)):
        assert 20 * np.log10(m[f] / 0.5) == pytest.approx([db, db], abs=1e-3)
    s.change_track(t.id, volume_db=0.0, volume_curve=(), pan_curve=((0, -1.0), (100_000, 1.0)))
    m = mix(s, tmp_path)
    assert m[0] == pytest.approx([0.5 * math.sqrt(2), 0], abs=1e-4) and m[50_000] == pytest.approx([0.5, 0.5], abs=1e-4)
    assert (m ** 2).sum(axis=1) == pytest.approx(np.full(100_000, 0.5), abs=1e-4)  # as loud all the way across


def test_an_overlap_cross_fades_at_equal_power(tmp_path):
    s = ses.Session(RATE)
    t = s.add_track()
    one = model.open_source(wav(tmp_path / "l.wav", np.tile(np.float32([0.5, 0]), (10_000, 1)), bits=-32), tmp_path)
    two_ = model.open_source(wav(tmp_path / "r.wav", np.tile(np.float32([0, 0.5]), (10_000, 1)), bits=-32), tmp_path)
    s.place(t.id, 0, one.whole())
    s.place(t.id, 6_000, two_.whole())
    m = mix(s, tmp_path)
    assert spans(s) == [(0, 10_000), (6_000, 16_000)]
    assert (m ** 2).sum(axis=1) == pytest.approx(np.full(16_000, 0.25), abs=1e-5)
    assert m[8_000] == pytest.approx([0.5 * math.sqrt(0.5)] * 2, abs=1e-3)
    assert np.array_equal(mix(s, tmp_path, 8_000, 9_000), m[8_000:9_000])  # from inside the overlap
    assert (np.diff(m[6_000:10_000, 0]) < 0).all() and (np.diff(m[6_000:10_000, 1]) > 0).all()


def test_a_parts_own_fades_and_gain(tmp_path):
    s = ses.Session(RATE)
    src = model.open_source(wav(tmp_path / "o.wav", np.full((10_000, 2), 0.5, np.float32), bits=-32), tmp_path)
    p = s.place(s.add_track().id, 0, src.whole())
    s.change_part(p.id, fade_in=1000, fade_out=4000, gain_db=-6.0206)
    m = mix(s, tmp_path)[:, 0] * 4
    assert m[500] == pytest.approx(0.5, abs=1e-3) and m[5000] == pytest.approx(1, abs=1e-4) and m[8000] == pytest.approx(0.5, abs=1e-3)
    s.change_part(p.id, fade_in=9000, fade_out=9000)  # they can't cross
    q = s.state.tracks[0].parts[0]
    assert (q.fade_in, q.fade_out, q.id) == (9000, 1000, p.id)


RACK = (fxrack.EQ(), fxrack.Compress(threshold_db=-30), fxrack.Limit(ceiling_db=-12))


@pytest.mark.parametrize("where", ["track", "bus", "master"])
def test_effects_sound_as_the_racks_own_stream_and_stay_in_step(two, tmp_path, where):
    plain = mix(two, tmp_path)
    b = two.add_bus()
    t = two.state.tracks[1]
    if where == "track":
        two.change_track(t.id, rack=RACK)
        x, _ = sounds(two)
        rest = np.zeros_like(plain)
        rest[:60_000] = x
        into = plain - rest
    elif where == "bus":
        for k in two.state.tracks:
            two.change_track(k.id, bus=b.id)
        two.change_bus(b.id, rack=RACK)
        rest, into = np.zeros_like(plain), plain
    else:
        two.change_master(master_rack=RACK)
        rest, into = np.zeros_like(plain), plain
    tl = model.Timeline(model.open_source(wav(tmp_path / "into.wav", into, bits=-32), tmp_path))
    want = np.concatenate(list(fxrack.stream(tl, 0, len(tl), RACK))) + rest
    got = mix(two, tmp_path)
    assert np.abs(got - want).max() < 1e-5 and np.abs(got - plain).max() > 0.05  # the rack is heard


def test_a_bus_has_a_fader_and_a_removed_bus_leaves_its_tracks_to_the_master(two, tmp_path):
    plain = mix(two, tmp_path)
    b = two.add_bus("Band")
    for t in two.state.tracks:
        two.change_track(t.id, bus=b.id)
    two.change_bus(b.id, volume_db=-20.0)
    two.change_master(master_db=6.0)
    assert np.allclose(mix(two, tmp_path), plain * 10 ** (-14 / 20), atol=1e-6)
    two.change_bus(b.id, mute=True)
    assert not mix(two, tmp_path).any()
    two.remove_bus(b.id)
    assert [t.bus for t in two.state.tracks] == [0, 0]
    assert np.allclose(mix(two, tmp_path), plain * 10 ** (6 / 20), atol=1e-6)


def test_from_the_middle_is_the_whole_mix_from_there_with_every_rack_on(two, tmp_path):
    b = two.add_bus()
    for t in two.state.tracks:
        two.change_track(t.id, rack=RACK, bus=b.id)
    two.change_bus(b.id, rack=RACK)
    two.change_master(master_rack=RACK)
    whole = mix(two, tmp_path)
    assert np.abs(mix(two, tmp_path, 41_000, 77_000) - whole[41_000:77_000]).max() < 2e-6


def test_the_block_size_makes_no_difference(two):
    two.change_track(two.state.tracks[0].id, rack=RACK, volume_curve=((0, 0.0), (50_000, -20.0)))
    out = []
    for step in (4096, 777, 90_000):
        m = ses.Mixer(lambda: two.state, RATE)
        out.append(np.concatenate([m.frames(i, min(i + step, 90_000)) for i in range(0, 90_000, step)]))
        m.close()
    assert np.abs(out[0] - out[1]).max() < 2e-6 and np.abs(out[0] - out[2]).max() < 2e-6


def test_a_fader_moved_while_it_plays_glides(tmp_path):
    s = ses.Session(RATE)
    t = s.add_track()
    src = model.open_source(wav(tmp_path / "o.wav", np.full((40_000, 2), 0.5, np.float32), bits=-32), tmp_path)
    s.place(t.id, 0, src.whole())
    m = ses.Mixer(lambda: s.state, RATE)
    a = m.frames(0, 4096)
    s.change_track(t.id, volume_db=-20.0)
    b, c = m.frames(4096, 8192), m.frames(8192, 12_288)
    late = s.add_track()
    s.place(late.id, 0, src.whole())  # a track added while it plays
    d = m.frames(12_288, 16_384)
    m.close()
    assert (a == 0.5).all() and c == pytest.approx(0.05, abs=1e-6) and d == pytest.approx(0.55, abs=1e-6)
    assert np.abs(np.diff(np.concatenate([a, b, c])[:, 0])).max() < 0.001  # no click


def test_a_mix_only_goes_forwards(two):
    m = ses.Mixer(lambda: two.state, RATE)
    m.frames(0, 100)
    with pytest.raises(ValueError, match="forwards"):
        m.frames(500, 600)
    m.close()


# ---- where parts go

def test_a_part_put_inside_another_covers_it(tmp_path):
    s = ses.Session(RATE)
    t = s.add_track()
    under = source(tmp_path, 100_000, seed=3)
    s.place(t.id, 0, under.whole())
    top = source(tmp_path, 10_000, seed=4)
    s.place(t.id, 40_000, top.whole())
    assert spans(s) == [(0, 40_000), (40_000, 50_000), (50_000, 100_000)]
    want = np.array(under.frames)
    want[40_000:50_000] = top.frames
    assert np.array_equal(mix(s, tmp_path), want)
    s.undo()
    assert spans(s) == [(0, 100_000)]


def test_what_lies_under_a_part_goes_and_three_never_sound_at_once(tmp_path):
    s = ses.Session(RATE)
    t = s.add_track()
    for at, n in ((0, 10_000), (8_000, 10_000), (20_000, 3_000)):
        s.place(t.id, at, source(tmp_path, n, seed=at + 1).whole())
    s.place(t.id, 5_000, source(tmp_path, 10_000, seed=9).whole())
    assert spans(s) == [(0, 8_000), (5_000, 15_000), (8_000, 18_000), (20_000, 23_000)] or \
        all(a[1] <= c[0] for a, c in zip(spans(s), spans(s)[2:], strict=False))
    s.place(t.id, 19_000, source(tmp_path, 5_000, seed=10).whole())
    assert (20_000, 23_000) not in spans(s) and (19_000, 24_000) in spans(s)


def test_move_between_tracks_is_one_step_and_keeps_the_part(two, tmp_path):
    p = two.state.tracks[0].parts[0]
    steps = len(two._undo)
    two.move(p.id, 100_000, two.state.tracks[1].id)
    assert spans(two, 0) == [] and spans(two, 1) == [(30_000, 90_000), (100_000, 160_000)]
    assert two.find(p.id)[1].at == 100_000 and len(two._undo) == steps + 1
    two.move(p.id, -5)
    assert two.find(p.id)[1].at == 0
    two.undo()
    two.undo()
    assert spans(two, 0) == [(0, 60_000)]
    two.redo()
    assert spans(two, 0) == []


def test_split_and_trim_leave_the_sound_where_it_was(two, tmp_path):
    before = mix(two, tmp_path)
    p = two.state.tracks[0].parts[0]
    two.change_part(p.id, fade_in=500, fade_out=700)
    faded = mix(two, tmp_path)
    two.split(p.id, 20_000)
    assert spans(two) == [(0, 20_000), (20_000, 60_000)] and np.array_equal(mix(two, tmp_path), faded)
    two.trim(two.state.tracks[0].parts[1].id, 25_000, 50_000)
    m = mix(two, tmp_path)
    assert spans(two)[1] == (25_000, 50_000) and np.array_equal(m[25_000:30_000], before[25_000:30_000])
    assert not m[20_000:25_000].any()
    n = len(two._undo)
    two.split(two.state.tracks[0].parts[0].id, 0)  # at its edge: nothing to do
    assert len(two._undo) == n
    two.remove(two.state.tracks[0].parts[0].id)
    assert spans(two) == [(25_000, 50_000)]


def test_sound_that_does_not_fit_is_refused(tmp_path):
    s = ses.Session(RATE)
    t = s.add_track()
    with pytest.raises(ValueError, match="48000 Hz"):
        s.place(t.id, 0, source(tmp_path, 100, rate=44100).whole())
    with pytest.raises(ValueError, match="one or two"):
        s.place(t.id, 0, source(tmp_path, 100, ch=6).whole())
    with pytest.raises(ValueError):
        s.place(t.id, 0, ())
    assert len(s) == 0 and mix(s, tmp_path).shape == (0, 2)


# ---- the file

def test_a_session_saves_and_opens_the_same(two, tmp_path):
    b = two.add_bus("Band")
    a, v = two.state.tracks
    two.change_track(a.id, rack=RACK, bus=b.id, pan=-0.3, volume_curve=((0, 0.0), (9_000, -3.0)))
    two.change_track(v.id, mute=False, solo=True, pan_curve=((5, 0.5),))
    two.change_bus(b.id, volume_db=-1.5, rack=(fxrack.Limit(),))
    two.change_master(master_db=-2.0)
    two.split(a.parts[0].id, 10_000)
    scratch = tmp_path / "made"
    made = model.record(iter([np.float32(noise(5000)) / 65536]), 5000, RATE, 2, scratch)  # an effect's sound
    two.place(v.id, 0, made.whole(), "Take é")
    file = tmp_path / "song" / "My mix.json"
    file.parent.mkdir()
    ses.save(two, file, scratch)
    data = json.loads(file.read_text(encoding="utf-8"))
    assert data["latheport_session"] == 1 and all(not s["file"].startswith("/") and ":" not in s["file"] for s in data["sounds"])
    assert len(list((file.parent / "My mix sounds").iterdir())) == 1
    again = ses.load(file, tmp_path / "other")
    assert again.rate == RATE and not again.can_undo()
    for now, was in zip(again.state.tracks, two.state.tracks, strict=True):
        for name in ("name", "volume_db", "pan", "mute", "solo", "volume_curve", "pan_curve", "rack"):
            assert getattr(now, name) == getattr(was, name), name
        assert [(p.at, p.length, p.name) for p in now.parts] == [(p.at, p.length, p.name) for p in was.parts]
    assert again.state.tracks[0].bus == again.state.buses[0].id
    assert np.array_equal(mix(again, tmp_path), mix(two, tmp_path))
    ses.save(again, file.parent / "copy.json", tmp_path / "other")
    assert json.loads((file.parent / "copy.json").read_text(encoding="utf-8")) == data


def test_a_session_that_cannot_be_opened_says_why(two, tmp_path):
    file = tmp_path / "s.json"
    ses.save(two, file, tmp_path / "scratch")
    good = json.loads(file.read_text(encoding="utf-8"))

    def opens(change):
        d = json.loads(json.dumps(good))
        change(d)
        file.write_text(json.dumps(d), encoding="utf-8")
        with pytest.raises(ValueError) as e:
            ses.load(file, tmp_path)
        return str(e.value)

    assert "missing: gone.wav" in opens(lambda d: d["sounds"][0].update(file="gone.wav"))
    assert "another sound" in opens(lambda d: d["sounds"][0].update(frames=10 ** 9))
    assert "newer" in opens(lambda d: d.update(latheport_session=2))
    assert "damaged" in opens(lambda d: d["tracks"][0].pop("parts"))
    assert "damaged" in opens(lambda d: d["tracks"][0].update(bus=7))
    assert "past the end" in opens(lambda d: d["tracks"][0]["parts"][0]["clips"][0].update(start=59_000))
    for junk in ("", "[]", "{}", "\x00"):
        file.write_text(junk, encoding="utf-8")
        with pytest.raises(ValueError, match="isn't a Latheport session"):
            ses.load(file, tmp_path)


def test_a_failed_save_leaves_the_old_file(two, tmp_path, monkeypatch):
    file = tmp_path / "s.json"
    ses.save(two, file, tmp_path / "scratch")
    old = file.read_bytes()
    two.change_master(master_db=float("nan"))
    with pytest.raises(ValueError):
        ses.save(two, file, tmp_path / "scratch")
    two.change_master(master_db=0.0)

    def refuse(*_):
        raise PermissionError("in use")
    monkeypatch.setattr(ses.os, "replace", refuse)
    with pytest.raises(PermissionError):
        ses.save(two, file, tmp_path / "scratch")
    assert file.read_bytes() == old and not list(tmp_path.glob("*.part"))


def test_a_save_that_fails_halfway_leaves_no_half_sound_to_be_taken_for_a_whole_one(two, tmp_path, monkeypatch):
    scratch, file = tmp_path / "made", tmp_path / "mix.json"
    made = model.record(iter([np.float32(noise(5000)) / 65536]), 5000, RATE, 2, scratch)
    two.place(two.state.tracks[0].id, 200_000, made.whole(), "Take")
    whole = model.save_wav

    def full(tl, out, *a, **kw):
        whole(tl, out, *a, **kw)
        with open(out, "r+b") as f:
            f.truncate(9_000)
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(model, "save_wav", full)
    with pytest.raises(OSError):
        ses.save(two, file, scratch)
    assert list((tmp_path / "mix sounds").iterdir()) == [] and not file.exists()
    monkeypatch.setattr(model, "save_wav", whole)
    (tmp_path / "mix sounds" / f"{Path(made.path).stem}.wav").write_bytes(b"somebody's")  # not ours: it stays
    ses.save(two, file, scratch)
    ses.save(two, file, scratch)  # and again: the sound is there already
    names = sorted(f.name for f in (tmp_path / "mix sounds").iterdir())
    assert names == [f"{Path(made.path).stem} (1).wav", f"{Path(made.path).stem}.wav"]
    assert (tmp_path / "mix sounds" / names[1]).read_bytes() == b"somebody's"
    again = ses.load(file, tmp_path / "other")
    got = again.state.tracks[0].parts[-1].clips[0].source
    assert np.array_equal(np.array(got.frames), np.array(made.frames))
