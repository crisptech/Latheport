"""Loudness test signals from public documents, written as WAV files.

Cases come from EBU Tech 3341 (2023) table 1 and EBU Tech 3342 (2023) table 1. Each case says what a correct
meter reads and how far off it may be. Cases that need a recording the documents only describe (the authentic
programmes) or a filter the documents do not give (true peak cases 20 to 23) are in LEFT_OUT with the reason.

    python signals.py FOLDER      writes every case into FOLDER (a temp folder, never inside the repo)

Files are 32-bit float WAV at 48 kHz (the rate the EBU files use). Float because the true peak cases go over
full scale and the quiet cases must not be dithered. More than two channels use WAVE_FORMAT_EXTENSIBLE with the
speaker mask, so a reader knows which is the centre and which are the surrounds.
"""
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

RATE = 48000
# 5.0 as Tech 3341 case 6 names it: L, R, C, Ls, Rs (Ls and Rs on the sides)
MASK_5_0 = 0x1 | 0x2 | 0x4 | 0x200 | 0x400
READINGS = ("integrated", "momentary_max", "short_term_max", "lra", "true_peak")


@dataclass
class Case:
    id: str            # "T3341-1", "T3341-10/07"
    doc: str           # document and case number, for the report
    text: str          # the signal in one line
    expect: dict       # reading -> (value, minus, plus): the reading may be value - minus .. value + plus
    channels: int = 2
    make: object = None  # () -> float32 array (samples, channels)
    seconds: float = 0.0
    notes: str = field(default="")

    @property
    def file(self) -> str:
        return self.id.replace("/", "_") + ".wav"


def tone(db, seconds, freq=1000.0, channels=2, rate=RATE):
    """A sine, per-channel peak level db (dBFS), in phase on every channel."""
    n = round(seconds * rate)
    wave = (10 ** (db / 20)) * np.sin(2 * np.pi * freq * np.arange(n) / rate)
    return np.tile(wave[:, None], (1, channels))


def silence(seconds, channels=2, rate=RATE):
    return np.zeros((round(seconds * rate), channels))


def join(*parts):
    return np.concatenate(parts).astype(np.float32)


def fs_tone(fraction, amplitude, phase_deg, seconds=1.0, rate=RATE):
    """Tech 3341 cases 15 to 19: a sine at rate / fraction, amplitude in full scale units, 10 ms fades."""
    n = round(seconds * rate)
    t = np.arange(n)
    wave = amplitude * np.sin(2 * np.pi * t / fraction + np.radians(phase_deg))
    fade = round(0.010 * rate)
    ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(fade) / fade)
    wave[:fade] *= ramp
    wave[-fade:] *= ramp[::-1]
    return np.tile(wave[:, None], (1, 2)).astype(np.float32)


def _levels(segments):
    return join(*[tone(db, s) if db is not None else silence(s) for db, s in segments])


