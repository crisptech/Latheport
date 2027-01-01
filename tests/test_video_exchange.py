"""Cut lists to and from other editors (latheport/video/exchange*.py): EDL (CMX 3600), OpenTimelineIO and Final Cut Pro 7 XML.
Expected numbers in the hand-written files are counted on paper from the formats' public descriptions, not produced by the code."""

import itertools
import json
import math
import os
import random
import sys
import time
import tracemalloc
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from latheport.video import (
    exchange,
    exchange_base,
    exchange_edl,
    exchange_xml,
    files,
)
from latheport.video import sequence as seq
from latheport.video.exchange_base import (
    COLOURS,
    frames_to_tc,
    from_url,
    tc_to_frames,
    to_url,
)
from latheport.video.sequence import Clip, Join, Key, Marker, Project, Sequence, Track

R24, R2398, R25, R2997, R5994, R30 = Fraction(24), Fraction(24000, 1001), Fraction(25), Fraction(30000, 1001), Fraction(60000, 1001), Fraction(30)
RATES = [R24, R2398, R25, R2997, R5994, R30, Fraction(50), Fraction(60)]
POOL = ["C:\\Media\\clip 1.mov", "C:\\Media\\Ünï\\a&b.mov", "D:\\x\\y#z%20.mp4", "\\\\srv\\share\\v 2.mov", "/mnt/media/a b.mov", "clips/c.mov", "plain.mov",
        "C:\\Media\\100% real?.mov"]
NAMES = ["", "Shot 1", "Écran \u2603", 'a "quote" & <tag>', "x: y", "日本語", "AB"]


# ---- timecode, rates, URLs

@pytest.mark.parametrize(("frames", "rate", "drop", "tc"), [
    (0, R24, False, "00:00:00:00"), (86400, R24, False, "01:00:00:00"), (1452, R24, False, "00:01:00:12"), (24 * 3600 * 23 + 5, R24, False, "23:00:00:05"),
    (1800, R2997, True, "00:01:00;02"), (1798, R2997, True, "00:00:59;28"), (17982, R2997, True, "00:10:00;00"), (107892, R2997, True, "01:00:00;00"),
    (1799, R2997, True, "00:00:59;29"), (3600, R2997, True, "00:02:00;04"), (1800, R2997, False, "00:01:00:00"),
    (3600, R5994, True, "00:01:00;04"), (35964, R5994, True, "00:10:00;00"), (215784, R5994, True, "01:00:00;00"),
    (30, R2398, False, "00:00:01:06"), (50, R25, False, "00:00:02:00")])
def test_timecode_counted_on_paper(frames, rate, drop, tc):
    assert frames_to_tc(frames, rate, drop) == tc
    assert tc_to_frames(tc, rate, drop) == frames
    assert tc_to_frames(tc, rate) == frames  # the mark before the frames says drop or not


def test_every_frame_of_two_hours_survives_drop_frame_timecode_both_ways():
    for rate in (R2997, R5994):
        last = None
        for n in range(0, 1_000_000, 7):
            tc = frames_to_tc(n, rate, True)
            assert tc_to_frames(tc, rate, True) == n
            assert last is None or tc > last
            last = tc


def test_drop_frame_numbers_that_do_not_exist_are_refused_and_the_tenth_minute_keeps_them():
    with pytest.raises(ValueError, match="doesn't exist"):
        tc_to_frames("00:01:00;00", R2997, True)
    with pytest.raises(ValueError, match="doesn't exist"):
        tc_to_frames("00:01:00;01", R2997, True)
    assert tc_to_frames("00:10:00;00", R2997, True) == 17982
    assert tc_to_frames("00:01:00;02", R2997, True) == 1800
    with pytest.raises(ValueError):
        tc_to_frames("00:00:01;00", R25, True)
    with pytest.raises(ValueError):
        frames_to_tc(5, R24, True)


@pytest.mark.parametrize("bad", ["", "1:00:00:00", "00:00:00", "00:61:00:00", "00:00:61:00", "00:00:00:24", "ab:cd:ef:gh", "00:00:00:00:00", "-1:00:00:00"])
def test_timecode_that_is_not_one_is_refused(bad):
    with pytest.raises(ValueError):
        tc_to_frames(bad, R24)


def test_the_timecode_hour_and_limits():
    assert exchange_base.hour(R24, False) == 86400 and exchange_base.hour(R2997, True) == 107892 and exchange_base.hour(R5994, True) == 215784
    with pytest.raises(ValueError):
        frames_to_tc(-1, R24)
    with pytest.raises(ValueError, match="99 hours"):
        frames_to_tc(24 * 3600 * 100, R24)


@pytest.mark.parametrize(("x", "want"), [(24, R24), (23.976, R2398), (23.976023976023978, R2398), (29.97, R2997), (59.94, R5994), (25.0, R25),
                                       (12.5, Fraction(25, 2)), (Fraction(24000, 1001), R2398)])
def test_rates_as_files_write_them(x, want):
    assert exchange_base.rate_from_number(x) == want


@pytest.mark.parametrize("bad", [0, -24, float("nan"), float("inf"), 1e9, "24", None, True, 1001])
def test_rates_that_cannot_be_used_are_refused(bad):
    with pytest.raises(ValueError):
        exchange_base.rate_from_number(bad)


URLS = [
    ("C:\\Users\\Me\\My Videos\\a b.mp4", "file://localhost/C%3A/Users/Me/My%20Videos/a%20b.mp4", "file:///C:/Users/Me/My%20Videos/a%20b.mp4"),
    ("D:\\x.mov", "file://localhost/D%3A/x.mov", "file:///D:/x.mov"),
    ("\\\\srv\\share\\x y.mov", "file://srv/share/x%20y.mov", "file://srv/share/x%20y.mov"),
    ("/mnt/media/a b.mov", "file://localhost/mnt/media/a%20b.mov", "file:///mnt/media/a%20b.mov"),
    ("C:\\Media\\Ünï\\a&b#c%d?.mov", "file://localhost/C%3A/Media/%C3%9Cn%C3%AF/a%26b%23c%25d%3F.mov", "file:///C:/Media/%C3%9Cn%C3%AF/a%26b%23c%25d%3F.mov"),
    ("clips/c d.mov", "clips/c%20d.mov", "clips/c%20d.mov"),
]


@pytest.mark.parametrize(("path", "xml", "otio"), URLS)
def test_file_urls_are_written_the_way_the_programs_write_them_and_read_back(path, xml, otio):
    assert to_url(path, "xml") == xml and to_url(path, "otio") == otio
    assert from_url(xml) == path and from_url(otio) == path


@pytest.mark.parametrize(("url", "path"), [
    ("file://localhost/C%3A/dir/a.mov", "C:\\dir\\a.mov"), ("file:///C:/dir/a.mov", "C:\\dir\\a.mov"), ("file:///c|/dir/a.mov", "c:\\dir\\a.mov"),
    ("file://localhost/C:/dir/a.mov", "C:\\dir\\a.mov"), ("file:/C:/dir/a.mov", "C:\\dir\\a.mov"), ("FILE://LOCALHOST/C%3A/a.mov", "C:\\a.mov"),
    ("file://server/share/a%20b.mov", "\\\\server\\share\\a b.mov"), ("file:///usr/a.mov", "/usr/a.mov"), ("file:///", "/"),
    ("http://example.com/a.mov", "http://example.com/a.mov"), ("a%20b.mov", "a b.mov")])
def test_file_urls_as_other_programs_write_them(url, path):
    assert from_url(url) == path


def test_a_path_that_is_not_quoted_is_kept_as_it_is():
    assert from_url("100%.mov", quoted=False) == "100%.mov" and from_url("a%20b.mov", quoted=False) == "a%20b.mov"


@pytest.mark.parametrize("bad", ["file:///C%3A/a%00b.mov", "a\x01b", "x" * 5000])
def test_urls_with_odd_characters_are_refused(bad):
    with pytest.raises(ValueError):
        from_url(bad)


def test_urls_survive_every_path_of_the_pool():
    for p in POOL:
        for style in ("xml", "otio"):
            assert from_url(to_url(p, style)) == p, (p, style)


# ---- the model's side: what to compare after a trip

def first_frames(c: Clip, rate: Fraction, back: int = 0) -> int:
    return round(Fraction(c.start) * rate + c.skip * Fraction(c.speed) - back * Fraction(c.speed))


def canon_groups(sequence: Sequence, only_pairs: bool = False) -> dict[int, int]:
    members: dict[int, int] = {}
    for _, c in sequence.clips():
        if c.group:
            members[c.group] = members.get(c.group, 0) + 1
    order: dict[int, int] = {}
    for _, c in sequence.clips():
        if c.group and (not only_pairs or members[c.group] > 1) and c.group not in order:
            order[c.group] = len(order) + 1
    return order


