"""M10 stage 10b2: one colour matrix rule for video that names none (BT.709 when 1280 or more wide or more than 576
lines, else BT.601), in reelport and in Latheport's pictures made from video. Before and after, taking turns.

    python benchmarks/scorecard/m10colours.py [--rounds 2] [--before-src DIR] [--before-dll FILE]
        [--out benchmarks/scorecard/results/m10-colours-10b2.json]

  before   Latheport's source at the last commit (--before-src, a copy of its latheport folder's parent) and the
           reelport DLL built from the last commit (--before-dll)
  after    this tree and ..\\reelport\\target\\release\\reelport.dll

Each side runs in a fresh process per file (REELPORT_DLL names its DLL), the two sides taking turns: per round and
file, the side that goes first alternates. The files are work/m10/media10b2 (make_media10b2.py: testsrc2, H.264,
untagged at 1280x720, 640x360, 1280x544, 1024x768, 1024x576 and 720x480; BT.601 named at 1280x720; BT.709 named at
640x360 and 1280x720). On each, at frame N = 45:

  R   reelport's frame N (frames for the host, the video's own size): what players show
  S   the editor's saved frame N (playback.save_frame with the player's matrix)
  P   Latheport's conversion to PNG (pipeline.convert, Start at N / 30 s, Video size 2160p so nothing is scaled;
      the route goes through a GIF, so 256 colours), its first frame
  W   Latheport's conversion to animated WebP, the same way, its first frame as Pillow (libwebp) reads it

PSNR over R, G and B of P, W and S against R and against each other, per pixel and of 8 x 8 pixel means (blocks8:
the GIF's dithering averaged out), each against reelport's frame it is (a GIF at 12 frames a second can start on
N + 1). Controls: reelport's frame 30 later, and FFmpeg's frame read with the other matrix (BT.601 where the rule
says BT.709, and the other way round). A check passes when P (by blocks8), W or S is closer to R than to either
control (by 3 and 1 dB); a missing frame makes it "not tested".

Overlay (video to video, nothing else of the video changes): hd, sd, hd601 and hd709 to MP4 with a watermark picture
of 8 solid colours (opacity 100) and, on hd, with the sepia colour too, and with a red text: the colours inside the
picture laid over (as reelport shows the result) against the picture's own colours (PSNR and the mean error), and
the rest of the frame against the source (encoding noise only), against the other side's (does anything but the
overlay change?) and, with sepia, against the same conversion with sepia and nothing laid over."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MEDIA = ROOT / "work" / "m10" / "media10b2"
BEFORE_SRC = ROOT / "work" / "m10" / "before10b2"
BEFORE_DLL = ROOT / "work" / "m10" / "dll-968c282" / "reelport.dll"
AFTER_DLL = ROOT.parent / "reelport" / "target" / "release" / "reelport.dll"
FPS = 30
N = 45
# file: (what it is, the matrix the rule reads it with)
FILES = {
    "hd.mp4": ("untagged 1280x720", "bt709"),
    "sd.mp4": ("untagged 640x360", "bt601"),
    "hd601.mp4": ("BT.601 named, 1280x720", "bt601"),
    "sd709.mp4": ("BT.709 named, 640x360", "bt709"),
    "hd709.mp4": ("BT.709 named, 1280x720", "bt709"),
    "w1280h544.mp4": ("untagged 1280x544", "bt709"),
    "w1024h768.mp4": ("untagged 1024x768", "bt709"),
    "w1024h576.mp4": ("untagged 1024x576", "bt601"),
    "w720h480.mp4": ("untagged 720x480", "bt601"),
}
OVERLAY_FILES = ("hd.mp4", "sd.mp4", "hd601.mp4", "hd709.mp4")
SETPARAMS = {"bt709": "bt709", "bt601": "bt470bg"}
PATCHES = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255), (128, 128, 128),
           (200, 120, 40)]


# ---------------------------------------------------------------- one side, one file (a fresh process)

def _psnr(a, b, mask=None) -> float | None:
    import numpy as np
    if a is None or b is None or a.shape != b.shape:
        return None
    d = (a.astype(np.float64) - b.astype(np.float64)) ** 2
    if mask is not None:
        if not mask.any():
            return None
        d = d[mask]
    mse = float(d.mean())
    return 99.0 if mse == 0 else round(float(10 * np.log10(255 ** 2 / mse)), 2)


def _blocks(a, k: int):
    """a's k x k pixel means (as floats), or a itself for k = 1."""
    if a is None or k == 1:
        return a
    h, w = a.shape[0] // k * k, a.shape[1] // k * k
    return a[:h, :w].astype(float).reshape(h // k, k, w // k, k, 3).mean(axis=(1, 3))


def _ff_frame(ff: str, path: Path, n: int, setparams: str = ""):
    """FFmpeg's frame n as RGB, read with that matrix (setparams), or FFmpeg's own reading."""
    import numpy as np
    from PIL import Image
    vf = f"select=eq(n\\,{n})" + (f",setparams=colorspace={setparams}" if setparams else "")
    png = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path), "-vf", vf, "-frames:v", "1",
                          "-f", "image2pipe", "-c:v", "png", "-"], capture_output=True, check=True,
                         creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS).stdout
    import io
    with Image.open(io.BytesIO(png)) as im:
        return np.asarray(im.convert("RGB"))


