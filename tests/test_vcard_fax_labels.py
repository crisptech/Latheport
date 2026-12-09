"""vCard TEL labels: a FAX flag wins over WORK or HOME, whatever order the types come in."""

from latheport.converters.contacts import read_vcards


def labels(*lines: str) -> dict[str, str]:
    """Phone number -> column it landed in, for one card holding the given TEL lines."""
    text = "\r\n".join(("BEGIN:VCARD", "VERSION:2.1", "FN:A B", *lines, "END:VCARD")) + "\r\n"
    return {v: k for k, v in read_vcards(text)[0].items() if k != "Name"}


def test_work_fax_is_fax():
    assert labels("TEL;WORK;FAX:+1 555 0100")["+1 555 0100"].startswith("Fax")


def test_home_fax_is_fax():
    assert labels("TEL;HOME;FAX:+1 555 0102")["+1 555 0102"].startswith("Fax")


def test_fax_work_is_fax():
    assert labels("TEL;FAX;WORK:+1 555 0101")["+1 555 0101"].startswith("Fax")


def test_plain_fax_is_fax():
    assert labels("TEL;FAX:+1 555 0103")["+1 555 0103"].startswith("Fax")


def test_type_parameter_form_is_fax_in_both_orders():
    got = labels("TEL;TYPE=WORK,FAX:+1 555 0106", "TEL;TYPE=FAX,WORK:+1 555 0107")
    assert got["+1 555 0106"].startswith("Fax")
    assert got["+1 555 0107"].startswith("Fax")


def test_fax_label_does_not_depend_on_type_order():
    # the same two flags, both spellings: every column is a fax column, so order decides nothing
    got = labels("TEL;WORK;FAX:+1 555 0100", "TEL;FAX;WORK:+1 555 0101")
    assert got and all(column.startswith("Fax") for column in got.values())


def test_non_fax_work_and_cell_keep_their_labels():
    # control: the fix must not relabel every number as a fax
    got = labels("TEL;WORK:+1 555 0104", "TEL;CELL:+1 555 0105")
    assert got["+1 555 0104"] == "Work phone"
    assert got["+1 555 0105"] == "Mobile"
    assert not any(column.startswith("Fax") for column in got.values())
