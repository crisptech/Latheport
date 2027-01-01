"""One colour rule for video that names no colour matrix (M10 stage 10b2): BT.709 when it's 1280 or more wide or has
more than 576 lines, else BT.601 (media.hd_colours, reelport's rule); a named matrix always wins. Pictures made from
video (GIF and so every picture format, animated WebP) take it, and a picture laid over a video goes into the video's
colours as players read them. Every check has a control that must fail."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest

from latheport import engines, options, pipeline
from latheport.converters import media

FFMPEG = engines.find("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="FFmpeg isn't installed")
SETPARAMS = {"bt709": "bt709", "bt601": "bt470bg"}
TAG = {"bt601": ["-colorspace", "bt470bg", "-color_primaries", "bt470bg", "-color_trc", "smpte170m"],
       "bt709": ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]}


def test_the_rule_by_size_and_by_name():
    for w, h in ((1280, 544), (1024, 768), (1280, 720), (1920, 1080), (720, 577), (3840, 2160)):
        assert media.hd_colours(w, h), (w, h)
        assert media.guessed_matrix(w, h, "unknown") == "bt709", (w, h)
    for w, h in ((1024, 576), (720, 480), (640, 360), (1279, 576), (720, 576)):
        assert not media.hd_colours(w, h), (w, h)
        assert media.guessed_matrix(w, h, "unknown") == "", (w, h)  # FFmpeg's own BT.601 is right
    for unnamed in ("", None, "unknown", "unspecified", "reserved"):
        assert media.guessed_matrix(1920, 1080, unnamed) == "bt709"
    # controls: a named matrix wins over the size (FFmpeg reads the name), and the editor's old rule (720 lines
    # and up) disagreed on the sizes this stage settles
    for named in ("bt709", "bt470bg", "smpte170m", "bt2020nc", "fcc", "smpte240m"):
        assert media.guessed_matrix(1920, 1080, named) == "" and media.guessed_matrix(640, 360, named) == ""
    old = lambda w, h: h >= 720
    assert not old(1280, 544) and media.hd_colours(1280, 544)
    assert media.matrix_filters("bt709") == ["setparams=colorspace=bt709"] and media.matrix_filters("") == []


def _make(path: Path, size: str, tag: str = "") -> Path:
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
                    "-t", "2", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                    *TAG.get(tag, []), str(path)], check=True, creationflags=engines.NO_WINDOW)
    return path


def _ffmpeg_frame(path: Path, n: int, matrix: str):
    """FFmpeg's frame n read with that matrix (named over whatever the file says)."""
    import numpy as np
    from PIL import Image
    png = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(path), "-vf",
                          f"select=eq(n\\,{n}),setparams=colorspace={SETPARAMS[matrix]}", "-frames:v", "1", "-f", "image2pipe",
                          "-c:v", "png", "-"], capture_output=True, check=True, creationflags=engines.NO_WINDOW).stdout
    with Image.open(io.BytesIO(png)) as im:
        return np.asarray(im.convert("RGB"))


def _first(path: Path):
    import numpy as np
    from PIL import Image
    with Image.open(path) as im:
        im.seek(0)
        return np.asarray(im.convert("RGB"))


