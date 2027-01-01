"""M16 16a: the routes moved from LibreOffice to bookport, each against LibreOffice as Latheport ran it before.

    python benchmarks/scorecard/m16_measure.py run <work dir> --corpus <folder of .docx and Word's .pdf> --gen <m16_docs out>
                                               [--runs 3] [--only docx,pdf] [--limit N]
    python benchmarks/scorecard/m16_measure.py report <work dir> [--out work/m16/results-16a.md]
    python benchmarks/scorecard/m16_measure.py control <work dir>

Each conversion runs through pipeline.convert in a process of its own (python, latheport imported, then the timed
call), "ours" as Latheport is now and "lo" with the new bookport steps taken out of the registry, which gives back the
routes Latheport took before (LibreOffice as documents.py runs it, its profile under the work dir's LOCALAPPDATA). The
two take turns, the first one alternating between runs; the first run's outputs are kept and read back.

  time     the pipeline.convert call (seconds), median of the runs
  memory   the peak working set of the worker (psutil peak_wset) plus the peak of each process it started (LibreOffice's
           soffice.com and soffice.bin, sampled every 20 ms), median of the runs; and the same less the worker's
           working set before the call
  content  every DOCX, ODT and RTF output opened by LibreOffice and saved as HTML (one LibreOffice, its own profile,
           many files a call), the neutral reader for both sides; an HTML output read as it is (lxml), a Markdown output
           through Python-Markdown (tables, footnotes; nested lists at 2 spaces), a text output as its words. Counted
           from that HTML: words (each source word matched once: recall against the source's words, and precision),
           headings h1-h6, list items, table cells (td, th), links (to http, https, mailto or ftp), pictures (img) and
           footnote marks (an in-page link marked as a note or in a superscript). A line's score is the sum over files
           of (in the source - |found - in the source|, at least 0) over the sum in the source: too many counts
           against it as much as too few (two cells where one merged cell was, a paragraph turned into a heading).
  clean    LibreOffice opened it (an HTML came out), and for DOCX and ODT the package's basic rules: the zip reads, every
           part has a content type (DOCX) or a manifest entry (ODT, mimetype first and stored), every XML part is
           well formed, every internal relationship's target exists (DOCX); RTF: starts {\\rtf1, braces balance.

The source counts: the generated documents' own counts (m16_docs.py); a corpus .docx read from its XML
(m16_docs.count_docx); a corpus .pdf (Word's own) is held to its .docx's counts.

`control` takes kept outputs and breaks them (half of the words taken out; the tables made into plain paragraphs),
then scores them with the same counter: the scores must fall clearly."""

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
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

PAIRS = {
    "docx": ["odt", "rtf", "txt"],
    "odt": ["docx", "rtf", "txt", "html", "md"],
    "rtf": ["docx", "odt", "txt", "html", "md"],
    "txt": ["docx", "odt", "rtf", "html", "md"],
    "html": ["rtf"],
    "md": ["rtf", "txt"],
    "pdf": ["docx", "odt"],
}
SOFFICE = r"C:\Program Files\LibreOffice\program\soffice.com"
LINES = ["words", "headings", "list_items", "table_cells", "links", "pictures", "footnotes"]


# ---- one conversion, in its own process

def worker(side: str, src: str, dst: str, out: str) -> None:
    import psutil

    from latheport import pipeline, registry
    from latheport.detect import detect
    registry._ensure_loaded()
    if side == "lo":
        for k in list(registry._edges):
            registry._edges[k] = [e for e in registry._edges[k] if e.func.__name__ != "page_convert"]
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
    print("RESULT " + json.dumps({"seconds": took, "route": str(route),
                                  "steps": [e.func.__name__ for e in route.edges], "written": written, "error": err,
                                  "base": base, "peak": me.memory_info().peak_wset}), flush=True)


