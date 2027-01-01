"""M16 16b: Windows metafiles (EMF, EMF+, WMF) to PNG, SVG and PDF, bookport against LibreOffice, both against
Windows' own drawing.

    python benchmarks/scorecard/m16_meta.py run <work dir> --set work/m16/metafiles --profile <LibreOffice profile>
                                            [--runs 3] [--budget seconds]
    python benchmarks/scorecard/m16_meta.py score <work dir> --set work/m16/metafiles [--out work/m16/results-16b.md]

run: each conversion goes through pipeline.convert in a process of its own, "ours" as Latheport is now and "lo" with
the bookport metafile step taken out of the registry (the routes Latheport took before: LibreOffice as documents.py
runs it, its profile a copy of --profile under the work dir's LOCALAPPDATA). The two take turns, the first one
alternating between runs; the first run's outputs are kept. Resumable (results.jsonl).

  time     the pipeline.convert call, median of the runs
  memory   the worker's peak working set plus the peak of each process it started (LibreOffice), median of the runs

score: the reference is Windows' drawing (m16_winapi.reference: PlayEnhMetaFile, GDI+ for files with EMF+ records,
PlayMetaFile for WMF) at a long side of 640 pixels. Each output is brought to that picture and compared (SSIM on
grey, Gaussian window 1.5):
  png  the PNG, resized (LANCZOS);
  pdf  the PDF drawn by PDFium at that size;
  svg  the SVG drawn by headless Edge at that size.
LibreOffice puts the picture on a Letter page (centred, shrunk to fit inside 1 cm margins when larger): its outputs
are cut to that box first, which is in its favour (the page around the picture is left out of the comparison).
  text     the words each file draws (manifest.json) found in the PDF's text (PDFium) and in the SVG's text elements
  control  our PDF drawn with the mapping and world transforms ignored must score clearly lower"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

OUTS = ["png", "svg", "pdf"]
SIZE = 640
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
MARGIN = 72 / 2.54  # LibreOffice's page margins, 1 cm


# ---- one conversion, in its own process

def worker(side: str, src: str, dst: str, out: str) -> None:
    import psutil

    from latheport import pipeline, registry
    from latheport.detect import detect
    registry._ensure_loaded()
    if side == "lo":
        for k in list(registry._edges):
            registry._edges[k] = [e for e in registry._edges[k] if e.func.__name__ != "metafile_convert"]
    registry._route_cache.clear()
    route = registry.find_route(detect(Path(src)), dst)
    me = psutil.Process()
    base = me.memory_info().rss
    t = time.perf_counter()
    err = None
    try:
        written = str(pipeline.convert(src, dst, out))
    except Exception as exc:  # noqa: BLE001 - a failure is a row
        written, err = None, f"{type(exc).__name__}: {exc}"[:400]
    took = time.perf_counter() - t
    print("RESULT " + json.dumps({"seconds": took, "steps": [e.func.__name__ for e in route.edges], "written": written,
                                  "error": err, "base": base, "peak": me.memory_info().peak_wset}), flush=True)


def run_one(side: str, src: Path, dst: str, out: Path, env: dict) -> dict:
    import psutil
    out.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-I", __file__, "one", side, str(src), dst, str(out)]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         errors="replace", env=env, cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc = psutil.Process(p.pid)
    child_peak: dict[int, int] = {}
    deadline = time.monotonic() + 300
    while p.poll() is None:
        try:
            for c in proc.children(recursive=True):
                try:
                    child_peak[c.pid] = max(child_peak.get(c.pid, 0), c.memory_info().peak_wset)
                except psutil.Error:
                    pass
        except psutil.Error:
            pass
        if time.monotonic() > deadline:
            for c in proc.children(recursive=True):  # only what this run started, by its own PID
                c.kill()
            p.kill()
            break
        time.sleep(0.02)
    stdout, stderr = p.communicate()
    line = next((x for x in stdout.splitlines() if x.startswith("RESULT ")), None)
    if line is None:
        return {"error": f"worker failed: {stderr.strip()[-400:]}", "seconds": None}
    r = json.loads(line[7:])
    r["children_peak"] = sum(child_peak.values())
    r["mem_mb"] = (r["peak"] + r["children_peak"]) / 2**20
    return r


def files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in (".emf", ".wmf"))


def cmd_run(a) -> None:
    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    lad = work / "localappdata"
    prof = lad / "Latheport" / "libreoffice-profile"
    if not prof.exists():
        shutil.copytree(a.profile, prof)
    env = dict(os.environ, LOCALAPPDATA=str(lad))
    log = work / "results.jsonl"
    done = set()
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            done.add((r["file"], r["out"], r["run"], r["side"]))
    start = time.monotonic()
    for run in range(a.runs):
        for i, src in enumerate(files(Path(a.set))):
            for out in OUTS:
                sides = ["ours", "lo"] if (run + i) % 2 == 0 else ["lo", "ours"]
                for side in sides:
                    if (src.name, out, run, side) in done:
                        continue
                    if a.budget and time.monotonic() - start > a.budget:
                        print("budget used; run again to go on")
                        return
                    dest = work / side / f"run{run}" / src.stem / out
                    if dest.exists():
                        shutil.rmtree(dest)
                    r = run_one(side, src, out, dest, env)
                    r.update(file=src.name, out=out, run=run, side=side)
                    with log.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(r) + "\n")
                    print(f"{run} {side:4} {out} {src.name}: {r.get('seconds')} {r.get('error') or ''}"[:200], flush=True)


# ---- scoring

def ssim(a, b) -> float:
    import numpy as np
    from scipy.ndimage import gaussian_filter
    a = np.asarray(a.convert("L"), float)
    b = np.asarray(b.convert("L"), float)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu1, mu2 = gaussian_filter(a, 1.5), gaussian_filter(b, 1.5)
    s11 = gaussian_filter(a * a, 1.5) - mu1 ** 2
    s22 = gaussian_filter(b * b, 1.5) - mu2 ** 2
    s12 = gaussian_filter(a * b, 1.5) - mu1 * mu2
    m = ((2 * mu1 * mu2 + c1) * (2 * s12 + c2)) / ((mu1 ** 2 + mu2 ** 2 + c1) * (s11 + s22 + c2))
    return float(m.mean())


def on_white(img):
    from PIL import Image
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    return img.convert("RGB")


def natural_size(src: Path) -> tuple[float, float] | None:
    """The picture's size in points (None: a WMF with no placeable header, whose size LibreOffice decides)."""
    from bookport.metafile import emf, wmf
    data = src.read_bytes()
    if src.suffix.lower() == ".emf":
        l, t, r, b = emf.header(data)["frame_mm"]
        return (r - l) * 72 / 25.4, (b - t) * 72 / 25.4
    box, inch, _start = wmf.box(data)
    if not inch:
        return None
    return abs(box[2] - box[0]) / inch * 72, abs(box[3] - box[1]) / inch * 72


