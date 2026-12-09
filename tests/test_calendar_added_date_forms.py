import csv

import pytest

from latheport import registry
from latheport.assurance import Report
from latheport.converters import contacts
from latheport.errors import ConversionError
from latheport.pipeline import convert


def _ics(records):
    found: list = []
    tokens = registry.running({}, found, [])
    try:
        return contacts.write_events(records), found
    finally:
        registry.reset(tokens)


def _start_dates(ics: str) -> list[str]:
    return [line.split(":", 1)[1] for line in ics.splitlines()
            if line.startswith("DTSTART") and ":" in line]


def test_additional_common_calendar_date_forms_are_read_through_csv_pipeline(tmp_path):
    dates = [
        "2026-10-25",
        "10/25/2026",
        "10/25/26",
        "Oct 25 2026",
        "25-Oct-2026",
        "25 October 2026",
        "October 25, 2026",
    ]
    source = tmp_path / "dates.csv"
    with source.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["Subject", "Start"])
        writer.writerows((str(index), date) for index, date in enumerate(dates))

    report = Report()
    output = convert(source, "ics", out_dir=tmp_path / "out", report=report)
    ics = output.read_text(encoding="utf-8").replace("\r\n", "\n")

    assert [f"SUMMARY:{index}\n" in ics for index in range(len(dates))] == [True] * len(dates)
    assert _start_dates(ics) == ["20261025"] * len(dates)
    assert ics.count("BEGIN:VEVENT") == len(dates)
    assert not report.warnings, report.warnings


def test_existing_day_first_order_still_applies_with_month_name_date():
    ics, found = _ics([
        {"Start Date": "05/10/2026", "Subject": "early"},
        {"Start Date": "25/10/2026", "Subject": "late"},
        {"Start Date": "October 25, 2026", "Subject": "month-name"},
    ])

    assert _start_dates(ics) == ["20261005", "20261025", "20261025"]
    assert found == []


def test_mixed_numeric_order_with_two_digit_year_is_rejected():
    day_first = "25/10/2026"
    month_first = "10/25/26"
    with pytest.raises(ConversionError) as exc:
        _ics([
            {"Start Date": day_first, "Subject": "day first"},
            {"Start Date": month_first, "Subject": "month first"},
        ])

    assert day_first in str(exc.value) and month_first in str(exc.value)


def test_unsupported_two_digit_day_first_date_does_not_set_table_order():
    ics, found = _ics([
        {"Start Date": "25/10/26", "Subject": "unsupported short day-first"},
        {"Start Date": "10/25/2026", "Subject": "supported month-first"},
    ])

    assert _start_dates(ics) == ["20261025"]
    assert any("1 row" in warning and "left out" in warning for warning in found), found


def test_unsupported_two_digit_hyphen_date_does_not_set_table_order():
    ics, found = _ics([
        {"Start Date": "25/10/2026", "Subject": "supported day-first"},
        {"Start Date": "10-25-26", "Subject": "unsupported short year"},
    ])

    assert _start_dates(ics) == ["20261025"]
    assert any("1 row" in warning and "left out" in warning for warning in found), found
