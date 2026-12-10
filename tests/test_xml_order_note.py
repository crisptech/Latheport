from latheport.assurance import Report
from latheport.pipeline import convert


def _notes(tmp_path, xml):
    src = tmp_path / "source.xml"
    src.write_text(xml, encoding="utf-8")
    report = Report()
    convert(src, "json", out_dir=tmp_path / "out", report=report)
    return report.notes


def test_interleaved_children_get_a_note_naming_one_element(tmp_path):
    notes = _notes(tmp_path, "<r><a>1</a><b>x</b><a>2</a></r>")

    assert len(notes) == 1
    assert notes[0].startswith("1 element ")
    assert "order is lost" in notes[0]


def test_text_between_children_gets_a_note_naming_one_element(tmp_path):
    notes = _notes(tmp_path, "<p>Hello <b>big</b> world</p>")

    assert len(notes) == 1
    assert notes[0].startswith("1 element ")
    assert "text" in notes[0]


def test_text_after_a_child_alone_is_reported_too(tmp_path):
    notes = _notes(tmp_path, "<p><b>big</b> world</p>")

    assert len(notes) == 1
    assert "text" in notes[0]


def test_the_note_counts_every_affected_element(tmp_path):
    xml = "<r><x><a>1</a><b>2</b><a>3</a></x><y><a>4</a><b>5</b><a>6</a></y></r>"

    assert _notes(tmp_path, xml)[0].startswith("2 elements ")


def test_grouped_children_are_the_control_and_stay_silent(tmp_path):
    assert _notes(tmp_path, "<r><a>1</a><a>2</a><b>x</b></r>") == []


def test_indentation_and_leading_text_are_not_reported(tmp_path):
    indented = "<r>\n  <a>1</a>\n  <a>2</a>\n  <b>x</b>\n</r>"

    assert _notes(tmp_path, indented) == []
    assert _notes(tmp_path, "<p>Hello <b>big</b></p>") == []
