"""M7 stage 7d scorecard: what a song with no cover costs to show. The built Latheport.exe with its visualizer on
(bars, the default) and off (the note), against VLC 3.0.24 with its visualizer on (--audio-visual=visual
--effect-list=spectrum) and off, on a 60 s MP3 with no tags and no picture (work/m7/stage7d/media/song/tune.mp3).

    python benchmarks/scorecard/m7dvisual.py [--exe work/m7/stage7d/build/dist/Latheport/Latheport.exe]
        [--rounds 3] [--seconds 30] [--out benchmarks/scorecard/results/m7d-visual.json]

Each round runs the four, taking turns (the order turns round each round), one window at a time over the black
backdrop of m7player.py, at the priority this script was started with (below normal). Per run, after 5 s of
playing: CPU as % of one core by processor cycle counts, private memory (USS) at the end (m7player's measure.Window,
the player's whole process tree), and graphics-engine time from Windows' "GPU Engine" counters for the player's
processes (Running Time, 100 ns units: % of one engine; the 3D engines, and all engines). Composition by the desktop
window manager is in dwm.exe for both and is not counted.

Each run is checked to be what it says: the player's picture area (above its control bar) is read off the screen twice 0.5 s
apart (after checking that 25 points over it are the player's own window); with its visualizer on some of
its pixels must change (0.2%), and with it off none may come near that. A run that fails its check is not counted. Latheport's choice is its own setting
(HKCU\\Software\\Latheport\\Latheport\\player, value visualizer), written before each launch: the caller saves and
restores that key around the run (work/m7/stage7d/hkcu7d.ps1) and sets the player muted (VLC runs with --gain=0)."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import statistics
import sys
import time
import winreg
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m7player
import measure
import players
from players import PlayerError

ROOT = players.ROOT
STAGE = players.WORK / "m7" / "stage7d"
EXE = STAGE / "build" / "dist" / "Latheport" / "Latheport.exe"
SONG = STAGE / "media" / "song" / "tune.mp3"
VLC_VISUAL = ["--audio-visual=visual", "--effect-list=spectrum"]
SETTINGS = r"Software\Latheport\Latheport\player"
CHANGED = 24  # a pixel changed: some colour moved by more than this (0..255) between two reads 0.5 s apart
MOVING = 0.2  # percent of the picture area's pixels changed that counts as moving

# ---- graphics-engine time from Windows' performance counters ---------------------------------------------------------
pdh = ctypes.WinDLL("pdh")


class _RawCounter(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("TimeStamp", wintypes.FILETIME), ("FirstValue", ctypes.c_longlong),
                ("SecondValue", ctypes.c_longlong), ("MultiCount", wintypes.DWORD)]


class _RawItem(ctypes.Structure):
    _fields_ = [("szName", wintypes.LPWSTR), ("RawValue", _RawCounter)]


class GpuTime:
    """Busy time of the graphics engines, per process, from \\GPU Engine(*)\\Running Time (100 ns units)."""

    def __init__(self):
        self.query, self.counter = wintypes.HANDLE(), wintypes.HANDLE()
        ok = pdh.PdhOpenQueryW(None, None, ctypes.byref(self.query)) == 0
        ok = ok and pdh.PdhAddEnglishCounterW(self.query, "\\GPU Engine(*)\\Running Time", None,
                                              ctypes.byref(self.counter)) == 0
        self.ok = ok

    def read(self, pids: set[int]) -> dict[str, float] | None:
        """Seconds of engine time so far for these processes: {"3d": ..., "all": ...}."""
        if not self.ok or pdh.PdhCollectQueryData(self.query) != 0:
            return None
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        pdh.PdhGetRawCounterArrayW(self.counter, ctypes.byref(size), ctypes.byref(count), None)
        if not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if pdh.PdhGetRawCounterArrayW(self.counter, ctypes.byref(size), ctypes.byref(count), buf) != 0:
            return None
        items = ctypes.cast(buf, ctypes.POINTER(_RawItem))
        out = {"3d": 0.0, "all": 0.0}
        for i in range(count.value):
            name = items[i].szName or ""
            if not name.startswith("pid_"):
                continue
            try:
                pid = int(name.split("_")[1])
            except ValueError:
                continue
            if pid in pids:
                v = items[i].RawValue.FirstValue / 1e7
                out["all"] += v
                if name.endswith("engtype_3D"):
                    out["3d"] += v
        return out

    def close(self) -> None:
        if self.ok:
            pdh.PdhCloseQuery(self.query)


class VLCWith(m7player.VLC):
    """m7player's VLC (its window, its closing) started with these extra options."""
    def __init__(self, path: Path, extra: list[str]):
        players.VLC.__init__(self, path, extra)
        self.exit_code = None