def close(a: float, b: float, tol: float = 1e-4) -> bool:
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def sampled(c: Clip, name: str) -> list[float]:
    keys = [k.at - c.skip + c.at for _, v in c.settings if isinstance(v, tuple) for k in v]
    frames = sorted({*range(c.at, c.end, max(1, c.length // 6)), c.end - 1, *(f for f in keys if c.at <= f < c.end)})
    return [round(c.value(name, f), 3) for f in frames]


def clip_view(c: Clip, rate: Fraction, back: int = 0) -> dict:
    return {"at": c.at, "length": c.length, "source": c.source, "first": first_frames(c, rate, back), "speed": round(float(c.speed), 6), "name": c.name,
            "off": c.off}


def edl_view(s: Sequence) -> dict:
    """What an EDL keeps of a sequence: a transition that starts before its cut starts at its first frame, and the clips move with it."""
    rate = s.rate
    tracks, events = [], []
    for t in s.tracks:
        clips = [c for c in t.clips if c.kind == seq.FILE]
        if t.hidden or not clips:
            continue
        into = {j.right: j for j in t.joins}
        out_of = {j.left: j for j in t.joins}
        rows = []
        for c in clips:
            v = clip_view(c, rate, into[c.id].before if c.id in into else 0)
            b = into[c.id].before if c.id in into else 0
            v["at"] -= b
            v["length"] += b - (out_of[c.id].before if c.id in out_of else 0)
            rows.append(v)
            events.append((v["at"], v["at"] + v["length"]))
        joins = [(i, i + 1, 0, j.before + j.after, j.kind, j.angle if j.kind == "wipe" else 0.0)
                 for i, c in enumerate(clips[:-1]) for j in t.joins if j.left == c.id and j.right == clips[i + 1].id]
        tracks.append((t.kind, rows, joins))
    marks = sorted((m.at, m.text, COLOURS[exchange_base.colour_name(m.colour)]) for m in s.markers if any(a <= m.at < b for a, b in events))
    return {"name": s.name, "rate": s.rate, "tracks": tracks, "markers": marks}


def otio_view(s: Sequence) -> dict:
    groups = canon_groups(s)
    tracks = []
    for t in s.tracks:
        rows = []
        for c in t.clips:
            v = clip_view(c, s.rate)
            v.update(stream=c.stream, group=groups.get(c.group, 0))
            rows.append(v)
        index = {c.id: i for i, c in enumerate(t.clips)}
        joins = [(index[j.left], index[j.right], j.before, j.after, j.kind, j.angle if j.kind == "wipe" else 0.0) for j in t.joins]
        tracks.append((t.kind, t.name, t.hidden, t.solo, t.locked, t.level, t.pan, rows, joins))
    return {"name": s.name, "rate": s.rate, "size": (s.width, s.height, s.sound_rate), "tracks": tracks,
            "markers": sorted((m.at, m.text, m.colour) for m in s.markers)}


def xml_view(p: Project, s: Sequence) -> dict:
    groups = canon_groups(s, only_pairs=True)
    tracks = []
    for t in s.tracks:
        rows = []
        for c in t.clips:
            if c.kind == seq.SEQUENCE:
                v = {"at": c.at, "length": c.length, "name": c.name, "off": c.off, "skip": c.skip, "inside": xml_view(p, p.find(int(c.source)))}
            else:
                v = clip_view(c, s.rate)
                v["stream"] = c.stream
            v["group"] = groups.get(c.group, 0)
            v["settings"] = {n: sampled(c, n) for n in ("scale", "turn", "x", "y", "opacity", "level") if c.kind != seq.SEQUENCE or n != "level"}
            rows.append(v)
        index = {c.id: i for i, c in enumerate(t.clips)}
        joins = [(index[j.left], index[j.right], j.before, j.after, j.kind, j.angle if j.kind == "wipe" else 0.0) for j in t.joins]
        tracks.append((t.kind, t.hidden, t.locked, rows, joins))
    return {"name": s.name, "rate": s.rate, "size": (s.width, s.height, s.sound_rate), "tracks": tracks,
            "markers": sorted((m.at, m.text) for m in s.markers)}


def differ(a, b, where: str = "") -> str | None:
    """Where two views first differ (numbers that went through text, in settings, may differ in the last digits), or None."""
    if isinstance(a, float) and isinstance(b, float):
        return None if close(a, b) else f"{where}: {a} != {b}"
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return f"{where}: keys {sorted(a)} != {sorted(b)}"
        return next((d for k in a if (d := differ(a[k], b[k], f"{where}.{k}"))), None)
    if isinstance(a, list | tuple) and isinstance(b, list | tuple):
        if len(a) != len(b):
            return f"{where}: {len(a)} items != {len(b)}"
        return next((d for i, (x, y) in enumerate(zip(a, b, strict=True)) if (d := differ(x, y, f"{where}[{i}]"))), None)
    return None if a == b else f"{where}: {a!r} != {b!r}"


# ---- random projects for each format

def rand_values(rng: random.Random, lo: float, hi: float, frames: list[int], hows: list[str]):
    if frames and rng.random() < 0.5:
        return tuple(Key(f, round(rng.uniform(lo, hi), 2), how) for f, how in zip(frames, hows, strict=True))
    return round(rng.uniform(lo, hi), 2)


def rand_sequence(rng: random.Random, fmt: str, rate: Fraction, inner: tuple[Sequence, ...] = ()) -> Sequence:
    tracks = []
    video_n, sound_n = rng.randint(1, 3), rng.randint(0, 3)
    for kind in [seq.VIDEO] * video_n + [seq.SOUND] * sound_n:
        pos, clips = 0, []
        for _ in range(rng.randint(0, 7)):
            pos += rng.choice([0, 0, 0, rng.randint(1, 40)])
            length = rng.randint(4, 70)
            speed = rng.choice([1.0] * 4 + [0.5, 2.0, -1.0, 0.25, 4.0, -0.5, 1.5, -2.0])
            skip = rng.choice([0, 0, rng.randint(1, 9)])
            n = math.ceil((length + 25 + skip) * abs(speed))
            f0 = rng.randint(100, 600) if speed > 0 else n + rng.randint(0, 100)
            kw: dict = {"source": rng.choice(POOL), "start": float(Fraction(f0) / rate), "skip": skip, "name": rng.choice(NAMES), "off": rng.random() < 0.15}
            if speed != 1.0:
                kw["speed"] = speed
            if fmt in ("otio", "xml") and rng.random() < 0.3:
                kw["group"] = rng.choice([5, 6, 7])
            if fmt in ("otio", "xml") and kind == seq.SOUND and rng.random() < 0.3:
                kw["stream"] = rng.randint(1, 3)
            settings = []
            if fmt == "xml":
                frames = sorted(rng.sample(range(skip, skip + 60), rng.randint(2, 3))) if rng.random() < 0.5 else []
                hows = [rng.choice([seq.LINEAR, seq.LINEAR, seq.HOLD]) for _ in frames]
                names = ("scale", "turn", "x", "y", "opacity") if kind == seq.VIDEO else ("level",)
                ranges = {"scale": (10, 300), "turn": (-360, 360), "x": (-900, 900), "y": (-500, 500), "opacity": (0, 100), "level": (-30, 6)}
                settings = [(nm, rand_values(rng, *ranges[nm], frames, hows)) for nm in names if rng.random() < 0.3]
                if inner and kind == seq.VIDEO and rng.random() < 0.25:
                    kw.update(kind=seq.SEQUENCE, source=str(rng.choice(inner).id), start=0.0, speed=1.0, skip=skip)
                    kw.pop("speed", None)
            elif fmt != "xml" and rng.random() < 0.3:
                settings = [("opacity", 50.0), ("saturation", 120.0)]
            c = Clip(pos, length, settings=tuple(sorted(settings)), **kw)
            clips.append(c)
            pos += length
        joins = []
        for a, b in itertools.pairwise(clips):
            if a.end == b.at and rng.random() < 0.5:
                joins.append(Join(a.id, b.id, rng.randint(0, min(a.length, b.length) // 3), rng.randint(0, b.length // 2), rng.choice(["dissolve", "wipe"]),
                                  float(rng.choice([0, 45, 90, -90]))))
        joins = [j for j in joins if j.before + j.after > 0]
        tracks.append(Track(kind, f"T{len(tracks)}", tuple(clips), tuple(joins), hidden=rng.random() < 0.1, solo=rng.random() < 0.1, locked=rng.random() < 0.1,
                            level=rng.choice([0.0, -3.5]), pan=rng.choice([0.0, 25.0])))
    end = max((t.end for t in tracks), default=0)
    colours = [m for m in COLOURS.values()]
    marks = tuple(Marker(rng.randint(0, end + 10), rng.choice(["", "note", "Écran"]), rng.choice(colours)) for _ in range(rng.randint(0, 4)))
    return Sequence(rng.choice(["Cut 1", "Écran \u2603"]), rng.choice([1920, 1280, 3840]), rng.choice([1080, 720, 2160]), rate, tuple(tracks), marks,
                    rng.choice([48000, 44100]))


def rand_project(rng: random.Random, fmt: str) -> tuple[Project, Sequence]:
    rate = rng.choice(RATES)
    inner = tuple(rand_sequence(rng, fmt, rate) for _ in range(1 if fmt == "xml" and rng.random() < 0.4 else 0))
    s = rand_sequence(rng, fmt, rate, inner)
    if fmt != "xml":
        s = replace(s, tracks=tuple(replace(t, locked=False) if fmt == "edl" else t for t in s.tracks))
    return Project((*inner, s), s.id), s


def trip(p: Project, s: Sequence, ext: str, tmp: Path) -> tuple[Project, list[str], list[str]]:
    file = tmp / f"cut{ext}"
    wrote = exchange.write(p, s.id, file)
    q, read_notes = exchange.read(file)
    return q, wrote, read_notes


@pytest.mark.parametrize("seed", range(300))
def test_edl_round_trip_of_random_projects(tmp_path, seed):
    p, s = rand_project(random.Random(seed), "edl")
    q, _, _ = trip(p, s, ".edl", tmp_path)
    got = edl_view(q.sequence)
    assert differ(got, edl_view(s)) is None


@pytest.mark.parametrize("seed", range(300))
def test_otio_round_trip_of_random_projects(tmp_path, seed):
    p, s = rand_project(random.Random(1000 + seed), "otio")
    q, _, _ = trip(p, s, ".otio", tmp_path)
    assert differ(otio_view(q.sequence), otio_view(s)) is None


@pytest.mark.parametrize("seed", range(300))
def test_xml_round_trip_of_random_projects(tmp_path, seed):
    p, s = rand_project(random.Random(2000 + seed), "xml")
    q, _, _ = trip(p, s, ".xml", tmp_path)
    assert differ(xml_view(q, q.sequence), xml_view(p, s)) is None


# ---- hand-written files, with the numbers counted on paper

def put(tmp_path: Path, name: str, text: str | bytes) -> Path:
    f = tmp_path / name
    f.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return f


def clips_of(t: Track) -> list[tuple]:
    return [(c.at, c.length, c.source, c.start, c.speed, c.name) for c in t.clips]


EDL_24 = """TITLE: HAND CUT
FCM: NON-DROP FRAME

001  TAPE1    V     C        00:00:10:00 00:00:12:00 01:00:00:00 01:00:02:00
* FROM CLIP NAME: SHOT_A
* SOURCE FILE: C:\\media\\a.mov
002  TAPE1    V     C        00:00:12:00 00:00:12:00 01:00:02:00 01:00:02:00
002  TAPE2    V     D    012 00:00:20:00 00:00:23:00 01:00:02:00 01:00:05:00
* FROM CLIP NAME: SHOT_A
* TO CLIP NAME: SHOT_B
003  TAPE3    V     C        00:00:30:00 00:00:31:00 01:00:07:00 01:00:08:00
* FROM CLIP NAME: SHOT_C
004  TAPE3    AA    C        00:00:30:00 00:00:31:00 01:00:07:00 01:00:08:00
005  TAPE4    A2    C        00:01:00:12 00:01:01:00 01:00:00:00 01:00:00:12
"""
# 24 frames a second: 10 s = 240, 12 s = 288; 01:00:00:00 = 86400, so 01:00:02:00 is 48 after it, 01:00:05:00 is 120, 01:00:07:00 is 168.


def test_a_hand_written_edl_in_24_frames_reads_as_counted_on_paper(tmp_path):
    p, notes = exchange.read(put(tmp_path, "a.edl", EDL_24))
    s = p.sequence
    assert s.name == "HAND CUT" and s.rate == 24 and notes == ["The frame rate isn't in the file, so 24 was assumed from its timecodes."]
    assert [(t.kind, t.name) for t in s.tracks] == [("video", "V"), ("sound", "AA"), ("sound", "A2")]
    v, aa, a2 = s.tracks
    assert clips_of(v) == [(0, 48, "C:\\media\\a.mov", 10.0, 1.0, "SHOT_A"), (48, 72, "TAPE2", 20.0, 1.0, "SHOT_B"), (168, 24, "TAPE3", 30.0, 1.0, "SHOT_C")]
    assert v.joins == (Join(v.clips[0].id, v.clips[1].id, 0, 12, "dissolve", 0.0),)
    assert clips_of(aa) == [(168, 24, "TAPE3", 30.0, 1.0, "")]
    assert clips_of(a2) == [(0, 12, "TAPE4", 60.5, 1.0, "")]
    assert p.active == s.id and len(p.sequences) == 1 and s.markers == ()


def test_the_rate_is_taken_from_the_timecodes_when_the_file_does_not_say(tmp_path):
    for last, want in (("00:00:00:24", 25), ("00:00:00:29", 30), ("00:00:00:30", 50), ("00:00:00:50", 60)):
        text = f"TITLE: X\nFCM: NON-DROP FRAME\n\n001  A  V  C  00:00:00:00 {last} 01:00:00:00 01:00:00:{last[-2:]}\n"
        p, notes = exchange.read(put(tmp_path, "r.edl", text))
        assert p.sequence.rate == want and len(notes) == 1, last


def test_a_drop_frame_edl_reads_the_skipped_numbers_right(tmp_path):
    text = """TITLE: DROP
FCM: DROP FRAME

001  DFTAPE   V     C        00:00:59;28 00:01:00;02 01:00:00;00 01:00:00;02
002  DFTAPE   V     C        00:09:59;28 00:10:00;00 01:00:00;02 01:00:00;04
"""
    s = exchange.read(put(tmp_path, "d.edl", text))[0].sequence
    assert s.rate == R2997
    # 00:00:59;28 is frame 1798 and 00:01:00;02 is 1800; 00:09:59;28 is 17980 and 00:10:00;00 is 17982; 01:00:00;00 is 107892
    assert [(c.at, c.length, c.start) for c in s.tracks[0].clips] == [(0, 2, float(Fraction(1798) / R2997)), (2, 2, float(Fraction(17980) / R2997))]


def test_an_edl_that_starts_before_the_hour_keeps_its_times(tmp_path):
    text = ("TITLE: X\nFCM: NON-DROP FRAME\n* TIMELINE RATE: 24/1\n\n001  A  V  C  00:00:01:00 00:00:02:00 00:00:10:00 00:00:11:00\n"
            "002  A  V  C  00:00:01:00 00:00:02:00 01:00:00:00 01:00:01:00\n")
    s = exchange.read(put(tmp_path, "e.edl", text))[0].sequence
    assert [(c.at, c.length) for c in s.tracks[0].clips] == [(240, 24), (86400, 24)]


EDL_SPEED = """TITLE: SPEED
FCM: NON-DROP FRAME
* TIMELINE RATE: 25/1

001  REELA    V     C        00:00:00:00 00:00:04:00 01:00:00:00 01:00:02:00
M2   REELA    050.0                      00:00:00:00
* FROM CLIP NAME: FAST
* LOC: 01:00:00:10 RED     look here
002  REELB    V     C        00:00:02:00 00:00:04:00 01:00:02:00 01:00:04:00
M2   REELB    -025.0                     00:00:03:24
003  REELC    V     C        00:00:05:00 00:00:05:00 01:00:04:00 01:00:04:00
003  REELC    V     W001 010 00:00:05:00 00:00:07:00 01:00:04:00 01:00:06:00
* WIPE ANGLE: 90.0
004  REELD    V     C        00:00:00:00 00:00:01:00 01:00:06:00 01:00:07:00
* CLIP DISABLED: TRUE
"""


def test_speed_lines_wipes_markers_and_disabled_clips_are_read(tmp_path):
    s = exchange.read(put(tmp_path, "s.edl", EDL_SPEED))[0].sequence
    assert s.rate == 25
    a, b, c, d = s.tracks[0].clips
    # 25 frames a second: 4 s of source (100 frames) shown in 2 s (50 frames) is twice the speed; M2 50.0 frames a second is 2.0
    assert (a.at, a.length, a.speed, a.start, a.name) == (0, 50, 2.0, 0.0, "FAST")
    # -25.0 frames a second is backwards at normal speed, starting from the picture 00:00:03:24 (frame 99)
    assert (b.at, b.length, b.speed, b.start) == (50, 50, -1.0, 99 / 25)
    assert (c.at, c.length, c.source, c.start) == (100, 50, "REELC", 5.0)
    assert s.tracks[0].joins == (Join(b.id, c.id, 0, 10, "wipe", 90.0),)
    assert (d.at, d.length, d.off) == (150, 25, True) and not a.off
    assert s.markers == (Marker(10, "look here", COLOURS["RED"]),)


def sample_project() -> tuple[Project, Sequence]:
    a = Clip(0, 48, source="C:\\m\\a.mov", name="A", start=1.0)
    b = Clip(48, 48, source="C:\\m\\b.mov", name="B", start=5.0)
    s = Sequence("Cut", tracks=(Track(clips=(a, b), joins=(Join(a.id, b.id, 6, 6),)),), rate=R24)
    return Project((s,), s.id), s


def tokens(text: str) -> list[list[str]]:
    return [line.split() for line in text.splitlines() if line.strip()]


def test_an_edl_is_written_the_way_cmx_3600_lays_it_out(tmp_path):
    p, s = sample_project()
    exchange.write(p, s.id, tmp_path / "w.edl")
    got = tokens((tmp_path / "w.edl").read_text("utf-8"))
    # A shows 42 frames before the dissolve starts (source 1.0 s = 24 .. 66 = 00:00:02:18), the dissolve is 12 frames from 01:00:01:18, and B comes in 6 frames
    # early (5.0 s = 120, minus 6 = 114 = 00:00:04:18) and runs 54 frames to the source frame 168 (00:00:07:00), the record 01:00:04:00
    assert got == [
        ["TITLE:", "Cut"], ["FCM:", "NON-DROP", "FRAME"], ["*", "TIMELINE", "RATE:", "24/1"],
        ["001", "A", "V", "C", "00:00:01:00", "00:00:02:18", "01:00:00:00", "01:00:01:18"],
        ["*", "FROM", "CLIP", "NAME:", "A"], ["*", "SOURCE", "FILE:", "C:\\m\\a.mov"],
        ["002", "A", "V", "C", "00:00:02:18", "00:00:02:18", "01:00:01:18", "01:00:01:18"],
        ["002", "B", "V", "D", "012", "00:00:04:18", "00:00:07:00", "01:00:01:18", "01:00:04:00"],
        ["*", "FROM", "CLIP", "NAME:", "A"], ["*", "TO", "CLIP", "NAME:", "B"], ["*", "SOURCE", "FILE:", "C:\\m\\b.mov"]]


def test_speed_backwards_markers_and_disabled_clips_are_written(tmp_path):
    fast = Clip(0, 48, source="C:\\m\\a.mov", speed=2.0)
    back = Clip(48, 48, source="C:\\m\\b.mov", start=3.0, speed=-1.0, off=True)
    s = Sequence("S", tracks=(Track(clips=(fast, back)), Track(seq.SOUND, clips=(Clip(10, 24, source="C:\\m\\c.mov", start=2.0),))),
                 markers=(Marker(5, "hi there", "#FF0000"), Marker(60, "", "#E0A030"), Marker(500, "late")), rate=R24)
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.edl")
    flat = [" ".join(t) for t in tokens((tmp_path / "w.edl").read_text("utf-8"))]
    # twice the speed: 96 frames of source (00:00:04:00) in 48, and M2 says 2.0 times 24 frames a second
    assert "001 A V C 00:00:00:00 00:00:04:00 01:00:00:00 01:00:02:00" in flat and "M2 A 48.0 00:00:00:00" in flat
    # backwards from the picture at 3.0 s (frame 72): the source runs 25 .. 73 (00:00:01:01 .. 00:00:03:01) and M2 names -24.0 from 00:00:03:00
    assert "002 B V C 00:00:01:01 00:00:03:01 01:00:02:00 01:00:04:00" in flat and "M2 B -24.0 00:00:03:00" in flat
    assert "* CLIP DISABLED: TRUE" in flat and "* LOC: 01:00:00:05 RED hi there" in flat and "* LOC: 01:00:02:12 YELLOW" in flat
    assert not any("late" in x for x in flat)
    assert "003 C A C 00:00:02:00 00:00:03:00 01:00:00:10 01:00:01:10" in flat


def test_a_drop_frame_sequence_is_written_in_drop_frame(tmp_path):
    s = Sequence("D", tracks=(Track(clips=(Clip(0, 2, source="x.mov", start=float(Fraction(1798) / R2997)),)),), rate=R2997)
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.edl")
    flat = [" ".join(t) for t in tokens((tmp_path / "w.edl").read_text("utf-8"))]
    assert "FCM: DROP FRAME" in flat and "001 X V C 00:00:59;28 00:01:00;02 01:00:00;00 01:00:00;02" in flat


def otio_time(v: float, rate: float) -> dict:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": rate, "value": v}


def otio_range(start: float, dur: float, rate: float) -> dict:
    return {"OTIO_SCHEMA": "TimeRange.1", "start_time": otio_time(start, rate), "duration": otio_time(dur, rate)}


def otio_clip(name: str, rng: dict, url: str | None, **more) -> dict:
    ref = {"OTIO_SCHEMA": "ExternalReference.1", "target_url": url} if url else {"OTIO_SCHEMA": "MissingReference.1"}
    return {"OTIO_SCHEMA": "Clip.2", "name": name, "source_range": rng, "media_references": {"DEFAULT_MEDIA": ref},
            "active_media_reference_key": "DEFAULT_MEDIA", **more}


def test_a_hand_written_otio_file_reads_as_counted_on_paper(tmp_path):
    doc = {"OTIO_SCHEMA": "Timeline.1", "name": "Hand", "global_start_time": otio_time(86400, 24),
           "metadata": {"latheport": {"width": 1280, "height": 720, "sound_rate": 44100}}, "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [
               {"OTIO_SCHEMA": "Track.1", "kind": "Video", "name": "V1", "children": [
                   otio_clip("A", otio_range(240, 48, 24), "file:///C:/media/a%20b.mov"),
                   {"OTIO_SCHEMA": "Gap.1", "source_range": otio_range(0, 24, 24)},
                   otio_clip("B", otio_range(96, 24, 48), "file://localhost/D%3A/b.mov"),
                   {"OTIO_SCHEMA": "Transition.1", "transition_type": "SMPTE_Dissolve", "in_offset": otio_time(6, 48), "out_offset": otio_time(4, 24)},
                   otio_clip("C", otio_range(0, 24, 24), None, effects=[{"OTIO_SCHEMA": "LinearTimeWarp.1", "time_scalar": 2.0}]),
                   {"OTIO_SCHEMA": "Stack.1", "children": []}]},
               {"OTIO_SCHEMA": "Track.1", "kind": "Audio", "name": "A1", "enabled": False, "children": [
                   otio_clip("S", otio_range(24, 24, 24), "file:///mnt/x.wav", enabled=False, metadata={"latheport": {"stream": 1, "group": 3}})]}],
               "markers": [{"OTIO_SCHEMA": "Marker.2", "name": "m", "color": "RED", "marked_range": otio_range(24, 0, 24)}]}}
    p, notes = exchange.read(put(tmp_path, "h.otio", json.dumps(doc)))
    s = p.sequence
    assert (s.name, s.rate, s.width, s.height, s.sound_rate) == ("Hand", 24, 1280, 720, 44100)
    v, a = s.tracks
    # A is 48 frames from 10 s, a gap of 24, B 24 ticks at 48 a second = 12 frames from 2 s (at 72), C 24 frames at twice the speed (at 84)
    assert clips_of(v) == [(0, 48, "C:\\media\\a b.mov", 10.0, 1.0, "A"), (72, 12, "D:\\b.mov", 2.0, 1.0, "B"), (84, 24, "", 0.0, 2.0, "C")]
    assert v.joins == (Join(v.clips[1].id, v.clips[2].id, 3, 4, "dissolve", 0.0),)
    assert (a.kind, a.hidden) == ("sound", True) and clips_of(a) == [(0, 24, "/mnt/x.wav", 1.0, 1.0, "S")]
    assert a.clips[0].off and a.clips[0].stream == 1 and a.clips[0].group > 0 and a.clips[0].group != 3
    assert s.markers == (Marker(24, "m", COLOURS["RED"]),)
    assert notes == ["Something in a track that isn't a clip, gap or transition was left out."]


def test_an_otio_file_is_written_as_the_schema_lays_it_out(tmp_path):
    p, s = sample_project()
    exchange.write(p, s.id, tmp_path / "w.otio")
    d = json.loads((tmp_path / "w.otio").read_text("utf-8"))
    assert d["OTIO_SCHEMA"] == "Timeline.1" and d["tracks"]["OTIO_SCHEMA"] == "Stack.1"
    track = d["tracks"]["children"][0]
    assert track["OTIO_SCHEMA"] == "Track.1" and track["kind"] == "Video"
    a, tr, b = track["children"]
    assert a["OTIO_SCHEMA"] == "Clip.2" and a["source_range"]["start_time"] == {"OTIO_SCHEMA": "RationalTime.1", "rate": 24.0, "value": 24.0}
    assert a["source_range"]["duration"]["value"] == 48.0 and b["source_range"]["start_time"]["value"] == 120.0
    assert a["media_references"]["DEFAULT_MEDIA"]["target_url"] == "file:///C:/m/a.mov" and a["active_media_reference_key"] == "DEFAULT_MEDIA"
    assert tr["OTIO_SCHEMA"] == "Transition.1" and tr["transition_type"] == "SMPTE_Dissolve"
    assert (tr["in_offset"]["value"], tr["out_offset"]["value"], tr["in_offset"]["rate"]) == (6.0, 6.0, 24.0)


def test_otio_speed_gaps_and_disabled_clips_are_written(tmp_path):
    s = Sequence("S", tracks=(Track(clips=(Clip(10, 24, source="a.mov", speed=-2.0, start=4.0, off=True),)),), rate=R25)
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.otio")
    kids = json.loads((tmp_path / "w.otio").read_text("utf-8"))["tracks"]["children"][0]["children"]
    assert kids[0]["OTIO_SCHEMA"] == "Gap.1" and kids[0]["source_range"]["duration"]["value"] == 10.0
    c = kids[1]
    assert c["enabled"] is False and c["source_range"]["start_time"]["value"] == 100.0 and c["source_range"]["duration"]["value"] == 24.0
    assert c["effects"][0]["OTIO_SCHEMA"] == "LinearTimeWarp.1" and c["effects"][0]["time_scalar"] == -2.0


XML_HAND = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4">
  <sequence id="sequence-1" TL.SQAudioVisibleBase="0" explodedTracks="true">
    <uuid>b5bd7eb2-0cd6-4f26-81d1-111111111111</uuid>
    <duration>240</duration>
    <rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>
    <name>Hand Cut</name>
    <media>
      <video>
        <format><samplecharacteristics>
          <rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>
          <width>1280</width><height>720</height><anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>
        </samplecharacteristics></format>
        <track TL.SQTrackShy="0" TL.SQTrackExpandedHeight="25" MZ.TrackTargeted="1">
          <clipitem id="clipitem-1">
            <masterclipid>masterclip-1</masterclipid>
            <name>Shot A</name>
            <enabled>TRUE</enabled>
            <duration>1000</duration>
            <rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>
            <start>0</start><end>-1</end><in>48</in><out>96</out>
            <pproTicksIn>1016064000000</pproTicksIn><pproTicksOut>2032128000000</pproTicksOut>
            <alphatype>none</alphatype>
            <file id="file-1">
              <name>a b.mov</name>
              <pathurl>file://localhost/C%3A/Media/My%20Clips/a%20b.mov</pathurl>
              <rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>
              <duration>1000</duration>
              <media><video><samplecharacteristics><width>1440</width><height>1080</height></samplecharacteristics></video></media>
            </file>
            <filter><effect><name>Basic Motion</name><effectid>basic</effectid><effectcategory>motion</effectcategory><effecttype>motion</effecttype><mediatype>video</mediatype>
              <parameter authoringApp="PremierePro"><parameterid>scale</parameterid><name>Scale</name><valuemin>0</valuemin><valuemax>1000</valuemax><value>50</value></parameter>
              <parameter authoringApp="PremierePro"><parameterid>rotation</parameterid><name>Rotation</name><valuemin>-8640</valuemin><valuemax>8640</valuemax><value>10</value></parameter>
              <parameter authoringApp="PremierePro"><parameterid>center</parameterid><name>Center</name><value><horiz>0.1</horiz><vert>-0.2</vert></value></parameter>
            </effect></filter>
            <filter><effect><name>Opacity</name><effectid>opacity</effectid><effectcategory>motion</effectcategory><effecttype>motion</effecttype><mediatype>video</mediatype>
              <parameter authoringApp="PremierePro"><parameterid>opacity</parameterid><name>opacity</name><valuemin>0</valuemin><valuemax>100</valuemax>
                <keyframe><when>0</when><value>100</value><interpolation><name>hold</name></interpolation></keyframe>
                <keyframe><when>24</when><value>0</value></keyframe></parameter>
            </effect></filter>
            <link><linkclipref>clipitem-1</linkclipref><mediatype>video</mediatype><trackindex>1</trackindex><clipindex>1</clipindex></link>
            <link><linkclipref>clipitem-3</linkclipref><mediatype>audio</mediatype><trackindex>1</trackindex><clipindex>1</clipindex><groupindex>1</groupindex></link>
          </clipitem>
          <transitionitem>
            <start>40</start><end>56</end><alignment>center</alignment><cutPointTicks>1016064000000</cutPointTicks>
            <rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>
            <effect><name>Cross Dissolve</name><effectid>Cross Dissolve</effectid><effectcategory>Dissolve</effectcategory><effecttype>transition</effecttype><mediatype>video</mediatype></effect>
          </transitionitem>
          <clipitem id="clipitem-2">
            <name>Shot B</name>
            <enabled>TRUE</enabled>
            <duration>500</duration>
            <rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>
            <start>-1</start><end>120</end><in>10</in><out>154</out>
            <file id="file-1"/>
            <filter><effect><name>Time Remap</name><effectid>timeremap</effectid><effectcategory>motion</effectcategory><effecttype>motion</effecttype><mediatype>video</mediatype>
              <parameter authoringApp="PremierePro"><parameterid>variablespeed</parameterid><name>variablespeed</name><value>0</value></parameter>
              <parameter authoringApp="PremierePro"><parameterid>speed</parameterid><name>speed</name><valuemin>-100000</valuemin><valuemax>100000</valuemax><value>200</value></parameter>
              <parameter authoringApp="PremierePro"><parameterid>reverse</parameterid><name>reverse</name><value>FALSE</value></parameter>
            </effect></filter>
          </clipitem>
          <enabled>TRUE</enabled>
          <locked>FALSE</locked>
        </track>
        <track>
          <clipitem id="clipitem-4">
            <name>Nested</name>
            <start>0</start><end>24</end><in>0</in><out>24</out>
            <sequence id="sequence-2">
              <duration>50</duration>
              <rate><timebase>25</timebase><ntsc>FALSE</ntsc></rate>
              <name>Inner</name>
              <media><video><track>
                <clipitem id="clipitem-9"><name>Deep</name><start>0</start><end>50</end><in>5</in><out>55</out>
                  <file id="file-2"><name>d.mov</name><pathurl>file:///usr/d.mov</pathurl></file></clipitem>
              </track></video></media>
            </sequence>
          </clipitem>
          <clipitem id="clipitem-5"><name>Nested again</name><start>24</start><end>48</end><in>0</in><out>24</out><sequence id="sequence-2"/></clipitem>
        </track>
      </video>
      <audio>
        <numOutputChannels>2</numOutputChannels>
        <format><samplecharacteristics><depth>16</depth><samplerate>44100</samplerate></samplecharacteristics></format>
        <track>
          <clipitem id="clipitem-3">
            <name>Shot A</name><enabled>FALSE</enabled><rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>
            <start>0</start><end>48</end><in>48</in><out>96</out>
            <file id="file-1"/>
            <sourcetrack><mediatype>audio</mediatype><trackindex>2</trackindex></sourcetrack>
            <filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effectcategory>audiolevels</effectcategory><effecttype>audiolevels</effecttype><mediatype>audio</mediatype>
              <parameter authoringApp="PremierePro"><parameterid>level</parameterid><name>Level</name><valuemin>0</valuemin><valuemax>3.98109</valuemax><value>0.5</value></parameter>
            </effect></filter>
            <link><linkclipref>clipitem-1</linkclipref><mediatype>video</mediatype><trackindex>1</trackindex><clipindex>1</clipindex></link>
            <link><linkclipref>clipitem-3</linkclipref><mediatype>audio</mediatype><trackindex>1</trackindex><clipindex>1</clipindex></link>
          </clipitem>
          <enabled>FALSE</enabled>
          <locked>TRUE</locked>
        </track>
      </audio>
    </media>
    <timecode><rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate><string>01:00:00:00</string><frame>86400</frame><displayformat>NDF</displayformat></timecode>
    <marker><name>Note</name><comment>c</comment><in>12</in><out>-1</out></marker>
  </sequence>
</xmeml>
"""


def test_a_hand_written_premiere_style_xml_reads_as_counted_on_paper(tmp_path):
    p, notes = exchange.read(put(tmp_path, "h.xml", XML_HAND))
    inner, outer = p.sequences
    assert p.active == outer.id and (inner.name, outer.name) == ("Inner", "Hand Cut") and notes == []
    assert (outer.width, outer.height, outer.sound_rate, outer.rate) == (1280, 720, 44100, R2398)
    v1, v2, a1 = outer.tracks
    a, b = v1.clips
    # the transition runs 40 .. 56 and is centred: the cut is at 48, so A is 0 .. 48 and B 48 .. 120, the transition 8 frames before and after
    assert (a.at, a.length, a.name, a.source) == (0, 48, "Shot A", "C:\\Media\\My Clips\\a b.mov")
    assert (b.at, b.length, b.name, b.source) == (48, 72, "Shot B", a.source)
    assert v1.joins == (Join(a.id, b.id, 8, 8, "dissolve", 0.0),)
    # in 48 on a clip at 24000/1001 frames a second is 2.002 s; B starts at 10 frames, and plays twice as fast
    assert a.start == pytest.approx(2.002) and b.start == pytest.approx(10 / R2398) and (a.speed, b.speed) == (1.0, 2.0)
    assert dict(a.settings) == {"scale": 50.0, "turn": 10.0, "x": pytest.approx(128.0), "y": pytest.approx(-144.0),
                                "opacity": (Key(0, 100.0, seq.HOLD), Key(24, 0.0, seq.LINEAR))}
    assert a.total == 952 and b.total == 495  # 1000 frames of file, 48 and 10 of them before the first picture, at twice the speed for B
    assert [(c.kind, c.at, c.length, c.skip, c.name) for c in v2.clips] == [("sequence", 0, 24, 0, "Nested"), ("sequence", 24, 24, 0, "Nested again")]
    assert v2.clips[0].source == v2.clips[1].source == str(inner.id)
    assert (inner.rate, inner.width, inner.height) == (25, 1440, 1080)  # no format of its own: the size of the first file
    (deep,) = inner.tracks[0].clips
    assert (deep.at, deep.length, deep.source, deep.start) == (0, 50, "/usr/d.mov", 0.2)
    assert (a1.hidden, a1.locked, v1.hidden, v1.locked) == (True, True, False, False)
    (s,) = a1.clips
    assert (s.off, s.stream, s.start) == (True, 1, a.start) and dict(s.settings)["level"] == pytest.approx(-6.0206, abs=1e-4)
    assert a.group == s.group and a.group > 0 and b.group == 0
    assert outer.markers == (Marker(12, "Note"),)


def test_alignments_and_a_fade_from_black_are_read(tmp_path):
    def item(i: int, start: str, end: str, tin: int, tout: int) -> str:
        return (f'<clipitem id="c{i}"><name>c{i}</name><start>{start}</start><end>{end}</end><in>{tin}</in><out>{tout}</out>'
                f'<file id="f1"><pathurl>x.mov</pathurl></file></clipitem>')

    def tr(start: int, end: int, al: str) -> str:
        return f"<transitionitem><start>{start}</start><end>{end}</end><alignment>{al}</alignment><effect><name>Cross Dissolve</name></effect></transitionitem>"

    track = (tr(0, 10, "start-black") + item(1, "10", "-1", 0, 40) + tr(30, 50, "start") + item(2, "-1", "-1", 0, 40) + tr(60, 80, "end")
             + item(3, "-1", "-1", 0, 40) + tr(100, 108, "center") + item(4, "-1", "200", 0, 92))
    text = (f'<xmeml version="5"><project><name>P</name><children><bin><children><sequence id="s1"><rate><timebase>25</timebase></rate><name>R</name>'
            f"<media><video><track>{track}</track></video></media></sequence></children></bin></children></project></xmeml>")
    s = exchange.read(put(tmp_path, "a.xml", text))[0].sequence
    c1, c2, c3, c4 = s.tracks[0].clips
    # start: the cut is where the transition starts (30); end: where it ends (80); center: the middle (104), which ends the clip before and starts the one after
    assert [(c.at, c.end) for c in (c1, c2, c3, c4)] == [(10, 30), (30, 80), (80, 104), (104, 200)]
    assert [(j.before, j.after) for j in s.tracks[0].joins] == [(0, 20), (20, 0), (4, 4)]
    assert s.rate == 25


def test_several_sequences_in_a_resolve_style_project_all_come_in_and_the_first_is_active(tmp_path):
    def sequence(i: int, name: str) -> str:
        return (f'<sequence id="sequence-{i}"><name>{name}</name><rate><timebase>24</timebase><ntsc>FALSE</ntsc></rate><media><video><track>'
                f'<clipitem id="ci{i}"><name>c</name><start>0</start><end>10</end><in>0</in><out>10</out><file id="f{i}"><pathurl>file:///C:/x{i}.mov</pathurl></file>'
                "</clipitem></track></video></media></sequence>")
    text = f'<xmeml version="5"><project><name>P</name><children>{sequence(1, "One")}<bin><children>{sequence(2, "Two")}</children></bin></children></project></xmeml>'
    p, _ = exchange.read(put(tmp_path, "r.xml", text))
    assert [s.name for s in p.sequences] == ["One", "Two"] and p.sequence.name == "One"
    assert p.sequences[1].tracks[0].clips[0].source == "C:\\x2.mov"


def test_xml_is_written_as_premiere_and_resolve_lay_it_out(tmp_path):
    _, s = sample_project()
    s = replace(s, rate=R2398, tracks=(replace(s.tracks[0], clips=tuple(replace(c, settings=(("opacity", 50.0),)) for c in s.tracks[0].clips)),))
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.xml")
    text = (tmp_path / "w.xml").read_text("utf-8")
    assert text.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">') and text.endswith("</xmeml>\n")
    assert "<rate><timebase>24</timebase><ntsc>TRUE</ntsc></rate>" in text
    assert text.count('<file id="file-1">') == 1 and text.count('<file id="file-2">') == 1 and "<pathurl>file://localhost/C%3A/m/a.mov</pathurl>" in text
    assert "<start>42</start><end>54</end><alignment>center</alignment>" in text
    assert "<start>0</start><end>48</end><in>24</in><out>72</out>" in text and "<start>48</start><end>96</end><in>120</in><out>168</out>" in text
    assert "<parameterid>opacity</parameterid>" in text and "<value>50.0</value>" in text


def test_a_file_that_is_used_again_is_only_described_once_and_then_referred_to(tmp_path):
    s = Sequence("S", tracks=(Track(clips=(Clip(0, 10, source="C:\\m\\a.mov"), Clip(10, 10, source="C:\\m\\a.mov"))),
                              Track(seq.SOUND, clips=(Clip(0, 10, source="C:\\m\\a.mov"),))), rate=R24)
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.xml")
    text = (tmp_path / "w.xml").read_text("utf-8")
    assert text.count('<file id="file-1">') == 1 and text.count('<file id="file-1"/>') == 2 and text.count("<pathurl>") == 1


def test_xml_motion_and_levels_are_written_in_the_units_of_the_format(tmp_path):
    c = Clip(0, 48, source="a.mov", settings=(("scale", 50.0), ("turn", 10.0), ("x", 128.0), ("y", -144.0)))
    snd = Clip(0, 48, source="a.mov", settings=(("level", -6.0206),))
    s = Sequence("S", 1280, 720, R24, (Track(clips=(c,)), Track(seq.SOUND, clips=(snd,))))
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.xml")
    text = (tmp_path / "w.xml").read_text("utf-8")
    assert "<parameterid>scale</parameterid><name>Scale</name><valuemin>0</valuemin><valuemax>1000</valuemax><value>50.0</value>" in text
    assert "<parameterid>rotation</parameterid>" in text and "<value>10.0</value>" in text
    # a centre is a fraction of the picture: 128 / 1280 and -144 / 720
    assert "<horiz>0.1</horiz><vert>-0.2</vert>" in text
    gain = float(text.split("<parameterid>level</parameterid>")[1].split("<value>")[1].split("</value>")[0])
    assert gain == pytest.approx(0.5, abs=1e-4)


def test_speed_backwards_is_a_time_remap_with_reverse(tmp_path):
    c = Clip(0, 48, source="a.mov", start=3.0, speed=-1.0)
    s = Sequence("S", tracks=(Track(clips=(c,)),), rate=R24)
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.xml")
    text = (tmp_path / "w.xml").read_text("utf-8")
    assert "<in>25</in><out>73</out>" in text and "<parameterid>reverse</parameterid><name>reverse</name><value>TRUE</value>" in text
    assert "<parameterid>speed</parameterid><name>speed</name><valuemin>-100000</valuemin><valuemax>100000</valuemax><value>100.0</value>" in text


def test_the_wipe_and_its_angle_are_written_and_read_back(tmp_path):
    a, b = Clip(0, 20, source="a.mov"), Clip(20, 20, source="b.mov")
    s = Sequence("S", tracks=(Track(clips=(a, b), joins=(Join(a.id, b.id, 4, 6, "wipe", 90.0),)),), rate=R24)
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.xml")
    text = (tmp_path / "w.xml").read_text("utf-8")
    assert "<start>16</start><end>26</end>" in text and "<name>Wipe</name>" in text and "<parameterid>angle</parameterid><name>Angle</name><value>90.0</value>" in text
    q = exchange.read(tmp_path / "w.xml")[0].sequence.tracks[0]
    assert q.joins[0].kind == "wipe" and q.joins[0].angle == 90.0 and (q.joins[0].before, q.joins[0].after) == (4, 6)


# ---- hostile files

def edl_with(*lines: str, head: str = "TITLE: X\nFCM: NON-DROP FRAME\n* TIMELINE RATE: 24/1\n\n") -> str:
    return head + "\n".join(lines) + "\n"


OK_EVENT = "001  A  V  C  00:00:00:00 00:00:02:00 01:00:00:00 01:00:02:00"
OK2_EVENT = "002  A  V  C  00:00:00:00 00:00:02:00 01:00:02:00 01:00:04:00"

HOSTILE_EDL = {
    "garbage line": edl_with(OK_EVENT, "this is not an edl line"),
    "frames past the rate": edl_with("001  A  V  C  00:00:00:00 00:00:02:30 01:00:00:00 01:00:02:30"),
    "a drop frame time that does not exist": edl_with("001  A  V  C  00:01:00;00 00:01:01;00 01:00:00;00 01:00:01;00", head="FCM: DROP FRAME\n* TIMELINE RATE: 30000/1001\n"),
    "no frames": edl_with("001  A  V  C  00:00:00:00 00:00:00:00 01:00:00:00 01:00:00:00"),
    "overlap": edl_with(OK_EVENT, "002  A  V  C  00:00:00:00 00:00:02:00 01:00:01:00 01:00:03:00"),
    "out of order": edl_with(OK2_EVENT, OK_EVENT),
    "a dissolve with no length": edl_with(OK_EVENT, "002  A  V  D  00:00:00:00 00:00:02:00 01:00:02:00 01:00:04:00"),
    "a dissolve longer than its clip": edl_with(OK_EVENT, "002  A  V  C  00:00:00:00 00:00:00:00 01:00:02:00 01:00:02:00",
                                                "002  B  V  D  500 00:00:00:00 00:00:02:00 01:00:02:00 01:00:04:00"),
    "a speed line first": edl_with("M2   A  050.0  00:00:00:00", OK_EVENT),
    "a speed line that is not a speed": edl_with(OK_EVENT, "M2   A  fast  00:00:00:00"),
    "a speed line with no number": edl_with(OK_EVENT, "M2   A"),
    "a time past what a project can hold": edl_with("001  A  V  C  00:00:00:00 99:59:59:23 00:00:00:00 99:59:59:23"),
    "a NUL in the text": edl_with(OK_EVENT) + "\x00",
    "a line far too long": edl_with(OK_EVENT, "* " + "x" * 2_000_000),
    "an event number far too long": edl_with("9" * 400 + "  A  V  C  00:00:00:00 00:00:02:00 01:00:00:00 01:00:02:00"),
    "a marker that is not a time": edl_with(OK_EVENT, "* LOC: soon RED hi"),
    "a rate that is zero": edl_with(OK_EVENT, head="* TIMELINE RATE: 0/1\n"),
    "a rate that is not a number": edl_with(OK_EVENT, head="* TIMELINE RATE: fast\n"),
    "a rate that is huge": edl_with(OK_EVENT, head="* TIMELINE RATE: 99999999/1\n"),
    "a rate with a zero denominator": edl_with(OK_EVENT, head="* TIMELINE RATE: 24/0\n"),
    "a file with only a title": "TITLE: nothing here\n",
    "an empty file": "",
    "a wipe with a bad angle": edl_with(OK_EVENT, "002  A  V  C  00:00:00:00 00:00:00:00 01:00:02:00 01:00:02:00",
                                        "002  B  V  W001 010 00:00:00:00 00:00:02:00 01:00:02:00 01:00:04:00", "* WIPE ANGLE: nan"),
    "a source file with a control character": edl_with(OK_EVENT, "* SOURCE FILE: C:\\a\x01b.mov"),
}

OTIO_OK = {"OTIO_SCHEMA": "Timeline.1", "name": "t", "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [
    {"OTIO_SCHEMA": "Track.1", "kind": "Video", "children": [otio_clip("A", otio_range(0, 24, 24), "file:///a.mov")]}]}}


def otio_changed(fn) -> str:
    doc = json.loads(json.dumps(OTIO_OK))
    fn(doc)
    return json.dumps(doc)


def otio_clip_of(doc: dict) -> dict:
    return doc["tracks"]["children"][0]["children"][0]


def otio_set(key: str, value) -> str:
    def go(doc):
        otio_clip_of(doc)["source_range"][key] = value
    return otio_changed(go)


HOSTILE_OTIO = {
    "not json": "{not json",
    "json that is not an object": "[1, 2, 3]",
    "an empty file": "",
    "a wrong schema": json.dumps({"OTIO_SCHEMA": "Clip.2"}),
    "no tracks": json.dumps({"OTIO_SCHEMA": "Timeline.1", "name": "t"}),
    "a rate of zero": otio_set("duration", otio_time(24, 0)),
    "a negative rate": otio_set("duration", otio_time(24, -24)),
    "a duration of zero": otio_set("duration", otio_time(0, 24)),
    "a negative duration": otio_set("duration", otio_time(-5, 24)),
    "a huge duration": otio_set("duration", otio_time(1e300, 24)),
    "a duration that is a string": otio_set("duration", otio_time("24", 24)),
    "a duration that is a bool": otio_set("duration", otio_time(True, 24)),
    "a start that is NaN": json.dumps(OTIO_OK).replace('"value": 0', '"value": NaN', 1),
    "a start that is infinite": json.dumps(OTIO_OK).replace('"value": 0', '"value": Infinity', 1),
    "a huge start": otio_set("start_time", otio_time(1e300, 24)),
    "a negative start": otio_set("start_time", otio_time(-100, 24)),
    "no source range": otio_changed(lambda d: otio_clip_of(d).pop("source_range")),
    "a source range that is a number": otio_changed(lambda d: otio_clip_of(d).update(source_range=5)),
    "children that are not a list": otio_changed(lambda d: d["tracks"]["children"][0].update(children={"a": 1})),
    "a track that is a string": otio_changed(lambda d: d["tracks"].update(children=["x"])),
    "a reference that is a list": otio_changed(lambda d: otio_clip_of(d).update(media_references=[1])),
    "a url that is a number": otio_changed(lambda d: otio_clip_of(d)["media_references"]["DEFAULT_MEDIA"].update(target_url=5)),
    "a url with a NUL": otio_changed(lambda d: otio_clip_of(d)["media_references"]["DEFAULT_MEDIA"].update(target_url="file:///a%00b.mov")),
    "a time scalar of zero": otio_changed(lambda d: otio_clip_of(d).update(effects=[{"OTIO_SCHEMA": "LinearTimeWarp.1", "time_scalar": 0}])),
    "a time scalar that is huge": otio_changed(lambda d: otio_clip_of(d).update(effects=[{"OTIO_SCHEMA": "LinearTimeWarp.1", "time_scalar": 1e300}])),
    "a time scalar that is a string": otio_changed(lambda d: otio_clip_of(d).update(effects=[{"OTIO_SCHEMA": "LinearTimeWarp.1", "time_scalar": "2"}])),
    "a name that is a list": otio_changed(lambda d: otio_clip_of(d).update(name=[1])),
    "a transition at the start": otio_changed(lambda d: d["tracks"]["children"][0]["children"].insert(0, {"OTIO_SCHEMA": "Transition.1", "in_offset": otio_time(6, 24), "out_offset": otio_time(6, 24)})),
    "a transition longer than the clip": otio_changed(lambda d: d["tracks"]["children"][0]["children"].extend([
        {"OTIO_SCHEMA": "Transition.1", "in_offset": otio_time(600, 24), "out_offset": otio_time(6, 24)}, otio_clip("B", otio_range(0, 24, 24), "file:///b.mov")])),
    "a marker that is not an object": otio_changed(lambda d: d["tracks"].update(markers=[5])),
    "nesting a thousand deep": json.dumps(OTIO_OK)[:-2] + ', "metadata": ' + '{"a": ' * 1000 + "1" + "}" * 1000 + "}}",
}


def xml_wrap(track: str = "", seq_extra: str = "", head: str = "", root: str = "xmeml", version: str = "4") -> str:
    return (f'<?xml version="1.0"?>\n{head}<{root} version="{version}"><sequence id="s1"><name>t</name><rate><timebase>24</timebase></rate>{seq_extra}'
            f"<media><video><track>{track}</track></video></media></sequence></{root}>")


def xml_item(start="0", end="48", tin="0", out="48", extra="", cid="c1", name="a", path="file:///C:/a.mov") -> str:
    return (f'<clipitem id="{cid}"><name>{name}</name><start>{start}</start><end>{end}</end><in>{tin}</in><out>{out}</out>'
            f'<file id="f1"><pathurl>{path}</pathurl></file>{extra}</clipitem>')


def xml_param(pid: str, value: str, keys: str = "") -> str:
    effect = {"scale": "Basic Motion", "rotation": "Basic Motion", "center": "Basic Motion", "opacity": "Opacity", "level": "Audio Levels", "speed": "Time Remap"}[pid]
    return (f"<filter><effect><name>{effect}</name><parameter><parameterid>{pid}</parameterid><name>x</name>"
            f"{('<value>' + value + '</value>') if value else ''}{keys}</parameter></effect></filter>")


def xml_key(when: str, value: str) -> str:
    return f"<keyframe><when>{when}</when><value>{value}</value></keyframe>"


def xml_transition(start: str, end: str, alignment: str = "center") -> str:
    return f"<transitionitem><start>{start}</start><end>{end}</end><alignment>{alignment}</alignment><effect><name>Cross Dissolve</name></effect></transitionitem>"


BOMB = '<!DOCTYPE xmeml [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>\n'

HOSTILE_XML = {
    "an entity bomb": xml_wrap(head=BOMB, seq_extra="<comment>&c;</comment>"),
    "an external entity": xml_wrap(head='<!DOCTYPE xmeml [<!ENTITY x SYSTEM "file:///C:/Windows/win.ini">]>\n', seq_extra="<comment>&x;</comment>"),
    "an internal subset with no entity": xml_wrap(head="<!DOCTYPE xmeml [<!ELEMENT xmeml ANY>]>\n"),
    "a parameter entity": xml_wrap(head='<!DOCTYPE xmeml [<!ENTITY % p SYSTEM "http://127.0.0.1/x.dtd"> %p;]>\n'),
    "an entity declared and used": '<!DOCTYPE xmeml [ <!ENTITY e "x"> ]>' + xml_wrap(seq_extra="<comment>&e;</comment>"),
    "elements a thousand deep": "<xmeml version='4'>" + "<a>" * 1000 + "</a>" * 1000 + "</xmeml>",
    "not xml": "this is not xml",
    "an empty file": "",
    "a truncated file": xml_wrap(track=xml_item())[:-30],
    "a wrong root": xml_wrap(root="other"),
    "no sequence": '<xmeml version="4"></xmeml>',
    "a version that is not one": xml_wrap(version="x"),
    "a newer version": xml_wrap(version="99"),
    "a timebase of zero": xml_wrap().replace("<timebase>24", "<timebase>0"),
    "a timebase that is huge": xml_wrap().replace("<timebase>24", "<timebase>99999999"),
    "a timebase that is text": xml_wrap().replace("<timebase>24", "<timebase>fast"),
    "a clip with no start": xml_wrap(xml_item().replace("<start>0</start>", "")),
    "a clip with no file": xml_wrap('<clipitem id="c1"><name>a</name><start>0</start><end>48</end><in>0</in></clipitem>'),
    "a start that is text": xml_wrap(xml_item(start="soon")),
    "a start that is NaN": xml_wrap(xml_item(start="nan")),
    "a start that is infinite": xml_wrap(xml_item(start="inf")),
    "a length of zero": xml_wrap(xml_item(start="10", end="10")),
    "a negative length": xml_wrap(xml_item(start="10", end="5")),
    "a start before the beginning": xml_wrap(xml_item(start="-50", end="48")),
    "a huge end": xml_wrap(xml_item(end="99999999999999")),
    "a huge in point": xml_wrap(xml_item(tin="99999999999999", out="99999999999999")),
    "overlapping clips": xml_wrap(xml_item(cid="c1") + xml_item(start="20", end="60", cid="c2")),
    "clips out of order": xml_wrap(xml_item(start="48", end="96", cid="c2") + xml_item(cid="c1")),
    "a transition that ends before it starts": xml_wrap(xml_item(end="-1") + xml_transition("40", "30") + xml_item(start="-1", end="96")),
    "a transition with no neighbour": xml_wrap(xml_transition("0", "10") + xml_transition("10", "20")),
    "a transition longer than its clips": xml_wrap(xml_item(end="-1") + xml_transition("0", "400") + xml_item(start="-1", end="96")),
    "a transition with no times": xml_wrap(xml_item(end="-1") + "<transitionitem><alignment>center</alignment></transitionitem>" + xml_item(start="-1", end="96")),
    "a NaN keyframe value": xml_wrap(xml_item(extra=xml_param("opacity", "", xml_key("0", "nan") + xml_key("10", "5")))),
    "a keyframe time that is huge": xml_wrap(xml_item(extra=xml_param("opacity", "", xml_key("0", "5") + xml_key("99999999999999", "5")))),
    "a keyframe time that is text": xml_wrap(xml_item(extra=xml_param("opacity", "", xml_key("later", "5") + xml_key("10", "5")))),
    "keyframes with the same time": xml_wrap(xml_item(extra=xml_param("opacity", "", xml_key("5", "1") + xml_key("5", "2")))),
    "a scale that is text": xml_wrap(xml_item(extra=xml_param("scale", "big"))),
    "a scale that is a trillion": xml_wrap(xml_item(extra=xml_param("scale", "1e12"))),
    "a centre that is text": xml_wrap(xml_item(extra="<filter><effect><name>Basic Motion</name><parameter><parameterid>center</parameterid><value><horiz>a</horiz><vert>b</vert></value></parameter></effect></filter>")),
    "a speed of zero": xml_wrap(xml_item(extra=xml_param("speed", "0"))),
    "a speed that is huge": xml_wrap(xml_item(extra=xml_param("speed", "1e300"))),
    "a pathurl with a NUL": xml_wrap(xml_item(path="file:///C:/a%00b.mov")),
    "a pathurl that is far too long": xml_wrap(xml_item(path="file:///" + "a" * 10_000)),
    "a sequence that contains itself": xml_wrap('<clipitem id="c1"><name>a</name><start>0</start><end>48</end><in>0</in><out>48</out><sequence id="s1"/></clipitem>'),
    "two sequences that contain each other": ('<xmeml version="4"><sequence id="s1"><name>a</name><rate><timebase>24</timebase></rate><media><video><track>'
                                              '<clipitem id="c1"><name>x</name><start>0</start><end>10</end><in>0</in><out>10</out><sequence id="s2"><name>b</name><rate><timebase>24</timebase></rate><media><video><track>'
                                              '<clipitem id="c2"><name>y</name><start>0</start><end>10</end><in>0</in><out>10</out><sequence id="s1"/></clipitem></track></video></media></sequence></clipitem></track></video></media></sequence></xmeml>'),
    "a nested sequence that is only a reference to nothing": xml_wrap('<clipitem id="c1"><name>a</name><start>0</start><end>48</end><in>0</in><out>48</out><sequence id="nowhere"/></clipitem>'),
    "a file that is only a reference to nothing": xml_wrap('<clipitem id="c1"><name>a</name><start>0</start><end>48</end><in>0</in><out>48</out><file id="nowhere"/></clipitem>'),
    "sequences nested more than sixteen deep": None,  # built below
    "a marker with a time that is text": xml_wrap(seq_extra="<marker><name>m</name><in>later</in></marker>"),
}


def nested_xml(depth: int) -> str:
    inner = '<clipitem id="d"><name>d</name><start>0</start><end>10</end><in>0</in><out>10</out><file id="f"><pathurl>file:///d.mov</pathurl></file></clipitem>'
    for i in range(depth):
        inner = (f'<clipitem id="n{i}"><name>n</name><start>0</start><end>10</end><in>0</in><out>10</out><sequence id="q{i}"><name>q{i}</name><rate><timebase>24</timebase></rate>'
                 f"<media><video><track>{inner}</track></video></media></sequence></clipitem>")
    return f'<xmeml version="4"><sequence id="top"><name>t</name><rate><timebase>24</timebase></rate><media><video><track>{inner}</track></video></media></sequence></xmeml>'


HOSTILE_XML["sequences nested more than sixteen deep"] = nested_xml(40)

EVERY = [(".edl", n, t) for n, t in HOSTILE_EDL.items()] + [(".otio", n, t) for n, t in HOSTILE_OTIO.items()] + [(".xml", n, t) for n, t in HOSTILE_XML.items()]
# Odd but harmless files are read as far as they make sense (and said so in the notes); the rest are refused.
LENIENT = {
    ".edl": {"out of order", "a dissolve with no length", "a time past what a project can hold", "an event number far too long", "a marker that is not a time",
             "a rate that is zero", "a rate that is not a number", "a rate that is huge", "a rate with a zero denominator", "a file with only a title",
             "an empty file", "a wipe with a bad angle"},
    ".otio": {"a negative start", "a reference that is a list", "a url that is a number", "a time scalar of zero", "a name that is a list",
              "a transition at the start", "a transition longer than the clip", "nesting a thousand deep"},
    ".xml": {"a clip with no file", "clips out of order", "a transition with no neighbour", "a nested sequence that is only a reference to nothing",
             "a file that is only a reference to nothing",
             "keyframes with the same time", "a scale that is a trillion", "a speed of zero"},
}
HOSTILE = [(e, n, t) for e, n, t in EVERY if n not in LENIENT[e]]
ODD = [(e, n, t) for e, n, t in EVERY if n in LENIENT[e]]


def test_there_are_at_least_forty_kinds_of_hostile_file():
    assert len(HOSTILE) >= 60


@pytest.mark.parametrize(("ext", "name", "text"), HOSTILE, ids=[f"{e[1:]}-{n}" for e, n, _ in HOSTILE])
def test_a_hostile_file_is_refused_with_a_sentence_and_never_a_crash(tmp_path, ext, name, text):
    f = put(tmp_path, "h" + ext, text)
    t0 = time.perf_counter()
    with pytest.raises(ValueError) as e:
        exchange.read(f)
    assert time.perf_counter() - t0 < 10
    msg = str(e.value)
    assert 8 < len(msg) < 400 and "\n" not in msg and "Traceback" not in msg


@pytest.mark.parametrize(("ext", "name", "text"), ODD, ids=[f"{e[1:]}-{n}" for e, n, _ in ODD])
def test_an_odd_but_harmless_file_is_read_as_far_as_it_makes_sense_and_can_be_saved(tmp_path, ext, name, text):
    f = put(tmp_path, "h" + ext, text)
    if name == "nesting a thousand deep" and sys.version_info < (3, 12):  # Python 3.11 reads JSON less deep: a sentence then
        with pytest.raises(ValueError, match="nested too deeply"):
            exchange.read(f)
        return
    p, _ = exchange.read(f)
    for sq in p.sequences:
        for _, c in sq.clips():
            assert c.length > 0 and isinstance(c.speed, float | tuple) and (isinstance(c.speed, tuple) or abs(c.speed) >= 0.01)
    files.save(p, tmp_path / "p.lpvideo")
    assert files.load(tmp_path / "p.lpvideo").sequences


def test_an_entity_bomb_is_refused_before_anything_is_expanded(tmp_path):
    tracemalloc.start()
    lines = ['<!ENTITY l0 "' + "x" * 1000 + '">'] + [f'<!ENTITY l{i} "' + f"&l{i - 1};" * 10 + '">' for i in range(1, 9)]
    text = "<?xml version='1.0'?><!DOCTYPE xmeml [" + "".join(lines) + "]><xmeml version='4'><sequence><name>&l8;</name></sequence></xmeml>"
    with pytest.raises(ValueError):
        exchange.read(put(tmp_path, "b.xml", text))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 50_000_000


def test_a_file_with_millions_of_elements_stops_at_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange_xml, "MAX_ELEMENTS", 50)
    with pytest.raises(ValueError, match="too big|too many|too large"):
        exchange.read(put(tmp_path, "m.xml", xml_wrap("".join(xml_item(start=str(i * 2), end=str(i * 2 + 2), cid=f"c{i}") for i in range(30)))))


def test_text_longer_than_the_limit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange_xml, "MAX_TEXT", 100)
    with pytest.raises(ValueError):
        exchange.read(put(tmp_path, "t.xml", xml_wrap(seq_extra="<comment>" + "x" * 500 + "</comment>")))


def test_elements_nested_past_the_limit_are_refused_without_recursing(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange_xml, "MAX_NODE_DEPTH", 20)
    with pytest.raises(ValueError):
        exchange.read(put(tmp_path, "d.xml", "<xmeml version='4'>" + "<a>" * 30 + "</a>" * 30 + "</xmeml>"))


def test_an_edl_with_more_lines_than_the_limit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange_edl, "MAX_LINES", 10)
    with pytest.raises(ValueError, match="too many lines"):
        exchange.read(put(tmp_path, "l.edl", edl_with(*["* NOTE: x"] * 20)))


def test_more_clips_than_a_project_can_hold_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "MAX_CLIPS", 5)
    lines = [f"{i + 1:03d}  A  V  C  00:00:00:00 00:00:01:00 01:00:{i:02d}:00 01:00:{i + 1:02d}:00" for i in range(10)]
    with pytest.raises(ValueError, match="too many|more than"):
        exchange.read(put(tmp_path, "c.edl", edl_with(*lines)))
    items = [otio_clip(f"c{i}", otio_range(0, 24, 24), None) for i in range(10)]
    doc = {"OTIO_SCHEMA": "Timeline.1", "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [{"OTIO_SCHEMA": "Track.1", "kind": "Video", "children": items}]}}
    with pytest.raises(ValueError, match="too many|more than"):
        exchange.read(put(tmp_path, "c.otio", json.dumps(doc)))
    with pytest.raises(ValueError, match="too many|more than"):
        exchange.read(put(tmp_path, "c.xml", xml_wrap("".join(xml_item(start=str(i * 2), end=str(i * 2 + 2), cid=f"c{i}") for i in range(10)))))


def test_more_tracks_than_a_project_can_hold_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "MAX_TRACKS", 3)
    track = {"OTIO_SCHEMA": "Track.1", "kind": "Video", "children": [otio_clip("a", otio_range(0, 24, 24), None)]}
    doc = {"OTIO_SCHEMA": "Timeline.1", "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [track] * 8}}
    with pytest.raises(ValueError, match="too many|more than"):
        exchange.read(put(tmp_path, "t.otio", json.dumps(doc)))


def test_a_file_bigger_than_the_limit_is_refused_unread(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange, "MAX_BYTES", 100)
    with pytest.raises(ValueError, match="too big"):
        exchange.read(put(tmp_path, "b.edl", edl_with(OK_EVENT)))


def test_a_file_that_is_not_text_is_refused_or_read_as_text_but_never_crashes(tmp_path):
    for ext in (".edl", ".otio", ".xml"):
        for raw in (bytes(range(256)) * 10, b"\xff\xfe\x00\x00", b"\xef\xbb\xbf", b"\x80" * 100):
            try:
                exchange.read(put(tmp_path, "x" + ext, raw))
            except ValueError:
                pass


def test_a_cut_list_that_cannot_be_opened_is_a_clear_error(tmp_path):
    with pytest.raises((ValueError, OSError)):
        exchange.read(tmp_path / "missing.edl")


def test_an_unknown_extension_and_final_cut_pro_x_are_said_plainly(tmp_path):
    with pytest.raises(ValueError, match=r"\.edl, \.otio or \.xml"):
        exchange.read(put(tmp_path, "a.txt", "x"))
    p, s = sample_project()
    with pytest.raises(ValueError, match=r"\.edl, \.otio or \.xml"):
        exchange.write(p, s.id, tmp_path / "a.mp4")
    with pytest.raises(ValueError, match="fcpxml"):
        exchange.read(put(tmp_path, "a.fcpxml", "<fcpxml/>"))
    with pytest.raises(ValueError, match="fcpxml"):
        exchange.read(put(tmp_path, "b.xml", '<?xml version="1.0"?><fcpxml version="1.9"><resources/></fcpxml>'))
    with pytest.raises(ValueError, match="fcpxml"):
        exchange.write(p, s.id, tmp_path / "c.fcpxml")
    assert not (tmp_path / "c.fcpxml").exists() and not (tmp_path / "a.mp4").exists()


def test_writing_a_sequence_that_is_not_there_is_a_clear_error(tmp_path):
    p, _ = sample_project()
    with pytest.raises(ValueError, match="no such sequence"):
        exchange.write(p, 123456789, tmp_path / "w.edl")
    assert list(tmp_path.iterdir()) == []


def test_extensions_are_matched_in_any_case(tmp_path):
    p, s = sample_project()
    for ext in (".EDL", ".Otio", ".XML"):
        exchange.write(p, s.id, tmp_path / ("w" + ext))
        assert len(exchange.read(tmp_path / ("w" + ext))[0].sequence.tracks[0].clips) == 2


# ---- what is read can always be saved, and nothing is left half done

def test_a_project_read_from_each_format_can_be_saved_and_loaded_again(tmp_path):
    for ext, text in ((".edl", EDL_24), (".edl", EDL_SPEED), (".xml", XML_HAND), (".otio", json.dumps(OTIO_OK))):
        p, _ = exchange.read(put(tmp_path, "r" + ext, text))
        files.save(p, tmp_path / "p.lpvideo")
        q = files.load(tmp_path / "p.lpvideo")
        assert [s.name for s in q.sequences] == [s.name for s in p.sequences]
        assert [[len(t.clips) for t in s.tracks] for s in q.sequences] == [[len(t.clips) for t in s.tracks] for s in p.sequences]


@pytest.mark.parametrize("seed", range(40))
def test_a_random_project_written_and_read_can_be_saved(tmp_path, seed):
    ext = (".edl", ".otio", ".xml")[seed % 3]
    p, s = rand_project(random.Random(9000 + seed), ext[1:])
    exchange.write(p, s.id, tmp_path / ("w" + ext))
    q, _ = exchange.read(tmp_path / ("w" + ext))
    files.save(q, tmp_path / "p.lpvideo")
    assert files.load(tmp_path / "p.lpvideo").sequence.rate == q.sequence.rate


def test_ids_of_a_read_project_do_not_clash_with_new_clips(tmp_path):
    p, _ = exchange.read(put(tmp_path, "r.edl", EDL_24))
    ids = {c.id for s in p.sequences for _, c in s.clips()} | {s.id for s in p.sequences}
    assert len(ids) == sum(len(t.clips) for t in p.sequence.tracks) + 1
    assert Clip(0, 1).id not in ids


class Planted(Exception):
    pass


@pytest.mark.parametrize("ext", [".edl", ".otio", ".xml"])
def test_a_failed_write_leaves_the_old_file_and_no_temp_file(tmp_path, monkeypatch, ext):
    p, s = sample_project()
    target = tmp_path / ("w" + ext)
    target.write_bytes(b"old contents")
    real_replace, real_fsync = os.replace, os.fsync

    def failing(step: str):
        def fail(*a, **k):
            raise Planted(step)
        return fail
    for step in ("replace", "fsync"):
        monkeypatch.setattr(os, step, failing(step))
        with pytest.raises(Planted):
            exchange.write(p, s.id, target)
        assert target.read_bytes() == b"old contents" and [f.name for f in tmp_path.iterdir()] == [target.name]
        monkeypatch.setattr(os, "replace", real_replace)
        monkeypatch.setattr(os, "fsync", real_fsync)


def test_a_failed_write_of_a_new_file_leaves_nothing(tmp_path, monkeypatch):
    p, s = sample_project()
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(Planted()))
    with pytest.raises(Planted):
        exchange.write(p, s.id, tmp_path / "w.edl")
    assert list(tmp_path.iterdir()) == []


def test_nothing_is_written_when_the_sequence_cannot_be_turned_into_text(tmp_path, monkeypatch):
    p, s = sample_project()
    target = tmp_path / "w.edl"
    target.write_bytes(b"old")
    monkeypatch.setattr(exchange_edl, "write", lambda *a, **k: (_ for _ in ()).throw(Planted()))
    with pytest.raises(Planted):
        exchange.write(p, s.id, target)
    assert target.read_bytes() == b"old" and [f.name for f in tmp_path.iterdir()] == ["w.edl"]


def test_values_outside_the_range_of_a_setting_are_held_to_its_ends(tmp_path):
    big = exchange.read(put(tmp_path, "a.xml", HOSTILE_XML["a scale that is a trillion"]))[0].sequence.tracks[0].clips[0]
    assert dict(big.settings)["scale"] == seq.SETTINGS["scale"].high
    frozen = exchange.read(put(tmp_path, "b.xml", HOSTILE_XML["a speed of zero"]))[0].sequence.tracks[0].clips[0]
    assert frozen.speed == 0.01
    same = exchange.read(put(tmp_path, "c.xml", HOSTILE_XML["keyframes with the same time"]))[0].sequence.tracks[0].clips[0]
    assert len(dict(same.settings)["opacity"]) == 1


# ---- what could not be carried over is said

def rich_project() -> tuple[Project, Sequence]:
    a = Clip(0, 48, source="C:\\m\\a.mov", settings=(("exposure", 0.5), ("scale", 80.0), ("opacity", 50.0)), blend="multiply", group=4)
    b = Clip(48, 48, source="C:\\m\\b.mov", look="warm", mask="m1", group=4)
    title = Clip(96, 24, kind=seq.TITLE, source="Hello")
    inner = Sequence("Inner", tracks=(Track(clips=(Clip(0, 24, source="C:\\m\\c.mov"),)),), rate=R24)
    nest = Clip(120, 24, kind=seq.SEQUENCE, source=str(inner.id))
    top = Sequence("Top", tracks=(Track(clips=(a, b, title, nest), joins=(Join(a.id, b.id, 6, 6, "circle"),), level=-3.0),
                                  Track(seq.SOUND, hidden=True, clips=(Clip(0, 48, source="C:\\m\\a.mov"),))),
                   markers=(Marker(500, "late"),), rate=R24, width=1280, height=720)
    return Project((inner, top), top.id), top


def notes_for(tmp_path: Path, ext: str) -> list[str]:
    p, s = rich_project()
    return exchange.write(p, s.id, tmp_path / ("w" + ext))


def test_an_edl_says_what_it_cannot_hold(tmp_path):
    got = notes_for(tmp_path, ".edl")
    for want in ("Picture size and sound rate are not part of an EDL.", "Tracks that are hidden or muted were left out.",
                 "Nested sequences are not part of an EDL.", "Links between picture and sound are not part of an EDL.",
                 'The transition "circle" is written as a dissolve.', "Markers that are not over a clip were left out.",
                 "Blend modes are not part of an EDL.", "Colour looks and curves are not part of an EDL.", "Masks are not part of an EDL.",
                 "Titles, colour clips and adjustment layers are not part of an EDL.", "Track levels, pans and solo are not part of an EDL."):
        assert want in got, want
    assert len(got) == len(set(got))


def test_an_otio_file_says_what_it_cannot_hold(tmp_path):
    got = notes_for(tmp_path, ".otio")
    for want in ("Nested sequences are not part of an OpenTimelineIO file.", 'The transition "circle" is written as a dissolve.',
                 "Blend modes are not part of an OpenTimelineIO file.", "Masks are not part of an OpenTimelineIO file.",
                 "Titles, colour clips and adjustment layers are not part of an OpenTimelineIO file."):
        assert want in got, want
    assert not any("Links" in n for n in got)


def test_xml_says_what_it_cannot_hold_and_keeps_what_it_can(tmp_path):
    got = notes_for(tmp_path, ".xml")
    assert 'The transition "circle" is written as a dissolve.' in got
    assert any("Blend modes" in n for n in got) and any("Masks" in n for n in got) and any("Colour" in n or "exposure" in n.lower() for n in got)
    assert not any("Links" in n or "Nested" in n for n in got)


def test_a_plain_project_has_nothing_to_say(tmp_path):
    p, s = sample_project()
    assert exchange.write(p, s.id, tmp_path / "w.edl") == ["A transition that is centred on a cut is written as starting at its first frame."]
    for ext in (".otio", ".xml"):
        assert exchange.write(p, s.id, tmp_path / ("w" + ext)) == []
    a, b = Clip(0, 48, source="a.mov"), Clip(48, 48, source="b.mov")
    plain = Sequence("P", tracks=(Track(clips=(a, b)),), rate=R24)
    for ext in (".edl", ".otio", ".xml"):
        assert exchange.write(Project((plain,), plain.id), plain.id, tmp_path / ("w" + ext)) == []


def test_a_speed_that_changes_is_written_as_one_speed_and_said(tmp_path):
    keyed = Clip(0, 48, source="a.mov", speed=(Key(0, 1.0), Key(24, 2.0)))
    s = Sequence("S", tracks=(Track(clips=(keyed,)),), rate=R24)
    for ext in (".edl", ".otio", ".xml"):
        got = exchange.write(Project((s,), s.id), s.id, tmp_path / ("w" + ext))
        assert "A speed that changes over time is written as one speed." in got, ext
        q = exchange.read(tmp_path / ("w" + ext))[0].sequence.tracks[0].clips[0]
        assert isinstance(q.speed, float) and 1.0 <= q.speed <= 2.0, ext


def test_a_clip_before_the_start_of_its_file_is_left_out_and_said(tmp_path):
    odd = Clip(0, 24, source="a.mov", start=-1.0)
    s = Sequence("S", tracks=(Track(clips=(odd, Clip(24, 24, source="b.mov"))),), rate=R24)
    got = exchange.write(Project((s,), s.id), s.id, tmp_path / "w.edl")
    assert "A clip that starts before the start of its file, or has no length left, was left out." in got


def test_a_rate_that_timecode_cannot_show_is_rounded_and_said(tmp_path):
    s = Sequence("S", tracks=(Track(clips=(Clip(0, 10, source="a.mov"),)),), rate=Fraction(2398, 100))
    got = exchange.write(Project((s,), s.id), s.id, tmp_path / "w.edl")
    assert "The frame rate was rounded to whole frames for timecode." in got


# ---- the probe

def probe_of(table: dict[str, tuple[float, int, int]], log: list[str] | None = None):
    def probe(path: str) -> tuple[float, int, int]:
        if log is not None:
            log.append(path)
        return table[path]
    return probe


def media_edl(tmp_path: Path) -> tuple[Path, str]:
    media = tmp_path / "a.mov"
    media.write_bytes(b"x")
    text = edl_with(f"001  A  V  C  00:00:10:00 00:00:12:00 01:00:00:00 01:00:02:00\n* SOURCE FILE: {media}")
    return put(tmp_path, "p.edl", text), str(media)


def test_the_probe_gives_the_length_of_each_file_that_exists(tmp_path):
    f, media = media_edl(tmp_path)
    asked: list[str] = []
    p, _ = exchange.read(f, probe_of({media: (20.0, 3840, 2160)}, asked))
    c = p.sequence.tracks[0].clips[0]
    # the file is 20 s = 480 frames at 24; the clip shows 48 frames from 10 s (frame 240), so 240 frames of content are there from its first picture
    assert asked == [media] and c.total == 240 and (p.sequence.width, p.sequence.height) == (3840, 2160)


def test_without_a_probe_nothing_is_asked_and_the_length_stays_unknown(tmp_path):
    f, _ = media_edl(tmp_path)
    c = exchange.read(f)[0].sequence.tracks[0].clips[0]
    assert c.total == 0 and (exchange.read(f)[0].sequence.width, exchange.read(f)[0].sequence.height) == (1920, 1080)


def test_a_file_that_does_not_exist_is_not_probed(tmp_path):
    f = put(tmp_path, "p.edl", edl_with(f"001  A  V  C  00:00:10:00 00:00:12:00 01:00:00:00 01:00:02:00\n* SOURCE FILE: {tmp_path / 'gone.mov'}"))
    asked: list[str] = []
    exchange.read(f, probe_of({}, asked))
    assert asked == []


def test_a_probe_that_fails_or_lies_changes_nothing_and_never_crashes(tmp_path):
    f, _ = media_edl(tmp_path)
    base = exchange.read(f)[0].sequence
    for bad in (lambda p: 1 / 0, lambda p: (float("nan"), 1, 1), lambda p: (-5.0, 0, 0), lambda p: ("x", 1, 1), lambda p: None, lambda p: (0.0, -1, -1),
                lambda p: (1e300, 10**9, 10**9), lambda p: (float("inf"), 1, 1), lambda p: (5.0, 0, 0)):
        try:
            q = exchange.read(f, bad)[0].sequence
        except ValueError:
            continue
        files.save(Project((q,), q.id), tmp_path / "q.lpvideo")
        assert q.tracks[0].clips[0].length == base.tracks[0].clips[0].length


def test_a_probe_that_raises_a_system_error_is_swallowed(tmp_path):
    f, _ = media_edl(tmp_path)

    def boom(path: str):
        raise OSError("no")
    assert exchange.read(f, boom)[0].sequence.tracks[0].clips[0].total == 0


def test_a_picture_size_in_the_file_is_not_replaced_by_the_probe(tmp_path):
    media = tmp_path / "a.mov"
    media.write_bytes(b"x")
    doc = {"OTIO_SCHEMA": "Timeline.1", "metadata": {"latheport": {"width": 640, "height": 360}}, "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [
        {"OTIO_SCHEMA": "Track.1", "kind": "Video", "children": [otio_clip("A", otio_range(0, 24, 24), media.as_uri())]}]}}
    p, _ = exchange.read(put(tmp_path, "p.otio", json.dumps(doc)), probe_of({str(media): (10.0, 3840, 2160)}))
    assert (p.sequence.width, p.sequence.height) == (640, 360)


def test_at_most_a_set_number_of_files_are_probed(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange, "PROBED", 3)
    media = []
    for i in range(8):
        m = tmp_path / f"m{i}.mov"
        m.write_bytes(b"x")
        media.append(m)
    lines = [f"{i + 1:03d}  R{i}  V  C  00:00:00:00 00:00:01:00 01:00:{i:02d}:00 01:00:{i + 1:02d}:00\n* SOURCE FILE: {m}" for i, m in enumerate(media)]
    asked: list[str] = []
    exchange.read(put(tmp_path, "p.edl", edl_with(*lines)), probe_of({str(m): (5.0, 100, 100) for m in media}, asked))
    assert len(asked) == 3


def test_a_file_used_many_times_is_probed_once(tmp_path):
    _, media = media_edl(tmp_path)
    text = edl_with(f"001  A  V  C  00:00:10:00 00:00:11:00 01:00:00:00 01:00:01:00\n* SOURCE FILE: {media}",
                    f"002  A  V  C  00:00:12:00 00:00:13:00 01:00:01:00 01:00:02:00\n* SOURCE FILE: {media}")
    asked: list[str] = []
    exchange.read(put(tmp_path, "q.edl", text), probe_of({media: (20.0, 100, 100)}, asked))
    assert asked == [media]


def test_a_backwards_clip_gets_the_frames_before_it_as_its_length(tmp_path):
    media = tmp_path / "a.mov"
    media.write_bytes(b"x")
    s = Sequence("S", tracks=(Track(clips=(Clip(0, 24, source=str(media), start=5.0, speed=-1.0),)),), rate=R24)
    exchange.write(Project((s,), s.id), s.id, tmp_path / "w.otio")
    c = exchange.read(tmp_path / "w.otio", probe_of({str(media): (20.0, 100, 100)}))[0].sequence.tracks[0].clips[0]
    assert c.speed == -1.0 and c.total == 121  # backwards from 5 s (frame 120) there are 120 frames before it, and the first picture itself


# ---- the OpenTimelineIO library, when it is installed

def test_the_opentimelineio_library_reads_what_we_write(tmp_path):
    otio = pytest.importorskip("opentimelineio")
    p, s = sample_project()
    exchange.write(p, s.id, tmp_path / "w.otio")
    tl = otio.adapters.read_from_file(str(tmp_path / "w.otio"))
    clips = list(tl.find_clips())
    assert [c.name for c in clips] == ["A", "B"] and clips[0].source_range.duration.value == 48
    assert tl.duration().value == 96 and len(list(tl.tracks[0].find_children(descended_from_type=otio.schema.Transition))) == 1


def test_we_read_what_the_opentimelineio_library_writes(tmp_path):
    otio = pytest.importorskip("opentimelineio")
    tl = otio.schema.Timeline(name="Lib")
    tr = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    tl.tracks.append(tr)
    for i, name in enumerate(("one", "two")):
        c = otio.schema.Clip(name=name, media_reference=otio.schema.ExternalReference(target_url=f"file:///C:/m/{name}.mov"),
                             source_range=otio.opentime.TimeRange(otio.opentime.RationalTime(24 * (i + 1), 24), otio.opentime.RationalTime(48, 24)))
        tr.append(c)
    otio.adapters.write_to_file(tl, str(tmp_path / "lib.otio"))
    q = exchange.read(tmp_path / "lib.otio")[0].sequence
    assert [(c.at, c.length, c.name, c.start) for c in q.tracks[0].clips] == [(0, 48, "one", 1.0), (48, 48, "two", 2.0)]


# ---- one mistake at a time, in the readers

def reads(tmp_path: Path, ext: str, text: str | bytes) -> Project:
    return exchange.read(put(tmp_path, "r" + ext, text))[0]


def refused(tmp_path: Path, ext: str, text: str | bytes) -> str:
    with pytest.raises(ValueError) as e:
        exchange.read(put(tmp_path, "r" + ext, text))
    return str(e.value)


def test_a_time_with_sixty_seconds_is_not_a_time():
    with pytest.raises(ValueError, match="not a time"):
        tc_to_frames("00:00:60:00", R24)
    with pytest.raises(ValueError, match="not a time"):
        tc_to_frames("00:60:00:00", R24)
    assert tc_to_frames("00:59:59:23", R24) == 86399


def test_overlapping_events_are_named_as_overlapping(tmp_path):
    text = edl_with(OK_EVENT, "002  A  V  C  00:00:00:00 00:00:02:00 01:00:01:00 01:00:03:00")
    assert "overlap" in refused(tmp_path, ".edl", text)
    text = edl_with("001  A  V  C  00:00:00:00 00:00:02:00 01:00:00:00 01:00:02:00", "002  A  V  C  00:00:00:00 00:00:02:00 01:00:01:23 01:00:03:23")
    assert "overlap" in refused(tmp_path, ".edl", text)


def test_a_probe_that_gives_a_shorter_length_than_the_clip_leaves_the_length_unknown(tmp_path):
    f, media = media_edl(tmp_path)
    c = exchange.read(f, probe_of({media: (11.0, 100, 100)}))[0].sequence.tracks[0].clips[0]
    assert c.total == 0  # the clip shows 48 frames from 10 s, and the file ends 1 s (24 frames) after that


def test_a_clip_that_already_knows_its_length_keeps_it_and_a_size_in_the_file_stays(tmp_path):
    media = tmp_path / "a.mov"
    media.write_bytes(b"x")
    doc = {"OTIO_SCHEMA": "Timeline.1", "metadata": {"latheport": {"width": 1920, "height": 1080}}, "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [
        {"OTIO_SCHEMA": "Track.1", "kind": "Video", "children": [
            {**otio_clip("A", otio_range(0, 24, 24), media.as_uri()), "media_references": {"DEFAULT_MEDIA": {
                "OTIO_SCHEMA": "ExternalReference.1", "target_url": media.as_uri(), "available_range": otio_range(0, 100, 24)}}}]}]}}
    p, _ = exchange.read(put(tmp_path, "p.otio", json.dumps(doc)), probe_of({str(media): (1000.0, 3840, 2160)}))
    assert p.sequence.tracks[0].clips[0].total == 100 and (p.sequence.width, p.sequence.height) == (1920, 1080)


def otio_doc(*items: dict) -> str:
    return json.dumps({"OTIO_SCHEMA": "Timeline.1", "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [{"OTIO_SCHEMA": "Track.1", "kind": "Video", "children": list(items)}]}})


def test_otio_gaps_clips_and_times_are_checked_one_by_one(tmp_path):
    assert "gap" in refused(tmp_path, ".otio", otio_doc({"OTIO_SCHEMA": "Gap.1", "source_range": otio_range(0, -4, 24)}, otio_clip("A", otio_range(0, 24, 24), None)))
    assert "no length" in refused(tmp_path, ".otio", otio_doc(otio_clip("A", otio_range(0, 0, 24), None)))
    assert "longest" in refused(tmp_path, ".otio", otio_doc(otio_clip("A", otio_range(0, 10 ** 9, 24), None)))


def test_an_otio_transition_longer_than_its_clips_is_made_shorter_and_said(tmp_path):
    tr = {"OTIO_SCHEMA": "Transition.1", "transition_type": "SMPTE_Dissolve", "in_offset": otio_time(500, 24), "out_offset": otio_time(400, 24)}
    p, notes = exchange.read(put(tmp_path, "t.otio", otio_doc(otio_clip("A", otio_range(0, 24, 24), None), tr, otio_clip("B", otio_range(0, 12, 24), None))))
    (j,) = p.sequence.tracks[0].joins
    assert (j.before, j.after) == (24, 12) and "A transition longer than its clip was made shorter." in notes


def test_otio_group_numbers_are_new_ones_that_clips_share(tmp_path):
    def with_group(g: int, name: str) -> dict:
        return otio_clip(name, otio_range(0, 24, 24), None, metadata={"latheport": {"group": g}})
    p, _ = exchange.read(put(tmp_path, "g.otio", otio_doc(with_group(1000, "a"), with_group(1000, "b"), with_group(7, "c"))))
    a, b, c = p.sequence.tracks[0].clips
    assert a.group == b.group != c.group and 1000 not in (a.group, c.group) and 7 not in (a.group, c.group) and min(a.group, c.group) > 0


def xml_cut(*parts: str) -> str:
    return xml_wrap("".join(parts))


def test_xml_transitions_clips_and_keys_are_checked_one_by_one(tmp_path):
    assert "transition" in refused(tmp_path, ".xml", xml_cut(xml_item(end="-1"), xml_transition("40", "40"), xml_item(start="-1", end="96")))
    assert "overlap" in refused(tmp_path, ".xml", xml_cut(xml_item(cid="c1"), xml_item(start="47", end="96", cid="c2")))
    assert "start" in refused(tmp_path, ".xml", xml_cut(xml_item(start="-5", end="48")))


def test_xml_keys_before_the_start_are_folded_into_a_key_at_zero(tmp_path):
    keys = xml_key("-10", "0") + xml_key("10", "100")
    c = reads(tmp_path, ".xml", xml_cut(xml_item(extra=xml_param("opacity", "", keys)))).sequence.tracks[0].clips[0]
    (name, v), = c.settings
    assert name == "opacity" and v[0].at == 0 and v[0].value == pytest.approx(50.0) and v[-1] == Key(10, 100.0, seq.LINEAR)


def test_xml_two_keys_on_one_frame_keep_the_first(tmp_path):
    keys = xml_key("5", "10") + xml_key("5", "20") + xml_key("9", "30")
    c = reads(tmp_path, ".xml", xml_cut(xml_item(extra=xml_param("opacity", "", keys)))).sequence.tracks[0].clips[0]
    assert [(k.at, k.value) for k in dict(c.settings)["opacity"]] == [(5, 10.0), (9, 30.0)]


def test_xml_an_in_and_out_that_differ_from_the_length_are_a_speed(tmp_path):
    c = reads(tmp_path, ".xml", xml_cut(xml_item(start="0", end="48", tin="0", out="96"))).sequence.tracks[0].clips[0]
    assert c.speed == 2.0
    c = reads(tmp_path, ".xml", xml_cut(xml_item(start="0", end="48", tin="0", out="24"))).sequence.tracks[0].clips[0]
    assert c.speed == 0.5
    c = reads(tmp_path, ".xml", xml_cut(xml_item(start="0", end="48", tin="0", out="48"))).sequence.tracks[0].clips[0]
    assert c.speed == 1.0


def test_xml_a_transition_with_a_gap_beside_it_makes_no_join(tmp_path):
    p, notes = exchange.read(put(tmp_path, "g.xml", xml_cut(xml_item(start="0", end="40", out="40"), xml_transition("40", "50", "start"),
                                                         xml_item(start="60", end="100", tin="0", out="40", cid="c2"))))
    assert p.sequence.tracks[0].joins == () and any("transition" in n for n in notes)


def test_the_default_limits_are_the_documented_ones():
    assert (exchange_xml.MAX_ELEMENTS, exchange_xml.MAX_NODE_DEPTH, exchange_xml.MAX_TEXT, exchange_xml.MAX_NESTING) == (2_000_000, 400, 1_000_000, 16)
    assert (exchange_edl.MAX_LINES, exchange.MAX_BYTES, exchange.PROBED) == (1_000_000, 64 << 20, 200)
