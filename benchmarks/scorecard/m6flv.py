"""M6 stage 11: FLV. reelport (its own reader: tags and back-pointers, onMetaData, seeking by the keyframes index when
there is one that matches the file, else by bisection on the tag times; H.264 and HEVC on the graphics card, AAC and MP3
through Windows Media Foundation) in host A against VLC 3.0.24 with its own settings. The files hold the corpus' H.264
or HEVC 1080p30 video (time codes in the picture, copied; HEVC as Enhanced RTMP FourCC tags) and the stage 4 signal (a
1 kHz tone at -30 dBFS for the first half of every second, silent from 10 to 20 s and from 40 to 50 s) as AAC or MP3;
made by `clips` with FFmpeg's FLV muxer (one with -flvflags add_keyframe_index). What reaches the speakers is read with
reelport's loopback tool (as m6sound.py).

    python benchmarks/scorecard/m6flv.py clips
    python benchmarks/scorecard/m6flv.py run [--runs 3] [--out benchmarks/scorecard/results/m6-flv.json]

Per file, players taking turns (the order flipping each run), one untimed launch of each first, then per run one
session per player (one window): first frame, first sound, steady CPU (cycle counts) and private memory, 3 seeks (to
35, 8 and 52 s) to the first picture of the target's GOP and to the exact second, read off the screen by the time
code; controls as m6ts.py. About 15 minutes with 3 runs.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m6
import m6sound
import m6ts
import measure
import players

ROOT = players.ROOT
PLAY = ROOT / "work" / "m6" / "stage11" / "play"
SIGNAL = m6ts.SIGNAL
VIDEO = m6ts.VIDEO
HEVC = m6ts.HEVC
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m6-flv.json"
FLV = ["-f", "flv"]
# name: (video, sound, muxer options)
FILES = {"flv-h264-aac.flv": (VIDEO, ["-c:a", "aac", "-b:a", "160k"], FLV),
         "flv-h264-mp3-idx.flv": (VIDEO, ["-c:a", "libmp3lame", "-b:a", "160k"], [*FLV, "-flvflags", "add_keyframe_index"]),
         "flv-hevc-aac.flv": (HEVC, ["-c:a", "aac", "-b:a", "160k"], FLV)}


def clips() -> None:
    PLAY.mkdir(parents=True, exist_ok=True)
    for name, (src, audio, form) in FILES.items():
        p = PLAY / name
        if not p.exists():
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-stream_loop", "1",
                            "-i", str(SIGNAL), "-map", "0:v", "-map", "1:a", "-c:v", "copy", *audio, "-t", "60", *form, str(p)],
                           check=True, creationflags=0x00004000)
        print(f"{name}: {p.stat().st_size} bytes", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["clips", "run"])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--only", default="")
    ap.add_argument("--skip", default="", help="controls")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    if args.what == "clips":
        clips()
        return
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    wall0 = time.perf_counter()
    videos = {src: m6.probe_video(src) for src in {v[0] for v in FILES.values()}}
    results = {"scorecard": "M6 stage 11: FLV (H.264 with AAC and MP3, HEVC by FourCC with AAC) against VLC",
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(), "reelport": "0.0.1 (M6 stage 11, host A)",
               "signal": "1 kHz at -30 dBFS, first half of every second, silent 10..20 s and 40..50 s; loopback "
                         f"threshold {m6sound.THRESHOLD_DB} dBFS",
               "settings": {"runs": args.runs, "seeks": m6ts.SEEKS, "order": "players take turns, the order flipping each "
                            "run, one untimed launch each first", "verdict": "lower is better; a tie is within 5 % or "
                            "10 ms (times), 0.5 points (CPU), 5 MB (memory)"},
               "files": {}, "sessions": []}
    if "controls" not in args.skip:
        print("controls", flush=True)
        results["controls"] = m6sound.controls(psutil)[:3]
    names = [n for n in FILES if not args.only or any(o in n for o in args.only.split(","))]
    for index, name in enumerate(names):
        path = PLAY / name
        video = videos[FILES[name][0]]
        who = ["vlc", "reelport"] if index % 2 == 0 else ["reelport", "vlc"]
        for pl in who:
            w = m6ts.session(pl, path, psutil, video, timed=False)
            print(f"  {name} {pl} untimed: first frame {w.get('first_frame_ms')} ms, sound {w.get('first_sound_ms')} ms", flush=True)
        runs: dict[str, list] = {"vlc": [], "reelport": []}
        for i in range(args.runs):
            for pl in (who if i % 2 == 0 else who[::-1]):
                r = m6ts.session(pl, path, psutil, video)
                print(f"  {name} {pl} run {i + 1}: frame {r.get('first_frame_ms')} ms, sound {r.get('first_sound_ms')} ms, "
                      f"cpu {r.get('cpu_pct_of_one_core')}%, private {r.get('private_mb')} MB, seeks "
                      f"{[s.get('ms') for s in r.get('seeks', [])]}{', ' + r['error'] if 'error' in r else ''}", flush=True)
                runs[pl].append(r)
                results["sessions"].append(r)
        results["files"][name] = {p: m6ts.summary(v) for p, v in runs.items()}
        measure.save(results, args.out)
    results["table"] = m6ts.table(results)
    statuses = [c["status"] for c in results.get("controls", [])]
    statuses += [c["status"] for s in results["sessions"] for c in s.get("controls", [])]
    results["controls_summary"] = {s: statuses.count(s) for s in ("pass", "FAIL", "not tested")}
    results["wall_s"] = round(time.perf_counter() - wall0, 1)
    measure.save(results, args.out)
    print(f"controls: {results['controls_summary']}")
    for row in results["table"]:
        print(f"  {row}")
    print(f"wrote {args.out.name} in {results['wall_s'] / 60:.1f} min")


if __name__ == "__main__":
    main()
