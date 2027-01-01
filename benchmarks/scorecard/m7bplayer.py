"""M7 stage 7b scorecard: Latheport's player (the built Latheport.exe) against VLC 3.0.24, taking turns, over the
black backdrop of m7player.py (nothing of the user's is taken for a picture).

    python benchmarks/scorecard/m7bplayer.py --exe work/m7/stage7b/build/dist/Latheport/Latheport.exe
        [--rounds 5] [--steps 10] [--seconds 15] [--skip next,step,speed] [--probe]

  next    a playlist of a flat grey video then colour bars (1280x720): from the "next" command to the bars on the
          screen. Latheport: N posted to its video window; VLC: n posted to its video window (its hotkey), or its rc
          "next" when the key isn't taken (said in the results)
  step    paused on a 1080p video whose frames carry their number in 16 blocks along the top: from the frame-step
          command to the next number on the screen, read off the screen (each step must be exactly one frame).
          Latheport: "." posted; VLC: e posted (its "next frame" hotkey), or rc "frame". Latheport's step back
          (",") is timed too: VLC 3 has none
  speed   CPU (% of one core, by processor cycles) and private memory while playing the corpus' H.264 1080p30 file
          at 2x (Latheport: ] four times; VLC: --rate=2)
Controls: the grey video is no picture and the bars are one (the next-file test can tell); the frame reader reads
the right number off FFmpeg's own frame; a step the players never got leaves the reading unchanged (timed out).
The caller keeps HKCU (work/m7/stage7b/hkcu7b.ps1) and mutes Latheport's player in its settings; VLC runs with
--gain=0."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import os
import statistics
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m7player
import measure
import players
from players import children_of, windows_of

ROOT = players.ROOT
STAGE = players.WORK / "m7" / "stage7b"
MEDIA = STAGE / "media"
EXE = STAGE / "build" / "dist" / "Latheport" / "Latheport.exe"
user32 = ctypes.WinDLL("user32")
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
VK_SPACE, VK_N, VK_E, VK_PERIOD, VK_COMMA, VK_CLOSE = 0x20, 0x4E, 0x45, 0xBE, 0xBC, 0xDD


def key(hwnd, vk: int) -> None:
    user32.PostMessageW(hwnd, WM_KEYDOWN, vk, 1)
    user32.PostMessageW(hwnd, WM_KEYUP, vk, 0xC0000001)


class Latheport(m7player.Latheport):
    """The built Latheport.exe on one file, or on several (`--play A B`, as `latheport play A B` starts it)."""
    version = "2.0 stage 7b (built)"

    def __init__(self, paths: list[Path], exe: Path | None = None):
        if len(paths) == 1:
            super().__init__(paths[0], exe)
            return
        players.Player.__init__(self, paths[0])
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        self.trace_path = STAGE / "trace-none.txt"
        self.proc, self.job = players.start([str(exe or self.exe), "--play", *map(str, paths)],
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, env=env, cwd=str(players.WORK))
        self.hwnd = None
        self.exit_code = None
        self.raised = False

    def video_rect(self, timeout: float = 10.0, fit: bool = True):
        rect = players.Reelport.video_rect(self, timeout, fit=fit)
        if rect and not self.raised:
            self.raised = True
            m7player.topmost(self.hwnd)
            time.sleep(0.05)
            rect = players.client_rect(self.hwnd)
        return rect

    def check(self) -> None:
        if not self.alive():
            raise players.PlayerError(f"Latheport quit (exit code {self.proc.returncode})")

    def front(self) -> None:
        """Always on top again: the first time, set as the window appears, doesn't always hold (seen: the backdrop
        24 windows above it two seconds later)."""
        m7player.topmost(self.hwnd)

    def target(self):
        return self.hwnd

    def send(self, what: str) -> str:
        vk = {"next": VK_N, "step": VK_PERIOD, "back": VK_COMMA, "pause": VK_SPACE, "faster": VK_CLOSE}[what]
        key(self.hwnd, vk)
        return "key"


class VLC(m7player.VLC):
    RC: frozenset[str] = frozenset()  # kinds sent by rc instead of the hotkey (--vlc-rc)

    def __init__(self, paths: list[Path], extra: list[str] | None = None):
        players.VLC.__init__(self, paths[-1], [*(extra or []), *map(str, paths[:-1])])
        self.exit_code = None

    def video_rect(self, timeout: float = 10.0, fit: bool = True):
        """Sized to VIEW, then always on top (over the backdrop), as the scorecards do."""
        rect = players.VLC.video_rect(self, timeout, fit=fit)
        if rect and self.main and not getattr(self, "raised", False):
            self.raised = True
            m7player.topmost(self.main)
            time.sleep(0.05)
            rect = players.client_rect(self.vout())
        return rect

    def front(self) -> None:
        m7player.topmost(self.main)

    def vout(self):
        for top in windows_of({self.proc.pid}):
            for child in children_of(top):
                if players._class(child).startswith("VLC video output"):
                    return child
        return None

    def send(self, what: str) -> str:
        """The hotkey posted to the video window when VLC takes it there (probed once per kind), else rc."""
        if what in ("next", "step") and what not in self.RC:
            key(self.vout(), VK_N if what == "next" else VK_E)
            return "key"
        self.command({"next": "next", "step": "frame", "pause": "pause"}[what])
        return "rc"


def band_reader(rect, video_w: int = 1920, band: int = 120):
    """Reads the frame number off the screen: 16 blocks across the top of the picture."""
    x, y, w, h = rect
    bh = max(4, round(band * h / 1080))
    g = measure.Grab(x, y, w, bh)
    pts = [(int((k + 0.5) * w / 16), bh // 2) for k in range(16)]

    def read() -> int:
        raw = g.raw()
        v = 0
        for k, (px, py) in enumerate(pts):
            i = (py * w + px) * 4
            if raw[i] + raw[i + 1] + raw[i + 2] > 3 * 128:
                v |= 1 << k
        return v
    return read, g


def ours(p, rect) -> bool:
    """The player's own windows are under the corners and the middle of its picture (not the backdrop, not anyone
    else's): a reading of anything else is not a reading of the player."""
    x, y, w, h = rect
    p.front()
    time.sleep(0.25)
    return measure.Owner(p.pids, [(x + 3, y + 3), (x + w - 4, y + 3), (x + w // 2, y + h // 2), (x + 3, y + h - 4),
                                  (x + w - 4, y + h - 4)]).ok()


def wait_frame(read, before: int, want: int, timeout: float = 3.0) -> tuple[float | None, int | None]:
    """Seconds until the screen shows frame `want`, and the first other number seen on the way (a picture shown
    between the two frames), or None."""
    t0 = time.perf_counter()
    between = None
    while time.perf_counter() - t0 < timeout:
        v = read()
        if v == want:
            return time.perf_counter() - t0, between
        if v != before and between is None:
            time.sleep(0.004)  # read again: a half-drawn picture could be caught between two
            if read() not in (want, before):
                between = v
    return None, between


# ---------------------------------------------------------------- next file

def next_once(name: str, exe: Path) -> dict:
    grey, bars = MEDIA / "grey.mp4", MEDIA / "bars.mp4"
    if m7player.BACKDROP is not None:
        m7player.BACKDROP.raise_()
    p = Latheport([grey, bars], exe) if name == "latheport" else VLC([grey, bars])
    out: dict = {"ok": False}
    try:
        rect = p.video_rect(15.0, fit=True)
        if rect is None:
            out["error"] = "no window"
            return out
        time.sleep(1.5)  # the grey plays
        if not ours(p, rect):
            out["error"] = "not tested: something else over the player's picture"
            return out
        g = measure.Grab(*rect)
        mean, spread = g.picture()
        g.close()
        out["grey_is_no_picture"] = not (mean > measure.BRIGHT and spread > measure.SPREAD)
        t0 = time.perf_counter()
        out["how"] = p.send("next")
        t = measure.wait_picture(rect, t0, 6.0, p.check)
        if t is None:
            out["error"] = "no bars in 6 s"
            out["titles"] = [players._title(h) for h in windows_of(set(p.pids()))]
            return out
        out.update(ok=True, ms=round(t * 1000, 1))
        return out
    except players.PlayerError as e:
        out["error"] = str(e)
        return out
    finally:
        p.close()
        out["exit_code"] = p.exit_code
        measure.pause_between()


def next_file(exe: Path, rounds: int) -> dict:
    row = {n: [] for n in ("latheport", "vlc")}
    for i in range(rounds):
        for n in (("latheport", "vlc") if i % 2 == 0 else ("vlc", "latheport")):
            row[n].append(next_once(n, exe))
    res = {}
    for n, s in row.items():
        ok = [x["ms"] for x in s if x["ok"]]
        res[n] = {"samples": s, **measure.summary(ok), "failed": len(s) - len(ok),
                  "exit_codes": sorted({str(x.get("exit_code")) for x in s})}
    print("  next file: " + ", ".join(f"{n} {res[n]['median_ms']} ms (p90 {res[n]['p90_ms']}, {res[n]['failed']} "
                                      f"failed)" for n in res), flush=True)
    return res


# ---------------------------------------------------------------- frame steps

def step_once(name: str, exe: Path, steps: int) -> dict:
    path = MEDIA / "coded1080.mp4"
    if m7player.BACKDROP is not None:
        m7player.BACKDROP.raise_()
    p = Latheport([path], exe) if name == "latheport" else VLC([path])
    out: dict = {"on": [], "back": [], "exact_on": 0, "exact_back": 0, "between_on": 0, "between_back": 0,
                 "missed": 0}
    try:
        rect = p.video_rect(15.0, fit=True)
        if rect is None:
            out["error"] = "no window"
            return out
        time.sleep(2.0)
        p.send("pause")
        time.sleep(1.0)
        if not ours(p, rect):
            out["error"] = "not tested: something else over the player's picture"
            return out
        read, g = band_reader(rect)
        try:
            for kind in ("on", "back") if name == "latheport" else ("on",):
                for _ in range(steps):
                    before = read()
                    want = before + (1 if kind == "on" else -1)
                    out["how"] = p.send("step" if kind == "on" else "back")
                    t, between = wait_frame(read, before, want)
                    out[f"between_{kind}"] += between is not None
                    if t is None:
                        out["missed"] += 1
                        before = read()
                        continue
                    out[kind].append(round(t * 1000, 1))
                    out[f"exact_{kind}"] += 1
                    time.sleep(0.35)
        finally:
            g.close()
        return out
    except players.PlayerError as e:
        out["error"] = str(e)
        return out
    finally:
        p.close()
        out["exit_code"] = p.exit_code
        measure.pause_between()


def frame_steps(exe: Path, rounds: int, steps: int) -> dict:
    row = {n: [] for n in ("latheport", "vlc")}
    for i in range(rounds):
        for n in (("latheport", "vlc") if i % 2 == 0 else ("vlc", "latheport")):
            row[n].append(step_once(n, exe, steps))
    res = {}
    for n, s in row.items():
        on = [x for r in s for x in r["on"]]
        back = [x for r in s for x in r["back"]]
        res[n] = {"launches": s, "on": measure.summary(on), "back": measure.summary(back) if back else None,
                  "exact_on": sum(r["exact_on"] for r in s), "exact_back": sum(r["exact_back"] for r in s),
                  "between_on": sum(r["between_on"] for r in s), "between_back": sum(r["between_back"] for r in s),
                  "missed": sum(r["missed"] for r in s), "exit_codes": sorted({str(r.get("exit_code")) for r in s})}
    print("  frame step on: " + ", ".join(f"{n} {res[n]['on']['median_ms']} ms to the next frame (p90 "
                                          f"{res[n]['on']['p90_ms']}, {res[n]['exact_on']} reached, another picture "
                                          f"between {res[n]['between_on']}, missed {res[n]['missed']})"
                                          for n in res), flush=True)
    if res["latheport"]["back"]:
        b = res["latheport"]["back"]
        print(f"  frame step back: latheport {b['median_ms']} ms (p90 {b['p90_ms']}, {res['latheport']['exact_back']} "
              f"reached, another picture between {res['latheport']['between_back']}); VLC 3 has no step back",
              flush=True)
    return res


# ---------------------------------------------------------------- CPU and memory at 2x

def speed_once(name: str, exe: Path, seconds: int, psutil) -> dict:
    path = players.WORK / "corpus" / "h264-1080p30.mp4"
    if m7player.BACKDROP is not None:
        m7player.BACKDROP.raise_()
    p = Latheport([path], exe) if name == "latheport" else VLC([path], ["--rate=2"])
    try:
        rect = p.video_rect(15.0, fit=True)
        time.sleep(1.0)
        if rect is None or not ours(p, rect) or measure.wait_picture(rect, time.perf_counter(), 15.0, p.check) is None:
            return {"ok": False, "error": "no picture of its own"}
        if name == "latheport":
            for _ in range(4):  # 1 -> 1.25 -> 1.5 -> 1.75 -> 2
                p.send("faster")
                time.sleep(0.05)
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
    except players.PlayerError as e:
        return {"ok": False, "error": str(e)}
    finally:
        p.close()
        measure.pause_between()


def speed2x(exe: Path, rounds: int, seconds: int, psutil) -> dict:
    row = {n: [] for n in ("latheport", "vlc")}
    for i in range(rounds):
        for n in (("latheport", "vlc") if i % 2 == 0 else ("vlc", "latheport")):
            row[n].append(speed_once(n, exe, seconds, psutil))
    res = {}
    for n, s in row.items():
        ok = [r for r in s if r["ok"]]
        res[n] = {"runs": s, "cpu_pct_of_one_core": round(statistics.median([r["cpu_pct_of_one_core"] for r in ok]), 1)
                  if ok else None, "private_mb": round(statistics.median([r["private_mb"] for r in ok]), 1) if ok else None}
    print("  2x: " + ", ".join(f"{n} {res[n]['cpu_pct_of_one_core']}% of a core, {res[n]['private_mb']} MB"
                               for n in res), flush=True)
    return res


# ---------------------------------------------------------------- controls and the probe

def controls(exe: Path) -> list[dict]:
    out = [m7player.backdrop_control()]
    # the frame reader reads FFmpeg's frame 77 right, from a window of our own showing it
    from latheport import engines
    ff = STAGE / "ctl77.png"
    subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-loglevel",
                    "error", "-y", "-i", str(MEDIA / "coded1080.mp4"), "-vf", "select=eq(n\\,77),scale=1280:720",
                    "-frames:v", "1", str(ff)], check=True)
    code = ("import ctypes, tkinter as tk; ctypes.windll.shcore.SetProcessDpiAwareness(2); r = tk.Tk(); "
            "r.title('SCORECARD-CONTROL'); r.geometry('1280x720+100+100'); r.attributes('-topmost', True); "
            f"img = tk.PhotoImage(file=r'{ff}'); c = tk.Canvas(r, width=1280, height=720, "
            "highlightthickness=0); c.pack(); c.create_image(0, 0, anchor='nw', image=img); "
            "r.after(15000, r.destroy); r.mainloop()")
    proc, job = measure.helper(code)
    try:
        rect = measure.tk_rect(proc)
        read, g = band_reader(rect) if rect else (None, None)
        got = read() if read else None
        if g:
            g.close()
    finally:
        job.close()
    out.append(measure.control("frame_reader_reads_ffmpegs_frame_77", got == 77, f"read {got}, want 77"))
    out.append(measure.control("frame_reader_off_by_one_fails", got != 78, f"read {got}, the control wants not 78"))
    return out