def run_one(side: str, src: Path, dst: str, out: Path, env: dict) -> dict:
    import psutil
    out.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-I", __file__, "one", side, str(src), dst, str(out)]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         errors="replace", env=env, cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc = psutil.Process(p.pid)
    child_peak: dict[int, int] = {}
    deadline = time.monotonic() + 900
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
    r["added_mb"] = (r["peak"] - r["base"] + r["children_peak"]) / 2**20
    return r


def jobs(corpus: Path | None, gen: Path | None, only: set[str] | None, limit: int) -> list[dict]:
    from m16_docs import count_docx
    out = []
    if corpus:
        for p in sorted(corpus.glob("*.docx")):
            out += [{"set": "corpus", "src": str(p), "fmt": "docx", "dst": d, "ref": str(p)} for d in PAIRS["docx"]]
        for p in sorted(corpus.glob("*.pdf")):
            ref = p.with_suffix(".docx")
            out += [{"set": "corpus", "src": str(p), "fmt": "pdf", "dst": d, "ref": str(ref)} for d in PAIRS["pdf"]]
    if gen:
        for fmt in ("docx", "odt", "rtf", "txt", "html", "md"):
            for p in sorted((gen / fmt).glob(f"*.{fmt}")):
                out += [{"set": "gen", "src": str(p), "fmt": fmt, "dst": d, "ref": str(p)} for d in PAIRS[fmt]]
    if only:
        out = [j for j in out if j["fmt"] in only]
    if limit:
        per: Counter = Counter()
        kept = []
        for j in out:
            key = (j["set"], j["fmt"], j["dst"])
            if per[key] < limit:
                per[key] += 1
                kept.append(j)
        out = kept
    for j in out:
        j["id"] = f"{j['set']}-{Path(j['src']).stem}-{j['fmt']}-{j['dst']}"
    del count_docx
    return out


def run_all(work: Path, corpus: Path | None, gen: Path | None, runs: int, only: set[str] | None, limit: int,
            budget: float = 0) -> None:
    """Resumes where runs.json stops; stops after budget seconds (0: no limit). LibreOffice started from a process
    with no console at all failed on every file (0xC0000409), so long runs go in foreground pieces."""
    env = {**os.environ, "LOCALAPPDATA": str(work / "lad"), "PYTHONIOENCODING": "utf-8"}
    (work / "lad").mkdir(parents=True, exist_ok=True)
    results_path = work / "runs.json"
    done = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}
    todo = jobs(corpus, gen, only, limit)
    # a first LibreOffice run makes its profile: not timed
    warm = next((j for j in todo if j["fmt"] == "docx"), None)
    if warm:
        # a profile whose first start went wrong fails every later run (0xC0000409): made again once, else stop
        for attempt in range(2):
            r = run_one("lo", Path(warm["src"]), warm["dst"], work / "tmp" / "warm", env)
            if not r.get("error"):
                break
            print(f"LibreOffice warm-up failed: {r['error']}", flush=True)
            shutil.rmtree(work / "lad" / "Latheport" / "libreoffice-profile", ignore_errors=True)
        else:
            raise SystemExit("LibreOffice doesn't run with this profile")
    t0 = time.monotonic()
    for n, job in enumerate(todo):
        if job["id"] in done:
            continue
        if budget and time.monotonic() - t0 > budget:
            print(f"budget used: {len(done)} of {len(todo)} done; run again to go on", flush=True)
            return
        rows: dict[str, list] = {"ours": [], "lo": []}
        for k in range(runs):
            order = ["ours", "lo"] if k % 2 == 0 else ["lo", "ours"]
            for side in order:
                tmp = work / "tmp" / side
                shutil.rmtree(tmp, ignore_errors=True)
                r = run_one(side, Path(job["src"]), job["dst"], tmp, env)
                if k == 0 and r.get("written"):
                    keep = work / "out" / side / f"{job['id']}.{job['dst']}"
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    if keep.exists():
                        keep.unlink()
                    shutil.move(r["written"], keep)
                    r["kept"] = str(keep)
                rows[side].append(r)
        done[job["id"]] = {**job, "runs": rows}
        results_path.write_text(json.dumps(done, indent=1), encoding="utf-8")
        o, lo = rows["ours"][0], rows["lo"][0]
        print(f"[{n + 1}/{len(todo)} {time.monotonic() - t0:.0f}s] {job['id']}: ours {o.get('seconds') or 0:.2f}s "
              f"{o.get('error') or ''} | lo {lo.get('seconds') or 0:.2f}s {lo.get('error') or ''}", flush=True)
    shutil.rmtree(work / "tmp", ignore_errors=True)


