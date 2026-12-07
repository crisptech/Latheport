"""Notebook code/output backtick fencing and Markdown output rendering."""

import json
from pathlib import Path

from latheport.converters import notebooks


def _notebook(tmp_path: Path, cells: list[dict]) -> Path:
    src = tmp_path / "outputs.ipynb"
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {"kernelspec": {"language": "python"}},
        "cells": cells,
    }
    src.write_text(json.dumps(nb), encoding="utf-8")
    return src


def test_stream_output_with_triple_backticks_uses_longer_fence(tmp_path):
    src = _notebook(
        tmp_path,
        [
            {
                "cell_type": "code",
                "metadata": {},
                "source": "x = 1",
                "outputs": [
                    {
                        "output_type": "stream",
                        "name": "stdout",
                        "text": "before\n```\nprint(1)\n```\nafter\n",
                    }
                ],
            }
        ],
    )
    md = notebooks.notebook_markdown(src)
    assert "````\nbefore\n```\nprint(1)\n```\nafter\n````" in md


def test_plain_output_with_triple_backticks_uses_longer_fence(tmp_path):
    src = _notebook(
        tmp_path,
        [
            {
                "cell_type": "code",
                "metadata": {},
                "source": "x = 1",
                "outputs": [
                    {
                        "output_type": "execute_result",
                        "data": {"text/plain": ["line1\n", "```\n", "inside\n"]},
                    }
                ],
            }
        ],
    )
    md = notebooks.notebook_markdown(src)
    assert "````\nline1\n```\ninside\n````" in md


def test_ordinary_output_keeps_three_backtick_fence(tmp_path):
    src = _notebook(
        tmp_path,
        [
            {
                "cell_type": "code",
                "metadata": {},
                "source": "print(42)",
                "outputs": [{"output_type": "stream", "name": "stdout", "text": "42\n"}],
            }
        ],
    )
    md = notebooks.notebook_markdown(src)
    assert "```python\nprint(42)\n```\n\n```\n42\n```\n" == md


def test_four_backticks_and_code_source_backticks_scale_fence_length(tmp_path):
    src = _notebook(
        tmp_path,
        [
            {
                "cell_type": "code",
                "metadata": {},
                "source": 'snippet = """\n```\nhi\n"""',
                "outputs": [{"output_type": "stream", "name": "stdout", "text": "a\n````\nb\n"}],
            }
        ],
    )
    md = notebooks.notebook_markdown(src)
    assert '````python\nsnippet = """\n```\nhi\n"""\n````' in md
    assert "`````\na\n````\nb\n`````" in md


def test_markdown_output_renders_and_sanitizes_in_html_and_stays_markdown_in_md(tmp_path):
    src = _notebook(
        tmp_path,
        [
            {
                "cell_type": "code",
                "metadata": {},
                "source": [],
                "outputs": [
                    {
                        "output_type": "display_data",
                        "data": {"text/markdown": "**bold** text\n\n<script>alert(1)</script>"},
                    }
                ],
            }
        ],
    )
    md = notebooks.notebook_markdown(src)
    assert "**bold** text" in md

    dst = tmp_path / "out.html"
    notebooks.ipynb_to_html(src, dst, "ipynb", "html")
    rendered = dst.read_text(encoding="utf-8")
    assert "<strong>bold</strong> text" in rendered
    assert "**bold**" not in rendered
    assert "<script" not in rendered
