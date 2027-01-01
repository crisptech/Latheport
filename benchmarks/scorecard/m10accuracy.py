"""M10 stage 10a accuracy: reelport's frames for the host, its timeline pictures and its probe, against FFmpeg (the
programs as a black box), no Qt.

    python benchmarks/scorecard/m10accuracy.py [--skip exact,colours,strip,probe]
        [--out benchmarks/scorecard/results/m10-accuracy.json]

  exact    the frame-numbered files (work/m10/media, make_media.py): reelport opened with RP_HOST_FRAMES (box
           960 x 540), seeks to 30 frame times far apart (coded30) and 12 (coded600), each landing on that frame's
           number (the last frame handed over; any picture handed over first is counted); 10 steps on and 10 back,
           each the next (previous) number; play with pause_at: the last frame is the pause-at frame and none after
  colours  reelport's frame N against FFmpeg's frame N at the same size (bgra), PSNR over B, G and R: at the
           video's own size (the colour conversion alone) and at 960 x 540 (the scaling too); FFmpeg with its
           default conversion of untagged video and with BT.709 named (in_color_matrix), its default bicubic and
           bilinear scaling
  strip    reelport's 24 pictures 48 tall: where each lands (its number read off it) against the slot's middle,
           and its PSNR against FFmpeg's frame at that time scaled the same
  probe    reelport's probe against ffprobe on the corpus and the generated files: length, picture size, frame rate,
           rotation, the first sound track's codec, rate and channels, and the counts of tracks

Controls (each must fail as it should, else its row is "not tested"): the reader reads FFmpeg's frame 77 as 77 and
not 78; every exact check is also run against the frame after, which must fail; PSNR against FFmpeg's frame N + 30
and with red and blue swapped must drop well below; the strip check fails one slot later; the probe check fails with
the height 2 off."""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import measure
import players
import reelport
from m10editor import CORPUS, MEDIA, read_number

ROOT = players.ROOT
BOX = (960, 540)
WAIT = 6.0


def ffmpeg() -> str:
    from latheport import engines
    return engines.find("ffmpeg")


def ffprobe() -> str:
    from latheport.assurance import _ffprobe
    return _ffprobe()


def ff_frame(path: Path, n: int, size: tuple[int, int], matrix: str = "", flags: str = "") -> bytes:
    """FFmpeg's frame n (display order) as BGRA at `size` (rotated as FFmpeg shows it)."""
    opts = f":in_color_matrix={matrix}" if matrix else ""
    opts += f":flags={flags}" if flags else ""
    vf = f"select=eq(n\\,{n}),scale={size[0]}:{size[1]}{opts}"
    raw = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path), "-vf", vf,
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "bgra", "-"], capture_output=True, check=True,
                         creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS).stdout
    return raw[:size[0] * size[1] * 4]


def psnr(a: bytes, b: bytes) -> float | None:
    import numpy as np
    if len(a) != len(b) or not a:
        return None
    x = np.frombuffer(a, np.uint8).reshape(-1, 4)[:, :3].astype(np.float64)
    y = np.frombuffer(b, np.uint8).reshape(-1, 4)[:, :3].astype(np.float64)
    mse = float(((x - y) ** 2).mean())
    return 99.0 if mse == 0 else round(float(10 * np.log10(255 ** 2 / mse)), 2)


def swap_rb(a: bytes) -> bytes:
    import numpy as np
    x = np.frombuffer(a, np.uint8).reshape(-1, 4)[:, [2, 1, 0, 3]]
    return x.tobytes()


class Frames:
    """A reelport player with frames for the host, and the frames it hands over."""
    def __init__(self, path: Path, box: tuple[int, int] | None = BOX):
        self.p = reelport.Player(path, host_frames=True, paused=True, muted=True, frames_box=box)
        self.got: list[tuple[reelport.FrameInfo, bytes]] = []

    def drain(self, done, timeout: float = WAIT, quiet: float = 0.0) -> list:
        """Takes frames until done(new frames) holds and then `quiet` seconds pass without a new one."""
        new: list = []
        end = time.monotonic() + timeout
        last = time.monotonic()
        while time.monotonic() < end:
            f = self.p.take_frame()
            if f is not None:
                new.append(f)
                last = time.monotonic()
                continue
            if done(new) and time.monotonic() - last >= quiet:
                break
            time.sleep(0.002)
        self.got += new
        return new

    def close(self) -> None:
        self.p.close()


