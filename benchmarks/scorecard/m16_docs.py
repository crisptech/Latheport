"""M16 test documents: a seeded generator that writes the same content as DOCX, ODT, RTF, HTML, Markdown and plain
text (each written here, by hand, so neither bookport nor LibreOffice wrote the sources), with the counts each file
holds: words, headings, list items, table cells, links, pictures and footnotes.

    python benchmarks/scorecard/m16_docs.py <out dir> [--docs 8] [--seed 16]

Each document has a title and sections with bold, italic, underlined and struck-through words, links, footnotes,
nested bulleted and numbered lists, a table with a cell merged across and one merged down, a picture, page breaks,
and a paragraph of Arabic and one of Chinese (two documents are mostly Arabic or mostly Chinese). What a format can't
hold changes its counts: HTML has no footnotes (their text goes at the end), Markdown no merged cells or underline,
plain text only words.

Also counts what a .docx holds (count_docx), read from its XML by this script: the neutral count of a source."""

from __future__ import annotations

import argparse
import io
import json
import random
import re
import zipfile
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

EN = ["time", "year", "people", "way", "day", "man", "thing", "woman", "life", "child", "world", "school", "state", "family", "student", "group", "country", "problem", "hand", "part", "place", "case", "week", "company", "system", "program", "question", "work", "government", "number", "night", "point", "home", "water", "room", "mother", "area", "money", "story", "fact", "month", "lot", "right", "study", "book", "eye", "job", "word", "business", "issue", "side", "kind", "head", "house", "service", "friend", "father", "power", "hour", "game", "line", "end", "member", "law", "car", "city", "community", "name", "president", "team", "minute", "idea", "kid", "body", "information", "back", "parent", "face", "others", "level", "office", "door", "health", "person", "art", "war", "history", "party", "result", "change", "morning", "reason", "research", "girl", "guy", "moment", "air", "teacher", "force", "education", "river", "garden", "window", "bridge", "harbor", "letter", "market", "winter", "summer", "autumn", "spring", "station", "village", "valley", "forest", "island", "mountain"]
AR = ["الماء", "الشمس", "القمر", "الكتاب", "المدرسة", "البيت", "الطريق", "المدينة", "السماء", "البحر", "الشجرة", "الوقت", "العمل", "الصديق", "اللغة", "العالم", "الحياة", "القلب", "الضوء", "الأرض", "النهر", "الجبل", "الباب", "الطعام", "الليل", "النهار"]
ZH = list("我们的时间人民国家世界学校工作生活问题朋友城市历史文化经济社会科学技术发展教育语言山水天地春夏秋冬")
LINKS = ["https://example.org/a", "https://example.com/report", "https://example.net/data", "https://example.org/b/c"]


@dataclass
class Run:
    text: str
    marks: frozenset = frozenset()  # b i u s
    link: str | None = None
    note: str | None = None  # a footnote after this run


@dataclass
class Doc:
    name: str
    blocks: list = field(default_factory=list)
    images: dict = field(default_factory=dict)  # name -> png bytes


def _png(rng: random.Random, w: int, h: int) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), tuple(rng.randrange(256) for _ in range(3)))
    d = ImageDraw.Draw(img)
    for _ in range(6):
        x0, y0 = rng.randrange(w), rng.randrange(h)
        d.rectangle([x0, y0, min(w - 1, x0 + rng.randrange(10, 60)), min(h - 1, y0 + rng.randrange(10, 40))],
                    fill=tuple(rng.randrange(256) for _ in range(3)))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _words(rng: random.Random, n: int, lang: str = "en") -> str:
    if lang == "zh":
        return "".join(rng.choice(ZH) for _ in range(n))
    pool = AR if lang == "ar" else EN
    return " ".join(rng.choice(pool) for _ in range(n))


def _runs(rng: random.Random, lang: str, notes: bool = True) -> list[Run]:
    runs = []
    for _ in range(rng.randint(3, 6)):
        kind = rng.random()
        text = _words(rng, rng.randint(2, 7), lang)
        if kind < 0.45 or lang != "en":
            runs.append(Run(text))
        elif kind < 0.75:
            runs.append(Run(text, frozenset(rng.sample("bius", rng.randint(1, 2)))))
        elif kind < 0.88:
            runs.append(Run(text, link=rng.choice(LINKS)))
        else:
            runs.append(Run(text))
        if notes and lang == "en" and rng.random() < 0.12:
            runs[-1].note = _words(rng, rng.randint(4, 9)).capitalize() + "."
        runs.append(Run(" "))
    runs[-1] = Run(".")
    return runs


def _list(rng: random.Random, depth: int = 0) -> list:
    items = []
    for _ in range(rng.randint(2, 4)):
        kids = _list(rng, depth + 1) if depth == 0 and rng.random() < 0.5 else []
        items.append(([Run(_words(rng, rng.randint(2, 6)))], kids))
    return items


