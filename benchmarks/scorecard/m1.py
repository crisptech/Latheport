"""M1 start-up spike: launch to first frame of reelport's two hosts against VLC, the three taking turns.

    python benchmarks/scorecard/m1.py frames      (the spike's raw first frames, into work/corpus)
    python benchmarks/scorecard/m1.py run [--runs 9] [--exp-runs 9] [--probe-runs 5]
        [--skip controls,experiments,main,probe] [--out benchmarks/scorecard/results/m1-startup.json]

The spike reads its first frame from <stem>.first.nv12 next to the video (made by `frames` with FFmpeg):
demuxing and decoding are NOT in these numbers. First frame is read off the screen as in measure.py (warm,
one untimed launch per player first). Hosts (players.py): reelport-a (PyInstaller + PySide6), reelport-b
(native exe). Each reelport launch also gives its start-up trace (ms since process creation).

  controls     the detector times out on black, flat grey and a reelport black frame; fires on colour bars; the
               time code and the pixels on screen are the file's first frame (and a frame at 5 s reads as 5 s);
               a missing frame file is a player error; the trace's first present comes before the screen read
  experiments  Direct3D start-up variants (rp_quickstart flags) on host B, taking turns
  main         VLC, host A and host B on each file, taking turns run by run (order rotates)
  probe        host A: the video window answers messages, moves, Space, resize and Esc while Python loads"""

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
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import measure
import players
from players import VLC, PlayerError, Reelport, ReelportNative, ReelportPy, filetime_now

ROOT = players.ROOT
CORPUS = ROOT / "work" / "corpus"
FILES = ("h264-1080p30.mp4", "hevc-2160p60.mkv")
GATE = 0.7
MAIN = {"vlc": VLC, "reelport-a": ReelportPy, "reelport-b": ReelportNative}
MOMENTS = ("dll entered", "window created", "window shown", "device start", "d3d11.dll loaded", "device ready",
           "frame read", "frame uploaded", "swap chain ready", "first present returned", "Qt attached",
           "controls shown")
EXPERIMENTS = {  # rp_quickstart flags (reelport/src/lib.rs, mod flags)
    "default (device and window in parallel)": 0,
    "device after window shown (sequential)": 2,
    "window after device ready (device first)": 512,
    "show window after first present": 4,
    "no VIDEO_SUPPORT flag": 8,
    # flag 16 meant SINGLETHREADED + PREVENT_INTERNAL_THREADING in M1; since M2 that is the default and 16
    # turns the driver's worker threads back on (results/m1-startup.json keeps the M1 meaning)
    "driver worker threads on (M2 meaning of flag 16)": 16,
    "feature level 11_0 only": 32,
    "explicit adapter (DXGI factory first)": 64,
    "WARP (software, no GPU driver)": 128,
    "WS_EX_NOREDIRECTIONBITMAP": 256,
}
BLACK = 1
BACKDROP = ("import ctypes, tkinter as tk; ctypes.windll.shcore.SetProcessDpiAwareness(2); r = tk.Tk(); "
            "r.overrideredirect(True); r.configure(bg='black'); "
            "r.geometry(f'{r.winfo_screenwidth()}x{r.winfo_screenheight()}+0+0'); r.after(1800000, r.destroy); "
            "r.mainloop()")

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT,
                                       wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wintypes.UINT]


def manifest() -> dict:
    return json.loads((CORPUS / "manifest.json").read_text("utf-8"))["files"]


# ---- frames ------------------------------------------------------------------------------------------------------
def raw_name(video: str, kind: str) -> Path:
    return CORPUS / f"{Path(video).stem}.{kind}.nv12"


