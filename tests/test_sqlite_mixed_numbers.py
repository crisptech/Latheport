import json
import sqlite3

import pytest

from latheport.assurance import Report
from latheport.pipeline import convert


def _export(tmp_path, values):
    source = tmp_path / "samples.json"
    source.write_text(json.dumps([{"reading": n} for n in values]), encoding="utf-8")
    return convert(source, "sqlite", out_dir=tmp_path / "db", report=Report())


@pytest.mark.parametrize("whole", [2**53 + 1, -(2**53 + 1), 2**63 - 1, -(2**63) + 1])
def test_mixed_numbers_keep_integer_digits_through_sqlite(tmp_path, whole):
    values = [1.25, None, whole, whole - 1]
    db = _export(tmp_path, values)
    back = convert(db, "json", out_dir=tmp_path / "back", report=Report())
    rows = json.loads(back.read_text(encoding="utf-8"))

    assert [row["reading"] for row in rows] == values
    assert isinstance(rows[2]["reading"], int)


@pytest.mark.parametrize("values", [[5, 1.5], [2**53, 1.5], [2**53 + 2, 1.5], [1.5, None]])
def test_exact_mixed_and_decimal_columns_stay_real(tmp_path, values):
    con = sqlite3.connect(_export(tmp_path, values))
    try:
        assert con.execute("PRAGMA table_info(data)").fetchone()[2] == "REAL"
        assert [r[0] for r in con.execute("SELECT reading FROM data ORDER BY rowid")] == values
    finally:
        con.close()