def _table(rng: random.Random) -> list:
    """rows of cells (runs, colspan, rowspan); covered places are left out of a row."""
    cols, rows = rng.randint(3, 4), rng.randint(3, 5)
    hr, hc = rng.randrange(1, rows), rng.randrange(cols - 1)  # merged across: (hr, hc)-(hr, hc+1)
    vr, vc = rng.randrange(1, rows - 1), cols - 1  # merged down: (vr, vc)-(vr+1, vc)
    if hr in (vr, vr + 1):
        hc = 0
    out = []
    for r in range(rows):
        row = []
        for c in range(cols):
            if (r, c) == (hr, hc + 1) or (r, c) == (vr + 1, vc):
                continue
            span = 2 if (r, c) == (hr, hc) else 1
            down = 2 if (r, c) == (vr, vc) else 1
            row.append(([Run(_words(rng, rng.randint(1, 3)).capitalize() if r == 0 else _words(rng, rng.randint(1, 4)))],
                        span, down))
        out.append(row)
    return out


def make(seed: int, i: int) -> Doc:
    rng = random.Random(seed * 1000 + i)
    main = {3: "ar", 6: "zh"}.get(i, "en")
    doc = Doc(f"gen{i:02d}-{main}")
    b = doc.blocks
    b.append(("h", 1, [Run(_words(rng, 4, main) if main != "en" else _words(rng, 4).title())]))
    for s in range(rng.randint(3, 4)):
        if s:
            b.append(("pagebreak",))
        b.append(("h", 2, [Run(_words(rng, 3, main) if main != "en" else _words(rng, 3).title())]))
        for _ in range(rng.randint(1, 3)):
            b.append(("p", _runs(rng, main)))
        what = (s + i) % 4
        if what == 0:
            b.append(("list", False, _list(rng)))
            b.append(("p", _runs(rng, main)))
            b.append(("list", True, _list(rng)))
        elif what == 1:
            b.append(("table", _table(rng)))
        elif what == 2:
            name = f"pic{len(doc.images) + 1}.png"
            w, h = rng.choice([(160, 100), (240, 120), (120, 120)])
            doc.images[name] = _png(rng, w, h)
            b.append(("img", name, w, h))
            b.append(("h", 3, [Run(_words(rng, 2).title())]))
        else:
            b.append(("list", rng.random() < 0.5, _list(rng)))
            b.append(("table", _table(rng)))
        if main == "en" and s == 1:
            b.append(("p", [Run(_words(rng, 9, "ar") + ".")], "rtl"))
            b.append(("p", [Run(_words(rng, 24, "zh") + "。")]))
    b.append(("p", _runs(rng, main)))
    return doc


# ---- counting what the spec holds, per format

TOKEN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]|[^\W\d_]+", re.UNICODE)


def tokens(text: str) -> list[str]:
    """Words, lower case; each Chinese character is one word; numbers are left out (list and note numbers differ
    between writers, and a source's own numbers aren't part of what this measures)."""
    return [t.lower() for t in TOKEN.findall(text)]


def _all_runs(doc: Doc):
    for blk in doc.blocks:
        if blk[0] in ("h", "p"):
            yield from blk[2] if blk[0] == "h" else blk[1]
        elif blk[0] == "list":
            stack = list(blk[2])
            while stack:
                runs, kids = stack.pop(0)
                yield from runs
                stack = list(kids) + stack
        elif blk[0] == "table":
            for row in blk[1]:
                for runs, _s, _d in row:
                    yield from runs


def counts(doc: Doc, fmt: str) -> dict:
    words: list[str] = []
    notes = links = 0
    for r in _all_runs(doc):
        words += tokens(r.text)
        if r.note:
            words += tokens(r.note)
            notes += 1
        if r.link:
            links += 1
    heads = sum(1 for b in doc.blocks if b[0] == "h")
    items = 0
    for b in doc.blocks:
        if b[0] == "list":
            stack = list(b[2])
            while stack:
                _r, kids = stack.pop()
                items += 1
                stack += kids
    cells = 0
    for b in doc.blocks:
        if b[0] == "table":
            if fmt == "md":  # no merged cells: every place is a cell
                cells += len(b[1]) * sum(c[1] for c in b[1][0])
            else:
                cells += sum(len(row) for row in b[1])
    pics = len(doc.images)
    out = {"words": words, "headings": heads, "list_items": items, "table_cells": cells, "links": links,
           "pictures": pics, "footnotes": notes}
    if fmt == "html":
        out["footnotes"] = None  # HTML has no footnotes: their text is at the end, a numbered list
        out["list_items"] += notes
    if fmt == "txt":
        out.update(headings=None, list_items=None, table_cells=None, links=None, pictures=None, footnotes=None)
    return out


# ---- writers

def _grid(rows: list) -> tuple[int, list[list]]:
    """Places of a table: grid[r][c] = (cell, origin?) or None."""
    cols = sum(c[1] for c in rows[0])
    grid = [[None] * cols for _ in rows]
    for r, row in enumerate(rows):
        c = 0
        for cell in row:
            while grid[r][c] is not None:
                c += 1
            for dr in range(cell[2]):
                for dc in range(cell[1]):
                    grid[r + dr][c + dc] = (cell, dr == 0 and dc == 0, dr, dc)
            c += cell[1]
    return cols, grid


