"""M16 16c-2: OpenDocument text and RTF to PDF through officeport, and .docm / .dotx to .docx as a package rewrite.

The sources are made by LibreOffice from copies of the Word corpus (.odt, .rtf) and by changing the package's content
type (.docm with a small macro-project part that holds no code, .dotx): work/m16/wordkinds/<part>/<name>/doc.<kind>,
beside Word's own PDF of the document each came from (ref.pdf).

  repack  .docm and .dotx -> .docx through officeport.repack: every part of the output compared byte for byte with
          the source's (only the parts the rewrite names may differ: the macro parts left out, the main part's
          relationships and [Content_Types].xml), with a control (a rewrite that changes one run of text must be
          caught); the output opened by officeport and by LibreOffice, and its pages drawn by each against the
          source's own pages drawn by the same engine (PDFium pictures at 50 dpi, every pixel); time against
          LibreOffice's --convert-to docx.
  speed   time and memory per document of officeport and LibreOffice on doc.<kind> (m16_word.py's method)
  text    Word's words found in each engine's PDF (m16_word.py's method)
  look    the 8 worst pages and a page-1 contact sheet (m16_word.py's method)

python benchmarks/scorecard/m16_wordkinds.py repack --corpus <part> --out <json> --work <dir> --profile <LibreOffice profile>
python benchmarks/scorecard/m16_wordkinds.py speed|text|look --kind odt|rtf --corpus <part> ... (as m16_word.py)

The corpus folders are read only; every output goes to --work / --out. LibreOffice is stopped only by the PID it
was started with (and that process's own tree)."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m16_word

SOFFICE = m16_word.SOFFICE
ALLOWED = {"[Content_Types].xml", "word/_rels/document.xml.rels"}


def pairs(corpus: Path, kind: str) -> list[dict]:
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    return [{"name": item["folder"], "docx": corpus / item["folder"] / f"doc.{kind}",
             "ref": corpus / item["folder"] / "ref.pdf", "pages": item["pdf_pages"]} for item in manifest]


def parts(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        return {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}


def compare_parts(src: Path, out: Path, report: dict) -> dict:
    """Every part of `out` against the source's: equal, changed (named by the rewrite) or missing (left out)."""
    a, b = parts(src), parts(out)
    changed = sorted(n for n in b if n in a and a[n] != b[n])
    added = sorted(n for n in b if n not in a)
    left_out = sorted(n for n in a if n not in b)
    unexplained = [n for n in changed if n not in set(report["changed"]) | ALLOWED] + added + \
                  [n for n in left_out if n not in set(report["removed"])]
    return {"parts": len(a), "equal": sum(1 for n in b if n in a and a[n] == b[n]), "changed": changed,
            "left_out": left_out, "added": added, "unexplained": unexplained, "ok": not unexplained}


def lo_convert(src: Path, fmt: str, outdir: Path, profile: str) -> tuple[Path | None, float]:
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.iterdir():
        old.unlink()
    cmd = [str(SOFFICE), "--headless", "--norestore", "--nolockcheck", "--nodefault",
           f"-env:UserInstallation={Path(profile).as_uri()}", "--convert-to", fmt, "--outdir", str(outdir), str(src)]
    start = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        proc.wait(timeout=300)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
        proc.wait()
    took = time.perf_counter() - start
    made = [p for p in outdir.iterdir() if p.suffix.lower() == "." + fmt]
    return (made[0] if made else None), took


def pictures(pdf: Path) -> list[str]:
    """A digest of every page drawn by PDFium at 50 dpi: equal digests are equal pixels."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf))
    out = []
    for page in doc:
        img = page.render(scale=50 / 72).to_pil().convert("RGB")
        out.append(hashlib.sha256(img.tobytes()).hexdigest()[:16])
        page.close()
    doc.close()
    return out


def changed_copy(src: Path, dst: Path) -> None:
    """The control: a rewrite that changes one run of text in the main part (one letter of the first w:t)."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == "word/document.xml":
                at = data.find(b"<w:t")
                at = data.find(b">", at) + 1
                data = data[:at] + (b"Y" if data[at:at + 1] != b"Y" else b"Z") + data[at + 1:]
            zout.writestr(info, data)


