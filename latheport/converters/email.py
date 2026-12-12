"""Email and saved web pages, with the standard library's MIME parser: .eml and Outlook .msg (read
with olefile) become a readable HTML page or plain text, and .mht web archives one self-contained
HTML file (pictures inlined). PDF comes from the HTML (pdf.py)."""

import base64
import datetime as dt
import email
import email.utils
import html
import re
import struct
from dataclasses import dataclass, field
from email import policy
from pathlib import Path

from ..errors import ConversionError
from ..registry import converter
from ..safety import INNER_LIMIT
from ..textfile import decode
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

def _read_eml(src: Path) -> Mail:
    with src.open("rb") as f:
        msg = email.message_from_binary_file(f, policy=policy.default)
    if not msg.keys():
        raise ConversionError("No email headers found in this file")
    mail = Mail({k: str(msg[k]) for k in ("From", "To", "Cc", "Date", "Subject") if msg[k]})
    for kind in ("html", "plain"):
        body = msg.get_body(preferencelist=(kind,))
        if body is not None:
            setattr(mail, "html" if kind == "html" else "text", body.get_content())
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
                        from bs4 import BeautifulSoup
                        text = BeautifulSoup(text, "html.parser").get_text("\n")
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


def _msg_prop(ole, pid: str, prefix: str = ""):
    for typ in ("001F", "001E", "0102"):
        name = f"{prefix}__substg1.0_{pid}{typ}"
        if ole.exists(name):
            data = ole.openstream(name).read()
            if typ == "001F":
                return data.decode("utf-16-le", "replace").rstrip("\x00")
            if typ == "001E":
                return data.decode("cp1252", "replace").rstrip("\x00")
            return data
    return None


def _msg_date(ole) -> str:
    """Sent (or else received) time from the fixed-size property table."""
    if not ole.exists("__properties_version1.0"):
        return ""
    data = ole.openstream("__properties_version1.0").read()
    found = {}
    for off in range(32, len(data) - 15, 16):
        tag, = struct.unpack_from("<I", data, off)
        if tag & 0xFFFF == 0x0040:  # PT_SYSTIME
            found[tag >> 16] = struct.unpack_from("<Q", data, off + 8)[0]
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


def _crc_table() -> tuple[int, ...]:
    """The table MS-OXRTFCP 2.1.2.2.1 precomputes for the CRC field (the usual reflected CRC-32 one)."""
    table = []
    for n in range(256):
        crc = n
        for _ in range(8):
            crc = (crc >> 1) ^ 0xEDB88320 if crc & 1 else crc >> 1
        table.append(crc)
    return tuple(table)


_RTF_CRC_TABLE = _crc_table()


def _rtf_crc(data: bytes) -> int:
    """The CRC field's value for an array of bytes (MS-OXRTFCP 2.1.3.2): the table walk starting at zero."""
    crc = 0
    for byte in data:
        crc = (crc >> 8) ^ _RTF_CRC_TABLE[(crc ^ byte) & 0xFF]
    return crc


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

# Groups that hold something other than the message's own text, so nothing in them goes into the HTML.
RTF_DESTINATIONS = frozenset({
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer", "headerl", "headerr",
    "footerl", "footerr", "field", "fldinst", "listtable", "listoverridetable", "revtbl", "rsidtbl",
    "generator", "themedata", "colorschememapping", "datastore", "latentstyles", "xmlnstbl", "filetbl",
    "listtext", "listname", "listlevel", "listid", "listoverride", "listoverridelist", "pn", "pntext",
    "pntxta", "pntxtb", "bkmkstart", "bkmkend", "shppict", "nonshppict", "shprslt", "footnote", "annotation",
    "atnid", "atnauthor", "sp", "sn", "sv", "template", "docvar", "userprops", "xe", "tc",
})

_RTF_WORD = re.compile(r"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?")