def to_html(doc: Doc, folder: Path) -> Path:
    notes: list[str] = []

    def runs(rs):
        out = ""
        for r in rs:
            t = escape(r.text)
            for m, tag in (("b", "strong"), ("i", "em"), ("u", "u"), ("s", "s")):
                if m in r.marks:
                    t = f"<{tag}>{t}</{tag}>"
            if r.link:
                t = f'<a href="{r.link}">{t}</a>'
            out += t
            if r.note:
                notes.append(r.note)
                out += f'<sup><a href="#fn{len(notes)}">{len(notes)}</a></sup>'
        return out

    def lst(ordered, items):
        tag = "ol" if ordered else "ul"
        return f"<{tag}>" + "".join(f"<li>{runs(r)}{lst(ordered, k) if k else ''}</li>" for r, k in items) + f"</{tag}>"

    body, brk = [], False
    for blk in doc.blocks:
        style = ' style="page-break-before: always"' if brk else ""
        brk = False
        if blk[0] == "h":
            body.append(f"<h{blk[1]}{style}>{runs(blk[2])}</h{blk[1]}>")
        elif blk[0] == "p":
            rtl = ' dir="rtl"' if len(blk) > 2 else ""
            body.append(f"<p{style}{rtl}>{runs(blk[1])}</p>")
        elif blk[0] == "list":
            body.append(lst(blk[1], blk[2]))
        elif blk[0] == "table":
            rows = []
            for r, row in enumerate(blk[1]):
                tag = "th" if r == 0 else "td"
                cells = "".join(f"<{tag}{f' colspan={s}' if s > 1 else ''}{f' rowspan={d}' if d > 1 else ''}>"
                                f"{runs(c)}</{tag}>" for c, s, d in row)
                rows.append(f"<tr>{cells}</tr>")
            body.append('<table border="1">' + "".join(rows) + "</table>")
        elif blk[0] == "img":
            body.append(f'<p><img src="{blk[1]}" width="{blk[2]}" height="{blk[3]}" alt="{blk[1]}"></p>')
        elif blk[0] == "pagebreak":
            brk = True
    if notes:
        body.append("<hr><ol>" + "".join(f'<li id="fn{n + 1}">{escape(t)}</li>' for n, t in enumerate(notes)) + "</ol>")
    path = folder / f"{doc.name}.html"
    path.write_text(f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>{doc.name}</title></head><body>\n'
                    + "\n".join(body) + "\n</body></html>\n", encoding="utf-8")
    return path


def _md_esc(t: str) -> str:
    return re.sub(r"([\\`*_\[\]#|~<>])", r"\\\1", t)


def to_md(doc: Doc, folder: Path) -> Path:
    notes: list[str] = []

    def runs(rs):
        out = ""
        for r in rs:
            t = _md_esc(r.text)
            if t.strip():
                lead, core, trail = re.match(r"^(\s*)(.*?)(\s*)$", t).groups()
                if "s" in r.marks:
                    core = f"~~{core}~~"
                if "i" in r.marks:
                    core = f"*{core}*"
                if "b" in r.marks:
                    core = f"**{core}**"
                if r.link:
                    core = f"[{core}]({r.link})"
                t = lead + core + trail
            out += t
            if r.note:
                notes.append(r.note)
                out += f"[^{len(notes)}]"
        return out

    def lst(ordered, items, depth=0):
        lines = []
        for n, (r, kids) in enumerate(items):
            mark = f"{n + 1}." if ordered else "-"
            lines.append("    " * depth + f"{mark} {runs(r)}")
            if kids:
                lines += lst(ordered, kids, depth + 1)
        return lines

    out = []
    for blk in doc.blocks:
        if blk[0] == "h":
            out.append("#" * blk[1] + " " + runs(blk[2]))
        elif blk[0] == "p":
            out.append(runs(blk[1]))
        elif blk[0] == "list":
            out.append("\n".join(lst(blk[1], blk[2])))
        elif blk[0] == "table":
            cols, grid = _grid(blk[1])
            lines = []
            for r, row in enumerate(grid):
                vals = [runs(p[0][0]) if p and p[1] else "" for p in row]
                lines.append("| " + " | ".join(vals) + " |")
                if r == 0:
                    lines.append("|" + "---|" * cols)
            out.append("\n".join(lines))
        elif blk[0] == "img":
            out.append(f"![{blk[1]}]({blk[1]})")
    for n, t in enumerate(notes):
        out.append(f"[^{n + 1}]: {_md_esc(t)}")
    path = folder / f"{doc.name}.md"
    path.write_text("\n\n".join(out) + "\n", encoding="utf-8")
    return path


def to_txt(doc: Doc, folder: Path) -> Path:
    notes: list[str] = []

    def runs(rs):
        out = ""
        for r in rs:
            out += r.text
            if r.note:
                notes.append(r.note)
                out += f"[{len(notes)}]"
        return out

    def lst(ordered, items, depth=0):
        lines = []
        for n, (r, kids) in enumerate(items):
            lines.append("  " * depth + (f"{n + 1}. " if ordered else "* ") + runs(r))
            lines += lst(ordered, kids, depth + 1) if kids else []
        return lines

    out = []
    for blk in doc.blocks:
        if blk[0] == "h":
            out.append(runs(blk[2]))
        elif blk[0] == "p":
            out.append(runs(blk[1]))
        elif blk[0] == "list":
            out.append("\n".join(lst(blk[1], blk[2])))
        elif blk[0] == "table":
            out.append("\n".join("\t".join(runs(c[0]) for c in row) for row in blk[1]))
    out += [f"[{n + 1}] {t}" for n, t in enumerate(notes)]
    path = folder / f"{doc.name}.txt"
    path.write_text("\n\n".join(out) + "\n", encoding="utf-8")
    return path


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
EMU = 9525  # per pixel at 96 dpi
EXTERNAL = ' TargetMode="External"'


