"""Code coloured by language, for the Markdown page: a small lexer of our own for the common languages (one regular
expression per language, so a block is coloured in one pass, in time that grows with its length).

tokens(code, lang) gives (kind, text) pieces that join back into the code exactly; kinds are "" (plain), "keyword",
"string", "comment", "number", "constant", "function", "type", "tag", "attr", "variable", "property", "inserted" and "deleted".
Languages: Python, JavaScript, TypeScript, JSON, HTML/XML, CSS, C, C++, C#, Java, Kotlin, Ruby, Rust, Go, shell,
PowerShell, SQL, YAML, INI/TOML, Markdown and diff; any other shows uncoloured.
to_html(code, lang, colours) writes them as <span style="color:..."> with the text escaped."""

from __future__ import annotations

import html
import re

_ALIASES = {"py": "python", "python3": "python", "js": "javascript", "jsx": "javascript", "mjs": "javascript",
            "ts": "typescript", "tsx": "typescript", "rs": "rust", "h": "c", "c++": "cpp", "cc": "cpp", "hpp": "cpp",
            "cxx": "cpp", "golang": "go", "sh": "bash", "shell": "bash", "zsh": "bash", "console": "bash",
            "yml": "yaml", "htm": "html", "xml": "html", "svg": "html", "jsonc": "json", "cs": "csharp",
            "c#": "csharp", "kt": "kotlin", "ps1": "powershell", "pwsh": "powershell", "rb": "ruby", "toml": "ini", "md": "markdown", "patch": "diff", "jsonl": "json"}

_C_LIKE = ("if else for while do switch case default break continue return goto sizeof typedef struct union enum "
           "static const extern volatile register inline")
_KEYWORDS = {
    "python": "False None True and as assert async await break class continue def del elif else except finally for "
              "from global if import in is lambda nonlocal not or pass raise return try while with yield match case",
    "javascript": "await break case catch class const continue debugger default delete do else export extends finally "
                  "for function if import in instanceof let new of return static super switch this throw try typeof "
                  "var void while with yield async from as get set",
    "typescript": "await break case catch class const continue debugger default delete do else export extends finally "
                  "for function if import in instanceof let new of return static super switch this throw try typeof "
                  "var void while with yield async from as interface type enum implements private public protected "
                  "readonly declare namespace abstract keyof is",
    "rust": "as async await break const continue crate dyn else enum extern fn for if impl in let loop match mod move "
            "mut pub ref return self Self static struct super trait type unsafe use where while",
    "c": _C_LIKE + " auto signed unsigned",
    "cpp": _C_LIKE + " class public private protected virtual override template typename namespace using new delete "
                     "this throw try catch operator friend explicit constexpr nullptr noexcept auto",
    "java": "abstract assert break case catch class continue default do else enum extends final finally for if "
            "implements import instanceof interface native new package private protected public return static "
            "super switch synchronized this throw throws transient try volatile while var record",
    "csharp": "abstract as base break case catch class const continue default delegate do else enum event explicit "
              "extern finally fixed for foreach goto if implicit in interface internal is lock namespace new "
              "operator out override params private protected public readonly ref return sealed sizeof static "
              "struct switch this throw try typeof unchecked unsafe using virtual volatile while var async await",
    "go": "break case chan const continue default defer else fallthrough for func go goto if import interface map "
          "package range return select struct switch type var",
    "kotlin": "as break class continue do else for fun if in interface is object package return super this throw "
              "try typealias val var when while import private public internal override data",
    "ruby": "alias and begin break case class def do else elsif end ensure for if in module next not or redo "
            "rescue retry return self super then unless until when while yield require",
    "bash": "if then else elif fi for while until do done case esac in function return exit local export set "
            "unset readonly shift source alias echo cd",
    "powershell": "begin break catch continue data do dynamicparam else elseif end exit filter finally for foreach "
                  "from function if in param process return switch throw trap try until while",
    "sql": "select from where group by having order asc desc insert into values update set delete create table "
           "drop alter add primary key foreign references join inner left right outer full on as and or not "
           "null is in like between union all distinct limit offset case when then else end exists index view "
           "with returning default unique check",
}
_CONSTANTS = {
    "python": "self cls", "javascript": "true false null undefined NaN Infinity",
    "typescript": "true false null undefined", "rust": "true false None Some Ok Err",
    "c": "NULL true false", "cpp": "true false NULL", "java": "true false null", "csharp": "true false null",
    "go": "true false nil iota", "kotlin": "true false null", "ruby": "true false nil",
    "bash": "true false", "powershell": "$true $false $null", "sql": "true false",
}
_TYPES = {
    "python": "int float str bool list dict set tuple bytes object type",
    "typescript": "string number boolean any unknown never void object Promise Array Record",
    "rust": "i8 i16 i32 i64 i128 isize u8 u16 u32 u64 u128 usize f32 f64 bool char str String Vec Option Result Box HashMap",
    "c": "void char short int long float double size_t",
    "cpp": "void char short int long float double bool size_t std string vector",
    "java": "void boolean byte char short int long float double String Object",
    "csharp": "void bool byte char decimal double float int long object sbyte short string uint ulong ushort",
    "go": "bool byte complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string uint uint8 "
          "uint16 uint32 uint64 uintptr",
    "kotlin": "Int Long String Boolean Double Float Unit Any",
    "sql": "int integer bigint varchar char text date timestamp boolean decimal numeric float",
}