def probe(exe: Path) -> None:
    """Which way VLC takes 'next' and 'next frame' (its hotkey on the video window, or only rc)."""
    for what, path in (("next", [MEDIA / "grey.mp4", MEDIA / "bars.mp4"]), ("step", [MEDIA / "coded1080.mp4"])):
        p = VLC(path)
        try:
            rect = p.video_rect(15.0, fit=True)
            time.sleep(1.5)
            if what == "step":
                p.send("pause")
                time.sleep(1.0)
                read, g = band_reader(rect)
                before = read()
                p.send("step")
                t, after = wait_frame(read, before, before + 1, 2.0)
                g.close()
                print(f"VLC step by key: {t}, {before} -> {after}", flush=True)
            else:
                t0 = time.perf_counter()
                p.send("next")
                print(f"VLC next by key: {measure.wait_picture(rect, t0, 4.0)}", flush=True)
        finally:
            p.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--exe", type=Path, default=EXE)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--steps", type=int, default=10)
    ap.add_argument("--seconds", type=int, default=15)
    ap.add_argument("--skip", default="")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--vlc-rc", default="", help="kinds VLC gets by rc instead of its hotkey (next,step)")
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m7b-player.json")
    args = ap.parse_args()
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    exe = args.exe.resolve()
    m7player.Latheport.exe = exe
    if args.probe:
        probe(exe)
        return
    VLC.RC = frozenset(filter(None, args.vlc_rc.split(",")))
    import psutil
    skip = set(filter(None, args.skip.split(",")))
    wall = time.perf_counter()
    res = {"scorecard": "M7 stage 7b player", "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
           "machine": measure.machine(), "players": {"latheport": Latheport.version, "vlc": players.vlc_version()},
           "settings": {"rounds": args.rounds, "steps": args.steps, "seconds": args.seconds, "vlc_rc": args.vlc_rc},
           "controls": []}
    m7player.BACKDROP = m7player.Backdrop()
    try:
        res["controls"] = controls(exe)
        measure.save(res, args.out)
        if "next" not in skip:
            res["next_file"] = next_file(exe, args.rounds)
            measure.save(res, args.out)
        if "step" not in skip:
            res["frame_step"] = frame_steps(exe, max(2, args.rounds // 2), args.steps)
            measure.save(res, args.out)
        if "speed" not in skip:
            res["speed_2x"] = speed2x(exe, max(2, args.rounds // 2), args.seconds, psutil)
    finally:
        m7player.BACKDROP.close()
    res["wall_s"] = round(time.perf_counter() - wall)
    measure.save(res, args.out)
    print(f"done in {res['wall_s']} s -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
