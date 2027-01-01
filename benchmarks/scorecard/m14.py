"""M14: discs against VLC 3.0.24. Stage 14a: the baseline. Every test disc of the kit (work/m14/make_discs.py: our
DVDs as folders and as UDF bridge images, our Blu-rays as folders and as tsMuxeR images) and the public-domain DVD
images (work/m14/downloads, from the Internet Archive) are opened by each player, muted. Pictures are read with
PrintWindow (the player's video window as Windows composes it; never a screen grab), so nothing else on the screen
is read.

  lists      what VLC's title and chapter lists show (rc "title", then each title's "chapter" count and
             "get_length"), against the truth (truth.json: dvdauthor's XML, tsMuxeR's meta files)
  menu       launch to the first menu picture (the disc's own start: our DVDs' root menu, read off the picture's
             seconds boxes; the downloaded discs: the first picture); one untimed launch each, then --runs launches,
             players taking turns
  title      launch on title 1 (VLC: MRL#1) to a picture of title 1 (its source seconds on the picture)
  chapter    chapter_n, then chapter_p, while title 1 plays: from the command to a picture of the asked chapter
  switch     title 2 asked while title 1 plays: to a picture of title 2
  seek       a seek to 60 % of title 1: to a picture of that second
  steady     CPU (cycles, % of one core) and private memory of the player's processes over --seconds from 3 s in,
             frames shown and dropped (VLC's "frames displayed" and "frames lost") while title 1 plays

Controls (each a measure that must fail): the CPU and memory readers (an idle process near 0 %, a busy loop near
100 %, a 200 MB allocation); the picture detector on a black and on a flat grey window (no picture) and on colour bars
(a picture), all through PrintWindow; for menu, title, chapter, switch and seek, waiting for a wrong target (another
title's or chapter's seconds) must time out; the list comparison against a truth with one chapter added and one title
added must report both; the frame count must match the clock. The protected-looking control disc (dvd-protected) is
never opened by any player: the scorecard refuses it, and any disc whose VOBs carry scrambled marks.

reelport and Latheport can't open a disc yet, so the timed lines above are VLC's alone ("today"): they are given each
of our discs' folders, its VIDEO_TS.IFO or index.bdmv, and its image, and what happens is recorded (reelport's open
error or picture, Latheport's quickplay answer, the list `latheport play` makes from a folder, and whether a picture
comes, saved under work/m14/build/today). Where a picture comes, that first run is untimed and three more are timed.

    python benchmarks/scorecard/m14.py --players vlc,reelport,latheport --baseline
        --out benchmarks/scorecard/results/m14-baseline.json        (14a; about 30 minutes)
    python benchmarks/scorecard/m14.py --stage 14d --runs 5 --seconds 20
        --out benchmarks/scorecard/results/m14-14d.json             (14d: dvd-ntsc played whole, menus; about
                                                                    16 minutes; see stage14d)
    python benchmarks/scorecard/m14.py --stage 14e --runs 5 --nav-runs 3 --seconds 20
        --out benchmarks/scorecard/results/m14-14e.json             (14e: Blu-ray, our discs and the two downloads;
                                                                    see stage14e)
    python benchmarks/scorecard/m14.py --stage 14f --runs 5 --nav-runs 3 --seconds 20
        --out benchmarks/scorecard/results/m14-14f.json             (14f: Latheport's player against VLC on
                                                                    dvd-ntsc, its image, bd-h264 and a public
                                                                    DVD; see stage14f)
    python benchmarks/scorecard/m14.py --stage 14f --public ia-chp-esc-training --runs 5 --nav-runs 3 --seconds 20
        --out benchmarks/scorecard/results/m14-14g.json             (14g: the same; Latheport's player runs from
                                                                    m14_latheport.py as Latheport.exe starts it, read
                                                                    from the moment rp_open returns; add
                                                                    --latheport-runner 14f for 14f's runner)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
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
from players import PlayerError

ROOT = players.ROOT
M14 = ROOT / "work" / "m14"
DISCS = M14 / "discs"
DL = M14 / "downloads"
sys.path.insert(0, str(M14))
WAIT = 10.0              # seconds a picture may take before a line counts as failed
WRONG_WAIT = 2.5         # seconds a wrong-target control waits

user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.IsWindow.argtypes = [wintypes.HWND]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wintypes.HANDLE, wintypes.DWORD]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]


# ---- PrintWindow capture ------------------------------------------------------------------------------------------
class Capture:
    """One window as Windows composes it (PrintWindow with PW_RENDERFULLCONTENT), BGRA rows top-down."""
    flags = 2                                  # PW_RENDERFULLCONTENT
    rect = staticmethod(players.window_rect)

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.w = self.h = 0
        self.screen = user32.GetDC(None)
        self.mem = gdi32.CreateCompatibleDC(self.screen)
        self.bmp = self.old = None
        self.bits = ctypes.c_void_p()

    def _size(self) -> None:
        _, _, w, h = self.rect(self.hwnd)
        if (w, h) != (self.w, self.h) and w > 0 and h > 0:
            if self.bmp:
                gdi32.SelectObject(self.mem, self.old)
                gdi32.DeleteObject(self.bmp)
            bmi = measure.BMI(biSize=40, biWidth=w, biHeight=-h, biPlanes=1, biBitCount=32)
            self.bmp = gdi32.CreateDIBSection(self.mem, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
            self.old = gdi32.SelectObject(self.mem, self.bmp)
            self.w, self.h = w, h

    def grab(self) -> bytes | None:
        if not user32.IsWindow(self.hwnd):
            return None
        self._size()
        if not self.bmp or not user32.PrintWindow(self.hwnd, self.mem, self.flags):
            return None
        return ctypes.string_at(self.bits, self.w * self.h * 4)

    def close(self) -> None:
        if self.bmp:
            gdi32.SelectObject(self.mem, self.old)
            gdi32.DeleteObject(self.bmp)
            self.bmp = None
        gdi32.DeleteDC(self.mem)
        user32.ReleaseDC(None, self.screen)


class CaptureClient(Capture):
    """A window's client area only (PW_CLIENTONLY | PW_RENDERFULLCONTENT): reelport's window is a top-level window
    with a frame, its picture fitted in the client area."""
    flags = 3
    rect = staticmethod(players.client_rect)


def picture(raw: bytes, w: int, h: int) -> tuple[float, float]:
    """Mean and spread of every 24th pixel's B, G, R in the middle 80 % (measure.Grab.picture's rule)."""
    px = bytearray()
    for row in range(h // 10, h * 9 // 10, 24):
        line = raw[row * w * 4 + w // 10 * 4:row * w * 4 + w * 9 // 10 * 4]
        px += line[0::96] + line[1::96] + line[2::96]
    if len(px) < 2:
        return 0.0, 0.0
    return statistics.fmean(px), statistics.pstdev(px)


def is_picture(raw: bytes | None, w: int, h: int) -> bool:
    if raw is None:
        return False
    mean, spread = picture(raw, w, h)
    return mean > measure.BRIGHT and spread > measure.SPREAD


def fitted(w: int, h: int, dar: float) -> tuple[float, float, float, float]:
    """Where a picture of display aspect `dar` sits in a w x h video window (letterboxed or pillarboxed)."""
    if w / h > dar:
        pw, ph = h * dar, h
    else:
        pw, ph = w, w / dar
    return (w - pw) / 2, (h - ph) / 2, pw, ph


def code_boxes(fw: int, fh: int):
    """corpus.code_boxes (make_discs.code_boxes): the seconds and frame boxes in the frame's own pixels."""
    import make_discs
    return make_discs.code_boxes(fw, fh)


def read_second(raw: bytes | None, w: int, h: int, frame: tuple[int, int], dar: float) -> int | None:
    """The source second drawn in the picture's boxes (7 bits, white = 1); None without a picture."""
    if raw is None or not w or not h:
        return None
    ox, oy, pw, ph = fitted(w, h, dar)
    fw, fh = frame
    secs, _ = code_boxes(fw, fh)
    value = 0
    for k, (bx, by, s) in enumerate(secs):
        x = int(ox + (bx + s / 2) * pw / fw)
        y = int(oy + (by + s / 2) * ph / fh)
        if not (0 <= x < w and 0 <= y < h):
            return None
        i = (y * w + x) * 4
        if raw[i] + raw[i + 1] + raw[i + 2] > 3 * 128:
            value |= 1 << k
    return value


# ---- the discs ----------------------------------------------------------------------------------------------------
def mrl(scheme: str, path: Path, title: int | None = None) -> str:
    p = path.resolve().as_posix()
    return f"{scheme}:///{p}{'/' if path.is_dir() else ''}{'' if title is None else f'#{title}'}"


def disc_entries() -> list[dict]:
    """Our discs (folder and image each) and the downloaded images; never the protected control."""
    out = []
    for name in ("dvd-ntsc", "dvd-pal", "dvd-firstplay", "bd-h264", "bd-hevc"):
        folder = DISCS / name
        truth = json.loads((folder / "truth.json").read_text("utf-8"))
        kind = truth["kind"]
        out.append({"name": name, "form": "folder", "kind": kind, "path": folder, "truth": truth})
        iso = DISCS / f"{name}.iso"
        if iso.exists():
            t = truth
            if kind == "bluray":          # tsMuxeR's image holds the first playlist only
                t = dict(truth, playlists=[p for p in truth["playlists"] if p["mpls"] == truth["iso"]["holds_playlist"]])
            out.append({"name": name, "form": "image", "kind": kind, "path": iso, "truth": t})
    for iso in sorted(DL.glob("ia-*/*.[iI][sS][oO]")):
        kind = "bluray" if iso.parent.name in BD_DOWNLOADS else "dvd"
        out.append({"name": iso.parent.name, "form": "image", "kind": kind, "path": iso, "truth": None})
    return out


BD_DOWNLOADS = ("ia-bbb-avchd", "ia-sita-bluray")      # 14e's two Blu-ray (BDMV) images


def bd_protected_files(entry: dict) -> list[str]:
    """Files under AACS/ or BDSVM/ (reelport's listing of the disc's files, nothing played)."""
    import reelport as rp
    with rp.Disc(entry["path"]) as d:
        return [f["path"] for f in d.files if re.match(r"(?i)/?(AACS|BDSVM)/", f["path"])]


def marked(entry: dict) -> str | None:
    """Why a disc must not be opened (the protected control, or VOBs marked scrambled), or None."""
    if "protected" in entry["name"]:
        return "the protected-looking control is never opened"
    if entry["kind"] == "bluray":
        found = bd_protected_files(entry)
        return f"protection files on the disc ({', '.join(found[:2])})" if found else None
    import make_discs
    if entry["kind"] == "dvd" and entry["form"] == "folder":
        for vob in (entry["path"] / "VIDEO_TS").glob("*.VOB"):
            f = make_discs.pes_flags(vob.read_bytes())
            if f["scrambled"]:
                return f"{vob.name}: {f['scrambled']} PES packets marked scrambled"
    if entry["kind"] == "dvd" and entry["form"] == "image":
        if entry["truth"] is not None:
            return marked(dict(entry, form="folder", path=DISCS / entry["name"]))
        checks = M14 / "checks14a.json"
        if not checks.exists():
            return "not checked for scrambled marks (run work/m14/checks14a.py)"
        rows = {r["disc"]: r for r in json.loads(checks.read_text("utf-8"))["flags"]}
        row = rows.get(entry["name"])
        if not row or row["status"] != "pass":
            return "its scrambled-mark check did not pass"
    return None


