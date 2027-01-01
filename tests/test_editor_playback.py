"""The editor's video path since M10 stage 10b: reelport's frames for the host, FFmpeg for what reelport can't play,
the colours of paused stills, the early graphics device, and exact seeks, steps and stops through the editor's own
Playback. Every check has a control that must fail."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from latheport import engines
from latheport.editor import playback

from .conftest import needs

playback.SOUND = False  # no speakers needed (or heard)
needs_reelport = pytest.mark.skipif(playback._reelport() is None, reason="reelport (frames for the host) not here")
ROOT = Path(__file__).resolve().parents[1]
FPS = 30
BAND = 0.25  # the frame number's band: the top quarter


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture(autouse=True)
def fresh_facts():
    playback._probed.clear()
    playback._matrices.clear()
    yield
    playback._probed.clear()
    playback._matrices.clear()


def _ffmpeg(*args) -> None:
    subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def _coded(path: Path, size=(640, 360), seconds=4, keyint=30, codec=None) -> Path:
    """A video whose frame number is in 16 black and white blocks along its top quarter (block k white: bit k),
    30 fps, a keyframe every `keyint` frames, 2 B-frames (H.264; `codec`: other encoder options); no colour matrix
    named."""
    w, h = size
    col, band = w // 16, h // 4
    code = (f"[1]format=gray,geq=lum='255*bitand(floor(N/pow(2\\,floor(X/{col})))\\,1)'[code];"
            f"[0][code]overlay=0:0:shortest=1,format=yuv420p[v]")
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={w}x{h}:r={FPS}:d={seconds}", "-f", "lavfi",
            "-i", f"color=c=black:s={w}x{band}:r={FPS}:d={seconds}", "-filter_complex", code, "-map", "[v]",
            *(codec or ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-bf", "2",
                        "-x264-params", f"keyint={keyint}:min-keyint={keyint}:scenecut=0"]), str(path))
    return path


def _clip(path: Path, size: str, *extra: str) -> Path:
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate={FPS}", "-t", "3", "-pix_fmt", "yuv420p", *extra, str(path))
    return path


def _number(image) -> int:
    """The frame number read off a QImage of a coded video."""
    w, h = image.width(), image.height()
    y = int(h * BAND / 2)
    v = 0
    for k in range(16):
        p = image.pixel(min(w - 1, int((k + 0.5) * w / 16)), y)
        if ((p >> 16) & 255) + ((p >> 8) & 255) + (p & 255) > 384:
            v |= 1 << k
    return v


def _pump(app, until, seconds=8.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if until():
            return True
        app.processEvents()
        time.sleep(0.002)
    return until()


def _settle(app, seconds: float) -> None:
    _pump(app, lambda: False, seconds)


class Watch:
    """A Playback and every frame it hands over: (number or -1, seconds, QImage)."""
    def __init__(self, app, path: Path, engine: str | None = None, coded: bool = True, size=None, start: float = 0.0):
        self.app = app
        self.pb = playback.Playback(path, engine=engine, start=start)
        self.frames: list = []
        self.coded = coded
        self.pb.frame.connect(lambda img, t: self.frames.append((_number(img) if self.coded else -1, t, img)))
        if size:
            self.pb.set_size(*size)
        assert _pump(app, lambda: self.frames), "no first frame"
        _settle(app, 0.3)

    def after(self, k: int, want: int, seconds=6.0) -> list:
        """Frames after index k, waited for until the last is frame `want` and nothing new comes for 0.3 s."""
        _pump(self.app, lambda: len(self.frames) > k and self.frames[-1][0] == want, seconds)
        _settle(self.app, 0.3)
        return self.frames[k:]

    def close(self) -> None:
        self.pb.close()


# ---------------------------------------------------------------- which engine plays what, and the way back

@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if not engines.find("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("playback")
    return {
        "coded": _coded(d / "coded.mp4"),
        "h264": _clip(d / "h264.mp4", "640x360", "-c:v", "libx264", "-preset", "veryfast"),
        # reelport reads the MP4 but does not decode MPEG-4 Part 2 pictures
        "mpeg4": _clip(d / "mpeg4.mp4", "640x360", "-c:v", "mpeg4", "-q:v", "3"),
        # reelport can't read ASF at all (RP_E_IO)
        "wmv": _clip(d / "wmv.wmv", "640x360", "-c:v", "wmv2"),
        "hd": _clip(d / "hd.mp4", "1280x720", "-c:v", "libx264", "-preset", "veryfast"),
        "sd": _clip(d / "sd.mp4", "640x360", "-c:v", "libx264", "-preset", "veryfast"),
        # the matrix named (BT.601 at 720 lines): it keeps it
        "hd601": _clip(d / "hd601.mp4", "1280x720", "-c:v", "libx264", "-preset", "veryfast", "-colorspace", "bt470bg",
                       "-color_primaries", "bt470bg", "-color_trc", "smpte170m"),
        # HD by its width alone (BT.709; reelport's renderer once said BT.601 under 720 lines), and SD at 576 lines
        "w544": _clip(d / "w544.mp4", "1280x544", "-c:v", "libx264", "-preset", "veryfast"),
        "w576": _clip(d / "w576.mp4", "1024x576", "-c:v", "libx264", "-preset", "veryfast"),
    }


@needs("ffmpeg")
@needs_reelport
def test_files_reelport_cannot_play_go_to_ffmpeg_and_the_control_stays_on_reelport(app, media):
    got = {k: playback.probe(media[k]) for k in ("h264", "mpeg4", "wmv")}
    assert got["h264"]["engine"] == "reelport"           # the control: a file reelport plays
    assert got["mpeg4"]["engine"] == "ffmpeg"            # read, its picture not decoded
    assert got["wmv"]["engine"] == "ffmpeg"              # not read at all: ffprobe's facts
    for k, facts in got.items():  # the facts are the same either way
        assert (facts["width"], facts["height"]) == (640, 360) and abs(facts["duration"] - 3.0) < 0.1, (k, facts)
    for k, engine in (("h264", "reelport"), ("mpeg4", "ffmpeg"), ("wmv", "ffmpeg")):
        w = Watch(app, media[k], coded=False, size=(640, 360))
        try:
            assert w.pb.engine == engine and isinstance(w.pb.inner, playback.ReelportPlayback if engine == "reelport"
                                                        else playback.FFmpegPlayback), k
            assert not w.pb.fell_back and w.frames[-1][2].width() == 640, (k, [f[2].width() for f in w.frames])
        finally:
            w.close()
    # the timeline's pictures: reelport's for the control, FFmpeg's for the others, 24 of them each way
    for k, engine in (("h264", "reelport"), ("mpeg4", "ffmpeg"), ("wmv", "ffmpeg")):
        pictures, who = playback.strip_pictures(media[k], 3.0, (640, 360))
        assert who == engine and len(pictures) == 24 and pictures[0].height == playback.THUMB_TALL, (k, who, len(pictures))


@needs("ffmpeg")
@needs_reelport
def test_reelport_failing_on_a_file_hands_it_to_ffmpeg_with_nothing_different_to_see(app, media):
    import numpy as np
    # told to use reelport on a file it can't decode: it fails after opening, and FFmpeg takes over
    w = Watch(app, media["mpeg4"], engine="reelport", coded=False)
    try:
        assert w.pb.fell_back and w.pb.engine == "ffmpeg" and isinstance(w.pb.inner, playback.FFmpegPlayback)
        seen = w.frames[-1][2]
    finally:
        w.close()
    plain = Watch(app, media["mpeg4"], engine="ffmpeg", coded=False)  # the FFmpeg path as it always was
    try:
        ref = plain.frames[-1][2]
    finally:
        plain.close()

    def arr(img):
        img = img.convertToFormat(img.Format.Format_RGB888)
        return np.frombuffer(bytes(img.constBits()), np.uint8)[: img.width() * img.height() * 3].astype(np.int16)
    assert seen.size() == ref.size() and np.abs(arr(seen) - arr(ref)).mean() < 1.0
    # the control: a file reelport plays does not fall back
    c = Watch(app, media["h264"], engine="reelport", coded=False)
    try:
        assert not c.pb.fell_back and c.pb.engine == "reelport"
    finally:
        c.close()


@needs("ffmpeg")
def test_ffmpeg_can_be_asked_for_everything(app, media, monkeypatch):
    monkeypatch.setattr(playback, "ENGINE", "ffmpeg")
    assert playback.probe(media["h264"])["engine"] == "ffmpeg"
    assert playback.strip_pictures(media["h264"], 3.0, (640, 360))[1] == "ffmpeg"
    w = Watch(app, media["h264"], coded=False)
    try:
        assert w.pb.engine == "ffmpeg" and isinstance(w.pb.inner, playback.FFmpegPlayback)
    finally:
        w.close()


# ---------------------------------------------------------------- colours: a paused still matches the playing frame

def _psnr(a, b) -> float:
    import numpy as np
    mse = float(((a.astype(np.float64) - b.astype(np.float64)) ** 2).mean())
    return 99.0 if mse == 0 else 10 * np.log10(255 ** 2 / mse)


def _rgb(img):
    import numpy as np
    img = img.convertToFormat(img.Format.Format_RGB888)
    row = img.bytesPerLine()
    a = np.frombuffer(bytes(img.constBits()), np.uint8)[: row * img.height()].reshape(img.height(), row)
    return a[:, : img.width() * 3].reshape(img.height(), img.width(), 3)


@needs("ffmpeg")
@needs_reelport
@pytest.mark.parametrize("kind", ["hd", "sd", "hd601", "w544", "w576"])
def test_a_paused_still_has_the_playing_frames_colours(app, media, kind):
    import numpy as np
    path = media[kind]
    size = {"sd": (640, 360), "w544": (1280, 544), "w576": (1024, 576)}.get(kind, (1280, 720))
    t = 45 / FPS
    w = Watch(app, path, coded=False, size=size)
    try:
        k = len(w.frames)
        w.pb.seek(t)
        assert _pump(app, lambda: len(w.frames) > k and abs(w.frames[-1][1] - t) < 0.5 / FPS)
        _settle(app, 0.3)
        live = _rgb(w.frames[-1][2])
        assert live.shape[:2] == (size[1], size[0])
    finally:
        w.close()
    assert w.pb.engine == "reelport"
    matrix = playback.player_matrix(path, "reelport")
    assert matrix == {"hd": "bt709", "sd": "", "hd601": "", "w544": "bt709", "w576": ""}[kind]  # only untagged HD
    still = np.asarray(playback.still(path, t, {}, size, matrix))
    later = np.asarray(playback.still(path, t + 30 / FPS, {}, size, matrix))
    other = np.asarray(playback.still(path, t, {}, size, "" if matrix else "bt709"))  # the other matrix
    match, ctl_later, ctl_other = _psnr(live, still), _psnr(live, later), _psnr(live, other)
    # here: match 32.3 (HD), 29.5 (SD, the chroma's upsampling shows more), 31.7 (HD, BT.601 named); frame N + 30
    # 14 to 17; the other matrix 23.4 to 23.7
    assert match >= 28, (kind, match)
    assert ctl_later < match - 6, (kind, match, ctl_later)   # frame N + 30 must score clearly lower
    if kind == "hd601":
        # a named BT.601: FFmpeg's own reading is right, BT.709 forced is wrong
        assert ctl_other < match - 4, (kind, match, ctl_other)
    else:
        # untagged: HD's old BT.601 still, and SD read as BT.709, both clearly lower
        assert ctl_other < match - 4, (kind, match, ctl_other)


@needs("ffmpeg")
def test_ffmpegs_matrix_is_named_only_for_untagged_hd(media):
    assert playback.ffmpeg_matrix(media["hd"]) == "bt709"
    assert playback.ffmpeg_matrix(media["w544"]) == "bt709"  # 1280 wide: HD, though under 720 lines
    assert playback.ffmpeg_matrix(media["sd"]) == ""        # SD: FFmpeg's BT.601 is right
    assert playback.ffmpeg_matrix(media["w576"]) == ""      # under 1280 wide and 576 lines: SD
    assert playback.ffmpeg_matrix(media["hd601"]) == ""     # named: FFmpeg reads the name
    assert playback.player_matrix(media["hd"], "ffmpeg") == ""  # FFmpeg plays it: FFmpeg's colours throughout
    assert playback.colour_filters("bt709") == ["setparams=colorspace=bt709"] and playback.colour_filters("") == []


@needs("ffmpeg")
@needs_reelport
def test_saved_frames_and_the_first_picture_take_the_players_colours(app, media, tmp_path):
    import shutil

    import numpy as np
    from PIL import Image

    from latheport.editor import frames
    path = tmp_path / "hd.mp4"
    shutil.copy(media["hd"], path)
    out = playback.save_frame(path, 1.0, {}, playback.player_matrix(path, "reelport"))
    old = playback.save_frame(path, 1.0, {}, "")
    w = Watch(app, path, coded=False, size=(1280, 720))
    try:
        k = len(w.frames)
        w.pb.seek(1.0)
        assert _pump(app, lambda: len(w.frames) > k and abs(w.frames[-1][1] - 1.0) < 0.5 / FPS)
        _settle(app, 0.3)
        live = _rgb(w.frames[-1][2])
    finally:
        w.close()
    with Image.open(out) as a, Image.open(old) as b:
        saved, before = np.asarray(a.convert("RGB")), np.asarray(b.convert("RGB"))
    assert _psnr(live, saved) >= 28 and _psnr(live, before) < _psnr(live, saved) - 4
    first = frames.load_frame(path, "mp4")  # the stage's first picture, at 1.0 s
    assert first is not None and (first.width, first.height) == (1280, 720)
    assert _psnr(live, np.asarray(first.picture.convert("RGB"))) >= 28


# ---------------------------------------------------------------- the graphics device made early

_WARM_CHILD = """
import sys
sys.path.insert(0, {root!r})
import reelport
from latheport.editor import playback
if {warm}:
    playback.warm().join()
