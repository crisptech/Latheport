"""M7 stage 7b, accuracy: where the player's controls land, against the frame index of the file itself (its frames
carry their number in 16 blocks along the top, made with FFmpeg; FFmpeg's frame n is the frame with number n), run
from source on reelport's hidden, muted windows. Every check has a control that must fail.

    python benchmarks/scorecard/m7baccuracy.py [--media work/m7/stage7b/media] [--out results/m7b-accuracy.json]

  chapters   reelport's chapter list against ffprobe's (MKV and MP4); Page Down/Page Up land on each chapter's frame
  loop       the A-B loop: 10 rounds, how late the jump back is made after the clock reaches B (ms), and the frame it
             lands on; the control is the same loop driven by reelport's ticks alone (250 ms apart)
  step       frame steps on and back from 6 places (a keyframe each second): the frame each lands on
  resume     a 190 s file left on 6 frames, reopened by the player and by quickplay (the built app's first line)
  shot       screenshots of frames against FFmpeg's decode of the same frame (YUV turned to RGB the player's way:
             largest difference per channel; and PSNR against FFmpeg's own RGB); the control is the next frame
  speed      reelport's stretcher (dsp.exe, the code the sound thread runs) on a 1 kHz sine: length and pitch at
             0.25x to 4x; the control is plain resampling. And the player's clock rate at 0.5x, 2x and 4x
  "Off by one" controls: the same comparison against the frame one on must fail everywhere."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np
from PySide6.QtCore import QSettings

from latheport import engines, player, quickplay, resume

FPS = 30
MEDIA = ROOT / "work" / "m7" / "stage7b" / "media"
DSP = ROOT.parent / "reelport" / "target" / "release" / "examples" / "dsp.exe"
FF = engines.find("ffmpeg")
PROBE = str(Path(FF).with_name("ffprobe.exe"))
app = player.start_app()
import reelport

TMP = Path(tempfile.mkdtemp(prefix="lp7b-acc-"))
SETTINGS = QSettings(str(TMP / "settings.ini"), QSettings.IniFormat)  # never the user's


def pump(until, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.002)
    app.processEvents()
    return bool(until())


def frame_of(session, band: int) -> int:
    w, _h, px = session.snapshot()
    col, v = w // 16, 0
    for k in range(16):
        i = ((band // 2) * w + k * col + col // 2) * 4
        if px[i] + px[i + 1] + px[i + 2] > 3 * 128:
            v |= 1 << k
    return v


def settle(session, band: int, timeout: float = 5.0) -> int:
    last, same, end = None, 0, time.monotonic() + timeout
    while time.monotonic() < end:
        pump(lambda: False, 0.05)
        f = frame_of(session, band)
        same = same + 1 if f == last else 0
        last = f
        if same >= 3:
            break
    return last


def open_player(path: Path, key: str = r"Software\Latheport-test\none", paused: bool = False):
    flags = quickplay.HIDDEN | quickplay.START_MUTED | (8192 if paused else 0)
    s = quickplay.start(str(path), extra_flags=flags, key=key)
    session = reelport.Player.adopt(s.handle)
    p = player.Player(session, s.path, settings=SETTINGS, resumed=s.resumed)
    pump(lambda: p.state in (reelport.State.PLAYING, reelport.State.PAUSED))
    return p, session, s


def close(p, session) -> None:
    p.finish()
    session.on_event(None)
    session.close()
    p.bar.close()
    p.panel.close()
    if p.list_panel is not None:
        p.list_panel.close()
    app.processEvents()


def pause_on(p, session, frame: int, band: int) -> int:
    if p.state != reelport.State.PAUSED:
        session.pause()
        pump(lambda: p.state == reelport.State.PAUSED)
    p.seek_to(frame / FPS, exact=True)
    return settle(session, band)


def control(name: str, ok: bool, detail) -> dict:
    status = "pass" if ok else "FAIL"
    print(f"  control {name}: {status} ({detail})", flush=True)
    return {"name": name, "status": status, "detail": detail}


def tally(pairs: list[tuple[int, int]], name: str) -> dict:
    """pairs of (expected frame, frame seen): exact count, and the off-by-one control (expected + 1) that must
    find none."""
    exact = sum(e == g for e, g in pairs)
    off = sum(e + 1 == g for e, g in pairs)
    res = {"checks": len(pairs), "exact": exact, "off_by_one_control_matches": off,
           "misses": [p for p in pairs if p[0] != p[1]][:10]}
    res["control"] = control(f"{name}_off_by_one_fails", off == 0 and exact == len(pairs),
                             f"{exact}/{len(pairs)} exact; the same check one frame on matches {off}")
    print(f"  {name}: {exact}/{len(pairs)} on the right frame", flush=True)
    return res


# ---------------------------------------------------------------- chapters

def chapters() -> dict:
    out = {}
    for kind in ("mkv", "mp4"):
        path = MEDIA / f"coded-ch.{kind}"
        probe = json.loads(subprocess.run([PROBE, "-v", "error", "-show_chapters", "-of", "json", str(path)],
                                          capture_output=True, text=True, check=True).stdout)["chapters"]
        ff = [(round(float(c["start_time"]), 3), round(float(c["end_time"]), 3), c.get("tags", {}).get("title", ""))
              for c in probe]
        p, session, _ = open_player(path)
        try:
            ours = [(round(c.start, 3), round(c.end, 3), c.title) for c in p.chapters]
            pairs = []
            pause_on(p, session, 0, 48)
            for c in p.chapters[1:]:
                p.key(player.VK_NEXT)
                pairs.append((round(c.start * FPS), settle(session, 48)))
            for c in reversed(p.chapters[:-1]):  # Page Up right at a chapter's start: the one before
                p.key(player.VK_PRIOR)
                pairs.append((round(c.start * FPS), settle(session, 48)))
            for i, c in enumerate(p.chapters):  # the menu
                p.go_chapter(i)
                pairs.append((round(c.start * FPS), settle(session, 48)))
        finally:
            close(p, session)
        out[kind] = {"ffprobe": ff, "reelport": ours, "same": ff == ours, "jumps": tally(pairs, f"chapters_{kind}")}
        print(f"  chapters {kind}: ffprobe {len(ff)}, reelport {len(ours)}, same: {ff == ours}", flush=True)
    return out


# ---------------------------------------------------------------- the A-B loop

def loop(rounds: int = 10, ticks_only: bool = False) -> dict:
    a_frame, b_frame = 30, 75
    p, session, _ = open_player(MEDIA / "coded.mp4")
    late, landed = [], []
    try:
        pause_on(p, session, a_frame, 48)
        p.press_loop()
        pause_on(p, session, b_frame, 48)
        p.press_loop()
        settle(session, 48)
        if ticks_only:  # the control: no timer, the jump back only when a tick finds the clock past B
            p.schedule_loop = lambda: None
            real = p.on_event

            def on_event(ev):
                real(ev)
                if ev.kind == reelport.EventKind.TICK:
                    p.check_loop()
            p.bridge.event.disconnect()
            p.bridge.event.connect(on_event)
        real_seek = p.seek_to
        jumped = []

        def seek(seconds, exact=True):
            if p.loop_b is not None and seconds == p.loop_a and p.state == reelport.State.PLAYING:
                jumped.append(session.times()[0])
                real_seek(seconds, exact)
                session.pause()
                p.state = reelport.State.PAUSED
                return
            real_seek(seconds, exact)
        p.seek_to = seek
        for _ in range(rounds):
            jumped.clear()
            session.play()
            if not pump(lambda: bool(jumped), 6):
                late.append(None)
                continue
            late.append(round((jumped[0] - p.loop_b) * 1000, 1))
            landed.append((a_frame, settle(session, 48)))
    finally:
        close(p, session)
    ok = [x for x in late if x is not None]
    frame_ms = 1000 / FPS
    res = {"rounds": rounds, "late_ms": late, "late_median_ms": statistics.median(ok) if ok else None,
           "late_max_ms": max(ok) if ok else None, "frame_ms": round(frame_ms, 1),
           "within_a_frame": sum(-3 <= x < frame_ms for x in ok)}
    name = "loop_ticks_only" if ticks_only else "loop"
    res["landing"] = tally(landed, name)
    print(f"  {name}: jump back {res['late_median_ms']} ms after B (median), {res['late_max_ms']} max; "
          f"{res['within_a_frame']}/{rounds} within a frame", flush=True)
    return res


# ---------------------------------------------------------------- frame steps

def step() -> dict:
    p, session, _ = open_player(MEDIA / "coded.mp4")
    pairs = []
    try:
        for start in (1, 29, 30, 59, 100, 150):
            pause_on(p, session, start, 48)
            f = start
            for _ in range(3):
                p.key(player.VK_PERIOD)
                f += 1
                pairs.append((f, settle(session, 48)))
            for _ in range(5):
                p.key(player.VK_COMMA)
                f = max(0, f - 1)
                pairs.append((f, settle(session, 48)))
    finally:
        close(p, session)
    return tally(pairs, "frame_step")


# ---------------------------------------------------------------- resume

def resume_check() -> dict:
    long = MEDIA / "long.mp4"
    rnd = random.Random(11)
    frames = [rnd.randrange(31, int(190 * FPS * 0.95) - 1) for _ in range(6)]
    pairs_player, pairs_first_line = [], []
    org, name = "Latheport-test", f"stage7b-{os.getpid()}"
    reg = QSettings(org, name)
    key = rf"Software\{org}\{name}\player"
    try:
        for f in frames:
            SETTINGS.remove(resume.KEY)
            p, session, _ = open_player(long)
            try:
                pause_on(p, session, f, 16)
                p.open_file(str(MEDIA / "coded.mp4"))  # leaving it keeps the place
                pump(lambda q=p: q.state in (reelport.State.PLAYING, reelport.State.PAUSED))
                p.open_file(str(long))
                session.pause()
                pairs_player.append((f, settle(session, 16)))
            finally:
                close(p, session)
            reg.setValue(resume.KEY, SETTINGS.value(resume.KEY))
            reg.sync()
            p, session, _s = open_player(long, key=key, paused=True)  # as the built app starts it
            try:
                pairs_first_line.append((f, settle(session, 16)))
            finally:
                close(p, session)
    finally:
        reg.clear()
        reg.sync()
        import winreg
        for k in (key, rf"Software\{org}\{name}", rf"Software\{org}"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, k)
            except OSError:
                pass
    return {"frames": frames, "player": tally(pairs_player, "resume_player"),
            "first_line": tally(pairs_first_line, "resume_quickplay")}


# ---------------------------------------------------------------- screenshots

def yuv_to_rgb(raw: bytes, w: int, h: int, bt709: bool) -> np.ndarray:
    y = np.frombuffer(raw, np.uint8, w * h).reshape(h, w).astype(np.float64)
    u = np.frombuffer(raw, np.uint8, w * h // 4, w * h).reshape(h // 2, w // 2).repeat(2, 0).repeat(2, 1)
    v = np.frombuffer(raw, np.uint8, w * h // 4, w * h * 5 // 4).reshape(h // 2, w // 2).repeat(2, 0).repeat(2, 1)
    kr, kb = (0.2126, 0.0722) if bt709 else (0.299, 0.114)
    yy, cb, cr = (y - 16) / 219, (u - 128.0) / 224, (v - 128.0) / 224
    r = yy + 2 * (1 - kr) * cr
    b = yy + 2 * (1 - kb) * cb
    g = (yy - kr * r - kb * b) / (1 - kr - kb)
    return np.clip(np.round(np.stack([r, g, b], -1) * 255), 0, 255).astype(np.uint8)


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    d = a.astype(np.float64) - b.astype(np.float64)
    mse = float((d * d).mean())
    return 99.0 if mse == 0 else round(10 * np.log10(255 * 255 / mse), 2)


def ff_frame(path: Path, n: int, fmt: str, out: Path, bt709: bool = False) -> Path:
    """FFmpeg's frame n: its YUV as decoded, or FFmpeg's own RGB (BT.709 for HD, as the player reads it)."""
    vf = f"select=eq(n\\,{n})" + (",scale=in_color_matrix=bt709" if bt709 and fmt != "yuv" else "")
    args = [FF, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-vf", vf, "-frames:v", "1"]
    args += ["-f", "rawvideo", "-pix_fmt", "yuv420p"] if fmt == "yuv" else ["-pix_fmt", "rgb24"]
    subprocess.run([*args, str(out)], check=True)
    return out


def shot() -> dict:
    from PIL import Image
    rows = []
    for name, band, frames in (("coded.mp4", 48, (10, 50, 100, 150)), ("coded1080.mp4", 120, (10, 300, 500))):
        path = MEDIA / name
        p, session, _ = open_player(path)
        p.shot_dir = TMP / "shots"
        try:
            for n in frames:
                seen = pause_on(p, session, n, band)
                target = p.screenshot(wait=True)
                ours = np.asarray(Image.open(target).convert("RGB"))
                h, w = ours.shape[:2]
                row = {"file": name, "frame": n, "frame_seen": seen, "png": [w, h]}
                for k, m in (("same", n), ("next", n + 1)):
                    raw = ff_frame(path, m, "yuv", TMP / f"f{m}.yuv").read_bytes()
                    row[f"{k}_max_diff"] = int(np.abs(ours.astype(int) - yuv_to_rgb(raw, w, h, w >= 1280).astype(int)).max())
                    rgb = np.asarray(Image.open(ff_frame(path, m, "png", TMP / f"f{m}.png", w >= 1280)).convert("RGB"))
                    row[f"{k}_psnr_vs_ffmpeg_rgb"] = psnr(ours, rgb)
                rows.append(row)
                print(f"  shot {name} frame {n}: {w}x{h}, max diff {row['same_max_diff']} (next frame "
                      f"{row['next_max_diff']}), PSNR {row['same_psnr_vs_ffmpeg_rgb']} dB (next "
                      f"{row['next_psnr_vs_ffmpeg_rgb']} dB)", flush=True)
        finally:
            close(p, session)
    ok = all(r["same_max_diff"] <= 1 and r["frame_seen"] == r["frame"] for r in rows)
    ctl = all(r["next_max_diff"] > 1 for r in rows)
    return {"rows": rows, "check": control("screenshot_is_ffmpegs_frame", ok, "max diff <= 1 on every frame"),
            "control": control("screenshot_next_frame_differs", ctl, "the next frame differs by more than 1")}


# ---------------------------------------------------------------- speed

def read_wav(path: Path) -> tuple[np.ndarray, int]:
    data = path.read_bytes()
    pos, rate, ch, bits, fmt, samples = 12, 0, 1, 16, 1, None
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = data[pos + 8:pos + 8 + size]
        if cid == b"fmt ":
            fmt, ch, rate = struct.unpack("<HHI", body[:8])
            bits = struct.unpack("<H", body[14:16])[0]
        elif cid == b"data":
            if fmt == 3 or bits == 32:
                samples = np.frombuffer(body, "<f4")
            else:
                samples = np.frombuffer(body, "<i2").astype(np.float64) / 32768
        pos += 8 + size + (size & 1)
    return samples.reshape(-1, ch).mean(axis=1), rate


def peak_hz(x: np.ndarray, rate: int) -> float:
    """The sine's frequency: the FFT peak of the middle, refined between bins (parabola on the log magnitude)."""
    mid = x[len(x) // 4: len(x) * 3 // 4]
    n = 1 << int(np.log2(len(mid)))
    seg = mid[:n] * np.hanning(n)
    mag = np.abs(np.fft.rfft(seg))
    k = int(np.argmax(mag[1:])) + 1
    a, b, c = np.log(mag[k - 1:k + 2] + 1e-12)
    shift = 0.5 * (a - c) / (a - 2 * b + c)
    return (k + shift) * rate / n


def speed() -> dict:
    src = MEDIA / "sine1k.wav"
    x, rate = read_wav(src)
    base_len, base_hz = len(x) / rate, peak_hz(x, rate)
    rows = []
    for s in (0.25, 0.5, 0.75, 1.5, 2.0, 3.0, 4.0):
        out = TMP / f"speed{s}.wav"
        info = json.loads(subprocess.run([str(DSP), str(src), str(out), "--speed", str(s), "--channels", "1"],
                                         capture_output=True, text=True, check=True).stdout.strip().splitlines()[-1])
        y, r = read_wav(out)
        length = len(y) / r
        hz = peak_hz(y, r)
        rows.append({"speed": s, "length_s": round(length, 4), "expected_s": round(base_len / s, 4),
                     "length_error_pct": round((length / (base_len / s) - 1) * 100, 3), "peak_hz": round(hz, 2),
                     "pitch_error_pct": round((hz / base_hz - 1) * 100, 3), "dsp": info})
        print(f"  speed {s}x: length {length:.3f} s (want {base_len / s:.3f}, {rows[-1]['length_error_pct']}%), "
              f"peak {hz:.1f} Hz ({rows[-1]['pitch_error_pct']}%)", flush=True)
    out = TMP / "resample2.wav"
    subprocess.run([str(DSP), str(src), str(out), "--resample-control", "2", "--channels", "1"], capture_output=True,
                   check=True)
    y, r = read_wav(out)
    ctl = {"length_s": round(len(y) / r, 4), "peak_hz": round(peak_hz(y, r), 2)}
    ctl["pitch_error_pct"] = round((ctl["peak_hz"] / base_hz - 1) * 100, 2)
    ok = all(abs(r["length_error_pct"]) <= 1 and abs(r["pitch_error_pct"]) <= 1 for r in rows)
    res = {"source": {"length_s": round(base_len, 4), "peak_hz": round(base_hz, 2)}, "rows": rows,
           "check": control("speed_length_and_pitch_within_1pct", ok, "every speed: length and FFT peak within 1%"),
           "resample_control": ctl,
           "control": control("plain_resample_moves_the_pitch", abs(ctl["pitch_error_pct"]) > 1,
                              f"2x by plain resampling: peak {ctl['peak_hz']} Hz ({ctl['pitch_error_pct']}%)")}
    # the player's clock at the speed (a video with its sound: the clock is the sound device's)
    live = []
    p, session, _ = open_player(MEDIA / "bars.mp4")
    try:
        for s in (0.5, 2.0, 4.0):
            session.pause()
            p.seek_to(0.5)
            pump(lambda: False, 0.4)
            p.set_speed(s)
            session.play()
            pump(lambda: False, 0.6)
            a, t0 = session.times()[0], time.perf_counter()
            pump(lambda: False, min(4.0, 16.0 / s))
            b, t1 = session.times()[0], time.perf_counter()
            rate_ = (b - a) / (t1 - t0)
            live.append({"speed": s, "clock_rate": round(rate_, 4), "error_pct": round((rate_ / s - 1) * 100, 2),
                         "wall_s": round(t1 - t0, 2)})
            print(f"  player clock at {s}x: {rate_:.4f} ({live[-1]['error_pct']}%)", flush=True)
    finally:
        close(p, session)
    res["player_clock"] = live
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", default="chapters,loop,step,resume,shot,speed")
    ap.add_argument("--out", type=Path, default=ROOT / "benchmarks" / "scorecard" / "results" / "m7b-accuracy.json")
    args = ap.parse_args()
    t = time.perf_counter()
    partial = args.only != ap.get_default("only") and args.out.exists()
    res = json.loads(args.out.read_text("utf-8")) if partial else {}  # a part run updates the rest's results
    res.update({"scorecard": "M7 stage 7b player accuracy", "date": datetime.datetime.now().astimezone().isoformat(
        timespec="seconds"), "fps": FPS})
    only = args.only.split(",")
    if "chapters" in only:
        res["chapters"] = chapters()
    if "loop" in only:
        res["loop"] = loop()
        res["loop_ticks_only_control"] = c = loop(ticks_only=True)
        res["loop_control"] = control("ticks_alone_miss_the_frame", c["within_a_frame"] < c["rounds"],
                                      f"ticks alone: {c['within_a_frame']}/{c['rounds']} within a frame, up to "
                                      f"{c['late_max_ms']} ms late")
    if "step" in only:
        res["step"] = step()
    if "resume" in only:
        res["resume"] = resume_check()
    if "shot" in only:
        res["shot"] = shot()
    if "speed" in only:
        res["speed"] = speed()
    res["wall_s"] = round(time.perf_counter() - t)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(f"done in {res['wall_s']} s -> {args.out}", flush=True)
    os._exit(0)


if __name__ == "__main__":
    main()