def frame_of(entry: dict, title: dict | None) -> tuple[tuple[int, int], float]:
    """(frame size, display aspect) of a title of our discs."""
    if entry["kind"] == "bluray":
        return (1920, 1080), 16 / 9
    if entry["truth"] is None:
        return None, None
    fmt = entry["truth"]["format"]
    size = (720, 480) if fmt == "ntsc" else (720, 576)
    return size, 16 / 9 if (title or {}).get("aspect", "4:3") == "16:9" else 4 / 3


def titles_of(entry: dict) -> list[dict]:
    """Truth titles in a common shape: number, source start, length, chapter starts (authored where known), aspect."""
    t = entry["truth"]
    if t is None:
        return []
    if t["kind"] == "dvd":
        return [{"n": x["title"], "start": x["source_start"], "length": x["length"],
                 "chapters": x.get("chapters_authored") or x["chapters"], "aspect": x["aspect"]} for x in t["titles"]]
    return [{"n": int(p["mpls"][:5]), "start": p["source_start"], "length": p["length"], "chapters": p["chapters"],
             "aspect": "16:9", "mpls": p["mpls"]} for p in t["playlists"]]


def first_menu_of(entry: dict) -> dict | None:
    """What the disc shows first: our DVDs' root menu (or, without one, title 1); our Blu-rays their first title."""
    t = entry["truth"]
    if t is None:
        return None
    if t["kind"] == "dvd":
        root = next((m for m in t["menus"] if m["domain"] == "vmgm"), None)
        if root:                       # VMGM menus are 4:3 on our discs; a still one shows its first second
            return {"what": "root menu", "start": root["source_second"], "length": 12, "aspect": "4:3"}
        first = titles_of(entry)[0]
        return {"what": "title 1 (first play)", **first}
    return None


# ---- VLC on a disc -----------------------------------------------------------------------------------------------
class VLCDisc(players.VLC):
    """VLC 3.0.24 (players.VLC: its own settings in work/, rc on localhost, --gain=0) opened on a disc MRL."""
    def __init__(self, target: str, extra: list[str] | None = None):
        self.path = Path(target)
        self.target = target
        self.proc = self.job = None
        self.port = players.free_port()
        cmd = [str(players.VLC_EXE), *players.vlc_args(self.port), *(extra or []), target]
        self.proc, self.job = players.start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, cwd=str(players.WORK))
        self.sock = None
        self.main = self.fitted = None
        self._lock = threading.Lock()
        self.dialog: str | None = None

    def check(self) -> None:
        if not self.alive():
            raise PlayerError(f"VLC quit (exit code {self.proc.returncode})")
        tops = players.windows_of({self.proc.pid})
        others = [players._title(t) for t in tops if "VLC media player" not in players._title(t)]
        if others:
            self.dialog = others[0]
            raise PlayerError(f"VLC shows a window: {others[0]!r} (not clicked; run stopped)")

    def video_window(self):
        """The innermost visible video window (VLC nests its Direct3D window inside a video output window)."""
        best = None
        for top in players.windows_of({self.proc.pid}):
            for child in players.children_of(top):
                if players._class(child).startswith("VLC video output") and players.user32.IsWindowVisible(child):
                    _, _, w, h = players.client_rect(child)
                    if w >= 64 and h >= 64 and (best is None or w * h <= best[1]):
                        best = (child, w * h)
        return best[0] if best else None

    def title_state(self) -> tuple[int, int] | None:
        m = re.search(r"title (-?\d+)/(\d+)", self.command("title", until="returned", timeout=2.0))
        return (int(m.group(1)), int(m.group(2))) if m else None

    def chapter_state(self) -> tuple[int, int] | None:
        m = re.search(r"chapter (-?\d+)/(\d+)", self.command("chapter", until="returned", timeout=2.0))
        return (int(m.group(1)), int(m.group(2))) if m else None

    def number(self, cmd: str) -> int | None:
        for line in self.command(cmd, timeout=2.0).splitlines():
            if line.strip().lstrip("-").isdigit():
                return int(line.strip())
        return None


def watch(p: VLCDisc, t0: float, timeout: float, frame=None, dar=None, want=None):
    """Seconds from t0 until the video window shows a picture (and, with `want`, a picture whose seconds boxes read
    inside want=(lo, hi)); None on timeout. Returns (elapsed, second read)."""
    end = t0 + timeout
    cap, hwnd, n = None, None, 0
    try:
        while time.perf_counter() < end:
            n += 1
            if n % 20 == 0:
                p.check()
            h = p.video_window()
            if h is None:
                time.sleep(0.005)
                continue
            if h != hwnd:
                if cap:
                    cap.close()
                cap, hwnd = getattr(p, "capture", Capture)(h), h
            raw = cap.grab()
            if not is_picture(raw, cap.w, cap.h):
                continue
            if want is None:
                return time.perf_counter() - t0, None
            s = read_second(raw, cap.w, cap.h, frame, dar)
            if s is not None and want[0] <= s <= want[1]:
                return time.perf_counter() - t0, s
        return None, None
    finally:
        if cap:
            cap.close()


def last_second(p: VLCDisc, frame, dar) -> int | None:
    h = p.video_window()
    if h is None:
        return None
    cap = getattr(p, "capture", Capture)(h)
    try:
        return read_second(cap.grab(), cap.w, cap.h, frame, dar)
    finally:
        cap.close()


def status(ok: bool | None) -> str:
    return "not tested" if ok is None else ("pass" if ok else "FAIL")


def control(name: str, ok: bool | None, detail) -> dict:
    print(f"    control {name}: {status(ok)} ({detail})", flush=True)
    return {"name": name, "status": status(ok), "detail": detail}


# ---- lists --------------------------------------------------------------------------------------------------------
def vlc_lists(entry: dict, extra: list[str] | None = None) -> dict:
    """VLC's titles (rc "title": current/count) and, for each, its chapter count and length."""
    p = VLCDisc(mrl("dvd" if entry["kind"] == "dvd" else "bluray", entry["path"], 1), extra)
    try:
        p.wait_playing(15.0)
        time.sleep(1.0)
        state = p.title_state()
        if state is None:
            return {"ok": False, "error": "no reply to title"}
        count = state[1]
        rows = []
        for k in [*range(1, count), 0]:          # title 0 last: on a DVD it is the menus, where some discs stop
            p.command(f"title {k}")
            end = time.perf_counter() + 4
            while time.perf_counter() < end and (p.title_state() or (None,))[0] != k:
                time.sleep(0.1)
            time.sleep(0.8)
            p.check()
            ch = p.chapter_state()
            rows.append({"index": k, "chapters": ch[1] if ch else None, "length_s": p.number("get_length")})
        return {"ok": True, "count": count, "titles": sorted(rows, key=lambda r: r["index"])}
    except PlayerError as e:
        return {"ok": False, "error": str(e), "dialog": p.dialog}
    finally:
        p.close()
        measure.pause_between()


def compare_lists(vlc: dict, truth: list[dict], kind: str = "dvd") -> dict:
    """Each truth title matched to a VLC title of the same length (1 s either way), then chapter counts compared.
    On a DVD, VLC's title 0 is its menus entry (its "chapters" are the menus), not a title; titles of length 0 are
    not titles either."""
    if not vlc.get("ok"):
        return {"status": "not tested", "why": vlc.get("error")}
    real = [r for r in vlc["titles"] if (r["length_s"] or 0) > 0 and not (kind == "dvd" and r["index"] == 0)]
    used, rows, ok = set(), [], True
    for t in truth:
        m = next((r for r in real if r["index"] not in used and r["length_s"] is not None
                  and abs(r["length_s"] - t["length"]) <= 1), None)
        if m is None:
            rows.append({"truth": t["n"], "length": t["length"], "found": None})
            ok = False
            continue
        used.add(m["index"])
        good = m["chapters"] == len(t["chapters"])
        ok &= good
        rows.append({"truth": t["n"], "length": t["length"], "vlc_index": m["index"], "vlc_length": m["length_s"],
                     "chapters_truth": len(t["chapters"]), "chapters_vlc": m["chapters"], "chapters_match": good})
    extra = [r for r in real if r["index"] not in used]
    ok &= not extra
    return {"status": status(ok), "titles_truth": len(truth), "titles_vlc": len(real), "rows": rows,
            "vlc_extra": extra}


# ---- launches -----------------------------------------------------------------------------------------------------
def vlc_first(target: str, frame, dar, want, timeout: float = 15.0) -> dict:
    t0 = time.perf_counter()
    p = VLCDisc(target)
    try:
        t, s = watch(p, t0, timeout, frame, dar, want)
        if t is None:
            p.check()
            return {"ok": False, "kind": "timeout"}
        p.check()
        return {"ok": True, "ms": round(t * 1000, 1), "second": s}
    except PlayerError as e:
        return {"ok": False, "kind": "player_error", "error": str(e), "dialog": p.dialog}
    finally:
        p.close()
        measure.pause_between()


