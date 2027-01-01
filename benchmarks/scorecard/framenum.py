"""Frame-numbered test video (M10 stage 10b3): every frame shows its own number as 10 black or white blocks (bit 9 first) in
its top row and a plain grey below, so a frame's number survives a GIF's palette and YUV. Made with FFmpeg only.

    make(path, fps="30", frames=150, size=(320, 240), codec=[...])   number(rgb) -> int"""
from __future__ import annotations

import subprocess
from pathlib import Path

BITS = 10


def make(path: Path, ff: str, fps: str = "30", frames: int = 150, size: tuple[int, int] = (320, 240),
         codec: list[str] = ("-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p")) -> Path:
    import numpy as np
    w, h = size
    bw = w // BITS
    data = bytearray()
    for n in range(frames):
        f = np.full((h, w, 3), 96, np.uint8)
        for b in range(BITS):
            if (n >> (BITS - 1 - b)) & 1:
                f[: h // 3, b * bw:(b + 1) * bw] = 255
            else:
                f[: h // 3, b * bw:(b + 1) * bw] = 0
        data += f.tobytes()
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                    "-framerate", fps, "-i", "-", *codec, str(path)], input=bytes(data), check=True,
                   creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    return path


def number(rgb) -> int:
    """The frame number shown in an RGB picture (any size: the blocks are found by share of the width)."""
    h, w = rgb.shape[:2]
    bw = w / BITS
    n = 0
    for b in range(BITS):
        x0, x1 = int(b * bw + bw * 0.25), int((b + 1) * bw - bw * 0.25)
        v = rgb[int(h * 0.05):int(h * 0.28), x0:x1].mean()
        n = n * 2 + (1 if v > 128 else 0)
    return n