def repack(args) -> int:
    import officeport
    from officeport import repack as rp
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    rows = []
    for kind in ("docm", "dotx"):
        for pair in pairs(Path(args.corpus), kind):
            src = pair["docx"]
            out = work / f"{pair['name'][:3]}-{kind}.docx"
            start = time.perf_counter()
            report = rp.to_docx(src, out)
            ours_s = time.perf_counter() - start
            row = {"name": pair["name"], "kind": kind, "report": report, "seconds": round(ours_s, 4),
                   "parts": compare_parts(src, out, report)}
            # the control: the same check must catch a changed run of text
            control = work / "control.docx"
            changed_copy(out, control)
            row["control_caught"] = not compare_parts(src, control, report)["ok"]
            # pages: officeport draws the output and the source alike
            ours_src, ours_out = work / "op-src.pdf", work / "op-out.pdf"
            officeport.convert(src, ours_src)
            officeport.convert(out, ours_out)
            row["officeport_pages_equal"] = pictures(ours_src) == pictures(ours_out)
            row["officeport_pages"] = len(pictures(ours_out))
            if args.profile and (args.lo_limit == 0 or len([r for r in rows if r["kind"] == kind]) < args.lo_limit):
                lo_src, _t_src = lo_convert(src, "pdf", work / "_lo1", args.profile)
                time.sleep(0.3)
                lo_out, _t = lo_convert(out, "pdf", work / "_lo2", args.profile)
                time.sleep(0.3)
                row["libreoffice_opens"] = lo_out is not None
                row["libreoffice_pages_equal"] = bool(lo_src and lo_out and pictures(lo_src) == pictures(lo_out))
                lo_docx, lo_s = lo_convert(src, "docx", work / "_lo3", args.profile)
                time.sleep(0.3)
                row["libreoffice_seconds"] = round(lo_s, 3) if lo_docx else None
            rows.append(row)
            print(json.dumps({k: v for k, v in row.items() if k != "report"}), flush=True)
    summary = {
        "files": len(rows),
        "parts_compared": sum(r["parts"]["parts"] for r in rows),
        "parts_equal": sum(r["parts"]["equal"] for r in rows),
        "unexplained_differences": sum(len(r["parts"]["unexplained"]) for r in rows),
        "controls_caught": sum(r["control_caught"] for r in rows),
        "officeport_pages_equal": sum(r["officeport_pages_equal"] for r in rows),
        "libreoffice_checked": sum(1 for r in rows if "libreoffice_opens" in r),
        "libreoffice_opens": sum(1 for r in rows if r.get("libreoffice_opens")),
        "libreoffice_pages_equal": sum(1 for r in rows if r.get("libreoffice_pages_equal")),
        "median_seconds": {"officeport": round(statistics.median(r["seconds"] for r in rows), 4),
                           "libreoffice": round(statistics.median(r["libreoffice_seconds"] for r in rows
                                                                  if r.get("libreoffice_seconds")), 3)
                           if any(r.get("libreoffice_seconds") for r in rows) else None},
    }
    Path(args.out).write_text(json.dumps({"method": __doc__.split("\n\n")[1], "summary": summary, "documents": rows},
                                         indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=("repack", "speed", "text", "look"))
    ap.add_argument("--kind", default="odt")
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--work")
    ap.add_argument("--profile")
    ap.add_argument("--lo-limit", type=int, default=0)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--ours")
    ap.add_argument("--lo")
    ap.add_argument("--scale", default=str(Path(__file__).resolve().parents[3] / "officeport" / "benchmarks"))
    args = ap.parse_args()
    if args.what == "repack":
        return repack(args)
    kind = args.kind
    m16_word.pairs = lambda corpus: pairs(corpus, kind)  # the same methods, on doc.<kind>
    return {"speed": m16_word.speed, "text": m16_word.text, "look": m16_word.look}[args.what](args)


if __name__ == "__main__":
    sys.exit(main())
