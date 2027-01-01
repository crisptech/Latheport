"""M10 stage 10b5. reelport's probe stands in for ffprobe where nothing is timed: media.probe(quick=True) takes
reelport's facts when it reads every one (the size, the pixel format and matrix as ffprobe names them, the sound's
rate), so a plain conversion runs no ffprobe (about 40 ms each); anything reelport can't read, or a codec whose
headers it doesn't read, goes to ffprobe as before, and the conversion comes out the same file. The editor's probe
now takes reelport's facts for files it doesn't decode (DNxHR, PNG or QuickTime RLE in MOV, Theora) instead of
asking ffprobe, with the same length. Every check has a control that must fail."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from latheport import engines, pipeline
from latheport.converters import media

FFMPEG = engines.find("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="FFmpeg isn't installed")
Q = ["-hide_banner", "-loglevel", "error", "-y", "-nostdin"]
X = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]


def _reelport_reads() -> bool:
    try:
        import reelport
        reelport.api_version()
        return hasattr(reelport, "probe")
    except (ImportError, OSError, RuntimeError):
        return False


needs_reelport = pytest.mark.skipif(not _reelport_reads(), reason="reelport isn't here")
SRC = ["-f", "lavfi", "-i", "testsrc2=size={size}:rate=30:duration=0.5"]
SINE = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate={rate}:duration=0.5"]
# name: (size, sound rate or 0, codec options, extension)
FILES = {
    "hd": ("1280x720", 44100, [*X], "mp4"),
    "sd709": ("640x360", 48000, [*X, "-colorspace", "bt709"], "mkv"),
    "disagree": ("1280x720", 0, [*X, "-colorspace", "smpte170m", "-x264-params", "colormatrix=bt709", "-movflags",
                                  "+write_colr"], "mov"),
    "turned": ("1024x576", 0, [*X], "mp4"),
    "rgb": ("640x360", 0, ["-c:v", "libx264rgb", "-preset", "veryfast"], "mkv"),
    "vp9": ("640x360", 48000, ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus"],
            "webm"),
    "mpeg4": ("640x360", 44100, ["-c:v", "mpeg4", "-q:v", "3", "-c:a", "libmp3lame"], "avi"),
    "theora": ("640x360", 48000, ["-c:v", "libtheora", "-c:a", "libvorbis"], "ogv"),
    "aac96": ("640x360", 96000, [*X], "mp4"),
    "prores": ("640x360", 0, ["-c:v", "prores_ks", "-profile:v", "0"], "mov"),
    "dnxhr": ("640x360", 0, ["-c:v", "dnxhd", "-profile:v", "dnxhr_lb", "-pix_fmt", "yuv422p"], "mov"),
    "png": ("640x360", 0, ["-c:v", "png", "-pix_fmt", "rgb24"], "mov"),
    "qtrle": ("640x360", 0, ["-c:v", "qtrle"], "mov"),
}
NOT_READ = {"dnxhr"}  # reelport doesn't read DNxHR's headers: no pixel format, so ffprobe answers


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    d = tmp_path_factory.mktemp("quick")
    out = {}
    for name, (size, rate, codec, ext) in FILES.items():
        p = d / f"{name}.{ext}"
        sound = [a.format(rate=rate) for a in SINE] if rate else []
        subprocess.run([FFMPEG, *Q, *[a.format(size=size) for a in SRC], *sound, *codec, "-shortest", str(p)],
                       check=True, creationflags=engines.NO_WINDOW)
        if name == "turned":
            t = d / "turned-t.mp4"
            subprocess.run([FFMPEG, *Q, "-display_rotation", "90", "-i", str(p), "-c", "copy", str(t)], check=True,
                           creationflags=engines.NO_WINDOW)
            p.unlink()
            t.rename(p)
        out[name] = p
    return out


@pytest.fixture
def ffprobe_runs(monkeypatch):
    """How many times ffprobe runs (media's subprocess.run with ffprobe as the program)."""
    runs = []
    real = subprocess.run

    def counted(cmd, *a, **k):
        if isinstance(cmd, (list, tuple)) and Path(str(cmd[0])).stem.lower() == "ffprobe":
            runs.append(cmd)
        return real(cmd, *a, **k)
    monkeypatch.setattr(media.subprocess, "run", counted)
    return runs


@needs_ffmpeg
@needs_reelport
@pytest.mark.parametrize("name", list(FILES))
def test_quick_probe_gives_ffprobes_facts_without_ffprobe(files, ffprobe_runs, name):
    """Every fact the same as ffprobe's (the length to 2 ms; the sound's channels and start are only ffprobe's) and
    ffprobe not run, for each file reelport reads; for one whose headers it doesn't read (DNxHR) ffprobe runs once,
    the control that the count sees it."""
    slow = media.probe(files[name])
    assert len(ffprobe_runs) == 1
    quick = media.probe(files[name], quick=True)
    assert len(ffprobe_runs) == (2 if name in NOT_READ else 1), name
    assert abs(quick.pop("duration") - slow.pop("duration")) <= 0.002
    if name not in NOT_READ:
        assert slow.pop("channels") == bool(slow["audio"]) and slow.pop("late", 0.0) < 0.1
    assert quick == slow, name


@needs_ffmpeg
@needs_reelport
def test_quick_probe_falls_back_when_reelport_cant_say(files, ffprobe_runs, monkeypatch):
    """reelport failing to read the file, or a track without the facts (the old DLL's JSON: no pixel format, a size
    of 0x0, no video track in a video file, a sound without a rate): ffprobe answers, the facts as its."""
    import reelport
    real = reelport.probe
    slow = media.probe(files["hd"])

    def old(path, drop=("pix_fmt", "color_space")):
        m = real(path)
        for t in m["tracks"]:
            for k in drop:
                t.pop(k, None)
        return m
    cases = [lambda p: (_ for _ in ()).throw(reelport.ReelportError(reelport.Code.IO, "can't")), old,
             lambda p: {**real(p), "tracks": [dict(t, width=0) for t in real(p)["tracks"]]},
             lambda p: {**real(p), "tracks": [t for t in real(p)["tracks"] if t["kind"] != "video"]},
             lambda p: {**real(p), "tracks": [dict(t, rate=0) for t in real(p)["tracks"]]}]
    for i, fake in enumerate(cases):
        monkeypatch.setattr(reelport, "probe", fake)
        before = len(ffprobe_runs)
        assert media.probe(files["hd"], quick=True) == slow, i
        assert len(ffprobe_runs) == before + 1, i
    # control: reelport as it is answers alone
    monkeypatch.setattr(reelport, "probe", real)
    before = len(ffprobe_runs)
    media.probe(files["hd"], quick=True)
    assert len(ffprobe_runs) == before


@needs_ffmpeg
@needs_reelport
@pytest.mark.parametrize("name", ["hd", "sd709", "disagree", "turned", "vp9", "mpeg4", "rgb", "png"])
def test_a_plain_conversion_runs_no_ffprobe_and_comes_out_the_same(files, tmp_path, ffprobe_runs, monkeypatch, name):
    """A plain conversion to MP4: no ffprobe, and the same file as with ffprobe's facts (reelport_streams declining).
    Control: a cut (Start at) times the result, so it still asks ffprobe."""
    quick = pipeline.convert(files[name], "mp4", tmp_path / "q", options={})
    assert ffprobe_runs == []
    with monkeypatch.context() as m:
        m.setattr(media, "reelport_streams", lambda src: None)
        slow = pipeline.convert(files[name], "mp4", tmp_path / "s", options={})
    assert len(ffprobe_runs) == 1
    assert hashlib.md5(quick.read_bytes()).digest() == hashlib.md5(slow.read_bytes()).digest(), name
    pipeline.convert(files[name], "mp4", tmp_path / "c", options={"start": "0.1"})
    assert len(ffprobe_runs) == 2


def _old_json(path, real):
    """What the DLL before 10b5 said: no pixel format or matrix, 0x0 for codecs it doesn't decode, no Theora track,
    a 96 kHz sound's rate as 48000."""
    m = real(path)
    tracks = []
    for t in m["tracks"]:
        t = {k: v for k, v in t.items() if k not in ("pix_fmt", "color_space")}
        if t["kind"] == "video" and t["codec"] == "Theora":
            continue
        if t["kind"] == "video" and not t["playable"] and t["codec"] in ("AVdh", "png?", "rle?"):
            t.update(width=0, height=0)
        if t["kind"] == "sound" and t["rate"] == 96000:
            t["rate"] = 48000
        tracks.append(t)
    return {**m, "tracks": tracks}


@needs_ffmpeg
@needs_reelport
@pytest.mark.parametrize("name", ["dnxhr", "png", "qtrle", "theora", "aac96"])
def test_the_editors_probe_takes_reelports_facts_for_files_it_doesnt_decode(files, monkeypatch, name):
    """The editor's probe (playback.probe) on files whose fields reelport had wrong: before, a size of 0x0 or no
    video track sent it to ffprobe (media.probe) and a 96 kHz sound read 48000; now reelport's facts stand, with
    ffprobe's length and size, and the file still plays through FFmpeg (engine). Control: the old DLL's answer
    (_old_json) sends the size and track cases back to ffprobe, and gives the wrong rate."""
    import reelport

    from latheport.editor import playback
    real_rp, real_probe = reelport.probe, media.probe
    slow = real_probe(files[name])
    calls = []
    monkeypatch.setattr(media, "probe", lambda src, **kw: calls.append(src) or real_probe(src, **kw))
    playback._probed.clear()
    got = playback.probe(files[name])
    assert calls == [], name
    assert abs(got["duration"] - slow["duration"]) <= 0.002
    assert (got["width"], got["height"], got["audio"], got["rate"]) == (slow["width"], slow["height"], slow["audio"],
                                                                         slow["rate"]), name
    assert got["engine"] == ("reelport" if name == "aac96" else "ffmpeg")
    # control: the DLL before
    monkeypatch.setattr(reelport, "probe", lambda p: _old_json(p, real_rp))
    playback._probed.clear()
    old = playback.probe(files[name])
    playback._probed.clear()
    if name == "aac96":
        assert calls == [] and old["rate"] == 48000 != slow["rate"]
    else:
        assert calls == [files[name]] and old["engine"] == "ffmpeg"


def test_reelport_streams_reads_the_json_in_ffprobes_shape(monkeypatch, tmp_path):
    """The conversion from reelport's JSON to ffprobe's stream shape, on made-up answers: the turn, the fps, a sound;
    and None for each missing fact (the controls)."""
    import reelport
    video = {"kind": "video", "width": 1024, "height": 576, "fps": 29.97, "rotation": -90, "pix_fmt": "yuv420p",
             "color_space": "unknown"}
    sound = {"kind": "sound", "rate": 44100}
    src = tmp_path / "a.mp4"
    monkeypatch.setattr(reelport, "probe", lambda p: {"duration": 2.5, "tracks": [video, sound]})
    duration, streams = media.reelport_streams(src)
    facts = media._facts(duration, streams)
    assert (facts["width"], facts["height"], round(facts["fps"], 2), facts["rate"], facts["audio"]) == (576, 1024, 29.97,
                                                                                                      44100, True)
    assert facts["colours"] == {"own": "bt601", "named": False, "hd": False} and facts["rgb"] is False
    for k in ("pix_fmt", "color_space", "width"):
        monkeypatch.setattr(reelport, "probe", lambda p, k=k: {"duration": 1, "tracks": [dict(video, **{k: ""})]})
        assert media.reelport_streams(src) is None, k
    monkeypatch.setattr(reelport, "probe", lambda p: {"duration": 1, "tracks": [sound]})
    assert media.reelport_streams(src) is None  # a video file with no video track
    assert media.reelport_streams(tmp_path / "a.mp3") is not None  # a sound file may have none
    assert json.loads(json.dumps(streams))  # plain data
