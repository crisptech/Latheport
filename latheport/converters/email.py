"""Email and saved web pages, with the standard library's MIME parser: .eml and Outlook .msg (read
with packport) become a readable HTML page or plain text, and .mht web archives one self-contained
HTML file (pictures inlined). PDF comes from the HTML (pdf.py)."""

import base64
import codecs
import datetime as dt
import email
import email.utils
import html
import re
import struct
import zlib
from dataclasses import dataclass, field
from email import policy
from pathlib import Path

from .. import htmltree
from ..errors import ConversionError
from ..registry import converter
from ..safety import INNER_LIMIT
from ..textfile import _utf16_without_bom, decode
from .markup import page


@dataclass
class Attachment:
    name: str
    data: bytes
    mime: str = "application/octet-stream"
    cid: str = ""


@dataclass
class Mail:
    headers: dict[str, str] = field(default_factory=dict)  # From, To, Cc, Date, Subject
    html: str = ""
    text: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    forwarded: list[str] = field(default_factory=list)


# ---- reading

def _part_text(part, default: str = "ascii") -> str:
    data = part.get_payload(decode=True) or b""
    try:
        charset = part.get_content_charset() or default
        return data.decode("iso-8859-8" if charset == "iso-8859-8-i" else charset, "replace")
    except (LookupError, UnicodeError):
        return decode(data)


def _read_eml(src: Path) -> Mail:
    with src.open("rb") as f:
        msg = email.message_from_binary_file(f, policy=policy.default)
    if not msg.keys():
        raise ConversionError("No email headers found in this file")
    mail = Mail({k: str(msg[k]) for k in ("From", "To", "Cc", "Date", "Subject") if msg[k]})
    for kind in ("html", "plain"):
        body = msg.get_body(preferencelist=(kind,))
        if body is not None:
            setattr(mail, "html" if kind == "html" else "text", _part_text(body))
    for part in msg.walk():
        # An attached email is multipart too. walk() will visit its own attachments.
        if part.get_content_type() == "message/rfc822" and part.is_multipart():
            for inner in part.iter_parts():
                if part.get("Content-Transfer-Encoding", "").lower() == "base64":
                    try:
                        raw = base64.b64decode(inner.get_payload(decode=True) or b"")
                    except ValueError:
                        pass
                    else:
                        decoded = email.message_from_bytes(raw, policy=policy.default)
                        if decoded.keys():
                            inner = decoded
                subject = str(inner.get("Subject") or part.get_filename() or "(no subject)")
                body = inner.get_body(preferencelist=("plain", "html"))
                text = ""
                if body is not None:
                    try:
                        text = body.get_content()
                    except (LookupError, UnicodeError):
                        text = decode(body.get_payload(decode=True) or b"")
                    if body.get_content_type() == "text/html":
                        text = htmltree.parse(text).text("\n")
                mail.forwarded.append(f"{subject}\n{text.strip()}")
            continue
        if part.is_multipart() or part.get_content_maintype() == "text" and not part.get_filename():
            continue
        data = part.get_payload(decode=True) or b""
        mail.attachments.append(Attachment(part.get_filename() or "", data, part.get_content_type(),
                                           (part["Content-ID"] or "").strip("<> ")))
    return mail


# Outlook .msg: an OLE compound file with one stream per MAPI property
_MSG_PROPS = {"Subject": "0037", "From": "0C1A", "To": "0E04", "Cc": "0E03"}


