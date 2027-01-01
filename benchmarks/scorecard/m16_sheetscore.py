"""M16 16d-1: spreadsheets into csv, ods and xlsx, officeport against LibreOffice.

    python benchmarks/scorecard/m16_sheetscore.py run <work dir> --set work/m16/sheets --profile <LibreOffice profile>
                                                  [--runs 3] [--budget seconds] [--sets s0,s1,...]
    python benchmarks/scorecard/m16_sheetscore.py score <work dir> --set work/m16/sheets --profile <profile>
                                                  [--out work/m16/results-16d1.md]

run: each conversion goes through pipeline.convert in a process of its own, "ours" as Latheport is now and "lo" with
the officeport step taken out of the registry (the route Latheport took before: LibreOffice as documents.py runs it,
its profile a copy of --profile under the work dir's LOCALAPPDATA). The two take turns, the first one alternating
between files and runs; the first run's outputs are kept. Resumable (results.jsonl).
  time    the pipeline.convert call, median of the runs
  memory  the worker's peak working set plus the peak of each process it started, median of the runs

score (one reader for both sides; the truth is the workbook the test set was made from, its "twin" xlsx, read by
openpyxl; csv and dbf sources have their rows in a JSON):
  content  each output read back by an independent reader: xlsx by openpyxl; ods by LibreOffice's xlsx of it read
           by openpyxl; csv as text. Counted item by item against the truth: sheets (name, order, hidden), values and
           their types, formulas, formulas' values, number formats, styles (font, fill, border, alignment, one item
           each), merged ranges, column widths (within 2 % or 0.25 of a character), row heights (0.5 pt), hidden rows
           and columns, frozen panes, defined names.
  opens    every xlsx and ods output: openpyxl loads the xlsx, and LibreOffice reads the file (its xlsx of it holds
           as many cells with a value as openpyxl finds in ours).
  look     source (csv and dbf too, as LibreOffice opens them) and both outputs drawn by one renderer: LibreOffice to PDF, the pages drawn by PDFium at 50 dpi;
           SSIM (grey, Gaussian window 1.5) of each page against the source's page of the same number (a page one
           side lacks scores 0); the mean over the pages. The 50,000-row set is left out of the look (its PDF is
           thousands of pages; the same code draws the 40 and 2,000-row sets).
  control  our xlsx and ods written with the merged ranges taken out must score lower on content."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

SOFFICE = r"C:\Program Files\LibreOffice\program\soffice.com"
SCOPE = {"csv": ["ods"], "dbf": ["csv", "ods", "xlsx"], "ods": ["csv", "xlsx"], "xlsb": ["csv", "ods", "xlsx"],
         "xlsm": ["csv", "ods", "xlsx"], "xlsx": ["ods"], "xltx": ["csv", "ods", "xlsx"]}
LOOK_SETS = ("s0", "s1", "s2", "s3", "m4")
DPI = 50


# ---- one conversion, in its own process

def worker(side: str, src: str, dst: str, out: str) -> None:
    import psutil

    from latheport import pipeline, registry
    from latheport.detect import detect
    registry._ensure_loaded()
    if side == "lo":
        for k in list(registry._edges):
            registry._edges[k] = [e for e in registry._edges[k] if e.func.__name__ != "sheet_convert"]
    registry._route_cache.clear()
    route = registry.find_route(detect(Path(src)), dst)
    me = psutil.Process()
    t = time.perf_counter()
    err = None
    try:
        written = str(pipeline.convert(src, dst, out))
    except Exception as exc:  # noqa: BLE001 - a failure is a row
        written, err = None, f"{type(exc).__name__}: {exc}"[:400]
    took = time.perf_counter() - t
    print("RESULT " + json.dumps({"seconds": took, "steps": [e.func.__name__ for e in route.edges], "written": written,
                                  "error": err, "peak": me.memory_info().peak_wset, "pid": me.pid}), flush=True)


def run_one(side: str, src: Path, dst: str, out: Path, env: dict, timeout: float = 900) -> dict:
    import psutil
    out.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-I", __file__, "one", side, str(src), dst, str(out)]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         errors="replace", env=env, cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc = psutil.Process(p.pid)
    child_peak: dict[int, int] = {}
    deadline = time.monotonic() + timeout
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
    # the venv's python.exe is a launcher: the worker (the real interpreter) is one of its children; its own exact
    # peak stands for it, every other process of the tree (LibreOffice) is counted from its sampled peak
    r["children_peak"] = sum(v for pid, v in child_peak.items() if pid != r.get("pid"))
    r["mem_mb"] = (r["peak"] + r["children_peak"]) / 2**20
    return r


def manifest(folder: Path) -> list[dict]:
    return json.loads((folder / "manifest.json").read_text(encoding="utf-8"))


def jobs(folder: Path, sets: str = "", kinds: str = "", outs: str = "") -> list[tuple[dict, str]]:
    out = []
    for m in manifest(folder):
        if sets and m["set"] not in sets.split(","):
            continue
        if kinds and m["kind"] not in kinds.split(","):
            continue
        for o in SCOPE[m["kind"]]:
            if outs and o not in outs.split(","):
                continue
            out.append((m, o))
    return out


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
    todo = jobs(Path(a.set), a.sets, a.kinds, a.outs)
    for run in range(a.runs):
        for i, (m, out) in enumerate(todo):
            sides = ["ours", "lo"] if (run + i) % 2 == 0 else ["lo", "ours"]
            for side in sides:
                if (m["file"], out, run, side) in done:
                    continue
                if a.budget and time.monotonic() - start > a.budget:
                    print("budget used; run again to go on")
                    return
                dest = work / side / f"run{run}" / m["file"].replace(".", "_") / out
                if dest.exists():
                    shutil.rmtree(dest)
                r = run_one(side, Path(a.set) / m["file"], out, dest, env)
                r.update(file=m["file"], out=out, run=run, side=side)
                with log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(r) + "\n")
                print(f"{run} {side:4} {out} {m['file']}: {r.get('seconds')} {r.get('error') or ''}"[:200], flush=True)


# ---- reading back

def lo_convert(files: list[Path], outdir: Path, fmt: str, profile: Path, per_call: int = 8) -> None:
    """LibreOffice converts files (names must be unique) in calls of a few, as documents.py runs it."""
    outdir.mkdir(parents=True, exist_ok=True)
    for k in range(0, len(files), per_call):
        part = [f for f in files[k:k + per_call] if not (outdir / (f.stem + "." + fmt)).exists()]
        if not part:
            continue
        cmd = [SOFFICE, "--headless", "--norestore", "--nolockcheck", "--nodefault",
               f"-env:UserInstallation={profile.resolve().as_uri()}", "--convert-to", fmt, "--outdir", str(outdir)]
        p = subprocess.Popen(cmd + [str(f) for f in part], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            p.communicate(timeout=300 * len(part))
        except subprocess.TimeoutExpired:
            import psutil
            for c in psutil.Process(p.pid).children(recursive=True):  # what this call started, by PID
                c.kill()
            p.kill()
            p.communicate()
            print("LibreOffice timed out on", [f.name for f in part], flush=True)


def _fmt_norm(code) -> str:
    code = (code or "General").strip()
    if code.lower() == "general":
        return "general"
    code = re.sub(r"\[\$-[0-9A-Fa-f]+\]", "", code)
    code = re.sub(r"\[\$([^\]-]*)(-[0-9A-Fa-f]+)?\]", r"\1", code)
    code = code.replace("\\", "").replace('"', "")
    code = re.sub(r";@$", "", code)
    return code.lower()


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))


def _dtkey(v):
    if isinstance(v, dt.datetime):
        return ("dt", v.replace(microsecond=0) + dt.timedelta(seconds=round(v.microsecond / 1e6)))
    if isinstance(v, dt.date):
        return ("dt", dt.datetime(v.year, v.month, v.day))  # noqa: DTZ001 - sheet dates have no zone
    if isinstance(v, dt.time):
        return ("t", v.hour * 3600 + v.minute * 60 + v.second + round(v.microsecond / 1e6))
    if isinstance(v, dt.timedelta):
        return ("t", round(v.total_seconds()))
    return None


def same_value(t, o) -> bool:
    """A cell's value kept: equal numbers (to 1e-9), dates and times (to the second), text, true/false, errors."""
    if t is None:
        return o is None or o == ""
    if isinstance(t, bool):
        return isinstance(o, bool) and o == t
    tn, on = _num(t), _num(o)
    if tn is not None:
        return on is not None and _close(tn, on)
    tk = _dtkey(t)
    if tk is not None:
        ok = _dtkey(o)
        if ok is None:
            return False
        if tk[0] == "t" and ok[0] == "dt":  # a time of day read as a date-time on day 0
            ok = ("t", ok[1].hour * 3600 + ok[1].minute * 60 + ok[1].second)
        if tk[0] == "t" and ok[0] == "t":
            return abs(tk[1] - ok[1]) % 86400 in (0, 1, 86399) or abs(tk[1] - ok[1]) <= 1
        return tk == ok or (tk[0] == ok[0] == "dt" and abs((tk[1] - ok[1]).total_seconds()) <= 1)
    return str(t) == str(o)


