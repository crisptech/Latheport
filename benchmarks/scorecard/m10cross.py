"""M10 stage 10b4 and 10b5: video whose size crosses the HD/SD line in a conversion, and (10b5) named video put into a
format that holds no name at its own size, the editor's paused still and saved frame, Backwards' first frame and
joins, and the probes a conversion runs. Before and after, taking turns.

    python benchmarks/scorecard/m10cross.py [--rounds 2] [--before-src DIR] [--skip cross,still,reverse,time]
        [--out benchmarks/scorecard/results/m10-cross-10b5.json]

  before   Latheport's source at the last commit (--before-src: a folder holding its latheport folder)
  after    this tree
Both sides use the same reelport (reelport.dll_path()) and the same source files, made once by this script (numpy and
FFmpeg). Each side runs in a fresh process per job, the side that goes first alternating per round and job. The whole
run is kept to 12 of the machine's logical processors (inherited by FFmpeg), so it stays near 75 % at most.

cross    Colour patches (8 colours) as 1.5 s of 30 fps H.264: untagged 1280x720, 1280x544 (HD: BT.709 YUV), 720x480,
         1024x576, 640x360 (SD: BT.601), a phone's 1024x576 stored SD and turned upright by its rotation (576x1024
         shown: HD), and named BT.709 1280x720, BT.601 720x480, BT.601 1280x720 and (10b5) BT.709 720x480 (a name goes
         with the file where the format holds one; AVI loses it, so there it is put into the matrix players guess at
         the output size when that's another, crossing the line or not). Each
         converted plain, at Video size 480p, cropped by hand to the top left quarter, and turned a quarter right,
         to MP4 and AVI; untagged 1280x720 at 480p and untagged 720x480 turned also to MKV, MOV, WebM, MPG, WMV, OGV;
         named BT.601 1280x720 and BT.709 720x480 as they are to WMV, ASF and OGV; and a 12 s untagged 1280x720 fitted
         in 1 MB (scaled to 560p) to MP4 and WebM. Each result read as players
         read it (the matrix it names, or the size's: F, FFmpeg; R, reelport's frame where it plays the format) and
         with the other matrix (O, the control): over its flat pixels, the distance to the nearest of the 8 colours
         drawn (PSNR, mean error). Pass: closer than the control by 3 dB. Results whose size doesn't cross the line
         (against the source's as stored) must be the same file before and after (else the same decoded YUV).
still    Frame-numbered video (framenum.py, 320x240) at 25, 29.97, 30, 50 and 60 fps: reelport's frame N for several
         N (its own time, as the editor takes it), and the editor's paused still (playback.still) and Save this frame
         (playback.save_frame) at that time: the frame number each shows. Control: the still at frame N + 1's time
         is another number. Also the stage's first picture (frames._video_frame) against reelport opened there.
reverse  Frame-numbered 1920x1080 (pieces of 128 frames) at the same rates, Start at frame N (to the millisecond, as
         Latheport keeps it: N rounding up and N rounding down) and 300 frames kept, Backwards, to AVI: every frame's
         number, which must run N + 299 down to N with nothing twice and nothing missing across the pieces' joins.
         Control: the source's frames N and N + 1 read as N and N + 1.
time     A plain conversion of a 640x360 clip with sound, one side after the other in turns (the order alternating):
         MP4, MKV, WebM, MOV and AVI (Latheport's own MPEG-4 Part 2) into MP4, and the MP4 into WMV and OGV. Its wall
         time inside the process, twice in the process (cold: the first, with ffprobe's or reelport's first call;
         warm: the second, into another folder), how many times the first ran ffprobe, and the output's MD5 (the
         same bytes before and after)."""

from __future__ import annotations

import argparse
import datetime
import hashlib
import itertools
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
BEFORE_SRC = ROOT / "work" / "m10" / "before10b5"
Q = ["-hide_banner", "-loglevel", "error", "-y", "-nostdin"]
SETPARAMS = {"bt709": "bt709", "bt601": "bt470bg"}
PATCHES = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255), (128, 128, 128),
           (200, 120, 40)]