def _rtf_tokens(text: str):
    """The tokens of an RTF document: group opens and closes, control words with their parameter, escaped
    characters, escaped bytes (\\'hh) and plain text. The document is read as latin-1, so one byte is one
    character and the escapes stay bytes until a code page says what they mean."""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "{":
            yield "group", None
            i += 1
        elif c == "}":
            yield "end", None
            i += 1
        elif c == "\\":
            if i + 1 < n and text[i + 1] in "\\{}":
                yield "char", text[i + 1]
                i += 2
            elif i + 1 < n and text[i + 1] == "'" and i + 3 < n:
                try:
                    yield "byte", int(text[i + 2:i + 4], 16)
                except ValueError:
                    pass
                i += 4
            elif i + 1 < n and text[i + 1] == "*":
                yield "star", None
                i += 2
            else:
                word = _RTF_WORD.match(text, i)
                if word:
                    yield "word", (word.group(1).lower(), int(word.group(2)) if word.group(2) else None)
                    i = word.end()
                else:
                    i += 2  # a lone backslash; the character after it is not a control character
        elif c in "\r\n":
            i += 1
        else:
            j = i
            while j < n and text[j] not in "\\{}":
                j += 1
            yield "text", text[i:j]
            i = j


def _deencapsulate_rtf(rtf: bytes) -> str | None:
    """The HTML an RTF body wraps, or None when it wraps none (MS-OXRTFEX 2.2.3).

    Outlook writes an HTML message as RTF whose original markup sits in {\\*\\htmltag ...} groups, with the
    text in between; RTF that exists only for its own sake sits between \\htmlrtf and \\htmlrtf0 and is
    dropped. A body written from plain text (\\fromtext) wraps no HTML, so it gives None and the caller keeps
    the plain-text body it already has.
    """
    text = rtf.decode("latin-1")
    head = []
    for kind, value in _rtf_tokens(text):
        if kind in ("group", "word"):
            head.append((kind, value))
            if len(head) > 10:  # 2.2.3.1 looks no further than the first ten tokens
                break
    if not head or head[0] != ("group", None):
        return None
    if not any(kind == "word" and value[0] == "fromhtml" and value[1] in (None, 1) for kind, value in head):
        return None

    out: list[str] = []
    # Each open group's state: whether its content is dropped, whether it is an HTML tag's own text, and whether
    # \\htmlrtf has turned the text off. The state is inherited, so a group that turns it off turns it back on.
    stack: list[tuple[bool, bool, bool]] = [(False, False, False)]
    skip, in_tag, quiet = stack[0]
    first: list[str | None] = [None]  # what the innermost group started with, or None before its first token
    starred = [False]
    codepage = "cp1252"
    skip_after_u = 1  # \\uc1 unless the document says otherwise
    pending_u = 0  # the fallback characters that follow a \\uN control word

    def emit(piece: str) -> None:
        if not skip and not quiet:
            out.append(piece)

    for kind, value in _rtf_tokens(text):
        if kind == "group":
            stack.append((skip, in_tag, quiet))
            first.append(None)
            starred.append(False)
            continue
        if kind == "end":
            if len(stack) > 1:
                skip, in_tag, quiet = stack.pop()
                first.pop()
                starred.pop()
            continue
        if kind == "star" and first[-1] is None:
            starred[-1] = True
            first[-1] = "*"
            continue
        if kind == "word":
            name, parameter = value
            if name == "htmlrtf":  # turns the text off (\\htmlrtf, \\htmlrtf1) or back on (\\htmlrtf0)
                quiet = parameter != 0
                continue
            if first[-1] is None:
                first[-1] = name
            if name in RTF_DESTINATIONS:
                skip = True  # a standard destination group that carries no visible text
            elif starred[-1] and name != "htmltag":
                skip = True  # an ignorable destination, and not the HTML being read
            if skip:
                continue
            if in_tag:
                continue  # inside a tag only the characters matter; a tag broken by \\par stays whole
            if name == "htmltag" and starred[-1]:
                in_tag = True
            elif name == "ansicpg" and parameter is not None:
                codepage = f"cp{parameter}"
            elif name == "uc" and parameter is not None:
                skip_after_u = max(parameter, 0)
            elif name == "u" and parameter is not None:
                emit(chr(parameter & 0xFFFF if parameter >= 0 else parameter + 0x10000))
                pending_u = skip_after_u
            elif name in ("par", "line"):
                emit("\r\n")
            elif name == "tab":
                emit("\t")
            continue
        if kind in ("char", "byte"):
            if pending_u:
                pending_u -= 1
                continue
            if skip or quiet:
                continue
            if kind == "byte":
                out.append(bytes([value]).decode(codepage, "replace"))
            else:
                out.append(value)
            continue
        if kind == "text":
            piece = value
            if pending_u:
                drop = min(pending_u, len(piece))
                pending_u -= drop
                piece = piece[drop:]
            emit(piece)
    return "".join(out) if out else None