def _formula_norm(f: str) -> str:
    f = f.lstrip("=").replace(" ", "").upper()
    f = re.sub(r"_XLFN\.", "", f)
    return f


def _color(c) -> str | None:
    if c is None:
        return None
    t = getattr(c, "type", None)
    if t == "rgb" and isinstance(c.rgb, str):
        return c.rgb[-6:].upper() if c.rgb[-6:].upper() != "000000" or True else None
    if t == "theme":
        return {0: "FFFFFF", 1: "000000"}.get(c.theme, f"theme{c.theme}")
    if t == "indexed":
        return {64: None, 8: "000000", 9: "FFFFFF"}.get(c.indexed, f"idx{c.indexed}")
    return None


def _font(f) -> tuple:
    color = _color(f.color) or "000000"
    return (f.name, round(float(f.sz or 11), 1), bool(f.b), bool(f.i), (f.u or None) if f.u != "none" else None,
            bool(f.strike), color)


def _fill(fl):
    if fl is None or getattr(fl, "fill_type", None) in (None, "none"):
        return None
    return _color(fl.fgColor) or _color(fl.start_color)


def _border(b) -> tuple:
    out = []
    for s in ("left", "right", "top", "bottom"):
        side = getattr(b, s)
        style = side.style if side is not None else None
        out.append((style, (_color(side.color) or "000000") if style else None))
    return tuple(out)


