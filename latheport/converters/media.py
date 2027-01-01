"""Audio and video via FFmpeg: converting, and cutting (Start at / End at), fitting in a size,
evening out loudness, joining several files into one, and effects (turned, cropped, recoloured,
text and a watermark, faster, slower or backwards)."""

import contextlib
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

from .. import engines, options, overlay
from ..errors import ConversionError
from ..losses import loss
from ..options import area_box, parse_time, show_time
from ..registry import converter, expect, note, option
from .images import (
    WARMTH,
    blur_sigma,
    editor_notes,
    hide_box,
    pixel_grid,
    straighten_scale,
)

EVEN = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]  # H.264/yuv420p needs even dimensions
# FFmpeg can't read back Theora under 18 pixels a side: smaller pictures are enlarged, shape kept
THEORA_MIN = 18
_GROW = f"max(1,{THEORA_MIN}/min(iw,ih))"
EVEN_THEORA = ["-vf", f"scale='trunc(iw*{_GROW}/2+0.5)*2':'trunc(ih*{_GROW}/2+0.5)*2'"]
H264 = ["-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p", *EVEN]
AAC = ["-c:a", "aac", "-b:a", "160k"]

AUDIO_ARGS = {
    "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    "wav": ["-c:a", "pcm_s16le"],
    "flac": ["-c:a", "flac"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "5"],
    "opus": ["-c:a", "libopus", "-b:a", "128k"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
    "aac": ["-c:a", "aac", "-b:a", "192k"],
    "wma": ["-c:a", "wmav2", "-b:a", "192k"],
    "aiff": ["-c:a", "pcm_s16be"],
    "ac3": ["-c:a", "ac3", "-b:a", "448k"],
    "amr": ["-c:a", "libopencore_amrnb", "-ar", "8000", "-ac", "1", "-b:a", "12.2k"],
    "mka": ["-c:a", "libopus", "-b:a", "160k"],
    "m4b": ["-c:a", "aac", "-b:a", "96k"],  # audiobooks: speech needs little
    "wv": ["-c:a", "wavpack", "-frame_size", "4096"],  # MP3's short first frame upsets it otherwise
    "caf": ["-c:a", "alac"],
    "mp2": ["-c:a", "mp2", "-b:a", "256k", "-ar", "44100"],  # MP2 has no 8 kHz mode (phone audio)
    "au": ["-c:a", "pcm_s16be"],
    "m4r": ["-c:a", "aac", "-b:a", "192k", "-t", "40", "-f", "ipod"],  # iPhone ringtones stop at 40 s
}

VIDEO_ARGS = {
    "mp4": [*H264, *AAC, "-movflags", "+faststart"],
    "m4v": [*H264, *AAC, "-movflags", "+faststart"],
    "mov": [*H264, *AAC],
    "mkv": [*H264, *AAC],
    "ts": [*H264, *AAC],
    "flv": [*H264, *AAC, "-ar", "44100"],
    "3gp": [*H264, *AAC, "-ar", "44100"],
    "webm": ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-pix_fmt", "yuv420p",
             "-c:a", "libopus", "-b:a", "128k"],
    "avi": ["-c:v", "mpeg4", "-q:v", "3", "-c:a", "libmp3lame", "-q:a", "3"],
    "wmv": ["-c:v", "wmv2", "-b:v", "4M", *EVEN, "-c:a", "wmav2", "-b:a", "192k"],
    "mpg": ["-c:v", "mpeg2video", "-q:v", "3", "-c:a", "mp2", "-b:a", "192k"],
    "ogv": ["-c:v", "libtheora", "-q:v", "7", "-pix_fmt", "yuv420p", *EVEN_THEORA, "-c:a", "libvorbis", "-q:a", "5"],
    "f4v": [*H264, *AAC],
    "asf": ["-c:v", "wmv2", "-b:v", "4M", *EVEN, "-c:a", "wmav2", "-b:a", "192k"],
    "vob": ["-c:v", "mpeg2video", "-q:v", "3", *EVEN, "-c:a", "ac3", "-b:a", "192k"],
}

# Hz: these encoders refuse anything finer and, unlike the rest, don't let FFmpeg choose a rate they take
TOP_RATE = {"wmav2": 48000, "libvorbis": 192000}
AUDIO = set(AUDIO_ARGS)
VIDEO = set(VIDEO_ARGS)
# FFmpeg reads these fine but can't (usefully) write them
AUDIO_IN = AUDIO | {"ape", "dsf", "dff"}
VIDEO_IN = VIDEO | {"mxf", "rm", "rmvb", "3g2"}


def ffmpeg(src: Path | list[Path], dst: Path | str, args: list[str], before: list[str] = ()) -> str:
    """Run FFmpeg on src (or several inputs, in order) into dst; before: input options for src
    (a start time). Returns what FFmpeg said (its stderr)."""
    exe = engines.require("ffmpeg")
    inputs = []
    for i, one in enumerate(src if isinstance(src, list) else [src]):
        # local files only: a playlist or concat file can't make FFmpeg fetch URLs
        inputs += ["-protocol_whitelist", "file", *(before if i == 0 else ()), "-i", str(one)]
    src = src[0] if isinstance(src, list) else src
    try:
        proc = engines.run([exe, "-hide_banner", "-nostdin", "-y", *inputs, *args, str(dst)])
        return getattr(proc, "stderr", "") or ""
    except ConversionError as exc:
        msg = str(exc)
        if "does not contain any stream" in msg or "matches no streams" in msg:
            kind = "subtitle" if "0:s:0" in args else "audio" if "-vn" in args else "video"
            raise ConversionError(f"{src.name} has no {kind} track to convert") from None
        if "only possible from text to text or bitmap to bitmap" in msg:
            raise ConversionError(f"{src.name}'s subtitles are pictures (DVD/Blu-ray style), not text") from None
        raise


# ---- colours: the matrix a video's picture is read with

UNNAMED = {"", "unknown", "unspecified", "reserved"}  # ffprobe's color_space for a video that names no matrix


def hd_colours(width: int, height: int) -> bool:
    """Whether a video of this size (as stored, before any turn) that names no colour matrix has HD colours
    (BT.709) rather than SD ones (BT.601): 1280 or more wide, or more than 576 lines. reelport's rule, and what
    players and browsers do; FFmpeg alone reads every such video as BT.601."""
    return width >= 1280 or height > 576


def guessed_matrix(width, height, color_space) -> str:
    """"bt709" when FFmpeg must be told how to read a video stream's colours (ffprobe's width, height and
    color_space): it names no matrix and has HD colours (hd_colours). "" when FFmpeg's own reading is right: a
    matrix named (FFmpeg reads the name), or SD (FFmpeg's BT.601)."""
    named = str(color_space or "") not in UNNAMED
    return "" if named or not hd_colours(int(width or 0), int(height or 0)) else "bt709"


def matrix_filters(matrix: str) -> list[str]:
    """The filter that makes FFmpeg read the picture with `matrix`, first in the chain (every conversion to RGB
    after it uses it; the pixels themselves don't change), or none."""
    return [f"setparams=colorspace={matrix}"] if matrix else []


def yuv_matrix(width: int, height: int) -> tuple[str, str]:
    """(FFmpeg's scale name, the name a video carries) of the matrix RGB goes into YUV with for a video of this size:
    the one players read it with when it names none (hd_colours). The video names it too where its format holds a
    name (MP4, MOV, MKV, WebM, MPG and the rest of H.264's; not AVI, WMV, ASF or OGV)."""
    return ("bt709", "bt709") if hd_colours(width, height) else ("bt601", "smpte170m")


NAMED = {"bt709": "bt709", "bt470bg": "bt601", "smpte170m": "bt601"}  # ffprobe's color_space: the matrix


def own_matrix(width, height, color_space, rgb: bool = False) -> str:
    """The matrix a video stream's YUV was made with, "bt709" or "bt601": the one it names, or for one that names
    none the one players read it with at its size as stored (hd_colours). "" for RGB pictures, or another matrix
    named (BT.2020 and the rest: left as they are)."""
    if rgb:
        return ""
    if str(color_space or "") not in UNNAMED:
        return NAMED.get(str(color_space), "")
    return "bt709" if hd_colours(int(width or 0), int(height or 0)) else "bt601"