def runner_once(kind: str, path: Path) -> dict:
    """reelport (--runner) or Latheport (--latheport) given a disc's path, in its own process and job: what it says,
    and whether a picture comes (PrintWindow of its window) within 8 s."""
    exe, env = players.python()
    import reelport  # editable installs are found through .pth files, which PYTHONPATH doesn't read (as m12.py)
    env = dict(env, PYTHONPATH=os.pathsep.join([env["PYTHONPATH"], str(Path(reelport.__file__).parents[1]), str(ROOT)]))
    t0 = time.perf_counter()
    proc, job = players.start([exe, str(Path(__file__).resolve()), "--runner" if kind == "reelport" else "--latheport",
                               str(path)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env, cwd=str(ROOT))
    out: dict = {"ok": False}
    lines: list[str] = []

    def read():
        for line in proc.stdout:
            lines.append(line.strip())
    threading.Thread(target=read, daemon=True).start()
    try:
        end = t0 + 12
        hwnd = None
        while time.perf_counter() < end and proc.poll() is None:
            for line in lines:
                if line.startswith("HWND "):
                    hwnd = int(line.split()[1])
                if line.startswith(("OPEN ", "DONE")):
                    end = 0
            if hwnd:
                cap = Capture(hwnd)
                try:
                    while time.perf_counter() < t0 + 10:
                        raw = cap.grab()
                        if is_picture(raw, cap.w, cap.h):
                            out.update(ok=True, ms=round((time.perf_counter() - t0) * 1000, 1))
                            shot = M14 / "build" / "today" / f"{kind}-{path.name}.png"
                            shot.parent.mkdir(parents=True, exist_ok=True)
                            from PIL import Image
                            Image.frombuffer("RGBA", (cap.w, cap.h), raw, "raw", "BGRA", 0, 1).convert("RGB").save(shot)
                            out["picture_saved"] = shot.relative_to(ROOT).as_posix()
                            break
                        time.sleep(0.01)
                finally:
                    cap.close()
                break
            time.sleep(0.02)
        time.sleep(1.5)                     # an error event comes after the window
        out["said"] = [x for x in lines if x and not x.startswith("HWND")][:6]
        out["window"] = bool(hwnd)
        if not out["ok"]:
            out["kind"] = "open_error" if any(x.startswith("OPEN ") for x in lines) else (
                "no_picture" if hwnd else ("declined" if "DONE" in lines else "nothing"))
        return out
    finally:
        try:
            proc.stdin.write("quit\n")
            proc.stdin.flush()
        except OSError:
            pass
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            pass
        job.close()
        measure.pause_between()


def turns(entry: dict, names: list[str], runs: int, vlc_target: str, frame, dar, want, other_path: Path) -> dict:
    """One untimed launch per player, then `runs` launches taking turns (order flipping each run)."""
    def once(n):
        return vlc_first(vlc_target, frame, dar, want) if n == "vlc" else runner_once(n, other_path)
    out = {n: {"warmup": once(n), "samples": []} for n in names}
    for i in range(runs):
        for n in (names if i % 2 == 0 else names[::-1]):
            out[n]["samples"].append(once(n))
    for n in names:
        ms = [s["ms"] for s in out[n]["samples"] if s.get("ok")]
        out[n].update(measure.summary(ms), failed=sum(not s.get("ok") for s in out[n]["samples"]))
    return out


# ---- the navigation session --------------------------------------------------------------------------------------
def nav(entry: dict, lists: dict, name: str = "vlc") -> dict:
    """chapter_n, chapter_p, seek and a title switch while title 1 plays; each against the seconds on the picture,
    each with a wrong-target control. `name`: vlc (its rc commands) or reelport (14c: the runner's commands)."""
    titles = titles_of(entry)
    if entry["truth"] is None:
        return {"status": "not tested", "why": "no seconds on the picture of a downloaded disc"}
    t1 = titles[0]
    t2 = titles[1] if len(titles) > 1 else None
    frame, dar = frame_of(entry, {"aspect": t1["aspect"]})
    vlc_index = {r["truth"]: r.get("vlc_index") for r in lists.get("compare", {}).get("rows", [])}
    first_index = vlc_index.get(t1["n"], 1)
    p = player_for(name, entry, t1["n"], first_index if first_index is not None else 1)
    cmds = COMMANDS[name]
    out: dict = {"player": name, "lines": {}, "controls": []}

    def step(line, cmd, want, wrong, f=frame, d=dar):
        t0 = time.perf_counter()
        p.command(cmd)
        t, s = watch(p, t0, WAIT, f, d, want)
        row = {"command": cmd, "want_seconds": list(want), "ok": t is not None}
        if t is None:
            row.update(error=f"no picture of seconds {want[0]}..{want[1]} in {WAIT:.0f} s",
                       last_second=last_second(p, f, d))
        else:
            row.update(ms=round(t * 1000, 1), landed_second=s)
            if cmd.startswith("seek"):
                row["exact"] = s == want[0] + 1
            tw, sw = watch(p, time.perf_counter(), WRONG_WAIT, f, d, wrong)
            out["controls"].append(control(f"{name}_{entry['name']}_{entry['form']}_{line}_wrong_target", tw is None,
                                           f"waited {WRONG_WAIT} s for seconds {wrong[0]}..{wrong[1]}: "
                                           f"{'not seen' if tw is None else f'seen ({sw})'}"))
        out["lines"][line] = row
        print(f"    {name} {line}: {row.get('ms', row.get('error'))}", flush=True)
        return row

    try:
        t, _ = watch(p, time.perf_counter(), 15.0, frame, dar, (t1["start"], t1["start"] + t1["length"]))
        if t is None:
            p.check()
            return {"status": "FAIL", "why": "title 1 never showed", "last_second": last_second(p, frame, dar)}
        time.sleep(2.0)
        ch = t1["chapters"]
        if len(ch) >= 2:
            c2 = t1["start"] + int(ch[1])
            far = t1["start"] + int(ch[3]) if len(ch) >= 4 else t1["start"] + t1["length"] + 20
            step("chapter_next", cmds["next"], (c2 - 1, c2 + 2), (far, far + 2))
            time.sleep(2.5)                     # well into chapter 2: the picture reads c2 + 2 or more
            c1 = t1["start"]
            row = step("chapter_prev", cmds["prev"], (c1, c2 + 1), (c2 + 4, c2 + 6))
            if row.get("ok"):                   # where it went: the chapter before, or this chapter's start again
                row["went_to"] = "previous chapter" if row["landed_second"] < c2 - 1 else "start of this chapter"
        else:
            out["lines"]["chapter_next"] = out["lines"]["chapter_prev"] = {"status": "not tested",
                                                                           "why": "title 1 has one chapter"}
        time.sleep(1.0)
        at = round(t1["length"] * 0.6)
        target = t1["start"] + at
        step("seek", f"seek {at}", (target - 1, target + 2), (t1["start"] + 2, t1["start"] + 4))
        time.sleep(1.0)
        if t2 is not None:
            idx = vlc_index.get(t2["n"]) if name == "vlc" else t2["n"]
            if idx is None:
                out["lines"]["switch"] = {"status": "not tested", "why": "title 2 not found in VLC's list"}
            else:
                f2, d2 = frame_of(entry, {"aspect": t2["aspect"]})
                # reelport on a Blu-ray: the playlist by its number (the runner's "playlist N", 14e)
                verb = "playlist" if name != "vlc" and entry["kind"] == "bluray" else "title"
                step("switch", f"{verb} {idx}", (t2["start"], t2["start"] + 3),
                     (t1["start"], t1["start"] + t1["length"]), f2, d2)
        else:
            out["lines"]["switch"] = {"status": "not tested", "why": "one title"}
        p.check()
        out["status"] = "done"
    except PlayerError as e:
        out.update(status="FAIL", why=str(e), dialog=p.dialog)
    finally:
        p.close()
        measure.pause_between()
    return out


def steady(entry: dict, seconds: int, psutil, lists: dict, name: str = "vlc", title: int | None = None,
           vlc_index: int | None = None, fps_hint: float | None = None) -> dict:
    """`title`: that title (VLC's MRL#title too: on a DVD VLC numbers titles as the disc does) instead of title 1.
    14e: `vlc_index` (VLC's own title index, when it differs from reelport's playlist number; -1: no #title, the
    disc's own start) and `fps_hint` (the frame rate reelport's frame counts are checked against on a downloaded
    disc)."""
    titles = titles_of(entry)
    idx = next((r.get("vlc_index") for r in lists.get("compare", {}).get("rows", [])
                if titles and r["truth"] == titles[0]["n"]), None)
    if title is not None:
        idx = title
    if vlc_index is not None:
        idx = vlc_index
    idx = 1 if idx is None else (None if idx == -1 else idx)
    p = player_for(name, entry, title if title is not None else (titles[0]["n"] if titles else 1), idx)
    try:
        t, _ = watch(p, time.perf_counter(), 15.0)
        if t is None:
            p.check()
            return {"ok": False, "error": "no picture"}
        time.sleep(3.0)
        fps = None
        if name == "vlc":
            info = p.command("info", until="end of stream info", timeout=3.0)
            m = re.search(r"Frame rate: ([\d.]+)", info)
            if m:
                fps = float(m.group(1))
        elif fps_hint:
            fps = fps_hint
        elif entry["kind"] == "bluray" and entry["truth"] is not None:
            fps = 24000 / 1001
        elif entry["truth"] is not None:
            fps = 30000 / 1001 if entry["truth"]["format"] == "ntsc" else 25.0
        s0 = p.stats()
        w = measure.Window(p.pids, psutil)
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            time.sleep(min(1.0, max(0.0, end - time.perf_counter())))
            w.poll()
        s1 = p.stats()
        out = w.result()
        p.check()
        out.update(ok=True, title_length=titles[0]["length"] if titles else None, fps=fps)
        if s0 and s1:
            shown = (s1["displayed"] or 0) - (s0["displayed"] or 0)
            lost = (s1["lost"] or 0) - (s0["lost"] or 0)
            out["frames"] = {"displayed": shown, "dropped_or_late": lost, "start": {k: s0[k] for k in ("displayed", "lost")},
                             "end": {k: s1[k] for k in ("displayed", "lost")}}
            if (s1["displayed"] or 0) < (s0["displayed"] or 0):
                out["frames"]["note"] = "VLC's counters started again during the window (a new title or clip)"
            if fps:
                # an interlaced disc is shown at its field rate when VLC deinterlaces (twice the frame rate)
                want = fps * out["seconds"]
                rate = next((r for r in (1, 2) if 0.9 * want * r <= shown + lost <= 1.1 * want * r), None)
                out["frames"]["shown_at"] = {1: "the frame rate", 2: "twice the frame rate (fields)"}.get(rate)
                out["frames"]["control_count_matches_clock"] = control(
                    f"{name}_{entry['name']}_{entry['form']}_frame_count_matches_clock", rate is not None,
                    f"{shown} shown + {lost} lost over {out['seconds']} s, want about {want:.0f} (or "
                    f"{2 * want:.0f} for fields)")["status"]
        return out
    except PlayerError as e:
        return {"ok": False, "error": str(e), "dialog": p.dialog}
    finally:
        p.close()
        measure.pause_between()


# ---- controls -----------------------------------------------------------------------------------------------------
def controls(psutil) -> list[dict]:
    out = []
    idle = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil)
    out.append(control("cycles_idle_process_near_0", idle["cpu_pct_of_one_core"] < 2.0,
                       f"{idle['cpu_pct_of_one_core']}% of a core, want < 2"))
    busy = measure.cpu_of(measure.helper("while True: pass"), psutil)
    out.append(control("cycles_busy_loop_near_100", 90.0 <= busy["cpu_pct_of_one_core"] <= 110.0,
                       f"{busy['cpu_pct_of_one_core']}% of a core, want 90..110"))
    base = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil, 0.5)["private_mb"]
    alloc = measure.cpu_of(measure.helper("import time; b = bytearray(200 * 2 ** 20); b[::4096] = b'x' * "
                                          "len(b[::4096]); time.sleep(30)"), psutil, 1.0)["private_mb"]
    out.append(control("uss_reads_200_mb_allocation", 190 <= alloc - base <= 215,
                       f"{alloc - base:.1f} MB above an idle process, want 190..215"))
    for bg, bars, want_none in (("black", "[]", True), ("#d4d0c8", "[]", True), ("black", measure.BARS, False)):
        kind = "colour_bars" if bars != "[]" else ("black" if bg == "black" else "flat_grey")
        proc, job = measure.helper(measure.TK_WINDOW.replace("{bg}", bg).replace("{bars}", bars))
        try:
            measure.tk_rect(proc)
            hwnd = next((h for h in players.windows_of({proc.pid}) if players._title(h) == "SCORECARD-CONTROL"), None)
            got = None
            if hwnd:
                cap = Capture(hwnd)
                try:
                    t0 = time.perf_counter()
                    while time.perf_counter() - t0 < 3.0:
                        if is_picture(cap.grab(), cap.w, cap.h):
                            got = round(time.perf_counter() - t0, 3)
                            break
                finally:
                    cap.close()
        finally:
            job.close()
        ok = (got is None) if want_none else got is not None
        out.append(control(f"printwindow_detector_{kind}_window", ok if hwnd else None,
                           f"{'no picture' if got is None else f'picture after {got} s'} on a {kind} window, want "
                           f"{'none' if want_none else 'a picture'}"))
    return out


