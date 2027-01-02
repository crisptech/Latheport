"""Structured data: JSON, JSON Lines, YAML, TOML, XML, INI, plist, and tables (CSV, TSV, XLSX, SQLite)."""

import base64
import configparser
import csv
import datetime as dt
import io
import json
import math
import plistlib
import re
import sqlite3
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

from ..errors import ConversionError
from ..losses import loss
from ..registry import converter, note
from ..textfile import read_text
from .excel import sheet_names

TREE = {"json", "jsonl", "yaml", "toml", "xml", "ini", "plist"}
TABLE = {"csv", "tsv", "xlsx", "sqlite"}


# ---- XML <-> dict (attributes as "@name", text as "#text") ----

XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"
_XML_LOCAL_RE = re.compile(r"[A-Za-z_][\w.\-]*\Z")


def _xml_parse(text):
    """Return the root and the namespace declarations each element makes.

    A ``{uri}local`` tag loses the prefix the document wrote if the declarations
    stay behind, so each element keeps the declarations it makes itself
    (``<feed xmlns="...">`` and ``<feed xmlns:atom="...">``) rather than one
    document-wide map: a declaration written on an inner element would otherwise
    be attributed to the root.
    """
    declarations: dict[int, tuple] = {}
    pending: list = []
    root = None
    for event, item in ET.iterparse(io.StringIO(text), events=("start-ns", "start", "end")):
        if event == "start-ns":
            pending.append(item)
        elif event == "start":
            if pending:
                declarations[id(item)] = tuple(pending)
                pending.clear()
        else:
            root = item
    return root, declarations


def _xml_prefixes(declarations) -> dict:
    """Map each namespace URI to the prefix the document wrote for it first."""
    prefixes = {}
    for made in declarations.values():
        for prefix, uri in made:
            prefixes.setdefault(uri, prefix)
    return prefixes


def _xml_name(name, prefixes) -> str:
    """Turn ``{uri}local`` into the document's own ``prefix:local``, or ``local`` for the default namespace."""
    if not isinstance(name, str) or not name.startswith("{"):
        return name
    uri, _, local = name[1:].partition("}")
    if uri == XML_NAMESPACE:  # xml: is bound by definition and never declared
        return f"xml:{local}"
    prefix = prefixes.get(uri, "")
    return f"{prefix}:{local}" if prefix else local


def _xml_to_obj(el: ET.Element, prefixes=None, declarations=None):
    prefixes = prefixes or {}
    declarations = declarations or {}
    obj: dict = {}
    for prefix, uri in declarations.get(id(el), ()):
        # `@xmlns` / `@xmlns:atom`: the prefixed names below cannot be mapped
        # back to their namespace on the way out without them.
        obj["@xmlns" if not prefix else f"@xmlns:{prefix}"] = uri
    for k, v in el.attrib.items():
        obj[f"@{_xml_name(k, prefixes)}"] = v
    previous = None
    for child in el:
        name = _xml_name(child.tag, prefixes)
        val = _xml_to_obj(child, prefixes, declarations)
        if name in obj:
            if name != previous:
                note("Interleaved XML children were grouped by name; their order was not kept")
            if not isinstance(obj[name], list):
                obj[name] = [obj[name]]
            obj[name].append(val)
        else:
            obj[name] = val
        previous = name
    # mixed content (<p>Hello <b>world</b> again</p>): the text after each child is kept with the element's own
    tails = [(child.tail or "").strip() for child in el]
    if any(tails):
        note("Text after XML children was moved into the element's text")
    parts = [(el.text or "").strip(), *tails]
    text = " ".join(t for t in parts if t)
    if not obj:
        return text or None
    if text:
        obj["#text"] = text
    return obj


def _xml_scope(val, scope) -> dict:
    """Add the declarations a dict carries to the prefixes already in scope."""
    scope = dict(scope or {})
    if isinstance(val, dict):
        for key, uri in val.items():
            if key == "@xmlns":
                scope[""] = _scalar(uri)
            elif key.startswith("@xmlns:"):
                scope[key[len("@xmlns:"):]] = _scalar(uri)
    return scope


def _xml_prefixed(name: str, scope) -> bool:
    """Whether `name` is a prefix:local pair this element has a declaration for."""
    prefix, colon, local = name.partition(":")
    return bool(colon and local and prefix and (prefix == "xml" or prefix in scope)
                and _XML_LOCAL_RE.match(local))


def _xml_element_name(tag, scope) -> str:
    name = str(tag)
    return name if _xml_prefixed(name, scope) else _safe_tag(name)


def _xml_attribute_name(name, scope) -> str:
    return name if _xml_prefixed(name, scope) else _safe_tag(name)