def to_docx(doc: Doc, folder: Path) -> Path:
    rels: list[tuple[str, str, str, bool]] = []  # id, type, target, external
    notes: list[str] = []
    nums: list[tuple[int, int]] = []  # (num id, abstract id)

    def rid(kind: str, target: str, external: bool = False) -> str:
        i = f"rId{len(rels) + 10}"
        rels.append((i, kind, target, external))
        return i

    def text_run(t: str, props: str = "") -> str:
        return f'<w:r>{f"<w:rPr>{props}</w:rPr>" if props else ""}<w:t xml:space="preserve">{escape(t)}</w:t></w:r>'

    def runs(rs, rtl=False):
        out = ""
        for r in rs:
            props = "".join({"b": "<w:b/>", "i": "<w:i/>", "u": '<w:u w:val="single"/>', "s": "<w:strike/>"}[m]
                            for m in "bius" if m in r.marks) + ("<w:rtl/>" if rtl else "")
            if r.link:
                i = rid("hyperlink", r.link, True)
                out += f'<w:hyperlink r:id="{i}">' + text_run(r.text, '<w:rStyle w:val="Hyperlink"/>' + props) \
                    + "</w:hyperlink>"
            else:
                out += text_run(r.text, props)
            if r.note:
                notes.append(r.note)
                out += (f'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr>'
                        f'<w:footnoteReference w:id="{len(notes)}"/></w:r>')
        return out

    def para(content: str, ppr: str = "") -> str:
        return f'<w:p>{f"<w:pPr>{ppr}</w:pPr>" if ppr else ""}{content}</w:p>'

    def lst(ordered, items):
        num = len(nums) + 1
        nums.append((num, 1 if ordered else 0))
        out = []

        def walk(its, lvl):
            for r, kids in its:
                out.append(para(runs(r), f'<w:pStyle w:val="ListParagraph"/><w:numPr><w:ilvl w:val="{lvl}"/>'
                                         f'<w:numId w:val="{num}"/></w:numPr>'))
                walk(kids, lvl + 1)
        walk(items, 0)
        return "".join(out)

    body = []
    pics = 0
    for blk in doc.blocks:
        if blk[0] == "h":
            body.append(para(runs(blk[2]), f'<w:pStyle w:val="Heading{blk[1]}"/>'))
        elif blk[0] == "p":
            rtl = len(blk) > 2
            body.append(para(runs(blk[1], rtl), "<w:bidi/>" if rtl else ""))
        elif blk[0] == "list":
            body.append(lst(blk[1], blk[2]))
        elif blk[0] == "table":
            cols, grid = _grid(blk[1])
            width = 9000 // cols
            xml = ['<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/><w:tblBorders>'
                   + "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
                             for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
                   + "</w:tblBorders></w:tblPr><w:tblGrid>" + f'<w:gridCol w:w="{width}"/>' * cols + "</w:tblGrid>"]
            for row in grid:
                xml.append("<w:tr>")
                for place in row:
                    cell, origin, dr, dc = place
                    if dc:
                        continue  # covered by the cell to its left (gridSpan)
                    span = f'<w:gridSpan w:val="{cell[1]}"/>' if cell[1] > 1 else ""
                    vm = ('<w:vMerge w:val="restart"/>' if dr == 0 else "<w:vMerge/>") if cell[2] > 1 else ""
                    content = runs(cell[0]) if origin else ""
                    xml.append(f'<w:tc><w:tcPr><w:tcW w:w="{width * cell[1]}" w:type="dxa"/>{span}{vm}</w:tcPr>'
                               f"{para(content)}</w:tc>")
                xml.append("</w:tr>")
            xml.append("</w:tbl>")
            body.append("".join(xml))
            body.append(para(""))
        elif blk[0] == "img":
            pics += 1
            i = rid("image", f"media/{blk[1]}")
            cx, cy = blk[2] * EMU, blk[3] * EMU
            body.append(para(
                f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
                f'<wp:docPr id="{pics}" name="Picture {pics}" descr="{blk[1]}"/>'
                '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                f'<pic:nvPicPr><pic:cNvPr id="{pics}" name="{blk[1]}"/><pic:cNvPicPr/></pic:nvPicPr>'
                f'<pic:blipFill><a:blip r:embed="{i}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
                f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
                '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>'
                "</wp:inline></w:drawing></w:r>"))
        elif blk[0] == "pagebreak":
            body.append(para('<w:r><w:br w:type="page"/></w:r>'))
    ns = (f'xmlns:w="{W}" xmlns:r="{R}" '
          'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"')
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document {ns}><w:body>'
                + "".join(body) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" '
                'w:bottom="1440" w:left="1440" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')
    footnotes = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:footnotes {ns}>'
                 '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
                 '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r>'
                 "</w:p></w:footnote>"
                 + "".join(f'<w:footnote w:id="{n + 1}"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
                           f'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r>'
                           f'{text_run(" " + t)}</w:p></w:footnote>' for n, t in enumerate(notes))
                 + "</w:footnotes>")

    def heading(n):
        return (f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
                f'<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/>'
                f'<w:outlineLvl w:val="{n - 1}"/></w:pPr><w:rPr><w:b/><w:sz w:val="{36 - 4 * n}"/></w:rPr></w:style>')
    styles = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:styles {ns}>'
              '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>'
              "</w:style>" + "".join(heading(n) for n in (1, 2, 3))
              + '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
              '<w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="720"/></w:pPr></w:style>'
              '<w:style w:type="paragraph" w:styleId="FootnoteText"><w:name w:val="footnote text"/>'
              '<w:basedOn w:val="Normal"/><w:rPr><w:sz w:val="20"/></w:rPr></w:style>'
              '<w:style w:type="character" w:styleId="FootnoteReference"><w:name w:val="footnote reference"/>'
              '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>'
              '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>'
              '<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style></w:styles>')

    def levels(ordered):
        out = ""
        for lvl in range(3):
            fmt, text = ("decimal", f"%{lvl + 1}.") if ordered else ("bullet", "\u2022\u25e6\u25aa"[lvl])
            out += (f'<w:lvl w:ilvl="{lvl}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/>'
                    f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/>'
                    f'<w:pPr><w:ind w:left="{720 * (lvl + 1)}" w:hanging="360"/></w:pPr></w:lvl>')
        return out
    numbering = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:numbering {ns}>'
                 f'<w:abstractNum w:abstractNumId="0">{levels(False)}</w:abstractNum>'
                 f'<w:abstractNum w:abstractNumId="1">{levels(True)}</w:abstractNum>'
                 + "".join(f'<w:num w:numId="{n}"><w:abstractNumId w:val="{a}"/>'
                           + ('<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>' if a else "")
                           + "</w:num>" for n, a in nums) + "</w:numbering>")
    pkg = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="{pkg}/styles" Target="styles.xml"/>'
                f'<Relationship Id="rId2" Type="{pkg}/numbering" Target="numbering.xml"/>'
                f'<Relationship Id="rId3" Type="{pkg}/footnotes" Target="footnotes.xml"/>'
                + "".join(f'<Relationship Id="{i}" Type="{pkg}/{k}" Target="{escape(t)}"'
                          f"{EXTERNAL if ext else ''}/>" for i, k, t, ext in rels)
                + "</Relationships>")
    wml = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
             f'<Override PartName="/word/document.xml" ContentType="{wml}.document.main+xml"/>'
             f'<Override PartName="/word/styles.xml" ContentType="{wml}.styles+xml"/>'
             f'<Override PartName="/word/numbering.xml" ContentType="{wml}.numbering+xml"/>'
             f'<Override PartName="/word/footnotes.xml" ContentType="{wml}.footnotes+xml"/></Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="rId1" Type="{pkg}/officeDocument" Target="word/document.xml"/></Relationships>')
    path = folder / f"{doc.name}.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", styles)
        z.writestr("word/numbering.xml", numbering)
        z.writestr("word/footnotes.xml", footnotes)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        for name, data in doc.images.items():
            z.writestr(f"word/media/{name}", data)
    return path


