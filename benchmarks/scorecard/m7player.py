"""M7 stage 7a scorecard: Latheport's player window (the built Latheport.exe, opened with one file the way a double
click opens it) against VLC 3.0.24.

    python benchmarks/scorecard/m7player.py [--exe work/m7/stage7a/build/dist/Latheport/Latheport.exe]
        [--runs 5] [--cold-runs 3] [--seconds 15] [--rounds 2] [--skip controls,warm,cold,steady]
        [--peek] [--out benchmarks/scorecard/results/m7a-player.json]

Per file (H.264 1080p30, HEVC 2160p60, an MP3 with a front cover), the two players taking turns:
  * first picture: process start until the picture is on the screen (videos: the video area shows the frame;
    the song: the middle of the window shows the cover), warm (files in the disk cache, one untimed launch first)
  * controls: process start until the controls are on the screen (Latheport: its control bar is visible and has
    painted; VLC: its main window, which carries its controls, is visible)
  * cold: the same two timings from a fresh copy of the player's folder and of the file, made with robocopy /J
    (unbuffered, so the copy is not in the disk cache). Controls first: 4 KB reads spread over such a copy take the
    disk's time (as FILE_FLAG_NO_BUFFERING reads do) the first time and the cache's the second, and a plain buffered
    copy reads as cached (the probe can fail). If they fail, the cold rows are "not tested", never passed.
  * gate: Latheport's median first picture at most 0.7 of VLC's, warm and cold
  * a plain black window (Backdrop) lies over the main screen under the players, raised before every launch, so
    whatever the user has on screen is never taken for a player's picture; a control checks it reads flat
  * steady: CPU as % of one core by processor cycle counts and private memory (USS) while playing
Latheport is started as "Latheport.exe <file>", as Explorer starts it on a double click. Its settings key is the
user's own: the caller saves HKCU before the run, sets the player to muted (VLC runs with --gain=0) and restores
it after (work/m7/stage7a/hkcu.ps1). Every Latheport window is closed with WM_CLOSE and its exit code is kept.
--peek only shows both players once per file and saves pictures of their windows."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import os
import random
import shutil
import statistics
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import measure
import players
from players import RP_CLASS, PlayerError, windows_of

ROOT = players.ROOT
WORK = players.WORK
STAGE = WORK / "m7" / "stage7a"
EXE = STAGE / "build" / "dist" / "Latheport" / "Latheport.exe"
FILES = {"h264-1080p30": WORK / "corpus" / "h264-1080p30.mp4", "hevc-2160p60": WORK / "corpus" / "hevc-2160p60.mkv",
         "mp3-cover": STAGE / "media" / "song-cover.mp3"}
COLD = STAGE / "cold"
user32 = ctypes.WinDLL("user32")
user32.GetWindow.restype = wintypes.HWND
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
WM_CLOSE = 0x0010
TOPMOST_FLAGS = 0x0001 | 0x0002 | 0x0010 | 0x0040  # NOSIZE, NOMOVE, NOACTIVATE, SHOWWINDOW


BACKDROP_CODE = r'''
import ctypes, tkinter as tk
ctypes.windll.shcore.SetProcessDpiAwareness(2)
r = tk.Tk()
r.overrideredirect(True)
r.configure(bg="black", cursor="none")
r.geometry(f"{ctypes.windll.user32.GetSystemMetrics(0)}x{ctypes.windll.user32.GetSystemMetrics(1)}+0+0")
r.update()
print(int(r.wm_frame(), 16), flush=True)
r.mainloop()
'''


class Backdrop:
    """A plain black window over the main screen, raised before every launch, so what is behind a player's window
    while it opens (the user's own windows) is never taken for its picture. Run 2 at 21:45 measured VLC's song at
    288 ms (it takes 640): its window showed something bright behind it the moment it appeared. A process of its
    own (tkinter) so it is always painted. It is raised to the top of the always-on-top windows before each
    launch; each player's window goes above it as the scorecard finds it (topmost(), as before)."""

    def __init__(self):
        exe, env = players.python()
        self.proc, self.job = players.start([exe, "-c", BACKDROP_CODE], stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        self.hwnd = int(self.proc.stdout.readline())

    def raise_(self) -> None:
        user32.SetWindowPos(self.hwnd, wintypes.HWND(-1), 0, 0, 0, 0, TOPMOST_FLAGS)

    def over(self, hwnd) -> bool:
        """Whether the backdrop lies above hwnd."""
        while hwnd := user32.GetWindow(hwnd, 3):  # GW_HWNDPREV: the next one up
            if hwnd == self.hwnd:
                return True
        return False

    def close(self) -> None:
        self.proc.kill()  # the process started here, by its own handle
        self.proc.wait(5)
        self.job.close()


BACKDROP: Backdrop | None = None


def backdrop_control() -> dict:
    """Colour bars in a window (always on top, as the user's own may be) count as a picture; with the backdrop
    raised over them, the same place must not."""
    code = measure.TK_WINDOW.replace("{bg}", "black").replace("{bars}", measure.BARS)
    proc, job = measure.helper(code)
    try:
        rect = measure.tk_rect(proc)
        seen = measure.wait_picture(rect, time.perf_counter(), 2.0) if rect else "no window"
        BACKDROP.raise_()
        time.sleep(0.3)
        hidden = measure.wait_picture(rect, time.perf_counter(), 1.0) if rect else "no window"
    finally:
        job.close()
    return measure.control("backdrop_hides_what_is_behind", isinstance(seen, float) and hidden is None,
                           f"colour bars in a window: {seen}; with the backdrop raised over them: {hidden}; want a "
                           "picture, then none")


def topmost(hwnd) -> None:
    user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, TOPMOST_FLAGS)


def middle(rect, down: float = 0.5) -> tuple[int, int, int, int]:
    """A square in the middle of rect (side 0.3 of its shorter side), its centre `down` of the way down: where both
    players draw a song's cover."""
    x, y, w, h = rect
    s = max(32, int(0.3 * min(w, h)))
    return x + (w - s) // 2, y + int(h * down) - s // 2, s, s


class Latheport(players.Reelport):
    """The built Latheport.exe given one file: quickplay opens reelport's window on the first line of gui_entry.py,
    then Qt adopts it and lays the control bar over it."""
    name = "latheport"
    version = "2.0 stage 7a (built)"
    exe = EXE

    def __init__(self, path: Path, exe: Path | None = None):
        players.Player.__init__(self, path)
        logs = STAGE / "traces"
        logs.mkdir(parents=True, exist_ok=True)
        self.trace_path = logs / f"trace-{os.getpid()}-{time.perf_counter_ns()}.txt"
        env = dict(os.environ, REELPORT_TRACE=str(self.trace_path))
        env.pop("PYTHONPATH", None)
        self.closing, self.raised_again, self.began = False, [], time.perf_counter()
        self.proc, self.job = players.start([str(exe or self.exe), str(self.path)], stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                            cwd=str(WORK))
        self.hwnd = None
        self.exit_code = None
        self.raised = False

    def video_rect(self, timeout: float = 10.0, fit: bool = False):
        rect = super().video_rect(timeout, fit=False)
        if rect and not self.raised:
            self.raised = True
            topmost(self.hwnd)
            threading.Thread(target=self._keep_up, args=(self.hwnd,), daemon=True).start()
        return rect

    def _keep_up(self, hwnd) -> None:
        """The backdrop came back over a window raised while it was still opening: a warm start then played for 15 s
        behind it, "no picture". The window is raised again within 2 ms (never the backdrop), and it is noted."""
        while not self.closing and user32.IsWindow(hwnd):
            if BACKDROP is not None and BACKDROP.over(hwnd):
                topmost(hwnd)
                self.raised_again.append(round((time.perf_counter() - self.began) * 1000, 1))
            time.sleep(0.002)

    def song_rect(self, timeout: float = 10.0):
        rect = self.video_rect(timeout)
        return middle(rect, 0.43) if rect else None

    def controls_up(self) -> bool:
        """The control bar is a visible window of ours (not reelport's) and has painted once."""
        bars = [h for h in windows_of(set(self.pids())) if players._class(h) != RP_CLASS
                and 40 <= players.window_rect(h)[3] < 260]
        return bool(bars) and self.moment("controls shown") is not None

    def close(self) -> None:
        self.closing = True
        if self.alive():
            hwnds = [h for h in windows_of(set(self.pids())) if players._class(h) == RP_CLASS] or (
                [self.hwnd] if self.hwnd else [])
            for h in hwnds:
                user32.PostMessageW(h, WM_CLOSE, 0, 0)
            try:
                self.proc.wait(8)
            except subprocess.TimeoutExpired:
                pass
        code = self.proc.poll() if self.proc else None
        self.exit_code = code if code is not None else "still running after WM_CLOSE (ended by its job)"
        super().close()


class VLC(players.VLC):
    """VLC 3.0.24 as a user starts it (players.VLC), from another folder for cold runs."""
    def __init__(self, path: Path, exe: Path | None = None):
        saved = players.VLC_EXE
        players.VLC_EXE = exe or saved
        try:
            super().__init__(path)
        finally:
            players.VLC_EXE = saved
        self.exit_code = None

    def main_window(self):
        for top in windows_of({self.proc.pid}):
            if players._title(top).endswith("VLC media player") and players.window_rect(top)[2] >= 200:
                return top
        return None

    def song_rect(self, timeout: float = 10.0):
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            top = self.main_window()
            if top:
                if self.main != top:
                    self.main = top
                    topmost(top)
                return middle(players.client_rect(top), 0.42)
            time.sleep(0.002)
        return None

    def controls_up(self) -> bool:
        return self.main_window() is not None

    def close(self) -> None:
        """Like a user closing it: WM_CLOSE to the main window (VLC asks no question), then its exit code."""
        if self.alive():
            top = self.main_window()
            if top:
                user32.PostMessageW(top, WM_CLOSE, 0, 0)
                try:
                    self.proc.wait(8)
                except subprocess.TimeoutExpired:
                    pass
        code = self.proc.poll() if self.proc else None
        self.exit_code = code if code is not None else "still running after WM_CLOSE (ended by its job)"
        super().close()


def once(cls, path: Path, song: bool, exe: Path | None = None) -> dict:
    """One launch: ms to the first picture (or cover) and to the controls, from just before the process starts."""
    if BACKDROP is not None:
        BACKDROP.raise_()
    t0 = time.perf_counter()
    p = cls(path, exe)
    out = {"ok": False}
    try:
        controls = None
        rect = p.song_rect(15.0) if song else p.video_rect(15.0, fit=False)
        if rect is None:
            out["error"] = "no window in 15 s"
            return out
        t = measure.wait_picture(rect, t0, 15.0, p.check)
        if t is None:
            p.check()
            out["error"] = "no picture in 15 s"
            return out
        end = t0 + 15.0
        while time.perf_counter() < end:
            if p.controls_up():
                controls = time.perf_counter() - t0
                break
            time.sleep(0.002)
        p.check()
        out.update(ok=controls is not None, ms=round(t * 1000, 1),
                   controls_ms=round(controls * 1000, 1) if controls is not None else None)
        if controls is None:
            out["error"] = "no controls in 15 s"
        if isinstance(p, Latheport):
            out["raised_again_ms"] = p.raised_again
            out["trace"] = {n: ms for ms, n in p.trace() if n in ("window shown", "first present returned",
                                                                    "Qt attached", "controls shown")}
        return out
    except PlayerError as e:
        out["error"] = str(e)
        return out
    finally:
        p.close()
        out["exit_code"] = p.exit_code
        measure.pause_between()


PLAYERS = {"latheport": Latheport, "vlc": VLC}


def summarise(samples: list[dict]) -> dict:
    ok = [s for s in samples if s["ok"]]
    return {"first_picture": measure.summary([s["ms"] for s in ok]),
            "controls": measure.summary([s["controls_ms"] for s in ok]), "failed": len(samples) - len(ok),
            "exit_codes": sorted({str(s.get("exit_code")) for s in samples})}


def warm(runs: int) -> dict:
    out = {}
    for name, path in FILES.items():
        song = path.suffix == ".mp3"
        row = {n: {"warmup": once(cls, path, song), "samples": []} for n, cls in PLAYERS.items()}
        for i in range(runs):
            for n in (list(PLAYERS) if i % 2 == 0 else list(PLAYERS)[::-1]):
                row[n]["samples"].append(once(PLAYERS[n], path, song))
        for n in PLAYERS:
            row[n].update(summarise(row[n]["samples"]))
        out[name] = row
        print(f"  warm {name}: " + ", ".join(f"{n} {row[n]['first_picture']['median_ms']} ms picture, "
                                            f"{row[n]['controls']['median_ms']} ms controls, {row[n]['failed']} failed"
                                            for n in PLAYERS), flush=True)
    return out


def fresh_copy(src: Path, dst: Path) -> float:
    """robocopy /J (unbuffered: the copy does not land in the disk cache); seconds taken."""
    t = time.perf_counter()
    if src.is_dir():
        args = ["robocopy", str(src), str(dst), "/E", "/J", "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:0"]
    else:
        args = ["robocopy", str(src.parent), str(dst), src.name, "/J", "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:0"]
    code = subprocess.run(args, capture_output=True, check=False, creationflags=0x00004000).returncode  # below normal
    if code >= 8:
        raise RuntimeError(f"robocopy failed ({code}) on {src.name}")
    return time.perf_counter() - t


k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                            wintypes.DWORD, wintypes.HANDLE]
k32.CreateFileW.restype = wintypes.HANDLE
k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                         ctypes.c_void_p]
k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
k32.VirtualAlloc.restype = ctypes.c_void_p
k32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
FILE_FLAG_NO_BUFFERING, FILE_FLAG_RANDOM_ACCESS = 0x20000000, 0x10000000