p = reelport.Player({path!r}, host_frames=True, paused=True, muted=True)
import time
end = time.monotonic() + 10
while p.take_frame() is None and time.monotonic() < end:
    time.sleep(0.002)
print("REUSED" if "device reused" in p.trace() else "MADE")
p.close()
"""


@needs("ffmpeg")
@needs_reelport
def test_the_editor_makes_reelports_graphics_device_before_the_first_video(media):
    # a fresh process each: warmed, the first player takes the device made ahead; the control, not warmed, makes one
    said = {}
    for warm in (True, False):
        out = subprocess.run([sys.executable, "-c", _WARM_CHILD.format(root=str(ROOT), warm=warm, path=str(media["h264"]))],
                             capture_output=True, text=True, timeout=60, check=False)
        said[warm] = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr[-300:]
    assert said == {True: "REUSED", False: "MADE"}, said


@needs("ffmpeg")
def test_an_editor_with_a_video_warms_the_device_and_one_without_does_not(app, media, monkeypatch, tmp_path):
    from latheport.editor.window import EditorWindow
    calls = []
    monkeypatch.setattr(playback, "warm", lambda: calls.append(1))
    pic = tmp_path / "p.png"
    from PIL import Image
    Image.new("RGB", (64, 48), (10, 20, 30)).save(pic)
    e = EditorWindow([(pic, "png")])  # the control: no video, no device
    e.close()
    assert calls == []
    e = EditorWindow([(pic, "png"), (media["h264"], "mp4")])
    e.close()
    assert calls == [1]


# ---------------------------------------------------------------- exact frames through the editor's Playback

@needs("ffmpeg")
@needs_reelport
def test_seeks_and_steps_land_on_their_frames(app, media):
    w = Watch(app, media["coded"], size=(640, 360))
    try:
        assert w.pb.engine == "reelport"
        assert w.frames[0][0] == 0  # opened at the start
        for n in (75, 12, 101, 44, 59, 3):
            k = len(w.frames)
            w.pb.seek(n / FPS)
            got = w.after(k, n)
            assert got and got[-1][0] == n, (n, [f[0] for f in got])
            assert got[-1][0] != n + 1  # the control: the next frame would fail
        cur = 60
        k = len(w.frames)
        w.pb.seek(cur / FPS)
        w.after(k, cur)
        for d in (1, 1, 1, 1, 1, -1, -1, -1, -1, -1, -1):
            k = len(w.frames)
            w.pb.step(d)
            got = w.after(k, cur + d)
            assert [f[0] for f in got][-1:] == [cur + d], (cur, d, [f[0] for f in got])
            assert len(got) == 1, (cur, d, [f[0] for f in got])  # that frame only: nothing between
            cur += d
        assert cur == 59
    finally:
        w.close()


@needs("ffmpeg")
@needs_reelport
def test_vp8_plays_through_reelports_own_decoder_with_exact_seeks_and_steps(app, tmp_path, monkeypatch):
    """VP8 (WebM) is decoded by reelport itself since M12 stage 12d: the editor takes reelport's path for it, with
    every seek and step on its frame and the timeline's pictures from reelport. The control: with reelport's VP8
    decoder turned off (its test switch) the same video goes to FFmpeg, as it did before."""
    vp8 = ["-c:v", "libvpx", "-b:v", "3M", "-crf", "8", "-g", "30", "-auto-alt-ref", "0", "-an"]
    path = _coded(tmp_path / "coded.webm", codec=vp8)
    assert playback.probe(path)["engine"] == "reelport"
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "reelport" and not w.pb.fell_back and w.frames[0][0] == 0
        assert "VP8" in str(w.pb.inner.stats().get("decoder")), w.pb.inner.stats().get("decoder")
        for n in (75, 12, 101, 44, 3):
            k = len(w.frames)
            w.pb.seek(n / FPS)
            got = w.after(k, n)
            assert got and got[-1][0] == n, (n, [f[0] for f in got])
        cur = 60
        k = len(w.frames)
        w.pb.seek(cur / FPS)
        w.after(k, cur)
        for d in (1, 1, 1, -1, -1, -1, -1):
            k = len(w.frames)
            w.pb.step(d)
            got = w.after(k, cur + d)
            assert [f[0] for f in got] == [cur + d], (cur, d, [f[0] for f in got])
            cur += d
        assert cur == 59
    finally:
        w.close()
    pictures, who = playback.strip_pictures(path, 4.0, (640, 360))
    assert who == "reelport" and len(pictures) == 24
    # the control: reelport's VP8 decoder off, FFmpeg plays it
    playback._probed.clear()
    monkeypatch.setenv("REELPORT_TEST_VP8", "ffmpeg")
    assert playback.probe(path)["engine"] == "ffmpeg"


VP9 = ["-c:v", "libvpx-vp9", "-b:v", "2M", "-g", "30", "-deadline", "realtime", "-cpu-used", "8", "-an"]


@pytest.fixture
def no_ffmpeg_in_reelport():
    """reelport with no FFmpeg path (as in an editor that never gave it one), put back afterwards."""
    import reelport
    before = reelport.ffmpeg()
    reelport.set_ffmpeg(None)
    yield
    reelport.set_ffmpeg(before or None)


@needs("ffmpeg")
@needs_reelport
def test_vp9_plays_through_reelports_own_decoder_with_exact_seeks_and_steps(app, tmp_path, monkeypatch):
    """VP9 (WebM) on reelport's own decoder, asked for with its test switch (REELPORT_TEST_VP9=own, M12 stage 12f):
    the editor takes reelport's path, the stats name reelport's VP9 decoder, every seek and step lands on its frame
    and the timeline's pictures come from reelport. The control: REELPORT_TEST_VP9=ffmpeg sends it to FFmpeg."""
    path = _coded(tmp_path / "coded.webm", codec=VP9)
    monkeypatch.setenv("REELPORT_TEST_VP9", "own")
    assert playback.probe(path)["engine"] == "reelport"
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "reelport" and not w.pb.fell_back and w.frames[0][0] == 0
        decoder = str(w.pb.inner.stats().get("decoder"))
        assert decoder.startswith("reelport's VP9 decoder"), decoder
        for n in (75, 12, 101, 44, 3):
            k = len(w.frames)
            w.pb.seek(n / FPS)
            got = w.after(k, n)
            assert got and got[-1][0] == n, (n, [f[0] for f in got])
        cur = 60
        k = len(w.frames)
        w.pb.seek(cur / FPS)
        w.after(k, cur)
        for d in (1, 1, 1, -1, -1, -1, -1):
            k = len(w.frames)
            w.pb.step(d)
            got = w.after(k, cur + d)
            assert [f[0] for f in got] == [cur + d], (cur, d, [f[0] for f in got])
            cur += d
        assert cur == 59
    finally:
        w.close()
    pictures, who = playback.strip_pictures(path, 4.0, (640, 360))
    assert who == "reelport" and len(pictures) == 24
    # the control: VP9 sent to FFmpeg by the switch
    playback._probed.clear()
    monkeypatch.setenv("REELPORT_TEST_VP9", "ffmpeg")
    assert playback.probe(path)["engine"] == "ffmpeg"


