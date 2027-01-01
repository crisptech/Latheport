"""M10 stage 10b4. Video that names no colour matrix and comes out on the other side of the HD/SD line (BT.709 at 1280
or more wide or more than 576 lines, else BT.601: media.hd_colours) is named with the matrix its YUV was made with,
or, in a format that holds no name (AVI, WMV, ASF, OGV), put into the one players read the new size with; anything
else is left as it was. The editor's paused still and saved frame are the frame it shows, Backwards starts on the
frame Start at names with nothing twice or missing where its pieces meet, and a conversion asks ffprobe once.
10b5: a video that names its matrix, put into a format that holds no name, is put into the matrix players will guess
at the output size when that's another, whether its size crosses the line or not (named BT.601 HD, BT.709 SD).
Every check has a control that must fail."""

from __future__ import annotations

import io
import itertools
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
Q = ["-hide_banner", "-loglevel", "error", "-y", "-nostdin"]


def _source(path: Path, size: str, matrix: str, name: str = "", rotation: int = 0, frames: int = 30) -> Path:
    """Colour patches as 30 fps H.264, put into YUV with matrix and named `name` (nothing when "")."""
    import numpy as np
    w, h = (int(v) for v in size.split("x"))
    pic = np.zeros((h, w, 3), np.uint8)
    for by in range(0, h, 96):
        for bx in range(0, w, 128):
            pic[by:by + 96, bx:bx + 128] = PATCHES[(bx // 128 + by // 96 * 3) % len(PATCHES)]
    tag = name or "unknown"
    raw = path.with_suffix(".raw.mp4") if rotation else path
    subprocess.run([FFMPEG, *Q, "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", size, "-framerate", "30", "-i", "-", "-vf",
                    f"scale=out_color_matrix={matrix}:out_range=tv,format=yuv420p,setparams=colorspace={tag}", "-c:v",
                    "libx264", "-preset", "veryfast", "-crf", "10", "-colorspace", tag, str(raw)],
                   input=pic.tobytes() * frames, check=True, creationflags=engines.NO_WINDOW)
    if rotation:
        subprocess.run([FFMPEG, *Q, "-display_rotation", str(rotation), "-i", str(raw), "-c", "copy", str(path)], check=True,
                       creationflags=engines.NO_WINDOW)
        raw.unlink()
    return path


def _probe(path: Path) -> dict:
    import json
    out = subprocess.run([str(Path(FFMPEG).with_name("ffprobe.exe")), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,color_space", "-of", "json", str(path)], capture_output=True, text=True,
                         check=True, creationflags=engines.NO_WINDOW).stdout
    return json.loads(out)["streams"][0]


def _players(path: Path) -> str:
    """The matrix players read the file with: its name, or its size's."""
    st = _probe(path)
    named = {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601"}.get(str(st.get("color_space")))
    return named or ("bt709" if media.hd_colours(int(st["width"]), int(st["height"])) else "bt601")


def _error(path: Path, matrix: str) -> float:
    """Mean distance (levels) of the frame at 0.5 s, read with matrix, from the nearest of the colours drawn, over
    the pixels inside the patches."""
    import numpy as np
    from PIL import Image
    png = subprocess.run([FFMPEG, *Q, "-ss", "0.5", "-i", str(path), "-vf", f"setparams=colorspace={SETPARAMS[matrix]}",
                          "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"], capture_output=True, check=True,
                         creationflags=engines.NO_WINDOW).stdout
    with Image.open(io.BytesIO(png)) as im:
        a = np.asarray(im.convert("RGB")).astype(np.int16)
    m = np.ones(a.shape[:2], bool)
    for dy, dx in ((-6, 0), (6, 0), (0, -6), (0, 6)):
        m &= np.abs(np.roll(a, (dy, dx), (0, 1)) - a).max(axis=2) <= 6
    m[:6], m[-6:], m[:, :6], m[:, -6:] = False, False, False, False
    px = a[m].astype(float)
    pal = np.array(PATCHES, float)
    near = pal[np.argmin(((px[:, None] - pal[None]) ** 2).sum(axis=2), axis=1)]
    return float(np.abs(px - near).mean())


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    d = tmp_path_factory.mktemp("cross")
    return {"hd": _source(d / "hd.mp4", "1280x720", "bt709"), "sd": _source(d / "sd.mp4", "720x480", "bt601"),
            "phone": _source(d / "phone.mp4", "1024x576", "bt601", rotation=90),
            "hd709": _source(d / "hd709.mp4", "1280x720", "bt709", "bt709"),
            "sd601": _source(d / "sd601.mp4", "720x480", "bt601", "smpte170m"),
            "hd601": _source(d / "hd601.mp4", "1280x720", "bt601", "smpte170m"),
            "sd709": _source(d / "sd709.mp4", "720x480", "bt709", "bt709")}


def test_own_matrix_is_the_name_or_the_size_as_stored():
    assert media.own_matrix(1280, 720, "") == "bt709" and media.own_matrix(1280, 544, "unknown") == "bt709"
    assert media.own_matrix(1024, 577, None) == "bt709" and media.own_matrix(1024, 576, "") == "bt601"
    assert media.own_matrix(720, 480, "reserved") == "bt601"
    # a name wins over the size; RGB pictures and other matrices named: nothing to keep
    assert media.own_matrix(1280, 720, "smpte170m") == "bt601" and media.own_matrix(640, 360, "bt709") == "bt709"
    assert media.own_matrix(1280, 720, "bt470bg") == "bt601"
    assert media.own_matrix(1280, 720, "", rgb=True) == "" and media.own_matrix(1920, 1080, "bt2020nc") == ""


def _colours(own: str, size: tuple[int, int], named: bool = False) -> dict:
    return {"own": own, "named": named, "hd": media.hd_colours(*size)}


@pytest.mark.parametrize("own,named,src,size,video_size,fmt,want", [
    ("bt709", False, (1280, 720), (1280, 720), "480p", "mp4", "tag bt709"),
    ("bt709", False, (1280, 720), (1280, 720), "480p", "avi", "into bt601"),
    ("bt601", False, (720, 480), (480, 720), None, "mkv", "tag smpte170m"),
    ("bt601", False, (720, 480), (480, 720), None, "ogv", "into bt709"),
    ("bt709", True, (1280, 720), (1280, 720), "480p", "wmv", "into bt601"),  # its name is lost in WMV
    ("bt601", True, (720, 480), (480, 720), None, "avi", "into bt709"),
    ("bt709", False, (1280, 720), (1280, 720), None, "mp4", "as it is"),     # HD kept HD
    ("bt601", False, (720, 480), (720, 480), "480p", "avi", "as it is"),    # SD kept SD
    ("bt709", True, (1280, 720), (1280, 720), "480p", "mp4", "as it is"),   # the name goes with the file
    ("bt601", True, (1280, 720), (1280, 720), "480p", "avi", "as it is"),   # players' guess at SD is its BT.601
    ("bt601", True, (1280, 720), (1280, 720), None, "avi", "into bt709"),   # named BT.601 HD: players guess BT.709
    ("bt601", True, (1280, 720), (720, 1280), None, "ogv", "into bt709"),   # ... turned, still HD
    ("bt709", True, (720, 480), (720, 480), None, "wmv", "into bt601"),     # named BT.709 SD: players guess BT.601
    ("bt709", True, (720, 480), (720, 480), None, "asf", "into bt601"),
    ("bt709", True, (1280, 720), (1280, 720), None, "avi", "as it is"),     # the guess at HD is its BT.709
    ("bt601", True, (720, 480), (720, 480), None, "ogv", "as it is"),       # the guess at SD is its BT.601
    ("bt601", True, (1280, 720), (1280, 720), None, "mp4", "as it is"),     # MP4 holds the name
    ("", False, (1280, 720), (1280, 720), "480p", "mp4", "as it is"),       # RGB pictures: _into_yuv's
])
def test_keep_matrix_names_or_converts_only_what_players_would_misread(own, named, src, size, video_size, fmt, want):
    tokens = registry.running(options.clean({"video_size": video_size} if video_size else {}), [], [])
    try:
        args = media.video_args(fmt)
        got = media._keep_matrix(args, _colours(own, src, named) if own else {}, {"width": size[0], "height": size[1]},
                                 fmt)
    finally:
        registry.reset(tokens)
    if want == "as it is":
        assert got == args
        return
    how, matrix = want.split()
    vf = got[got.index("-vf") + 1]
    if how == "tag":
        assert vf.endswith(f"setparams=colorspace={matrix}") and got[-2:] == ["-colorspace", matrix]
        assert "out_color_matrix" not in vf
    else:
        assert f"scale=out_color_matrix={matrix}:out_range=tv,format=yuv420p" in vf and "-colorspace" not in got
        assert vf.index("setparams=colorspace=") < vf.index("out_color_matrix")  # read as made, then put into it


@needs_ffmpeg
@pytest.mark.parametrize("src,opts,fmt", [
    ("hd", {"video_size": "480p"}, "mp4"), ("hd", {"video_size": "480p"}, "avi"),
    ("hd", {"area": "0,0,50,50"}, "mkv"), ("hd", {"area": "0,0,50,50"}, "wmv"),
    ("sd", {"rotate": "right"}, "mp4"), ("sd", {"rotate": "right"}, "ogv"),
    ("phone", {}, "mp4"), ("phone", {}, "avi"),
    ("hd709", {"video_size": "480p"}, "avi"), ("sd601", {"rotate": "right"}, "wmv"),
])
def test_video_made_sd_or_hd_keeps_its_colours_as_players_read_it(clips, tmp_path, src, opts, fmt):
    """The result read as players read it (its name, or its size's) is the colours drawn; the control, the other
    matrix (which players used before for these), is off by several levels."""
    out = pipeline.convert(clips[src], fmt, tmp_path / "o", options=opts)
    st = _probe(out)
    made = "bt709" if src.startswith("hd") else "bt601"
    crossed = media.hd_colours(int(st["width"]), int(st["height"])) != (made == "bt709")
    assert crossed, st  # each case crosses the line
    read = _players(out)
    other = "bt601" if read == "bt709" else "bt709"
    good, bad = _error(out, read), _error(out, other)
    assert good < 3.0, (good, bad)
    assert bad > good + 4.0, (good, bad)
    if fmt in media.NAMELESS:
        assert str(st.get("color_space") or "unknown") == "unknown"
    else:
        assert st.get("color_space") == ("bt709" if made == "bt709" else "smpte170m")


@needs_ffmpeg
def test_what_doesnt_cross_the_line_is_left_as_it_was(clips, tmp_path, monkeypatch):
    """Untagged HD kept HD (turned: 720x1280, and to AVI), untagged SD kept SD (480p), a named HD file made SD, a
    named BT.601 HD one made SD in AVI (players' guess is its matrix), named BT.709 HD and BT.601 SD in AVI at their
    size (the guess is theirs), and each as it is: the same file as the chain without this step (_keep_matrix doing
    nothing). Controls: a case that crosses the line, and named BT.601 HD in AVI at its size (10b5), come out
    another file that way, so the comparison can tell."""
    import hashlib

    def run(src: str, opts: dict, fmt: str, where: str, old: bool) -> Path:
        with monkeypatch.context() as m:
            if old:
                m.setattr(media, "_keep_matrix", lambda args, *a, **k: args)
            return pipeline.convert(clips[src], fmt, tmp_path / where, options=opts)

    def same(a: Path, b: Path) -> bool:
        """The same file, or for MKV (its segment id is new each time) the same name and decoded YUV."""
        if hashlib.md5(a.read_bytes()).digest() == hashlib.md5(b.read_bytes()).digest():
            return True
        if a.suffix != ".mkv" or _probe(a).get("color_space") != _probe(b).get("color_space"):
            return False
        raw = [subprocess.run([FFMPEG, *Q, "-i", str(x), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"],
                              capture_output=True, check=True, creationflags=engines.NO_WINDOW).stdout for x in (a, b)]
        return raw[0] == raw[1]
    for i, (src, opts, fmt) in enumerate((("hd", {"rotate": "right"}, "mp4"), ("hd", {"rotate": "right"}, "avi"),
                                          ("sd", {"video_size": "480p"}, "mp4"), ("hd709", {"video_size": "480p"}, "mp4"),
                                          ("hd", {}, "mp4"), ("sd", {}, "avi"), ("hd709", {}, "mkv"),
                                          ("hd601", {"video_size": "480p"}, "avi"), ("hd709", {}, "avi"),
                                          ("sd601", {}, "avi"))):
        new, old = run(src, opts, fmt, f"n{i}", False), run(src, opts, fmt, f"o{i}", True)
        assert same(new, old), (src, opts, fmt)
    # control: untagged HD made 480p is another file (named BT.709) than the old chain's
    new, old = run("hd", {"video_size": "480p"}, "mp4", "cn", False), run("hd", {"video_size": "480p"}, "mp4", "co", True)
    assert not same(new, old) and _players(new) == "bt709" and _players(old) == "bt601"
    new, old = run("hd601", {}, "avi", "dn", False), run("hd601", {}, "avi", "do", True)
    assert not same(new, old)


@needs_ffmpeg
@pytest.mark.parametrize("src,opts,fmt", [("hd601", {}, "avi"), ("hd601", {"rotate": "right"}, "avi"),
                                          ("hd601", {}, "wmv"), ("hd601", {}, "ogv"), ("sd709", {}, "avi"),
                                          ("sd709", {}, "asf")])
def test_a_named_video_in_a_format_without_names_is_read_right_at_its_size(clips, tmp_path, src, opts, fmt):
    """Named BT.601 HD and named BT.709 SD put into AVI, WMV, ASF or OGV at their size: the name is lost and players
    read the result by its size (_players), which now gives the colours drawn; the control, the matrix the source
    names (what players needed before, but can't know), is off by several levels. The old chain is the other
    control: read by its size it was several levels off (the 4 known failures of 10b4)."""
    out = pipeline.convert(clips[src], fmt, tmp_path / "o", options=opts)
    st = _probe(out)
    assert str(st.get("color_space") or "unknown") == "unknown"  # no name in these formats
    read = _players(out)
    assert read == ("bt709" if src == "hd601" else "bt601")
    named = "bt601" if src == "hd601" else "bt709"
    good, bad = _error(out, read), _error(out, named)
    assert good < 3.0, (good, bad)
    assert bad > good + 4.0, (good, bad)
    old = tmp_path / f"old.{fmt}"
    subprocess.run([FFMPEG, *Q, "-i", str(clips[src]), *media.VIDEO_ARGS[fmt], str(old)], check=True,
                   creationflags=engines.NO_WINDOW)
    if not opts:
        assert _error(old, read) > _error(out, read) + 4.0


@needs_ffmpeg
def test_the_old_way_reads_crossed_video_with_the_wrong_matrix(clips, tmp_path):
    """Control for the tests above: the conversion as it was before 10b4 (untagged HD scaled to 480p, nothing named)
    is read by players as BT.601, several levels off, so those tests can tell."""
    out = tmp_path / "old.mp4"
    subprocess.run([FFMPEG, *Q, "-i", str(clips["hd"]), "-vf", "scale=-2:480", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(out)], check=True, creationflags=engines.NO_WINDOW)
    assert _players(out) == "bt601"
    assert _error(out, "bt601") > _error(out, "bt709") + 4.0


# ---- Backwards: the first frame, and the joins

@pytest.fixture(scope="module")
def numbered(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    from framenum import make
    d = tmp_path_factory.mktemp("num")
    return {rate: make(d / f"n{rate.replace('/', '_')}.mp4", FFMPEG, fps=rate, frames=150)
            for rate in ("30", "30000/1001", "25", "60")}


def _all_numbers(path: Path) -> list:
    import numpy as np
    from framenum import number
    raw = subprocess.run([FFMPEG, *Q, "-i", str(path), "-vf", "scale=320:240:flags=neighbor", "-f", "rawvideo", "-pix_fmt",
                          "rgb24", "-"], capture_output=True, check=True, creationflags=engines.NO_WINDOW).stdout
    return [number(f) for f in np.frombuffer(raw, np.uint8).reshape(-1, 240, 320, 3)]


def _backwards(src: Path, fps: float, n: int, keep: int, dst: Path) -> list:
    start, end = round(n / fps, 3), round((n + keep) / fps, 3)
    out = pipeline.convert(src, "avi", dst, options={"start": f"{start:.3f}", "end": f"{end:.3f}", "reverse": "yes"})
    return _all_numbers(out)


@needs_ffmpeg
@pytest.mark.parametrize("rate,n", [("30", 47), ("30", 46), ("30000/1001", 41), ("25", 10), ("60", 59)])
def test_backwards_starts_on_frame_n_with_nothing_twice_or_missing_at_the_joins(numbered, tmp_path, monkeypatch, rate, n):
    """Start at frame N (to the millisecond: 47 at 30 fps is 1.567, after the frame's 1.5667) and 60 frames kept,
    taken apart in pieces of 15 frames (3 joins): every frame from N + 59 down to N, once each."""
    monkeypatch.setattr(media, "REVERSE_PIECE", 1)  # the fewest frames a piece holds (15)
    fps = 30000 / 1001 if rate == "30000/1001" else float(rate)
    got = _backwards(numbered[rate], fps, n, 60, tmp_path / "b")
    assert got == list(range(n + 59, n - 1, -1)), got


@needs_ffmpeg
def test_backwards_without_the_half_millisecond_started_a_frame_late(numbered, tmp_path, monkeypatch):
    """Control for the test above: seeking to the time as kept (Latheport before 10b4) where N's time rounds up (47
    at 30 fps) gives frames N + 60 down to N + 1, with a frame twice at each of the 3 joins (92, 77, 62), so the test
    can tell; one that rounds down (46) is right either way."""
    monkeypatch.setattr(media, "REVERSE_PIECE", 1)
    monkeypatch.setattr(media, "SEEK_SLACK", 0.0)
    old = _backwards(numbered["30"], 30.0, 47, 60, tmp_path / "up")
    assert old[0] == 107 and old[-1] == 48 and len(old) == 63
    assert [a for a, b in itertools.pairwise(old) if a == b] == [92, 77, 62]
    assert _backwards(numbered["30"], 30.0, 46, 60, tmp_path / "down") == list(range(105, 45, -1))


# ---- the probes a conversion runs

@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["wmv", "ogv", "mp4"])
def test_a_plain_conversion_probes_the_file_once(clips, tmp_path, monkeypatch, fmt):
    """WMV and OGV asked ffprobe twice (the sound's rate, then the picture); now once, as MP4 always did. Control:
    the count is of real calls (it sees the one)."""
    calls = []
    real = media.probe
    monkeypatch.setattr(media, "probe", lambda src, **kw: calls.append(src) or real(src, **kw))
    pipeline.convert(clips["sd"], fmt, tmp_path / fmt, options={})
    assert len(calls) == 1, calls


# ---- the editor's paused still and Save this frame

STILL_N = (1, 10, 45, 46, 47, 100)


@pytest.fixture(scope="module")
def numbered_rates(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    from framenum import make
    d = tmp_path_factory.mktemp("still")
    return {rate: make(d / f"s{rate.replace('/', '_')}.mp4", FFMPEG, fps=rate, frames=110)
            for rate in ("25", "30000/1001", "30", "50", "60")}


def _has_reelport() -> bool:
    from latheport.editor import playback
    return playback._reelport() is not None


@needs_ffmpeg
@pytest.mark.skipif(not _has_reelport(), reason="reelport (frames for the host) not here")
@pytest.mark.parametrize("rate", ["25", "30000/1001", "30", "50", "60"])
def test_the_paused_still_and_the_saved_frame_are_the_frame_the_editor_shows(numbered_rates, tmp_path, rate):
    """reelport's frame N (its number and its own time, which the editor keeps as where it is) against the editor's
    still and saved frame at that time. Control: the still at frame N + 1's time shows another number."""
    import shutil

    import numpy as np
    from framenum import number
    from m10cross import _reelport_numbered
    from PIL import Image

    from latheport.editor import playback
    fps = 30000 / 1001 if rate == "30000/1001" else float(rate)
    src = tmp_path / "v.mp4"
    shutil.copy(numbered_rates[rate], src)  # a saved frame goes next to the video
    shown = _reelport_numbered(src, [(n + 0.25) / fps for n in STILL_N], fps)
    assert all(s is not None for s in shown), shown
    for pts, num in shown:
        assert number(np.asarray(playback.still(src, pts, {}, (320, 240), ""))) == num, (pts, num)
        saved = playback.save_frame(src, pts, {}, "")
        with Image.open(saved) as im:
            assert number(np.asarray(im.convert("RGB"))) == num, (pts, num)
        saved.unlink()
        assert number(np.asarray(playback.still(src, pts + 1 / fps, {}, (320, 240), ""))) != num


@needs_ffmpeg
def test_the_old_still_took_the_next_frame_where_the_time_rounds_up(numbered_rates):
    """Control for the test above: the time to 3 decimals (the editor before 10b4) gives frame 48 for frame 47 of a
    30 fps video (1.56667 s as "1.567"), and 46 for 46 (1.53333 as "1.533"), so the test can tell."""
    import numpy as np
    from framenum import number
    src = numbered_rates["30"]
    for n, want in ((47, 48), (46, 46)):
        raw = subprocess.run([FFMPEG, *Q, "-ss", f"{n / 30:.3f}", "-i", str(src), "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True, creationflags=engines.NO_WINDOW).stdout
        assert number(np.frombuffer(raw, np.uint8).reshape(240, 320, 3)) == want