def list_control(lists_rows: list[tuple[dict, list[dict]]]) -> dict:
    """The comparison against a truth with one more chapter in its first title and one more title must fail."""
    for vlc, truth, kind in lists_rows:
        if vlc.get("ok") and truth:
            altered = [dict(truth[0], chapters=list(truth[0]["chapters"]) + [999])] + truth[1:]
            altered.append({"n": 99, "start": 0, "length": 4321, "chapters": [0], "aspect": "16:9"})
            got = compare_lists(vlc, altered, kind)
            missing = [r for r in got["rows"] if r.get("found", True) is None]
            wrong = [r for r in got["rows"] if r.get("chapters_match") is False]
            return control("list_compare_finds_added_chapter_and_title", got["status"] == "FAIL" and missing and wrong,
                           f"status {got['status']}, titles not found {len(missing)}, chapter counts wrong {len(wrong)}")
    return control("list_compare_finds_added_chapter_and_title", None, "no list to compare")


# ---- reelport and Latheport given a disc -------------------------------------------------------------------------
def runner(path: str) -> int:
    """reelport (--runner PATH): reelport.Player on the path, muted, as m12.py's runner. It answers stdin (14c): "stats"
    (STATS {rp_stats}), "chapter_next", "chapter_prev", "seek SECONDS" (exact), "title N", "quit"; 14d: "dvd_key NAME"
    (a remote's key), "dvd_state" (DVD {the navigation}); 14e: "playlist N" (a Blu-ray's playlist by number)."""
    import reelport as rp

    from latheport.quickplay import find_ffmpeg
    ff = find_ffmpeg()
    if ff:
        rp.set_ffmpeg(ff)
    try:
        p = rp.Player(path, rect=(100, 100, 1280, 720), muted=True)
    except rp.ReelportError as e:
        print(f"OPEN error {e}", flush=True)
        return 0
    print("HWND", p.window, flush=True)

    def on_event(ev) -> None:
        if ev.kind == rp.EventKind.ERROR:
            print(f"ERROR {ev.text}", flush=True)
        elif ev.kind == rp.EventKind.STATE and ev.state == rp.State.ERROR:
            print("STATE error", flush=True)
    p.on_event(on_event)
    for line in sys.stdin:
        cmd = line.strip()
        if cmd == "quit":
            break
        try:
            if cmd == "stats":
                print("STATS " + json.dumps(p.stats()), flush=True)
            elif cmd == "chapter_next":
                p.chapter_next()
            elif cmd == "chapter_prev":
                p.chapter_prev()
            elif cmd.startswith("seek "):
                p.seek(float(cmd.split()[1]))
            elif cmd.startswith("title "):
                p.title(int(cmd.split()[1]))
            elif cmd.startswith("playlist "):
                p.playlist(int(cmd.split()[1]))
            elif cmd.startswith("dvd_key "):
                p.dvd_key(cmd.split()[1])
            elif cmd == "dvd_state":
                print("DVD " + json.dumps(p.dvd_state()), flush=True)
        except rp.ReelportError as e:
            print(f"ERROR {cmd}: {e}", flush=True)
    p.close()
    return 0


def latheport_runner(path: str) -> int:
    """Latheport (--latheport PATH) as gui_entry.py takes one path: quickplay.start; when that declines (not a video
    or music file) the path goes to the main window, which is reported, not opened. Then as `latheport play PATH`
    (a folder: the player's list from it): quickplay.start_list, and the player muted with its settings in an INI
    file under %TEMP%/m14 (the user's own settings are never written)."""
    from latheport import quickplay
    from latheport.playlist import expand
    st = quickplay.start(path, quickplay.START_MUTED, handover=False)
    if st is None:
        print("INFO quickplay: not a video or music file (gui_entry goes on to the main window)", flush=True)
        items, _ = expand([path])
        print(f"INFO `latheport play` list: {len(items)} items: " + ", ".join(Path(str(i)).name for i in items[:8]), flush=True)
        if not items:
            print("DONE", flush=True)
            return 0
        st = quickplay.start_list([path], quickplay.START_MUTED)
        if st is None or not st.handle:
            print("OPEN play list: " + (st.error if st else "nothing"), flush=True)
            return 0
    elif not st.handle:
        print("OPEN error " + (st.error or ""), flush=True)
        return 0
    import reelport as rp
    from PySide6.QtCore import QSettings, QTimer

    from latheport import player as lp
    app = lp.start_app()
    session = rp.Player.adopt(st.handle)
    ini = Path(os.environ["TEMP"]) / "m14" / "latheport-settings.ini"
    ini.parent.mkdir(parents=True, exist_ok=True)
    settings = QSettings(str(ini), QSettings.Format.IniFormat)
    pl = lp.Player(session, st.path, settings=settings, error=st.error, items=st.items, resumed=st.resumed)
    pl.closed.connect(app.quit)
    print("PLAYING " + Path(st.path).name, flush=True)
    print("HWND", session.window, flush=True)

    stop = threading.Event()

    def read():
        for line in sys.stdin:
            if line.strip() == "quit":
                stop.set()
                break
    threading.Thread(target=read, daemon=True).start()
    t = QTimer()
    t.timeout.connect(lambda: app.quit() if stop.is_set() else None)
    t.start(100)
    app.exec()
    return 0


def today(entries: list[dict], names: list[str]) -> list[dict]:
    """Each disc's folder, its VIDEO_TS.IFO or index.bdmv, and its image given to reelport and to Latheport."""
    out = []
    seen = set()
    for e in entries:
        if e["truth"] is None or e["name"] in seen:
            continue
        seen.add(e["name"])
        folder = DISCS / e["name"]
        paths = [folder, folder / ("VIDEO_TS/VIDEO_TS.IFO" if e["kind"] == "dvd" else "BDMV/index.bdmv")]
        iso = DISCS / f"{e['name']}.iso"
        if iso.exists():
            paths.append(iso)
        for path in paths:
            for n in names:
                if n == "vlc":
                    continue
                got = runner_once(n, path)
                rel = path.relative_to(DISCS).as_posix()
                if got["ok"]:           # a picture: that was the untimed first run; three more, timed
                    again = [runner_once(n, path) for _ in range(3)]
                    ms = [x["ms"] for x in again if x.get("ok")]
                    got.update(first_run_ms=got.pop("ms"), timed=measure.summary(ms),
                               timed_failed=sum(not x.get("ok") for x in again))
                out.append({"player": n, "given": rel, **got})
                print(f"  {n} given {rel}: {'picture' if got['ok'] else got.get('kind')} {got.get('said')}",
                      flush=True)
    return out


# ---- 14c: reelport plays the titles --------------------------------------------------------------------------------
COMMANDS = {"vlc": {"next": "chapter_n", "prev": "chapter_p"}, "reelport": {"next": "chapter_next", "prev": "chapter_prev"}}


class ReelportDisc:
    """reelport (the runner above) on a DVD title, muted, in its own process and job (as VLCDisc): driven over stdin,
    its window read with PrintWindow (client area)."""
    capture = CaptureClient
    flag = "--runner"

    def __init__(self, target: str):
        exe, env = players.python()
        import reelport  # editable installs are found through .pth files, which PYTHONPATH doesn't read
        env = dict(env, PYTHONPATH=os.pathsep.join([env["PYTHONPATH"], str(Path(reelport.__file__).parents[1]),
                                                    str(ROOT)]))
        self.target = target
        self.dialog: str | None = None
        self.lines: list[str] = []
        self.hwnd = 0
        self.ready: float | None = None      # when the runner said READY (Latheport's player built)
        self._cond = threading.Condition()
        script = getattr(self, "script", None) or Path(__file__).resolve()
        self.proc, self.job = players.start([exe, str(script), *([self.flag] if self.flag else []), target],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            text=True, bufsize=1, env=env, cwd=str(ROOT),
                                            creationflags=players.DETACHED_PROCESS)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            with self._cond:
                line = line.strip()
                if line.startswith("HWND "):
                    self.hwnd = int(line.split()[1])
                elif line == "READY":
                    self.ready = time.perf_counter()
                else:
                    self.lines.append(line)
                self._cond.notify_all()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def check(self) -> None:
        if not self.alive():
            raise PlayerError(f"reelport's runner quit (exit code {self.proc.returncode})")
        with self._cond:
            bad = next((x for x in self.lines if x.startswith(("OPEN ", "ERROR ", "STATE error"))), None)
        if bad:
            raise PlayerError(f"reelport: {bad}")
        dialogs = [h for h in players.windows_of({self.proc.pid}) if players._class(h) == "#32770"]
        if dialogs:
            self.dialog = players._title(dialogs[0])
            raise PlayerError(f"reelport shows a window: {self.dialog!r} (not clicked; run stopped)")

    def video_window(self):
        return self.hwnd or None

    def command(self, cmd: str, **_kw) -> str:
        try:
            self.proc.stdin.write(cmd + "\n")
            self.proc.stdin.flush()
        except OSError:
            pass
        return ""

    def stats(self) -> dict | None:
        with self._cond:
            self.lines = [x for x in self.lines if not x.startswith("STATS ")]
        self.command("stats")
        with self._cond:
            if not self._cond.wait_for(lambda: any(x.startswith("STATS ") for x in self.lines), 5):
                return None
            line = next(x for x in self.lines if x.startswith("STATS "))
            self.lines.remove(line)
        raw = json.loads(line[6:])
        return {"displayed": raw.get("shown"), "lost": raw.get("dropped"), "late": raw.get("late")}

    def pids(self) -> list[int]:
        return self.job.pids() if self.job else []

    def close(self) -> None:
        if self.alive():
            self.command("quit")
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        if self.job:
            self.job.close()
            self.job = None


def player_for(name: str, entry: dict, title: int, vlc_index: int):
    """VLC on the disc's MRL#index, or reelport on the title's path (reelport.title_path's form; a Blu-ray: the
    playlist's, reelport.playlist_path's form, `title` then being the playlist's number)."""
    if name == "vlc":
        return VLCDisc(mrl("dvd" if entry["kind"] == "dvd" else "bluray", entry["path"], vlc_index))
    mark = "playlist" if entry["kind"] == "bluray" else "title"
    return ReelportDisc(f"{entry['path']}|{mark}={title}")