@needs("ffmpeg")
@needs_reelport
def test_vp9_plays_on_reelports_decoder_as_the_last_resort(app, tmp_path, monkeypatch, no_ffmpeg_in_reelport):
    """With no FFmpeg given to reelport and the graphics card's VP9 decoder left out (the test switch
    REELPORT_TEST_VP9_NO_CARD=1), VP9 still plays in reelport, on its own decoder, as the last resort. The control:
    with reelport's own decoder left out as well (REELPORT_TEST_VP9=gpu) reelport can't play it and the editor
    falls back to its FFmpeg path."""
    path = _coded(tmp_path / "coded.webm", codec=VP9)
    monkeypatch.setenv("REELPORT_TEST_VP9_NO_CARD", "1")
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "reelport" and not w.pb.fell_back and w.frames[0][0] == 0
        decoder = str(w.pb.inner.stats().get("decoder"))
        assert decoder.startswith("reelport's VP9 decoder"), decoder
        k = len(w.frames)
        w.pb.seek(44 / FPS)
        got = w.after(k, 44)
        assert got and got[-1][0] == 44, [f[0] for f in got]
    finally:
        w.close()
    monkeypatch.setenv("REELPORT_TEST_VP9", "gpu")
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "ffmpeg" and w.pb.fell_back, (w.pb.engine, w.pb.fell_back)
    finally:
        w.close()