# name: (size as stored, matrix its YUV is made with, the name it carries or "", rotation)
SOURCES = {"hd": ("1280x720", "bt709", "", 0), "w544": ("1280x544", "bt709", "", 0), "sd": ("720x480", "bt601", "", 0),
           "sd576": ("1024x576", "bt601", "", 0), "sd360": ("640x360", "bt601", "", 0),
           "phone": ("1024x576", "bt601", "", 90), "hd709": ("1280x720", "bt709", "bt709", 0),
           "sd601": ("720x480", "bt601", "smpte170m", 0), "hd601": ("1280x720", "bt601", "smpte170m", 0),
           "sd709": ("720x480", "bt709", "bt709", 0)}
CASES = {"plain": {}, "480p": {"video_size": "480p"}, "crop": {"area": "0,0,50,50"}, "turn": {"rotate": "right"}}
MORE_FORMATS = ("mkv", "mov", "webm", "mpg", "wmv", "ogv")
REELPORT_PLAYS = {"mp4", "mkv", "mov", "webm"}
RATES = {"25": 25, "30000/1001": 30000 / 1001, "30": 30, "50": 50, "60": 60}
STILL_N = (1, 10, 45, 46, 47, 100, 101)
NAMELESS = ("wmv", "asf", "ogv")
# the time job: source -> format (clip.<source>)
TIMED = ("mp4>mp4", "mkv>mp4", "webm>mp4", "mov>mp4", "avi>mp4", "mp4>wmv", "mp4>ogv")
KEEP = 300


# ---------------------------------------------------------------- sources (made once, by the parent)

