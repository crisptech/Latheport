"""M3 software H.264: reelport's own H.264 decoder (on the processor, no graphics card decoding) against
FFmpeg's decoder and against VLC 3.0.24 with hardware decoding off, with the black backdrop behind the players.

    python benchmarks/scorecard/m3.py frames                 (decoded frames against FFmpeg's; no screen)
    python benchmarks/scorecard/m3.py decode [--runs 5]      (decode-only speed against ffmpeg; no screen)
    python benchmarks/scorecard/m3.py run [--runs 5] [--seconds 30] [--skip controls,first,steady] [--only 1080p30]
        [--out benchmarks/scorecard/results/m3-software-h264.json]

frames   For each H.264 corpus file: every frame of the first 10 s and of 2 s from each of three mid-GOP
         positions, decoded by reelport.dll with its software decoder (rp_decode_frames, flag 2048) and by FFmpeg
         (-pix_fmt nv12), compared byte for byte. Controls: the comparison against the next frame must fail; each
         frame's time code must match its timestamp; on a device without a video decoder (WARP) the frames must
         still come out and match (the automatic fallback to the software decoder).
decode   Frames per second decoding the start of each file to memory: reelport's h264soft tool with 1, 4 and 8
         threads and with the vector code off, `ffmpeg -hwaccel none -threads 1` and `-threads 4` to the null
         muxer. The runs take turns (the order flips each round); medians of --runs; whole-process wall time.
run      first frame (warm launches, players taking turns), steady (CPU by cycle counts over --seconds, private
         memory, shown/dropped) for VLC with software decoding, reelport with its software decoder and reelport
         with the graphics card's decoder (the default, to show it did not change).
Writes all three into one JSON (each command keeps the other sections)."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m1
import m2
import measure
import players
from players import PlayerError, ReelportPlayer, ReelportSoftware

ROOT = players.ROOT
CORPUS = m2.CORPUS
FILES = m2.FILES
PLAYERS = ("vlc-sw", "reelport-sw", "reelport")
SOFTWARE, WARP = 2048, 128
HEAD_SECONDS, MID_SECONDS = 10.0, 2.0
MID_STARTS = (13.4, 27.0, 41.3)
# decode-only: frames from the start of each file (enough for a few seconds of work per run)
DECODE_FRAMES = {"h264-1080p30.mp4": 900, "h264-1080p60.mp4": 900, "h264-2160p60.mp4": 450}
BEST_THREADS = 8
TOOL = ROOT.parent / "reelport" / "target" / "release" / "examples" / "h264soft.exe"
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m3-software-h264.json"


# ---- frames against FFmpeg ---------------------------------------------------------------------------------------
def frames(results: dict) -> None:
    dll = m2.load_dll()
    files = m2.manifest()
    sec: dict = {"method": "rp_decode_frames with flag 2048 (reelport's software decoder, frames as tightly packed "
                           "NV12) against `ffmpeg -ss S -i FILE -frames:v N -pix_fmt nv12` byte for byte; FFmpeg as "
                           "a black box", "segments": [], "controls": []}
    for name in FILES:
        fps = m2.fps_of(files[name]["video"])
        for start, seconds in ((0.0, HEAD_SECONDS), *((s, MID_SECONDS) for s in MID_STARTS)):
            count = round(seconds * fps)
            s = m2.compare_segment(dll, name, start, count, SOFTWARE)
            sec["segments"].append(s)
            print(f"  {name} from {start} s: {s['frames_compared']}/{count} compared, {s['frames_differing']} differ, "
                  f"max diff {s['max_diff']}, next-frame min diff {s['next_frame_min_diff']}, time codes off "
                  f"{len(s['timecode_mismatches'])}, {s['seconds']} s {s.get('error', '')}", flush=True)
    segs = sec["segments"]
    sec["frames_compared"] = sum(s["frames_compared"] for s in segs)
    sec["frames_differing"] = sum(s["frames_differing"] for s in segs)
    sec["max_diff"] = max(s["max_diff"] for s in segs)
    sec["controls"].append(measure.control(
        "software_frames_equal_ffmpeg", all(s["ok"] for s in segs),
        f"{sec['frames_compared']} frames, {sec['frames_differing']} differing, max abs difference {sec['max_diff']} "
        "(want 0)"))
    nxt = [s["next_frame_min_diff"] for s in segs if s["next_frame_min_diff"] is not None]
    sec["controls"].append(measure.control(
        "comparison_against_the_next_frame_fails", bool(nxt) and min(nxt) > 0,
        f"smallest max difference against the following frame {min(nxt) if nxt else None} (want > 0)"))
    tc_bad = sum(len(s["timecode_mismatches"]) + len(s["pts_mismatches"]) for s in segs)
    sec["controls"].append(measure.control(
        "time_codes_match_timestamps", tc_bad == 0,
        f"{tc_bad} frames whose own time code or timestamp is off (display order and timestamps)"))
    s = m2.compare_segment(dll, FILES[0], 0.0, 30, WARP)
    sec["controls"].append(measure.control(
        "no_hardware_decoder_falls_back_to_software", s["ok"],
        f"WARP device (no video decoder), no software flag: {s['frames_delivered']} frames, max diff {s['max_diff']} "
        f"{s.get('error') or ''} (want the frames, equal to FFmpeg's)"))
    results["frames"] = sec


# ---- decode-only speed ---------------------------------------------------------------------------------------------
def timed(cmd: list[str]) -> tuple[float, str]:
    t0 = time.perf_counter()
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return time.perf_counter() - t0, r.stdout.strip()


def decode_speed(results: dict, runs: int) -> None:
    if not TOOL.is_file():
        raise SystemExit("reelport's h264soft example is not built (cargo build --release --examples)")
    sec: dict = {"method": "whole-process wall time decoding the first N frames to memory; reelport: `h264soft bench "
                           "FILE --frames N --threads T [--scalar]`; FFmpeg: `ffmpeg -hwaccel none -threads T -i FILE "
                           "-frames:v N -an -f null -`; the runs take turns and the order flips each round; medians",
                 "runs": runs, "best_threads": BEST_THREADS, "files": {}}
    for name in FILES:
        n = DECODE_FRAMES[name]
        path = str(CORPUS / name)
        ours = [str(TOOL), "bench", path, "--frames", str(n)]
        ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-hwaccel", "none"]
        ff_tail = ["-i", path, "-frames:v", str(n), "-an", "-f", "null", "-"]
        cases = {
            "reelport_1_thread": [*ours, "--threads", "1"],
            "reelport_4_threads": [*ours, "--threads", "4"],
            f"reelport_{BEST_THREADS}_threads": [*ours, "--threads", str(BEST_THREADS)],
            "reelport_1_thread_scalar": [*ours, "--threads", "1", "--scalar"],
            "ffmpeg_1_thread": [*ff, "-threads", "1", *ff_tail],
            "ffmpeg_4_threads": [*ff, "-threads", "4", *ff_tail],
        }
        times: dict[str, list[float]] = {k: [] for k in cases}
        simd = ""
        for cmd in cases.values():           # one untimed pass: the file into the cache
            timed(cmd)
        for i in range(runs):
            order = list(cases) if i % 2 == 0 else list(cases)[::-1]
            for k in order:
                t, out = timed(cases[k])
                times[k].append(t)
                if k == "reelport_1_thread" and out:
                    simd = json.loads(out.splitlines()[-1]).get("simd", "")
            time.sleep(1.0)
        entry = {"frames": n, "simd": simd}
        for k, v in times.items():
            med = statistics.median(v)
            entry[k] = {"median_s": round(med, 3), "fps": round(n / med, 1), "min_s": round(min(v), 3), "max_s": round(max(v), 3)}
        entry["ratio_1_thread"] = round(entry["reelport_1_thread"]["fps"] / entry["ffmpeg_1_thread"]["fps"], 2)
        entry["ratio_4_threads"] = round(entry["reelport_4_threads"]["fps"] / entry["ffmpeg_4_threads"]["fps"], 2)
        entry["simd_over_scalar"] = round(entry["reelport_1_thread"]["fps"] / entry["reelport_1_thread_scalar"]["fps"], 2)
        sec["files"][name] = entry
        print(f"  {name} ({n} frames): reelport {entry['reelport_1_thread']['fps']} / {entry['reelport_4_threads']['fps']} / "
              f"{entry[f'reelport_{BEST_THREADS}_threads']['fps']} fps (1 / 4 / {BEST_THREADS} threads), scalar "
              f"{entry['reelport_1_thread_scalar']['fps']}; ffmpeg {entry['ffmpeg_1_thread']['fps']} / "
              f"{entry['ffmpeg_4_threads']['fps']} fps (1 / 4 threads); ratio {entry['ratio_1_thread']} / "
              f"{entry['ratio_4_threads']}", flush=True)
        time.sleep(5.0)
    results["decode"] = sec


# ---- playing -----------------------------------------------------------------------------------------------------------
def decoder_of(cls, path: Path, flags: int | None = None) -> dict:
    """Launches a reelport player and reads which decoder it says it uses."""
    p = cls(path, flags=flags) if flags is not None else cls(path)
    try:
        rect = p.video_rect(15.0, fit=False)
        got = measure.wait_picture(rect, time.perf_counter(), 10.0, p.check) if rect else None
        raw = p.raw_stats() or {}
        return {"picture": got is not None, "decoder": raw.get("decoder", "")}
    except PlayerError as e:
        return {"picture": False, "decoder": "", "error": str(e)}
    finally:
        p.close()
        measure.pause_between()


def run_controls(psutil) -> list[dict]:
    out = []
    idle = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil)
    out.append(measure.control("cycles_idle_process_near_0", idle["cpu_pct_of_one_core"] < 2.0,
                               f"{idle['cpu_pct_of_one_core']}% of a core, want < 2"))
    busy = measure.cpu_of(measure.helper("while True: pass"), psutil)
    out.append(measure.control("cycles_busy_loop_near_100", 90.0 <= busy["cpu_pct_of_one_core"] <= 110.0,
                               f"{busy['cpu_pct_of_one_core']}% of a core, want 90..110"))
    path = CORPUS / FILES[0]
    got = decoder_of(ReelportSoftware, path)
    out.append(measure.control("software_flag_uses_the_software_decoder", got["picture"] and "software" in got["decoder"],
                               f"flag 2048: picture {got['picture']}, decoder {got['decoder']!r} {got.get('error', '')}"))
    got = decoder_of(ReelportPlayer, path)
    out.append(measure.control("default_uses_the_graphics_card", got["picture"] and "software" not in got["decoder"],
                               f"no flag: picture {got['picture']}, decoder {got['decoder']!r} {got.get('error', '')}"))
    got = decoder_of(ReelportPlayer, path, flags=WARP)
    out.append(measure.control("no_hardware_decoder_plays_with_the_software_decoder",
                               got["picture"] and "software" in got["decoder"],
                               f"WARP device (no video decoder): picture {got['picture']}, decoder {got['decoder']!r} "
                               f"{got.get('error', '')}"))
    return out


def table(results: dict) -> list[dict]:
    rows = []
    for name, entry in results.get("files", {}).items():
        vlc = entry.get("vlc-sw", {})
        vst = vlc.get("steady", {})
        for n in PLAYERS:
            e = entry.get(n, {})
            ff, st = e.get("first_frame", {}), e.get("steady", {})
            fr = st.get("frames") if isinstance(st.get("frames"), dict) else {}
            row = {"file": name, "player": n, "first_median_ms": ff.get("median_ms"),
                   "cpu_pct_of_core": st.get("cpu_pct_of_one_core"), "private_mb": st.get("private_mb"),
                   "dropped": fr.get("dropped_or_late"), "shown": fr.get("displayed")}
            if n == "reelport-sw":
                ours, theirs = row["cpu_pct_of_core"], vst.get("cpu_pct_of_one_core")
                row["cpu_vs_vlc_software"] = m2.verdict(ours, theirs, 0.5)
                # the project's rule for using the software decoder for a codec: at least as fast as VLC's
                row["meets_at_least_as_fast_as_vlc_software"] = (
                    None if ours is None or theirs is None else bool(ours <= theirs and (row["dropped"] or 0) == 0))
            rows.append(row)
    return rows


def run(results: dict, args, psutil) -> None:
    skip = set(filter(None, args.skip.split(",")))
    if not ReelportPlayer.exe.is_file():
        raise SystemExit(f"{ReelportPlayer.exe.relative_to(ROOT)} not built (reelport: spike/build.py)")
    files = m2.manifest()
    results.update({
        "players": {n: {"version": players.vlc_version() if n.startswith("vlc") else players.ADAPTERS[n].version,
                        "doc": players.ADAPTERS[n].__doc__} for n in PLAYERS},
        "vlc_args": players.vlc_args(0)[:-2] + ["--avcodec-hw=none", "--rc-host=127.0.0.1:<free port>", "--rc-quiet"],
        "settings": {"runs": args.runs, "seconds": args.seconds,
                     "order": "first frame: players take turns run by run, the order flipping each run, one untimed "
                              "launch each first; steady sessions follow one another per file (order flips per file)",
                     "backdrop": "a black window covers the screen behind the players for the whole run",
                     "window": "first-frame runs keep each player's own start-up window; steady runs draw into 1280x720"},
        "not_included": "sound decoding: reelport does not decode AAC yet; it plays silence on the sound device to run "
                        "its clock. VLC decodes the AAC track (played at volume 0), so its CPU and memory figures "
                        "include sound decoding and reelport's do not.",
        "sizes_bytes": {"reelport.dll": m2.DLL.stat().st_size}})
    results.setdefault("controls", [])
    results.setdefault("files", {})
    backdrop = measure.helper(m1.BACKDROP)
    time.sleep(1.0)
    try:
        if "controls" not in skip:
            print("controls", flush=True)
            results["controls"] = run_controls(psutil)
            measure.save(results, args.out)
        only = [n for n in FILES if not args.only or any(o in n for o in args.only.split(","))]
        for index, name in enumerate(only):
            fps = m2.fps_of(files[name]["video"])
            order = list(PLAYERS) if index % 2 == 0 else list(PLAYERS)[::-1]
            entry = results["files"].setdefault(name, {})
            for n in PLAYERS:
                entry.setdefault(n, {})
            t0 = time.perf_counter()
            print(f"{name} ({', '.join(order)})", flush=True)
            if "first" not in skip:
                got = m2.launches(order, CORPUS / name, args.runs)
                for n in PLAYERS:
                    entry[n]["first_frame"] = got[n]
                    print(f"  {n}: first frame median {got[n]['median_ms']} p90 {got[n]['p90_ms']} ms "
                          f"({got[n]['n']} ok, {got[n]['failed']} failed)", flush=True)
                measure.save(results, args.out)
            if "steady" not in skip:
                for n in order:
                    s = measure.steady(players.ADAPTERS[n], CORPUS / name, args.seconds, psutil, fps)
                    entry[n]["steady"] = s
                    fr = s.get("frames")
                    print(f"  {n}: cpu {s.get('cpu_pct_of_one_core')}% of a core, private {s.get('private_mb')} MB, "
                          f"shown {fr.get('displayed') if isinstance(fr, dict) else fr}, dropped "
                          f"{fr.get('dropped_or_late') if isinstance(fr, dict) else fr} {s.get('error', '')}", flush=True)
                measure.save(results, args.out)
            entry["wall_s"] = round(time.perf_counter() - t0, 1)
            measure.save(results, args.out)
    finally:
        backdrop[1].close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["frames", "decode", "run"])
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--skip", default="")
    ap.add_argument("--only", default="", help="run: comma list of parts of file names (1080p30, 2160p60)")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    results = json.loads(args.out.read_text("utf-8")) if args.out.is_file() else {}
    results.update({"scorecard": "M3 software H.264",
                    "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "machine": measure.machine()})
    wall0 = time.perf_counter()
    if args.what == "frames":
        print("frames against FFmpeg (software decoder)", flush=True)
        frames(results)
    elif args.what == "decode":
        print("decode-only speed", flush=True)
        decode_speed(results, args.runs)
    else:
        import psutil
        run(results, args, psutil)
        results["table"] = table(results)
    statuses = [c["status"] for c in results.get("controls", [])]
    statuses += [c["status"] for c in results.get("frames", {}).get("controls", [])]
    for entry in results.get("files", {}).values():
        for e in entry.values():
            fr = (e.get("steady") or {}).get("frames") if isinstance(e, dict) else None
            if isinstance(fr, dict) and "control_count_matches_clock" in fr:
                statuses.append(fr["control_count_matches_clock"])
    results["controls_summary"] = {s: statuses.count(s) for s in ("pass", "FAIL", "not tested")}
    results["wall_s_last"] = round(time.perf_counter() - wall0, 1)
    measure.save(results, args.out)
    print(f"controls: {results['controls_summary']}")
    for row in results.get("table", []):
        print(f"  {row}")
    print(f"wrote {args.out.name} in {results['wall_s_last'] / 60:.1f} min")


if __name__ == "__main__":
    main()