def number(f) -> int:
    info, data = f
    from PIL import Image
    return read_number(Image.frombytes("RGB", (info.width, info.height), data, "raw", "BGRX"))


# ---------------------------------------------------------------- exact frames

def exact(path: Path, targets: list[int], fps: float, steps: int, pause_from: int, pause_to: int) -> dict:
    fr = Frames(path)
    out: dict = {"file": path.name, "seeks": [], "steps": {"on": 0, "back": 0, "of": steps, "between": 0}}
    try:
        fr.drain(lambda g: g, quiet=0.2)
        for n in targets:
            t = time.perf_counter()
            fr.p.seek(n / fps)
            new = fr.drain(lambda g, n=n: g and number(g[-1]) == n, quiet=0.25)
            ms = None
            for i, f in enumerate(new):
                if number(f) == n:
                    ms = i
                    break
            last = number(new[-1]) if new else None
            out["seeks"].append({"target": n, "landed": last, "exact": last == n, "control_next_fails": last != n + 1,
                                 "others_first": ms if ms is not None else len(new),
                                 "ms": round((time.perf_counter() - t) * 1000)})
        fr.p.seek(300 / fps)
        fr.drain(lambda g: g and number(g[-1]) == 300, quiet=0.25)
        cur = 300
        for kind, d in (("on", 1), ("back", -1)):
            for _ in range(steps):
                fr.p.frame_step(d)
                new = fr.drain(lambda g: g, quiet=0.15)
                nums = [number(f) for f in new]
                out["steps"][kind] += nums[-1:] == [cur + d]
                out["steps"]["between"] += len(nums) - 1 if nums else 0
                cur = nums[-1] if nums else cur
        fr.p.seek(pause_from / fps)
        fr.drain(lambda g: g and number(g[-1]) == pause_from, quiet=0.25)
        fr.p.pause_at(pause_to / fps)
        fr.p.play()
        new = fr.drain(lambda g: g and number(g[-1]) >= pause_to, timeout=(pause_to - pause_from) / fps + 5, quiet=0.8)
        nums = [number(f) for f in new]
        out["pause_at"] = {"from": pause_from, "to": pause_to, "last": nums[-1] if nums else None,
                           "after": sum(1 for x in nums if x > pause_to), "handed_over": len(nums),
                           "state": fr.p.state.name, "stopped_right": bool(nums) and nums[-1] == pause_to,
                           "control_next_fails": not nums or nums[-1] != pause_to + 1}
        st = fr.p.stats()
        out["stats"] = {k: st.get(k) for k in ("shown", "late", "dropped", "held", "decoder")}
    finally:
        fr.close()
    s = out["seeks"]
    out["summary"] = {"seeks_exact": sum(x["exact"] for x in s), "seeks": len(s),
                      "controls_fail": all(x["control_next_fails"] for x in s),
                      "others_first": sum(x["others_first"] for x in s),
                      "steps_exact": f"{out['steps']['on']}/{steps} on, {out['steps']['back']}/{steps} back"}
    print(f"  exact {path.name}: seeks {out['summary']['seeks_exact']}/{len(s)}, steps {out['summary']['steps_exact']}, "
          f"pause_at last {out['pause_at']['last']} (want {pause_to}, {out['pause_at']['after']} after)", flush=True)
    return out


# ---------------------------------------------------------------- colours

def colours(path: Path, fps: float, n: int) -> dict:
    res: dict = {"file": path.name, "frame": n}
    for label, box in (("own size", None), ("960x540", BOX)):
        fr = Frames(path, box)
        try:
            fr.drain(lambda g: g, quiet=0.2)
            fr.p.seek(n / fps)
            new = fr.drain(lambda g: g and abs(g[-1][0].pts - n / fps) < 0.25 / fps, quiet=0.3)
        finally:
            fr.close()
        if not new or abs(new[-1][0].pts - n / fps) >= 0.25 / fps:
            res[label] = {"error": "no frame at that time"}
            continue
        info, data = new[-1]
        size = (info.width, info.height)
        row: dict = {"size": list(size)}
        for name, matrix, flags in (("ffmpeg default", "", ""), ("ffmpeg bt709", "bt709", ""),
                                    ("ffmpeg bt709 bilinear", "bt709", "bilinear")):
            row[name] = psnr(data, ff_frame(path, n, size, matrix, flags))
        far = ff_frame(path, n + 30, size, "bt709")
        row["control_frame_n_plus_30"] = psnr(data, far)
        row["control_red_blue_swapped"] = psnr(swap_rb(data), ff_frame(path, n, size, "bt709"))
        best = max(v for k, v in row.items() if k.startswith("ffmpeg") and v is not None)
        row["controls_fail"] = (row["control_frame_n_plus_30"] or 0) < best - 6 and (row["control_red_blue_swapped"] or 0) < best - 6
        res[label] = row
        print(f"  colours {path.name} {label} {size}: " + ", ".join(f"{k} {v}" for k, v in row.items() if k.startswith(("ffmpeg", "control_"))),
              flush=True)
    return res


