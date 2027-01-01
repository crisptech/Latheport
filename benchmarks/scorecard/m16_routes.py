"""M16 inventory: every (input, output) pair whose best route reaches LibreOffice, directly or as a step in a chain,
with the stage of work/m16/plan-m16.md that takes it, and whether bookport reads the input and writes the output now.

    python benchmarks/scorecard/m16_routes.py [--out work/m16/routes.md] [--json work/m16/routes.json]

Routes are the ones Latheport picks today (registry.all_routes, every source format the registry knows, the format's
usual features), as on a PC with LibreOffice installed, so a route that would use it is counted even where it isn't.
A route's stage is the latest stage of its LibreOffice steps: it is off LibreOffice only once all of them are."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from latheport import engines, registry

STAGES = {
    "16a": "bookport now (HTML, Markdown, text, RTF, ODT, DOCX among each other; PDF to DOCX/ODT)",
    "16b": "metafiles (EMF/WMF to PNG, SVG, PDF)",
    "16c": "Word, OpenDocument and RTF pages (to PDF) through officeport",
    "16d": "spreadsheets",
    "16e": "presentations",
    "16f": "old binary formats (packport's OLE reader)",
    "16g": "Visio",
    "16h": "rare formats (signed-off table)",
}
ORDER = list(STAGES)

TEXT_DOCS = {"html", "md", "txt", "rtf", "odt", "docx", "docm", "dotx"}
CALC = {"xls", "xlsx", "ods", "numbers", "csv", "xlsm", "xlsb", "xltx", "dbf"}
IMPRESS = {"ppt", "pptx", "odp", "key", "pptm", "ppsx", "pps", "potx"}
OLD_BINARY = {"doc", "dot", "wps", "xls", "ppt", "pps"}
RARE = {"wpd", "pages", "hwp", "numbers", "key", "pub", "odg", "cdr"}


def stage(src: str, dst: str) -> str:
    """The plan-m16 stage that takes one LibreOffice step."""
    if src in ("emf", "wmf"):
        return "16b"
    if src in ("vsd", "vsdx"):
        return "16g"
    if src in RARE:
        return "16h"
    if src in OLD_BINARY or dst in OLD_BINARY:
        return "16f"
    if src in CALC:
        return "16d"
    if src in IMPRESS:
        return "16e"
    if src == "pdf" and dst in ("docx", "odt"):
        return "16a"
    if dst == "pdf":
        return "16c"
    if src in TEXT_DOCS and dst in TEXT_DOCS:
        return "16a"
    return "16h"


def bookport_can(src: str, dst: str) -> tuple[bool, bool]:
    from bookport.registry import formats
    known = formats()
    # bookport reads a .docm or .dotx by content (a Word zip), as it does a .docx
    read_as = {"docm": "docx", "dotx": "docx"}.get(src, src)
    return known.get(read_as, {}).get("read", False), known.get(dst, {}).get("write", False)


def inventory() -> dict:
    registry._ensure_loaded()
    real = engines.available
    engines.available = lambda key: True if key == "libreoffice" else real(key)
    try:
        sources = sorted({e.src for edges in registry._edges.values() for e in edges} - {registry.WILDCARD})
        total = 0
        pairs: list[dict] = []
        steps: dict[tuple[str, str], Counter] = defaultdict(Counter)
        for src in sources:
            for dst, route in sorted(registry.all_routes(src).items()):
                total += 1
                lo = [(e.src, e.dst) for e in route.edges if e.engine == "libreoffice"]
                if not lo:
                    continue
                st = max((stage(*s) for s in lo), key=ORDER.index)
                pairs.append({"src": src, "dst": dst, "route": str(route), "lo_steps": lo, "stage": st,
                              "direct": len(route.edges) == 1})
                for s in lo:
                    steps[s][st] += 1
    finally:
        engines.available = real
    step_rows = []
    for (s, d), used in sorted(steps.items()):
        r, w = bookport_can(s, d)
        step_rows.append({"src": s, "dst": d, "stage": stage(s, d), "routes": sum(used.values()),
                          "bookport_reads": r, "bookport_writes": w})
    return {"routes": total, "lo_routes": len(pairs), "pairs": pairs, "steps": step_rows}


def markdown(inv: dict) -> str:
    by_stage = Counter(p["stage"] for p in inv["pairs"])
    direct = Counter(p["stage"] for p in inv["pairs"] if p["direct"])
    out = ["# M16 inventory: routes that reach LibreOffice", "",
           ("Made by `benchmarks/scorecard/m16_routes.py` (best route per pair, LibreOffice counted as installed). "
            "A route's stage is the latest stage among its LibreOffice steps."), "",
           f"Routes in all: {inv['routes']:,}. Through LibreOffice: {inv['lo_routes']:,}.", "",
           "| Stage | What | Pairs | Of them one step (LibreOffice itself) |", "|---|---|---:|---:|"]
    for st in ORDER:
        out.append(f"| {st} | {STAGES[st]} | {by_stage[st]:,} | {direct[st]:,} |")
    out += ["", "## LibreOffice steps", "",
            ("Every LibreOffice step a best route takes, with the routes that take it and whether bookport reads its "
             "input and writes its output now."), "",
            "| Step | Stage | Routes using it | bookport reads | bookport writes |", "|---|---|---:|---|---|"]
    for r in inv["steps"]:
        out.append(f"| {r['src']} -> {r['dst']} | {r['stage']} | {r['routes']} | "
                   f"{'yes' if r['bookport_reads'] else 'no'} | {'yes' if r['bookport_writes'] else 'no'} |")
    out += ["", "## Pairs by stage", "", "Each line: the input, then every output whose route reaches LibreOffice.", ""]
    for st in ORDER:
        rows = [p for p in inv["pairs"] if p["stage"] == st]
        if not rows:
            continue
        out += [f"### {st}: {STAGES[st]} ({len(rows)})", ""]
        per: dict[str, list[str]] = defaultdict(list)
        for p in rows:
            per[p["src"]].append(p["dst"])
        for src, dsts in sorted(per.items()):
            out.append(f"- **{src}**: {', '.join(sorted(dsts))}")
        out.append("")
    if any(p["stage"] == "16a" for p in inv["pairs"]):
        out += ["### 16a routes in full", ""]
        out += [f"- {p['route']}" for p in inv["pairs"] if p["stage"] == "16a"]
        out.append("")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="work/m16/routes.md")
    ap.add_argument("--json", default="work/m16/routes.json")
    a = ap.parse_args()
    inv = inventory()
    Path(a.out).write_text(markdown(inv), encoding="utf-8")
    Path(a.json).write_text(json.dumps(inv, indent=1), encoding="utf-8")
    by_stage = Counter(p["stage"] for p in inv["pairs"])
    print(f"routes {inv['routes']}, through LibreOffice {inv['lo_routes']}", dict(sorted(by_stage.items())))


if __name__ == "__main__":
    main()