def refresh_ours(work: Path) -> None:
    """Our side made again once per job, its kept output replaced, for content after a fix; the timed runs (both
    sides, taking turns) stay as measured. LibreOffice's side is untouched: its route didn't change."""
    env = {**os.environ, "LOCALAPPDATA": str(work / "lad"), "PYTHONIOENCODING": "utf-8"}
    runs = json.loads((work / "runs.json").read_text(encoding="utf-8"))
    shutil.rmtree(work / "read" / "ours", ignore_errors=True)
    for n, job in enumerate(runs.values()):
        tmp = work / "tmp" / "ours"
        shutil.rmtree(tmp, ignore_errors=True)
        r = run_one("ours", Path(job["src"]), job["dst"], tmp, env)
        first = job["runs"]["ours"][0]
        keep = work / "out" / "ours" / f"{job['id']}.{job['dst']}"
        if keep.exists():
            keep.unlink()
        if r.get("written"):
            shutil.move(r["written"], keep)
            first["kept"] = str(keep)
        else:
            first.pop("kept", None)
        first["refreshed"] = {"error": r.get("error"), "route": r.get("route"), "seconds": r.get("seconds")}
        if n % 50 == 0:
            print(f"refreshed {n + 1}/{len(runs)}", flush=True)
    (work / "runs.json").write_text(json.dumps(runs, indent=1), encoding="utf-8")
    shutil.rmtree(work / "tmp", ignore_errors=True)


# ---- reading outputs back

def _soffice(args: list[str], timeout: float) -> bool:
    """Runs LibreOffice; past timeout it and everything it started are stopped, by their own PIDs. False on timeout."""
    import psutil
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        p.wait(timeout=timeout)
        return True
    except subprocess.TimeoutExpired:
        try:
            for c in psutil.Process(p.pid).children(recursive=True):
                c.kill()
        except psutil.Error:
            pass
        p.kill()
        p.wait()
        return False


READ_TIMEOUT = 120  # seconds LibreOffice gets to open one file and save it as HTML; longer counts as not opened


def lo_to_html(files: list[Path], outdir: Path, profile: Path) -> list[str]:
    """LibreOffice opens each file and saves it as HTML into outdir (ten files a call; a file left without an HTML is
    tried again by itself so one bad file doesn't take its batch with it). Returns the files it gave up on (timeout)."""
    outdir.mkdir(parents=True, exist_ok=True)
    base = [SOFFICE, "--headless", "--norestore", "--nolockcheck", "--nodefault",
            f"-env:UserInstallation={profile.as_uri()}", "--convert-to", "html", "--outdir", str(outdir)]
    given_up = outdir / "timed-out.txt"  # a file that already ran out of time by itself isn't waited on again
    before = set(given_up.read_text(encoding="utf-8").split("\n")) if given_up.exists() else set()
    todo = [f for f in files if not (outdir / f"{f.stem}.html").exists() and f.name not in before]
    for i in range(0, len(todo), 10):
        _soffice(base + [str(f) for f in todo[i:i + 10]], READ_TIMEOUT * 3)
    gave_up = sorted(f.name for f in files if f.name in before and not (outdir / f"{f.stem}.html").exists())
    for f in todo:
        if not (outdir / f"{f.stem}.html").exists() and not _soffice(base + [str(f)], READ_TIMEOUT):
            gave_up.append(f.name)
    if gave_up:
        (outdir / "timed-out.txt").write_text("\n".join(gave_up), encoding="utf-8")
    return gave_up


