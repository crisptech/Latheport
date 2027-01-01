"""The video project file (latheport/video/files.py): every field round-trips exactly, only what differs from the default is
written, media paths move with the project, a file that is wrong in any way is refused with a short sentence, and writing
never leaves a half-written file."""

import copy
import itertools
import json
import os
import random
import shutil
import time
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from latheport.video import files
from latheport.video import sequence as seq
from latheport.video.sequence import Clip, Join, Key, Marker, Project, Sequence, Track

RATES = [Fraction(24), Fraction(25), Fraction(30), Fraction(24000, 1001), Fraction(30000, 1001), Fraction(60000, 1001), Fraction(50)]
HOWS = [seq.LINEAR, seq.HOLD, "ease", "ease-in", "ease-out"]
NAMES = ["", "Shot 1", "Écran \u2603", 'a "quote" and \\ slash', "tab\there", "line\nbreak", "<tag> & more", "日本語"]


def rand_value(rng: random.Random, lo: float, hi: float, last: int = 200, speed: bool = False) -> seq.Value:
    def one() -> float:
        if speed:
            return round(rng.choice([-1, 1]) * rng.uniform(0.01, 100), 3)
        return round(rng.uniform(lo, hi), 3)
    if rng.random() < 0.6:
        return one()
    frames = sorted(rng.sample(range(last), rng.randint(1, 4)))
    how = lambda: rng.choice(HOWS) if rng.random() < 0.7 else tuple(round(rng.uniform(0, 1), 2) for _ in range(4))
    return tuple(Key(f, one(), how()) for f in frames)


def rand_project(rng: random.Random, media: Path, other: Path) -> Project:
    pool = [str(media / f"clip {i}.mp4") for i in range(4)] + [str(other / "b.mp4"), "Z:\\Films\\far.mp4", "\\\\srv\\share\\net.mov",
                                                                "rel/dir/c.mp4", "plain.mov", "/mnt/posix.mp4"]
    sequences: list[Sequence] = []
    for _ in range(rng.randint(0, 3)):
        tracks = []
        for _ in range(rng.randint(0, 4)):
            pos, clips = 0, []
            for _ in range(rng.randint(0, 6)):
                pos += rng.choice([0, 0, rng.randint(1, 30)])
                kind = rng.choice(seq.KINDS if sequences else [k for k in seq.KINDS if k != seq.SEQUENCE])
                length = rng.randint(1, 80)
                kw: dict = {"kind": kind}
                if kind in (seq.FILE, seq.STILL):
                    kw["source"] = rng.choice(pool)
                elif kind == seq.SEQUENCE:
                    kw["source"] = str(rng.choice(sequences).id)
                if kind == seq.TITLE:
                    kw["data"] = (("title", json.dumps([{"text": {"text": "Hi"}}])), ("size", 3), ("spread", (1.0, 2.5)))
                if kind == seq.COLOUR:
                    kw["data"] = (("colour", (0.1, 0.5, 1.0)),)
                if rng.random() < 0.5:
                    kw.update(skip=rng.randint(0, 50), start=round(rng.uniform(0, 100), 3), total=rng.choice([0, 500]),
                              name=rng.choice(NAMES), group=rng.choice([0, 0, 7, 99]), stream=rng.choice([0, 0, 1]), off=rng.random() < 0.3)
                if rng.random() < 0.4:
                    kw["speed"] = rand_value(rng, 0, 0, 100, speed=True)
                if rng.random() < 0.5:
                    names = rng.sample(sorted(seq.SETTINGS), rng.randint(1, 6))
                    kw["settings"] = tuple((n, rand_value(rng, seq.SETTINGS[n].low, seq.SETTINGS[n].high)) for n in names)
                if rng.random() < 0.3:
                    kw.update(blend=rng.choice(["multiply", "screen"]), look=rng.choice(pool), mask=rng.choice(["ellipse", "rectangle"]),
                              mask_turned=rng.random() < 0.5, key=(0.0, 1.0, 0.25),
                              curves=(("rgb", ((0.0, 0.0), (0.5, 0.25), (1.0, 1.0))), ("red", ((0.0, 0.1), (1.0, 0.9)))))
                clips.append(Clip(pos, length, **kw))
                pos += length
            joins = [Join(a.id, b.id, rng.randint(0, min(a.length, 20)), rng.randint(1, min(b.length, 20)), rng.choice(files.CHANGES[1:]),
                          round(rng.uniform(-180, 180), 1), round(rng.uniform(0, 1), 2))
                     for a, b in itertools.pairwise(clips) if a.end == b.at and rng.random() < 0.4]
            tracks.append(Track(rng.choice([seq.VIDEO, seq.SOUND]), rng.choice(NAMES), tuple(clips), tuple(joins), rng.random() < 0.2,
                                rng.random() < 0.2, rng.random() < 0.2, rng.choice([0.0, -6.5, 12.0]), rng.choice([0.0, 30.0, -100.0])))
        sequences.append(Sequence(rng.choice(NAMES), rng.choice([1920, 1280, 3840]), rng.choice([1080, 720, 2160]), rng.choice(RATES),
                                  tuple(tracks), tuple(Marker(rng.randint(0, 500), rng.choice(NAMES), rng.choice(["#E0A030", "#FF0000"]))
                                                       for _ in range(rng.randint(0, 3))), rng.choice([48000, 44100, 96000])))
    return Project(tuple(sequences), rng.choice([0, *(s.id for s in sequences)]), tuple(rng.sample(pool, rng.randint(0, 4))))


@pytest.fixture
def folders(tmp_path: Path):
    media, other = tmp_path / "proj" / "media", tmp_path / "elsewhere"
    media.mkdir(parents=True)
    other.mkdir()
    for i in (0, 1):
        (media / f"clip {i}.mp4").write_bytes(b"x")
    (other / "b.mp4").write_bytes(b"x")
    return tmp_path / "proj", media, other


# ---- round trips

