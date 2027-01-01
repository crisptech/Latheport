"""Markdown and HTML, plus Word -> HTML. HTML -> Word/ODT/RTF goes through bookport (writing.py)."""

import html
import re
from pathlib import Path

from ..errors import ConversionError, unreadable
from ..losses import loss
from ..registry import converter
from ..textfile import read_text

_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>{author}
<style>body{{max-width:46em;margin:2em auto;padding:0 1em;font-family:system-ui,sans-serif;line-height:1.55}}
pre{{background:#f4f4f4;padding:.8em;overflow:auto}}table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:.3em .6em}}
img{{max-width:100%}}.markdown-alert{{border-left:.25em solid #888;padding:0 1em;margin:1em 0}}
.markdown-alert-title{{font-weight:600}}.sr-only{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}}
</style>
</head><body>
{body}
</body></html>
"""


def page(title: str, body: str, author: str = "") -> str:
    meta = f'<meta name="author" content="{html.escape(author)}">' if author else ""
    return _PAGE.format(title=html.escape(title), author=meta, body=body)


def _front_matter(text: str) -> tuple[dict, str]:
    """(a leading, fenced YAML mapping's fields, the Markdown after it). Anything else between rules stays Markdown."""
    match = re.match(r"\ufeff?---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        return {}, text
    import yaml
    try:
        # Keep scalar values as text, including dates and titles like "Yes".
        fields = yaml.load(match[1], Loader=yaml.BaseLoader)
    except (yaml.YAMLError, RecursionError):
        return {}, text
    if not isinstance(fields, dict) or not fields:
        return {}, text
    authors = fields.get("author")
    if isinstance(authors, list):
        fields["author"] = ", ".join(
            name.strip() for name in authors if isinstance(name, str) and name.strip()
        )
    return {k: v for k, v in fields.items() if isinstance(v, str)}, text[match.end():]


@converter(inputs={"md"}, outputs={"html"})
def markdown_to_html(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    # GitHub's Markdown: CommonMark, tables, task lists, alerts, footnotes
    from bookport.fmt import gfm

    from .email import clean_fragment
    fields, text = _front_matter(read_text(src))
    # a .md file can come from anyone: its raw HTML may not run or reach out when the page is opened. GFM's
    # filter is off because the cleaner takes <script>, <iframe>... out whole, not as text
    body = clean_fragment(gfm.to_html(text, tagfilter=False))
    title = (fields.get("title") or "").strip() or src.stem
    dst.write_text(page(title, body, fields.get("author", "")), encoding="utf-8")


@converter(inputs={"html"}, outputs={"md"},
           notes=lambda s, d, o: [loss("Markdown keeps headings, lists, links, tables and emphasis: page styles "
                                       "and scripts are left out", weight=0)])
def html_to_markdown(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    from .. import htmltomd, htmltree
    soup = htmltree.parse(read_text(src))
    dst.write_text(htmltomd.to_markdown(soup.find("body") or soup), encoding="utf-8")


@converter(inputs={"docx"}, outputs={"html"},
           notes=lambda s, d, o: [loss("Word styles become plain HTML (headings, lists, tables, pictures, "
                                       "emphasis): fonts and colors are left out", weight=0)])
def docx_to_html(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    # officeport's HTML writer (its document model, as the PDF and .odt routes use): headings, lists, tables with
    # merged cells, links, pictures as data: URIs, notes; Word's and LibreOffice's emphasis, code and quote styles
    try:
        import officeport  # loads typeport.dll: a build without it, or a broken one, raises here
        from officeport import html as office_html
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        raise ConversionError(f"Word files can't be turned into pages: {exc}") from None
    try:
        body, _not_written = office_html.body(officeport.read_document(src, "docx"), src)
    except officeport.OfficeportError as exc:
        raise unreadable(src_fmt, exc) from None
    dst.write_text(page(src.stem, body), encoding="utf-8")
