"""M15 15g: one recording by reelport in a process of its own (so its CPU and memory are the recorder's alone), for
m15_record.py. Opens the camera (reelport's test pattern, or the PC's first camera) in a hidden window and the
microphone (the test tone, the default microphone, or none), records --seconds into --out, and prints JSON lines:
{"opened": ...} once open, {"recording": t} when recording starts (perf_counter), and {"result": ...} at the end with
rp_record_stop's numbers and the camera's. Numbers only: no device name is printed.

    python m15_record_run.py --camera pattern --size 1280x720 --fps 30 --mic tone --seconds 60 --out FILE.mp4"""
from __future__ import annotations

import argparse
import json
import sys
import time

import reelport as rp


def say(**kw) -> None:
    print(json.dumps(kw), flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", default="pattern",
                    help="pattern, first (the PC's first camera) or name:NAME (the test camera, by its exact name)")
    ap.add_argument("--size", default="1280x720")
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--subtype", default="NV12")
    ap.add_argument("--mic", default="tone", help="tone, default or none")
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--bitrate", type=int, default=0)
    ap.add_argument("--software", action="store_true")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    w, h = (int(v) for v in a.size.split("x"))
    try:
        if a.camera == "pattern":
            cam = rp.Camera(rp.PATTERN, width=w, height=h, fps=a.fps, subtype=a.subtype, flags=rp.Camera.HIDDEN)
        else:
            cams = rp.cameras()
            if a.camera.startswith("name:"):  # the test camera, by its exact name (never a real device's)
                cams = [c for c in cams if c["name"] == a.camera[5:]]
            if not cams:
                say(opened=False, error="no camera")
                return 2
            cam = rp.Camera(cams[0]["id"], width=w, height=h, fps=a.fps, subtype=a.subtype if w else "",
                            flags=rp.Camera.HIDDEN)
        mic = None if a.mic == "none" else rp.Mic(rp.TONE if a.mic == "tone" else None)
    except rp.ReelportError as exc:
        say(opened=False, error=exc.message, code=exc.code)
        return 2
    end = time.perf_counter() + 6
    while cam.state() != rp.State.PLAYING and time.perf_counter() < end:
        time.sleep(0.02)
    say(opened=True, state=int(cam.state()))
    time.sleep(1.0)
    r = rp.Recording(cam, a.out, mic, bitrate=a.bitrate, software=a.software)
    say(recording=time.perf_counter())
    time.sleep(a.seconds)
    res = r.stop()
    say(stopped=time.perf_counter())
    s = cam.stats()
    cam.close()
    if mic is not None:
        mic.close()
    say(result=res, camera={k: s[k] for k in ("width", "height", "fps", "subtype", "frames", "shown", "gaps", "error")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
