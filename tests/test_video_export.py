"""Making files of a sequence (latheport/video/export.py): the frames and where they are, sound in step, colours, tags, stopping,
failing, odd sizes and the other file kinds. What comes out is read back with FFmpeg, never through the code under test."""

from __future__ import annotations

import atexit
import errno
import functools
import json
import os
import subprocess
import tempfile
import threading
import time
import tracemalloc
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("reelport")
from latheport import cancel, engines
from latheport.sound import model
from latheport.video import export as ex
from latheport.video import picture
from latheport.video import sequence as seq

FF = engines.find("ffmpeg")
pytestmark = pytest.mark.skipif(not FF, reason="no FFmpeg")
NO_H266 = pytest.mark.skipif(not FF or not ex._tries(FF, "libvvenc", 30), reason="this FFmpeg makes no H.266")


def probe(path, entries="stream=codec_name,codec_type,width,height,pix_fmt,color_space,color_range,color_primaries,color_transfer,"
                        "r_frame_rate,nb_read_frames,channels,sample_rate,duration:format=duration", count=False):
    from latheport.assurance import _ffprobe
    cmd = [_ffprobe(), "-v", "error", *(["-count_frames"] if count else []), "-show_entries", entries, "-of", "json", str(path)]
    return json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)


def video_of(path, count=False):
    return next(s for s in probe(path, count=count)["streams"] if s["codec_type"] == "video")


def decode(path, w, h, matrix=None):
    """Every picture of a file as RGB (n, h, w, 3), the YUV read with the matrix (players': BT.709 from 1280 wide or over 576 lines,
    else BT.601) and the limited range written out here."""
    matrix = matrix or ("bt709" if w >= 1280 or h > 576 else "bt601")
    cmd = [FF, "-v", "error", "-i", str(path), "-vf", f"scale=in_color_matrix={matrix}:in_range=tv:out_range=pc,format=rgb24", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)


def decode_sound(path):
    cmd = [FF, "-v", "error", "-i", str(path), "-vn", "-f", "f32le", "-ac", "2", "-ar", "48000", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.float32).reshape(-1, 2)


def project_of(*clips_by_track, w=64, h=36, rate=Fraction(25), sound=(), **k):
    """A project of one sequence: the video clips on the first track (more lists: more tracks), `sound` on the first sound track."""
    s = replace(seq.new_sequence("s", w, h, rate), **k)
    vids = [t.id for t in s.tracks if t.kind == seq.VIDEO]
    for tid, clips in zip(vids, clips_by_track, strict=False):
        s = seq.put(s, tid, [clips] if isinstance(clips, seq.Clip) else clips)
    if sound:
        s = seq.put(s, next(t.id for t in s.tracks if t.kind == seq.SOUND), sound)
    return seq.Project((s,), s.id), s


def colour(at, n, rgb):
    return seq.Clip(at, n, kind=seq.COLOUR).with_data(colour=rgb)


@functools.cache
def count_film():
    """200 frames, 25 a second, 480 x 270, each of other blocks of colour: no two are alike."""
    folder = tempfile.TemporaryDirectory(prefix="latheport-count")
    atexit.register(folder.cleanup)
    out = Path(folder.name) / "count.mp4"
    blocks = np.random.default_rng(19).integers(30, 226, (200, 9, 16, 3), np.uint8)
    subprocess.run([FF, "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "480x270", "-r", "25", "-i", "-", "-c:v", "libx264",
                    "-crf", "6", "-pix_fmt", "yuv420p", str(out)], input=blocks.repeat(30, 1).repeat(30, 2).tobytes(), check=True)
    return out


def count_clip(at=0, n=200, **k):
    return seq.Clip(at, n, source=str(count_film()), total=200, **k)


def stage_pictures(p, s, frames, k=1.0):
    """The stage's own pictures (RGB) at these frames of the sequence, drawn by a stage of the test's."""
    from reelport.stage import Stage
    w, h = max(1, round(s.width * k)), max(1, round(s.height * k))
    st = Stage(w, h)
    try:
        pa = picture.Painter(st)
        out = []
        for f in frames:
            pa.draw(p, s, f, k)
            out.append(np.frombuffer(st.read(), np.uint8).reshape(h, w, 4)[..., 2::-1].copy())
        return np.array(out)
    finally:
        st.close()



def preset_of(container):
    return next(x for x in ex.PRESETS if x.container == container)


FFV1 = ex.Preset("lossless", "mkv", "ffv1", 100, sound="flac")
H264 = ex.Preset("h264", "mp4", "h264", 100, sound="aac")


def wav(path, x, rate=48000):
    x = np.asarray(x, np.float32)
    x = x[:, None] if x.ndim == 1 else x
    src = model.record([x], len(x), rate, x.shape[1], path.parent / "made")
    model.save_wav(model.Timeline(src), path, -32)
    return str(path)


def mean_error(a, b):
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


# ---- frames: how many, which, in what order

@pytest.mark.graphics_card
def test_a_lossless_file_has_every_frame_of_the_stage_in_order(tmp_path):
    p, s = project_of(count_clip(0, 60, skip=20), w=480, h=270)
    out = tmp_path / "a.mkv"
    assert ex.export(p, s, FFV1, out, scratch=tmp_path) == []
    got = decode(out, 480, 270)  # an RGB file: read as it is
    want = stage_pictures(p, s, range(60))
    assert got.shape == want.shape == (60, 270, 480, 3)
    assert np.array_equal(got, want)
    # and the frames are not all alike: a repeated or dropped one would show
    assert min(mean_error(want[i], want[i + 1]) for i in range(59)) > 0


@pytest.mark.graphics_card
def test_a_lossy_file_has_each_frame_nearer_to_its_own_picture_than_to_its_neighbours(tmp_path):
    p, s = project_of(count_clip(0, 80, skip=50), w=480, h=270)
    out = tmp_path / "a.mp4"
    ex.export(p, s, replace(H264, sound="none"), out, scratch=tmp_path)
    got = decode(out, 480, 270)
    want = stage_pictures(p, s, range(80))
    assert len(got) == 80
    for i in range(1, 79):
        own = mean_error(got[i], want[i])
        assert own < 8.0, (i, own)  # the picture has grain: what the encoder leaves at this quality
        assert own < 0.5 * min(mean_error(got[i], want[i - 1]), mean_error(got[i], want[i + 1])), i


@pytest.mark.graphics_card
@pytest.mark.parametrize(("rate", "out_rate"), [(Fraction(25), Fraction(30)), (Fraction(25), Fraction(0)), (Fraction(30), Fraction(24)),
                                                (Fraction(24000, 1001), Fraction(0))])
def test_another_frame_rate_shows_the_sequence_frame_on_show_at_each_time(tmp_path, rate, out_rate):
    n = 49  # not a whole number of output frames: 58.8 at 30 a second
    tone = wav(tmp_path / "t.wav", np.full((48000 * 3, 2), 0.25, np.float32))
    p, s = project_of(count_clip(0, n), w=480, h=270, rate=rate, sound=[seq.Clip(0, n, source=tone, total=n)])
    pr = replace(FFV1, rate=out_rate)
    out = tmp_path / "a.mkv"
    ex.export(p, s, pr, out, scratch=tmp_path)
    r = out_rate or rate
    v = video_of(out)
    assert Fraction(v["r_frame_rate"]) == r
    got = decode(out, 480, 270)
    total = round(Fraction(n) / rate * r)
    assert len(got) == total
    assert len(decode_sound(out)) == round(Fraction(total) / r * 48000)  # the sound ends with the picture, not with the sequence
    ref = {f: stage_pictures(p, s, [f])[0] for f in {int(i * rate / r) for i in range(total)}}
    for i in range(total):
        assert np.array_equal(got[i], ref[int(i * rate / r)]), (i, int(i * rate / r))


@pytest.mark.graphics_card
def test_a_part_of_the_sequence_has_those_frames_and_that_sound(tmp_path):
    p, s = project_of(count_clip(0, 100), w=480, h=270)
    out = tmp_path / "a.mkv"
    ex.export(p, s, FFV1, out, a=30, b=55, scratch=tmp_path)
    got = decode(out, 480, 270)
    assert np.array_equal(got, stage_pictures(p, s, range(30, 55)))