def spread(size: int, n: int, seed: int) -> list[int]:
    """n page-aligned offsets, one in each n-th of the file, so no two share the cache's read-ahead."""
    step, rnd = size // n, random.Random(seed)
    return [(i * step + rnd.randrange(0, max(1, step - 8192))) // 4096 * 4096 for i in range(n)]


def read_us(path: Path, offsets: list[int], unbuffered: bool = False) -> float:
    """Median microseconds of one 4 KB read at each offset. Through a normal handle a page in the disk cache takes a
    few microseconds and one that is not takes the disk's time; FILE_FLAG_NO_BUFFERING always goes to the disk."""
    h = k32.CreateFileW(str(path), 0x80000000, 0x3, None, 3,
                        FILE_FLAG_RANDOM_ACCESS | (FILE_FLAG_NO_BUFFERING if unbuffered else 0), None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), f"can't open {path}")
    buf = k32.VirtualAlloc(None, 4096, 0x3000, 0x04)  # page-aligned, as unbuffered reads need
    got, times = wintypes.DWORD(), []
    try:
        for off in offsets:
            k32.SetFilePointerEx(h, off, None, 0)
            t = time.perf_counter_ns()
            if not k32.ReadFile(h, buf, 4096, ctypes.byref(got), None):
                raise OSError(ctypes.get_last_error(), f"can't read {path}")
            times.append((time.perf_counter_ns() - t) / 1000)
    finally:
        k32.CloseHandle(h)
        k32.VirtualFree(buf, 0, 0x8000)
    return round(statistics.median(times), 1)


