"""M16 16d-2: the spreadsheet-to-PDF reference set, made here (no downloads), seeded.

    python benchmarks/scorecard/m16_sheetgen.py <out dir> --profile <LibreOffice profile folder>

Two parts, made from different seeds and mixes: "tune" (seed A, rules may be tuned on it) and "held" (seed B, scored
only at the start and the end). Each workbook is built in code with openpyxl from a random mix of pieces (page setup:
paper, orientation, margins, scale and fit to pages, print areas, print titles, page order, centring, gridlines and
headings printed, headers and footers with their codes; manual page breaks; fonts, fills, borders, alignment, wrap,
rotated text, indent; number formats (dates, currency, percent, scientific, a number too wide for its column);
text running over into empty neighbours; merged cells; hidden rows and columns; several sheets; pictures; charts;
right-to-left sheets in Arabic; Chinese; big sheets) and written as one kind:
  xlsx, xlsm, xltx  by openpyxl, formula values put in, xlsm and xltx with their own content types (16d-1's way);
  xlsb              by officeport/tests/xlsbmake.py (no pictures or charts: it writes none);
  ods               by LibreOffice from the xlsx (16d-1's way);
  csv               by this script (values only: Excel opens it with its own defaults);
  dbf               16d-1's dBASE writer on its row builder (Excel can't open .dbf: judged on content only).
Excel then prints each one (m16_excelpdf.ps1). manifest.json lists every file with its part, kind and pieces."""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import random
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT.parent / "officeport" / "tests"))

import m16_sheets  # 16d-1's helpers: formula values, content types, LibreOffice, dBASE

LATIN = ["Alder", "Birch", "Cedar", "Delta", "Ember", "Fjord", "Garnet", "Harbor", "Iris", "Juniper", "Kestrel",
         "Lumen", "Maple", "Nimbus", "Orchid", "Pioneer", "Quartz", "Raven", "Sierra", "Tundra", "Umber", "Vale",
         "Willow", "Xenon", "Yarrow", "Zephyr", "north", "south", "quarterly", "total", "region", "supply"]
ARABIC = ["مرحبا", "شركة", "مدينة", "كتاب", "سوق", "بحر", "جبل", "نهر", "قمر", "شمس", "مكتب", "طريق", "المبيعات",
          "الإجمالي", "المنطقة"]
CHINESE = ["你好", "公司", "城市", "书籍", "市场", "海洋", "山脉", "河流", "月亮", "太阳", "办公室", "道路", "销售额",
           "合计", "地区"]
FONTS = ["Calibri", "Arial", "Times New Roman", "Cambria", "Verdana", "Segoe UI", "Georgia", "Tahoma"]
FORMATS = ["General", "0", "0.00", "#,##0", "#,##0.00", '"$"#,##0.00', "$#,##0.00_);($#,##0.00)", "0%", "0.0%",
           "0.00E+00", "yyyy-mm-dd", "m/d/yyyy", "d-mmm-yy", "mmm d, yyyy", "h:mm AM/PM", "#,##0.0,\"K\"",
           "[Red]-#,##0.00;#,##0.00", "000000", "# ?/?", "@"]
PAPERS = {"letter": 1, "legal": 5, "a4": 9}
COLORS = ["1F4E79", "C00000", "375623", "7030A0", "833C0B", "000000", "2F5597", "BF8F00"]
FILLS = ["DDEBF7", "FCE4D6", "E2EFDA", "FFF2CC", "EDEDED", "D9E1F2", "F8CBAD", "C6E0B4"]

MAIN_TYPES = {"xlsm": "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
              "xltx": "application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml"}

# the two parts: seed, how many of each kind, which pieces are more likely
PARTS = {
    "tune": {"seed": 16_200, "kinds": {"xlsx": 17, "xlsm": 5, "xltx": 5, "xlsb": 6, "ods": 6, "csv": 6},
             "dbf": 3, "big": 3},
    "held": {"seed": 16_900, "kinds": {"xlsx": 8, "xlsm": 3, "xltx": 3, "xlsb": 4, "ods": 4, "csv": 3},
             "dbf": 2, "big": 2},
}