def _html_text(data: bytes, page: int | None) -> str:
    """Prefer Unicode signatures over the message’s often generic Windows code page."""
    if not page or data.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE,
                                    codecs.BOM_UTF32_BE)) or _utf16_without_bom(data):
        return decode(data)
    if page in (50225, 52936) or 50220 <= page <= 50222:
        return data.decode(_code_page(page), "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        encoding = "cp1252" if page in (28591, 20127) else _code_page(page)
        return data.decode(encoding, "replace")


def _code_page(number: int) -> str:
    names = {65001: "utf-8", 20127: "ascii", 51932: "euc_jp", 936: "gbk", 54936: "gb18030"}
    # Unicode streams are detected separately from the 8-bit code page.
    names.update({1200: "cp1252", 1201: "cp1252", 20866: "koi8_r", 21866: "koi8_u",
                  10000: "mac_roman", 51949: "euc_kr", 50225: "iso2022_kr", 52936: "hz"})
    if 28591 <= number <= 28605:
        name = f"iso8859-{number - 28590}"
    elif 50220 <= number <= 50222:
        name = "iso2022_jp"
    else:
        name = names.get(number, f"cp{number}")
    try:
        return codecs.lookup(name).name
    except LookupError:
        return "cp1252"


def _msg_prop(ole, pid: str, prefix: str = "", *, encoding: str = "cp1252"):
    for typ in ("001F", "001E", "0102"):
        name = f"{prefix}__substg1.0_{pid}{typ}"
        if ole.is_stream(name):
            data = ole.read(name)
            if typ == "001F":
                return data.decode("utf-16-le", "replace").rstrip("\x00")
            if typ == "001E":
                return data.decode(encoding, "replace").rstrip("\x00")
            return data
    return None


def _fixed_properties(ole) -> dict[int, int]:
    """The message's fixed-size properties (its times and code pages), by property number."""
    found = {}
    if not ole.is_stream("__properties_version1.0"):
        return found
    data = ole.read("__properties_version1.0")
    for off in range(32, len(data) - 15, 16):
        tag, = struct.unpack_from("<I", data, off)
        if tag & 0xFFFF == 0x0040:  # PT_SYSTIME
            found[tag >> 16] = struct.unpack_from("<Q", data, off + 8)[0]
        elif tag in (0x3FFD0003, 0x3FDE0003):  # Message and Internet code pages (PT_LONG)
            found[tag >> 16] = struct.unpack_from("<I", data, off + 8)[0]
    return found


def _msg_date(found: dict[int, int]) -> str:
    ticks = found.get(0x0039) or found.get(0x0E06)
    if not ticks:
        return ""
    when = dt.datetime(1601, 1, 1, tzinfo=dt.UTC) + dt.timedelta(microseconds=ticks // 10)
    return email.utils.format_datetime(when.astimezone())


# ---- PR_RTF_COMPRESSED: the formatted body of an Outlook message, compressed (MS-OXRTFCP) ----

# The 207 bytes the algorithm's dictionary starts with (MS-OXRTFCP 2.1.2.1); <CR><LF> sit in it as written.
RTF_DICTIONARY = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss "
                  b"\\fmodern \\fscript \\fdecor MS Sans SerifSymbolArialTimes New RomanCourier"
                  b"{\\colortbl\\red0\\green0\\blue0\r\n\\par \\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")


def _rtf_crc(data: bytes) -> int:
    """The CRC field's value (MS-OXRTFCP 2.1.3.2): the usual CRC-32, but started at zero and not inverted."""
    return zlib.crc32(data, 0xFFFFFFFF) ^ 0xFFFFFFFF


def _unpack_rtf(blob: bytes, limit: int = INNER_LIMIT) -> bytes | None:
    """The RTF in a PR_RTF_COMPRESSED stream, or None when the stream is damaged or too big to build.

    MS-OXRTFCP 2.2: a 16-byte header (compressed size, raw size, "LZFu" or "MELA", CRC), then runs of a
    control byte and up to eight tokens, each a literal byte or a reference into a 4096-byte dictionary.
    The caller falls back to the plain-text body when this gives None.
    """
    if len(blob) < 16:
        return None
    compsize, rawsize = struct.unpack_from("<II", blob)
    kind, crc = blob[8:12], struct.unpack_from("<I", blob, 12)[0]
    end = compsize + 4  # COMPTYPE counts the contents plus the 12 header bytes that follow it
    if end > len(blob) or rawsize > limit:
        return None
    contents = blob[16:end]
    if kind == b"MELA":  # stored, not compressed: 2.2.3.1 says the CRC field isn't checked
        return contents
    if kind != b"LZFu" or _rtf_crc(contents) != crc:
        return None
    dictionary = bytearray(4096)
    dictionary[:len(RTF_DICTIONARY)] = RTF_DICTIONARY
    written = len(RTF_DICTIONARY)
    out = bytearray()
    i = 0
    while i < len(contents):
        if len(out) >= rawsize:
            return bytes(out)  # everything RAWSIZE promised has been built
        control = contents[i]
        i += 1
        for bit in range(8):
            if i >= len(contents) or len(out) >= rawsize:
                break
            if not (control >> bit) & 1:
                out.append(contents[i])
                dictionary[written % 4096] = contents[i]
                written += 1
                i += 1
                continue
            if i + 1 >= len(contents):
                return None
            reference = (contents[i] << 8) | contents[i + 1]
            i += 2
            start = reference >> 4
            if start == written % 4096:  # the writer's "that is all" reference
                return bytes(out)
            read = start
            for _ in range((reference & 0x0F) + 2):
                byte = dictionary[read % 4096]
                out.append(byte)
                dictionary[written % 4096] = byte
                written += 1
                read += 1
    return None  # the input ran out before the output was complete


# ---- the HTML an RTF body can wrap (MS-OXRTFEX) ----

# Groups that hold something other than the message's own text. Not \\field: a link's words are in its \\fldrslt.
_RTF_SILENT = frozenset({
    "colortbl", "stylesheet", "info", "pict", "object", "header", "footer", "headerl", "headerr", "headerf",
    "footerl", "footerr", "footerf", "fldinst", "listtable", "listoverridetable", "revtbl", "rsidtbl", "generator",
    "themedata", "colorschememapping", "datastore", "latentstyles", "xmlnstbl", "filetbl", "listtext", "pntext",
    "pntxta", "pntxtb", "bkmkstart", "bkmkend", "shppict", "nonshppict", "footnote", "annotation", "atnid",
    "atnauthor", "template", "docvar", "userprops", "xe", "tc",
})
_RTF_CHARACTERS = {"par": "\r\n", "line": "\r\n", "tab": "\t", "lquote": "\u2018", "rquote": "\u2019",
                   "ldblquote": "\u201c", "rdblquote": "\u201d", "bullet": "\u2022", "endash": "\u2013",
                   "emdash": "\u2014", "emspace": "\u2003", "enspace": "\u2002", "qmspace": "\u2005"}
_RTF_SYMBOLS = {"~": "\xa0", "_": "\xad", "\r": "\r\n", "\n": "\r\n"}
# a font's \\fcharset -> the code page its bytes are in; 1 is "the document's own"
_RTF_CHARSETS = {0: 1252, 2: 1252, 77: 10000, 128: 932, 129: 949, 130: 1361, 134: 936, 136: 950, 161: 1253, 162: 1254,
                 163: 1258, 177: 1255, 178: 1256, 186: 1257, 204: 1251, 222: 874, 238: 1250, 254: 437, 255: 850}
_RTF_TOKEN = re.compile(r"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|[\r\n]+|([^\\{}\r\n]+)",
                        re.DOTALL)


def _html_in_rtf(rtf: bytes) -> str | None:
    """The HTML an RTF body wraps, or None when it wraps none (MS-OXRTFEX 2.2.3).

    Outlook writes an HTML message as RTF: the original markup sits in {\\*\\htmltag ...} groups with the text in
    between, and what is there only for RTF readers sits between \\htmlrtf and \\htmlrtf0. A body made from plain
    text (\\fromtext) or written as RTF wraps no HTML: the caller keeps the plain text it has.
    """
    text = rtf.decode("latin-1")  # one byte, one character, until a code page says what the bytes mean
    words, tokens, at = [], 0, 0
    while tokens < 10 and (m := _RTF_TOKEN.match(text, at)):  # no further than the first ten tokens
        at, tokens = m.end(), tokens + bool(m[1] or m[5])
        words.append((m[1] or "").lower() + (m[2] or ""))
    if not text.startswith("{\\rtf") or not {"fromhtml", "fromhtml1"} & set(words):
        return None

    out: list[str] = []
    waiting, waiting_page = [], ""  # bytes of one code page: a Japanese character is two of them, \\'93\\'fa

    def flush() -> None:
        if waiting:
            out.append("".join(waiting).encode("latin-1").decode(waiting_page, "replace"))
            waiting.clear()

    default, fonts = "cp1252", {}
    stack: list[tuple] = []
    # what a group inherits and its end puts back: is it silent, a tag, the font table, hidden by \\htmlrtf; the
    # font, and how many characters stand in for a \\u
    silent, tag, table, hidden, font, stand_in = False, False, False, False, None, 1
    star, passing, at = False, 0, 0  # (passing: how many stand-in characters are still to be left out)
    while m := _RTF_TOKEN.match(text, at):
        at = m.end()
        name, number, byte, symbol, brace, run = m.groups()
        if brace == "{":
            stack.append((silent, tag, table, hidden, font, stand_in))
            star, passing = False, 0
        elif brace:
            if stack:
                silent, tag, table, hidden, font, stand_in = stack.pop()
            star, passing = False, 0
        elif name:
            name, value = name.lower(), None if number is None else int(number)
            if name == "bin":  # that many bytes of something else
                at += max(0, value or 0)
            elif star:
                star = False
                if name == "htmltag":
                    tag = True
                else:
                    silent = True
            elif table and name == "f":
                font = value
            elif table and name == "fcharset" and value in _RTF_CHARSETS:
                fonts[font] = _code_page(_RTF_CHARSETS[value])
            elif name == "fonttbl":
                silent = table = True
            elif name in _RTF_SILENT and not tag:
                silent = True
            elif silent:
                pass
            elif name == "htmlrtf":
                hidden = value != 0
            elif name == "f" and not tag:  # counts where \\htmlrtf hides it too
                font = value
            elif name == "ansicpg" and value is not None:
                default = _code_page(value)
            elif name == "uc":
                stand_in = max(0, 1 if value is None else value)
            elif name == "u" and value is not None:
                passing = stand_in
                if not hidden:
                    flush()
                    out.append(chr(value & 0xFFFF))  # half of a character past U+FFFF at times: joined below
            elif name in _RTF_CHARACTERS and not hidden:
                flush()
                out.append(_RTF_CHARACTERS[name])
        elif symbol == "*":
            star = True
        elif symbol in _RTF_SYMBOLS:
            if not silent and not hidden:
                flush()
                out.append(_RTF_SYMBOLS[symbol])
        else:
            piece = chr(int(byte, 16)) if byte else run if run is not None else symbol if symbol in tuple("\\{}") else ""
            if passing and piece:
                passing, piece = max(0, passing - len(piece)), piece[passing:]
            if piece and not silent and not hidden:
                page = default if tag else fonts.get(font, default)
                if page != waiting_page:
                    flush()
                    waiting_page = page
                waiting.append(piece)
    flush()
    return "".join(out).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace") or None


def _read_msg(src: Path) -> Mail:
    import packport
    from packport import cfb
    if not cfb.is_cfb(str(src)):
        raise ConversionError("Not an Outlook message")
    try:
        return _read_msg_streams(src, cfb)
    except packport.PackportError as exc:
        raise ConversionError(f"Couldn't read this Outlook message: {exc}") from None


def _read_msg_streams(src: Path, cfb) -> Mail:
    with cfb.CompoundFile(str(src)) as ole:
        fixed = _fixed_properties(ole)
        encoding = _code_page(fixed.get(0x3FFD, 1252))

        def prop(pid: str, prefix: str = ""):
            return _msg_prop(ole, pid, prefix, encoding=encoding)

        mail = Mail()
        for key, pid in _MSG_PROPS.items():
            value = prop(pid)
            if isinstance(value, str) and value:
                mail.headers[key] = value
        sender = prop("5D01") or prop("0C1F")  # SMTP address
        if isinstance(sender, str) and sender and sender not in mail.headers.get("From", ""):
            mail.headers["From"] = f"{mail.headers.get('From', '')} <{sender}>".strip()
        date = _msg_date(fixed)
        if date:
            mail.headers["Date"] = date
        body = prop("1000")
        mail.text = body if isinstance(body, str) else ""
        raw_html = prop("1013")
        if isinstance(raw_html, bytes):
            page = fixed.get(0x3FDE) or fixed.get(0x3FFD)
            mail.html = _html_text(raw_html, page)
        elif isinstance(raw_html, str):
            mail.html = raw_html
        if not mail.html:  # Outlook often keeps the formatted body here and nowhere else
            packed = prop("1009")
            rtf = _unpack_rtf(packed) if isinstance(packed, bytes) else None
            mail.html = (_html_in_rtf(rtf) if rtf else None) or ""
        for storage in sorted({e[0] for e in ole.streams() if e[0].startswith("__attach_version1.0_#")}):
            prefix = f"{storage}/"
            data = prop("3701", prefix)
            if not isinstance(data, bytes):
                continue  # an attached Outlook item, not a file
            name = next((n for n in (prop(p, prefix) for p in ("3707", "3704", "3001"))
                         if isinstance(n, str) and n), "attachment")
            mime = prop("370E", prefix)
            cid = prop("3712", prefix)
            mail.attachments.append(Attachment(name, data, mime if isinstance(mime, str) and mime else
                                               "application/octet-stream", cid if isinstance(cid, str) else ""))
    if not (mail.headers or mail.text or mail.html):
        raise ConversionError("This Outlook file holds no message")
    return mail


def _read(src: Path, fmt: str) -> Mail:
    return _read_msg(src) if fmt == "msg" else _read_eml(src)


# ---- writing

def _data_uri(mime: str, data: bytes) -> str:
    if not re.fullmatch(r"[\w.+-]+/[\w.+-]+", mime):
        mime = "application/octet-stream"  # a type with a quote or > in it can't break out of the attribute
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


SCRIPTED = re.compile(r"^(?:javascript|vbscript|livescript|mocha|jscript):", re.IGNORECASE)
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]*):", re.IGNORECASE)
_FETCHED = ("src", "srcset", "imagesrcset", "background", "poster", "lowsrc", "dynsrc", "data", "codebase", "archive",
            "manifest", "icon")