def coldness(files: list[Path], n: int) -> dict:
    """First and second cached reads and unbuffered (disk) reads, medians over the files, in microseconds."""
    first, second, disk = [], [], []
    for f in files:
        offs = spread(f.stat().st_size, n, 1)
        first.append(read_us(f, offs))
        second.append(read_us(f, offs))
        disk.append(read_us(f, spread(f.stat().st_size, n, 2), unbuffered=True))
    return {"first_us": statistics.median(first), "second_us": statistics.median(second),
            "disk_us": statistics.median(disk)}


def looks_cold(r: dict) -> bool:
    return r["first_us"] >= 0.5 * r["disk_us"] and r["first_us"] >= 5 * r["second_us"]


def biggest(folder: Path, k: int = 3) -> list[Path]:
    return sorted((p for p in folder.rglob("*") if p.is_file()), key=lambda p: p.stat().st_size)[-k:]


def cold_control() -> list[dict]:
    """The cold runs' copies are cold: a robocopy /J copy (made as cold() makes it, then the same 1 s wait) reads at
    the disk's speed the first time and at the cache's the second; the media file and the three biggest files of
    each player's folder. The control: a plain buffered copy must read as cached (the probe can tell)."""
    out = []
    d = COLD / "control"
    shutil.rmtree(d, ignore_errors=True)
    media = FILES["hevc-2160p60"]
    fresh_copy(media, d / "media")
    time.sleep(1.0)
    r = coldness([d / "media" / media.name], 64)
    out.append(measure.control("fresh_copy_reads_cold", looks_cold(r),
                               f"{media.name}: first {r['first_us']} us, second {r['second_us']} us, disk (unbuffered) "
                               f"{r['disk_us']} us a 4 KB read; want first >= 0.5x disk and >= 5x second"))
    for n, folder in (("latheport", EXE.parent), ("vlc", players.VLC_EXE.parent)):
        fresh_copy(folder, d / n)
        time.sleep(1.0)
        files = biggest(d / n)
        r = coldness(files, 16)
        out.append(measure.control(f"fresh_copy_reads_cold_{n}_folder", looks_cold(r),
                                   f"{', '.join(p.name for p in files)}: first {r['first_us']} us, second "
                                   f"{r['second_us']} us, disk {r['disk_us']} us; want first >= 0.5x disk, >= 5x second"))
    (d / "plain").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(media, d / "plain" / media.name)
    time.sleep(1.0)
    r = coldness([d / "plain" / media.name], 64)
    out.append(measure.control("buffered_copy_reads_cached", not looks_cold(r) and r["first_us"] <= 0.2 * r["disk_us"],
                               f"first {r['first_us']} us, second {r['second_us']} us, disk {r['disk_us']} us; "
                               f"want first <= 0.2x disk (the probe sees a cached file as cached)"))
    shutil.rmtree(d, ignore_errors=True)
    return out


