"""M16 16d-1: the spreadsheet test set, made here (no downloads), seeded.

    python benchmarks/scorecard/m16_sheets.py <out dir> --profile <LibreOffice profile folder>

Workbooks are built in code with openpyxl (the independent model) and written as:
  xlsx, xlsm, xltx  by openpyxl, then the values of formula cells put in (openpyxl keeps none), xlsm and xltx with
                    their own content types;
  xlsb              by officeport/tests/xlsbmake.py, a minimal writer made from [MS-XLSB];
  ods               by LibreOffice from the xlsx;
  csv, dbf          by this script, from the same rows.
Every workbook has: sheets in order with one hidden; values of every type (numbers big and small, text in Latin,
Arabic and Chinese, long text, dates, date-times, times, true/false, an error); formulas with their values (one
across sheets, one through a defined name); number formats; merged ranges; column widths and row heights; hidden
rows and columns; fonts, fills, borders, alignment and wrap; frozen panes; defined names. Sizes: 40 rows (four
variants), 2,000 and 50,000 rows. manifest.json lists each file with its twin (the xlsx holding its truth) or, for
csv and dbf, a truth JSON of the rows written."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OFFICEPORT_TESTS = ROOT.parent / "officeport" / "tests"
SOFFICE = r"C:\Program Files\LibreOffice\program\soffice.com"

LATIN = ["Alder", "Birch", "Cedar", "Delta", "Ember", "Fjord", "Garnet", "Harbor", "Iris", "Juniper", "Kestrel",
         "Lumen", "Maple", "Nimbus", "Orchid", "Pioneer", "Quartz", "Raven", "Sierra", "Tundra", "Umber", "Vale",
         "Willow", "Xenon", "Yarrow", "Zephyr", "café", "naïve", "Ångström", "Straße"]
ARABIC = ["مرحبا", "شركة", "مدينة", "كتاب", "سوق", "بحر", "جبل", "نهر", "قمر", "شمس", "مكتب", "طريق"]
CHINESE = ["你好", "公司", "城市", "书籍", "市场", "海洋", "山脉", "河流", "月亮", "太阳", "办公室", "道路"]
HEAD = ["ID", "Name", "Amount", "Big", "Small", "Percent", "Date", "When", "Time", "Flag", "Note", "Double",
        "Rounded", "Label"]
FORMATS = ["0", "0.00", "#,##0", "#,##0.00", "0%", "0.00%", "0.00E+00", "yyyy-mm-dd", "dd/mm/yyyy", "d-mmm-yy",
           "h:mm:ss", "h:mm AM/PM", "yyyy-mm-dd hh:mm", '"$"#,##0.00;[Red]-"$"#,##0.00', "#,##0.00 \"kg\"", "@",
           "[h]:mm:ss", "0.000"]


def words(rng: random.Random, n: int, script: str) -> str:
    pool = {"latin": LATIN, "arabic": ARABIC, "chinese": CHINESE}[script]
    sep = "" if script == "chinese" else " "
    return sep.join(rng.choice(pool) for _ in range(n))


def build(variant: int, n: int, seed: int):
    """(openpyxl workbook, cached formula values {(sheet, "A1"): value}, the Data rows as plain values)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.workbook.defined_name import DefinedName

    rng = random.Random(seed)
    wb = Workbook()
    ws = wb.active
    data_name = {0: "Data", 1: "Data", 2: "بيانات", 3: "数据 2024"}.get(variant, "Data")
    ws.title = data_name
    cached = {}
    bold = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="305496")
    thin = Side("thin", color="808080")
    for c, h in enumerate(HEAD, 1):
        cell = ws.cell(1, c, h)
        cell.font, cell.fill = bold, head_fill
        cell.border = Border(bottom=Side("medium", color="000000"))
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 22
    wrap = Alignment(wrap_text=True, vertical="top")
    rows = []
    q = f"'{data_name}'" if not re.fullmatch(r"[A-Za-z]+", data_name) else data_name
    for i in range(n):
        r = i + 2
        script = ["latin", "arabic", "chinese"][i % 3] if variant != 0 else "latin"
        name = words(rng, rng.randint(1, 3), script)
        amount = round(rng.uniform(-10_000, 100_000), 2)
        big = rng.randint(10**9, 9 * 10**14)
        small = rng.uniform(1e-7, 1e-3)
        pct = round(rng.random(), 4)
        day = dt.datetime(2000, 1, 1) + dt.timedelta(days=rng.randint(0, 11_000))  # noqa: DTZ001 - sheet dates have no zone
        when = day + dt.timedelta(minutes=rng.randint(0, 1439))
        tm = dt.time(rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59))
        flag = rng.random() < 0.5
        note = ""
        if i % 7 == 0:
            note = words(rng, 30, script)
        elif i % 3 == 1:
            note = words(rng, 3, script)
        values = [i + 1, name, amount, big, small, pct, day, when, tm, flag, note or None]
        for c, v in enumerate(values, 1):
            if v is not None:
                ws.cell(r, c, v)
        ws.cell(r, 3).number_format = "#,##0.00"
        ws.cell(r, 4).number_format = "0"
        ws.cell(r, 5).number_format = "0.00E+00"
        ws.cell(r, 6).number_format = "0.0%"
        ws.cell(r, 7).number_format = "yyyy-mm-dd"
        ws.cell(r, 8).number_format = "yyyy-mm-dd hh:mm"
        ws.cell(r, 9).number_format = "hh:mm:ss"
        if note and i % 7 == 0:
            ws.cell(r, 11).alignment = wrap
        ws.cell(r, 12, f"=C{r}*2").number_format = "#,##0.00"
        cached[(data_name, f"L{r}")] = round(amount * 2, 10)
        ws.cell(r, 13, f"=ROUND(C{r}/3,2)")
        cached[(data_name, f"M{r}")] = _excel_round(amount / 3, 2)
        ws.cell(r, 14, f'=IF(J{r},"yes","no")')
        cached[(data_name, f"N{r}")] = "yes" if flag else "no"
        if i % 10 == 9:
            ws.row_dimensions[r].height = 30
        if i % 5 == 2:
            for c in (3, 12):
                ws.cell(r, c).border = Border(left=thin, right=thin, top=thin, bottom=thin)
        rows.append([i + 1, name, amount, big, small, pct, day, when, tm, flag, note])
    widths = [6, 22, 14, 18, 11, 9, 12, 17, 10, 7, 40, 14, 10, 8]
    for c, w in enumerate(widths, 1):
        ws.column_dimensions[_letter(c)].width = w + (variant % 2) * 1.5
    ws.freeze_panes = ["B2", "A2", "C3", "B2"][variant % 4] if variant != 5 else "A2"
    if variant in (1, 3):
        ws.row_dimensions[4].hidden = True
        ws.column_dimensions["E"].hidden = True
    # the Styles sheet
    st = wb.create_sheet("Styles")
    fonts = [Font(name="Arial", size=10, bold=True), Font(name="Times New Roman", size=12, italic=True),
             Font(name="Courier New", size=9, underline="single"), Font(name="Calibri", size=16, strike=True),
             Font(name="Verdana", size=8, color="C00000"), Font(name="Georgia", size=14, bold=True, italic=True,
                                                               color="1F4E78"),
             Font(name="Calibri", size=11, underline="double"), Font(name="Arial", size=11, vertAlign="superscript")]
    for k, f in enumerate(fonts):
        c = st.cell(k + 1, 1, f"{f.name} {f.sz} {words(rng, 2, 'latin')}")
        c.font = f
    fills = [("solid", "FFFF00"), ("solid", "C6EFCE"), ("solid", "FFC7CE"), ("solid", "D9D9D9"),
             ("lightGray", "4472C4"), ("darkGrid", "ED7D31")]
    for k, (pat, col) in enumerate(fills):
        c = st.cell(k + 1, 3, f"fill {pat}")
        c.fill = PatternFill(pat, fgColor=col, bgColor="FFFFFF")
    sides = ["thin", "medium", "thick", "double", "dashed", "dotted", "hair", "mediumDashed", "dashDot", "slantDashDot"]
    colors = ["000000", "FF0000", "0070C0", "00B050", "7030A0"]
    for k, s in enumerate(sides):
        c = st.cell(k + 1, 5, s)
        sd = Side(s, color=colors[k % len(colors)])
        c.border = Border(left=sd, right=sd, top=sd, bottom=sd)
    d = st.cell(12, 5, "diagonal")
    d.border = Border(diagonal=Side("thin", color="FF0000"), diagonalUp=True, diagonalDown=True)
    aligns = [Alignment(horizontal="left"), Alignment(horizontal="center"), Alignment(horizontal="right"),
              Alignment(horizontal="justify", wrap_text=True), Alignment(vertical="top"), Alignment(vertical="center"),
              Alignment(indent=2), Alignment(text_rotation=45), Alignment(text_rotation=90),
              Alignment(wrap_text=True, horizontal="center", vertical="center")]
    for k, a in enumerate(aligns):
        c = st.cell(k + 1, 7, words(rng, 6 if a.wrap_text else 2, "latin"))
        c.alignment = a
    samples = [1234.5678, -1234.5678, 0.4567, 12345678.9, 0.000123, dt.datetime(2024, 2, 29, 13, 45, 30), 0.75]  # noqa: DTZ001 - sheet dates have no zone
    for k, fmt in enumerate(FORMATS):
        v = samples[k % len(samples)]
        if any(x in fmt for x in ("yy", "mm", "dd", "h:")) and not isinstance(v, dt.datetime):
            v = dt.datetime(2024, 2, 29, 13, 45, 30) if "y" in fmt or "d" in fmt else dt.time(13, 45, 30)  # noqa: DTZ001 - sheet dates have no zone
        if fmt == "@":
            v = "0042"
        if fmt == "[h]:mm:ss":
            v = dt.timedelta(hours=27, minutes=5)
        c = st.cell(k + 1, 9, v)
        c.number_format = fmt
        st.cell(k + 1, 10, fmt)
    for k in range(5):
        st.cell(40 + k, 2, [0.05, 0.075, 0.1, 0.125, 0.2][k])
    st["A30"] = "Merged title across four columns"
    st.merge_cells("A30:D31")
    st["A30"].alignment = Alignment(horizontal="center", vertical="center")
    st["A30"].font = Font(size=14, bold=True)
    st["F2"] = words(rng, 4, "arabic")
    st.merge_cells("F2:F5")
    st["F2"].alignment = Alignment(vertical="center", wrap_text=True)
    st["H20"] = words(rng, 3, "chinese")
    st.merge_cells("H20:J22")
    st["K1"] = "合并"
    st.merge_cells("K1:L1")
    last = n + 1
    st["L3"] = f"=SUM({q}!C2:C{last})"
    cached[("Styles", "L3")] = round(sum(r_[2] for r_ in rows), 6)
    st["L4"] = f"=MAX({q}!D2:D{last})"
    cached[("Styles", "L4")] = max(r_[3] for r_ in rows)
    st["L5"] = f"=AVERAGE({q}!F2:F{last})"
    cached[("Styles", "L5")] = sum(r_[5] for r_ in rows) / len(rows)
    st["L6"] = "=SUM(Rates)"
    cached[("Styles", "L6")] = 0.55
    st["L7"] = "=1/0"
    cached[("Styles", "L7")] = "#DIV/0!"
    st["L8"] = '=CONCATENATE(A1," & ",C1)'
    cached[("Styles", "L8")] = f"{st['A1'].value} & {st['C1'].value}"
    st["L9"] = "=LEN(A2)"
    cached[("Styles", "L9")] = len(st["A2"].value)
    st["L10"] = f"={q}!A2+1"
    cached[("Styles", "L10")] = 2
    st["L11"] = "=B40>0.04"
    cached[("Styles", "L11")] = True
    for c, w in zip("ABCDEFGHIJKL", [34, 6, 18, 4, 14, 16, 26, 4, 16, 24, 10, 14]):
        st.column_dimensions[c].width = w
    for r_, h in ((1, 20), (5, 36), (12, 28), (30, 24)):
        st.row_dimensions[r_].height = h
    st.sheet_view.showGridLines = variant != 2
    hidden = wb.create_sheet("Hidden")
    hidden.sheet_state = "hidden"
    hidden["A1"] = "kept but hidden"
    hidden["A2"] = 42
    wb.defined_names["Rates"] = DefinedName("Rates", attr_text="Styles!$B$40:$B$44")
    wb.defined_names["FirstAmount"] = DefinedName("FirstAmount", attr_text=f"{q}!$C$2")
    return wb, cached, rows