def make_frames() -> None:
    files = manifest()
    for name in FILES:
        v = files[name]["video"]
        w, h = v["width"], v["height"]
        for kind, ss in (("first", None), ("at5s", 5)):
            cmd = ["ffmpeg", "-v", "error", *(["-ss", str(ss)] if ss else []), "-i", str(CORPUS / name),
                   "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "nv12", "-"]
            data = subprocess.run(cmd, capture_output=True, check=True).stdout
            if len(data) != w * h * 3 // 2:
                raise SystemExit(f"{name}: FFmpeg gave {len(data)} bytes, want {w * h * 3 // 2}")
            head = b"RPF1" + w.to_bytes(4, "little") + h.to_bytes(4, "little") + b"NV12"
            out = raw_name(name, kind)
            out.write_bytes(head + data)
            print(f"{out.name}: {w}x{h} NV12, {out.stat().st_size} bytes")


def reference(video: str, at: float | None, w: int, h: int) -> bytes:
    """The frame as FFmpeg shows it scaled to w x h (BGRA; BT.709 limited range, bilinear, like the shader)."""
    cmd = ["ffmpeg", "-v", "error", *(["-ss", str(at)] if at else []), "-i", str(CORPUS / video), "-frames:v", "1",
           "-vf", f"scale={w}:{h}:flags=bilinear:in_color_matrix=bt709:in_range=tv,format=bgra",
           "-f", "rawvideo", "-"]
    return subprocess.run(cmd, capture_output=True, check=True).stdout


def fit(fw: int, fh: int, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
    """Where the picture sits in a client area (same rule as reelport's frame::fit)."""
    scale = min(w / fw, h / fh)
    pw, ph = round(fw * scale), round(fh * scale)
    return x + (w - pw) // 2, y + (h - ph) // 2, pw, ph


def mean_diff(a: bytes, b: bytes, w: int, h: int, step: int = 5) -> float:
    total = n = 0
    for row in range(2, h - 2, step):
        base = row * w * 4
        for col in range(2, w - 2, step):
            i = base + col * 4
            total += abs(a[i] - b[i]) + abs(a[i + 1] - b[i + 1]) + abs(a[i + 2] - b[i + 2])
            n += 3
    return total / n if n else 0.0


# ---- one launch --------------------------------------------------------------------------------------------------
def launch(cls, video: str, flags: int = 0, raw: Path | None = None, pixels: bool = False,
           timeout: float = 15.0) -> dict:
    """One timed launch: ms from launch until the picture is on screen, plus (reelport) the trace."""
    v = manifest()[video]["video"]
    kw = {"flags": flags, "raw": raw} if issubclass(cls, Reelport) else {}
    t0p, t0f = time.perf_counter(), filetime_now()
    p = cls(CORPUS / video, **kw)
    try:
        rect = p.video_rect(timeout, fit=False)
        if rect is None:
            return {"ok": False, "kind": "timeout", "error": f"no video area in {timeout:.0f} s"}
        t = measure.wait_picture(rect, t0p, timeout, p.check)
        if t is None:
            p.check()
            return {"ok": False, "kind": "timeout", "error": f"no picture in {timeout:.0f} s",
                    **({"trace": moments(p)} if isinstance(p, Reelport) else {})}
        out = {"ok": True, "ms": round(t * 1000, 1), "video_area": list(rect)}
        tc = measure.Timecode(rect, v["width"], v["height"])
        try:
            out["timecode"] = list(tc.read())
        finally:
            tc.close()
        if pixels:
            x, y, w, h = fit(v["width"], v["height"], *rect)
            grab = measure.Grab(x, y, w, h)
            try:
                out["screen"] = grab.raw()
            finally:
                grab.close()
            out["picture_area"] = [x, y, w, h]
        if isinstance(p, Reelport):
            created = p.created()
            out["spawn_ms"] = round((created - t0f) / 1e4, 2) if created else None
            if created:
                out["screen_since_create_ms"] = round(t * 1000 - out["spawn_ms"], 1)
            p.wait_moment("controls shown" if isinstance(p, ReelportPy) and not flags else "first present returned",
                          10.0)
            out["trace"] = moments(p)
        p.check()
        return out
    except PlayerError as e:
        return {"ok": False, "kind": "player_error", "error": str(e), "after_ms": round((time.perf_counter() - t0p) * 1000)}
    finally:
        p.close()
        measure.pause_between()


def moments(p: Reelport) -> dict:
    out: dict = {}
    for ms, name in p.trace():
        out.setdefault(name, ms)
    return out


def summary(samples: list[dict]) -> dict:
    ms = [s["ms"] for s in samples if s.get("ok")]
    out = measure.summary(ms)
    out["failed"] = sum(not s.get("ok") for s in samples)
    for key in MOMENTS:
        vals = [s["trace"][key] for s in samples if s.get("ok") and key in s.get("trace", {})]
        if vals:
            out.setdefault("trace_median_ms", {})[key] = round(statistics.median(vals), 1)
    dev = [s["trace"]["device ready"] - s["trace"]["device start"] for s in samples
           if s.get("ok") and {"device ready", "device start"} <= set(s.get("trace", {}))]
    if dev:
        out["device_create_median_ms"] = round(statistics.median(dev), 1)
    lag = [s["screen_since_create_ms"] - s["trace"]["first present returned"] for s in samples
           if s.get("ok") and "screen_since_create_ms" in s and "first present returned" in s.get("trace", {})]
    if lag:
        out["screen_after_present_median_ms"] = round(statistics.median(lag), 1)
    return out


# ---- controls ----------------------------------------------------------------------------------------------------
def control(name: str, ok: bool | None, detail) -> dict:
    return measure.control(name, ok, detail)


def run_controls() -> list[dict]:
    out = []
    for bg, bars, want_none in (("black", "[]", True), ("#d4d0c8", "[]", True), ("black", measure.BARS, False)):
        kind = "colour_bars" if bars != "[]" else ("black" if bg == "black" else "flat_grey")
        proc, job = measure.helper(measure.TK_WINDOW.replace("{bg}", bg).replace("{bars}", bars))
        try:
            rect = measure.tk_rect(proc)
            got = measure.wait_picture(rect, time.perf_counter(), 3.0) if rect else "no window"
        finally:
            job.close()
        ok = (got is None) if want_none else isinstance(got, float)
        out.append(control(f"detector_{kind}_window", ok, f"{'timed out' if got is None else got} on a {kind} "
                           f"window, want {'a timeout' if want_none else 'a detection'}"))
    video = FILES[0]
    for cls in (ReelportNative, ReelportPy):
        # the black-frame flag: the frame is presented (trace says so) yet the detector must time out
        p = cls(CORPUS / video, flags=BLACK)
        try:
            rect = p.video_rect(10.0, fit=False)
            got = measure.wait_picture(rect, time.perf_counter(), 3.0) if rect else "no window"
            presented = p.wait_moment("first present returned", 5.0)
            out.append(control(f"black_frame_times_out_{cls.name}", got is None and presented is not None,
                               f"picture {got}, first present at {presented} ms, want no picture and a present"))
        except PlayerError as e:
            out.append(control(f"black_frame_times_out_{cls.name}", False, f"player error: {e}"))
        finally:
            p.close()
            measure.pause_between()
        # a missing frame file must be a player error, not a number and not a timeout
        missing = CORPUS / "does-not-exist.nv12"
        got = launch(cls, video, raw=missing, timeout=8.0)
        out.append(control(f"missing_frame_fails_{cls.name}", got.get("kind") == "player_error",
                           f"gave {({k: v for k, v in got.items() if k != 'trace'})}, want a player error"))
    for video in FILES:
        v = manifest()[video]["video"]
        right = launch(ReelportNative, video, pixels=True)
        wrong = launch(ReelportNative, video, raw=raw_name(video, "at5s"), pixels=True)
        if not (right.get("ok") and wrong.get("ok")):
            out.append(control(f"first_frame_is_the_file_s_{video}", False, f"launch failed: {right} / {wrong}"))
            continue
        _, _, pw, ph = right["picture_area"]
        ref0, ref5 = reference(video, None, pw, ph), reference(video, 5, pw, ph)
        d00 = mean_diff(right["screen"], ref0, pw, ph)
        d05 = mean_diff(right["screen"], ref5, pw, ph)
        d50 = mean_diff(wrong["screen"], ref0, pw, ph)
        d55 = mean_diff(wrong["screen"], ref5, pw, ph)
        out.append(control(f"timecode_reads_first_frame_{video}", right["timecode"] == [0, 0],
                           f"read {right['timecode']} from the first frame, want [0, 0]"))
        out.append(control(f"timecode_reads_5s_frame_{video}", wrong["timecode"][0] == 5,
                           f"read {wrong['timecode']} from the frame at 5 s, want second 5 (the reader can fail)"))
        out.append(control(f"pixels_match_first_frame_{video}", d00 < d05 / 2,
                           f"screen vs FFmpeg's first frame {d00:.1f}, vs its 5 s frame {d05:.1f} (mean abs diff "
                           f"per channel, {pw}x{ph}); want the first well below the second"))
        out.append(control(f"pixels_tell_the_5s_frame_{video}", d55 < d50 / 2,
                           f"5 s raw on screen vs FFmpeg's 5 s frame {d55:.1f}, vs its first frame {d50:.1f}; "
                           "want the first well below the second (the comparison can fail)"))
        print(f"  ({v['width']}x{v['height']} shown at {pw}x{ph})", flush=True)
    return out


def sample_controls(entry: dict) -> list[dict]:
    """Per-sample checks of the main run: reelport's time code and trace."""
    out = []
    for name, part in entry.items():
        samples = [s for s in part["samples"] if s.get("ok")]
        if not samples:
            continue
        bad_tc = [s["timecode"] for s in samples if s.get("timecode") != [0, 0]]
        out.append(control(f"timecode_first_frame_{name}", not bad_tc,
                           f"{len(samples) - len(bad_tc)}/{len(samples)} samples read [0, 0]; others {bad_tc[:4]}"))
        if name == "vlc":
            continue
        lags = [s["screen_since_create_ms"] - s["trace"].get("first present returned", float("nan"))
                for s in samples if "screen_since_create_ms" in s]
        good = [x for x in lags if 0 < x <= 100]
        out.append(control(f"trace_present_before_screen_{name}", len(good) == len(samples),
                           f"{len(good)}/{len(samples)} samples with screen read 0..100 ms after the first "
                           f"present returned (lags {sorted(round(x, 1) for x in lags)[:3]} .. "
                           f"{sorted(round(x, 1) for x in lags)[-2:]})"))
    return out


# ---- runs ----------------------------------------------------------------------------------------------------------
def strip(sample: dict) -> dict:
    return {k: v for k, v in sample.items() if k != "screen"}


def experiments(runs: int, video: str) -> dict:
    out = {name: {"flags": f, "samples": []} for name, f in EXPERIMENTS.items()}
    names = list(EXPERIMENTS)
    for name in names:                      # untimed first launch of each
        launch(ReelportNative, video, EXPERIMENTS[name])
    for i in range(runs):
        order = names if i % 2 == 0 else names[::-1]
        for name in order:
            out[name]["samples"].append(launch(ReelportNative, video, EXPERIMENTS[name]))
        print(f"  experiments run {i + 1}/{runs}", flush=True)
    for name in names:
        out[name].update(summary(out[name]["samples"]))
        s = out[name]
        print(f"  {name}: screen {s['median_ms']} ms, device {s.get('device_create_median_ms')} ms, present "
              f"{s.get('trace_median_ms', {}).get('first present returned')} ms ({s['failed']} failed)", flush=True)
    return out


def main_runs(runs: int, video: str) -> dict:
    names = list(MAIN)
    orders = list(itertools.permutations(names))
    out = {n: {"samples": []} for n in names}
    for n in names:
        out[n]["warmup"] = strip(launch(MAIN[n], video))
    for i in range(runs):
        for n in orders[i % len(orders)]:
            out[n]["samples"].append(launch(MAIN[n], video))
    for n in names:
        failed = sum(not s["ok"] for s in out[n]["samples"])
        for _ in range(failed):              # a failure stays a failure; measured once more
            out[n]["samples"].append(dict(launch(MAIN[n], video), retry=True))
        out[n].update(summary(out[n]["samples"]))
    vlc = out["vlc"]["median_ms"]
    for n in names:
        med = out[n]["median_ms"]
        out[n]["ratio_to_vlc"] = round(med / vlc, 3) if med and vlc else None
        out[n]["gate"] = None if n == "vlc" or out[n]["ratio_to_vlc"] is None else \
            ("pass" if out[n]["ratio_to_vlc"] <= GATE else "fail")
        print(f"  {n}: median {med} ms p90 {out[n]['p90_ms']} ms ratio {out[n]['ratio_to_vlc']} "
              f"{out[n]['gate'] or ''} ({out[n]['n']} ok, {out[n]['failed']} failed)", flush=True)
    return out


def probe(runs: int, video: str, busy_ms: int) -> dict:
    """Host A, its main thread busy for busy_ms right after rp_quickstart (0: a normal start): WM_NULL round trips
    and SetWindowPos moves (both answered by the video window's own thread), a Space posted as soon as the
    window is up and a resize once the first frame is up (their trace times show when they were handled and
    redrawn), then,
    with the controls up, Esc (does the whole app close?)."""
    samples = []
    for _ in range(runs):
        t0p, t0f = time.perf_counter(), filetime_now()
        p = ReelportPy(CORPUS / video, extra=["--busy", str(busy_ms)] if busy_ms else None)
        s: dict = {"pings": [], "moves": []}
        try:
            rect = p.video_rect(15.0, fit=False)
            created = p.created()
            if rect is None or not created:
                samples.append({"ok": False, "error": "no window"})
                continue
            hwnd = p.hwnd
            x, y, w, h = players.window_rect(hwnd)
            since = (t0f - created) / 1e4         # perf offset -> ms since process creation

            def now_ms(since=since, t0p=t0p):
                return since + (time.perf_counter() - t0p) * 1000
            s["space_posted_ms"] = round(now_ms(), 1)
            user32.PostMessageW(hwnd, 0x0100, 0x20, 0)
            resize_at, k = None, 0
            end = time.perf_counter() + 10 + busy_ms / 1000
            while time.perf_counter() < end and p.alive() and \
                    (p.moment("controls shown") is None or p.moment("first present returned") is None):
                t = now_ms()
                res = ctypes.c_size_t()
                ok = user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0, 2000, ctypes.byref(res))
                s["pings"].append([round(t, 1), round(now_ms() - t, 2), bool(ok)])
                if k % 4 == 0:
                    t = now_ms()
                    user32.SetWindowPos(hwnd, None, x + (k // 4) % 2, y, 0, 0, 0x0001 | 0x0004 | 0x0010)
                    s["moves"].append([round(t, 1), round(now_ms() - t, 2)])
                if resize_at is None and k % 4 == 2 and p.moment("first present returned") is not None:
                    resize_at = now_ms()
                    user32.SetWindowPos(hwnd, None, x, y, w + 160, h + 90, 0x0004 | 0x0010)
                k += 1
                time.sleep(0.005)
            time.sleep(0.3)
            tr = moments(p)
            s["trace"] = tr
            s["resize_ms"] = round(resize_at, 1) if resize_at else None
            s["space_handled_ms"] = tr.get("space")
            s["redrawn_ms"] = next((ms for n, ms in tr.items() if n.startswith("redrawn")), None)
            t = time.perf_counter()
            user32.PostMessageW(hwnd, 0x0100, 0x1B, 0)
            try:
                p.proc.wait(5)
                s["esc_to_exit_ms"] = round((time.perf_counter() - t) * 1000, 1)
            except subprocess.TimeoutExpired:
                s["esc_to_exit_ms"] = None
            s["exit_code"] = p.proc.returncode
            s["ok"] = True
        except PlayerError as e:
            s.update(ok=False, error=str(e))
        finally:
            p.close()
            measure.pause_between()
        samples.append(s)
    out: dict = {"busy_ms": busy_ms, "samples": samples}
    ok = [s for s in samples if s.get("ok")]
    if ok:
        def pings(s, lo, hi):
            return [d for t, d, _ in s["pings"] if lo <= t < hi]

        def busy_window(s):              # while the host's main thread is busy or still importing Qt
            tr = s["trace"]
            return (tr.get("window shown", 0), tr.get("busy end", tr.get("Qt attached", 1e9)) if busy_ms
                    else tr.get("Qt attached", 1e9))
        stuck = [d for s in ok for d in pings(s, *busy_window(s))]
        before = [d for s in ok for d in pings(s, 0, s["trace"].get("first present returned", 1e9))]
        moves = [d for s in ok for t, d in s["moves"] if busy_window(s)[0] <= t < busy_window(s)[1]]
        out.update({
            "pings": sum(len(s["pings"]) for s in ok), "pings_failed": sum(not g for s in ok for *_, g in s["pings"]),
            "ping_ms_while_host_busy_or_importing": {"median": med(stuck), "max": max(stuck, default=None),
                                                     "n": len(stuck)},
            "ping_ms_before_first_present": {"median": med(before), "max": max(before, default=None), "n": len(before)},
            "move_ms_while_host_busy_or_importing": {"median": med(moves), "max": max(moves, default=None),
                                                     "n": len(moves)},
            "space_lag_ms": [round(s["space_handled_ms"] - s["space_posted_ms"], 1) for s in ok
                             if s.get("space_handled_ms") is not None],
            "space_handled_while_host_busy": sum(1 for s in ok if s.get("space_handled_ms") is not None and
                                                 busy_window(s)[0] <= s["space_handled_ms"] < busy_window(s)[1]),
            "redrawn_after_resize_ms": [round(s["redrawn_ms"] - s["resize_ms"], 1) for s in ok
                                        if s.get("redrawn_ms") is not None and s.get("resize_ms")],
            "redrawn_while_host_busy": sum(1 for s in ok if s.get("redrawn_ms") is not None and
                                           s["redrawn_ms"] < busy_window(s)[1]),
            "esc_to_exit_ms": [s.get("esc_to_exit_ms") for s in ok],
            "exit_codes": [s.get("exit_code") for s in ok], "runs_ok": len(ok)})
    print(f"  probe busy={busy_ms}: {json.dumps({k: v for k, v in out.items() if k != 'samples'})}", flush=True)
    return out


def med(v):
    return round(statistics.median(v), 2) if v else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["frames", "run"])
    ap.add_argument("--runs", type=int, default=9)
    ap.add_argument("--exp-runs", type=int, default=9)
    ap.add_argument("--probe-runs", type=int, default=5)
    ap.add_argument("--skip", default="")
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m1-startup.json")
    args = ap.parse_args()
    if args.what == "frames":
        make_frames()
        return
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    skip = set(filter(None, args.skip.split(",")))
    for cls in (ReelportPy, ReelportNative):
        if not cls.exe.is_file():
            raise SystemExit(f"{cls.name}: {cls.exe.relative_to(ROOT)} not built (reelport: spike/build.py)")
    for name in FILES:
        if not raw_name(name, "first").is_file():
            raise SystemExit(f"{raw_name(name, 'first').name} missing: run `m1.py frames` first")
    wall0 = time.perf_counter()
    sizes = {"reelport.dll": (players.SPIKE / "hostB" / "reelport.dll").stat().st_size,
             "reelport-host.exe": ReelportNative.exe.stat().st_size,
             "hostA folder": sum(f.stat().st_size for f in (players.SPIKE / "hostA").rglob("*") if f.is_file())}
    results = {
        "scorecard": "M1 start-up spike", "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "machine": measure.machine(), "players": {n: {"version": players.vlc_version() if n == "vlc" else c.version,
                                                      "doc": c.__doc__} for n, c in MAIN.items()},
        "not_included": "demuxing and decoding: the spike's first frame is read from a raw NV12 file "
                        "(<stem>.first.nv12) made with FFmpeg",
        "gate": f"first-frame median <= {GATE} x VLC's on the same file, taking turns",
        "settings": {"runs": args.runs, "exp_runs": args.exp_runs, "probe_runs": args.probe_runs,
                     "picture_rule": f"mean > {measure.BRIGHT} and std dev > {measure.SPREAD} (B, G, R samples)",
                     "order": "main: VLC, host A, host B take turns run by run, the order rotating through all six "
                              "permutations; experiments: variants take turns, order flipping each run; one untimed "
                              "launch of each first",
                     "window": "first-frame runs keep each player's own start-up window (video_area per sample)",
                     "backdrop": "a black window covers the screen behind the players for the whole run, so a "
                                 "window that is up but not yet drawn cannot show bright desktop content to the "
                                 "detector"},
        "sizes_bytes": sizes,
        "cold_start": {"status": "not tested", "why": "needs the files and players out of the OS cache (reboot or "
                       "standby-list purge, which needs administrator rights); all launches here are warm"},
        "controls": [], "experiments": {}, "files": {}, "probe": {}}
    backdrop = measure.helper(BACKDROP)
    time.sleep(1.0)
    if "controls" not in skip:
        print("controls", flush=True)
        results["controls"] = run_controls()
        measure.save(results, args.out)
    if "experiments" not in skip:
        print(f"experiments on {FILES[0]} (host B)", flush=True)
        results["experiments"] = {"file": FILES[0], "variants": experiments(args.exp_runs, FILES[0])}
        for e in results["experiments"]["variants"].values():
            e["samples"] = [strip(s) for s in e["samples"]]
        measure.save(results, args.out)
    if "main" not in skip:
        for video in FILES:
            print(f"{video}: {', '.join(MAIN)} taking turns", flush=True)
            entry = main_runs(args.runs, video)
            results["controls"] += sample_controls(entry)
            for part in entry.values():
                part["samples"] = [strip(s) for s in part["samples"]]
            results["files"][video] = entry
            measure.save(results, args.out)
    if "probe" not in skip:
        print(f"probe (host A on {FILES[0]})", flush=True)
        results["probe"] = {"normal": probe(args.probe_runs, FILES[0], 0),
                            "busy_1000_ms": probe(args.probe_runs, FILES[0], 1000)}
    backdrop[1].close()
    statuses = [c["status"] for c in results["controls"]]
    results["controls_summary"] = {s: statuses.count(s) for s in ("pass", "FAIL", "not tested")}
    results["wall_s"] = round(time.perf_counter() - wall0, 1)
    measure.save(results, args.out)
    print(f"controls: {results['controls_summary']}")
    print(f"wrote {args.out.name} in {results['wall_s'] / 60:.1f} min")


if __name__ == "__main__":
    main()
