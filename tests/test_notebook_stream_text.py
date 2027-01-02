"""Saved notebook streams keep visible text rather than terminal control sequences."""

import json

import pytest

from latheport.pipeline import convert


def _notebook(tmp_path, text, version=4, outputs=None):
    stream = {"output_type": "stream", "text": text}
    if version == 3:
        stream["stream"] = "stdout"
        code = {"cell_type": "code", "input": ["run()"], "prompt_number": 1, "metadata": {},
                "language": "python", "outputs": [stream, *(outputs or [])]}
        book = {"nbformat": 3, "nbformat_minor": 0, "metadata": {}, "worksheets": [{"cells": [code]}]}
    else:
        stream["name"] = "stdout"
        code = {"cell_type": "code", "id": "a", "source": "run()", "execution_count": 1,
                "metadata": {}, "outputs": [stream, *(outputs or [])]}
        book = {"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [code]}
    source = tmp_path / "stream.ipynb"
    source.write_text(json.dumps(book), encoding="utf-8")
    return source


@pytest.mark.parametrize("fmt", ["md", "html"])
@pytest.mark.parametrize("version", [3, 4])
@pytest.mark.parametrize("chunks", [False, True])
def test_stream_colour_and_rewritten_lines(tmp_path, fmt, version, chunks):
    parts = ["\x1b[", "31mred\x1b[0m\r", "\n10%\r20%\r", "100%\nplain\r\n<ok> & ```\n"]
    source = _notebook(tmp_path, parts if chunks else "".join(parts), version)
    out = convert(source, fmt, out_dir=tmp_path / "out").read_text(encoding="utf-8")
    assert "\x1b" not in out
    assert "10%" not in out and "20%" not in out
    if fmt == "md":
        assert "````\nred\n100%\nplain\n<ok> & ```\n````" in out
    else:
        assert "<pre>red\n100%\nplain\n&lt;ok&gt; &amp; ```\n</pre>" in out


@pytest.mark.parametrize("fmt", ["md", "html"])
def test_stream_ordinary_lines_and_nonstream_output(tmp_path, fmt):
    outputs = [
        {"output_type": "error", "ename": "ValueError", "evalue": "example", "traceback": ["unused"]},
        {"output_type": "execute_result", "data": {"text/plain": "separate result"}, "execution_count": 1},
    ]
    source = _notebook(tmp_path, "first\r\nsecond\n", outputs=outputs)
    out = convert(source, fmt, out_dir=tmp_path / "out").read_text(encoding="utf-8")
    assert "first\nsecond" in out
    assert "ValueError: example" in out and "separate result" in out


@pytest.mark.parametrize("fmt", ["md", "html"])
def test_stream_final_carriage_return_does_not_erase_visible_text(tmp_path, fmt):
    source = _notebook(tmp_path, "10%\r100%\r")
    out = convert(source, fmt, out_dir=tmp_path / "out").read_text(encoding="utf-8")
    assert "100%" in out and "10%" not in out
