"""Google's and Outlook's contact exports, column by column: a phone's kind becomes the vCard's TEL type, an
address's parts become one ADR with each part in its slot, the organization's parts and the labels find their
place, and none of those columns lands in the note any more. The simple headers read exactly as before."""

from __future__ import annotations

import re

from latheport.converters import contacts

GOOGLE = {
    "First Name": "Ada",
    "Last Name": "Lovelace",
    "Organization Name": "Engines",
    "Organization Title": "Analyst",
    "E-mail 1 - Value": "ada@example.com",
    "E-mail 1 - Type": "Home",
    "Phone 1 - Type": "Mobile",
    "Phone 1 - Value": "+44 20 7946 0000",
    "Phone 2 - Type": "Work",
    "Phone 2 - Value": "+44 20 7946 0001",
    "Address 1 - Type": "Work",
    "Address 1 - Street": "1 Main St",
    "Address 1 - City": "London",
    "Address 1 - Region": "Greater London",
    "Address 1 - Postal Code": "EC1A 1BB",
    "Address 1 - Country": "United Kingdom",
    "Group Membership": "Work ::: Friends",
}

OUTLOOK = {
    "First Name": "Grace",
    "Last Name": "Hopper",
    "Company": "Navy",
    "E-mail Address": "grace@example.com",
    "E-mail Type": "SMTP",
    "Mobile Phone": "+1 202 555 0100",
    "Business Address PO Box": "Box 12",
    "Business Street": "2 Navy Yard",
    "Business Street 2": "Building 4",
    "Business City": "Arlington",
    "Business State": "VA",
    "Business Postal Code": "22202",
    "Business Country/Region": "United States",
    "Business Phone": "+1 202 555 0101",
}


def _lines(vcf: str) -> list[str]:
    return [line for line in vcf.replace("\r\n ", "").split("\r\n") if line]


def _line(vcf: str, prop: str) -> str:
    """The first line of the given property: 'ADR', 'TEL;TYPE=CELL', ..."""
    return next(line for line in _lines(vcf) if line == prop or line.startswith(prop + ":"))


def _adr_parts(line: str) -> list[str]:
    """The ADR's seven parts, with the escaping vCard needs taken off."""
    return [part.replace("\\,", ",").replace("\\;", ";") for part in line.split(":", 1)[1].split(";")]


def test_google_columns_become_the_card():
    vcf = contacts.write_vcards([GOOGLE])
    card = contacts.read_vcards(vcf)[0]
    assert card["Name"] == "Ada Lovelace"
    assert card["Organization"] == "Engines"
    assert card["Title"] == "Analyst"
    # the phone's kind picks the type, and the second phone keeps its own
    assert _line(vcf, "TEL;TYPE=CELL").endswith(":+44 20 7946 0000")
    assert _line(vcf, "TEL;TYPE=WORK").endswith(":+44 20 7946 0001")
    # the address is one ADR with the city in the locality slot, under the type the row names
    adr = _line(vcf, "ADR;TYPE=WORK")
    assert _adr_parts(adr) == ["", "", "1 Main St", "London", "Greater London", "EC1A 1BB", "United Kingdom"]
    assert card["Work address"] == "1 Main St, London, Greater London, EC1A 1BB, United Kingdom"
    assert card["Categories"] == "Work,Friends"
    # nothing these columns said is left in the note
    assert "Note" not in card
    assert not any(re.match(r"(Phone|Address|E-?mail|Organization|Labels)", line)
                   for line in _lines(vcf).__iter__() if line.startswith("NOTE"))


def test_outlook_columns_become_the_card():
    vcf = contacts.write_vcards([OUTLOOK])
    card = contacts.read_vcards(vcf)[0]
    assert card["Organization"] == "Navy"
    assert _line(vcf, "TEL;TYPE=CELL").endswith(":+1 202 555 0100")
    assert _line(vcf, "TEL;TYPE=WORK").endswith(":+1 202 555 0101")
    adr = _line(vcf, "ADR;TYPE=WORK")
    assert _adr_parts(adr) == ["Box 12", "", "2 Navy Yard\\nBuilding 4", "Arlington", "VA", "22202",
                               "United States"]
    assert "Note" not in card