ODF_NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
          'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0" '
          'xmlns:xlink="http://www.w3.org/1999/xlink" '
          'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" office:version="1.3"')


def to_odt(doc: Doc, folder: Path) -> Path:
    notes = [0]
    used_marks: set[str] = set()

    def runs(rs):
        out = ""
        for r in rs:
            t = escape(r.text)
            if r.marks:
                key = "".join(m for m in "bius" if m in r.marks)
                used_marks.add(key)
                t = f'<text:span text:style-name="T{key}">{t}</text:span>'
            if r.link:
                t = f'<text:a xlink:type="simple" xlink:href="{escape(r.link)}">{t}</text:a>'
            out += t
            if r.note:
                notes[0] += 1
                n = notes[0]
                out += (f'<text:note text:id="ftn{n}" text:note-class="footnote"><text:note-citation>{n}'
                        f'</text:note-citation><text:note-body><text:p text:style-name="Footnote">{escape(r.note)}'
                        "</text:p></text:note-body></text:note>")
        return out

    def lst(ordered, items, top=True):
        style = f' text:style-name="{"LN" if ordered else "LB"}"' if top else ""
        out = f"<text:list{style}>"
        for r, kids in items:
            out += f"<text:list-item><text:p>{runs(r)}</text:p>{lst(ordered, kids, False) if kids else ''}</text:list-item>"
        return out + "</text:list>"

    body, brk, tables, pics = [], False, 0, 0
    for blk in doc.blocks:
        pstyle = "PB" if brk else None
        brk = False
        if blk[0] == "h":
            name = f"H{blk[1]}B" if pstyle else f"Heading_20_{blk[1]}"
            body.append(f'<text:h text:style-name="{name}" text:outline-level="{blk[1]}">{runs(blk[2])}</text:h>')
        elif blk[0] == "p":
            name = "PR" if len(blk) > 2 else (pstyle or "Standard")
            body.append(f'<text:p text:style-name="{name}">{runs(blk[1])}</text:p>')
        elif blk[0] == "list":
            body.append(lst(blk[1], blk[2]))
        elif blk[0] == "table":
            tables += 1
            cols, grid = _grid(blk[1])
            xml = [(f'<table:table table:name="Table{tables}" table:style-name="Tbl">'
                    f'<table:table-column table:number-columns-repeated="{cols}"/>')]
            for row in grid:
                xml.append("<table:table-row>")
                for cell, origin, _dr, _dc in row:
                    if not origin:
                        xml.append("<table:covered-table-cell/>")
                        continue
                    span = f' table:number-columns-spanned="{cell[1]}"' if cell[1] > 1 else ""
                    down = f' table:number-rows-spanned="{cell[2]}"' if cell[2] > 1 else ""
                    xml.append(f'<table:table-cell table:style-name="Cell" office:value-type="string"{span}{down}>'
                               f"<text:p>{runs(cell[0])}</text:p></table:table-cell>")
                xml.append("</table:table-row>")
            xml.append("</table:table>")
            body.append("".join(xml))
        elif blk[0] == "img":
            pics += 1
            body.append(f'<text:p><draw:frame draw:name="Image{pics}" text:anchor-type="as-char" '
                        f'svg:width="{blk[2] / 96:.3f}in" svg:height="{blk[3] / 96:.3f}in"><draw:image '
                        f'xlink:href="Pictures/{blk[1]}" xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/>'
                        f"<svg:desc>{blk[1]}</svg:desc></draw:frame></text:p>")
        elif blk[0] == "pagebreak":
            brk = True
    marks = {"b": 'fo:font-weight="bold"', "i": 'fo:font-style="italic"',
             "u": 'style:text-underline-style="solid" style:text-underline-width="auto" style:text-underline-color="font-color"',
             "s": 'style:text-line-through-style="solid"'}
    auto = "".join(f'<style:style style:name="T{k}" style:family="text"><style:text-properties '
                   f'{" ".join(marks[m] for m in k)}/></style:style>' for k in sorted(used_marks))
    auto += ('<style:style style:name="PB" style:family="paragraph" style:parent-style-name="Standard">'
             '<style:paragraph-properties fo:break-before="page"/></style:style>'
             '<style:style style:name="PR" style:family="paragraph" style:parent-style-name="Standard">'
             '<style:paragraph-properties style:writing-mode="rl-tb" fo:text-align="end"/></style:style>'
             + "".join(f'<style:style style:name="H{n}B" style:family="paragraph" style:parent-style-name='
                       f'"Heading_20_{n}"><style:paragraph-properties fo:break-before="page"/></style:style>'
                       for n in (1, 2, 3))
             + '<style:style style:name="Tbl" style:family="table"><style:table-properties style:width="6in"/>'
             '</style:style><style:style style:name="Cell" style:family="table-cell"><style:table-cell-properties '
             'fo:border="0.5pt solid #000000" fo:padding="0.04in"/></style:style>'
             '<text:list-style style:name="LB">'
             + "".join(f'<text:list-level-style-bullet text:level="{lv}" text:bullet-char="{"•◦▪"[lv - 1]}">'
                       f'<style:list-level-properties text:list-level-position-and-space-mode="label-alignment">'
                       f'<style:list-level-label-alignment text:label-followed-by="listtab" fo:text-indent="-0.25in" '
                       f'fo:margin-left="{0.5 * lv}in"/></style:list-level-properties></text:list-level-style-bullet>'
                       for lv in (1, 2, 3))
             + '</text:list-style><text:list-style style:name="LN">'
             + "".join(f'<text:list-level-style-number text:level="{lv}" style:num-suffix="." style:num-format="1">'
                       f'<style:list-level-properties text:list-level-position-and-space-mode="label-alignment">'
                       f'<style:list-level-label-alignment text:label-followed-by="listtab" fo:text-indent="-0.25in" '
                       f'fo:margin-left="{0.5 * lv}in"/></style:list-level-properties></text:list-level-style-number>'
                       for lv in (1, 2, 3))
             + "</text:list-style>")
    content = (f'<?xml version="1.0" encoding="UTF-8"?>\n<office:document-content {ODF_NS}>'
               f"<office:automatic-styles>{auto}</office:automatic-styles><office:body><office:text>"
               + "".join(body) + "</office:text></office:body></office:document-content>")
    styles = (f'<?xml version="1.0" encoding="UTF-8"?>\n<office:document-styles {ODF_NS}><office:styles>'
              '<style:style style:name="Standard" style:family="paragraph" style:class="text"/>'
              '<style:style style:name="Heading" style:family="paragraph" style:parent-style-name="Standard" '
              'style:class="text"><style:text-properties fo:font-weight="bold"/></style:style>'
              + "".join(f'<style:style style:name="Heading_20_{n}" style:display-name="Heading {n}" '
                        f'style:family="paragraph" style:parent-style-name="Heading" style:default-outline-level="{n}" '
                        f'style:class="text"><style:text-properties fo:font-size="{20 - 2 * n}pt"/></style:style>'
                        for n in (1, 2, 3))
              + '<style:style style:name="Footnote" style:family="paragraph" style:parent-style-name="Standard" '
              'style:class="extra"><style:text-properties fo:font-size="10pt"/></style:style>'
              "</office:styles></office:document-styles>")
    files = ['<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>',
             '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>',
             '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>']
    files += [f'<manifest:file-entry manifest:full-path="Pictures/{n}" manifest:media-type="image/png"/>'
              for n in doc.images]
    manifest = ('<?xml version="1.0" encoding="UTF-8"?>\n<manifest:manifest xmlns:manifest='
                '"urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">'
                + "".join(files) + "</manifest:manifest>")
    path = folder / f"{doc.name}.odt"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text", zipfile.ZIP_STORED)
        z.writestr("content.xml", content)
        z.writestr("styles.xml", styles)
        z.writestr("META-INF/manifest.xml", manifest)
        for name, data in doc.images.items():
            z.writestr(f"Pictures/{name}", data)
    return path


