"""M15 15g: reelport's test camera (reelport examples/testcam.rs) as a real Windows 11 virtual camera, measured.

The camera's DLL is copied into C:\\Users\\Public\\Latheport-testcam for the run (Windows' camera service, running as
LOCAL SERVICE, can't open a DLL in the user's folders: 0x80070003 in 15f) and deleted at the end; camtool registers
it for the current user only (HKCU\\Software\\Classes\\CLSID), makes the virtual camera for this session only, and
removes both at the end. Before and after: the folder, the registry key, and the cameras with the test camera's name
(Media Foundation's list and Windows' device list); other devices are counted, never named.

The test camera sends known frames (reelport::capture::pattern: the frame number and the time it was sent, 80 bits
with a CRC) at 1280x720 NV12 30 fps. Measured:

  recording   reelport records it (m15_record_run.py, the test tone as the microphone) for --seconds; the file is read
              frame by frame (m15_record.analyse: every number once, PSNR/SSIM/VMAF against the frames sent) and the
              sound against the picture: each click (the tone's, at every whole second of the performance counter)
              against the frame beside it, by the time that frame was sent.
  on screen   reelport (m15_reelport.py, its own window) and VLC 3.0.24 (`dshow://` with :dshow-vdev=the test
              camera, its defaults otherwise: 300 ms of caching), each --seconds, --runs each, taking turns. The
              player's video window is read with PrintWindow about every 8 ms: latency (a frame's first sighting
              minus the time it was sent), frames seen, frames never seen between the first and the last (dropped by
              the player, the pipeline, or shown too briefly for the reader), frames held over 1.5 periods.
              reelport's own present log is beside its line: frames it presented that the reader never saw are the
              reader's misses (the reader's control).
  A/V sync    only in the recording: VLC can't hear the test tone (no sound device carries it), so its line is "not
              measured".

    python benchmarks/scorecard/m15_testcam.py --runs 5 --seconds 60 --out benchmarks/scorecard/results/m15-15g-testcam.json
        (about 15 minutes: 10 player runs of 60 s, a 60 s recording, the setup and the proofs)
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import winreg
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m14
import m15
import m15_record
import measure
import players

ROOT = players.ROOT
REELPORT = ROOT.parent / "reelport"
EXAMPLES = REELPORT / "target" / "release" / "examples"
PUBLIC = Path(r"C:\Users\Public\Latheport-testcam")
CLSID_KEY = r"Software\Classes\CLSID\{F10E25F1-EDE0-48CE-8A12-CB9CAE966B07}"
NAME = "Latheport test camera"
W, H, FPS = 1280, 720, 30
WRAP = 1 << 32


# ---- proof -----------------------------------------------------------------------------------------------------------
def key_there() -> bool:
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLSID_KEY))
        return True
    except OSError:
        return False


def device_list() -> dict:
    """Windows' present devices with the test camera's name (any class), and Media Foundation's cameras: how many,
    and whether the test camera is one. Other devices are counted, never named."""
    ps = ("$d = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue; "
          f"$t = @($d | Where-Object {{ $_.FriendlyName -eq '{NAME}' }}); "
          "$c = @($d | Where-Object { $_.Class -eq 'Camera' -or $_.Class -eq 'Image' }); "
          "Write-Output \"$($t.Count) $($c.Count)\"")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                         check=False).stdout.split()
    import reelport as rp
    cams = rp.cameras()
    return {"windows_devices_named_test_camera": int(out[0]) if out else None,
            "windows_camera_class_devices": int(out[1]) if len(out) > 1 else None,
            "media_foundation_cameras": len(cams),
            "media_foundation_has_test_camera": any(c["name"] == NAME for c in cams)}


def proof(when: str) -> dict:
    return {"when": when, "time": time.strftime("%H:%M:%S"), "folder_exists": PUBLIC.exists(),
            "folder_files": sorted(p.name for p in PUBLIC.iterdir()) if PUBLIC.exists() else [],
            "hkcu_clsid_key_exists": key_there(), **device_list()}


# ---- the camera ------------------------------------------------------------------------------------------------------
class TestCamera:
    def __init__(self, seconds: float):
        PUBLIC.mkdir(exist_ok=False)  # never a folder of someone else's
        shutil.copy2(EXAMPLES / "testcam.dll", PUBLIC / "testcam.dll")
        self.proc = subprocess.Popen([str(EXAMPLES / "camtool.exe"), "serve", str(PUBLIC / "testcam.dll"), "--seconds",
                                      str(seconds), "--name", NAME], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        self.ready = json.loads(line) if line.strip() else {"error": "camtool gave nothing"}
        self.removed: dict = {}

    def close(self) -> None:
        try:
            if self.proc.poll() is None:
                assert self.proc.stdin is not None
                self.proc.stdin.write("stop\n")
                self.proc.stdin.flush()
            out, err = self.proc.communicate(timeout=30)
            self.removed = {"exit": self.proc.returncode, "lines": [json.loads(x) for x in out.splitlines() if
                                                                    x.strip().startswith("{")],
                            "stderr": err.strip()[-400:]}
        except subprocess.TimeoutExpired:
            self.proc.kill()  # this process alone, by its handle
            self.removed = {"exit": None, "error": "camtool didn't stop in 30 s; killed"}
        if key_there():
            subprocess.run([str(EXAMPLES / "camtool.exe"), "unregister"], capture_output=True, check=False)
        for _ in range(20):  # the camera service may hold the DLL a moment after the camera goes
            try:
                shutil.rmtree(PUBLIC)
                break
            except OSError:
                time.sleep(0.5)


# ---- reading the screen ----------------------------------------------------------------------------------------------
def read_window(raw: bytes | None, w: int, h: int) -> tuple[int, int] | None:
    """The frame number and send time in a video window's picture (16:9, fitted), read at the cells' centres."""
    if raw is None or w < 64 or h < 36:
        return None
    x0, y0, pw, ph = m14.fitted(w, h, W / H)
    gray = bytearray(m15_record.SW * m15_record.SH)
    for r in range(m15_record.ROWS):
        y = int(y0 + (r + 0.5) / m15_record.ROWS * ph)
        gy = int((r + 0.5) / m15_record.ROWS * m15_record.SH)
        for c in range(m15_record.COLS):
            x = int(x0 + (c + 0.5) / m15_record.COLS * pw)
            gx = int((c + 0.5) / m15_record.COLS * m15_record.SW)
            gray[gy * m15_record.SW + gx] = raw[(y * w + x) * 4 + 1]  # green: the luma's nearest
    return m15_record.read_bits(bytes(gray))


def full_us(us: int, near_s: float) -> float:
    """A send time's low 32 bits of microseconds, put back on the performance counter near `near_s` (seconds)."""
    k = round((near_s * 1e6 - us) / WRAP)
    return (k * WRAP + us) / 1e6