AV1 = ["-c:v", "libsvtav1", "-preset", "10", "-crf", "24", "-g", "30", "-an"]
needs_svt = pytest.mark.skipif(not engines.find("ffmpeg") or "libsvtav1" not in subprocess.run(
    [engines.find("ffmpeg"), "-hide_banner", "-encoders"], capture_output=True, text=True, check=False).stdout,
    reason="this FFmpeg can't make AV1 with SVT (Chocolatey's can't)")


@needs("ffmpeg")
@needs_reelport
@needs_svt
def test_av1_plays_through_reelports_own_decoder_with_exact_seeks_and_steps(app, tmp_path, monkeypatch):
    """AV1 (WebM, SVT-AV1 with hidden frames) on reelport's own decoder, asked for with its test switch
    (REELPORT_TEST_AV1=own, M12 stage 12f): the editor takes reelport's path, the stats name reelport's AV1 decoder,
    every seek and step lands on its frame and the timeline's pictures come from reelport. The control:
    REELPORT_TEST_AV1=ffmpeg sends it to FFmpeg."""
    path = _coded(tmp_path / "coded.webm", codec=AV1)
    monkeypatch.setenv("REELPORT_TEST_AV1", "own")
    assert playback.probe(path)["engine"] == "reelport"
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "reelport" and not w.pb.fell_back and w.frames[0][0] == 0
        decoder = str(w.pb.inner.stats().get("decoder"))
        assert decoder.startswith("reelport's AV1 decoder"), decoder
        for n in (75, 12, 101, 44, 3):
            k = len(w.frames)
            w.pb.seek(n / FPS)
            got = w.after(k, n)
            assert got and got[-1][0] == n, (n, [f[0] for f in got])
        cur = 60
        k = len(w.frames)
        w.pb.seek(cur / FPS)
        w.after(k, cur)
        for d in (1, 1, 1, -1, -1, -1, -1):
            k = len(w.frames)
            w.pb.step(d)
            got = w.after(k, cur + d)
            assert [f[0] for f in got] == [cur + d], (cur, d, [f[0] for f in got])
            cur += d
        assert cur == 59
    finally:
        w.close()
    pictures, who = playback.strip_pictures(path, 4.0, (640, 360))
    assert who == "reelport" and len(pictures) == 24
    # the control: AV1 sent to FFmpeg by the switch
    playback._probed.clear()
    monkeypatch.setenv("REELPORT_TEST_AV1", "ffmpeg")
    assert playback.probe(path)["engine"] == "ffmpeg"