def _obj_to_xml(parent: ET.Element, tag: str, val, scope=None) -> None:
    scope = _xml_scope(val, scope)
    if isinstance(val, list):
        if not val:
            ET.SubElement(parent, _xml_element_name(tag, scope))
        for item in val:
            _obj_to_xml(parent, tag, item, scope)
        return
    el = ET.SubElement(parent, _xml_element_name(tag, scope))
    if isinstance(val, dict):
        for k, v in val.items():
            if k == "@xmlns" or k.startswith("@xmlns:"):
                el.set(k[1:], _xml_scalar(v))
            elif k.startswith("@"):
                el.set(_xml_attribute_name(k[1:], scope), _xml_scalar(v))
            elif k == "#text":
                el.text = _xml_scalar(v)
            else:
                _obj_to_xml(el, k, v, scope)
    elif val is not None:
        el.text = _xml_scalar(val)



def _safe_tag(tag) -> str:
    original = str(tag)
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in original)
    if not name or not (name[0].isalpha() or name[0] == "_"):
        name = f"_{name}"
    if name != original:
        note("Keys that are not XML element names were renamed")
    return name


_XML_INVALID_CHAR = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _xml_scalar(v) -> str:
    text = _scalar(v)
    cleaned = _XML_INVALID_CHAR.sub("", text)
    if cleaned != text:
        note("Characters that XML 1.0 does not allow were removed")
    return cleaned


def _scalar(v) -> str:
    if isinstance(v, bool):
        return str(v).lower()
    return "" if v is None else str(v)


# ---- load / dump ----

def load(path: Path, fmt: str):
    text = lambda: read_text(path)
    if fmt == "json":
        return json.loads(text())
    if fmt == "jsonl":
        # JSON Lines uses LF (or CRLF), not Unicode separators inside strings.
        return [json.loads(line) for line in text().split("\n") if line.strip()]
    if fmt == "plist":
        with path.open("rb") as f:
            return plistlib.load(f)  # XML or binary
    if fmt == "sqlite":
        return _load_sqlite(path)
    if fmt == "yaml":
        return _load_yaml(text())
    if fmt == "toml":
        return tomllib.loads(text())
    if fmt == "xml":
        root, declarations = _xml_parse(text())
        prefixes = _xml_prefixes(declarations)
        return {_xml_name(root.tag, prefixes): _xml_to_obj(root, prefixes, declarations)}
    if fmt == "ini":
        # no default-section magic: [DEFAULT] is kept as written instead of copied into every section
        cp = configparser.ConfigParser(interpolation=None, default_section="\0", strict=False)
        cp.optionxform = str  # keep key case
        try:
            cp.read_string(text())
        except configparser.MissingSectionHeaderError:  # keys before any [section]
            cp.read_string("[DEFAULT]\n" + text())
        return {s: dict(cp[s]) for s in cp.sections()}
    if fmt in ("csv", "tsv"):
        body = text()  # Excel's "CSV" is often Windows-1252, its "Unicode text" UTF-16
        if fmt == "tsv":
            delim = "\t"
        else:
            # Excel's optional separator directive is one physical line, not a CSV record.
            directive = re.match(r"sep=([^\r\n])(?:\r\n|[\r\n]|$)", body)
            if directive:
                delim = directive[1]
                body = body[directive.end():]
            else:
                delim = _sniff_delim(body[:4096])
        rows = csv.DictReader(io.StringIO(body, newline=""), delimiter=delim)
        header = rows.fieldnames = _unique(rows.fieldnames or [])
        records = list(rows)
        # DictReader puts cells past the header under its default restkey, None.
        overflow_rows = [record for record in records if None in record]
        if overflow_rows:
            max_extra = max(len(record[None]) for record in overflow_rows)
            extra_names = [
                f"column{i}"
                for i in range(len(header) + 1, len(header) + max_extra + 1)
            ]
            extra_names = _unique([*header, *extra_names])[len(header) :]
            for record in overflow_rows:
                record.update(zip(extra_names, record.pop(None)))
            row_word = "row" if len(overflow_rows) == 1 else "rows"
            note(
                f"Added extra columns for {len(overflow_rows)} {fmt.upper()} {row_word} "
                "with more cells than the header"
            )
        return records
    if fmt == "xlsx":
        sheets = {name: _rows_to_records(rows) for name, rows in _xlsx_rows(path).items()}
        return next(iter(sheets.values())) if len(sheets) == 1 else sheets
    raise ConversionError(f"Can't read {fmt}")


YAML_GROWTH, YAML_FREE = 20, 100_000  # nodes aliases may expand to: 20 times the file's own, plus a margin

