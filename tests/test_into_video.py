"""RGB pictures made into video (M10 stage 10b3): a GIF (and so every picture format, which goes through one), RGB-coded
video and videos joined go into the YUV players read them with at the size they come out at (BT.709 at 1280 or more
wide or more than 576 lines, else BT.601: media.yuv_matrix), and the video names it where its format holds a name.
And a GIF's (or WebP's) frames are the video's frames on screen at their times, so one cut at frame N starts on N.
Every check has a control that must fail."""

from __future__ import annotations

import io
import math
import subprocess
import sys
from pathlib import Path

import pytest

from latheport import engines, options, pipeline, registry
from latheport.converters import media

FFMPEG = engines.find("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="FFmpeg isn't installed")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "scorecard"))
PATCHES = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255), (200, 120, 40)]
SETPARAMS = {"bt709": "bt709", "bt601": "bt470bg"}


def _patches(w: int, h: int):
    import numpy as np
    out = np.zeros((h, w, 3), np.uint8)
    for by in range(0, h, 120):
        for bx in range(0, w, 160):
            out[by:by + 120, bx:bx + 160] = PATCHES[(bx // 160 + by // 120 * 3) % len(PATCHES)]
    return out


def _inside(ref, edge: int = 6):
    import numpy as np
    m = np.ones(ref.shape[:2], bool)
    for dy in (-edge, 0, edge):
        for dx in (-edge, 0, edge):
            m &= np.all(np.roll(ref, (dy, dx), (0, 1)) == ref, axis=2)
    return m


def _probe(path: Path) -> dict:
    import json
    out = subprocess.run([str(Path(FFMPEG).with_name("ffprobe.exe")), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,color_space", "-of", "json", str(path)], capture_output=True, text=True,
                         check=True, creationflags=engines.NO_WINDOW).stdout
    return json.loads(out)["streams"][0]


def _frame(path: Path, matrix: str, t: float = 0.0):
    """FFmpeg's frame at t read with matrix, as RGB."""
    import numpy as np
    from PIL import Image
    png = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(path), "-vf",
                          f"setparams=colorspace={SETPARAMS[matrix]}", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                         capture_output=True, check=True, creationflags=engines.NO_WINDOW).stdout
    with Image.open(io.BytesIO(png)) as im:
        return np.asarray(im.convert("RGB"))


def _error(frame, ref, mask) -> float:
    import numpy as np
    return float(np.abs(frame.astype(int) - ref.astype(int))[mask].mean())


def _named(path: Path) -> str:
    return {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601"}.get(str(_probe(path).get("color_space")), "")


@pytest.fixture(scope="module")
def gifs(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    from PIL import Image
    d = tmp_path_factory.mktemp("into")
    out = {}
    for size in ("1280x720", "1280x544", "640x360"):
        w, h = (int(v) for v in size.split("x"))
        pic = _patches(w, h)
        Image.fromarray(pic).save(d / f"p{size}.gif")
        out[size] = (d / f"p{size}.gif", pic)
    return out


@needs_ffmpeg
@pytest.mark.parametrize("size,fmt,rule", [("1280x720", "mp4", "bt709"), ("1280x544", "mp4", "bt709"),
                                           ("640x360", "mp4", "bt601"), ("1280x720", "avi", "bt709"),
                                           ("640x360", "avi", "bt601"), ("1280x720", "webm", "bt709")])
def test_a_gif_goes_into_the_yuv_players_read_at_its_size(gifs, tmp_path, size, fmt, rule):
    """A GIF of solid colours to video: the colours come back read with the matrix players use (the one the video
    names, or for AVI, which names none, the rule's for its size). Control: the other matrix is many levels off,
    and it's what FFmpeg on its own (BT.601) gave at HD."""
    gif, pic = gifs[size]
    dst = pipeline.convert(gif, fmt, tmp_path)
    named = _named(dst)
    assert named == (rule if fmt != "avi" else ""), (named, rule)
    other = "bt601" if rule == "bt709" else "bt709"
    mask = _inside(pic)
    err, ctl = _error(_frame(dst, rule), pic, mask), _error(_frame(dst, other), pic, mask)
    # here: 0.5 levels, the other matrix 6 to 7
    assert err < 1.5 and ctl > err + 4, (err, ctl)


@needs_ffmpeg
def test_pictures_through_a_gif_and_rgb_coded_video_too(gifs, tmp_path):
    """A PNG (its route goes picture -> GIF -> video) and an RGB-coded video (PNG in MOV, cut and turned on the way
    to see the effects' path too) at HD come out in BT.709, named. Control: the other matrix."""
    from PIL import Image
    _, pic = gifs["1280x720"]
    png = tmp_path / "p.png"
    Image.fromarray(pic).save(png)
    mov = tmp_path / "p.mov"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1280x720",
                    "-framerate", "10", "-i", "-", "-c:v", "png", str(mov)], input=pic.tobytes() * 10, check=True,
                   creationflags=engines.NO_WINDOW)
    h264, _ = _clip(tmp_path / "h264.mp4", "640x360", "bt601")
    assert media.probe(mov)["rgb"] and media.probe(gifs["1280x720"][0])["rgb"] and not media.probe(h264)["rgb"]
    mask = _inside(pic)
    for src, opts, ref in ((png, {}, pic), (mov, {}, pic), (mov, {"start": "0.2", "rotate": "180"}, pic[::-1, ::-1])):
        dst = pipeline.convert(src, "mp4", tmp_path / f"{src.suffix[1:]}{len(opts)}", options=opts)
        assert _named(dst) == "bt709", (src, opts)
        err, ctl = _error(_frame(dst, "bt709"), ref, _inside(ref)), _error(_frame(dst, "bt601"), ref, _inside(ref))
        assert err < 1.5 and ctl > err + 4, (src, opts, err, ctl)
    assert mask.sum() > 100_000


@needs_ffmpeg
def test_video_size_decides_the_matrix_by_the_size_it_comes_out_at(gifs, tmp_path):
    """An HD GIF made 480p (854x480: SD) goes into BT.601, named so. Control: BT.709 reads it many levels off."""
    gif, pic = gifs["1280x720"]
    dst = pipeline.convert(gif, "mp4", tmp_path, options={"video_size": "480p"})
    st = _probe(dst)
    assert (st["width"], st["height"]) == (854, 480) and _named(dst) == "bt601"
    import numpy as np
    from PIL import Image
    ref = np.asarray(Image.fromarray(pic).resize((854, 480), Image.NEAREST))
    mask = _inside(ref, 8)
    err, ctl = _error(_frame(dst, "bt601"), ref, mask), _error(_frame(dst, "bt709"), ref, mask)
    assert err < 2 and ctl > err + 4, (err, ctl)


def test_the_output_size_is_ffmpegs():
    """_output_size against the sizes FFmpeg 9 gave for the same filters (black box: Video size's short side, then
    the even sizes; 576p and 540p stand for a short side chosen to fit a file size). Control: a size off by the
    rounding a plain floor would give."""
    tokens = registry.running(options.clean({"video_size": "480p"}), [], [])
    try:
        assert media._output_size(1280, 720, "mp4") == (854, 480)
        assert media._output_size(1366, 768, "mp4") == (854, 480)
        assert media._output_size(2560, 1080, "mp4") == (1138, 480)
        assert media._output_size(2560, 1080, "mp4") != (1136, 480)  # floor's answer
    finally:
        registry.reset(tokens)
    for (w, h, n), want in (((1921, 1081, 720), (1280, 720)), ((1000, 1333, 576), (576, 768)),
                            ((2593, 1080, 540), (1296, 540)), ((3001, 1311, 576), (1318, 576))):
        assert media._output_size(w, h, "mp4", short=n) == want, (w, h, n)
    for (w, h, n), want in (((1921, 1081, "720p"), (1280, 720)),):
        tokens = registry.running(options.clean({"video_size": n}), [], [])
        try:
            assert media._output_size(w, h, "mp4") == want, (w, h, n)
        finally:
            registry.reset(tokens)
    assert media._output_size(1283, 577, "mp4") == (1282, 576) and media._output_size(1281, 575, "mp4") == (1280, 574)
    assert media._output_size(1283, 577, "mpg") == (1283, 577)  # no even sizes asked for: as it is
    assert media.yuv_matrix(1282, 576) == ("bt709", "bt709") and media.yuv_matrix(1278, 576) == ("bt601", "smpte170m")


def _clip(path: Path, size: str, matrix: str = "", rgb: bool = False) -> tuple[Path, object]:
    """Patches as 1.5 s of 30 fps video named nothing: H.264 put into YUV with matrix, or PNG in MOV (rgb)."""
    w, h = (int(v) for v in size.split("x"))
    pic = _patches(w, h)
    codec = (["-c:v", "png"] if rgb else
             ["-vf", f"scale=out_color_matrix={matrix}:out_range=tv,format=yuv420p,setparams=colorspace=unknown",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "10", "-colorspace", "unknown"])
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", size,
                    "-framerate", "30", "-i", "-", *codec, str(path)], input=pic.tobytes() * 45, check=True,
                   creationflags=engines.NO_WINDOW)
    assert _named(path) == ""
    return path, pic


