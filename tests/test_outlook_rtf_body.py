"""An Outlook .msg whose formatted body is only in PR_RTF_COMPRESSED (issue #7).

The stream is decompressed as [MS-OXRTFCP] describes, and the HTML it can wrap is read out as [MS-OXRTFEX]
does. The two examples in [MS-OXRTFCP] section 3 are the decompressor's own test vectors.
"""

import struct

import pytest

from latheport.converters.email import (
    RTF_DICTIONARY,
    _deencapsulate_rtf,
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
    assert _deencapsulate_rtf(rtf) == "<html><body><p>Hello <b>big</b> world</p></body></html>"


def test_escaping_and_code_page_of_the_text():
    # \'hh bytes are read in the \ansicpg the header names; \uN is a character on its own
    rtf = (rb"{\rtf1\ansi\ansicpg1251\fromhtml1 {\*\htmltag <p>}"
           rb"\'cf\'f0\'e8\'e2\'e5\'f2 \u8364?{\*\htmltag </p>}}")
    assert _deencapsulate_rtf(rtf) == "<p>Привет €</p>"


def test_a_plain_text_body_wraps_no_html():
    assert _deencapsulate_rtf(rb"{\rtf1\ansi\fromtext1 plain \par text}") is None


class _Stream:
    def __init__(self, data: bytes):
        self._data = data

    def read(self) -> bytes:
        return self._data


class _FakeOle:
    """A stand-in for olefile.OleFileIO over the few streams a .msg reader asks for."""

    def __init__(self, path=None, *args, **kwargs):
        self.streams = {}

    def exists(self, name: str) -> bool:
        return name in self.streams

    def openstream(self, name: str) -> _Stream:
        return _Stream(self.streams[name])

    def listdir(self):
        return [["__properties_version1.0"]]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("fmt", ["html", "txt"])
def test_a_message_whose_body_is_only_in_compressed_rtf(tmp_path, monkeypatch, fmt):
    olefile = pytest.importorskip("olefile")
    body = (rb"{\rtf1\ansi\ansicpg1252\fromhtml1 \deff0"
            rb"{\fonttbl{\f0\fswiss Arial;}}"
            rb"{\*\htmltag <html><body><p>}{\htmlrtf \f0 \htmlrtf0 Dear reader}"
            rb"{\*\htmltag <b>}{\htmlrtf \b \htmlrtf0  bold part}{\*\htmltag </b>}"
            rb"{\*\htmltag </p></body></html>}}")
    ole = _FakeOle()
    ole.streams = {
        "__substg1.0_0037001F": "Formatted only\0".encode("utf-16-le"),
        "__substg1.0_0C1A001F": "Sender\0".encode("utf-16-le"),
        "__substg1.0_10090102": _lzfu(body),  # PR_RTF_COMPRESSED, with no PR_HTML beside it
    }
    monkeypatch.setattr(olefile, "isOleFile", lambda path: True)
    monkeypatch.setattr(olefile, "OleFileIO", lambda path, *a, **k: ole)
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
    olefile = pytest.importorskip("olefile")
    ole = _FakeOle()
    ole.streams = {
        "__substg1.0_0037001F": "Plain\0".encode("utf-16-le"),
        "__substg1.0_1000001F": "the plain body\0".encode("utf-16-le"),
        "__substg1.0_10090102": _lzfu(rb"{\rtf1\ansi\fromtext1 the plain body\par}"),
    }
    monkeypatch.setattr(olefile, "isOleFile", lambda path: True)
    monkeypatch.setattr(olefile, "OleFileIO", lambda path, *a, **k: ole)
    src, dst = tmp_path / "message.msg", tmp_path / "message.html"
    src.write_bytes(b"")
    mail_convert(src, dst, "msg", "html")
    result = dst.read_text(encoding="utf-8")
    assert "the plain body" in result
    assert "pre" in result  # still the plain-text body, not HTML read from RTF


def test_a_damaged_rtf_stream_falls_back_to_the_plain_text(tmp_path, monkeypatch):
    olefile = pytest.importorskip("olefile")
    broken = bytearray(_lzfu(rb"{\rtf1\ansi\fromhtml1 {\*\htmltag <p>}x{\*\htmltag </p>}}"))
    broken[0x14] ^= 0xFF  # a contents byte, so the CRC no longer matches
    ole = _FakeOle()
    ole.streams = {
        "__substg1.0_1000001F": "kept\0".encode("utf-16-le"),
        "__substg1.0_10090102": bytes(broken),
    }
    monkeypatch.setattr(olefile, "isOleFile", lambda path: True)
    monkeypatch.setattr(olefile, "OleFileIO", lambda path, *a, **k: ole)
    src, dst = tmp_path / "message.msg", tmp_path / "message.html"
    src.write_bytes(b"")
    mail_convert(src, dst, "msg", "html")  # no ConversionError: the message still converts
    assert "kept" in dst.read_text(encoding="utf-8")