def cold(runs: int) -> dict:
    out = {}
    folders = {"latheport": EXE.parent, "vlc": players.VLC_EXE.parent}
    exes = {"latheport": EXE.name, "vlc": players.VLC_EXE.name}
    k = 0
    for name, path in FILES.items():
        song = path.suffix == ".mp3"
        row = {n: {"samples": []} for n in PLAYERS}
        for i in range(runs):
            for n in (list(PLAYERS) if i % 2 == 0 else list(PLAYERS)[::-1]):
                k += 1
                d = COLD / f"run-{k}"
                shutil.rmtree(d, ignore_errors=True)
                copy_s = fresh_copy(folders[n], d / "app") + fresh_copy(path, d / "media")
                time.sleep(1.0)
                s = once(PLAYERS[n], d / "media" / path.name, song, d / "app" / exes[n])
                s["copy_s"] = round(copy_s, 1)
                row[n]["samples"].append(s)
                shutil.rmtree(d, ignore_errors=True)
        for n in PLAYERS:
            row[n].update(summarise(row[n]["samples"]))
        out[name] = row
        print(f"  cold {name}: " + ", ".join(f"{n} {row[n]['first_picture']['median_ms']} ms picture, "
                                            f"{row[n]['controls']['median_ms']} ms controls, {row[n]['failed']} failed"
                                            for n in PLAYERS), flush=True)
    return out