def _read_msg(src: Path) -> Mail:
    import olefile
    if not olefile.isOleFile(str(src)):
        raise ConversionError("Not an Outlook message")
    with olefile.OleFileIO(str(src)) as ole:
        mail = Mail()
        for key, pid in _MSG_PROPS.items():
            value = _msg_prop(ole, pid)
            if isinstance(value, str) and value:
                mail.headers[key] = value
        sender = _msg_prop(ole, "5D01") or _msg_prop(ole, "0C1F")  # SMTP address
        if isinstance(sender, str) and sender and sender not in mail.headers.get("From", ""):
            mail.headers["From"] = f"{mail.headers.get('From', '')} <{sender}>".strip()
        date = _msg_date(ole)
        if date:
            mail.headers["Date"] = date
        body = _msg_prop(ole, "1000")
        mail.text = body if isinstance(body, str) else ""
        raw_html = _msg_prop(ole, "1013")
        if isinstance(raw_html, bytes):
            mail.html = decode(raw_html)
        elif isinstance(raw_html, str):
            mail.html = raw_html
        if not mail.html:
            # Outlook often keeps the formatted body here and nowhere else (issue #7).
            compressed = _msg_prop(ole, "1009")
            rtf = _unpack_rtf(compressed) if isinstance(compressed, bytes) else None
            encapsulated = _deencapsulate_rtf(rtf) if rtf else None
            if encapsulated:
                mail.html = encapsulated
        for storage in sorted({e[0] for e in ole.listdir() if e[0].startswith("__attach_version1.0_#")}):
            prefix = f"{storage}/"
            data = _msg_prop(ole, "3701", prefix)
            if not isinstance(data, bytes):
                continue  # an attached Outlook item, not a file
            name = next((n for n in (_msg_prop(ole, p, prefix) for p in ("3707", "3704", "3001"))
                         if isinstance(n, str) and n), "attachment")
            mime = _msg_prop(ole, "370E", prefix)
            cid = _msg_prop(ole, "3712", prefix)
            mail.attachments.append(Attachment(name, data, mime if isinstance(mime, str) and mime else
                                               "application/octet-stream", cid if isinstance(cid, str) else ""))
    if not (mail.headers or mail.text or mail.html):
        raise ConversionError("This Outlook file holds no message")
    return mail


def _read(src: Path, fmt: str) -> Mail:
    return _read_msg(src) if fmt == "msg" else _read_eml(src)


# ---- writing

def _data_uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


REMOTE = re.compile(r"^\s*(?:https?:|//|ftp:)", re.IGNORECASE)
SCRIPTED = re.compile(r"^(?:javascript|vbscript):", re.IGNORECASE)
CSS_REMOTE = re.compile(r"""url\(\s*["']?\s*(?:https?:|//|ftp:)[^)]*\)|@import\s[^;{]*(?:;|$)""", re.IGNORECASE)


def _scheme_text(text: str) -> str:
    """text without the spaces and control characters a browser skips inside a link's scheme ("java\\tscript:")."""
    return re.sub(r"[\x00-\x20]", "", text)