BLOCKS = ("p", "div", "li", "td", "th", "tr", "table", "ul", "ol", "dl", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6",
          "br", "hr", "blockquote", "pre", "section", "article", "aside", "header", "footer", "nav", "img", "figure",
          "figcaption", "caption", "sup", "sub")
# YAML metadata at a Markdown file's top (Pandoc, Jekyll, Hugo): not the document's text, and Python-Markdown would
# read "title: X" under the closing --- as a heading
FRONT_MATTER = re.compile(r"\A\ufeff?---[ \t]*\r?\n.*?\r?\n(---|\.\.\.)[ \t]*(\r?\n|\Z)", re.DOTALL)
MD_ITEM = re.compile(r"^\s{0,12}([-*+]|\d{1,9}[.)])\s+\S")
NOTE_CLASS = re.compile(r"sdfootnoteanc|sdendnoteanc|footnote-ref|noteref", re.IGNORECASE)


def count_html(text: str) -> dict:
    import lxml.html
    from m16_docs import tokens
    root = lxml.html.document_fromstring(text or "<html><body></body></html>")
    for bad in root.xpath("//script|//style|//head"):
        bad.drop_tree()
    body = root.find("body") if root.find("body") is not None else root
    for el in body.iter(*BLOCKS):  # a block's words never run into the next block's
        el.text = " " + (el.text or "")
        el.tail = " " + (el.tail or "")
    has_text = lambda el: bool(el.text_content().strip())
    notes = 0
    for a in body.iter("a"):
        href = a.get("href") or ""
        cls = a.get("class") or ""
        if not href.startswith("#") or re.search(r"sym|backref|back", cls, re.IGNORECASE):
            continue
        marked = NOTE_CLASS.search(cls) or a.get("role") == "doc-noteref" or a.get("epub:type") == "noteref"
        in_sup = any(x.tag == "sup" for x in a.iterancestors()) or a.find(".//sup") is not None
        if marked or in_sup:
            notes += 1
    links = sum(1 for a in body.iter("a") if re.match(r"(https?|mailto|ftp):", a.get("href") or "", re.IGNORECASE))
    return {"words": tokens(body.text_content()),
            "headings": sum(1 for el in body.iter("h1", "h2", "h3", "h4", "h5", "h6") if has_text(el)),
            "list_items": sum(1 for el in body.iter("li") if has_text(el) and not any(
                el.iter("h1", "h2", "h3", "h4", "h5", "h6"))),  # a numbered heading is a heading
            "table_cells": sum(1 for _ in body.iter("td", "th")),
            "links": links, "pictures": sum(1 for _ in body.iter("img")), "footnotes": notes}


def count_output(path: Path, fmt: str, read_dir: Path) -> dict | None:
    from m16_docs import tokens
    if fmt == "txt":
        return {"words": tokens(path.read_bytes().decode("utf-8-sig", "replace"))}
    if fmt == "md":
        import markdown
        text = FRONT_MATTER.sub("", path.read_text(encoding="utf-8", errors="replace"), count=1)
        found = count_html(markdown.markdown(text, extensions=["tables", "footnotes"]))
        # list items by their lines: Python-Markdown wants 4 spaces before a nested item, writers use 2 to 4
        fenced, items = False, 0
        for line in text.splitlines():
            if line.lstrip().startswith(("```", "~~~")):
                fenced = not fenced
            elif not fenced and MD_ITEM.match(line):
                items += 1
        found["list_items"] = items
        return found
    if fmt == "html":
        return count_html(path.read_bytes().decode("utf-8", "replace"))
    html = read_dir / f"{path.stem}.html"
    if not html.exists():
        return None
    return count_html(html.read_bytes().decode("utf-8", "replace"))


