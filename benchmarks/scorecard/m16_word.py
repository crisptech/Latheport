"""M16 16c: Word to PDF, officeport against LibreOffice, beside the page scale of officeport's benchmarks (lines, page
breaks, positions, SSIM: officeport/benchmarks/score.py).

  speed  time and memory per document: a fresh process each, the two engines taking turns document by document,
         3 runs; memory is the peak working set of every process of the conversion's tree (officeport's launcher
         and interpreter; LibreOffice's soffice.com and soffice.bin), polled every 20 ms; medians.
  text   the words of Word's PDF found in each engine's PDF (pdfium's text, NFKC, words as runs of letters and
         digits; a bag of words, so order and line breaks don't count), per document.
  look   per-page SSIM (the scale's, over inked parts) of each engine against Word's PDF; the 8 worst pages of
         ours side by side (Word | officeport | LibreOffice) and page 1 of every document on one contact sheet.

python benchmarks/scorecard/m16_word.py speed --corpus <pairs> --out <json> --profile <LibreOffice profile> --work <dir>
python benchmarks/scorecard/m16_word.py text --corpus <pairs> --ours <dir> --lo <dir> --out <json>
python benchmarks/scorecard/m16_word.py look --corpus <pairs> --ours <dir> --lo <dir> --out <dir>

The corpus folders are read only; every output goes to --work / --out. LibreOffice is stopped only by the PID it
was started with (and that process's own tree)."""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter
from pathlib import Path

SOFFICE = Path(r"C:\Program Files\LibreOffice\program\soffice.com")


def pairs(corpus: Path) -> list[dict]:
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    out = []
    for item in manifest:
        name = item["folder"].split("/")[-1]
        out.append({"name": name, "docx": corpus / name / "doc.docx", "ref": corpus / name / "ref.pdf",
                    "pages": item["pdf_pages"]})
    return out


def _run_tree(cmd: list[str], timeout: float = 300) -> tuple[float, int, int]:
    """(seconds, peak bytes summed over the process tree, exit code) of one command."""
    import psutil
    start = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    peaks: dict[int, int] = {}
    root = psutil.Process(proc.pid)
    done = threading.Event()

    def poll():
        while not done.is_set():
            try:
                for p in [root, *root.children(recursive=True)]:
                    try:
                        peaks[p.pid] = max(peaks.get(p.pid, 0), p.memory_info().peak_wset)
                    except psutil.Error:
                        pass
            except psutil.Error:
                pass
            done.wait(0.02)

    watcher = threading.Thread(target=poll, daemon=True)
    watcher.start()
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
        proc.wait()
        code = -1
    seconds = time.perf_counter() - start
    done.set()
    watcher.join()
    return seconds, sum(peaks.values()), code


def speed(args) -> int:
    work = Path(args.work)
    (work / "_lo").mkdir(parents=True, exist_ok=True)
    rows = []
    for pair in pairs(Path(args.corpus)):
        times: dict = {"ours": [], "libreoffice": []}
        mem: dict = {"ours": [], "libreoffice": []}
        for _run in range(args.runs):
            for engine in ("ours", "libreoffice"):
                if engine == "ours":
                    target = work / "ours.pdf"
                    target.unlink(missing_ok=True)
                    cmd = [sys.executable, "-I", "-m", "officeport", str(pair["docx"]), str(target)]
                else:
                    for old in (work / "_lo").glob("*.pdf"):
                        old.unlink()
                    target = work / "_lo" / "doc.pdf"
                    cmd = [str(SOFFICE), "--headless", "--norestore", "--nolockcheck", "--nodefault",
                           f"-env:UserInstallation={Path(args.profile).as_uri()}", "--convert-to", "pdf",
                           "--outdir", str(work / "_lo"), str(pair["docx"])]
                seconds, peak, code = _run_tree(cmd)
                if code == 0 and target.exists():
                    times[engine].append(seconds)
                    mem[engine].append(peak)
                time.sleep(0.3)  # a pause between processes keeps the load moderate
        row = {"name": pair["name"]}
        for engine, took in times.items():
            row[engine + "_seconds"] = round(statistics.median(took), 3) if took else None
            row[engine + "_mb"] = round(statistics.median(mem[engine]) / 2**20, 1) if mem[engine] else None
            row[engine + "_runs"] = len(took)
        rows.append(row)
        print(json.dumps(row), flush=True)
    both = [r for r in rows if r["ours_seconds"] and r["libreoffice_seconds"]]
    summary = {
        "documents": len(rows), "compared": len(both),
        "median_seconds": {e: round(statistics.median(r[e + "_seconds"] for r in both), 3) for e in ("ours", "libreoffice")},
        "median_mb": {e: round(statistics.median(r[e + "_mb"] for r in both), 1) for e in ("ours", "libreoffice")},
        "ours_faster_in": sum(r["ours_seconds"] < r["libreoffice_seconds"] for r in both),
        "ours_less_memory_in": sum(r["ours_mb"] < r["libreoffice_mb"] for r in both),
        "libreoffice_failed": [r["name"] for r in rows if not r["libreoffice_runs"]],
        "ours_failed": [r["name"] for r in rows if not r["ours_runs"]],
    }
    Path(args.out).write_text(json.dumps({"method": __doc__.split("\n\n")[1], "summary": summary, "documents": rows},
                                         indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


# Chinese and Japanese are written without spaces: each of their characters counts as a word (a run of them would be
# a whole line, cut wherever the line breaks)
_WORD = re.compile(r"[぀-ヿ㐀-鿿豈-﫿]|[^\W぀-ヿ㐀-鿿豈-﫿]+")


def words(pdf: Path) -> Counter:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf))
    out: Counter = Counter()
    for page in doc:
        text = page.get_textpage().get_text_range()
        out.update(w.casefold() for w in _WORD.findall(unicodedata.normalize("NFKC", text)))
        page.close()
    doc.close()
    return out


