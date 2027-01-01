"""M16 16d-2: spreadsheets to PDF, officeport against LibreOffice, both measured against Excel's own PDF.

  list      the pairs: the generated set (m16_sheetgen.py; truth: <name>.pdf beside each workbook, made by Excel
            through m16_excelpdf.ps1) and the public pairs (work/office-corpus/excel, copied out to --work first;
            truth: the publisher's ref.pdf, made_by excel-save-as or pdfmaker-excel, scored apart)
  run       PDFs of every pair by one engine (ours: officeport in this process; lo: LibreOffice, one process each,
            its profile under the temp folder) into --out
  score     officeport's page scale (benchmarks/scoring.py) with the line split at cells (see CELL_GAP_EMS), every
            pair against its truth, per route (source kind) and part; controls first
  text      cells' shown text: the cell items of the truth found in each engine's PDF on any page (a bag), percent
  look      the 8 worst pages of ours (truth | officeport | LibreOffice) and page 1 of every pair on a contact sheet
  speed     time and peak memory of the process tree per workbook, the engines taking turns, medians of 3

The corpus folders are read only. LibreOffice is stopped only by the PID it was started with (and its own tree)."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCALE = ROOT.parent / "officeport" / "benchmarks"
sys.path.insert(0, str(SCALE))
sys.path.insert(0, str(HERE))
SOFFICE = Path(r"C:\Program Files\LibreOffice\program\soffice.com")

# The scale's text line is a run of characters on one baseline with no gap wider than two font sizes, which on a
# sheet joins whole rows of cells. Here an item ends at any gap wider than 0.4 of the font size: wider than the
# space of every font the set uses (Calibri 0.23, Arial 0.28, Verdana 0.35 em), narrower than the room Excel
# leaves between neighbouring cells' texts. So an item is a cell's shown text (or a part of one wider than its
# column that is cut), compared without spaces on the same page as in the truth.
CELL_GAP_EMS = 0.4
MEASURES = (("page_count_equal", True), ("line_agreement", True), ("position_median", False),
            ("position_p95", False), ("picture_mean", True), ("picture_worst_quarter", True))
SSIM_TIE = 0.005


def _scale():
    import scoring
    scoring.GAP_EMS = CELL_GAP_EMS
    return scoring


def pairs(args) -> list[dict]:
    out = []
    gen = Path(args.gen)
    for m in json.loads((gen / "manifest.json").read_text(encoding="utf-8")):
        src = gen / m["file"]
        out.append({"name": m["name"], "part": m["part"], "kind": m["kind"], "src": src,
                    "ref": src.with_suffix(".pdf") if m["kind"] != "dbf" else None, "made_by": "excel-export"})
    pub = Path(args.public)
    work = Path(args.work) / "public"
    for m in json.loads((pub / "manifest.json").read_text(encoding="utf-8")):
        folder = m["folder"].split("/")[-1]
        src = work / (folder[:3] + ".xlsx")
        if not src.exists():
            work.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pub / folder / "book.xlsx", src)  # copied out: the corpus stays read only
        out.append({"name": "p" + folder[:3], "part": "public", "kind": "xlsx", "src": src,
                    "ref": pub / folder / "ref.pdf", "made_by": m["made_by"]})
    if args.part:
        out = [p for p in out if p["part"] in args.part.split(",")]
    if args.only:
        out = [p for p in out if p["name"] in args.only.split(",")]
    return out


def soffice_pdf(src: Path, outdir: Path, profile: Path, timeout: float = 600) -> tuple[Path | None, float]:
    outdir.mkdir(parents=True, exist_ok=True)
    tmp = outdir / "_lo"
    tmp.mkdir(exist_ok=True)
    for old in tmp.glob("*.pdf"):
        old.unlink()
    cmd = [str(SOFFICE), "--headless", "--norestore", "--nolockcheck", "--nodefault",
           f"-env:UserInstallation={profile.resolve().as_uri()}", "--convert-to", "pdf", "--outdir", str(tmp), str(src)]
    start = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
        proc.wait()
    took = time.perf_counter() - start
    made = list(tmp.glob("*.pdf"))
    return (made[0] if made else None), took


def run(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log = []
    for p in pairs(args):
        target = out / (p["name"] + ".pdf")
        target.unlink(missing_ok=True)
        if args.engine == "lo":
            made, took = soffice_pdf(p["src"], out, Path(args.profile))
            if made is not None:
                shutil.move(str(made), target)
            row = {"name": p["name"], "ok": made is not None, "seconds": round(took, 3)}
        else:
            import officeport
            start = time.perf_counter()
            try:
                report = officeport.convert(p["src"], target)
                row = {"name": p["name"], "ok": True, "pages": report["pages"], "unsupported": report["unsupported"]}
            except Exception as e:  # noqa: BLE001 - every failure is written down, the run goes on
                row = {"name": p["name"], "ok": False, "error": f"{type(e).__name__}: {e}"}
            row["seconds"] = round(time.perf_counter() - start, 3)
        log.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    shutil.rmtree(out / "_lo", ignore_errors=True)
    (out / "run-log.json").write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


def controls(args) -> list[dict]:
    sc = _scale()
    cache = Path(args.work) / "cache"
    found = [p for p in pairs(args) if p["ref"] is not None and p["ref"].exists()]
    multi = [p for p in found if len(sc.extract(p["ref"], cache).lines) > 1]
    a = multi[0] if multi else found[0]
    b = found[-1] if found[-1] is not a else found[0]  # the far end of the list: another publisher or seed
    ref = sc.extract(a["ref"], cache)
    out = []

    def check(name, got, expect):
        ok = True
        for key, (low, high) in expect.items():
            value = got.get(key)
            if isinstance(value, bool):
                value = float(value)
            ok = ok and value is not None and low <= value <= high
        out.append({"control": name, "pair": a["name"], "expected": {k: list(v) for k, v in expect.items()},
                    "got": {k: got.get(k) for k in expect}, "pass": ok})

    check("the truth against itself is perfect", sc.score(ref, ref),
          {"page_count_equal": (1, 1), "line_agreement": (100, 100), "position_median": (0, 0),
           "position_p95": (0, 0), "picture_mean": (1, 1), "picture_worst_quarter": (1, 1)})
    check(f"another workbook's truth ({b['name']}) scores near zero", sc.score(ref, sc.extract(b["ref"], cache)),
          {"line_agreement": (0, 5), "picture_worst_quarter": (0, 0.2)})
    work = Path(args.work)
    right = work / "control-shift-right.pdf"
    sc.shifted_copy(a["ref"], right, 3, 0)
    check("a copy shifted 3 points right reads as 3 points", sc.score(ref, sc.extract(right)),
          {"line_agreement": (99, 100), "left_median": (2.99, 3.01), "baseline_median": (0, 0.01),
           "position_median": (2.99, 3.01)})
    down = work / "control-shift-down.pdf"
    sc.shifted_copy(a["ref"], down, 0, 3)
    check("a copy shifted 3 points down reads as 3 points", sc.score(ref, sc.extract(down)),
          {"line_agreement": (99, 100), "baseline_median": (2.99, 3.01), "left_median": (0, 0.01),
           "position_median": (2.99, 3.01)})
    return out


def _better(a, b, higher: bool, tie: float = 0.0) -> int:
    """1 when a is better than b, 0 a tie, -1 worse (None counts as worst)."""
    if a is None and b is None:
        return 0
    if a is None:
        return -1
    if b is None:
        return 1
    a, b = float(a), float(b)
    if abs(a - b) <= tie:
        return 0
    return (1 if a > b else -1) if higher else (1 if a < b else -1)


def _summary(rows: list[dict]) -> dict:
    s: dict = {"pairs": len(rows)}
    for engine in ("ours", "libreoffice"):
        got = [r[engine] for r in rows if r.get(engine)]
        s[engine] = {
            "scored": len(got),
            "pages_right": sum(1 for g in got if g["page_count_equal"]),
            "items_matched": sum(g["lines_matched"] for g in got),
            "items": sum(g["ref_lines"] for g in got),
            "item_agreement": round(100 * sum(g["lines_matched"] for g in got) / max(1, sum(g["ref_lines"] for g in got)), 1),
            "position_median": round(statistics.median([g["position_median"] for g in got if g["position_median"] is not None] or [math.nan]), 2),
            "position_p95": round(statistics.median([g["position_p95"] for g in got if g["position_p95"] is not None] or [math.nan]), 2),
            "picture_mean": round(statistics.mean([g["picture_mean"] for g in got]), 3) if got else None,
            "picture_worst_quarter": round(statistics.mean([g["picture_worst_quarter"] for g in got]), 3) if got else None,
        }
    wins = {"better": 0, "equal": 0, "worse": 0}
    for r in rows:
        if r.get("verdict"):
            wins[r["verdict"]] += 1
    s["workbooks_ours_vs_lo"] = wins
    return s


def score(args) -> int:
    sc = _scale()
    cache = Path(args.work) / "cache"
    result = {"cell_gap_ems": CELL_GAP_EMS}
    if not args.no_controls:
        result["controls"] = controls(args)
        print(json.dumps(result["controls"], indent=1))
    rows = []
    for p in pairs(args):
        row = {"name": p["name"], "part": p["part"], "kind": p["kind"], "made_by": p["made_by"]}
        if p["ref"] is None or not p["ref"].exists():
            row["truth"] = "none"
            rows.append(row)
            continue
        ref = sc.extract(p["ref"], cache)
        for engine, folder in (("ours", args.ours), ("libreoffice", args.lo)):
            pdf = Path(folder) / (p["name"] + ".pdf") if folder else None
            row[engine] = sc.score(ref, sc.extract(pdf, cache)) if pdf and pdf.exists() else None
        if row["ours"] and row["libreoffice"]:
            votes = [_better(row["ours"][k], row["libreoffice"][k], hi, SSIM_TIE if k.startswith("picture") else 0)
                     for k, hi in MEASURES]
            row["votes"] = votes
            row["verdict"] = "better" if sum(votes) > 0 else "worse" if sum(votes) < 0 else "equal"
        rows.append(row)
        print(json.dumps({k: (v if not isinstance(v, dict) else {kk: v[kk] for kk in ("pages", "ref_pages", "line_agreement", "position_median", "picture_mean")})
                          for k, v in row.items()}, ensure_ascii=False), flush=True)
    groups: dict = {}
    for r in rows:
        if "truth" in r:
            continue
        key = r["part"] if r["part"] == "public" else f"{r['part']}:{r['kind']}"
        groups.setdefault(key, []).append(r)
        groups.setdefault(r["part"], []).append(r) if r["part"] != "public" else None
        if r["part"] == "public":
            groups.setdefault(f"public:{r['made_by']}", []).append(r)
    result["summary"] = {k: _summary(v) for k, v in sorted(groups.items())}
    result["no_truth"] = [r["name"] for r in rows if r.get("truth") == "none"]
    result["pairs"] = rows
    Path(args.out).write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result["summary"], indent=1))
    return 0


def text(args) -> int:
    from collections import Counter
    sc = _scale()
    cache = Path(args.work) / "cache"
    rows = []
    for p in pairs(args):
        if p["ref"] is None or not p["ref"].exists():
            continue
        ref = Counter(ln.text for page in sc.extract(p["ref"], cache).lines for ln in page)
        total = sum(ref.values())
        row = {"name": p["name"], "part": p["part"], "kind": p["kind"], "items": total}
        for engine, folder in (("ours", args.ours), ("libreoffice", args.lo)):
            pdf = Path(folder) / (p["name"] + ".pdf")
            if not pdf.exists():
                row[engine] = None
                continue
            got = Counter(ln.text for page in sc.extract(pdf, cache).lines for ln in page)
            row[engine] = round(100 * sum((ref & got).values()) / total, 1) if total else None
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    summary = {}
    for part in sorted({r["part"] for r in rows}):
        both = [r for r in rows if r["part"] == part and r["ours"] is not None and r["libreoffice"] is not None]
        if not both:
            continue
        summary[part] = {"compared": len(both),
                         "mean_percent": {e: round(statistics.mean(r[e] for r in both), 1) for e in ("ours", "libreoffice")},
                         "ours_better": sum(r["ours"] > r["libreoffice"] for r in both),
                         "tie": sum(r["ours"] == r["libreoffice"] for r in both),
                         "ours_worse": sum(r["ours"] < r["libreoffice"] for r in both)}
    Path(args.out).write_text(json.dumps({"summary": summary, "pairs": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


def look(args) -> int:
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw
    sc = _scale()
    cache = Path(args.work) / "cache"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    pages, firsts = [], []
    for p in pairs(args):
        if p["ref"] is None or not p["ref"].exists():
            continue
        ref = sc.extract(p["ref"], cache)
        ours_pdf, lo_pdf = Path(args.ours) / (p["name"] + ".pdf"), Path(args.lo) / (p["name"] + ".pdf")
        ours = sc.extract(ours_pdf, cache) if ours_pdf.exists() else None
        for k, a in enumerate(ref.pictures):
            s = 0.0
            if ours is not None and k < len(ours.pictures):
                b = ours.pictures[k].astype(np.float32)
                if b.shape != a.shape:
                    canvas = np.full(a.shape, 255.0, dtype=np.float32)
                    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
                    canvas[:h, :w] = b[:h, :w]
                    b = canvas
                s = sc.ssim(a.astype(np.float32), b)[0]
            pages.append((s, p["name"], k, p["ref"]))
        firsts.append((p["name"], p["ref"], ours_pdf, lo_pdf))

    def render(pdf: Path, k: int, scale: float) -> Image.Image:
        if not pdf.exists():
            return Image.new("RGB", (int(612 * scale), int(792 * scale)), (235, 235, 235))
        doc = pdfium.PdfDocument(str(pdf))
        img = doc[k].render(scale=scale).to_pil().convert("RGB") if k < len(doc) else \
            Image.new("RGB", (int(612 * scale), int(792 * scale)), (235, 235, 235))
        doc.close()
        return img

    def row(images, labels):
        w = sum(i.width for i in images) + 12 * (len(images) - 1)
        h = max(i.height for i in images) + 22
        sheet = Image.new("RGB", (w, h), (120, 120, 120))
        draw = ImageDraw.Draw(sheet)
        x = 0
        for img, label in zip(images, labels, strict=True):
            sheet.paste(img, (x, 22))
            draw.text((x + 4, 4), label, fill=(255, 255, 255))
            x += img.width + 12
        return sheet

    pages.sort(key=lambda t: t[0])
    worst = []
    for s, name, k, ref in pages[:8]:
        img = row([render(ref, k, 1.5), render(Path(args.ours) / (name + ".pdf"), k, 1.5),
                   render(Path(args.lo) / (name + ".pdf"), k, 1.5)],
                  [f"Excel: {name} page {k + 1}", f"officeport (SSIM {s:.3f})", "LibreOffice"])
        file = out / f"worst-{len(worst) + 1}-{name}-p{k + 1}.png"
        img.save(file)
        worst.append({"file": file.name, "workbook": name, "page": k + 1, "ssim": round(s, 3)})
    tiles = [row([render(ref, 0, 0.3), render(o, 0, 0.3), render(lo, 0, 0.3)], [name + " Excel", "officeport", "LibreOffice"])
             for name, ref, o, lo in firsts]
    if tiles:
        cols = 3
        tw, th = max(t.width for t in tiles), max(t.height for t in tiles)
        sheet = Image.new("RGB", (cols * (tw + 16), -(-len(tiles) // cols) * (th + 16)), (60, 60, 60))
        for k, t in enumerate(tiles):
            sheet.paste(t, ((k % cols) * (tw + 16), (k // cols) * (th + 16)))
        sheet.save(out / "page1-contact-sheet.png")
    (out / "worst-pages.json").write_text(json.dumps(worst, indent=1), encoding="utf-8")
    print(json.dumps(worst, indent=1))
    return 0


def speed(args) -> int:
    from m16_word import _run_tree
    work = Path(args.work) / "speed"
    work.mkdir(parents=True, exist_ok=True)
    rows = []
    for p in pairs(args):
        times: dict = {"ours": [], "libreoffice": []}
        mem: dict = {"ours": [], "libreoffice": []}
        for _run in range(args.runs):
            for engine in ("ours", "libreoffice"):
                if engine == "ours":
                    target = work / "ours.pdf"
                    target.unlink(missing_ok=True)
                    cmd = [sys.executable, "-I", "-m", "officeport", str(p["src"]), str(target)]
                else:
                    lo = work / "_lo"
                    lo.mkdir(exist_ok=True)
                    for old in lo.glob("*.pdf"):
                        old.unlink()
                    target = lo / (p["src"].stem + ".pdf")
                    cmd = [str(SOFFICE), "--headless", "--norestore", "--nolockcheck", "--nodefault",
                           f"-env:UserInstallation={Path(args.profile).resolve().as_uri()}", "--convert-to", "pdf",
                           "--outdir", str(lo), str(p["src"])]
                seconds, peak, code = _run_tree(cmd)
                if code == 0 and target.exists():
                    times[engine].append(seconds)
                    mem[engine].append(peak)
                time.sleep(0.3)
        row = {"name": p["name"], "part": p["part"], "kind": p["kind"]}
        for engine, seconds in times.items():
            row[engine + "_seconds"] = round(statistics.median(seconds), 3) if seconds else None
            row[engine + "_mb"] = round(statistics.median(mem[engine]) / 2**20, 1) if mem[engine] else None
        rows.append(row)
        print(json.dumps(row), flush=True)
    both = [r for r in rows if r["ours_seconds"] and r["libreoffice_seconds"]]
    summary = {"workbooks": len(rows), "compared": len(both),
               "median_seconds": {e: round(statistics.median(r[e + "_seconds"] for r in both), 3) for e in ("ours", "libreoffice")} if both else None,
               "median_mb": {e: round(statistics.median(r[e + "_mb"] for r in both), 1) for e in ("ours", "libreoffice")} if both else None,
               "ours_faster_in": sum(r["ours_seconds"] < r["libreoffice_seconds"] for r in both),
               "ours_less_memory_in": sum(r["ours_mb"] < r["libreoffice_mb"] for r in both),
               "ours_failed": [r["name"] for r in rows if not r["ours_seconds"]],
               "libreoffice_failed": [r["name"] for r in rows if not r["libreoffice_seconds"]]}
    Path(args.out).write_text(json.dumps({"summary": summary, "workbooks": rows}, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=("list", "run", "score", "text", "look", "speed"))
    ap.add_argument("--gen", default=str(ROOT / "work" / "m16" / "sheetpages" / "gen"))
    ap.add_argument("--public", default=str(ROOT / "work" / "office-corpus" / "excel"))
    ap.add_argument("--work", required=True)
    ap.add_argument("--part", default="")
    ap.add_argument("--only", default="")
    ap.add_argument("--engine", choices=("ours", "lo"))
    ap.add_argument("--out")
    ap.add_argument("--ours")
    ap.add_argument("--lo")
    ap.add_argument("--profile")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--no-controls", action="store_true")
    args = ap.parse_args()
    if args.what == "list":
        for p in pairs(args):
            print(p["name"], p["part"], p["kind"], p["src"], p["ref"], p["made_by"])
        return 0
    return {"run": run, "score": score, "text": text, "look": look, "speed": speed}[args.what](args)


if __name__ == "__main__":
    sys.exit(main())