def structure(path: Path, fmt: str) -> list[str]:
    """What breaks the format's basic rules (empty: none found)."""
    import xml.etree.ElementTree as ET
    problems: list[str] = []
    if fmt in ("docx", "odt"):
        try:
            z = zipfile.ZipFile(path)
            bad = z.testzip()
        except (zipfile.BadZipFile, OSError) as exc:
            return [f"zip: {exc}"]
        if bad:
            problems.append(f"zip: bad entry {bad}")
        names = z.namelist()
        for n in names:
            if n.endswith((".xml", ".rels")):
                try:
                    ET.fromstring(z.read(n))
                except ET.ParseError as exc:
                    problems.append(f"{n}: not well formed ({exc})")
        if fmt == "docx":
            if "[Content_Types].xml" not in names:
                return problems + ["no [Content_Types].xml"]
            ct = ET.fromstring(z.read("[Content_Types].xml"))
            ns = "{http://schemas.openxmlformats.org/package/2006/content-types}"
            defaults = {d.get("Extension", "").lower() for d in ct.iter(ns + "Default")}
            overrides = {o.get("PartName", "").lstrip("/") for o in ct.iter(ns + "Override")}
            for n in names:
                if n.endswith("/") or n == "[Content_Types].xml":
                    continue
                if n not in overrides and n.rsplit(".", 1)[-1].lower() not in defaults:
                    problems.append(f"{n}: no content type")
            if "_rels/.rels" not in names:
                problems.append("no _rels/.rels")
            rns = "{http://schemas.openxmlformats.org/package/2006/relationships}"
            for n in names:
                if not n.endswith(".rels"):
                    continue
                folder = n.rsplit("_rels/", 1)[0]
                for rel in ET.fromstring(z.read(n)).iter(rns + "Relationship"):
                    if rel.get("TargetMode") == "External":
                        continue
                    target = rel.get("Target", "")
                    full = target.lstrip("/") if target.startswith("/") else os.path.normpath(folder + target).replace("\\", "/")
                    if full not in names:
                        problems.append(f"{n}: {target} is missing")
            main = [o for o in ct.iter(ns + "Override") if "document.main" in (o.get("ContentType") or "")]
            if not main:
                problems.append("no main document part")
        else:
            info = z.infolist()
            if not info or info[0].filename != "mimetype" or info[0].compress_type != zipfile.ZIP_STORED:
                problems.append("mimetype is not the first, stored entry")
            elif z.read("mimetype") != b"application/vnd.oasis.opendocument.text":
                problems.append("mimetype is not an ODT's")
            if "META-INF/manifest.xml" not in names:
                problems.append("no manifest")
            else:
                mns = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"
                listed = {e.get(mns + "full-path") for e in ET.fromstring(z.read("META-INF/manifest.xml")).iter(mns + "file-entry")}
                for n in names:
                    if n.endswith("/") or n in ("mimetype", "META-INF/manifest.xml"):
                        continue
                    if n not in listed:
                        problems.append(f"{n}: not in the manifest")
            for part in ("content.xml", "styles.xml"):
                if part not in names:
                    problems.append(f"no {part}")
    elif fmt == "rtf":
        data = path.read_bytes()
        if not data.startswith(b"{\\rtf1"):
            problems.append("doesn't start with {\\rtf1")
        depth, i, low = 0, 0, 0
        while i < len(data):
            c = data[i:i + 1]
            if c == b"\\":
                i += 2
                continue
            if c == b"{":
                depth += 1
            elif c == b"}":
                depth -= 1
                low = min(low, depth)
            i += 1
        if depth != 0 or low < 0:
            problems.append(f"braces don't balance (end depth {depth})")
        if any(b > 127 for b in data):
            problems.append("bytes over 127 (RTF is 7-bit)")
    elif fmt in ("txt", "md", "html"):
        try:
            path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            problems.append("not UTF-8")
    return problems


