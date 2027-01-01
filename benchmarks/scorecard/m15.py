"""M15: capture against VLC 3.0.24 (the copy m14.py uses). Stage 15f: cameras. Stage 15g: recording (m15_record.py;
`--stage 15g --runs 3 --seconds 60 [--webcam 10]`).

The test camera (reelport's examples/testcam.rs, a Windows 11 virtual camera) could not be loaded by Windows' camera
service from the user's folders in 15f (see work/m15/progress-15f.md), so its lines (latency, dropped and repeated
frames, A/V sync against known frames) are reported as not measured, never as wins. What is measured is on the real
webcam, timings only, numbers only: no picture or sound from it is kept, and no device name is written anywhere.

Each run starts the player in a process of its own: VLC as a user starts it (`vlc dshow://`, its default camera, the
Qt interface, default caching), reelport through m15_reelport.py (reelport.Camera in reelport's own window, the
camera by its place in reelport's list; with one camera on the PC both are the same device). Players take turns, the
first player alternating between runs, with a pause between so the camera is free.

  first      launch to the first picture in the player's video window (read with PrintWindow, the method m14.py
             uses: the window as Windows composes it, never a screen grab). A camera picture counts once the window
             is no longer black (a dark room gives a dark picture: "lit" is a mean over 6 or any sampled value over
             40, not m14's brighter rule). reelport also from the moment rp_camera_open was called (its process
             start includes Python's), and reelport's own first frame and first present (rp_camera_stats).
  steady     CPU (cycles, % of one core) and private memory of the player's processes over --seconds from 3 s in.
  reelport   from its frame log: frames, gaps (a frame's time more than 1.5 periods after the last), the time from a
             frame's own time to its present (median, 90th percentile).
  mic        reelport.Mic on the default microphone for 5 s: rate, channels, frames, glitches, the delay from a
             packet's time to its arrival, and the camera's frame delay beside it (both on the performance counter):
             the A/V offset when a host pairs sound and frames by arrival. Numbers only.

Controls (each must fail): the picture rule on a black window (no picture) and on colour bars (a picture), both
through PrintWindow on a window of our own; reelport with a camera id that doesn't exist gives an error and never a
picture; VLC with a camera name that doesn't exist (`:dshow-vdev=...`) never shows a picture in 8 s; the CPU reader on
an idle process (near 0 %) and a busy loop (near 100 %).

    python benchmarks/scorecard/m15.py --stage 15f --runs 5 --seconds 20 --out benchmarks/scorecard/results/m15-15f.json
        (about 8 minutes; the camera light comes on for each run)

Stage 15d: Chromecast, against castport's stand-in receiver (castport.testing.CastReceiver, from ..\\castport\\src) on
127.0.0.1; there is no Chromecast here. Per run, a fresh stand-in and a fresh castport.Chromecast:

  load_seen    "send" (a new Chromecast(...) and load(url): TLS, CONNECT, GET_STATUS, LAUNCH, CONNECT to the app,
               LOAD) to the stand-in logging LOAD; load_answered when load() returns with the device's status.
  reload_seen  a second load() on the open connection to the stand-in logging that LOAD.
  seek_seen    seek() to the stand-in logging SEEK; seek_round_trip when seek() returns with the new status.
               5 seeks per run (the run's median is its value); medians over --runs runs.

VLC 3.0.24 (`--sout=#chromecast --sout-chromecast-ip=127.0.0.1 --sout-chromecast-port=<stand-in>`) is NOT MEASURED:
its Chromecast output's HTTP server listened on every IPv6 address ([::]) even with --http-host=127.0.0.1 (seen at
0.31 s in the 15d probe, which stopped it at once; see work/m15/progress-15d.md), and nothing here may listen on
anything but 127.0.0.1. So no VLC run is started by this script.

Controls (each must fail): a 100 ms delay put in front of the LOAD message must show in load_seen; a stand-in told to
answer LOAD_FAILED must give no load time; a run that sends no SEEK must give no seek time.

    python benchmarks/scorecard/m15.py --stage 15d --runs 5 --out benchmarks/scorecard/results/m15-15d.json
        (under a minute)
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m14
import measure
import players

ROOT = players.ROOT
RUNNER = Path(__file__).resolve().parent / "m15_reelport.py"
REELPORT_PY = ROOT.parent / "reelport" / "python"     # the reelport package (an editable install in .venv)
WAIT = 12.0


def lit(raw: bytes | None, w: int, h: int) -> bool:
    """A camera picture: the window's middle is no longer black (mean over 6, or any sampled value over 40)."""
    if raw is None or not w or not h:
        return False
    px = bytearray()
    for row in range(h // 10, h * 9 // 10, 12):
        line = raw[row * w * 4 + w // 10 * 4:row * w * 4 + w * 9 // 10 * 4]
        px += line[0::48] + line[1::48] + line[2::48]
    return bool(px) and (statistics.fmean(px) > 6 or max(px) > 40)


def vlc_cmd(extra: list[str]) -> list[str]:
    args = [a for a in players.vlc_args(0) if not a.startswith(("--extraintf", "--rc-"))]
    return [str(players.VLC_EXE), *args, "--no-audio", "dshow://", ":dshow-adev=none", *extra]


def vlc_window(pid: int):
    for top in players.windows_of({pid}):
        for child in players.children_of(top):
            if players._class(child).startswith("VLC video output") and players.user32.IsWindowVisible(child):
                _, _, w, h = players.client_rect(child)
                if w >= 64 and h >= 64:
                    return child
    return None


def watch_first(hwnd_of, t0: float, timeout: float, alive) -> tuple[float | None, int | None]:
    """Seconds from t0 to the first lit picture in the window `hwnd_of()` finds, and the window."""
    end, cap, hwnd = t0 + timeout, None, None
    try:
        while time.perf_counter() < end and alive():
            if hwnd is None:
                hwnd = hwnd_of()
                if hwnd is not None:
                    cap = m14.CaptureClient(hwnd)
            if cap is not None:
                raw = cap.grab()
                if lit(raw, cap.w, cap.h):
                    return time.perf_counter() - t0, hwnd
            time.sleep(0.003)
        return None, hwnd
    finally:
        if cap is not None:
            cap.close()


def run_vlc(seconds: float, psutil, extra: list[str] | None = None, timeout: float = WAIT) -> dict:
    t0 = time.perf_counter()
    proc, job = players.start(vlc_cmd(extra or []), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, cwd=str(players.WORK))
    try:
        first, _ = watch_first(lambda: vlc_window(proc.pid), t0, timeout, lambda: proc.poll() is None)
        out: dict = {"first_s": None if first is None else round(first, 3)}
        if first is None or seconds <= 0:
            return out
        time.sleep(3.0)
        w = measure.Window(job.pids, psutil)
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            time.sleep(1.0)
            w.poll()
        out.update(w.result())
        return out
    finally:
        job.close()


def run_reelport(seconds: float, psutil, camera_args: list[str] | None = None, timeout: float = WAIT) -> dict:
    exe, env = players.python()
    env["PYTHONPATH"] = os.pathsep.join([str(REELPORT_PY), env.get("PYTHONPATH", "")])
    hold = seconds + 3.5 if seconds > 0 else 4.0
    t0 = time.perf_counter()
    proc, job = players.start([exe, str(RUNNER), "--seconds", str(hold), "--log", *(camera_args or [])],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                              env=env, cwd=str(ROOT))
    try:
        line = proc.stdout.readline()
        hello = json.loads(line) if line.strip() else {}
        if not hello.get("opened"):
            return {"first_s": None, "error": hello.get("error", "the runner gave nothing"), "code": hello.get("code")}
        hwnd = int(hello["hwnd"])
        first, _ = watch_first(lambda: hwnd, t0, timeout, lambda: proc.poll() is None)
        out: dict = {"first_s": None if first is None else round(first, 3),
                     "first_from_open_s": None if first is None else round(first - (hello["t_open"] - t0), 3)}
        if first is not None and seconds > 0:
            time.sleep(3.0)
            w = measure.Window(job.pids, psutil)
            end = time.perf_counter() + seconds
            while time.perf_counter() < end:
                time.sleep(1.0)
                w.poll()
            out.update(w.result())
        rest = proc.stdout.readline()
        if rest.strip():
            r = json.loads(rest)
            s = r["stats"]
            log = r.get("log", [])
            shown = [(f[2] - f[0]) * 1000 for f in log if f[2] > 0 and f[0] > 0]
            arrived = [(f[1] - f[0]) * 1000 for f in log if f[0] > 0]
            out["reelport"] = {
                "first_frame_ms": s["first_frame_ms"], "first_shown_ms": s["first_shown_ms"], "frames": s["frames"],
                "shown": s["shown"], "gaps": s["gaps"], "width": s["width"], "height": s["height"], "fps": s["fps"],
                "subtype": s["subtype"], "path": s["path"], "error": s["error"],
                "frame_to_present_ms": measure.summary(shown) if shown else None,
                "frame_to_arrival_ms": measure.summary(arrived) if arrived else None,
                "capture_after_close": r.get("capture"),
            }
        return out
    finally:
        try:
            proc.wait(hold + 10)
        except subprocess.TimeoutExpired:
            pass
        job.close()


def controls(psutil) -> list[dict]:
    out = []
    # the picture rule through PrintWindow: a black window is no picture, colour bars are
    for bg, bars, want in (("#000000", "[]", False), ("#000000", measure.BARS, True)):
        proc, job = measure.helper(measure.TK_WINDOW.format(bg=bg, bars=bars))
        try:
            hwnd = None
            end = time.perf_counter() + 10
            while hwnd is None and time.perf_counter() < end:
                hwnd = next((h for h in players.windows_of({proc.pid}) if players._title(h) == "SCORECARD-CONTROL"), None)
                time.sleep(0.05)
            time.sleep(0.6)
            got = None
            if hwnd is not None:
                cap = m14.CaptureClient(hwnd)
                got = lit(cap.grab(), cap.w, cap.h)
                cap.close()
            out.append(measure.control(f"lit on {'colour bars' if want else 'a black window'}", got is not None and got == want,
                                       f"lit={got}"))
        finally:
            job.close()
    r = run_reelport(0, psutil, ["--name-is", "no such camera"], timeout=4.0)
    out.append(measure.control("reelport with a camera that doesn't exist", r.get("first_s") is None and r.get("error") == "no such camera",
                               r.get("error")))
    r = run_vlc(0, psutil, [":dshow-vdev=no such camera 15f"], timeout=8.0)
    out.append(measure.control("VLC with a camera that doesn't exist", r.get("first_s") is None, r))
    idle = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil, 2.0)["cpu_pct_of_one_core"]
    busy = measure.cpu_of(measure.helper("import time\nt = time.time()\nwhile time.time() - t < 30: pass"), psutil, 2.0)["cpu_pct_of_one_core"]
    out.append(measure.control("CPU reader: idle near 0, busy near 100", idle < 5 and 80 < busy < 110, {"idle": idle, "busy": busy}))
    return out


def mic_numbers() -> dict:
    """The default microphone for 5 s beside the camera: numbers only (nothing captured is kept)."""
    code = ("import json, time, reelport\n"
            "cams = reelport.cameras()\n"
            "m = reelport.Mic()\n"
            "c = reelport.Camera(cams[0]['id'], flags=reelport.Camera.HIDDEN) if cams else None\n"
            "time.sleep(5)\n"
            "peaks = []\n"
            "for _ in range(10):\n"
            "    peaks.append(m.level()[0]); time.sleep(0.05)\n"
            "s = m.stats(); m.read(48000 * 20)\n"
            "log = c.log() if c else []\n"
            "cs = c.stats() if c else {}\n"
            "if c: c.close()\n"
            "m.close()\n"
            "d = sorted((f[1] - f[0]) * 1000 for f in log if f[0] > 0)\n"
            "print(json.dumps({'mic': {k: s[k] for k in ('rate', 'channels', 'bits', 'float', 'frames', 'glitches',"
            " 'overrun', 'delay_ms', 'error')}, 'peak_max': max(peaks), 'camera_frames': cs.get('frames'),"
            " 'camera_frame_delay_ms': d[len(d) // 2] if d else None, 'capture_after_close': reelport.debug_capture()}))\n")
    exe, env = players.python()
    env["PYTHONPATH"] = os.pathsep.join([str(REELPORT_PY), env.get("PYTHONPATH", "")])
    r = subprocess.run([exe, "-c", code], capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=60, check=False)
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (r.stderr or "no output").strip().splitlines()[-1:]}
    m, cd = out["mic"].get("delay_ms"), out.get("camera_frame_delay_ms")
    if m is not None and cd is not None:
        out["av_offset_ms_by_arrival"] = round(cd - m, 1)
    return out