@needs("ffmpeg")
@needs_reelport
@needs_svt
def test_av1_plays_on_reelports_decoder_as_the_last_resort(app, tmp_path, monkeypatch, no_ffmpeg_in_reelport):
    """With no FFmpeg given to reelport and the graphics card's AV1 decoder left out (the test switch
    REELPORT_TEST_AV1_NO_CARD=1), AV1 still plays in reelport, on its own decoder, as the last resort. The control:
    with reelport's own decoder left out as well (REELPORT_TEST_AV1=gpu) reelport can't play it and the editor
    falls back to its FFmpeg path."""
    path = _coded(tmp_path / "coded.webm", codec=AV1)
    monkeypatch.setenv("REELPORT_TEST_AV1_NO_CARD", "1")
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "reelport" and not w.pb.fell_back and w.frames[0][0] == 0
        decoder = str(w.pb.inner.stats().get("decoder"))
        assert decoder.startswith("reelport's AV1 decoder"), decoder
        k = len(w.frames)
        w.pb.seek(44 / FPS)
        got = w.after(k, 44)
        assert got and got[-1][0] == 44, [f[0] for f in got]
    finally:
        w.close()
    monkeypatch.setenv("REELPORT_TEST_AV1", "gpu")
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "ffmpeg" and w.pb.fell_back, (w.pb.engine, w.pb.fell_back)
    finally:
        w.close()


