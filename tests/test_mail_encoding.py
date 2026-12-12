import io
import struct
from contextlib import nullcontext
from unittest.mock import Mock

import olefile
import pytest

from latheport.converters.email import _read_eml, _read_msg, mht_to_html


@pytest.mark.parametrize("charset", ["unknown-8bit", "undefined", "idna"])
def test_unknown_charset(tmp_path, charset):
    src = tmp_path / "subject.eml"
    src.write_bytes(f"Content-Type: text/plain; charset={charset}\r\n\r\n".encode("ascii") + b"Caf\xe9")
    assert _read_eml(src).text == "Café"


def test_unknown_page_and_stylesheet_charsets(tmp_path):
    src, dst = tmp_path / "page.mht", tmp_path / "page.html"
    src.write_bytes(
        b'Content-Type: multipart/related; boundary=b\r\n\r\n'
        b'--b\r\nContent-Type: text/html; charset=x-bogus\r\n\r\n'
        b'<link rel="stylesheet" href="page.css"><p>Caf\xe9</p>\r\n'
        b'--b\r\nContent-Type: text/css; charset=x-bogus\r\nContent-Location: page.css\r\n\r\n'
        b'p { color: red }\r\n--b--\r\n'
    )
    mht_to_html(src, dst, "mht", "html")
    page = dst.read_text(encoding="utf-8")
    assert "Café" in page and "color: red" in page


@pytest.mark.parametrize("cp", [1251, 0, 99999])
def test_outlook_code_pages(monkeypatch, tmp_path, cp):
    subject = "Привет" if cp == 1251 else "Café"
    properties = bytes(32) + struct.pack("<IIII", 0x3FFD0003, 0, cp, 0)
    properties += struct.pack("<IIII", 0x3FDE0003, 0, 65001, 0)
    streams = {
        "__properties_version1.0": properties,
        "__substg1.0_0037001E": subject.encode("cp1251" if cp == 1251 else "cp1252"),
        "__substg1.0_10130102": "<p>東京</p>".encode(),
    }
    ole = Mock()
    ole.exists.side_effect = streams.__contains__
    ole.openstream.side_effect = lambda name: io.BytesIO(streams[name])
    ole.listdir.return_value = []
    monkeypatch.setattr(olefile, "isOleFile", lambda path: True)
    monkeypatch.setattr(olefile, "OleFileIO", lambda path: nullcontext(ole))
    mail = _read_msg(tmp_path / "test.msg")
    assert mail.headers["Subject"] == subject
    assert mail.html == "<p>東京</p>"


@pytest.mark.parametrize("page,encoding", [
    (1252, "utf-8"), (1252, "utf-8-sig"), (28591, "cp1252"),
    (20127, "cp1252"), (1200, "utf-16-le"), (1201, "utf-16-be"),
    (1252, "utf-16"), (1252, "utf-16-le"),
])
def test_html_encoding(page, encoding):
    from latheport.converters.email import _html_text

    text = "<p>Don’t – café €</p>"
    assert _html_text(text.encode(encoding), page) == text


@pytest.mark.parametrize("page,codec", [
    (20866, "koi8_r"), (21866, "koi8_u"), (10000, "mac_roman"),
    (51949, "euc_kr"), (50225, "iso2022_kr"), (52936, "hz"),
])
def test_additional_code_pages(page, codec):
    import codecs

    from latheport.converters.email import _code_page

    assert _code_page(page) == codecs.lookup(codec).name


def test_logical_hebrew(tmp_path):
    src = tmp_path / "hebrew.eml"
    src.write_bytes(b"Content-Type: text/plain; charset=iso-8859-8-i\n\n" + "שלום".encode("iso8859-8"))
    assert _read_eml(src).text == "שלום"


@pytest.mark.parametrize("page", [1200, 1201])
def test_outlook_unicode_code_page_preserves_8_bit_streams(monkeypatch, tmp_path, page):
    attachment = "__attach_version1.0_#00000000"
    streams = {
        "__properties_version1.0": bytes(32) + struct.pack("<IIII", 0x3FFD0003, 0, page, 0),
        "__substg1.0_0037001E": b"Plain",
        "__substg1.0_10130102": "<p>Café</p>".encode(),
        f"{attachment}/__substg1.0_3704001E": b"REPORT~1.PDF",
        f"{attachment}/__substg1.0_37010102": b"attachment",
    }
    ole = Mock()
    ole.exists.side_effect = streams.__contains__
    ole.openstream.side_effect = lambda name: io.BytesIO(streams[name])
    ole.listdir.return_value = [[attachment, "__substg1.0_37010102"]]
    monkeypatch.setattr(olefile, "isOleFile", lambda path: True)
    monkeypatch.setattr(olefile, "OleFileIO", lambda path: nullcontext(ole))

    mail = _read_msg(tmp_path / "test.msg")

    assert (mail.headers["Subject"], mail.attachments[0].name, mail.html) == (
        "Plain", "REPORT~1.PDF", "<p>Café</p>",
    )