def _align(a) -> tuple:
    h = a.horizontal if a.horizontal not in ("general",) else None
    v = a.vertical if a.vertical not in ("bottom",) else None
    return (h, v, bool(a.wrap_text), int(a.indent or 0), int(a.text_rotation or 0))


DEFAULT_FONT = ("Calibri", 11.0, False, False, None, False, "000000")


def view_xlsx(path: Path) -> dict:
    """What an xlsx holds, as openpyxl reads it."""
    import warnings

    import openpyxl
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wf = openpyxl.load_workbook(path)
        wv = openpyxl.load_workbook(path, data_only=True)
    v = {"sheets": [(ws.title, ws.sheet_state) for ws in wf.worksheets], "values": {}, "formulas": {}, "cached": {},
         "fmt": {}, "font": {}, "fill": {}, "border": {}, "align": {}, "merges": set(), "widths": {}, "heights": {},
         "hrows": set(), "hcols": set(), "freeze": {}, "names": {}}
    for ws, wsv in zip(wf.worksheets, wv.worksheets):
        t = ws.title
        for row in ws.iter_rows():
            for c in row:
                val = c.value
                key = (t, c.row, c.column)
                cached = wsv.cell(c.row, c.column).value
                if isinstance(val, str) and val.startswith("=") and c.data_type == "f":
                    v["formulas"][key] = _formula_norm(val)
                    v["cached"][key] = cached
                    v["values"][key] = cached
                elif hasattr(val, "text") and c.data_type == "f":  # array formula
                    v["formulas"][key] = _formula_norm(str(val.text))
                    v["cached"][key] = cached
                    v["values"][key] = cached
                elif val is not None:
                    v["values"][key] = val
                if val is None and not c.has_style:
                    continue
                if val is not None:
                    v["fmt"][key] = _fmt_norm(c.number_format)
                v["font"][key] = _font(c.font)
                v["fill"][key] = _fill(c.fill)
                v["border"][key] = _border(c.border)
                v["align"][key] = _align(c.alignment)
        for m in ws.merged_cells.ranges:
            v["merges"].add((t, str(m)))
        for letter, d in ws.column_dimensions.items():
            lo, hi = (d.min, d.max) if d.min and d.max else (None, None)
            from openpyxl.utils import column_index_from_string
            c0 = column_index_from_string(letter)
            cols = range(lo, hi + 1) if lo and hi and hi - lo < 1000 else [c0]
            for c in cols:
                if (d.customWidth or d.width not in (None, 13.0)) and d.width is not None:
                    v["widths"][(t, c)] = float(d.width)
                if d.hidden:
                    v["hcols"].add((t, c))
        # a column the file gives no width of has the sheet's default one (LibreOffice's xlsx makes the commonest
        # width the default and leaves those columns out)
        default_w = ws.sheet_format.defaultColWidth
        if default_w is not None:
            for c in range(1, (ws.max_column or 0) + 1):
                v["widths"].setdefault((t, c), float(default_w))
        for r, d in ws.row_dimensions.items():
            if d.height is not None and d.customHeight:
                v["heights"][(t, r)] = float(d.height)
            if d.hidden:
                v["hrows"].add((t, r))
        if ws.freeze_panes:
            v["freeze"][t] = ws.freeze_panes
    dn = wf.defined_names
    for name, d in (dn.items() if hasattr(dn, "items") else [(d.name, d) for d in dn]):
        v["names"][name] = _formula_norm(d.attr_text or "")
    return v