CASTPORT_SRC = ROOT.parent / "castport" / "src"
VLC_CAST_REASON = ("not measured: VLC 3.0.24's Chromecast output listens on every IPv6 address ([::]) for its HTTP "
                   "stream even with --http-host=127.0.0.1 (15d probe: LISTEN [::]:41824 at 0.31 s, stopped at once), "
                   "and the rules allow listening on 127.0.0.1 only; it finds Cast devices by multicast mDNS on 5353 "
                   "otherwise (15a)")


def cast_run(castport, testing, certificate, url: str, *, seeks: int = 5, delay_load: float = 0.0,
             load_result: str | None = None, send_seek: bool = True) -> dict:
    """One run against a fresh stand-in: the times in ms (None when that step didn't happen)."""
    from castport import chromecast as cc_module
    out: dict = {"load_seen_ms": None, "load_answered_ms": None, "reload_seen_ms": None, "seek_seen_ms": None,
                 "seek_round_trip_ms": None, "error": None}
    real_send = cc_module.Chromecast._send

    def slow_send(self, namespace, payload, destination):
        if payload.get("type") == "LOAD":
            time.sleep(delay_load)
        return real_send(self, namespace, payload, destination)

    if delay_load:
        cc_module.Chromecast._send = slow_send
    try:
        with testing.CastReceiver(certificate=certificate, load_result=load_result, media_duration=600.0) as cast:
            def seen(name: str, after: float) -> float | None:
                call = cast.log.wait_for(lambda c: c.name == name and c.ok and c.time >= after, timeout=2.0)
                return None if call is None else (call.time - after) * 1000

            t0 = time.monotonic()
            try:
                with castport.Chromecast("127.0.0.1", cast.port, timeout=3.0) as cc:
                    cc.load(url, "video/mp4", title="15d")
                    out["load_answered_ms"] = (time.monotonic() - t0) * 1000
                    out["load_seen_ms"] = seen("media LOAD", t0)
                    t1 = time.monotonic()
                    cc.load(url, "video/mp4", title="15d again")
                    out["reload_seen_ms"] = seen("media LOAD", t1)
                    seen_ms, trip_ms = [], []
                    for i in range(seeks):
                        t2 = time.monotonic()
                        if send_seek:
                            cc.seek(30.0 + 40 * i)
                        else:
                            cc.status()
                        trip_ms.append((time.monotonic() - t2) * 1000)
                        s = seen("media SEEK", t2)
                        if s is not None:
                            seen_ms.append(s)
                    if seen_ms:
                        out["seek_seen_ms"] = statistics.median(seen_ms)
                        out["seek_round_trip_ms"] = statistics.median(trip_ms)
            except castport.CastError as e:
                out["error"] = f"{e.kind}: {e}"
            out["refused_by_stand_in"] = [f"{c.name}: {c.answer}" for c in cast.log.refused()]
    finally:
        cc_module.Chromecast._send = real_send
    for k, v in out.items():
        if isinstance(v, float):
            out[k] = round(v, 2)
    return out


