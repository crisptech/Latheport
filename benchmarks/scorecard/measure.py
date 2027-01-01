"""The M0 playback scorecard: launch to first frame, seek, CPU, private memory and dropped frames,
per corpus file and player, with the players taking turns run by run.

    python benchmarks/scorecard/measure.py [--players vlc,puretech-player] [--only h264-1080p30,...]
        [--second-only 1080p30] [--runs 7] [--seconds 30] [--out benchmarks/scorecard/results/x.json]

Needs the corpus (corpus.py) and psutil. Windows only. Every file and player gets:
  * first frame: process launch until the picture is on screen (read off the screen; testsrc2 is bright, an empty
    video area is black), warm (the file is in the disk cache; one untimed launch first), --runs launches
  * seek: commands to far apart seconds while playing, until the screen's time code shows that second
  * steady: CPU as % of one core from processor cycle counts (all processes of the player, children included) over
    --seconds of 1x playback, private memory (USS) at the end, dropped frames where the player reports them
Sound-only files get launch to "playing" (as the player reports it) and the steady numbers.
The second player in --players runs only on files matching --second-only (time budget); the JSON says what was
skipped. Controls run first and must pass for the numbers to count; see CONTROLS in the output."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import json
import os
import platform
import statistics
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import corpus
import players
from players import ADAPTERS, Job, PlayerError

ROOT = corpus.ROOT
SEEK_TARGETS = (35, 8, 52, 20, 44, 14, 27, 5)        # seconds, each far from the one before
WRONG_OFFSET = 20                                     # the wrong-target control waits for target + 20
BRIGHT = 40          # a picture: mean B, G, R above this ...
SPREAD = 40          # ... and a spread (std dev) above this, so a blank or uniformly grey window is no picture
GOP = corpus.GOP_SECONDS

# ---- CPU by cycle counts (method from puretech-player tools/cycles.py) --------------------------------------------
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.QueryProcessCycleTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint64)]
k32.QueryThreadCycleTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint64)]
k32.GetCurrentThread.restype = wintypes.HANDLE
k32.CloseHandle.argtypes = [wintypes.HANDLE]
_rate = None


def core_rate(seconds: float = 0.4) -> float:
    """Cycles per second one fully busy core is charged (measured by spinning a thread; best of 3)."""
    global _rate
    if _rate is None:
        out = []

        def spin():
            me, c0, c1 = k32.GetCurrentThread(), ctypes.c_uint64(), ctypes.c_uint64()
            k32.QueryThreadCycleTime(me, ctypes.byref(c0))
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < seconds:
                pass
            k32.QueryThreadCycleTime(me, ctypes.byref(c1))
            out.append((c1.value - c0.value) / (time.perf_counter() - t0))
        for _ in range(3):
            t = threading.Thread(target=spin)
            t.start()
            t.join()
        _rate = max(out)
    return _rate


class Cycles:
    """Cycle count of one process; keeps the last value read, so a process that ends still counts up to then."""
    def __init__(self, pid: int):
        self.handle = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        self.first = self.last = self.read()

    def read(self) -> int | None:
        value = ctypes.c_uint64()
        if not self.handle or not k32.QueryProcessCycleTime(self.handle, ctypes.byref(value)):
            return None
        return value.value

    def update(self) -> None:
        v = self.read()
        if v is not None:
            self.last = v

    def used(self) -> int:
        return (self.last - self.first) if self.first is not None and self.last is not None else 0

    def close(self) -> None:
        if self.handle:
            k32.CloseHandle(self.handle)
            self.handle = None


class Window:
    """CPU (cycles and, for reference, Windows' tick-based CPU times) and memory of a changing set of processes."""
    def __init__(self, pids_of, psutil):
        self.pids_of, self.psutil = pids_of, psutil
        self.counters: dict[int, Cycles] = {}
        self.ticks0: dict[int, float] = {}
        self.ticks1: dict[int, float] = {}
        self.t0 = time.perf_counter()
        self.poll()

    def poll(self) -> None:
        for pid in self.pids_of():
            if pid not in self.counters:
                self.counters[pid] = Cycles(pid)
                self.ticks0[pid] = self._ticks(pid) or 0.0
        for pid, c in self.counters.items():
            c.update()
            t = self._ticks(pid)
            if t is not None:
                self.ticks1[pid] = t

    def _ticks(self, pid: int) -> float | None:
        try:
            ct = self.psutil.Process(pid).cpu_times()
            return ct.user + ct.system
        except (self.psutil.Error, OSError):
            return None

    def result(self) -> dict:
        self.poll()
        seconds = time.perf_counter() - self.t0
        cycles = sum(c.used() for c in self.counters.values())
        ticks = sum(self.ticks1.get(p, t) - t for p, t in self.ticks0.items())
        uss = rss = 0
        alive = 0
        for pid in self.pids_of():
            try:
                info = self.psutil.Process(pid).memory_full_info()
            except (self.psutil.Error, OSError):
                continue
            uss += info.uss
            rss += info.rss
            alive += 1
        for c in self.counters.values():
            c.close()
        return {"seconds": round(seconds, 2), "cpu_pct_of_one_core": round(cycles / core_rate() / seconds * 100, 2),
                "cpu_pct_ticks_reference": round(ticks / seconds * 100, 2), "processes_seen": len(self.counters),
                "processes_at_end": alive, "private_mb": round(uss / 2 ** 20, 1), "rss_mb": round(rss / 2 ** 20, 1)}


# ---- screen reading (method from puretech-player tools/measure.py) ------------------------------------------------
user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wintypes.HANDLE, wintypes.DWORD]
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC,
                         ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
