"""M10 stage 10b3: RGB pictures made into video (a GIF, every picture format through one, RGB-coded video, videos
joined) in the YUV players read them with, and a GIF's first frame. Before and after, taking turns.

    python benchmarks/scorecard/m10into.py [--rounds 2] [--before-src DIR] [--skip into,join,cut]
        [--out benchmarks/scorecard/results/m10-into-10b3.json]

  before   Latheport's source at the last commit (--before-src: a folder holding its latheport folder)
  after    this tree
Both sides use the same reelport (reelport.dll_path()). Each side runs in a fresh process per job, the side that
goes first alternating per round and job. Every file here is made by this script (numpy, Pillow, FFmpeg).

into   Two pictures, solid colour patches (8 colours in 160 x 120 blocks) and a photo-like one (smooth colour
       waves, soft discs, fixed noise), at 1280x720 and 1280x544 (HD: BT.709) and 640x360 (SD: BT.601), each through
         gif-mp4   a GIF of it (Pillow, 256 colours) to MP4          (reference: the GIF's own colours)
         gif-avi   the same GIF to AVI (MPEG-4 Part 2: no matrix name; reelport doesn't play it: FFmpeg only)
         png-mp4   the PNG to MP4 (Latheport's route, through a GIF)   (reference: the PNG)
         mov-mp4   the picture as RGB-coded video (PNG in MOV, 1 s) to MP4 (reference: the picture)
       Decoded the ways a player does: R = reelport's frame 0 (frames for the host); F = FFmpeg's frame read with the
       matrix the file names, or the rule's for its size where it names none. Measured: PSNR over R, G and B and the
       mean error (levels), the patches inside their blocks only (6 pixels in from every edge), the photo per pixel
       (png-mp4: of 8 x 8 means, the GIF's dithering averaged out). Controls: F read with the other matrix (O), and
       the frame against the other picture (X). A check passes when R (or F where reelport can't play it) is closer
       to the reference than O by 3 dB and than X by 10 dB.
join   Patches as video: untagged HD (1280x720, BT.709 YUV), untagged SD (640x360, BT.601), and RGB (PNG in MOV,
       1280x720), joined to MP4 in pairs (hd+sd, sd+hd, mov+hd, hd+hd); the patches' colours inside each part as
       reelport shows the result (mean error, PSNR) against the colours drawn. Control: the other matrix (FFmpeg).
cut    Frame-numbered H.264 (10 black or white blocks; framenum.py) at 24, 25, 29.97, 30 and 60 fps, cut with Start at
       the time of frame N (as Latheport keeps it, to the millisecond) for N = 0 (no cut), 10, 45, 46, 47, 100, to GIF,
       to animated WebP and to MP4 (End at a second later): the first frame's number (= N passes), the GIF's first 8
       against the frame on screen at their times, and a control: frame N + 1 of the source is another number and
       a different picture (PSNR of frame N against N + 1)."""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
BEFORE_SRC = ROOT / "work" / "m10" / "before10b3"
SIZES = ("1280x720", "1280x544", "640x360")
PICTURES = ("patches", "photo")
ROUTES = ("gif-mp4", "gif-avi", "png-mp4", "mov-mp4")
PATCHES = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255), (128, 128, 128),
           (200, 120, 40)]
SETPARAMS = {"bt709": "bt709", "bt601": "bt470bg"}
RATES = {"24": 24, "25": 25, "30000/1001": 30000 / 1001, "30": 30, "60": 60}
CUTS = (0, 10, 45, 46, 47, 100)
Q = ["-hide_banner", "-loglevel", "error", "-y", "-nostdin"]


# ---------------------------------------------------------------- pictures and measures