def watch(cap, seconds: float) -> list[tuple[float, int, int]]:
    seen = []
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        raw = cap.grab()
        t = time.perf_counter()
        code = read_window(raw, cap.w, cap.h)
        if code is not None:
            seen.append((t, code[0], code[1]))
        time.sleep(0.008)  # about 100 reads a second: never a core held
    return seen


def screen_numbers(seen: list[tuple[float, int, int]], seconds: float) -> dict:
    if not seen:
        return {"reads": 0}
    first: dict[int, float] = {}
    last: dict[int, float] = {}
    lat = []
    for t, n, us in seen:
        if n not in first:
            first[n] = t
            lat.append((t - full_us(us, t)) * 1000)
        last[n] = t
    ns = sorted(first)
    held = sum(1 for n in ns if last[n] - first[n] > 1.5 / FPS)
    order = [n for _, n, _ in seen]
    backwards = sum(1 for a, b in itertools.pairwise(order) if b < a)
    return {"reads": len(seen), "reads_per_s": round(len(seen) / seconds, 1), "frames_seen": len(ns),
            "first": ns[0], "last": ns[-1], "never_seen": ns[-1] - ns[0] + 1 - len(ns), "held_over_1_5_periods": held,
            "went_back": backwards, "latency_ms": measure.summary(lat)}