def _rtf_text(t: str) -> str:
    out = []
    for ch in t:
        o = ord(ch)
        if ch in "\\{}":
            out.append("\\" + ch)
        elif o < 128:
            out.append(ch)
        else:
            out.append(f"\\u{o if o < 32768 else o - 65536}?")
    return "".join(out)


def to_rtf(doc: Doc, folder: Path) -> Path:
    lists = [0]

    def runs(rs):
        out = ""
        for r in rs:
            t = _rtf_text(r.text)
            ctl = "".join({"b": "\\b", "i": "\\i", "u": "\\ul", "s": "\\strike"}[m] for m in "bius" if m in r.marks)
            if ctl:
                t = "{" + ctl + " " + t + "}"
            if r.link:
                t = ('{\\field{\\*\\fldinst{HYPERLINK "' + r.link + '"}}{\\fldrslt{\\ul\\cf1 ' + t + "}}}")
            out += t
            if r.note:
                out += ("{\\super\\chftn}{\\footnote\\pard\\plain\\s9\\fs20{\\super\\chftn} "
                        + _rtf_text(r.note) + "}")
        return out

    def lst(ordered, items):
        lists[0] += 1
        ls = lists[0]
        out = []

        def walk(its, lvl):
            for n, (r, kids) in enumerate(its):
                label = f"{n + 1}." if ordered else "\\'95"
                out.append(f"\\pard\\plain\\ls{ls}\\ilvl{lvl}\\fi-360\\li{720 * (lvl + 1)} "
                           f"{{\\listtext\\pard\\plain {label}\\tab}}{runs(r)}\\par\n")
                walk(kids, lvl + 1)
        walk(items, 0)
        return "".join(out), ordered

    body, list_kinds = [], []
    for blk in doc.blocks:
        if blk[0] == "h":
            n = blk[1]
            body.append(f"\\pard\\plain\\s{n}\\outlinelevel{n - 1}\\keepn\\b\\fs{36 - 4 * n} {runs(blk[2])}\\par\n")
        elif blk[0] == "p":
            rtl = "\\rtlpar\\qr" if len(blk) > 2 else ""
            body.append(f"\\pard\\plain{rtl} {runs(blk[1])}\\par\n")
        elif blk[0] == "list":
            text, ordered = lst(blk[1], blk[2])
            list_kinds.append(ordered)
            body.append(text)
        elif blk[0] == "table":
            cols, grid = _grid(blk[1])
            width = 9000 // cols
            for row in grid:
                defs = "\\trowd\\trgaph108"
                cells = ""
                for c, (cell, origin, dr, dc) in enumerate(row):
                    border = "\\clbrdrt\\brdrs\\clbrdrl\\brdrs\\clbrdrb\\brdrs\\clbrdrr\\brdrs"
                    merge = ""
                    if cell[1] > 1:
                        merge += "\\clmgf" if dc == 0 else "\\clmrg"
                    if cell[2] > 1:
                        merge += "\\clvmgf" if dr == 0 else "\\clvmrg"
                    defs += f"{merge}{border}\\cellx{width * (c + 1)}"
                    cells += f"\\pard\\plain\\intbl {runs(cell[0]) if origin else ''}\\cell "
                body.append(f"{defs}\n{cells}\\row\n")
            body.append("\\pard\\plain\\par\n")
        elif blk[0] == "img":
            data = doc.images[blk[1]]
            body.append(f"\\pard\\plain {{\\*\\shppict{{\\pict\\pngblip\\picw{blk[2]}\\pich{blk[3]}"
                        f"\\picwgoal{blk[2] * 15}\\pichgoal{blk[3] * 15}\n{data.hex()}}}}}\\par\n")
        elif blk[0] == "pagebreak":
            body.append("\\page\n")
    listtable = []
    for n, ordered in enumerate(list_kinds, 1):
        levels = ""
        for lvl in range(3):
            if ordered:
                levels += (f"{{\\listlevel\\levelnfc0\\levelnfcn0\\leveljc0\\levelstartat1{{\\leveltext\\'02\\'0{lvl}.;}}"
                           f"{{\\levelnumbers\\'01;}}\\fi-360\\li{720 * (lvl + 1)}}}")
            else:
                levels += (f"{{\\listlevel\\levelnfc23\\levelnfcn23\\leveljc0\\levelstartat1{{\\leveltext\\'01\\u8226 ?;}}"
                           f"{{\\levelnumbers;}}\\fi-360\\li{720 * (lvl + 1)}}}")
        listtable.append(f"{{\\list\\listtemplateid{n}{levels}\\listid{n}}}")
    head = ("{\\rtf1\\ansi\\ansicpg1252\\deff0{\\fonttbl{\\f0\\fswiss Arial;}}{\\colortbl;\\red5\\green99\\blue193;}\n"
            "{\\stylesheet{\\s0 Normal;}" + "".join(f"{{\\s{n}\\outlinelevel{n - 1}\\keepn\\b\\fs{36 - 4 * n} heading {n};}}"
                                                     for n in (1, 2, 3))
            + "{\\s9\\fs20 footnote text;}}\n"
            + "{\\*\\listtable" + "".join(listtable) + "}\n{\\*\\listoverridetable"
            + "".join(f"{{\\listoverride\\listid{n}\\listoverridecount0\\ls{n}}}" for n in range(1, len(list_kinds) + 1))
            + "}\n\\paperw11906\\paperh16838\\margl1440\\margr1440\\margt1440\\margb1440\n")
    path = folder / f"{doc.name}.rtf"
    path.write_text(head + "".join(body) + "}\n", encoding="ascii")
    return path


