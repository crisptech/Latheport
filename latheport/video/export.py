"""Making a file of a sequence: every picture drawn on its own stage, the mix of its sound, and one FFmpeg that encodes them.

`export` draws each output frame at its place (another frame rate shows the sequence frame on show at that time), reads it back
and gives it to FFmpeg through a pipe; the mix goes first to a file of 32-bit floats in a scratch folder and is muxed in. Drawing
and writing overlap on a few buffers, so memory stays the same however long the sequence is. The file is written beside its
place as "<name>.part" and takes its place only when it is whole: stopped or failed, nothing is left and an old file stays.
The stage's picture is full range BT.709 RGB; the file is converted, tagged and (with `ten_bit`) fed from the stage's 16-bit
floats, so a sky has no bands."""

from __future__ import annotations

import contextlib
import errno
import math
import os
import queue
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from .. import awake, cancel, engines
from ..errors import ConversionError
from ..sound import session as ses
from . import picture, sound
from . import sequence as seq

VIDEO_FILES = ("mp4", "mov", "mkv", "webm", "gif")
SOUND_FILES = ("wav", "flac", "mp3", "m4a")
MUX = {"mp4": "mp4", "mov": "mov", "mkv": "matroska", "webm": "webm", "gif": "gif", "wav": "wav", "flac": "flac", "mp3": "mp3",
       "m4a": "ipod"}
CARDS = {"h264": ("h264_nvenc", "h264_amf", "h264_qsv"), "hevc": ("hevc_nvenc", "hevc_amf", "hevc_qsv"),
         "av1": ("av1_nvenc", "av1_amf", "av1_qsv")}
EDGES = {"prores": (20, 40, 60, 90), "dnxhr": (25, 50, 75, 95)}  # the quality each of their kinds begins at
BUFFERS = 3  # pictures held at once between drawing and writing
BLOCK = 1 << 16  # samples of the mix written at a time


class ExportError(ConversionError):
    """An export that failed, in words for the person who asked."""


@dataclass(frozen=True)
class Preset:
    name: str
    container: str  # mp4 mov mkv webm gif png (numbered pictures) wav flac mp3 m4a
    video: str = "h264"  # h264 hevc vvc av1 vp9 prores dnxhr ffv1 none
    quality: int = 70  # 0 to 100, whatever the encoder's own scale is; ignored with kbps
    kbps: int = 0  # a video bitrate, instead of quality
    size: int = 0  # the short side in pixels; 0: the sequence's
    rate: Fraction | float = 0  # frames a second; 0: the sequence's
    ten_bit: bool = False
    sound: str = "aac"  # aac opus flac pcm mp3 none
    sound_kbps: int = 192
    card: bool = False  # the graphics card's encoder, when there is one
    hdr: bool = False  # HLG in BT.2020's colours; always 10 bits

    @property
    def sound_only(self) -> bool:
        return self.container in SOUND_FILES

    @property
    def pictures(self) -> bool:
        return self.container == "png"


PRESETS = (
    Preset("Good for everything (1080p H.264)", "mp4", "h264", 70, size=1080, sound_kbps=192, card=True),
    Preset("Best quality for YouTube (4K H.264)", "mp4", "h264", 88, size=2160, sound_kbps=320),
    Preset("Small to send (720p H.264)", "mp4", "h264", 40, size=720, sound_kbps=96),
    Preset("HEVC 10-bit", "mp4", "hevc", 70, ten_bit=True),
    Preset("HDR for HDR screens and YouTube (HEVC, HLG)", "mp4", "hevc", 75, ten_bit=True, card=True, hdr=True),
    Preset("AV1", "mp4", "av1", 65),
    Preset("H.266, the smallest files", "mp4", "vvc", 70, ten_bit=True),
    Preset("Web (VP9 WebM)", "webm", "vp9", 65, sound="opus", sound_kbps=128),
    Preset("ProRes 422 HQ for other editors", "mov", "prores", 80, ten_bit=True, sound="pcm"),
    Preset("DNxHR HQX", "mov", "dnxhr", 85, ten_bit=True, sound="pcm"),
    Preset("Lossless FFV1", "mkv", "ffv1", 100, sound="flac"),
    Preset("Moving picture GIF", "gif", "none", 60, size=480, rate=15, sound="none"),
    Preset("Numbered pictures PNG", "png", "none", 100, sound="none"),
    Preset("Sound only WAV", "wav", "none", sound="pcm"),
    Preset("Sound only MP3", "mp3", "none", sound="mp3", sound_kbps=192),
)