def lo_box(src: Path, page: tuple[float, float], aspect: float) -> tuple[float, float, float, float]:
    """Where LibreOffice puts the picture on its page (points from the top left): centred, shrunk to fit inside its
    margins when larger."""
    pw, ph = page
    nat = natural_size(src)
    aw, ah = pw - 2 * MARGIN, ph - 2 * MARGIN
    if nat is None:
        nat = (aw * 10, aw * 10 / aspect)
    w, h = nat
    if w > aw or h > ah:
        k = min(aw / w, ah / h)
        w, h = w * k, h * k
    x, y = (pw - w) / 2, (ph - h) / 2
    return x, y, x + w, y + h


def pdf_page(path: Path, size, box=None):
    """The PDF's first page drawn at size (or the box of it, in points, drawn at size)."""
    import pypdfium2 as pdfium
    from PIL import Image
    doc = pdfium.PdfDocument(str(path))
    try:
        page = doc[0]
        w, _h = page.get_size()
        if box is None:
            img = page.render(scale=size[0] / w, fill_color=(255, 255, 255, 255)).to_pil().convert("RGB")
            return img.resize(size, Image.LANCZOS) if img.size != size else img
        k = size[0] / (box[2] - box[0])
        img = page.render(scale=k, fill_color=(255, 255, 255, 255)).to_pil().convert("RGB")
        crop = img.crop((round(box[0] * k), round(box[1] * k), round(box[2] * k), round(box[3] * k)))
        return crop.resize(size, Image.LANCZOS) if crop.size != size else crop
    finally:
        doc.close()


def pdf_text(path: Path) -> str:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(path))
    try:
        tp = doc[0].get_textpage()
        return tp.get_text_range()
    finally:
        doc.close()


def svg_text(path: Path) -> str:
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return ""
    parts = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == "text":
            parts.append("".join(el.itertext()))
    return " ".join(parts)


def svg_size(path: Path) -> tuple[float, float]:
    """The SVG's width and height in points."""
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()

    def pt(v: str) -> float:
        m = re.match(r"([0-9.]+)\s*(pt|mm|cm|in|px)?", v or "")
        n, unit = float(m.group(1)), m.group(2) or "px"
        return n * {"pt": 1, "mm": 72 / 25.4, "cm": 72 / 2.54, "in": 72, "px": 0.75}[unit]

    return pt(root.get("width")), pt(root.get("height"))