def steady_once(cls, path: Path, song: bool, seconds: int, psutil) -> dict:
    if BACKDROP is not None:
        BACKDROP.raise_()
    p = cls(path)
    try:
        rect = p.song_rect(15.0) if song else p.video_rect(15.0, fit=False)
        if rect is None or measure.wait_picture(rect, time.perf_counter(), 15.0, p.check) is None:
            return {"ok": False, "error": "no picture"}
        time.sleep(3.0)
        w = measure.Window(p.pids, psutil)
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            time.sleep(min(1.0, max(0.0, end - time.perf_counter())))
            w.poll()
        r = w.result()
        p.check()
        r["ok"] = True
        return r
    except PlayerError as e:
        return {"ok": False, "error": str(e)}
    finally:
        p.close()
        measure.pause_between()


def steady(rounds: int, seconds: int, psutil) -> dict:
    out = {}
    for j, (name, path) in enumerate(FILES.items()):
        song = path.suffix == ".mp3"
        row = {n: [] for n in PLAYERS}
        for i in range(rounds):
            for n in (list(PLAYERS) if (i + j) % 2 == 0 else list(PLAYERS)[::-1]):
                row[n].append(steady_once(PLAYERS[n], path, song, seconds, psutil))
        res = {}
        for n in PLAYERS:
            ok = [r for r in row[n] if r["ok"]]
            res[n] = {"runs": row[n], "cpu_pct_of_one_core": round(statistics.median(
                [r["cpu_pct_of_one_core"] for r in ok]), 1) if ok else None,
                "private_mb": round(statistics.median([r["private_mb"] for r in ok]), 1) if ok else None}
        out[name] = res
        print(f"  steady {name}: " + ", ".join(f"{n} {res[n]['cpu_pct_of_one_core']}% core, {res[n]['private_mb']} MB"
                                              for n in PLAYERS), flush=True)
    return out