_SCRIPTED_DATA = re.compile(r"^data:[^,;]*(?:html|xml|svg|javascript|ecmascript|xsl)", re.IGNORECASE)
_REMOVED = frozenset({"script", "iframe", "frame", "frameset", "object", "embed", "applet", "link", "base", "form",
                      "portal", "fencedframe"})
_CSS_COMMENT = re.compile(r"/\*.*?(?:\*/|$)", re.DOTALL)
_CSS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\n\r\f]?|(.))", re.DOTALL)
_CSS_URL = re.compile(r"url\(\s*([^)]*)\)?", re.IGNORECASE)
_CSS_STRING = re.compile(r"""(["'])\s*(?:(?:https?|ftp|file|wss?):|//)[^"']*\1?""", re.IGNORECASE)
_CSS_IMPORT = re.compile(r"""@import(?!\s*(?:url\(\s*)?["']?\s*data:)[^;{}]*;?""", re.IGNORECASE)
_CSS_RUNS = re.compile(r"expression\s*\(|-moz-binding|(?<![\w-])behavior\s*:|javascript\s*:", re.IGNORECASE)


def _scheme_text(text: str) -> str:
    """text without the spaces and control characters a browser skips inside a link's scheme ("java\\tscript:")."""
    return re.sub(r"[\x00-\x20]", "", text)


