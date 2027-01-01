"""M16 16e: presentations drawn by officeport against PowerPoint's own PDFs, with LibreOffice beside them.

Commands (run with the repo's venv; officeport's benchmarks folder is put on the path for its scoring.py):

  pages  OURS_DIR LO_DIR CORPUS OUT_JSON        page SSIM (scoring.ssim over the inked parts, PDFium at 36 dpi) of
                                               every slide, ours and LibreOffice's against PowerPoint's
  look   PAGES_JSON CORPUS OURS_DIR LO_DIR OUT  the 8 worst slides (by our SSIM) side by side, PowerPoint | officeport |
                                               LibreOffice, and a slide-1 contact sheet of every deck
  words  OURS_DIR LO_DIR CORPUS OUT_JSON        PowerPoint's words found in each PDF's text layer (a bag of words)
  measure CORPUS WORK OUT_JSON [RUNS]           time and memory of each deck to PDF, officeport (Latheport's
                                               slides.slides_to_pdf) and LibreOffice (lo_baseline.soffice_convert, its
                                               profile under WORK), each run a process of its own, the two taking
                                               turns (the first one alternating between runs); medians of RUNS (3).
                                               Memory is the peak working set of every process of the run's tree
                                               summed (the venv's python.exe launcher, the python it starts, and
                                               LibreOffice's soffice.com and soffice.bin), sampled every 20 ms

The corpus folder holds one folder per deck with deck.pptx and ref.pdf and a manifest.json (work/office-corpus/pptx
and pptx-heldout). M16_SLIDES_DOC names another source in each folder (deck.odp: work/m16/slidekinds, 16e-2). No rule is tuned on the held-out folder: it is scored at the start and at the end only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT.parent / "officeport" / "benchmarks"))

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageDraw
from scoring import render, ssim

SOURCE = os.environ.get("M16_SLIDES_DOC") or "deck.pptx"


def decks(corpus: Path) -> list[str]:
    """Deck folders to score; entries marked "dropped" in the manifest are left out."""
    items = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    return [item["folder"].split("/")[-1] for item in items if not item.get("dropped")]


def _pictures(path: Path) -> list:
    if not path.exists():
        return []
    doc = pdfium.PdfDocument(str(path))
    out = [render(doc[k]) for k in range(len(doc))]
    doc.close()
    return out


def pages(ours: Path, lo: Path, corpus: Path, out: Path) -> None:
    rows = []
    for name in decks(corpus):
        ref = _pictures(corpus / name / "ref.pdf")
        cands = {"ours": _pictures(ours / f"{name}.pdf"), "libreoffice": _pictures(lo / f"{name}.pdf")}
        for k, r in enumerate(ref):
            row = {"deck": name, "slide": k + 1}
            for engine, pics in cands.items():
                if k < len(pics):
                    h, w = max(r.shape[0], pics[k].shape[0]), max(r.shape[1], pics[k].shape[1])
                    a = np.full((h, w), 255.0, np.float32)
                    b = np.full((h, w), 255.0, np.float32)
                    a[:r.shape[0], :r.shape[1]] = r
                    b[:pics[k].shape[0], :pics[k].shape[1]] = pics[k]
                    row[engine] = round(ssim(a, b)[0], 4)
                else:
                    row[engine] = 0.0
            rows.append(row)
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    for engine in ("ours", "libreoffice"):
        values = [r[engine] for r in rows]
        print(engine, "slides", len(values), "mean", round(sum(values) / len(values), 4) if values else None)


def _image(path: Path, k: int, width: int = 560) -> Image.Image:
    try:
        doc = pdfium.PdfDocument(str(path))
        if k < len(doc):
            page = doc[k]
            img = page.render(scale=width / page.get_width()).to_pil().convert("RGB")
        else:
            img = Image.new("RGB", (width, width * 3 // 4), "white")
        doc.close()
        return img
    except Exception:  # noqa: BLE001 - a missing or unreadable PDF shows as an empty panel
        return Image.new("RGB", (width, width * 3 // 4), (235, 235, 235))


def _row(images: list, labels: list) -> Image.Image:
    h = max(i.height for i in images) + 18
    sheet = Image.new("RGB", (sum(i.width for i in images) + 6 * (len(images) - 1), h), (90, 90, 90))
    draw = ImageDraw.Draw(sheet)
    x = 0
    for img, label in zip(images, labels, strict=True):
        sheet.paste(img, (x, 18))
        draw.text((x + 4, 3), label, fill="white")
        x += img.width + 6
    return sheet


def look(pages_json: Path, corpus: Path, ours: Path, lo: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rows = json.loads(pages_json.read_text(encoding="utf-8"))
    worst = sorted(rows, key=lambda r: r["ours"])[:8]
    for n, r in enumerate(worst, 1):
        k = r["slide"] - 1
        imgs = [_image(corpus / r["deck"] / "ref.pdf", k), _image(ours / f"{r['deck']}.pdf", k), _image(lo / f"{r['deck']}.pdf", k)]
        _row(imgs, [f"PowerPoint  {r['deck']} slide {r['slide']}", f"officeport  SSIM {r['ours']}",
                    f"LibreOffice  SSIM {r['libreoffice']}"]).save(out / f"worst-{n}.png")
    (out / "worst.json").write_text(json.dumps(worst, indent=1), encoding="utf-8")
    strips = []
    for name in decks(corpus):
        imgs = [_image(corpus / name / "ref.pdf", 0, 300), _image(ours / f"{name}.pdf", 0, 300), _image(lo / f"{name}.pdf", 0, 300)]
        strips.append(_row(imgs, [f"PowerPoint {name}", "officeport", "LibreOffice"]))
    cols = 2
    rows_n = (len(strips) + cols - 1) // cols
    w = max(s.width for s in strips)
    h = max(s.height for s in strips)
    sheet = Image.new("RGB", (cols * w + 10, rows_n * (h + 6)), (60, 60, 60))
    for i, s in enumerate(strips):
        sheet.paste(s, ((i % cols) * (w + 10), (i // cols) * (h + 6)))
    sheet.save(out / "slide1-contact-sheet.png")
    print("worst", [(r["deck"], r["slide"], r["ours"], r["libreoffice"]) for r in worst])


def _words(path: Path) -> Counter:
    if not path.exists():
        return Counter()
    doc = pdfium.PdfDocument(str(path))
    text = []
    for k in range(len(doc)):
        tp = doc[k].get_textpage()
        text.append(tp.get_text_bounded())
        tp.close()
    doc.close()
    folded = unicodedata.normalize("NFKC", " ".join(text)).lower()
    return Counter(w for w in re.findall(r"\w+", folded) if len(w) > 1)


def words(ours: Path, lo: Path, corpus: Path, out: Path) -> None:
    rows = []
    for name in decks(corpus):
        ref = _words(corpus / name / "ref.pdf")
        total = sum(ref.values())
        row = {"deck": name, "words": total}
        for engine, folder in (("ours", ours), ("libreoffice", lo)):
            got = _words(folder / f"{name}.pdf")
            row[engine] = round(100 * sum(min(c, got[w]) for w, c in ref.items()) / total, 2) if total else None
        rows.append(row)
    summary = {}
    for engine in ("ours", "libreoffice"):
        vals = [r[engine] for r in rows if r[engine] is not None]
        summary[engine] = round(sum(vals) / len(vals), 2) if vals else None
    better = sum(1 for r in rows if r["ours"] is not None and r["libreoffice"] is not None and r["ours"] > r["libreoffice"])
    worse = sum(1 for r in rows if r["ours"] is not None and r["libreoffice"] is not None and r["ours"] < r["libreoffice"])
    summary["ours_better_equal_worse"] = [better, len(rows) - better - worse, worse]
    out.write_text(json.dumps({"summary": summary, "decks": rows}, indent=1), encoding="utf-8")
    print(summary)


def _one(side: str, src: str, dst: str) -> None:
    """In a process of its own: one conversion, timed."""
    import time
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "benchmarks" / "scorecard"))
    import lo_baseline

    from latheport.converters import slides
    t = time.perf_counter()
    err = None
    try:
        if side == "ours":
            slides.slides_to_pdf(Path(src), Path(dst), Path(src).suffix.lstrip(".").lower(), "pdf")
        else:
            lo_baseline.soffice_convert(Path(src), Path(dst), "pdf")
    except Exception as exc:  # noqa: BLE001 - a failure is a row
        err = f"{type(exc).__name__}: {exc}"[:300]
    print("RESULT " + json.dumps({"seconds": time.perf_counter() - t, "error": err}), flush=True)


def _run(side: str, src: Path, dst: Path, env: dict) -> dict:
    import subprocess
    import time

    import psutil
    p = subprocess.Popen([sys.executable, "-I", __file__, "_one", side, str(src), str(dst)], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    root = psutil.Process(p.pid)
    peak: dict[int, int] = {}
    while p.poll() is None:
        try:
            for proc in [root, *root.children(recursive=True)]:
                try:
                    peak[proc.pid] = max(peak.get(proc.pid, 0), proc.memory_info().peak_wset)
                except psutil.Error:
                    pass
        except psutil.Error:
            pass
        time.sleep(0.02)
    stdout, stderr = p.communicate()
    line = next((x for x in stdout.splitlines() if x.startswith("RESULT ")), None)
    if line is None:
        return {"seconds": None, "mb": None, "error": f"worker failed: {stderr.strip()[-300:]}"}
    r = json.loads(line[7:])
    r["mb"] = sum(peak.values()) / 2**20
    r["processes"] = len(peak)
    return r


def measure(corpus: Path, work: Path, out: Path, runs: Path | None = None) -> None:
    import os
    import statistics
    n = int(str(runs)) if runs else 3
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, LOCALAPPDATA=str(work / "localappdata"))
    rows = []
    for name in decks(corpus):
        src = corpus / name / SOURCE
        got: dict = {"ours": [], "lo": []}
        for k in range(n):
            order = ("ours", "lo") if k % 2 == 0 else ("lo", "ours")
            for side in order:
                dst = work / f"{name}-{side}.pdf"
                dst.unlink(missing_ok=True)
                got[side].append(_run(side, src, dst, env))
                dst.unlink(missing_ok=True)
        row = {"deck": name}
        for side, rs in got.items():
            ok = [r for r in rs if r["seconds"] is not None and not r.get("error")]
            row[side] = {"seconds": round(statistics.median(r["seconds"] for r in ok), 3) if ok else None,
                         "mb": round(statistics.median(r["mb"] for r in ok), 1) if ok else None,
                         "errors": [r.get("error") for r in rs if r.get("error")]}
        rows.append(row)
        print(name, row["ours"], row["lo"], flush=True)
    ok = [r for r in rows if r["ours"]["seconds"] is not None and r["lo"]["seconds"] is not None]
    summary = {"decks": len(rows), "measured": len(ok), "runs": n}
    for side in ("ours", "lo"):
        summary[side] = {"seconds_median": round(statistics.median(r[side]["seconds"] for r in ok), 3),
                         "seconds_total": round(sum(r[side]["seconds"] for r in ok), 1),
                         "mb_median": round(statistics.median(r[side]["mb"] for r in ok), 1),
                         "mb_max": round(max(r[side]["mb"] for r in ok), 1)}
    summary["ours_faster"] = sum(1 for r in ok if r["ours"]["seconds"] < r["lo"]["seconds"])
    summary["ours_smaller"] = sum(1 for r in ok if r["ours"]["mb"] < r["lo"]["mb"])
    out.write_text(json.dumps({"summary": summary, "decks": rows}, indent=1), encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    if sys.argv[1] == "_one":
        _one(*sys.argv[2:5])
        sys.exit(0)
    cmd, args = sys.argv[1], [Path(a) for a in sys.argv[2:]]
    {"pages": pages, "look": look, "words": words, "measure": measure}[cmd](*args)