HEVC = ["-c:v", "libx265", "-preset", "veryfast", "-crf", "24", "-x265-params",
        "keyint=30:min-keyint=30:scenecut=0:bframes=3:pools=4:log-level=error", "-tag:v", "hvc1", "-an"]


@needs("ffmpeg")
@needs_reelport
def test_hevc_plays_through_reelports_own_decoder_with_exact_seeks_and_steps(app, tmp_path, monkeypatch):
    """HEVC (MP4, libx265 with B-frames) on reelport's own decoder, asked for with its test switch
    (REELPORT_TEST_HEVC=own, M12 stage 12f): the editor takes reelport's path, the stats name reelport's HEVC decoder,
    every seek and step lands on its frame and the timeline's pictures come from reelport. The control:
    REELPORT_TEST_HEVC=ffmpeg sends it to FFmpeg."""
    path = _coded(tmp_path / "coded.mp4", codec=HEVC)
    monkeypatch.setenv("REELPORT_TEST_HEVC", "own")
    assert playback.probe(path)["engine"] == "reelport"
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "reelport" and not w.pb.fell_back and w.frames[0][0] == 0
        decoder = str(w.pb.inner.stats().get("decoder"))
        assert decoder.startswith("reelport's HEVC decoder"), decoder
        for n in (75, 12, 101, 44, 3):
            k = len(w.frames)
            w.pb.seek(n / FPS)
            got = w.after(k, n)
            assert got and got[-1][0] == n, (n, [f[0] for f in got])
        cur = 60
        k = len(w.frames)
        w.pb.seek(cur / FPS)
        w.after(k, cur)
        for d in (1, 1, 1, -1, -1, -1, -1):
            k = len(w.frames)
            w.pb.step(d)
            got = w.after(k, cur + d)
            assert [f[0] for f in got] == [cur + d], (cur, d, [f[0] for f in got])
            cur += d
        assert cur == 59
    finally:
        w.close()
    pictures, who = playback.strip_pictures(path, 4.0, (640, 360))
    assert who == "reelport" and len(pictures) == 24
    # the control: HEVC sent to FFmpeg by the switch
    playback._probed.clear()
    monkeypatch.setenv("REELPORT_TEST_HEVC", "ffmpeg")
    assert playback.probe(path)["engine"] == "ffmpeg"