_NUM = r"(?P<number>\b(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?)[a-zA-Z]*\b)"
_DQ = r'"(?:[^"\\\n]|\\.)*"?'
_SQ = r"'(?:[^'\\\n]|\\.)*'?"
_BT = r"`(?:[^`\\]|\\.)*`?"
_IDENT = r"(?P<ident>[A-Za-z_$][\w$]*)(?P<call>\s*\()?"
_SLASH = r"(?P<comment>//[^\n]*|/\*[\s\S]*?(?:\*/|$))"


def _lexer(comment: str, strings: str, extra: str = "") -> re.Pattern:
    parts = [comment, f"(?P<string>{strings})", extra, _NUM, _IDENT]
    return re.compile("|".join(p for p in parts if p))


_LEXERS = {
    "python": _lexer(r"(?P<comment>#[^\n]*)",
                     r'[rRbBuUfF]{0,2}(?:"""[\s\S]*?(?:"""|$)|\'\'\'[\s\S]*?(?:\'\'\'|$)|' + _DQ + "|" + _SQ + ")",
                     r"(?P<attr>@[\w.]+)"),
    "javascript": _lexer(_SLASH, f"{_DQ}|{_SQ}|{_BT}"),
    "typescript": _lexer(_SLASH, f"{_DQ}|{_SQ}|{_BT}"),
    "rust": _lexer(_SLASH, f"b?{_DQ}|'(?:[^'\\\\\\n]|\\\\.)'", r"(?P<attr>#!?\[[^\]\n]*\]|\b\w+!)"),
    "c": _lexer(_SLASH, f"{_DQ}|{_SQ}", r"(?P<attr>^\s*#\s*\w+)"),
    "cpp": _lexer(_SLASH, f"{_DQ}|{_SQ}", r"(?P<attr>^\s*#\s*\w+)"),
    "java": _lexer(_SLASH, f"{_DQ}|{_SQ}", r"(?P<attr>@\w+)"),
    "csharp": _lexer(_SLASH, f"@?{_DQ}|{_SQ}", r"(?P<attr>^\s*#\s*\w+)"),
    "go": _lexer(_SLASH, f"{_DQ}|{_SQ}|{_BT}"),
    "kotlin": _lexer(_SLASH, f"{_DQ}|{_SQ}", r"(?P<attr>@\w+)"),
    "ruby": _lexer(r"(?P<comment>#[^\n]*)", f"{_DQ}|{_SQ}", r"(?P<variable>[@$:][A-Za-z_]\w*)"),
    "bash": _lexer(r"(?P<comment>(?<![\w$])#[^\n]*)", f"{_DQ}|{_SQ}", r"(?P<variable>\$\{[^}\n]*\}?|\$\w+|\$[@#?$!*-])"),
    "powershell": _lexer(r"(?P<comment>#[^\n]*|<#[\s\S]*?(?:#>|$))", f"{_DQ}|{_SQ}", r"(?P<variable>\$[\w:]+)"),
    "sql": _lexer(r"(?P<comment>--[^\n]*|/\*[\s\S]*?(?:\*/|$))", f"{_SQ}|{_DQ}"),
}
_FLAGS_CI = {"sql"}