def first_picture(name: str, entry: dict, title: int, vlc_index: int, frame, dar, want, timeout: float = 15.0) -> dict:
    """Launch to a picture of the title (its seconds on the picture; any picture on a downloaded disc)."""
    t0 = time.perf_counter()
    p = player_for(name, entry, title, vlc_index)
    try:
        t, s = watch(p, t0, timeout, frame, dar, want)
        if t is None:
            p.check()
            return {"ok": False, "kind": "timeout"}
        p.check()
        return {"ok": True, "ms": round(t * 1000, 1), "second": s}
    except PlayerError as e:
        return {"ok": False, "kind": "player_error", "error": str(e), "dialog": p.dialog}
    finally:
        p.close()
        measure.pause_between()


def summarize(samples: list[dict]) -> dict:
    ms = [x["ms"] for x in samples if x.get("ok")]
    return {**measure.summary(ms), "failed": sum(not x.get("ok") for x in samples)}


def stage14c(a, psutil) -> dict:
    """VLC 3.0.24 and reelport on every DVD of the kit and the public-domain images, players taking turns (the order
    flips each run): launch to title 1's first picture, the navigation session (nav: chapter next and previous, seek,
    title switch, each with a wrong-target control), steady playback. VLC's title numbers come from 14a's lists."""
    names = ["vlc", "reelport"]
    base = json.loads((ROOT / "benchmarks/scorecard/results/m14-baseline.json").read_text("utf-8"))
    lists_of = {(r["disc"], r["form"]): r["lists"] for r in base["discs"]}
    only = {s for s in a.only.split(",") if s}
    res: dict = {"stage": "14c", "date": time.strftime("%Y-%m-%d"), "machine": measure.machine(),
                 "vlc": players.vlc_version(), "players": names, "runs": a.runs, "nav_runs": a.nav_runs,
                 "seconds": a.seconds, "capture": "PrintWindow (PW_RENDERFULLCONTENT) of VLC's video window and of "
                 "reelport's window's client area", "discs": []}
    print("controls", flush=True)
    res["controls"] = controls(psutil)
    for e in disc_entries():
        if e["kind"] != "dvd" or (only and e["name"] not in only):
            continue
        why = marked(e)
        if why:
            res.setdefault("refused", []).append({"disc": e["name"], "form": e["form"], "why": why})
            continue
        lists = lists_of.get((e["name"], e["form"]), {})
        truth = titles_of(e)
        print(f"{e['name']} ({e['form']})", flush=True)
        row: dict = {"disc": e["name"], "form": e["form"], "path": e["path"].relative_to(ROOT).as_posix()}
        rows = {r["truth"]: r.get("vlc_index") for r in lists.get("compare", {}).get("rows", [])}
        if truth:
            t1 = truth[0]
            frame, dar = frame_of(e, {"aspect": t1["aspect"]})
            want = (t1["start"], t1["start"] + t1["length"])
            idx = rows.get(t1["n"]) or 1
        else:
            t1, frame, dar, want, idx = {"n": 1}, None, None, None, 1
        title = {n: {"warmup": first_picture(n, e, t1["n"], idx, frame, dar, want), "samples": []} for n in names}
        for i in range(a.runs):
            for n in (names if i % 2 == 0 else names[::-1]):
                title[n]["samples"].append(first_picture(n, e, t1["n"], idx, frame, dar, want))
        for n in names:
            title[n].update(summarize(title[n]["samples"]))
        if truth:
            wrong = (t1["start"] + t1["length"] + 30, t1["start"] + t1["length"] + 35)
            c = first_picture("reelport", e, t1["n"], idx, frame, dar, wrong, 6.0)
            title["control_wrong_target"] = control(f"reelport_{e['name']}_{e['form']}_title_wrong_target",
                                                    not c["ok"], f"seconds {wrong}: {c}")
        row["title"] = title
        print(f"  title: vlc {title['vlc'].get('median_ms')} ms, reelport {title['reelport'].get('median_ms')} ms",
              flush=True)
        if truth:
            sessions: dict = {n: [] for n in names}
            for i in range(a.nav_runs):
                for n in (names if i % 2 == 0 else names[::-1]):
                    sessions[n].append(nav(e, lists, n))
            row["nav"] = {"sessions": sessions, "lines": {}}
            for n in names:
                for line in ("chapter_next", "chapter_prev", "seek", "switch"):
                    got = [s["lines"].get(line, {}) for s in sessions[n]]
                    row["nav"]["lines"].setdefault(line, {})[n] = {
                        **summarize([g for g in got if "ok" in g]),
                        "landed": [g.get("landed_second") for g in got], "went_to": [g.get("went_to") for g in got
                                                                                    if g.get("went_to")]}
        else:
            row["nav"] = {"status": "not tested", "why": "no seconds on the picture of a downloaded disc"}
        row["steady"] = {n: [] for n in names}
        long_title = None
        if not truth:                       # a downloaded disc: its longest title, so playback outlasts the window
            real = [t for t in lists.get("titles", []) if t["index"] != 0 and t.get("length_s")]
            long_title = max(real, key=lambda t: t["length_s"])["index"] if real else None
            row["steady_title"] = long_title
        for i in range(2):
            for n in (names if i % 2 == 0 else names[::-1]):
                row["steady"][n].append(steady(e, a.seconds, psutil, lists, n, long_title))
        for n in names:
            ok = [s for s in row["steady"][n] if s.get("ok")]
            print(f"  steady {n}: " + ", ".join(f"{s.get('cpu_pct_of_one_core')} % {s.get('private_mb')} MB "
                                                 f"{(s.get('frames') or {}).get('dropped_or_late')} dropped" for s in ok),
                  flush=True)
        res["discs"].append(row)
        measure.save(res, ROOT / a.out)          # kept as it goes, so a stop costs little
    return res


# ---- 14d: menus -------------------------------------------------------------------------------------------------
VLC_KEY = {"up": "key key-nav-up", "down": "key key-nav-down", "left": "key key-nav-left", "right": "key key-nav-right",
           "activate": "key key-nav-activate", "title_menu": "key key-disc-menu"}


def menu_player(name: str, entry: dict):
    """VLC on dvd:///disc (its menus), or reelport (the runner) on the disc's own path: both play the disc whole."""
    if name == "vlc":
        return VLCDisc(mrl("dvd", entry["path"]))
    return ReelportDisc(str(entry["path"]))


def press(p, name: str, key: str) -> None:
    p.command(VLC_KEY[key] if name == "vlc" else f"dvd_key {key}")


def highlight_at(p, rect, colour, dar: float, frame, timeout: float, need: int = 20) -> float | None:
    """Seconds until the selected colour fills part of `rect` (the picture's stored pixels) in the video window."""
    import gates14d
    t0 = time.perf_counter()
    cap, hwnd = None, None
    try:
        while time.perf_counter() - t0 < timeout:
            h = p.video_window()
            if h is None:
                time.sleep(0.005)
                continue
            if h != hwnd:
                if cap:
                    cap.close()
                cap, hwnd = getattr(p, "capture", Capture)(h), h
            raw = cap.grab()
            if raw is None:
                continue
            ox, oy, pw, ph = fitted(cap.w, cap.h, dar)
            # the rectangle itself (our discs' highlight is its outline), one stored pixel in
            box = (int(ox + (rect[0] + 1) * pw / frame[0]), int(oy + (rect[1] + 1) * ph / frame[1]),
                   int(ox + rect[2] * pw / frame[0]), int(oy + rect[3] * ph / frame[1]))
            if gates14d.count_near(raw, cap.w, cap.h, box, colour) >= need:
                return time.perf_counter() - t0
        return None
    finally:
        if cap:
            cap.close()


def menu_session(name: str, entry: dict) -> dict:
    """One launch of the disc (dvd-ntsc): the first menu picture; down (the highlight to button 2, timed to its colour
    in the window; control: button 4 must not light); title 1 from button 1; 20 s in, the menu key (VLC's "disc menu"
    hotkey opens the title menu, so reelport's title menu key is pressed: both to the VMG's title menu); then resume
    back to the picture left: reelport's resume key (VLC 3.0.24 has no key that resumes, and the title menu has no
    resume button: not available)."""
    import gates14d
    t = entry["truth"]
    frame = (720, 480) if t["format"] == "ntsc" else (720, 576)
    vm = next(m for m in t["menus"] if m["domain"] == "vmgm")
    folder = DISCS / entry["name"]
    cv = gates14d.colours_of(folder, "vmgm")
    sel = gates14d.shown(cv, "selected")
    lo = vm["source_second"]
    out: dict = {"player": name, "controls": []}
    t0 = time.perf_counter()
    p = menu_player(name, entry)
    try:
        tm, s = watch(p, t0, 20.0, frame, 4 / 3, (lo, lo + 11))
        if tm is None:
            p.check()
            return {**out, "ok": False, "why": "no menu picture"}
        out["first_menu_ms"] = round(tm * 1000, 1)
        time.sleep(1.5)
        if highlight_at(p, vm["buttons"][0]["rect"], sel, 4 / 3, frame, 3.0) is None:
            out["note"] = "button 1 not seen lit before the key"
        press(p, name, "down")
        r = highlight_at(p, vm["buttons"][1]["rect"], sel, 4 / 3, frame, WAIT)
        out["button_ms"] = None if r is None else round(r * 1000, 1)
        wrong = highlight_at(p, vm["buttons"][3]["rect"], sel, 4 / 3, frame, WRONG_WAIT)
        out["controls"].append(control(f"{name}_button_wrong_target", wrong is None, f"button 4 lit: {wrong}"))
        press(p, name, "up")
        time.sleep(1.0)
        x1 = t["titles"][0]
        t2 = time.perf_counter()
        press(p, name, "activate")
        r, s = watch(p, t2, WAIT, frame, 16 / 9, (x1["source_start"], x1["source_start"] + 2))
        out["menu_to_title_ms"] = None if r is None else round(r * 1000, 1)
        if r is None:
            p.check()
            return {**out, "ok": False, "why": "title 1 never showed"}
        r, left = watch(p, time.perf_counter(), 30.0, frame, 16 / 9, (20, 22))
        t3 = time.perf_counter()
        press(p, name, "title_menu")
        r, s = watch(p, t3, WAIT, frame, 4 / 3, (lo, lo + 11))
        out["menu_key_ms"] = None if r is None else round(r * 1000, 1)
        if r is None:
            p.check()
            return {**out, "ok": False, "why": "the menu key showed no title menu"}
        time.sleep(1.5)
        if name == "vlc":
            p.check()
            return {**out, "ok": True, "resume_ms": None, "resume": "not available in VLC 3.0.24", "left_second": left}
        t4 = time.perf_counter()
        press(p, name, "resume")
        r, s = watch(p, t4, WAIT, frame, 16 / 9, (19, 23))
        out["resume_ms"] = None if r is None else round(r * 1000, 1)
        out["resume_second"] = s
        out["left_second"] = left
        p.check()
        out["ok"] = True
        return out
    except PlayerError as e:
        return {**out, "ok": False, "why": str(e), "dialog": p.dialog}
    finally:
        p.close()
        measure.pause_between()


