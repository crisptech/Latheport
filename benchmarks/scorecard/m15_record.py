"""M15 stage 15g: recording, measured (m15.py --stage 15g runs this).

Known frames: reelport's test pattern (numbered frames, 80 bits with a CRC-16, frame n at n / fps seconds) and test
tone (a click at every whole second), recorded by reelport (m15_record_run.py, a process of its own) through the same
path a camera's frames take. Windows' camera service can't load the test camera yet (work/m15/progress-15f.md), so VLC
can't see these frames as a camera: its line is a stand-in, labelled so: the same frames and tone written first into
a lossless file (FFV1 and PCM in Matroska, frame for frame what rp_pattern_frame draws), which VLC 3.0.24 transcodes
(`#transcode{vcodec=h264,venc=x264,vb=...,acodec=mp4a,ab=192}:std{mux=mp4}`, x264 on 4 threads to keep this PC's load moderate, its own defaults otherwise) at the
same bit rate reelport is given. VLC's CPU then includes decoding the lossless file.

Each recording is read back the same way, whoever made it:
  frames     every picture decoded by FFmpeg, its 80 bits read at the cells' centres: frames read, unreadable, missing
             (a number skipped between the first and the last), repeated (a number seen twice), out of order.
  quality    PSNR and SSIM (every frame) and VMAF (every 4th frame, libvmaf's default model) against the frames sent:
             for each picture, rp_pattern_frame draws the frame of the number and time it carries, piped to FFmpeg.
  sync       each click's time in the sound against the time of the frame sent at the same second (numbers that are
             multiples of the rate): the offset, sound minus picture (positive: the sound is late).
  size       the file's size and the bit rates FFmpeg reads.
  cost       CPU (% of one core, cycles) and private memory of the recording process while it records.
Medians of --runs, the two taking turns.

Controls: the frame reader on a pattern frame with one cell flipped (refused) and on a clean one (read); the analysis
on a file made from the pattern with every 10th frame dropped (FFmpeg's select filter) and one frame doubled (its
loop filter): it must report the missing and repeated frames; the sync reader on a file whose sound is shifted 100 ms (must say 100 ms)."""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import measure
import players

ROOT = players.ROOT
RUNNER = Path(__file__).resolve().parent / "m15_record_run.py"
REELPORT_PY = ROOT.parent / "reelport" / "python"
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"
COLS, ROWS, BITS = 16, 9, 80
SW, SH = 160, 90  # pictures are read scaled to this (each cell 10 x 10, its centre averaged by the area scaler)
RATE = 48000


def crc16(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def read_bits(gray: bytes, w: int = SW, h: int = SH) -> tuple[int, int] | None:
    bits = []
    for i in range(BITS):
        c, r = i % COLS, i // COLS
        v = gray[int((r + 0.5) / ROWS * h) * w + int((c + 0.5) / COLS * w)]
        if v > 180:
            bits.append(1)
        elif v < 75:
            bits.append(0)
        else:
            return None
    b = bytes(sum(bits[k * 8 + j] << (7 - j) for j in range(8)) for k in range(10))
    if crc16(b[:8]) != int.from_bytes(b[8:], "little"):
        return None
    return int.from_bytes(b[:4], "little"), int.from_bytes(b[4:8], "little")


def probe(path: Path) -> dict:
    entries = ("stream=codec_type,codec_name,start_time,duration,bit_rate,width,height,sample_rate,channels"
               ":format=duration,size,bit_rate")
    out = subprocess.run([FFPROBE, "-v", "error", "-show_entries", entries, "-of", "json", str(path)],
                         capture_output=True, text=True, check=False)
    return json.loads(out.stdout or "{}")


def frame_times(path: Path) -> list[float]:
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "frame=best_effort_timestamp_time", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=False).stdout
    fields = (line.split(",")[0].strip() for line in out.splitlines())  # a frame with side data adds a field
    return [float(x) for x in fields if x and x != "N/A"]