def score_against(truth: dict, out: dict | None) -> dict:
    """{category: [kept, of]} of an output's view against the truth's."""
    s = {k: [0, 0] for k in ("sheets", "values", "formulas", "cached", "formats", "styles", "merges", "widths",
                             "heights", "hidden", "freeze", "names")}
    if out is None:
        for k, n in (("sheets", len(truth["sheets"])), ("values", len(truth["values"])),
                     ("formulas", len(truth["formulas"])), ("cached", len(truth["cached"])),
                     ("formats", sum(1 for f in truth["fmt"].values() if f != "general")),
                     ("merges", len(truth["merges"])), ("widths", len(truth["widths"])),
                     ("heights", len(truth["heights"])), ("hidden", len(truth["hrows"]) + len(truth["hcols"])),
                     ("freeze", len(truth["freeze"])), ("names", len(truth["names"]))):
            s[k][1] = n
        return s
    for i, (name, state) in enumerate(truth["sheets"]):
        s["sheets"][1] += 1
        if i < len(out["sheets"]) and out["sheets"][i] == (name, state):
            s["sheets"][0] += 1
    for key, val in truth["values"].items():
        s["values"][1] += 1
        if same_value(val, out["values"].get(key)):
            s["values"][0] += 1
    for key, f in truth["formulas"].items():
        s["formulas"][1] += 1
        if out["formulas"].get(key) == f:
            s["formulas"][0] += 1
    for key, val in truth["cached"].items():
        s["cached"][1] += 1
        if same_value(val, out["values"].get(key)):
            s["cached"][0] += 1
    for key, f in truth["fmt"].items():
        if f == "general":
            continue
        s["formats"][1] += 1
        if out["fmt"].get(key) == f:
            s["formats"][0] += 1
    for key, font in truth["font"].items():
        parts = [("font", font, DEFAULT_FONT), ("fill", truth["fill"].get(key), None),
                 ("border", truth["border"].get(key), ((None, None),) * 4),
                 ("align", truth["align"].get(key), (None, None, False, 0, 0))]
        for cat, want, default in parts:
            if want == default or want is None and default is None:
                continue
            s["styles"][1] += 1
            got = out[cat].get(key, default)
            if got == want:
                s["styles"][0] += 1
    for m in truth["merges"]:
        s["merges"][1] += 1
        s["merges"][0] += m in out["merges"]
    for key, w in truth["widths"].items():
        s["widths"][1] += 1
        o = out["widths"].get(key)
        if o is not None and abs(o - w) <= max(0.25, 0.02 * w):
            s["widths"][0] += 1
    for key, h in truth["heights"].items():
        s["heights"][1] += 1
        o = out["heights"].get(key)
        if o is not None and abs(o - h) <= 0.5:
            s["heights"][0] += 1
    for key in truth["hrows"]:
        s["hidden"][1] += 1
        s["hidden"][0] += key in out["hrows"]
    for key in truth["hcols"]:
        s["hidden"][1] += 1
        s["hidden"][0] += key in out["hcols"]
    for sheet, ref in truth["freeze"].items():
        s["freeze"][1] += 1
        s["freeze"][0] += out["freeze"].get(sheet) == ref
    for name, f in truth["names"].items():
        s["names"][1] += 1
        s["names"][0] += out["names"].get(name) == f
    return s