def _psnr(a, b, k: int = 1) -> float:
    """PSNR of k x k pixel means (k = 8 averages out a GIF's dithering)."""
    import numpy as np
    a, b = a.astype(np.float64), b.astype(np.float64)
    if k > 1:
        h, w = a.shape[0] // k * k, a.shape[1] // k * k
        a, b = (x[:h, :w].reshape(h // k, k, w // k, k, 3).mean(axis=(1, 3)) for x in (a, b))
    mse = float(((a - b) ** 2).mean())
    return 99.0 if mse == 0 else 10 * np.log10(255 ** 2 / mse)


def _landed(x, path: Path) -> int:
    """Which of the video's first frames x is (a GIF at 12 frames a second can start on the second), whichever
    FFmpeg frame it's closest to read with either matrix."""
    return max(range(3), key=lambda n: max(_psnr(x, _ffmpeg_frame(path, n, m), 8) for m in ("bt709", "bt601")))


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    d = tmp_path_factory.mktemp("rule")
    return {
        "w544": (_make(d / "w544.mp4", "1280x544"), "bt709"),    # untagged, HD by its width
        "w768": (_make(d / "w768.mp4", "1024x768"), "bt709"),    # untagged, HD by its height
        "w576": (_make(d / "w576.mp4", "1024x576"), "bt601"),    # untagged SD
        "hd601": (_make(d / "hd601.mp4", "1280x720", "bt601"), "bt601"),  # named: kept at HD
        "sd709": (_make(d / "sd709.mp4", "640x360", "bt709"), "bt709"),   # named: kept at SD
        "hd709": (_make(d / "hd709.mp4", "1280x720", "bt709"), "bt709"),  # named HD: its WebP was 27 dB off
    }


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["w544", "w768", "w576", "hd601", "sd709", "hd709"])
def test_pictures_made_from_video_have_the_colours_players_show(clips, tmp_path, kind):
    """A video to PNG (through a GIF: 256 colours, compared by 8 x 8 pixel means) and to animated WebP has the colours
    of FFmpeg's frame read with the rule's matrix (a named BT.709's WebP: test_into_video, against reelport's frame).
    Controls: the other matrix, and frame 30 later, both clearly further."""
    path, rule = clips[kind]
    other = "bt601" if rule == "bt709" else "bt709"
    opts = {"video_size": "2160p"}  # nothing scaled
    png = _first(pipeline.convert(path, "png", tmp_path / "png", options=opts))
    n = _landed(png, path)
    right, wrong, later = (_ffmpeg_frame(path, k, m) for k, m in ((n, rule), (n, other), (n + 30, rule)))
    match, ctl_other, ctl_later = _psnr(png, right, 8), _psnr(png, wrong, 8), _psnr(png, later, 8)
    # here (blocks): match 41 to 44 dB, the other matrix 24 to 25, frame 30 later about 18
    assert match > 35 and ctl_other < match - 8 and ctl_later < match - 8, (kind, match, ctl_other, ctl_later)
    if kind.endswith("709"):
        return  # FFmpeg's other reading of a named BT.709 is only 28 dB off its own: test_into_video checks these
    webp = _first(pipeline.convert(path, "webp", tmp_path / "webp", options=opts))
    n = _landed(webp, path)
    right, wrong, later = (_ffmpeg_frame(path, k, m) for k, m in ((n, rule), (n, other), (n + 30, rule)))
    match, ctl_other, ctl_later = _psnr(webp, right), _psnr(webp, wrong), _psnr(webp, later)
    # here: match 28.5 to 29.7 dB (libwebp's chroma against FFmpeg's), the other matrix 23, frame 30 later 17.6 to 19
    assert match > 26 and ctl_other < match - 4 and ctl_later < match - 8, (kind, match, ctl_other, ctl_later)


@needs_ffmpeg
def test_the_rule_is_what_the_conversion_uses_not_ffmpegs_own_guess(clips, tmp_path, monkeypatch):
    """Control for the test above: with the matrix taken away (FFmpeg's BT.601 at every size), untagged HD's PNG and
    WebP take the other matrix's colours."""
    path, _ = clips["w544"]
    real = media.probe
    monkeypatch.setattr(media, "probe", lambda src, **kw: dict(real(src, **kw), matrix=""))
    opts = {"video_size": "2160p"}
    png = _first(pipeline.convert(path, "png", tmp_path / "png", options=opts))
    webp = _first(pipeline.convert(path, "webp", tmp_path / "webp", options=opts))
    for x, k, gap in ((png, 8, 8), (webp, 1, 4)):
        n = _landed(x, path)
        right, wrong = _ffmpeg_frame(path, n, "bt709"), _ffmpeg_frame(path, n, "bt601")
        assert _psnr(x, wrong, k) > _psnr(x, right, k) + gap, (k, _psnr(x, wrong, k), _psnr(x, right, k))


PATCHES = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255), (200, 120, 40)]


def _logo(tmp_path: Path) -> Path:
    from PIL import Image
    logo = Image.new("RGBA", (len(PATCHES) * 64, 64), (0, 0, 0, 0))
    for i, c in enumerate(PATCHES):
        logo.paste(Image.new("RGBA", (64, 64), (*c, 255)), (i * 64, 0))
    out = tmp_path / "patches.png"
    logo.save(out)
    return out


def _shown(path: Path, matrix: str):
    """Frame 15 of a video as players show it: read with `matrix` (the rule's, for an untagged video)."""
    return _ffmpeg_frame(path, 15, matrix)


