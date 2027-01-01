"""M2 zero-copy playback: reelport (H.264 in MP4 decoded on the graphics card, pictures sampled in place,
shown on vsync against the sound device's clock) against VLC 3.0.24 (default, and with software decoding)
and puretech-player 0.1.3, with the black backdrop behind the players.

    python benchmarks/scorecard/m2.py frames [--out ...]     (decoded frames against FFmpeg's; no screen)
    python benchmarks/scorecard/m2.py run [--runs 9] [--seconds 30] [--skip controls,first,seek,steady,clock,intel] [--only 1080p30]
        [--out benchmarks/scorecard/results/m2-zero-copy.json]

frames   For each H.264 corpus file: 120 frames from the start and 10 frames from each of three mid-GOP seek
         points, decoded by reelport.dll (rp_decode_frames: copied to a staging texture for this test only) and
         by FFmpeg (-pix_fmt nv12), compared byte for byte. Controls: the comparison against the next frame must
         fail; each frame's time code (read from its own pixels) must match its timestamp; a device without
         video support must fail to decode. The same on the Intel adapter when there is one.
run      first frame (9 warm launches, players taking turns, the order flipping each run; reelport's start-up
         trace kept), seek (8 seeks per session: first picture and exact second read off the screen), steady
         (CPU by cycle counts over --seconds, private memory, shown/dropped), clock (reelport: the time code on
         screen against rp_position for --seconds, and a seek landing on its second), intel (reelport on the
         Intel adapter: first frame and steady on the 1080p30 file).
Writes both into one JSON (a run keeps an earlier frames section and the other way round)."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import itertools
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import corpus
import m1
import measure
import players
from players import PlayerError, Reelport, ReelportIntel, ReelportPlayer

ROOT = players.ROOT
CORPUS = ROOT / "work" / "corpus"
FILES = ("h264-1080p30.mp4", "h264-1080p60.mp4", "h264-2160p60.mp4")
PLAYERS = ("vlc", "vlc-sw", "reelport")
PTP_ONLY_ON = "h264-1080p30.mp4"
SEGMENTS = ((0.0, 120), (13.4, 10), (27.0, 10), (41.3, 10))     # (start s, frames); the last three mid-GOP
DLL = players.SPIKE / "hostB" / "reelport.dll"
MOMENTS = ("dll entered", "file opened", "movie read", "first sample demuxed", "window created", "window shown",
           "sound device ready", "device ready", "decoder ready", "first frame decoded", "swap chain ready",
           "first present returned", "Qt attached", "controls shown")
NO_VIDEO_SUPPORT, WARP, BLACK, INTEL = 8, 128, 1, 1024
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m2-zero-copy.json"


def manifest() -> dict:
    return json.loads((CORPUS / "manifest.json").read_text("utf-8"))["files"]


def fps_of(video: dict) -> float:
    num, _, den = video["fps"].partition("/")
    return float(num) / float(den or 1)


# ---- frames against FFmpeg ---------------------------------------------------------------------------------------
CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_double, ctypes.POINTER(ctypes.c_uint8),
                      ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32)


def load_dll():
    dll = ctypes.CDLL(str(DLL))
    dll.rp_decode_frames.restype = ctypes.c_int
    dll.rp_decode_frames.argtypes = [ctypes.c_wchar_p, ctypes.c_double, ctypes.c_uint32, ctypes.c_uint32, CB,
                                     ctypes.c_void_p]
    dll.rp_last_error.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    return dll


def last_error(dll) -> str:
    buf = ctypes.create_string_buffer(2000)
    dll.rp_last_error(buf, len(buf))
    return buf.value.decode("utf-8", "replace")


def code_of(luma, w: int, h: int) -> tuple[int, int]:
    """(second, frame) from a frame's own luma plane (the corpus time code boxes, white = 1)."""
    seconds, frames = corpus.code_boxes(w, h)

    def bits(boxes):
        return sum(1 << k for k, (x, y, s) in enumerate(boxes) if luma[(y + s // 2) * w + x + s // 2] > 128)
    return bits(seconds), bits(frames)


def compare_segment(dll, name: str, start: float, count: int, flags: int = 0) -> dict:
    import numpy as np
    v = manifest()[name]["video"]
    w, h, fps = v["width"], v["height"], fps_of(v)
    size = w * h * 3 // 2
    ff = subprocess.Popen(["ffmpeg", "-v", "error", "-threads", "6", "-ss", f"{start}", "-i", str(CORPUS / name),
                           "-frames:v", str(count + 1), "-f", "rawvideo", "-pix_fmt", "nv12", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    refs: list = []

    def ref(i: int):
        while len(refs) <= i:
            data = ff.stdout.read(size)
            refs.append(np.frombuffer(data, np.uint8) if len(data) == size else None)
        return refs[i]
    out = {"file": name, "start_s": start, "frames_asked": count, "flags": flags, "max_diff": 0, "frames_compared": 0,
           "frames_differing": 0, "next_frame_min_diff": None, "timecode_mismatches": [], "pts_mismatches": [],
           "size_mismatches": 0}

    def each(ctx, i, pts, data, n, fw, fh):
        ours = np.ctypeslib.as_array(data, (n,))
        if (fw, fh) != (w, h) or n != size:
            out["size_mismatches"] += 1
            return 0
        r0, r1 = ref(i), ref(i + 1)
        if r0 is not None:
            d = int(np.abs(ours.astype(np.int16) - r0.astype(np.int16)).max())
            out["max_diff"] = max(out["max_diff"], d)
            out["frames_compared"] += 1
            out["frames_differing"] += d > 0
        if r1 is not None:
            # control: the next frame (a different picture) must not match
            d1 = int(np.abs(ours.astype(np.int16) - r1.astype(np.int16)).max())
            out["next_frame_min_diff"] = d1 if out["next_frame_min_diff"] is None else min(out["next_frame_min_diff"], d1)
        k = round((start + i / fps) * fps)
        if abs(pts - k / fps) > 1e-6 or abs(pts - (start + i / fps)) > 0.5 / fps:
            out["pts_mismatches"].append([i, round(pts, 6)])
        sec, frm = code_of(ours, w, h)
        if (sec, frm) != (k // round(fps), k % round(fps)):
            out["timecode_mismatches"].append([i, sec, frm])
        refs[i] = None                    # done with it
        return 0
    t0 = time.perf_counter()
    got = dll.rp_decode_frames(str(CORPUS / name), start, count, flags, CB(each), None)
    out["seconds"] = round(time.perf_counter() - t0, 2)
    ff.stdout.close()
    ff.wait()
    out["frames_delivered"] = got
    if got < 0:
        out["error"] = last_error(dll)
    out["ok"] = (got == count and out["frames_compared"] == count and out["max_diff"] == 0 and not out["size_mismatches"]
                 and not out["timecode_mismatches"] and not out["pts_mismatches"])
    out["timecode_mismatches"] = out["timecode_mismatches"][:5]
    out["pts_mismatches"] = out["pts_mismatches"][:5]
    return out


def frames(results: dict) -> None:
    dll = load_dll()
    sec: dict = {"method": "rp_decode_frames (decode on the graphics card, copy to a staging texture, tightly packed "
                           "NV12) against `ffmpeg -ss S -i FILE -frames:v N -pix_fmt nv12` byte for byte; FFmpeg as a "
                           "black box", "segments": [], "controls": []}
    for name in FILES:
        for start, count in SEGMENTS:
            s = compare_segment(dll, name, start, count)
            sec["segments"].append(s)
            print(f"  {name} from {start} s: {s['frames_compared']}/{count} compared, max diff {s['max_diff']}, "
                  f"next-frame min diff {s['next_frame_min_diff']}, time codes off {len(s['timecode_mismatches'])}, "
                  f"{s['seconds']} s {s.get('error', '')}", flush=True)
    segs = sec["segments"]
    sec["frames_compared"] = sum(s["frames_compared"] for s in segs)
    sec["max_diff"] = max(s["max_diff"] for s in segs)
    sec["controls"].append(measure.control(
        "frames_equal_ffmpeg", all(s["ok"] for s in segs),
        f"{sec['frames_compared']} frames, max abs difference {sec['max_diff']} (want 0: H.264 decoding is bit-exact)"))
    nxt = [s["next_frame_min_diff"] for s in segs if s["next_frame_min_diff"] is not None]
    sec["controls"].append(measure.control(
        "comparison_against_the_next_frame_fails", bool(nxt) and min(nxt) > 0,
        f"smallest max difference against the following frame {min(nxt) if nxt else None} (want > 0)"))
    tc_bad = sum(len(s["timecode_mismatches"]) + len(s["pts_mismatches"]) for s in segs)
    sec["controls"].append(measure.control(
        "time_codes_match_timestamps", tc_bad == 0,
        f"{tc_bad} frames whose own time code or timestamp is off (display order and timestamps)"))
    s = compare_segment(dll, FILES[0], 0.0, 4, WARP)
    sec["controls"].append(measure.control(
        "no_hardware_decoder_fails", s["frames_delivered"] < 0,
        f"WARP device (no video decoder): {s['frames_delivered']} frames, error {s.get('error')!r} (want a failure: "
        "reelport has no software H.264 decoder, so the frames above came from the graphics card)"))
    s = compare_segment(dll, FILES[0], 0.0, 4, NO_VIDEO_SUPPORT)
    sec["observations"] = {"device_without_video_support_flag": {
        "frames_delivered": s["frames_delivered"], "max_diff": s["max_diff"], "error": s.get("error"),
        "note": "the RTX 4060 driver decodes on a Direct3D 11 device created without D3D11_CREATE_DEVICE_VIDEO_SUPPORT, "
                "so that flag is no control for hardware decoding here"}}
    # the Intel adapter
    s = compare_segment(dll, FILES[0], 0.0, 120, INTEL)
    if s["frames_delivered"] < 0 and "no Intel" in (s.get("error") or ""):
        sec["intel"] = {"status": "not tested", "why": s.get("error")}
    else:
        sec["intel"] = s
        sec["controls"].append(measure.control(
            "intel_frames_equal_ffmpeg", s["ok"], f"{s['frames_compared']} frames on the Intel adapter, max diff "
            f"{s['max_diff']} {s.get('error', '')}"))
    results["frames"] = sec


# ---- one launch ----------------------------------------------------------------------------------------------------
def moments(p: Reelport) -> dict:
    out: dict = {}
    for ms, name in p.trace():
        out.setdefault(name, ms)
    return out


def first_once(cls, path: Path, flags: int | None = None) -> dict:
    t0 = time.perf_counter()
    p = cls(path, flags=flags) if flags is not None else cls(path)
    try:
        rect = p.video_rect(15.0, fit=False)
        if rect is None:
            return {"ok": False, "kind": "timeout", "error": "no video area in 15 s"}
        t = measure.wait_picture(rect, t0, 15.0, p.check)
        if t is None:
            p.check()
            return {"ok": False, "kind": "timeout", "error": "no picture in 15 s"}
        out = {"ok": True, "ms": round(t * 1000, 1)}
        if isinstance(p, Reelport):
            p.wait_moment("controls shown", 5.0)
            out["trace"] = moments(p)
        p.check()
        return out
    except PlayerError as e:
        return {"ok": False, "kind": "player_error", "error": str(e), "after_ms": round((time.perf_counter() - t0) * 1000)}
    finally:
        p.close()
        measure.pause_between()


def launches(names: list[str], path: Path, runs: int) -> dict:
    out = {n: {"samples": []} for n in names}
    for n in names:
        out[n]["warmup"] = first_once(players.ADAPTERS[n], path)
    for i in range(runs):
        for n in (names if i % 2 == 0 else names[::-1]):
            out[n]["samples"].append(first_once(players.ADAPTERS[n], path))
    for n in names:
        failed = sum(not s["ok"] for s in out[n]["samples"])
        for _ in range(failed):
            out[n]["samples"].append(dict(first_once(players.ADAPTERS[n], path), retry=True))
        out[n].update(trace_summary(out[n]["samples"]))
    return out


def trace_summary(samples: list[dict]) -> dict:
    ok = [s for s in samples if s.get("ok")]
    out = measure.summary([s["ms"] for s in ok])
    out["failed"] = sum(not s.get("ok") for s in samples)
    for key in MOMENTS:
        vals = [s["trace"][key] for s in ok if key in s.get("trace", {})]
        if vals:
            out.setdefault("trace_median_ms", {})[key] = round(statistics.median(vals), 1)
    return out


# ---- seek ----------------------------------------------------------------------------------------------------------
def owned_read(tc, timeout: float = 1.0) -> tuple[int, int] | None:
    """A time code read of the player's own window (measure.Owner), tried again for up to `timeout` while another
    window is over the time code; None if it stays covered."""
    end = time.perf_counter() + timeout
    while True:
        r = tc.read()
        if r is not None or time.perf_counter() >= end:
            return r
        time.sleep(0.01)


def covered_by(tc) -> str:
    return f"another window was over the time code ({tc.owner.last_foreign}): not tested"


def seek_session(cls, path: Path, video: dict) -> dict:
    p = cls(path)
    out: dict = {"samples": [], "controls": []}
    tc = None
    gop = measure.GOP
    try:
        rect = p.video_rect(15.0)
        if rect is None or measure.wait_picture(rect, time.perf_counter(), 15.0, p.check) is None:
            p.check()
            return {"ok": False, "error": "no picture"}
        time.sleep(1.0)
        rect = p.video_rect(2.0)
        tc = measure.Timecode(rect, video["width"], video["height"], pids=p.pids)
        a = owned_read(tc)
        time.sleep(2.0)
        b = owned_read(tc)
        if a is None or b is None:
            out["controls"].append(measure.control("timecode_advances", None, covered_by(tc)))
        else:
            out["controls"].append(measure.control("timecode_advances", 1 <= b[0] - a[0] <= 3,
                                                   f"read {a[0]} then {b[0]} 2 s later"))
        for target in measure.SEEK_TARGETS:
            p.check()
            t0 = time.perf_counter()
            p.seek(target)
            first = exact = None
            landed = exact_frame = None
            covered = tc.owner.foreign
            while time.perf_counter() - t0 < 10:
                r = tc.read()
                if r is None:
                    continue
                s, f = r
                now = time.perf_counter() - t0
                if first is None and target - gop - 1 <= s <= target + 1:
                    first, landed = now, (s, f)
                if s == target:
                    exact, exact_frame = now, f
                    break
            sample: dict = {"target": target, "ok": first is not None}
            if tc.owner.foreign > covered:
                # a read of another window: the time this seek took is not known
                sample.update(ok=None, not_tested=covered_by(tc), covered_reads=tc.owner.foreign - covered)
            elif first is None:
                sample["error"] = f"never showed {target} s in 10 s"
            else:
                sample.update(ms=round(first * 1000, 1), landed_second=landed[0], landed_frame=landed[1],
                              exact=landed[0] == target, exact_ms=round(exact * 1000, 1) if exact else None,
                              exact_frame=exact_frame)
            if isinstance(p, ReelportPlayer):
                raw = p.raw_stats() or {}
                sample["internal"] = {k: raw.get(k) for k in ("seek_first_ms", "seek_exact_ms", "seek_landed")}
            out["samples"].append(sample)
            time.sleep(0.7)
        target = 30
        p.seek(target)
        t0 = time.perf_counter()
        wrong = reached = None
        covered = tc.owner.foreign
        while time.perf_counter() - t0 < 3:
            r = tc.read()
            if r is None:
                continue
            s = r[0]
            if s == target + measure.WRONG_OFFSET:
                wrong = s
            if target <= s <= target + 3:
                reached = s
        if reached is None and tc.owner.foreign > covered:
            out["controls"].append(measure.control("seek_reader_rejects_wrong_target", None, covered_by(tc)))
        else:
            out["controls"].append(measure.control("seek_reader_rejects_wrong_target", wrong is None and reached is not None,
                                                   f"seek {target}: saw {reached}, wrong {target + measure.WRONG_OFFSET} "
                                                   f"seen={wrong}"))
        p.check()
        out["ok"] = True
    except PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        if tc:
            out["covered_reads"] = tc.owner.foreign
            tc.close()
        p.close()
        measure.pause_between()
    ok = [s for s in out["samples"] if s.get("ok")]
    out.update(measure.summary([s["ms"] for s in ok]), failed=sum(s.get("ok") is False for s in out["samples"]),
               not_tested=sum(s.get("ok") is None for s in out["samples"]),
               exact=sum(bool(s.get("exact")) for s in out["samples"]))
    ex = [s["exact_ms"] for s in ok if s.get("exact_ms") is not None]
    out["exact_second"] = measure.summary(ex)
    out["exact_reached"] = len(ex)
    return out


# ---- clock ---------------------------------------------------------------------------------------------------------
def clock_check(path: Path, video: dict, seconds: int, misread: dict | None = None) -> dict:
    """The time code on screen against rp_position, every 100 ms for `seconds`, then a seek to 23 s. misread: time
    codes that the file's own encoded pictures read as (code -> the frame numbers showing it, from FFmpeg's frames):
    a read beyond the limit that one of those frames explains (that frame is within the limit of the clock) is set
    aside and counted, not failed."""
    fps = fps_of(video)
    p = ReelportPlayer(path)
    tc = None
    out: dict = {"controls": []}
    try:
        rect = p.video_rect(15.0)
        if rect is None or measure.wait_picture(rect, time.perf_counter(), 15.0, p.check) is None:
            p.check()
            return {"ok": False, "error": "no picture"}
        time.sleep(1.0)
        rect = p.video_rect(2.0)
        tc = measure.Timecode(rect, video["width"], video["height"], pids=p.pids)
        diffs, shown, explained = [], [], []
        limit = 2 / fps + 0.02
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            a = p.position()
            r = tc.read()
            b = p.position()
            if a is None or b is None:
                raise PlayerError("no position from reelport")
            if r is not None:
                # only reads of reelport's own window count (another window over the time code: not tested)
                t = r[0] + r[1] / fps
                clock = (a + b) / 2
                if abs(t - clock) > limit and any(abs(k / fps - clock) <= limit for k in (misread or {}).get(tuple(r), ())):
                    # the encoded picture of a frame near the clock reads as this code (FFmpeg's frame does too)
                    explained.append([list(r), round((t - clock) * 1000, 1)])
                    continue
                shown.append(t)
                diffs.append(t - clock)
            time.sleep(0.1)
        out["covered_reads"] = tc.owner.foreign
        out["encoded_misreads"] = explained
        if not diffs:
            out["controls"].append(measure.control("timecode_on_screen_matches_clock", None, covered_by(tc)))
            out["controls"].append(measure.control("clock_check_rejects_a_1_s_offset", None, covered_by(tc)))
        else:
            backwards = sum(1 for x, y in itertools.pairwise(shown) if y < x)
            worst = max(abs(d) for d in diffs)
            out.update(samples=len(diffs), window_s=seconds, median_diff_ms=round(statistics.median(diffs) * 1000, 1),
                       max_abs_diff_ms=round(worst * 1000, 1), limit_ms=round(limit * 1000, 1), backwards=backwards,
                       first_shown_s=round(shown[0], 3), last_shown_s=round(shown[-1], 3))
            out["controls"].append(measure.control(
                "timecode_on_screen_matches_clock", worst <= limit and backwards == 0,
                f"{len(diffs)} reads over {seconds} s ({tc.owner.foreign} reads of another window set aside): screen "
                f"minus clock median {out['median_diff_ms']} ms, worst {out['max_abs_diff_ms']} ms (limit "
                f"{out['limit_ms']}: 2 frames + 20 ms), {backwards} backwards; {len(explained)} reads set aside as the "
                f"file's own misread time codes {explained[:3]}"))
            off = min(abs(d - 1.0) for d in diffs)
            out["controls"].append(measure.control(
                "clock_check_rejects_a_1_s_offset", off > 0.5, f"against clock + 1 s the closest read is "
                f"{off * 1000:.0f} ms off (want > 500: the check can fail)"))
        p.seek(23.0)
        time.sleep(0.6)
        r = owned_read(tc)
        raw = p.raw_stats() or {}
        out["seek_23"] = {"screen": list(r) if r else None, "landed": raw.get("seek_landed"),
                          "first_ms": raw.get("seek_first_ms"), "exact_ms": raw.get("seek_exact_ms")}
        if r is None:
            out["controls"].append(measure.control("seek_lands_on_requested_second", None, covered_by(tc)))
        else:
            out["controls"].append(measure.control(
                "seek_lands_on_requested_second", r[0] == 23 and raw.get("seek_landed") == 23.0,
                f"seek 23 s: screen shows {r[0]} s frame {r[1]} 0.6 s later, landed {raw.get('seek_landed')}"))
        p.check()
        out["ok"] = True
    except PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        if tc:
            tc.close()
        p.close()
        measure.pause_between()
    return out


# ---- controls --------------------------------------------------------------------------------------------------------
def run_controls(psutil) -> list[dict]:
    out = []
    idle = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil)
    out.append(measure.control("cycles_idle_process_near_0", idle["cpu_pct_of_one_core"] < 2.0,
                               f"{idle['cpu_pct_of_one_core']}% of a core, want < 2"))
    busy = measure.cpu_of(measure.helper("while True: pass"), psutil)
    out.append(measure.control("cycles_busy_loop_near_100", 90.0 <= busy["cpu_pct_of_one_core"] <= 110.0,
                               f"{busy['cpu_pct_of_one_core']}% of a core, want 90..110"))
    for bg, bars, want_none in (("black", "[]", True), ("#d4d0c8", "[]", True), ("black", measure.BARS, False)):
        kind = "colour_bars" if bars != "[]" else ("black" if bg == "black" else "flat_grey")
        proc, job = measure.helper(measure.TK_WINDOW.replace("{bg}", bg).replace("{bars}", bars))
        try:
            rect = measure.tk_rect(proc)
            got = measure.wait_picture(rect, time.perf_counter(), 3.0) if rect else "no window"
        finally:
            job.close()
        ok = (got is None) if want_none else isinstance(got, float)
        out.append(measure.control(f"detector_{kind}_window", ok, f"{'timed out' if got is None else got} on a {kind} "
                                   f"window, want {'a timeout' if want_none else 'a detection'}"))
    path = CORPUS / FILES[0]
    # black-frame flag: playing (frames shown and counted) yet the detector must find no picture
    p = ReelportPlayer(path, flags=BLACK)
    try:
        rect = p.video_rect(10.0, fit=False)
        got = measure.wait_picture(rect, time.perf_counter(), 3.0) if rect else "no window"
        raw = p.raw_stats() or {}
        out.append(measure.control("black_frame_times_out_reelport", got is None and raw.get("shown", 0) > 30,
                                   f"picture {got}, frames shown {raw.get('shown')}, want no picture and > 30 shown"))
    except PlayerError as e:
        out.append(measure.control("black_frame_times_out_reelport", False, f"player error: {e}"))
    finally:
        p.close()
        measure.pause_between()
    got = first_once(ReelportPlayer, CORPUS / "does-not-exist.mp4")
    out.append(measure.control("missing_file_fails_reelport", got.get("kind") == "player_error",
                               f"gave {got}, want a player error"))
    got = first_once(ReelportPlayer, path, flags=WARP)
    out.append(measure.control("no_hardware_decoder_fails_reelport", got.get("kind") == "player_error",
                               f"WARP device (no video decoder) gave {({k: v for k, v in got.items() if k != 'trace'})}, "
                               "want a player error (the picture comes from the hardware decoder)"))
    return out


# ---- run -------------------------------------------------------------------------------------------------------------
def verdict(ours, vlc, abs_tie: float) -> str | None:
    """Lower is better: win, tie (within 5 % or abs_tie) or lose against VLC."""
    if ours is None or vlc is None:
        return None
    if abs(ours - vlc) <= max(abs_tie, 0.05 * abs(vlc)):
        return "tie"
    return "win" if ours < vlc else "lose"


def table(results: dict) -> list[dict]:
    rows = []
    for name, entry in results["files"].items():
        vlc = entry.get("vlc", {})
        for n, e in entry.items():
            if not isinstance(e, dict) or "first_frame" not in e and "seek" not in e:
                continue
            ff, sk, st = e.get("first_frame", {}), e.get("seek", {}), e.get("steady", {})
            fr = st.get("frames") if isinstance(st.get("frames"), dict) else {}
            row = {"file": name, "player": n, "first_median_ms": ff.get("median_ms"), "first_p90_ms": ff.get("p90_ms"),
                   "seek_first_median_ms": sk.get("median_ms"), "seek_exact_median_ms": sk.get("exact_second", {}).get("median_ms"),
                   "cpu_pct_of_core": st.get("cpu_pct_of_one_core"), "private_mb": st.get("private_mb"),
                   "dropped": fr.get("dropped_or_late"), "shown": fr.get("displayed")}
            if n != "vlc" and vlc:
                vff, vsk, vst = vlc.get("first_frame", {}), vlc.get("seek", {}), vlc.get("steady", {})
                vfr = vst.get("frames") if isinstance(vst.get("frames"), dict) else {}
                row["vs_vlc"] = {
                    "first_frame": verdict(row["first_median_ms"], vff.get("median_ms"), 10),
                    "seek_first": verdict(row["seek_first_median_ms"], vsk.get("median_ms"), 10),
                    "seek_exact": verdict(row["seek_exact_median_ms"], vsk.get("exact_second", {}).get("median_ms"), 10),
                    "cpu": verdict(row["cpu_pct_of_core"], vst.get("cpu_pct_of_one_core"), 0.5),
                    "memory": verdict(row["private_mb"], vst.get("private_mb"), 5),
                    "dropped": verdict(row["dropped"], vfr.get("dropped_or_late"), 0)}
            rows.append(row)
    return rows


def run(results: dict, args, psutil) -> None:
    skip = set(filter(None, args.skip.split(",")))
    if not ReelportPlayer.exe.is_file():
        raise SystemExit(f"{ReelportPlayer.exe.relative_to(ROOT)} not built (reelport: spike/build.py)")
    files = manifest()
    results.update({
        "players": {n: {"version": players.vlc_version() if n.startswith("vlc") else players.ADAPTERS[n].version,
                        "doc": players.ADAPTERS[n].__doc__} for n in (*PLAYERS, "puretech-player", "reelport-intel")},
        "vlc_args": players.vlc_args(0)[:-2] + ["--rc-host=127.0.0.1:<free port>", "--rc-quiet"],
        "settings": {"runs": args.runs, "seconds": args.seconds, "seek_targets": measure.SEEK_TARGETS,
                     "seek": f"first picture: the screen shows a second in target - {measure.GOP + 1} .. target + 1 "
                             "(a keyframe counts); exact: the screen shows the target second",
                     "picture_rule": f"mean > {measure.BRIGHT} and std dev > {measure.SPREAD} (B, G, R samples)",
                     "order": "first frame: players take turns run by run, the order flipping each run, one untimed "
                              "launch each first; seek and steady sessions alternate per file (order flips per file)",
                     "backdrop": "a black window covers the screen behind the players for the whole run",
                     "window": "first-frame runs keep each player's own start-up window; seek, steady and clock runs "
                               "draw into 1280x720"},
        "not_included": "sound decoding: reelport M2 does not decode AAC; it plays silence on the sound device to run "
                        "its clock. VLC and puretech-player decode the AAC track (played at volume 0), so their CPU "
                        "and memory figures include sound decoding and reelport's do not.",
        "sizes_bytes": {"reelport.dll": DLL.stat().st_size,
                        "hostA folder": sum(f.stat().st_size for f in (players.SPIKE / "hostA").rglob("*") if f.is_file())},
        "cold_start": {"status": "not tested", "why": "needs the files and players out of the OS cache (reboot or "
                       "standby-list purge with administrator rights); all launches are warm"}})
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
            video = files[name]["video"]
            fps = fps_of(video)
            who = [*PLAYERS, *(["puretech-player"] if name == PTP_ONLY_ON else [])]
            order = who if index % 2 == 0 else who[::-1]
            entry = results["files"].setdefault(name, {})
            for n in who:
                entry.setdefault(n, {})
            t0 = time.perf_counter()
            print(f"{name} ({', '.join(order)})", flush=True)
            if "first" not in skip:
                got = launches(order, CORPUS / name, args.runs)
                for n in who:
                    entry[n]["first_frame"] = got[n]
                    print(f"  {n}: first frame median {got[n]['median_ms']} p90 {got[n]['p90_ms']} ms "
                          f"({got[n]['n']} ok, {got[n]['failed']} failed)", flush=True)
                measure.save(results, args.out)
            if "seek" not in skip:
                for n in order:
                    s = seek_session(players.ADAPTERS[n], CORPUS / name, video)
                    entry[n]["seek"] = s
                    print(f"  {n}: seek first picture median {s.get('median_ms')} ms, exact second median "
                          f"{s.get('exact_second', {}).get('median_ms')} ms ({s.get('n')} ok, {s.get('exact')} landed "
                          f"exact, {s.get('exact_reached')} reached) {s.get('error', '')}", flush=True)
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
            if "clock" not in skip:
                c = clock_check(CORPUS / name, video, args.seconds)
                entry["reelport"]["clock"] = c
                print(f"  reelport clock: median {c.get('median_diff_ms')} ms, worst {c.get('max_abs_diff_ms')} ms "
                      f"{c.get('error', '')}", flush=True)
            entry["wall_s"] = round(time.perf_counter() - t0, 1)
            measure.save(results, args.out)
        if "intel" not in skip:
            name = FILES[0]
            video = files[name]["video"]
            print(f"intel adapter on {name}", flush=True)
            probe = first_once(ReelportIntel, CORPUS / name)
            if not probe.get("ok"):
                results["intel"] = {"status": "not tested" if "no Intel" in str(probe.get("error")) else "FAIL",
                                    "probe": probe}
            else:
                samples = [first_once(ReelportIntel, CORPUS / name) for _ in range(5)]
                st = measure.steady(ReelportIntel, CORPUS / name, args.seconds, psutil, fps_of(video))
                results["intel"] = {"first_frame": {"samples": samples, **trace_summary(samples)}, "steady": st}
                print(f"  first frame median {results['intel']['first_frame']['median_ms']} ms, cpu "
                      f"{st.get('cpu_pct_of_one_core')}%, private {st.get('private_mb')} MB, frames {st.get('frames')}",
                      flush=True)
            measure.save(results, args.out)
    finally:
        backdrop[1].close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["frames", "run"])
    ap.add_argument("--runs", type=int, default=9)
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--skip", default="")
    ap.add_argument("--only", default="", help="run: comma list of parts of file names (1080p30, 2160p60)")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    results = json.loads(args.out.read_text("utf-8")) if args.out.is_file() else {}
    results.update({"scorecard": "M2 zero-copy playback",
                    "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "machine": measure.machine()})
    wall0 = time.perf_counter()
    if args.what == "frames":
        print("frames against FFmpeg", flush=True)
        frames(results)
    else:
        import psutil
        run(results, args, psutil)
        results["table"] = table(results)
    statuses = [c["status"] for c in results.get("controls", [])]
    statuses += [c["status"] for c in results.get("frames", {}).get("controls", [])]
    for entry in results.get("files", {}).values():
        for e in entry.values():
            if isinstance(e, dict):
                for part in ("seek", "clock"):
                    statuses += [c["status"] for c in (e.get(part) or {}).get("controls", [])] if isinstance(e.get(part), dict) else []
                fr = (e.get("steady") or {}).get("frames")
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
