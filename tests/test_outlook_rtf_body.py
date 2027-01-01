"""An Outlook .msg whose formatted body is only in PR_RTF_COMPRESSED (issue #7).

The stream is decompressed as [MS-OXRTFCP] describes, and the HTML it can wrap is read out as [MS-OXRTFEX]
does. The two examples in [MS-OXRTFCP] section 3 are the decompressor's own test vectors.
"""

import struct

import pytest
from packport import cfb

from latheport.converters.email import (
    RTF_DICTIONARY,
    _html_in_rtf,
    _rtf_crc,
    _unpack_rtf,
    mail_convert,
)

# [MS-OXRTFCP] 3.1.1 and 3.1.2, byte for byte, with the output they give
SPEC_EXAMPLE_ONE = bytes.fromhex(
    "2d0000002b0000004c5a4675f1c5c7a7"
    "03000a007263706731323542320af320"
    "68656c090020627705b06c647d0a800f"
    "a0"
)
SPEC_EXAMPLE_ONE_OUTPUT = b"{\\rtf1\\ansi\\ansicpg1252\\pard hello world}\r\n"

SPEC_EXAMPLE_TWO = bytes.fromhex(
    "1a0000001c0000004c5a4675e2d44b51"
    "410004205758595a0d6e7d010eb0"
)
SPEC_EXAMPLE_TWO_OUTPUT = b"{\\rtf1 WXYZWXYZWXYZWXYZWXYZ}"


def _lzfu(rtf: bytes) -> bytes:
    """A compressed RTF stream that writes every byte as a literal, as a writer may (section 2.3.3.2).

    Enough to test the reader without a second copy of the compressor here: each run holds eight literal
    tokens, then a run of its own holds the reference that ends the data.
    """
    contents = bytearray()
    for start in range(0, len(rtf), 8):
        contents.append(0x00)  # eight literal tokens
        contents.extend(rtf[start:start + 8])
    written = (len(RTF_DICTIONARY) + len(rtf)) % 4096
    contents.append(0x01)  # a reference token, alone in its run
    contents.extend(((written << 4) | 0).to_bytes(2, "big"))  # ... at the write offset: that is all
    header = struct.pack("<II", len(contents) + 12, len(rtf)) + b"LZFu" + struct.pack("<I", _rtf_crc(contents))
    return header + bytes(contents)


def test_spec_example_one_decompresses_byte_for_byte():
    assert _unpack_rtf(SPEC_EXAMPLE_ONE) == SPEC_EXAMPLE_ONE_OUTPUT


def test_spec_example_two_reads_past_the_write_position():
    assert _unpack_rtf(SPEC_EXAMPLE_TWO) == SPEC_EXAMPLE_TWO_OUTPUT


def test_a_stored_stream_is_copied_as_it_is():
    # COMPTYPE "MELA": the contents are the RTF itself and the CRC field is not checked (2.2.3.1)
    payload = SPEC_EXAMPLE_ONE_OUTPUT
    stored = struct.pack("<II", len(payload) + 12, len(payload)) + b"MELA" + struct.pack("<I", 0)
    assert _unpack_rtf(stored + payload) == payload


def test_a_bad_crc_is_refused():
    damaged = bytearray(SPEC_EXAMPLE_ONE)
    damaged[0x11] ^= 0xFF  # a contents byte no longer matches the CRC in the header
    assert _unpack_rtf(bytes(damaged)) is None


def test_a_header_that_claims_more_than_the_limit_is_refused():
    huge = struct.pack("<II", 0x100, 512 << 20) + b"LZFu" + struct.pack("<I", 0)
    assert _unpack_rtf(huge + bytes(0x100)) is None


def test_a_truncated_stream_is_refused():
    assert _unpack_rtf(SPEC_EXAMPLE_ONE[:-1]) is None
    assert _unpack_rtf(b"\x2d\x00") is None


def test_an_unknown_compression_type_is_refused():
    unknown = bytearray(SPEC_EXAMPLE_ONE)
    unknown[8:12] = b"XXXX"
    assert _unpack_rtf(bytes(unknown)) is None