WRITERS = {"docx": to_docx, "odt": to_odt, "rtf": to_rtf, "html": to_html, "md": to_md, "txt": to_txt}


def generate(out: Path, docs: int, seed: int) -> dict:
    """Writes every document in every format into out/<fmt>/ (pictures beside the HTML and Markdown) and returns
    {path: counts}."""
    manifest = {}
    for i in range(docs):
        doc = make(seed, i)
        for fmt, write in WRITERS.items():
            folder = out / fmt
            folder.mkdir(parents=True, exist_ok=True)
            if fmt in ("html", "md"):
                for name, data in doc.images.items():
                    (folder / f"{doc.name}-{name}").write_bytes(data)
                renamed = Doc(doc.name, [(b[0], f"{doc.name}-{b[1]}", *b[2:]) if b[0] == "img" else b
                                         for b in doc.blocks], {f"{doc.name}-{k}": v for k, v in doc.images.items()})
                path = write(renamed, folder)
            else:
                path = write(doc, folder)
            manifest[str(path)] = counts(doc, fmt)
    return manifest


# ---- what a .docx holds, from its XML

def count_docx(path: Path) -> dict:
    import xml.etree.ElementTree as ET
    w = "{" + W + "}"
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        doc = ET.fromstring(z.read("word/document.xml"))
        styles = ET.fromstring(z.read("word/styles.xml")) if "word/styles.xml" in names else None
        extra = [ET.fromstring(z.read(n)) for n in ("word/footnotes.xml", "word/endnotes.xml") if n in names]
    heading_ids, list_styles = set(), set()
    if styles is not None:
        for st in styles.iter(w + "style"):
            sid = st.get(w + "styleId", "")
            name = (st.find(w + "name").get(w + "val", "") if st.find(w + "name") is not None else "").lower()
            ppr = st.find(w + "pPr")
            if re.fullmatch(r"heading [1-9]|title", name) or (ppr is not None and ppr.find(w + "outlineLvl") is not None
                                                             and ppr.find(w + "outlineLvl").get(w + "val") != "9"):
                heading_ids.add(sid)
            if ppr is not None and ppr.find(w + "numPr") is not None:
                list_styles.add(sid)
    body = doc.find(w + "body")
    words: list[str] = []
    for root in [body, *extra]:
        for t in root.iter(w + "t"):
            words += tokens(t.text or "")
    heads = items = 0
    for p in body.iter(w + "p"):
        ppr = p.find(w + "pPr")
        style = ppr.find(w + "pStyle").get(w + "val") if ppr is not None and ppr.find(w + "pStyle") is not None else ""
        has_text = any((t.text or "").strip() for t in p.iter(w + "t"))
        if not has_text:
            continue
        if style in heading_ids or (ppr is not None and ppr.find(w + "outlineLvl") is not None):
            heads += 1
            continue  # a numbered heading is a heading, not a list item
        num = ppr.find(w + "numPr") if ppr is not None else None
        if (num is not None and (num.find(w + "numId") is None or num.find(w + "numId").get(w + "val") != "0")) \
                or style in list_styles:
            items += 1
    cells = 0
    for tc in body.iter(w + "tc"):
        vm = tc.find(f"{w}tcPr/{w}vMerge")
        if vm is None or vm.get(w + "val") == "restart":
            cells += 1
    links = sum(1 for h in body.iter(w + "hyperlink") if h.get("{" + R + "}id"))
    links += sum(1 for f in body.iter(w + "instrText") if (f.text or "").strip().upper().startswith("HYPERLINK")
                 and '\\l' not in (f.text or ""))
    pics = sum(1 for _ in body.iter("{http://schemas.openxmlformats.org/drawingml/2006/picture}pic"))
    pics += sum(1 for _ in body.iter("{urn:schemas-microsoft-com:vml}imagedata"))
    notes = sum(1 for _ in body.iter(w + "footnoteReference")) + sum(1 for _ in body.iter(w + "endnoteReference"))
    return {"words": words, "headings": heads, "list_items": items, "table_cells": cells, "links": links,
            "pictures": pics, "footnotes": notes}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--docs", type=int, default=8)
    ap.add_argument("--seed", type=int, default=16)
    a = ap.parse_args()
    manifest = generate(a.out, a.docs, a.seed)
    (a.out / "counts.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    print(f"{len(manifest)} files in {a.out}")


if __name__ == "__main__":
    main()
