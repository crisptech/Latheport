"""M6 stage 4: sound files. reelport (its own WAV, FLAC and Ogg readers, FLAC and Vorbis decoders, mixer and
resampler, WASAPI shared mode in the device's own format) in host A against VLC 3.0.24 with its own settings, on
sound-only files made by work/m6/signals.py (a 1 kHz tone at -30 dBFS for the first half of every second, silent
from 10 to 20 s). What reaches the speakers is read with reelport's loopback tool (WASAPI loopback capture of the
default device: nothing about the device or its format is changed).

    python benchmarks/scorecard/m6sound.py [--runs 3] [--out benchmarks/scorecard/results/m6-sound.json]
    python benchmarks/scorecard/m6sound.py --files opus --out benchmarks/scorecard/results/m6-opus.json
                                         (M6 stage 5: Opus in Ogg and WebM, 48 kHz, 128 kbit/s)
    python benchmarks/scorecard/m6sound.py --files aacmp3 --out benchmarks/scorecard/results/m6-aacmp3.json
                                         (M6 stage 6: AAC in M4A and ADTS at 160 kbit/s, MP3 CBR 192 kbit/s
                                         and VBR -q 2, 44.1 kHz; reelport decodes them with Windows Media
                                         Foundation's decoders)
    python benchmarks/scorecard/m6sound.py --files ac3dts --out benchmarks/scorecard/results/m6-ac3dts.json
                                         (M6 stage 7: 5.1 at 48 kHz: AC-3 448 kbit/s raw and in Matroska,
                                         E-AC-3 448 kbit/s in MP4, DTS 1536 kbit/s raw; reelport's own decoders)
    python benchmarks/scorecard/m6sound.py --files alac --out benchmarks/scorecard/results/m6-alac.json
                                         (M6 stage 10: ALAC in M4A: 16-bit 44.1 kHz stereo, 24-bit 96 kHz
                                         stereo, 16-bit 48 kHz 5.1; reelport decodes it with Windows Media
                                         Foundation's ALAC decoder)

Per file, players taking turns (VLC, reelport, VLC, reelport, ...):
  start    double-click to sound: from starting the player with the file to the first sample above -60 dBFS
  steady   CPU (cycle counts, % of one core) over 6 s from 3 s in, and private memory (USS, the process tree)
  seek     4 seeks per session from silence (10 to 20 s) to a whole second in a tone part: from the seek command
           to the first sound; between them a seek back to silence, checked to be silent before the next seek
Controls: the CPU and memory readers (an idle process, a busy loop, a 200 MB allocation), a silent file must read
no sound, a file whose tone starts 500 ms later must read 500 ms later, and a seek to silence must read no sound.
About 9 minutes with 3 runs.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import json
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m2
import m6
import measure
import players
from players import PlayerError

ROOT = players.ROOT
PLAY = ROOT / "work" / "m6" / "audio" / "play"
LOOPBACK = ROOT.parent / "reelport" / "target" / "release" / "examples" / "loopback.exe"
FILES = ("sound44-flac.flac", "sound44-vorbis.ogg", "sound44-wav.wav")
OPUS_FILES = ("sound48-opus.opus", "sound48-opus.webm")
AACMP3_FILES = ("sound44-aac.m4a", "sound44-cbr.mp3", "sound44-vbr.mp3", "sound44-aac.aac")
AC3DTS_FILES = ("sound48-ac3.ac3", "sound48-ac3.mkv", "sound48-eac3.mp4", "sound48-dts.dts")
ALAC_FILES = ("sound44-alac.m4a", "sound96-alac24.m4a", "sound48-alac6.m4a")
STAGES = {"opus": (OPUS_FILES, 5, "M6 stage 5: Opus in Ogg and WebM against VLC"),
          "alac": (ALAC_FILES, 10, "M6 stage 10: ALAC in M4A (16-bit 44.1 kHz, 24-bit 96 kHz, 5.1) against VLC"),
          "aacmp3": (AACMP3_FILES, 6, "M6 stage 6: AAC (M4A, ADTS) and MP3 (CBR, VBR) against VLC"),
          "ac3dts": (AC3DTS_FILES, 7, "M6 stage 7: AC-3 (raw, Matroska), E-AC-3 in MP4 and DTS against VLC"),
          "": (FILES, 4, "M6 stage 4: sound files (FLAC, Vorbis in Ogg, WAV) against VLC")}
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m6-sound.json"
SEEK_TARGETS = (22, 25, 27, 23)          # whole seconds in the tone part after the silence
SILENT_AT = 12                           # inside the silence
THRESHOLD_DB = -60


class Listener:
    """reelport's loopback tool in --live mode: onsets (perf_counter seconds) as they come."""

    def __init__(self, seconds: float):
        self.proc = subprocess.Popen([str(LOOPBACK), str(seconds), "--threshold", str(THRESHOLD_DB), "--gap", "150",
                                      "--live"], stdout=subprocess.PIPE, text=True)
        self.onsets: list[float] = []
        self.ready = threading.Event()
        self.result: dict = {}
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            raise RuntimeError("no loopback capture")
        time.sleep(0.3)

    def _read(self) -> None:
        for line in self.proc.stdout:
            if line.startswith("ready"):
                self.ready.set()
            elif line.startswith("onset "):
                self.onsets.append(float(line.split()[1]))
            elif line.startswith("{"):
                self.result = json.loads(line)

    def first_after(self, t: float, timeout: float) -> float | None:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            got = [o for o in self.onsets if o > t]
            if got:
                return got[0]
            time.sleep(0.002)
        return None

    def close(self) -> dict:
        try:
            self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.thread.join(5)
        return self.result