def menu_steady(name: str, entry: dict, still: bool, seconds: int, psutil) -> dict:
    """CPU and memory while the moving title menu (still=False) or the still title set menu (still=True) shows."""
    t = entry["truth"]
    frame = (720, 480) if t["format"] == "ntsc" else (720, 576)
    vm = next(m for m in t["menus"] if m["domain"] == "vmgm")
    ts = next(m for m in t["menus"] if m["domain"] != "vmgm")
    p = menu_player(name, entry)
    try:
        tm, _ = watch(p, time.perf_counter(), 20.0, frame, 4 / 3, (vm["source_second"], vm["source_second"] + 11))
        if tm is None:
            p.check()
            return {"ok": False, "why": "no menu"}
        if still:
            press(p, name, "down")
            time.sleep(0.6)
            press(p, name, "activate")
            r, _ = watch(p, time.perf_counter(), WAIT, frame, 16 / 9, (ts["source_second"], ts["source_second"]))
            if r is None:
                p.check()
                return {"ok": False, "why": "no title set menu"}
        time.sleep(3.0)
        w = measure.Window(p.pids, psutil)
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            time.sleep(min(1.0, max(0.0, end - time.perf_counter())))
            w.poll()
        out = w.result()
        p.check()
        out["ok"] = True
        return out
    except PlayerError as e:
        return {"ok": False, "why": str(e), "dialog": p.dialog}
    finally:
        p.close()
        measure.pause_between()


def stage14d(a, psutil) -> dict:
    """VLC 3.0.24 and reelport on dvd-ntsc (folder and image) played whole, players taking turns (the order flips each
    run): the first menu picture, a button's highlight after a key, menu to title, the root menu key from a title,
    resume back to the picture left; CPU and memory in the moving and in the still menu."""
    names = ["vlc", "reelport"]
    res: dict = {"stage": "14d", "date": time.strftime("%Y-%m-%d"), "machine": measure.machine(),
                 "vlc": players.vlc_version(), "players": names, "runs": a.runs, "seconds": a.seconds,
                 "capture": "PrintWindow (PW_RENDERFULLCONTENT) of VLC's video window and of reelport's window's client "
                 "area", "discs": []}
    print("controls", flush=True)
    res["controls"] = controls(psutil)
    for e in disc_entries():
        if e["name"] != "dvd-ntsc":
            continue
        print(f"{e['name']} ({e['form']})", flush=True)
        row: dict = {"disc": e["name"], "form": e["form"], "sessions": {n: [] for n in names}}
        for i in range(a.runs):
            for n in (names if i % 2 == 0 else names[::-1]):
                s = menu_session(n, e)
                row["sessions"][n].append(s)
                print(f"  {n}: {json.dumps({k: v for k, v in s.items() if k != 'controls'})}", flush=True)
        row["lines"] = {}
        for line in ("first_menu_ms", "button_ms", "menu_to_title_ms", "menu_key_ms", "resume_ms"):
            row["lines"][line] = {n: {**measure.summary([s[line] for s in row["sessions"][n] if s.get(line) is not None]),
                                      "failed": sum(s.get(line) is None for s in row["sessions"][n])} for n in names}
        row["steady"] = {}
        for still in (False, True):
            key = "still_menu" if still else "moving_menu"
            row["steady"][key] = {n: [] for n in names}
            for i in range(2):
                for n in (names if i % 2 == 0 else names[::-1]):
                    row["steady"][key][n].append(menu_steady(n, e, still, a.seconds, psutil))
            for n in names:
                ok = [x for x in row["steady"][key][n] if x.get("ok")]
                print(f"  {key} {n}: " + ", ".join(f"{x.get('cpu_pct_of_one_core')} % {x.get('private_mb')} MB" for x in ok),
                      flush=True)
        res["discs"].append(row)
        measure.save(res, ROOT / a.out)
    return res


# ---- 14e: Blu-ray ----------------------------------------------------------------------------------------------------
def bd_entries() -> list[dict]:
    """Our Blu-rays (folder, tsMuxeR's image, the whole-folder image) and the two downloaded BDMV images."""
    out = [e for e in disc_entries() if e["kind"] == "bluray"]
    full = DISCS / "bd-h264-full.iso"
    if full.exists():
        t = json.loads((DISCS / "bd-h264" / "truth.json").read_text("utf-8"))
        out.insert(2, {"name": "bd-h264", "form": "whole image", "kind": "bluray", "path": full, "truth": t})
    return out


def ours_listed(entry: dict) -> dict:
    """What reelport lists (rp.Disc titles: no player, nothing played)."""
    import reelport as rp
    with rp.Disc(entry["path"]) as d:
        j = d.titles()
    return {"playlists": [{"n": p["number"], "length": p["seconds"], "chapters": len(p["chapters"])}
                          for p in j["playlists"]], "main": j["main"], "list": j["list"],
            "navigation": j["navigation"], "menus": j["menus"]}


def stage14e(a, psutil) -> dict:
    """VLC 3.0.24 and reelport on every Blu-ray of the kit (folder and images) and the two downloaded discs, players
    taking turns (the order flips each run): the lists (VLC's titles against the truth; reelport's playlists), launch
    to the main feature's first picture, the navigation session on our discs (chapter next and previous, seek,
    playlist switch, each with a wrong-target control; VLC's switch only where its list holds the second playlist),
    steady playback (CPU, memory, frames shown and dropped). The protected-looking control is never opened."""
    import reelport as rp
    names = ["vlc", "reelport"]
    only = {s for s in a.only.split(",") if s}
    res: dict = {"stage": "14e", "date": time.strftime("%Y-%m-%d"), "machine": measure.machine(),
                 "vlc": players.vlc_version(), "players": names, "runs": a.runs, "nav_runs": a.nav_runs,
                 "seconds": a.seconds, "capture": "PrintWindow (PW_RENDERFULLCONTENT) of VLC's video window and of "
                 "reelport's window's client area", "discs": [],
                 "refused": [{"disc": "bd-protected", "why": "the protected-looking control is never opened"}]}
    print("controls", flush=True)
    res["controls"] = controls(psutil)
    list_rows = []
    for e in bd_entries():
        if only and e["name"] not in only:
            continue
        why = marked(e)
        if why:
            res["refused"].append({"disc": e["name"], "form": e["form"], "why": why})
            continue
        print(f"{e['name']} ({e['form']})", flush=True)
        row: dict = {"disc": e["name"], "form": e["form"], "path": e["path"].relative_to(ROOT).as_posix()}
        ours = ours_listed(e)
        truth = titles_of(e)
        if e["form"] == "image" and e["truth"] is not None:
            truth = [t for t in truth if t["mpls"] == e["truth"]["iso"]["holds_playlist"]]
        vlc = vlc_lists(e)
        if truth:
            vlc["compare"] = compare_lists(vlc, truth, "bluray")
            want = {t["n"] for t in truth}
            reached = {p["n"] for p in ours["playlists"]} & want
            vlc_reached = sum(1 for r in vlc["compare"].get("rows", []) if r.get("vlc_index") is not None)
            list_rows.append((vlc, truth, "bluray"))
        else:                               # a downloaded disc: VLC's titles against reelport's playlists
            mine = [{"n": p["n"], "length": p["length"], "chapters": [0] * p["chapters"]} for p in ours["playlists"]]
            vlc["compare"] = compare_lists(vlc, mine, "bluray")
            want = {p["n"] for p in ours["playlists"]}
            reached = want
            vlc_reached = sum(1 for r in vlc["compare"].get("rows", []) if r.get("vlc_index") is not None)
        row["lists"] = {"vlc": vlc, "reelport": ours, "playlists": len(want), "reelport_reached": len(reached),
                        "vlc_reached": vlc_reached}
        print(f"  lists: reelport {len(reached)} of {len(want)}, VLC {vlc_reached} of {len(want)} "
              f"({vlc['compare'].get('status')})", flush=True)
        vidx = {r["truth"]: r.get("vlc_index") for r in vlc["compare"].get("rows", [])}
        main = ours["main"]
        if truth:
            t1 = next(t for t in truth if t["n"] == main)
            frame, dar = frame_of(e, t1)
            wanted = (t1["start"], t1["start"] + t1["length"])
        else:
            frame = dar = wanted = None
        idx = vidx.get(main)
        # VLC: its title as long as the main feature, or (none in its list) the disc's own start (no #title)
        first: dict = {"vlc_index": idx, "vlc_target": "its title" if idx is not None else "the disc's own start"}
        for n in names:
            first[n] = {"warmup": first_picture(n, e, main, idx, frame, dar, wanted), "samples": []}
        for i in range(a.runs):
            for n in (names if i % 2 == 0 else names[::-1]):
                first[n]["samples"].append(first_picture(n, e, main, idx, frame, dar, wanted))
        for n in names:
            if "samples" in first.get(n, {}):
                first[n].update(summarize(first[n]["samples"]))
        if truth:
            wrong = (wanted[1] + 30, wanted[1] + 35)
            c = first_picture("reelport", e, main, idx, frame, dar, wrong, 6.0)
            first["control_wrong_target"] = control(f"reelport_{e['name']}_{e['form']}_first_wrong_target",
                                                    not c["ok"], f"seconds {wrong}: {c}")
        row["first_picture"] = first
        print(f"  first picture: vlc {first['vlc'].get('median_ms')} ms, reelport "
              f"{first['reelport'].get('median_ms')} ms", flush=True)
        if truth and e["form"] != "image":
            lists = {"compare": vlc["compare"]}
            sessions: dict = {n: [] for n in names}
            for i in range(a.nav_runs):
                for n in (names if i % 2 == 0 else names[::-1]):
                    sessions[n].append(nav(e, lists, n))
            row["nav"] = {"sessions": sessions, "lines": {}}
            for n in names:
                for line in ("chapter_next", "chapter_prev", "seek", "switch"):
                    got = [s["lines"].get(line, {}) for s in sessions[n]]
                    row["nav"]["lines"].setdefault(line, {})[n] = {
                        **summarize([g for g in got if "ok" in g]), "landed": [g.get("landed_second") for g in got],
                        "not_tested": [g.get("why") for g in got if g.get("status") == "not tested"]}
        else:
            row["nav"] = {"status": "not tested", "why": "no seconds on the picture of a downloaded disc" if not truth
                          else "the same playlist 00000 as the folder (its navigation is timed there)"}
        fps_hint = None
        if not truth:
            pr = rp.probe(rp.playlist_path(e["path"], main))
            v = next((t for t in pr.get("tracks", []) if t.get("kind") == "video"), {})
            fps_hint = v.get("fps")
        row["steady"] = {n: [] for n in names}
        for i in range(2):
            for n in (names if i % 2 == 0 else names[::-1]):
                row["steady"][n].append(steady(e, a.seconds, psutil, {}, n, main, -1 if idx is None else idx,
                                               fps_hint))
        for n in names:
            ok = [s for s in row["steady"][n] if s.get("ok")]
            print(f"  steady {n}: " + ", ".join(f"{s.get('cpu_pct_of_one_core')} % {s.get('private_mb')} MB "
                                                 f"{(s.get('frames') or {}).get('dropped_or_late')} dropped" for s in ok),
                  flush=True)
        res["discs"].append(row)
        measure.save(res, ROOT / a.out)
    res["list_control"] = list_control(list_rows)
    return res


