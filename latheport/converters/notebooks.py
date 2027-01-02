"""Jupyter notebooks (.ipynb, which is JSON) to Markdown and HTML: text cells as written, code
cells as code blocks, and their saved outputs (text, tables, pictures) below them."""

import base64
import html
import json
import re
from pathlib import Path
from urllib.parse import unquote

from ..errors import ConversionError
from ..registry import converter
from ..textfile import read_text
from .markup import page


def _text(value) -> str:
    return "".join(value) if isinstance(value, list) else str(value or "")


def _stream_text(value) -> str:
    """Printed output as visible text: no colour codes or overwritten progress lines."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", _text(value))
    # A CRLF is a line ending. A lone CR returns the cursor to the start of a line;
    # a final CR without replacement text does not erase the last visible text.
    return "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.replace("\r\n", "\n").split("\n"))


def _fence(text: str, info: str = "") -> str:
    """Wrap text in a backtick fence longer than any backtick run inside it."""
    runs = re.findall(r"`+", text)
    ticks = "`" * max(3, max((len(r) for r in runs), default=0) + 1)
    return f"{ticks}{info}\n{text}\n{ticks}"


def _load(src: Path) -> tuple[list[dict], str]:
    try:
        nb = json.loads(read_text(src))
        cells = nb["cells"] if "cells" in nb else [c for ws in nb["worksheets"] for c in ws["cells"]]  # v3
    except (ValueError, KeyError, TypeError) as exc:
        raise ConversionError(f"Not a Jupyter notebook: {exc}") from None
    lang = (nb.get("metadata", {}).get("kernelspec", {}).get("language")
            or nb.get("metadata", {}).get("language_info", {}).get("name") or "python")
    return cells, lang


# nbformat 3 keeps an output's forms on the output itself, under short names (nbformat 4: "data", by MIME type)
_V3_FORMS = {"text": "text/plain", "html": "text/html", "png": "image/png", "jpeg": "image/jpeg",
             "svg": "image/svg+xml", "markdown": "text/markdown"}
_V3_KINDS = {"pyout": "execute_result", "pyerr": "error"}


def _heading(cell: dict, source: str) -> str:
    """An nbformat 3 heading cell as a Markdown heading: its level as # marks, on one line."""
    level = cell.get("level")
    level = min(max(level, 1), 6) if isinstance(level, int) and not isinstance(level, bool) else 1
    title = " ".join(source.split())
    return f"{'#' * level} {title}" if title else ""


def _outputs(cell: dict, as_html: bool) -> list[str]:
    """Each saved output as a Markdown (or HTML) snippet, richest form first."""
    parts = []
    for out in cell.get("outputs", []):
        kind = _V3_KINDS.get(out.get("output_type"), out.get("output_type"))
        data = out.get("data")
        if not isinstance(data, dict):
            data = {} if kind == "stream" else {mime: out[name] for name, mime in _V3_FORMS.items() if name in out}
        if kind == "stream":
            text = _stream_text(out.get("text"))
        elif kind == "error":
            text = f"{out.get('ename', 'Error')}: {out.get('evalue', '')}"
        else:
            text = None
        if text is not None:
            parts.append(f"<pre>{html.escape(text)}</pre>" if as_html else _fence(text.rstrip()))
            continue
        image = next((m for m in ("image/png", "image/jpeg", "image/gif") if m in data), None)
        if image:
            b64 = _text(data[image]).replace("\n", "")
            uri = f"data:{image};base64,{b64}"
            parts.append(f'<img src="{uri}" alt="output">' if as_html else f"![output]({uri})")
        elif "image/svg+xml" in data:
            svg = _text(data["image/svg+xml"])
            uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()
            parts.append(f'<img src="{uri}" alt="output">' if as_html else f"![output]({uri})")
        elif as_html and "text/html" in data:
            parts.append(_text(data["text/html"]))  # pandas tables and the like
        elif "text/markdown" in data:
            md_text = _text(data["text/markdown"])
            if as_html:
                from bookport.fmt import gfm
                parts.append(gfm.to_html(md_text, tagfilter=False))
            else:
                parts.append(md_text)
        elif "text/plain" in data:
            text = _text(data["text/plain"])
            parts.append(f"<pre>{html.escape(text)}</pre>" if as_html else _fence(text.rstrip()))
        elif "application/json" in data:
            text = json.dumps(data["application/json"], ensure_ascii=False, indent=2)
            parts.append(f"<pre>{html.escape(text)}</pre>" if as_html else _fence(text))
    return parts