@needs("ffmpeg")
@needs_reelport
def test_hevc_plays_on_reelports_decoder_as_the_last_resort(app, tmp_path, monkeypatch, no_ffmpeg_in_reelport):
    """With no FFmpeg given to reelport and the graphics card's HEVC decoder left out (the test switch
    REELPORT_TEST_HEVC_NO_CARD=1), HEVC still plays in reelport, on its own decoder, as the last resort. The control:
    with reelport's own decoder left out as well (REELPORT_TEST_HEVC=gpu) reelport can't play it and the editor
    falls back to its FFmpeg path."""
    path = _coded(tmp_path / "coded.mp4", codec=HEVC)
    monkeypatch.setenv("REELPORT_TEST_HEVC_NO_CARD", "1")
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "reelport" and not w.pb.fell_back and w.frames[0][0] == 0
        decoder = str(w.pb.inner.stats().get("decoder"))
        assert decoder.startswith("reelport's HEVC decoder"), decoder
        k = len(w.frames)
        w.pb.seek(44 / FPS)
        got = w.after(k, 44)
        assert got and got[-1][0] == 44, [f[0] for f in got]
    finally:
        w.close()
    monkeypatch.setenv("REELPORT_TEST_HEVC", "gpu")
    w = Watch(app, path, size=(640, 360))
    try:
        assert w.pb.engine == "ffmpeg" and w.pb.fell_back, (w.pb.engine, w.pb.fell_back)
    finally:
        w.close()


@needs("ffmpeg")
@needs_reelport
def test_play_until_stops_on_that_frame_and_none_after(app, media):
    w = Watch(app, media["coded"], size=(320, 180))
    try:
        k = len(w.frames)
        w.pb.seek(10 / FPS)
        assert w.after(k, 10)[-1][0] == 10
        k, before, began = len(w.frames), w.pb.stats()["shown"], time.monotonic()
        w.pb.play(until=40 / FPS)
        w.after(k, 40, seconds=20)
        took = time.monotonic() - began
        assert _pump(app, lambda: not w.pb.playing and not w.pb.player_playing, 10)
        _settle(app, 0.5)
        nums = [f[0] for f in w.frames[k:]]
        assert nums and nums[-1] == 40 and max(nums) == 40, nums
        assert nums == sorted(set(nums)), nums
        # it played the frames between: a second of video takes a second, and the player showed frames on the way.
        # How many reach the window is not promised: a busy PC drops late ones, a busy window takes only the newest
        assert took >= 0.9 and w.pb.stats()["shown"] - before >= 5, (took, w.pb.stats()["shown"] - before)
    finally:
        w.close()


@needs("ffmpeg")
@needs_reelport
@pytest.mark.parametrize("until, want", [(40, 40), (39.5, 40)])
def test_a_stop_that_runs_past_is_brought_back(app, media, until, want):
    """A busy PC drops late frames, the one to stop on among them, and reelport then pauses some frames further on.
    Here it is told to pause 3 frames late: the window still ends on the right frame and never sees a later one,
    whether until is a frame's own time or falls between two."""
    w = Watch(app, media["coded"], size=(320, 180))
    try:
        pause_at, told = w.pb.player.pause_at, []

        def late(seconds):
            told.append(seconds)
            pause_at(None if seconds is None else seconds + 3 / FPS)

        w.pb.player.pause_at = late
        k = len(w.frames)
        w.pb.seek(10 / FPS)
        assert w.after(k, 10)[-1][0] == 10
        k = len(w.frames)
        w.pb.play(until=until / FPS)
        w.after(k, want, seconds=20)
        assert _pump(app, lambda: not w.pb.playing and not w.pb.player_playing, 10)
        _settle(app, 0.5)
        nums = [f[0] for f in w.frames[k:]]
        assert told and nums and nums[-1] == want and max(nums) == want, nums
    finally:
        w.close()