def _remote(text: str) -> bool:
    """The address reaches somewhere else (a scheme other than data: and cid:, or //host, or \\\\host): fetched when
    the page is opened if it's a picture's."""
    text = _scheme_text(text).replace("\\", "/")
    if text.startswith("//"):
        return True
    found = _SCHEME.match(text)
    return found is not None and found.group(1).lower() not in ("data", "cid")


def _css_unescaped(css: str) -> str:
    """css as a browser reads it: comments gone, escapes (\\75 rl) resolved."""
    def char(m):
        if m.group(2) is not None:
            return m.group(2)
        n = int(m.group(1), 16)
        return chr(n) if 0 < n < 0x110000 and not 0xD800 <= n < 0xE000 else "\ufffd"
    return _CSS_ESCAPE.sub(char, _CSS_COMMENT.sub(" ", css))


def _clean_css(css: str) -> str:
    """css with no address to the web in it (url(...), @import, strings naming one) and nothing that runs
    (expression(), -moz-binding): each becomes none. Left alone when it holds none, escapes included."""
    plain = _css_unescaped(css)
    out = _CSS_IMPORT.sub("", plain)
    out = _CSS_URL.sub(lambda m: "none" if _remote(m.group(1).strip().strip("\"'")) else m.group(0), out)
    out = _CSS_STRING.sub('""', out)
    out = _CSS_RUNS.sub("none(", out)
    return css if out == plain else out