_JSON = re.compile(r'(?P<property>"(?:[^"\\\n]|\\.)*"(?=\s*:))|(?P<string>"(?:[^"\\\n]|\\.)*"?)|'
                   r"(?P<number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|(?P<constant>\b(?:true|false|null)\b)|"
                   r"(?P<comment>//[^\n]*|/\*[\s\S]*?(?:\*/|$))")
_YAML = re.compile(r"(?P<comment>(?:^|(?<=\s))#[^\n]*)|(?P<property>^[ \t]*(?:- )?[\w.\-\"' ]+?(?=:(?:\s|$)))|"
                   rf"(?P<string>{_DQ}|{_SQ})|(?P<constant>\b(?:true|false|null|yes|no|on|off)\b|~)|"
                   r"(?P<number>(?<![\w.])-?\d+(?:\.\d+)?\b)|(?P<keyword>^---$|^\.\.\.$)", re.MULTILINE)
_INI = re.compile(r"(?P<comment>(?:^|(?<=\s))[#;][^\n]*)|(?P<type>^\s*\[[^\]\n]*\])|(?P<property>^[ \t]*[\w.\-]+(?=\s*=))|"
                  rf"(?P<string>{_DQ}|{_SQ})|(?P<constant>\b(?:true|false)\b)|(?P<number>(?<![\w.])-?\d+(?:\.\d+)?\b)",
                  re.MULTILINE)
_HTML = re.compile(r"(?P<comment><!--[\s\S]*?(?:-->|$))|(?P<keyword><!\w[^>]*>)|"
                   r"(?P<tagopen></?)(?P<tag>[A-Za-z][\w:-]*)|(?P<attr>(?<=\s)[A-Za-z_:][\w:.-]*(?==))|"
                   rf"(?P<string>{_DQ}|{_SQ})|(?P<entity>&#?\w+;)")
_CSS = re.compile(r"(?P<comment>/\*[\s\S]*?(?:\*/|$))|" rf"(?P<string>{_DQ}|{_SQ})|"
                  r"(?P<keyword>@[\w-]+|!important)|(?P<property>[\w-]+(?=\s*:[^{}\n]*[;}\n]))|"
                  r"(?P<number>#[0-9a-fA-F]{3,8}\b|-?\d*\.?\d+(?:px|em|rem|%|vh|vw|s|ms|pt|deg)?\b)|"
                  r"(?P<tag>[.#]?[A-Za-z_][\w-]*(?=[^{};]*\{))")
_DIFF = re.compile(r"(?P<comment>^(?:diff |index |---|\+\+\+)[^\n]*)|(?P<attr>^@@[^\n]*)|(?P<inserted>^\+[^\n]*)|"
                   r"(?P<deleted>^-[^\n]*)", re.MULTILINE)
_MARKDOWN = re.compile(r"(?P<keyword>^ {0,3}#{1,6}(?=\s)[^\n]*)|(?P<string>^ {0,3}(?:```|~~~)[^\n]*|`[^`\n]+`)|"
                       r"(?P<comment>^ {0,3}>[^\n]*)|(?P<variable>^\s*(?:[-*+]|\d+[.)])(?=\s))|"
                       r"(?P<function>!?\[[^\]\n]*\]\([^)\n]*\))|(?P<type>\*\*[^*\n]+\*\*|__[^_\n]+__)",
                       re.MULTILINE)