def test_every_field_of_hundreds_of_random_projects_comes_back_equal(folders):
    proj, media, other = folders
    file = proj / "p.lpvideo"
    for seed in range(300):
        p = rand_project(random.Random(seed), media, other)
        files.save(p, file)
        assert files.load(file) == p, seed
    assert sorted(x.name for x in proj.iterdir()) == ["media", "p.lpvideo"]


def test_a_project_with_nothing_in_it_is_a_tiny_file(tmp_path):
    files.save(Project(), tmp_path / "e.lpvideo")
    assert json.loads((tmp_path / "e.lpvideo").read_text("utf-8")) == {"format": "latheport-video", "version": 1, "sequences": []}
    assert files.load(tmp_path / "e.lpvideo") == Project()


def test_only_what_differs_from_the_default_is_written(tmp_path):
    c = Clip(5, 20, source="a.mp4", id=11)
    t = Track(id=10, clips=(c,))
    s = Sequence(tracks=(t,), id=9)
    files.save(Project((s,), 9), tmp_path / "p.lpvideo")
    assert json.loads((tmp_path / "p.lpvideo").read_text("utf-8")) == {
        "format": "latheport-video", "version": 1, "active": 9,
        "sequences": [{"id": 9, "tracks": [{"id": 10, "clips": [{"id": 11, "at": 5, "length": 20, "source": "a.mp4"}]}]}]}


def test_a_hand_written_file_with_everything_in_it_reads_as_the_hand_built_project(tmp_path):
    text = """{"format": "latheport-video", "version": 1, "active": 20, "extra": [1, 2], "files": ["a.mp4"],
     "sequences": [{"id": 20, "name": "Cut", "width": 1280, "height": 720, "rate": "24000/1001", "sound_rate": 44100, "colour": "red",
       "tracks": [{"id": 21, "kind": "video", "name": "V1", "hidden": true, "level": -3.5, "pan": 10, "clips": [
          {"id": 22, "at": 0, "length": 48, "source": "a.mp4", "skip": 4, "start": 1.5, "total": 300, "name": "A", "group": 5,
           "speed": [[0, 1.0], [10, 2.0, "ease"], [20, -1.0, [0.1, 0.2, 0.3, 0.4]]], "settings": {"opacity": 50, "x": [[0, 1.5, "hold"], [9, -2.5]]},
           "blend": "multiply", "look": "x.cube", "curves": {"rgb": [[0, 0], [1, 1]]}, "key": [0, 1, 0], "mask": "ellipse", "mask_turned": true,
           "data": {"t": "hi", "c": [1, 2.5, [3]]}, "off": true, "stream": 2, "unknown": 3},
          {"id": 23, "at": 48, "length": 12, "kind": "colour", "data": {"colour": [0, 0, 0]}}],
        "joins": [{"left": 22, "right": 23, "before": 6, "after": 4, "kind": "wipe", "angle": 90, "soft": 0.5}]}],
       "markers": [{"at": 7, "text": "m", "colour": "#FFFFFF"}]}]}"""
    (tmp_path / "h.lpvideo").write_text(text, "utf-8")
    keys = (Key(0, 1.0), Key(10, 2.0, "ease"), Key(20, -1.0, (0.1, 0.2, 0.3, 0.4)))
    clip = Clip(0, 48, "file", "a.mp4", 4, 1.5, keys, 300, "A", 5, (("opacity", 50.0), ("x", (Key(0, 1.5, "hold"), Key(9, -2.5)))), "multiply",
                "x.cube", (("rgb", ((0.0, 0.0), (1.0, 1.0))),), (0.0, 1.0, 0.0), "ellipse", True, (("t", "hi"), ("c", (1, 2.5, (3,)))), True, 2, 22)
    track = Track(seq.VIDEO, "V1", (clip, Clip(48, 12, "colour", data=(("colour", (0, 0, 0)),), id=23)), (Join(22, 23, 6, 4, "wipe", 90.0, 0.5),),
                  True, False, False, -3.5, 10.0, 21)
    want = Project((Sequence("Cut", 1280, 720, Fraction(24000, 1001), (track,), (Marker(7, "m", "#FFFFFF"),), 44100, 20),), 20, ("a.mp4",))
    got = files.load(tmp_path / "h.lpvideo")
    assert got == want
    assert got.sequences[0].rate == Fraction(24000, 1001) and isinstance(got.sequences[0].rate, Fraction)


def test_a_rate_is_written_as_a_fraction_string(tmp_path):
    files.save(Project((Sequence(rate=Fraction(24000, 1001), id=3), Sequence(rate=Fraction(25), id=4)), 3), tmp_path / "r.lpvideo")
    got = json.loads((tmp_path / "r.lpvideo").read_text("utf-8"))["sequences"]
    assert [s.get("rate") for s in got] == ["24000/1001", "25"]


def test_ids_are_not_given_out_again_after_loading(tmp_path):
    p = Project((Sequence(tracks=(Track(clips=(Clip(0, 5, id=500_000),), id=700_000, ),), id=300_000, ),), 300_000)
    files.save(p, tmp_path / "i.lpvideo")
    files.load(tmp_path / "i.lpvideo")
    assert seq.new_id() > 700_000
    q = replace(p, sequences=(replace(p.sequences[0], tracks=(Track(clips=(Clip(0, 5, group=900_000, id=1),), id=2),)),))
    files.save(q, tmp_path / "i.lpvideo")
    files.load(tmp_path / "i.lpvideo")
    assert seq.new_id() > 900_000


def test_a_failed_load_does_not_move_the_ids(tmp_path):
    (tmp_path / "bad.lpvideo").write_text(json.dumps({"format": "latheport-video", "version": 1, "sequences": [{"id": 5_000_000, "width": 0}]}), "utf-8")
    with pytest.raises(ValueError):
        files.load(tmp_path / "bad.lpvideo")
    assert seq.new_id() < 5_000_000