# ---- YAML scalars, read as YAML 1.2 writes them ----
# PyYAML reads YAML 1.1, where NO, yes, on and off are booleans and 010 is octal 8, so "country: NO" (Norway)
# became false and a code written 010 became 8, with no note. So booleans, integers and floats are read with
# YAML 1.2's core schema, the version in use today: only true and false are booleans, and octal is written
# 0o10. One rule goes further than 1.2: its core schema reads 010 as the integer 10, while here a number with
# a leading zero stays the text it was written as ("010" stays "010"), a deliberate choice on top of 1.2,
# because writing the zero says the zero matters (a zip code, a room number).
# Timestamps keep YAML 1.1's rules, which read a date as a date rather than text.
_YAML_BOOL = "tag:yaml.org,2002:bool"
_YAML_INT = "tag:yaml.org,2002:int"
_YAML_FLOAT = "tag:yaml.org,2002:float"
_YAML12_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_YAML12_INT_RE = re.compile(r"^[-+]?(?:0|[1-9][0-9]*|0o[0-7]+|0x[0-9a-fA-F]+|0b[0-1]+)$")
_YAML12_FLOAT_RE = re.compile(r"^(?:[-+]?(?:(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|[0-9]+[eE][-+]?[0-9]+)"
                              r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$")
_YAML12_INF_RE = re.compile(r"^[-+]?\.(?:inf|Inf|INF)$")
_YAML12_LOADER = None
_YAML12_DUMPER = None


def _yaml_int(loader, node):
    """An integer as YAML 1.2 writes it: 10, -10, 0o10 (8), 0x10 (16), 0b10 (2)."""
    value = loader.construct_scalar(node)
    sign = -1 if value.startswith("-") else 1
    text = value.lstrip("+-")
    for prefix, base in (("0o", 8), ("0O", 8), ("0x", 16), ("0X", 16), ("0b", 2), ("0B", 2)):
        if text.startswith(prefix):
            return sign * int(text[len(prefix):], base)
    return sign * int(text)


def _yaml_float(loader, node):
    """A float as YAML 1.2 writes it: 1.5, .5, 1., 1e3, -.inf, .nan. A number too big for a float (1e400,
    9e99999) would become infinite and the value written is lost, so it stays the text it was written as;
    a written infinity (.inf) is still a float."""
    text = loader.construct_scalar(node)
    plain = text.lstrip("+-").lower()
    if plain == ".inf":
        return -float("inf") if text.startswith("-") else float("inf")
    if plain == ".nan":
        return float("nan")
    value = float(text)
    if math.isinf(value) and not _YAML12_INF_RE.match(text):
        return text
    return value


def _yaml12_loader():
    """SafeLoader, with booleans, integers and floats read as YAML 1.2 writes them; made once."""
    global _YAML12_LOADER
    if _YAML12_LOADER is None:
        import yaml

        class Loader(yaml.SafeLoader):
            pass

        replaced = (_YAML_BOOL, _YAML_INT, _YAML_FLOAT)
        Loader.yaml_implicit_resolvers = {
            first: kept
            for first, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
            if (kept := [(tag, rx) for tag, rx in entries if tag not in replaced])
        }
        Loader.add_implicit_resolver(_YAML_BOOL, _YAML12_BOOL_RE, list("tTfF"))
        Loader.add_implicit_resolver(_YAML_FLOAT, _YAML12_FLOAT_RE, list("-+0123456789."))
        Loader.add_implicit_resolver(_YAML_INT, _YAML12_INT_RE, list("-+0123456789"))
        Loader.add_constructor(_YAML_INT, _yaml_int)
        Loader.add_constructor(_YAML_FLOAT, _yaml_float)
        _YAML12_LOADER = Loader
    return _YAML12_LOADER


def _yaml12_dumper():
    """SafeDumper that quotes a string when either YAML would read it as something else: its own YAML 1.1
    rules, so NO and 010 stay text in 1.1 tools, and YAML 1.2's, so a string only 1.2 reads as a number
    (1e3, 1.5e3, 1E5, -1e-3, 0o10) is quoted too and does not come back as 1000.0 or 8; made once."""
    global _YAML12_DUMPER
    if _YAML12_DUMPER is None:
        import yaml

        class Dumper(yaml.SafeDumper):
            pass

        # Keep the timestamp tag but use T instead of SafeDumper's space.
        def timestamp(dumper, value):
            return dumper.represent_scalar("tag:yaml.org,2002:timestamp", value.isoformat())

        Dumper.add_representer(dt.datetime, timestamp)
        # A time without a date and other unsupported scalars still travel as text.
        Dumper.add_representer(None, lambda dumper, value: dumper.represent_str(str(value)))

        # the dumper's own 1.1 resolvers stay, so a string is quoted when either version reads it as a value
        Dumper.add_implicit_resolver(_YAML_BOOL, _YAML12_BOOL_RE, list("tTfF"))
        Dumper.add_implicit_resolver(_YAML_FLOAT, _YAML12_FLOAT_RE, list("-+0123456789."))
        Dumper.add_implicit_resolver(_YAML_INT, _YAML12_INT_RE, list("-+0123456789"))
        _YAML12_DUMPER = Dumper
    return _YAML12_DUMPER


def _load_yaml(text: str):
    """safe_load, but YAML 1.2's scalars, and every document is read: one comes back as it is, several as a
    list. An "alias bomb" is refused: a few hundred bytes whose aliases nest (each naming the one before ten
    times) expand to gigabytes once written out, though they load as shared objects."""
    import yaml
    loader = _yaml12_loader()(text)
    docs, written, expanded = [], 0, 0
    try:
        while loader.check_node():
            node = loader.get_node()
            own, size = _yaml_size(node)
            written, expanded = written + own, expanded + size  # all documents count together: many small bombs are one
            if expanded > YAML_GROWTH * written + YAML_FREE:
                raise ConversionError(f"This YAML file's aliases expand to {expanded:,} values (from {written:,} "
                                      "written): too many to convert")
            if isinstance(node, yaml.ScalarNode) and node.value == "" and node.style is None:
                continue  # nothing between two separators, or after the last one
            docs.append(loader.construct_document(node))
    finally:
        loader.dispose()
    return docs if len(docs) > 1 else docs[0] if docs else None


def _yaml_size(node) -> tuple[int, int]:
    """(the nodes a document holds, the nodes it expands to once its aliases are written out)."""
    own, done = set(), {}
    stack: list = [(node, False)]
    while stack:  # each node's expanded size, children first, without recursion
        n, ready = stack.pop()
        if ready:
            kids = _yaml_kids(n)
            done[id(n)] = 1 + sum(done[id(k)] for k in kids)
            continue
        if id(n) in done:
            continue
        if id(n) in own:
            raise ConversionError("This YAML file refers to itself (an alias inside its own anchor)")
        own.add(id(n))
        stack.append((n, True))
        stack.extend((k, False) for k in _yaml_kids(n) if id(k) not in done)
    return len(own), done[id(node)]


def _yaml_kids(node) -> list:
    import yaml
    if isinstance(node, yaml.SequenceNode):
        return list(node.value)
    if isinstance(node, yaml.MappingNode):
        return [x for pair in node.value for x in pair]
    return []


def _unique(names) -> list[str]:
    """Column names made unique: a second "value" becomes "value 2" (a dict row would keep only the last)."""
    seen: set[str] = set()
    out = []
    for name in names:
        name = "" if name is None else str(name)
        new, n = name, 1
        while new in seen:
            n += 1
            new = f"{name} {n}"
        seen.add(new)
        out.append(new)
    return out


def _load_sqlite(path: Path):
    con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
        tables = {}
        for name in names:
            cur = con.execute('SELECT * FROM "{}"'.format(name.replace('"', '""')))
            cols = [d[0] for d in cur.description]
            tables[name] = [{c: (f"<{len(v)} bytes>" if isinstance(v, bytes) else v) for c, v in zip(cols, row)}
                            for row in cur]
    finally:
        con.close()
    if not tables:
        raise ConversionError("This database has no tables")
    return next(iter(tables.values())) if len(tables) == 1 else tables


_NUMBER = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.\d+)?")


