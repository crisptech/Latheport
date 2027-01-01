"""M6: Matroska/WebM and the other codecs on the graphics card (stage 3: VP9). reelport (its own MP4 and
Matroska readers, D3D11VA decoding of H.264, HEVC, AV1 and VP9, pictures sampled in place) against VLC 3.0.24 with
its defaults (hardware decoding) on every video of the corpus, with the black backdrop behind the players.

    python benchmarks/scorecard/m6.py clips                      (test clips into work/m6/clips, FFmpeg)
    python benchmarks/scorecard/m6.py frames [--only hevc,av1]   (decoded frames against FFmpeg's; no screen)
    python benchmarks/scorecard/m6.py run [--runs 9] [--seconds 55] [--skip controls,first,seek,steady,clock]
        [--only hevc-1080p30] [--out benchmarks/scorecard/results/m6-codecs.json]

frames   For each corpus video reelport plays and each 10-bit clip: 300 frames from the start and 50 from each of
         three mid-GOP seek points (450 per file); for the short AV1 feature clips (superres, loop restoration,
         segmentation, odd sizes, WebM, a live recording, film grain) 60 from the start and 20 mid-GOP; for the
         VP9 clips (work/m6/clips/make-vp9-stage3.ps1) 85 from the start and 30 mid-GOP. Decoded by
         reelport.dll (rp_decode_frames: copied to a staging texture for this test only, NV12 or P010) and by
         FFmpeg (-pix_fmt nv12 or p010le), compared byte for byte; once per file also against FFmpeg decoding
         from frame 0 without seeking, the frames picked by number; the corpus' own reference frames too.
         Controls: the comparison against the next frame must fail; each frame's time code (read from its own
         pixels) must match its timestamp, or be the code FFmpeg's identical frame shows (a code the encoder
         blurred: counted apart, as is a clip without a time code); a device without a video decoder (WARP) must
         not give frames of the new codecs. Film grain: compared with FFmpeg's frames with and without grain.
run      Per file, players taking turns: first frame (warm launches, the order flipping each run), seek (8 seeks
         per session: first picture and exact second read off the screen), steady (CPU by cycle counts over
         --seconds, private memory, shown/dropped/late) and, for reelport on the new codecs, clock (the time code
         on screen against rp_position for 20 s, as m2.py; a read beyond the limit whose code the file's own encoded
         pictures show, from a frame within the limit of the clock, is set aside and counted: m6.misread_codes). Every
         time code read first checks that the window under it is the measured player's (WindowFromPoint and its
         owner process); a read of another window is set aside as not tested. A file reelport cannot play yet is
         written down as "not played" with its message (VLC is still measured), not as a failure.
Each command keeps the other's section of the JSON. Every process this script starts (players, FFmpeg) runs
inside one job with a memory cap."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m1
import m2
import measure
import players
from players import ReelportPlayer

ROOT = players.ROOT
CORPUS = m2.CORPUS
CLIPS = ROOT / "work" / "m6" / "clips"
CODECS = ("h264", "hevc", "vp9", "av1")
FORMATS = ("1080p30", "1080p60", "2160p60")
PLAYERS = ("vlc", "reelport")
SEGMENTS = ((0.0, 300), (13.4, 50), (27.0, 50), (41.3, 50))     # (start s, frames): 450 per file
CLIP_SEGMENTS = ((0.0, 300), (6.4, 50), (10.2, 50))             # the clips are 15 s long
WARP, INTEL = 128, 1024
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m6-codecs.json"
MEMORY_CAP_GB = 8
# 10-bit clips (FFmpeg as a black box): name -> encoder arguments
CLIP_ARGS = {
    "hevc10-1080p30.mkv": ["-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-preset", "fast", "-crf", "24",
                           "-x265-params", "keyint=60:min-keyint=60:scenecut=0:pools=4:frame-threads=2:log-level=error"],
    "hevc10-1080p30.mp4": ["-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-preset", "fast", "-crf", "24",
                           "-x265-params", "keyint=60:min-keyint=60:scenecut=0:pools=4:frame-threads=2:log-level=error",
                           "-tag:v", "hvc1"],
    "hevc-1080p30.mp4": ["-c:v", "libx265", "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "24",
                         "-x265-params", "keyint=60:min-keyint=60:scenecut=0:pools=4:frame-threads=2:log-level=error",
                         "-tag:v", "hvc1"],
    "av1-10-1080p30.mp4": ["-c:v", "libsvtav1", "-pix_fmt", "yuv420p10le", "-preset", "10", "-crf", "36", "-g", "60",
                           "-svtav1-params", "lp=4"],
    "av1-10-1080p30.mkv": ["-c:v", "libsvtav1", "-pix_fmt", "yuv420p10le", "-preset", "10", "-crf", "36", "-g", "60",
                           "-svtav1-params", "lp=4"],
}


# corpus files copied into Matroska without Cues and with Clusters of unknown size (FFmpeg's live mode), so the
# reader's scanning seek and unknown sizes are checked on real files: name -> source in the corpus
REMUX = {"hevc-1080p30-live.mkv": "hevc-1080p30.mkv", "h264-1080p30.mkv": "h264-1080p30.mp4"}
REMUX_ARGS = {"hevc-1080p30-live.mkv": ["-live", "1"], "h264-1080p30.mkv": []}

# AV1 clips (stage 2; FFmpeg as a black box, testsrc2 without a time code, 30 fps): other encoders and frame
# structures (libaom; SVT-AV1 random access and low delay; a keyframe each 2 s), and the coding tools the corpus
# does not use (a keyframe each second): name -> FFmpeg arguments after -y, in the order they are made
_SRC360 = ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30"]
_SRC642 = ["-f", "lavfi", "-i", "testsrc2=size=642x362:rate=30"]
_SRC4S = ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=4"]
AV1_CLIPS = {
    "av1-aom-360p.mp4": [*_SRC4S, "-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "40", "-g", "60"],
    "av1-svt-lowdelay-360p.mp4": [*_SRC4S, "-c:v", "libsvtav1", "-preset", "10", "-crf", "40", "-g", "60", "-svtav1-params",
                                  "pred-struct=1:lp=4"],
    "av1-svt-360p.mp4": [*_SRC4S, "-c:v", "libsvtav1", "-preset", "10", "-crf", "40", "-g", "60", "-svtav1-params", "lp=4"],
    "av1-aom-tools-360p.mp4": [*_SRC360, "-frames:v", "90", "-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "36", "-g", "30",
                               "-tile-columns", "1", "-tile-rows", "1", "-aom-params",
                               "enable-restoration=1:enable-qm=1:aq-mode=1:deltaq-mode=1", "-pix_fmt", "yuv420p"],
    "av1-svt-superres-360p.mp4": [*_SRC360, "-frames:v", "90", "-c:v", "libsvtav1", "-preset", "10", "-crf", "36", "-g", "30",
                                  "-svtav1-params", "superres-mode=1:superres-denom=12:superres-kf-denom=12",
                                  "-pix_fmt", "yuv420p"],
    "av1-svt-lr-360p.mp4": [*_SRC360, "-frames:v", "60", "-c:v", "libsvtav1", "-preset", "4", "-crf", "36", "-g", "30",
                            "-svtav1-params", "enable-restoration=1:lp=4", "-pix_fmt", "yuv420p"],
    "av1-aom-642x362.webm": [*_SRC642, "-frames:v", "90", "-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "36", "-g", "30",
                             "-pix_fmt", "yuv420p"],
    "av1-svt10-642x362.mkv": [*_SRC642, "-frames:v", "90", "-c:v", "libsvtav1", "-preset", "10", "-crf", "36", "-g", "30",
                              "-pix_fmt", "yuv420p10le"],
    "av1-svt-360p-live.mkv": ["-i", str(CLIPS / "av1-svt-360p.mp4"), "-map", "0:v", "-c", "copy", "-live", "1",
                              "-f", "matroska"],
    "av1-svt-grain-720p.mp4": ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30,noise=alls=20:allf=t", "-frames:v",
                               "120", "-c:v", "libsvtav1", "-preset", "8", "-crf", "35", "-g", "60", "-svtav1-params",
                               "film-grain=10", "-pix_fmt", "yuv420p"],
}
AV1_SEGMENTS = ((0.0, 60), (1.1, 20))                  # 1.1 s: frame 33, mid-GOP
# VP9 clips (stage 3; libvpx-vp9 through FFmpeg as a black box, testsrc2, 30 fps), made by
# work/m6/clips/make-vp9-stage3.ps1 (two-pass encodes need two FFmpeg runs): hidden frames in superframes (8 and
# 10 bits), odd sizes in Matroska and MP4, 4x2 tiles with backward adaptation and cyclic-refresh segmentation,
# variance segmentation, error resilient frames, lossless, a live recording, a size change at a key frame
VP9_CLIPS = ("vp9-2pass-360p.webm", "vp9-10-2pass-360p.webm", "vp9-10-641x361.mkv", "vp9-353x289.mp4",
             "vp9-tools-720p.mp4", "vp9-aq1-360p.webm", "vp9-err-360p.webm", "vp9-lossless-176x144.webm",
             "vp9-2pass-360p-live.mkv", "vp9-keyresize-360p.webm")
VP9_SEGMENTS = ((0.0, 85), (1.1, 30))                  # 1.1 s: frame 33, mid-GOP
VP9_SHORT = ((0.0, 30),)                               # the lossless clip: 30 frames
RESIZED = ("vp9-keyresize-360p.webm",)                 # 640x360 for 45 frames, then 480x270
GRAIN_CLIPS = ("av1-svt-grain-720p.mp4",)
NO_GRAIN = ["-export_side_data", "film_grain"]         # FFmpeg's AV1 decoder then leaves the grain out


def cap_memory(gb: int) -> None:
    """Puts this process (and so every process it starts) in a job whose total committed memory is capped."""
    job = players.Job()
    limits = players._ExtLimits(LimitFlags=0x200, JobMemoryLimit=gb << 30)    # JOB_OBJECT_LIMIT_JOB_MEMORY
    players.kernel32.SetInformationJobObject(job.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
    players.kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    me = players.kernel32.GetCurrentProcess()
    if not players.kernel32.AssignProcessToJobObject(job.handle, me):
        print(f"note: memory cap not applied ({ctypes.get_last_error()})", flush=True)
    cap_memory.job = job          # kept open for the life of the process (closing it would end the run)


def videos() -> list[str]:
    files = m2.manifest()
    out = []
    for fmt in FORMATS:
        for codec in CODECS:
            out += [n for n, row in files.items() if n.startswith(f"{codec}-{fmt}.") and "video" in row]
    return out


def probe_video(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=codec_name,width,height,r_frame_rate,pix_fmt", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    s = json.loads(out)["streams"][0]
    return {"codec": s["codec_name"], "width": s["width"], "height": s["height"], "fps": s["r_frame_rate"],
            "pix_fmt": s["pix_fmt"]}


# ---- clips -------------------------------------------------------------------------------------------------------
def clips() -> None:
    CLIPS.mkdir(parents=True, exist_ok=True)
    for name, args in CLIP_ARGS.items():
        path = CLIPS / name
        if path.exists():
            print(f"{name}: there", flush=True)
            continue
        w, h, fps = 1920, 1080, 30
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-threads", "4",
               "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}:duration=15",
               "-vf", m1_code_filter(w, h, fps), *args, "-an", str(path)]
        t0 = time.perf_counter()
        subprocess.run(cmd, check=True, creationflags=0x00004000)       # below normal priority
        print(f"{name}: {path.stat().st_size} bytes in {time.perf_counter() - t0:.0f} s", flush=True)
    for name, source in REMUX.items():
        path = CLIPS / name
        if not path.exists():
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(CORPUS / source), "-map", "0:v",
                            "-c", "copy", *REMUX_ARGS[name], str(path)], check=True)
        print(f"{name}: {path.stat().st_size} bytes (video of {source}, copied)", flush=True)
    for name, args in AV1_CLIPS.items():
        path = CLIPS / name
        if not path.exists():
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-threads", "4", *args, str(path)],
                           check=True, creationflags=0x00004000)
        print(f"{name}: {path.stat().st_size} bytes", flush=True)


def m1_code_filter(w: int, h: int, fps: int) -> str:
    import corpus
    return corpus.code_filter(w, h, fps)


# ---- frames against FFmpeg ---------------------------------------------------------------------------------------
def frame_bytes(w: int, h: int, deep: bool) -> int:
    """Octets of a tightly packed NV12 or P010 picture (odd sizes: the last row and column have chroma)."""
    return (w * h + 2 * ((w + 1) // 2) * ((h + 1) // 2)) * (2 if deep else 1)


def frame_sizes(path: Path) -> list[tuple[int, int]]:
    """Each frame's size in output order (ffprobe), for streams whose picture size changes."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=width,height",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    return [tuple(int(x) for x in line.split(",")[:2]) for line in out.split()]