def test_text_keeps_its_characters_and_the_file_is_utf8_and_readable(tmp_path):
    p = Project((Sequence("Écran \u2603 日本", id=2),), 2)
    files.save(p, tmp_path / "u.lpvideo")
    raw = (tmp_path / "u.lpvideo").read_bytes()
    assert "Écran \u2603 日本".encode() in raw and raw.count(b"\n") > 3
    assert files.load(tmp_path / "u.lpvideo") == p


# ---- paths

def paths_in(p: Project) -> list[str]:
    return [c.source for s in p.sequences for _, c in s.clips()]


def test_media_is_written_relative_with_forward_slashes_and_the_full_path_beside(folders):
    proj, media, other = folders
    c1, c2 = Clip(0, 5, source=str(media / "clip 0.mp4")), Clip(5, 5, source=str(other / "b.mp4"))
    p = Project((Sequence(tracks=(Track(clips=(c1, c2)),)),), files=(str(media / "clip 0.mp4"),))
    files.save(p, proj / "p.lpvideo")
    data = json.loads((proj / "p.lpvideo").read_text("utf-8"))
    clips = data["sequences"][0]["tracks"][0]["clips"]
    assert clips[0]["source"] == "media/clip 0.mp4" and clips[1]["source"] == "../elsewhere/b.mp4"
    assert data["files"] == ["media/clip 0.mp4"]
    assert data["absolute"] == {"media/clip 0.mp4": str(media / "clip 0.mp4"), "../elsewhere/b.mp4": str(other / "b.mp4")}


def test_a_media_path_on_another_drive_is_kept_whole(folders):
    proj, _, _ = folders
    far = "Z:\\Films\\a.mp4" if os.name == "nt" else "/nonexistent-drive/a.mp4"
    files.save(Project((Sequence(tracks=(Track(clips=(Clip(0, 5, source="rel/a.mp4"), Clip(5, 5, source=far))),)),)), proj / "p.lpvideo")
    data = json.loads((proj / "p.lpvideo").read_text("utf-8"))
    assert [c["source"] for c in data["sequences"][0]["tracks"][0]["clips"]] == ["rel/a.mp4", far]
    assert "absolute" not in data or "rel/a.mp4" not in data["absolute"]


def test_a_project_folder_can_be_moved_and_finds_its_media_by_the_relative_path(folders, tmp_path):
    proj, media, _ = folders
    files_in = [str(media / "clip 0.mp4"), str(media / "clip 1.mp4"), str(media / "clip 3.mp4")]  # the third is missing
    p = Project((Sequence(tracks=(Track(clips=tuple(Clip(i * 5, 5, source=f) for i, f in enumerate(files_in))),)),), files=tuple(files_in))
    files.save(p, proj / "p.lpvideo")
    moved = tmp_path / "moved"
    shutil.copytree(proj, moved)
    shutil.rmtree(proj)
    got = files.load(moved / "p.lpvideo")
    assert paths_in(got)[:2] == [str(moved / "media" / "clip 0.mp4"), str(moved / "media" / "clip 1.mp4")]
    assert paths_in(got)[2] == files_in[2]  # missing in both places: the full path it had
    assert got.files[0] == str(moved / "media" / "clip 0.mp4") and got.files[2] == files_in[2]


def test_the_relative_path_is_taken_only_if_that_file_exists_else_the_full_one(folders, tmp_path):
    proj, _, _ = folders
    full = tmp_path / "keep" / "a.mp4"
    full.parent.mkdir()
    full.write_bytes(b"x")
    src = str(full)
    files.save(Project((Sequence(tracks=(Track(clips=(Clip(0, 5, source=src),)),)),)), proj / "p.lpvideo")
    data = json.loads((proj / "p.lpvideo").read_text("utf-8"))
    rel = data["sequences"][0]["tracks"][0]["clips"][0]["source"]
    assert rel == "../keep/a.mp4"
    # moved one level deeper: the relative path no longer finds a file, the full path does
    deeper = proj / "deep"
    deeper.mkdir()
    (deeper / "p.lpvideo").write_text(json.dumps(data), "utf-8")
    assert paths_in(files.load(deeper / "p.lpvideo")) == [src]
    # the full path gone, the relative one finds a file beside the moved project
    other = tmp_path / "other"
    (other / "keep").mkdir(parents=True)
    (other / "keep" / "a.mp4").write_bytes(b"y")
    (other / "proj").mkdir()
    (other / "proj" / "p.lpvideo").write_text(json.dumps(data), "utf-8")
    full.unlink()
    assert paths_in(files.load(other / "proj" / "p.lpvideo")) == [str(other / "keep" / "a.mp4")]


def test_a_look_file_is_a_path_too_and_a_sequence_source_is_not(folders):
    proj, media, _ = folders
    lut = str(media / "clip 0.mp4")
    inner = Sequence(id=40)
    p = Project((inner, Sequence(tracks=(Track(clips=(Clip(0, 5, look=lut), Clip(5, 5, kind=seq.SEQUENCE, source="40"))),), id=41)), 41)
    files.save(p, proj / "p.lpvideo")
    data = json.loads((proj / "p.lpvideo").read_text("utf-8"))
    cs = data["sequences"][1]["tracks"][0]["clips"]
    assert cs[0]["look"] == "media/clip 0.mp4" and cs[1]["source"] == "40"
    assert files.load(proj / "p.lpvideo") == p


def test_two_different_paths_that_would_look_the_same_stay_apart(folders):
    proj, media, _ = folders
    a, b = Clip(0, 5, source=str(media / "clip 0.mp4")), Clip(5, 5, source="media/clip 0.mp4")  # b is a plain relative path already
    p = Project((Sequence(tracks=(Track(clips=(a, b)),)),))
    files.save(p, proj / "p.lpvideo")
    assert paths_in(files.load(proj / "p.lpvideo")) == [a.source, b.source]


# ---- hostile files