# ---- the graphics card's encoders

_found: dict[str, set[str]] = {}
_finding = threading.Lock()  # the Export window asks ahead, while the settings are chosen


def _tries(ffmpeg: str, name: str, wait: float = 6) -> bool | None:
    """Whether FFmpeg can encode with it here. None: no answer in that many seconds. OSError: it can't even be started."""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", "color=c=gray:s=640x360:r=10", "-frames:v", "5",
           "-c:v", name, "-f", "null", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=wait, creationflags=engines.NO_WINDOW, stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        return None
    except subprocess.SubprocessError:
        return False
    return p.returncode == 0


def encoders(ffmpeg: str | None = None) -> set[str]:
    """The graphics card's encoders (h264_nvenc, hevc_amf, av1_qsv ...) that really work here: each is tried on a few tiny frames,
    the first by itself and then all others at once, the first time only, and once more by itself when the PC was too busy to answer.
    The first is alone because Windows can end the program when several starts of a file that is no program fail together (seen
    on Windows Server 2025, in its own code for such files): a file that doesn't start once isn't tried again. Never an error: a card without one, or an FFmpeg that fails, gives an empty set."""
    try:
        exe = ffmpeg or engines.find("ffmpeg")
        if not exe:
            return set()
        with _finding:
            if exe not in _found:
                names = [n for group in CARDS.values() for n in group]
                try:
                    said = {names[0]: _tries(exe, names[0])}
                except OSError:
                    _found[exe] = set()
                    return set()
                with ThreadPoolExecutor(len(names) - 1) as pool:
                    said.update(zip(names[1:], pool.map(lambda n: _tries(exe, n), names[1:]), strict=True))
                _found[exe] = {n for n, ok in said.items() if (_tries(exe, n, 20) if ok is None else ok)}
            return set(_found[exe])
    except Exception:  # noqa: BLE001 - a card that can't be asked is a card that isn't used
        return set()


# ---- how a preset is encoded

def _scale(q: int, top: float, per: float) -> int:
    return round(top - per * min(max(q, 0), 100))


def _bands(q: int, edges: tuple[int, ...]) -> int:
    return sum(q >= e for e in edges)