def _patch_error(frame, tmp_path: Path, opts: dict, src: Path) -> float:
    """The mean error (levels) inside the solid patches of the picture laid over, as the conversion draws it."""
    import numpy as np
    from PIL import Image

    from latheport import registry
    tokens = registry.running(options.clean(opts), [], [])
    try:
        _, layer_png, _ = media.picture_effects(media.probe(src), tmp_path, sized_later=True)
    finally:
        registry.reset(tokens)
    with Image.open(layer_png) as im:
        layer = np.asarray(im.convert("RGBA")).astype(int)
    rgb, inside = layer[:, :, :3], layer[:, :, 3] == 255
    for dy in range(-3, 4):  # solid 3 pixels round: the patches' middles
        for dx in range(-3, 4):
            inside &= np.all(np.roll(rgb, (dy, dx), (0, 1)) == rgb, axis=2)
    assert inside.sum() > 200  # SD: 306 pixels, HD: 2,520
    return float(np.abs(frame.astype(int) - rgb)[inside].mean())


@pytest.fixture(scope="module")
def hd(tmp_path_factory):
    if not FFMPEG:
        pytest.skip("FFmpeg isn't installed")
    d = tmp_path_factory.mktemp("overlay")
    return _make(d / "hd.mp4", "1280x720")


@needs_ffmpeg
def test_a_picture_laid_over_untagged_hd_keeps_its_colours_and_the_video_its_own(hd, tmp_path, monkeypatch):
    """The watermark picture's solid colours come out as they are on untagged HD read as players read it (BT.709),
    and the rest of the frame is what the conversion without it gives. Control: FFmpeg's own way (the picture put
    into BT.601) is many levels off."""
    import numpy as np
    opts = {"watermark_image": str(_logo(tmp_path)), "watermark_opacity": 100, "watermark_at": "top-left"}
    out = _shown(pipeline.convert(hd, "mp4", tmp_path / "a", options=opts), "bt709")
    err = _patch_error(out, tmp_path, opts, hd)
    real = media.probe
    monkeypatch.setattr(media, "probe", lambda src, **kw: dict(real(src, **kw), matrix=""))
    old = _shown(pipeline.convert(hd, "mp4", tmp_path / "b", options=opts), "bt709")
    monkeypatch.undo()
    old_err = _patch_error(old, tmp_path, opts, hd)
    # here: 0.8 levels, FFmpeg's own way 7.2 (red shows as 255, 24, 0)
    assert err < 2.5 and old_err > err + 4, (err, old_err)
    # sepia (worked on in RGB) with the picture laid over: the frame round it is sepia's alone, as it is with no
    # picture laid over (the old way it was about a level off in red and blue)
    sep = dict(opts, colour="sepia")
    both = _shown(pipeline.convert(hd, "mp4", tmp_path / "c", options=sep), "bt709").astype(int)
    alone = _shown(pipeline.convert(hd, "mp4", tmp_path / "d", options={"colour": "sepia"}), "bt709").astype(int)
    below = (slice(200, 720), slice(0, 1280))  # the logo is in the top-left corner, under 120 lines
    drift = np.abs((both - alone)[below].reshape(-1, 3).mean(axis=0)).max()
    assert drift < 0.3, drift


@needs_ffmpeg
def test_a_picture_laid_over_sd_or_named_video_is_as_before(tmp_path):
    """Nothing changes where FFmpeg's reading is right: untagged SD (BT.601) and a named matrix (the overlay takes
    the video's name). Control: the same frame read with the other matrix is many levels off."""
    opts = {"watermark_image": str(_logo(tmp_path)), "watermark_opacity": 100, "watermark_at": "top-left"}
    for name, size, tag, rule in (("sd", "640x360", "", "bt601"), ("hd709", "1280x720", "bt709", "bt709")):
        src = _make(tmp_path / f"{name}.mp4", size, tag)
        assert media.probe(src)["matrix"] == ""
        dst = pipeline.convert(src, "mp4", tmp_path / name, options=opts)
        err = _patch_error(_shown(dst, rule), tmp_path, opts, src)
        other = _patch_error(_shown(dst, "bt709" if rule == "bt601" else "bt601"), tmp_path, opts, src)
        assert err < 2.5 and other > err + 4, (name, err, other)