@needs_ffmpeg
def test_videos_joined_keep_their_colours_in_the_results_yuv(tmp_path):
    """SD (BT.601) joined after HD (BT.709), both naming nothing, and RGB-coded video joined to HD: each part's colours
    as players read the result (it names BT.709). Control: the SD part read the old way (its YUV kept, so read with
    the other matrix) is many levels off."""
    import numpy as np
    from PIL import Image
    hd, hd_pic = _clip(tmp_path / "hd.mp4", "1280x720", "bt709")
    sd, sd_pic = _clip(tmp_path / "sd.mp4", "640x360", "bt601")
    mov, _ = _clip(tmp_path / "mov.mov", "1280x720", rgb=True)
    dst = pipeline.join([hd, sd], "mp4", tmp_path / "j")
    assert _named(dst) == "bt709"
    ref = np.asarray(Image.fromarray(sd_pic).resize((1280, 720), Image.NEAREST))
    mask = _inside(ref, 8)
    err, ctl = _error(_frame(dst, "bt709", 2.0), ref, mask), _error(_frame(dst, "bt601", 2.0), ref, mask)
    assert err < 2.5 and ctl > err + 4, (err, ctl)
    assert _error(_frame(dst, "bt709", 0.5), hd_pic, _inside(hd_pic)) < 1.5  # the HD part as it was
    dst = pipeline.join([mov, hd], "mp4", tmp_path / "m")
    err, ctl = _error(_frame(dst, "bt709", 0.5), hd_pic, _inside(hd_pic)), _error(_frame(dst, "bt601", 0.5), hd_pic, _inside(hd_pic))
    assert err < 1.5 and ctl > err + 4, (err, ctl)
    # the other way round: HD joined after SD comes out SD, BT.601 named, and the HD part keeps its colours
    dst = pipeline.join([sd, hd], "mp4", tmp_path / "s")
    assert _named(dst) == "bt601"
    ref = np.asarray(Image.fromarray(hd_pic).resize((640, 360), Image.NEAREST))
    mask = _inside(ref, 8)
    err, ctl = _error(_frame(dst, "bt601", 2.0), ref, mask), _error(_frame(dst, "bt709", 2.0), ref, mask)
    assert err < 2.5 and ctl > err + 4, (err, ctl)