def _excel_round(x: float, k: int) -> float:
    from decimal import ROUND_HALF_UP, Decimal
    return float(Decimal(repr(x)).quantize(Decimal(1).scaleb(-k), rounding=ROUND_HALF_UP))


def _letter(c: int) -> str:
    s = ""
    while c:
        c, rem = divmod(c - 1, 26)
        s = chr(65 + rem) + s
    return s


_CELL_F = re.compile(r'<c r="([A-Z]+\d+)"([^>]*)><f>(.*?)</f><v\s*(?:/>|></v>)</c>')


def put_values(path: Path, wb, cached: dict, main_type: str | None = None) -> None:
    """openpyxl writes formulas with no value: put each one's value in, as Excel would have saved it."""
    from openpyxl.utils.escape import escape
    titles = {f"xl/worksheets/sheet{i + 1}.xml": ws.title for i, ws in enumerate(wb.worksheets)}
    tmp = path.with_suffix(path.suffix + ".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename in titles and cached:
                title = titles[info.filename]
                text = data.decode("utf-8")

                def fill(m, title=title):
                    v = cached.get((title, m.group(1)))
                    attrs = m.group(2)
                    if v is None:
                        return m.group(0)
                    if isinstance(v, bool):
                        return f'<c r="{m.group(1)}"{attrs} t="b"><f>{m.group(3)}</f><v>{int(v)}</v></c>'
                    if isinstance(v, str) and v.startswith("#"):
                        return f'<c r="{m.group(1)}"{attrs} t="e"><f>{m.group(3)}</f><v>{v}</v></c>'
                    if isinstance(v, str):
                        return f'<c r="{m.group(1)}"{attrs} t="str"><f>{m.group(3)}</f><v>{escape(v).replace("&", "&amp;").replace("<", "&lt;")}</v></c>'
                    return f'<c r="{m.group(1)}"{attrs}><f>{m.group(3)}</f><v>{repr(float(v)) if not float(v).is_integer() else int(v)}</v></c>'
                data = _CELL_F.sub(fill, text).encode("utf-8")
            elif info.filename == "[Content_Types].xml" and main_type:
                data = re.sub(rb'(PartName="/xl/workbook.xml" ContentType=")[^"]*', rb"\g<1>" + main_type.encode(), data)
            dst.writestr(info, data)
    tmp.replace(path)


def write_csv(path: Path, rows: list, variant: int) -> dict:
    """The Data rows as text. Returns how it was written (encoding, delimiter)."""
    enc, delim, bom = [("utf-8", ",", True), ("utf-8", ";", False), ("cp1252", ",", False), ("utf-8", ",", False),
                       ("utf-8", ",", True), ("utf-8", ",", True)][variant]
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delim, lineterminator="\r\n")
    w.writerow(HEAD[:11])
    for r in rows:
        out = []
        for v in r:
            if isinstance(v, bool):
                out.append("TRUE" if v else "FALSE")
            elif isinstance(v, dt.datetime):
                out.append(v.strftime("%Y-%m-%d") if v.hour == v.minute == 0 else v.strftime("%Y-%m-%d %H:%M:%S"))
            elif isinstance(v, dt.time):
                out.append(v.strftime("%H:%M:%S"))
            elif isinstance(v, float):
                out.append(repr(v))
            else:
                out.append(str(v))
        if enc == "cp1252":
            out = [x.encode("cp1252", "replace").decode("cp1252") for x in out]
        w.writerow(out)
    data = buf.getvalue().encode(enc, "replace")
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data)
    return {"encoding": enc, "delimiter": delim, "bom": bom}