def own_controls() -> list[dict]:
    """Latheport-specific: a song without a cover shows no picture where the cover goes; a missing file shows a
    message, not a picture; the controls test fails on a process with no window."""
    out = []
    for label, path, song in (("song_without_cover_no_picture", WORK / "corpus" / "sound-mp3.mp3", True),
                              ("missing_file_no_picture", WORK / "corpus" / "does-not-exist.mp4", False)):
        p = Latheport(path)
        try:
            rect = p.song_rect(15.0) if song else p.video_rect(15.0)
            got = measure.wait_picture(rect, time.perf_counter(), 4.0) if rect else "no window"
        except PlayerError as e:
            got = f"player error: {e}"
        finally:
            p.close()
        out.append(measure.control(f"latheport_{label}", got is None and p.exit_code == 0,
                                   f"picture {got}, exit code {p.exit_code}, want no picture and exit code 0"))
    return out


def peek() -> None:
    from PySide6.QtGui import QImage
    shots = STAGE / "shots"
    for name, path in FILES.items():
        song = path.suffix == ".mp3"
        for n, cls in PLAYERS.items():
            p = cls(path)
            try:
                rect = p.song_rect(10.0) if song else p.video_rect(10.0, fit=False)
                time.sleep(3.0)
                top = p.main_window() if n == "vlc" else p.hwnd
                x, y, w, h = players.window_rect(top) if top else (0, 0, 0, 0)
                if w and h:
                    g = measure.Grab(x, y, w, h)
                    QImage(g.raw(), w, h, QImage.Format_RGB32).copy().save(str(shots / f"peek-{n}-{name}.png"))
                    g.close()
                print(n, name, "window", (x, y, w, h), "measured rect", rect, flush=True)
                if rect:
                    gg = measure.Grab(*rect)
                    print("   mean/spread", gg.picture())
                    gg.close()
            finally:
                p.close()
                print("   exit code", p.exit_code)