def _video(pr: Preset, have: set[str]) -> tuple[list[str], str, bool]:
    """(FFmpeg's video options, the pixel format it is encoded in, whether the card's encoder is used)."""
    q, v = pr.quality, pr.video
    rate = ["-b:v", f"{pr.kbps}k"] if pr.kbps else None
    card = next((n for n in CARDS.get(v, ()) if pr.card and n in have and not (pr.ten_bit and v == "h264")), None)
    deep = "10le" if pr.ten_bit else ""
    if card:
        n = _scale(q, 38, 0.22)
        if card.endswith("nvenc"):
            o = ["-c:v", card, "-preset", "p5", "-rc", "vbr", *(rate or ["-cq", str(n), "-b:v", "0"])]
        elif card.endswith("amf"):
            o = ["-c:v", card, "-quality", "quality", *(["-rc", "vbr_peak", *rate] if rate else ["-rc", "cqp", "-qp_i", str(n), "-qp_p", str(n)])]
        else:
            o = ["-c:v", card, *(rate or ["-global_quality", str(n)])]
        return o, "yuv420p" + deep, True
    if v == "h264":
        return ["-c:v", "libx264", "-preset", "medium", *(rate or ["-crf", str(_scale(q, 38, 0.22))])], "yuv420p" + deep, False
    if v == "hevc":
        return ["-c:v", "libx265", "-preset", "medium", "-x265-params", "log-level=error", "-tag:v", "hvc1",
                *(rate or ["-crf", str(_scale(q, 40, 0.22))])], "yuv420p" + deep, False
    if v == "vvc":
        # always 10 bits. Left alone it puts the first whole picture a second in, and what starts there shows an MKV a second off;
        # one every 2 seconds instead of every second makes the file 17 % smaller. By itself it stops at 8 threads
        return ["-c:v", "libvvenc", "-preset", "faster", "-threads", str(min(16, os.cpu_count() or 8)), "-period", "2", "-vvenc-params", "poc0idr=1",
                *(rate or ["-qp", str(_scale(q, 46, 0.25))])], "yuv420p10le", False
    if v == "av1":
        return ["-c:v", "libsvtav1", "-preset", "8", *(rate or ["-crf", str(_scale(q, 55, 0.4))])], "yuv420p" + deep, False
    if v == "vp9":
        return ["-c:v", "libvpx-vp9", "-row-mt", "1", "-deadline", "good", "-cpu-used", "2",
                *(rate or ["-crf", str(_scale(q, 50, 0.35)), "-b:v", "0"])], "yuv420p" + deep, False
    if v == "prores":
        k = _bands(q, EDGES[v])
        return ["-c:v", "prores_ks", "-profile:v", str(k), "-vendor", "apl0"], "yuv444p10le" if k == 4 else "yuv422p10le", False
    if v == "dnxhr":
        k = _bands(q, EDGES[v])
        name = ("dnxhr_lb", "dnxhr_sq", "dnxhr_hq", "dnxhr_hqx", "dnxhr_444")[k]
        return ["-c:v", "dnxhd", "-profile:v", name], ("yuv422p" if k < 3 else "yuv422p10le" if k == 3 else "yuv444p10le"), False
    if v == "ffv1":
        return ["-c:v", "ffv1", "-level", "3", "-coder", "1", "-context", "1", "-g", "1", "-slicecrc", "1"], "gbrp16le" if pr.ten_bit else "bgr0", False
    raise ExportError(f"{v} isn't a video format that can be made here.")


def _sound(pr: Preset) -> list[str]:
    k, kb = pr.sound, f"{pr.sound_kbps}k"
    if k == "aac":
        return ["-c:a", "aac", "-b:a", kb]
    if k == "opus":
        return ["-c:a", "libopus", "-b:a", kb, "-ar", "48000"]
    if k == "flac":
        return ["-c:a", "flac"]
    if k == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", kb]
    return ["-c:a", "pcm_s24le"]


def _tags(width: int, height: int, hdr: bool = False) -> tuple[str, list[str], str]:
    """The matrix RGB goes into YUV with at this size, the tags a file carries to say so, and the filter that puts them on the
    pictures (the encoder writes what the pictures say)."""
    from ..converters.media import yuv_matrix
    if hdr:
        return "bt2020nc", ["-colorspace", "bt2020nc", "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-color_range", "tv"], \
            "setparams=colorspace=bt2020nc:color_primaries=bt2020:color_trc=arib-std-b67:range=tv"
    matrix, name = yuv_matrix(width, height)
    return matrix, ["-colorspace", name, "-color_primaries", name, "-color_trc", name, "-color_range", "tv"], \
        f"setparams=colorspace={name}:color_primaries={name}:color_trc={name}:range=tv"


# ---- the pieces of an export

