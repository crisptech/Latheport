from email.message import EmailMessage

import pytest

from latheport.converters.email import mail_convert


@pytest.mark.parametrize("fmt", ["txt", "html"])
def test_attached_message_keeps_subject_and_body(tmp_path, fmt):
    outer = EmailMessage()
    outer["Subject"] = "Cover note"
    outer.set_content("Read this first")
    inner = EmailMessage()
    inner["Subject"] = "Meeting notes"
    inner.set_content("Discuss <budget> tomorrow")
    outer.add_attachment(inner)
    outer.add_attachment(b"pdf", maintype="application", subtype="pdf", filename="report.pdf")
    src, dst = tmp_path / "mail.eml", tmp_path / f"mail.{fmt}"
    src.write_bytes(outer.as_bytes())
    mail_convert(src, dst, "eml", fmt)
    result = dst.read_text(encoding="utf-8")
    assert "Meeting notes" in result
    assert "report.pdf" in result
    assert result.index("Read this first") < result.index("Discuss")
    assert ("&lt;budget&gt;" if fmt == "html" else "<budget>") in result


def test_html_only_forward_uses_filename_and_plain_text(tmp_path):
    outer = EmailMessage()
    outer.set_content("Cover")
    inner = EmailMessage()
    inner.set_content("<p>Lunch tomorrow</p><script>alert(1)</script>", subtype="html")
    outer.add_attachment(inner, filename="invite.eml")
    src, dst = tmp_path / "mail.eml", tmp_path / "mail.html"
    src.write_bytes(outer.as_bytes())
    mail_convert(src, dst, "eml", "html")
    result = dst.read_text(encoding="utf-8")
    assert "invite.eml" in result
    assert "Lunch tomorrow" in result
    assert "<script>" not in result


@pytest.mark.parametrize("charset", ["unknown-8bit", "undefined", "x-unknown", "x-bogus"])
@pytest.mark.parametrize("encoded", [False, True])
def test_forward_with_invalid_charset(tmp_path, charset, encoded):
    import base64

    inner = (f"Subject: Inner subject\nContent-Type: text/plain; charset={charset}\n\n"
             .encode() + b"Caf\xe9 INNER")
    if encoded:
        inner = b"Content-Transfer-Encoding: base64\n\n" + base64.b64encode(inner)
    else:
        inner = b"\n" + inner
    src, dst = tmp_path / "mail.eml", tmp_path / "mail.txt"
    src.write_bytes(b"Content-Type: multipart/mixed; boundary=OUT\n\n--OUT\n"
                    b"Content-Type: text/plain\n\nCover\n--OUT\n"
                    b"Content-Type: message/rfc822\n" + inner + b"\n--OUT--\n")
    mail_convert(src, dst, "eml", "txt")
    output = dst.read_text(encoding="utf-8")
    assert "Inner subject" in output
    assert "Café INNER" in output