def run_reelport(seconds: float, psutil) -> dict:
    exe, env = players.python()
    env["PYTHONPATH"] = os.pathsep.join([str(m15.REELPORT_PY), env.get("PYTHONPATH", "")])
    proc, job = players.start([exe, str(m15.RUNNER), "--name-is", NAME, "--width", str(W), "--height", str(H), "--fps",
                               str(FPS), "--subtype", "NV12", "--seconds", str(seconds + 5), "--log"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                              env=env, cwd=str(ROOT))
    try:
        assert proc.stdout is not None
        hello = json.loads(proc.stdout.readline() or "{}")
        if not hello.get("opened"):
            return {"error": hello.get("error", "the runner gave nothing"), "code": hello.get("code")}
        hwnd = int(hello["hwnd"])
        players.place(hwnd, 60, 60, 960, 580)
        first, _ = m15.watch_first(lambda: hwnd, time.perf_counter(), m15.WAIT, lambda: proc.poll() is None)
        if first is None:
            return {"error": "no picture"}
        time.sleep(2.0)
        cap = m14.CaptureClient(hwnd)
        try:
            seen = watch(cap, seconds)
        finally:
            cap.close()
        out = {"screen": screen_numbers(seen, seconds)}
        rest = proc.stdout.readline()
        if rest.strip():
            r = json.loads(rest)
            s = r["stats"]
            log = r.get("log", [])
            t0, t1 = (seen[0][0], seen[-1][0]) if seen else (0, 0)
            presented = [f for f in log if f[2] > 0 and t0 <= f[2] <= t1]
            out["reelport_log"] = {"frames": s["frames"], "shown": s["shown"], "gaps": s["gaps"],
                                   "presented_while_read": len(presented),
                                   "frame_to_present_ms": measure.summary([(f[2] - f[0]) * 1000 for f in log
                                                                           if f[2] > 0 and f[0] > 0])}
            seen_n = out["screen"].get("frames_seen") or 0
            out["reader_missed"] = len(presented) - seen_n  # presented while the reader read, never read
        return out
    finally:
        try:
            proc.wait(seconds + 20)
        except subprocess.TimeoutExpired:
            pass
        job.close()


def run_vlc(seconds: float, psutil) -> dict:
    t0 = time.perf_counter()
    proc, job = players.start(m15.vlc_cmd([f":dshow-vdev={NAME}", f":dshow-size={W}x{H}"]),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              cwd=str(players.WORK))
    try:
        first, hwnd = m15.watch_first(lambda: m15.vlc_window(proc.pid), t0, m15.WAIT, lambda: proc.poll() is None)
        if first is None or hwnd is None:
            return {"error": "no picture", "first_s": None}
        time.sleep(2.0)
        cap = m14.CaptureClient(hwnd)
        try:
            seen = watch(cap, seconds)
        finally:
            cap.close()
        return {"first_s": round(first, 3), "window": [cap.w, cap.h], "screen": screen_numbers(seen, seconds)}
    finally:
        job.close()


# ---- the recording ---------------------------------------------------------------------------------------------------
def sync_by_send_time(path: Path, numbers: list[tuple[int, int] | None]) -> dict:
    times = m15_record.frame_times(path)
    frames = [(t, n) for t, n in zip(times, numbers, strict=False) if n is not None]
    cl, _ = m15_record.clicks(path)
    if not frames or not cl:
        return {"pairs": 0, "clicks": len(cl)}
    now = time.perf_counter()
    offs = []
    for c in cl:
        tf, (_, us) = min(frames, key=lambda f: abs(f[0] - c))
        sent = full_us(us, now)
        s = round(sent + (c - tf))  # the whole second this click was made at
        offs.append(((c - tf) - (s - sent)) * 1000)
    return {"pairs": len(offs), "offset_ms_median": round(statistics.median(offs), 2),
            "offset_ms_min": round(min(offs), 2), "offset_ms_max": round(max(offs), 2)}


def record(seconds: float, psutil, rp, work: Path) -> dict:
    out = work / "testcam.mp4"
    r = m15_record.run_reelport(out, W, H, FPS, seconds, 0, psutil, camera=f"name:{NAME}", mic="tone")
    if out.exists():
        r["file"] = m15_record.analyse(out, W, H, FPS, rp)
        r["file"]["sync"] = sync_by_send_time(out, m15_record.read_frames(out))
        out.unlink()
    r["file_deleted"] = not out.exists()
    return r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    import psutil
    import reelport as rp
    work = Path(os.environ["TEMP"]) / "m15" / "testcam"
    work.mkdir(parents=True, exist_ok=True)
    res: dict = {"stage": "15g test camera", "date": time.strftime("%Y-%m-%d %H:%M"), "machine": measure.machine(),
                 "vlc": players.vlc_version(), "seconds": a.seconds, "runs": a.runs, "format": f"{W}x{H} NV12 {FPS}",
                 "proof": [proof("before")]}
    if PUBLIC.exists() or key_there():
        res["error"] = "the folder or the key was there before the run: left alone"
        print(json.dumps(res, indent=1))
        return 2
    cam = TestCamera(seconds=(a.runs * 2 + 2) * (a.seconds + 40) + 300)
    try:
        res["camtool_ready"] = cam.ready
        res["proof"].append(proof("camera made"))
        print("ready:", cam.ready, flush=True)
        if not cam.ready.get("ready"):
            res["error"] = "the test camera didn't start"
            return 2
        time.sleep(2.0)
        res["recording"] = record(a.seconds, psutil, rp, work)
        print("recording:", json.dumps({k: v for k, v in res["recording"].items() if k != "camera"})[:900], flush=True)
        runs: dict[str, list] = {"reelport": [], "vlc": []}
        for i in range(a.runs):
            for name in (["reelport", "vlc"] if i % 2 == 0 else ["vlc", "reelport"]):
                r = run_reelport(a.seconds, psutil) if name == "reelport" else run_vlc(a.seconds, psutil)
                runs[name].append(r)
                print(name, i, json.dumps(r)[:700], flush=True)
                time.sleep(3.0)
        res["runs"] = runs
        med = {}
        for name, rs in runs.items():
            def m(*keys, rs=rs):
                vals = []
                for r in rs:
                    v = r
                    for k in keys:
                        v = v.get(k) if isinstance(v, dict) else None
                    if isinstance(v, (int, float)):
                        vals.append(v)
                return round(statistics.median(vals), 2) if vals else None
            med[name] = {"latency_ms_median": m("screen", "latency_ms", "median_ms"),
                         "latency_ms_p90": m("screen", "latency_ms", "p90_ms"),
                         "frames_seen": m("screen", "frames_seen"), "never_seen": m("screen", "never_seen"),
                         "held_over_1_5_periods": m("screen", "held_over_1_5_periods"),
                         "went_back": m("screen", "went_back"), "reads_per_s": m("screen", "reads_per_s"),
                         "first_s": m("first_s"), "reader_missed": m("reader_missed"),
                         "failed_runs": sum(1 for r in rs if "error" in r)}
        res["median"] = med
        res["av_sync"] = {"reelport": res["recording"].get("file", {}).get("sync"),
                          "vlc": "not measured: VLC can't hear the test tone (no sound device carries it)"}
    finally:
        cam.close()
        res["camtool_removed"] = cam.removed
        res["proof"].append(proof("after"))
        shutil.rmtree(work, ignore_errors=True)
        res["scratch_deleted"] = not work.exists()
        if a.out:
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(json.dumps(measure.scrub(res), indent=1), encoding="utf-8")
        print(json.dumps({k: res.get(k) for k in ("proof", "median", "av_sync", "camtool_removed")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