def edge_shot(svg: Path, size, work: Path, box=None):
    """The SVG as headless Edge draws it at size (or the box of it, in points, at size)."""
    from PIL import Image
    shots = work / "_edge"
    shots.mkdir(exist_ok=True)
    w_pt, h_pt = svg_size(svg)
    if box is None:
        k = size[0] / w_pt
    else:
        k = size[0] / (box[2] - box[0])
    full = (max(1, round(w_pt * k)), max(1, round(h_pt * k)))
    copy = shots / ("s" + svg.suffix)
    shutil.copyfile(svg, copy)
    html = shots / "page.html"
    html.write_text(f'<!DOCTYPE html><html><body style="margin:0;background:#fff"><img src="{copy.name}" '
                    f'style="display:block;width:{full[0]}px;height:{full[1]}px"></body></html>', encoding="utf-8")
    png = shots / "shot.png"
    png.unlink(missing_ok=True)
    subprocess.run([EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                    f"--user-data-dir={shots / 'profile'}", f"--screenshot={png}", f"--window-size={full[0]},{full[1]}",
                    "--default-background-color=ffffffff", html.as_uri()], capture_output=True, timeout=120, check=False)
    for _ in range(150):
        if png.exists() and png.stat().st_size:
            break
        time.sleep(0.1)
    time.sleep(0.2)
    img = Image.open(png).convert("RGB")
    if box is not None:
        img = img.crop((round(box[0] * k), round(box[1] * k), round(box[2] * k), round(box[3] * k)))
    return img.resize(size, Image.LANCZOS) if img.size != size else img


def picture(side: str, out: str, path: Path, src: Path, size, work: Path):
    """An output brought to the reference picture's size."""
    from PIL import Image
    aspect = size[0] / size[1]
    if out == "png":
        img = on_white(Image.open(path))
        if side == "lo":
            dpi = img.info.get("dpi", (96, 96))[0] or 96
            page = (img.width * 72 / dpi, img.height * 72 / dpi)
            b = lo_box(src, page, aspect)
            k = dpi / 72
            img = img.crop((round(b[0] * k), round(b[1] * k), round(b[2] * k), round(b[3] * k)))
        return img.resize(size, Image.LANCZOS) if img.size != size else img
    if out == "pdf":
        if side == "lo":
            import pypdfium2 as pdfium
            d = pdfium.PdfDocument(str(path))
            page = d[0].get_size()
            d.close()
            return pdf_page(path, size, lo_box(src, page, aspect))
        return pdf_page(path, size)
    if side == "lo":
        return edge_shot(path, size, work, lo_box(src, svg_size(path), aspect))
    return edge_shot(path, size, work)


def words_found(want: list[str], got: str) -> tuple[int, int]:
    """(found, wanted): each word of the strings drawn, found in the text (spacing ignored)."""
    flat = re.sub(r"\s+", "", got)
    n = k = 0
    for s in want:
        for w in s.split():
            if "?" in w:
                continue  # characters the file itself lost (a WMF's code page had no place for them)
            n += 1
            k += w in flat
    return k, n