def base() -> dict:
    return {"format": "latheport-video", "version": 1, "active": 1, "sequences": [{
        "id": 1, "name": "S", "tracks": [{"id": 2, "clips": [{"id": 3, "at": 0, "length": 10, "source": "a.mp4"},
                                                              {"id": 4, "at": 10, "length": 10, "source": "b.mp4"}],
                                          "joins": [{"left": 3, "right": 4, "before": 2, "after": 2}]},
                                         {"id": 5, "kind": "sound", "clips": [{"id": 6, "at": 0, "length": 5}]}], "markers": [{"at": 1, "text": "m"}]}]}


def seq0(d: dict) -> dict:
    return d["sequences"][0]


def clip0(d: dict) -> dict:
    return seq0(d)["tracks"][0]["clips"][0]


def nested(n: int) -> dict:
    """A chain of n sequences, each with a clip of the next."""
    d = base()
    d["sequences"] = [{"id": i + 1, "tracks": [{"id": 1000 + i, "clips": [{"id": 2000 + i, "at": 0, "length": 5, "kind": "sequence", "source": str(i + 2)}]}]}
                      for i in range(n - 1)] + [{"id": n}]
    return d


def twist(d: dict, **kw) -> dict:
    d.update(kw)
    return d


HOSTILE = {
    "format missing": lambda d: d.pop("format"),
    "format other": lambda d: d.update(format="something-else"),
    "version text": lambda d: d.update(version="1"),
    "version zero": lambda d: d.update(version=0),
    "version true": lambda d: d.update(version=True),
    "version float": lambda d: d.update(version=1.5),
    "sequences a number": lambda d: d.update(sequences=3),
    "sequence a list": lambda d: d.update(sequences=[[]]),
    "tracks a dict": lambda d: seq0(d).update(tracks={"a": 1}),
    "track a string": lambda d: seq0(d).update(tracks=["x"]),
    "clip a number": lambda d: seq0(d)["tracks"][0].update(clips=[5]),
    "clip id text": lambda d: clip0(d).update(id="3"),
    "clip id missing": lambda d: clip0(d).pop("id"),
    "clip id negative": lambda d: clip0(d).update(id=-1),
    "clip id huge": lambda d: clip0(d).update(id=10 ** 30),
    "at negative": lambda d: clip0(d).update(at=-1),
    "at fraction": lambda d: clip0(d).update(at=1.5),
    "at true": lambda d: clip0(d).update(at=True),
    "at missing": lambda d: clip0(d).pop("at"),
    "length zero": lambda d: clip0(d).update(length=0),
    "length negative": lambda d: clip0(d).update(length=-5),
    "length huge": lambda d: clip0(d).update(length=10 ** 12),
    "skip negative": lambda d: clip0(d).update(skip=-1),
    "total text": lambda d: clip0(d).update(total="3"),
    "start infinite number": lambda d: clip0(d).update(start=1e300),
    "kind unknown": lambda d: clip0(d).update(kind="hologram"),
    "kind a list": lambda d: clip0(d).update(kind=["file"]),
    "setting unknown": lambda d: clip0(d).update(settings={"bogus": 1}),
    "setting too high": lambda d: clip0(d).update(settings={"opacity": 101}),
    "setting too low": lambda d: clip0(d).update(settings={"scale": -1}),
    "setting text": lambda d: clip0(d).update(settings={"opacity": "50"}),
    "setting true": lambda d: clip0(d).update(settings={"opacity": True}),
    "settings a list": lambda d: clip0(d).update(settings=[["opacity", 5]]),
    "keys empty": lambda d: clip0(d).update(settings={"x": []}),
    "keys out of order": lambda d: clip0(d).update(settings={"x": [[5, 1], [2, 3]]}),
    "keys on one frame": lambda d: clip0(d).update(settings={"x": [[5, 1], [5, 3]]}),
    "key value out of range": lambda d: clip0(d).update(settings={"opacity": [[0, 50], [5, 500]]}),
    "key one number": lambda d: clip0(d).update(settings={"x": [[5]]}),
    "key four numbers": lambda d: clip0(d).update(settings={"x": [[5, 1, "hold", 4]]}),
    "key frame far before": lambda d: clip0(d).update(settings={"x": [[-10**9, 1]]}),
    "key way unknown": lambda d: clip0(d).update(settings={"x": [[0, 1, "bounce"]]}),
    "key way three numbers": lambda d: clip0(d).update(settings={"x": [[0, 1, [0, 1, 2]]]}),
    "key way huge": lambda d: clip0(d).update(settings={"x": [[0, 1, [0, 0, 1e9, 1]]]}),
    "speed zero": lambda d: clip0(d).update(speed=0),
    "speed too fast": lambda d: clip0(d).update(speed=1000),
    "speed key far out": lambda d: clip0(d).update(speed=[[0, 1], [10 ** 9, 2]]),
    "speed key zero": lambda d: clip0(d).update(speed=[[0, 1], [10, 0]]),
    "curves point out of range": lambda d: clip0(d).update(curves={"rgb": [[0, 2]]}),
    "curves point of three": lambda d: clip0(d).update(curves={"rgb": [[0, 1, 2]]}),
    "curves a list": lambda d: clip0(d).update(curves=[["rgb", [[0, 0]]]]),
    "key colour of two": lambda d: clip0(d).update(key=[0, 1]),
    "mask unknown": lambda d: clip0(d).update(mask="star"),
    "mask_turned text": lambda d: clip0(d).update(mask_turned="yes"),
    "off number": lambda d: clip0(d).update(off=1),
    "data holds an object": lambda d: clip0(d).update(data={"a": {"b": 1}}),
    "data holds nothing": lambda d: clip0(d).update(data={"a": None}),
    "data too deep": lambda d: clip0(d).update(data={"a": [[[[[[1]]]]]]}),
    "name a number": lambda d: clip0(d).update(name=5),
    "name too long": lambda d: clip0(d).update(name="x" * 1001),
    "file with a control character": lambda d: clip0(d).update(source="a\nb.mp4"),
    "file with a NUL": lambda d: clip0(d).update(source="a\x00b.mp4"),
    "file too long": lambda d: clip0(d).update(source="a" * 5000),
    "file with a lone surrogate": lambda d: clip0(d).update(source="a\ud800b"),
    "sequence clip without a source": lambda d: clip0(d).update(kind="sequence", source=None) or clip0(d).pop("source"),
    "sequence clip with a word": lambda d: clip0(d).update(kind="sequence", source="abc"),
    "overlapping clips": lambda d: seq0(d)["tracks"][0]["clips"][1].update(at=5),
    "clips out of order": lambda d: seq0(d)["tracks"][0]["clips"].reverse(),
    "duplicate clip ids on a track": lambda d: seq0(d)["tracks"][0]["clips"][1].update(id=3),
    "duplicate clip ids on two tracks": lambda d: seq0(d)["tracks"][1]["clips"][0].update(id=4),
    "duplicate track ids": lambda d: seq0(d)["tracks"][1].update(id=2),
    "duplicate sequence ids": lambda d: d["sequences"].append({"id": 1}),
    "track kind unknown": lambda d: seq0(d)["tracks"][0].update(kind="subtitle"),
    "track level too loud": lambda d: seq0(d)["tracks"][0].update(level=100),
    "track pan out": lambda d: seq0(d)["tracks"][0].update(pan=-101),
    "track hidden text": lambda d: seq0(d)["tracks"][0].update(hidden="no"),
    "join to nothing": lambda d: seq0(d)["tracks"][0]["joins"][0].update(right=99),
    "join across tracks": lambda d: seq0(d)["tracks"][0]["joins"][0].update(right=6),
    "join to itself": lambda d: seq0(d)["tracks"][0]["joins"][0].update(right=3),
    "join without length": lambda d: seq0(d)["tracks"][0]["joins"][0].update(before=0, after=0),
    "join negative": lambda d: seq0(d)["tracks"][0]["joins"][0].update(before=-1),
    "join kind unknown": lambda d: seq0(d)["tracks"][0]["joins"][0].update(kind="explode"),
    "join angle text": lambda d: seq0(d)["tracks"][0]["joins"][0].update(angle="90"),
    "joins an object": lambda d: seq0(d)["tracks"][0].update(joins={"left": 3}),
    "rate zero": lambda d: seq0(d).update(rate="0"),
    "rate over one": lambda d: seq0(d).update(rate="1/0"),
    "rate words": lambda d: seq0(d).update(rate="fast"),
    "rate a number": lambda d: seq0(d).update(rate=24),
    "rate negative": lambda d: seq0(d).update(rate="-24"),
    "rate too fast": lambda d: seq0(d).update(rate="100000"),
    "rate with a huge number": lambda d: seq0(d).update(rate="9" * 40),
    "width zero": lambda d: seq0(d).update(width=0),
    "width huge": lambda d: seq0(d).update(width=10 ** 9),
    "height text": lambda d: seq0(d).update(height="1080"),
    "sound rate small": lambda d: seq0(d).update(sound_rate=5),
    "marker negative": lambda d: seq0(d).update(markers=[{"at": -1}]),
    "marker a number": lambda d: seq0(d).update(markers=[3]),
    "marker text a list": lambda d: seq0(d).update(markers=[{"at": 1, "text": ["a"]}]),
    "absolute a list": lambda d: d.update(absolute=["a"]),
    "absolute holds numbers": lambda d: d.update(absolute={"a.mp4": 5}),
    "files a number": lambda d: d.update(files=5),
    "files hold a number": lambda d: d.update(files=[5]),
    "active text": lambda d: d.update(active="1"),
    "active negative": lambda d: d.update(active=-1),
    "a sequence in itself": lambda d: seq0(d)["tracks"][0]["clips"][0].update(kind="sequence", source="1"),
    "two sequences in each other": lambda d: d.update(sequences=[
        {"id": 1, "tracks": [{"id": 2, "clips": [{"id": 3, "at": 0, "length": 5, "kind": "sequence", "source": "7"}]}]},
        {"id": 7, "tracks": [{"id": 8, "clips": [{"id": 9, "at": 0, "length": 5, "kind": "sequence", "source": "1"}]}]}]),
    "a ring of three sequences": lambda d: d.update(sequences=[
        {"id": i, "tracks": [{"id": 10 + i, "clips": [{"id": 20 + i, "at": 0, "length": 5, "kind": "sequence", "source": str(i % 3 + 1)}]}]}
        for i in (1, 2, 3)]),
    "sequences nested too deep": lambda d: d.update(nested(20)),
}