def _bad_value(name: str, value: str, tag: str) -> bool:
    """The attribute can't stay: it runs a script when used, or the page would fetch it when opened."""
    plain = _scheme_text(value)
    if name.startswith("on") or SCRIPTED.match(plain):
        return True
    if name in _FETCHED:
        if name in ("srcset", "imagesrcset"):
            return any(_remote(piece) for piece in re.split(r"[\s,]+", value))
        return _remote(value)
    if name in ("href", "xlink:href"):
        return (tag not in ("a", "area") and _remote(value)) or _SCRIPTED_DATA.match(plain) is not None
    if name in ("action", "formaction"):
        return _SCRIPTED_DATA.match(plain) is not None
    if name == "attributename":  # an animation that sets an on... handler or a link
        return re.match(r"\s*(?:on|(?:xlink:)?href)", value, re.IGNORECASE) is not None
    return name == "ping"


def clean_html(soup) -> None:
    """Takes out of a parsed page (htmltree) everything that runs or reaches out when it's opened:
    scripts and their on...= handlers, javascript: links, frames, plugins, links to stylesheets, a refresh,
    and pictures and styles from the web (a sender's tracking pixel tells them the mail was opened). Its own
    <style>, its pictures held as data: URIs and its text stay; links stay as links: they go nowhere until
    clicked. Used for mail, saved web pages and notebooks, which may come from anyone."""
    stack = [soup]
    while stack:
        parent = stack.pop()
        kept = []
        for tag in parent.children:
            if isinstance(tag, htmltree.Element):
                name = tag.name
                if name.rsplit(":", 1)[-1] in _REMOVED or (
                        name == "meta" and tag.get("http-equiv").strip().lower() == "refresh"):
                    continue
                for key in list(tag.attrs):
                    value = tag.attrs[key]
                    if _bad_value(key.lower(), value, name):
                        del tag.attrs[key]
                    elif key.lower() == "style":
                        tag.attrs[key] = _clean_css(value)
                if name == "style":
                    tag.children = [_clean_css(c) if type(c) is str else c for c in tag.children]
                stack.append(tag)
            kept.append(tag)
        parent.children = kept