# ---------------------------------------------------------------- strip

def strip(path: Path, duration: float, fps: float, limit: float) -> dict:
    t = time.perf_counter()
    pics = reelport.strip(path, 24, 48)
    ms = round((time.perf_counter() - t) * 1000, 1)
    from PIL import Image
    lands, errs, shifted, ps = [], [], [], []
    for i, p in enumerate(pics):
        img = Image.frombytes("RGB", (p.width, p.height), p.bgra, "raw", "BGRX")
        n = read_number(img)
        want = (i + 0.5) * duration / len(pics)
        lands.append(n)
        errs.append(abs(n / fps - want))
        shifted.append(abs(n / fps - want - duration / len(pics)))
        if i % 6 == 0:
            ps.append(psnr(p.bgra, ff_frame(path, n, (p.width, p.height), "bt709")))
    ok = len(pics) == 24 and max(errs) <= limit
    ctl = max(shifted) > limit
    out = {"file": path.name, "ms_first_call": ms, "count": len(pics), "size": [pics[0].width, pics[0].height] if pics else None,
           "landed_frames": lands, "pts_match_numbers": all(abs(p.pts * fps - n) < 0.5 for p, n in zip(pics, lands)),
           "max_error_s": round(max(errs), 3), "limit_s": limit, "lands_right": ok if ctl else None,
           "control_one_slot_later_fails": ctl, "psnr_every_6th_vs_ffmpeg_bt709": ps}
    print(f"  strip {path.name}: {len(pics)} pictures {out['size']}, max error {out['max_error_s']} s (limit {limit}), "
          f"control {'ok' if ctl else 'FAILED'}, PSNR {ps}, {ms} ms", flush=True)
    return out


# ---------------------------------------------------------------- probe

