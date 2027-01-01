"""M10 stage 10b5: reelport's probe against ffprobe, field by field, on every kind of file a conversion or the editor
may be given. Before (the last commit's reelport DLL) and after (this build), each in a fresh process.

    python benchmarks/scorecard/m10probe.py [--before-dll PATH] [--keep DIR] [--reps 5]
        [--out benchmarks/scorecard/results/m10-probe-10b5.json]

Files: made here with FFmpeg (lavfi testsrc2 and sine; a few with their headers changed by hand to make a case FFmpeg
won't write), 1 s each, in a temp folder (or --keep). The 26 of 10b4 (work/m10/probe_match.py) and more: 10-bit and
4:4:4 HEVC and H.264 at HD sizes, VP9 4:4:4 and AV1 10-bit, files whose container and codec name different matrices
(MP4 colr, MOV nclc, Matroska Colour against the H.264 or HEVC VUI), a colr box alone, full range, an MPEG-4 Part 2
AVI whose visual object header names BT.709, H.264 in AVI, TS and FLV, Theora without sound, AAC at 96 kHz in MP4 and
MKV, PNG grey in MOV, a phone's turn in MKV.

For each file and side:
raw      reelport.probe's first video track and first sound track against ffprobe's first video and audio stream:
         video track there, stored size, rotation, pix_fmt, color_space, sound rate, duration (within 2 ms), fps
         (within 0.01). Each "same", "DIFF", or "not given" (reelport leaves pix_fmt and color_space empty for a codec
         whose headers it doesn't read) or "not read" (reelport can't read the file at all).
probe    latheport.converters.media: the facts probe() gives (duration, width, height, fps, audio, rate, matrix,
         rgb, colours) from ffprobe, against the same from reelport (reelport_streams; probe(quick=True) takes them
         when it gives them). "fallback" counts files where reelport_streams declines (probe asks ffprobe then).
editor   latheport.editor.playback._reelport_facts (what the editor's probe takes from reelport: duration, width,
         height as shown, fps, audio, rate) against media.probe's; "fallback" when it returns no width or no length.
time     reelport.probe and media.probe (ffprobe) per file, `--reps` calls each after one warm-up, taking turns;
         medians.
Fields where ffprobe itself is ambiguous are listed in AMBIGUOUS with the reason, and counted apart."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
BEFORE_DLL = ROOT / "work" / "m10" / "dll-e41bf84" / "reelport.dll"
Q = ["-hide_banner", "-loglevel", "error", "-y", "-nostdin"]
X = ["-c:v", "libx264", "-preset", "veryfast"]
X5 = ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error"]
W = ["-movflags", "+write_colr"]
RGB = re.compile(r"rgb|bgr|gbr|pal8|bayer")
# name: (size, codec and output options, extension, sound rate or 0, how it's made afterwards or "")
CASES = {
    # 10b4's 26 (probe_match.py)
    "h264-hd": ("1280x720", [*X, "-pix_fmt", "yuv420p"], "mp4", 44100, ""),
    "h264-sd": ("640x360", [*X, "-pix_fmt", "yuv420p"], "mp4", 96000, ""),
    "h264-1024x577": ("1024x577", [*X, "-pix_fmt", "yuv420p"], "mkv", 0, ""),
    "h264-1280x544": ("1280x544", [*X, "-pix_fmt", "yuv420p"], "mp4", 0, ""),
    "h264-sd-bt709": ("640x360", [*X, "-pix_fmt", "yuv420p", "-colorspace", "bt709"], "mp4", 0, ""),
    "h264-hd-bt601": ("1280x720", [*X, "-pix_fmt", "yuv420p", "-colorspace", "smpte170m"], "mp4", 0, ""),
    "h264-444": ("640x360", [*X, "-pix_fmt", "yuv444p"], "mp4", 0, ""),
    "h264-10bit": ("640x360", [*X, "-pix_fmt", "yuv420p10le"], "mkv", 0, ""),
    "h264-rot90": ("1024x576", [*X, "-pix_fmt", "yuv420p"], "mp4", 0, "rot90"),
    "hevc": ("1280x720", X5, "mp4", 0, ""),
    "vp9": ("640x360", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8"], "webm", 0, ""),
    "av1": ("640x360", ["-c:v", "libsvtav1", "-preset", "12", "-svtav1-params", "log-level=0"], "mkv", 0, ""),
    "mpeg2": ("720x576", ["-c:v", "mpeg2video", "-q:v", "3"], "mpg", 0, ""),
    "mpeg4-avi": ("640x360", ["-c:v", "mpeg4", "-q:v", "3"], "avi", 44100, ""),
    "wmv2": ("640x360", ["-c:v", "wmv2", "-b:v", "2M"], "wmv", 44100, ""),
    "theora": ("640x360", ["-c:v", "libtheora", "-q:v", "7"], "ogv", 48000, ""),
    "mjpeg": ("640x360", ["-c:v", "mjpeg", "-q:v", "3"], "avi", 0, ""),
    "prores": ("640x360", ["-c:v", "prores_ks", "-profile:v", "3"], "mov", 0, ""),
    "rgb-png-mov": ("640x360", ["-c:v", "png", "-pix_fmt", "rgb24"], "mov", 0, ""),
    "rgb-qtrle": ("640x360", ["-c:v", "qtrle"], "mov", 0, ""),
    "rgb-raw-avi": ("320x240", ["-c:v", "rawvideo", "-pix_fmt", "bgr24"], "avi", 0, ""),
    "rgb-ffv1": ("640x360", ["-c:v", "ffv1", "-pix_fmt", "bgr0"], "mkv", 0, ""),
    "rgb-x264rgb": ("640x360", ["-c:v", "libx264rgb", "-preset", "veryfast"], "mkv", 0, ""),
    "rgb-utvideo": ("640x360", ["-c:v", "utvideo", "-pix_fmt", "gbrp"], "avi", 0, ""),
    "rgb-huffyuv": ("320x240", ["-c:v", "huffyuv", "-pix_fmt", "rgb24"], "avi", 0, ""),
    "yuv-ffv1": ("640x360", ["-c:v", "ffv1", "-pix_fmt", "yuv420p"], "mkv", 0, ""),
    # 10b5's
    "hevc10-hd": ("1280x720", [*X5, "-pix_fmt", "yuv420p10le"], "mp4", 48000, ""),
    "hevc444-hd": ("1280x720", [*X5, "-pix_fmt", "yuv444p"], "mkv", 0, ""),
    "h264-444-hd": ("1280x720", [*X, "-pix_fmt", "yuv444p"], "mkv", 0, ""),
    "h264-422-10": ("640x360", [*X, "-pix_fmt", "yuv422p10le"], "mp4", 0, ""),
    "vp9-444": ("640x360", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-pix_fmt", "yuv444p"],
                "webm", 48000, ""),
    "vp9-hd-bt709": ("1280x720", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-colorspace",
                                  "bt709"], "webm", 0, ""),
    "vp9-mp4-bt601": ("640x360", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-colorspace",
                                  "smpte170m"], "mp4", 0, ""),
    "av1-10": ("640x360", ["-c:v", "libsvtav1", "-preset", "12", "-svtav1-params", "log-level=0", "-pix_fmt",
                           "yuv420p10le"], "mkv", 0, ""),
    "av1-hd-colr709": ("1280x720", ["-c:v", "libsvtav1", "-preset", "12", "-svtav1-params", "log-level=0",
                                    "-colorspace", "bt709", *W], "mp4", 0, ""),
    # the container and the codec disagree (the codec says BT.709, the container BT.601): the container wins
    "disagree-mp4-colr": ("1280x720", [*X, "-pix_fmt", "yuv420p", "-colorspace", "smpte170m", "-x264-params",
                                       "colormatrix=bt709", *W], "mp4", 0, ""),
    "disagree-mov-nclc": ("1280x720", [*X, "-pix_fmt", "yuv420p", "-colorspace", "smpte170m", "-x264-params",
                                       "colormatrix=bt709", *W], "mov", 0, ""),
    "disagree-mkv": ("640x360", [*X, "-pix_fmt", "yuv420p", "-colorspace", "smpte170m", "-x264-params",
                                 "colormatrix=bt709"], "mkv", 0, ""),
    "disagree-hevc-mkv": ("1280x720", [*X5[:2], "-preset", "ultrafast", "-x265-params",
                                       "log-level=error:colormatrix=bt709", "-colorspace", "smpte170m"], "mkv", 0, ""),
    # ... and where the container says unspecified (2) or reserved (3) the codec's name stands (Matroska) or
    # "reserved" shows (MP4): headers changed by hand
    "colr2-vui709-mp4": ("1280x720", [*X, "-pix_fmt", "yuv420p", "-colorspace", "smpte170m", "-x264-params",
                                      "colormatrix=bt709", *W], "mp4", 0, "colr2"),
    "mkv3-vui709": ("640x360", [*X, "-pix_fmt", "yuv420p", "-colorspace", "smpte170m", "-x264-params",
                                "colormatrix=bt709"], "mkv", 0, "mkv3"),
    "colr-only-mp4": ("640x360", [*X, "-pix_fmt", "yuv420p"], "mp4", 0, "colronly"),
    "h264-fullrange": ("640x360", [*X, "-pix_fmt", "yuv420p", "-color_range", "pc"], "mp4", 0, ""),
    "mpeg4-avi-bt709": ("640x360", ["-c:v", "mpeg4", "-q:v", "3"], "avi", 0, "vo709"),
    "h264-avi": ("640x360", [*X, "-pix_fmt", "yuv420p", "-colorspace", "bt709"], "avi", 44100, ""),
    "h264-ts": ("1280x720", [*X, "-pix_fmt", "yuv420p", "-colorspace", "smpte170m"], "ts", 48000, ""),
    "h264-flv": ("640x360", [*X, "-pix_fmt", "yuv420p"], "flv", 44100, ""),
    "theora-only": ("640x360", ["-c:v", "libtheora", "-q:v", "7"], "ogv", 0, ""),
    "theora-422-small": ("128x96", ["-c:v", "libtheora", "-pix_fmt", "yuv422p"], "ogv", 0, ""),  # its pages look like TS
    "aac96-mkv": ("640x360", [*X, "-pix_fmt", "yuv420p"], "mkv", 96000, ""),
    "aac22-mov": ("640x360", [*X, "-pix_fmt", "yuv420p"], "mov", 22050, ""),
    "png-gray-mov": ("640x360", ["-c:v", "png", "-pix_fmt", "gray"], "mov", 0, ""),
    "qtrle-argb": ("640x360", ["-c:v", "qtrle", "-pix_fmt", "argb"], "mov", 0, ""),
    "phone-mkv-270": ("1024x576", [*X, "-pix_fmt", "yuv420p"], "mkv", 0, "rot270"),
}
SOUND = {"wmv": ["-c:a", "wmav2"], "webm": ["-c:a", "libopus"], "ogv": ["-c:a", "libvorbis"], "avi": ["-c:a", "libmp3lame"], "flv": ["-c:a", "aac"]}
# fields where ffprobe's own answer isn't a fact to match, and why
AMBIGUOUS = {
    (name, field): why for name in ("theora-only", "theora-422-small") for field, why in (
        ("fps", ("ffprobe gives avg_frame_rate 0/0 for Theora without sound (media.probe then says 25.0) and "
                 "r_frame_rate 30/1; the identification header says 30 (FRN/FRD), which reelport reports")),
        ("probe.fps", "as fps: media.probe's 25.0 is its fallback for ffprobe's 0/0"),
        ("editor.fps", "as fps"))
}


def run(ff: str, args: list[str]) -> None:
    subprocess.run([ff, *Q, *args], check=True, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)


def vo_header_709() -> bytes:
    """An MPEG-4 Part 2 visual object header (14496-2 6.2.2) naming BT.709: identifier, verid 1, priority 1, video,
    video_signal_type with format 5, studio range, colour description 1, 1, 1, then the stuffing to the octet."""
    bits = "1" + "0001" + "001" + "0001" + "1" + "101" + "0" + "1" + f"{1:08b}{1:08b}{1:08b}" + "0"
    bits += "1" * (-len(bits) % 8)
    return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))


def make(ff: str, d: Path, name: str) -> Path:
    size, codec, ext, rate, after = CASES[name]
    out = d / f"{name}.{ext}"
    sound = ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={rate}:duration=1"] if rate else []
    sound_codec = SOUND.get(ext, ["-c:a", "aac"]) if rate else []
    run(ff, ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration=1", *sound, *codec, *sound_codec,
             "-shortest", str(out)])
    if after in ("rot90", "rot270"):
        turned = d / f"{name}-t.{ext}"
        run(ff, ["-display_rotation", after[3:], "-i", str(out), "-c", "copy", str(turned)])
        out.unlink()
        turned.rename(out)
    elif after == "colr2":  # nclx matrix 6 -> 2 ("colr" 4, "nclx" 4, primaries 2, transfer 2)
        b = bytearray(out.read_bytes())
        i = b.find(b"colrnclx")
        b[i + 12:i + 14] = (2).to_bytes(2, "big")
        out.write_bytes(bytes(b))
    elif after == "mkv3":  # Matroska MatrixCoefficients (0x55B1, one octet) 6 -> 3
        b = bytearray(out.read_bytes())
        i = b.find(b"\x55\xb1\x81\x06")
        b[i + 3] = 3
        out.write_bytes(bytes(b))
    elif after == "colronly":  # the codec names nothing, the colr box BT.709
        tmp = d / f"{name}-c.{ext}"
        run(ff, ["-i", str(out), "-c", "copy", "-colorspace", "bt709", *W, str(tmp)])
        out.unlink()
        tmp.rename(out)
    elif after == "vo709":  # the stream's visual object header rewritten, copied back into AVI
        raw = d / f"{name}.m4v"
        run(ff, ["-i", str(out), "-c", "copy", "-f", "m4v", str(raw)])
        b = raw.read_bytes()
        vo = b.find(b"\x00\x00\x01\xb5")
        end = b.find(b"\x00\x00\x01", vo + 4)
        raw.write_bytes(b[:vo + 4] + vo_header_709() + b[end:])
        out.unlink()
        run(ff, ["-r", "30", "-i", str(raw), "-c", "copy", str(out)])
        raw.unlink()
    return out


def ffprobe_raw(fp: str, path: Path) -> dict:
    got = json.loads(subprocess.run([fp, "-v", "error", "-show_entries",
                                     ("format=duration:stream=codec_type,width,height,pix_fmt,color_space,sample_rate,"
                                      "avg_frame_rate,disposition:stream_side_data=rotation"), "-of", "json", str(path)],
                                    capture_output=True, text=True, check=True).stdout)
    streams = [s for s in got.get("streams", []) if not (s.get("disposition") or {}).get("attached_pic")]
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    out = {"duration": float((got.get("format") or {}).get("duration") or 0), "video": v is not None,
           "rate": int(a["sample_rate"]) if a and a.get("sample_rate") else None}
    if v:
        rot = next((sd.get("rotation") for sd in v.get("side_data_list") or [] if "rotation" in sd), 0)
        num, _, den = str(v.get("avg_frame_rate", "0/1")).partition("/")
        try:
            fps = float(num) / float(den or 1)
        except (ValueError, ZeroDivisionError):
            fps = 0.0
        out.update(stored=[v.get("width"), v.get("height")], rotation=round(float(rot or 0)) % 360,
                   pix_fmt=v.get("pix_fmt"), color_space=v.get("color_space") or "unknown", fps=fps)
    return out


# ---------------------------------------------------------------- the child: one DLL

def child(files: list[str], reps: int) -> None:
    sys.path.insert(0, str(ROOT))
    import reelport

    from latheport.converters import media
    from latheport.editor import playback
    out = {"dll": str(reelport.dll_path()), "files": {}}
    for f in files:
        p = Path(f)
        row: dict = {}
        try:
            m = reelport.probe(p)
        except (OSError, RuntimeError) as exc:
            row["read"], row["why"] = False, str(exc)[:120]
            out["files"][p.stem] = row
            continue
        v = next((t for t in m["tracks"] if t["kind"] == "video"), None)
        a = next((t for t in m["tracks"] if t["kind"] == "sound"), None)
        row.update(read=True, duration=float(m.get("duration") or 0), video=v is not None,
                   rate=a["rate"] if a else None)
        if v:
            row.update(stored=[v["width"], v["height"]], rotation=int(v.get("rotation") or 0) % 360,
                       pix_fmt=v.get("pix_fmt"), color_space=v.get("color_space"), fps=float(v.get("fps") or 0),
                       playable=v["playable"], codec=v["codec"])
        got = media.reelport_streams(p)
        row["probe"] = media._facts(*got) if got is not None else None
        ed = playback._reelport_facts(p)
        row["editor"] = ed if ed is not None and ed.get("width") and ed["duration"] > 0 else None
        out["files"][p.stem] = row
    print(json.dumps(out))


# ---------------------------------------------------------------- the parent

def side(dll: Path | None, files: list[Path], reps: int) -> dict:
    env = dict(os.environ)
    if dll:
        env["REELPORT_DLL"] = str(dll)
    else:
        env.pop("REELPORT_DLL", None)
    got = subprocess.run([sys.executable, __file__, "--child", *map(str, files), "--reps", str(reps)],
                         capture_output=True, text=True, env=env, check=True)
    return json.loads(got.stdout.strip().splitlines()[-1])


def compare(name: str, ff: dict, fp: dict, row: dict) -> dict:
    """field -> "same", "DIFF", "not given", "not read" or "ambiguous"."""
    out = {}
    raw = ("video", "stored", "rotation", "pix_fmt", "color_space", "rate", "duration", "fps")
    if not row.get("read"):
        return {k: "not read" for k in raw} | {"probe": "not read", "editor": "not read"}
    for k in raw:
        if (name, k) in AMBIGUOUS:
            out[k] = "ambiguous"
            continue
        if k != "video" and k != "rate" and k != "duration" and not ff["video"]:
            continue
        a, b = ff.get(k), row.get(k)
        if k in ("pix_fmt", "color_space") and b in ("", None) and row.get("video"):
            out[k] = "not given"
        elif k == "duration":
            out[k] = "same" if abs(a - b) <= 0.002 else "DIFF"
        elif k == "fps":
            out[k] = "same" if b is not None and abs(a - b) <= 0.01 else "DIFF"
        elif k == "rotation":
            out[k] = "same" if b is not None and b % 360 == a % 360 else "DIFF"
        else:
            out[k] = "same" if a == b else "DIFF"
    for kind, facts in (("probe", row.get("probe")), ("editor", row.get("editor"))):
        if facts is None:
            out[kind] = "fallback"
            continue
        keys = ("duration", "width", "height", "fps", "audio", "rate") + (
            ("matrix", "rgb", "colours") if kind == "probe" else ())
        diffs = []
        for k in keys:
            if (name, f"{kind}.{k}") in AMBIGUOUS:
                continue
            a, b = fp.get(k), facts.get(k)
            same = abs(a - b) <= (0.002 if k == "duration" else 0.01) if k in ("duration", "fps") and a is not None \
                and b is not None else a == b
            if not same:
                diffs.append(f"{k}: ffprobe {a!r} reelport {b!r}")
        out[kind] = "same" if not diffs else "DIFF " + "; ".join(diffs)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--child", action="store_true")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--before-dll", type=Path, default=BEFORE_DLL)
    ap.add_argument("--keep", type=Path)
    ap.add_argument("--out", type=Path, default=HERE / "results" / "m10-probe-10b5.json")
    args = ap.parse_args()
    if args.child:
        child(args.files, args.reps)
        return
    sys.path.insert(0, str(ROOT))
    from latheport import engines
    from latheport.converters import media
    ff = engines.find("ffmpeg")
    fp = str(Path(ff).with_name("ffprobe.exe"))
    d = args.keep or Path(tempfile.mkdtemp(prefix="m10probe-"))
    d.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    files = [make(ff, d, n) for n in CASES]
    sides = {"before": side(args.before_dll.resolve(), files, args.reps), "after": side(None, files, args.reps)}
    rows, counts = [], {s: {} for s in sides}
    for p in files:
        raw, facts = ffprobe_raw(fp, p), media.probe(p)
        row = {"file": p.name, "ffprobe": raw, "probe": facts}
        for s, got in sides.items():
            r = got["files"][p.stem]
            c = compare(p.stem, raw, facts, r)
            row[s] = {"reelport": r, "checks": c}
            for k, v in c.items():
                key = v.split(" ")[0] if v.startswith("DIFF") else v
                counts[s].setdefault(k, {}).setdefault(key, 0)
                counts[s][k][key] += 1
        rows.append(row)
    # time: reelport.probe (this build) and media.probe (ffprobe) per file, taking turns, after a warm-up
    import reelport
    times = {}
    for p in files:
        try:
            reelport.probe(p)
        except (OSError, RuntimeError):
            continue
        media.probe(p)
        rp, fq = [], []
        for _ in range(args.reps):
            t = time.perf_counter()
            reelport.probe(p)
            rp.append((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            media.probe(p)
            fq.append((time.perf_counter() - t) * 1000)
        times[p.name] = {"reelport_ms": round(statistics.median(rp), 3), "ffprobe_ms": round(statistics.median(fq), 2)}
    result = {"made": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "seconds": round(time.perf_counter() - t0, 1),
              "dlls": {s: os.path.relpath(g["dll"], ROOT) for s, g in sides.items()}, "files": len(files), "counts": counts,
              "ambiguous": {f"{a}:{b}": why for (a, b), why in AMBIGUOUS.items()}, "rows": rows, "times": times,
              "dir": str(d)}
    sys.path.insert(0, str(HERE))
    import measure
    measure.save(result, args.out)  # paths relative or under "~": the results never name the home folder
    for s in sides:
        print(s, json.dumps(counts[s]))
    for r in rows:
        bad = {s: {k: v for k, v in r[s]["checks"].items() if v.startswith("DIFF")} for s in sides}
        if bad["after"]:
            print("after DIFF", r["file"], bad["after"])
    print(json.dumps({"seconds": result["seconds"], "out": str(args.out)}))


if __name__ == "__main__":
    main()
