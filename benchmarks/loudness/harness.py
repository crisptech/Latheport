"""Tells whether a loudness meter is right, using the cases in signals.py.

A meter is a function: meter(path) -> dict with any of integrated, momentary_max, short_term_max, lra, true_peak.
run(meter, folder) measures every case and returns rows; a reading the meter does not give is "not measured",
counted apart from "passed".

    python harness.py FOLDER [ffmpeg|latheport]     writes the signals into FOLDER, runs the meter, prints a table

Meters here: latheport_meter (Latheport's own, integrated only), ffmpeg_meter (ebur128=peak=true, all five),
and numpy_meter, a small BS.1770 meter (no true peak) built from the published definitions, with switches to
break it (no K-weighting, no gating, a fixed offset) so the harness can be shown to catch each fault.
"""
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.signal import lfilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import signals

PASSED, FAILED, NOT_MEASURED = "passed", "failed", "not measured"


@dataclass
class Row:
    case: str
    doc: str
    reading: str
    expected: float
    measured: float | None
    status: str


def run(meter, folder, cases=None) -> list[Row]:
    """Write the signals into folder (once), measure each, one Row per reading the document gives."""
    cases = cases or signals.CASES
    paths = signals.write_all(folder, cases)
    rows = []
    for case in cases:
        got = meter(paths[case.id]) or {}
        for reading, (value, minus, plus) in case.expect.items():
            measured = got.get(reading)
            if measured is None:
                status = NOT_MEASURED
            else:
                status = PASSED if value - minus - 1e-9 <= measured <= value + plus + 1e-9 else FAILED
            rows.append(Row(case.id, case.doc, reading, value, measured, status))
    return rows


def counts(rows) -> dict:
    return {s: sum(r.status == s for r in rows) for s in (PASSED, FAILED, NOT_MEASURED)}


def table(rows) -> str:
    lines = [f"{'case':<14}{'reading':<16}{'expected':>9}{'measured':>10}  status"]
    for r in rows:
        m = "-" if r.measured is None else f"{r.measured:.2f}"
        lines.append(f"{r.case:<14}{r.reading:<16}{r.expected:>9.1f}{m:>10}  {r.status}")
    c = counts(rows)
    lines.append(f"{c[PASSED]} passed, {c[FAILED]} failed, {c[NOT_MEASURED]} not measured")
    return "\n".join(lines)


# ---- FFmpeg ----

def ffmpeg_path() -> str | None:
    """FFmpeg the way latheport/assurance.py finds it."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from latheport import engines
    return engines.find("ffmpeg")


def _num(text):
    return None if text in ("-inf", "nan") else float(text)


def ffmpeg_meter(path) -> dict:
    """I, LRA and true peak from the ebur128 summary; M and S maximum from its frame log (every 100 ms)."""
    ff = ffmpeg_path()
    if not ff:
        raise RuntimeError("FFmpeg not found")
    out = subprocess.run([ff, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af", "ebur128=peak=true",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         check=False, timeout=300, stdin=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stderr
    head, _, summary = out.rpartition("Summary:")
    got = {}
    m_all = [_num(v) for v in re.findall(r"\bM:\s*(-?[\d.]+|-inf|nan)\s+S:", head)]
    s_all = [_num(v) for v in re.findall(r"\bS:\s*(-?[\d.]+|-inf|nan)\s+I:", head)]
    if any(v is not None for v in m_all):
        got["momentary_max"] = max(v for v in m_all if v is not None)
    if any(v is not None for v in s_all):
        got["short_term_max"] = max(v for v in s_all if v is not None)
    for key, pattern in (("integrated", r"\bI:\s*(-?[\d.]+|-inf) LUFS"), ("lra", r"\bLRA:\s*(-?[\d.]+) LU\b"),
                         ("true_peak", r"\bPeak:\s*(-?[\d.]+|-inf) dBFS")):
        found = re.findall(pattern, summary)
        if found and _num(found[-1]) is not None:
            got[key] = _num(found[-1])
    return got


def latheport_meter(path) -> dict:
    """Latheport's own loudness check (latheport.assurance.loudness): integrated loudness only."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from latheport import assurance
    value = assurance.loudness(Path(path))
    return {} if value is None else {"integrated": value}


# ---- a small BS.1770 meter, and ways to break it ----

