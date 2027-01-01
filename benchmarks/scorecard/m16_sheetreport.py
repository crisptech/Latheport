"""M16 16d-1: the report and the controls for m16_sheetscore.py's run and score.

    python benchmarks/scorecard/m16_sheetreport.py report <work dir> --set work/m16/sheets
                                                   [--out work/m16/results-16d1.md] [--compare work/m16/sheets/compare]
    python benchmarks/scorecard/m16_sheetreport.py control <work dir> --set work/m16/sheets --profile <profile>

report: per pair, ours against LibreOffice on every line of the pass rule:
  content  items kept (all categories together, and each category where the two differ)
  look     mean SSIM over the files of the 40 and 2,000-row sets (a tie within 0.005)
  opens    outputs LibreOffice and (xlsx) openpyxl read with all their cells
  time     median over the files of each file's median over the runs; and the 50,000-row file alone
  memory   the same, peak MB of the worker and the processes it started
  The 6 files with the lowest look (ours) go side by side (source | ours | LibreOffice, first page) to --compare.
control: our xlsx and ods written from the same workbooks with one piece taken out (merged ranges; column widths)
  must score lower: content for merges, look for widths."""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import m16_sheetscore as sc

TIE = 0.005
# A csv or dbf file has no look of its own: the "source drawn" is LibreOffice's import of it (its column widths,
# its date formats, its header cells), which LibreOffice's own output repeats. Their look is shown, not judged.
NO_LOOK = ("csv", "dbf")


def _sum(content: dict) -> tuple[int, int]:
    return sum(v[0] for v in content.values()), sum(v[1] for v in content.values())


