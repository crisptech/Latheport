"""A saved JSON result needs no accompanying plain-text preview."""

import json

from latheport import htmltree
from latheport.converters import notebooks


def test_json_outputs_in_markdown_and_html(tmp_path):
    values = [{"city": "東京", "message": "<tag> & ```"}, False, 0, None, [], {}, ""]
    outputs = [{"output_type": "display_data", "metadata": {}, "data": {"application/json": v}}
               for v in values]
    outputs.append({"output_type": "execute_result", "execution_count": 1, "metadata": {},
                    "data": {"application/json": {"hidden": True}, "text/plain": "preview"}})
    cell = {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": "", "outputs": outputs}
    src, dst = tmp_path / "data.ipynb", tmp_path / "data.html"
    src.write_text(json.dumps({"nbformat": 4, "nbformat_minor": 4, "metadata": {}, "cells": [cell]}),
                   encoding="utf-8")

    md = notebooks.notebook_markdown(src)
    assert md.startswith("````\n")
    for value in values:
        assert "\n" + json.dumps(value, ensure_ascii=False, indent=2) + "\n" in md
    assert "preview" in md and "hidden" not in md

    notebooks.ipynb_to_html(src, dst, "ipynb", "html")
    page = htmltree.parse(dst.read_text(encoding="utf-8"))
    blocks = [pre.text() for pre in page.find_all("pre")]
    assert blocks[-1] == "preview"
    assert [json.loads(block) for block in blocks[:-1]] == values