def compare(dll, path: Path, v: dict, start: float, count: int, flags: int = 0, ffargs: list[str] | None = None,
            noseek: bool = False) -> dict:
    """reelport's frames against FFmpeg's from `start`, byte for byte (NV12 for 8 bits, P010 for 10). noseek: FFmpeg
    decodes from frame 0 and the frames are picked by number (no seeking on FFmpeg's side). ffargs: FFmpeg input
    options (NO_GRAIN). A stream whose picture size changes (RESIZED) is compared at each frame's own size (FFmpeg
    with -noautoscale)."""
    import numpy as np
    w, h = v["width"], v["height"]
    num, _, den = v["fps"].partition("/")
    fps = float(num) / float(den or 1)
    deep = "10" in v["pix_fmt"]
    first = round(start * fps)
    sizes = frame_sizes(path) if path.name in RESIZED else None

    def size_at(i: int) -> tuple[int, int]:
        return sizes[min(first + i, len(sizes) - 1)] if sizes else (w, h)
    # (a stream whose size changes: FFmpeg rebuilds its filters at the change and select's frame count starts
    # again, so its first frames are skipped here instead)
    skip_here = first if noseek and sizes else 0
    where = ["-i", str(path)] if skip_here else \
        ["-i", str(path), "-vf", f"select=gte(n\\,{first})", "-fps_mode", "passthrough"] if noseek else \
        ["-ss", f"{start}", "-i", str(path)]
    # 10 bits at an odd width: FFmpeg's conversion to p010le leaves the last chroma column 0 (its planar output
    # has the samples): take yuv420p10le and interleave here
    planar = deep and any(sw % 2 for sw, _ in (sizes or [(w, h)]))
    pix = "yuv420p10le" if planar else "p010le" if deep else "nv12"
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-threads", "6", *(ffargs or []), *where,
                           "-frames:v", str(count + 1 + skip_here), *(["-noautoscale"] if sizes else []),
                           "-f", "rawvideo",
                           "-pix_fmt", pix, "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    refs: list = []
    for k in range(skip_here):
        ff.stdout.read(frame_bytes(*sizes[min(k, len(sizes) - 1)], deep))

    def to_p010(data: bytes, fw: int, fh: int):
        px = np.frombuffer(data, "<u2")
        c = ((fw + 1) // 2) * ((fh + 1) // 2)
        uv = np.empty(2 * c, "<u2")
        uv[0::2], uv[1::2] = px[fw * fh:fw * fh + c], px[fw * fh + c:]
        return (np.concatenate([px[:fw * fh], uv]) << 6).astype("<u2").view(np.uint8)

    def ref(i: int):
        while len(refs) <= i:
            fw, fh = size_at(len(refs))
            n = frame_bytes(fw, fh, deep)
            data = ff.stdout.read(n)
            refs.append(None if len(data) != n else to_p010(data, fw, fh) if planar else np.frombuffer(data, np.uint8))
        return refs[i]
    out = {"file": path.name, "start_s": start, "frames_asked": count, "flags": flags, "max_diff": 0,
           "frames_compared": 0, "frames_differing": 0, "next_frame_min_diff": None, "timecode_mismatches": [],
           "timecode_checked": 0, "timecode_unreadable": 0, "pts_mismatches": [], "size_mismatches": 0,
           "format": "P010" if deep else "NV12", "ffmpeg": "from frame 0, frames picked by number" if noseek else
           f"-ss {start}", "ffmpeg_args": ffargs or [], "mean_abs_diff": 0.0}
    # Matroska keeps times in milliseconds (the corpus' timestamp scale): allow that rounding
    tol = 0.0006 if path.suffix in (".mkv", ".webm") else 1e-6
    mean_sum = [0.0]

    def each(ctx, i, pts, data, n, fw, fh):
        ours = np.ctypeslib.as_array(data, (n,))
        if (fw, fh) != size_at(i) or n != frame_bytes(fw, fh, deep):
            out["size_mismatches"] += 1
            return 0
        r0, r1 = ref(i), ref(i + 1)
        if r0 is not None:
            diff = np.abs(ours.astype(np.int32) - r0.astype(np.int32))
            d = int(diff.max())
            out["max_diff"] = max(out["max_diff"], d)
            out["frames_compared"] += 1
            out["frames_differing"] += d > 0
            mean_sum[0] += float(diff.mean())
        if r1 is not None and r1.size == ours.size:
            d1 = int(np.abs(ours.astype(np.int32) - r1.astype(np.int32)).max())
            out["next_frame_min_diff"] = d1 if out["next_frame_min_diff"] is None else min(out["next_frame_min_diff"], d1)
        k = round((start + i / fps) * fps)
        if abs(pts - k / fps) > tol:
            out["pts_mismatches"].append([i, round(pts, 6)])
        luma = ours[1::2] if deep else ours        # P010: the high byte of each little-endian sample
        code = m2.code_of(luma, fw, fh)
        if code == (k // round(fps), k % round(fps)):
            out["timecode_checked"] += 1
        elif r0 is not None and m2.code_of(r0[1::2] if deep else r0, fw, fh) == code:
            # FFmpeg's frame shows the same code: the encoder blurred it (or the clip has none)
            out["timecode_unreadable"] += 1
        else:
            out["timecode_mismatches"].append([i, *code])
        refs[i] = None
        return 0
    t0 = time.perf_counter()
    got = dll.rp_decode_frames(str(path), start, count, flags, m2.CB(each), None)
    out["seconds"] = round(time.perf_counter() - t0, 2)
    ff.stdout.close()
    ff.wait()
    out["frames_delivered"] = got
    if got < 0:
        out["error"] = m2.last_error(dll)
    out["mean_abs_diff"] = round(mean_sum[0] / max(1, out["frames_compared"]), 4)
    out["ok"] = (got == count and out["frames_compared"] == count and out["max_diff"] == 0 and not out["size_mismatches"]
                 and not out["timecode_mismatches"] and not out["pts_mismatches"])
    out["timecode_mismatches"] = out["timecode_mismatches"][:5]
    out["pts_mismatches"] = out["pts_mismatches"][:5]
    return out


def against_reference(dll, path: Path, kind: str, at: float) -> dict:
    """reelport's frame at `at` against the corpus' own <stem>.<kind>.nv12 (16-byte header, then NV12)."""
    import numpy as np
    raw = m1.raw_name(path.name, kind)
    if not raw.is_file():
        return {"file": path.name, "reference": raw.name, "status": "not tested", "why": "no reference file"}
    want = np.frombuffer(raw.read_bytes()[16:], np.uint8)
    got: dict = {}

    def each(ctx, i, pts, data, n, fw, fh):
        got["frame"] = np.ctypeslib.as_array(data, (n,)).copy()
        got["pts"] = pts
        return 0
    n = dll.rp_decode_frames(str(path), at, 1, 0, m2.CB(each), None)
    if n != 1 or "frame" not in got:
        return {"file": path.name, "reference": raw.name, "status": "FAIL", "error": m2.last_error(dll)}
    f = got["frame"]
    d = int(np.abs(f.astype(np.int16) - want.astype(np.int16)).max()) if f.size == want.size else None
    return {"file": path.name, "reference": raw.name, "pts": round(got["pts"], 4), "max_diff": d,
            "status": "pass" if d == 0 else "FAIL"}


def frames(results: dict, only: str) -> None:
    dll = m2.load_dll()
    sec: dict = {"method": "rp_decode_frames (decode on the graphics card, copy to a staging texture, tightly packed "
                           "NV12 or P010) against `ffmpeg -ss S -i FILE -frames:v N -pix_fmt nv12|p010le` byte for "
                           "byte; FFmpeg as a black box", "files": {}, "controls": [], "references": []}
    targets = ([(CORPUS / n, SEGMENTS) for n in videos()] + [(CLIPS / n, CLIP_SEGMENTS) for n in CLIP_ARGS]
               + [(CLIPS / n, SEGMENTS) for n in REMUX] + [(CLIPS / n, AV1_SEGMENTS) for n in AV1_CLIPS]
               + [(CLIPS / n, VP9_SHORT if "lossless" in n else VP9_SEGMENTS) for n in VP9_CLIPS])
    for path, segments in targets:
        if only and not any(o in path.name for o in only.split(",")):
            continue
        if not path.is_file():
            sec["files"][path.name] = {"status": "not tested", "why": "file missing (m6.py clips makes the clips)"}
            continue
        v = probe_video(path)
        entry: dict = {"video": v, "segments": []}
        # the segments with FFmpeg seeking, then the second one again with FFmpeg decoding from frame 0
        for start, count, noseek in [(a, n, False) for a, n in segments] + [(*segments[min(1, len(segments) - 1)], True)]:
            s = compare(dll, path, v, start, count, noseek=noseek)
            entry["segments"].append(s)
            print(f"  {path.name} from {start} s ({s['ffmpeg']}): {s['frames_compared']}/{count} compared, "
                  f"{s['frames_differing']} differ, max diff {s['max_diff']}, next-frame min diff "
                  f"{s['next_frame_min_diff']}, time codes checked {s['timecode_checked']} off "
                  f"{len(s['timecode_mismatches'])} unreadable {s['timecode_unreadable']}, pts off "
                  f"{len(s['pts_mismatches'])}, {s['seconds']} s {s.get('error', '')}", flush=True)
            if s["frames_delivered"] < 0:
                break                                    # not played: the first segment says why
        segs = entry["segments"]
        if segs[0]["frames_delivered"] < 0:
            entry.update(status="not played", why=segs[0].get("error"))
        else:
            entry.update(status="pass" if all(s["ok"] for s in segs) else "FAIL",
                         frames_compared=sum(s["frames_compared"] for s in segs),
                         frames_identical=sum(s["frames_compared"] - s["frames_differing"] for s in segs),
                         max_diff=max(s["max_diff"] for s in segs),
                         timecode_checked=sum(s["timecode_checked"] for s in segs),
                         timecode_unreadable=sum(s["timecode_unreadable"] for s in segs))
        sec["files"][path.name] = entry
        print(f"{path.name}: {entry['status']} {entry.get('frames_identical', '')}/{entry.get('frames_compared', '')} "
              f"{entry.get('why') or ''}", flush=True)
    for path in (CORPUS / n for n in videos()):
        if (only and not any(o in path.name for o in only.split(","))) or \
                sec["files"].get(path.name, {}).get("status") in (None, "not played", "not tested"):
            continue
        for kind, at in (("first", 0.0), ("at5s", 5.0)):
            r = against_reference(dll, path, kind, at)
            if r["status"] != "not tested":
                sec["references"].append(r)
                print(f"  {path.name} against {r['reference']}: {r['status']} (max diff {r.get('max_diff')})", flush=True)
    played = [e for e in sec["files"].values() if e.get("status") in ("pass", "FAIL")]
    sec["frames_compared"] = sum(e["frames_compared"] for e in played)
    sec["frames_identical"] = sum(e["frames_identical"] for e in played)
    sec["controls"].append(measure.control(
        "frames_equal_ffmpeg", all(e["status"] == "pass" for e in played) if played else None,
        f"{sec['frames_identical']} of {sec['frames_compared']} frames identical over {len(played)} files"))
    nxt = [s["next_frame_min_diff"] for e in played for s in e["segments"] if s["next_frame_min_diff"] is not None]
    sec["controls"].append(measure.control(
        "comparison_against_the_next_frame_fails", (min(nxt) > 0) if nxt else None,
        f"smallest max difference against the following frame {min(nxt) if nxt else None} (want > 0)"))
    tc_bad = sum(len(s["timecode_mismatches"]) + len(s["pts_mismatches"]) for e in played for s in e["segments"])
    tc_ok = sum(e["timecode_checked"] for e in played)
    tc_unread = sum(e["timecode_unreadable"] for e in played)
    sec["controls"].append(measure.control(
        "time_codes_match_timestamps", (tc_bad == 0) if played else None,
        f"{tc_bad} frames whose own time code or timestamp is off; {tc_ok} time codes read and right, {tc_unread} "
        "not readable (the same code in FFmpeg's identical frame: blurred by the encoder, or a clip without one; "
        "their timestamps are still checked)"))
    refs = sec["references"]
    sec["controls"].append(measure.control(
        "corpus_reference_frames_equal", all(r["status"] == "pass" for r in refs) if refs else None,
        f"{sum(r['status'] == 'pass' for r in refs)} of {len(refs)} reference frames identical"))
    # film grain: against FFmpeg's frames with the grain and without it, on both adapters (a match with the grain
    # and not without it shows the grain is applied, and applied exactly)
    sec["grain"] = {}
    for name in GRAIN_CLIPS:
        e = sec["files"].get(name, {})
        if e.get("status") not in ("pass", "FAIL"):
            continue
        g = sec["grain"][name] = {}
        for adapter, flags in (("default", 0), ("intel", INTEL)):
            for kind, args in (("with_grain", None), ("without_grain", NO_GRAIN)):
                s = compare(dll, CLIPS / name, e["video"], 0.0, 120, flags, ffargs=args)
                g[f"{adapter}_{kind}"] = {k: s.get(k) for k in ("frames_delivered", "frames_compared", "frames_differing",
                                                                "max_diff", "mean_abs_diff", "error")}
                print(f"  grain {name} {adapter} against FFmpeg {kind}: {s['frames_compared']} compared, "
                      f"{s['frames_differing']} differ, max diff {s['max_diff']}, mean {s['mean_abs_diff']}", flush=True)
        d = g["default_with_grain"]
        sec["controls"].append(measure.control(
            f"film_grain_applied_exactly_{Path(name).stem}", d["frames_compared"] == 120 and d["frames_differing"] == 0,
            f"default adapter: {d['frames_compared'] - d['frames_differing']} of {d['frames_compared']} identical with "
            f"FFmpeg's grain"))
        n = g["default_without_grain"]
        sec["controls"].append(measure.control(
            f"film_grain_comparison_sees_grain_{Path(name).stem}", n["frames_differing"] > 0,
            f"against FFmpeg without grain {n['frames_differing']} of {n['frames_compared']} differ (max "
            f"{n['max_diff']}): the grain is there, so the comparison above can fail"))
    # the second adapter (Intel UHD 770 here): the start of each new-codec file played above
    sec["intel"] = {}
    for path in ([CORPUS / n for n in videos()] + [CLIPS / n for n in CLIP_ARGS] + [CLIPS / n for n in AV1_CLIPS]
                 + [CLIPS / n for n in VP9_CLIPS]):
        e = sec["files"].get(path.name, {})
        if e.get("status") not in ("pass", "FAIL") or path.name.startswith("h264"):
            continue
        if path.name in GRAIN_CLIPS:
            sec["intel"][path.name] = {"status": "differs (film grain)", "grain": sec["grain"].get(path.name, {})}
            continue
        s = compare(dll, path, e["video"], 0.0, min(120, e["segments"][0]["frames_asked"]), INTEL)
        if s["frames_delivered"] < 0:
            sec["intel"][path.name] = {"status": "not tested" if "no Intel" in str(s.get("error")) else "refused",
                                       "why": s.get("error")}
        else:
            sec["intel"][path.name] = {"status": "pass" if s["ok"] else "FAIL", "segment": s}
        print(f"  intel {path.name}: {sec['intel'][path.name]['status']} {s['frames_compared']} compared, "
              f"max diff {s['max_diff']} {s.get('error', '')}", flush=True)
    for path in (CORPUS / n for n in videos()):
        e = sec["files"].get(path.name, {})
        if e.get("status") != "pass" or path.name.startswith("h264"):
            continue
        s = compare(dll, path, e["video"], 0.0, 4, WARP)
        sec["controls"].append(measure.control(
            f"no_hardware_decoder_fails_{path.stem}", s["frames_delivered"] < 0,
            f"WARP device (no video decoder): {s['frames_delivered']} frames, error {s.get('error')!r} (want a "
            "failure: the frames above came from the graphics card)"))
    results["frames"] = sec


def misread_codes(path: Path, video: dict, seconds: float) -> dict:
    """Time codes the file's own encoded pictures read as, other than their own (FFmpeg's frames, the first
    `seconds`): code -> frame numbers. A lossy encode can blur a box of the code (av1-1080p30: frames 64, 72 and 74
    read 4 frames early)."""
    import numpy as np
    w, h, fps = video["width"], video["height"], round(m2.fps_of(video))
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-threads", "4", "-i", str(path), "-frames:v", str(int(seconds * fps)),
                           "-f", "rawvideo", "-pix_fmt", "gray", "-"], stdout=subprocess.PIPE)
    out: dict = {}
    for k in range(int(seconds * fps)):
        data = ff.stdout.read(w * h)
        if len(data) < w * h:
            break
        code = m2.code_of(np.frombuffer(data, np.uint8), w, h)
        if code != (k // fps, k % fps):
            out.setdefault(code, []).append(k)
    ff.stdout.close()
    ff.wait()
    return out


# ---- run -----------------------------------------------------------------------------------------------------------
def warp_probe(name: str) -> dict:
    """reelport on a WARP device (no video decoder): what it shows and which decoder it names."""
    p = ReelportPlayer(CORPUS / name, flags=WARP)
    try:
        rect = p.video_rect(10.0, fit=False)
        got = measure.wait_picture(rect, time.perf_counter(), 5.0, p.check) if rect else None
        raw = p.raw_stats() or {}
        return {"picture": got is not None, "decoder": raw.get("decoder")}
    except players.PlayerError as e:
        return {"picture": False, "error": str(e)}
    finally:
        p.close()
        measure.pause_between()


def run_controls(psutil) -> list[dict]:
    """M2's controls, with its WARP control brought up to date: since M3 reelport plays H.264 without a hardware
    decoder through its own software decoder, so on WARP H.264 must play and name that decoder, while a codec
    with no software decoder in reelport (HEVC) must fail."""
    out = [c for c in m2.run_controls(psutil) if c["name"] != "no_hardware_decoder_fails_reelport"]
    h264 = warp_probe("h264-1080p30.mp4")
    out.append(measure.control("no_hardware_decoder_h264_falls_back_to_software_reelport",
                               h264.get("picture") and "software" in str(h264.get("decoder")), f"WARP device gave {h264}"))
    hevc = warp_probe("hevc-1080p30.mkv")
    out.append(measure.control("no_hardware_decoder_hevc_fails_reelport", not hevc.get("picture"), f"WARP device gave {hevc}"))
    av1 = warp_probe("av1-1080p30.mp4")
    out.append(measure.control("no_hardware_decoder_av1_fails_reelport", not av1.get("picture"), f"WARP device gave {av1}"))
    vp9 = warp_probe("vp9-1080p30.webm")
    out.append(measure.control("no_hardware_decoder_vp9_fails_reelport", not vp9.get("picture"), f"WARP device gave {vp9}"))
    out += owner_controls()
    return out


def owner_controls() -> list[dict]:
    """The screen reads' owner check (measure.Owner) can fail and can pass: with reelport's window under the time code
    the reads count; with another window put over it (a topmost Tk window, another process) they are set aside."""
    name = "hevc-1080p30.mkv"
    video = m2.manifest()[name]["video"]
    p = ReelportPlayer(CORPUS / name)
    tc = None
    try:
        rect = p.video_rect(15.0)
        if rect is None or measure.wait_picture(rect, time.perf_counter(), 15.0, p.check) is None:
            return [measure.control("owner_check_sets_aside_a_covering_window", None, "no picture")]
        time.sleep(1.0)
        rect = p.video_rect(2.0)
        tc = measure.Timecode(rect, video["width"], video["height"], pids=p.pids)
        own = m2.owned_read(tc)
        cover = f"{tc.grab.w + 40}x{tc.grab.h + 40}+{tc.x0 - 20}+{tc.y0 - 20}"
        proc, job = measure.helper(measure.TK_WINDOW.replace("{bg}", "black").replace("{bars}", "[]")
                                   .replace("640x360+100+100", cover))
        try:
            measure.tk_rect(proc)
            covered = [tc.read() for _ in range(20)]
        finally:
            job.close()
        time.sleep(0.5)
        again = m2.owned_read(tc)
        return [measure.control("owner_check_passes_the_players_window", own is not None and again is not None,
                                f"reads with reelport's window on top: {own} before, {again} after the cover"),
                measure.control("owner_check_sets_aside_a_covering_window", all(r is None for r in covered),
                                f"{sum(r is None for r in covered)} of {len(covered)} reads set aside under a Tk "
                                f"window ({tc.owner.last_foreign})")]
    except players.PlayerError as e:
        return [measure.control("owner_check_sets_aside_a_covering_window", None, f"player failed: {e}")]
    finally:
        if tc:
            tc.close()
        p.close()
        measure.pause_between()


def late_of(steady: dict) -> int | None:
    fr = steady.get("frames") if isinstance(steady, dict) else None
    if not isinstance(fr, dict):
        return None
    try:
        return fr["end"]["raw"]["late"] - fr["start"]["raw"]["late"]
    except (KeyError, TypeError):
        return None


def table(results: dict) -> list[dict]:
    rows = m2.table(results)
    for row in rows:
        e = results["files"][row["file"]].get(row["player"], {})
        row["late"] = late_of(e.get("steady", {})) if row["player"].startswith("reelport") else None
        if row["player"] == "reelport-intel":
            # VLC 3.0.24 has no adapter option (its D3D11 plugins take the default adapter): no comparison
            row.pop("vs_vlc", None)
            row["adapter"] = "Intel UHD 770; VLC cannot be pointed at it without changing Windows settings"
    for s in results.get("skipped", []):
        rows.append({"file": s["file"], "player": s["player"], "not_played": s["why"]})
    return rows


def run(results: dict, args, psutil) -> None:
    skip = set(filter(None, args.skip.split(",")))
    if not ReelportPlayer.exe.is_file():
        raise SystemExit(f"{ReelportPlayer.exe.relative_to(ROOT)} not built (reelport: spike/build.py)")
    files = m2.manifest()
    names = args.players.split(",")
    results.setdefault("players", {}).update(
        {n: {"version": players.vlc_version() if n == "vlc" else players.ADAPTERS[n].version,
             "doc": players.ADAPTERS[n].__doc__} for n in names})
    results.update({
        "vlc_args": players.vlc_args(0)[:-2] + ["--rc-host=127.0.0.1:<free port>", "--rc-quiet"],
        "settings": {"runs": args.runs, "seconds": args.seconds, "seek_targets": measure.SEEK_TARGETS,
                     "seek": f"first picture: the screen shows a second in target - {measure.GOP + 1} .. target + 1 "
                             "(a keyframe counts); exact: the screen shows the target second",
                     "picture_rule": f"mean > {measure.BRIGHT} and std dev > {measure.SPREAD} (B, G, R samples)",
                     "order": "first frame: players take turns run by run, the order flipping each run, one untimed "
                              "launch each first; seek and steady sessions alternate per file (order flips per file)",
                     "backdrop": "a black window covers the screen behind the players for the whole run",
                     "verdict": "lower is better; a tie is within 5 % or 10 ms (first frame, seek), 0.5 points (CPU), "
                                "5 MB (memory), 0 frames (dropped)",
                     "late": "reelport counts late frames (shown more than one frame after their time) apart from "
                             "dropped ones; VLC's rc interface reports frames lost only"},
        "not_included": "sound decoding: reelport does not decode sound yet (it plays silence on the sound device to "
                        "run its clock); VLC decodes the AAC or Opus track (played at volume 0), so its CPU and memory "
                        "figures include sound decoding and reelport's do not.",
        "sizes_bytes": {"reelport.dll": m2.DLL.stat().st_size},
        "cold_start": {"status": "not tested", "why": "needs the files and players out of the OS cache (reboot or "
                       "standby-list purge with administrator rights); all launches are warm"}})
    results.setdefault("controls", [])
    results.setdefault("files", {})
    results.setdefault("skipped", [])
    backdrop = measure.helper(m1.BACKDROP)
    time.sleep(1.0)
    try:
        if "controls" not in skip:
            print("controls", flush=True)
            results["controls"] = run_controls(psutil)
            measure.save(results, args.out)
        only = [n for n in videos() if not args.only or any(o in n for o in args.only.split(","))]
        for index, name in enumerate(only):
            video = files[name]["video"]
            fps = m2.fps_of(video)
            path = CORPUS / name
            entry = results["files"].setdefault(name, {})
            results["skipped"] = [s for s in results["skipped"] if s["file"] != name]
            t0 = time.perf_counter()
            who = list(names)
            for rp in [n for n in names if n.startswith("reelport")]:
                probe = m2.first_once(players.ADAPTERS[rp], path)
                if not probe.get("ok"):
                    why = probe.get("error") or probe.get("kind")
                    results["skipped"].append({"player": rp, "file": name, "why": why})
                    entry.pop(rp, None)
                    who.remove(rp)
                    print(f"{name}: {rp} does not play it: {why}", flush=True)
            order = who if index % 2 == 0 else who[::-1]
            for n in who:
                entry.setdefault(n, {})
            print(f"{name} ({', '.join(order)})", flush=True)
            if "first" not in skip:
                got = m2.launches(order, path, args.runs)
                for n in who:
                    entry[n]["first_frame"] = got[n]
                    print(f"  {n}: first frame median {got[n]['median_ms']} p90 {got[n]['p90_ms']} ms "
                          f"({got[n]['n']} ok, {got[n]['failed']} failed)", flush=True)
                measure.save(results, args.out)
            if "seek" not in skip:
                for n in order:
                    s = m2.seek_session(players.ADAPTERS[n], path, video)
                    entry[n]["seek"] = s
                    print(f"  {n}: seek first picture median {s.get('median_ms')} ms, exact second median "
                          f"{s.get('exact_second', {}).get('median_ms')} ms ({s.get('n')} ok, {s.get('exact')} landed "
                          f"exact, {s.get('exact_reached')} reached) {s.get('error', '')}", flush=True)
                measure.save(results, args.out)
            if "steady" not in skip:
                for n in order:
                    s = measure.steady(players.ADAPTERS[n], path, args.seconds, psutil, fps)
                    entry[n]["steady"] = s
                    fr = s.get("frames")
                    print(f"  {n}: cpu {s.get('cpu_pct_of_one_core')}% of a core, private {s.get('private_mb')} MB, "
                          f"shown {fr.get('displayed') if isinstance(fr, dict) else fr}, dropped "
                          f"{fr.get('dropped_or_late') if isinstance(fr, dict) else fr}, late {late_of(s)} "
                          f"{s.get('error', '')}", flush=True)
                measure.save(results, args.out)
            if "clock" not in skip and "reelport" in who and not name.startswith("h264"):
                c = m2.clock_check(path, video, 20, misread_codes(path, video, 23.0))
                entry["reelport"]["clock"] = c
                print(f"  reelport clock: median {c.get('median_diff_ms')} ms, worst {c.get('max_abs_diff_ms')} ms "
                      f"{c.get('error', '')}", flush=True)
            entry["wall_s"] = round(time.perf_counter() - t0, 1)
            measure.save(results, args.out)
    finally:
        backdrop[1].close()


def statuses_of(results: dict) -> list[str]:
    out = [c["status"] for c in results.get("controls", [])]
    out += [c["status"] for c in results.get("frames", {}).get("controls", [])]
    for entry in results.get("files", {}).values():
        for e in entry.values():
            if isinstance(e, dict):
                for part in ("seek", "clock"):
                    if isinstance(e.get(part), dict):
                        out += [c["status"] for c in e[part].get("controls", [])]
                fr = (e.get("steady") or {}).get("frames")
                if isinstance(fr, dict) and "control_count_matches_clock" in fr:
                    out.append(fr["control_count_matches_clock"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["clips", "frames", "run"])
    ap.add_argument("--runs", type=int, default=9)
    ap.add_argument("--seconds", type=int, default=55,
                    help="steady window; the corpus files are 60 s long and the window starts 3 s in, so 55 at most")
    ap.add_argument("--skip", default="")
    ap.add_argument("--players", default=",".join(PLAYERS),
                    help="players to measure (players.ADAPTERS names); reelport-intel decodes and draws on the Intel "
                         "adapter, where VLC 3.0.24 cannot be pointed without changing Windows settings")
    ap.add_argument("--only", default="", help="comma list of parts of file names (hevc, 1080p30, av1-2160p60)")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    if args.what == "clips":
        clips()
        return
    cap_memory(MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    results = json.loads(args.out.read_text("utf-8")) if args.out.is_file() else {}
    results.update({"scorecard": "M6 stage 3: Matroska and the other codecs on the graphics card (VP9 added)",
                    "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "machine": measure.machine()})
    wall0 = time.perf_counter()
    if args.what == "frames":
        print("frames against FFmpeg", flush=True)
        frames(results, args.only)
    else:
        import psutil
        run(results, args, psutil)
        results["table"] = table(results)
    statuses = statuses_of(results)
    results["controls_summary"] = {s: statuses.count(s) for s in ("pass", "FAIL", "not tested")}
    results["wall_s_last"] = round(time.perf_counter() - wall0, 1)
    if args.what == "run":
        results["wall_s"] = results["wall_s_last"]
    measure.save(results, args.out)
    print(f"controls: {results['controls_summary']}")
    for row in results.get("table", []):
        print(f"  {row}")
    print(f"wrote {args.out.name} in {results['wall_s_last'] / 60:.1f} min")


if __name__ == "__main__":
    main()