def picture(kind: str, w: int, h: int):
    import numpy as np
    if kind == "patches":
        out = np.zeros((h, w, 3), np.uint8)
        for by in range(0, h, 120):
            for bx in range(0, w, 160):
                out[by:by + 120, bx:bx + 160] = PATCHES[(bx // 160 + by // 120 * 3) % len(PATCHES)]
        return out
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    r = 128 + 90 * np.sin(x / 97 + y / 150)
    g = 128 + 90 * np.sin(x / 61 - y / 83 + 1)
    b = 128 + 90 * np.cos((x + y) / 120)
    img = np.stack([r, g, b], axis=2)
    for cx, cy, rad, col in ((0.3, 0.4, 0.18, (230, 60, 40)), (0.7, 0.6, 0.22, (40, 90, 220)), (0.5, 0.25, 0.1, (250, 220, 60))):
        d = np.sqrt((x - cx * w) ** 2 + (y - cy * h) ** 2) / (rad * min(w, h))
        a = np.clip(1.5 - d, 0, 1)[:, :, None]
        img = img * (1 - a) + np.array(col) * a
    rng = np.random.default_rng(7)
    img += rng.normal(0, 4, img.shape)
    return np.clip(img, 0, 255).round().astype(np.uint8)


def interior(ref, edge: int = 6):
    """Pixels whose colour is the same `edge` pixels round (the patches' blocks, in from their edges)."""
    import numpy as np
    m = np.ones(ref.shape[:2], bool)
    for dy in (-edge, 0, edge):
        for dx in (-edge, 0, edge):
            m &= np.all(np.roll(ref, (dy, dx), (0, 1)) == ref, axis=2)
    return m


def measure(x, ref, mask=None, k: int = 1) -> dict:
    import numpy as np
    if x is None or ref is None or x.shape != ref.shape:
        return {"psnr": None, "mean_error": None}
    a, b = x.astype(np.float64), ref.astype(np.float64)
    if k > 1:
        hh, ww = a.shape[0] // k * k, a.shape[1] // k * k
        a, b = (z[:hh, :ww].reshape(hh // k, k, ww // k, k, 3).mean(axis=(1, 3)) for z in (a, b))
    d = a - b
    if mask is not None:
        d = d[mask]
    mse = float((d ** 2).mean())
    return {"psnr": 99.0 if mse == 0 else round(float(10 * np.log10(255 ** 2 / mse)), 2),
            "mean_error": round(float(np.abs(d).mean()), 2)}


def ffprobe(ff: str, path: Path) -> dict:
    out = subprocess.run([str(Path(ff).with_name("ffprobe.exe")), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,color_space", "-of", "json", str(path)], capture_output=True, text=True,
                         check=True).stdout
    return json.loads(out)["streams"][0]


def ff_frame(ff: str, path: Path, t: float, matrix: str):
    """FFmpeg's frame at t read with matrix (bt709 / bt601), as RGB."""
    import io

    import numpy as np
    from PIL import Image
    png = subprocess.run([ff, *Q, "-ss", f"{t:.4f}", "-i", str(path), "-vf", f"setparams=colorspace={SETPARAMS[matrix]}",
                          "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"], capture_output=True, check=True,
                         creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS).stdout
    with Image.open(io.BytesIO(png)) as im:
        return np.asarray(im.convert("RGB"))


def players_matrix(ff: str, path: Path) -> tuple[str, str]:
    """(the matrix players read the file with, how they know: "named" or "size")."""
    st = ffprobe(ff, path)
    cs = str(st.get("color_space") or "")
    if cs in ("bt709",):
        return "bt709", "named"
    if cs in ("bt470bg", "smpte170m"):
        return "bt601", "named"
    hd = int(st["width"]) >= 1280 or int(st["height"]) > 576
    return ("bt709" if hd else "bt601"), "size"


def reelport_frame(path: Path, t: float):
    sys.path.insert(0, str(HERE))
    import m10colours
    try:
        return m10colours._reelport_frames(path, [t])[0]
    except Exception:  # noqa: BLE001  reelport can't open it (MPEG-4 Part 2): not tested that way
        return None


# ---------------------------------------------------------------- the jobs (one side, a fresh process)

def job_into(size: str, work: Path) -> dict:
    import numpy as np
    from PIL import Image

    from latheport import engines, pipeline
    ff = engines.find("ffmpeg")
    w, h = (int(v) for v in size.split("x"))
    pics = {k: picture(k, w, h) for k in PICTURES}
    out: dict = {"size": size, "rows": []}
    for kind in PICTURES:
        pic, other_pic = pics[kind], pics[next(p for p in PICTURES if p != kind)]
        png = work / f"{kind}.png"
        Image.fromarray(pic).save(png)
        gif = work / f"{kind}.gif"
        Image.fromarray(pic).quantize(256).save(gif)
        with Image.open(gif) as im:
            gif_rgb = np.asarray(im.convert("RGB"))
        mov = work / f"{kind}.mov"
        subprocess.run([ff, *Q, "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", size, "-framerate", "10", "-i", "-", "-c:v", "png",
                        str(mov)], input=pic.tobytes() * 10, check=True, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        for route in ROUTES:
            src, fmt, ref = {"gif-mp4": (gif, "mp4", gif_rgb), "gif-avi": (gif, "avi", gif_rgb),
                             "png-mp4": (png, "mp4", pic), "mov-mp4": (mov, "mp4", pic)}[route]
            t0 = time.perf_counter()
            dst = pipeline.convert(src, fmt, work / route / kind)
            secs = round(time.perf_counter() - t0, 3)
            matrix, how = players_matrix(ff, dst)
            other = "bt601" if matrix == "bt709" else "bt709"
            st = ffprobe(ff, dst)
            r = reelport_frame(dst, 0.0)
            f, o = ff_frame(ff, dst, 0.0, matrix), ff_frame(ff, dst, 0.0, other)
            mask = interior(ref) if kind == "patches" else None
            k = 8 if (kind == "photo" and route == "png-mp4") else 1
            row = {"picture": kind, "route": route, "seconds": secs, "named": st.get("color_space"),
                   "out_size": f"{st['width']}x{st['height']}", "players_matrix": matrix, "players_know_by": how,
                   "R": measure(r, ref, mask, k), "F": measure(f, ref, mask, k), "O": measure(o, ref, mask, k),
                   "X": measure(r if r is not None else f, other_pic, mask, k)}
            if kind == "patches":
                got = r if r is not None else f
                row["red_shown"] = [round(float(v), 1) for v in got[np.all(ref == (255, 0, 0), axis=2) & mask].mean(axis=0)]
            out["rows"].append(row)
    return out


def _clip(ff: str, path: Path, size: str, matrix: str, rgb: bool = False) -> Path:
    """Patches as 1.5 s of 30 fps video: H.264 YUV put in with matrix and named nothing, or PNG in MOV (rgb)."""
    w, h = (int(v) for v in size.split("x"))
    pic = picture("patches", w, h)
    codec = (["-c:v", "png"] if rgb else
             ["-vf", f"scale=out_color_matrix={matrix}:out_range=tv,format=yuv420p,setparams=colorspace=unknown",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "10", "-colorspace", "unknown"])
    subprocess.run([ff, *Q, "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", size, "-framerate", "30", "-i", "-", *codec, str(path)],
                   input=pic.tobytes() * 45, check=True, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    return path


def job_join(work: Path) -> dict:
    import numpy as np
    from PIL import Image

    from latheport import engines, pipeline
    ff = engines.find("ffmpeg")
    clips = {"hd": _clip(ff, work / "hd.mp4", "1280x720", "bt709"), "sd": _clip(ff, work / "sd.mp4", "640x360", "bt601"),
             "mov": _clip(ff, work / "mov.mov", "1280x720", "", rgb=True)}
    for name, p in clips.items():
        st = ffprobe(ff, p)
        assert str(st.get("color_space") or "unknown") in ("unknown", "gbr"), (name, st)
    out: dict = {"rows": []}
    for pair in (("hd", "sd"), ("sd", "hd"), ("mov", "hd"), ("hd", "hd")):
        dst = pipeline.join([clips[pair[0]], clips[pair[1]]], "mp4", work / "-".join(pair))
        st = ffprobe(ff, dst)
        w, h = int(st["width"]), int(st["height"])
        matrix, how = players_matrix(ff, dst)
        other = "bt601" if matrix == "bt709" else "bt709"
        for part, t in ((0, 0.5), (1, 2.0)):
            # the part's picture as the join fits it: scaled into the frame, bars round it
            sw, sh = (1280, 720) if pair[part] != "sd" else (640, 360)
            scale = min(w / sw, h / sh)
            fw, fh = round(sw * scale), round(sh * scale)
            ref = np.zeros((h, w, 3), np.uint8)
            ref[(h - fh) // 2:(h - fh) // 2 + fh, (w - fw) // 2:(w - fw) // 2 + fw] = np.asarray(
                Image.fromarray(picture("patches", sw, sh)).resize((fw, fh), Image.NEAREST))
            mask = interior(ref, 8) & np.any(ref > 0, axis=2)
            r = reelport_frame(dst, t)
            o = ff_frame(ff, dst, t, other)
            got = r
            row = {"pair": "+".join(pair), "part": pair[part], "out_size": f"{w}x{h}", "named": st.get("color_space"),
                   "players_matrix": matrix, "players_know_by": how, "R": measure(r, ref, mask),
                   "F": measure(ff_frame(ff, dst, t, matrix), ref, mask), "O": measure(o, ref, mask)}
            if got is not None:
                row["red_shown"] = [round(float(v), 1) for v in got[np.all(ref == (255, 0, 0), axis=2) & mask].mean(axis=0)]
            out["rows"].append(row)
    return out


def job_cut(rate: str, work: Path) -> dict:
    import numpy as np
    from PIL import Image
    sys.path.insert(0, str(HERE))
    from framenum import make, number

    from latheport import engines, pipeline
    ff = engines.find("ffmpeg")
    fps = RATES[rate]
    src = make(work / "num.mp4", ff, fps=rate, frames=200)

    def frames(path: Path, k: int) -> list:
        got = []
        with Image.open(path) as im:
            for i in range(k):
                try:
                    im.seek(i)
                except EOFError:
                    break
                got.append(number(np.asarray(im.convert("RGB"))))
        return got

    def source_frame(n: int):
        raw = subprocess.run([ff, *Q, "-i", str(src), "-vf", f"select=eq(n\\,{n})", "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(240, 320, 3)

    out: dict = {"rate": rate, "rows": []}
    for n in CUTS:
        t = round(n / fps, 3)
        opts = {"end": f"{t + 1:.3f}"} | ({"start": f"{t:.3f}"} if n else {})
        gif = pipeline.convert(src, "gif", work / f"gif{n}", options=opts)
        webp = pipeline.convert(src, "webp", work / f"webp{n}", options=opts)
        mp4 = pipeline.convert(src, "mp4", work / f"mp4{n}", options=opts)
        raw = subprocess.run([ff, *Q, "-i", str(mp4), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, check=True).stdout
        g = frames(gif, 8)
        want = [math.floor((t + k / 12 + 0.0005) * fps) for k in range(8)]
        a, b = source_frame(n), source_frame(n + 1)
        out["rows"].append({"n": n, "start": t, "gif": g, "gif_want": want, "webp_first": frames(webp, 1)[0],
                            "mp4_first": number(np.frombuffer(raw, np.uint8).reshape(240, 320, 3)),
                            "ctl_next_number": number(b), "ctl_this_number": number(a),
                            "ctl_n_vs_next_psnr": measure(a, b)["psnr"]})
    return out


def child(side: str, kind: str, arg: str, work: Path) -> None:
    import latheport
    src = Path(latheport.__file__).resolve().parents[1]
    want = Path(os.environ["M10INTO_SRC"]).resolve()
    if src != want:
        raise SystemExit(f"{side}: latheport came from the wrong tree ({src})")
    res = job_into(arg, work) if kind == "into" else job_join(work) if kind == "join" else job_cut(arg, work)
    res.update(side=side, kind=kind)
    print("RESULT " + json.dumps(res), flush=True)


# ---------------------------------------------------------------- the parent

def run_side(side: str, kind: str, arg: str, args, keep: Path) -> dict:
    work = keep / side / kind / arg.replace("/", "_").replace("x", "_")
    work.mkdir(parents=True, exist_ok=True)
    src = str(args.before_src if side == "before" else ROOT)
    env = dict(os.environ, M10INTO_SRC=src)
    code = (f"import sys; sys.path.insert(0, {src!r}); sys.path.insert(1, {str(HERE)!r}); "
            f"import m10into as m; m.child({side!r}, {kind!r}, {arg!r}, __import__('pathlib').Path({str(work)!r}))")
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, cwd=str(work), timeout=900, check=False, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    line = next((x for x in proc.stdout.splitlines() if x.startswith("RESULT ")), None)
    if proc.returncode or line is None:
        return {"kind": kind, "arg": arg, "side": side, "error": (proc.stderr or proc.stdout).strip().splitlines()[-4:]}
    return json.loads(line[7:])


def judge_into(row: dict) -> str:
    m = (row["R"]["psnr"] if row["R"]["psnr"] is not None else row["F"]["psnr"])
    o, x = row["O"]["psnr"], row["X"]["psnr"]
    if m is None or o is None or x is None:
        return "not tested"
    return "pass" if m > o + 3 and m > x + 10 else "FAIL"


def judge_join(row: dict) -> str:
    m, o = row["R"]["psnr"], row["O"]["psnr"]
    if m is None or o is None:
        return "not tested"
    return "pass" if m > o + 3 else "FAIL"


def judge_cut(row: dict) -> dict:
    ctl_ok = row["ctl_next_number"] == row["n"] + 1 and row["ctl_this_number"] == row["n"] and \
        (row["ctl_n_vs_next_psnr"] or 99) < 20
    if not ctl_ok:
        return {"gif_first": "not tested", "gif_times": "not tested", "webp_first": "not tested", "mp4_first": "not tested"}
    return {"gif_first": "pass" if row["gif"][:1] == [row["n"]] else "FAIL",
            "gif_times": "pass" if row["gif"] == row["gif_want"] else "FAIL",
            "webp_first": "pass" if row["webp_first"] == row["n"] else "FAIL",
            "mp4_first": "pass" if row["mp4_first"] == row["n"] else "FAIL"}


def main() -> None:
    sys.path.insert(0, str(HERE))
    import measure as meas
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--before-src", type=Path, default=BEFORE_SRC)
    ap.add_argument("--skip", default="")
    ap.add_argument("--out", type=Path, default=HERE / "results" / "m10-into-10b3.json")
    args = ap.parse_args()
    skip = set(filter(None, args.skip.split(",")))
    keep = Path(tempfile.mkdtemp(prefix="m10into-"))
    wall = time.perf_counter()
    res: dict = {"scorecard": "M10 stage 10b3: RGB into video, joins, a GIF's first frame (before and after, taking turns)",
                 "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "machine": meas.machine(),
                 "rounds": args.rounds, "into": [], "join": [], "cut": []}
    jobs = ([("into", s) for s in SIZES] if "into" not in skip else []) + ([("join", "-")] if "join" not in skip else []) + \
           ([("cut", r) for r in RATES] if "cut" not in skip else [])
    for rnd in range(args.rounds):
        for i, (kind, arg) in enumerate(jobs):
            for side in (("before", "after") if (rnd + i) % 2 == 0 else ("after", "before")):
                t0 = time.perf_counter()
                row = run_side(side, kind, arg, args, keep / f"r{rnd}")
                row["round"], row["job_s"] = rnd, round(time.perf_counter() - t0, 1)
                for r in row.get("rows", []):
                    r["check"] = (judge_into(r) if kind == "into" else judge_join(r) if kind == "join" else judge_cut(r))
                res[kind].append(row)
                print(f"r{rnd} {kind} {arg} {side}: {row.get('error') or str(len(row.get('rows', []))) + ' rows'} "
                      f"({row['job_s']} s)", flush=True)
            meas.save(res, args.out)
    res["kept"] = keep.name
    res["wall_s"] = round(time.perf_counter() - wall)
    meas.save(res, args.out)
    print(f"done in {res['wall_s']} s -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