def test_html_wrapped_in_rtf_is_read_out():
    rtf = (rb"{\rtf1\ansi\ansicpg1252\fromhtml1 \deff0"
           rb"{\fonttbl{\f0\fswiss Arial;}}{\colortbl\red0\green0\blue0;}"
           rb"{\*\htmltag <html><body>}{\*\htmltag <p>}"
           rb"{\htmlrtf \f0 \htmlrtf0 Hello }{\*\htmltag <b>}{\htmlrtf \b \htmlrtf0 big}"
           rb"{\*\htmltag </b>}{\htmlrtf \b0 \htmlrtf0  world}"
           rb"{\*\htmltag </p>}{\*\htmltag </body></html>}}")
    assert _html_in_rtf(rtf) == "<html><body><p>Hello <b>big</b> world</p></body></html>"


def test_escaping_and_code_page_of_the_text():
    # \'hh bytes are read in the \ansicpg the header names; \uN is a character on its own
    rtf = (rb"{\rtf1\ansi\ansicpg1251\fromhtml1 {\*\htmltag <p>}"
           rb"\'cf\'f0\'e8\'e2\'e5\'f2 \u8364?{\*\htmltag </p>}}")
    assert _html_in_rtf(rtf) == "<p>Привет €</p>"


def test_a_plain_text_body_wraps_no_html():
    assert _html_in_rtf(rb"{\rtf1\ansi\fromtext1 plain \par text}") is None


class _Message:
    """What packport.cfb.CompoundFile gives for a .msg holding these streams (name -> bytes)."""

    def __init__(self, held: dict[str, bytes]):
        self.held = held

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def is_stream(self, name: str) -> bool:
        return name in self.held

    def read(self, name: str) -> bytes:
        return self.held[name]

    def streams(self) -> list[list[str]]:
        return [name.split("/") for name in self.held]


def _holds(monkeypatch, streams: dict[str, bytes]) -> None:
    monkeypatch.setattr(cfb, "is_cfb", lambda source: True)
    monkeypatch.setattr(cfb, "CompoundFile", lambda source: _Message(streams))


@pytest.mark.parametrize("fmt", ["html", "txt"])
def test_a_message_whose_body_is_only_in_compressed_rtf(tmp_path, monkeypatch, fmt):
    body = (rb"{\rtf1\ansi\ansicpg1252\fromhtml1 \deff0"
            rb"{\fonttbl{\f0\fswiss Arial;}}"
            rb"{\*\htmltag <html><body><p>}{\htmlrtf \f0 \htmlrtf0 Dear reader}"
            rb"{\*\htmltag <b>}{\htmlrtf \b \htmlrtf0  bold part}{\*\htmltag </b>}"
            rb"{\*\htmltag </p></body></html>}}")
    streams = {
        "__substg1.0_0037001F": "Formatted only\0".encode("utf-16-le"),
        "__substg1.0_0C1A001F": "Sender\0".encode("utf-16-le"),
        "__substg1.0_10090102": _lzfu(body),  # PR_RTF_COMPRESSED, with no PR_HTML beside it
    }
    _holds(monkeypatch, streams)
    src, dst = tmp_path / "message.msg", tmp_path / f"message.{fmt}"
    src.write_bytes(b"")
    mail_convert(src, dst, "msg", fmt)
    result = dst.read_text(encoding="utf-8")
    assert "Dear reader" in result
    if fmt == "html":
        assert "<b>" in result and "</b>" in result  # the formatting the RTF held
        assert "bold part" in result
    else:
        assert "bold part" in result


def test_a_plain_rtf_body_leaves_the_plain_text_as_it_was(tmp_path, monkeypatch):
    streams = {
        "__substg1.0_0037001F": "Plain\0".encode("utf-16-le"),
        "__substg1.0_1000001F": "the plain body\0".encode("utf-16-le"),
        "__substg1.0_10090102": _lzfu(rb"{\rtf1\ansi\fromtext1 the plain body\par}"),
    }
    _holds(monkeypatch, streams)
    src, dst = tmp_path / "message.msg", tmp_path / "message.html"
    src.write_bytes(b"")
    mail_convert(src, dst, "msg", "html")
    result = dst.read_text(encoding="utf-8")
    assert "the plain body" in result
    assert "pre" in result  # still the plain-text body, not HTML read from RTF


