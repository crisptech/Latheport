"""Markdown and HTML, plus Word -> HTML. HTML -> Word/ODT/RTF is LibreOffice's job (documents.py)."""

import html
import re
from pathlib import Path

from ..losses import loss
from ..registry import converter
from ..textfile import read_text

_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>{author}
<style>body{{max-width:46em;margin:2em auto;padding:0 1em;font-family:system-ui,sans-serif;line-height:1.55}}
pre{{background:#f4f4f4;padding:.8em;overflow:auto}}table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:.3em .6em}}
img{{max-width:100%}}</style>
</head><body>
{body}
</body></html>
"""


def page(title: str, body: str, author: str = "") -> str:
    meta = f'<meta name="author" content="{html.escape(author)}">' if author else ""
    return _PAGE.format(title=html.escape(title), author=meta, body=body)


def _front_matter(text: str) -> tuple[dict, str]:
    """Only a leading, fenced YAML mapping is metadata. Keep Markdown rules intact."""
    match = re.match(r"---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", text, re.MULTILINE | re.DOTALL)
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
    import markdown
    fields, text = _front_matter(read_text(src))
    body = markdown.markdown(text, extensions=["extra", "sane_lists"])
    title = fields.get("title") or src.stem
    dst.write_text(page(title, body, fields.get("author", "")), encoding="utf-8")


@converter(inputs={"html"}, outputs={"md"},
           notes=lambda s, d, o: [loss("Markdown keeps headings, lists, links, tables and emphasis: page styles "
                                       "and scripts are left out", weight=0)])
def html_to_markdown(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    from bs4 import BeautifulSoup
    from markdownify import markdownify
    soup = BeautifulSoup(read_text(src), "html.parser")
    for tag in soup(["script", "style", "head"]):
        tag.decompose()
    body = soup.body or soup
    md = markdownify(str(body), heading_style="ATX", bullets="-", strip=["span"])
    dst.write_text(md.strip() + "\n", encoding="utf-8")


# Word/LibreOffice character and paragraph *styles* (as opposed to direct formatting) that
# mammoth doesn't map by default. LibreOffice imports <em>/<code>/<pre> as these styles.
_DOCX_STYLES = """
r[style-name='Emphasis'] => em
r[style-name='Strong'] => strong
r[style-name='Strong Emphasis'] => strong
r[style-name='Source Text'] => code
r[style-name='Teletype'] => code
p[style-name='Preformatted Text'] => pre:separator('\\n')
p[style-name='Block Quotation'] => blockquote > p:fresh
p[style-name='Quotations'] => blockquote > p:fresh
p[style-name='Quote'] => blockquote > p:fresh
"""


@converter(inputs={"docx"}, outputs={"html"},
           notes=lambda s, d, o: [loss("Word styles become plain HTML (headings, lists, tables, pictures, "
                                       "emphasis): fonts and colors are left out", weight=0)])
def docx_to_html(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    import mammoth
    with src.open("rb") as f:
        result = mammoth.convert_to_html(f, style_map=_DOCX_STYLES)  # images embed as data: URIs
    dst.write_text(page(src.stem, result.value), encoding="utf-8")