def patches(w: int, h: int):
    import numpy as np
    out = np.zeros((h, w, 3), np.uint8)
    for by in range(0, h, 96):
        for bx in range(0, w, 128):
            out[by:by + 96, bx:bx + 128] = PATCHES[(bx // 128 + by // 96 * 3) % len(PATCHES)]
    return out


def make_source(ff: str, path: Path, size: str, matrix: str, name: str, rotation: int, seconds: float = 1.5) -> Path:
    w, h = (int(v) for v in size.split("x"))
    tag = name or "unknown"
    raw = path.with_suffix(".tmp.mp4") if rotation else path
    subprocess.run([ff, *Q, "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", size, "-framerate", "30", "-i", "-", "-vf",
                    f"scale=out_color_matrix={matrix}:out_range=tv,format=yuv420p,setparams=colorspace={tag}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "10", "-colorspace", tag, str(raw)],
                   input=patches(w, h).tobytes() * round(30 * seconds), check=True,
                   creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    if rotation:
        subprocess.run([ff, *Q, "-display_rotation", str(rotation), "-i", str(raw), "-c", "copy", str(path)], check=True)
        raw.unlink()
    return path


def numbered(ff: str, path: Path, rate: str, frames: int, size: tuple[int, int] = (320, 240)) -> Path:
    """framenum's frame-numbered video, made at 320x240 and scaled up block for block when bigger."""
    sys.path.insert(0, str(HERE))
    from framenum import make
    if size == (320, 240):
        return make(path, ff, fps=rate, frames=frames)
    small = make(path.with_suffix(".small.mp4"), ff, fps=rate, frames=frames)
    subprocess.run([ff, *Q, "-i", str(small), "-vf", f"scale={size[0]}:{size[1]}:flags=neighbor", "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(path)], check=True,
                   creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    small.unlink()
    return path


def make_sources(ff: str, d: Path, skip: set) -> None:
    d.mkdir(parents=True, exist_ok=True)
    if "cross" not in skip:
        for name, (size, matrix, tag, rot) in SOURCES.items():
            make_source(ff, d / f"{name}.mp4", size, matrix, tag, rot)
        make_source(ff, d / "long.mp4", "1280x720", "bt709", "", 0, seconds=12)
    for rate in RATES:
        key = rate.replace("/", "_")
        if "still" not in skip:
            numbered(ff, d / f"num{key}.mp4", rate, 160)
        if "reverse" not in skip:
            numbered(ff, d / f"big{key}.mp4", rate, 420, (1920, 1080))
    if "time" not in skip:
        for ext, codecs in (("mp4", ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"]),
                            ("mkv", ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"]),
                            ("webm", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus"]),
                            ("mov", ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"]),
                            ("avi", ["-c:v", "mpeg4", "-q:v", "3", "-c:a", "libmp3lame"])):
            subprocess.run([ff, *Q, "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=2", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=48000:duration=2", *codecs, "-shortest",
                            str(d / f"clip.{ext}")], check=True)


# ---------------------------------------------------------------- measures

def ffprobe(ff: str, path: Path) -> dict:
    out = subprocess.run([str(Path(ff).with_name("ffprobe.exe")), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,color_space", "-of", "json", str(path)], capture_output=True, text=True,
                         check=True).stdout
    return json.loads(out)["streams"][0]


def players_matrix(st: dict) -> tuple[str, str]:
    cs = str(st.get("color_space") or "")
    if cs == "bt709":
        return "bt709", "named"
    if cs in ("bt470bg", "smpte170m"):
        return "bt601", "named"
    return ("bt709" if int(st["width"]) >= 1280 or int(st["height"]) > 576 else "bt601"), "size"


def ff_frame(ff: str, path: Path, t: float, matrix: str):
    import io

    import numpy as np
    from PIL import Image
    png = subprocess.run([ff, *Q, "-ss", f"{t:.4f}", "-i", str(path), "-vf", f"setparams=colorspace={SETPARAMS[matrix]}",
                          "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"], capture_output=True, check=True,
                         creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS).stdout
    with Image.open(io.BytesIO(png)) as im:
        return np.asarray(im.convert("RGB"))


def flat(rgb, edge: int = 6):
    """Pixels whose colour is within 6 levels of the pixels `edge` away each way (inside a patch)."""
    import numpy as np
    a = rgb.astype(np.int16)
    m = np.ones(a.shape[:2], bool)
    for dy, dx in ((-edge, 0), (edge, 0), (0, -edge), (0, edge)):
        m &= np.abs(np.roll(a, (dy, dx), (0, 1)) - a).max(axis=2) <= 6
    m[:edge], m[-edge:], m[:, :edge], m[:, -edge:] = False, False, False, False
    return m


def to_patches(rgb, mask) -> dict:
    """PSNR and mean error of the masked pixels against the nearest of the colours drawn."""
    import numpy as np
    if rgb is None or not mask.any():
        return {"psnr": None, "mean_error": None}
    px = rgb[mask].astype(np.float64)
    pal = np.array(PATCHES, np.float64)
    d = px[:, None, :] - pal[None, :, :]
    near = pal[np.argmin((d ** 2).sum(axis=2), axis=1)]
    e = px - near
    mse = float((e ** 2).mean())
    return {"psnr": 99.0 if mse == 0 else round(float(10 * np.log10(255 ** 2 / mse)), 2),
            "mean_error": round(float(np.abs(e).mean()), 2)}


def reelport_frame(path: Path, t: float):
    sys.path.insert(0, str(HERE))
    import m10colours
    try:
        return m10colours._reelport_frames(path, [t])[0]
    except Exception:  # noqa: BLE001  reelport can't open it: not tested that way
        return None


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def yuv_md5(ff: str, path: Path) -> str:
    raw = subprocess.run([ff, *Q, "-i", str(path), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], capture_output=True,
                         check=True, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS).stdout
    return hashlib.md5(raw).hexdigest()


# ---------------------------------------------------------------- the jobs (one side, a fresh process)

def job_cross(src_dir: Path, work: Path) -> dict:
    from latheport import engines, pipeline
    ff = engines.find("ffmpeg")
    plan = [(s, c, f) for s in SOURCES for c in CASES for f in ("mp4", "avi")]
    plan += [("hd", "480p", f) for f in MORE_FORMATS] + [("sd", "turn", f) for f in MORE_FORMATS]
    plan += [(src, "plain", f) for src in ("hd601", "sd709") for f in NAMELESS]
    plan += [("long", "fit", f) for f in ("mp4", "webm")]
    out: dict = {"rows": []}
    for s, c, f in plan:
        src = src_dir / f"{s}.mp4"
        opts = {"target_size": 1} if c == "fit" else CASES[c]
        size, made, tag, rot = SOURCES.get(s, ("1280x720", "bt709", "", 0))
        t0 = time.perf_counter()
        dst = pipeline.convert(src, f, work / f"{s}-{c}-{f}", options=opts)
        took = time.perf_counter() - t0
        st = ffprobe(ff, dst)
        matrix, how = players_matrix(st)
        other = "bt601" if matrix == "bt709" else "bt709"
        fr = ff_frame(ff, dst, 0.5, matrix)
        mask = flat(fr)
        r = reelport_frame(dst, 0.5) if f in REELPORT_PLAYS else None
        row = {"src": s, "case": c, "fmt": f, "src_size": size, "src_matrix": made, "src_named": tag, "rotation": rot,
               "out_size": f"{st['width']}x{st['height']}", "out_named": st.get("color_space"), "players_matrix": matrix,
               "players_know_by": how, "F": to_patches(fr, mask), "O": to_patches(ff_frame(ff, dst, 0.5, other), mask),
               "R": to_patches(r, flat(r)) if r is not None else {"psnr": None, "mean_error": None},
               "md5": md5(dst), "yuv_md5": yuv_md5(ff, dst), "convert_s": round(took, 3), "mask_px": int(mask.sum())}
        out["rows"].append(row)
    return out


def _reelport_numbered(path: Path, times: list[float], fps: float):
    """reelport's frames for the host at those times: [(its time, the number it shows)] (None where none came)."""
    import numpy as np
    import reelport
    sys.path.insert(0, str(HERE))
    from framenum import number
    p = reelport.Player(path, host_frames=True, paused=True, muted=True)
    got_all = []
    try:
        def drain(ok, timeout=6.0, quiet=0.25):
            got, end, last = [], time.monotonic() + timeout, time.monotonic()
            while time.monotonic() < end:
                f = p.take_frame()
                if f is not None:
                    got.append(f)
                    last = time.monotonic()
                    continue
                if ok(got) and time.monotonic() - last >= quiet:
                    break
                time.sleep(0.002)
            return got
        drain(lambda g: g, quiet=0.2)
        for t in times:
            p.seek(t)
            got = drain(lambda g: g)
            if not got:
                got_all.append(None)
                continue
            info, data = got[-1]
            rgb = np.frombuffer(data, np.uint8).reshape(info.height, info.width, 4)[:, :, 2::-1]
            got_all.append((float(info.pts), number(rgb)))
    finally:
        p.close()
    return got_all


def _reelport_opened_at(path: Path, start: float):
    import numpy as np
    import reelport
    sys.path.insert(0, str(HERE))
    from framenum import number
    p = reelport.Player(path, host_frames=True, paused=True, muted=True, start=start)
    try:  # the last frame handed over once it's quiet: where it settled
        end, last, got = time.monotonic() + 6, time.monotonic(), None
        while time.monotonic() < end:
            f = p.take_frame()
            if f is not None:
                got, last = f, time.monotonic()
                continue
            if got is not None and time.monotonic() - last >= 0.4:
                break
            time.sleep(0.002)
    finally:
        p.close()
    if got is None:
        return None
    info, data = got
    return float(info.pts), number(np.frombuffer(data, np.uint8).reshape(info.height, info.width, 4)[:, :, 2::-1])


def job_still(rate: str, src_dir: Path, work: Path) -> dict:
    import shutil

    import numpy as np
    from PIL import Image
    sys.path.insert(0, str(HERE))
    from framenum import number

    from latheport.editor import frames, playback
    fps = RATES[rate]
    src = work / "num.mp4"
    shutil.copy(src_dir / f"num{rate.replace('/', '_')}.mp4", src)  # save_frame writes next to the video
    # a quarter of the way through each frame: reelport's frame there, at its own time
    shown = _reelport_numbered(src, [(n + 0.25) / fps for n in STILL_N], fps)
    out: dict = {"rate": rate, "rows": []}
    for n, got in zip(STILL_N, shown, strict=True):
        row = {"n": n, "reelport": got}
        if got is not None:
            pts = got[0]
            row["still"] = number(np.asarray(playback.still(src, pts, {}, (320, 240), "")))
            saved = playback.save_frame(src, pts, {}, "")
            with Image.open(saved) as im:
                row["saved"] = number(np.asarray(im.convert("RGB")))
            saved.unlink()
            row["ctl_next_still"] = number(np.asarray(playback.still(src, pts + 1 / fps, {}, (320, 240), "")))
        out["rows"].append(row)
    picture, _ = frames._video_frame(src)
    at = min(1.0, 160 / fps / 2)
    out["first_picture"] = {"at": at, "ffmpeg": number(np.asarray(picture.convert("RGB"))),
                            "reelport_opened": _reelport_opened_at(src, at)}
    return out


def job_reverse(rate: str, src_dir: Path, work: Path) -> dict:
    import numpy as np
    sys.path.insert(0, str(HERE))
    from framenum import number

    from latheport import engines, pipeline
    ff = engines.find("ffmpeg")
    fps = RATES[rate]
    src = src_dir / f"big{rate.replace('/', '_')}.mp4"
    out: dict = {"rate": rate, "rows": []}
    # one N whose time rounds up to the millisecond and one that rounds down (or lands)
    ups = [n for n in range(40, 110) if round(n / fps, 3) > n / fps + 1e-9]
    downs = [n for n in range(40, 110) if round(n / fps, 3) <= n / fps + 1e-9]
    for n in ([ups[0]] if ups else []) + [downs[0]]:
        start, end = round(n / fps, 3), round((n + KEEP) / fps, 3)
        dst = pipeline.convert(src, "avi", work / f"back{n}", options={"start": f"{start:.3f}", "end": f"{end:.3f}",
                                                                        "reverse": "yes"})
        raw = subprocess.run([ff, *Q, "-i", str(dst), "-vf", "scale=320:240:flags=neighbor", "-f", "rawvideo", "-pix_fmt",
                              "rgb24", "-"], capture_output=True, check=True,
                             creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS).stdout
        frames = np.frombuffer(raw, np.uint8).reshape(-1, 240, 320, 3)
        nums = [number(f) for f in frames]
        steps = [b - a for a, b in itertools.pairwise(nums)]
        want = list(range(n + KEEP - 1, n - 1, -1))
        ctl = subprocess.run([ff, *Q, "-i", str(src), "-vf", f"select=between(n\\,{n}\\,{n + 1}),scale=320:240:flags=neighbor",
                              "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True,
                             check=True).stdout
        cf = np.frombuffer(ctl, np.uint8).reshape(-1, 240, 320, 3)
        out["rows"].append({"n": n, "start": start, "end": end, "rounds": "up" if n in ups else "down",
                            "frames": len(nums), "first": nums[0] if nums else None, "last": nums[-1] if nums else None,
                            "twice": sum(1 for s in steps if s == 0), "missing": sum(abs(s) - 1 for s in steps if abs(s) > 1),
                            "wrong_way": sum(1 for s in steps if s > 0), "exact": nums == want,
                            "ctl_source": [number(f) for f in cf]})
    return out


def job_time(job: str, src_dir: Path, work: Path) -> dict:
    from latheport import pipeline
    src, fmt = job.split(">")
    calls = {"ffprobe": 0, "ffmpeg": 0}
    real = subprocess.run

    def counted(cmd, *a, **k):
        exe = Path(str(cmd[0] if isinstance(cmd, (list, tuple)) else cmd)).stem.lower()
        if exe in calls:
            calls[exe] += 1
        return real(cmd, *a, **k)
    subprocess.run = counted
    try:
        t0 = time.perf_counter()
        dst = pipeline.convert(src_dir / f"clip.{src}", fmt, work / "cold", options={})
        took = time.perf_counter() - t0
        first = dict(calls)
        t0 = time.perf_counter()
        pipeline.convert(src_dir / f"clip.{src}", fmt, work / "warm", options={})
        warm = time.perf_counter() - t0
    finally:
        subprocess.run = real
    return {"fmt": job, "wall_s": round(took, 4), "warm_s": round(warm, 4), **first, "md5": md5(dst)}


def child(side: str, kind: str, arg: str, src_dir: Path, work: Path) -> None:
    import latheport
    src = Path(latheport.__file__).resolve().parents[1]
    want = Path(os.environ["M10CROSS_SRC"]).resolve()
    if src != want:
        raise SystemExit(f"{side}: latheport came from the wrong tree ({src})")
    res = (job_cross(src_dir, work) if kind == "cross" else job_still(arg, src_dir, work) if kind == "still" else
           job_reverse(arg, src_dir, work) if kind == "reverse" else job_time(arg, src_dir, work))
    res.update(side=side, kind=kind)
    print("RESULT " + json.dumps(res), flush=True)


# ---------------------------------------------------------------- the parent

def run_side(side: str, kind: str, arg: str, args, keep: Path, src_dir: Path) -> dict:
    work = keep / side / kind / arg.replace("/", "_").replace(">", "-to-")
    work.mkdir(parents=True, exist_ok=True)
    src = str(args.before_src if side == "before" else ROOT)
    env = dict(os.environ, M10CROSS_SRC=src)
    code = (f"import sys; sys.path.insert(0, {src!r}); sys.path.insert(1, {str(HERE)!r}); import m10cross as m; "
            f"P = __import__('pathlib').Path; m.child({side!r}, {kind!r}, {arg!r}, P({str(src_dir)!r}), P({str(work)!r}))")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, cwd=str(work), timeout=1500, check=False,
                          creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    line = next((x for x in proc.stdout.splitlines() if x.startswith("RESULT ")), None)
    if proc.returncode or line is None:
        return {"kind": kind, "arg": arg, "side": side, "error": (proc.stderr or proc.stdout).strip().splitlines()[-6:]}
    return json.loads(line[7:])


def crosses(row: dict) -> bool:
    """Whether the result's size is on the other side of the HD/SD line from the source's as stored (the files this
    stage may change; the rest must come out as they did)."""
    w, h = (int(v) for v in row["out_size"].split("x"))
    sw, sh = (int(v) for v in row["src_size"].split("x"))
    return (w >= 1280 or h > 576) != (sw >= 1280 or sh > 576)


def judge_cross(row: dict) -> str:
    m = row["R"]["psnr"] if row["R"]["psnr"] is not None else row["F"]["psnr"]
    o = row["O"]["psnr"]
    if m is None or o is None:
        return "not tested"
    if row["R"]["psnr"] is not None and row["F"]["psnr"] is not None and not (row["F"]["psnr"] > o + 3):
        return "FAIL"
    return "pass" if m > o + 3 else "FAIL"


def judge_still(row: dict) -> dict:
    if row.get("reelport") is None:
        return {"still": "not tested", "saved": "not tested"}
    num = row["reelport"][1]
    if row["ctl_next_still"] == num:  # the control: the next frame's time must show another number
        return {"still": "not tested", "saved": "not tested"}
    return {"still": "pass" if row["still"] == num else "FAIL", "saved": "pass" if row["saved"] == num else "FAIL"}


def judge_reverse(row: dict) -> str:
    if row["ctl_source"] != [row["n"], row["n"] + 1]:
        return "not tested"
    return "pass" if row["exact"] else "FAIL"


def main() -> None:
    sys.path.insert(0, str(HERE))
    import measure as meas
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--time-reps", type=int, default=6)
    ap.add_argument("--before-src", type=Path, default=BEFORE_SRC)
    ap.add_argument("--skip", default="")
    ap.add_argument("--out", type=Path, default=HERE / "results" / "m10-cross-10b5.json")
    args = ap.parse_args()
    args.before_src = args.before_src.resolve()
    try:
        import psutil
        psutil.Process().cpu_affinity(list(range(min(12, os.cpu_count() or 12))))
    except (ImportError, OSError, AttributeError):
        pass
    skip = set(filter(None, args.skip.split(",")))
    keep = Path(tempfile.mkdtemp(prefix="m10cross-"))
    from latheport import engines
    t0 = time.perf_counter()
    make_sources(engines.find("ffmpeg"), keep / "src", skip)
    print(f"sources made ({time.perf_counter() - t0:.0f} s)", flush=True)
    wall = time.perf_counter()
    res: dict = {"scorecard": "M10 stage 10b4/10b5: crossing the HD/SD line, named video into formats without names, "
                              "the editor's still and saved frame, Backwards, probes (before and after, taking turns)",
                 "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "machine": meas.machine(),
                 "rounds": args.rounds, "cross": [], "still": [], "reverse": [], "time": []}
    jobs = ([("cross", "-")] if "cross" not in skip else []) + ([("still", r) for r in RATES] if "still" not in skip else []) + \
           ([("reverse", r) for r in RATES] if "reverse" not in skip else [])
    for rnd in range(args.rounds):
        for i, (kind, arg) in enumerate(jobs):
            for side in (("before", "after") if (rnd + i) % 2 == 0 else ("after", "before")):
                t1 = time.perf_counter()
                row = run_side(side, kind, arg, args, keep / f"r{rnd}", keep / "src")
                row["round"], row["job_s"] = rnd, round(time.perf_counter() - t1, 1)
                for r in row.get("rows", []):
                    r["check"] = (judge_cross(r) if kind == "cross" else judge_still(r) if kind == "still" else
                                  judge_reverse(r))
                    if kind == "cross":
                        r["crosses"] = crosses(r)
                res[kind].append(row)
                print(f"r{rnd} {kind} {arg} {side}: {row.get('error') or str(len(row.get('rows', []))) + ' rows'} "
                      f"({row['job_s']} s)", flush=True)
            meas.save(res, args.out)
    if "time" not in skip:
        for rep in range(args.time_reps):
            for j, job in enumerate(TIMED):
                for side in (("before", "after") if (rep + j) % 2 == 0 else ("after", "before")):
                    row = run_side(side, "time", job, args, keep / f"t{rep}", keep / "src")
                    row["rep"] = rep
                    res["time"].append(row)
                    print(f"t{rep} {job} {side}: {row.get('error') or row['wall_s']}", flush=True)
            meas.save(res, args.out)
        summary = {}
        for job in TIMED:
            for side in ("before", "after"):
                rows = [r for r in res["time"] if r.get("fmt") == job and r["side"] == side and "error" not in r]
                if rows:
                    summary[f"{job} {side}"] = {"median_s": round(statistics.median(r["wall_s"] for r in rows), 4),
                                                "min_s": min(r["wall_s"] for r in rows),
                                                "max_s": max(r["wall_s"] for r in rows),
                                                "warm_median_s": round(statistics.median(r["warm_s"] for r in rows), 4),
                                                "ffprobe": sorted({r["ffprobe"] for r in rows}),
                                                "ffmpeg": sorted({r["ffmpeg"] for r in rows}),
                                                "md5": sorted({r["md5"] for r in rows}), "n": len(rows)}
        res["time_summary"] = summary
        print(json.dumps(summary, indent=1), flush=True)
    res["kept"] = keep.name
    res["wall_s"] = round(time.perf_counter() - wall)
    meas.save(res, args.out)
    print(f"done in {res['wall_s']} s -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