def _sentence(text: str, out: Path) -> str:
    """What FFmpeg said as one plain sentence."""
    low = text.lower()
    if "no space left" in low or "disk full" in low:
        return "The disk is full, so the export could not be finished."
    if "permission denied" in low or "access is denied" in low:
        return f"{out.name} can't be written here: access was denied."
    if "unknown encoder" in low or "encoder not found" in low or "unrecognized option" in low:
        return "The encoder for this format isn't in the FFmpeg here."
    lines = [re.sub(r"^\[[^\]]*\]\s*", "", x).strip() for x in text.splitlines() if x.strip()]
    for line in lines:  # an encoder that says what it wants: "Input dimensions too small, input must be at least 256x120"
        if re.search(r"too small|too large|must be at least|at most|not supported|unsupported", line, re.IGNORECASE):
            return f"The export failed: {line[:200].rstrip('.')}."
    if "error while opening encoder" in low or "could not open encoder" in low:
        return "This encoder can't take this size or setting here."
    said = lines[0] if lines else "FFmpeg stopped without saying why"  # the first is the cause; the rest are what followed
    return f"The export failed: {said[:200].rstrip('.')}."


def _fraction(rate: Fraction | float) -> Fraction:
    """A frame rate as a fraction: 29.97 is 30000/1001, like the broadcast rates it stands for."""
    for whole in (24, 30, 48, 60, 120):
        if abs(rate - whole * 1000 / 1001) < 0.005:
            return Fraction(whole * 1000, 1001)
    return Fraction(rate).limit_denominator(100000)


def _sizes(s: seq.Sequence, size: int) -> tuple[float, int, int]:
    """The factor of the sequence's size and the width and height of the pictures."""
    k = 1.0 if not size else size / min(s.width, s.height)
    return k, max(1, round(s.width * k)), max(1, round(s.height * k))


def _frames(n: int, ratio: Fraction):
    """(the sequence frame, in how many output frames in a row it shows): ratio is frames of the sequence an output frame takes."""
    i = 0
    while i < n:
        f = math.floor(i * ratio)
        j = i + 1
        while j < n and math.floor(j * ratio) == f:
            j += 1
        yield f, j - i
        i = j


# halved colours lie in line with the left one of their two pixels, which players expect; FFmpeg puts them between the two
_LEFT = ":out_h_chr_pos=0:out_v_chr_pos=128"


def _planes(pix: str, w: int, h: int, hdr: bool) -> str:
    """What the card can hand the encoder as it takes it (NV12 or P010, a third of the floats to copy and nothing left to
    convert); "" when FFmpeg converts: other ways to halve the colours, odd sides, and small films, whose colours are BT.601's."""
    if w % 2 or h % 2 or _tags(w, h, hdr)[0] not in ("bt709", "bt2020nc"):
        return ""
    try:
        from reelport.stage import Stage
        if not hasattr(Stage, "planes"):
            return ""
    except ImportError:
        return ""
    return {"yuv420p": "" if hdr else "nv12", "yuv420p10le": "p010le"}.get(pix, "")


def _read_into(stage: Any, buf: bytearray, halves: bool, planes: str = "") -> None:
    """Reads the stage's picture into a buffer that is used again (stage.read would make a new one, 33 MB at 4K, every time)."""
    if planes:
        stage.planes(planes == "p010le", buf)
        return
    try:
        import ctypes

        from reelport import _check
        from reelport.stage import _lib
        _check(_lib().rp_stage_read(stage.handle, int(halves), ctypes.addressof((ctypes.c_char * len(buf)).from_buffer(buf)), len(buf)))
    except (ImportError, AttributeError):
        buf[:] = stage.read(halves)


def _stopped(cancelled: Callable[[], bool] | None) -> bool:
    if cancelled is not None and cancelled():
        return True
    try:
        cancel.check()
    except cancel.Cancelled:
        return True
    return False