def test_a_formatted_address_is_used_when_there_are_no_parts():
    vcf = contacts.write_vcards([{"Name": "Alan Turing", "Address 1 - Formatted": "3 Bletchley Park, Milton Keynes"}])
    assert _adr_parts(_line(vcf, "ADR"))[2] == "3 Bletchley Park, Milton Keynes"


def test_a_kind_in_another_case_and_with_the_primary_mark():
    vcf = contacts.write_vcards([{"Name": "Ada Lovelace", "Phone 1 - Value": "123", "Phone 1 - Label": "* mobile"}])
    assert _line(vcf, "TEL;TYPE=CELL").endswith(":123")


def test_a_kind_that_names_no_column_stays_a_plain_phone():
    vcf = contacts.write_vcards([{"Name": "Ada Lovelace", "Phone 1 - Value": "123", "Phone 1 - Type": "Telex"}])
    assert _line(vcf, "TEL;TYPE=VOICE").endswith(":123")


def test_the_simple_headers_read_as_before():
    """CONTROL: a table with plain Name, Email and Mobile gives the same card as before this change."""
    vcf = contacts.write_vcards([{"Name": "Ann Lee", "Email": "ann@example.com", "Mobile": "010-1234-5678"}])
    assert vcf == ("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ann Lee\r\nN:Lee;Ann;;;\r\n"
                   "EMAIL;TYPE=INTERNET:ann@example.com\r\nTEL;TYPE=CELL:010-1234-5678\r\nEND:VCARD\r\n")


def _card(row: dict) -> list[str]:
    return _lines(contacts.write_vcards([row]))


def test_a_typed_phone_beside_a_column_of_that_kind_keeps_both_numbers():
    lines = _card({"Name": "Ada", "Phone 1 - Type": "Mobile", "Phone 1 - Value": "111", "Mobile": "222"})
    assert [x for x in lines if x.startswith("TEL")] == ["TEL;TYPE=CELL:111", "TEL;TYPE=CELL:222"]


def test_google_fax_kinds_are_faxes():
    lines = _card({"Name": "Ada", "Phone 1 - Type": "Work Fax", "Phone 1 - Value": "111",
                   "Phone 2 - Type": "* Home Fax", "Phone 2 - Value": "222"})
    assert [x for x in lines if x.startswith("TEL")] == ["TEL;TYPE=FAX:111", "TEL;TYPE=FAX:222"]


def test_labels_keep_their_commas_and_join_the_categories():
    lines = _card({"Name": "Ada", "Labels": "Lyon, office ::: * friends ::: * myContacts", "Categories": "VIP"})
    assert [x for x in lines if x.startswith("CATEGORIES")] == [r"CATEGORIES:VIP,Lyon\, office,friends"]


def test_the_primary_mark_on_an_address_kind():
    lines = _card({"Name": "Ada", "Address 1 - Type": "* Work", "Address 1 - City": "Lyon"})
    assert [x for x in lines if x.startswith("ADR")] == ["ADR;TYPE=WORK:;;;Lyon;;;"]


def test_an_emails_kind_picks_its_column():
    vcf = contacts.write_vcards([{"Name": "Ada", "E-mail 1 - Type": "* Home", "E-mail 1 - Value": "a@example.com",
                                  "E-mail 2 - Label": "Work", "E-mail 2 - Value": "b@example.com",
                                  "E-mail 3 - Type": "Other", "E-mail 3 - Value": "c@example.com"}])
    card = contacts.read_vcards(vcf)[0]
    assert (card["Home email"], card["Work email"], card["Email"]) == ("a@example.com", "b@example.com", "c@example.com")