_SPECIAL = {"json": _JSON, "yaml": _YAML, "ini": _INI, "html": _HTML, "css": _CSS, "diff": _DIFF,
            "markdown": _MARKDOWN}

_WORDS = {lang: frozenset(ws.split()) for lang, ws in _KEYWORDS.items()}
_CONST = {lang: frozenset(ws.split()) for lang, ws in _CONSTANTS.items()}
_TYPEW = {lang: frozenset(ws.split()) for lang, ws in _TYPES.items()}
for _lang in _FLAGS_CI:
    _WORDS[_lang] = frozenset(w.lower() for w in _WORDS[_lang])
    _TYPEW[_lang] = frozenset(w.lower() for w in _TYPEW[_lang])


def language(name: str) -> str | None:
    """The lexer's name for a fence's language word ("py", "Python", "js"...), or None if it has none."""
    name = (name or "").strip().lower()
    name = _ALIASES.get(name, name)
    return name if name in _LEXERS or name in _SPECIAL else None


def tokens(code: str, lang: str | None) -> list[tuple[str, str]]:
    lang = language(lang or "")
    if lang is None:
        return [("", code)] if code else []
    out: list[tuple[str, str]] = []
    pos = 0

    def put(kind: str, text: str) -> None:
        if text:
            if out and out[-1][0] == kind:
                out[-1] = (kind, out[-1][1] + text)
            else:
                out.append((kind, text))

    if lang in _SPECIAL:
        for m in _SPECIAL[lang].finditer(code):
            put("", code[pos:m.start()])
            kind = m.lastgroup
            if kind == "tag" and m.groupdict().get("tagopen") is not None:
                put("", m.group("tagopen"))
                put("tag", m.group("tag"))
            else:
                put({"entity": "constant"}.get(kind, kind), m.group())
            pos = m.end()
        put("", code[pos:])
        return out

    ci = lang in _FLAGS_CI
    words, consts, types = _WORDS.get(lang, frozenset()), _CONST.get(lang, frozenset()), _TYPEW.get(lang, frozenset())
    for m in _LEXERS[lang].finditer(code):
        put("", code[pos:m.start()])
        kind = m.lastgroup
        if kind in ("ident", "call"):
            word = m.group("ident")
            key = word.lower() if ci else word
            if key in words:
                kind = "keyword"
            elif key in consts:
                kind = "constant"
            elif key in types:
                kind = "type"
            elif m.group("call"):
                kind = "function"
            else:
                kind = ""
            put(kind, word)
            put("", m.group("call") or "")
        else:
            put(kind, m.group())
        pos = m.end()
    put("", code[pos:])
    return out


LIGHT = {"keyword": "#cf222e", "string": "#0a3069", "comment": "#6e7781", "number": "#0550ae", "constant": "#0550ae",
         "function": "#8250df", "type": "#953800", "tag": "#116329", "attr": "#0550ae", "variable": "#953800",
         "property": "#0550ae", "inserted": "#116329", "deleted": "#82071e"}
DARK = {"keyword": "#ff7b72", "string": "#a5d6ff", "comment": "#8b949e", "number": "#79c0ff", "constant": "#79c0ff",
        "function": "#d2a8ff", "type": "#ffa657", "tag": "#7ee787", "attr": "#79c0ff", "variable": "#ffa657",
        "property": "#79c0ff", "inserted": "#aff5b4", "deleted": "#ffdcd7"}


def to_html(code: str, lang: str | None, colours: dict[str, str]) -> str:
    parts = []
    for kind, text in tokens(code, lang):
        t = html.escape(text, quote=False)
        colour = colours.get(kind)
        parts.append(f'<span style="color:{colour}">{t}</span>' if colour else t)
    return "".join(parts)