def write_dbf(path: Path, rows: list, variant: int) -> list:
    """A dBASE III table (variants 0-3) or a Visual FoxPro one (4, 5) of the Data rows; every 13th record deleted.
    Returns the records kept, as written."""
    vfp = variant >= 4
    enc, ldid = [("cp1252", 0x03), ("cp1256", 0x7E), ("cp936", 0x7A), ("cp1252", 0x03), ("cp1252", 0x03),
                 ("cp1252", 0x03)][variant]
    fields = [("ID", "N", 8, 0), ("NAME", "C", 40, 0), ("AMOUNT", "N", 14, 2), ("SMALL", "F", 20, 10),
              ("DAY", "D", 8, 0), ("FLAG", "L", 1, 0), ("NOTE", "C", 120, 0)]
    if vfp:
        fields += [("COUNT", "I", 4, 0), ("RATIO", "B", 8, 0), ("WHEN", "T", 8, 0), ("PRICE", "Y", 8, 0)]
    header_len = 32 + 32 * len(fields) + 1 + (263 if vfp else 0)
    record_len = 1 + sum(f[2] for f in fields)
    kept = []
    recs = []
    script_ok = {"cp1252": "latin", "cp1256": "arabic", "cp936": "chinese"}[enc]
    rng = random.Random(1600 + variant)
    for i, r in enumerate(rows):
        name = r[1]
        if _script(name) != script_ok:
            name = words(rng, 2, script_ok)
        note = (r[10] or "")
        if _script(note) not in (script_ok, None):
            note = words(rng, 3, script_ok)
        note_b = note.encode(enc, "replace")[:120]
        note = note_b.decode(enc, "ignore")
        values = [r[0], name, r[2], r[4], r[6], r[9], note]
        raw = bytearray(b" ")
        raw += f"{r[0]:>8d}".encode()
        raw += name.encode(enc, "replace")[:40].ljust(40, b" ")
        raw += f"{r[2]:>14.2f}".encode()
        raw += f"{r[4]:>20.10f}".encode()
        raw += r[6].strftime("%Y%m%d").encode()
        raw += b"T" if r[9] else b"F"
        raw += note.encode(enc, "replace").ljust(120, b" ")
        if vfp:
            count = (r[0] * 7919) % 100000 - 50000
            ratio = r[5] * 3.5
            when = r[7]
            jdn = when.toordinal() + 1721425
            ms = (when.hour * 3600 + when.minute * 60 + when.second) * 1000
            price = round(r[2] / 7, 4)
            raw += struct.pack("<i", count) + struct.pack("<d", ratio) + struct.pack("<ii", jdn, ms)
            raw += struct.pack("<q", round(price * 10000))
            values += [count, ratio, when, price]
        deleted = i % 13 == 12
        if deleted:
            raw[0] = 0x2A
        else:
            kept.append([v if not isinstance(v, dt.datetime) else v.isoformat() for v in values])
        recs.append(bytes(raw))
    today = dt.date(2026, 12, 7)
    head = bytearray(32)
    head[0] = 0x30 if vfp else 0x03
    head[1:4] = bytes([today.year - 1900, today.month, today.day])
    struct.pack_into("<IHH", head, 4, len(recs), header_len, record_len)
    head[29] = ldid
    out = bytearray(head)
    off = 1
    for name, t, ln, dec in fields:
        fd = bytearray(32)
        fd[:len(name)] = name.encode("ascii")
        fd[11] = ord(t)
        struct.pack_into("<I", fd, 12, off)
        fd[16], fd[17] = ln, dec
        out += fd
        off += ln
    out += b"\x0d"
    if vfp:
        out += bytes(263)
    for rec in recs:
        out += rec
    out += b"\x1a"
    path.write_bytes(bytes(out))
    return [["ID", "NAME", "AMOUNT", "SMALL", "DAY", "FLAG", "NOTE"] + (["COUNT", "RATIO", "WHEN", "PRICE"] if vfp else [])] + kept