RGB_PIXELS = re.compile(r"rgb|bgr|gbr|pal8|bayer")  # ffprobe's pix_fmt of pictures stored as RGB (or a palette)


def probe(src: Path, quick: bool = False) -> dict:
    """duration (s), width, height, fps, audio (bool) and rate (Hz) of a sound or video file, and for a video the
    matrix FFmpeg must be told to read its colours with ("matrix": guessed_matrix) and whether its pictures are
    stored as RGB ("rgb": a GIF, PNG in MOV, raw BGR in AVI...), and "colours": the matrix its YUV was made with
    ("own": own_matrix), whether it names one, and whether its size as stored is HD ("hd": hd_colours). Not with
    quick: "channels" of its sound, and "late": how long after the file's start the sound starts (s), where known.
    Asked of ffprobe (about 40 ms). quick: reelport answers when it reads every fact (a tenth of a millisecond;
    reelport_streams), else ffprobe; its duration and fps can differ from ffprobe's in the last digits, so only a
    caller that times nothing passes it."""
    streams = reelport_streams(src) if quick else None
    if streams is not None:
        return _facts(*streams)
    from ..assurance import _ffprobe
    exe = _ffprobe()
    if not exe:
        engines.require("ffmpeg")
        raise ConversionError("FFmpeg's ffprobe is missing: reinstall FFmpeg")
    out = subprocess.run([exe, "-v", "error", "-protocol_whitelist", "file", "-show_entries",
                          ("format=duration,start_time:stream=codec_type,width,height,avg_frame_rate,sample_rate,channels,start_time,disposition"
                           ",color_space,pix_fmt:stream_side_data=rotation"),
                          "-of", "json", str(src)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         check=False, timeout=60, creationflags=engines.NO_WINDOW, stdin=subprocess.DEVNULL)
    info = json.loads(out.stdout or "{}")
    streams = [st for st in info.get("streams", []) if not (st.get("disposition") or {}).get("attached_pic")]
    try:
        duration = float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        duration = 0.0
    facts = _facts(duration, streams)
    sound = next((st for st in streams if st.get("codec_type") == "audio"), {})
    facts["channels"] = int(sound.get("channels") or 0)
    with contextlib.suppress(KeyError, TypeError, ValueError):  # how long after the file's start the sound starts
        facts["late"] = max(0.0, float(sound["start_time"]) - float(info["format"]["start_time"]))
    return facts


def reelport_streams(src: Path) -> tuple[float, list[dict]] | None:
    """(duration, streams in ffprobe's shape) from reelport's probe, or None when it can't stand in for ffprobe:
    reelport isn't there or can't read the file, or a track lacks a fact probe needs (a video's size, pixel format
    or matrix: reelport names them only for the codecs whose headers it reads; a sound's rate), or a video file
    shows no video track."""
    try:
        import reelport
        m = reelport.probe(src)
    except (ImportError, OSError, RuntimeError, AttributeError, ValueError):
        return None
    streams = []
    for t in m.get("tracks", []):
        if t.get("ffmpeg"):  # reelport was told of FFmpeg (engines.to_reelport) and asked it
            return None
        if t.get("kind") == "video":
            if not (t.get("width") and t.get("height") and t.get("pix_fmt") and t.get("color_space")):
                return None
            streams.append({"codec_type": "video", "width": int(t["width"]), "height": int(t["height"]),
                            "avg_frame_rate": f"{float(t.get('fps') or 0.0)}/1", "color_space": t["color_space"],
                            "pix_fmt": t["pix_fmt"], "side_data_list": [{"rotation": int(t.get("rotation") or 0)}]})
        elif t.get("kind") == "sound":
            if not t.get("rate"):
                return None
            streams.append({"codec_type": "audio", "sample_rate": str(int(t["rate"]))})
    if not any(st["codec_type"] == "video" for st in streams) and src.suffix.lower().lstrip(".") in VIDEO_IN:
        return None
    return float(m.get("duration") or 0.0), streams


def _facts(duration: float, streams: list[dict]) -> dict:
    """probe's facts from the file's length and its streams as ffprobe shows them (attached pictures left out)."""
    facts = {"duration": duration, "audio": False, "rate": 48000}
    for st in streams:
        if st.get("codec_type") == "video" and st.get("width") and "width" not in facts:
            facts["width"], facts["height"] = int(st["width"]), int(st["height"])
            facts["matrix"] = guessed_matrix(st["width"], st["height"], st.get("color_space"))  # the size as stored
            facts["rgb"] = bool(RGB_PIXELS.search(str(st.get("pix_fmt") or "")))
            # the colours as stored: what _keep_matrix needs when the size crosses the HD/SD line
            facts["colours"] = {"own": own_matrix(st["width"], st["height"], st.get("color_space"), facts["rgb"]),
                                "named": str(st.get("color_space") or "") not in UNNAMED,
                                "hd": hd_colours(int(st["width"]), int(st["height"]))}
            turned = next((sd.get("rotation") for sd in st.get("side_data_list") or [] if "rotation" in sd), 0)
            if round(float(turned or 0)) % 180 == 90:  # a phone's upright video: FFmpeg turns the frames
                facts["width"], facts["height"] = facts["height"], facts["width"]
            num, _, den = str(st.get("avg_frame_rate", "0/1")).partition("/")
            try:
                fps = float(num) / float(den or 1)
            except (ValueError, ZeroDivisionError):
                fps = 0.0
            facts["fps"] = fps if 0 < fps <= 1000 else 25.0
        elif st.get("codec_type") == "audio" and not facts["audio"]:
            facts["audio"] = True
            facts["rate"] = int(st.get("sample_rate") or 48000)
    return facts


# ---- cutting: Start at / End at

SEEK_SLACK = 0.0005  # s: half the millisecond a time is kept to (options.parse_time)


def _span(info: dict) -> tuple[float, float]:
    """(start, length) chosen for this file, in seconds; ConversionError when it's outside the file."""
    start = parse_time(option("start")) if option("start") else 0.0
    end = parse_time(option("end")) if option("end") else None
    length = info["duration"]
    if length and start >= length:
        raise ConversionError(f"Start at {show_time(start)} is past the end ({show_time(length)} long)")
    stop = min(end, length) if end is not None and length else end if end is not None else length
    return start, max(0.0, (stop or 0.0) - start)


def _cut(info: dict, video: bool) -> tuple[list[str], list[str]]:
    """(input options, output options) for the cut, and the length the result should have."""
    if not option("start") and not option("end"):
        return [], []
    start, length = _span(info)
    # times are kept to the millisecond, and FFmpeg drops every frame before the one it's given: half a millisecond
    # earlier keeps the frame whose time rounds to it (a Start at set on a paused frame at 1.5667 s is 1.567)
    seek = start - SEEK_SLACK if video else start
    before = ["-ss", f"{seek:.4f}"] if start else []
    after = ["-t", f"{length:.3f}"] if option("end") else []
    # one frame of video, or a sound frame and the encoder's padding, either way
    within = max(1.0 / info.get("fps", 25.0) if video else 0.0, 0.06)
    shown = f"{show_time(start)} to {show_time(start + length)}"
    expect("duration", round(length, 3), f"Cut to {shown}", within=within)
    return before, after


# ---- loudness: EBU R128 in two passes, the way FFmpeg's loudnorm is meant to be used

LOUDNESS = {"streaming": (-14.0, -1.0), "broadcast": (-23.0, -1.0)}  # (integrated LUFS, true peak dBTP)


def _loudnorm(src: Path | list[Path], info: dict, before: list[str], cut: list[str], graph: list[str] = (),
              label: str = "") -> list[str]:
    """The audio filter that brings src (as cut) to the chosen loudness, measured first."""
    target, peak = LOUDNESS[option("loudness")]
    first = f"loudnorm=I={target}:TP={peak}:LRA=11:print_format=json"
    measure = [*graph[:-1], graph[-1] + f";[{label}]{first}[m]", "-map", "[m]"] if graph else ["-af", first]
    said = ffmpeg(src, "-", [*cut, "-vn", *measure, "-f", "null"], before)
    found = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", said)
    if not found:
        raise ConversionError("FFmpeg couldn't measure how loud it is")
    m = json.loads(found[-1])
    if m.get("input_i") in ("-inf", None) or not math.isfinite(float(m["input_i"])):
        note("It's silent: there's no loudness to even out")
        return []
    expect("loudness", target, f"Evened out to {target:g} LUFS", within=1.0)
    second = (f"loudnorm=I={target}:TP={peak}:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
              f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:"
              "linear=true")
    return [second, f"aresample={info.get('rate', 48000)}"]  # loudnorm works at 192 kHz


def _with_audio_filters(args: list[str], filters: list[str]) -> list[str]:
    if not filters:
        return args
    args = list(args)
    if "-ar" in args:  # the format's own rate (8 kHz for AMR) wins over the source's
        filters = [f for f in filters if not f.startswith("aresample=")]
    return ["-af", ",".join(filters), *args]


# ---- fitting in a size: a bitrate from the length, then two passes (x264 and VP9 hit it closely)

TWO_PASS = {"libx264", "libvpx-vp9"}
SIZE_SHARE = 0.96  # of the target, for the container and the encoder's overshoot


def _audio_kbps(total: float) -> int:
    return 128 if total > 1200 else 96 if total > 500 else 64


def _fit_video(args: list[str], info: dict, length: float, dst: Path) -> tuple[list[str], list[str] | None, int]:
    """(args, first-pass args or None, the short side it's scaled down to or 0) that keep a video at most
    target_size MB."""
    target = option("target_size")
    total = target * 8 * 1024 * 1024 * SIZE_SHARE / max(length, 0.1) / 1000  # kbit/s
    audio = _audio_kbps(total) if info.get("audio") else 0
    video = total - audio
    if video < 40:
        raise ConversionError(f"{show_time(length)} of video can't fit in {target} MB: pick a bigger size or cut it shorter")
    args = list(args)
    codec = args[args.index("-c:v") + 1]
    scaled = 0
    w, h, fps = info.get("width", 1280), info.get("height", 720), info.get("fps", 30.0)
    if option("fps"):
        fps = float(option("fps"))
    # more than this many bits a pixel looks no better: the file just comes out smaller than asked
    cap = w * h * fps * 0.15 / 1000
    if video > cap:
        video = cap
        note(f"It fits in {target} MB at full quality, so it's smaller than that")
    elif not option("video_size") and video * 1000 / (w * h * fps) < 0.03:
        short = max(240, int(math.sqrt(video * 1000 / 0.04 / fps * min(w, h) / max(w, h))) // 2 * 2)
        if short < min(w, h):
            args = _with_filters(args, [_short_side(short)])
            scaled = short
            why = f"Scaled down to {short}p so the picture stays clear at this size"
            long_side = round(max(w, h) * short / min(w, h) / 2) * 2
            expect("width", short if w < h else long_side, why, within=2)
            expect("height", long_side if w < h else short, why, within=2)
    for flag in ("-crf", "-q:v", "-b:v"):
        if flag in args:
            i = args.index(flag)
            del args[i:i + 2]
    rate = ["-b:v", f"{int(video)}k", "-maxrate", f"{int(video * 1.5)}k", "-bufsize", f"{int(video * 2)}k"]
    if audio:
        for flag in ("-b:a", "-q:a"):
            if flag in args:
                i = args.index(flag)
                del args[i:i + 2]
        args[args.index("-c:a") + 2:args.index("-c:a") + 2] = ["-b:a", f"{audio}k"]
    i = args.index("-c:v") + 2
    args[i:i] = rate
    expect("file_size", float(target), f"Fit in {target} MB", at_most=True)
    if codec not in TWO_PASS:
        return args, None, scaled
    log = str(dst.with_name(dst.stem + "-pass"))
    first = list(args)
    k = first.index("-c:a")
    del first[k:k + 2]
    first = [*first, "-an", "-pass", "1", "-passlogfile", log, "-f", "null"]
    return [*args, "-pass", "2", "-passlogfile", log], first, scaled


# MP3 and MP2 have fixed bitrates, and the encoder rounds up to the next one: take the one below
STEPS = {"mp3": (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
         "mp2": (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384)}


def _fit_audio(args: list[str], length: float, fmt: str) -> list[str]:
    target = option("target_size")
    kbps = int(target * 8 * 1024 * 1024 * SIZE_SHARE / max(length, 0.1) / 1000)
    if kbps < 24:
        raise ConversionError(f"{show_time(length)} of sound can't fit in {target} MB: pick a bigger size or cut it shorter")
    kbps = min(kbps, 320)
    if fmt in STEPS:
        kbps = max((k for k in STEPS[fmt] if k <= kbps), default=STEPS[fmt][0])
    args = list(args)
    for flag in ("-q:a", "-b:a"):
        if flag in args:
            i = args.index(flag)
            del args[i:i + 2]
    args[2:2] = ["-b:a", f"{kbps}k"]
    expect("file_size", float(target), f"Fit in {target} MB", at_most=True)
    return args


# ---- settings (options.py): each replaces what the args above say when it's chosen

LOSSY_AUDIO = {"mp3", "ogg", "opus", "m4a", "aac", "wma", "ac3", "mka", "m4b", "mp2", "m4r"}
# video_quality "smaller", "balanced" (what VIDEO_ARGS use) or "best": per encoder, the value of
# the flag that sets its quality
VIDEO_QUALITY = {"libx264": ("-crf", ("28", "23", "18")), "libvpx-vp9": ("-crf", ("38", "32", "24")),
                 "mpeg4": ("-q:v", ("6", "3", "2")), "mpeg2video": ("-q:v", ("6", "3", "2")),
                 "libtheora": ("-q:v", ("5", "7", "9")), "wmv2": ("-b:v", ("2M", "4M", "8M"))}
QUALITY_LEVELS = ("smaller", "balanced", "best")
GIF_FPS, GIF_WIDTH, WEBP_FPS, WEBP_WIDTH = 12, 640, 15, 800


def _short_side(n: int) -> str:
    """A scale filter fitting the shorter side to n pixels (720 for "720p", portrait or not), never enlarging."""
    return f"scale='if(gte(iw,ih),-2,min({n},iw))':'if(gte(iw,ih),min({n},ih),-2)'"


def _with_filters(args: list[str], filters: list[str]) -> list[str]:
    """args with filters run first (before the -vf the args already have, if any)."""
    if not filters:
        return args
    args = list(args)
    if "-vf" in args:
        i = args.index("-vf") + 1
        args[i] = ",".join([*filters, args[i]])
        return args
    return ["-vf", ",".join(filters), *args]


def _output_size(w: int, h: int, fmt: str, short: int = 0) -> tuple[int, int]:
    """The size a w x h picture comes out at in fmt: Video size (or short, a short side chosen to fit a file size)
    as _short_side scales it, then the format's even sizes (EVEN, EVEN_THEORA)."""
    size = option("video_size")
    n = int(str(size).rstrip("p")) if size else short
    if n and w >= h:
        w, h = round(w * min(n, h) / h / 2) * 2, min(n, h)
    elif n:
        w, h = min(n, w), round(h * min(n, w) / w / 2) * 2
    args = VIDEO_ARGS[fmt]
    if EVEN_THEORA[1] in args:
        grow = max(1, THEORA_MIN / min(w, h))
        return int(w * grow / 2 + 0.5) * 2, int(h * grow / 2 + 0.5) * 2
    return (w // 2 * 2, h // 2 * 2) if EVEN[1] in args else (w, h)


def _into_yuv(args: list[str], info: dict, fmt: str, short: int = 0) -> list[str]:
    """args for RGB pictures (a GIF, RGB-coded video) made into fmt's YUV video: put into it last in the chain with
    the matrix players read a video of the size it comes out at with (yuv_matrix; FFmpeg alone would use BT.601),
    and named so. info: the picture's size after the effects; short: as _output_size."""
    scale, name = yuv_matrix(*_output_size(info["width"], info["height"], fmt, short))
    into = f"scale=out_color_matrix={scale}:out_range=tv,format=yuv420p"
    args = list(args)
    if "-vf" in args:
        args[args.index("-vf") + 1] += f",{into}"
    else:
        args = ["-vf", into, *args]
    return [*args, "-colorspace", name]


NAMELESS = {"avi", "wmv", "asf", "ogv"}  # their video can't carry a matrix's name (players go by the size)


def _keep_matrix(args: list[str], colours: dict, info: dict, fmt: str, short: int = 0) -> list[str]:
    """args for YUV video read with the wrong matrix unless told: colours: the source's (probe's "colours", {} for
    RGB pictures). A video that names no matrix and whose size crosses the HD/SD line (hd_colours: an HD video made
    SD by Video size, a fit or a crop, an SD one turned on its side) is named with the one its YUV was made with,
    last in the chain, where fmt holds a name (the pixels as they are), and put into the one players read the new
    size with where it doesn't (AVI, WMV, ASF, OGV). A video that names one keeps the name where fmt holds it; where
    it doesn't, players guess by the size, so it is put into the matrix they'll guess at the output size when that's
    another (BT.601 HD, BT.709 SD), whether or not its size crosses the line. Anything else is left as it is.
    info: the picture's size after the effects; short: as _output_size."""
    own = colours.get("own", "")
    if not own:
        return args
    out = _output_size(info["width"], info["height"], fmt, short)
    if colours["named"]:
        if fmt not in NAMELESS or hd_colours(*out) == (own == "bt709"):
            return args  # the name goes with it, or players' guess at the output size is the matrix it names
    elif hd_colours(*out) == colours["hd"]:
        return args  # names none and stays on its side of the line: players read it as before
    name = "bt709" if own == "bt709" else "smpte170m"
    if fmt in NAMELESS:
        tail, extra = (f"setparams=colorspace={name},scale=out_color_matrix={yuv_matrix(*out)[0]}:out_range=tv,"
                       "format=yuv420p"), []
    else:  # setparams first: -colorspace alone makes FFmpeg convert YUV that names nothing as if it were BT.601
        tail, extra = f"setparams=colorspace={name}", ["-colorspace", name]
    args = list(args)
    if "-vf" in args:
        args[args.index("-vf") + 1] += f",{tail}"
    else:
        args = ["-vf", tail, *args]
    return [*args, *extra]


def _picture_filters() -> list[str]:
    fps, size = option("fps"), option("video_size")
    return ([f"fps={int(fps)}"] if fps else []) + ([_short_side(int(str(size).rstrip("p")))] if size else [])


def video_args(fmt: str) -> list[str]:
    args = list(VIDEO_ARGS[fmt])
    level = option("video_quality")
    codec = args[args.index("-c:v") + 1]
    if level in QUALITY_LEVELS and codec in VIDEO_QUALITY:
        flag, values = VIDEO_QUALITY[codec]
        args[args.index(flag) + 1] = values[QUALITY_LEVELS.index(level)]
    return _with_filters(args, _picture_filters())


def audio_args(fmt: str) -> list[str]:
    args = list(AUDIO_ARGS[fmt])
    rate = option("bitrate")
    if rate and fmt in LOSSY_AUDIO:
        for flag in ("-q:a", "-b:a"):  # a fixed rate in place of the format's own quality
            if flag in args:
                i = args.index(flag)
                del args[i:i + 2]
        args[2:2] = ["-b:a", f"{int(rate)}k"]
    return args


def animation_args(fps: int, width: int, tail: list[str]) -> list[str]:
    """A GIF's or WebP's -vf and the rest. Each of its frames is the video's frame on screen at that time (to the
    millisecond), so the first is the frame it starts on: FFmpeg's fps on its own takes the last frame within half
    a frame of each time, the next frame or two of a 25, 30 or 60 fps video."""
    size = option("video_size")
    scale = _short_side(int(str(size).rstrip("p"))) if size else f"scale='min({width},iw)':-1"
    pick = f"setpts=PTS-{2 * SEEK_SLACK:g}/TB,fps={int(option('fps', fps))}:round=up"
    return ["-vf", f"{pick},{scale}:flags=lanczos{tail[0]}", *tail[1:]]


def _gif_args() -> list[str]:
    return animation_args(GIF_FPS, GIF_WIDTH, [",split[a][b];[a]palettegen[p];[b][p]paletteuse", "-loop", "0"])


def _webp_args() -> list[str]:
    return animation_args(WEBP_FPS, WEBP_WIDTH, ["", "-c:v", "libwebp_anim", "-quality", "75", "-loop", "0", "-an"])


def _size_words(opts: dict, width: int) -> str:
    return f"at most {opts['video_size']}" if opts.get("video_size") else f"at most {width} pixels wide"


# ---- effects: turned, cropped, recoloured, text on top, faster, slower or backwards

QUARTER_FILTERS = {1: "transpose=1", 2: "hflip,vflip", 3: "transpose=2"}


def turn_filters(turn: str) -> list[str]:
    """FFmpeg filters for a Turn setting: mirrored first, then turned clockwise."""
    mirrored, quarters = options.orientation(turn)
    return (["hflip"] if mirrored else []) + ([QUARTER_FILTERS[quarters]] if quarters else [])
COLOUR_FILTERS = {"bw": "hue=s=0", "sepia": "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131"}
PICTURE_EFFECTS = ("rotate", "straighten", "hides", "crop", "area", "adjust", "colour", "marks", "texts", "watermark",
                   "watermark_at", "watermark_image", "watermark_opacity")
TIME_EFFECTS = ("speed", "pitch", "reverse")
REVERSE_MOST = 600  # seconds: backwards takes the whole thing apart, a piece at a time
REVERSE_PIECE = 4e8  # bytes of frames a piece holds at most (and at most 10 s, at least 15 frames)
SHAPES = {"square": (1, 1), "4:5": (4, 5), "16:9": (16, 9), "9:16": (9, 16)}


def _speed() -> float:
    return float(option("speed") or 1)


def _effects_set() -> bool:
    return any(option(k) for k in PICTURE_EFFECTS + TIME_EFFECTS if k not in ("pitch", "watermark_at", "watermark_opacity"))


def _crop_box(w: int, h: int) -> tuple[int, int, int, int] | None:
    """(x, y, width, height) to keep of a w x h frame: chosen by hand or a shape from the middle,
    even sizes (most encoders need them), or None."""
    area, shape = option("area"), option("crop")
    if area:
        x0, y0, x1, y1 = area_box(area, w, h)
    elif shape:
        sw, sh = SHAPES[shape]
        cw, ch = (round(h * sw / sh), h) if w * sh > h * sw else (w, round(w * sh / sw))
        x0, y0 = (w - cw) // 2, (h - ch) // 2
        x1, y1 = x0 + cw, y0 + ch
    else:
        return None
    cw, ch = max(2, (x1 - x0) // 2 * 2), max(2, (y1 - y0) // 2 * 2)
    return min(x0, w - cw), min(y0, h - ch), cw, ch


def _even(n: float) -> int:
    return max(2, math.ceil(n / 2) * 2)


def hide_filters(hides: list[dict], w: int, h: int) -> list:
    """Filters that hide parts of a w x h frame: a covered part is a filled box; a blurred or pixelated
    one is a step _graph splits off, changes and lays back ({"part": (x, y, w, h), "do": filters})."""
    out: list = []
    for hide in hides:
        x, y, pw, ph = hide_box(hide, w, h, even=True)
        if hide["how"] == "cover":
            out.append(f"drawbox=x={x}:y={y}:w={pw}:h={ph}:color=black:t=fill")
        elif hide["how"] == "pixelate":
            cols, rows = pixel_grid(pw, ph, hide["strength"])
            out.append({"part": (x, y, pw, ph), "do": f"scale={cols}:{rows}:flags=area,scale={pw}:{ph}:flags=neighbor"})
        else:
            out.append({"part": (x, y, pw, ph), "do": f"gblur=sigma={blur_sigma(pw, ph, hide['strength']):.2f}"})
    return out


def adjust_filters(adjust: dict[str, int]) -> list[str]:
    """FFmpeg filters for Adjust, made to match the picture's (images.adjusted)."""
    b, c, sat, warm, sharp = (adjust[k] for k in options.ADJUSTMENTS)
    eq = [f"contrast={2 ** (c / 100):.4f}"] if c else []
    eq += [f"gamma={2 ** (b / 100):.4f}"] if b else []
    eq += [f"saturation={1 + sat / 100:.4f}"] if sat else []
    out = ["eq=" + ":".join(eq)] if eq else []
    if warm:
        out.append(f"colorchannelmixer=rr={1 + WARMTH * warm / 100:.4f}:bb={1 - WARMTH * warm / 100:.4f}")
    if sharp:
        out.append(f"unsharp=5:5:{2 * sharp / 100:.2f}:5:5:0")
    return out


def shape_filters(opts: dict, w: int, h: int) -> tuple[list, int, int, list[str]]:
    """(filters, the frame's width and height after them, why its size changed) for what moves the picture's
    pixels about, before any crop: turned, straightened, parts hidden."""
    turn, angle, hides = opts.get("rotate"), opts.get("straighten"), opts.get("hides")
    filters: list = []
    why = []
    if turn:
        filters += turn_filters(turn)
        if options.sideways(turn):
            w, h = h, w
            why.append(options.turn_words(turn))
    if angle:  # drawn bigger, turned and cut back to the frame: no empty corner
        scale = straighten_scale((w, h), float(angle))
        filters += [f"scale={_even(w * scale)}:{_even(h * scale)}", f"rotate={float(angle):g}*PI/180:ow={w}:oh={h}:c=black"]
    if hides:
        filters += hide_filters(options.items(hides), w, h)
    return filters, w, h, why


def tone_filters(opts: dict) -> list[str]:
    """Filters for what changes each pixel's colour: adjusted, black and white or sepia."""
    out = adjust_filters(options.adjustments(opts["adjust"])) if opts.get("adjust") else []
    return out + ([COLOUR_FILTERS[opts["colour"]]] if opts.get("colour") else [])


def look_filters(opts: dict, w: int, h: int) -> tuple[list, int, int]:
    """Every filter of the look on a w x h frame, with no crop and nothing laid over: what the editor shows
    under its tools for a paused video. (filters, width, height after them)"""
    filters, w, h, _ = shape_filters(opts, w, h)
    return filters + tone_filters(opts), w, h


def picture_effects(info: dict, work: Path, sized_later: bool) -> tuple[list, str, dict]:
    """(filters for the start of the picture's chain, a PNG to lay over it or "", info with the
    frame's new size). sized_later: something scales the frames afterwards (Video size, a GIF's
    width), so the size isn't checked here."""
    if "width" not in info:
        return [], "", info
    opts = {k: option(k) for k in PICTURE_EFFECTS}
    boxes, mark, marks, logo = opts["texts"], opts["watermark"], opts["marks"], opts["watermark_image"]
    filters, w, h, why = shape_filters(opts, info["width"], info["height"])
    full = (w, h)  # drawings are placed on the whole frame, then cut as it is
    box = _crop_box(w, h)
    if box:
        x, y, w, h = box
        filters.append(f"crop={w}:{h}:{x}:{y}")
        why.append("Cropped by hand" if option("area") else f"Cropped to {option('crop')}")
    filters += tone_filters(opts)  # each pixel on its own: the same before or after the crop
    if why and not sized_later:
        expect("width", w, ", ".join(why))
        expect("height", h, ", ".join(why))
    png = ""
    if boxes or marks or mark or logo:  # drawn once at the frame's size, laid over every frame
        from PIL import Image
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        if marks:
            drawn = overlay.marks_layer(full, options.items(marks))
            if box:
                drawn = drawn.crop((box[0], box[1], box[0] + w, box[1] + h))
            layer = Image.alpha_composite(layer, drawn)
        if boxes:
            layer = Image.alpha_composite(layer, overlay.text_layer((w, h), options.boxes(boxes)))
        if mark or logo:
            layer = Image.alpha_composite(layer, overlay.watermark_layer(
                (w, h), mark or "", option("watermark_at") or "bottom-right", False, int(option("watermark_opacity") or 60),
                overlay.watermark_picture(logo) if logo else None))
        png = str(work / "latheport-overlay.png")
        layer.save(png)
    return filters, png, dict(info, width=w, height=h)


def _filter_path(path: str) -> str:
    """A file's path as a filter's option takes it, escaped for both levels FFmpeg reads a filter graph at: the
    option's value (backslash, quote, colon), then the graph's (those and [ ] , ;). Quotes can't hold a quote at either level, and these
    paths may have one: the temp folder holds the user's name ("Bob's files")."""
    value = "".join("\\" + c if c in "\\':" else c for c in path.replace("\\", "/"))
    return "".join("\\" + c if c in "\\'[],;" else c for c in value)


def _graph(filters: list, png: str, rest: str, overlay_matrix: str = "") -> str:
    """One filter graph for -vf: the filters in order (a part to blur or pixelate is split off, changed
    and laid back where it was), the PNG laid over after them, then rest (sizes, a GIF's colours...).
    overlay_matrix: the matrix the PNG is put into the video's YUV with, where the frames don't name the one
    they're shown with (video out of untagged HD: guessed_matrix); FFmpeg would use BT.601. The PNG is then left
    unnamed like the frames, so it's laid over as it is and the video's own pixels don't change."""
    parts, chain, at, n = [], [], "", 0

    def close(label: str) -> None:
        nonlocal at
        parts.append(f"{at}{','.join(chain) or 'null'}[{label}]")
        chain.clear()
        at = f"[{label}]"
    for f in filters:
        if isinstance(f, str):
            chain.append(f)
            continue
        n += 1
        close(f"hd{n}")
        x, y, w, h = f["part"]
        parts += [f"[hd{n}]split[hd{n}a][hd{n}b]", f"[hd{n}b]crop={w}:{h}:{x}:{y},{f['do']}[hd{n}c]",
                  f"[hd{n}a][hd{n}c]overlay={x}:{y}[hd{n}d]"]
        at = f"[hd{n}d]"
    if png:
        close("base")
        into = (f",scale=out_color_matrix={overlay_matrix}:out_range=tv,format=yuva420p,setparams=colorspace=unknown"
                if overlay_matrix else "")
        return ";".join([f"movie={_filter_path(png)}{into}[ov]", *parts,
                         "[base][ov]overlay=0:0" + (f",{rest}" if rest else "")])
    tail = [*chain, *([rest] if rest else [])]
    return ";".join([*parts, f"{at}{','.join(tail) or 'null'}"])


def with_effects(args: list[str], filters: list, png: str, overlay_matrix: str = "") -> list[str]:
    """args with the effect filters first in the picture's chain, the PNG laid over after them, and
    the speed, so everything else (sizes, frame rates, a GIF's colours) works on the result.
    overlay_matrix: as _graph."""
    speed = _speed()
    if speed != 1:
        filters = [*filters, f"setpts=PTS/{speed:g}"]
    if not filters and not png:
        return args
    args = list(args)
    rest = args[args.index("-vf") + 1] if "-vf" in args else ""
    chain = _graph(filters, png, rest, overlay_matrix)
    if "-vf" in args:
        args[args.index("-vf") + 1] = chain
        return args
    return ["-vf", chain, *args]


def tempo(speed: float, rate: int) -> list[str]:
    """Sound filters for speed: atempo (voices sound the same; it takes 0.5 to 2 a step) or, with
    Pitch "change", played faster or slower like a tape."""
    if speed == 1:
        return []
    if option("pitch") == "change":
        return [f"asetrate={round(rate * speed)}", f"aresample={rate}"]
    steps, left = [], speed
    while left > 2 or left < 0.5:
        step = 2.0 if left > 2 else 0.5
        steps.append(step)
        left /= step
    return [f"atempo={x:g}" for x in [*steps, left]]


def with_sound_effects(args: list[str], rate: int) -> list[str]:
    """args with the speed's sound filters first (before a loudness filter already there)."""
    filters = tempo(_speed(), rate)
    if not filters:
        return args
    args = list(args)
    if "-ar" in args:  # the format's own rate wins
        filters = [f for f in filters if not f.startswith("aresample=")]
    if "-af" in args:
        i = args.index("-af") + 1
        args[i] = ",".join([*filters, args[i]])
        return args
    return ["-af", ",".join(filters), *args]


def timed(info: dict, before: list[str], cut: list[str]) -> tuple[list[str], list[str], float]:
    """(input options, output options, length) with the speed counted in: a cut's length goes on the
    input side (it's of the original), and the result is checked to be that long divided by the speed."""
    length = _span(info)[1] if cut or before else info["duration"]
    speed = _speed()
    if speed == 1:
        return before, cut, length
    before, cut = [*before, *cut], []
    length = length / speed
    expect("duration", round(length, 3), f"Played at {speed:g}x", within=max(0.15, 0.01 * length))
    return before, cut, length


def reversed_copy(src: Path, info: dict, before: list[str], cut: list[str], work: Path) -> tuple[Path, dict]:
    """src (as cut) backwards, as an almost lossless file in work, and what it is. Video is turned
    round a few seconds at a time (all of it at once would take gigabytes of memory) and the pieces
    joined in reverse order."""
    start = parse_time(option("start")) if option("start") else 0.0
    length = _span(info)[1] if cut or before else info["duration"]
    if length > REVERSE_MOST:
        raise ConversionError(f"Backwards takes at most {REVERSE_MOST // 60} minutes ({show_time(length)} here): cut it shorter first")
    sound = ["-af", "areverse", "-c:a", "pcm_s16le"] if info.get("audio") else ["-an"]
    if "width" not in info:  # sound only: one piece
        out = work / "latheport-backwards.wav"
        # -ss and -t on the input: reversing reads to the end of what it's given, then turns it round
        ffmpeg(src, out, ["-vn", *sound], ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"])
        return out, probe(out)
    fps = info.get("fps", 30.0)
    # REVERSE_PIECE (~400 MB) of frames a piece, at most 10 s; each piece an exact number of frames (and as much
    # sound), so the pieces meet without a frame twice or a gap
    each = max(15, min(int(10 * fps), int(REVERSE_PIECE / (info["width"] * info["height"] * 1.5))))
    total = max(1, round(length * fps))
    # half a millisecond early, as _cut: Start at is kept to the millisecond, and a frame whose time rounds up to it
    # would be dropped (each piece, and so the whole, a frame late)
    start = max(0.0, start - SEEK_SLACK) if start else 0.0
    pieces = []
    for first in range(0, total, each):
        count = min(each, total - first)
        out = work / f"latheport-back{len(pieces):04d}.mkv"
        sound = (["-af", f"atrim=end={count / fps:.6f},areverse", "-c:a", "pcm_s16le"] if info.get("audio")
                 else ["-an"])
        ffmpeg(src, out, ["-vf", f"trim=end_frame={count},reverse", *sound, "-c:v", "libx264", "-preset", "veryfast",
                          "-crf", "14", "-pix_fmt", "yuv420p"],
               ["-ss", f"{start + first / fps:.6f}", "-t", f"{(count + 2) / fps:.6f}"])
        pieces.append(out)
    listing = work / "latheport-back.txt"
    listing.write_text("".join(f"file '{q.name}'\n" for q in reversed(pieces)), encoding="utf-8")
    out = work / "latheport-backwards.mkv"
    ffmpeg(listing, out, ["-c", "copy"], ["-f", "concat", "-safe", "0"])
    for q in pieces:
        q.unlink(missing_ok=True)
    return out, probe(out)


def racked(src: Path, work: Path) -> Path:
    """src with its sound through the sound editor's rack named in Effects, as a file in work that times the same:
    the picture copied, the sound as 32-bit float from where it started, the tags kept. src itself when it has no
    sound."""
    from ..cancel import check
    from ..sound import model, presets
    rack = presets.find(option("rack"), presets.store())
    if rack is None:
        raise ConversionError(f"The effects {option('rack')} can't be read: keep them again in the sound editor")
    info = probe(src)
    if not info["audio"]:
        return src
    work = Path(tempfile.mkdtemp(prefix="latheport-rack-", dir=work))
    rate, ch = info["rate"], info.get("channels") or 2
    raw = ["-ar", str(rate), "-ac", str(ch), "-c:a", "pcm_f32le", "-f", "f32le"]
    heard = work / "heard.f32"
    ffmpeg(src, heard, ["-vn", "-af", "aresample=async=1", *raw])  # silence where the sound has a gap
    take = work / "take.f32"
    if not model.through(heard, rate, ch, rack, take, check):
        return src
    heard.unlink(missing_ok=True)
    note(f"Its sound goes through the effects {option('rack')}")
    # MOV keeps a MOV or MP4's own times and turn, Matroska takes every other picture
    picture = "width" in info  # kept for sound too: a cut is counted from the picture's start
    mov = src.suffix.lower() in (".mp4", ".m4v", ".mov", ".3gp")
    out = work / ("racked.mka" if not picture else "racked.mov" if mov else "racked.mkv")
    exe = engines.require("ffmpeg")
    engines.run([exe, "-hide_banner", "-nostdin", "-y", "-protocol_whitelist", "file", "-i", str(src),
                 "-itsoffset", f"{info.get('late', 0.0):.6f}", "-f", "f32le", "-ar", str(rate), "-ac", str(ch), "-i", str(take),
                 *(["-map", "0:v:0"] if picture else []), "-map", "1:a", "-map_metadata", "0", "-c", "copy", str(out)])
    take.unlink(missing_ok=True)
    return out


def effect_notes(opts: dict, video: bool, sound: bool = True) -> list:
    out = []
    if video:
        if opts.get("rotate"):
            out.append(loss(options.turn_words(opts["rotate"]), weight=0,
                            affects=("width", "height") if options.sideways(opts["rotate"]) else ()))
        if opts.get("area") or opts.get("crop"):
            shape = "a square" if opts.get("crop") == "square" else opts.get("crop")
            out.append(loss("Cropped by hand" if opts.get("area") else f"Cropped to {shape} from the middle",
                            weight=0, affects=("width", "height")))
        if opts.get("colour"):
            out.append(loss("Made black and white" if opts["colour"] == "bw" else "Made sepia, like an old film", weight=0))
        out += editor_notes(opts)
    if opts.get("speed"):
        kept = "voices sound the same" if opts.get("pitch") != "change" else "higher or lower, like a tape"
        out.append(loss(f"Played at {opts['speed']}x" + (f" ({kept})" if sound else ""), weight=0, affects=("duration",)))
    if opts.get("reverse"):
        out.append(loss("Played backwards", weight=0))
    return out


TRACKS = loss("Only one sound track is kept", "tracks", affects=("audio_tracks",))


def _rate_it_takes(args: list[str], src: Path, info: dict | None = None) -> list[str]:
    """Sound finer than the encoder takes, brought down to what it does (DSD leaves FFmpeg at 352.8 kHz). info:
    src's probe, when it's already been asked."""
    top = TOP_RATE.get(args[args.index("-c:a") + 1]) if "-c:a" in args else None
    if not top or (info or probe(src))["rate"] <= top:
        return args
    note(f"Sound brought down to {top / 1000:g} kHz, the finest this format holds")
    return [*args, "-ar", str(top)]


def _audio_notes(src: str, dst: str, opts: dict) -> list:
    out = [TRACKS]
    if dst == "m4r":
        out.append(loss("iPhone ringtones stop at 40 seconds", weight=0, affects=("duration",)))
    if dst == "amr":
        out.append(loss("AMR is phone-call sound: 8 kHz, one channel", weight=0))
    return out + effect_notes(opts, video=False)


SOUND_SETTINGS = ("start", "end", "rack", "loudness")
SIZED_AUDIO = LOSSY_AUDIO - {"m4r", "amr"}  # a ringtone and phone sound have their own fixed size


def _audio_settings(src: str, dst: str) -> tuple:
    return ((("bitrate",) if dst in LOSSY_AUDIO else ()) + SOUND_SETTINGS + (("target_size",) if dst in SIZED_AUDIO else ())
            + TIME_EFFECTS)


@converter(inputs=AUDIO_IN | VIDEO_IN, outputs=AUDIO - {"mka"}, engine="ffmpeg", notes=_audio_notes, options=_audio_settings,
           same=True)
# sound made into MKA goes no further: an MKA made from an MP3 has no subtitle track to take out
@converter(inputs=AUDIO_IN | VIDEO_IN, outputs={"mka"}, engine="ffmpeg", notes=_audio_notes, options=_audio_settings,
           same=True, terminal=True)
def to_audio(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    if option("rack"):
        src = racked(src, dst.parent)
    args = _rate_it_takes(audio_args(dst_fmt), src)
    if not (option("start") or option("end") or option("loudness") or option("target_size") or option("speed")
            or option("reverse")):
        ffmpeg(src, dst, ["-vn", *args])
        return
    info = probe(src)
    before, cut = _cut(info, video=False)
    if option("reverse"):
        sound = {k: v for k, v in info.items() if k not in ("width", "height")}  # the sound only
        src, info = reversed_copy(src, sound, before, cut, dst.parent)
        before, cut = [], []
    before, cut, length = timed(info, before, cut)
    if option("target_size") and dst_fmt in SIZED_AUDIO:
        args = _fit_audio(args, length, dst_fmt)
    if option("loudness"):
        args = _with_audio_filters(args, _loudnorm(src, info, before, cut))
    args = with_sound_effects(args, info.get("rate", 48000))
    ffmpeg(src, dst, [*cut, "-vn", *args], before)


def _video_notes(src: str, dst: str, opts: dict) -> list:
    out = [loss("The video is re-encoded: a little quality is lost", weight=0), TRACKS]
    if opts.get("speech_subs"):
        out.append(loss("What's said is written down by speech recognition (Whisper) and added "
                        + ("into the picture" if opts["speech_subs"] == "burn" else "as a subtitle track")
                        + ": names and rare words can come out wrong", weight=0))
    if opts.get("video_size"):
        out.append(loss(f"Scaled down to at most {opts['video_size']}", weight=0, affects=("width", "height")))
    if dst == "ogv":
        out.append(loss(f"OGV pictures are at least {THEORA_MIN} pixels a side: smaller ones are enlarged",
                        weight=0, affects=("width", "height")))
    return out + effect_notes(opts, video=True)


VIDEO_SETTINGS = ("video_quality", "video_size", "fps")
SIZED_VIDEO = {f for f, a in VIDEO_ARGS.items() if a[a.index("-c:v") + 1] in TWO_PASS}


def _video_settings(src: str, dst: str) -> tuple:
    return (VIDEO_SETTINGS + SOUND_SETTINGS + (("target_size",) if dst in SIZED_VIDEO else ()) + PICTURE_EFFECTS
            + TIME_EFFECTS + ("speech_subs", "language"))


SUB_TRACK = {"mp4": "mov_text", "m4v": "mov_text", "mov": "mov_text", "3gp": "mov_text", "mkv": "srt",
             "webm": "webvtt"}  # the subtitle track each video format holds
SUB_SIZE = 0.055   # burned subtitles' height, a share of the picture's
SUB_FONT = "Inter"  # the semibold Inter Latheport ships (overlay.FONT_DIR), named plain "Inter" inside


def speech_subtitles(src: Path, info: dict, work: Path, dst_fmt: str) -> tuple[str, Path] | None:
    """What's said in src written down for the video being made, timed to it (its cut and speed): ("burn", an
    ASS file styled for the picture) or ("track", an SRT file); None when Subtitles of what's said is off."""
    how = option("speech_subs")
    if not how:
        return None
    if how == "track" and dst_fmt not in SUB_TRACK:
        raise ConversionError(f"{dst_fmt.upper()} can't hold a subtitle track: choose Burned into the picture, "
                              "or make an MP4, MKV, MOV or WebM")
    if option("reverse"):
        raise ConversionError("Speech played backwards can't be written down: turn Backwards off, or the subtitles")
    if not info.get("audio"):
        raise ConversionError(f"{src.name} has no sound to write down")
    from .. import subwrite
    from ..smart import need
    from .smart import cues, heard
    need("speech")
    start, length = _span(info) if (option("start") or option("end")) else (0.0, info["duration"] or 1e9)
    speed = _speed()
    kept = []
    for a, b, text in cues(heard(src)):
        a, b = max(a, start), min(b, start + length)
        if b - a > 0.05:
            kept.append(((a - start) / speed, (b - start) / speed, text))
    if not kept:
        note("Nothing is said in the part kept: no subtitles added")
        return None
    subs = subwrite.from_cues(kept)
    note(f"{len(subs)} subtitle{'s' if len(subs) != 1 else ''} of what's said "
         + ("burned in" if how == "burn" else "added as a track"))
    if how == "track":
        path = work / "speech.srt"
        subwrite.save(subs, path, "srt")
        return how, path
    w, h = info["width"], info["height"]
    subs.set_info("PlayResX", w)
    subs.set_info("PlayResY", h)
    subs.style(font=SUB_FONT, size=max(8, round(h * SUB_SIZE)), primary=subwrite.bgr(255, 255, 255),
               outline_colour=subwrite.bgr(0, 0, 0), outline=max(1.0, h / 300), shadow=0, margin_v=round(h * 0.05),
               margin_l=round(w * 0.05), margin_r=round(w * 0.05), alignment=2)
    path = work / "speech.ass"
    subwrite.save(subs, path, "ass")
    return how, path


def with_subtitles(args: list[str], subs: tuple[str, Path] | None, dst_fmt: str) -> list[str]:
    """args with the subtitles burned in last in the picture's chain (on the finished frame), or mapped in
    as a track from the second input."""
    if not subs:
        return args
    how, path = subs
    args = list(args)
    if how == "burn":
        burn = f"subtitles={_filter_path(str(path))}:fontsdir={_filter_path(str(overlay.FONT_DIR))}"
        if "-vf" in args:
            args[args.index("-vf") + 1] += f",{burn}"
        else:
            args = ["-vf", burn, *args]
        return args
    return ["-map", "0:v:0", "-map", "0:a?", "-map", "1:0", *args, "-c:s", SUB_TRACK[dst_fmt]]


def _gif_video_settings(src: str, dst: str) -> tuple:
    return VIDEO_SETTINGS + PICTURE_EFFECTS + ("speed",)


def _animation_settings(src: str, dst: str) -> tuple:
    return ("fps", "video_size", "start", "end", *PICTURE_EFFECTS, "speed", "reverse")


@converter(inputs=VIDEO_IN, outputs=VIDEO, engine="ffmpeg", notes=_video_notes, options=_video_settings, same=True)
@converter(inputs={"gif"}, outputs=VIDEO, engine="ffmpeg", terminal=True,  # no gif -> video -> "audio"
           notes=_video_notes, options=_gif_video_settings)
def to_video(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    args = video_args(dst_fmt)
    plain = not (option("start") or option("end") or option("loudness") or option("target_size") or _effects_set()
                 or option("speech_subs"))
    if option("rack") and src_fmt != "gif":
        src = racked(src, dst.parent)
    # the plain path times nothing: reelport's probe (a tenth of a millisecond) when it reads every fact it needs
    info = probe(src, quick=plain and src_fmt != "gif")
    if src_fmt != "gif":
        args = _rate_it_takes(args, src, info)
    # pictures (a GIF, and every picture format through one) and RGB-coded video go into YUV as players will read it
    rgb = src_fmt == "gif" or info.get("rgb", False)
    # YUV whose size crosses the HD/SD line: named, or put into the matrix players read the new size with
    colours = {} if rgb else info.get("colours", {})
    if src_fmt == "gif":
        if _effects_set():
            filters, png, info = picture_effects(info, dst.parent, sized_later=bool(option("video_size")))
            args = with_effects(_into_yuv(args, info, dst_fmt), filters, png)
            timed(info, [], [])
        else:
            args = _into_yuv(args, info, dst_fmt)
        ffmpeg(src, dst, args)
        return
    if plain:
        ffmpeg(src, dst, _into_yuv(args, info, dst_fmt) if rgb else _keep_matrix(args, colours, info, dst_fmt))
        return
    # what's laid over goes into the video's YUV as players will read it (the frames themselves don't change); on
    # RGB frames it goes in with them, and both into the video's YUV at the end
    overlay_matrix = "" if rgb else info.get("matrix", "")
    before, cut = _cut(info, video=True)
    if option("reverse"):
        src, info = reversed_copy(src, info, before, cut, dst.parent)
        before, cut = [], []
    before, cut, length = timed(info, before, cut)
    filters, png, info = picture_effects(info, dst.parent, sized_later=bool(option("video_size")))
    # heard on the original, timed to the result, styled for the picture as the effects leave it
    subs = speech_subtitles(src, info, dst.parent, dst_fmt)
    first, short = None, 0
    if option("target_size") and dst_fmt in SIZED_VIDEO:
        args, first, short = _fit_video(args, info, length, dst)
    if rgb:
        args = _into_yuv(args, info, dst_fmt, short)
        first = _into_yuv(first, info, dst_fmt, short) if first else None
    else:
        args = _keep_matrix(args, colours, info, dst_fmt, short)
        first = _keep_matrix(first, colours, info, dst_fmt, short) if first else None
    if option("loudness") and info.get("audio"):
        args = _with_audio_filters(args, _loudnorm(src, info, before, cut))
    args = with_effects(args, filters, png, overlay_matrix)
    if info.get("audio"):
        args = with_sound_effects(args, info.get("rate", 48000))
    if first:
        ffmpeg(src, "-", [*cut, *with_effects(first, filters, png, overlay_matrix)], before)
    track = subs is not None and subs[0] == "track"
    ffmpeg([src, subs[1]] if track else src, dst, [*cut, *with_subtitles(args, subs, dst_fmt)], before)


@converter(inputs=VIDEO_IN, outputs={"gif"}, engine="ffmpeg", options=_animation_settings,
           notes=lambda s, d, o: [loss(f"GIF animations run at {o.get('fps') or GIF_FPS} frames a second, "
                                       f"{_size_words(o, GIF_WIDTH)}, with 256 colors and no sound", "colors",
                                       weight=0, affects=("width", "height", "frames"))] + effect_notes(o, True, sound=False))
def to_gif(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    _animation(src, dst, _gif_args())


def _animation(src: Path, dst: Path, args: list[str], webp: bool = False) -> None:
    """A video into an animated GIF or WebP, cut and with the effects asked for. Its colours are read as players
    show them (untagged HD as BT.709: matrix_filters). A WebP keeps the picture in YUV, which its readers take as
    BT.601 whatever the video was (FFmpeg hands libwebp a named BT.709 as it is), so libwebp is given RGB and makes
    its own YUV."""
    info = probe(src)
    matrix = info.get("matrix", "")
    if webp:
        args = list(args)
        # libwebp is given RGB, with the video's halved colours looked up where they lie (in line with the left pixel):
        # it halves them again its own way, the way its readers take them back
        args[args.index("-vf") + 1] += ",scale=flags=bicubic+accurate_rnd+full_chroma_int:in_h_chr_pos=0:in_v_chr_pos=128,format=bgra"
    if not (option("start") or option("end") or _effects_set()):
        ffmpeg(src, dst, _with_filters(args, matrix_filters(matrix)))
        return
    before, cut = _cut(info, video=True)
    if option("reverse"):
        src, info = reversed_copy(src, info, before, cut, dst.parent)
        before, cut = [], []
    before, cut, _ = timed(info, before, cut)
    filters, png, info = picture_effects(info, dst.parent, sized_later=True)
    ffmpeg(src, dst, [*cut, *with_effects(args, [*matrix_filters(matrix), *filters], png)], before)


@converter(inputs=VIDEO_IN, outputs={"webp"}, engine="ffmpeg", terminal=True,  # animated: don't chain on
           options=_animation_settings,
           notes=lambda s, d, o: [loss(f"Animated WebP runs at {o.get('fps') or WEBP_FPS} frames a second, "
                                       f"{_size_words(o, WEBP_WIDTH)}, with no sound", weight=0,
                                       affects=("width", "height", "frames"))] + effect_notes(o, True, sound=False))
def to_animated_webp(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    _animation(src, dst, _webp_args(), webp=True)


# ---- joining several files into one (pipeline.join)

def _without(args: list[str], *flags: str) -> list[str]:
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in flags:
            skip = True
        else:
            out.append(a)
    return out


def join(srcs: list[Path], dst: Path, dst_fmt: str) -> float:
    """Join srcs end to end into dst (a sound or video format). Pictures are fitted into the first
    video's size (bars where the shape differs) at its frame rate; sound is made 48 kHz stereo.
    Each video's colours are read as players read them (matrix_filters) and put into the YUV players will read
    the result with at its size (yuv_matrix), which it names: an SD video joined to an HD one, or an RGB-coded one,
    keeps its colours. Returns the length the result should have."""
    video = dst_fmt in VIDEO
    if option("rack"):
        srcs = [racked(s, dst.parent) for s in srcs]
    infos = [probe(s) for s in srcs]
    if video and not all("width" in i for i in infos):
        raise ConversionError("Only videos can be joined into a video: one of these is sound only")
    first = next((i for i in infos if "width" in i), {})
    w, h = (first.get("width", 1280) + 1) // 2 * 2, (first.get("height", 720) + 1) // 2 * 2
    fps = float(option("fps") or first.get("fps") or 30.0)
    into, named = yuv_matrix(*_output_size(w, h, dst_fmt)) if video else ("", "")
    pictures, sounds, silent = [], [], []  # silent: inputs of silence for the videos without sound
    for n, info in enumerate(infos):
        read = "".join(f"{f}," for f in matrix_filters("" if info.get("rgb") else info.get("matrix", "")))
        pictures.append(f"[{n}:v]{read}scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                        f"setsar=1,fps={fps:g},scale=out_color_matrix={into}:out_range=tv,format=yuv420p[v{n}]")
        if info["audio"]:
            sounds.append(f"[{n}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{n}]")
        else:
            silent += ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={max(info['duration'], 0.04):.3f}"]
            sounds.append(f"[{len(srcs) + len(silent) // 4 - 1}:a]aformat=sample_fmts=fltp:channel_layouts=stereo[a{n}]")
    n = len(srcs)
    sound_only = ";".join([*sounds, "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[a]"])
    afilter = []
    if option("loudness"):
        measured = _loudnorm(list(srcs), {"rate": 48000}, [], [], [*silent, "-filter_complex", sound_only], "a")
        afilter = [f for f in measured if not f.startswith("aresample")]
    tail = f";[j]{','.join(afilter)},aresample=48000[a]" if afilter else ""
    out_a = "[j]" if afilter else "[a]"
    if video:
        size = option("video_size")
        scale = f";[c]{_short_side(int(str(size).rstrip('p')))}[v]" if size else ""
        graph = ";".join([*pictures, *sounds, "".join(f"[v{i}][a{i}]" for i in range(n))
                          + f"concat=n={n}:v=1:a=1{'[c]' if size else '[v]'}{out_a}"]) + scale + tail
        args = _without(video_args(dst_fmt), "-vf")  # a -vf can't follow a filter graph: it's in the graph
        args = [*args, "-colorspace", named]
        maps = ["-map", "[v]", "-map", "[a]"]
    else:
        graph = ";".join([*sounds, "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1{out_a}"]) + tail
        args = audio_args(dst_fmt)
        maps = ["-map", "[a]"]
    ffmpeg(list(srcs), dst, [*silent, "-filter_complex", graph, *maps, *args])
    total = sum(i["duration"] for i in infos)
    expect("duration", round(total, 3), f"{n} files joined", within=0.1 + 0.05 * n)
    return total