# Tags and attributes that can't run anything or reach out, whatever their values: a fragment made only of these
# (a pandas table, say) needs no parsing. Anything else (links, pictures, style, comments) goes through clean_html.
PLAIN_TAGS = frozenset({
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "colgroup", "col", "div", "span", "p", "br",
    "hr", "b", "i", "u", "s", "em", "strong", "small", "sub", "sup", "code", "pre", "kbd", "samp", "var",
    "blockquote", "q", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "dl", "dt", "dd", "abbr", "cite",
    "dfn", "mark"})
PLAIN_ATTRS = frozenset({"class", "id", "border", "colspan", "rowspan", "align", "valign", "width", "height", "title",
                         "lang", "dir", "scope"})
_TAG = re.compile(r"""<(/?)([a-zA-Z][a-zA-Z0-9]*)((?:[^>"']|"[^"]*"|'[^']*')*)>""")
_ATTR = re.compile(r"""([^\s"'=<>/`]+)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>`]+))?""")


def _plainly_safe(fragment: str) -> bool:
    """Every < in the fragment opens a whole tag from PLAIN_TAGS with only PLAIN_ATTRS (quoted values read as
    values, so a > inside quotes can't hide an attribute, and every name-like word in a tag counts as an
    attribute, so one after a stray quote is still seen)."""
    tags = 0
    for m in _TAG.finditer(fragment):
        tags += 1
        if m.group(2).lower() not in PLAIN_TAGS:
            return False
        if any(a.group(1).lower() not in PLAIN_ATTRS for a in _ATTR.finditer(m.group(3))):
            return False
    return tags == fragment.count("<")


def clean_fragment(fragment: str) -> str:
    """A piece of HTML from a file that may come from anyone, with nothing in it that runs or reaches out
    (clean_html); one made only of plain tags is returned as it is, unparsed."""
    if _plainly_safe(fragment):
        return fragment
    soup = htmltree.parse(fragment)
    clean_html(soup)
    return htmltree.write(soup)


def _body_html(raw: str) -> tuple[str, str]:
    """(styles, body) from a full HTML document, cleaned (clean_html)."""
    soup = htmltree.parse(raw)
    clean_html(soup)
    styles = "".join(htmltree.write(s) for s in soup.find_all("style"))
    return styles, htmltree.inner(soup.find("body") or soup)


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def mail_html(mail: Mail, title: str) -> str:
    rows = "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>"
                   for k, v in mail.headers.items() if k != "Subject")
    subject = html.escape(mail.headers.get("Subject", "")) or "(no subject)"
    if mail.html:
        styles, body = _body_html(mail.html)
        for att in mail.attachments:  # pictures shown in the message itself
            if att.cid:
                body = body.replace(f"cid:{att.cid}", _data_uri(att.mime, att.data))
    else:
        styles, body = "", f"<pre style='white-space: pre-wrap'>{html.escape(mail.text)}</pre>"
    files = [a for a in mail.attachments if a.name and not (a.cid and f"cid:{a.cid}" in mail.html)]
    listed = ""
    if files:
        items = "".join(f"<li>{html.escape(a.name)} ({_size(len(a.data))})</li>" for a in files)
        listed = f"<hr><p><b>Attachments</b></p><ul>{items}</ul>"
    head = (f"<h2>{subject}</h2><table class='mail-head'>{rows}</table><hr>"
            "<style>.mail-head th{text-align:left;padding-right:1em;color:#555;vertical-align:top}"
            ".mail-head td,.mail-head th{border:none}</style>")
    for message in mail.forwarded:
        listed += f"<hr><p><b>Attached message</b></p><pre>{html.escape(message)}</pre>"
    return page(title, styles + head + body + listed)