def _ref_counts(job: dict, gen_counts: dict) -> dict:
    from m16_docs import count_docx
    if job["set"] == "gen":
        return gen_counts[str(Path(job["src"]))]
    return count_docx(Path(job["ref"]))


def _score(src: dict, out: dict | None, fmt_out: str) -> dict:
    """Per line: (kept, in the source); words also (matched, in the output)."""
    res = {}
    for line in LINES:
        want = src.get(line)
        if want is None or (fmt_out == "txt" and line != "words"):
            continue
        if line == "words":
            s, o = Counter(want), Counter(out["words"]) if out else Counter()
            matched = sum(min(n, o[w]) for w, n in s.items())
            res["words"] = (matched, len(want), sum(o.values()))
        else:  # too many is as wrong as too few: a merged cell read as two, a paragraph made a heading
            got = out.get(line, 0) if out else 0
            res[line] = (max(0, want - abs(got - want)), want, got)
    return res


def read_back(work: Path) -> dict:
    runs = json.loads((work / "runs.json").read_text(encoding="utf-8"))
    profile = work / "reader-profile"
    for side in ("ours", "lo"):
        files = [Path(r["runs"][side][0]["kept"]) for r in runs.values()
                 if r["runs"][side][0].get("kept") and r["dst"] in ("docx", "odt", "rtf")]
        lo_to_html(files, work / "read" / side, profile)
    return runs


