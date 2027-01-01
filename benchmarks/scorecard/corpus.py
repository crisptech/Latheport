"""The playback scorecard's test files: a testsrc2 picture with a time code that can be read off
the screen, a 440 Hz sine, 60 s, a keyframe every 2 s.

    python benchmarks/scorecard/corpus.py [--out work/corpus] [--threads 12]

Writes 12 video files (H.264, HEVC, AV1, VP9 at 1080p30, 1080p60 and 2160p60) and 4 sound-only
files (MP3, FLAC, AAC, Opus) into --out, skipping files that exist, then <out>/manifest.json
(codec, size, frame count, keyframes, SHA-256 of each). Each resolution is generated once and
fed to its four encoders in one FFmpeg run. FFmpeg runs at below-normal priority on --threads
logical CPUs (12 of 16 keeps the machine under 80%).

Time code: two rows of black/white boxes at the bottom left. The lower row is the whole second
(7 bits, 0..127), the upper row the frame within that second (6 bits, 0..63); bit k is box k
from the left, white means 1. A text line at the top left repeats it for people."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LENGTH = 60
GOP_SECONDS = 2
SECOND_BITS = 7
FRAME_BITS = 6
FONT = "C\\:/Windows/Fonts/consola.ttf"
FORMATS = {"1080p30": (1920, 1080, 30), "1080p60": (1920, 1080, 60), "2160p60": (3840, 2160, 60)}
VIDEO = {  # codec: (extension, video args, audio args); threads are set per run
    "h264": (".mp4", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-sc_threshold", "0"],
             ["-c:a", "aac", "-b:a", "128k"]),
    "hevc": (".mkv", ["-c:v", "libx265", "-preset", "ultrafast", "-crf", "26"], ["-c:a", "aac", "-b:a", "128k"]),
    "av1": (".mp4", ["-c:v", "libsvtav1", "-preset", "12", "-crf", "40"], ["-c:a", "aac", "-b:a", "128k"]),
    "vp9": (".webm", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1",
                      "-b:v", "0", "-crf", "36"], ["-c:a", "libopus", "-b:a", "128k"]),
}
AUDIO = {
    "mp3": (".mp3", ["-c:a", "libmp3lame", "-b:a", "192k"]),
    "flac": (".flac", ["-c:a", "flac"]),
    "aac": (".m4a", ["-c:a", "aac", "-b:a", "192k"]),
    "opus": (".opus", ["-c:a", "libopus", "-b:a", "128k"]),
}


def code_boxes(w: int, h: int) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, int]]]:
    """(x, y, size) of each second box and each frame box, in video pixels."""
    size = h // 12
    step = size * 5 // 4
    seconds = [(size // 2 + k * step, h - size * 2, size) for k in range(SECOND_BITS)]
    frames = [(size // 2 + k * step, h - size * 2 - step * 3 // 2, size) for k in range(FRAME_BITS)]
    return seconds, frames


def code_filter(w: int, h: int, fps: int) -> str:
    seconds, frames = code_boxes(w, h)
    parts = []
    for k, (x, y, s) in enumerate(seconds):
        parts.append(f"drawbox=x={x}:y={y}:w={s}:h={s}:color=black:t=fill")
        parts.append(f"drawbox=x={x}:y={y}:w={s}:h={s}:color=white:t=fill:enable='eq(mod(floor(t/{2 ** k}),2),1)'")
    for k, (x, y, s) in enumerate(frames):
        parts.append(f"drawbox=x={x}:y={y}:w={s}:h={s}:color=black:t=fill")
        parts.append(f"drawbox=x={x}:y={y}:w={s}:h={s}:color=white:t=fill"
                     f":enable='eq(mod(floor(mod(n,{fps})/{2 ** k}),2),1)'")
    parts.append(f"drawtext=fontfile='{FONT}':text='%{{pts\\:hms}}  frame %{{n}}':x={h // 30}:y={h // 30}"
                 f":fontsize={h // 20}:fontcolor=white:box=1:boxcolor=black")
    return ",".join(parts)


def video_name(codec: str, fmt: str) -> str:
    return f"{codec}-{fmt}{VIDEO[codec][0]}"


def audio_name(codec: str) -> str:
    return f"sound-{codec}{AUDIO[codec][0]}"


def thread_args(codec: str, n: int) -> list[str]:
    if codec == "hevc":
        return ["-x265-params", f"pools={n}:frame-threads=2:log-level=error:keyint={{g}}:min-keyint={{g}}:scenecut=0"]
    if codec == "av1":
        return ["-svtav1-params", f"lp={n}"]
    if codec == "vp9":
        return ["-threads", str(n), "-tile-columns", "2"]
    return ["-threads", str(n)]


def run_ffmpeg(cmd: list[str], cpus: int) -> None:
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, creationflags=0x00004000)  # BELOW_NORMAL_PRIORITY_CLASS
    try:
        import psutil
        psutil.Process(proc.pid).cpu_affinity(list(range(min(cpus, os.cpu_count() or 1))))
    except ImportError:
        pass
    if proc.wait() != 0:
        raise SystemExit(f"FFmpeg failed ({proc.returncode}): {' '.join(cmd[:8])} ...")


def make_videos(out: Path, cpus: int) -> None:
    for fmt, (w, h, fps) in FORMATS.items():
        todo = [c for c in VIDEO if not (out / video_name(c, fmt)).exists()]
        if not todo:
            continue
        per = max(1, cpus // len(todo))
        g = fps * GOP_SECONDS
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-stats", "-y",
               "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}:duration={LENGTH}",
               "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={LENGTH}",
               "-filter_complex", f"[0:v]{code_filter(w, h, fps)},format=yuv420p,split={len(todo)}"
               + "".join(f"[v{i}]" for i in range(len(todo)))]
        for i, codec in enumerate(todo):
            ext, vargs, aargs = VIDEO[codec]
            targs = [a.replace("{g}", str(g)) for a in thread_args(codec, per)]
            part = out / (video_name(codec, fmt) + ".part" + ext)
            cmd += ["-map", f"[v{i}]", "-map", "1:a", *vargs, *targs, "-g", str(g), "-keyint_min", str(g),
                    *aargs, "-shortest", str(part)]
        t0 = time.perf_counter()
        print(f"encoding {fmt}: {', '.join(todo)}", flush=True)
        run_ffmpeg(cmd, cpus)
        for codec in todo:
            name = video_name(codec, fmt)
            os.replace(out / (name + ".part" + VIDEO[codec][0]), out / name)
        print(f"  {fmt} done in {time.perf_counter() - t0:.0f} s", flush=True)


def make_audio(out: Path, cpus: int) -> None:
    for codec, (ext, args) in AUDIO.items():
        path = out / audio_name(codec)
        if path.exists():
            continue
        part = out / (path.name + ".part" + ext)
        run_ffmpeg(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:sample_rate=48000:duration={LENGTH}", *args, str(part)], cpus)
        os.replace(part, path)
        print(f"  made {path.name}", flush=True)


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                          ("format=duration,format_name:stream=index,codec_type,codec_name,width,height,"
                           "avg_frame_rate,nb_read_packets,sample_rate,channels"), "-of", "json", str(path)],
                         capture_output=True, text=True, check=True)
    info = json.loads(out.stdout)
    row: dict = {"container": info["format"]["format_name"], "duration_s": round(float(info["format"]["duration"]), 3)}
    for s in info["streams"]:
        if s["codec_type"] == "video":
            row["video"] = {"codec": s["codec_name"], "width": s["width"], "height": s["height"],
                            "fps": s["avg_frame_rate"], "frames": int(s["nb_read_packets"])}
            keys = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "packet=flags", "-of", "csv=p=0", str(path)], capture_output=True, text=True,
                                  check=True).stdout.split()
            row["video"]["keyframes"] = sum("K" in k for k in keys)
        elif s["codec_type"] == "audio":
            row["audio"] = {"codec": s["codec_name"], "sample_rate": int(s["sample_rate"]), "channels": s["channels"]}
    return row


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def manifest(out: Path) -> dict:
    version = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True).stdout.splitlines()[0]
    files = {}
    names = [video_name(c, f) for f in FORMATS for c in VIDEO] + [audio_name(c) for c in AUDIO]
    for name in names:
        path = out / name
        row = probe(path)
        row.update(bytes=path.stat().st_size, sha256=sha256(path))
        if "video" in row:
            fmt = name.split("-", 1)[1].split(".")[0]
            row["format"] = fmt
        files[name] = row
    data = {"made_with": version, "length_s": LENGTH, "gop_s": GOP_SECONDS,
            "timecode": {"second_bits": SECOND_BITS, "frame_bits": FRAME_BITS}, "files": files,
            "total_bytes": sum(r["bytes"] for r in files.values())}
    (out / "manifest.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "work" / "corpus")
    ap.add_argument("--threads", type=int, default=12, help="logical CPUs FFmpeg may use")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    make_videos(args.out, args.threads)
    make_audio(args.out, args.threads)
    data = manifest(args.out)
    for name, row in data["files"].items():
        v = row.get("video")
        extra = f"{v['codec']} {v['width']}x{v['height']} {v['frames']} frames, {v['keyframes']} keyframes" if v \
            else row["audio"]["codec"]
        print(f"{name:24} {row['bytes'] / 2 ** 20:8.1f} MB  {extra}")
    print(f"total {data['total_bytes'] / 2 ** 20:.1f} MB, {time.perf_counter() - t0:.0f} s")


if __name__ == "__main__":
    sys.exit(main())