@needs("ffmpeg")
@needs_reelport
def test_pictures_stay_right_when_the_box_shrinks(app, media):
    """A smaller frame fits in the last size's picture, so reelport copies it there: what the window gets is still
    the new size with its rows in place (it was the old size with two rows side by side)."""
    w = Watch(app, media["coded"], size=(640, 360))
    try:
        for size, n in (((320, 180), 20), ((640, 360), 40), ((480, 270), 50), ((160, 90), 70)):
            w.pb.set_size(*size)
            k = len(w.frames)
            w.pb.seek(n / FPS)
            got = w.after(k, n, seconds=20)
            assert got and got[-1][0] == n and (got[-1][2].width(), got[-1][2].height()) == size, (size, [f[0] for f in got])
    finally:
        w.close()


# ---------------------------------------------------------------- times counted from the file's start (stage 10d)

@pytest.fixture(scope="module")
def offset_media(media, tmp_path_factory):
    """The coded video three ways: as made (the control), its frames copied onto a clock that starts at 100 s,
    and on that clock with 3 s of sound that starts first (its pictures 0.5 s after the sound; AAC's priming
    puts the sound a further 21 ms first). first: where frame 0 shows, from the file's start (ffprobe's)."""
    import json
    d = tmp_path_factory.mktemp("offset")
    shifted, late = d / "coded-100.mp4", d / "coded-late.mp4"
    _ffmpeg("-i", str(media["coded"]), "-c", "copy", "-output_ts_offset", "100", str(shifted))
    _ffmpeg("-f", "lavfi", "-i", "sine=f=440:r=48000:d=3", "-itsoffset", "0.5", "-i", str(media["coded"]), "-map", "1:v",
            "-map", "0:a", "-c:v", "copy", "-c:a", "aac", "-output_ts_offset", "100", str(late))
    out = {}
    for name, path in (("control", media["coded"]), ("shifted", shifted), ("late", late)):
        j = json.loads(subprocess.run([playback._ffprobe(), "-v", "error", "-show_entries",
                                       "format=start_time:stream=codec_type,start_time", "-of", "json", str(path)],
                                      capture_output=True, text=True, check=True).stdout)
        video = float(next(s["start_time"] for s in j["streams"] if s["codec_type"] == "video"))
        out[name] = (path, round(video - float(j["format"]["start_time"]), 4))
    assert [out[k][1] for k in ("control", "shifted")] == [0.0, 0.0] and abs(out["late"][1] - 0.5213) < 0.002, out
    return out


@needs("ffmpeg")
@needs_reelport
@pytest.mark.parametrize("which", ["control", "shifted", "late"])
def test_times_count_from_the_files_start(app, offset_media, which, tmp_path):
    """Opening at a time, seeks, steps and a saved frame land on the same frames on a file whose own clock starts
    at 100 s as on the control, and on one whose pictures start after its sound, as far after as ffprobe puts
    them (where FFmpeg's -ss, which makes saved frames, stills and conversions, counts from)."""
    import shutil

    from PySide6.QtGui import QImage
    src, first = offset_media[which]
    path = tmp_path / src.name
    shutil.copy(src, path)
    assert playback.probe(path)["duration"] == pytest.approx(first + 4.0, abs=1.5 / FPS)
    w = Watch(app, path, size=(320, 180), start=first + 45 / FPS)
    try:
        assert w.pb.engine == "reelport"
        assert (w.frames[-1][0], round(w.frames[-1][1] - first, 3)) == (45, round(45 / FPS, 3))  # opened at the time
        for n in (75, 12, 101):
            k = len(w.frames)
            w.pb.seek(first + n / FPS)
            got = w.after(k, n)
            assert got and got[-1][0] == n and got[-1][1] == pytest.approx(first + n / FPS, abs=1e-3), (n, got[-1][:2])
        for d, want in ((1, 102), (1, 103), (-1, 102)):
            k = len(w.frames)
            w.pb.step(d)
            got = w.after(k, want)
            assert [f[0] for f in got] == [want], (d, [f[:2] for f in got])
        shown, at = w.frames[-1][0], w.frames[-1][1]
    finally:
        w.close()
    saved = QImage(str(playback.save_frame(path, at, {}, playback.player_matrix(path, "reelport"))))
    assert _number(saved) == shown == 102
    if first:  # the control for counting from the first picture: its frame 0 isn't at 0 here
        assert _number(QImage(str(playback.save_frame(path, 102 / FPS, {}, "")))) != 102
