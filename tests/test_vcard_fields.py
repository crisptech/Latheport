"""vCard contact fields: role, anniversary and email types become columns; the rest is named."""

from pathlib import Path

from latheport.assurance import Report
from latheport.converters import contacts
from latheport.pipeline import convert


def card(*lines: str) -> bytes:
    return ("\r\n".join(("BEGIN:VCARD", "VERSION:4.0", *lines, "END:VCARD")) + "\r\n").encode()


def table(tmp_path: Path, *lines: str) -> tuple[list[str], Report]:
    src = tmp_path / "card.vcf"
    src.write_bytes(card(*lines))
    report = Report()
    out = convert(src, "csv", out_dir=tmp_path, report=report)
    return out.read_text(encoding="utf-8-sig").splitlines(), report


def test_role_anniversary_and_email_types_get_columns(tmp_path):
    lines, report = table(
        tmp_path, "FN:A B", "ROLE:Engineer", "ANNIVERSARY:20100101",
        "EMAIL;TYPE=work:w@x.com", "EMAIL;TYPE=home:h@x.com", "TEL;TYPE=cell:+1 555 0100")
    assert lines[0] == "Name,Role,Anniversary,Work email,Home email,Mobile"
    assert lines[1] == "A B,Engineer,20100101,w@x.com,h@x.com,+1 555 0100"
    assert not report.notes


def test_properties_without_a_column_are_named_with_counts(tmp_path):
    lines, report = table(
        tmp_path, "FN:A B", "IMPP:xmpp:ab@example.com",
        "X-SOCIALPROFILE;TYPE=twitter:https://twitter.com/ab", "EMAIL;TYPE=work:w@x.com")
    text = "\n".join(lines)
    assert "ab@example.com" not in text and "twitter.com/ab" not in text
    assert report.notes == ["2 vCard properties were left out: IMPP (1), X-SOCIALPROFILE (1)"]
    assert lines[0] == "Name,Work email"


def test_control_card_gets_only_name_and_phone(tmp_path):
    # no role, anniversary, email or unknown property: no empty columns and nothing to report
    lines, report = table(tmp_path, "FN:A B", "TEL;TYPE=cell:+1 555 0100")
    assert lines[0] == "Name,Mobile"
    assert not report.notes


def test_a_contact_with_only_a_work_or_home_entry_comes_back():
    text = contacts.write_vcards([{"Work email": "a@example.com"}, {"Home email": "b@example.com"}, {"Work phone": "1"}])
    assert [r["Name"] for r in contacts.read_vcards(text)] == ["a@example.com", "b@example.com", "1"]