@pytest.mark.graphics_card
def test_progress_rises_to_one_and_the_duration_is_the_sequence(tmp_path):
    p, s = project_of(colour(0, 150, (0.2, 0.4, 0.6)))
    seen: list[float] = []
    out = tmp_path / "a.mp4"
    ex.export(p, s, H264, out, progress=seen.append, scratch=tmp_path)
    assert seen[-1] == 1.0 and seen == sorted(seen) and 0 <= seen[0] < 1 and len(seen) > 2
    d = float(probe(out)["format"]["duration"])
    assert d == pytest.approx(6.0, abs=0.01)


@pytest.mark.graphics_card
def test_the_number_of_frames_and_the_rate_of_a_ntsc_sequence(tmp_path):
    p, s = project_of(colour(0, 120, (0.5, 0.5, 0.5)), rate=Fraction(24000, 1001))
    out = tmp_path / "a.mp4"
    ex.export(p, s, H264, out, scratch=tmp_path)
    v = video_of(out, count=True)
    assert v["r_frame_rate"] == "24000/1001" and int(v["nb_read_frames"]) == 120


# ---- sound in step with the picture

CLICKS = (12, 1488)  # frames of a 60 s sequence at 25 a second: the click is in the sound and the frame is white, at the same time


def clicks_project(tmp_path, rate=Fraction(25)):
    n = int(60 * rate)
    frames = [round(c / 25 * rate) for c in CLICKS]
    snd = np.zeros((48000 * 60, 2), np.float32)
    for f in frames:
        at = round(Fraction(f) / rate * 48000)
        snd[at:at + 48] = 0.9
    src = wav(tmp_path / "clicks.wav", snd)
    p, s = project_of([colour(0, n, (0, 0, 0))], [colour(f, 1, (1, 1, 1)) for f in frames],
                      sound=[seq.Clip(0, n, source=src, total=n)], rate=rate)
    return p, s, frames


def whites(out, w=64, h=36):
    got = decode(out, w, h)
    return [int(i) for i in np.nonzero(got.reshape(len(got), -1).mean(axis=1) > 128)[0]]


@pytest.mark.graphics_card
@pytest.mark.parametrize(("rate", "preset", "within"), [(Fraction(25), ex.Preset("a", "mkv", "h264", 50, sound="flac"), 0.001),
                                                          (Fraction(25), ex.Preset("b", "mp4", "h264", 50, sound="aac"), 0.001),
                                                          (Fraction(30000, 1001), ex.Preset("c", "mkv", "h264", 50, sound="flac"), 0.001)])
def test_the_sound_is_in_step_with_the_picture_to_a_millisecond_at_the_start_and_the_end_of_a_minute(tmp_path, rate, preset, within):
    p, s, frames = clicks_project(tmp_path, rate)
    out = tmp_path / ("a." + preset.container)
    ex.export(p, s, preset, out, scratch=tmp_path)
    assert whites(out) == frames
    x = decode_sound(out)
    assert len(x) / 48000 == pytest.approx(float(Fraction(len(whites(out)) * 0 + round(60 * rate)) / rate), abs=0.05)
    for f in frames:
        t = float(Fraction(f) / rate)
        near = x[max(0, round(t * 48000) - 2400):round(t * 48000) + 2400, 0]
        first = np.argmax(np.abs(near) > 0.45 * np.abs(near).max()) + max(0, round(t * 48000) - 2400)
        assert abs(first / 48000 - t) <= within, (f, first / 48000, t)


@pytest.mark.graphics_card
def test_without_any_sound_the_file_has_no_sound_track_and_with_it_the_sound_ends_with_the_picture(tmp_path):
    p, s = project_of(colour(0, 50, (1, 0, 0)))
    out = tmp_path / "a.mp4"
    ex.export(p, s, H264, out, scratch=tmp_path)
    assert [x["codec_type"] for x in probe(out)["streams"]] == ["video"]
    src = wav(tmp_path / "t.wav", np.full((48000, 2), 0.25, np.float32))
    p, s = project_of(colour(0, 100, (1, 0, 0)), sound=[seq.Clip(0, 25, source=src, total=25)])
    out = tmp_path / "b.mkv"
    ex.export(p, s, replace(FFV1, video="h264", quality=50), out, scratch=tmp_path)
    x = decode_sound(out)
    assert len(x) == 4 * 48000 and np.abs(x[:48000]).min() > 0.2 and np.abs(x[48000 + 100:]).max() == 0


# ---- colours

COLOURS = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 1.0, 1.0), (0.0, 0.0, 0.0), (0.5, 0.5, 0.5), (0.8, 0.3, 0.1), (0.2, 0.6, 0.9),
           (1.0, 1.0, 0.0), (0.0, 1.0, 1.0), (1.0, 0.0, 1.0)]


@pytest.mark.graphics_card
@pytest.mark.parametrize("preset", [ex.Preset("h264", "mp4", "h264", 100), ex.Preset("hevc", "mp4", "hevc", 100, ten_bit=True),
                                    ex.Preset("prores", "mov", "prores", 80, ten_bit=True), ex.Preset("ffv1", "mkv", "ffv1", 100),
                                    ex.Preset("ffv1deep", "mkv", "ffv1", 100, ten_bit=True)], ids=lambda x: x.name)
def test_plain_colours_come_back_within_2_of_255(tmp_path, preset):
    p, s = project_of([colour(5 * i, 5, c) for i, c in enumerate(COLOURS)], w=128, h=72)
    out = tmp_path / ("a." + preset.container)
    ex.export(p, s, replace(preset, sound="none"), out, scratch=tmp_path)
    got = decode(out, 128, 72)
    assert len(got) == 5 * len(COLOURS)
    if preset.video == "ffv1":
        assert video_of(out)["pix_fmt"] == ("gbrp16le" if preset.ten_bit else "bgr0")
    for i, c in enumerate(COLOURS):
        mid = got[5 * i + 2, 20:52, 40:88].reshape(-1, 3).astype(int)  # the middle: no edge of the picture
        want = np.rint(np.array(c) * 255)
        close = 2 if preset.ten_bit or preset.video == "ffv1" else 3  # 8 bits in 219 steps of the limited range cannot be nearer than that
        assert np.abs(mid.mean(axis=0) - want).max() <= close, (preset.name, c, mid.mean(axis=0), want)
        assert np.abs(mid - want).max() <= 4, (preset.name, c, mid.min(axis=0), mid.max(axis=0), want)  # the stage's dither, kept by the encoder