# ---- csv and dbf truths, csv outputs

def truth_rows(folder: Path, m: dict) -> dict:
    """A view of a csv or dbf source's truth: values only (and their types), in sheet 1."""
    data = json.loads((folder / m["truth"]).read_text(encoding="utf-8"))
    rows = data["rows"]
    v = {"sheets": [], "values": {}, "formulas": {}, "cached": {}, "fmt": {}, "font": {}, "fill": {}, "border": {},
         "align": {}, "merges": set(), "widths": {}, "heights": {}, "hrows": set(), "hcols": set(), "freeze": {},
         "names": {}, "rows_only": True}
    for r, row in enumerate(rows, 1):
        for c, val in enumerate(row, 1):
            if val is None or val == "":
                continue
            if isinstance(val, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?", val):
                val = dt.datetime.fromisoformat(val)
            elif isinstance(val, str) and re.fullmatch(r"\d{2}:\d{2}:\d{2}", val):
                val = dt.time.fromisoformat(val)
            v["values"][(None, r, c)] = val
    return v


def first_sheet(view: dict) -> dict:
    """The view of an output with its first sheet's cells keyed as (None, row, col)."""
    if not view["sheets"]:
        return {"values": {}}
    first = view["sheets"][0][0]
    return {"values": {(None, r, c): val for (t, r, c), val in view["values"].items() if t == first}}


def csv_view(path: Path) -> dict:
    """A csv output read as text (its encoding found as Latheport finds it), values parsed back: numbers (with
    grouping and percent signs), dates and times in the usual spellings, TRUE/FALSE; else text."""
    import csv
    import io

    from latheport.textfile import decode
    text = decode(path.read_bytes())
    delim = "," if text.count(",") >= text.count(";") else ";"
    vals = {}
    for r, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=delim), 1):
        for c, cell in enumerate(row, 1):
            if cell != "":
                vals[(None, r, c)] = parse_text(cell)
    return {"values": vals}


_DT_FORMATS = ["%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y", "%m/%d/%y",
               "%d/%m/%Y", "%m/%d/%Y %H:%M:%S", "%m/%d/%y %H:%M", "%m/%d/%Y %H:%M", "%d-%b-%y"]


