"""M10 scorecard: the editor's video path, measured in a real Qt app (latheport.editor.stage.Stage in a window
off the screen), back end against back end, taking turns launch by launch.

    python benchmarks/scorecard/m10editor.py [--backends ffmpeg[,reelport]] [--rounds 3] [--files coded30,corpus]
        [--skip session,strip,probe] [--seconds 15] [--out benchmarks/scorecard/results/m10-editor-baseline.json]

Back ends (one Playback each, with the interface of latheport.editor.playback.Playback):
  ffmpeg    the path before 10b: latheport.editor.playback.FFmpegPlayback (puretech-player 0.1.3: FFmpeg
            processes, WASAPI); also the editor's way back for a file reelport can't play
  reelport  reelport's frames out (rp_open with RP_HOST_FRAMES): m10reelport.ReelportPlayback, 10a's draft
  editor    the editor's own Playback since 10b (reelport when it plays the file, FFmpeg otherwise), with the
            editor's start: playback.warm() where the editor window starts (only this back end), then for every
            back end what the editor does before it opens the player (the stage's first picture, frames.load_frame)
All play their sound to the default output at volume 0 or muted (the sound clock runs as in the editor, nothing is
heard).

Each launch is a child process (this script with --child) running one file through one back end; the parent
measures the child's whole process tree (Python and any FFmpeg it starts) from outside:
  open      Playback() to the first frame handed to the stage (the frame signal; its first paint too)
  seek      seek(t) to the frame for t handed to the stage, at frame times far apart (exact: the frame-numbered
            file's number is read off the picture; corpus files by the frame's time); a keyframe or any other
            picture handed over first is counted
  step      step(+1) x10 then step(-1) x10 from a paused frame: to the next (previous) frame handed over
  play      play(until=start + seconds) for --seconds: CPU (% of one core, processor cycles, the whole tree),
            private memory (USS, the whole tree) at the end, frames handed to the stage, frames missing (numbers
            or times skipped), late (handed over more than a frame after the median offset of wall time to frame
            time), and the stop at `until` (the last frame's number must be until's, and none after it)
  strip     timeline_pictures (24 pictures 48 tall) for a 30 s and a 10 min file: time, count, and where each
            picture lands (its frame number read off it) against where it should
  probe     media.probe (ffmpeg), reelport.probe (reelport), playback.probe uncached (editor): time and its
            answers against the corpus manifest / the generated files

Controls (each must fail as it should, else the row it guards is "not tested"):
  * the frame reader reads FFmpeg's own frame N of the coded file as N, and the off-by-one reading N + 1 fails
  * waiting for a frame with no command sent times out (no stale frame counts)
  * the CPU meter: an idle child under 2 % of a core, a busy loop 90 to 110 %
  * the strip check fails against pictures one slot later; the probe check fails against a height 2 off
Test media: work/m10/make_media.py (FFmpeg only); the corpus: players.WORK / "corpus" (corpus.py)."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
if "--child" in sys.argv:
    # the base interpreter finds the venv's packages through PYTHONPATH, which skips their .pth files: read them, so
    # editable installs (reelport) load in the child as in the venv
    import site
    for _p in [p for p in sys.path if p.lower().endswith("site-packages")]:
        site.addsitedir(_p)

import measure
import players

ROOT = players.ROOT
WORK = players.WORK
MEDIA = WORK / "m10" / "media"
CORPUS = WORK / "corpus"
BOX = (960, 540)           # the stage's picture, as the editor sizes the player for a 960 x 540 picture at 100 %
BAND = 180 / 720           # the frame number's band: the top quarter of the coded files
CODED_SEEKS = (630, 135, 819, 363, 531, 241, 47, 708)    # frame numbers, far apart, mostly not keyframes
CORPUS_SEEKS = (35, 8, 52, 20, 44, 14, 27, 5)            # seconds (measure.SEEK_TARGETS), on frame times
STEPS = 10
WAIT = 4.0                 # seconds a seek or step may take before it counts as missed


# ---------------------------------------------------------------- reading the pictures

def read_number(image, w: int | None = None, h: int | None = None) -> int:
    """The frame number in the band along the top of a coded frame (a QImage or a Pillow picture)."""
    if hasattr(image, "pixel"):          # QImage
        w, h = image.width(), image.height()

        def bright(x: int, y: int) -> bool:
            p = image.pixel(x, y)
            return ((p >> 16) & 255) + ((p >> 8) & 255) + (p & 255) > 384
    else:                                # Pillow, RGB
        w, h = image.size

        def bright(x: int, y: int) -> bool:
            return sum(image.getpixel((x, y))[:3]) > 384
    y = max(0, int(h * BAND / 2))
    v = 0
    for k in range(16):
        if bright(min(w - 1, int((k + 0.5) * w / 16)), y):
            v |= 1 << k
    return v


# ---------------------------------------------------------------- back ends

def ffmpeg_playback(path: Path):
    from latheport.editor import playback
    pb = playback.FFmpegPlayback(path)
    pb.player.set_volume(0.0)
    return pb


def editor_playback(path: Path):
    from latheport.editor import playback
    playback.SOUND = False   # reelport muted (its sound clock runs), as the draft was measured
    return playback.Playback(path)


BACKENDS = {"ffmpeg": ffmpeg_playback, "editor": editor_playback}
VERSIONS = {"ffmpeg": "puretech-player 0.1.3 + FFmpeg", "editor": "latheport.editor.playback.Playback (10b)"}


def _reelport_backend():
    """Registered when reelport has frames out (interface version 5)."""
    try:
        import reelport
    except ImportError:
        return
    if not hasattr(reelport, "FrameInfo"):
        return
    from m10reelport import ReelportPlayback
    BACKENDS["reelport"] = lambda path: ReelportPlayback(path, muted=True)
    VERSIONS["reelport"] = f"reelport frames out (interface {reelport.API_VERSION})"


_reelport_backend()


# ---------------------------------------------------------------- the child: one file, one back end

def child(backend: str, path: Path, fps: float, coded: bool, seconds: float) -> None:
    from PySide6.QtCore import QEventLoop, Qt, QTimer
    from PySide6.QtWidgets import QApplication

    from latheport.editor.stage import Stage

    t_start = time.perf_counter()
    if backend == "editor":
        from latheport.editor import playback
        playback.warm()   # as EditorWindow does first, when one of its files is a video
    app = QApplication.instance() or QApplication([])
    out: dict = {"backend": backend, "file": path.name}

    class Sink(Stage):
        def __init__(self):
            super().__init__()
            self.paints = 0
            self.frames: list[tuple[float, float, int]] = []   # (wall, seconds, number or -1)
            self.sized = False

        def paintEvent(self, e):
            super().paintEvent(e)
            if self.picture is not None:
                self.paints += 1

        def got(self, image, secs: float) -> None:
            n = read_number(image) if coded else -1
            self.frames.append((time.perf_counter(), secs, n))
            if not self.sized:
                self.sized = True
                self.set_picture(image, (image.width(), image.height()))
            else:
                self.set_live(image)

    sink = Sink()
    # A window wholly off the screens is never painted (Qt: not exposed), so this one keeps 40 x 40 pixels on the
    # primary screen's bottom-right corner, fully transparent and click-through: Windows paints it, nobody sees it
    sink.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
    sink.setAttribute(Qt.WA_ShowWithoutActivating)
    screen = app.primaryScreen().geometry()
    sink.setGeometry(screen.right() - 40, screen.bottom() - 40, *BOX)
    sink.setWindowOpacity(0.0)
    sink.show()
    app.processEvents()

    def pump(until) -> bool:
        """Runs the event loop until until() holds or WAIT passes; True when it held."""
        end = time.perf_counter() + WAIT
        loop = QEventLoop()
        while time.perf_counter() < end:
            if until():
                return True
            QTimer.singleShot(2, loop.quit)
            loop.exec()
        return until()

    def settle(s: float) -> None:
        end = time.perf_counter() + s
        loop = QEventLoop()
        while time.perf_counter() < end:
            QTimer.singleShot(5, loop.quit)
            loop.exec()

    def matches(f, number: int | None, secs: float | None) -> bool:
        if number is not None and coded:
            return f[2] == number
        return secs is not None and abs(f[1] - secs) < 0.25 / fps

    def wait_for(t0: float, k0: int, number: int | None, secs: float | None) -> tuple[float | None, int]:
        """ms from t0 until a frame handed over after index k0 is the one wanted, and how many others came first."""
        hit: list = []

        def found() -> bool:
            for i, f in enumerate(sink.frames[k0:]):
                if matches(f, number, secs):
                    hit.append((f[0], i))
                    return True
            return False
        if not pump(found):
            return None, len(sink.frames) - k0
        return round((hit[0][0] - t0) * 1000, 1), hit[0][1]

    # what the editor does before it opens the player: the stage's first picture (FFmpeg's still, and the
    # facts); the editor's own warm-up began where its window did, before the window was made
    from latheport.editor import frames as framing
    framing.load_frame(path, path.suffix.lstrip(".").lower())
    out["before_open_ms"] = round((time.perf_counter() - t_start) * 1000, 1)
    t0 = time.perf_counter()
    pb = BACKENDS[backend](path)
    pb.frame.connect(sink.got)
    pb.set_size(*BOX)
    out["engine"] = getattr(pb, "engine", backend)
    if not pump(lambda: sink.frames):
        out["error"] = "no first frame"
        print(json.dumps(out), flush=True)
        pb.close()
        return
    out["open_ms"] = round((sink.frames[0][0] - t0) * 1000, 1)
    out["first_size"] = [sink.picture.width(), sink.picture.height()] if sink.picture is not None else None
    out["first_number"] = sink.frames[0][2]
    out["first_seconds"] = round(sink.frames[0][1], 4)
    pump(lambda: sink.paints > 0)
    settle(0.5)

    # control: nothing asked, nothing new handed over counts
    k0 = len(sink.frames)
    t = time.perf_counter()
    end = t + 1.0
    while time.perf_counter() < end:
        settle(0.05)
    stale = [f for f in sink.frames[k0:]]
    out["control_no_command_no_frame"] = not stale

    # seeks
    seeks = []
    targets = [(n, n / fps) for n in CODED_SEEKS] if coded else [(round(s * fps), round(s * fps) / fps) for s in CORPUS_SEEKS]
    for n, secs in targets:
        k0 = len(sink.frames)
        t = time.perf_counter()
        pb.seek(secs)
        ms, before = wait_for(t, k0, n, secs)
        settle(0.4)
        last = sink.frames[-1] if len(sink.frames) > k0 else None
        exact = last is not None and matches(last, n, secs)
        seeks.append({"target": n, "ms": ms, "others_first": before, "exact": exact,
                      "landed": (last[2] if coded else round(last[1] * fps)) if last else None,
                      "off_by_one": last is not None and coded and last[2] == n + 1})
    out["seeks"] = seeks

    # steps: from a paused frame, on then back
    start_n = 300 if coded else round(10 * fps)
    k0 = len(sink.frames)
    pb.seek(start_n / fps)
    wait_for(time.perf_counter(), k0, start_n, start_n / fps)
    settle(0.4)
    steps = {"on": [], "back": [], "exact_on": 0, "exact_back": 0, "others_first": 0, "missed": 0}
    cur = start_n
    for kind, d in (("on", 1), ("back", -1)):
        for _ in range(STEPS):
            want = cur + d
            k0 = len(sink.frames)
            t = time.perf_counter()
            pb.step(d)
            ms, before = wait_for(t, k0, want, want / fps)
            settle(0.25)
            last = sink.frames[-1] if len(sink.frames) > k0 else None
            if ms is None:
                steps["missed"] += 1
                if last is not None:
                    cur = last[2] if coded else round(last[1] * fps)
                continue
            steps[kind].append(ms)
            steps["others_first"] += before
            if last is not None and matches(last, want, want / fps):
                steps[f"exact_{kind}"] += 1
            cur = want
    out["steps"] = steps

    # play for `seconds`, stopping at `until`
    s_n = 90 if coded else round(5 * fps)
    k0 = len(sink.frames)
    pb.seek(s_n / fps)
    wait_for(time.perf_counter(), k0, s_n, s_n / fps)
    settle(0.5)
    until = s_n / fps + seconds
    k0 = len(sink.frames)
    print("PLAYING", flush=True)
    t_play = time.perf_counter()
    pb.play(until=until)
    settle(seconds + 0.3)
    print("PLAYED", flush=True)
    settle(1.0)
    got = sink.frames[k0:]
    out["play"] = played(got, fps, coded, until, t_play, seconds)
    out["play"]["paints"] = sink.paints
    out["play"]["playing_after"] = bool(pb.playing)
    out["stats"] = backend_stats(pb)
    pb.close()
    settle(0.3)
    # a second open in the same process, as the editor opens clip after clip (reelport's device is pooled by then)
    k0 = len(sink.frames)
    t0 = time.perf_counter()
    pb = BACKENDS[backend](path)
    pb.frame.connect(sink.got)
    pb.set_size(*BOX)
    out["reopen_ms"] = round((sink.frames[k0][0] - t0) * 1000, 1) if pump(lambda: len(sink.frames) > k0) else None
    print(json.dumps(out), flush=True)
    pb.close()
    sink.close()


def played(got: list, fps: float, coded: bool, until: float, t_play: float, seconds: float) -> dict:
    """What playing handed to the stage: counts, frames missing, late ones, and the stop at until."""
    want_last = round(until * fps)
    nums = [f[2] for f in got] if coded else [round(f[1] * fps) for f in got]
    distinct = sorted(set(nums))
    first, last = (distinct[0], distinct[-1]) if distinct else (None, None)
    missing = (last - first + 1 - len(distinct)) if distinct else None
    offsets = [f[0] - t_play - (n - nums[0]) / fps for f, n in zip(got, nums)]
    med = statistics.median(offsets) if offsets else 0.0
    late = sum(1 for o in offsets if o - med > 1.0 / fps)
    after = [n for n in nums if n > want_last]
    k = len(offsets)
    trace = [round(offsets[min(k - 1, int(q * (k - 1)))] * 1000, 1) for q in (0, 0.1, 0.25, 0.5, 0.75, 0.9, 1)] if k else []
    return {"offset_ms_at": trace,"handed_over": len(got), "distinct": len(distinct), "first": first, "last": last, "missing": missing,
            "repeats": len(got) - len(distinct), "late": late,
            "lateness_p90_ms": round((measure.pct([o - med for o in offsets], 0.9)) * 1000, 1) if offsets else None,
            "until_frame": want_last, "stopped_at_until": last == want_last, "frames_after_until": len(after),
            "expected": round(seconds * fps) + 1}


def backend_stats(pb) -> dict:
    own = getattr(pb, "stats", None)
    if callable(own):
        return dict(own())
    p = getattr(pb, "player", None)
    s = getattr(p, "stats", None)
    if callable(s):
        s = s()
    return dict(s) if isinstance(s, dict) else {}


# ---------------------------------------------------------------- the parent

def child_tree(psutil, pid: int) -> list[int]:
    try:
        p = psutil.Process(pid)
        return [pid] + [c.pid for c in p.children(recursive=True)]
    except psutil.Error:
        return []


def launch(backend: str, path: Path, fps: float, coded: bool, seconds: float, psutil) -> dict:
    exe, env = players.python()
    env = dict(env, PYTHONPATH=os.pathsep.join([env.get("PYTHONPATH", ""), str(ROOT)]))
    cmd = [exe, str(Path(__file__).resolve()), "--child", backend, str(path), f"{fps}", str(int(coded)), f"{seconds}"]
    proc, job = players.start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, env=env, cwd=str(WORK), creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    errs: list[str] = []
    threading.Thread(target=lambda: errs.extend(proc.stderr), daemon=True).start()
    result: dict = {}
    window = None
    usage = None
    try:
        for line in proc.stdout:
            line = line.strip()
            if line == "PLAYING":
                window = measure.Window(lambda: child_tree(psutil, proc.pid), psutil)
            elif line == "PLAYED" and window is not None:
                usage = window.result()
            elif line.startswith("{"):
                result = json.loads(line)
                break
        proc.wait(timeout=30)
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        result.setdefault("error", str(e))
    finally:
        job.close()
    if usage:
        result.setdefault("play", {}).update(usage)
    result["exit_code"] = proc.returncode
    if not result.get("open_ms"):
        result["stderr"] = "".join(errs)[-2000:]
    return result


def summarise(runs: list[dict]) -> dict:
    ok = [r for r in runs if r.get("open_ms")]
    seeks = [s for r in ok for s in r.get("seeks", [])]
    steps_on = [x for r in ok for x in r.get("steps", {}).get("on", [])]
    steps_back = [x for r in ok for x in r.get("steps", {}).get("back", [])]
    plays = [r["play"] for r in ok if r.get("play")]

    def med(key: str, rows=plays):
        v = [p[key] for p in rows if p.get(key) is not None]
        return round(statistics.median(v), 1) if v else None
    return {
        "launches": len(runs), "failed": len(runs) - len(ok),
        "open": measure.summary([r["open_ms"] for r in ok]),
        "reopen": measure.summary([r["reopen_ms"] for r in ok if r.get("reopen_ms") is not None]),
        "seek": {**measure.summary([s["ms"] for s in seeks if s["ms"] is not None]),
                 "exact": sum(s["exact"] for s in seeks), "of": len(seeks),
                 "missed": sum(s["ms"] is None for s in seeks), "others_first": sum(s["others_first"] for s in seeks),
                 "off_by_one": sum(bool(s["off_by_one"]) for s in seeks)},
        "step_on": {**measure.summary(steps_on), "exact": sum(r["steps"]["exact_on"] for r in ok)},
        "step_back": {**measure.summary(steps_back), "exact": sum(r["steps"]["exact_back"] for r in ok)},
        "step_missed": sum(r["steps"]["missed"] for r in ok),
        "play": {"cpu_pct_of_one_core": med("cpu_pct_of_one_core"), "private_mb": med("private_mb"),
                 "processes_seen": med("processes_seen"), "handed_over": med("handed_over"),
                 "expected": med("expected"), "missing": med("missing"), "late": med("late"),
                 "lateness_p90_ms": med("lateness_p90_ms"),
                 "stopped_at_until": sum(bool(p.get("stopped_at_until")) for p in plays),
                 "frames_after_until": sum(p.get("frames_after_until") or 0 for p in plays), "of": len(plays)},
        "no_command_no_frame": all(r.get("control_no_command_no_frame") for r in ok) if ok else None,
    }


def files(names: list[str], only: set[str] | None = None) -> list[tuple[Path, float, bool]]:
    out = [f for f in _files(names) if not only or f[0].name in only]
    return out


def _files(names: list[str]) -> list[tuple[Path, float, bool]]:
    out = []
    if "coded30" in names:
        out.append((MEDIA / "coded30.mp4", 30.0, True))
    if "corpus" in names:
        man = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
        for name, info in man["files"].items():
            v = info.get("video")
            if v:
                num, _, den = v["fps"].partition("/")
                out.append((CORPUS / name, float(num) / float(den or 1), False))
    return out


def sessions(backends: list[str], names: list[str], rounds: int, seconds: float, psutil, only=None) -> dict:
    res: dict = {}
    for path, fps, coded in files(names, only):
        row: dict = {b: [] for b in backends}
        for i in range(rounds):
            order = backends if i % 2 == 0 else backends[::-1]
            for b in order:
                r = launch(b, path, fps, coded, seconds, psutil)
                row[b].append(r)
                print(f"    {path.name} {b} round {i + 1}: open {r.get('open_ms')} ms, cpu "
                      f"{r.get('play', {}).get('cpu_pct_of_one_core')} %, {r.get('error', '')}", flush=True)
                measure.pause_between()
        res[path.name] = {b: {"summary": summarise(runs), "runs": runs} for b, runs in row.items()}
        for b in backends:
            s = res[path.name][b]["summary"]
            print(f"  {path.name} {b}: open {s['open']['median_ms']} ms (again {s['reopen']['median_ms']}), seek {s['seek']['median_ms']} ms "
                  f"({s['seek']['exact']}/{s['seek']['of']} exact), step {s['step_on']['median_ms']}/"
                  f"{s['step_back']['median_ms']} ms, play {s['play']['cpu_pct_of_one_core']} % of a core, "
                  f"{s['play']['private_mb']} MB, missing {s['play']['missing']}, late {s['play']['late']}", flush=True)
    return res


# ---------------------------------------------------------------- the strip and the probe

def strip_ffmpeg(path: Path, duration: float, size: tuple[int, int]) -> list:
    from latheport.editor import playback
    return playback.timeline_pictures(path, duration, size)


def strip_editor(path: Path, duration: float, size: tuple[int, int]) -> list:
    from latheport.editor import playback
    return playback.strip_pictures(path, duration, size)[0]


STRIPS = {"ffmpeg": strip_ffmpeg, "editor": strip_editor}


def probe_ffmpeg(path: Path) -> dict:
    from latheport.converters import media
    return media.probe(path)


def probe_editor(path: Path) -> dict:
    from latheport.editor import playback
    playback._probed.clear()   # as the editor's first open of the file: nothing kept yet
    return playback.probe(path)


PROBES = {"ffmpeg": probe_ffmpeg, "editor": probe_editor}


def _reelport_tools():
    try:
        import reelport
    except ImportError:
        return
    if hasattr(reelport, "probe"):
        from m10reelport import probe_facts
        PROBES["reelport"] = probe_facts
    if hasattr(reelport, "strip"):
        from m10reelport import strip_pictures
        STRIPS["reelport"] = strip_pictures


_reelport_tools()


def strip_landing(pictures: list, duration: float, fps: float, shift: int = 0) -> dict:
    """Where each picture lands (its frame number) against slot i's time (i + 0.5) * duration / count, shifted by
    `shift` slots for the control."""
    n = len(pictures)
    errs = []
    for i, p in enumerate(pictures):
        got = read_number(p) / fps
        want = (i + shift + 0.5) * duration / max(n, 1)
        errs.append(abs(got - want))
    return {"count": n, "max_error_s": round(max(errs), 3) if errs else None,
            "median_error_s": round(statistics.median(errs), 3) if errs else None}


def strips(backends: list[str], rounds: int) -> dict:
    res: dict = {}
    # limits: 3 frames for the short file (every frame decoded), one GOP (2 s) for the long one (keyframes only)
    for name, duration, limit in (("coded30.mp4", 30.0, 0.1), ("coded600.mp4", 600.0, 2.0)):
        path = MEDIA / name
        row: dict = {b: [] for b in backends if b in STRIPS}
        land: dict = {}
        for i in range(rounds):
            for b in (list(row) if i % 2 == 0 else list(row)[::-1]):
                t = time.perf_counter()
                pics = STRIPS[b](path, duration, (1280, 720))
                row[b].append(round((time.perf_counter() - t) * 1000, 1))
                if b not in land:
                    size = list(pics[0].size) if pics else None
                    land[b] = {**strip_landing(pics, duration, 30.0), "size": size,
                               "control_one_slot_later": strip_landing(pics, duration, 30.0, 1)}
        res[name] = {}
        for b, ms in row.items():
            ld = land[b]
            ok = ld["count"] == 24 and ld["max_error_s"] is not None and ld["max_error_s"] <= limit
            ctl = ld["control_one_slot_later"]["max_error_s"] is not None and ld["control_one_slot_later"]["max_error_s"] > limit
            res[name][b] = {**measure.summary(ms), "samples_ms": ms, "landing": ld, "limit_s": limit,
                            "lands_right": ok if ctl else None, "control_fails_as_it_should": ctl}
            print(f"  strip {name} {b}: {res[name][b]['median_ms']} ms, {ld['count']} pictures {ld['size']}, "
                  f"max error {ld['max_error_s']} s (limit {limit}), control {'ok' if ctl else 'FAILED'}", flush=True)
    return res


def probe_expectations() -> list[tuple[Path, dict]]:
    out = [(MEDIA / "coded30.mp4", {"duration": 30.0, "width": 1280, "height": 720, "fps": 30.0, "audio": True}),
           (MEDIA / "coded600.mp4", {"duration": 600.0, "width": 1280, "height": 720, "fps": 30.0, "audio": True}),
           (MEDIA / "turned90.mp4", {"duration": 30.0, "width": 720, "height": 1280, "fps": 30.0, "audio": True}),
           (MEDIA / "turned270.mkv", {"duration": 30.0, "width": 720, "height": 1280, "fps": 30.0, "audio": True})]
    man = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    for name, info in man["files"].items():
        v = info.get("video")
        want = {"duration": float(info["duration_s"]), "audio": bool(info.get("audio"))}
        if v:
            num, _, den = v["fps"].partition("/")
            want.update(width=v["width"], height=v["height"], fps=float(num) / float(den or 1))
        out.append((CORPUS / name, want))
    return out


def probe_matches(got: dict, want: dict, height_off: int = 0) -> tuple[bool, list[str]]:
    """Whether a probe's answer is the file's; height_off (the control) puts the height 2 off, or the length
    1 s off for a sound file."""
    bad = []
    if abs(float(got.get("duration") or 0) - want["duration"] - (height_off / 2 if "width" not in want else 0)) > 0.1:
        bad.append(f"duration {got.get('duration')} for {want['duration']}")
    if bool(got.get("audio")) != want["audio"]:
        bad.append(f"audio {got.get('audio')}")
    if "width" in want:
        if (got.get("width"), got.get("height")) != (want["width"], want["height"] + height_off):
            bad.append(f"size {got.get('width')}x{got.get('height')} for {want['width']}x{want['height'] + height_off}")
        if abs(float(got.get("fps") or 0) - want["fps"]) > 0.01:
            bad.append(f"fps {got.get('fps')} for {want['fps']}")
    return not bad, bad


def probes(backends: list[str], rounds: int) -> dict:
    res: dict = {}
    for path, want in probe_expectations():
        res[path.name] = {}
        row: dict = {b: [] for b in backends if b in PROBES}
        answers: dict = {}
        for i in range(rounds):
            for b in (list(row) if i % 2 == 0 else list(row)[::-1]):
                t = time.perf_counter()
                try:
                    got = PROBES[b](path)
                except Exception as e:  # noqa: BLE001 - a probe that fails is reported, the run goes on
                    got = {"error": f"{type(e).__name__}: {e}"}
                row[b].append(round((time.perf_counter() - t) * 1000, 1))
                answers.setdefault(b, got)
        for b, ms in row.items():
            got = answers[b]
            ok, why = probe_matches(got, want)
            ctl_ok, _ = probe_matches(got, want, height_off=2)
            res[path.name][b] = {**measure.summary(ms), "samples_ms": ms, "answer": got,
                                 "matches": ok if not ctl_ok else None, "why": why,
                                 "control_fails_as_it_should": not ctl_ok}
            print(f"  probe {path.name} {b}: {res[path.name][b]['median_ms']} ms, "
                  f"{'matches' if ok else 'DIFFERS: ' + '; '.join(why)}", flush=True)
    return res


# ---------------------------------------------------------------- controls

def controls(psutil) -> list[dict]:
    out = []
    idle = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil)
    out.append(measure.control("cycles_idle_process_near_0", idle["cpu_pct_of_one_core"] < 2.0,
                               f"{idle['cpu_pct_of_one_core']}% of a core, want < 2"))
    busy = measure.cpu_of(measure.helper("while True: pass"), psutil)
    out.append(measure.control("cycles_busy_loop_near_100", 90.0 <= busy["cpu_pct_of_one_core"] <= 110.0,
                               f"{busy['cpu_pct_of_one_core']}% of a core, want 90..110"))
    # the frame reader on FFmpeg's own frame 77 of the coded file, at the stage's size
    from PIL import Image

    from latheport import engines
    raw = subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(MEDIA / "coded30.mp4"),
                          "-vf", f"select=eq(n\\,77),scale={BOX[0]}:{BOX[1]}", "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    got = read_number(Image.frombytes("RGB", BOX, raw[:BOX[0] * BOX[1] * 3]))
    out.append(measure.control("frame_reader_reads_ffmpegs_frame_77", got == 77, f"read {got}, want 77"))
    out.append(measure.control("frame_reader_off_by_one_fails", got != 78, f"read {got}, the control wants not 78"))
    return out


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        _, _, backend, path, fps, coded, seconds = sys.argv
        child(backend, Path(path), float(fps), coded == "1", float(seconds))
        return
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--backends", default="ffmpeg")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--files", default="coded30,corpus")
    ap.add_argument("--skip", default="")
    ap.add_argument("--only", default="", help="sessions: these files only (names, comma-separated)")
    ap.add_argument("--seconds", type=float, default=15.0)
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m10-editor-baseline.json")
    args = ap.parse_args()
    import psutil  # the launches run below normal priority; this process stays normal (it times the core's rate)
    backends = [b for b in args.backends.split(",") if b]
    for b in backends:
        if b not in BACKENDS:
            raise SystemExit(f"no back end {b} here (reelport needs frames out: interface version 5)")
    skip = set(filter(None, args.skip.split(",")))
    # the core's rate: the best of five half-second spins (three short ones landed on an efficient core here once
    # and the busy-loop control read 121 to 146 %)
    rates = []
    for _ in range(5):
        measure._rate = None
        rates.append(measure.core_rate(0.5))
    measure._rate = max(rates)
    wall = time.perf_counter()
    res = {"scorecard": "M10 editor video path", "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
           "machine": measure.machine(), "backends": {b: VERSIONS[b] for b in backends},
           "settings": {"rounds": args.rounds, "files": args.files, "only": args.only, "seconds": args.seconds, "box": list(BOX),
                        "seeks_coded": list(CODED_SEEKS), "seeks_corpus_s": list(CORPUS_SEEKS), "steps": STEPS},
           "controls": controls(psutil)}
    measure.save(res, args.out)
    if "probe" not in skip:
        res["probe"] = probes(backends, max(3, args.rounds))
        measure.save(res, args.out)
    if "strip" not in skip:
        res["strip"] = strips(backends, max(3, args.rounds))
        measure.save(res, args.out)
    if "session" not in skip:
        res["sessions"] = sessions(backends, [n for n in args.files.split(",") if n], args.rounds, args.seconds, psutil,
                                   set(filter(None, args.only.split(","))) or None)
    res["wall_s"] = round(time.perf_counter() - wall)
    measure.save(res, args.out)
    print(f"done in {res['wall_s']} s -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