def _mix(p: seq.Project, s: seq.Sequence, sounds: sound.Sounds, a: int, n: int, path: Path, silent: bool,
         cancelled: Callable[[], bool] | None, progress: Callable[[float], None]) -> tuple[bool, list[str]]:
    """Writes `n` samples of the sequence's mix from sample `a` as 32-bit floats, two channels, to `path`: whether there is any sound
    in it, and what is to be said about sound that can't be made ready. `silent`: a file of silence when there is none."""
    notes: list[str] = []
    st, whole = sounds.state(p, s)
    idle = 0
    while not whole:
        if _stopped(cancelled):
            raise cancel.Cancelled()
        time.sleep(0.02)
        idle = 0 if sounds.waiting else idle + 1
        if idle > 5:  # nothing is being made any more: take what there is
            notes.append("Some of the sound could not be made ready, so it may be missing.")
            break
        st, whole = sounds.state(p, s)
    heard = any(t.parts for t in st.tracks)
    if not heard and not silent:
        return False, notes
    mixer = ses.Mixer(lambda: st, s.sound_rate, 2) if heard else None
    try:
        with path.open("wb") as f:
            for i in range(0, n, BLOCK):
                if _stopped(cancelled):
                    raise cancel.Cancelled()
                j = min(i + BLOCK, n)
                have = min(j, max(i, len(st) - a))  # what the mix holds; the rest of the block is silence
                block = mixer.frames(a + i, a + have) if mixer and have > i else np.zeros((0, 2), np.float32)
                if len(block) < j - i:
                    block = np.concatenate([block, np.zeros((j - i - len(block), 2), np.float32)])
                f.write(np.ascontiguousarray(block, np.float32).tobytes())
                progress(j / n)
    finally:
        if mixer:
            mixer.close()
    return True, notes


def _unreadable(p: seq.Project, painter_broken: dict[str, str], sound_broken: dict[str, str]) -> list[str]:
    """What is to be said about files the sequences use that could not be read."""
    said: list[str] = []
    for s in p.sequences:
        for _, c in s.clips():
            name = Path(c.source).name if c.kind in (seq.FILE, seq.STILL) else ""
            if c.kind in (seq.FILE, seq.STILL) and c.source in painter_broken:
                said.append(f"{name} can't be read, so its place is black.")
            if c.look and c.look in painter_broken:
                said.append(f"{Path(c.look).name} can't be read, so its colours are left out.")
            if c.kind == seq.FILE and c.source in sound_broken and c.source not in painter_broken:
                said.append(f"{name} has no sound that can be read, so it is silent.")
    return list(dict.fromkeys(said))


def _drain(pipe: Any, lines: deque) -> None:
    with contextlib.suppress(OSError, ValueError):
        for x in iter(pipe.readline, b""):
            lines.append(x.decode("utf-8", "replace").rstrip())


def export(project: seq.Project, sequence: seq.Sequence, preset: Preset, out: Path, a: int = 0, b: int | None = None,
           progress: Callable[[float], None] | None = None, cancelled: Callable[[], bool] | None = None,
           scratch: Path | None = None, *, sounds: sound.Sounds | None = None, threads: int = 0,
           stats: dict | None = None) -> list[str]:
    """See _export. The PC doesn't go to sleep meanwhile."""
    with awake.hold("Exporting a video"):
        return _export(project, sequence, preset, out, a, b, progress, cancelled, scratch, sounds=sounds, threads=threads,
                       stats=stats)