def _reelport_frames(path: Path, times: list[float]) -> list:
    """reelport's frames for the host at those times, at the video's own size (RGB), or None where none came."""
    import numpy as np
    import reelport
    p = reelport.Player(path, host_frames=True, paused=True, muted=True)
    out = []
    try:
        def drain(ok, timeout=6.0, quiet=0.3):
            got, end, last = [], time.monotonic() + timeout, time.monotonic()
            while time.monotonic() < end:
                f = p.take_frame()
                if f is not None:
                    got.append(f)
                    last = time.monotonic()
                    continue
                if ok(got) and time.monotonic() - last >= quiet:
                    break
                time.sleep(0.002)
            return got
        drain(lambda g: g, quiet=0.2)
        for t in times:
            p.seek(t)
            got = drain(lambda g, t=t: g and abs(g[-1][0].pts - t) < 0.25 / FPS)
            if not got or abs(got[-1][0].pts - t) >= 0.25 / FPS:
                out.append(None)
                continue
            info, data = got[-1]
            out.append(np.frombuffer(data, np.uint8).reshape(info.height, info.width, 4)[:, :, 2::-1].copy())
    finally:
        p.close()
    return out


def _first_frame(path: Path):
    import numpy as np
    from PIL import Image
    with Image.open(path) as im:
        im.seek(0)
        return np.asarray(im.convert("RGB"))


def _child_colours(name: str, work: Path) -> dict:
    import shutil

    from PIL import Image

    from latheport import engines, pipeline
    from latheport.editor import playback
    playback.SOUND = False
    ff = engines.find("ffmpeg")
    rule = FILES[name][1]
    other = "bt601" if rule == "bt709" else "bt709"
    path = work / name
    shutil.copy(MEDIA / name, path)
    t = N / FPS
    near = [N - 1, N, N + 1]
    rs = dict(zip([*near, *(k + 30 for k in near)], _reelport_frames(path, [k / FPS for k in near] + [(k + 30) / FPS for k in near])))
    r = rs[N]
    saved_at = playback.save_frame(path, t, {}, playback.player_matrix(path, playback.engine_for(path)))
    s = _first_frame(saved_at)
    opts = {"start": f"{t:.3f}", "video_size": "2160p"}
    t0 = time.perf_counter()
    p = _first_frame(pipeline.convert(path, "png", work / "png", options=opts))
    png_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    w = _first_frame(pipeline.convert(path, "webp", work / "webp", options=opts))
    webp_s = time.perf_counter() - t0
    ff_rule = {k: _ff_frame(ff, path, k, SETPARAMS[rule]) for k in near}
    ff_other = {k: _ff_frame(ff, path, k, SETPARAMS[other]) for k in near}
    res: dict = {"file": name, "what": FILES[name][0], "rule": rule, "engine": playback.engine_for(path),
                 "size": list(r.shape[1::-1]) if r is not None else None,
                 "reelport_vs_ffmpeg_rule": _psnr(r, ff_rule[N]), "reelport_vs_ffmpeg_other": _psnr(r, ff_other[N]),
                 "png_s": round(png_s, 3), "webp_s": round(webp_s, 3)}
    for label, x in (("png", p), ("webp", w), ("saved", s)):
        # the frame it is: N - 1, N or N + 1 (a GIF's 12 frames a second can start on the next), whichever FFmpeg
        # frame it's closest to, read with either matrix
        k = max(near, key=lambda j: max(_psnr(x, ff_rule[j]) or 0, _psnr(x, ff_other[j]) or 0))
        res[f"{label}_frame"] = k
        for tail, blocks in (("", 1), ("_blocks8", 8)):  # blocks8: 8 x 8 pixel means (a GIF's dithering averaged out)
            res[f"{label}_vs_reelport{tail}"] = _psnr(_blocks(x, blocks), _blocks(rs[k], blocks))
            res[f"{label}_ctl_reelport_n30{tail}"] = _psnr(_blocks(x, blocks), _blocks(rs[k + 30], blocks))
            res[f"{label}_ctl_ffmpeg_other{tail}"] = _psnr(_blocks(x, blocks), _blocks(ff_other[k], blocks))
    for label, x in (("png", p), ("webp", w)):
        res[f"{label}_vs_saved"] = _psnr(x, s)
        res[f"{label}_vs_saved_blocks8"] = _psnr(_blocks(x, 8), _blocks(s, 8))
    for label, x in (("reelport", r), ("saved", s), ("png", p), ("webp", w)):
        if x is not None:
            Image.fromarray(x).save(work / f"{label}.png")
    return res


