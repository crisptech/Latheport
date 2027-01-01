"""M16 16i: presentations written as OpenDocument presentations (.odp) by officeport, judged by drawing them.

The .odp officeport writes is drawn two ways, by LibreOffice Impress (one process at a time, a profile copied from an
already-started one, stopped by its exact process id) and by officeport's own .odp reader, and both are scored
against PowerPoint's own PDF (officeport's benchmarks/scoring.py, unchanged, its 4 controls run each time). The bar
is LibreOffice's own pptx (or ppt) -> odp, drawn by LibreOffice the same way. Outputs go under WORK (the 16i scratch
folder); nothing here writes into the corpus. Run with the repo's venv, python -I.

  bar      CORPUS SRC WORK/NAME          LibreOffice's own SRC -> odp (the deck copied out first), then its PDF
  ours     CORPUS SRC WORK/NAME          officeport writes each deck as WORK/NAME/odp/<deck>.odp (timed)
  draw     WORK/NAME [lo|op|both]        the written .odp drawn by LibreOffice (lo_pdf) and officeport (op_pdf)
  valid    DIR                           the ODF package check on every DIR/*.odp
  score    CORPUS OURS_PDF BAR_PDF OUT TAG   scoring.py and PowerPoint's words, ours against the bar
  perdeck  OUT TAG                       per-deck numbers of a score
  side     PNG PAGE PDF...               one page of each PDF side by side
  missing  REF OURS [PAGE]               PowerPoint's words another PDF lacks
  repair   DIR                           LibreOffice opens every DIR/*.odp headless (a conversion to .odp): a file it
                                         would offer to repair does not load and gives no output
  roundtrip CORPUS SRC DIR               slides, words and pictures of each deck against its written .odp read back
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
OP = ROOT.parent / "officeport"
sys.path.insert(0, str(OP / "src"))
PY = ROOT / ".venv" / "Scripts" / "python.exe"
SOFFICE = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "LibreOffice" / "program" / "soffice.com"
PROFILE = Path(os.environ.get("M16I_PROFILE", ""))  # an already-started LibreOffice profile (copied)
MANIFEST = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"


def decks(corpus: Path) -> list[str]:
    man = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    return [m["folder"].split("/")[-1] for m in man if not m.get("dropped")]


def lo(src: Path, outdir: Path, fmt: str, timeout: float = 300) -> tuple[float, str]:
    """One LibreOffice conversion; a hung one is stopped by its exact process id (and the processes it started)."""
    if not PROFILE.is_dir():
        raise SystemExit("set M16I_PROFILE to a copied, already-started LibreOffice profile")
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = [str(SOFFICE), "--headless", "--norestore", "--nolockcheck", "--nodefault",
           f"-env:UserInstallation={PROFILE.as_uri()}", "--convert-to", fmt, "--outdir", str(outdir), str(src)]
    t = time.perf_counter()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False)
        out, _ = p.communicate()
        return time.perf_counter() - t, "timeout"
    return time.perf_counter() - t, f"exit {p.returncode:#x} " + out.decode("utf-8", "replace").strip()[-300:]


def lo_pdfs(indir: Path, outdir: Path) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    rows = {}
    for src in sorted(indir.glob("*.odp")):
        dst = outdir / f"{src.stem}.pdf"
        dst.unlink(missing_ok=True)
        tmp = outdir / "_lo"
        secs, msg = lo(src, tmp, "pdf")
        made = tmp / f"{src.stem}.pdf"
        if made.exists():
            made.replace(dst)
        rows[src.stem] = {"seconds": round(secs, 2), "ok": dst.exists(), "msg": msg}
        time.sleep(0.3)
    (outdir / "lo_pdf.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"LibreOffice drew {sum(r['ok'] for r in rows.values())} of {len(rows)}")
    return rows


def bar(corpus, src, work):
    corpus, work = Path(corpus), Path(work)
    odp = work / "odp"
    (odp / "src").mkdir(parents=True, exist_ok=True)
    rows = {}
    for name in decks(corpus):
        copy = odp / "src" / f"{name}{Path(src).suffix}"
        shutil.copyfile(corpus / name / src, copy)
        (odp / f"{name}.odp").unlink(missing_ok=True)
        secs, msg = lo(copy, odp, "odp")
        rows[name] = {"seconds": round(secs, 2), "ok": (odp / f"{name}.odp").exists(), "msg": msg}
        time.sleep(0.3)
    shutil.rmtree(odp / "src")
    (work / "bar_odp.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"LibreOffice wrote {sum(r['ok'] for r in rows.values())} of {len(rows)}")
    lo_pdfs(odp, work / "lo_pdf")


def ours(corpus, src, work):
    import officeport
    corpus, work = Path(corpus), Path(work)
    odp = work / "odp"
    odp.mkdir(parents=True, exist_ok=True)
    rows = {}
    for name in decks(corpus):
        dst = odp / f"{name}.odp"
        dst.unlink(missing_ok=True)
        t = time.perf_counter()
        try:
            rep = officeport.write_slides(corpus / name / src, dst)
        except Exception as e:  # noqa: BLE001 - a failure is a result
            rep = {"error": f"{type(e).__name__}: {e}"}
        rep["seconds"] = round(time.perf_counter() - t, 3)
        rows[name] = rep
        if "error" in rep:
            print(name, rep["error"])
    (work / "ours.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"officeport wrote {sum('error' not in r for r in rows.values())} of {len(rows)}")


def draw(work, what="both"):
    import officeport
    work = Path(work)
    if what in ("op", "both"):
        out = work / "op_pdf"
        out.mkdir(parents=True, exist_ok=True)
        rows = {}
        for src in sorted((work / "odp").glob("*.odp")):
            try:
                rows[src.stem] = {"pages": officeport.convert(src, out / f"{src.stem}.pdf")["pages"]}
            except Exception as e:  # noqa: BLE001
                rows[src.stem] = {"error": f"{type(e).__name__}: {e}"}
        (out / "op_pdf.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
        print(f"officeport drew {sum('error' not in r for r in rows.values())} of {len(rows)}")
    if what in ("lo", "both"):
        lo_pdfs(work / "odp", work / "lo_pdf")


def check_package(path: Path) -> list[str]:
    """The ODF package check: a ZIP; mimetype its first member, stored, with no extra field, the presentation type; a
    manifest listing every member, none missing; every XML member parsing; content, styles and meta there."""
    bad = []
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return ["not a zip"]
    infos = z.infolist()
    if not infos or infos[0].filename != "mimetype":
        bad.append("mimetype not first")
    elif infos[0].compress_type != zipfile.ZIP_STORED or infos[0].extra:
        bad.append("mimetype compressed or with an extra field")
    elif z.read("mimetype") != b"application/vnd.oasis.opendocument.presentation":
        bad.append("mimetype wrong")
    names = {i.filename for i in infos}
    try:
        man = ET.fromstring(z.read("META-INF/manifest.xml"))
    except (KeyError, ET.ParseError):
        return [*bad, "manifest missing or broken"]
    listed = {e.get(MANIFEST + "full-path") for e in man.iter(MANIFEST + "file-entry")}
    bad += [f"not in the manifest: {n}" for n in sorted(names - {"mimetype", "META-INF/manifest.xml"} - listed)]
    bad += [f"listed but missing: {n}" for n in sorted(listed - {"/"} - names) if not n.endswith("/")]
    for n in sorted(names):
        if n.endswith(".xml"):
            try:
                ET.fromstring(z.read(n))
            except ET.ParseError as e:
                bad.append(f"{n}: {e}")
    bad += [f"missing {n}" for n in ("content.xml", "styles.xml", "meta.xml") if n not in names]
    return bad


def valid(folder):
    n = good = 0
    for src in sorted(Path(folder).glob("*.odp")):
        n += 1
        bad = check_package(src)
        good += not bad
        if bad:
            print(src.stem, bad[:5])
    print(f"valid {good} of {n}")


def repair(folder):
    """LibreOffice loads each file headless and saves it again: one that would need repairing does not load."""
    folder = Path(folder)
    out = folder / "_reopened"
    n = good = 0
    for src in sorted(folder.glob("*.odp")):
        n += 1
        (out / src.name).unlink(missing_ok=True)
        _secs, msg = lo(src, out, "odp")
        ok = (out / src.name).exists() and "rror" not in msg
        good += ok
        if not ok:
            print(src.stem, msg)
        time.sleep(0.3)
    print(f"LibreOffice opened {good} of {n} without a repair")


def score(corpus, ours_pdf, bar_pdf, out, tag):
    corpus, out = Path(corpus), Path(out)
    for sub, src in (("ours", Path(ours_pdf)), ("lo", Path(bar_pdf))):
        d = out / sub
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
        for f in src.glob("*.pdf"):
            shutil.copyfile(f, d / f.name)
    env = dict(os.environ, OFFICEPORT_BENCH_WORK=str(out))
    js, log = out / f"{tag}.json", out / f"{tag}.log"
    with open(log, "w", encoding="utf-8") as fh:
        subprocess.run([str(PY), "-I", str(OP / "benchmarks" / "score.py"), "--corpus", str(corpus), "--controls-corpus",
                        str(ROOT / "work" / "office-corpus" / "word"), "--out", str(js)], stdout=fh,
                       stderr=subprocess.STDOUT, env=env, check=False)
    text = log.read_text(encoding="utf-8")
    print(f"controls PASS {text.count('PASS ')}, FAIL {text.count('FAIL ')}")
    d = json.loads(js.read_text(encoding="utf-8"))
    for e, t in d["totals"].items():
        print(e, t)
    for k, v in d["ours_against_libreoffice"].items():
        print(k, v)
    subprocess.run([str(PY), "-I", str(ROOT / "benchmarks" / "scorecard" / "m16_slides.py"), "words", str(out / "ours"),
                    str(out / "lo"), str(corpus), str(out / f"{tag}-words.json")], check=False)


def perdeck(out, tag):
    out = Path(out)
    words = {x["deck"]: x for x in json.loads((out / f"{tag}-words.json").read_text(encoding="utf-8"))["decks"]}
    s = json.loads((out / f"{tag}.json").read_text(encoding="utf-8"))
    print(f"{'deck':22} {'words o/b':>13} {'lines o/b':>11} {'med o/b':>11} {'p95 o/b':>13} {'ssim o/b':>11}")
    for doc in s["documents"]:
        o, b = doc["engines"]["ours"], doc["engines"]["libreoffice"]
        w = words.get(doc["name"], {})

        def f(k, dig=1, o=o, b=b):
            x, y = o.get(k), b.get(k)
            return f"{x if x is None else round(x, dig)}/{y if y is None else round(y, dig)}"
        print(f"{doc['name'][:22]:22} {w.get('ours')}/{w.get('libreoffice')} {f('line_agreement'):>11} "
              f"{f('position_median'):>11} {f('position_p95'):>13} {f('picture_mean', 3):>11}")


def side(png, page, *pdfs):
    import pypdfium2 as pdfium
    from PIL import Image
    k = int(page) - 1
    ims = []
    for p in pdfs:
        doc = pdfium.PdfDocument(p)
        ims.append(doc[k].render(scale=480 / doc[k].get_width()).to_pil() if k < len(doc) else Image.new("RGB", (480, 270), "gray"))
        doc.close()
    sheet = Image.new("RGB", (sum(i.width for i in ims) + 10 * (len(ims) - 1), max(i.height for i in ims)), "red")
    x = 0
    for i in ims:
        sheet.paste(i, (x, 0))
        x += i.width + 10
    sheet.save(png)


def _words(path, page=None) -> Counter:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(path))
    text = []
    for k in ([int(page) - 1] if page else range(len(doc))):
        tp = doc[k].get_textpage()
        text.append(tp.get_text_bounded())
        tp.close()
    doc.close()
    folded = unicodedata.normalize("NFKC", " ".join(text)).lower()
    return Counter(w for w in re.findall(r"\w+", folded) if len(w) > 1)


def missing(ref, ours_pdf, page=None):
    r, o = _words(ref, page), _words(ours_pdf, page)
    miss = Counter({w: c - o[w] for w, c in r.items() if c > o[w]})
    print(sum(miss.values()), "of", sum(r.values()), "missing:", " ".join(f"{w}x{c}" for w, c in miss.most_common(50)))


def roundtrip(corpus, src, folder):
    """Each deck against its written .odp read back by officeport's reader: slides, words of the slides' text and
    pictures (A = DrawingML a:t, p:pic in the slide model both readers fill). Counted as the painter sees the slide:
    of a markup-compatibility choice only the branch it draws (pptx._children: the Fallback, else the first Choice),
    no hidden shape (cNvPr hidden, which neither the painter nor the writer draws), and a slide number or date
    field's saved text left out (it is drawn from the slide's place or the clock, so a stale one in the source comes
    back right)."""
    from officeport import odp, ppt, pptx, vsdx
    corpus, folder = Path(corpus), Path(folder)
    a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    p = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    p_pic = p + "pic"

    def walk(el):
        for c in pptx._children(el):
            if c.tag == a + "fld" and (c.get("type") or "").startswith(("slidenum", "datetime")):
                continue
            nv = c.find("./*/" + p + "cNvPr")
            if nv is not None and nv.get("hidden") in ("1", "true"):
                continue
            yield c
            yield from walk(c)

    def model(deck):
        words, pics = Counter(), 0
        for part in deck.slides:
            for el in walk(deck.xml(part)):
                if el.tag == a + "t":
                    words.update(re.findall(r"\w+", (el.text or "").lower()))
                elif el.tag == p_pic:
                    pics += 1
        return len(deck.slides), words, pics

    kinds = {".pptx": pptx.Deck, ".ppt": ppt.PptDeck, ".vsdx": vsdx.VsdxDeck, ".odg": odp.OdpDeck, ".odp": odp.OdpDeck}
    ok = 0
    rows = []
    for name in decks(corpus):
        s_n, s_w, s_p = model(kinds[Path(src).suffix](corpus / name / src))
        o_n, o_w, o_p = model(odp.OdpDeck(folder / f"{name}.odp"))
        kept = sum(min(c, o_w[w]) for w, c in s_w.items()) / sum(s_w.values()) if s_w else 1.0  # no text: none lost
        good = s_n == o_n and kept >= 0.999 and o_p >= s_p
        ok += good
        rows.append((name, s_n, o_n, round(100 * kept, 2), s_p, o_p))
        if not good:
            print(name, f"slides {s_n}/{o_n} words kept {100 * kept:.2f} % pictures {s_p}/{o_p}")
    print(f"round trip kept slides, text and pictures on {ok} of {len(rows)}")


def _one(side_: str, src: str, dst: str) -> None:
    """In a process of its own: one deck to .odp, timed (Latheport's officeport route or its LibreOffice step)."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "benchmarks" / "scorecard"))
    import lo_baseline

    from latheport.converters import slides
    t = time.perf_counter()
    err = None
    try:
        if side_ == "ours":
            slides.slides_to_odp(Path(src), Path(dst), Path(src).suffix.lstrip(".").lower(), "odp")
        else:
            lo_baseline.soffice_convert(Path(src), Path(dst), "odp")
    except Exception as exc:  # noqa: BLE001 - a failure is a row
        err = f"{type(exc).__name__}: {exc}"[:300]
    print("RESULT " + json.dumps({"seconds": time.perf_counter() - t, "error": err}), flush=True)


def measure(corpus, src, work, out, runs="3"):
    """Time and memory of each deck to .odp, officeport and LibreOffice, each run a process of its own, taking turns
    (the first alternating), medians of RUNS; memory is the peak working set of the run's whole process tree summed,
    sampled every 20 ms (m16_slides.py's way)."""
    import statistics
    sys.path.insert(0, str(ROOT / "benchmarks" / "scorecard"))
    import m16_slides
    corpus, work, out, n = Path(corpus), Path(work), Path(out), int(runs)
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, LOCALAPPDATA=str(work / "localappdata"))
    prof = work / "localappdata" / "Latheport" / "libreoffice-profile"
    if not prof.exists() and PROFILE.is_dir():
        shutil.copytree(PROFILE, prof)  # LibreOffice's runs start from the copied, already-started profile
    m16_slides.__file__ = __file__  # its _run starts this file's _one
    rows = []
    for name in decks(corpus):
        s = corpus / name / src
        got: dict = {"ours": [], "lo": []}
        for k in range(n):
            for side_ in (("ours", "lo") if k % 2 == 0 else ("lo", "ours")):
                dst = work / f"{name}-{side_}.odp"
                dst.unlink(missing_ok=True)
                got[side_].append(m16_slides._run(side_, s, dst, env))
                dst.unlink(missing_ok=True)
        row = {"deck": name}
        for side_, rs in got.items():
            ok = [r for r in rs if r["seconds"] is not None and not r.get("error")]
            row[side_] = {"seconds": round(statistics.median(r["seconds"] for r in ok), 3) if ok else None,
                          "mb": round(statistics.median(r["mb"] for r in ok), 1) if ok else None,
                          "errors": [r.get("error") for r in rs if r.get("error")]}
        rows.append(row)
        print(name, row["ours"], row["lo"], flush=True)
    ok = [r for r in rows if r["ours"]["seconds"] is not None and r["lo"]["seconds"] is not None]
    summary = {"decks": len(rows), "measured": len(ok), "runs": n}
    for side_ in ("ours", "lo"):
        summary[side_] = {"seconds_median": round(statistics.median(r[side_]["seconds"] for r in ok), 3),
                          "seconds_total": round(sum(r[side_]["seconds"] for r in ok), 1),
                          "mb_median": round(statistics.median(r[side_]["mb"] for r in ok), 1),
                          "mb_max": round(max(r[side_]["mb"] for r in ok), 1)}
    summary["ours_faster"] = sum(1 for r in ok if r["ours"]["seconds"] < r["lo"]["seconds"])
    summary["ours_smaller"] = sum(1 for r in ok if r["ours"]["mb"] < r["lo"]["mb"])
    out.write_text(json.dumps({"summary": summary, "decks": rows}, indent=1), encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "_one":
        _one(*sys.argv[2:5])
        sys.exit(0)
    {"bar": bar, "ours": ours, "draw": draw, "valid": valid, "score": score, "perdeck": perdeck, "side": side,
     "missing": missing, "repair": repair, "roundtrip": roundtrip, "measure": measure}[cmd](*sys.argv[2:])