# ---- one run -------------------------------------------------------------------------------------------------------
def set_choice(name: str) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SETTINGS) as k:
        winreg.SetValueEx(k, "visualizer", 0, winreg.REG_SZ, name)


def middle_moves(rect, pids, player: str) -> tuple[float | None, str]:
    """Percent of the picture area's pixels (every 7th) that changed by more than CHANGED in any colour between two
    reads 0.5 s apart (None: a point read is not the player's). The area leaves out each player's control bar:
    Latheport's song panel above its bar; VLC's video area between its menu and its slider (its spectrum stands on
    the slider)."""
    x, y, w, h = rect
    if player == "latheport":
        box = (x + w // 8, y + h // 8, w * 3 // 4, h * 5 // 8)
    else:
        box = (x + w // 8, y + h // 10, w * 3 // 4, h * 82 // 100)
    pts = [(box[0] + (box[2] - 1) * i // 4, box[1] + (box[3] - 1) * j // 4) for i in range(5) for j in range(5)]
    owner = measure.Owner(pids, pts)
    if not owner.ok():
        return None, owner.last_foreign or "?"
    g = measure.Grab(*box)
    try:
        a = g.raw()
        time.sleep(0.5)
        if not owner.ok():
            return None, owner.last_foreign or "?"
        b = g.raw()
    finally:
        g.close()
    step = 4 * 7
    idx = range(0, len(a) - 4, step)
    changed = sum(1 for i in idx if max(abs(a[i + c] - b[i + c]) for c in range(3)) > CHANGED)
    return 100.0 * changed / len(idx), "25 points the player's"


def once(player: str, visual: bool, seconds: int, psutil, gpu: GpuTime) -> dict:
    m7player.BACKDROP.raise_()
    if player == "latheport":
        set_choice("bars" if visual else "off")
        p = m7player.Latheport(SONG, EXE)
    else:
        p = VLCWith(SONG, VLC_VISUAL if visual else [])
    out: dict = {"player": player, "visual": visual, "ok": False}
    try:
        rect = p.song_rect(15.0)
        if rect is None:
            out["error"] = "no window in 15 s"
            return out
        top = p.hwnd if player == "latheport" else p.main
        m7player.topmost(top)
        time.sleep(5.0)
        m7player.topmost(top)
        full = players.client_rect(top)
        moved, why = middle_moves(full, p.pids, player)
        out["moving"] = None if moved is None else round(moved, 2)
        if moved is None:
            out["error"] = f"check not tested: {why}"
            return out
        if (moved >= MOVING) != visual:
            out["error"] = f"check failed: the middle {'moved' if moved >= MOVING else 'stood still'} ({moved:.2f}% of pixels changed)"
            return out
        w = measure.Window(p.pids, psutil)
        g0 = gpu.read(set(p.pids()))
        t0 = time.perf_counter()
        end = t0 + seconds
        while time.perf_counter() < end:
            time.sleep(min(1.0, max(0.0, end - time.perf_counter())))
            w.poll()
        g1 = gpu.read(set(p.pids()))
        span = time.perf_counter() - t0
        r = w.result()
        p.check()
        out.update(r)
        if g0 is not None and g1 is not None:
            out["gpu_3d_pct"] = round((g1["3d"] - g0["3d"]) / span * 100, 2)
            out["gpu_all_pct"] = round((g1["all"] - g0["all"]) / span * 100, 2)
        out["ok"] = True
        return out
    except PlayerError as e:
        out["error"] = str(e)
        return out
    finally:
        p.close()
        out["exit_code"] = p.exit_code
        measure.pause_between()


CONFIGS = [("latheport", True), ("vlc", True), ("latheport", False), ("vlc", False)]


def main() -> None:
    global EXE
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--exe", type=Path, default=EXE)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m7d-visual.json")
    args = ap.parse_args()
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    EXE = args.exe.resolve()
    import psutil
    wall = time.perf_counter()
    results = {"scorecard": "M7 stage 7d visualizer cost", "date": datetime.datetime.now().astimezone().isoformat(
        timespec="seconds"), "machine": measure.machine(),
        "players": {"latheport": "2.0 stage 7d (built)", "vlc": players.vlc_version()},
        "file": {"name": SONG.name, "bytes": SONG.stat().st_size, "seconds": 60, "cover": "none (no tags, no picture)"},
        "settings": {"rounds": args.rounds, "seconds": args.seconds, "vlc_visual": " ".join(VLC_VISUAL),
                     "latheport_visual": "player/visualizer = bars (on) or off", "moving_rule": f">= {MOVING}% of pixels changed by more than {CHANGED}"},
        "controls": [], "runs": []}
    m7player.BACKDROP = m7player.Backdrop()
    gpu = GpuTime()
    try:
        results["controls"].append(m7player.backdrop_control())
        probe = gpu.read({players.os.getpid()})
        results["controls"].append(measure.control("gpu_counters_readable", probe is not None,
                                                   f"GPU Engine counters: {'read' if probe is not None else 'unreadable'}"))
        for i in range(args.rounds):
            order = CONFIGS if i % 2 == 0 else CONFIGS[::-1]
            order = order[i % len(order):] + order[:i % len(order)]
            for player, visual in order:
                r = once(player, visual, args.seconds, psutil, gpu)
                r["round"] = i + 1
                results["runs"].append(r)
                print(f"  round {i + 1} {player} visual {'on' if visual else 'off'}: "
                      + (f"{r.get('cpu_pct_of_one_core')}% core, {r.get('private_mb')} MB, GPU 3D {r.get('gpu_3d_pct')}%,"
                         f" moving {r.get('moving')}" if r["ok"] else f"not counted ({r.get('error')})"), flush=True)
                measure.save(results, args.out)
    finally:
        gpu.close()
        m7player.BACKDROP.close()
    table = {}
    for player, visual in CONFIGS:
        ok = [r for r in results["runs"] if r["player"] == player and r["visual"] == visual and r["ok"]]
        key = f"{player} visual {'on' if visual else 'off'}"

        def med(k, ok=ok):
            v = [r[k] for r in ok if r.get(k) is not None]
            return round(statistics.median(v), 2) if v else None
        table[key] = {"runs": len(ok), "not_counted": sum(1 for r in results["runs"] if r["player"] == player
                                                          and r["visual"] == visual and not r["ok"]),
                      "cpu_pct_of_one_core": med("cpu_pct_of_one_core"), "private_mb": med("private_mb"),
                      "gpu_3d_pct": med("gpu_3d_pct"), "gpu_all_pct": med("gpu_all_pct")}
    results["table"] = table
    gate = {}
    for visual in (True, False):
        lp, vlc = table[f"latheport visual {'on' if visual else 'off'}"], table[f"vlc visual {'on' if visual else 'off'}"]
        for k in ("cpu_pct_of_one_core", "private_mb"):
            a, b = lp[k], vlc[k]
            gate[f"{k} visual {'on' if visual else 'off'}"] = {
                "latheport": a, "vlc": b, "status": "not tested" if a is None or b is None else "win or tie" if a <= b
                else "LOSS"}
    results["gate"] = gate
    results["wall_s"] = round(time.perf_counter() - wall)
    measure.save(results, args.out)
    for k, v in table.items():
        print(f"  {k}: {v}", flush=True)
    for k, v in gate.items():
        print(f"  gate {k}: {v}", flush=True)
    print(f"done in {results['wall_s']} s -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