def evaluate(work: Path, gen_counts: dict) -> list[dict]:
    runs = read_back(work)
    rows = []
    ref_cache: dict[str, dict] = {}
    for job in runs.values():
        key = job["ref"]
        if key not in ref_cache:
            ref_cache[key] = _ref_counts(job, gen_counts)
        src = ref_cache[key]
        row = {k: job[k] for k in ("id", "set", "fmt", "dst", "src")}
        for side in ("ours", "lo"):
            rs = job["runs"][side]
            first = rs[0]
            kept = Path(first["kept"]) if first.get("kept") else None
            out = count_output(kept, job["dst"], work / "read" / side) if kept else None
            opened = kept is not None and (job["dst"] not in ("docx", "odt", "rtf") or out is not None)
            secs = [r["seconds"] for r in rs if r.get("seconds") is not None and not r.get("error")]
            row[side] = {"route": first.get("route"), "steps": first.get("steps"), "error": first.get("refreshed", first).get("error"),
                         "score": _score(src, out, job["dst"]), "opened": opened,
                         "problems": structure(kept, job["dst"]) if kept else ["no output"],
                         "seconds": statistics.median(secs) if secs else None,
                         "mem_mb": statistics.median(r["mem_mb"] for r in rs if r.get("mem_mb")) if secs else None,
                         "added_mb": statistics.median(r["added_mb"] for r in rs if r.get("added_mb")) if secs else None}
        rows.append(row)
    (work / "scores.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return rows


def _pct(kept: int, total: int) -> str:
    return f"{100 * kept / total:.1f}" if total else "n/a"


def summarize(rows: list[dict]) -> list[dict]:
    pairs = defaultdict(list)
    for r in rows:
        pairs[(r["fmt"], r["dst"], r["set"])].append(r)
    out = []
    for (s, d, st), rs in sorted(pairs.items(), key=lambda kv: (list(PAIRS).index(kv[0][0]), kv[0][1], kv[0][2])):
        entry = {"pair": f"{s} -> {d}", "set": st, "files": len(rs)}
        for side in ("ours", "lo"):
            agg = {}
            for line in LINES:
                vals = [r[side]["score"][line] for r in rs if line in r[side]["score"]]
                if vals:
                    agg[line] = (sum(v[0] for v in vals), sum(v[1] for v in vals), sum(v[2] for v in vals))
            secs = [r[side]["seconds"] for r in rs if r[side]["seconds"] is not None]
            mems = [r[side]["mem_mb"] for r in rs if r[side]["mem_mb"] is not None]
            added = [r[side]["added_mb"] for r in rs if r[side]["added_mb"] is not None]
            entry[side] = {"lines": agg, "failed": sum(1 for r in rs if r[side]["error"]),
                           "not_opened": sum(1 for r in rs if not r[side]["opened"]),
                           "problems": sum(1 for r in rs if r[side]["problems"]),
                           "seconds": statistics.median(secs) if secs else None, "total_s": sum(secs),
                           "mem_mb": statistics.median(mems) if mems else None,
                           "added_mb": statistics.median(added) if added else None,
                           "routes": dict(Counter(r[side]["route"] for r in rs))}
        out.append(entry)
    return out


def verdict(e: dict, tie: float = 1.0) -> tuple[str, list[str]]:
    """'moves' when ours wins or ties every line (a tie: within `tie` points of the source count), else the lines lost."""
    lost = []
    for line, (k, t, _o) in e["lo"]["lines"].items():
        ko, to, _ = e["ours"]["lines"].get(line, (0, t, 0))
        if t and 100 * (ko - k) / t < -tie:
            lost.append(f"{line} {_pct(ko, to)} vs {_pct(k, t)}")
    for key, label in (("failed", "failed"), ("not_opened", "didn't open"), ("problems", "broke a rule")):
        if e["ours"][key] > e["lo"][key]:
            lost.append(f"{label}: {e['ours'][key]} vs {e['lo'][key]}")
    if e["ours"]["seconds"] is not None and e["lo"]["seconds"] is not None and e["ours"]["seconds"] > e["lo"]["seconds"]:
        lost.append(f"time {e['ours']['seconds']:.2f} vs {e['lo']['seconds']:.2f} s")
    if e["ours"]["mem_mb"] is not None and e["lo"]["mem_mb"] is not None and e["ours"]["mem_mb"] > e["lo"]["mem_mb"]:
        lost.append(f"memory {e['ours']['mem_mb']:.0f} vs {e['lo']['mem_mb']:.0f} MB")
    return ("moves" if not lost else "loses"), lost


def report_md(summary: list[dict]) -> str:
    out = [("| Pair | Files | Words ours / LO (precision) | Headings | List items | Table cells | Links | Pictures | "
            "Footnotes | Failed | Didn't open | Broke a rule | Time median s | Memory MB (added) | Verdict |"),
           "|---|---:|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for e in summary:
        o, lo = e["ours"], e["lo"]
        cells = []
        for line in LINES:
            if line not in lo["lines"] and line not in o["lines"]:
                cells.append("n/a")
                continue
            a = o["lines"].get(line, (0, 0, 0))
            b = lo["lines"].get(line, (0, 0, 0))
            if line == "words":
                cells.append(f"{_pct(a[0], a[1])} ({_pct(a[0], a[2])}) / {_pct(b[0], b[1])} ({_pct(b[0], b[2])})")
            else:
                cells.append(f"{a[0]}/{a[1]} / {b[0]}/{b[1]}")
        v, lost = verdict(e)
        out.append(f"| {e['pair']} ({e['set']}) | {e['files']} | " + " | ".join(cells)
                   + f" | {o['failed']} / {lo['failed']} | {o['not_opened']} / {lo['not_opened']} | "
                   f"{o['problems']} / {lo['problems']} | {o['seconds'] or 0:.3f} / {lo['seconds'] or 0:.3f} | "
                   f"{o['mem_mb'] or 0:.0f} ({o['added_mb'] or 0:.0f}) / {lo['mem_mb'] or 0:.0f} ({lo['added_mb'] or 0:.0f})"
                   f" | {v}{': ' + '; '.join(lost) if lost else ''} |")
    return "\n".join(out)


# ---- the counter's control

def control(work: Path, gen_counts: dict) -> str:
    """Kept outputs made worse on purpose: half of the words taken out, and tables flattened into paragraphs. Scored
    the same way, they must come out clearly lower than the outputs they were made from."""
    import lxml.html
    rows = json.loads((work / "scores.json").read_text(encoding="utf-8"))
    runs = json.loads((work / "runs.json").read_text(encoding="utf-8"))
    picked = [r for r in rows if r["dst"] in ("docx", "odt") and r["set"] == "gen" and r["lo"]["score"]][:8]
    picked += [r for r in rows if r["dst"] == "html" and r["set"] == "gen"][:4]
    cdir = work / "control"
    shutil.rmtree(cdir, ignore_errors=True)
    cdir.mkdir()
    lines = ["| Output | Words kept: as made / half dropped | Table cells: as made / flattened |", "|---|---|---|"]
    for r in picked:
        side = "lo"
        kept = Path(runs[r["id"]]["runs"][side][0]["kept"])
        src = _ref_counts(runs[r["id"]], gen_counts)
        html_path = (work / "read" / side / f"{kept.stem}.html") if r["dst"] != "html" else kept
        text = html_path.read_bytes().decode("utf-8", "replace")
        root = lxml.html.document_fromstring(text)
        # half the words: every other word of each text node goes
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            for attr in ("text", "tail"):
                v = getattr(el, attr)
                if v and v.strip():
                    words = v.split(" ")
                    setattr(el, attr, " ".join(w for i, w in enumerate(words) if i % 2 == 0))
        half = lxml.html.tostring(root, encoding="unicode")
        root = lxml.html.document_fromstring(text)
        for table in root.xpath("//table"):
            div = lxml.html.Element("div")
            for cell in table.xpath(".//td|.//th"):
                p = lxml.html.Element("p")
                p.text = cell.text_content()
                div.append(p)
            table.getparent().replace(table, div)
        flat = lxml.html.tostring(root, encoding="unicode")
        base = _score(src, count_html(text), "html")
        h = _score(src, count_html(half), "html")
        f = _score(src, count_html(flat), "html")
        w = lambda s: _pct(s["words"][0], s["words"][1])
        c = lambda s: _pct(s["table_cells"][0], s["table_cells"][1]) if s.get("table_cells", (0, 0))[1] else "n/a"
        lines.append(f"| {r['id']} | {w(base)} / {w(h)} | {c(base)} / {c(f)} |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    one = sub.add_parser("one")
    for a in ("side", "src", "dst", "out"):
        one.add_argument(a)
    run = sub.add_parser("run")
    run.add_argument("work", type=Path)
    run.add_argument("--corpus", type=Path)
    run.add_argument("--gen", type=Path)
    run.add_argument("--runs", type=int, default=3)
    run.add_argument("--only")
    run.add_argument("--limit", type=int, default=0)
    run.add_argument("--budget", type=float, default=0)
    ref = sub.add_parser("refresh")
    ref.add_argument("work", type=Path)
    rep = sub.add_parser("report")
    rep.add_argument("work", type=Path)
    rep.add_argument("--gen", type=Path)
    ctl = sub.add_parser("control")
    ctl.add_argument("work", type=Path)
    ctl.add_argument("--gen", type=Path)
    a = ap.parse_args()
    if a.cmd == "one":
        worker(a.side, a.src, a.dst, a.out)
        return
    if a.cmd == "run":
        run_all(a.work, a.corpus, a.gen, a.runs, set(a.only.split(",")) if a.only else None, a.limit,
                a.budget)
        return
    if a.cmd == "refresh":
        refresh_ours(a.work)
        return
    gen_counts = {}
    if a.gen and (a.gen / "counts.json").exists():
        gen_counts = {str(Path(k)): v for k, v in json.loads((a.gen / "counts.json").read_text(encoding="utf-8")).items()}
    if a.cmd == "report":
        rows = evaluate(a.work, gen_counts)
        summary = summarize(rows)
        (a.work / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        print(report_md(summary))
    else:
        print(control(a.work, gen_counts))


if __name__ == "__main__":
    main()