def word(rng: random.Random, script: str) -> str:
    return rng.choice({"arabic": ARABIC, "chinese": CHINESE}.get(script, LATIN))


def phrase(rng: random.Random, script: str, lo: int, hi: int) -> str:
    sep = "" if script == "chinese" else " "
    return sep.join(word(rng, script) for _ in range(rng.randint(lo, hi))).capitalize()


def number_for(rng: random.Random, fmt: str):
    if "y" in fmt or "mmm" in fmt:
        return dt.datetime(2020, 1, 1) + dt.timedelta(days=rng.randint(0, 2000))  # noqa: DTZ001 - sheet dates have no zone
    if "h:mm" in fmt:
        return dt.time(rng.randint(0, 23), rng.choice([0, 15, 30, 45]))
    if "%" in fmt:
        return round(rng.uniform(-0.3, 1.2), 4)
    if "E+" in fmt:
        return rng.choice([1, -1]) * rng.uniform(1, 9.99) * 10 ** rng.randint(-8, 12)
    if fmt == "000000":
        return rng.randint(1, 99999)
    if fmt == "@":
        return str(rng.randint(100, 99999))
    if fmt == "General":
        return rng.choice([rng.randint(-500, 5000), round(rng.uniform(-1000, 100000), rng.randint(0, 6)),
                           rng.uniform(0, 1), rng.randint(10**9, 10**12)])
    return round(rng.uniform(-20000, 2_000_000), 2) if rng.random() < 0.8 else rng.randint(0, 999)