@needs_ffmpeg
@pytest.mark.parametrize("size", ["1280x720", "640x360"])
def test_a_webp_of_a_video_naming_bt709_has_the_colours_players_show(tmp_path, size):
    """Animated WebP of a video that names BT.709: its first frame against reelport's frame (what players show),
    WebP readers taking its YUV as BT.601. Controls: the old way (FFmpeg handing libwebp the BT.709 YUV as it is)
    and reelport's frame 30 later, both clearly further. (FFmpeg's own readings of a named file are too close to
    each other to tell: 28 dB.)"""
    import numpy as np
    from m10colours import _reelport_frames
    from PIL import Image
    pytest.importorskip("reelport")
    src = tmp_path / "named.mp4"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
                    "-t", "2", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-colorspace",
                    "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", str(src)], check=True, creationflags=engines.NO_WINDOW)
    assert _named(src) == "bt709"
    frames = _reelport_frames(src, [0.5, 1.5])
    if frames[0] is None:
        pytest.skip("reelport gave no frame")
    opts = {"start": "0.5", "video_size": "2160p"}

    def first(path: Path):
        with Image.open(path) as im:
            return np.asarray(im.convert("RGB")).astype(np.float64)

    def psnr(a, b) -> float:
        return float(10 * np.log10(255 ** 2 / ((a - b.astype(np.float64)) ** 2).mean()))
    webp = first(pipeline.convert(src, "webp", tmp_path / "w", options=opts))
    old = tmp_path / "old.webp"  # the old way: the frame 15 FFmpeg hands libwebp, YUV as it is
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", "0.4995", "-i", str(src), "-t", "0.5", "-vf",
                    "setpts=PTS-0.001/TB,fps=15:round=up,scale='min(2160,iw)':-2:flags=lanczos", "-c:v", "libwebp_anim",
                    "-quality", "75", "-loop", "0", "-an", str(old)], check=True, creationflags=engines.NO_WINDOW)
    match, ctl_old, ctl_later = psnr(webp, frames[0]), psnr(first(old), frames[0]), psnr(webp, frames[1])
    # here: 34 to 35 dB, the old way 26.5 to 27.5, frame 30 later about 18
    assert match > 32 and ctl_old < match - 4 and ctl_later < match - 8, (match, ctl_old, ctl_later)