class _Shown(float):
    """A number and how many decimals its CSV showed."""
    def __new__(cls, value: float, decimals: int):
        self = super().__new__(cls, value)
        self.decimals = decimals
        return self


def _numbers(data):
    """CSV cells are all text; give Excel real numbers ('007' and long IDs stay text). A number Excel would show
    with fewer decimals than the CSV has (3.10, 2.0, 0.00001) brings them along, so a price still adds up and
    reads as it was written; one with more digits than Excel keeps stays text."""
    def conv(v):
        if not isinstance(v, str) or not _NUMBER.fullmatch(v):
            return v
        if "." not in v:
            return int(v)
        whole, decimals = v.lstrip("-").split(".")
        if len((whole + decimals).lstrip("0")) > 15 or len(decimals) > 30:
            return v
        number = float(v)
        return number if repr(number) == v and not v.endswith(".0") else _Shown(number, len(decimals))
    if isinstance(data, list):
        return [{k: conv(v) for k, v in r.items()} if isinstance(r, dict) else r for r in data]
    return data


def _sniff_delim(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def _rows_to_records(rows: list[tuple]) -> list[dict]:
    rows = [r for r in rows if any(c is not None for c in r)]
    if not rows:
        return []
    header = _unique(str(h) if h is not None else f"column{i + 1}" for i, h in enumerate(rows[0]))
    return [{h: _plain(v) for h, v in zip(header, r)} for r in rows[1:]]


def _plain(v):
    return v.isoformat() if isinstance(v, (dt.date, dt.datetime, dt.time)) else v


def _records(data) -> list[dict]:
    """Coerce loaded data into a list of flat records for tabular output. Several tables (a
    workbook's sheets, a database's tables) give the first: one table holds one of them."""
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        data = lists[0] if lists and len(lists) == len(data) else [data]
    if not isinstance(data, list):
        raise ConversionError("Data must be a list of records to become a table")
    out = []
    columns, used = {}, set()
    for item in data:
        if isinstance(item, dict):
            out.append({k: _cell(v) for k, v in _flatten(item, columns, used).items()})
        else:
            out.append({"value": _cell(item)})
    return out


def _flatten(d: dict, columns=None, used=None) -> dict:
    # Share the path-to-column mapping across records, not just their dotted names.
    if columns is None:
        columns = {}
    if used is None:
        used = set()
    flat = {}

    def visit(obj, prefix="", path=()):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            parts = (*path, k)
            if isinstance(v, dict):
                visit(v, key, parts)
            else:
                if parts not in columns:
                    name, n = key, 1
                    while name in used:
                        n += 1
                        name = f"{key} {n}"
                    columns[parts] = name
                    used.add(name)
                flat[columns[parts]] = v

    visit(d)
    return flat


def _cell(v):
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return _plain(v)


def _drop_none(v):
    if isinstance(v, dict):
        return {str(k): _drop_none(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_drop_none(x) for x in v if x is not None]
    return v


def _too_big(v, low: int, high: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and not low <= v <= high


_EXCEL_EXACT = 10 ** 15  # a double keeps 15 significant digits: a longer whole number is rounded


def _rounds_in_excel(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and abs(v) >= _EXCEL_EXACT


def _fields(names) -> str:
    names = list(dict.fromkeys(names))
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def _bytes_to_base64(v, key: str, found: list, blobs: bool = False):
    """A property list's <data> value is bytes, and the other targets here are text, so bytes are written as
    base64 text, which keeps them exactly; the note names the fields. ``blobs``: SQLite holds bytes as they
    are in a cell of their own, so only those inside a list, which becomes one cell of JSON text, change."""
    if isinstance(v, dict):
        return {k: _bytes_to_base64(x, f"{key}.{k}" if key else str(k), found, blobs) for k, x in v.items()}
    if isinstance(v, list):
        return [_bytes_to_base64(x, key, found, blobs and not key) for x in v]
    if isinstance(v, (bytes, bytearray)) and not blobs:
        found.append(key or "value")
        return base64.b64encode(bytes(v)).decode("ascii")
    return v


def _plist_utc(v):
    """Plist dates are UTC, but plistlib returns them without a time zone."""
    if isinstance(v, dict):
        return {k: _plist_utc(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plist_utc(x) for x in v]
    if isinstance(v, dt.datetime):
        return v.replace(tzinfo=dt.UTC)
    return v


def _plist_ints(v, key: str, found: list):
    """A property list holds whole numbers from -2**63 to 2**64 - 1: larger ones become text."""
    if isinstance(v, dict):
        return {k: _plist_ints(x, f"{key}.{k}" if key else str(k), found) for k, x in v.items()}
    if isinstance(v, list):
        return [_plist_ints(x, key, found) for x in v]
    if _too_big(v, -(1 << 63), (1 << 64) - 1):
        found.append(key or "value")
        return str(v)
    return v


def _json_scalars(data):
    """Write dates and times as ISO text, and NaN and infinities as null with a note naming the fields."""
    missing: list[str] = []

    def visit(v, key):
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                # A YAML mapping can have a non-finite key. Keep its original JSON string name.
                if isinstance(k, float) and not math.isfinite(k):
                    k = json.dumps(k)
                out[k] = visit(x, f"{key}.{k}" if key else str(k))
            return out
        if isinstance(v, (list, tuple)):
            return [visit(x, key) for x in v]
        if isinstance(v, float) and not math.isfinite(v):
            missing.append(key or "value")
            return None
        return _plain(v)

    data = visit(data, "")
    if missing:
        note(f"NaN and infinities were written as null: {_fields(missing)}")
    return data


def dump(data, path: Path, fmt: str) -> None:
    if fmt != "plist":  # a property list holds bytes in <data>
        binary: list[str] = []
        data = _bytes_to_base64(data, "", binary, blobs=fmt == "sqlite")
        if binary:
            note(f"Binary data was written as base64 text: {_fields(binary)}")
    if fmt == "json":
        path.write_text(json.dumps(_json_scalars(data), indent=2, ensure_ascii=False, default=str, allow_nan=False)
                        + "\n", encoding="utf-8")
    elif fmt == "jsonl":
        if isinstance(data, dict):  # one record a line: several tables give the first, as for CSV
            lists = [v for v in data.values() if isinstance(v, list)]
            data = lists[0] if lists and len(lists) == len(data) else [data]
        items = data if isinstance(data, list) else [data]
        path.write_text("".join(json.dumps(i, ensure_ascii=False, default=str, allow_nan=False) + "\n"
                                for i in _json_scalars(items)), encoding="utf-8")
    elif fmt == "plist":
        big: list[str] = []
        tree = _plist_ints(_drop_none(json.loads(json.dumps(data, default=str))), "", big)
        if big:
            note(f"Whole numbers too large for a property list were stored as text: {_fields(big)}")
        with path.open("wb") as f:
            plistlib.dump(tree, f, sort_keys=False)
    elif fmt == "yaml":
        import yaml
        # quoted by YAML 1.1's rules and 1.2's together, so what it writes reads back as it went in
        path.write_text(yaml.dump(data, Dumper=_yaml12_dumper(),
                                  sort_keys=False, allow_unicode=True), encoding="utf-8")
    elif fmt == "toml":
        if not isinstance(data, dict):
            data = {"items": data}
        from ..tomlwrite import dumps
        path.write_text(dumps(_drop_none(data)), encoding="utf-8")
    elif fmt == "xml":
        if isinstance(data, dict) and len(data) == 1:
            (tag, val), = data.items()
        else:
            tag, val = "root", ({"item": data} if isinstance(data, list) else data)
        holder = ET.Element("_")
        _obj_to_xml(holder, tag, val)
        tree = ET.ElementTree(holder[0])
        ET.indent(tree)
        tree.write(path, encoding="utf-8", xml_declaration=True)
    elif fmt == "ini":
        if isinstance(data, list):  # table rows: one numbered section each
            data = {str(i): row for i, row in enumerate(_records(data), 1)}
        if not isinstance(data, dict):
            raise ConversionError("INI needs key/value sections")
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        loose ={k: v for k, v in data.items() if not isinstance(v, dict)}
        if loose:
            cp["DEFAULT"] = {k: _scalar(_cell(v)) for k, v in loose.items()}
        for sec, vals in data.items():
            if isinstance(vals, dict):
                cp[str(sec)] = {k: _scalar(_cell(v)) for k, v in _flatten(vals).items()}
        with path.open("w", encoding="utf-8") as f:
            cp.write(f)
    elif fmt in ("csv", "tsv"):
        recs = _records(data)
        fields = list(dict.fromkeys(k for r in recs for k in r))
        # Excel reads a CSV's accents right only with the BOM; TSV stays plain for scripts
        with path.open("w", newline="", encoding="utf-8-sig" if fmt == "csv" else "utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields, delimiter="\t" if fmt == "tsv" else ",")
            w.writeheader()
            w.writerows(recs)
    elif fmt == "xlsx":
        sheets = data if isinstance(data, dict) and data and all(isinstance(v, list) for v in data.values()) \
            and len(data) > 1 else {"Sheet1": data}
        tables = []
        for name, rows in zip(sheet_names(sheets), sheets.values()):
            recs = _records(rows)
            fields = list(dict.fromkeys(k for r in recs for k in r))
            wide = [k for k in fields if any(_rounds_in_excel(r.get(k)) for r in recs)]
            if wide:
                note(f"Whole numbers too large for Excel were stored as text: {_fields(wide)}")
            tables.append((name, [fields] + [[str(r.get(k)) if k in wide and _rounds_in_excel(r.get(k)) else r.get(k)
                                              for k in fields] for r in recs]))
        _xlsx_write(tables, path)
    elif fmt == "sqlite":
        _dump_sqlite(data, path)
    else:
        raise ConversionError(f"Can't write {fmt}")


# ---- .xlsx through officeport (no openpyxl) ----

_ELAPSED = re.compile(r"\[(?:h+|m+|s+)\]", re.IGNORECASE)  # a duration format, [h]:mm:ss


def _from_serial(x: float, date1904: bool = False):
    """A date's serial number as a datetime, or as a time of day when it is under a day (what a spreadsheet's
    reader hands over for a date or time cell)."""
    day, fraction = divmod(x, 1)
    diff = dt.timedelta(milliseconds=round(fraction * 86_400_000))
    if 0 <= x < 1 and diff.days == 0:
        mins, seconds = divmod(diff.seconds, 60)
        hours, mins = divmod(mins, 60)
        return dt.time(hours, mins, seconds, diff.microseconds)
    if date1904:
        epoch = dt.datetime(1904, 1, 1)  # noqa: DTZ001 - a spreadsheet's dates carry no time zone
    else:
        epoch = dt.datetime(1899, 12, 30)  # noqa: DTZ001
        if 0 < x < 60:
            day += 1  # Excel counts a 29 February 1900 that never was
    return epoch + dt.timedelta(days=day) + diff


def _xlsx_rows(path: Path) -> dict[str, list[tuple]]:
    """Each sheet's rows as tuples (empty cells None; numbers int or float; dates, times and durations as Python
    values; a formula's last stored result, or its text where the file stored none), the way a spreadsheet reader gives them."""
    from officeport import OfficeportError, sheet
    from officeport.sheet.model import datetime_to_serial, timedelta_to_days
    try:
        wb = sheet.read(path, "xlsx")
    except OfficeportError as exc:
        raise ConversionError(str(exc)) from None
    out, unsaved, worked_out = {}, 0, None
    for sh in wb.sheets:
        nrows, ncols = sh.extent()
        rows = []
        for r in range(nrows):
            cells = sh.rows.get(r) or {}
            row = []
            for c in range(ncols):
                cell = cells.get(c)
                v = None if cell is None else cell.value
                if v is None and cell is not None and cell.formula:  # written by a program, never worked out
                    if worked_out is None:
                        worked_out = _empty_results(path)
                    if (r, c) not in worked_out.get(sh.name, ()):
                        v, unsaved = f"={cell.formula}", unsaved + 1
                kind = None if cell is None else cell.kind
                if kind == "d":
                    v = _from_serial(datetime_to_serial(v, wb.date1904), wb.date1904)
                elif kind == "t" and not _ELAPSED.search(wb.styles[cell.style].numfmt.split(";")[0]):
                    v = _from_serial(timedelta_to_days(v), wb.date1904)  # a time of day (a duration keeps [h]:mm)
                row.append(v)
            rows.append(tuple(row))
        out[sh.name] = rows
    if unsaved == 1:
        note("1 formula had no saved result: its text is written instead")
    elif unsaved:
        note(f"{unsaved} formulas had no saved result: their text is written instead")
    return out


def _empty_results(path: Path) -> dict[str, set[tuple[int, int]]]:
    """Each sheet's cells whose formula was worked out and came to an empty text, =IF(A2="","",A2): Excel marks
    them as text (t="str") and saves nothing in them. A formula no spreadsheet worked out has no such mark."""
    import posixpath
    import zipfile
    from xml.etree.ElementTree import iterparse
    local = lambda name: name.rpartition("}")[2]
    get = lambda el, name: next((v for k, v in el.attrib.items() if local(k) == name), None)
    out = {}
    with zipfile.ZipFile(path) as z:
        names = {n.lower(): n for n in z.namelist()}

        def elements(part):
            with z.open(names[part.lower()]) as f:
                for _event, el in iterparse(f):
                    yield local(el.tag), el

        def targets(part, kind=None):
            folder, name = posixpath.split(part)
            return {get(el, "Id"): posixpath.normpath(posixpath.join("/", folder, get(el, "Target"))).lstrip("/")
                    for tag, el in elements(f"{folder}/_rels/{name}.rels".lstrip("/"))
                    if tag == "Relationship" and get(el, "TargetMode") != "External"
                    and (kind is None or get(el, "Type").endswith("/" + kind))}

        book = next(iter(targets("", "officeDocument").values()))
        sheets = targets(book)
        for name, part in [(get(el, "name"), sheets.get(get(el, "id"))) for tag, el in elements(book) if tag == "sheet"]:
            if part is None or part.lower() not in names:
                continue
            found = set()
            for tag, el in elements(part):
                if tag == "c" and get(el, "t") == "str" and (ref := re.fullmatch(r"([A-Z]+)(\d+)", get(el, "r") or "")):
                    c = 0
                    for letter in ref[1]:
                        c = c * 26 + ord(letter) - 64
                    r = int(ref[2])
                    if not any(local(x.tag) == "v" and x.text for x in el):
                        found.add((r - 1, c - 1))
                elif tag == "row":
                    el.clear()
            out[name] = found
    return out


_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xlsx_cell(v):
    """A record's value as a workbook cell, or None for no cell. Numbers keep 16 significant digits (as the
    spreadsheet formats do), NaN, infinity and "" leave the cell empty, a text is cut at the 32,767 characters a
    cell holds and may not hold control characters."""
    import math

    from officeport.sheet.model import Cell
    if v is None:
        return None
    if isinstance(v, bool):
        return Cell(v, "b")
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        s = format(v, ".16g")
        x = float(s) if any(ch in s for ch in ".eE") else int(s)
        return Cell(x if math.isfinite(x) else v, "n")  # (16 digits of the largest float round past it)
    if isinstance(v, bytes):
        v = str(v, "utf-8")
    if isinstance(v, str):
        v = v[:32767]
        if _ILLEGAL_XML.search(v):
            raise ValueError(f"{v} cannot be used in worksheets.")
        return Cell(v, "s") if v else None
    if isinstance(v, dt.timedelta):
        return Cell(v, "t", style=1)
    raise ValueError(f"Cannot convert {v!r} to Excel")


def _xlsx_write(tables: list[tuple[str, list[list]]], path: Path) -> None:
    """tables: (a sheet name from excel.sheet_names, rows of plain values: None, bool, int, float, str, a duration)."""
    from officeport import OfficeportError, sheet
    from officeport.sheet.model import Sheet, Style, Workbook
    wb = Workbook()
    wb.styles.append(Style(numfmt="[hh]:mm:ss"))  # style 1: a duration
    shown: dict[int, int] = {}  # decimals -> the style that shows them
    for name, rows in tables:
        sh = Sheet(name)
        for r, row in enumerate(rows):
            for c, v in enumerate(row):
                cell = _xlsx_cell(v)
                if isinstance(v, _Shown):
                    if v.decimals not in shown:
                        shown[v.decimals] = len(wb.styles)
                        wb.styles.append(Style(numfmt="0." + "0" * v.decimals))
                    cell.style = shown[v.decimals]
                if cell is not None:
                    sh.set(r, c, cell)
        wb.sheets.append(sh)
    try:
        sheet.write(wb, path, "xlsx")
    except OfficeportError as exc:
        raise ConversionError(str(exc)) from None


def _sql_type(values) -> str:
    kinds = set()
    needs_integer = False
    for v in values:
        if v is not None:
            kinds.add(type(v))
        # REAL converts even a bound integer to a double. NUMERIC lets SQLite
        # keep its exact 64-bit value next to fractional readings.
        if type(v) is int and float(v) != v:
            needs_integer = True
    if kinds and kinds <= {int, bool}:
        return "INTEGER"
    if kinds == {bytes}:
        return "BLOB"
    if kinds and kinds <= {int, float, bool}:
        return "NUMERIC" if needs_integer else "REAL"
    return "TEXT"


def _dump_sqlite(data, path: Path) -> None:
    """One table per list of records (a single list becomes the table "data")."""
    multi = isinstance(data, dict) and data and all(isinstance(v, list) for v in data.values())
    tables = data if multi else {"data": data}
    con = sqlite3.connect(path)
    try:
        for name, rows in tables.items():
            recs = _records(rows)
            cols = list(dict.fromkeys(k for r in recs for k in r)) or ["value"]
            quote = lambda s: '"{}"'.format(str(s).replace('"', '""'))
            # SQLite holds whole numbers from -2**63 to 2**63 - 1. A column with a larger one is
            # TEXT, so its digits come back unchanged (an INTEGER or REAL column would round them)
            big = [c for c in cols if any(_too_big(r.get(c), -(1 << 63), (1 << 63) - 1) for r in recs)]
            if big:
                note(f"Whole numbers too large for SQLite were stored as text: {_fields(big)}")
            defs = ", ".join(f"{quote(c)} {'TEXT' if c in big else _sql_type(r.get(c) for r in recs)}"
                             for c in cols)
            con.execute(f"CREATE TABLE {quote(name)} ({defs})")
            con.executemany(f"INSERT INTO {quote(name)} VALUES ({', '.join('?' * len(cols))})",
                            [[str(r[c]) if c in big and _too_big(r.get(c), -(1 << 63), (1 << 63) - 1)
                              else r.get(c) for c in cols] for r in recs])
        con.commit()
    finally:
        con.close()


def _notes(src: str, dst: str, opts: dict) -> list:
    if dst in ("toml", "plist") and src not in ("toml", "plist", "ini", "csv", "tsv"):
        return [loss(f"{dst.upper()} has no empty (null) values: they are left out", weight=0)]
    return []


@converter(inputs=TREE | TABLE, outputs=TREE | TABLE, notes=_notes)
def data_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    data = load(src, src_fmt)
    if src_fmt == "plist" and dst_fmt in ("json", "jsonl", "yaml"):
        data = _plist_utc(data)
    if src_fmt in ("csv", "tsv") and dst_fmt == "xlsx":
        data = _numbers(data)
    dump(data, dst, dst_fmt)