class Maker:
    """One workbook: sheets made of pieces, page setup drawn from the seed."""

    def __init__(self, rng: random.Random, kind: str, big: bool):
        from openpyxl import Workbook
        self.rng, self.kind, self.big = rng, kind, big
        self.wb = Workbook()
        self.cached: dict = {}
        self.pieces: list[str] = []
        self.allow_drawings = kind in ("xlsx", "xlsm", "xltx")

    def style_mods(self):
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        return Alignment, Border, Font, PatternFill, Side

    def table(self, ws, top: int, left: int, rows: int, cols: int, script: str = "latin") -> None:
        Alignment, Border, Font, PatternFill, Side = self.style_mods()
        rng = self.rng
        head_font = Font(name=rng.choice(FONTS), size=rng.choice([10, 11, 12]), bold=True,
                         color=rng.choice(["FFFFFF", "000000"]))
        head_fill = PatternFill("solid", fgColor=rng.choice(COLORS) if head_font.color.rgb.endswith("FFFFFF")
                                else rng.choice(FILLS))
        side = Side(rng.choice(["thin", "hair", "medium", "dashed", "dotted", "double"]), color=rng.choice(["000000", "808080", "4472C4"]))
        border = Border(left=side, right=side, top=side, bottom=side) if rng.random() < 0.6 else \
            Border(bottom=Side("thin", color="A6A6A6"))
        formats = [rng.choice(FORMATS) for _ in range(cols)]
        formats[0] = "text"
        body_font = Font(name=rng.choice(FONTS), size=rng.choice([9, 10, 11, 11, 12]))
        band = rng.random() < 0.4
        band_fill = PatternFill("solid", fgColor=rng.choice(FILLS))
        for c in range(cols):
            cell = ws.cell(top, left + c, phrase(rng, script, 1, 2) if c else ("Name" if script == "latin" else word(rng, script)))
            cell.font, cell.fill, cell.border = head_font, head_fill, border
            cell.alignment = Alignment(horizontal=rng.choice(["center", "left", None]), vertical="center",
                                       wrap_text=rng.random() < 0.3)
        for r in range(1, rows + 1):
            for c in range(cols):
                fmt = formats[c]
                if fmt == "text":
                    v = phrase(rng, script, 1, 3)
                else:
                    v = number_for(rng, fmt)
                cell = ws.cell(top + r, left + c, v)
                cell.font = body_font
                cell.border = border
                if fmt not in ("text",):
                    cell.number_format = fmt
                if band and r % 2 == 0:
                    cell.fill = band_fill
        self.pieces.append(f"table {rows}x{cols} {script}")
        if rng.random() < 0.5:  # a total row with formulas
            r = top + rows + 1
            ws.cell(r, left, "Total").font = Font(bold=True)
            for c in range(1, cols):
                fmt = formats[c]
                vals = [ws.cell(top + k, left + c).value for k in range(1, rows + 1)]
                if fmt in ("text", "@") or not all(isinstance(v, (int, float)) for v in vals):
                    continue
                from openpyxl.utils import get_column_letter
                col = get_column_letter(left + c)
                cell = ws.cell(r, left + c, f"=SUM({col}{top + 1}:{col}{top + rows})")
                cell.number_format = fmt
                cell.font = Font(bold=True)
                self.cached[(ws.title, f"{col}{r}")] = sum(vals)
            self.pieces.append("formulas")

    def widths(self, ws, cols: int, left: int = 1) -> None:
        from openpyxl.utils import get_column_letter
        rng = self.rng
        for c in range(cols):
            if rng.random() < 0.7:
                ws.column_dimensions[get_column_letter(left + c)].width = rng.choice([6, 8.43, 10, 12, 14, 18, 25, 32])
        self.pieces.append("widths")

    def styled(self, ws, top: int) -> int:
        """Fonts, fills, borders, alignment, wrap, rotation, indent, merged cells, overflow, ####."""
        Alignment, Border, Font, PatternFill, Side = self.style_mods()
        rng = self.rng
        r = top
        ws.cell(r, 1, phrase(rng, "latin", 3, 5)).font = Font(name=rng.choice(FONTS), size=rng.choice([14, 16, 18, 20]),
                                                              bold=True, color=rng.choice(COLORS))
        if rng.random() < 0.6:
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=rng.randint(3, 6))
            ws.cell(r, 1).alignment = Alignment(horizontal="center", vertical="center")
            self.pieces.append("merged title")
        ws.row_dimensions[r].height = rng.choice([24, 28, 32])
        r += 2
        # text running over into empty neighbours (left, right aligned, and stopped by a full cell)
        ws.cell(r, 1, phrase(rng, "latin", 6, 10))
        ws.cell(r + 1, 4, phrase(rng, "latin", 4, 7)).alignment = Alignment(horizontal="right")
        ws.cell(r + 2, 1, phrase(rng, "latin", 6, 10))
        ws.cell(r + 2, 3, rng.randint(1, 99))
        self.pieces.append("overflow")
        r += 4
        # a number too wide for its column: ####
        from openpyxl.utils import get_column_letter
        narrow = rng.randint(6, 8)
        ws.column_dimensions[get_column_letter(narrow)].width = 4
        c = ws.cell(r, narrow, rng.randint(10**6, 10**8))
        c.number_format = "#,##0"
        d = ws.cell(r + 1, narrow, dt.datetime(2024, rng.randint(1, 12), rng.randint(1, 28)))  # noqa: DTZ001 - sheet dates have no zone
        d.number_format = "yyyy-mm-dd"
        self.pieces.append("####")
        # alignment, wrap, rotation, indent
        sample = [("left", None, 0, 0), ("center", "center", 0, 0), ("right", "top", 0, 0), ("left", None, 0, 2),
                  ("center", "center", 45, 0), ("center", "bottom", 90, 0), ("center", "center", 135, 0),
                  ("center", "center", 255, 0), ("justify", "top", 0, 0), ("distributed", "center", 0, 0)]
        rng.shuffle(sample)
        for k, (h, v, rot, ind) in enumerate(sample[:rng.randint(4, 8)]):
            text = phrase(rng, "latin", 1, 2) if rot else phrase(rng, "latin", 3, 9)
            cell = ws.cell(r + 2, 1 + k, text)
            cell.alignment = Alignment(horizontal=h, vertical=v, text_rotation=rot, indent=ind,
                                       wrap_text=(rot == 0 and rng.random() < 0.7))
            cell.border = Border(*(Side("thin", color="000000"),) * 4)
            cell.font = Font(name=rng.choice(FONTS), size=rng.choice([9, 10, 11, 12]), italic=rng.random() < 0.3,
                             underline="single" if rng.random() < 0.2 else None, bold=rng.random() < 0.3,
                             strike=rng.random() < 0.1, color=rng.choice(COLORS))
            if rng.random() < 0.5:
                cell.fill = PatternFill(rng.choice(["solid", "solid", "gray125", "lightGrid", "darkVertical"]),
                                        fgColor=rng.choice(FILLS), bgColor="FFFFFF")
        if rng.random() < 0.5:
            ws.row_dimensions[r + 2].height = rng.choice([45, 60, 80])
        self.pieces.append("alignment/rotation/wrap")
        # merged blocks with borders
        r += 4
        ws.merge_cells(start_row=r, start_column=2, end_row=r + 2, end_column=3)
        cell = ws.cell(r, 2, phrase(rng, "latin", 2, 4))
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.fill = PatternFill("solid", fgColor=rng.choice(FILLS))
        self.pieces.append("merged block")
        return r + 4

    def picture(self, ws, anchor: str) -> None:
        from openpyxl.drawing.image import Image as XLImage
        from PIL import Image, ImageDraw
        rng = self.rng
        w, h = rng.choice([(160, 100), (240, 120), (120, 120), (300, 180)])
        img = Image.new("RGB", (w, h), tuple(rng.randint(40, 220) for _ in range(3)))
        d = ImageDraw.Draw(img)
        for _ in range(6):
            x0, y0 = rng.randint(0, w - 20), rng.randint(0, h - 20)
            d.rectangle([x0, y0, x0 + rng.randint(10, 60), y0 + rng.randint(10, 40)],
                        fill=tuple(rng.randint(0, 255) for _ in range(3)))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        buf.seek(0)
        pic = XLImage(buf)
        ws.add_image(pic, anchor)
        self.pieces.append("picture")

    def chart(self, ws, top: int, anchor: str) -> None:
        from openpyxl.chart import BarChart, LineChart, PieChart, Reference
        rng = self.rng
        n = rng.randint(4, 7)
        ws.cell(top, 1, "Month")
        ws.cell(top, 2, "Sales")
        ws.cell(top, 3, "Costs")
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul"]
        for k in range(n):
            ws.cell(top + 1 + k, 1, months[k])
            ws.cell(top + 1 + k, 2, rng.randint(20, 200))
            ws.cell(top + 1 + k, 3, rng.randint(10, 150))
        kind = rng.choice(["bar", "col", "line", "pie"])
        if kind == "pie":
            ch = PieChart()
            ch.add_data(Reference(ws, min_col=2, min_row=top, max_row=top + n), titles_from_data=True)
        else:
            ch = LineChart() if kind == "line" else BarChart()
            if kind == "bar":
                ch.type = "bar"
            ch.add_data(Reference(ws, min_col=2, max_col=3, min_row=top, max_row=top + n), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=top + 1, max_row=top + n))
        ch.title = phrase(rng, "latin", 2, 3)
        ch.width, ch.height = rng.choice([(12, 7), (15, 7.5), (10, 6)])
        ws.add_chart(ch, anchor)
        self.pieces.append(f"chart {kind}")

    def page(self, ws, rows: int, cols: int) -> None:
        rng = self.rng
        ps = ws.page_setup
        if rng.random() < 0.6:
            paper = rng.choice(list(PAPERS))
            ps.paperSize = PAPERS[paper]
            self.pieces.append(f"paper {paper}")
        if rng.random() < 0.4:
            ps.orientation = "landscape"
            self.pieces.append("landscape")
        if rng.random() < 0.4:
            m = ws.page_margins
            m.left, m.right = rng.choice([0.25, 0.5, 0.7, 1.0]), rng.choice([0.25, 0.5, 0.7, 1.0])
            m.top, m.bottom = rng.choice([0.5, 0.75, 1.0, 1.25]), rng.choice([0.5, 0.75, 1.0])
            m.header, m.footer = rng.choice([0.3, 0.5]), rng.choice([0.3, 0.5])
            self.pieces.append("margins")
        fit = rng.random()
        if fit < 0.2:
            ps.scale = rng.choice([55, 70, 85, 120, 150])
            self.pieces.append(f"scale {ps.scale}")
        elif fit < 0.4:
            ws.sheet_properties.pageSetUpPr.fitToPage = True
            ps.fitToWidth, ps.fitToHeight = rng.choice([(1, 1), (1, 0), (2, 0), (1, 2)])
            self.pieces.append(f"fit {ps.fitToWidth}x{ps.fitToHeight}")
        if rng.random() < 0.3:
            ws.print_options.gridLines = True
            self.pieces.append("gridlines")
        if rng.random() < 0.2:
            ws.print_options.headings = True
            self.pieces.append("headings")
        if rng.random() < 0.3:
            ws.print_options.horizontalCentered = True
            ws.print_options.verticalCentered = rng.random() < 0.5
            self.pieces.append("centred")
        if rng.random() < 0.2:
            ps.pageOrder = "overThenDown"
            self.pieces.append("over then down")
        if rng.random() < 0.6:
            codes = ["Page &P of &N", "&A", "&F", "&P", "&B" + phrase(rng, "latin", 1, 2) + "&B", '&"Arial,Italic"&10' + phrase(rng, "latin", 2, 3),
                     "&14" + phrase(rng, "latin", 1, 2), "Sheet &A, page &P"]
            hf = ws.oddHeader if rng.random() < 0.5 else ws.oddFooter
            for part in (hf.left, hf.center, hf.right):
                if rng.random() < 0.5:
                    part.text = rng.choice(codes)
            if not (hf.left.text or hf.center.text or hf.right.text):
                hf.center.text = "Page &P"
            self.pieces.append("header/footer")
            if rng.random() < 0.5:
                ws.oddFooter.right.text = "&P / &N"
        if rng.random() < 0.3 and rows > 10:
            ws.print_title_rows = "1:1" if rng.random() < 0.7 else "1:2"
            self.pieces.append("print titles rows")
        if rng.random() < 0.15 and cols > 3:
            ws.print_title_cols = "A:A"
            self.pieces.append("print titles cols")
        if rng.random() < 0.25 and rows > 8:
            from openpyxl.utils import get_column_letter
            r1 = rng.randint(1, 3)
            ws.print_area = f"A{r1}:{get_column_letter(max(2, cols - rng.randint(0, 2)))}{max(r1 + 3, rows - rng.randint(0, rows // 3))}"
            self.pieces.append("print area")
        if rng.random() < 0.3 and rows > 12:
            from openpyxl.worksheet.pagebreak import Break
            for _ in range(rng.randint(1, 2)):
                ws.row_breaks.append(Break(id=rng.randint(5, rows - 3)))
            self.pieces.append("row breaks")
        if rng.random() < 0.15 and cols > 4:
            from openpyxl.worksheet.pagebreak import Break
            ws.col_breaks.append(Break(id=rng.randint(2, cols - 1)))
            self.pieces.append("col breaks")

    def hide(self, ws, rows: int, cols: int) -> None:
        from openpyxl.utils import get_column_letter
        rng = self.rng
        if rng.random() < 0.3 and rows > 6:
            for r in rng.sample(range(3, rows), k=min(3, rows - 3)):
                ws.row_dimensions[r].hidden = True
            self.pieces.append("hidden rows")
        if rng.random() < 0.25 and cols > 3:
            ws.column_dimensions[get_column_letter(rng.randint(2, cols))].hidden = True
            self.pieces.append("hidden column")

    def build(self) -> None:
        rng = self.rng
        ws = self.wb.active
        ws.title = rng.choice(["Report", "Summary", "Data", "Budget", "Sales 2024", "Overview"])
        script = "latin"
        roll = rng.random()
        if roll < 0.12:
            script = "arabic"
            ws.sheet_view.rightToLeft = True
            self.pieces.append("right to left")
        elif roll < 0.22:
            script = "chinese"
        if self.big:
            rows = rng.randint(1200, 2100)
            cols = rng.randint(5, 9)
            self.table(ws, 1, 1, rows, cols, script)
            self.widths(ws, cols)
            self.pieces.append("big")
        else:
            cols = rng.randint(3, 12)
            rows = rng.randint(8, 120)
            top = 1
            if rng.random() < 0.55 and self.kind != "csv":
                top = self.styled(ws, 1)
                rows += top
            self.table(ws, top, 1, rows - top, cols, script)
            self.widths(ws, cols)
        if self.kind == "csv":
            return
        self.hide(ws, rows, cols)
        self.page(ws, rows, cols)
        if self.allow_drawings and not self.big:
            if rng.random() < 0.3:
                self.picture(ws, f"{chr(65 + min(cols + 1, 20))}3")
            if rng.random() < 0.3:
                self.chart(ws, rows + 3, f"E{rows + 3}")
        extra = rng.choice([0, 0, 1, 1, 2])
        for k in range(extra):
            s = self.wb.create_sheet(rng.choice(["Notes", "Detail", "Q", "Lists", "Rates"]) + f" {k + 2}")
            sc = rng.choice(["latin", "latin", "chinese", "arabic"])
            if sc == "arabic":
                s.sheet_view.rightToLeft = True
                self.pieces.append("right to left")
            c2 = rng.randint(2, 8)
            r2 = rng.randint(5, 60)
            self.table(s, 1, 1, r2, c2, sc)
            self.widths(s, c2)
            self.page(s, r2, c2)
            if rng.random() < 0.2:
                s.sheet_state = "hidden"
                self.pieces.append("hidden sheet")
        self.pieces = sorted(set(self.pieces))