# ---- a GIF's first frame

@pytest.fixture(scope="module")
def numbered(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    from framenum import make
    d = tmp_path_factory.mktemp("num")
    return {rate: make(d / f"n{rate.replace('/', '_')}.mp4", FFMPEG, fps=rate, frames=120) for rate in ("30", "25")}


def _numbers(path: Path, k: int) -> list:
    import numpy as np
    from framenum import number
    from PIL import Image
    out = []
    with Image.open(path) as im:
        for i in range(k):
            try:
                im.seek(i)
            except EOFError:
                break
            out.append(number(np.asarray(im.convert("RGB"))))
    return out


def _source(path: Path, n: int):
    import numpy as np
    raw = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(path), "-vf", f"select=eq(n\\,{n})",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True,
                         creationflags=engines.NO_WINDOW).stdout
    return np.frombuffer(raw, np.uint8).reshape(240, 320, 3)


@needs_ffmpeg
@pytest.mark.parametrize("rate,n", [("30", 45), ("30", 47), ("25", 10), ("30", 0)])
def test_a_gif_cut_at_frame_n_starts_on_frame_n(numbered, tmp_path, rate, n):
    """Start at frame N's time (as Latheport keeps it, to the millisecond: 47 at 30 fps is 1.567, after the frame's
    1.5667) to GIF, WebP and MP4: the first frame is N, and the GIF's first 8 are the frames on screen at their
    times. Control: the source's frame N + 1 is another number and another picture."""
    import numpy as np
    from framenum import number
    src = numbered[rate]
    fps = float(rate)
    t = round(n / fps, 3)
    opts = {"end": f"{t + 1:.3f}"} | ({"start": f"{t:.3f}"} if n else {})
    gif = pipeline.convert(src, "gif", tmp_path / "g", options=opts)
    got = _numbers(gif, 8)
    assert got[0] == n, got
    assert got == [math.floor((t + k / 12 + 0.0005) * fps) for k in range(8)], got
    assert _numbers(pipeline.convert(src, "webp", tmp_path / "w", options=opts), 1) == [n]
    mp4 = pipeline.convert(src, "mp4", tmp_path / "v", options=opts)
    raw = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(mp4), "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True, creationflags=engines.NO_WINDOW).stdout
    assert number(np.frombuffer(raw, np.uint8).reshape(240, 320, 3)) == n
    a, b = _source(src, n), _source(src, n + 1)
    assert number(a) == n and number(b) == n + 1
    assert float(((a.astype(float) - b) ** 2).mean()) > 255 ** 2 / 10 ** 2.5  # under 25 dB apart


@needs_ffmpeg
def test_the_old_gif_chain_started_a_frame_late(numbered, tmp_path):
    """Control for the test above: FFmpeg's fps on its own (Latheport before 10b3) and the start to 3 decimals start
    the same cut on frame N + 1 (30 fps, N = 45 and 47), so the test can tell."""
    src = numbered["30"]
    for n, t in ((45, "1.500"), (47, "1.567")):
        gif = tmp_path / f"old{n}.gif"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", t, "-i", str(src), "-t", "1", "-vf",
                        "fps=12,scale='min(640,iw)':-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
                        str(gif)], check=True, creationflags=engines.NO_WINDOW)
        assert _numbers(gif, 1) == [n + 1]