user32.WindowFromPoint.restype = wintypes.HWND
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


def window_at(x: int, y: int) -> tuple[int, str]:
    """The process that owns the top-level window under a screen point, and that window's class name."""
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    if not hwnd:
        return 0, ""
    root = user32.GetAncestor(hwnd, 2) or hwnd          # GA_ROOT
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(root, name, 64)
    return pid.value, name.value


class Owner:
    """Whether the windows under some screen points belong to the measured player (its process tree): checked
    before each screen read, so a read of another window (the backdrop, a dialog, a notification) is set aside as
    not tested instead of being counted against the player."""
    def __init__(self, pids, points: list[tuple[int, int]]):
        self.pids_of, self.points = pids, points
        self.pids = set(pids())
        self.foreign = 0
        self.last_foreign: str | None = None

    def ok(self) -> bool:
        for x, y in self.points:
            pid, cls = window_at(x, y)
            if pid not in self.pids:
                self.pids = set(self.pids_of())          # a process of the player started since
                if pid not in self.pids:
                    self.foreign += 1
                    self.last_foreign = f"process {pid} window class {cls!r} at ({x}, {y})"
                    return False
        return True


class BMI(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
                ("pad", wintypes.DWORD * 4)]


class Grab:
    """Copies a screen rectangle as composited (what the user sees)."""
    def __init__(self, x: int, y: int, w: int, h: int):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.screen = user32.GetDC(None)
        self.mem = gdi32.CreateCompatibleDC(self.screen)
        bmi = BMI(biSize=40, biWidth=w, biHeight=-h, biPlanes=1, biBitCount=32)
        self.bits = ctypes.c_void_p()
        self.bmp = gdi32.CreateDIBSection(self.mem, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
        gdi32.SelectObject(self.mem, self.bmp)

    def raw(self) -> bytes:
        gdi32.BitBlt(self.mem, 0, 0, self.w, self.h, self.screen, self.x, self.y, 0x00CC0020)
        return ctypes.string_at(self.bits, self.w * self.h * 4)

    def picture(self) -> tuple[float, float]:
        """Mean and standard deviation of every 24th pixel's B, G, R in the middle 80%."""
        raw, w, h = self.raw(), self.w, self.h
        px = bytearray()
        for row in range(h // 10, h * 9 // 10, 24):
            line = raw[row * w * 4 + w // 10 * 4:row * w * 4 + w * 9 // 10 * 4]
            px += line[0::96] + line[1::96] + line[2::96]
        if len(px) < 2:
            return 0.0, 0.0
        return statistics.fmean(px), statistics.pstdev(px)

    def close(self) -> None:
        gdi32.DeleteObject(self.bmp)
        gdi32.DeleteDC(self.mem)
        user32.ReleaseDC(None, self.screen)


class Timecode:
    """Reads (second, frame in second) off the screen from the corpus time code boxes. With `pids` (the player's
    process ids, a callable), read() first checks that the player's window is the one under the boxes and gives
    None when it is not (see Owner)."""
    def __init__(self, rect: tuple[int, int, int, int], video_w: int, video_h: int, pids=None):
        x, y, w, h = rect
        scale = min(w / video_w, h / video_h)
        ox, oy = x + (w - video_w * scale) / 2, y + (h - video_h * scale) / 2
        seconds, frames = corpus.code_boxes(video_w, video_h)

        def centre(b):
            bx, by, s = b
            return int(ox + (bx + s / 2) * scale), int(oy + (by + s / 2) * scale)
        self.sec = [centre(b) for b in seconds]
        self.frm = [centre(b) for b in frames]
        pts = self.sec + self.frm
        self.x0, self.y0 = min(p[0] for p in pts) - 2, min(p[1] for p in pts) - 2
        self.grab = Grab(self.x0, self.y0, max(p[0] for p in pts) - self.x0 + 3, max(p[1] for p in pts) - self.y0 + 3)
        x1, y1 = self.x0 + self.grab.w - 1, self.y0 + self.grab.h - 1
        self.owner = Owner(pids, [(self.x0, self.y0), (x1, self.y0), (self.x0, y1), (x1, y1)]) if pids else None

    def _bits(self, raw: bytes, points) -> int:
        value = 0
        for k, (x, y) in enumerate(points):
            i = ((y - self.y0) * self.grab.w + (x - self.x0)) * 4
            if raw[i] + raw[i + 1] + raw[i + 2] > 3 * 128:
                value |= 1 << k
        return value

    def read(self) -> tuple[int, int] | None:
        if self.owner and not self.owner.ok():
            return None
        raw = self.grab.raw()
        return self._bits(raw, self.sec), self._bits(raw, self.frm)

    def close(self) -> None:
        self.grab.close()


def wait_picture(rect, t0: float, timeout: float, check=None) -> float | None:
    """Seconds from t0 until the rectangle shows a picture (bright and varied, like testsrc2; not black, not one
    flat colour), or None on timeout."""
    grab = Grab(*rect)
    try:
        end = t0 + timeout
        n = 0
        while time.perf_counter() < end:
            mean, spread = grab.picture()
            if mean > BRIGHT and spread > SPREAD:
                return time.perf_counter() - t0
            n += 1
            if check and n % 50 == 0:
                check()
        return None
    finally:
        grab.close()


# ---- helpers -----------------------------------------------------------------------------------------------------
def pct(values: list[float], q: float) -> float:
    v = sorted(values)
    return v[min(len(v) - 1, round(q * (len(v) - 1)))]


def summary(ms: list[float]) -> dict:
    if not ms:
        return {"median_ms": None, "p90_ms": None, "n": 0}
    return {"median_ms": round(statistics.median(ms), 1), "p90_ms": round(pct(ms, 0.9), 1), "n": len(ms)}


def helper(code: str) -> tuple[subprocess.Popen, Job]:
    """A small Python process for a control, in its own job."""
    exe, env = players.python()
    return players.start([exe, "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, env=env)


TK_WINDOW = ("import ctypes, tkinter as tk; ctypes.windll.shcore.SetProcessDpiAwareness(2); r = tk.Tk(); "
             "r.title('SCORECARD-CONTROL'); r.geometry('640x360+100+100'); r.attributes('-topmost', True); "
             "c = tk.Canvas(r, width=640, height=360, highlightthickness=0, bg='{bg}'); c.pack(); "
             "[c.create_rectangle(i * 80, 0, i * 80 + 80, 360, fill=col, width=0) for i, col in enumerate({bars})]; "
             "r.after(15000, r.destroy); r.mainloop()")
BARS = "['#ffffff', '#ffff00', '#00ffff', '#00ff00', '#ff00ff', '#ff0000', '#0000ff', '#000000']"


def tk_rect(proc, timeout: float = 10.0):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        for hwnd in players.windows_of({proc.pid}):
            if players._title(hwnd) == "SCORECARD-CONTROL":
                time.sleep(0.5)          # drawn
                return players.client_rect(hwnd)
        time.sleep(0.01)
    return None


def pause_between() -> None:
    time.sleep(0.4)


# ---- controls ----------------------------------------------------------------------------------------------------
def control(name: str, ok: bool | None, detail) -> dict:
    status = "not tested" if ok is None else ("pass" if ok else "FAIL")
    print(f"  control {name}: {status} ({detail})", flush=True)
    return {"name": name, "status": status, "detail": detail}


def cpu_of(proc_job, psutil, seconds: float = 3.0) -> dict:
    _, job = proc_job
    try:
        time.sleep(0.5)
        w = Window(job.pids, psutil)
        time.sleep(seconds)
        return w.result()
    finally:
        job.close()


def run_controls(psutil, sound_file: Path, video_file: Path, adapters: list[str]) -> list[dict]:
    out = []
    idle = cpu_of(helper("import time; time.sleep(30)"), psutil)
    out.append(control("cycles_idle_process_near_0", idle["cpu_pct_of_one_core"] < 2.0,
                       f"{idle['cpu_pct_of_one_core']}% of a core, want < 2"))
    busy = cpu_of(helper("while True: pass"), psutil)
    out.append(control("cycles_busy_loop_near_100", 90.0 <= busy["cpu_pct_of_one_core"] <= 110.0,
                       f"{busy['cpu_pct_of_one_core']}% of a core (ticks {busy['cpu_pct_ticks_reference']}%), "
                       "want 90..110"))
    # private memory: a process that allocates and touches 200 MB reads 200 MB above an idle one
    base = cpu_of(helper("import time; time.sleep(30)"), psutil, 0.5)["private_mb"]
    alloc = cpu_of(helper("import time; b = bytearray(200 * 2 ** 20); b[::4096] = b'x' * len(b[::4096]); "
                          "time.sleep(30)"), psutil, 1.0)["private_mb"]
    out.append(control("uss_reads_200_mb_allocation", 190 <= alloc - base <= 215,
                       f"{alloc - base:.1f} MB above an idle process, want 190..215"))
    # first-frame detector: must time out on a black and on a flat light grey window, and fire on colour bars
    for bg, bars, want_none in (("black", "[]", True), ("#d4d0c8", "[]", True), ("black", BARS, False)):
        kind = "colour_bars" if bars != "[]" else ("black" if bg == "black" else "flat_grey")
        proc, job = helper(TK_WINDOW.replace("{bg}", bg).replace("{bars}", bars))
        try:
            rect = tk_rect(proc)
            got = wait_picture(rect, time.perf_counter(), 3.0) if rect else "no window"
        finally:
            job.close()
        ok = (got is None) if want_none else isinstance(got, float)
        out.append(control(f"first_frame_detector_{kind}_window", ok,
                           f"{'timed out' if got is None else got} on a {kind} window, want "
                           f"{'a timeout' if want_none else 'a detection'}"))
    for name in adapters:
        cls = ADAPTERS[name]
        # a player with no video (sound-only file): the detector must find no picture
        p = cls(sound_file)
        try:
            rect = p.video_rect(4.0)
            got = wait_picture(rect, time.perf_counter(), 3.0) if rect else None
            out.append(control(f"first_frame_times_out_{name}_sound_only", got is None,
                               f"video area {rect}, picture {got}, want neither"))
        except PlayerError as e:
            out.append(control(f"first_frame_times_out_{name}_sound_only", False, f"player error: {e}"))
        finally:
            p.close()
        # a file that does not exist must fail loudly, not read as a slow first frame
        missing = ROOT / "work" / "corpus" / "does-not-exist.mp4"
        got = first_frame_once(cls, missing)
        out.append(control(f"missing_file_fails_{name}", got.get("kind") == "player_error",
                           f"first-frame run gave {got}, want a player error (not a number, not a timeout)"))
    return out


# ---- measurements --------------------------------------------------------------------------------------------------
def first_frame_once(cls, path: Path) -> dict:
    t0 = time.perf_counter()
    p = cls(path)
    try:
        rect = p.video_rect(15.0, fit=False)
        if rect is None:
            return {"ok": False, "kind": "timeout", "error": "no video area in 15 s"}
        t = wait_picture(rect, t0, 15.0, p.check)
        if t is None:
            p.check()
            return {"ok": False, "kind": "timeout", "error": "no picture in 15 s"}
        p.check()            # an error dialog over a bright frame would not count
        return {"ok": True, "ms": round(t * 1000, 1)}
    except PlayerError as e:
        return {"ok": False, "kind": "player_error", "error": str(e), "after_ms": round((time.perf_counter() - t0) * 1000)}
    finally:
        p.close()
        pause_between()


def playing_once(cls, path: Path) -> dict:
    t0 = time.perf_counter()
    p = cls(path)
    try:
        t = p.wait_playing(15.0)
        return {"ok": True, "ms": round((t - t0) * 1000, 1)}
    except PlayerError as e:
        return {"ok": False, "error": str(e)}
    finally:
        p.close()
        pause_between()


def launches(names: list[str], path: Path, runs: int, once) -> dict:
    """runs timed launches per player, players taking turns (order flips every run), one untimed launch first.
    A failed launch is kept as a failure and measured once more (at most runs extra per player)."""
    out = {n: {"samples": [], "warmup": None} for n in names}
    for i, n in enumerate(names):
        out[n]["warmup"] = once(ADAPTERS[n], path)
    for i in range(runs):
        for n in (names if i % 2 == 0 else names[::-1]):
            out[n]["samples"].append(once(ADAPTERS[n], path))
    for n in names:
        failed = sum(not s["ok"] for s in out[n]["samples"])
        for _ in range(failed):
            out[n]["samples"].append(dict(once(ADAPTERS[n], path), retry=True))
        ms = [s["ms"] for s in out[n]["samples"] if s["ok"]]
        out[n].update(summary(ms), failed=sum(not s["ok"] for s in out[n]["samples"]))
    return out


def seek_session(cls, path: Path, video: dict) -> dict:
    p = cls(path)
    out: dict = {"samples": [], "controls": []}
    tc = None
    try:
        rect = p.video_rect(15.0)
        if rect is None or wait_picture(rect, time.perf_counter(), 15.0, p.check) is None:
            p.check()
            return {"ok": False, "error": "no picture"}
        time.sleep(1.0)
        rect = p.video_rect(2.0)
        out["video_area"] = list(rect)
        tc = Timecode(rect, video["width"], video["height"])
        # control: the time code advances with playback (1 s later reads 1 s more, give or take one)
        a = tc.read()[0]
        time.sleep(2.0)
        b = tc.read()[0]
        out["controls"].append(control("timecode_advances", 1 <= b - a <= 3, f"read {a} then {b} 2 s later"))
        for target in SEEK_TARGETS:
            p.check()
            t0 = time.perf_counter()
            p.seek(target)
            got = landed = None
            while time.perf_counter() - t0 < 10:
                s, f = tc.read()
                if target - GOP - 1 <= s <= target + 1:
                    got, landed = time.perf_counter() - t0, (s, f)
                    break
            if got is None:
                out["samples"].append({"target": target, "ok": False, "error": f"never showed {target} s in 10 s",
                                       "last_read": tc.read()[0]})
            else:
                out["samples"].append({"target": target, "ok": True, "ms": round(got * 1000, 1),
                                       "landed_second": landed[0], "landed_frame": landed[1],
                                       "exact": landed[0] == target})
            time.sleep(0.7)
        # control: waiting for the wrong second must time out (the reader does not accept anything)
        target = 30
        p.seek(target)
        t0 = time.perf_counter()
        wrong = reached = None
        while time.perf_counter() - t0 < 3:
            s, _ = tc.read()
            if s == target + WRONG_OFFSET:
                wrong = s
            if target <= s <= target + 3:
                reached = s
        out["controls"].append(control("seek_reader_rejects_wrong_target", wrong is None and reached is not None,
                                       f"seek {target}: saw {reached}, wrong {target + WRONG_OFFSET} seen={wrong}"))
        p.check()
        out["ok"] = True
    except PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        if tc:
            tc.close()
        p.close()
        pause_between()
    ms = [s["ms"] for s in out["samples"] if s.get("ok")]
    out.update(summary(ms), failed=sum(not s.get("ok") for s in out["samples"]),
               exact=sum(bool(s.get("exact")) for s in out["samples"]))
    return out


def steady(cls, path: Path, seconds: int, psutil, fps: float | None) -> dict:
    p = cls(path)
    try:
        if fps:
            rect = p.video_rect(15.0)
            if rect is None or wait_picture(rect, time.perf_counter(), 15.0, p.check) is None:
                p.check()
                return {"ok": False, "error": "no picture"}
        else:
            p.wait_playing(15.0)
        time.sleep(3.0)                                   # past start-up
        s0 = p.stats() if cls.reports_stats else None
        w = Window(p.pids, psutil)
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            time.sleep(min(1.0, max(0.0, end - time.perf_counter())))
            w.poll()
        s1 = p.stats() if cls.reports_stats else None
        out = w.result()
        p.check()
        out["ok"] = True
        if s0 and s1:
            shown = (s1["displayed"] or 0) - (s0["displayed"] or 0)
            lost = (s1["lost"] or 0) - (s0["lost"] or 0)
            out["frames"] = {"displayed": shown, "dropped_or_late": lost, "start": s0, "end": s1}
            if fps:
                want = fps * out["seconds"]
                out["frames"]["control_count_matches_clock"] = control(
                    "frame_count_matches_clock", 0.9 * want <= shown + lost <= 1.1 * want,
                    f"{shown} shown + {lost} lost over {out['seconds']} s, want about {want:.0f}")["status"]
        else:
            out["frames"] = "not reported"
        return out
    except PlayerError as e:
        return {"ok": False, "error": str(e)}
    finally:
        p.close()
        pause_between()


def decoding_diagnosis(path: Path) -> dict:
    """Which decoder VLC picks with its defaults: one extra run with a verbose log (not a timed run)."""
    log = ROOT / "work" / "logs" / f"vlc-{path.stem}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        log.unlink()
    p = players.VLC(path, ["--file-logging", f"--logfile={log}", "--log-verbose=2"])
    try:
        p.wait_playing(15.0)
        time.sleep(3.0)
    except PlayerError as e:
        return {"error": str(e)}
    finally:
        p.close()
    text = log.read_text("utf-8", "replace") if log.exists() else ""
    keys = ("using hw decoder module", "using video decoder module", "using vout display module",
            "Trying to use", "Using output format", "frame thread mode")
    lines = []
    for line in text.splitlines():
        if any(k in line for k in keys) and line.strip()[:160] not in lines:
            lines.append(line.strip()[:160])
    hw = [line for line in lines if "using hw decoder module" in line]
    return {"hardware_decoding": bool(hw), "evidence": lines[:12], "log": str(log.relative_to(ROOT))}


# ---- run ---------------------------------------------------------------------------------------------------------
def machine() -> dict:
    def ps(cmd):
        return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True,
                              text=True, check=False).stdout.strip()
    return {"cpu": ps("(Get-CimInstance Win32_Processor).Name"), "logical_cpus": os.cpu_count(),
            "ram_gb": round(int(ps("(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory") or 0) / 2 ** 30, 1),
            "gpus": [g for g in ps("(Get-CimInstance Win32_VideoController).Name").splitlines() if g],
            "os": f"Windows {platform.release()} {platform.version()}",
            "screen": [user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)],
            "core_ghz_by_cycles": round(core_rate() / 1e9, 3), "python": platform.python_version()}


def scrub(value):
    """Paths inside the project become relative; nothing in the results names the home folder."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        for root in (str(ROOT), ROOT.as_posix(), str(ROOT).replace("\\", "/")):
            value = value.replace(root, ".")
        value = value.replace(str(Path.home()), "~")
        return value
    return value


def save(results: dict, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(scrub(results), indent=1)
    if str(Path.home()).lower() in text.lower() or "c:\\\\users" in text.lower():
        raise SystemExit("refusing to write results that contain a home path")
    out.write_text(text, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--players", default="vlc,puretech-player")
    ap.add_argument("--only", default="", help="comma list of corpus names without extension (h264-1080p30, sound-mp3)")
    ap.add_argument("--second-only", default="1080p30", help="the second player runs on names containing one of these")
    ap.add_argument("--runs", type=int, default=7)
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--skip", default="", help="comma list of: controls,diagnosis,first,seek,steady")
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "baseline-vlc-3.0.24.json")
    args = ap.parse_args()
    import psutil
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    wall0 = time.perf_counter()
    names = [n for n in args.players.split(",") if n]
    skip = set(filter(None, args.skip.split(",")))
    second_only = [s for s in args.second_only.split(",") if s]
    only = set(filter(None, args.only.split(",")))
    corpus_dir = ROOT / "work" / "corpus"
    manifest = json.loads((corpus_dir / "manifest.json").read_text("utf-8"))
    files = {name: row for name, row in manifest["files"].items() if not only or name.rsplit(".", 1)[0] in only}
    vlc_ver = players.vlc_version()
    results = {
        "scorecard": "M0 playback", "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "machine": machine(),
        "players": {n: {"version": vlc_ver if n == "vlc" else ADAPTERS[n].version, "doc": ADAPTERS[n].__doc__}
                    for n in names},
        "vlc_args": players.vlc_args(0)[:-2] + ["--rc-host=127.0.0.1:<free port>", "--rc-quiet"],
        "view": {"area": list(players.VIEW), "corner": list(players.SPOT),
                 "note": "seek and steady runs draw into this area; first-frame runs keep each player's own "
                         "start-up window size (VLC 600x337 video area, puretech-player 1280x720)"},
        "ffmpeg": manifest["made_with"], "corpus": {n: {"sha256": r["sha256"], "bytes": r["bytes"]}
                                                     for n, r in files.items()},
        "settings": {"runs": args.runs, "seconds": args.seconds, "seek_targets": SEEK_TARGETS,
                     "seek_accepts": f"target - {GOP + 1} .. target + 1 s (a keyframe preview counts as arrived; "
                                     "landed_second and exact say where it landed)", "picture_rule": f"mean > {BRIGHT} and std dev > {SPREAD} (B, G, R samples)",
                     "order": "players take turns: first-frame launches alternate run by run (order flips each "
                              "run); seek sessions and steady windows alternate per file (order flips per file)"},
        "cold_start": {"status": "not tested", "why": "needs the file and player out of the OS cache (reboot or "
                       "standby-list purge); all launches here are warm"},
        "controls": [], "diagnosis": {}, "files": {}, "skipped": []}
    print("players: " + ", ".join(f"{n} {results['players'][n]['version']}" for n in names), flush=True)
    sounds = [corpus_dir / n for n, r in files.items() if "video" not in r] or [corpus_dir / "sound-mp3.mp3"]
    videos = [corpus_dir / n for n, r in files.items() if "video" in r] or [corpus_dir / "h264-1080p30.mp4"]
    if "controls" not in skip:
        print("controls", flush=True)
        results["controls"] = run_controls(psutil, sounds[0], videos[0], names)
        save(results, args.out)
    if "diagnosis" not in skip and "vlc" in names:
        print("VLC decoder per file (verbose log, untimed)", flush=True)
        for name, row in files.items():
            if "video" in row:
                d = decoding_diagnosis(corpus_dir / name)
                results["diagnosis"][name] = d
                print(f"  {name}: hardware={d.get('hardware_decoding')} {d.get('error', '')}", flush=True)
        save(results, args.out)
    for index, (name, row) in enumerate(files.items()):
        path = corpus_dir / name
        who = [n for i, n in enumerate(names) if i == 0 or any(s in name for s in second_only)]
        if "video" not in row:
            for n in [n for n in names if ADAPTERS[n].sound_only is not True]:
                if n in who:
                    who.remove(n)
                results["skipped"].append({"file": name, "player": n, "why": ADAPTERS[n].sound_only})
        for n in names:
            if n not in who and not any(s["file"] == name and s["player"] == n for s in results["skipped"]):
                results["skipped"].append({"file": name, "player": n, "why": "time budget (second player runs "
                                           f"only on {', '.join(second_only)})"})
        order = who if index % 2 == 0 else who[::-1]
        video = row.get("video")
        fps = None
        if video:
            num, _, den = video["fps"].partition("/")
            fps = float(num) / float(den or 1)
        t0 = time.perf_counter()
        print(f"{name} ({', '.join(order)})", flush=True)
        entry = {n: {"cold_start": "not tested"} for n in who}
        if "first" not in skip:
            got = launches(order, path, args.runs, first_frame_once if video else playing_once)
            for n in who:
                entry[n]["first_frame" if video else "launch_to_playing"] = got[n]
                print(f"  {n}: {'first frame' if video else 'playing'} median {got[n]['median_ms']} ms "
                      f"p90 {got[n]['p90_ms']} ms ({got[n]['n']} ok, {got[n]['failed']} failed)", flush=True)
            if not video:
                for n in who:
                    entry[n]["first_sound"] = "not measured (no reliable way to read sound output here)"
        if video and "seek" not in skip:
            for n in order:
                s = seek_session(ADAPTERS[n], path, video)
                entry[n]["seek"] = s
                print(f"  {n}: seek median {s.get('median_ms')} ms p90 {s.get('p90_ms')} ms "
                      f"({s.get('n')} ok, {s.get('failed')} failed, {s.get('exact')} exact) {s.get('error', '')}",
                      flush=True)
        elif not video:
            for n in who:
                entry[n]["seek"] = "not tested (sound only: no time code to read)"
        if "steady" not in skip:
            for n in order:
                s = steady(ADAPTERS[n], path, args.seconds, psutil, fps)
                entry[n]["steady"] = s
                frames = s.get("frames")
                drop = frames.get("dropped_or_late") if isinstance(frames, dict) else frames
                print(f"  {n}: cpu {s.get('cpu_pct_of_one_core')}% of a core (ticks {s.get('cpu_pct_ticks_reference')}"
                      f"%), private {s.get('private_mb')} MB, dropped {drop} {s.get('error', '')}", flush=True)
        entry["wall_s"] = round(time.perf_counter() - t0, 1)
        results["files"][name] = entry
        results["wall_s"] = round(time.perf_counter() - wall0, 1)
        save(results, args.out)
    statuses = [c["status"] for c in results["controls"]]
    for entry in results["files"].values():
        for n, e in entry.items():
            if isinstance(e, dict):
                for c in (e.get("seek") or {}).get("controls", []) if isinstance(e.get("seek"), dict) else []:
                    statuses.append(c["status"])
                fr = (e.get("steady") or {}).get("frames")
                if isinstance(fr, dict) and "control_count_matches_clock" in fr:
                    statuses.append(fr["control_count_matches_clock"])
    results["controls_summary"] = {s: statuses.count(s) for s in ("pass", "FAIL", "not tested")}
    results["wall_s"] = round(time.perf_counter() - wall0, 1)
    save(results, args.out)
    print(f"controls: {results['controls_summary']}")
    print(f"wrote {args.out.name} in {results['wall_s'] / 60:.1f} min")


if __name__ == "__main__":
    main()