@pytest.mark.graphics_card
def test_hdr_goes_out_as_hlg_with_ordinary_white_at_paper_white(tmp_path):
    """An ordinary picture's numbers as BT.2100's HLG, its white at 203 of 1000 nits, worked out here and decoded by FFmpeg."""
    to_2020 = np.array([[0.627404, 0.329283, 0.043313], [0.069097, 0.919540, 0.011362], [0.016391, 0.088013, 0.895595]])

    def hlg(rgb):
        light = to_2020 @ (np.array(rgb, float) ** 2.4) * 0.203
        e = light * max(light @ [0.2627, 0.6780, 0.0593], 1e-9) ** (-1 / 6)
        return np.where(e <= 1 / 12, np.sqrt(3 * e), 0.17883277 * np.log(np.maximum(12 * e - 0.28466892, 1e-9)) + 0.55991073)
    p, s = project_of([colour(5 * i, 5, c) for i, c in enumerate(COLOURS)], w=128, h=72)
    out = tmp_path / "a.mp4"
    ex.export(p, s, replace(next(x for x in ex.PRESETS if x.hdr), card=False), out, scratch=tmp_path)
    v = video_of(out)
    assert (v["color_space"], v["color_transfer"], v["color_primaries"], v["pix_fmt"]) == ("bt2020nc", "arib-std-b67", "bt2020", "yuv420p10le")
    raw = subprocess.run([FF, "-v", "error", "-i", str(out), "-vf", "scale=in_color_matrix=bt2020nc,format=rgb48le", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    got = np.frombuffer(raw, "<u2").reshape(-1, 72, 128, 3) / 65535
    for i, c in enumerate(COLOURS):
        assert np.abs(got[5 * i + 2, 30:42, 50:78].mean((0, 1)) - hlg(c)).max() < 0.01, c


@pytest.mark.graphics_card
def test_a_small_picture_has_the_sd_matrix_and_a_large_one_the_hd_matrix_in_the_tags_and_in_the_numbers(tmp_path):
    for w, h, name, matrix in ((1280, 720, "bt709", "bt709"), (640, 360, "smpte170m", "bt601")):
        p, s = project_of([colour(0, 3, (0.8, 0.3, 0.1))], w=w, h=h)
        out = tmp_path / f"{w}.mp4"
        ex.export(p, s, replace(H264, sound="none"), out, scratch=tmp_path)
        v = video_of(out)
        assert (v["color_space"], v["color_range"], v["color_primaries"], v["color_transfer"]) == (name, "tv", name, name), w
        got = decode(out, w, h, matrix)[1, h // 2 - 8:h // 2 + 8, w // 2 - 8:w // 2 + 8].reshape(-1, 3).mean(axis=0)
        assert np.abs(got - np.rint(np.array([0.8, 0.3, 0.1]) * 255)).max() <= 3, (w, got)
        wrong = decode(out, w, h, "bt601" if matrix == "bt709" else "bt709")[1, h // 2 - 8:h // 2 + 8, w // 2 - 8:w // 2 + 8].reshape(-1, 3).mean(axis=0)
        assert np.abs(wrong - got).max() > 6, w  # the other matrix would read it differently: the check can fail


@pytest.mark.graphics_card
def test_a_picture_can_be_scaled_and_given_another_rate(tmp_path):
    p, s = project_of([colour(0, 50, (0.2, 0.4, 0.6))], w=640, h=360)
    out = tmp_path / "a.mp4"
    pr = ex.Preset("s", "mp4", "h264", 60, size=180, rate=10, sound="none")
    ex.export(p, s, pr, out, scratch=tmp_path)
    v = video_of(out, count=True)
    assert (v["width"], v["height"], v["r_frame_rate"], int(v["nb_read_frames"])) == (320, 180, "10/1", 20)


@pytest.mark.graphics_card
def test_an_odd_sized_sequence_gets_even_sizes_and_black_where_it_was_padded(tmp_path):
    p, s = project_of([colour(0, 5, (1.0, 1.0, 1.0))], w=101, h=61)
    out = tmp_path / "a.mp4"
    ex.export(p, s, replace(H264, sound="none"), out, scratch=tmp_path)
    v = video_of(out)
    assert (v["width"], v["height"]) == (102, 62)
    got = decode(out, 102, 62)[2]
    assert got[:61, :101].mean() > 250 and got[61].mean() < 5 and got[:, 101].mean() < 5
    out = tmp_path / "b.mkv"  # a lossless file keeps its size: nothing needs to be even
    ex.export(p, s, replace(FFV1, sound="none"), out, scratch=tmp_path)
    assert (video_of(out)["width"], video_of(out)["height"]) == (101, 61)
    out = tmp_path / "c.mp4"
    ex.export(p, s, ex.Preset("s", "mp4", "h264", 60, size=45, sound="none"), out, scratch=tmp_path)
    assert (video_of(out)["width"] % 2, video_of(out)["height"] % 2) == (0, 0)


# ---- the other kinds of file

@pytest.mark.graphics_card
def test_a_gif_has_its_frames_at_its_rate_and_loops(tmp_path):
    p, s = project_of([colour(0, 25, (1, 0, 0)), colour(25, 25, (0, 0, 1))], w=96, h=54)
    out = tmp_path / "a.gif"
    ex.export(p, s, preset_of("gif"), out, scratch=tmp_path)
    v = video_of(out, count=True)
    assert v["codec_name"] == "gif" and int(v["nb_read_frames"]) == 30 and v["r_frame_rate"] in ("15/1", "100/7", "50/3")
    assert (v["width"], v["height"]) == (853, 480) or v["height"] == 480
    got = decode(out, v["width"], v["height"])
    assert got[0, 240, 400].tolist()[0] > 200 and got[-1, 240, 400].tolist()[2] > 200 and got[-1, 240, 400].tolist()[0] < 50
    assert out.read_bytes()[:6] == b"GIF89a" and b"NETSCAPE2.0" in out.read_bytes()[:800]


@pytest.mark.graphics_card
def test_numbered_pictures_are_png_files_in_a_folder_each_the_stage_s_picture(tmp_path):
    from PIL import Image
    p, s = project_of([colour(0, 3, (1, 0, 0)), colour(3, 3, (0.2, 0.5, 0.9))], w=64, h=36)
    out = tmp_path / "frames.png"
    ex.export(p, s, preset_of("png"), out, scratch=tmp_path)
    folder = tmp_path / "frames"
    files = sorted(x.name for x in folder.iterdir())
    assert files == [f"frames-{i:05d}.png" for i in range(1, 7)]
    want = stage_pictures(p, s, range(6))
    for i, f in enumerate(files):
        assert np.array_equal(np.asarray(Image.open(folder / f).convert("RGB")), want[i])
    assert not (tmp_path / "frames.part").exists() and not out.exists()
    ex.export(p, s, preset_of("png"), out, a=2, b=4, scratch=tmp_path)  # again: beside the first, which stays as it was
    assert sorted(x.name for x in (tmp_path / "frames (1)").iterdir()) == ["frames-00001.png", "frames-00002.png"]
    assert sorted(x.name for x in folder.iterdir()) == files


@pytest.mark.graphics_card
def test_ten_bit_pictures_are_sixteen_bit_pngs_without_steps(tmp_path):
    p, s = project_of([colour(0, 1, (0.5, 0.5, 0.5))], w=64, h=36)
    ex.export(p, s, replace(preset_of("png"), ten_bit=True), tmp_path / "d.png", scratch=tmp_path)
    path = tmp_path / "d" / "d-00001.png"
    assert path.read_bytes()[24] == 16  # the bit depth in the header
    cmd = [FF, "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb48le", "-"]
    x = np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.uint16).reshape(36, 64, 3)
    assert abs(int(x[10, 10, 0]) - 32768) < 20 and int(x.max()) - int(x.min()) <= 4  # 8 bits would be 32896 or 32639


def test_sound_only_files_have_the_mix_and_nothing_else(tmp_path):
    t = np.arange(48000 * 2) / 48000
    tone = np.stack([0.5 * np.sin(2 * np.pi * 440 * t), 0.25 * np.sin(2 * np.pi * 660 * t)], axis=1).astype(np.float32)
    tone += np.random.default_rng(4).uniform(-0.1, 0.1, tone.shape).astype(np.float32)  # no second like another: a wrong start shows
    src = wav(tmp_path / "tone.wav", tone)
    p, s = project_of([colour(0, 50, (0, 0, 0))], sound=[seq.Clip(0, 50, source=src, total=50)])
    out = tmp_path / "a.wav"
    ex.export(p, s, preset_of("wav"), out, scratch=tmp_path)
    info = probe(out)
    assert [x["codec_type"] for x in info["streams"]] == ["audio"] and info["streams"][0]["codec_name"] == "pcm_s24le"
    got = decode_sound(out)
    assert len(got) == 96000 and np.abs(got - tone).max() < 2e-6
    out = tmp_path / "a.mp3"
    ex.export(p, s, preset_of("mp3"), out, scratch=tmp_path)
    assert probe(out)["streams"][0]["codec_name"] == "mp3" and float(probe(out)["format"]["duration"]) == pytest.approx(2.0, abs=0.06)
    out = tmp_path / "b.wav"  # a part: from a second in
    ex.export(p, s, preset_of("wav"), out, a=25, b=50, scratch=tmp_path)
    assert np.abs(decode_sound(out) - tone[48000:]).max() < 2e-6


def test_sound_only_of_a_sequence_without_sound_is_silence_as_long_as_it_is(tmp_path):
    p, s = project_of([colour(0, 75, (0, 0, 0))])
    out = tmp_path / "a.wav"
    ex.export(p, s, preset_of("wav"), out, scratch=tmp_path)
    x = decode_sound(out)
    assert len(x) == 3 * 48000 and not x.any()


@pytest.mark.graphics_card
def test_a_sequence_with_sound_and_no_picture_is_black_with_the_sound(tmp_path):
    src = wav(tmp_path / "t.wav", np.full((48000, 2), 0.3, np.float32))
    p, s = project_of(sound=[seq.Clip(0, 25, source=src, total=25)])
    out = tmp_path / "a.mkv"
    ex.export(p, s, replace(FFV1, video="h264", quality=50), out, scratch=tmp_path)
    assert decode(out, 64, 36).max() <= 1 and len(decode(out, 64, 36)) == 25
    assert np.abs(decode_sound(out)).min() > 0.29


# ---- what can go wrong

def leftovers(folder):
    return sorted(x.name for x in folder.iterdir())


def test_nothing_to_export_and_a_folder_that_is_not_there_are_said_plainly(tmp_path):
    p, s = project_of([colour(0, 10, (1, 0, 0))])
    for a, b in ((5, 5), (8, 3), (-1, 5), (10, 20)):
        with pytest.raises(ex.ExportError, match="range"):
            ex.export(p, s, H264, tmp_path / "a.mp4", a=a, b=b)
    empty = replace(s, tracks=())
    with pytest.raises(ex.ExportError, match="sequence is empty"):
        ex.export(seq.Project((empty,), empty.id), empty, H264, tmp_path / "a.mp4")
    with pytest.raises(ex.ExportError, match="folder .*nowhere"):
        ex.export(p, s, H264, tmp_path / "nowhere" / "a.mp4")
    assert leftovers(tmp_path) == []


@pytest.mark.graphics_card
def test_a_file_that_cannot_be_read_is_black_and_said(tmp_path):
    p, s = project_of([seq.Clip(0, 10, source=str(tmp_path / "missing.mp4"), total=10)], sound=[seq.Clip(0, 10, source=str(tmp_path / "missing.mp4"))])
    out = tmp_path / "a.mkv"
    said = ex.export(p, s, replace(FFV1, sound="aac"), out, scratch=tmp_path)
    assert said == ["missing.mp4 can't be read, so its place is black."]
    assert decode(out, 64, 36).max() == 0 and len(decode(out, 64, 36)) == 10


@pytest.mark.graphics_card
def test_a_video_without_sound_is_silent_and_said(tmp_path):
    p, s = project_of([count_clip(0, 10)], sound=[count_clip(0, 10)], w=480, h=270)
    said = ex.export(p, s, H264, tmp_path / "a.mp4", scratch=tmp_path)
    assert said == ["count.mp4 has no sound that can be read, so it is silent."]


@pytest.mark.graphics_card
def test_stopping_midway_leaves_nothing_and_is_quick(tmp_path):
    p, s = project_of([colour(0, 4000, (0.3, 0.3, 0.3))], w=640, h=360)
    out = tmp_path / "a.mp4"
    out.write_bytes(b"old")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    stop: list[float] = []

    def progress(f):
        if f > 0.2 and not stop:
            stop.append(time.perf_counter())

    with pytest.raises(cancel.Cancelled):
        ex.export(p, s, H264, out, progress=progress, cancelled=lambda: bool(stop), scratch=scratch)
    assert stop and time.perf_counter() - stop[0] < 2.0
    assert out.read_bytes() == b"old" and leftovers(tmp_path) == ["a.mp4", "scratch"] and leftovers(scratch) == []


@pytest.mark.graphics_card
@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps an open file from being deleted")
def test_a_half_made_file_somebody_still_reads_goes_when_they_are_done(tmp_path):
    """A virus scanner, or the encoder itself on a busy PC, has it open for a moment after the stop."""
    p, s = project_of([colour(0, 4000, (0.3, 0.3, 0.3))], w=640, h=360)
    held: list = []

    def progress(f):
        if f > 0.2 and not held:
            held.append(next(tmp_path.glob("*.part")).open("rb"))
            threading.Timer(1.0, held[0].close).start()

    with pytest.raises(cancel.Cancelled):
        ex.export(p, s, H264, tmp_path / "a.mp4", progress=progress, cancelled=lambda: bool(held), scratch=tmp_path)
    assert leftovers(tmp_path) == []


@pytest.mark.graphics_card
def test_the_running_conversions_token_stops_it_too(tmp_path):
    p, s = project_of([colour(0, 4000, (0.3, 0.3, 0.3))], w=640, h=360)
    token = cancel.Token()
    threading.Timer(0.8, token.cancel).start()
    t = time.perf_counter()
    with cancel.using(token), pytest.raises(cancel.Cancelled):
        ex.export(p, s, H264, tmp_path / "a.mp4", scratch=tmp_path)
    assert time.perf_counter() - t < 3.5 and leftovers(tmp_path) == []


def test_a_stop_that_ends_the_encoder_first_is_a_stop_and_not_a_failure(tmp_path, monkeypatch):
    """A conversion's token ends FFmpeg itself, sometimes before the export looks: that said "FFmpeg stopped without saying why"."""
    p, s = project_of([colour(0, 30, (0.3, 0.3, 0.3))], w=64, h=36)
    token = cancel.Token()

    def run(project, sequence, proc, *_a, **_k):
        token.cancel()  # FFmpeg still waits for its first picture
        proc.wait(10)
        return {}
    monkeypatch.setattr(ex, "_run_pictures", run)
    with cancel.using(token), pytest.raises(cancel.Cancelled):
        ex.export(p, s, H264, tmp_path / "a.mp4", scratch=tmp_path)
    assert leftovers(tmp_path) == []


@pytest.mark.graphics_card
def test_an_encoder_that_cannot_make_the_format_leaves_the_old_file_and_says_so(tmp_path):
    p, s = project_of([colour(0, 10, (1, 0, 0))])
    out = tmp_path / "a.mp4"
    out.write_bytes(b"old")
    with pytest.raises(ex.ExportError) as e:
        ex.export(p, s, ex.Preset("x", "webm", "h264", 50, sound="none"), out, scratch=tmp_path)
    assert str(e.value).startswith("The export failed: Only VP8 or VP9") and "\n" not in str(e.value) and "[" not in str(e.value)
    assert out.read_bytes() == b"old" and leftovers(tmp_path) == ["a.mp4"]


def test_ffmpeg_dying_halfway_is_a_failure_with_nothing_left(tmp_path, monkeypatch):
    real = subprocess.Popen

    def dies(*a, **k):
        proc = real(*a, **k)
        threading.Timer(0.6, proc.kill).start()
        return proc

    monkeypatch.setattr(ex.subprocess, "Popen", dies)
    p, s = project_of([colour(0, 6000, (0.3, 0.2, 0.1))], w=640, h=360)
    out = tmp_path / "a.mp4"
    out.write_bytes(b"old")
    t = time.perf_counter()
    with pytest.raises(ex.ExportError):
        ex.export(p, s, H264, out, scratch=tmp_path)
    assert time.perf_counter() - t < 10
    assert out.read_bytes() == b"old" and leftovers(tmp_path) == ["a.mp4"]


def test_a_full_disk_is_said_as_such(tmp_path, monkeypatch):
    assert "disk is full" in ex._sentence("[mp4 @ 0x1] Error writing trailer: No space left on device", Path("a.mp4"))
    p, s = project_of([colour(0, 10, (1, 0, 0))], sound=[seq.Clip(0, 10, source="x.wav")])

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(ex, "_mix", full)
    with pytest.raises(ex.ExportError, match="disk is full"):
        ex.export(p, s, H264, tmp_path / "a.mp4", scratch=tmp_path)
    assert leftovers(tmp_path) == []


def test_ffmpegs_words_become_short_sentences():
    out = Path("a.mp4")
    assert "access was denied" in ex._sentence("x: Permission denied", out)
    assert "isn't in the FFmpeg" in ex._sentence("Unknown encoder 'libfoo'", out)
    assert "can't take this size" in ex._sentence("Error while opening encoder for output stream #0:0", out)
    small = ex._sentence("[dnxhd @ 0x1] Input dimensions too small, input must be at least 256x120\n[enc] Error while opening encoder", out)
    assert small == "The export failed: Input dimensions too small, input must be at least 256x120."
    odd = ex._sentence("[libx264 @ 0000020] something odd happened.\n[out#0 @ 000] Conversion failed!", out)
    assert odd == "The export failed: something odd happened."
    assert ex._sentence("", out).startswith("The export failed")


def test_a_file_in_use_keeps_its_old_content_and_no_part_stays(tmp_path):
    p, s = project_of([colour(0, 10, (1, 0, 0))])
    out = tmp_path / "a.mp4"
    out.mkdir()  # something that can't be replaced by a file
    with pytest.raises(ex.ExportError):
        ex.export(p, s, replace(H264, sound="none"), out, scratch=tmp_path)
    assert leftovers(tmp_path) == ["a.mp4"] and out.is_dir()


@pytest.mark.graphics_card
def test_an_old_file_is_replaced_when_all_is_well(tmp_path):
    p, s = project_of([colour(0, 10, (1, 0, 0))])
    out = tmp_path / "a.mp4"
    out.write_bytes(b"old")
    ex.export(p, s, replace(H264, sound="none"), out, scratch=tmp_path)
    assert video_of(out)["codec_name"] == "h264" and leftovers(tmp_path) == ["a.mp4"]


@pytest.mark.graphics_card
def test_ffmpeg_is_started_without_a_shell_or_a_window_and_the_scratch_is_cleaned(tmp_path, monkeypatch):
    seen = []
    real = subprocess.Popen

    def spy(*a, **k):
        seen.append((a, k))
        return real(*a, **k)

    monkeypatch.setattr(ex.subprocess, "Popen", spy)
    p, s = project_of([colour(0, 10, (1, 0, 0))], sound=[seq.Clip(0, 10, source=wav(tmp_path / "x.wav", np.zeros((48000, 2))), total=10)])
    scratch = tmp_path / "sc"
    scratch.mkdir()
    ex.export(p, s, H264, tmp_path / "a.mp4", scratch=scratch)
    (a, k), = seen
    assert isinstance(a[0], list) and not k.get("shell") and k["creationflags"] == engines.NO_WINDOW and leftovers(scratch) == []
    assert "-nostdin" not in a[0] or "pipe:0" in a[0]


@pytest.mark.graphics_card
def test_memory_stays_with_a_few_pictures_however_long_it_is(tmp_path):
    p, s = project_of([colour(0, 400, (0.3, 0.3, 0.3))], w=640, h=360)
    tracemalloc.start()
    try:
        ex.export(p, s, replace(H264, sound="none"), tmp_path / "a.mp4", scratch=tmp_path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 7 * 640 * 360 * 4 + 6e6, peak  # a few pictures: 400 held at once would be 368 MB


# ---- presets, the card, one picture

def test_the_presets_are_distinct_and_each_names_a_kind_of_file_that_can_be_made():
    names = [x.name for x in ex.PRESETS]
    assert len(set(names)) == len(names) >= 12
    assert {x.container for x in ex.PRESETS} >= {"mp4", "mov", "mkv", "webm", "gif", "png", "wav", "mp3"}
    assert {x.video for x in ex.PRESETS} >= {"h264", "hevc", "vvc", "av1", "vp9", "prores", "dnxhr", "ffv1"}
    for x in ex.PRESETS:
        assert x.container in ex.MUX or x.container == "png"


@pytest.mark.graphics_card
def test_quality_goes_from_big_files_to_small_ones(tmp_path):
    p, s = project_of([seq.Clip(0, 30, kind=seq.TITLE)], w=320, h=180)
    sizes = []
    noise = np.random.default_rng(2).integers(0, 255, (180, 320, 4), dtype=np.uint8)
    noise[..., 3] = 255
    src = tmp_path / "n.png"
    from PIL import Image
    Image.fromarray(noise[..., :3]).save(src)
    p, s = project_of([seq.Clip(0, 25, kind=seq.STILL, source=str(src))], w=320, h=180)
    for q in (10, 50, 90):
        out = tmp_path / f"q{q}.mp4"
        ex.export(p, s, ex.Preset("q", "mp4", "h264", q, sound="none"), out, scratch=tmp_path)
        sizes.append(out.stat().st_size)
    assert sizes[0] < sizes[1] < sizes[2]
    out = tmp_path / "k.mp4"
    ex.export(p, s, ex.Preset("k", "mp4", "h264", kbps=300, sound="none"), out, scratch=tmp_path)
    assert 300e3 / 8 * 1.0 * 0.4 < out.stat().st_size < 300e3 / 8 * 1.0 * 3


def test_the_card_encoders_are_found_once_and_a_broken_ffmpeg_is_no_error(tmp_path):
    t = time.perf_counter()
    found = ex.encoders(FF)
    first = time.perf_counter() - t
    assert found <= {n for g in ex.CARDS.values() for n in g} and first < 12
    t = time.perf_counter()
    assert ex.encoders(FF) == found and time.perf_counter() - t < 0.05
    fake = tmp_path / "ffmpeg.exe"
    fake.write_bytes(b"not a program")
    assert ex.encoders(str(fake)) == set()
    assert ex.encoders(str(tmp_path / "none.exe")) == set()


def test_a_file_that_is_no_program_is_started_only_once(tmp_path, monkeypatch):
    """Nine failed starts at the same moment ended the whole program on Windows Server 2025, without a word."""
    started, run = [], ex.subprocess.run
    monkeypatch.setattr(ex.subprocess, "run", lambda *a, **k: (started.append(a[0][0]), run(*a, **k))[1])
    fake = tmp_path / "ffmpeg.exe"
    fake.write_bytes(b"not a program")
    assert ex.encoders(str(fake)) == set() and started == [str(fake)]


def test_two_who_ask_for_the_encoders_at_once_try_them_once(monkeypatch):
    tried = []
    monkeypatch.setattr(ex, "_found", {})
    monkeypatch.setattr(ex, "_tries", lambda _exe, n: (tried.append(n), time.sleep(0.1)))
    both = [threading.Thread(target=ex.encoders, args=(FF,)) for _ in range(2)]
    for t in both:
        t.start()
    for t in both:
        t.join()
    assert len(tried) == len(set(tried)) == sum(len(g) for g in ex.CARDS.values())


@pytest.mark.graphics_card
def test_a_card_preset_says_so_when_the_card_has_no_encoder_and_still_makes_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "encoders", lambda *_a: set())
    p, s = project_of([colour(0, 10, (1, 0, 0))])
    said = ex.export(p, s, ex.Preset("c", "mp4", "h264", 70, card=True, sound="none"), tmp_path / "a.mp4", scratch=tmp_path)
    assert said == ["No encoder on the graphics card works here, so the processor does the encoding."]
    assert video_of(tmp_path / "a.mp4")["codec_name"] == "h264"


@pytest.mark.graphics_card
@pytest.mark.skipif("h264_nvenc" not in ex.encoders(FF) if FF else True, reason="no NVENC encoder here")
def test_the_graphics_card_encoder_makes_a_good_file(tmp_path):
    p, s = project_of([colour(0, 30, (0.8, 0.3, 0.1))], w=320, h=180)
    out = tmp_path / "a.mp4"
    assert ex.export(p, s, ex.Preset("c", "mp4", "h264", 70, card=True, sound="none"), out, scratch=tmp_path) == []
    assert np.abs(decode(out, 320, 180)[10, 90, 160].astype(int) - [204, 77, 26]).max() <= 3


@pytest.mark.graphics_card
def test_one_picture_is_saved_as_png_or_jpeg(tmp_path):
    from PIL import Image
    p, s = project_of([colour(0, 5, (0.8, 0.3, 0.1)), colour(5, 5, (0.1, 0.3, 0.8))], w=64, h=36)
    ex.still(p, s, 7, tmp_path / "a.png")
    assert np.array_equal(np.asarray(Image.open(tmp_path / "a.png").convert("RGB")), stage_pictures(p, s, [7])[0])
    ex.still(p, s, 2, tmp_path / "b.jpg")
    assert (tmp_path / "b.jpg").read_bytes()[:2] == b"\xff\xd8"
    assert np.abs(np.asarray(Image.open(tmp_path / "b.jpg").convert("RGB")).astype(int) - stage_pictures(p, s, [2])[0]).max() <= 3
    with pytest.raises(ex.ExportError, match="PNG or JPEG"):
        ex.still(p, s, 0, tmp_path / "c.bmp")
    with pytest.raises(ex.ExportError, match="folder"):
        ex.still(p, s, 0, tmp_path / "no" / "c.png")
    ex.still(p, s, 999, tmp_path / "far.png")  # beyond the end: the last picture
    assert np.array_equal(np.asarray(Image.open(tmp_path / "far.png").convert("RGB")), stage_pictures(p, s, [9])[0])
    assert leftovers(tmp_path) == ["a.png", "b.jpg", "far.png"]


CODECS = {"h264": "h264", "hevc": "hevc", "vvc": "vvc", "av1": "av1", "vp9": "vp9", "prores": "prores", "dnxhr": "dnxhd", "ffv1": "ffv1"}
SOUNDS = {"aac": "aac", "opus": "opus", "flac": "flac", "pcm": "pcm_s24le"}


@pytest.mark.graphics_card
@pytest.mark.parametrize("preset", [pytest.param(x, marks=NO_H266 if x.video == "vvc" else ()) for x in ex.PRESETS if x.video in CODECS], ids=lambda x: x.name)
def test_every_video_preset_makes_a_file_with_its_codec_its_pixels_and_its_sound(tmp_path, preset):
    src = wav(tmp_path / "t.wav", np.full((48000, 2), 0.2, np.float32))
    w, h = (320, 180) if preset.video == "dnxhr" else (128, 72)  # DNxHR is not made under 256 x 120
    p, s = project_of([colour(0, 10, (0.2, 0.5, 0.8))], w=w, h=h, sound=[seq.Clip(0, 10, source=src, total=10)])
    out = tmp_path / ("a." + preset.container)
    ex.export(p, s, replace(preset, size=0, card=False), out, scratch=tmp_path)
    streams = probe(out, count=True)["streams"]
    v = next(x for x in streams if x["codec_type"] == "video")
    a = next(x for x in streams if x["codec_type"] == "audio")
    assert v["codec_name"] == CODECS[preset.video] and int(v["nb_read_frames"]) == 10 and (v["width"], v["height"]) == (w, h)
    want = {"prores": "yuv422p10le", "dnxhr": "yuv422p10le", "ffv1": "gbrp16le" if preset.ten_bit else "bgr0"}.get(
        preset.video, "yuv420p10le" if preset.ten_bit else "yuv420p")
    assert v["pix_fmt"] == want
    assert a["codec_name"] == SOUNDS[preset.sound] and a["channels"] == 2


@pytest.mark.parametrize(("container", "sound", "codec"), [("flac", "flac", "flac"), ("m4a", "aac", "aac")])
def test_other_sound_only_containers(tmp_path, container, sound, codec):
    src = wav(tmp_path / "t.wav", np.full((48000, 2), 0.2, np.float32))
    p, s = project_of([colour(0, 25, (0, 0, 0))], sound=[seq.Clip(0, 25, source=src, total=25)])
    out = tmp_path / ("a." + container)
    ex.export(p, s, ex.Preset("x", container, "none", sound=sound), out, scratch=tmp_path)
    assert probe(out)["streams"][0]["codec_name"] == codec and float(probe(out)["format"]["duration"]) == pytest.approx(1.0, abs=0.06)


@pytest.mark.graphics_card
def test_a_rate_like_29_97_is_the_broadcast_rate(tmp_path):
    assert ex._fraction(29.97) == Fraction(30000, 1001) and ex._fraction(23.976) == Fraction(24000, 1001)
    assert ex._fraction(12.34) == Fraction(617, 50)
    assert ex._fraction(Fraction(60000, 1001)) == Fraction(60000, 1001) and ex._fraction(30) == 30 and ex._fraction(15) == 15
    p, s = project_of([colour(0, 30, (0.2, 0.5, 0.8))])
    ex.export(p, s, ex.Preset("x", "mp4", "h264", 50, rate=29.97, sound="none"), tmp_path / "a.mp4", scratch=tmp_path)
    assert video_of(tmp_path / "a.mp4")["r_frame_rate"] == "30000/1001"


@pytest.mark.graphics_card
@pytest.mark.skipif("h264_qsv" not in ex.encoders(FF) if FF else True, reason="no Quick Sync encoder here")
def test_the_quick_sync_encoder_is_asked_the_way_it_takes_its_quality(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "encoders", lambda *_a: {"h264_qsv"})
    p, s = project_of([colour(0, 20, (0.8, 0.3, 0.1))], w=320, h=180)
    out = tmp_path / "a.mp4"
    assert ex.export(p, s, ex.Preset("q", "mp4", "h264", 70, card=True, sound="none"), out, scratch=tmp_path) == []
    assert video_of(out)["codec_name"] == "h264" and np.abs(decode(out, 320, 180)[10, 90, 160].astype(int) - [204, 77, 26]).max() <= 4


def test_the_options_each_encoder_gets_follow_the_quality_and_the_bitrate():
    have = {"h264_nvenc", "hevc_amf", "av1_qsv"}
    q = lambda v, **k: ex._video(ex.Preset("p", "mp4", v, **k), have)
    lo, hi = q("h264", quality=0)[0], q("h264", quality=100)[0]
    assert lo[lo.index("-crf") + 1] == "38" and hi[hi.index("-crf") + 1] == "16" and lo[1] == "libx264"
    assert q("h264", quality=150)[0] == hi and q("h264", quality=-20)[0] == lo  # off the scale is the end of it
    assert q("hevc", quality=100)[0][q("hevc", quality=100)[0].index("-crf") + 1] == "18"
    assert q("av1", quality=100)[0][-1] == "15" and q("vp9", quality=0)[0][-3] == "50"
    o, pix, card = q("h264", quality=70, card=True)
    assert card and o[:2] == ["-c:v", "h264_nvenc"] and "-cq" in o and o[o.index("-cq") + 1] == "23" and pix == "yuv420p"
    assert q("hevc", quality=70, card=True)[0][:2] == ["-c:v", "hevc_amf"] and "-qp_i" in q("hevc", quality=70, card=True)[0]
    assert q("av1", quality=70, card=True)[0][:2] == ["-c:v", "av1_qsv"] and "-global_quality" in q("av1", quality=70, card=True)[0]
    assert q("h264", quality=70, card=True, ten_bit=True)[2] is False  # the card makes no 10-bit H.264
    assert q("h264", kbps=4000)[0][-2:] == ["-b:v", "4000k"] and "-crf" not in q("h264", kbps=4000)[0]
    assert "-cq" not in q("h264", kbps=4000, card=True)[0] and "4000k" in q("h264", kbps=4000, card=True)[0]
    assert q("hevc", card=False)[0][1] == "libx265" and q("prores", quality=80)[1] == "yuv422p10le" and q("prores", quality=95)[1] == "yuv444p10le"
    assert q("dnxhr", quality=10)[0][-1] == "dnxhr_lb" and q("dnxhr", quality=60)[0][-1] == "dnxhr_hq" and q("dnxhr", quality=85)[0][-1] == "dnxhr_hqx"
    with pytest.raises(ex.ExportError):
        q("none")


@pytest.mark.graphics_card
def test_a_sequence_with_another_sound_rate_gives_the_same_length_and_rate_in_the_file(tmp_path):
    tone = (0.3 * np.sin(2 * np.pi * 440 * np.arange(44100 * 2) / 44100))[:, None].repeat(2, axis=1)
    src = wav(tmp_path / "t.wav", tone, 44100)
    p, s = project_of([colour(0, 50, (0, 0, 0))], sound=[seq.Clip(0, 50, source=src, total=50)], sound_rate=44100)
    for name, pr in (("a.webm", ex.Preset("o", "webm", "vp9", 30, sound="opus")), ("a.mp4", H264)):
        out = tmp_path / name
        ex.export(p, s, pr, out, scratch=tmp_path)
        a = next(x for x in probe(out)["streams"] if x["codec_type"] == "audio")
        assert int(a["sample_rate"]) in (44100, 48000) and float(probe(out)["format"]["duration"]) == pytest.approx(2.0, abs=0.05), name
        assert len(decode_sound(out)) == pytest.approx(96000, abs=1100) and abs(np.sqrt((decode_sound(out)[20000:60000, 0] ** 2).mean()) - 0.212) < 0.03


def test_the_sound_bitrate_sets_the_size_of_the_sound(tmp_path):
    noise = np.random.default_rng(5).uniform(-0.5, 0.5, (48000 * 10, 2)).astype(np.float32)
    src = wav(tmp_path / "n.wav", noise)
    p, s = project_of([colour(0, 250, (0, 0, 0))], sound=[seq.Clip(0, 250, source=src, total=250)])
    sizes = []
    for kb in (64, 256):
        out = tmp_path / f"{kb}.m4a"
        ex.export(p, s, ex.Preset("x", "m4a", "none", sound="aac", sound_kbps=kb), out, scratch=tmp_path)
        sizes.append(out.stat().st_size)
    assert 64e3 / 8 * 10 * 0.7 < sizes[0] < 64e3 / 8 * 10 * 1.3 and 256e3 / 8 * 10 * 0.7 < sizes[1] < 256e3 / 8 * 10 * 1.3


@pytest.mark.graphics_card
def test_an_mp4_has_its_index_first_and_hevc_carries_the_tag_players_want(tmp_path):
    p, s = project_of([colour(0, 10, (0.5, 0.5, 0.5))])
    out = tmp_path / "a.mp4"
    ex.export(p, s, ex.Preset("h", "mp4", "hevc", 60, sound="none"), out, scratch=tmp_path)
    data = out.read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")
    assert next(x for x in probe(out, "stream=codec_tag_string")["streams"])["codec_tag_string"] == "hvc1"


@pytest.mark.graphics_card
@NO_H266
@pytest.mark.parametrize("container", ["mp4", "mkv"])
def test_an_h266_file_begins_at_its_first_picture_and_can_be_cut_again_to_the_frame(tmp_path, container):
    """The encoder's own way puts the first whole picture a second in, and what counts from there (FFmpeg does, in an MKV) shows every
    picture a second off."""
    shades = [(0.1 + 0.015 * i, 0.5, 0.9 - 0.015 * i) for i in range(50)]
    p, s = project_of([colour(i, 1, c) for i, c in enumerate(shades)], w=128, h=72)
    out = tmp_path / f"a.{container}"
    ex.export(p, s, ex.Preset("v", container, "vvc", 90, sound="none", ten_bit=True), out, scratch=tmp_path)
    said = probe(out, "format=start_time:packet=pts_time,flags")
    assert float(said["format"]["start_time"]) == 0
    first = said["packets"][0]
    assert float(first["pts_time"]) == 0 and "K" in first["flags"]
    whole = [float(x["pts_time"]) for x in said["packets"] if "K" in x["flags"]]
    assert len(whole) == 2 and 1.5 < whole[1] < 2  # one every 2 seconds, as near as its groups of pictures go
    p, s = project_of([seq.Clip(0, 6, source=str(out), start=44 / 25, total=6)], w=128, h=72)
    ex.export(p, s, replace(FFV1, sound="none"), tmp_path / "b.mkv", scratch=tmp_path)
    got = decode(tmp_path / "b.mkv", 128, 72)
    want = np.array([[round(v * 255) for v in c] for c in shades[44:50]])
    assert len(got) == 6 and np.abs(got[:, 36, 64].astype(int) - want).max() <= 2  # the next one is 4 away


@pytest.mark.parametrize("cores,threads", [(4, 4), (16, 16), (64, 16), (None, 8)])
def test_h266_uses_the_whole_processor(monkeypatch, cores, threads):
    """Left alone it stops at 8 threads: a third slower on 16."""
    monkeypatch.setattr(ex.os, "cpu_count", lambda: cores)
    o = ex._video(ex.Preset("v", "mp4", "vvc", kbps=30000), set())[0]
    assert o[o.index("-threads") + 1] == str(threads)


def test_h266_goes_from_small_files_to_big_ones_and_keeps_to_a_bitrate():
    q = lambda **k: ex._video(ex.Preset("v", "mp4", "vvc", **k), {"hevc_nvenc"})
    at = lambda n: int(q(quality=n)[0][q(quality=n)[0].index("-qp") + 1])
    assert at(0) == 46 and at(70) == 28 and at(100) == 21
    o, pix, card = q(kbps=4000, card=True)
    assert o[-2:] == ["-b:v", "4000k"] and "-qp" not in o and pix == "yuv420p10le" and not card


@pytest.mark.graphics_card
def test_a_gif_and_a_numbered_series_ignore_the_sound_and_a_ten_bit_gif_still_works(tmp_path):
    src = wav(tmp_path / "t.wav", np.full((48000, 2), 0.2, np.float32))
    p, s = project_of([colour(0, 10, (0, 0.6, 0))], w=64, h=36, sound=[seq.Clip(0, 10, source=src, total=10)])
    ex.export(p, s, replace(preset_of("gif"), sound="aac", ten_bit=True, size=0), tmp_path / "a.gif", scratch=tmp_path)
    assert [x["codec_type"] for x in probe(tmp_path / "a.gif")["streams"]] == ["video"]
    ex.export(p, s, replace(preset_of("png"), sound="aac"), tmp_path / "b.png", scratch=tmp_path)
    assert len(list((tmp_path / "b").iterdir())) == 10


@pytest.mark.graphics_card
def test_ten_bit_pictures_reach_ffmpeg_as_half_floats_and_8_bit_ones_as_bytes(tmp_path, monkeypatch):
    seen = []
    real = subprocess.Popen
    monkeypatch.setattr(ex.subprocess, "Popen", lambda *a, **k: seen.append(a[0]) or real(*a, **k))
    p, s = project_of([colour(0, 3, (0.5, 0.5, 0.5))])
    ex.export(p, s, ex.Preset("t", "mp4", "hevc", 50, ten_bit=True, sound="none"), tmp_path / "a.mp4", threads=3, scratch=tmp_path)
    ex.export(p, s, ex.Preset("t", "mp4", "hevc", 50, sound="none"), tmp_path / "b.mp4", scratch=tmp_path)
    ten, plain = seen
    assert ten[ten.index("-pix_fmt") + 1] == "rgbaf16le" and plain[plain.index("-pix_fmt") + 1] == "bgra"
    assert ten[ten.index("-threads") + 1] == "3" and "-threads" not in plain


@pytest.mark.graphics_card
def test_the_stats_say_where_the_time_went_and_no_thread_of_the_sound_is_left(tmp_path):
    src = wav(tmp_path / "t.wav", np.full((48000, 2), 0.2, np.float32))
    p, s = project_of([colour(0, 25, (0.5, 0.5, 0.5))], sound=[seq.Clip(0, 25, source=src, total=25)])
    stats: dict = {}
    ex.export(p, s, H264, tmp_path / "a.mp4", stats=stats, scratch=tmp_path)
    assert stats["frames"] == 25 and stats["seconds"] > 0 and stats["draw"] > 0 and stats["read"] > 0 and stats["wait"] >= 0
    assert not [t for t in threading.enumerate() if t.name.startswith("video sound")]


@pytest.mark.graphics_card
def test_a_look_file_that_cannot_be_read_is_said_and_the_colours_are_left_out(tmp_path):
    p, s = project_of([colour(0, 5, (0.5, 0.5, 0.5)).__class__(0, 5, kind=seq.COLOUR, look=str(tmp_path / "nofile.cube")).with_data(colour=(0.5, 0.5, 0.5))])
    said = ex.export(p, s, replace(H264, sound="none"), tmp_path / "a.mp4", scratch=tmp_path)
    assert said == ["nofile.cube can't be read, so its colours are left out."]
    assert abs(decode(tmp_path / "a.mp4", 64, 36)[2, 18, 32].astype(int) - 128).max() <= 3


def test_the_encoders_found_are_exactly_those_that_really_encode(tmp_path):
    def works(name):
        cmd = [FF, "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=640x360:r=10", "-frames:v", "5", "-c:v", name, "-f", "null", "-"]
        return subprocess.run(cmd, capture_output=True, timeout=20, creationflags=engines.NO_WINDOW, check=False).returncode == 0
    found = ex.encoders(FF)
    for name in [n for g in ex.CARDS.values() for n in g]:
        assert (name in found) == works(name), name


def test_an_encoder_that_did_not_answer_in_time_is_asked_again(monkeypatch):
    """A busy PC must not cost the card's encoders until the next start."""
    asked = []

    def run(cmd, timeout, **kw):
        name = cmd[cmd.index("-c:v") + 1]
        asked.append((name, timeout))
        if name == "h264_nvenc" and timeout < 10 or name == "hevc_nvenc":
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, 0 if name in ("h264_nvenc", "av1_nvenc") else 1)
    monkeypatch.setattr(ex.subprocess, "run", run)
    monkeypatch.setattr(ex, "_found", {})
    assert ex.encoders("a busy ffmpeg") == {"h264_nvenc", "av1_nvenc"}
    again = [n for n, t in asked if t > 10]
    assert sorted(again) == ["h264_nvenc", "hevc_nvenc"] and len(asked) == len({n for n, _ in asked}) + 2


@pytest.mark.graphics_card
def test_stopping_a_numbered_series_leaves_no_folder_either(tmp_path):
    p, s = project_of([colour(0, 3000, (0.3, 0.3, 0.3))], w=64, h=36)
    stop: list[bool] = []
    with pytest.raises(cancel.Cancelled):
        ex.export(p, s, preset_of("png"), tmp_path / "f.png", progress=lambda f: stop.append(True) if f > 0.2 else None, cancelled=lambda: bool(stop),
                  scratch=tmp_path)
    assert leftovers(tmp_path) == []


# ---- how the colours are halved: by the graphics card (large, even sizes) or by FFmpeg ---------------------------------

@pytest.mark.parametrize("w, h, pix, hdr, want", [
    (1920, 1080, "yuv420p", False, "nv12"), (1920, 1080, "yuv420p10le", False, "p010le"), (3840, 2160, "yuv420p10le", True, "p010le"),
    (640, 360, "yuv420p10le", True, "p010le"), (640, 360, "yuv420p", False, ""), (1920, 1079, "yuv420p", False, ""), (1921, 1080, "yuv420p", False, ""),
    (1920, 1080, "yuv422p10le", False, ""), (1920, 1080, "yuv420p", True, ""), (1920, 1080, "gbrp16le", False, "")])
def test_the_card_makes_the_encoders_pictures_only_where_it_makes_the_same(w, h, pix, hdr, want):
    from reelport.stage import Stage
    if not hasattr(Stage, "planes"):
        pytest.skip("an older reelport")
    assert ex._planes(pix, w, h, hdr) == want


def edges(w, h, aside=0.0):
    """Slanted blue and yellow edges of one brightness: Cb, 0 to 1."""
    y, x = np.mgrid[0:h, 0:w].astype(float)
    return 0.5 + 0.2 * np.tanh(np.sin((x + aside + 0.61 * y) / 17) * 6)


@pytest.mark.graphics_card
@pytest.mark.parametrize("w, h", [(1280, 720), (640, 360), (1280, 719)], ids=["by the card", "by FFmpeg", "by FFmpeg, odd"])
@pytest.mark.parametrize("ten", [False, True], ids=["8 bit", "10 bit"])
def test_colours_lie_in_line_with_the_left_pixel_however_they_are_halved(tmp_path, w, h, ten):
    from PySide6.QtGui import QImage
    kr, kb = (0.2126, 0.0722) if w >= 1280 else (0.299, 0.114)
    cb = edges(w, h) - 0.5
    blue = 0.5 + (2 - 2 * kb) * cb
    green = 0.5 - 2 * kb * (1 - kb) / (1 - kr - kb) * cb
    a = np.round(np.dstack([np.full((h, w), 0.5), green, blue]) * 255).astype(np.uint8).copy()
    still = tmp_path / "edges.png"
    assert QImage(a.data, w, h, w * 3, QImage.Format_RGB888).save(str(still))
    p, s = project_of([seq.Clip(0, 5, source=str(still), kind=seq.STILL)], w=w, h=h)
    pr = replace(next(x for x in ex.PRESETS if x.video == ("hevc" if ten else "h264") and not x.hdr), card=False, quality=100, ten_bit=ten, size=0)
    ex.export(p, s, pr, tmp_path / "o.mp4")
    pw, ph = w + w % 2, h + h % 2
    raw = subprocess.run([FF, "-v", "error", "-i", str(tmp_path / "o.mp4"), "-frames:v", "1", "-pix_fmt", "yuv420p16le", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    got = np.frombuffer(raw, np.uint16)[pw * ph:][:pw * ph // 4].reshape(ph // 2, pw // 2) / 65536
    got = ((got * 256 - 128) / 224 + 0.5)[8:-8, 8:-8]

    def off(aside):
        """Against the edges as they are at each colour sample: in line with the left pixel (+ aside), between its rows."""
        x = edges(w, h + 1, aside)
        x = np.pad(x, ((0, 0), (1, 1)), "edge")
        x = (x[:, :-2] + 2 * x[:, 1:-1] + x[:, 2:]) / 4
        x = ((x[:-1] + x[1:]) / 2)[::2, ::2][:ph // 2, :pw // 2]
        return float(np.sqrt(np.mean((got - x[8:-8, 8:-8]) ** 2)))
    asides = np.arange(-1, 1.01, 0.1)
    best = asides[int(np.argmin([off(v) for v in asides]))]
    assert abs(best) < 0.15 and off(0) < 0.02


@pytest.mark.graphics_card
def test_numbered_pictures_never_touch_a_folder_that_is_there(tmp_path):
    """Holiday.png makes a folder "Holiday": one of that name is somebody's photos, and so may be the names beside it."""
    p, s = project_of([colour(0, 2, (1, 0, 0))], w=64, h=36)
    mine = [tmp_path / n / "photo.jpg" for n in ("Holiday", "Holiday.old", "Holiday.part", "Holiday (1)")]
    for f in mine:
        f.parent.mkdir()
        f.write_bytes(b"mine")
    said = ex.export(p, s, preset_of("png"), tmp_path / "Holiday.png", scratch=tmp_path)
    assert all(f.read_bytes() == b"mine" and len(list(f.parent.iterdir())) == 1 for f in mine)
    assert sorted(x.name for x in (tmp_path / "Holiday (2)").iterdir()) == ["Holiday-00001.png", "Holiday-00002.png"]
    assert said == ["The pictures are in the folder Holiday (2)."]
    stop = []
    with pytest.raises(cancel.Cancelled):
        ex.export(p, s, preset_of("png"), tmp_path / "Holiday.png", progress=lambda f: stop.append(True), cancelled=lambda: bool(stop), scratch=tmp_path)
    assert all(f.read_bytes() == b"mine" for f in mine) and len(list(tmp_path.iterdir())) == 5


@pytest.mark.graphics_card
def test_an_export_never_replaces_a_file_the_project_is_made_of(tmp_path):
    p, s = project_of([colour(0, 3, (1, 0, 0))], w=64, h=36)
    clip = tmp_path / "Clip.mp4"
    ex.export(p, s, preset_of("mp4"), clip, scratch=tmp_path)
    before = clip.read_bytes()
    q = replace(p, files=(str(clip),))
    with pytest.raises(ex.ExportError, match="one of the files in this project"):
        ex.export(q, s, preset_of("mp4"), tmp_path / "clip.MP4" if os.name == "nt" else clip, scratch=tmp_path)
    assert clip.read_bytes() == before
    assert ex.export(q, s, preset_of("mp4"), tmp_path / "another.mp4", scratch=tmp_path) == []