def clean_html(soup) -> None:
    """Takes out of a parsed page (BeautifulSoup) everything that runs or reaches out when it's opened:
    scripts and their on...= handlers, javascript: links, frames, plugins, links to stylesheets, a refresh,
    and pictures and styles from the web (a sender's tracking pixel tells them the mail was opened). Its own
    <style>, its pictures held as data: URIs and its text stay; links stay as links: they go nowhere until
    clicked. Used for mail, saved web pages and notebooks, which may come from anyone."""
    for tag in soup(["script", "iframe", "frame", "frameset", "object", "embed", "applet", "link", "base", "form"]):
        tag.decompose()
    for tag in soup("meta"):
        if str(tag.get("http-equiv", "")).lower() == "refresh":
            tag.decompose()
    for tag in soup.find_all(True):
        for name in list(tag.attrs):
            value = tag.attrs[name]
            text = " ".join(value) if isinstance(value, list) else str(value)
            low = name.lower()
            if low.startswith("on") or SCRIPTED.match(_scheme_text(text)):
                del tag.attrs[name]
            elif low in ("src", "srcset", "background", "poster", "lowsrc", "dynsrc") and REMOTE.match(text):
                del tag.attrs[name]  # the picture from the web isn't fetched (its alt text stays)
            elif low in ("href", "xlink:href") and tag.name in ("image", "use", "feimage") and REMOTE.match(text):
                del tag.attrs[name]  # nor a picture an SVG pulls in
            elif low == "style" and CSS_REMOTE.search(text):
                tag.attrs[name] = CSS_REMOTE.sub("none", text)  # nor one a style asks for
    for tag in soup("style"):
        if tag.string and CSS_REMOTE.search(tag.string):
            tag.string = CSS_REMOTE.sub("", tag.string)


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
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(fragment, "html.parser")
    clean_html(soup)
    return str(soup)


def _body_html(raw: str) -> tuple[str, str]:
    """(styles, body) from a full HTML document, cleaned (clean_html)."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw, "html.parser")
    clean_html(soup)
    styles = "".join(str(s) for s in soup("style"))
    body = soup.body or soup
    return styles, "".join(str(c) for c in body.contents)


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
        from bs4 import BeautifulSoup
        text = BeautifulSoup(mail.html, "html.parser").get_text("\n")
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
    page_html = root.get_content()
    # every part as a data URI, stylesheets last: the pictures they load (url(...)) go into them first
    others = sorted((p for p in parts if p is not root), key=lambda p: p.get_content_type() == "text/css")
    uris: dict[str, str] = {}
    for part in others:
        data = part.get_payload(decode=True) or b""
        if part.get_content_type() == "text/css":
            data = _swap_refs(data.decode(part.get_content_charset() or "utf-8", "replace"), uris).encode("utf-8")
        uri = _data_uri(part.get_content_type(), data)
        for ref in (part["Content-Location"], part["Content-ID"] and "cid:" + part["Content-ID"].strip("<> ")):
            if ref:
                uris.setdefault(str(ref), uri)
    page_html = _swap_refs(page_html, uris)
    # written as UTF-8 now, whatever the page said before
    page_html = re.sub(r"""(<meta[^>]*charset=["']?)[\w-]+""", r"\1utf-8", page_html, flags=re.IGNORECASE)
    # a saved page can come from anywhere: nothing in it may run or reach out when it's opened (clean_html). Its
    # own stylesheets, inlined above as data: links, become <style> first, so the page keeps its look
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(page_html, "html.parser")
    for link in soup("link"):
        href = str(link.get("href", ""))
        if href.lower().startswith("data:text/css;base64,"):
            style = soup.new_tag("style")
            style.string = base64.b64decode(href.split(",", 1)[1]).decode("utf-8", "replace")
            link.replace_with(style)
    clean_html(soup)
    dst.write_text(str(soup), encoding="utf-8")