# K-weighting at 48 kHz, ITU-R BS.1770: a high-shelf, then a high-pass (RLB)
_SHELF = ([1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585])
_RLB = ([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621])


def read_wav(path):
    """(samples float (n, channels), rate) of a WAV written by signals.py (32-bit float, plain or extensible)."""
    raw = Path(path).read_bytes()
    pos, fmt, data = 12, None, None
    while pos + 8 <= len(raw):
        tag, size = raw[pos:pos + 4], int.from_bytes(raw[pos + 4:pos + 8], "little")
        body = raw[pos + 8:pos + 8 + size]
        if tag == b"fmt ":
            fmt = (int.from_bytes(body[2:4], "little"), int.from_bytes(body[4:8], "little"))
        elif tag == b"data":
            data = body
        pos += 8 + size + (size & 1)
    channels, rate = fmt
    return np.frombuffer(data, dtype="<f4").astype(np.float64).reshape(-1, channels), rate


def numpy_meter(k_weight=True, gate=True, offset=0.0):
    """A BS.1770 meter in numpy. k_weight=False skips the filters, gate=False averages every block,
    offset adds LU to every loudness reading. All three at their defaults is a correct meter."""
    def meter(path) -> dict:
        x, rate = read_wav(path)
        weights = np.array([1.0, 1.0, 1.0, 1.41, 1.41][:x.shape[1]] if x.shape[1] == 5 else [1.0] * x.shape[1])
        if k_weight:
            x = lfilter(*_RLB, lfilter(*_SHELF, x, axis=0), axis=0)
        power = np.concatenate([np.zeros((1, x.shape[1])), np.cumsum(x * x, axis=0)])  # running sum per channel

        def windows(seconds, hop=0.1):  # mean power of a sliding window (hop in s), weighted over channels
            size, hop = round(seconds * rate), round(hop * rate)
            starts = np.arange(0, len(x) - size + 1, hop)
            return ((power[starts + size] - power[starts]) / size * weights).sum(axis=1)

        def lufs(p):
            with np.errstate(divide="ignore"):
                return -0.691 + 10 * np.log10(p) + offset

        got = {}
        block = windows(0.4)  # 75% overlap
        if len(block):
            loud = lufs(block) - offset
            keep = loud > -70
            if gate:
                relative = lufs(block[keep].mean()) - offset - 10 if keep.any() else -np.inf
                keep = keep & (loud > relative)
            else:
                keep = np.ones_like(keep)
            if keep.any():
                got["integrated"] = float(lufs(block[keep].mean()))
            got["momentary_max"] = float(lufs(windows(0.4, 0.02).max()))  # 20 ms: the cases step by 20 ms
        short = windows(3.0)
        if len(short):
            got["short_term_max"] = float(lufs(windows(3.0, 0.01).max()))
            s = lufs(short) - offset
            s = s[s >= -70]
            if len(s):
                s = s[s >= -0.691 + 10 * np.log10(np.mean(10 ** ((s + 0.691) / 10))) - 20]
                s = np.sort(s)
                lo, hi = round((len(s) - 1) * 0.10), round((len(s) - 1) * 0.95)
                got["lra"] = float(s[hi] - s[lo])
        return got
    return meter


def offset_meter(meter, lu):
    """A meter that reads lu too high on every loudness reading."""
    def shifted(path) -> dict:
        got = dict(meter(path))
        for key in ("integrated", "momentary_max", "short_term_max"):
            if key in got:
                got[key] += lu
        return got
    return shifted


def wav_facts(path):
    """(rate, channels, seconds) of a WAV, for checking the generator (standard library only for plain WAV)."""
    raw = Path(path).read_bytes()
    channels = int.from_bytes(raw[22:24], "little")
    rate = int.from_bytes(raw[24:28], "little")
    pos = 12
    while pos + 8 <= len(raw):
        tag, size = raw[pos:pos + 4], int.from_bytes(raw[pos + 4:pos + 8], "little")
        if tag == b"data":
            return rate, channels, size / (channels * 4) / rate
        pos += 8 + size + (size & 1)
    raise ValueError("no data chunk")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python harness.py FOLDER [ffmpeg|latheport|numpy]")
    chosen = {"ffmpeg": ffmpeg_meter, "latheport": latheport_meter, "numpy": numpy_meter()}[
        sys.argv[2] if len(sys.argv) > 2 else "ffmpeg"]
    print(table(run(chosen, sys.argv[1])))
