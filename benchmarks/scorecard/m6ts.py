"""M6 stage 9b: MPEG transport streams (TS, M2TS) and program streams (VOB). reelport (its own reader: PAT and PMT,
PES packets, 33-bit time stamps, seeking by bisection on the time stamps with no index; H.264 and HEVC on the graphics
card, sound through its own decoders) in host A against VLC 3.0.24 with its own settings. The files hold the
corpus' H.264 or HEVC 1080p30 video (time codes in the picture, copied) and the stage 4 signal (a 1 kHz tone at
-30 dBFS for the first half of every second, silent from 10 to 20 s and from 40 to 50 s) as AAC (ADTS), AC-3 or
DVD LPCM; made by `clips` with FFmpeg's muxers. What reaches the speakers is read with reelport's loopback tool
(as m6sound.py).

    python benchmarks/scorecard/m6ts.py clips
    python benchmarks/scorecard/m6ts.py run [--runs 3] [--out benchmarks/scorecard/results/m6-ts.json]

Per file, players taking turns (the order flipping each run), one untimed launch of each first, then per run one
session per player (one window):
  first frame  from starting the player with the file to a picture in its video area (measure.wait_picture)
  first sound  from the same start to the first sample above -60 dBFS at the speakers
  steady       CPU (cycle counts, % of one core) over 5 s from 3 s in, private memory (USS, the process tree)
  seek         3 seeks (to 35, 8 and 52 s; one per target each run): from the command to the first picture of
               the target's GOP read off the screen by its time code (as m2.py), and to the exact second
Controls: the CPU and memory readers (m6sound.controls' first three); the time code must advance 1..3 s in 2 s; a
seek to 30 s must never show 50 s (the reader would take a wrong picture). About 9 minutes with 3 runs.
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

import m2
import m6
import m6sound
import measure
import players
from players import PlayerError

ROOT = players.ROOT
PLAY = ROOT / "work" / "m6" / "stage9b" / "play"
SIGNAL = ROOT / "work" / "m6" / "audio" / "play" / "sound44-wav.wav"
VIDEO = m2.CORPUS / "h264-1080p30.mp4"
HEVC = m2.CORPUS / "hevc-1080p30.mkv"
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m6-ts.json"
TS = ["-f", "mpegts"]
# name: (video, sound, container)
FILES = {"ts-h264-aac.ts": (VIDEO, ["-c:a", "aac", "-b:a", "160k"], TS),
         "ts-h264-ac3.ts": (VIDEO, ["-c:a", "ac3", "-b:a", "448k"], TS),
         "ts-hevc-aac.ts": (HEVC, ["-c:a", "aac", "-b:a", "160k"], TS),
         "m2ts-h264-ac3.m2ts": (VIDEO, ["-c:a", "ac3", "-b:a", "448k"], [*TS, "-mpegts_m2ts_mode", "1"]),
         "vob-h264-ac3.vob": (VIDEO, ["-c:a", "ac3", "-b:a", "448k"], ["-f", "vob"]),
         "vob-h264-lpcm.vob": (VIDEO, ["-c:a", "pcm_dvd", "-ar", "48000"], ["-f", "vob"])}
SEEKS = (35, 8, 52)
WRONG = 30


def clips() -> None:
    PLAY.mkdir(parents=True, exist_ok=True)
    for name, (src, audio, form) in FILES.items():
        p = PLAY / name
        bsf = "hevc_mp4toannexb" if src == HEVC else "h264_mp4toannexb"
        if not p.exists():
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-stream_loop", "1",
                            "-i", str(SIGNAL), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-bsf:v", bsf,
                            *audio, "-t", "60", *form, str(p)], check=True, creationflags=0x00004000)
        print(f"{name}: {p.stat().st_size} bytes", flush=True)


def session(player: str, path: Path, psutil, video: dict, timed: bool = True) -> dict:
    lst = m6sound.Listener(40.0 if timed else 12.0)
    # another program's sound already reaching the speakers: the first sound cannot be read (not tested)
    foreign = bool(lst.onsets)
    t0 = time.perf_counter()
    p = m6sound.make(player, path)
    out: dict = {"player": player, "file": path.name}
    tc = None
    try:
        rect = p.video_rect(15.0, fit=False)
        t = measure.wait_picture(rect, t0, 15.0, p.check) if rect else None
        out["first_frame_ms"] = round(t * 1000, 1) if t is not None else None
        first = None if foreign else lst.first_after(t0, 10.0)
        out["first_sound_ms"] = round((first - t0) * 1000, 1) if first else None
        if foreign:
            out["first_sound_not_tested"] = "another program's sound was playing before the player started"
        if isinstance(p, players.ReelportPlayer):
            out["trace_ms"] = {k: p.moment(k) for k in ("first present returned", "first sound written", "first sound played")}
        if not timed:
            return out
        while time.perf_counter() < t0 + 3.0:
            time.sleep(0.01)
        w = measure.Window(p.job.pids, psutil)
        time.sleep(5.0)
        st = w.result()
        out["cpu_pct_of_one_core"] = st.get("cpu_pct_of_one_core")
        out["private_mb"] = st.get("private_mb")
        rect = p.video_rect(2.0)
        if rect is None:
            raise PlayerError("its video area was not found for the time code")
        tc = measure.Timecode(rect, video["width"], video["height"], pids=p.pids)
        a = m2.owned_read(tc)
        time.sleep(2.0)
        b = m2.owned_read(tc)
        out["controls"] = [measure.control("timecode_advances", None if a is None or b is None else 1 <= b[0] - a[0] <= 3,
                                           f"read {a} then {b} 2 s later")]
        out["seeks"] = []
        for target in SEEKS:
            p.check()
            ts = time.perf_counter()
            p.seek(target)
            first_pic = exact = landed = None
            covered = tc.owner.foreign
            while time.perf_counter() - ts < 10:
                r = tc.read()
                if r is None:
                    continue
                now = time.perf_counter() - ts
                if first_pic is None and target - measure.GOP - 1 <= r[0] <= target + 1:
                    first_pic, landed = now, r
                if r[0] == target:
                    exact = now
                    break
            s: dict = {"target": target}
            if tc.owner.foreign > covered:
                s.update(ok=None, not_tested=m2.covered_by(tc))
            elif first_pic is None:
                s.update(ok=False, error=f"never showed {target} s in 10 s")
            else:
                s.update(ok=True, ms=round(first_pic * 1000, 1), landed=list(landed),
                         exact_ms=round(exact * 1000, 1) if exact else None)
            out["seeks"].append(s)
            time.sleep(0.6)
        p.seek(WRONG)
        ts = time.perf_counter()
        wrong = reached = None
        covered = tc.owner.foreign
        while time.perf_counter() - ts < 2.5:
            r = tc.read()
            if r is None:
                continue
            if r[0] == WRONG + measure.WRONG_OFFSET:
                wrong = r[0]
            if WRONG <= r[0] <= WRONG + 3:
                reached = r[0]
        if reached is None and tc.owner.foreign > covered:
            out["controls"].append(measure.control("seek_reader_rejects_wrong_target", None, m2.covered_by(tc)))
        else:
            out["controls"].append(measure.control("seek_reader_rejects_wrong_target", wrong is None and reached is not None,
                                                   f"seek {WRONG}: saw {reached}, wrong {WRONG + measure.WRONG_OFFSET} "
                                                   f"seen={wrong}"))
        p.check()
    except PlayerError as e:
        out["error"] = str(e)
    finally:
        if tc:
            tc.close()
        p.close()
        out["loopback"] = {k: lst.close().get(k) for k in ("peak_dbfs", "packets")}
        measure.pause_between()
    return out


def summary(runs: list[dict]) -> dict:
    seeks = [s for r in runs for s in r.get("seeks", [])]
    ok = [s["ms"] for s in seeks if s.get("ok")]
    ex = [s["exact_ms"] for s in seeks if s.get("ok") and s.get("exact_ms") is not None]
    return {"runs": len(runs),
            "first_frame_ms": m6sound.med([r.get("first_frame_ms") for r in runs]),
            "first_frame_ms_all": [r.get("first_frame_ms") for r in runs],
            "first_sound_ms": m6sound.med([r.get("first_sound_ms") for r in runs]),
            "first_sound_ms_all": [r.get("first_sound_ms") for r in runs],
            "first_sound_not_tested": sum(1 for r in runs if r.get("first_sound_not_tested")),
            "cpu_pct_of_one_core": m6sound.med([r.get("cpu_pct_of_one_core") for r in runs]),
            "private_mb": m6sound.med([r.get("private_mb") for r in runs]),
            "seek_ms": m6sound.med(ok), "seek_ms_all": [s.get("ms") for s in seeks],
            "seek_exact_ms": m6sound.med(ex), "seeks_failed": sum(s.get("ok") is False for s in seeks),
            "seeks_not_tested": sum(s.get("ok") is None for s in seeks),
            "errors": [r["error"] for r in runs if "error" in r]}


def table(results: dict) -> list[dict]:
    rows = []
    for name, e in results["files"].items():
        o, v = e["reelport"], e["vlc"]
        rows.append({"file": name,
                     "first_frame_ms": [o["first_frame_ms"], v["first_frame_ms"], m2.verdict(o["first_frame_ms"], v["first_frame_ms"], 10)],
                     "first_sound_ms": [o["first_sound_ms"], v["first_sound_ms"], m2.verdict(o["first_sound_ms"], v["first_sound_ms"], 10)],
                     "cpu_pct": [o["cpu_pct_of_one_core"], v["cpu_pct_of_one_core"], m2.verdict(o["cpu_pct_of_one_core"], v["cpu_pct_of_one_core"], 0.5)],
                     "private_mb": [o["private_mb"], v["private_mb"], m2.verdict(o["private_mb"], v["private_mb"], 5)],
                     "seek_first_picture_ms": [o["seek_ms"], v["seek_ms"], m2.verdict(o["seek_ms"], v["seek_ms"], 10)],
                     "seek_exact_ms": [o["seek_exact_ms"], v["seek_exact_ms"], m2.verdict(o["seek_exact_ms"], v["seek_exact_ms"], 10)]})
    return rows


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
    results = {"scorecard": "M6 stage 9b: MPEG-TS, M2TS and MPEG-PS (H.264 and HEVC with AAC, AC-3, LPCM) against VLC",
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(), "reelport": "0.0.1 (M6 stage 9b, host A)",
               "signal": "1 kHz at -30 dBFS, first half of every second, silent 10..20 s and 40..50 s; loopback "
                         f"threshold {m6sound.THRESHOLD_DB} dBFS",
               "settings": {"runs": args.runs, "seeks": SEEKS, "order": "players take turns, the order flipping each "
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
            w = session(pl, path, psutil, video, timed=False)
            print(f"  {name} {pl} untimed: first frame {w.get('first_frame_ms')} ms, sound {w.get('first_sound_ms')} ms", flush=True)
        runs: dict[str, list] = {"vlc": [], "reelport": []}
        for i in range(args.runs):
            for pl in (who if i % 2 == 0 else who[::-1]):
                r = session(pl, path, psutil, video)
                print(f"  {name} {pl} run {i + 1}: frame {r.get('first_frame_ms')} ms, sound {r.get('first_sound_ms')} ms, "
                      f"cpu {r.get('cpu_pct_of_one_core')}%, private {r.get('private_mb')} MB, seeks "
                      f"{[s.get('ms') for s in r.get('seeks', [])]}{', ' + r['error'] if 'error' in r else ''}", flush=True)
                runs[pl].append(r)
                results["sessions"].append(r)
        results["files"][name] = {p: summary(v) for p, v in runs.items()}
        measure.save(results, args.out)
    results["table"] = table(results)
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