def stage_15d(a) -> dict:
    import shutil
    import tempfile
    sys.path.insert(0, str(CASTPORT_SRC))
    import castport
    from castport import testing
    folder = Path(tempfile.mkdtemp(prefix="m15-15d-"))
    try:
        media = folder / "test.mp4"
        media.write_bytes(os.urandom(1 << 20))
        certificate = testing.make_self_signed(folder)
        with castport.FileServer(media, "127.0.0.1") as server:
            url = server.url
            cast_run(castport, testing, certificate, url, seeks=1)  # warm up: imports, first TLS context
            runs = []
            for i in range(a.runs):
                r = cast_run(castport, testing, certificate, url)
                runs.append(r)
                print(f"run {i + 1}: load seen {r['load_seen_ms']} ms, answered {r['load_answered_ms']} ms, reload "
                      f"{r['reload_seen_ms']} ms, seek seen {r['seek_seen_ms']} ms, round trip "
                      f"{r['seek_round_trip_ms']} ms {r['error'] or ''}", flush=True)
            controls = []
            if not a.no_controls:
                base = statistics.median(r["load_seen_ms"] for r in runs if r["load_seen_ms"] is not None)
                slow = cast_run(castport, testing, certificate, url, seeks=1, delay_load=0.1)
                controls.append(measure.control("a 100 ms delay before LOAD shows in load_seen",
                                                slow["load_seen_ms"] is not None and slow["load_seen_ms"] - base >= 95,
                                                {"base_ms": base, "delayed_ms": slow["load_seen_ms"]}))
                failed = cast_run(castport, testing, certificate, url, seeks=1, load_result="LOAD_FAILED")
                controls.append(measure.control("a stand-in answering LOAD_FAILED gives no load time",
                                                failed["load_seen_ms"] is None and failed["load_answered_ms"] is None
                                                and "load_failed" in (failed["error"] or ""), failed["error"]))
                noseek = cast_run(castport, testing, certificate, url, send_seek=False)
                controls.append(measure.control("a run that sends no SEEK gives no seek time",
                                                noseek["seek_seen_ms"] is None, noseek["seek_seen_ms"]))
    finally:
        shutil.rmtree(folder)

    def med(key: str) -> dict:
        vals = [r[key] for r in runs if r[key] is not None]
        return {"median_ms": round(statistics.median(vals), 2) if vals else None, "n": len(vals), "of": len(runs)}

    table = {"castport": {k: med(k) for k in ("load_seen_ms", "load_answered_ms", "reload_seen_ms", "seek_seen_ms",
                                              "seek_round_trip_ms")},
             "vlc": VLC_CAST_REASON}
    return {"stage": "15d", "date": time.strftime("%Y-%m-%d %H:%M"), "machine": measure.machine(),
            "vlc": players.vlc_version(), "target": "castport's stand-in Cast receiver on 127.0.0.1 (no Chromecast "
            "here: not yet tested on a real Chromecast)", "runs": runs, "table": table,
            "controls": controls if not a.no_controls else "skipped",
            "refused_by_stand_in": sorted({x for r in runs for x in r["refused_by_stand_in"]})}


