"""The video editor's smaller copies for playing (latheport/video/proxies.py): every frame at its own time, never used for
export, made once, and gone when there are too many."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("reelport")
from latheport import engines
from latheport.video import media, picture, proxies
from latheport.video import sequence as seq

pytestmark = pytest.mark.skipif(not engines.find("ffmpeg"), reason="copies are made by FFmpeg")


def make(path, *args):
    subprocess.run([engines.require("ffmpeg"), "-y", "-loglevel", "error", *args, str(path)], check=True, creationflags=engines.NO_WINDOW)
    return str(path)


# a picture that tells its own number: 10 bars, light or dark
BARS = "geq=lum='if(gt(mod(floor(N/pow(2,floor(X/W*10))),2),0),210,40)':cb=128:cr=128"


@pytest.fixture(scope="module")
def films(tmp_path_factory):
    d = tmp_path_factory.mktemp("films")
    src = ("-f", "lavfi", "-i", "color=gray:size=1920x1080:rate=25", "-t", "3")
    return {
        "dnxhr": make(d / "dnxhr.mov", *src, "-vf", BARS, "-c:v", "dnxhd", "-profile:v", "dnxhr_lb", "-pix_fmt", "yuv422p"),
        "ntsc": make(d / "ntsc.mkv", "-f", "lavfi", "-i", "color=gray:size=1920x1080:rate=30000/1001", "-t", "2", "-vf", BARS, "-c:v", "libx264", "-preset", "ultrafast", "-bf", "3"),
        "uneven": make(d / "uneven.mkv", *src, "-vf", f"{BARS},setpts='(N+floor(N/3)*0.6+5)/25/TB'", "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "ultrafast"),
        "late": make(d / "late.mp4", *src, "-vf", BARS, "-c:v", "libx264", "-preset", "ultrafast", "-output_ts_offset", "1.5"),
        # the pictures begin 0.6 s after the sound, which begins 1 s into the file
        "behind": make(d / "behind.mkv", "-itsoffset", "1.6", *src[:4], "-itsoffset", "1", "-f", "lavfi", "-i", "sine=duration=4", "-t", "4", "-vf", BARS,
                       "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "flac", "-copyts"),
        "small": make(d / "small.mp4", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25", "-t", "1", "-pix_fmt", "yuv420p"),
    }


@pytest.fixture
def made(tmp_path, monkeypatch):
    monkeypatch.setattr(proxies.paths, "data_dir", lambda: str(tmp_path / "data"))
    monkeypatch.setattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0, raising=False)  # a busy PC starves the stand-ins below
    said = []
    p = proxies.Proxies(lambda path, part: said.append((path, part)))
    p.said = said
    yield p
    p.close()


def wait(p, seconds=240):  # 13 s for the slowest alone; four times that beside the whole suite on a busy PC
    end = time.perf_counter() + seconds
    while p.waiting and time.perf_counter() < end:
        time.sleep(0.02)
    assert not p.waiting, (p.said[-3:], p._now and (p._now[1].poll(), p._now[1].args), [t.name for t in threading.enumerate()])


def numbers(path, swap=lambda p: p, steps=1):
    """Which picture of the file is on show at each frame of a 50 a second sequence."""
    from reelport.stage import Stage
    stage = Stage(320, 180)
    painter = picture.Painter(stage)
    painter.swap = swap
    a = media.about(path)
    n = int(a.seconds * 50)
    s = seq.Sequence("", 320, 180, Fraction(50), tracks=(seq.Track(clips=(seq.Clip(0, n, seq.FILE, path, total=n),)),))
    out = []
    for f in range(0, n, steps):
        painter.draw(seq.Project((s,), s.id), s, f)
        x = np.frombuffer(stage.read(), np.uint8).reshape(180, 320, 4)[60:120, :, 1]
        out.append(sum(1 << k for k in range(10) if x[:, k * 32 + 12:k * 32 + 20].mean() > 125))
    stage.close()
    return out, painter.open[0].info


@pytest.mark.graphics_card
@pytest.mark.parametrize("name", ["dnxhr", "ntsc", "uneven", "late", "behind"])
def test_a_copy_shows_the_same_picture_at_every_moment(films, made, name):
    a = media.about(films[name])
    made.look(a, always=True)
    wait(made)
    assert made.said[-1] == (films[name], 1.0)
    was, info = numbers(films[name])
    now, small = numbers(films[name], made.swap)
    assert len(set(was)) > 40 and was == now
    assert (info.height, small.height) == (1080, 540)


def frozen(*said, again=False, step=0.0):
    """A program that says how far it is and then nothing more. (The venv's python.exe only starts another one.)"""
    code = (f"import time; [(print(x, flush=True), time.sleep({step})) for x in {said!r}]\n"
            f"while True: time.sleep(0.1); {again} and print({said[-1:]!r}[0], flush=True)")
    return [getattr(sys, "_base_executable", sys.executable), "-c", code]


def test_a_frozen_graphics_card_is_given_up(films, made, monkeypatch):
    """FFmpeg froze on it now and then beside others that used it, and every copy after that waited for good."""
    from latheport.video import export
    asked, real = [], proxies.command

    def command(src, out, high, card, writes):
        asked.append(card)
        if card:
            return frozen("out_time_us=400000", "out_time_us=800000", again=True)
        c = real(src, out, high, card, writes)
        assert c[c.index("-hwaccel") + 1] == "none" and "libx264" in c  # nothing of it on the card
        return c

    monkeypatch.setattr(export, "encoders", lambda *a: {"h264_nvenc"})
    monkeypatch.setattr(proxies, "command", command)
    monkeypatch.setattr(proxies, "SILENT", (0.6, 60.0))
    a = media.about(films["late"])
    made.look(a, always=True)
    wait(made)  # the second is made on the processor: a busy PC takes its time
    assert asked == [True, False] and made.said[-1] == (a.path, 1.0)
    b = media.about(films["uneven"])
    made.look(b, always=True)
    wait(made)  # the second is made on the processor: a busy PC takes its time
    assert asked == [True, False, False] and made.said[-1] == (b.path, 1.0)  # not asked again


def test_a_card_that_is_slow_to_start_is_not_given_up(films, made, monkeypatch):
    """A copy runs below normal priority: on a full processor its first word took 8.8 s, and the card was written off for good after 10."""
    from latheport.video import export
    asked, real = [], proxies.command

    def command(src, out, high, card, writes):
        asked.append(card)
        late = f"import subprocess, sys, time; time.sleep(2.0); sys.exit(subprocess.call({real(src, out, high, False, writes)!r}))"
        return [getattr(sys, "_base_executable", sys.executable), "-c", late]
    monkeypatch.setattr(export, "encoders", lambda *a: {"h264_nvenc"})
    monkeypatch.setattr(proxies, "command", command)
    monkeypatch.setattr(proxies, "SILENT", (1.0, 60.0))
    a = media.about(films["late"])
    made.look(a, always=True)
    wait(made)
    assert asked == [True] and made.said[-1] == (a.path, 1.0) and made._card


def test_a_copy_that_gets_nowhere_does_not_hold_up_the_next(films, made, monkeypatch):
    from latheport.video import export
    real = proxies.command
    monkeypatch.setattr(export, "encoders", lambda *a: set())
    monkeypatch.setattr(proxies, "command", lambda src, *x: frozen("progress=continue") if src == films["late"] else real(src, *x))
    monkeypatch.setattr(proxies, "SILENT", (3.0, 3.0))
    for name in ("late", "uneven"):
        made.look(media.about(films[name]), always=True)
    wait(made, 40)
    assert (films["late"], -1.0) in made.said and made.said[-1] == (films["uneven"], 1.0)


def test_a_slow_copy_on_its_way_is_left_alone(films, made, monkeypatch):
    seen, real = [], proxies.command

    def command(src, out, high, card, writes):
        seen.append((card, time.perf_counter()))
        return frozen(*[f"out_time_us={k}" for k in range(1, 9)], step=0.4) if card else real(src, out, high, card, writes)

    monkeypatch.setattr(proxies, "command", command)
    monkeypatch.setattr(proxies, "SILENT", (4.0, 60.0))  # more than a busy PC takes to start the program
    made.look(media.about(films["late"]), always=True)
    wait(made)
    (one, a), (two, b) = seen
    assert (one, two) == (True, False) and b - a > 8 * 0.4 + 3.7  # eight steps, and only then the wait


def test_putting_the_finished_file_in_order_may_take_longer(films, made, monkeypatch):
    """The card's short limit is for a film on its way: at its end FFmpeg moves the whole file and says nothing."""
    from latheport.video import export
    end = int(media.about(films["late"]).seconds * 1e6)
    monkeypatch.setattr(export, "encoders", lambda *a: {"h264_nvenc"})
    monkeypatch.setattr(proxies, "command", lambda *x: frozen("out_time_us=1", "total_size=40000000", f"out_time_us={end}", step=0.3))
    monkeypatch.setattr(proxies, "SILENT", (1.5, 1.5))
    began, real = [], proxies.Proxies._watch

    def watch(self, p, heard, over, card):
        while not heard[0] and not over.wait(0.01):
            pass  # the stand-in is a Python: on a busy PC its start alone took longer than the limit
        began.append(time.perf_counter())
        real(self, p, heard, over, card)
    monkeypatch.setattr(proxies.Proxies, "_watch", watch)
    made.look(media.about(films["late"]), always=True)
    t = time.perf_counter()
    while made._card and time.perf_counter() - t < 60:
        time.sleep(0.02)
    assert 3.3 < time.perf_counter() - began[0] < 30


@pytest.mark.graphics_card
def test_noise_is_taken_out_of_a_copy_by_half(films, made):
    """Its pixels are the mean of four, so there is half as much."""
    from reelport.stage import Stage
    made.look(media.about(films["dnxhr"]))
    wait(made)
    c = seq.Clip(0, 10, seq.FILE, films["dnxhr"], total=10).with_setting("clean", 40.0)
    s = seq.Sequence("", 320, 180, Fraction(25), tracks=(seq.Track(clips=(c,)),))
    got = []
    for swap in (lambda p: p, made.swap):
        stage = Stage(320, 180)
        painter = picture.Painter(stage)
        painter.swap = swap
        draw = stage.draw
        stage.draw = lambda layers, *a, draw=draw: (got.extend(x.clean for x in layers), draw(layers, *a))
        painter.draw(seq.Project((s,), s.id), s, 3)
        stage.close()
    assert got == [0.04, 0.02]


def test_prores_needs_a_copy_above_hd_only(tmp_path):
    """reelport decodes it, so a jump in full HD takes no longer than in a copy."""
    for size, heavy in (("1920x1080", False), ("3840x2160", True)):
        a = media.about(make(tmp_path / f"{size}.mov", "-f", "lavfi", "-i", f"color=gray:size={size}:rate=25", "-t", "0.2", "-c:v", "prores_ks", "-profile:v", "0"))
        assert (f"{a.width}x{a.height}", proxies.heavy(a)) == (size, heavy)


def test_only_heavy_files_get_one_by_themselves(films, made):
    for name in ("ntsc", "small"):
        made.look(media.about(films[name]))
    assert not made.waiting and made.swap(films["ntsc"]) == films["ntsc"]
    made.look(media.about(films["dnxhr"]))
    assert made.waiting
    wait(made)
    assert made.swap(films["dnxhr"]) != films["dnxhr"]
    made.on = False
    assert made.swap(films["dnxhr"]) == films["dnxhr"]


def test_a_copy_is_made_once_and_anew_when_the_file_changes(films, made, tmp_path):
    f = tmp_path / "a.mov"
    f.write_bytes(Path(films["dnxhr"]).read_bytes())
    made.look(media.about(str(f)))
    wait(made)
    at = Path(made.swap(str(f)))
    first = at.stat().st_mtime_ns
    again = proxies.Proxies()
    again.look(media.about(str(f)))
    assert not again.waiting and again.swap(str(f)) == str(at)
    again.close()
    os.utime(f, (1, 1))
    assert proxies.place(str(f)) != at
    assert first and list(at.parent.glob("*.part")) == []


def test_a_broken_file_is_said_once_and_leaves_nothing(made, tmp_path):
    f = tmp_path / "bad.mov"
    f.write_bytes(b"nothing" * 1000)
    a = media.About(str(f), seq.FILE, 5.0, 1920, 1080, Fraction(25))
    made.look(a, always=True)
    wait(made)
    assert made.said == [(str(f), -1.0)] and made.swap(str(f)) == str(f)
    made.look(a, always=True)
    assert not made.waiting and not list(proxies.folder().iterdir())


def test_the_oldest_go_when_there_are_too_many(tmp_path, monkeypatch):
    monkeypatch.setattr(proxies, "MOST", 250)
    for k in range(4):
        f = tmp_path / f"{k}.mp4"
        f.write_bytes(b"x" * 100)
        os.utime(f, (1000 + k, 1000 + k))
    (tmp_path / "x.part").write_bytes(b"x")
    os.utime(tmp_path / "x.part", (1, 1))
    proxies.Proxies._tidy(tmp_path)
    assert sorted(f.name for f in tmp_path.iterdir()) == ["2.mp4", "3.mp4"]


def test_closing_stops_the_work(films, made):
    made.look(media.about(films["dnxhr"]))
    end = time.perf_counter() + 20
    while made._now is None and time.perf_counter() < end:
        time.sleep(0.005)
    p = made._now[1]
    t = time.perf_counter()
    made.close()
    assert p.wait(1) != 0  # it was cut short
    assert time.perf_counter() - t < 5 and not made._thread.is_alive()
    assert not list(proxies.folder().glob("*.part"))


@pytest.mark.graphics_card
@pytest.mark.parametrize("tags", [(), ("-colorspace", "smpte170m", "-color_primaries", "smpte170m", "-color_trc", "smpte170m"), ("-colorspace", "bt709", "-color_range", "pc")],
                         ids=["none named", "bt601 named", "full range"])
def test_a_copy_has_the_files_colours(made, tmp_path, tags):
    """Also a file that names no matrix: read as HD, though its copy is small."""
    from reelport.stage import Stage
    f = make(tmp_path / "bars.mkv", "-f", "lavfi", "-i", "smptehdbars=size=1920x1080:rate=25", "-t", "0.6", "-vf", "setparams=colorspace=unknown:range=unknown",
             "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "8", *tags)
    a = media.about(f)
    made.look(a, always=True)
    wait(made)
    s = seq.Sequence("", 480, 270, Fraction(25), tracks=(seq.Track(clips=(seq.Clip(0, 15, seq.FILE, f, total=15),)),))
    got = []
    for swap in (lambda p: p, made.swap):
        stage = Stage(480, 270)
        painter = picture.Painter(stage)
        painter.swap = swap
        painter.draw(seq.Project((s,), s.id), s, 5)
        got.append(np.frombuffer(stage.read(), np.uint8).reshape(270, 480, 4)[40:60, ::4, :3].astype(int))
        stage.close()
    assert made.swap(f) != f
    assert np.median(np.abs(got[0] - got[1])) <= 1 and np.abs(got[0] - got[1]).mean() < 3
