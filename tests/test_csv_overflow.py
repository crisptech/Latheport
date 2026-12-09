import json

import pytest

from latheport import assurance, pipeline


@pytest.mark.parametrize(
    "source_format, source_text, expected, overflow_rows",
    [
        pytest.param(
            "csv",
            "a,b,c\n4,5,6,7\n",
            [{"a": "4", "b": "5", "c": "6", "column4": "7"}],
            1,
            id="csv-overflow",
        ),
        pytest.param(
            "tsv",
            "a\tb\n1\t2\t3\n",
            [{"a": "1", "b": "2", "column3": "3"}],
            1,
            id="tsv-overflow",
        ),
        pytest.param(
            "csv",
            "a,b\n1,2,3,4\n",
            [{"a": "1", "b": "2", "column3": "3", "column4": "4"}],
            1,
            id="multiple-extra-columns",
        ),
        pytest.param(
            "csv",
            "a,b\n1,2\n3,4,5\n6,7,8,9\n10\n",
            [
                {"a": "1", "b": "2"},
                {"a": "3", "b": "4", "column3": "5"},
                {"a": "6", "b": "7", "column3": "8", "column4": "9"},
                {"a": "10", "b": None},
            ],
            2,
            id="different-row-widths",
        ),
        pytest.param(
            "csv",
            "column4,column4,value\n1,2,3,4\n",
            [{"column4": "1", "column4 2": "2", "value": "3", "column4 3": "4"}],
            1,
            id="generated-name-collision",
        ),
        pytest.param(
            "csv",
            'name,value,value\n"some, name",1,2\n',
            [{"name": "some, name", "value": "1", "value 2": "2"}],
            0,
            id="rectangular-with-duplicate-headers",
        ),
        pytest.param(
            "csv",
            "a,b,c\n1,\n",
            [{"a": "1", "b": "", "c": None}],
            0,
            id="shorter-row-with-empty-cell",
        ),
    ],
)
def test_delimited_rows_to_json(
    tmp_path, source_format, source_text, expected, overflow_rows
):
    source = tmp_path / f"input.{source_format}"
    source.write_text(source_text, encoding="utf-8")
    report = assurance.Report()

    output = pipeline.convert(source, "json", out_dir=tmp_path / "out", report=report)

    assert json.loads(output.read_text(encoding="utf-8")) == expected
    notes = [
        message for message in report.notes if "more cells than the header" in message
    ]
    if overflow_rows:
        row_word = "row" if overflow_rows == 1 else "rows"
        assert notes == [
            f"Added extra columns for {overflow_rows} {source_format.upper()} {row_word} with more cells than the header"
        ]
    else:
        assert notes == []