def _script(s: str | None):
    if not s:
        return None
    if any("\u0600" <= ch <= "\u06ff" for ch in s):
        return "arabic"
    if any("\u4e00" <= ch <= "\u9fff" for ch in s):
        return "chinese"
    return "latin"


def soffice(src: Path, outdir: Path, fmt: str, profile: Path) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = [SOFFICE, "--headless", "--norestore", "--nolockcheck", "--nodefault",
           f"-env:UserInstallation={profile.resolve().as_uri()}", "--convert-to", fmt, "--outdir", str(outdir), str(src)]
    subprocess.run(cmd, capture_output=True, timeout=900, check=False)
    out = outdir / (src.stem + "." + fmt.split(":")[0])
    if not out.exists():
        raise RuntimeError(f"LibreOffice made no {fmt} of {src.name}")
    return out


SETS = [("s0", 0, 40), ("s1", 1, 40), ("s2", 2, 40), ("s3", 3, 40), ("m4", 4, 2000), ("l5", 5, 50000)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    sys.path.insert(0, str(OFFICEPORT_TESTS))
    import xlsbmake
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    twins = out / "twins"
    twins.mkdir(exist_ok=True)
    manifest = []
    for tag, variant, n in SETS:
        if a.only and tag not in a.only.split(","):
            continue
        wb, cached, rows = build(variant, n, 16_000 + variant)
        twin = twins / f"{tag}.xlsx"
        wb.save(twin)
        put_values(twin, wb, cached)
        files = {}
        for kind, main in (("xlsx", None), ("xlsm", "application/vnd.ms-excel.sheet.macroEnabled.main+xml"),
                           ("xltx", "application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml")):
            p = out / f"{tag}.{kind}"
            shutil.copyfile(twin, p)
            if main:
                put_values(p, wb, {}, main_type=main)
            files[kind] = p
        p = out / f"{tag}.xlsb"
        xlsbmake.write(wb, p, cached)
        files["xlsb"] = p
        lo_tmp = out / "_lo"
        made = soffice(twin, lo_tmp, "ods", Path(a.profile))
        shutil.move(str(made), out / f"{tag}.ods")
        files["ods"] = out / f"{tag}.ods"
        how = write_csv(out / f"{tag}.csv", rows, variant)
        files["csv"] = out / f"{tag}.csv"
        truth_csv = out / "twins" / f"{tag}.csv.json"
        truth_csv.write_text(json.dumps({"how": how, "rows": [HEAD[:11]] + [[_plain(v) for v in r] for r in rows]},
                                        ensure_ascii=False), encoding="utf-8")
        recs = write_dbf(out / f"{tag}.dbf", rows, variant)
        files["dbf"] = out / f"{tag}.dbf"
        (out / "twins" / f"{tag}.dbf.json").write_text(json.dumps({"rows": recs}, ensure_ascii=False), encoding="utf-8")
        for kind, p in files.items():
            truth = f"twins/{tag}.{kind}.json" if kind in ("csv", "dbf") else f"twins/{tag}.xlsx"
            manifest.append({"file": p.name, "kind": kind, "set": tag, "rows": n, "truth": truth})
        print(tag, "done", flush=True)
    shutil.rmtree(out / "_lo", ignore_errors=True)
    old = []
    mf = out / "manifest.json"
    if mf.exists() and a.only:
        old = [m for m in json.loads(mf.read_text(encoding="utf-8")) if m["set"] not in a.only.split(",")]
    mf.write_text(json.dumps(sorted(old + manifest, key=lambda m: (m["set"], m["kind"])), indent=1,
                             ensure_ascii=False), encoding="utf-8")


def _plain(v):
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    return v


if __name__ == "__main__":
    main()
