"""A page (htmltree) as GitHub-flavoured Markdown: ATX headings, "-" bullets, numbered lists, tables, fenced code,
links, pictures, emphasis, equations (MathML) as $TeX$. Spans and unknown tags are read through; what Markdown has no place for (colors, fonts,
scripts) is left out. Text is escaped so what was a word stays a word when the Markdown is read again."""

import itertools
import re

from .htmltree import Element

BLOCKS = frozenset({
    "p", "div", "section", "article", "header", "footer", "main", "nav", "aside", "address", "figure", "figcaption",
    "details", "summary", "form", "fieldset", "legend", "center", "body", "html", "hgroup", "search", "menu",
    "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "dl", "dt", "dd", "blockquote", "pre", "hr", "table"})
_BLOCKISH = BLOCKS | {"caption"}
SKIPPED = frozenset({"script", "style", "head", "template"})
_DEEP = 120  # nesting deeper than this is read as plain text (no markup), so a hostile page can't exhaust the stack
_BREAK = "\ue000"  # a <br> while a paragraph is being put together
_NL = re.compile(r"[ \t\r\n\f]*[\r\n][ \t\r\n\f]*")
_SPACE = re.compile(r"[ \t\f]+")
_BACKSLASH = re.compile(r"\\(?=[!-/:-@\[-`{-~]|\n|$)")
_UNDERSCORE = re.compile(r"(?<![0-9A-Za-z])_|_(?![0-9A-Za-z])")
_ENTITY = re.compile(r"&(?=#?\w+;)")
_TAGSTART = re.compile(r"<(?=[A-Za-z/!?])")
_LINE_START = re.compile(r"^( {0,3})(?:(#{1,6}(?:[ \t]|$))|(>)|([-+*](?:[ \t]|$))|(\d{1,9})([.)](?:[ \t]|$))|([-=_*]{3,}[ \t]*$)"
                         r"|(`{3,}|~{3,}))", re.MULTILINE)
_SCRIPTED = re.compile(r"^(?:javascript|vbscript|livescript|mocha|jscript):", re.IGNORECASE)


def _escape(text: str) -> str:
    text = _NL.sub("\n", text.replace(_BREAK, ""))
    text = _SPACE.sub(" ", text)
    text = _BACKSLASH.sub(r"\\\\", text)
    text = text.replace("*", "\\*").replace("`", "\\`").replace("~~", "\\~\\~").replace("](", "\\](")
    text = _UNDERSCORE.sub(r"\\_", text)
    text = _ENTITY.sub(r"\\&", text)
    return _TAGSTART.sub(r"\\<", text)


def _line_start(text: str) -> str:
    """What would start a heading, quote, list or rule at the start of a line is escaped."""
    def esc(m):
        head = m.group(1)
        if m.group(2):
            return head + "\\" + m.group(2)
        if m.group(3):
            return head + "\\>"
        if m.group(4):
            return head + "\\" + m.group(4)
        if m.group(5):
            return head + m.group(5) + "\\" + m.group(6)
        if m.group(7):
            return head + "\\" + m.group(7)
        return head + "\\" + m.group(8)
    return _LINE_START.sub(esc, text)


def _tidy(text: str) -> str:
    """One paragraph: no space around lines, hard breaks as two spaces and a newline, line starts escaped."""
    text = re.sub(rf"[ \t]*{_BREAK}[ \t\n]*", _BREAK, text)
    text = text.strip(f" \n{_BREAK}")
    text = "\n".join(line.strip(" \t") for line in text.split("\n"))
    return _line_start(text).replace(_BREAK, "  \n")


def _plain(el: Element) -> str:
    """The text under an element, iteratively, with <br> as a newline."""
    out: list[str] = []
    stack = [iter(el.children)]
    while stack:
        for child in stack[-1]:
            if isinstance(child, Element):
                if child.name == "br":
                    out.append("\n")
                elif child.name not in SKIPPED:
                    stack.append(iter(child.children))
                    break
            elif type(child) is str:
                out.append(child)
        else:
            stack.pop()
    return "".join(out)


def _squeeze(text: str) -> str:
    """Runs of spaces inside a line (left where blocks were read through) as one space."""
    return re.sub(r"(?<=\S) {2,}(?=\S)", " ", text)


def _wrap(marker: str, inner: str) -> str:
    """inner between markers, its leading and trailing space left outside them (Markdown wants it so)."""
    core = inner.strip(" \n")
    if not core:
        return " " if inner else ""
    return (" " if inner[0] in " \n" else "") + marker + core + marker + (" " if inner[-1] in " \n" else "")


def _code(text: str) -> str:
    text = _NL.sub(" ", text.replace(_BREAK, ""))
    if not text.strip():
        return ""
    ticks = "`" * (max((len(r) for r in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _address(url: str) -> str:
    return f"<{url}>" if re.search(r"[\s<>]|^$", url) or url.count("(") != url.count(")") else url


def _title(title: str) -> str:
    return ' "' + title.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"' if title.strip() else ""


def _tex(el: Element) -> str:
    """An equation as TeX on one line; its words when it can't be read."""
    from xml.etree import ElementTree as ET

    from bookport import mathml

    def copy(node: Element, depth: int = 0):
        out = ET.Element(node.name, dict(node.attrs))
        for kid in node.children:
            if isinstance(kid, Element):
                if depth < _DEEP:
                    out.append(copy(kid, depth + 1))
            elif type(kid) is str:
                if len(out):
                    out[-1].tail = (out[-1].tail or "") + kid
                else:
                    out.text = (out.text or "") + kid
        return out
    tex = re.sub(r"(?<!\\)%[^\n]*", "", mathml.to_tex(copy(el)))
    # a bare | would end a table's cell, and \| is both a cell's bar and a norm
    return " ".join(re.sub(r"\\\\|\\\||\|", lambda m: {"|": r"\vert ", r"\|": r"\Vert "}.get(m.group(), m.group()), tex).split())


class _Writer:
    def __init__(self, maths: bool = False):
        self.maths = maths  # the page has equations: a dollar sign that is money says so

    def inline(self, nodes, depth: int, flat: bool = False) -> str:
        """Markdown for a run of inline content; blocks met inside it are read through as text with a space
        around them. flat: a <br> is a space (headings and table cells have no room for a line break)."""
        out: list[str] = []
        for node in nodes:
            if isinstance(node, Element):
                out.append(self.element(node, depth, flat))
            elif type(node) is str:
                out.append(_escape(node).replace("$", "\\$") if self.maths else _escape(node))
        return "".join(out)

    def element(self, el: Element, depth: int, flat: bool) -> str:
        name = el.name
        if name in SKIPPED:
            return ""
        if depth > _DEEP:
            return _escape(_plain(el))
        kids = el.children
        if name == "br":
            return " " if flat else _BREAK
        if name == "math":
            tex = _tex(el)
            mark = "$$" if el.get("display") == "block" and not flat else "$"
            return mark + tex + mark if tex else ""
        if name == "img":
            alt = re.sub(r"[\[\]]", lambda m: "\\" + m.group(0), _NL.sub(" ", el.get("alt")))
            src = el.get("src")
            return f"![{alt}]({_address(src)}{_title(el.get('title'))})" if src else alt
        if name in ("b", "strong"):
            return _wrap("**", self.inline(kids, depth + 1, flat))
        if name in ("i", "em"):
            return _wrap("*", self.inline(kids, depth + 1, flat))
        if name in ("s", "del", "strike"):
            return _wrap("~~", self.inline(kids, depth + 1, flat))
        if name in ("code", "kbd", "samp"):
            return _code(_plain(el))
        if name == "q":
            return '"' + self.inline(kids, depth + 1, flat) + '"'
        if name == "a":
            href = el.get("href").strip()
            text = _squeeze(self.inline(kids, depth + 1, True))
            if not href or _SCRIPTED.match(re.sub(r"[\x00-\x20]", "", href)):
                return text
            core = text.strip(" \n")
            if not core:
                return ""
            if core == _escape(href) and re.match(r"[A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*$", href):
                return f"<{href}>"
            return (" " if text[0] in " \n" else "") + f"[{core}]({_address(href)}{_title(el.get('title'))})" + \
                (" " if text[-1] in " \n" else "")
        if name in _BLOCKISH:
            return " " + self.inline(kids, depth + 1, True) + " "
        return self.inline(kids, depth + 1, flat)

    # ---- blocks

    def blocks(self, nodes, depth: int) -> list[tuple[str, str]]:
        """(kind, markdown) pieces, kind "list" for a list, else "text"."""
        out: list[tuple[str, str]] = []
        run: list = []

        def flush():
            if run:
                text = _tidy(self.inline(run, depth + 1))
                if text:
                    out.append(("text", text))
                run.clear()

        for node in nodes:
            if isinstance(node, Element) and node.name in _BLOCKISH:
                flush()
                out.extend(self.block(node, depth + 1))
            elif isinstance(node, Element) and node.name in SKIPPED:
                continue
            else:
                run.append(node)
        flush()
        return out

    def block(self, el: Element, depth: int) -> list[tuple[str, str]]:
        name = el.name
        if depth > _DEEP:
            text = _tidy(_escape(_plain(el)))
            return [("text", text)] if text else []
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = _tidy(self.inline(el.children, depth + 1, True))
            text = _squeeze(re.sub(r"\n+", " ", text))
            if not text:
                return []
            text = re.sub(r"(?<=[ ])(#+)$", r"\\\1", text)
            return [("text", "#" * int(name[1]) + " " + text)]
        if name == "hr":
            return [("text", "---")]
        if name == "pre":
            return self.pre(el)
        if name in ("ul", "ol"):
            return self.listing(el, depth)
        if name == "li":
            return self.listing(_holder("ul", [el]), depth)
        if name == "blockquote":
            inner = self.join(self.blocks(el.children, depth + 1))
            if not inner:
                return []
            return [("text", "\n".join("> " + line if line else ">" for line in inner.split("\n")))]
        if name == "table":
            return self.table(el, depth)
        if name == "dl":
            return self.definitions(el, depth)
        if name == "caption":
            text = _tidy(self.inline(el.children, depth + 1, True))
            return [("text", text)] if text else []
        return self.blocks(el.children, depth + 1)  # p, div, section, ...

    @staticmethod
    def join(parts: list[tuple[str, str]]) -> str:
        return "\n\n".join(text for _, text in parts)

    def pre(self, el: Element) -> list[tuple[str, str]]:
        code = el.find("code")
        text = _plain(el).replace(_BREAK, "")
        text = re.sub(r"^\r?\n", "", text).rstrip("\n")
        if not text.strip():
            return []
        lang = ""
        found = re.search(r"(?:^|\s)(?:language|lang)-([\w+#.-]+)", (code or el).get("class"))
        if found:
            lang = found.group(1)
        fence = "`" * max(3, max((len(r) for r in re.findall(r"`+", text)), default=0) + 1)
        return [("text", f"{fence}{lang}\n{text}\n{fence}")]

    def listing(self, el: Element, depth: int) -> list[tuple[str, str]]:
        if depth > _DEEP:
            text = _tidy(_escape(_plain(el)))
            return [("text", text)] if text else []
        ordered = el.name == "ol"
        try:
            number = int(el.get("start", "1"))
        except ValueError:
            number = 1
        items: list[str] = []
        for child in el.children:
            if isinstance(child, Element) and child.name in ("ul", "ol"):
                nested = self.listing(child, depth + 1)
                if items and nested:
                    last = items[-1]
                    width = len(last.split(" ", 1)[0]) + 1
                    items[-1] = last + "\n" + _indent(self.join(nested), width)
                else:
                    items.extend(text for _, text in nested)
                continue
            if isinstance(child, Element) and child.name == "li":
                parts = self.blocks(child.children, depth + 1)
            elif isinstance(child, Element) and child.name in SKIPPED or type(child) is str and not child.strip():
                continue
            else:
                parts = self.blocks([child], depth + 1)
            if not parts:
                continue
            marker = f"{number}. " if ordered else "- "
            number += 1
            body = parts[0][1]
            for (prev, _), (kind, text) in itertools.pairwise(parts):
                body += ("\n" if kind == "list" or prev == "list" else "\n\n") + text
            items.append(marker + _indent(body, len(marker)).lstrip(" "))
        return [("list", "\n".join(items))] if items else []

    def table(self, el: Element, depth: int) -> list[tuple[str, str]]:
        rows: list[list[tuple[str, bool]]] = []  # (cell text, is a header cell)
        caption = []
        stack = [iter(el.children)]
        while stack:
            for child in stack[-1]:
                if not isinstance(child, Element):
                    continue
                if child.name in ("thead", "tbody", "tfoot"):
                    stack.append(iter(child.children))
                    break
                if child.name == "caption":
                    caption += self.block(child, depth + 1)
                elif child.name == "tr":
                    row = []
                    for cell in child.children:
                        if isinstance(cell, Element) and cell.name in ("td", "th"):
                            text = _tidy(self.inline(cell.children, depth + 1, True))
                            text = _squeeze(re.sub(r"\n+", " ", text)).replace("|", "\\|")
                            row.append((text, cell.name == "th"))
                            try:
                                span = min(int(cell.get("colspan", "1")), 100)
                            except ValueError:
                                span = 1
                            row.extend(("", cell.name == "th") for _ in range(span - 1))
                    if row:
                        rows.append(row)
            else:
                stack.pop()
        if not rows:
            return caption
        width = max(len(r) for r in rows)
        header = rows[0] if all(h for _, h in rows[0]) else None
        body = rows[1:] if header else rows
        head = header or [("", False)] * width
        lines = ["| " + " | ".join(t for t, _ in _pad(head, width)) + " |", "| " + " | ".join(["---"] * width) + " |"]
        lines += ["| " + " | ".join(t for t, _ in _pad(r, width)) + " |" for r in body]
        return caption + [("text", "\n".join(lines))]

    def definitions(self, el: Element, depth: int) -> list[tuple[str, str]]:
        chunks: list[str] = []
        for child in el.children:
            if not isinstance(child, Element) or child.name not in ("dt", "dd"):
                continue
            text = self.join(self.blocks(child.children, depth + 1))
            if not text:
                continue
            if child.name == "dt" or not chunks:
                chunks.append(text if child.name == "dt" else ":   " + _indent(text, 4).lstrip(" "))
            else:
                chunks[-1] += "\n:   " + _indent(text, 4).lstrip(" ")
        return [("text", c) for c in chunks]


def _holder(name: str, children: list) -> Element:
    el = Element(name)
    el.children = children
    return el


def _pad(row: list, width: int) -> list:
    return row + [("", False)] * (width - len(row))


def _indent(text: str, width: int) -> str:
    pad = " " * width
    return "\n".join(pad + line if line else line for line in text.split("\n"))


def to_markdown(root: Element) -> str:
    """The page, or the element, as Markdown ending in one newline."""
    writer = _Writer(root.name == "math" or root.find("math") is not None)
    if root.name in BLOCKS or root.name == "[document]":
        parts = writer.blocks(root.children, 0)
    else:
        parts = writer.blocks([root], 0)
    return _Writer.join(parts).strip("\n") + "\n"