def summarize(runs: list[dict], key: str) -> dict:
    vals = [r[key] for r in runs if r.get(key) is not None]
    return {"median": round(statistics.median(vals), 3) if vals else None, "n": len(vals), "of": len(runs)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="15f")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--no-controls", action="store_true")
    ap.add_argument("--sets", default="1280x720@30,1920x1080@60", help="15g: the test pattern's formats recorded")
    ap.add_argument("--webcam", type=float, default=0.0, help="15g: also record the real webcam this many seconds "
                    "(frame count and duration only; the file is deleted)")
    a = ap.parse_args()
    if a.stage == "15d":
        results = stage_15d(a)
        print(json.dumps(results["table"], indent=1), flush=True)
        if a.out:
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(json.dumps(results, indent=1), encoding="utf-8")
        return
    import psutil
    import reelport
    if a.stage == "15g":
        import m15_record
        results = {"stage": "15g", "date": time.strftime("%Y-%m-%d %H:%M"), "machine": measure.machine(),
                   "vlc": players.vlc_version(), "seconds": a.seconds, "runs": a.runs,
                   "vlc_line": "stand-in: VLC can't see reelport's test pattern as a camera (the test camera doesn't "
                               "start: 0x80070003, see m15_testcam.py), so it transcodes the same frames and tone from a lossless "
                               "file at the same bit rate; its CPU includes decoding that file",
                   **m15_record.run(a, psutil, reelport)}
        if a.webcam > 0:
            results["webcam"] = m15_record.webcam(a.webcam, psutil, reelport)
        print(json.dumps({k: v.get("median") for k, v in results["sets"].items()}, indent=1), flush=True)
        if a.out:
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(json.dumps(results, indent=1), encoding="utf-8")
        return
    cams = reelport.cameras()
    results: dict = {"stage": a.stage, "date": time.strftime("%Y-%m-%d %H:%M"), "machine": measure.machine(),
                     "cameras_listed": len(cams), "vlc": players.vlc_version(),
                     "test_camera": "not measured: Windows' camera service could not load the test camera's DLL from "
                                    "the user's folders (0x80070003); see work/m15/progress-15f.md",
                     "not_measured": ["latency (frame sent to frame on screen)", "dropped and repeated frames over 60 s against known frames",
                                      "A/V sync against a known click"]}
    if len(cams) != 1:
        print(f"{len(cams)} cameras listed: this scorecard needs exactly one (VLC takes its default)", flush=True)
        results["error"] = f"{len(cams)} cameras"
    else:
        if not a.no_controls:
            results["controls"] = controls(psutil)
        runs: dict[str, list[dict]] = {"vlc": [], "reelport": []}
        for i in range(a.runs):
            order = ["vlc", "reelport"] if i % 2 == 0 else ["reelport", "vlc"]
            for name in order:
                r = run_vlc(a.seconds, psutil) if name == "vlc" else run_reelport(a.seconds, psutil)
                runs[name].append(r)
                print(f"run {i + 1} {name}: first {r.get('first_s')} s, cpu {r.get('cpu_pct_of_one_core')} %, "
                      f"private {r.get('private_mb')} MB {r.get('error', '')}", flush=True)
                time.sleep(2.0)
        results["runs"] = runs
        results["table"] = {name: {"first_s": summarize(rs, "first_s"), "cpu_pct_of_one_core": summarize(rs, "cpu_pct_of_one_core"),
                                   "private_mb": summarize(rs, "private_mb")} for name, rs in runs.items()}
        results["table"]["reelport"]["first_from_open_s"] = summarize(runs["reelport"], "first_from_open_s")
        results["mic"] = mic_numbers()
    print(json.dumps(results.get("table"), indent=1), flush=True)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
