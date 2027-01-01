"""Prints a scorecard results file as compact markdown tables.

    python benchmarks/scorecard/report.py [results.json]

Default: benchmarks/scorecard/results/baseline-vlc-3.0.24.json. A dash means not measured (see the
"skipped" list); "fail" means every sample failed (see the raw samples)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

DEFAULT = Path(__file__).resolve().parent / "results" / "baseline-vlc-3.0.24.json"


def num(value, digits: int = 0) -> str:
    if value is None:
        return "-"
    return f"{value:.{digits}f}"


def cell(part: dict | None, key: str, digits: int = 0) -> str:
    if not isinstance(part, dict):
        return "-"
    if part.get("n") == 0 or part.get("ok") is False:
        return "fail"
    return num(part.get(key), digits)


def dropped(steady: dict | None) -> str:
    if not isinstance(steady, dict) or not steady.get("ok"):
        return "-" if not isinstance(steady, dict) else "fail"
    frames = steady.get("frames")
    if not isinstance(frames, dict):
        return "n/r"
    return f"{frames['dropped_or_late']}/{frames['displayed'] + frames['dropped_or_late']}"


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    r = json.loads(path.read_text("utf-8"))
    m = r["machine"]
    print(f"**{r['scorecard']}** {r['date']}, {m['cpu']}, {m['logical_cpus']} logical CPUs, "
          f"{', '.join(m['gpus'])}, {m['os']}")
    print("Players: " + ", ".join(f"{n} {p['version']}" for n, p in r["players"].items()))
    print()
    print("| file | player | first frame med/p90 ms | seek med/p90 ms (exact) | CPU % of a core | private MB "
          "| dropped/shown | hw decode |")
    print("|---|---|---|---|---|---|---|---|")
    for name, entry in r["files"].items():
        for player, e in entry.items():
            if not isinstance(e, dict):
                continue
            launch = e.get("first_frame") or e.get("launch_to_playing")
            seek = e.get("seek") if isinstance(e.get("seek"), dict) else None
            steady = e.get("steady")
            first = f"{cell(launch, 'median_ms')} / {cell(launch, 'p90_ms')}"
            if "launch_to_playing" in e:
                first += " (to playing)"
            seeks = f"{cell(seek, 'median_ms')} / {cell(seek, 'p90_ms')} ({seek.get('exact')}/{len(seek.get('samples', []))})" \
                if seek else "-"
            hw = "-"
            if player == "vlc" and name in r.get("diagnosis", {}):
                hw = "yes" if r["diagnosis"][name].get("hardware_decoding") else "no"
            print(f"| {name} | {player} | {first} | {seeks} | {cell(steady, 'cpu_pct_of_one_core', 1)} "
                  f"| {cell(steady, 'private_mb')} | {dropped(steady)} | {hw} |")
    summary = r.get("controls_summary") or {}
    print()
    print(f"Controls: {summary.get('pass', 0)} passed, {summary.get('FAIL', 0)} failed, "
          f"{summary.get('not tested', 0)} not tested")
    for c in r.get("controls", []):
        if c["status"] != "pass":
            print(f"- {c['name']}: {c['status']} ({c['detail']})")
    reasons: dict[str, list[str]] = {}
    for s in r.get("skipped", []):
        reasons.setdefault(f"{s['player']}: {s['why']}", []).append(s["file"])
    for why, files in reasons.items():
        print(f"- not measured, {why}: {', '.join(files)}")
    print(f"Cold start: {r['cold_start']['status']}. Wall time {num(r.get('wall_s', 0) / 60, 1)} min.")


if __name__ == "__main__":
    main()