def make(player: str, path: Path):
    if player == "vlc":
        return players.VLC(path, ["--gain=1"])        # VLC's default gain (the scorecard's VLC is muted)
    return players.ReelportPlayer(path)


def session(player: str, path: Path, psutil, seeks: bool = True) -> dict:
    lst = Listener(40.0 if seeks else 12.0)
    t0 = time.perf_counter()
    p = make(player, path)
    out: dict = {"player": player, "file": path.name}
    try:
        first = lst.first_after(t0, 10.0)
        out["start_ms"] = round((first - t0) * 1000, 1) if first else None
        if not seeks:
            return out
        while time.perf_counter() < t0 + 3.0:
            time.sleep(0.01)
        w = measure.Window(p.job.pids, psutil)
        time.sleep(6.0)
        st = w.result()
        out["cpu_pct_of_one_core"] = st.get("cpu_pct_of_one_core")
        out["private_mb"] = st.get("private_mb")
        if isinstance(p, players.ReelportPlayer):
            out["trace_ms"] = {k: p.moment(k) for k in ("first sound written", "first sound played")}
        # into the silence (the file is silent from 10 to 20 s), then each seek from silence to a tone
        while time.perf_counter() < t0 + 10.6:
            time.sleep(0.01)
        out["seeks"] = []
        for target in SEEK_TARGETS:
            ts = time.perf_counter()
            p.seek(target)
            got = lst.first_after(ts, 3.0)
            out["seeks"].append({"target": target, "ms": round((got - ts) * 1000, 1) if got else None})
            time.sleep(0.55 if got else 0.0)
            p.seek(SILENT_AT)
            back = time.perf_counter()
            time.sleep(1.2)
            loud = [o for o in lst.onsets if o > back + 0.5]
            if loud:
                out["seeks"][-1]["back_to_silence_not_silent"] = True
        p.check()
    except PlayerError as e:
        out["error"] = str(e)
    finally:
        p.close()
        out["loopback"] = {k: lst.close().get(k) for k in ("peak_dbfs", "packets")}
    return out


def controls(psutil) -> list[dict]:
    out = []
    idle = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil)
    out.append(measure.control("cycles_idle_process_near_0", idle["cpu_pct_of_one_core"] < 2.0,
                               f"{idle['cpu_pct_of_one_core']}% of a core, want < 2"))
    busy = measure.cpu_of(measure.helper("while True: pass"), psutil)
    out.append(measure.control("cycles_busy_loop_near_100", 90.0 <= busy["cpu_pct_of_one_core"] <= 110.0,
                               f"{busy['cpu_pct_of_one_core']}% of a core, want 90..110"))
    base = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil, 0.5)["private_mb"]
    alloc = measure.cpu_of(measure.helper("import time; b = bytearray(200 * 2 ** 20); b[::4096] = b'x' * "
                                          "len(b[::4096]); time.sleep(30)"), psutil, 1.0)["private_mb"]
    out.append(measure.control("uss_reads_200_mb_allocation", 190 <= alloc - base <= 215,
                               f"{alloc - base:.1f} MB above an idle process, want 190..215"))
    # the sound detector: no sound from a silent file; a tone 500 ms later reads 500 ms later (taking turns)
    silent = session("reelport", PLAY / "silence44-wav.wav", psutil, seeks=False)
    out.append(measure.control("silent_file_reads_no_sound", silent.get("start_ms") is None,
                               f"start {silent.get('start_ms')} ms, want none"))
    on, late = [], []
    for _ in range(2):
        on.append(session("reelport", PLAY / "sound44-wav.wav", psutil, seeks=False).get("start_ms"))
        late.append(session("reelport", PLAY / "late500-wav.wav", psutil, seeks=False).get("start_ms"))
    ok = None if None in on + late else abs(statistics.median(late) - statistics.median(on) - 500) <= 60
    out.append(measure.control("tone_500_ms_later_reads_500_ms_later", ok,
                               f"starts {on} ms and {late} ms, want a difference of 440..560"))
    # a seek to silence must read no sound (one session: seek during the silence to another silent second)
    lst = Listener(12.0)
    p = make("reelport", PLAY / "sound44-wav.wav")
    try:
        t0 = time.perf_counter()
        while time.perf_counter() < t0 + 10.8:
            time.sleep(0.01)
        ts = time.perf_counter()
        p.seek(15)
        got = lst.first_after(ts, 1.5)
    finally:
        p.close()
        lst.close()
    out.append(measure.control("seek_to_silence_reads_no_sound", got is None,
                               f"{'sound ' + str(round((got - ts) * 1000)) + ' ms after' if got else 'no sound'}, "
                               "want no sound"))
    return out