def parse_text(s: str):
    t = s.strip()
    if t.upper() in ("TRUE", "FALSE"):
        return t.upper() == "TRUE"
    m = re.fullmatch(r"\(?-?\$?[\d,]*\.?\d+(?:[eE][-+]?\d+)?%?\)?", t)
    if m and re.search(r"\d", t) and not re.fullmatch(r"0\d+", t):
        neg = t.startswith(("(", "-"))
        body = t.strip("()").lstrip("-").lstrip("$").replace(",", "")
        pct = body.endswith("%")
        try:
            x = float(body.rstrip("%"))
            x = -x if neg else x
            return x / 100 if pct else x
        except ValueError:
            pass
    for f in _DT_FORMATS:
        try:
            return dt.datetime.strptime(t, f)  # noqa: DTZ007 - text dates have no zone
        except ValueError:
            pass
    for f in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p"):
        try:
            return dt.datetime.strptime(t, f).time()  # noqa: DTZ007
        except ValueError:
            pass
    return s


def score_values(truth: dict, out: dict | None) -> dict:
    s = {"values": [0, 0]}
    for key, val in truth["values"].items():
        s["values"][1] += 1
        if out is not None and same_value(val, out["values"].get(key)):
            s["values"][0] += 1
    return s


# ---- look

def pages(pdf: Path, limit: int = 400) -> list:
    import pypdfium2 as pdfium
    if not pdf.exists():
        return []
    doc = pdfium.PdfDocument(str(pdf))
    try:
        return [doc[i].render(scale=DPI / 72, fill_color=(255, 255, 255, 255)).to_pil().convert("L")
                for i in range(min(len(doc), limit))]
    finally:
        doc.close()


def ssim(a, b) -> float:
    import numpy as np
    from PIL import Image
    from scipy.ndimage import gaussian_filter
    if a.size != b.size:
        b = b.resize(a.size, Image.LANCZOS)
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu1, mu2 = gaussian_filter(a, 1.5), gaussian_filter(b, 1.5)
    s11 = gaussian_filter(a * a, 1.5) - mu1 ** 2
    s22 = gaussian_filter(b * b, 1.5) - mu2 ** 2
    s12 = gaussian_filter(a * b, 1.5) - mu1 * mu2
    m = ((2 * mu1 * mu2 + c1) * (2 * s12 + c2)) / ((mu1 ** 2 + mu2 ** 2 + c1) * (s11 + s22 + c2))
    return float(m.mean())


def look(src_pages: list, out_pages: list) -> tuple[float, int, int]:
    n = max(len(src_pages), len(out_pages))
    if n == 0:
        return 0.0, 0, 0
    total = 0.0
    for i in range(n):
        if i < len(src_pages) and i < len(out_pages):
            total += ssim(src_pages[i], out_pages[i])
    return total / n, len(src_pages), len(out_pages)


# ---- the score command

def _out_file(work: Path, side: str, m: dict, out: str) -> Path | None:
    d = work / side / "run0" / m["file"].replace(".", "_") / out
    if not d.exists():
        return None
    files = [p for p in d.iterdir() if p.is_file() and p.suffix.lower() == "." + out]
    return files[0] if files else None