def _with_attachments(cell: dict, source: str) -> str:
    """Turn a Markdown cell's attachment: references into the pictures' data URIs."""
    uris: dict[str, str] = {}
    for name, data in (cell.get("attachments") or {}).items():
        image = next((m for m in ("image/png", "image/jpeg", "image/gif", "image/svg+xml") if m in data), None)
        if image is None:
            continue
        raw = _text(data[image])
        if image == "image/svg+xml":
            uri = "data:image/svg+xml;base64," + base64.b64encode(raw.encode()).decode()
        else:
            uri = f"data:{image};base64,{raw.replace(chr(10), '')}"
        uris[name] = uri
    if not uris:
        return source

    def _replace(match: re.Match[str]) -> str:
        if match.group("quoted") is not None:
            ref = match.group("quoted")
            uri = uris.get(ref) or uris.get(unquote(ref))
            return f'{match.group("attr")}{match.group("q")}{uri}{match.group("q")}' if uri else match.group(0)
        ref = match.group("bare")
        return uris.get(ref) or uris.get(unquote(ref)) or match.group(0)

    return re.sub(
        r'(?P<attr>(?i:\bsrc\s*=\s*))(?P<q>["\'])attachment:(?P<quoted>[^"\']+)\2|attachment:(?P<bare>[^\s)"\'>]+)',
        _replace,
        source,
    )


def notebook_markdown(src: Path) -> str:
    cells, lang = _load(src)
    blocks = []
    for cell in cells:
        source = _text(cell.get("source", cell.get("input", ""))).rstrip()
        kind = cell.get("cell_type")
        if kind == "markdown":
            blocks.append(_with_attachments(cell, source))
        elif kind == "heading":  # nbformat 3
            blocks.append(_heading(cell, source))
        elif kind == "code":
            if source:
                blocks.append(_fence(source, lang))
            blocks += _outputs(cell, as_html=False)
        elif source:  # raw cells
            blocks.append(source)
    return "\n\n".join(b for b in blocks if b) + "\n"


@converter(inputs={"ipynb"}, outputs={"md"})
def ipynb_to_md(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    dst.write_text(notebook_markdown(src), encoding="utf-8")


@converter(inputs={"ipynb"}, outputs={"html"})
def ipynb_to_html(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    from bookport.fmt import gfm  # Jupyter's Markdown is GitHub's
    cells, lang = _load(src)
    body = []
    for cell in cells:
        source = _text(cell.get("source", cell.get("input", ""))).rstrip()
        kind = cell.get("cell_type")
        if kind == "markdown":
            # GFM's filter is off: the cleaner below takes <script>, <iframe>... out whole, not as text
            body.append(gfm.to_html(_with_attachments(cell, source), tagfilter=False))
        elif kind == "heading":  # nbformat 3
            body.append(gfm.to_html(_heading(cell, source), tagfilter=False))
        elif kind == "code":
            if source:
                body.append(f'<pre><code class="language-{lang}">{html.escape(source)}</code></pre>')
            body += _outputs(cell, as_html=True)
        elif source:
            body.append(f"<pre>{html.escape(source)}</pre>")
    # a notebook can come from anyone: the HTML its outputs and Markdown cells carry may not run or reach out
    # when the page is opened (scripts, handlers, frames, pictures from the web; email.clean_fragment). Each
    # piece is cleaned on its own: a cleaned piece is whole, so pieces can't join into a tag
    from .email import clean_fragment
    dst.write_text(page(src.stem, "\n".join(clean_fragment(b) for b in body)), encoding="utf-8")
