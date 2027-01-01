import pytest
from PIL import Image

from latheport.smart import ocr


def _line(text, x, y, width=200):
    return ocr.Line(text, (x, y, x + width, y + 20), 1.0)


@pytest.mark.parametrize("columns", [1, 2, 3])
def test_page_reading_order(monkeypatch, columns):
    title = _line("Title", 0, 0, columns * 300 - 100)
    body = [[_line(f"Column {c} line {n}", c * 300, 35 + 30 * n + 4 * c)
             for n in range(6)] for c in range(columns)]
    expected = [title, *(line for column in body for line in column)]
    original = [line.box for line in expected]
    monkeypatch.setattr(ocr, "_found", lambda img: ([], 0))
    monkeypatch.setattr(ocr, "read_lines", lambda img, boxes: list(reversed(expected)))
    picture = Image.new("RGB", (900, 250))
    result = ocr.read(picture)
    assert [line.text for line in result] == [line.text for line in expected]
    assert [line.box for line in result] == original
    text = ocr.text(picture)
    assert text.split() == " ".join(line.text for line in expected).split()
    for c in range(columns - 1):
        assert f"Column {c} line 5\n\nColumn {c + 1} line 0" in text


def test_short_table_cells_stay_in_rows(monkeypatch):
    cells = [_line(str(2 * i + j), 230 * j, 30 * i, 40) for i in range(5) for j in range(2)]
    monkeypatch.setattr(ocr, "_found", lambda img: ([], 0))
    monkeypatch.setattr(ocr, "read_lines", lambda img, boxes: cells)
    picture = Image.new("RGB", (300, 180))
    assert ocr.read(picture) == cells
    assert ocr.text(picture) == "0 1\n2 3\n4 5\n6 7\n8 9"


def test_spanning_heading_separates_two_bands_with_staggered_lines():
    lines = [_line("Section", 0, 180, 500)]
    for band, top in enumerate((0, 210)):
        for side in range(2):
            for i in range(4):
                lines.append(_line(f"{band}-{side}-{i}", 300 * side, top + i * 40 + side * 20))
    groups = ocr.blocks(ocr.rows(lines))
    assert [group[0][0].text for group in groups] == ["0-0-0", "0-1-0", "Section", "1-0-0", "1-1-0"]
    assert [len(group) for group in groups] == [4, 4, 1, 4, 4]


def test_indented_paragraphs_do_not_form_columns():
    lines = [_line(str(i), 0 if i < 4 else 300, i * 30) for i in range(8)]
    page = ocr.rows(lines)
    assert ocr.blocks(page) == [page]
    assert ocr.blocks([]) == []