def ff_probe(path: Path) -> dict:
    out = subprocess.run([ffprobe(), "-v", "error", "-show_entries",
                          ("format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,sample_rate,channels"
                           ":stream_side_data=rotation"), "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def compare_probe(path: Path, height_off: int = 0) -> tuple[list[str], dict]:
    f = ff_probe(path)
    r = reelport.probe(path)
    bad = []
    fd, rd = float(f["format"].get("duration") or 0), float(r.get("duration") or 0)
    if abs(fd - rd) > 0.05:
        bad.append(f"duration {rd} for {fd}")
    fv = [s for s in f["streams"] if s["codec_type"] == "video"]
    fa = [s for s in f["streams"] if s["codec_type"] == "audio"]
    rv = [t for t in r["tracks"] if t["kind"] == "video"]
    ra = [t for t in r["tracks"] if t["kind"] == "sound"]
    if (len(fv), len(fa)) != (len(rv), len(ra)):
        bad.append(f"tracks {len(rv)} video, {len(ra)} sound for {len(fv)}, {len(fa)}")
    if fv and rv:
        a, b = fv[0], rv[0]
        if (a["width"], a["height"] + height_off) != (b["width"], b["height"]):
            bad.append(f"size {b['width']}x{b['height']} for {a['width']}x{a['height'] + height_off}")
        num, _, den = a.get("avg_frame_rate", "0/1").partition("/")
        fps = float(num) / float(den or 1) if float(den or 1) else 0.0
        if abs(fps - float(b.get("fps") or 0)) > 0.01:
            bad.append(f"fps {b.get('fps')} for {round(fps, 4)}")
        turn = next((sd.get("rotation") for sd in a.get("side_data_list") or [] if "rotation" in sd), 0)
        if round(float(turn)) % 360 != int(b.get("rotation") or 0) % 360:
            bad.append(f"rotation {b.get('rotation')} for {turn}")
    if fa and ra:
        a, b = fa[0], ra[0]
        if int(a.get("sample_rate") or 0) != int(b.get("rate") or 0) or int(a.get("channels") or 0) != int(b.get("channels") or 0):
            bad.append(f"sound {b.get('rate')} Hz {b.get('channels')} ch for {a.get('sample_rate')} Hz {a.get('channels')} ch")
    return bad, {"ffprobe": {"duration": fd, "video": fv[:1], "audio": fa[:1]},
                 "reelport": {"duration": rd, "video": rv[:1], "audio": ra[:1]}}


def probes() -> dict:
    files = [MEDIA / n for n in ("coded30.mp4", "coded600.mp4", "turned90.mp4", "turned270.mkv")]
    files += sorted(p for p in CORPUS.iterdir() if p.suffix in (".mp4", ".mkv", ".webm", ".mp3", ".flac", ".m4a", ".opus"))
    res = {}
    for p in files:
        t = time.perf_counter()
        try:
            bad, detail = compare_probe(p)
            ctl, _ = compare_probe(p, height_off=2)
            ctl_fails = bool(ctl) if detail["ffprobe"]["video"] else None
        except reelport.ReelportError as e:
            bad, detail, ctl_fails = [f"reelport: {e}"], {}, None
        res[p.name] = {"matches": not bad, "why": bad, "control_height_off_fails": ctl_fails,
                       "ms_both": round((time.perf_counter() - t) * 1000), **detail}
        print(f"  probe {p.name}: {'matches' if not bad else 'DIFFERS: ' + '; '.join(bad)}"
              f"{'' if ctl_fails is None else ', control ' + ('ok' if ctl_fails else 'FAILED')}", flush=True)
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--skip", default="")
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m10-accuracy.json")
    args = ap.parse_args()
    skip = set(filter(None, args.skip.split(",")))
    wall = time.perf_counter()
    res: dict = {"scorecard": "M10 stage 10a accuracy (reelport frames for the host, strip, probe)",
                 "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "machine": measure.machine(),
                 "reelport_api": reelport.api_version()}
    # the reader's control: FFmpeg's own frame 77 of the coded file, at the stage's size
    from PIL import Image
    got = read_number(Image.frombytes("RGB", BOX, ff_frame(MEDIA / "coded30.mp4", 77, BOX), "raw", "BGRX"))
    res["controls"] = [measure.control("frame_reader_reads_ffmpegs_frame_77", got == 77, f"read {got}"),
                       measure.control("frame_reader_off_by_one_fails", got != 78, f"read {got}, not 78")]
    measure.save(res, args.out)
    if "exact" not in skip:
        short = [630, 135, 819, 363, 531, 241, 47, 708, 1, 899, 450, 29, 31, 59, 61, 89, 300, 301, 302, 599, 600, 601,
                 777, 13, 222, 444, 666, 888, 111, 333]
        long = [17999 - 30, 9001, 61, 12345, 3601, 15000, 7777, 59, 1800, 16201, 4444, 10800]
        res["exact"] = [exact(MEDIA / "coded30.mp4", short, 30.0, 10, 90, 540),
                        exact(MEDIA / "coded600.mp4", long, 30.0, 10, 3000, 3150)]
        measure.save(res, args.out)
    if "colours" not in skip:
        files = [(MEDIA / "coded30.mp4", 30.0, 45), (MEDIA / "turned90.mp4", 30.0, 45), (MEDIA / "turned270.mkv", 30.0, 45)]
        man = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
        for name, info in man["files"].items():
            v = info.get("video")
            if v:
                num, _, den = v["fps"].partition("/")
                files.append((CORPUS / name, float(num) / float(den or 1), 45))
        res["colours"] = [colours(p, fps, n) for p, fps, n in files]
        measure.save(res, args.out)
    if "strip" not in skip:
        res["strip"] = [strip(MEDIA / "coded30.mp4", 30.0, 30.0, 0.1), strip(MEDIA / "coded600.mp4", 600.0, 30.0, 1.0)]
        measure.save(res, args.out)
    if "probe" not in skip:
        res["probe"] = probes()
    res["wall_s"] = round(time.perf_counter() - wall)
    measure.save(res, args.out)
    print(f"done in {res['wall_s']} s -> {args.out}", flush=True)


if __name__ == "__main__":
    main()