def cmd_score(a) -> None:
    import m16_winapi as G
    from PIL import Image
    work = Path(a.work)
    src_dir = Path(a.set)
    manifest = {m["file"]: m for m in json.loads((src_dir / "manifest.json").read_text(encoding="utf-8"))}
    rows = [json.loads(x) for x in (work / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    refs = work / "_ref"
    refs.mkdir(exist_ok=True)
    look: dict = {}
    text: dict = {}
    errors = []
    for src in files(src_dir):
        rp = refs / (src.name + ".png")
        if not rp.exists():
            G.reference(src, SIZE).save(rp)
        ref = Image.open(rp).convert("RGB")
        for out in OUTS:
            for side in ("ours", "lo"):
                folder = work / side / "run0" / src.stem / out
                got = [p for p in folder.iterdir()] if folder.exists() else []
                if not got:
                    errors.append(f"{side} {src.name} -> {out}: no output")
                    look[(src.name, out, side)] = 0.0
                    continue
                img = picture(side, out, got[0], src, ref.size, work)
                img.save(work / side / "run0" / src.stem / f"look-{out}.png")
                look[(src.name, out, side)] = ssim(ref, img)
                want = manifest.get(src.name, {}).get("words") or []
                if want and out in ("pdf", "svg"):
                    t = pdf_text(got[0]) if out == "pdf" else svg_text(got[0])
                    text[(src.name, out, side)] = words_found(want, t)
        print("scored", src.name, flush=True)
    # control: our PDF with the mapping and world transforms ignored
    from bookport import metafile
    from bookport.ps.device import Document
    control = {}
    for src in files(src_dir):
        doc = Document()
        metafile.draw(src.read_bytes(), doc, [], skip_transforms=True)
        p = work / "_control.pdf"
        p.write_bytes(doc.finish())
        ref = Image.open(refs / (src.name + ".png")).convert("RGB")
        control[src.name] = ssim(ref, pdf_page(p, ref.size))
    # time and memory
    timing: dict = {}
    for r in rows:
        if r.get("seconds") is None or r.get("error"):
            continue
        timing.setdefault((r["file"], r["out"], r["side"]), []).append((r["seconds"], r["mem_mb"]))
        if r["side"] == "ours" and "metafile_convert" not in r.get("steps", []):
            errors.append(f"ours {r['file']} -> {r['out']}: route without bookport ({r.get('steps')})")
        if r["side"] == "lo" and "metafile_convert" in r.get("steps", []):
            errors.append(f"lo {r['file']} -> {r['out']}: route still bookport")
    for r in rows:
        if r.get("error"):
            errors.append(f"{r['side']} {r['file']} -> {r['out']} run {r['run']}: {r['error']}")
    report(a, look, text, control, timing, errors, manifest, work, src_dir)


def report(a, look, text, control, timing, errors, manifest, work: Path, src_dir: Path) -> None:
    from PIL import Image, ImageDraw
    names = [p.name for p in files(src_dir)]
    lines = ["# M16 16b: Windows metafiles, bookport against LibreOffice", "",
             ("Made by benchmarks/scorecard/m16_meta.py (see its docstring for the method). Reference: Windows' own "
              f"drawing at a long side of {SIZE} px. SSIM on grey; a tie is within 0.005."), ""]
    summary = {}
    lines += ["## Look (SSIM against Windows' picture, mean over files)", "",
              "| output | files | ours | LibreOffice | ours wins | ties | LibreOffice wins |", "|---|---|---|---|---|---|---|"]
    for out in OUTS:
        o = [look[(n, out, "ours")] for n in names]
        lo = [look[(n, out, "lo")] for n in names]
        w = sum(1 for x, y in zip(o, lo) if x > y + 0.005)
        t = sum(1 for x, y in zip(o, lo) if abs(x - y) <= 0.005)
        lo_w = len(names) - w - t
        summary[out] = {"ours": statistics.mean(o), "lo": statistics.mean(lo), "wins": w, "ties": t, "losses": lo_w}
        lines.append(f"| {out} | {len(names)} | {statistics.mean(o):.3f} | {statistics.mean(lo):.3f} | {w} | {t} | {lo_w} |")
    lines += ["", "### Per file", "", "| file | made by | png ours | png LO | svg ours | svg LO | pdf ours | pdf LO | control |",
              "|---|---|---|---|---|---|---|---|---|"]
    for n in names:
        cells = []
        for out in OUTS:
            x, y = look[(n, out, "ours")], look[(n, out, "lo")]
            mark = "**" if x > y + 0.005 else ""
            cells += [f"{mark}{x:.3f}{mark}", f"{'**' if y > x + 0.005 else ''}{y:.3f}{'**' if y > x + 0.005 else ''}"]
        lines.append(f"| {n} | {manifest.get(n, {}).get('made', '')} | " + " | ".join(cells) + f" | {control[n]:.3f} |")
    ours_pdf = statistics.mean(look[(n, "pdf", "ours")] for n in names)
    ctl = statistics.mean(control.values())
    dropped = sum(1 for n in names if control[n] < look[(n, "pdf", "ours")] - 0.02)
    lines += ["", (f"Control: our PDF drawn with the mapping and world transforms ignored scores {ctl:.3f} mean "
               f"(as drawn: {ours_pdf:.3f}); {dropped} of {len(names)} files drop by more than 0.02."), ""]
    # text
    lines += ["## Text kept as text (words drawn, found in the output's text)", "",
              "| output | ours | LibreOffice |", "|---|---|---|"]
    tsum = {}
    for out in ("pdf", "svg"):
        res = []
        for side in ("ours", "lo"):
            k = sum(v[0] for (f, o, s), v in text.items() if o == out and s == side)
            n = sum(v[1] for (f, o, s), v in text.items() if o == out and s == side)
            res.append((k, n))
        tsum[out] = res
        lines.append(f"| {out} | {res[0][0]} of {res[0][1]} | {res[1][0]} of {res[1][1]} |")
    lines += ["", "Per file (pdf ours / LO, svg ours / LO):", ""]
    for n in names:
        if (n, "pdf", "ours") in text:
            v = [text.get((n, o, s), (0, 0)) for o in ("pdf", "svg") for s in ("ours", "lo")]
            lines.append(f"- {n}: " + ", ".join(f"{k}/{m}" for k, m in v))
    # time and memory
    lines += ["", "## Time and memory (medians of the runs, taking turns)", "",
              "| output | ours s | LO s | ours MB | LO MB | files ours faster |", "|---|---|---|---|---|---|"]
    tm = {}
    for out in OUTS:
        os_, ls_, om, lm, faster = [], [], [], [], 0
        for n in names:
            a_ = timing.get((n, out, "ours"), [])
            b_ = timing.get((n, out, "lo"), [])
            if not a_ or not b_:
                continue
            ts, tl = statistics.median(x[0] for x in a_), statistics.median(x[0] for x in b_)
            os_.append(ts)
            ls_.append(tl)
            om.append(statistics.median(x[1] for x in a_))
            lm.append(statistics.median(x[1] for x in b_))
            faster += ts < tl
        if os_:
            tm[out] = {"ours_s": statistics.median(os_), "lo_s": statistics.median(ls_),
                       "ours_mb": statistics.median(om), "lo_mb": statistics.median(lm), "faster": faster, "n": len(os_)}
            lines.append(f"| {out} | {tm[out]['ours_s']:.2f} | {tm[out]['lo_s']:.2f} | {tm[out]['ours_mb']:.0f} | "
                         f"{tm[out]['lo_mb']:.0f} | {faster} of {len(os_)} |")
    lines += ["", ("Each cell: the median over files of each file's median over the runs. Memory: the worker's peak "
               "working set plus every process it started."), ""]
    # worst pairs, side by side
    comp = ROOT / "work" / "m16" / "metafiles" / "compare"
    comp.mkdir(exist_ok=True)
    for old in comp.glob("*.png"):
        old.unlink()
    worst = sorted(names, key=lambda n: look[(n, "png", "ours")])[:6]
    losses = sorted((n for n in names if look[(n, "png", "lo")] > look[(n, "png", "ours")] + 0.005),
                    key=lambda n: look[(n, "png", "ours")] - look[(n, "png", "lo")])[:6]
    lines += ["## The worst pairs (PNG), side by side in work/m16/metafiles/compare (Windows | ours | LibreOffice)", ""]
    for kind, group in (("worst", worst), ("loss", losses)):
        for n in group:
            ref = Image.open(work / "_ref" / (n + ".png")).convert("RGB")
            stem = Path(n).stem
            ours = Image.open(work / "ours" / "run0" / stem / "look-png.png")
            lo = Image.open(work / "lo" / "run0" / stem / "look-png.png")
            w, h = ref.size
            sheet = Image.new("RGB", (3 * w + 20, h + 24), (200, 0, 0))
            for i, (im, label) in enumerate(((ref, "Windows"), (ours, f"ours {look[(n, 'png', 'ours')]:.3f}"),
                                             (lo, f"LibreOffice {look[(n, 'png', 'lo')]:.3f}"))):
                sheet.paste(im, (i * (w + 10), 24))
                ImageDraw.Draw(sheet).text((i * (w + 10) + 4, 6), label, fill=(255, 255, 255))
            sheet.save(comp / f"{kind}-{stem}.png")
            lines.append(f"- {kind}: {n} (ours {look[(n, 'png', 'ours')]:.3f}, LibreOffice {look[(n, 'png', 'lo')]:.3f})")
    lines += ["", "## Errors", ""] + ([f"- {e}" for e in errors] or ["None."])
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (work / "summary.json").write_text(json.dumps({"look": summary, "text": tsum, "time": tm, "control": ctl,
                                                   "pdf_ours": ours_pdf}, indent=1), encoding="utf-8")
    print("\n".join(lines[:40]))


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "one":
        worker(*sys.argv[2:6])
        return
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("work")
    r.add_argument("--set", required=True)
    r.add_argument("--profile", required=True)
    r.add_argument("--runs", type=int, default=3)
    r.add_argument("--budget", type=float, default=0)
    s = sub.add_parser("score")
    s.add_argument("work")
    s.add_argument("--set", required=True)
    s.add_argument("--out", default=str(ROOT / "work" / "m16" / "results-16b.md"))
    a = ap.parse_args()
    {"run": cmd_run, "score": cmd_score}[a.cmd](a)


if __name__ == "__main__":
    main()