def save(m: Maker, out: Path, name: str, profile: Path) -> Path:
    import xlsbmake
    kind = m.kind
    twin = out / "_twins" / f"{name}.xlsx"
    twin.parent.mkdir(exist_ok=True)
    m.wb.save(twin)
    m16_sheets.put_values(twin, m.wb, m.cached)
    target = out / f"{name}.{kind}"
    if kind in ("xlsx", "xlsm", "xltx"):
        shutil.copyfile(twin, target)
        if kind in MAIN_TYPES:
            m16_sheets.put_values(target, m.wb, {}, main_type=MAIN_TYPES[kind])
    elif kind == "xlsb":
        xlsbmake.write(m.wb, target, m.cached)
    elif kind == "ods":
        made = m16_sheets.soffice(twin, out / "_lo", "ods", profile)
        shutil.move(str(made), target)
    elif kind == "csv":
        import csv
        ws = m.wb.active
        with open(target, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            for row in ws.iter_rows():
                row = [m.cached.get((ws.title, c.coordinate), c.value) for c in row]  # a formula as its value
                w.writerow(["" if v is None else (v.strftime("%Y-%m-%d") if isinstance(v, dt.datetime) else
                                                  v.strftime("%H:%M") if isinstance(v, dt.time) else v) for v in row])
    return target


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--profile", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    manifest = []
    for part, spec in PARTS.items():
        folder = out / part
        folder.mkdir(parents=True, exist_ok=True)
        rng = random.Random(spec["seed"])
        kinds = [k for k, n in spec["kinds"].items() for _ in range(n)]
        rng.shuffle(kinds)
        bigs = set(rng.sample([i for i, k in enumerate(kinds) if k in ("xlsx", "xlsb", "ods")], spec["big"]))
        for i, kind in enumerate(kinds):
            name = f"{part[0]}{i + 1:02d}"
            m = Maker(random.Random(spec["seed"] * 1000 + i), kind, i in bigs)
            m.build()
            if kind == "csv":
                m.pieces = [p for p in m.pieces if p != "formulas"]
            target = save(m, folder, name, Path(a.profile))
            manifest.append({"part": part, "name": name, "file": f"{part}/{target.name}", "kind": kind,
                             "pieces": m.pieces, "sheets": len(m.wb.worksheets)})
            print(part, name, kind, m.pieces, flush=True)
        for j in range(spec["dbf"]):
            name = f"{part[0]}d{j + 1}"
            _wb, _cached, rows = m16_sheets.build(j % 4, rng.randint(30, 400), spec["seed"] + 50 + j)
            m16_sheets.write_dbf(folder / f"{name}.dbf", rows, j % 4)
            manifest.append({"part": part, "name": name, "file": f"{part}/{name}.dbf", "kind": "dbf",
                             "pieces": ["dbf"], "sheets": 1})
        shutil.rmtree(folder / "_lo", ignore_errors=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