def test_there_are_enough_kinds_of_hostile_files():
    assert len(HOSTILE) >= 100


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_a_file_that_is_wrong_in_one_way_is_refused_with_a_short_sentence(tmp_path, name):
    d = base()
    HOSTILE[name](d)
    (tmp_path / "h.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError) as e:
        files.load(tmp_path / "h.lpvideo")
    assert 5 < len(str(e.value)) < 200 and str(e.value).endswith(".") and "\n" not in str(e.value)


def test_the_base_file_the_mistakes_are_made_in_loads_fine(tmp_path):
    (tmp_path / "ok.lpvideo").write_text(json.dumps(base()), "utf-8")
    p = files.load(tmp_path / "ok.lpvideo")
    assert len(p.sequence.tracks) == 2 and p.sequence.tracks[0].joins == (Join(3, 4, 2, 2),)
    (tmp_path / "ok.lpvideo").write_text(json.dumps(nested(17)), "utf-8")
    assert len(files.load(tmp_path / "ok.lpvideo").sequences) == 17  # 16 inside the first is the most


def test_a_newer_version_says_so(tmp_path):
    d = base()
    d["version"] = 2
    (tmp_path / "n.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError, match=r"^This project was made by a newer Latheport\.$"):
        files.load(tmp_path / "n.lpvideo")


def test_unknown_extra_keys_are_ignored_everywhere(tmp_path):
    d = base()
    d["future"] = {"a": 1}
    seq0(d)["future"] = 1
    seq0(d)["tracks"][0]["future"] = [1]
    clip0(d)["future"] = "x"
    seq0(d)["tracks"][0]["joins"][0]["future"] = 1
    seq0(d)["markers"][0]["future"] = 1
    (tmp_path / "x.lpvideo").write_text(json.dumps(d), "utf-8")
    assert files.load(tmp_path / "x.lpvideo").sequence.tracks[0].clips[0].source == "a.mp4"


RAW = {
    "empty": b"",
    "spaces": b"   ",
    "not json": b"hello",
    "binary": bytes(range(256)),
    "bad utf-8": b'{"format": "\xff\xfe"}',
    "truncated": b'{"format": "latheport-video", "version": 1, "sequences": [{"id": 1',
    "a list": b"[1, 2]",
    "a number": b"42",
    "null": b"null",
    "NaN": b'{"format": "latheport-video", "version": 1, "sequences": [{"id": 1, "tracks": [{"id": 2, "clips": [{"id": 3, "at": 0, "length": 5, '
           b'"settings": {"x": NaN}}]}]}]}',
    "Infinity": b'{"format": "latheport-video", "version": 1, "sequences": [{"id": 1, "tracks": [{"id": 2, "clips": [{"id": 3, "at": 0, "length": 5, '
                b'"start": Infinity}]}]}]}',
    "minus Infinity": b'{"format": "latheport-video", "version": 1, "sequences": [{"id": 1, "width": -Infinity}]}',
    "1e999": b'{"format": "latheport-video", "version": 1, "sequences": [{"id": 1, "tracks": [{"id": 2, "clips": [{"id": 3, "at": 0, "length": 5, '
             b'"start": 1e999}]}]}]}',
    "a number of 5000 digits": b'{"format": "latheport-video", "version": 1, "active": ' + b"9" * 5000 + b"}",
    "100000 brackets deep": b"[" * 100_000,
    "100000 objects deep": b'{"a":' * 100_000,
    "a 5000-digit exponent": b'{"format": "latheport-video", "version": 1, "active": 1e' + b"9" * 5000 + b"}",
}


@pytest.mark.parametrize("name", sorted(RAW))
def test_a_file_that_is_not_even_json_of_ours_is_refused(tmp_path, name):
    (tmp_path / "r.lpvideo").write_bytes(RAW[name])
    start = time.time()
    with pytest.raises(ValueError) as e:
        files.load(tmp_path / "r.lpvideo")
    assert len(str(e.value)) < 200 and time.time() - start < 10


def test_a_byte_order_mark_is_fine(tmp_path):
    (tmp_path / "b.lpvideo").write_bytes(b"\xef\xbb\xbf" + json.dumps(base()).encode())
    assert len(files.load(tmp_path / "b.lpvideo").sequences) == 1


def test_a_file_that_is_too_big_is_refused_without_reading_it(tmp_path, monkeypatch):
    (tmp_path / "big.lpvideo").write_bytes(b" " * 1000)
    monkeypatch.setattr(files, "MAX_BYTES", 999)
    with pytest.raises(ValueError, match="too big"):
        files.load(tmp_path / "big.lpvideo")


def test_a_missing_file_is_an_oserror_not_a_value_error(tmp_path):
    with pytest.raises(OSError):
        files.load(tmp_path / "nothing.lpvideo")


def test_the_limits_are_the_ones_asked_for():
    assert (files.MAX_CLIPS, files.MAX_TRACKS) == (200_000, 2_000)


def test_more_than_200000_clips_is_refused_and_200000_is_not(tmp_path):
    def text(n: int) -> str:
        clips = ",".join(f'{{"id":{i + 1},"at":{i * 2},"length":1}}' for i in range(n))
        return f'{{"format":"latheport-video","version":1,"sequences":[{{"id":{n + 5},"tracks":[{{"id":{n + 6},"clips":[{clips}]}}]}}]}}'
    (tmp_path / "c.lpvideo").write_text(text(200_001), "utf-8")
    start = time.time()
    with pytest.raises(ValueError, match="200000"):
        files.load(tmp_path / "c.lpvideo")
    (tmp_path / "c.lpvideo").write_text(text(200_000), "utf-8")
    assert sum(len(t.clips) for t in files.load(tmp_path / "c.lpvideo").sequence.tracks) == 200_000
    assert time.time() - start < 40


def test_clips_are_counted_over_all_sequences(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "MAX_CLIPS", 4)
    d = base()
    d["sequences"].append({"id": 50, "tracks": [{"id": 51, "clips": [{"id": 52, "at": 0, "length": 1}, {"id": 53, "at": 1, "length": 1}]}]})
    (tmp_path / "c.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError, match="at most 4 clips"):
        files.load(tmp_path / "c.lpvideo")


def test_more_than_2000_tracks_is_refused_and_2000_is_not(tmp_path):
    def text(n: int) -> str:
        tracks = ",".join(f'{{"id":{i + 1}}}' for i in range(n))
        return f'{{"format":"latheport-video","version":1,"sequences":[{{"id":{n + 5},"tracks":[{tracks}]}}]}}'
    (tmp_path / "t.lpvideo").write_text(text(2001), "utf-8")
    with pytest.raises(ValueError, match="2000"):
        files.load(tmp_path / "t.lpvideo")
    (tmp_path / "t.lpvideo").write_text(text(2000), "utf-8")
    assert len(files.load(tmp_path / "t.lpvideo").sequence.tracks) == 2000


@pytest.mark.parametrize(("name", "limit"), [("MAX_SEQUENCES", 2), ("MAX_MARKERS", 2), ("MAX_FILES", 2), ("MAX_KEYS", 2)])
def test_the_other_counts_are_limited_too(tmp_path, monkeypatch, name, limit):
    monkeypatch.setattr(files, name, limit)
    d = base()
    d["sequences"] = [{"id": 10 + i, "markers": [{"at": i}] * 3} for i in range(3)] if name != "MAX_SEQUENCES" else [{"id": 10 + i} for i in range(3)]
    if name == "MAX_FILES":
        d = base()
        d["files"] = ["a", "b", "c"]
    if name == "MAX_KEYS":
        d = base()
        clip0(d)["settings"] = {"x": [[0, 1], [1, 2], [2, 3]]}
    (tmp_path / "m.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError):
        files.load(tmp_path / "m.lpvideo")


def test_a_speed_that_changes_cannot_have_keys_far_out(tmp_path):
    d = base()
    clip0(d)["speed"] = [[0, 1], [files.MAX_SPEED_KEY, 2]]
    (tmp_path / "s.lpvideo").write_text(json.dumps(d), "utf-8")
    assert files.load(tmp_path / "s.lpvideo").sequence.tracks[0].clips[0].speed[1].at == files.MAX_SPEED_KEY
    clip0(d)["speed"] = [[0, 1], [files.MAX_SPEED_KEY + 1, 2]]
    (tmp_path / "s.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError):
        files.load(tmp_path / "s.lpvideo")


def test_limits_at_the_edge_are_allowed(tmp_path):
    d = base()
    clip0(d).update(at=0, length=files.MAX_FRAMES, id=3)
    seq0(d)["tracks"][0]["clips"] = [clip0(d)]
    seq0(d)["tracks"][0]["joins"] = []
    seq0(d)["width"], seq0(d)["height"], seq0(d)["sound_rate"] = 32768, 1, 768000
    seq0(d)["rate"] = "1000"
    clip0(d)["settings"] = {"opacity": 0, "scale": 2000, "x": [[0, -20000], [files.MAX_FRAMES, 20000]]}
    clip0(d)["speed"] = -100
    (tmp_path / "e.lpvideo").write_text(json.dumps(d), "utf-8")
    c = files.load(tmp_path / "e.lpvideo").sequence.tracks[0].clips[0]
    assert (c.length, c.speed, dict(c.settings)["scale"]) == (files.MAX_FRAMES, -100.0, 2000.0)
    seq0(d)["rate"] = "1"
    clip0(d)["speed"] = 0.01
    (tmp_path / "e.lpvideo").write_text(json.dumps(d), "utf-8")
    assert files.load(tmp_path / "e.lpvideo").sequence.rate == 1


def test_a_hostile_file_is_refused_quickly(tmp_path):
    """A speed key at the far end would make the editor sum millions of frames: it is refused, not loaded."""
    d = base()
    clip0(d)["speed"] = [[0, 1], [10 ** 9, 2]]
    (tmp_path / "q.lpvideo").write_text(json.dumps(d), "utf-8")
    start = time.time()
    with pytest.raises(ValueError):
        files.load(tmp_path / "q.lpvideo")
    assert time.time() - start < 2


def test_a_saved_project_that_could_not_be_opened_again_is_not_written(tmp_path):
    good = Project((Sequence(tracks=(Track(clips=(Clip(0, 5),)),)),))
    files.save(good, tmp_path / "p.lpvideo")
    before = (tmp_path / "p.lpvideo").read_bytes()
    bad = Project((Sequence(tracks=(Track(clips=(Clip(0, 10, id=1), Clip(5, 10, id=2))),)),))
    with pytest.raises(ValueError, match="overlap"):
        files.save(bad, tmp_path / "p.lpvideo")
    assert (tmp_path / "p.lpvideo").read_bytes() == before
    for broken in (Project((Sequence(rate=Fraction(0, 1)),)), Project((Sequence(width=0),)), Project((Sequence(tracks=(Track(clips=(Clip(0, 1, settings=(("x", 1e9),)),)),)),))):
        with pytest.raises(ValueError):
            files.save(broken, tmp_path / "p.lpvideo")
    assert (tmp_path / "p.lpvideo").read_bytes() == before


def test_numbers_that_are_not_numbers_cannot_be_saved(tmp_path):
    for bad in (float("nan"), float("inf")):
        p = Project((Sequence(tracks=(Track(clips=(Clip(0, 5, start=bad),)),)),))
        with pytest.raises(ValueError):
            files.save(p, tmp_path / "n.lpvideo")
    assert not (tmp_path / "n.lpvideo").exists() and list(tmp_path.iterdir()) == []


# ---- atomic writing

class Boom(OSError):
    pass


def parts(folder: Path) -> list[str]:
    return [p.name for p in folder.iterdir() if p.name.endswith(".part")]


def small() -> Project:
    return Project((Sequence(name="new", tracks=(Track(clips=(Clip(0, 5, source="n.mp4"),)),)),))


class Failing:
    """A file that fails at one step."""

    def __init__(self, real, where: str):
        self.real, self.where = real, where

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.real.close()

    def write(self, data):
        if self.where == "write":
            self.real.write(data[: len(data) // 2])
            raise Boom("write")
        return self.real.write(data)

    def flush(self):
        if self.where == "flush":
            raise Boom("flush")
        return self.real.flush()

    def fileno(self):
        return self.real.fileno()


@pytest.mark.parametrize("where", ["dumps", "open", "write", "flush", "fsync", "replace"])
def test_a_failure_at_any_step_leaves_the_old_file_and_no_part_file(tmp_path, monkeypatch, where):
    old = Project((Sequence(name="old", tracks=(Track(clips=(Clip(0, 5, source="o.mp4"),)),)),))
    target = tmp_path / "p.lpvideo"
    files.save(old, target)
    before = target.read_bytes()
    real_open = open

    def fail(*a, **k):
        raise Boom(where)

    if where == "dumps":
        monkeypatch.setattr(files.json, "dumps", fail)
    elif where == "open":
        monkeypatch.setattr(files, "open", fail, raising=False)
    elif where in ("write", "flush"):
        monkeypatch.setattr(files, "open", lambda *a, **k: Failing(real_open(*a, **k), where), raising=False)
    elif where == "fsync":
        def fsync(fd):
            assert len(parts(tmp_path)) == 1, "the new file is written beside the old one before it is put in place"
            raise Boom("fsync")
        monkeypatch.setattr(files.os, "fsync", fsync)
    else:
        def replace_(a, b):
            assert Path(a).parent == tmp_path and Path(a).read_bytes() != before
            raise Boom("replace")
        monkeypatch.setattr(files.os, "replace", replace_)
    with pytest.raises((Boom, ValueError)):
        files.save(small(), target)
    monkeypatch.undo()
    assert target.read_bytes() == before
    assert parts(tmp_path) == []
    assert files.load(target) == old


@pytest.mark.parametrize("where", ["open", "write", "flush", "fsync", "replace"])
def test_a_failure_when_there_was_no_old_file_leaves_nothing(tmp_path, monkeypatch, where):
    real_open = open

    def fail(*a, **k):
        raise Boom(where)
    if where == "open":
        monkeypatch.setattr(files, "open", fail, raising=False)
    elif where in ("write", "flush"):
        monkeypatch.setattr(files, "open", lambda *a, **k: Failing(real_open(*a, **k), where), raising=False)
    elif where == "fsync":
        monkeypatch.setattr(files.os, "fsync", fail)
    else:
        monkeypatch.setattr(files.os, "replace", fail)
    with pytest.raises(Boom):
        files.save(small(), tmp_path / "new.lpvideo")
    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


def test_saving_over_a_file_replaces_it_whole_and_leaves_no_part_file(tmp_path):
    target = tmp_path / "p.lpvideo"
    files.save(Project((Sequence(name="x" * 900),)), target)
    new = small()
    files.save(new, target)
    assert files.load(target) == new and parts(tmp_path) == [] and len(list(tmp_path.iterdir())) == 1


def test_a_failure_does_not_leave_the_part_file_even_if_removing_it_is_the_last_step(tmp_path, monkeypatch):
    seen = []
    real = os.replace

    def replace_(a, b):
        seen.append(Path(a).name)
        real(a, b)
    monkeypatch.setattr(files.os, "replace", replace_)
    files.save(small(), tmp_path / "p.lpvideo")
    assert seen and seen[0].startswith("p.lpvideo.") and seen[0].endswith(".part")


def test_the_file_is_flushed_to_disk_before_it_is_put_in_place(tmp_path, monkeypatch):
    order = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(files.os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(files.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    files.save(small(), tmp_path / "p.lpvideo")
    assert order == ["fsync", "replace"]


def test_a_project_with_clips_that_are_the_same_object_twice_is_one_clip_each(tmp_path):
    c = Clip(0, 5, id=77)
    t = Track(clips=(c,), id=78)
    p = Project((Sequence(tracks=(t,), id=79), Sequence(tracks=(t,), id=80)), 79)  # a duplicated sequence shares its clips' numbers
    files.save(p, tmp_path / "d.lpvideo")
    assert files.load(tmp_path / "d.lpvideo") == p


def test_a_copy_of_the_base_is_untouched_by_the_mutations():
    d = base()
    assert copy.deepcopy(d) == base()
    twist(d, version=3)
    assert base()["version"] == 1


def test_tracks_and_markers_are_counted_over_all_sequences(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "MAX_TRACKS", 5)
    d = {"format": "latheport-video", "version": 1, "sequences": [{"id": i, "tracks": [{"id": 10 * i + k} for k in range(3)]} for i in (1, 2)]}
    (tmp_path / "t.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError, match="at most 5 tracks"):
        files.load(tmp_path / "t.lpvideo")
    monkeypatch.setattr(files, "MAX_TRACKS", 6)
    assert len(files.load(tmp_path / "t.lpvideo").sequences) == 2
    monkeypatch.setattr(files, "MAX_MARKERS", 3)
    d = {"format": "latheport-video", "version": 1, "sequences": [{"id": i, "markers": [{"at": 1}, {"at": 2}]} for i in (1, 2)]}
    (tmp_path / "m.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError, match="at most 3 markers"):
        files.load(tmp_path / "m.lpvideo")


# ---- one mistake at a time: each wrong file gives its own sentence

def message_of(d: dict, tmp_path) -> str:
    (tmp_path / "m.lpvideo").write_text(json.dumps(d), "utf-8")
    with pytest.raises(ValueError) as e:
        files.load(tmp_path / "m.lpvideo")
    return str(e.value)


def test_each_kind_of_wrong_file_says_what_is_wrong(tmp_path):
    d = base()
    clip0(d)["length"] = True
    assert "whole number" in message_of(d, tmp_path)
    d = base()
    d["sequences"][0]["tracks"][0]["clips"][1]["at"] = 9  # one frame inside the first clip
    assert "overlap" in message_of(d, tmp_path)
    d = base()
    d["sequences"][0]["tracks"][0]["clips"][1]["id"] = 3
    assert "same number" in message_of(d, tmp_path)
    d = base()
    d["sequences"][0]["tracks"][0]["clips"][0].update(kind="sequence", source="1")
    assert "inside itself" in message_of(d, tmp_path)


def test_a_number_that_is_not_one_is_refused_in_text_and_by_the_checker(tmp_path):
    raw = json.dumps(base()).replace('"length": 10', '"length": NaN', 1)
    (tmp_path / "n.lpvideo").write_text(raw, "utf-8")
    with pytest.raises(ValueError, match="not a Latheport"):
        files.load(tmp_path / "n.lpvideo")
    p = Project((Sequence(tracks=(Track(clips=(Clip(0, 5, settings=(("scale", float("nan")),)),)),)),))
    with pytest.raises(ValueError):
        files.save(p, tmp_path / "s.lpvideo")
    assert not (tmp_path / "s.lpvideo").exists()
    with pytest.raises(ValueError, match="number"):
        files.from_data({"format": "latheport-video", "version": 1, "sequences": [{"id": 1, "tracks": [{"id": 2, "clips": [
            {"id": 3, "at": 0, "length": 5, "settings": {"scale": float("nan")}}]}]}]}, str(tmp_path))