# ---- 14f: Latheport's player on discs ------------------------------------------------------------------------------
LATHEPORT_KEYS = {"up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "activate": 0x0D, "title_menu": 0x54,
                  "root_menu": 0x44}        # the keys a user presses in Latheport's player (player.KEYS)


def latheport_disc_runner(target: str) -> int:
    """Latheport's player (--latheport-disc TARGET): m14_latheport.run. LatheportDisc starts m14_latheport.py itself,
    so the player's process doesn't load this scorecard's modules first (about 120 ms the app doesn't have); before
    14g this runner printed the HWND only once Qt and the player were built, about 290 ms after reelport's window
    showed the first picture."""
    import m14_latheport
    return m14_latheport.run(target)


def _latheport_disc_runner_before_14g(target: str) -> int:
    """The runner as 14f measured with it (kept to compare: the HWND printed after the player is built)."""
    import queue

    from latheport import quickplay
    st = quickplay.start(target, quickplay.START_MUTED, key=r"Software\Latheport-m14f-none", handover=False)
    if st is None:
        print("OPEN quickplay declined (not a video, music file or disc)", flush=True)
        return 0
    if not st.handle:
        print("OPEN error " + (st.error or ""), flush=True)
        return 0
    import reelport as rp
    from PySide6.QtCore import QSettings, QTimer

    from latheport import player as lp
    app = lp.start_app()
    session = rp.Player.adopt(st.handle)
    ini = Path(os.environ["TEMP"]) / "m14" / f"latheport-14f-{os.getpid()}.ini"
    ini.parent.mkdir(parents=True, exist_ok=True)
    settings = QSettings(str(ini), QSettings.Format.IniFormat)
    pl = lp.Player(session, st.path, settings=settings, error=st.error, items=st.items, resumed=st.resumed)
    pl.closed.connect(app.quit)
    print("HWND", session.window, flush=True)
    if st.error:
        print(f"ERROR {st.error}", flush=True)

    def on_event(ev) -> None:
        if ev.kind == rp.EventKind.ERROR:
            print(f"ERROR {ev.text}", flush=True)
    session.on_event(on_event)
    cmds: queue.Queue = queue.Queue()

    def read():
        for line in sys.stdin:
            cmds.put(line.strip())
            if line.strip() == "quit":
                break
        cmds.put("quit")
    threading.Thread(target=read, daemon=True).start()

    def pump():
        while not cmds.empty():
            cmd = cmds.get()
            try:
                if cmd == "quit":
                    app.quit()
                    return
                if cmd == "stats":
                    print("STATS " + json.dumps(pl.session.stats()), flush=True)
                elif cmd == "chapter_next":
                    pl.next_chapter()
                elif cmd == "chapter_prev":
                    pl.prev_chapter()
                elif cmd.startswith("seek "):
                    pl.seek_to(float(cmd.split()[1]), exact=True)
                elif cmd.startswith(("title ", "playlist ")):
                    pl.play_title(int(cmd.split()[1]))
                elif cmd == "dvd_key resume":
                    pl.dvd_key("resume")
                elif cmd.startswith("dvd_key "):
                    pl.key(LATHEPORT_KEYS[cmd.split()[1]])
                elif cmd == "nav":
                    print("NAV " + json.dumps(pl.nav), flush=True)
            except rp.ReelportError as e:
                print(f"ERROR {cmd}: {e}", flush=True)
    t = QTimer()
    t.timeout.connect(pump)
    t.start(5)
    try:
        app.exec()
    finally:
        settings.sync()
        try:
            ini.unlink()
        except OSError:
            pass
    return 0


class LatheportDisc(ReelportDisc):
    """Latheport's player (m14_latheport.py, as Latheport.exe starts it) on a disc, a DVD title or a Blu-ray playlist,
    muted, in its own process and job; the picture read from reelport's window (client area, PrintWindow) from the
    moment rp_open returns, as the app shows it. Commands wait for the player to be built (READY), as before 14g."""
    script = Path(__file__).resolve().with_name("m14_latheport.py")
    flag = None
    waited: int = 0          # commands that had to wait for READY

    def command(self, cmd: str, **kw) -> str:
        if self.ready is None:
            self.waited += 1
            end = time.perf_counter() + 15
            while self.ready is None and self.alive() and time.perf_counter() < end:
                time.sleep(0.005)
        return super().command(cmd, **kw)


class LatheportDisc14f(ReelportDisc):
    """The 14f runner (m14.py --latheport-disc before 14g: m14.py's imports first, the HWND after the player is
    built), for comparing: --latheport-runner 14f."""
    flag = "--latheport-disc-14f"


def player_14f(name: str, entry: dict, title: int | None, vlc_index: int | None):
    """VLC on the disc's MRL (#vlc_index; none: the disc's own start), Latheport's player on the disc's path (title
    None: the disc as a user opens it; else its title or playlist, as the Recent list keeps it)."""
    if name == "vlc":
        return VLCDisc(mrl("dvd" if entry["kind"] == "dvd" else "bluray", entry["path"], vlc_index))
    if title is None:
        return LatheportDisc(str(entry["path"]))
    return LatheportDisc(f"{entry['path']}|{'playlist' if entry['kind'] == 'bluray' else 'title'}={title}")


def stage14f(a, psutil) -> dict:
    """VLC 3.0.24 and Latheport's player (14f) on dvd-ntsc (folder and image), bd-h264 and a public DVD, players taking
    turns (the order flips each run): opened as a user opens the disc, to its first menu picture (our DVD: the root
    menu, read off its seconds boxes; bd-h264: the main feature; the public DVD: the first picture); on dvd-ntsc's
    folder the menu session (14d: a button lit by a key, menu to title, the title menu key, Resume); on our discs the
    navigation session (chapter next and previous, seek, title switch, each with a wrong-target control) on title 1
    (VLC: MRL#title; Latheport: the title's path, as Recent keeps it); steady playback (CPU, memory, frames shown and
    dropped). Every player is muted; nothing protected is opened."""
    global player_for, menu_player
    names = ["vlc", "latheport"]
    res: dict = {"stage": "14f", "date": time.strftime("%Y-%m-%d"), "machine": measure.machine(),
                 "vlc": players.vlc_version(), "players": names, "runs": a.runs, "nav_runs": a.nav_runs,
                 "seconds": a.seconds, "capture": "PrintWindow (PW_RENDERFULLCONTENT) of VLC's video window and of "
                 "reelport's window's client area inside Latheport's player", "discs": [],
                 "refused": [{"disc": "dvd-protected, bd-protected", "why": "the protected-looking controls are never "
                              "opened by a player here (tests/test_player14f.py checks the sentence)"}]}
    print("controls", flush=True)
    res["controls"] = controls(psutil)
    public = a.public or "ia-workin-stiff-s1"
    picked = [e for e in disc_entries() if (e["name"], e["form"]) in
              (("dvd-ntsc", "folder"), ("dvd-ntsc", "image"), ("bd-h264", "folder"), (public, "image"))]
    only = {s for s in a.only.split(",") if s}
    # Latheport in the shared session code: player_for / menu_player give Latheport's player for "latheport"
    old_pf, old_mp = player_for, menu_player

    def pf(name, entry, title, vlc_index):
        return old_pf(name, entry, title, vlc_index) if name == "vlc" else player_14f(name, entry, title, None)

    def mp(name, entry):
        return old_mp(name, entry) if name == "vlc" else LatheportDisc(str(entry["path"]))
    player_for, menu_player = pf, mp
    COMMANDS["latheport"] = COMMANDS["reelport"]
    try:
        for e in picked:
            if only and f"{e['name']}:{e['form']}" not in only and e["name"] not in only:
                continue
            why = marked(e)
            if why:
                res["refused"].append({"disc": e["name"], "form": e["form"], "why": why})
                continue
            print(f"{e['name']} ({e['form']})", flush=True)
            row: dict = {"disc": e["name"], "form": e["form"], "kind": e["kind"]}
            truth = titles_of(e)
            lists = vlc_lists(e)
            if truth:
                tr = truth
                if e["kind"] == "bluray" and e["form"] == "image":
                    tr = [t for t in truth if t["mpls"] == e["truth"]["iso"]["holds_playlist"]]
                lists["compare"] = compare_lists(lists, tr, e["kind"])
            vidx = {r["truth"]: r.get("vlc_index") for r in lists.get("compare", {}).get("rows", [])}
            # the first picture as the disc is opened (VLC: the disc's MRL, its own start; Latheport: the path)
            fm = first_menu_of(e)
            if e["kind"] == "bluray":
                import reelport as rp
                with rp.Disc(e["path"]) as d:
                    main = d.titles()["main"]
                t1 = next(t for t in truth if t["n"] == main)
                frame, dar = frame_of(e, t1)
                want = (t1["start"], t1["start"] + t1["length"])
                what, vlc_at = f"the main feature (playlist {main})", vidx.get(main)
            elif fm:
                frame, dar = frame_of(e, {"aspect": fm["aspect"]})
                want = (fm["start"], fm["start"] + fm["length"])
                what, vlc_at = fm["what"], None
            else:
                frame = dar = want = None
                what, vlc_at = "the first picture (any)", None
            first: dict = {"what": what, "vlc_target": "its title" if vlc_at is not None else "the disc's own start"}

            def once(n, e=e, vlc_at=vlc_at, frame=frame, dar=dar, want=want):
                t0 = time.perf_counter()
                p = player_14f(n, e, None, vlc_at)
                try:
                    t, s = watch(p, t0, 20.0, frame, dar, want)
                    p.check()
                    ready = None
                    if n == "latheport" and getattr(p, "script", None):     # the player built (READY)
                        end = time.perf_counter() + 5
                        while p.ready is None and p.alive() and time.perf_counter() < end:
                            time.sleep(0.005)
                        ready = None if p.ready is None else round((p.ready - t0) * 1000, 1)
                    return {"ok": t is not None, "kind": None if t else "timeout",
                            **({"ms": round(t * 1000, 1), "second": s} if t else {}),
                            **({"player_ready_ms": ready} if n == "latheport" else {})}
                except PlayerError as ex:
                    return {"ok": False, "kind": "player_error", "error": str(ex), "dialog": p.dialog}
                finally:
                    p.close()
                    measure.pause_between()
            for n in names:
                first[n] = {"warmup": once(n), "samples": []}
            for i in range(a.runs):
                for n in (names if i % 2 == 0 else names[::-1]):
                    first[n]["samples"].append(once(n))
            for n in names:
                first[n].update(summarize(first[n]["samples"]))
            ready = [x["player_ready_ms"] for x in first["latheport"]["samples"] if x.get("player_ready_ms")]
            first["latheport"]["player_ready"] = measure.summary(ready)
            if want:                         # control: a wrong target must time out in Latheport's player
                wrong = (want[1] + 30, want[1] + 35)
                t0 = time.perf_counter()
                p = player_14f("latheport", e, None, None)
                try:
                    tw, sw = watch(p, t0, 6.0, frame, dar, wrong)
                finally:
                    p.close()
                    measure.pause_between()
                first["control_wrong_target"] = control(f"latheport_{e['name']}_{e['form']}_first_wrong_target",
                                                        tw is None, f"seconds {wrong}: {'not seen' if tw is None else sw}")
            row["first"] = first
            print(f"  first ({what}): vlc {first['vlc'].get('median_ms')} ms, latheport "
                  f"{first['latheport'].get('median_ms')} ms", flush=True)
            if e["name"] == "dvd-ntsc" and e["form"] == "folder":
                sessions: dict = {n: [] for n in names}
                for i in range(a.nav_runs):
                    for n in (names if i % 2 == 0 else names[::-1]):
                        s = menu_session(n, e)
                        sessions[n].append(s)
                        print(f"  menu {n}: {json.dumps({k: v for k, v in s.items() if k != 'controls'})}",
                              flush=True)
                row["menu"] = {"sessions": sessions, "lines": {}}
                for line in ("first_menu_ms", "button_ms", "menu_to_title_ms", "menu_key_ms", "resume_ms"):
                    row["menu"]["lines"][line] = {n: {**measure.summary([s[line] for s in sessions[n]
                                                                         if s.get(line) is not None]),
                                                      "failed": sum(s.get(line) is None for s in sessions[n])}
                                                  for n in names}
            if truth and not (e["kind"] == "bluray" and e["form"] == "image"):
                sessions = {n: [] for n in names}
                for i in range(a.nav_runs):
                    for n in (names if i % 2 == 0 else names[::-1]):
                        sessions[n].append(nav(e, lists, n))
                row["nav"] = {"sessions": sessions, "lines": {}}
                for n in names:
                    for line in ("chapter_next", "chapter_prev", "seek", "switch"):
                        got = [s.get("lines", {}).get(line, {}) for s in sessions[n]]
                        row["nav"]["lines"].setdefault(line, {})[n] = {
                            **summarize([g for g in got if "ok" in g]), "landed": [g.get("landed_second") for g in got],
                            "not_tested": [g.get("why") for g in got if g.get("status") == "not tested"],
                            "session_failed": [s.get("why") for s in sessions[n] if s.get("status") == "FAIL"]}
                    print(f"  nav {n}: " + ", ".join(f"{k} {row['nav']['lines'][k][n].get('median_ms')}"
                                                     for k in row["nav"]["lines"]), flush=True)
            else:
                row["nav"] = {"status": "not tested", "why": "no seconds on the picture of a downloaded disc"}
            row["steady"] = {n: [] for n in names}
            fps_hint = None
            title = None
            if e["kind"] == "bluray":
                title = main
            elif truth:
                title = truth[0]["n"]
            for i in range(2):
                for n in (names if i % 2 == 0 else names[::-1]):
                    if title is None:        # the public DVD: as opened (VLC: its own start), title 1 of the IFO
                        row["steady"][n].append(steady(e, a.seconds, psutil, {}, n, 1, 1, fps_hint))
                    else:
                        vi = vidx.get(title, title) if e["kind"] == "bluray" else title
                        row["steady"][n].append(steady(e, a.seconds, psutil, {}, n, title,
                                                       -1 if vi is None else vi, fps_hint))
            for n in names:
                ok = [s for s in row["steady"][n] if s.get("ok")]
                print(f"  steady {n}: " + ", ".join(f"{s.get('cpu_pct_of_one_core')} % {s.get('private_mb')} MB "
                                                     f"{(s.get('frames') or {}).get('dropped_or_late')} dropped"
                                                     for s in ok), flush=True)
            res["discs"].append(row)
            measure.save(res, ROOT / a.out)
    finally:
        player_for, menu_player = old_pf, old_mp
    return res