def _cases() -> list[Case]:
    out: list[Case] = []
    lufs = lambda v: (v, 0.1, 0.1)
    add = out.append

    # Tech 3341 table 1, loudness cases
    add(Case("T3341-1", "EBU Tech 3341 case 1", "stereo 1 kHz sine, -23.0 dBFS, 20 s",
             {"integrated": lufs(-23.0), "momentary_max": lufs(-23.0), "short_term_max": lufs(-23.0)},
             make=lambda: join(tone(-23.0, 20)), seconds=20))
    add(Case("T3341-2", "EBU Tech 3341 case 2", "as case 1 at -33.0 dBFS",
             {"integrated": lufs(-33.0), "momentary_max": lufs(-33.0), "short_term_max": lufs(-33.0)},
             make=lambda: join(tone(-33.0, 20)), seconds=20))
    add(Case("T3341-3", "EBU Tech 3341 case 3", "10 s at -36, 60 s at -23, 10 s at -36 dBFS",
             {"integrated": lufs(-23.0)}, make=lambda: _levels([(-36.0, 10), (-23.0, 60), (-36.0, 10)]),
             seconds=80))
    add(Case("T3341-4", "EBU Tech 3341 case 4", "10 s at -72, 10 s at -36, 60 s at -23, 10 s at -36, 10 s at -72 dBFS",
             {"integrated": lufs(-23.0)},
             make=lambda: _levels([(-72.0, 10), (-36.0, 10), (-23.0, 60), (-36.0, 10), (-72.0, 10)]), seconds=100))
    add(Case("T3341-5", "EBU Tech 3341 case 5", "20 s at -26, 20.1 s at -20, 20 s at -26 dBFS",
             {"integrated": lufs(-23.0)}, make=lambda: _levels([(-26.0, 20), (-20.0, 20.1), (-26.0, 20)]),
             seconds=60.1))

    def five_zero():
        n = 20 * RATE
        t = np.arange(n) / RATE
        levels = [-28.0, -28.0, -24.0, -30.0, -30.0]  # L, R, C, Ls, Rs
        return np.stack([(10 ** (db / 20)) * np.sin(2 * np.pi * 1000.0 * t) for db in levels], axis=1)\
            .astype(np.float32)
    add(Case("T3341-6", "EBU Tech 3341 case 6", "5.0 1 kHz sine, 20 s: L,R -28, C -24, Ls,Rs -30 dBFS",
             {"integrated": lufs(-23.0)}, channels=5, make=five_zero, seconds=20))

    add(Case("T3341-9", "EBU Tech 3341 case 9", "(1.34 s at -20, 1.66 s at -30 dBFS) x 5; S = -23.0 after 3 s",
             {"short_term_max": lufs(-23.0)},
             make=lambda: _levels([(-20.0, 1.34), (-30.0, 1.66)] * 5), seconds=15))
    add(Case("T3341-12", "EBU Tech 3341 case 12", "(0.18 s at -20, 0.22 s at -30 dBFS) x 25; M = -23.0 after 1 s",
             {"momentary_max": lufs(-23.0)}, make=lambda: _levels([(-20.0, 0.18), (-30.0, 0.22)] * 25),
             seconds=10))

    for i in range(20):  # case 10, file-based: each segment alone
        gap = i * 0.15
        add(Case(f"T3341-10/{i:02d}", f"EBU Tech 3341 case 10, i={i}",
                 f"{gap:.2f} s silence, 3 s at -23.0 dBFS, 1 s silence; max S = -23.0",
                 {"short_term_max": lufs(-23.0)},
                 make=lambda gap=gap: _levels([(None, gap), (-23.0, 3), (None, 1)]), seconds=gap + 4))
    for i in range(20):  # case 13, file-based
        gap = i * 0.020
        add(Case(f"T3341-13/{i:02d}", f"EBU Tech 3341 case 13, i={i}",
                 f"{gap * 1000:.0f} ms silence, 400 ms at -23.0 dBFS, 1 s silence; max M = -23.0",
                 {"momentary_max": lufs(-23.0)},
                 make=lambda gap=gap: _levels([(None, gap), (-23.0, 0.4), (None, 1)]), seconds=gap + 1.4))

    # Tech 3341 true peak cases 15 to 19: +0.2 / -0.4 dBTP
    tp = lambda v: (v, 0.4, 0.2)
    for n, frac, amp, ph, want in ((15, 4, 0.50, 0.0, -6.0), (16, 4, 0.50, 45.0, -6.0), (17, 6, 0.50, 60.0, -6.0),
                                   (18, 8, 0.50, 67.5, -6.0), (19, 4, 1.41, 45.0, 3.0)):
        add(Case(f"T3341-{n}", f"EBU Tech 3341 case {n}",
                 f"stereo sine fs/{frac}, amplitude {amp} FFS, phase {ph} deg, 10 ms fades; max true peak {want:+.1f}",
                 {"true_peak": tp(want)}, make=lambda frac=frac, amp=amp, ph=ph: fs_tone(frac, amp, ph),
                 seconds=1.0))

    # Tech 3342 table 1, loudness range cases: +-1 LU
    lra = lambda v: (v, 1.0, 1.0)
    add(Case("T3342-1", "EBU Tech 3342 case 1", "20 s at -20 dBFS then 20 s at -30 dBFS", {"lra": lra(10.0)},
             make=lambda: _levels([(-20.0, 20), (-30.0, 20)]), seconds=40))
    add(Case("T3342-2", "EBU Tech 3342 case 2", "20 s at -20 dBFS then 20 s at -15 dBFS", {"lra": lra(5.0)},
             make=lambda: _levels([(-20.0, 20), (-15.0, 20)]), seconds=40))
    add(Case("T3342-3", "EBU Tech 3342 case 3", "20 s at -40 dBFS then 20 s at -20 dBFS", {"lra": lra(20.0)},
             make=lambda: _levels([(-40.0, 20), (-20.0, 20)]), seconds=40))
    add(Case("T3342-4", "EBU Tech 3342 case 4", "20 s each at -50, -35, -20, -35, -50 dBFS", {"lra": lra(15.0)},
             make=lambda: _levels([(-50.0, 20), (-35.0, 20), (-20.0, 20), (-35.0, 20), (-50.0, 20)]), seconds=100))
    return out


CASES: list[Case] = _cases()

LEFT_OUT = {
    "T3341-7": "authentic programme 1: a recording the EBU publishes, not defined by the document",
    "T3341-8": "authentic programme 2: a recording the EBU publishes, not defined by the document",
    "T3341-11": "for live meters: one long file giving 20 successive readings; file-based meters have cases 10 "
                "and 13 for the same thing, and the harness takes one reading per file",
    "T3341-14": "for live meters, as case 11",
    "T3341-20": "true peak: built at 4 x fs, then low-pass filtered and downsampled; the document gives no "
                "filter, so the expected 0.0 dBTP cannot be confirmed from the document alone",
    "T3341-21": "as case 20, 1 sample offset",
    "T3341-22": "as case 20, 2 sample offset",
    "T3341-23": "as case 20, 3 sample offset",
    "T3342-5": "authentic programme 1: a recording the EBU publishes, not defined by the document",
    "T3342-6": "authentic programme 2: a recording the EBU publishes, not defined by the document",
}


def write_wav(path: Path, samples: np.ndarray, rate: int = RATE, mask: int = 0) -> None:
    """32-bit float WAV, LF-safe binary; WAVE_FORMAT_EXTENSIBLE above two channels."""
    samples = np.ascontiguousarray(samples, dtype="<f4")
    channels = samples.shape[1]
    data = samples.tobytes()
    if channels > 2:
        fmt = struct.pack("<HHIIHHHHIH14s", 0xFFFE, channels, rate, rate * channels * 4, channels * 4, 32, 22, 32,
                          mask, 3, b"\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71")
    else:
        fmt = struct.pack("<HHIIHH", 3, channels, rate, rate * channels * 4, channels * 4, 32)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    Path(path).write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def write_all(folder, cases=None) -> dict[str, Path]:
    """Write every case into folder. Returns case id -> file."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for case in cases or CASES:
        path = folder / case.file
        write_wav(path, case.make(), mask=MASK_5_0 if case.channels == 5 else 0)
        paths[case.id] = path
    return paths


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python signals.py FOLDER")
    made = write_all(sys.argv[1])
    print(f"{len(made)} signals written to {sys.argv[1]}")