def mail_text(mail: Mail) -> str:
    head = "\n".join(f"{k}: {v}" for k, v in mail.headers.items())
    text = mail.text.replace("\r\n", "\n")
    if not text and mail.html:
        text = htmltree.parse(mail.html).text("\n")
        text = re.sub(r"\n{3,}", "\n\n", text)
    files = [a.name for a in mail.attachments if a.name]
    tail = ("\n\nAttachments:\n" + "\n".join(f"  {n}" for n in files)) if files else ""
    for message in mail.forwarded:
        tail += f"\n\nAttached message: {message}"
    return f"{head}\n\n{text.strip()}{tail}\n"


@converter(inputs={"eml", "msg"}, outputs={"html"})
@converter(inputs={"eml", "msg"}, outputs={"txt"}, terminal=True)  # PDFs come from the formatted HTML
def mail_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    mail = _read(src, src_fmt)
    if dst_fmt == "html":
        dst.write_text(mail_html(mail, mail.headers.get("Subject", src.stem)), encoding="utf-8")
    else:
        dst.write_text(mail_text(mail), encoding="utf-8")


# ---- MHT / MHTML: a web page and everything it loads, as one MIME message

def _swap_refs(text: str, uris: dict[str, str]) -> str:
    """Each whole reference to a part (in quotes, url(...) or after =) replaced by its data URI, in one pass:
    a part named a.png doesn't change the address a.png.bak, and a big page isn't copied once a part."""
    if not uris:
        return text
    names = "|".join(re.escape(r) for r in sorted(uris, key=len, reverse=True))
    return re.sub(rf"""(?<=["'(=\s])({names})(?=["')\s>]|$)""", lambda m: uris[m.group(1)], text)


@converter(inputs={"mht"}, outputs={"html"})
def mht_to_html(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    with src.open("rb") as f:
        msg = email.message_from_binary_file(f, policy=policy.default)
    parts = [p for p in msg.walk() if not p.is_multipart()]
    root = next((p for p in parts if p.get_content_type() == "text/html"), None)
    if root is None:
        raise ConversionError("No web page found in this archive")
    page_html = _part_text(root)
    # every part as a data URI, stylesheets last: the pictures they load (url(...)) go into them first
    others = sorted((p for p in parts if p is not root), key=lambda p: p.get_content_type() == "text/css")
    uris: dict[str, str] = {}
    for part in others:
        data = part.get_payload(decode=True) or b""
        if part.get_content_type() == "text/css":
            data = _swap_refs(_part_text(part, "utf-8"), uris).encode("utf-8")
        uri = _data_uri(part.get_content_type(), data)
        for ref in (part["Content-Location"], part["Content-ID"] and "cid:" + part["Content-ID"].strip("<> ")):
            if ref:
                uris.setdefault(str(ref), uri)
    page_html = _swap_refs(page_html, uris)
    # written as UTF-8 now, whatever the page said before
    page_html = re.sub(r"""(<meta[^>]*charset=["']?)[\w-]+""", r"\1utf-8", page_html, flags=re.IGNORECASE)
    # a saved page can come from anywhere: nothing in it may run or reach out when it's opened (clean_html). Its
    # own stylesheets, inlined above as data: links, become <style> first, so the page keeps its look
    soup = htmltree.parse(page_html)
    stack = [soup]
    while stack:
        parent = stack.pop()
        for i, link in enumerate(parent.children):
            if not isinstance(link, htmltree.Element):
                continue
            href = link.get("href")
            if link.name == "link" and href.lower().startswith("data:text/css;base64,"):
                style = htmltree.Element("style")
                style.children.append(base64.b64decode(href.split(",", 1)[1]).decode("utf-8", "replace"))
                parent.children[i] = style
            else:
                stack.append(link)
    clean_html(soup)
    dst.write_text(htmltree.write(soup), encoding="utf-8")