def _export(project: seq.Project, sequence: seq.Sequence, preset: Preset, out: Path, a: int = 0, b: int | None = None,
            progress: Callable[[float], None] | None = None, cancelled: Callable[[], bool] | None = None,
            scratch: Path | None = None, *, sounds: sound.Sounds | None = None, threads: int = 0,
            stats: dict | None = None) -> list[str]:
    """Makes `out` of the sequence's frames a to b (b: the end) as the preset says, and gives what there is to say about it ("x.mp4
    can't be read, so its place is black."). Stopped by `cancelled()` (or the running conversion's token): raises cancel.Cancelled
    and leaves nothing. Failing: raises ExportError, with what is wrong as a sentence, and leaves an old file as it was.
    `threads`: for the encoder (0: its own choice). `stats`, if given, is filled with where the time went. A numbered series
    (container "png") is made as a folder, named by `out` without its ".png", with a picture for each frame."""
    s, pr, out = sequence, preset, Path(out)
    say = progress or (lambda _f: None)
    b = s.end if b is None else min(b, s.end)
    if not s.end:
        raise ExportError("The sequence is empty, so there is nothing to export.")
    if not 0 <= a < b:
        raise ExportError("The range to export is empty.")
    if not out.parent.is_dir():
        raise ExportError(f"The folder {out.parent} doesn't exist.")
    exe = engines.require("ffmpeg")
    rate = _fraction(pr.rate) if pr.rate else Fraction(s.rate)
    n = max(1, round(Fraction(b - a) / s.rate * rate))
    sr = s.sound_rate
    n_sound = round(Fraction(n) / rate * sr)  # the sound is as long as the picture
    a_sound = round(Fraction(a) * sr / s.rate)
    drawn = not pr.sound_only
    ten = pr.ten_bit and drawn and pr.container != "gif"
    k, w, h = _sizes(s, pr.size)
    target = out.with_suffix("") if pr.pictures and out.suffix.lower() == ".png" else out
    if out.exists() and str(out.resolve()).casefold() in _sources(project):
        raise ExportError(f"{out.name} is one of the files in this project, so it can't be replaced by the export. Choose another name.")
    pieces = target.with_name(f"{target.name}.{secrets.token_hex(4)}.part")  # a name nothing else has
    work = Path(tempfile.mkdtemp(prefix="latheport-video-", dir=scratch if scratch and Path(scratch).is_dir() else None))
    made_sounds = sounds is None
    sounds = sounds or sound.Sounds(work / "sound")
    proc = None
    notes: list[str] = []
    broken: dict[str, str] = {}
    spent = {"draw": 0.0, "read": 0.0, "wait": 0.0}
    t0 = time.perf_counter()
    try:
        raw = work / "mix.f32"
        mixed = False
        if pr.sound != "none" and pr.container != "gif" and not pr.pictures:
            mixed, more = _mix(project, s, sounds, a_sound, n_sound, raw, pr.sound_only, cancelled, lambda f: say(f * 0.08))
            notes += more
        args = [exe, "-hide_banner", "-loglevel", "error", "-y"]
        if threads:
            args += ["-threads", str(threads)]
        vopts: list[str] = []
        tags: list[str] = []
        planes = ""
        if drawn:
            args += ["-f", "rawvideo", "-pix_fmt", "rgbaf16le" if ten else "bgra", "-video_size", f"{w}x{h}", "-framerate",
                     f"{rate.numerator}/{rate.denominator}", "-i", "pipe:0"]
            chain: list[str] = []
            if pr.container == "gif":
                chain = ["split[x][y];[x]palettegen=stats_mode=full[pal];[y][pal]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"]
                vopts = ["-loop", "0"]
            elif pr.pictures:
                chain = ["format=rgb48be" if ten else "format=rgb24"]
                vopts = ["-c:v", "png", "-start_number", "1"]
            else:
                vopts, pix, on_card = _video(pr, encoders(exe) if pr.card else set())
                if pr.card and not on_card and pr.video in CARDS:
                    notes.append("The graphics card doesn't make 10-bit H.264, so the processor does the encoding." if ten and pr.video == "h264" else
                                 "No encoder on the graphics card works here, so the processor does the encoding.")
                if pix.startswith("yuv"):
                    pw, ph = w + w % 2, h + h % 2  # the colours are halved across and down
                    matrix, tags, marked = _tags(pw, ph, pr.hdr)
                    planes = _planes(pix, w, h, pr.hdr)
                    if planes:
                        args[args.index("-pix_fmt") + 1] = planes
                        pix = planes if on_card else pix  # the card's encoders take these as they are
                        chain = [marked, f"format={pix}"]
                    else:
                        chain = ([f"pad={pw}:{ph}:0:0:color=black"] if (pw, ph) != (w, h) else []) + [
                            f"scale=out_color_matrix={matrix}:out_range=tv:flags=bicubic+accurate_rnd+full_chroma_inp{_LEFT}", f"format={pix}", marked]
                else:
                    chain = [f"format={pix}"]
                vopts += ["-pix_fmt", pix]
        if mixed:
            args += ["-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", str(raw)]
        if drawn:
            args += ["-vf", ",".join(chain)]
        args += ["-map", "0:v:0" if drawn else "0:a:0", *(["-map", "1:a:0"] if drawn and mixed else []), *vopts, *tags]
        if mixed:
            args += _sound(pr)
        if pr.container in ("mp4", "mov", "m4a"):
            args += ["-movflags", "+faststart"]
        if pr.pictures:
            pieces.mkdir()
            args += ["-f", "image2", str(pieces / f"{target.name}-%05d.png")]
        else:
            args += ["-f", MUX[pr.container], str(pieces)]
        proc = subprocess.Popen([str(x) for x in args], stdin=subprocess.PIPE if drawn else subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, creationflags=engines.NO_WINDOW)
        said: deque[str] = deque(maxlen=40)
        threading.Thread(target=_drain, args=(proc.stderr, said), daemon=True).start()
        with cancel.track(proc):
            if drawn:
                broken = _run_pictures(project, s, proc, k, w, h, n, rate, a, b, ten, cancelled, say, spent, pr.hdr, planes)
            while proc.poll() is None:  # the encoder finishing what it was given
                if _stopped(cancelled):
                    raise cancel.Cancelled()
                time.sleep(0.01)
        if proc.returncode != 0:
            if _stopped(cancelled):  # the stop ended the encoder before the loop above saw it
                raise cancel.Cancelled()
            time.sleep(0.05)  # the last of what it said
            raise ExportError(_sentence("\n".join(said), out))
        try:
            place = _put_in_place(pieces, target)
        except OSError as e:
            raise ExportError(f"{out.name} is in use or can't be replaced ({e.strerror or e}).") from None
        if pr.pictures:
            notes.append(f"The pictures are in the folder {place.name}.")
        say(1.0)
    except OSError as e:
        if e.errno == errno.ENOSPC:
            raise ExportError("The disk is full, so the export could not be finished.") from None
        raise ExportError(f"The export failed: {e.strerror or e}.") from None
    finally:
        if proc is not None:
            if proc.poll() is None:
                cancel._kill(proc)
                with contextlib.suppress(Exception):
                    proc.wait(2)
            for pipe in (proc.stdin, proc.stderr):
                with contextlib.suppress(Exception):
                    pipe.close()
        _away(pieces)
        broken_sounds = dict(sounds.broken)
        if made_sounds:
            sounds.close()
        shutil.rmtree(work, ignore_errors=True)
        if stats is not None:
            stats.update(spent, frames=n, seconds=time.perf_counter() - t0)
    return list(dict.fromkeys([*notes, *_unreadable(project, broken, broken_sounds)]))