def gate(results: dict) -> dict:
    """Latheport's median first picture against VLC's, per file, warm and cold: pass at most 0.7."""
    out = {}
    for kind in ("warm", "cold"):
        rows = results.get(kind) or {}
        if not rows or rows.get("status") == "not tested":
            out[kind] = {"status": "not tested"}
            continue
        out[kind] = {}
        for name, row in rows.items():
            lp, vlc = row["latheport"]["first_picture"]["median_ms"], row["vlc"]["first_picture"]["median_ms"]
            ratio = round(lp / vlc, 3) if lp and vlc else None
            out[kind][name] = {"latheport_ms": lp, "vlc_ms": vlc, "ratio": ratio,
                               "status": "not tested" if ratio is None else "pass" if ratio <= 0.7 else "FAIL"}
            print(f"  gate {kind} {name}: {lp} / {vlc} ms = {ratio} ({out[kind][name]['status']})", flush=True)
    return out


def main() -> None:
    global EXE, BACKDROP
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--exe", type=Path, default=EXE)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--cold-runs", type=int, default=3)
    ap.add_argument("--seconds", type=int, default=15)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--skip", default="")
    ap.add_argument("--peek", action="store_true")
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m7a-player.json")
    args = ap.parse_args()
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    EXE = Latheport.exe = args.exe.resolve()
    if args.peek:
        peek()
        return
    import psutil
    skip = set(filter(None, args.skip.split(",")))
    wall = time.perf_counter()
    results = {"scorecard": "M7 stage 7a player window", "date": datetime.datetime.now().astimezone().isoformat(
        timespec="seconds"), "machine": measure.machine(),
        "players": {"latheport": Latheport.version, "vlc": players.vlc_version()},
        "files": {n: {"bytes": p.stat().st_size} for n, p in FILES.items()},
        "settings": {"runs": args.runs, "cold_runs": args.cold_runs, "seconds": args.seconds, "rounds": args.rounds,
                     "picture_rule": f"mean > {measure.BRIGHT} and std dev > {measure.SPREAD}",
                     "song_rule": "the same rule on a square in the middle of the window, where both draw the cover",
                     "launch": "Latheport.exe <file> / vlc.exe <file> (VLC's scorecard options), started directly"},
        "controls": [], "warm": {}, "cold": {}, "steady": {}}
    BACKDROP = Backdrop()
    try:
        run(args, skip, results, psutil, wall)
    finally:
        BACKDROP.close()


def run(args, skip: set, results: dict, psutil, wall: float) -> None:
    if "controls" not in skip:
        print("controls", flush=True)
        results["controls"] = [backdrop_control()]
        results["controls"] += measure.run_controls(psutil, FILES["mp3-cover"], FILES["h264-1080p30"], [])
        results["controls"] += own_controls()
        measure.save(results, args.out)
    if "warm" not in skip:
        results["warm"] = warm(args.runs)
        measure.save(results, args.out)
    if "cold" not in skip:
        checks = cold_control()
        results["controls"] += checks
        if all(c["status"] == "pass" for c in checks):
            results["cold"] = cold(args.cold_runs)
        else:
            results["cold"] = {"status": "not tested", "why": "a fresh copy did not read cold: "
                               + ", ".join(c["name"] for c in checks if c["status"] != "pass")}
            print("  cold: not tested (" + results["cold"]["why"] + ")", flush=True)
        measure.save(results, args.out)
    if "steady" not in skip:
        results["steady"] = steady(args.rounds, args.seconds, psutil)
    results["gate"] = gate(results)
    results["wall_s"] = round(time.perf_counter() - wall)
    measure.save(results, args.out)
    print(f"done in {results['wall_s']} s -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
