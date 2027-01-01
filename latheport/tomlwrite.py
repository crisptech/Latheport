"""A small TOML 1.0 writer (dict in, text out), written from the specification. Plain values come
first in each table, then sub-tables, then arrays of tables; anything TOML can't hold (None, bytes,
sets, other objects) raises TypeError."""

import datetime as dt
import math
import re
from collections.abc import Mapping
from functools import lru_cache

_BARE = re.compile(r"[A-Za-z0-9_-]+\Z")
_ESCAPES = {"\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r", '"': '\\"', "\\": "\\\\"}
_NEEDS_ESCAPE = re.compile('[\\x00-\\x1f"\\\\\\x7f]')
_needs_escape = _NEEDS_ESCAPE.search


def _escape_char(m: "re.Match") -> str:
    c = m.group()
    return _ESCAPES.get(c) or f"\\u{ord(c):04x}"


def _string(s: str) -> str:
    if _needs_escape(s) is None:
        return '"' + s + '"'
    return '"' + _NEEDS_ESCAPE.sub(_escape_char, s) + '"'


@lru_cache(maxsize=2048)
def _key(k) -> str:
    if not isinstance(k, str):
        raise TypeError(f"TOML keys must be strings, not {type(k).__name__}")
    return k if _BARE.match(k) else _string(k)


def _float(f: float) -> str:
    if f - f != 0:  # nan or inf
        if math.isnan(f):
            return "nan"
        return "inf" if f > 0 else "-inf"
    return repr(float(f))


def _bool(v: bool) -> str:
    return "true" if v else "false"


# The text writer for each exact scalar type; subclasses and dates take the slower _scalar path.
_FAST = {str: _string, bool: _bool, int: int.__repr__, float: _float}
_fast = _FAST.get


def _scalar(v) -> str | None:
    """The TOML text of a non-container value, or None when v is a container."""
    if isinstance(v, str):
        return _string(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(int(v))
    if isinstance(v, float):
        return _float(v)
    if isinstance(v, dt.datetime):
        return v.isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, dt.time):
        if v.tzinfo is not None:
            raise TypeError("TOML times can't carry a time zone")
        return v.isoformat()
    if isinstance(v, (Mapping, list, tuple)):
        return None
    raise TypeError(f"Can't write a {type(v).__name__} value to TOML")


def _inline(v) -> str:
    f = _fast(type(v))
    if f is not None:
        return f(v)
    s = _scalar(v)
    if s is not None:
        return s
    if isinstance(v, Mapping):
        return "{" + ", ".join([f"{_key(k)} = {_inline(x)}" for k, x in v.items()]) + "}"
    return "[" + ", ".join([_inline(x) for x in v]) + "]"


def _ilen(v, memo: dict) -> int:
    """len(_inline(v)) without building the text; memo (id -> (container, length), one per dumps call) keeps
    deep chains from being measured twice."""
    f = _fast(type(v))
    if f is not None:
        return len(f(v))
    s = _scalar(v)
    if s is not None:
        return len(s)
    hit = memo.get(id(v))
    if hit is not None:
        return hit[1]
    n = 2
    if isinstance(v, Mapping):
        for k, x in v.items():
            n += len(_key(k)) + 5 + _ilen(x, memo)  # key, " = ", and ", " between entries
    else:
        for x in v:
            n += 2 + _ilen(x, memo)
    if v:
        n -= 2
    memo[id(v)] = (v, n)  # keeping v alive keeps its id from being reused
    return n


# An array of tables stays [[headers]] unless writing the items inline is clearly shorter (long header
# paths repeat once per item, so deep chains of one-item lists are far smaller inline).
_AOT_SLACK = 1.15


def _aot_plan(name: str, v, memo: dict):
    """None when v is not a non-empty list of mappings. Otherwise (pays, rows): pays is True when [[name]]
    headers are not clearly longer than the inline array, and rows holds each item's "key = value" lines
    when every item has only plain values (the lines serve both forms), else None. Costs one pass."""
    head = len(name) + 6  # [[name]] and its newline, plus the blank line before it
    aot = 0
    inline = 6
    rows: list | None = []
    for item in v:
        if type(item) is not dict and not isinstance(item, Mapping):
            return None
        lines = []
        if rows is not None:
            for k, x in item.items():
                f = _fast(type(x))
                if f is None:
                    rows = None
                    break
                lines.append(_key(k) + " = " + f(x))
        if rows is not None:
            rows.append(lines)
            size = sum(map(len, lines))
            count = len(lines)
            aot += head + size + count
            inline += (size + 2 * count if count else 2) + 4
            continue
        size = 0
        count = 0
        for k, x in item.items():
            size += len(_key(k)) + 3 + _ilen(x, memo)
            count += 1
        aot += head + size + count
        inline += (size + 2 * count if count else 2) + 4
    return aot <= inline * _AOT_SLACK, rows


def _table(out: list, memo: dict, name: str, table: Mapping, array: bool = False) -> None:
    plain, tables, arrays = [], [], []
    for k, v in table.items():
        kt = _key(k)
        f = _fast(type(v))
        if f is not None:
            plain.append(f"{kt} = {f(v)}")
        elif isinstance(v, Mapping):
            tables.append((kt, v))
        elif isinstance(v, (list, tuple)) and v:
            plan = _aot_plan(f"{name}.{kt}" if name else kt, v, memo)
            if plan is None:
                plain.append(f"{kt} = {_inline(v)}")
            elif plan[0]:
                arrays.append((kt, v, plan[1]))
            else:
                plain.append(f"{kt} = [")
                plain.extend(["  " + _inline(x) + "," for x in v])
                plain.append("]")
        else:
            plain.append(f"{kt} = {_inline(v)}")
    if name and (array or plain or not (tables or arrays)):  # a header with only sub-tables is implied
        if out and out[-1]:
            out.append("")
        out.append(f"[[{name}]]" if array else f"[{name}]")
    out.extend(plain)
    for kt, v in tables:
        _table(out, memo, f"{name}.{kt}" if name else kt, v)
    for kt, v, rows in arrays:
        sub = f"{name}.{kt}" if name else kt
        if rows is not None:
            header = f"[[{sub}]]"
            for lines in rows:
                if out and out[-1]:
                    out.append("")
                out.append(header)
                out.extend(lines)
        else:
            for item in v:
                _table(out, memo, sub, item, True)


def dumps(obj: Mapping) -> str:
    """The TOML text of a dict (nested dicts become tables, lists of dicts arrays of tables)."""
    if not isinstance(obj, Mapping):
        raise TypeError(f"TOML needs a dict at the top, not {type(obj).__name__}")
    out: list = []
    _table(out, {}, "", obj)
    return "\n".join(out).lstrip("\n") + "\n" if out else ""