# ---- run ----------------------------------------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--players", default="vlc,reelport,latheport")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--only", default="", help="comma list of disc names")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--out", default="benchmarks/scorecard/results/m14-baseline.json")
    ap.add_argument("--stage", default="14a", choices=["14a", "14c", "14d", "14e", "14f"])
    ap.add_argument("--nav-runs", type=int, default=3)
    ap.add_argument("--runner")
    ap.add_argument("--latheport")
    ap.add_argument("--latheport-disc")
    ap.add_argument("--latheport-disc-14f")
    ap.add_argument("--latheport-runner", default="14g", choices=["14g", "14f"],
                    help="14f: Latheport timed as 14f did (m14.py's imports first, the picture read once the player "
                    "is built)")
    ap.add_argument("--public", default="", help="14f: the downloaded DVD (default ia-workin-stiff-s1)")
    a = ap.parse_args()
    if a.runner:
        sys.exit(runner(a.runner))
    if a.latheport:
        sys.exit(latheport_runner(a.latheport))
    if a.latheport_disc:
        sys.exit(latheport_disc_runner(a.latheport_disc))
    if a.latheport_disc_14f:
        sys.exit(_latheport_disc_runner_before_14g(a.latheport_disc_14f))
    if a.latheport_runner == "14f":
        global LatheportDisc
        LatheportDisc = LatheportDisc14f
    import psutil
    if a.stage in ("14c", "14d", "14e", "14f"):
        started = time.perf_counter()
        res = {"14c": stage14c, "14d": stage14d, "14e": stage14e, "14f": stage14f}[a.stage](a, psutil)
        res["minutes"] = round((time.perf_counter() - started) / 60, 1)
        measure.save(res, ROOT / a.out)
        print(f"saved {a.out} ({res['minutes']} min)", flush=True)
        return
    names = [n for n in a.players.split(",") if n]
    only = {s for s in a.only.split(",") if s}
    started = time.perf_counter()
    res: dict = {"stage": "14a baseline", "date": time.strftime("%Y-%m-%d"), "machine": measure.machine(),
                 "vlc": players.vlc_version(), "players": names, "runs": a.runs, "seconds": a.seconds,
                 "capture": "PrintWindow (PW_RENDERFULLCONTENT) of the player's video window", "discs": []}
    print("controls", flush=True)
    res["controls"] = controls(psutil)
    entries = [e for e in disc_entries() if not only or e["name"] in only]
    refused = [{"disc": "dvd-protected", "why": "the protected-looking control is never opened"}]
    list_rows = []
    for e in entries:
        why = marked(e)
        if why:
            refused.append({"disc": e["name"], "form": e["form"], "why": why})
            continue
        label = f"{e['name']} ({e['form']})"
        print(f"{label}", flush=True)
        row: dict = {"disc": e["name"], "form": e["form"], "kind": e["kind"],
                     "path": e["path"].relative_to(ROOT).as_posix()}
        truth = titles_of(e)
        lists = vlc_lists(e)
        lists["compare"] = compare_lists(lists, truth, e["kind"]) if truth else {"status": "not tested",
                                                                       "why": "no truth for a downloaded disc"}
        if e["kind"] == "bluray":           # VLC's list with its Blu-ray menus turned off (every playlist a title)
            plain = vlc_lists(e, ["--no-bluray-menu"])
            plain["compare"] = compare_lists(plain, truth, e["kind"])
            row["lists_no_bluray_menu"] = plain
            print(f"  lists (--no-bluray-menu): {plain['compare']['status']} {plain.get('count')}", flush=True)
        row["lists"] = lists
        list_rows.append((lists, truth, e["kind"]))
        print(f"  lists: {lists['compare']['status']} {lists.get('count')} {lists.get('error', '')}", flush=True)
        scheme = "dvd" if e["kind"] == "dvd" else "bluray"
        fm = first_menu_of(e)
        other = e["path"]
        if e["kind"] == "bluray" or (fm is None and e["truth"] is not None):
            row["menu"] = {"status": "not tested", "why": "no menu on the disc (tsMuxeR writes none)"
                           if e["kind"] == "bluray" else "no menu"}
        else:
            frame, dar = frame_of(e, {"aspect": (fm or {}).get("aspect", "4:3")})
            want = (fm["start"], fm["start"] + fm["length"]) if fm else None
            row["menu"] = {"what": fm["what"] if fm else "first picture (any)",
                           **turns(e, ["vlc"], a.runs, mrl(scheme, e["path"]), frame, dar, want, other)}
            if fm:
                wrong = (fm["start"] + 40, fm["start"] + 45) if fm["start"] < 80 else (0, 5)
                c = vlc_first(mrl(scheme, e["path"]), frame, dar, wrong, 6.0)
                row["menu"]["control_wrong_target"] = control(f"{e['name']}_{e['form']}_menu_wrong_target",
                                                              not c["ok"], f"seconds {wrong}: {c}")
            print(f"  menu: vlc {row['menu'].get('vlc', {}).get('median_ms')} ms", flush=True)
        if truth:
            t1 = truth[0]
            frame, dar = frame_of(e, {"aspect": t1["aspect"]})
            want = (t1["start"], t1["start"] + t1["length"])
            idx = next((r.get("vlc_index") for r in lists["compare"].get("rows", []) if r["truth"] == t1["n"]), 1)
            target = mrl(scheme, e["path"], idx if idx is not None else 1)
            row["title"] = {"vlc_mrl_title": idx, **turns(e, ["vlc"], a.runs, target, frame, dar, want, other)}
            wrong = (t1["start"] + t1["length"] + 30, t1["start"] + t1["length"] + 35)
            c = vlc_first(target, frame, dar, wrong, 6.0)
            row["title"]["control_wrong_target"] = control(f"{e['name']}_{e['form']}_title_wrong_target", not c["ok"],
                                                           f"seconds {wrong}: {c}")
        else:
            row["title"] = {"what": "first picture of MRL#1",
                            **turns(e, ["vlc"], a.runs, mrl(scheme, e["path"], 1), None, None, None, other)}
        print(f"  title: vlc {row['title'].get('vlc', {}).get('median_ms')} ms", flush=True)
        row["nav"] = nav(e, lists)
        row["steady"] = steady(e, a.seconds, psutil, lists)
        print(f"  steady: {row['steady'].get('cpu_pct_of_one_core')} % {row['steady'].get('private_mb')} MB "
              f"{row['steady'].get('frames')}", flush=True)
        res["discs"].append(row)
        measure.save(res, ROOT / a.out)          # kept as it goes, so a stop costs little
    res["refused"] = refused
    res["controls"].append(list_control(list_rows))
    if any(n != "vlc" for n in names):
        print("reelport and Latheport given the discs", flush=True)
        res["today"] = today([e for e in entries if not marked(e)], names)
    res["minutes"] = round((time.perf_counter() - started) / 60, 1)
    measure.save(res, ROOT / a.out)
    print(f"saved {a.out} ({res['minutes']} min)", flush=True)


if __name__ == "__main__":
    main()