def read_frames(path: Path) -> list[tuple[int, int] | None]:
    # every frame the file holds, once: passthrough, or the raw muxer's constant rate fills a gap with a copy
    p = subprocess.Popen([FFMPEG, "-v", "error", "-threads", "4", "-i", str(path), "-map", "0:v:0", "-vf",
                          f"scale={SW}:{SH}:flags=area,format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE)
    got = []
    assert p.stdout is not None
    while True:
        buf = p.stdout.read(SW * SH)
        if len(buf) < SW * SH:
            break
        got.append(read_bits(buf))
    p.wait()
    return got


def frame_check(numbers: list[tuple[int, int] | None]) -> dict:
    ns = [n[0] for n in numbers if n is not None]
    if not ns:
        return {"frames": len(numbers), "read": 0}
    seen: dict[int, int] = {}
    for n in ns:
        seen[n] = seen.get(n, 0) + 1
    repeated = sum(c - 1 for c in seen.values())
    span = max(ns) - min(ns) + 1
    out_of_order = sum(1 for a, b in itertools.pairwise(ns) if b < a)
    return {"frames": len(numbers), "read": len(ns), "unreadable": len(numbers) - len(ns), "first": min(ns),
            "last": max(ns), "missing": span - len(seen), "repeated": repeated, "out_of_order": out_of_order}


def quality(path: Path, numbers: list[tuple[int, int] | None], w: int, h: int, fps: float, rp) -> dict:
    """PSNR, SSIM (every frame) and VMAF (every 4th) of the file against the frames its pictures say were sent."""
    refs, last = [], None
    for n in numbers:
        if n is None and last is not None:  # unreadable: the next frame after the last one read stands in
            n = (last[0] + 1, (last[1] + round(1e6 / fps)) & 0xFFFFFFFF)
        refs.append(n or (0, 0))
        last = n or last
    # both on a 1/fps time base, frame k at k exactly: N/(fps*TB) in a file's 1/1000 base rounds 33.3 ms down to 33,
    # and the filters then paired 2 frames in 3 with their neighbours (PSNR 16 dB for the lossless source itself)
    graph = (f"[0:v]settb=1/{round(fps)},setpts=N,format=yuv420p,split=3[d0][d1][d2];"
             f"[1:v]settb=1/{round(fps)},setpts=N,format=yuv420p,split=3[r0][r1][r2];"
             "[d0][r0]psnr;[d1][r1]ssim;[d2][r2]libvmaf=n_threads=4:n_subsample=4")
    p = subprocess.Popen([FFMPEG, "-hide_banner", "-nostats", "-threads", "4", "-i", str(path), "-f", "rawvideo",
                          "-pix_fmt", "nv12", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0", "-filter_complex",
                          graph, "-f", "null", "-"], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p.stdin is not None and p.stderr is not None
    err_chunks: list[bytes] = []
    import threading
    t = threading.Thread(target=lambda: err_chunks.append(p.stderr.read()), daemon=True)
    t.start()
    try:
        for n, us in refs:
            p.stdin.write(rp.pattern_frame(w, h, n, us))
        p.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    p.wait()
    t.join(30)
    err = b"".join(err_chunks).decode("utf-8", "replace")
    def grab(pattern: str) -> float | None:
        m = re.search(pattern, err)
        return float(m.group(1)) if m else None
    return {"psnr_y": grab(r"PSNR y:([\d.inf]+)"), "psnr_avg": grab(r"PSNR .*average:([\d.inf]+)"),
            "ssim_all": grab(r"SSIM .*All:([\d.]+)"), "vmaf": grab(r"VMAF score: ([\d.]+)"),
            "vmaf_every": 4, "ffmpeg_exit": p.returncode}


def clicks(path: Path) -> tuple[list[float], float]:
    """The times of the clicks in the file's sound (from the sound stream's start) and that start."""
    info = probe(path)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if a is None:
        return [], 0.0
    start = float(a.get("start_time") or 0.0)
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(RATE),
                          "-f", "f32le", "-"], capture_output=True, check=False).stdout
    import array
    x = array.array("f")
    x.frombytes(raw[: len(raw) // 4 * 4])
    out, quiet = [], RATE
    for i, v in enumerate(x):
        if abs(v) > 0.45:
            if quiet >= 2400:  # 50 ms of tone before it: a new click
                out.append(start + i / RATE)
            quiet = 0
        else:
            quiet += 1
    return out, start


def sync(path: Path, numbers: list[tuple[int, int] | None], fps: float) -> dict:
    times = frame_times(path)
    marks = [t for t, n in zip(times, numbers) if n is not None and round(fps) and n[0] % round(fps) == 0]
    cl, _ = clicks(path)
    if not marks or not cl:
        return {"pairs": 0, "clicks": len(cl), "marks": len(marks)}
    offs = []
    for m in marks:
        c = min(cl, key=lambda x: abs(x - m))
        if abs(c - m) < 0.4:
            offs.append((c - m) * 1000)
    if not offs:
        return {"pairs": 0, "clicks": len(cl), "marks": len(marks)}
    return {"pairs": len(offs), "offset_ms_median": round(statistics.median(offs), 2),
            "offset_ms_min": round(min(offs), 2), "offset_ms_max": round(max(offs), 2),
            "drift_ms": round(offs[-1] - offs[0], 2)}


def analyse(path: Path, w: int, h: int, fps: float, rp, with_quality: bool = True) -> dict:
    info = probe(path)
    numbers = read_frames(path)
    out = {"bytes": path.stat().st_size, "streams": [{k: s.get(k) for k in ("codec_type", "codec_name", "bit_rate",
                                                                               "duration", "start_time")}
                                                        for s in info.get("streams", [])],
           "duration": float(info.get("format", {}).get("duration") or 0), **frame_check(numbers)}
    out["sync"] = sync(path, numbers, fps)
    if with_quality:
        out["quality"] = quality(path, numbers, w, h, fps, rp)
    return out


# ---- making the lossless stand-in for VLC ---------------------------------------------------------------------------
def tone(i: int) -> float:
    import math
    k = i % RATE
    if k < 240:
        return 0.8 if (k // 24) % 2 == 0 else -0.8
    return 0.1 * math.sin(2 * math.pi * 440.0 * k / RATE)


def make_lossless(path: Path, w: int, h: int, fps: int, seconds: float, rp) -> None:
    """The test pattern's frames and the test tone as they'd be sent from 1000 s on, into FFV1 and PCM."""
    import array
    n0 = fps * 1000
    count = int(seconds * fps)
    wav = path.with_suffix(".f32")
    a = array.array("f", (tone(RATE * 1000 + j) for j in range(int(seconds * RATE))))
    stereo = array.array("f")
    for v in a:
        stereo.append(v)
        stereo.append(v)
    wav.write_bytes(stereo.tobytes())
    p = subprocess.Popen([FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "nv12", "-s", f"{w}x{h}", "-r",
                          str(fps), "-i", "pipe:0", "-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", str(wav),
                          "-c:v", "ffv1", "-threads", "4", "-c:a", "pcm_s16le", str(path)], stdin=subprocess.PIPE)
    assert p.stdin is not None
    for k in range(count):
        n = n0 + k
        p.stdin.write(rp.pattern_frame(w, h, n, round(n / fps * 1e6) & 0xFFFFFFFF))
    p.stdin.close()
    p.wait()
    wav.unlink()


# ---- the runs -----------------------------------------------------------------------------------------------------
def private_mb_now(pids_of, psutil) -> float:
    """The private memory (USS) of the processes now, in MB: polled to keep a peak (VLC may exit between polls)."""
    total = 0
    for pid in pids_of():
        try:
            total += psutil.Process(pid).memory_full_info().uss
        except (psutil.Error, OSError):
            continue
    return total / 2 ** 20


def run_reelport(out: Path, w: int, h: int, fps: float, seconds: float, bitrate: int, psutil,
                 camera: str = "pattern", mic: str = "tone") -> dict:
    exe, env = players.python()
    env["PYTHONPATH"] = os.pathsep.join([str(REELPORT_PY), env.get("PYTHONPATH", "")])
    proc, job = players.start([exe, str(RUNNER), "--camera", camera, "--size", f"{w}x{h}", "--fps", str(fps), "--mic",
                               mic, "--seconds", str(seconds), "--bitrate", str(bitrate), "--out", str(out)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                              env=env, cwd=str(ROOT))
    try:
        assert proc.stdout is not None
        hello = json.loads(proc.stdout.readline() or "{}")
        if not hello.get("opened"):
            return {"error": hello.get("error", "the runner gave nothing")}
        json.loads(proc.stdout.readline() or "{}")  # recording
        win = measure.Window(job.pids, psutil)
        peak = 0.0
        end = time.perf_counter() + seconds - 0.5
        while time.perf_counter() < end:
            time.sleep(1.0)
            win.poll()
            peak = max(peak, private_mb_now(job.pids, psutil))
        peak = max(peak, private_mb_now(job.pids, psutil))
        cost = win.result()

        cost["peak_private_mb"] = round(peak, 1)
        cost["core_seconds"] = round(cost["cpu_pct_of_one_core"] * cost["seconds"] / 100, 2)
        lines = [json.loads(x) for x in proc.stdout.read().splitlines() if x.strip()]
        res = next((x for x in lines if "result" in x), {})
        r = dict(res.get("result", {}))
        r.pop("path", None)  # a scratch path: kept out of the results
        return {"cost": cost, "recorder": r, "camera": res.get("camera")}
    finally:
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            pass
        job.close()


def vlc_transcode(src: Path, out: Path, bitrate: int, psutil, seconds: float) -> dict:
    args = [a for a in players.vlc_args(0) if not a.startswith(("--extraintf", "--rc-"))]
    # x264 on 4 threads, as the FFmpeg checks use (this PC shuts down under full load); a global --sout-x264-threads
    # makes VLC 3.0.24 exit at once with no file
    sout = (f"#transcode{{vcodec=h264,venc=x264{{threads=4}},vb={bitrate // 1000},acodec=mp4a,ab=192,channels=2,samplerate=48000}}"
            f":std{{access=file,mux=mp4,dst='{out}'}}")
    cmd = [str(players.VLC_EXE), *args, "-I", "dummy", "--dummy-quiet", str(src), "--sout", sout, "--play-and-exit",
           "vlc://quit"]
    t0 = time.perf_counter()
    proc, job = players.start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              cwd=str(players.WORK))
    try:
        win = measure.Window(job.pids, psutil)
        peak = 0.0
        while proc.poll() is None and time.perf_counter() - t0 < seconds * 4 + 30:
            time.sleep(0.25)  # VLC may be done in seconds: polled often enough to see its memory
            win.poll()
            peak = max(peak, private_mb_now(job.pids, psutil))
        peak = max(peak, private_mb_now(job.pids, psutil))
        cost = win.result()

        cost["peak_private_mb"] = round(peak, 1)
        cost["core_seconds"] = round(cost["cpu_pct_of_one_core"] * cost["seconds"] / 100, 2)
        wall = time.perf_counter() - t0
        return {"cost": cost, "wall_s": round(wall, 2), "exit": proc.poll()}
    finally:
        job.close()


def med(runs: list[dict], *keys) -> float | None:
    vals = []
    for r in runs:
        v = r
        for k in keys:
            v = v.get(k) if isinstance(v, dict) else None
        if isinstance(v, (int, float)):
            vals.append(v)
    return round(statistics.median(vals), 3) if vals else None


def controls(rp, work: Path) -> list[dict]:
    out = []
    # the frame reader: a clean pattern frame reads, one flipped cell is refused
    f = bytearray(rp.pattern_frame(160, 90, 4242, 99))
    out.append(measure.control("frame reader reads a clean frame", read_bits(bytes(f[:SW * SH])) == (4242, 99), None))
    x, y = int(2.5 / COLS * SW), int(0.5 / ROWS * SH)
    f[y * SW + x] = 235 if f[y * SW + x] < 128 else 16
    out.append(measure.control("frame reader refuses a flipped cell", read_bits(bytes(f[:SW * SH])) is None, None))
    # the analysis on a file with frames dropped and one doubled, one with the sound 100 ms late, and one coarse
    src = work / "control-src.mkv"
    make_lossless(src, 640, 360, 30, 4.0, rp)
    bad = work / "control-bad.mkv"
    graph = ("[0:v]select='not(eq(mod(n\\,10)\\,5))',setpts=N/(30*TB)[a];[a]loop=loop=1:size=1:start=20,"
             "setpts=N/(30*TB)[v]")
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(src), "-filter_complex", graph, "-map", "[v]", "-map", "0:a",
                    "-c:v", "ffv1", "-c:a", "pcm_s16le", str(bad)], check=False)
    late = work / "control-late.mkv"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(src), "-af", "adelay=100|100", "-c:v", "copy", "-c:a",
                    "pcm_s16le", str(late)], check=False)
    coarse = work / "control-coarse.mkv"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(src), "-vf", "boxblur=4", "-c:v", "ffv1", "-an", str(coarse)],
                   check=False)
    good = analyse(src, 640, 360, 30.0, rp)
    worse = analyse(bad, 640, 360, 30.0, rp, with_quality=False)
    shifted = analyse(late, 640, 360, 30.0, rp, with_quality=False)
    blurred = quality(coarse, read_frames(src), 640, 360, 30.0, rp)
    q = good["quality"]
    out.append(measure.control("quality: the lossless file against its own frames is exact",
                               q.get("psnr_y") == float("inf") and (q.get("vmaf") or 0) > 99, q))
    out.append(measure.control("quality: a blurred copy scores lower",
                               (blurred.get("psnr_y") or 99) < 30 and (blurred.get("vmaf") or 100) < 90, blurred))
    out.append(measure.control("analysis: the clean file has every frame once",
                               good.get("missing") == 0 and good.get("repeated") == 0, {k: good.get(k) for k in ("read", "missing", "repeated")}))
    out.append(measure.control("analysis: dropped frames are counted missing", (worse.get("missing") or 0) >= 10,
                               {k: worse.get(k) for k in ("read", "missing", "repeated")}))
    out.append(measure.control("analysis: a doubled frame is counted repeated", (worse.get("repeated") or 0) >= 1,
                               {k: worse.get(k) for k in ("read", "missing", "repeated")}))
    out.append(measure.control("analysis: the clean file is in sync",
                               abs(good["sync"].get("offset_ms_median", 99)) < 1.0, good["sync"]))
    out.append(measure.control("sync reader sees 100 ms of shift",
                               abs(shifted["sync"].get("offset_ms_median", 0) - 100) < 2, shifted["sync"]))
    return out