def text(args) -> int:
    rows = []
    for pair in pairs(Path(args.corpus)):
        ref = words(pair["ref"])
        total = sum(ref.values())
        row = {"name": pair["name"], "word_words": total}
        for engine, folder in (("ours", args.ours), ("libreoffice", args.lo)):
            pdf = Path(folder) / (pair["name"] + ".pdf")
            if not pdf.exists():
                row[engine] = None
                continue
            got = words(pdf)
            row[engine] = round(100 * sum((ref & got).values()) / total, 1) if total else None
            row[engine + "_extra"] = sum((got - ref).values())
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    both = [r for r in rows if r["ours"] is not None and r["libreoffice"] is not None]
    summary = {"documents": len(rows), "compared": len(both),
               "mean_percent": {e: round(statistics.mean(r[e] for r in both), 1) for e in ("ours", "libreoffice")},
               "all_words_percent": {e: round(100 * sum(r[e] * r["word_words"] for r in both)
                                              / 100 / sum(r["word_words"] for r in both), 1) for e in ("ours", "libreoffice")},
               "ours_better": sum(r["ours"] > r["libreoffice"] for r in both),
               "tie": sum(r["ours"] == r["libreoffice"] for r in both),
               "ours_worse": sum(r["ours"] < r["libreoffice"] for r in both)}
    Path(args.out).write_text(json.dumps({"summary": summary, "documents": rows}, indent=1, ensure_ascii=False),
                              encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


def look(args) -> int:
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw
    sys.path.insert(0, str(Path(args.scale)))
    from scoring import extract, ssim

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    pages = []
    firsts = []
    for pair in pairs(Path(args.corpus)):
        ref = extract(pair["ref"])
        ours_pdf, lo_pdf = Path(args.ours) / (pair["name"] + ".pdf"), Path(args.lo) / (pair["name"] + ".pdf")
        ours = extract(ours_pdf) if ours_pdf.exists() else None
        for p, a in enumerate(ref.pictures):
            score = 0.0
            if ours is not None and p < len(ours.pictures):
                b = ours.pictures[p].astype(np.float32)
                if b.shape != a.shape:
                    canvas = np.full(a.shape, 255.0, dtype=np.float32)
                    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
                    canvas[:h, :w] = b[:h, :w]
                    b = canvas
                score = ssim(a.astype(np.float32), b)[0]
            pages.append((score, pair["name"], p))
        firsts.append((pair["name"], pair["ref"], ours_pdf, lo_pdf))

    def render(pdf: Path, p: int, scale: float) -> Image.Image:
        if not pdf.exists():
            return Image.new("RGB", (int(612 * scale), int(792 * scale)), (235, 235, 235))
        doc = pdfium.PdfDocument(str(pdf))
        if p >= len(doc):
            img = Image.new("RGB", (int(612 * scale), int(792 * scale)), (235, 235, 235))
        else:
            img = doc[p].render(scale=scale).to_pil().convert("RGB")
        doc.close()
        return img

    def row(images: list, labels: list) -> Image.Image:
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

    pages.sort()
    worst = []
    corpus = Path(args.corpus)
    for score, name, p in pages[:8]:
        img = row([render(corpus / name / "ref.pdf", p, 1.5), render(Path(args.ours) / (name + ".pdf"), p, 1.5),
                   render(Path(args.lo) / (name + ".pdf"), p, 1.5)],
                  [f"Word: {name} page {p + 1}", f"officeport (SSIM {score:.3f})", "LibreOffice"])
        file = out / f"worst-{len(worst) + 1}-{name[:3]}-p{p + 1}.png"
        img.save(file)
        worst.append({"file": file.name, "document": name, "page": p + 1, "ssim": round(score, 3)})
    tiles = []
    for name, ref, ours_pdf, lo_pdf in firsts:
        tiles.append(row([render(ref, 0, 0.3), render(ours_pdf, 0, 0.3), render(lo_pdf, 0, 0.3)],
                         [name[:3] + " Word", "officeport", "LibreOffice"]))
    cols = 3
    tw, th = max(t.width for t in tiles), max(t.height for t in tiles)
    sheet = Image.new("RGB", (cols * (tw + 16), -(-len(tiles) // cols) * (th + 16)), (60, 60, 60))
    for k, t in enumerate(tiles):
        sheet.paste(t, ((k % cols) * (tw + 16), (k // cols) * (th + 16)))
    sheet.save(out / "page1-contact-sheet.png")
    (out / "worst-pages.json").write_text(json.dumps(worst, indent=1), encoding="utf-8")
    print(json.dumps(worst, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=("speed", "text", "look"))
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--work")
    ap.add_argument("--profile")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--ours")
    ap.add_argument("--lo")
    ap.add_argument("--scale", default=str(Path(__file__).resolve().parents[3] / "officeport" / "benchmarks"))
    args = ap.parse_args()
    return {"speed": speed, "text": text, "look": look}[args.what](args)


if __name__ == "__main__":
    sys.exit(main())