def test_a_damaged_rtf_stream_falls_back_to_the_plain_text(tmp_path, monkeypatch):
    broken = bytearray(_lzfu(rb"{\rtf1\ansi\fromhtml1 {\*\htmltag <p>}x{\*\htmltag </p>}}"))
    broken[0x14] ^= 0xFF  # a contents byte, so the CRC no longer matches
    streams = {
        "__substg1.0_1000001F": "kept\0".encode("utf-16-le"),
        "__substg1.0_10090102": bytes(broken),
    }
    _holds(monkeypatch, streams)
    src, dst = tmp_path / "message.msg", tmp_path / "message.html"
    src.write_bytes(b"")
    mail_convert(src, dst, "msg", "html")  # no ConversionError: the message still converts
    assert "kept" in dst.read_text(encoding="utf-8")


def _wrapped(body: bytes, head: bytes = b"") -> str | None:
    return _html_in_rtf(rb"{\rtf1\ansi\ansicpg1252\fromhtml1 \deff0" + head + b"\\uc1 " + body + b"}")


def test_a_links_words_are_kept():
    """Outlook puts them in a field's result; the field's instruction is not text."""
    assert _wrapped(rb'{\*\htmltag84 <a href="https://example.com">}\htmlrtf {\field{\*\fldinst{HYPERLINK "x"}}'
                    rb'{\fldrslt\cf1\ul \htmlrtf0 our page\htmlrtf }\htmlrtf0 \htmlrtf }\htmlrtf0 {\*\htmltag92 </a>}'
                    ) == '<a href="https://example.com">our page</a>'


def test_control_words_inside_a_tag_are_characters():
    assert _wrapped(rb'{\*\htmltag <p\par\tab title="\ldblquote a\emdash b\rdblquote \~\u233?\'e9\b">}x') == (
        '<p\r\n\ttitle="\u201ca\u2014b\u201d\xa0\xe9\xe9">x')


def test_character_words_and_symbols_in_the_text():
    assert _wrapped(rb"it\rquote s \bullet  1\endash 2\_\line end") == "it\u2019s \u2022 1\u20132\xad\r\nend"


def test_characters_past_ffff_come_as_two_halves_and_a_lone_half_does_no_harm():
    assert _wrapped(rb"\u-10179?\u-8704? \u128512? \u-10179?") == "\U0001f600 \uf600 \ufffd"


def test_bytes_are_read_in_their_fonts_code_page():
    fonts = rb"{\fonttbl{\f0\fswiss Arial;}{\f1\fnil\fcharset128 MS Gothic;}{\f2\fcharset204 Arial;}{\f3\fcharset99 X;}}"
    japanese, russian = "\u65e5\u672c\u8a9e\u8868".encode("cp932"), "\u041f\u0440".encode("cp1251")
    escaped = lambda raw: b"".join(b"\\'%02x" % b if b > 127 else b"\\" + bytes([b]) if b in b"\\{}" else bytes([b]) for b in raw)
    assert _wrapped(rb"\htmlrtf\f1\htmlrtf0 " + escaped(japanese) + rb"{\f2 " + escaped(russian) + rb"}\f3\'e9\f0\'e9"
                    + rb"{\*\htmltag <i>\'e9}", fonts) == "\u65e5\u672c\u8a9e\u8868\u041f\u0440\xe9\xe9<i>\xe9"


def test_an_unknown_code_page_reads_as_windows_western():
    assert _html_in_rtf(rb"{\rtf1\ansi\ansicpg99999\fromhtml1 caf\'e9}") == "caf\xe9"


def test_what_stands_in_for_a_character_is_left_out():
    assert _wrapped(rb"{\uc2\u26085\'93\'fa}\u233?!{\uc0\u233}!\bin4 {{{{.") == "\u65e5\xe9!\xe9!."


def test_the_specifications_own_example():
    """MS-OXRTFEX 3.1, its first lines: text that is only for RTF readers is not in the HTML."""
    assert _wrapped(rb'{\*\htmltag <p>}{\htmlrtf \f1 \htmlrtf0 A {\*\htmltag &nbsp;}\htmlrtf \'a0\htmlrtf0 \{\}\\'
                    rb'{\*\htmltag <br>\par}\htmlrtf\line\htmlrtf0 {\*\mhtmltag <img src="file:x">}b}') == (
        "<p>A &nbsp;{}\\<br>\r\nb")
