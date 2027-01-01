"""A small page tree on the standard library's tokeniser (html.parser): parse a page, walk it, write it back out.

Text is a plain str, a comment is a Comment, a <!DOCTYPE ...> is a Doctype. A new table cell, row or section can end
the preceding one. Otherwise an end tag closes everything open inside the tag it names, and a tag left open
holds the rest of the page (except for void tags like <br>). Writing out is safe by construction: text and
attribute values are escaped, tag and attribute names that couldn't be written as one name are left out, a
comment can't end early or hold markup, and the text of <style> and <script> can't close its own tag or hold
a tag a browser might read in SVG (where <style> is not raw text)."""

import html
import re
from html.parser import HTMLParser

VOID = frozenset({"area", "base", "basefont", "bgsound", "br", "col", "command", "embed", "frame", "hr", "image", "img",
                  "input", "isindex", "keygen", "link", "menuitem", "meta", "nextid", "param", "source", "spacer",
                  "track", "wbr"})
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9:_.-]*\Z")
_ATTR_NAME = re.compile(r"[^\s\"'<>/=`\x00-\x1f\x7f]+\Z")


class Comment(str):
    pass


class Doctype(str):
    pass


class Element:
    __slots__ = ("attrs", "children", "name")

    def __init__(self, name: str, attrs: dict[str, str] | None = None):
        self.name = name
        self.attrs = {} if attrs is None else attrs
        self.children: list = []

    def get(self, name: str, default: str = "") -> str:
        return self.attrs.get(name, default)

    def find_all(self, *names: str):
        """Every element below this one (in page order) named one of names, or any element if none are given."""
        wanted = set(names)
        stack = [iter(self.children)]
        while stack:
            for child in stack[-1]:
                if isinstance(child, Element):
                    if not wanted or child.name in wanted:
                        yield child
                    stack.append(iter(child.children))
                    break
            else:
                stack.pop()

    def find(self, name: str):
        return next(self.find_all(name), None)

    def text(self, sep: str = "") -> str:
        return sep.join(_strings(self))

    def __str__(self) -> str:
        return write(self)


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Element("[document]")
        self.open = [self.root]

    def _add(self, node) -> None:
        self.open[-1].children.append(node)

    def _close_table_tags(self, tag: str) -> None:
        # Only unwind the trailing table elements. A nested table starts its own rows and cells.
        if tag not in ("td", "th", "tr", "thead", "tbody", "tfoot"):
            return
        # A final paragraph can omit its end tag at the end of a cell too.
        if self.open[-1].name == "p" and self.open[-2].name in ("td", "th"):
            self.open.pop()
        if self.open[-1].name in ("td", "th"):
            self.open.pop()
        if tag in ("td", "th"):
            return
        if self.open[-1].name == "tr":
            self.open.pop()
        if tag != "tr" and self.open[-1].name in ("thead", "tbody", "tfoot"):
            self.open.pop()

    def handle_starttag(self, tag, attrs):
        self._close_table_tags(tag)
        el = Element(tag, {k: "" if v is None else v.replace("\x00", "") for k, v in attrs})
        self._add(el)
        if tag not in VOID:
            self.open.append(el)

    def handle_startendtag(self, tag, attrs):
        self._close_table_tags(tag)
        el = Element(tag, {k: "" if v is None else v.replace("\x00", "") for k, v in attrs})
        self._add(el)

    def handle_endtag(self, tag):
        for i in range(len(self.open) - 1, 0, -1):
            if self.open[i].name == tag:
                del self.open[i:]
                return

    def handle_data(self, data):
        data = data.replace("\x00", "")
        kids = self.open[-1].children
        if kids and type(kids[-1]) is str:
            kids[-1] += data
        else:
            kids.append(data)

    def handle_comment(self, data):
        self._add(Comment(data))

    def handle_decl(self, decl):
        if decl[:7].upper() == "DOCTYPE":
            self._add(Doctype(decl[7:]))

    def unknown_decl(self, data):
        if data[:6] == "CDATA[":  # a browser reads this as a comment: kept as text, never as markup
            self.handle_data(data[6:])

    # processing instructions (<?...>) are dropped: nothing in a page needs them


def parse(page: str) -> Element:
    """The page as a tree: an Element named "[document]" holding it. Never raises for any text."""
    builder = _Builder()
    builder.feed(page)
    builder.close()
    return builder.root


def _strings(root: Element):
    """The text of the page in order, without <script> and <style> (and comments, which are not text)."""
    stack = [iter(root.children)]
    while stack:
        for child in stack[-1]:
            if isinstance(child, Element):
                if child.name not in ("script", "style"):
                    stack.append(iter(child.children))
                    break
            elif type(child) is str:
                yield child
        else:
            stack.pop()


def _attr(value: str) -> str:
    value = html.escape(value, quote=False)
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"
    return '"' + value.replace('"', "&quot;") + '"'


def _comment(text: str) -> str:
    """Comment text that no browser ends early (--!>, -->, <!-->) or reads markup in."""
    text = text.replace("<", " ").replace(">", " ")
    while "--" in text:
        text = text.replace("--", "- -")
    return text + " " if text.endswith("-") else text


def _raw(name: str, text: str) -> str:
    if name == "style":
        return text.replace("<!--", " ").replace("<", "\\3c ")
    return text.replace("</", "<\\/").replace("<!--", "<\\!--")


def inner(el: Element) -> str:
    """What is inside the element, as HTML text."""
    holder = Element("[document]")
    holder.children = el.children
    return write(holder)


def write(root: Element) -> str:
    """The page (or one element) as HTML text."""
    out: list[str] = []
    top = [root] if root.name != "[document]" else root.children
    stack = [(iter(top), "")]
    while stack:
        it, closer = stack[-1]
        for node in it:
            if isinstance(node, Element):
                name = node.name
                valid = _NAME.match(name) is not None
                if valid:
                    out.append("<" + name)
                    for key, value in node.attrs.items():
                        if _ATTR_NAME.match(key):
                            out.append(f" {key}={_attr(value)}")
                    if name in VOID:
                        out.append("/>")
                        continue
                    out.append(">")
                if node.children:
                    stack.append((iter(node.children), f"</{name}>" if valid else ""))
                    break
                if valid:
                    out.append(f"</{name}>")
            elif isinstance(node, Comment):
                out.append(f"<!--{_comment(node)}-->")
            elif isinstance(node, Doctype):
                out.append(f"<!DOCTYPE{node.replace('<', ' ')}>")
            else:
                parent = stack[-1][1]
                out.append(_raw(parent[2:-1], node) if parent in ("</style>", "</script>")
                           else html.escape(node, quote=False))
        else:
            out.append(closer)
            stack.pop()
    return "".join(out)