def _child_overlay(name: str, work: Path) -> dict:
    import shutil

    import numpy as np
    from PIL import Image

    from latheport import options, pipeline, registry
    from latheport.converters import media
    path = work / name
    shutil.copy(MEDIA / name, path)
    logo = Image.new("RGBA", (8 * 64, 64), (0, 0, 0, 0))
    for i, c in enumerate(PATCHES):
        logo.paste(Image.new("RGBA", (64, 64), (*c, 255)), (i * 64, 0))
    logo_path = work / "patches.png"
    logo.save(logo_path)
    cases = {"watermark": {"watermark_image": str(logo_path), "watermark_opacity": 100, "watermark_at": "top-left"}}
    if name == "hd.mp4":
        cases["watermark+sepia"] = dict(cases["watermark"], colour="sepia")
        cases["text"] = {"texts": json.dumps([{"text": "RED", "x": 0.5, "y": 0.5, "size": 0.3, "font": "bold",
                                              "colour": "#ff0000", "edge": "shadow"}])}
    t = N / FPS
    src = _reelport_frames(path, [t])[0]
    out: dict = {"file": name, "what": FILES[name][0], "cases": {}}
    sepia = None
    if name == "hd.mp4":  # sepia alone (no overlay: the same code on both sides), for the frame round the overlay
        sepia = _reelport_frames(pipeline.convert(path, "mp4", work / "sepia", options={"colour": "sepia"}), [t])[0]
    for case, opts in cases.items():
        clean = options.clean(opts)
        info = media.probe(path)
        tokens = registry.running(clean, [], [])
        try:
            _, layer_png, _ = media.picture_effects(info, work, sized_later=True)
        finally:
            registry.reset(tokens)
        with Image.open(layer_png) as im:
            layer = np.asarray(im.convert("RGBA"))
        dst = pipeline.convert(path, "mp4", work / case.replace("+", "-"), options=opts)
        got = _reelport_frames(dst, [t])[0]
        # inside: pixels of the picture laid over that are solid and the same as their neighbours 3 px round
        rgb, alpha = layer[:, :, :3].astype(int), layer[:, :, 3]
        inside = alpha == 255
        for dy in range(-3, 4):
            for dx in range(-3, 4):
                inside &= np.all(np.roll(rgb, (dy, dx), (0, 1)) == rgb, axis=2) & (np.roll(alpha, (dy, dx), (0, 1)) == 255)
        ys, xs = np.nonzero(alpha)
        outside = np.ones(alpha.shape, bool)
        if len(ys):
            outside[max(0, ys.min() - 16):ys.max() + 17, max(0, xs.min() - 16):xs.max() + 17] = False
        row: dict = {"inside_pixels": int(inside.sum())}
        if got is not None and got.shape[:2] == alpha.shape:
            diff = np.abs(got.astype(int) - rgb)[inside]
            row.update(inside_psnr=_psnr(got, layer[:, :, :3], inside), inside_mean_error=round(float(diff.mean()), 2),
                       inside_max_error=int(diff.max()) if diff.size else None)
            colours = {}
            for c in PATCHES if case != "text" else [(255, 0, 0)]:
                m = inside & np.all(rgb == c, axis=2)
                if m.any():
                    colours[str(c)] = [round(float(v), 1) for v in got[m].mean(axis=0)]
            row["shown"] = colours
            if case != "watermark+sepia":
                row["outside_vs_source_psnr"] = _psnr(got, src, outside)
            elif sepia is not None:
                row["outside_vs_sepia_alone_psnr"] = _psnr(got, sepia, outside)
                row["outside_vs_sepia_alone_mean_rgb"] = [round(float(v), 3) for v in
                                                         (got.astype(int) - sepia.astype(int))[outside].mean(axis=0)]
            Image.fromarray(got).save(work / f"overlay-{case.replace('+', '-')}.png")
            np.save(work / f"overlay-{case.replace('+', '-')}.npy", got)
            np.save(work / f"overlay-{case.replace('+', '-')}-outside.npy", outside)
        out["cases"][case] = row
    return out