def run(a, psutil, rp) -> dict:
    work = Path(os.environ["TEMP"]) / "m15" / "score"
    work.mkdir(parents=True, exist_ok=True)
    results: dict = {"controls": [] if a.no_controls else controls(rp, work), "sets": {}}
    for spec in a.sets.split(","):
        size, fps_s = spec.split("@")
        w, h = (int(v) for v in size.split("x"))
        fps = int(fps_s)
        bitrate = int(w * h * fps * 0.12)
        src = work / f"lossless-{w}x{h}-{fps}.mkv"
        make_lossless(src, w, h, fps, a.seconds, rp)
        runs: dict[str, list[dict]] = {"reelport": [], "vlc_stand_in": []}
        for i in range(a.runs):
            order = ["reelport", "vlc_stand_in"] if i % 2 == 0 else ["vlc_stand_in", "reelport"]
            for name in order:
                out = work / f"{name}-{w}x{h}-{fps}-{i}.mp4"
                if out.exists():
                    out.unlink()
                if name == "reelport":
                    r = run_reelport(out, w, h, fps, a.seconds, bitrate, psutil)
                else:
                    r = vlc_transcode(src, out, bitrate, psutil, a.seconds)
                if out.exists():
                    r["file"] = f = analyse(out, w, h, fps, rp)
                    # frames sent that the file doesn't hold: the recorder's own count of frames it took, or every
                    # frame of the lossless file
                    sent = r.get("recorder", {}).get("frames") if name == "reelport" else int(a.seconds * fps)
                    if sent is not None and "read" in f:
                        f["sent"], f["lost"] = sent, sent - (f["read"] - f.get("repeated", 0))
                    out.unlink()
                else:
                    r["error"] = "no file written"  # counted, never left out quietly
                runs[name].append(r)
                print(spec, name, i, json.dumps({k: v for k, v in r.items() if k != "camera"})[:600], flush=True)
                time.sleep(2.0)
        src.unlink()
        summary = {}
        for name, rs in runs.items():
            summary[name] = {k: med(rs, *path) for k, path in {
                "cpu_pct_of_one_core": ("cost", "cpu_pct_of_one_core"), "private_mb": ("cost", "private_mb"), "peak_private_mb": ("cost", "peak_private_mb"),
                "cpu_core_seconds": ("cost", "core_seconds"),
                "wall_s": ("wall_s",), "bytes": ("file", "bytes"), "frames_read": ("file", "read"),
                "missing": ("file", "missing"), "repeated": ("file", "repeated"),
                "unreadable": ("file", "unreadable"), "psnr_y": ("file", "quality", "psnr_y"),
                "ssim_all": ("file", "quality", "ssim_all"), "vmaf": ("file", "quality", "vmaf"),
                "sync_ms": ("file", "sync", "offset_ms_median"), "sync_max_ms": ("file", "sync", "offset_ms_max"),
                "sync_min_ms": ("file", "sync", "offset_ms_min"), "frames_sent": ("recorder", "frames"),
                "dropped": ("recorder", "dropped"), "lost": ("file", "lost")}.items()}
        results["sets"][spec] = {"bitrate_asked": bitrate, "runs": runs, "median": summary,
                                 "encoder": next((r.get("recorder", {}).get("encoder") for r in runs["reelport"]), None)}
    shutil.rmtree(work, ignore_errors=True)
    results["scratch_deleted"] = not work.exists()
    return results


def webcam(seconds: float, psutil, rp) -> dict:
    """The real webcam, 10 s to a scratch folder: frame count and duration only, then the file deleted. Numbers
    only: no picture is looked at and no name kept."""
    work = Path(tempfile.mkdtemp(prefix="m15-webcam-"))
    out = work / "webcam.mp4"
    try:
        r = run_reelport(out, 0, 0, 0, seconds, 0, psutil, camera="first", mic="default")
        info = probe(out) if out.exists() else {}
        v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
        frames = len(frame_times(out)) if out.exists() else 0
        times = frame_times(out) if out.exists() else []
        repeats = sum(1 for a, b in itertools.pairwise(times) if b <= a)
        r["file"] = {"exists": out.exists(), "bytes": out.stat().st_size if out.exists() else 0, "frames": frames,
                     "duration": float(info.get("format", {}).get("duration") or 0), "video_codec": v.get("codec_name"),
                     "streams": [s.get("codec_type") for s in info.get("streams", [])],
                     "timestamps_not_increasing": repeats}
        if out.exists():
            out.unlink()
        r["deleted"] = not out.exists()
        return r
    finally:
        shutil.rmtree(work, ignore_errors=True)