def _away(pieces: Path, wait: float = 4.0) -> None:
    """Deletes what was half made. Something may have it open for a moment more (the encoder on its way out, a virus scanner)."""
    end = time.monotonic() + wait
    while pieces.exists():
        if pieces.is_dir():
            shutil.rmtree(pieces, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                pieces.unlink()
        if time.monotonic() > end:
            return
        if pieces.exists():
            time.sleep(0.05)


def _sources(project: seq.Project) -> set[str]:
    """The files the project is made of, as they compare."""
    used = {*project.files, *(c.source for s in project.sequences for _, c in s.clips() if c.kind in (seq.FILE, seq.STILL))}
    return {str(Path(f).resolve()).casefold() for f in used}


def _put_in_place(part: Path, out: Path) -> Path:
    """The finished file takes the place of what was there (the save dialog asked). A folder of pictures never does: nobody
    was asked about a folder, and it may hold anything, so one that is there stays and the new one is "name (1)". Gives where
    it went."""
    if not part.is_dir():
        os.replace(part, out)
        return out
    place, k = out, 0
    while place.exists():
        k += 1
        place = out.with_name(f"{out.name} ({k})")
    part.rename(place)
    return place


def _run_pictures(project: seq.Project, s: seq.Sequence, proc: subprocess.Popen, k: float, w: int, h: int, n: int, rate: Fraction,
                  a: int, b: int, ten: bool, cancelled: Callable[[], bool] | None, say: Callable[[float], None],
                  spent: dict[str, float], hdr: bool = False, planes: str = "") -> dict[str, str]:
    """Draws the frames on a stage of its own, and has another thread write them to the encoder's pipe. The files that could not
    be opened, and why."""
    try:
        from reelport.stage import Stage
        stage = Stage(w, h, hdr=hdr)
    except Exception as e:  # noqa: BLE001 - no card, no driver, no engine: one sentence
        raise ExportError(f"The picture can't be drawn here: {e}") from None
    painter = picture.Painter(stage)
    free: queue.Queue = queue.Queue()
    full: queue.Queue = queue.Queue()
    for _ in range(BUFFERS):
        free.put(bytearray(w * h * 3 // (2 if planes == "nv12" else 1) if planes else w * h * (8 if ten else 4)))
    failed: list[BaseException] = []
    dead = threading.Event()

    def write() -> None:
        try:
            while (item := full.get()) is not None:
                buf, count = item
                view = memoryview(buf)
                for _ in range(count):
                    proc.stdin.write(view)
                free.put(buf)
        except (OSError, ValueError) as e:  # the encoder is gone
            failed.append(e)
            dead.set()
        finally:
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.close()

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    done, told = 0, -1.0
    try:
        for f, count in _frames(n, Fraction(s.rate) / rate):
            t = time.perf_counter()
            buf = None
            while buf is None:
                if dead.is_set() or proc.poll() is not None:
                    return painter.broken  # the encoder says why when the caller asks it
                if _stopped(cancelled):
                    raise cancel.Cancelled()
                with contextlib.suppress(queue.Empty):
                    buf = free.get(timeout=0.05)
            spent["wait"] += time.perf_counter() - t
            at = a + min(f, b - a - 1)
            t = time.perf_counter()
            painter.draw(project, s, at, k)
            painter.prepare(project, s, at, 0.5, 1)
            spent["draw"] += time.perf_counter() - t
            t = time.perf_counter()
            _read_into(stage, buf, ten, planes)
            spent["read"] += time.perf_counter() - t
            full.put((buf, count))
            done += count
            if done / n - told >= 0.002:
                told = done / n
                say(0.08 + 0.9 * told)
    finally:
        full.put(None)
        if _stopped(cancelled):
            cancel._kill(proc)
        writer.join(15)
        with contextlib.suppress(Exception):
            stage.close()
    return painter.broken


def still(project: seq.Project, sequence: seq.Sequence, frame: int, out: Path) -> list[str]:
    """Saves one frame of the sequence as a picture file (PNG or JPEG, by `out`'s ending)."""
    from PIL import Image
    s, out = sequence, Path(out)
    if not out.parent.is_dir():
        raise ExportError(f"The folder {out.parent} doesn't exist.")
    kind = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}.get(out.suffix.lower())
    if kind is None:
        raise ExportError("A picture can be saved as PNG or JPEG.")
    try:
        from reelport.stage import Stage
        stage = Stage(s.width, s.height)
    except Exception as e:  # noqa: BLE001
        raise ExportError(f"The picture can't be drawn here: {e}") from None
    try:
        painter = picture.Painter(stage)
        painter.draw(project, s, min(max(frame, 0), max(s.end - 1, 0)))
        im = Image.frombuffer("RGB", stage.size, bytes(stage.read()), "raw", "BGRX", 0, 1)
        part = out.with_name(out.name + ".part")
        try:
            im.save(part, kind, **({"quality": 95} if kind == "JPEG" else {}))
            os.replace(part, out)
        except OSError as e:
            with contextlib.suppress(OSError):
                part.unlink()
            if e.errno == errno.ENOSPC:
                raise ExportError("The disk is full, so the picture could not be saved.") from None
            raise ExportError(f"The picture could not be saved: {e.strerror or e}.") from None
        return _unreadable(project, painter.broken, {})
    finally:
        stage.close()