def child(side: str, kind: str, name: str, work: Path) -> None:
    import latheport
    src = Path(latheport.__file__).resolve().parents[1]
    want = Path(os.environ.get("M10COLOURS_BEFORE_SRC") or BEFORE_SRC) if side == "before" else ROOT
    if src != want.resolve():
        raise SystemExit(f"{side}: latheport came from the wrong tree")
    import reelport
    dll = reelport.dll_path()
    res = _child_colours(name, work) if kind == "colours" else _child_overlay(name, work)
    res["side"] = side
    res["dll"] = dll.parent.name
    print("RESULT " + json.dumps(res), flush=True)


# ---------------------------------------------------------------- the parent: turns, controls, the table

def run_side(side: str, kind: str, name: str, args, keep: Path) -> dict:
    work = keep / side / kind / Path(name).stem
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, REELPORT_DLL=str((args.before_dll if side == "before" else AFTER_DLL).resolve()),
               M10COLOURS_BEFORE_SRC=str(args.before_src.resolve()))
    src = str((args.before_src if side == "before" else ROOT).resolve())
    code = (f"import sys; sys.path.insert(0, {src!r}); sys.path.insert(1, {str(Path(__file__).parent)!r}); "
            f"import m10colours as m; m.child({side!r}, {kind!r}, {name!r}, __import__('pathlib').Path({str(work)!r}))")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, cwd=str(work), timeout=600, check=False, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    line = next((x for x in proc.stdout.splitlines() if x.startswith("RESULT ")), None)
    if proc.returncode or line is None:
        return {"file": name, "side": side, "error": (proc.stderr or proc.stdout).strip().splitlines()[-3:]}
    return json.loads(line[7:])


def judge(row: dict, label: str) -> str:
    """pass / FAIL / not tested: label's picture is closer to reelport's frame than to either control (the PNG,
    256 colours dithered, by its 8 x 8 pixel means)."""
    tail = "_blocks8" if label == "png" else ""
    m, n30, oth = (row.get(f"{label}_{k}{tail}") for k in ("vs_reelport", "ctl_reelport_n30", "ctl_ffmpeg_other"))
    if m is None or n30 is None or oth is None:
        return "not tested"
    return "pass" if m > n30 + 3 and m > oth + 1 else "FAIL"


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import measure
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--before-src", type=Path, default=BEFORE_SRC)
    ap.add_argument("--before-dll", type=Path, default=BEFORE_DLL)
    ap.add_argument("--skip", default="")
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m10-colours-10b2.json")
    args = ap.parse_args()
    skip = set(filter(None, args.skip.split(",")))
    keep = Path(tempfile.mkdtemp(prefix="m10colours-"))
    wall = time.perf_counter()
    res: dict = {"scorecard": "M10 stage 10b2: one matrix rule for untagged video (before and after, taking turns)",
                 "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "machine": measure.machine(),
                 "frame": N, "rounds": args.rounds, "colours": [], "overlay": []}
    jobs = ([("colours", f) for f in FILES] if "colours" not in skip else []) + \
           ([("overlay", f) for f in OVERLAY_FILES] if "overlay" not in skip else [])
    for rnd in range(args.rounds):
        for i, (kind, name) in enumerate(jobs):
            sides = ("before", "after") if (rnd + i) % 2 == 0 else ("after", "before")
            for side in sides:
                row = run_side(side, kind, name, args, keep / f"r{rnd}")
                row["round"] = rnd
                if kind == "colours":
                    for label in ("png", "webp", "saved"):
                        row[f"{label}_check"] = judge(row, label)
                res[kind].append(row)
                brief = {k: v for k, v in row.items() if k.endswith(("_vs_reelport", "_check", "error"))}
                print(f"r{rnd} {kind} {name} {side}: {brief if kind == 'colours' else row.get('cases', row.get('error'))}", flush=True)
            measure.save(res, args.out)
    # the overlay outside: after's frame against before's, the same round (only the overlay may change)
    import numpy as np
    for rnd in range(args.rounds):
        for name in OVERLAY_FILES if "overlay" not in skip else ():
            for case in ("watermark", "watermark-sepia", "text"):
                a = keep / f"r{rnd}" / "before" / "overlay" / Path(name).stem / f"overlay-{case}.npy"
                b = keep / f"r{rnd}" / "after" / "overlay" / Path(name).stem / f"overlay-{case}.npy"
                m = keep / f"r{rnd}" / "after" / "overlay" / Path(name).stem / f"overlay-{case}-outside.npy"
                if a.exists() and b.exists():
                    res.setdefault("overlay_outside_after_vs_before", []).append(
                        {"round": rnd, "file": name, "case": case, "psnr": _psnr(np.load(a), np.load(b), np.load(m))})
    res["kept"] = keep.name
    res["wall_s"] = round(time.perf_counter() - wall)
    measure.save(res, args.out)
    print(f"done in {res['wall_s']} s -> {args.out} (frames kept in the temp folder {keep.name})", flush=True)


if __name__ == "__main__":
    main()