def med(values: list) -> float | None:
    v = [x for x in values if x is not None]
    return round(statistics.median(v), 1) if v else None


def summary(runs: list[dict]) -> dict:
    seeks = [s["ms"] for r in runs for s in r.get("seeks", [])]
    return {"runs": len(runs), "start_ms": med([r.get("start_ms") for r in runs]),
            "start_ms_all": [r.get("start_ms") for r in runs],
            "cpu_pct_of_one_core": med([r.get("cpu_pct_of_one_core") for r in runs]),
            "private_mb": med([r.get("private_mb") for r in runs]),
            "seek_ms": med(seeks), "seek_ms_worst": max([s for s in seeks if s is not None], default=None),
            "seeks": len(seeks), "seeks_without_sound": sum(1 for s in seeks if s is None),
            "errors": [r["error"] for r in runs if "error" in r],
            "back_to_silence_not_silent": sum(1 for r in runs for s in r.get("seeks", [])
                                             if s.get("back_to_silence_not_silent"))}


def table(results: dict) -> list[dict]:
    rows = []
    for name, entry in results["files"].items():
        ours, vlc = entry["reelport"], entry["vlc"]
        rows.append({"file": name,
                     "start_ms": [ours["start_ms"], vlc["start_ms"], m2.verdict(ours["start_ms"], vlc["start_ms"], 10)],
                     "cpu_pct": [ours["cpu_pct_of_one_core"], vlc["cpu_pct_of_one_core"],
                                 m2.verdict(ours["cpu_pct_of_one_core"], vlc["cpu_pct_of_one_core"], 0.3)],
                     "private_mb": [ours["private_mb"], vlc["private_mb"], m2.verdict(ours["private_mb"], vlc["private_mb"], 5)],
                     "seek_ms": [ours["seek_ms"], vlc["seek_ms"], seek_verdict(ours, vlc)]})
    return rows


def seek_verdict(ours: dict, vlc: dict) -> str | None:
    """A player that gave no sound after any of its seeks (while the other did after all of its) loses the line."""
    if ours["seeks"] and vlc["seeks"] and ours["seeks_without_sound"] == 0 and vlc["seeks_without_sound"] == vlc["seeks"]:
        return "win (VLC: no sound after any seek)"
    return m2.verdict(ours["seek_ms"], vlc["seek_ms"], 10)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--skip", default="", help="controls")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--table", action="store_true", help="only rebuild the table of the saved results")
    ap.add_argument("--files", default="", choices=sorted(STAGES), help="'opus' (M6 stage 5), 'aacmp3' (stage 6), 'ac3dts' (stage 7) or 'alac' (stage 10), "
                    "else stage 4's files")
    args = ap.parse_args()
    if args.table:
        results = json.loads(args.out.read_text("utf-8"))
        results["table"] = table(results)
        measure.save(results, args.out)
        for row in results["table"]:
            print(f"  {row}")
        return
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    wall0 = time.perf_counter()
    files, stage, title = STAGES[args.files]
    results = {"scorecard": title,
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(),
               "reelport": f"0.0.1 (M6 stage {stage}, host A)",
               "signal": "1 kHz at -30 dBFS, first half of every second, silent 10..20 s; loopback threshold "
                         f"{THRESHOLD_DB} dBFS", "files": {}, "sessions": []}
    if "controls" not in args.skip:
        print("controls", flush=True)
        results["controls"] = controls(psutil)
    for name in files:
        runs: dict[str, list] = {"vlc": [], "reelport": []}
        for i in range(args.runs):
            for player in ("vlc", "reelport"):
                r = session(player, PLAY / name, psutil)
                print(f"  {name} {player} run {i + 1}: start {r.get('start_ms')} ms, cpu {r.get('cpu_pct_of_one_core')}%, "
                      f"private {r.get('private_mb')} MB, seeks {[s['ms'] for s in r.get('seeks', [])]}"
                      f"{', ' + r['error'] if 'error' in r else ''}", flush=True)
                runs[player].append(r)
                results["sessions"].append(r)
                time.sleep(1.0)
        results["files"][name] = {p: summary(v) for p, v in runs.items()}
    results["table"] = table(results)
    statuses = [c["status"] for c in results.get("controls", [])]
    results["controls_summary"] = {s: statuses.count(s) for s in ("pass", "FAIL", "not tested")}
    results["wall_s"] = round(time.perf_counter() - wall0, 1)
    measure.save(results, args.out)
    print(f"controls: {results['controls_summary']}")
    for row in results["table"]:
        print(f"  {row}")
    print(f"wrote {args.out.name} in {results['wall_s'] / 60:.1f} min")


if __name__ == "__main__":
    main()