def _timing(work: Path) -> dict:
    """{(file, out, side): {"seconds": [..], "mem": [..], "errors": n}}"""
    t: dict = defaultdict(lambda: {"seconds": [], "mem": [], "errors": 0})
    for line in (work / "results.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        k = (r["file"], r["out"], r["side"])
        if r.get("error") or r.get("seconds") is None:
            t[k]["errors"] += 1
            continue
        t[k]["seconds"].append(r["seconds"])
        t[k]["mem"].append(r["mem_mb"])
    return t


def _verdict(ours: float, lo: float, higher_better: bool, tie: float = 0.0) -> str:
    if abs(ours - lo) <= tie:
        return "tie"
    return "win" if (ours > lo) == higher_better else "LOSS"


def cmd_report(a) -> None:
    work, folder = Path(a.work), Path(a.set)
    scores = json.loads((work / "scores.json").read_text(encoding="utf-8"))
    timing = _timing(work)
    pairs: dict = defaultdict(list)
    for row in scores:
        pairs[(row["kind"], row["out"])].append(row)
    lines = ["# 16d-1 results: spreadsheets into csv, ods and xlsx, officeport against LibreOffice", "",
             (f"Test set: {folder} ({len(sc.manifest(folder))} files). Runs: "
              f"{max(len(v['seconds']) for v in timing.values())} per side, taking turns. "
              "Content: items kept of the truth's, read back by openpyxl (xlsx; ods through LibreOffice's xlsx of it) "
              "or as text (csv). Look: mean SSIM per page against the source, both drawn by LibreOffice and PDFium "
              "at 50 dpi (sets s0-s3 and m4). Time and memory: median over files of each file's median."), "",
             ("| pair | content ours | content LO | look ours | look LO | opens ours | opens LO | time ours s | "
              "time LO s | mem ours MB | mem LO MB | 50k rows ours / LO s | verdict |"),
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    detail = []
    summary = {}
    for (kind, out), rows in sorted(pairs.items()):
        c = {s: [0, 0] for s in ("ours", "lo")}
        cats = {s: defaultdict(lambda: [0, 0]) for s in ("ours", "lo")}
        looks = {s: [] for s in ("ours", "lo")}
        opens = {s: [0, 0] for s in ("ours", "lo")}
        for row in rows:
            for s in ("ours", "lo"):
                k, n = _sum(row[s]["content"])
                c[s][0] += k
                c[s][1] += n
                for cat, (kk, nn) in row[s]["content"].items():
                    cats[s][cat][0] += kk
                    cats[s][cat][1] += nn
                if "look" in row[s]:
                    looks[s].append(row[s]["look"][0])
                if row[s]["opens"] is not None:
                    opens[s][1] += 1
                    opens[s][0] += bool(row[s]["opens"])
        med = {}
        big = {}
        for s in ("ours", "lo"):
            per_t, per_m = [], []
            for row in rows:
                tm = timing.get((row["file"], out, s))
                if tm and tm["seconds"]:
                    per_t.append(statistics.median(tm["seconds"]))
                    per_m.append(statistics.median(tm["mem"]))
                    if row["set"] == "l5":
                        big[s] = statistics.median(tm["seconds"])
            med[s] = (statistics.median(per_t) if per_t else float("nan"),
                      statistics.median(per_m) if per_m else float("nan"))
        errors = sum(timing[(row["file"], out, s)]["errors"] for row in rows for s in ("ours", "lo")
                     if (row["file"], out, s) in timing)
        look = {s: (statistics.mean(looks[s]) if looks[s] else None) for s in ("ours", "lo")}
        v = [_verdict(c["ours"][0], c["lo"][0], True)]
        judged_look = look["ours"] is not None and kind not in NO_LOOK
        if judged_look:
            v.append(_verdict(look["ours"], look["lo"], True, TIE))
        v.append(_verdict(opens["ours"][0] - opens["ours"][1], opens["lo"][0] - opens["lo"][1], True))
        v.append(_verdict(med["ours"][0], med["lo"][0], False))
        v.append(_verdict(med["ours"][1], med["lo"][1], False))
        if big:
            v.append(_verdict(big.get("ours", 1e9), big.get("lo", 1e9), False))
        verdict = "LOSS" if "LOSS" in v else ("win" if "win" in v else "tie")
        loss_lines = [name for name, x in zip(["content", "look", "opens", "time", "memory", "50k time"]
                                              if judged_look else
                                              ["content", "opens", "time", "memory", "50k time"], v) if x == "LOSS"]
        summary[f"{kind}->{out}"] = {"content": c, "look": look, "opens": opens, "time": med, "big": big,
                                     "verdict": verdict, "losses": loss_lines, "errors": errors}

        def f(x, p=3):
            return "-" if x is None else f"{x:.{p}f}"
        lines.append(f"| {kind}->{out} | {c['ours'][0]}/{c['ours'][1]} | {c['lo'][0]}/{c['lo'][1]} | {f(look['ours'])} | "
                     f"{f(look['lo'])}{' (shown, not judged)' if kind in NO_LOOK and look['ours'] is not None else ''} | {opens['ours'][0]}/{opens['ours'][1]} | {opens['lo'][0]}/{opens['lo'][1]} | "
                     f"{f(med['ours'][0], 2)} | {f(med['lo'][0], 2)} | {f(med['ours'][1], 0)} | {f(med['lo'][1], 0)} | "
                     f"{f(big.get('ours'), 1)} / {f(big.get('lo'), 1)} | {verdict}"
                     + (f" ({', '.join(loss_lines)})" if loss_lines else "") + " |")
        diff = [f"{cat} {cats['ours'][cat][0]}/{cats['ours'][cat][1]} vs {cats['lo'][cat][0]}/{cats['lo'][cat][1]}"
                for cat in cats["ours"] if cats["ours"][cat] != cats["lo"][cat]]
        if diff:
            detail.append(f"- {kind}->{out}: " + "; ".join(diff))
    lines += ["", "Content by category where the two differ (ours vs LibreOffice, kept/of):", ""] + detail
    # per file look, the worst
    per_file = [(row[s]["look"][0], row["file"], row["out"], s) for row in scores for s in ("ours",)
                if "look" in row[s] and row["kind"] not in NO_LOOK]
    per_file.sort()
    worst = per_file[:6]
    lines += ["", "Lowest look (ours), with LibreOffice's for the same file:", ""]
    for val, file, out, _s in worst:
        lo = next(r["lo"]["look"][0] for r in scores if r["file"] == file and r["out"] == out)
        lines.append(f"- {file} -> {out}: ours {val:.4f}, LibreOffice {lo:.4f}")
    lines += ["", "Look per file (ours vs LibreOffice) where they differ by more than the tie:", ""]
    for row in scores:
        if "look" in row["ours"]:
            o, lo = row["ours"]["look"][0], row["lo"]["look"][0]
            if abs(o - lo) > TIE:
                lines.append(f"- {row['file']} -> {row['out']}: {o:.4f} vs {lo:.4f} "
                             f"(pages {row['ours']['look'][2]} vs {row['lo']['look'][2]}, source {row['ours']['look'][1]})")
    if a.compare:
        _compare(work, Path(a.compare), worst)
        lines += ["", f"Side by side (source | ours | LibreOffice, first page, 100 dpi): {a.compare}"]
    ctl = work / "control.json"
    if ctl.exists():
        lines += ["", "Controls:", ""] + json.loads(ctl.read_text(encoding="utf-8"))["lines"]
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (work / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print("\n".join(lines))


def _compare(work: Path, dest: Path, worst: list) -> None:
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw
    dest.mkdir(parents=True, exist_ok=True)

    def first(pdf: Path):
        if not pdf.exists():
            return Image.new("RGB", (850, 1100), "white")
        doc = pdfium.PdfDocument(str(pdf))
        try:
            return doc[0].render(scale=100 / 72, fill_color=(255, 255, 255, 255)).to_pil().convert("RGB")
        finally:
            doc.close()

    for _val, file, out, _s in worst:
        stem = file.replace(".", "_")
        ims = [first(work / "pdf" / f"src__{stem}.pdf"), first(work / "pdf" / f"ours__{stem}__{out}.pdf"),
               first(work / "pdf" / f"lo__{stem}__{out}.pdf")]
        w = sum(i.width for i in ims) + 20
        h = max(i.height for i in ims) + 24
        sheet = Image.new("RGB", (w, h), (200, 200, 200))
        x = 0
        d = ImageDraw.Draw(sheet)
        for label, im in zip(("source", "ours", "LibreOffice"), ims):
            sheet.paste(im, (x, 24))
            d.text((x + 4, 4), label, fill=(0, 0, 0))
            x += im.width + 10
        sheet.save(dest / f"{stem}__{out}.png")


def cmd_control(a) -> None:
    """Our xlsx and ods from the same workbooks, intact and with merges or widths taken out, scored."""
    from officeport import sheet
    work, folder = Path(a.work), Path(a.set)
    base = work / "control"
    prof = work / "score-profile"
    if not prof.exists():
        shutil.copytree(a.profile, prof)
    files = [m for m in sc.manifest(folder) if m["set"] in sc.LOOK_SETS and m["kind"] in ("xlsx", "ods", "xlsb")]
    made = defaultdict(list)
    for m in files:
        for variant in ("intact", "nomerges", "nowidths"):
            wb = sheet.read(folder / m["file"])
            for s in wb.sheets:
                if variant == "nomerges":
                    s.merges = []
                elif variant == "nowidths":
                    s.col_widths = {}
            for out in ("xlsx", "ods"):
                if out == m["kind"]:
                    continue
                q = base / "stage" / f"{variant}__{m['file'].replace('.', '_')}__{out}.{out}"
                q.parent.mkdir(parents=True, exist_ok=True)
                sheet.write(wb, q)
                made[(m["file"], out)].append((variant, q))
    allq = [q for v in made.values() for _var, q in v]
    sc.lo_convert([q for q in allq if q.suffix == ".ods"], base / "readback", "xlsx", prof)
    sc.lo_convert(allq, base / "pdf", "pdf", prof)
    res = defaultdict(lambda: {"content": [0, 0], "look": [], "lower_content": 0, "lower_look": 0})
    truths = {}
    for m in files:
        truth = truths.get(m["truth"]) or truths.setdefault(m["truth"], sc.view_xlsx(folder / m["truth"]))
        src_pages = sc.pages(work / "pdf" / ("src__" + m["file"].replace(".", "_") + ".pdf"))
        for out in ("xlsx", "ods"):
            if (m["file"], out) not in made:
                continue
            got = {}
            for variant, q in made[(m["file"], out)]:
                view = sc.view_xlsx(q if out == "xlsx" else base / "readback" / (q.stem + ".xlsx"))
                k, n = _sum(sc.score_against(truth, view))
                lk = sc.look(src_pages, sc.pages(base / "pdf" / (q.stem + ".pdf")))[0]
                got[variant] = (k, n, lk)
                res[variant]["content"][0] += k
                res[variant]["content"][1] += n
                res[variant]["look"].append(lk)
            res["nomerges"]["lower_content"] += got["nomerges"][0] < got["intact"][0]
            res["nowidths"]["lower_look"] += got["nowidths"][2] < got["intact"][2] - TIE
            res["count"]["content"][1] += 1
    n = res["count"]["content"][1]
    lines = []
    for variant in ("intact", "nomerges", "nowidths"):
        r = res[variant]
        lines.append(f"- {variant}: content {r['content'][0]}/{r['content'][1]}, look mean "
                     f"{statistics.mean(r['look']):.4f}" + (f"; lower content in {r['lower_content']} of {n} outputs"
                                                           if variant == "nomerges" else "")
                     + (f"; lower look (by more than {TIE}) in {r['lower_look']} of {n} outputs"
                        if variant == "nowidths" else ""))
    (work / "control.json").write_text(json.dumps({"lines": lines}, indent=1), encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report")
    r.add_argument("work")
    r.add_argument("--set", required=True)
    r.add_argument("--out", default="work/m16/results-16d1.md")
    r.add_argument("--compare", default="work/m16/sheets/compare")
    c = sub.add_parser("control")
    c.add_argument("work")
    c.add_argument("--set", required=True)
    c.add_argument("--profile", required=True)
    a = ap.parse_args()
    {"report": cmd_report, "control": cmd_control}[a.cmd](a)


if __name__ == "__main__":
    main()
