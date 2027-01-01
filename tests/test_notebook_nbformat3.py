"""Old notebooks (nbformat 3): heading cells keep their level, and saved outputs are read."""

import base64
import json
from pathlib import Path

import pytest

from latheport.converters import notebooks

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 16).decode()


def _v3(tmp_path: Path, cells: list[dict]) -> Path:
    src = tmp_path / "old.ipynb"
    nb = {"nbformat": 3, "nbformat_minor": 0, "metadata": {"name": "old"}, "worksheets": [{"cells": cells}]}
    src.write_text(json.dumps(nb), encoding="utf-8")
    return src


def _code(*outputs: dict) -> dict:
    return {"cell_type": "code", "input": ["1+1"], "language": "python", "prompt_number": 1, "outputs": list(outputs)}


def _html(src: Path, tmp_path: Path) -> str:
    dst = tmp_path / "old.html"
    notebooks.ipynb_to_html(src, dst, "ipynb", "html")
    return dst.read_text(encoding="utf-8")


@pytest.mark.parametrize(("level", "marks"), [(1, "#"), (2, "##"), (6, "######"), (9, "######"), (0, "#"), (None, "#")])
def test_a_heading_cell_becomes_a_markdown_heading(tmp_path, level, marks):
    cell = {"cell_type": "heading", "level": level, "source": ["Section Title"], "metadata": {}}
    if level is None:
        del cell["level"]

    md = notebooks.notebook_markdown(_v3(tmp_path, [cell, _code()]))

    assert md.splitlines()[0] == f"{marks} Section Title"


def test_a_heading_written_over_two_lines_stays_one_heading(tmp_path):
    src = _v3(tmp_path, [{"cell_type": "heading", "level": 3, "source": ["Results\n", "for 2012"]}])

    assert notebooks.notebook_markdown(src) == "### Results for 2012\n"


def test_a_heading_cell_becomes_a_heading_in_html(tmp_path):
    src = _v3(tmp_path, [{"cell_type": "heading", "level": 2, "source": ["Section Title"]}])

    assert '<h2 id="section-title">Section Title</h2>' in _html(src, tmp_path)


def test_a_result_and_a_display_are_kept(tmp_path):
    src = _v3(tmp_path, [_code(
        {"output_type": "pyout", "prompt_number": 1, "text": ["RESULT_TWO"], "metadata": {}},
        {"output_type": "display_data", "png": PNG, "text": ["<Figure>"], "metadata": {}},
    )])

    md = notebooks.notebook_markdown(src)

    assert "```python\n1+1\n```" in md
    assert "```\nRESULT_TWO\n```" in md
    assert f"![output](data:image/png;base64,{PNG})" in md and "<Figure>" not in md


def test_an_error_and_printed_text_are_kept(tmp_path):
    src = _v3(tmp_path, [_code(
        {"output_type": "stream", "stream": "stdout", "text": ["printed\n"]},
        {"output_type": "pyerr", "ename": "ZeroDivisionError", "evalue": "division by zero", "traceback": ["..."]},
    )])

    md = notebooks.notebook_markdown(src)

    assert "```\nprinted\n```" in md
    assert "```\nZeroDivisionError: division by zero\n```" in md


def test_an_html_result_is_used_in_html_and_its_text_in_markdown(tmp_path):
    src = _v3(tmp_path, [_code({"output_type": "pyout", "html": ["<table><tr><td>CELL</td></tr></table>"],
                                "text": ["PLAIN_FORM"]})])

    page = _html(src, tmp_path)

    assert "<td>CELL</td>" in page and "PLAIN_FORM" not in page
    assert "PLAIN_FORM" in notebooks.notebook_markdown(src)


def test_control_an_nbformat_4_notebook_reads_as_before(tmp_path):
    src = tmp_path / "new.ipynb"
    src.write_text(json.dumps({"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [
        {"cell_type": "markdown", "metadata": {}, "source": "## Section Title"},
        {"cell_type": "code", "source": "1+1", "metadata": {}, "execution_count": 1, "outputs": [
            {"output_type": "execute_result", "execution_count": 1, "metadata": {}, "data": {"text/plain": "RESULT_TWO"}},
            {"output_type": "stream", "name": "stdout", "text": "printed\n"}]}]}), encoding="utf-8")

    assert notebooks.notebook_markdown(src) == "## Section Title\n\n```python\n1+1\n```\n\n```\nRESULT_TWO\n```\n\n```\nprinted\n```\n"
