"""M15 15f: reelport's side of a camera run, in a process of its own (as VLC runs in its own): opens the camera given
by its index in reelport's list (so no device name is passed on a command line or kept), shows it in reelport's own
window, keeps it open for --seconds, then prints one line of JSON with numbers only: when the open was called and
returned (perf_counter seconds, the clock reelport's frame times are on), the camera's stats without its name or id,
and the frames' times (each frame's own time, when reelport got it, when it was presented).

    python benchmarks/scorecard/m15_reelport.py --index 0 --seconds 10 [--fps 30] [--width 1280 --height 720]
"""

from __future__ import annotations

import argparse
import json
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=int, default=0)
    ap.add_argument("--name-is", default="", help="open the camera with this exact name (the test camera's)")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--width", type=int, default=0)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--fps", type=float, default=0.0)
    ap.add_argument("--subtype", default="")
    ap.add_argument("--log", action="store_true", help="include every frame's times")
    a = ap.parse_args()
    t_start = time.perf_counter()
    import reelport
    t_import = time.perf_counter()
    cams = reelport.cameras()
    pick = [c for c in cams if c["name"] == a.name_is] if a.name_is else cams[a.index:a.index + 1]
    if not pick:
        print(json.dumps({"error": "no such camera", "cameras": len(cams)}), flush=True)
        return 2
    t_open = time.perf_counter()
    try:
        cam = reelport.Camera(pick[0]["id"], width=a.width, height=a.height, fps=a.fps, subtype=a.subtype)
    except reelport.ReelportError as e:
        print(json.dumps({"error": e.message, "code": e.code}), flush=True)
        return 3
    t_opened = time.perf_counter()
    print(json.dumps({"opened": True, "hwnd": cam.stats()["hwnd"], "t_start": t_start, "t_open": t_open}), flush=True)
    log = []
    end = time.perf_counter() + a.seconds
    while time.perf_counter() < end:
        time.sleep(0.25)
        log += cam.log()
    stats = cam.stats()
    log += cam.log()
    cam.close()
    stats.pop("hwnd", None)
    out = {"t_start": t_start, "t_import": t_import, "t_open": t_open, "t_opened": t_opened, "stats": stats,
           "frames_logged": len(log), "capture": reelport.debug_capture()}
    if a.log:
        out["log"] = log
    print(json.dumps(out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