def cmd_score(a) -> None:
    work, folder = Path(a.work), Path(a.set)
    prof = work / "score-profile"
    if not prof.exists():
        shutil.copytree(a.profile, prof)
    stage = work / "stage"
    stage.mkdir(exist_ok=True)
    rb = work / "readback"
    todo = jobs(folder, a.sets)
    outs = {}
    for m, out in todo:
        for side in ("ours", "lo"):
            p = _out_file(work, side, m, out)
            if p is None:
                continue
            name = f"{side}__{m['file'].replace('.', '_')}__{out}.{out}"
            q = stage / name
            if not q.exists():
                shutil.copyfile(p, q)
            outs[(m["file"], out, side)] = q
    # LibreOffice reads every xlsx and ods output back (opens; ods -> xlsx for content)
    lo_convert([q for (f, o, s), q in outs.items() if o in ("ods", "xlsx")], rb, "xlsx", prof)
    # the look: sources and outputs to PDF
    look_files = [folder / m["file"] for m in manifest(folder) if m["set"] in LOOK_SETS]
    look_src = []
    for f in look_files:
        q = stage / ("src__" + f.name.replace(".", "_") + f.suffix)
        if not q.exists():
            shutil.copyfile(f, q)
        look_src.append(q)
    look_out = [q for (f, o, s), q in outs.items() if o in ("ods", "xlsx") and f.split(".")[0] in LOOK_SETS]
    if not a.no_look:
        lo_convert(look_src + look_out, work / "pdf", "pdf", prof)
    results = []
    truths = {}
    for m, out in todo:
        if m["kind"] in ("csv", "dbf"):
            truth = truth_rows(folder, m)
        else:
            truth = truths.get(m["truth"])
            if truth is None:
                truth = truths[m["truth"]] = view_xlsx(folder / m["truth"])
        row = {"file": m["file"], "kind": m["kind"], "out": out, "set": m["set"]}
        for side in ("ours", "lo"):
            q = outs.get((m["file"], out, side))
            view = None
            opens = None
            if q is not None:
                try:
                    if out == "csv":
                        view = csv_view(q)
                    elif out == "xlsx":
                        view = view_xlsx(q)
                        opens = _opens(view, rb / (q.stem + ".xlsx"))
                    else:
                        back = rb / (q.stem + ".xlsx")
                        view = view_xlsx(back) if back.exists() else None
                        opens = view is not None
                except Exception as exc:  # noqa: BLE001 - an output that can't be read scores nothing
                    print("can't read", q.name, type(exc).__name__, exc, flush=True)
                    view = None
                    opens = False
            if out == "csv" or truth.get("rows_only"):
                if out != "csv" and view is not None:
                    view = first_sheet(view)
                if out == "csv" and not truth.get("rows_only"):
                    t1 = first_sheet(truth)
                    sc = score_values(t1, view)
                else:
                    sc = score_values(truth, view)
            else:
                sc = score_against(truth, view)
            row[side] = {"content": sc, "opens": opens}
            if m["set"] in LOOK_SETS and out in ("ods", "xlsx") and not a.no_look:
                src_pdf = work / "pdf" / ("src__" + m["file"].replace(".", "_") + ".pdf")
                out_pdf = work / "pdf" / (f"{side}__{m['file'].replace('.', '_')}__{out}.pdf")
                row[side]["look"] = look(pages(src_pdf), pages(out_pdf))
        results.append(row)
        print(m["file"], out, {s: _pct(row[s]["content"]) for s in ("ours", "lo")},
              {s: row[s].get("look", (None,))[0] for s in ("ours", "lo")}, flush=True)
    (work / "scores.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")


def _opens(view: dict, lo_back: Path) -> bool:
    """openpyxl loaded it (view given) and LibreOffice's xlsx of it has the same number of cells with a value."""
    if not lo_back.exists():
        return False
    try:
        back = view_xlsx(lo_back)
    except Exception:  # noqa: BLE001
        return False
    return len(back["values"]) >= len([v for v in view["values"].values() if v is not None])


def _pct(sc: dict) -> str:
    k = sum(v[0] for v in sc.values())
    n = sum(v[1] for v in sc.values())
    return f"{k}/{n}"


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
    r.add_argument("--sets", default="")
    r.add_argument("--kinds", default="")
    r.add_argument("--outs", default="")
    s = sub.add_parser("score")
    s.add_argument("work")
    s.add_argument("--set", required=True)
    s.add_argument("--profile", required=True)
    s.add_argument("--sets", default="")
    s.add_argument("--no-look", action="store_true")
    a = ap.parse_args()
    {"run": cmd_run, "score": cmd_score}[a.cmd](a)


if __name__ == "__main__":
    main()
