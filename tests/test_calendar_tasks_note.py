"""Calendars keep their events, and say how many tasks and journal entries were left out."""

from latheport import registry
from latheport.assurance import Report
from latheport.converters import contacts
from latheport.pipeline import convert

EVENT = ("BEGIN:VEVENT", "UID:1", "DTSTART:20261025T100000Z", "SUMMARY:Meeting", "END:VEVENT")
TASK = ("BEGIN:VTODO", "UID:2", "SUMMARY:Buy milk", "DUE:20261026", "END:VTODO")
JOURNAL = ("BEGIN:VJOURNAL", "UID:3", "SUMMARY:Notes", "END:VJOURNAL")


def _calendar(*blocks: str) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", *blocks, "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


def _events(text: str) -> tuple[list[dict], list[str]]:
    found: list = []
    tokens = registry.running({}, found, [])
    try:
        return contacts.read_events(text), found
    finally:
        registry.reset(tokens)


def test_a_task_is_counted_in_a_note():
    events, found = _events(_calendar(*EVENT, *TASK))
    assert [event["Subject"] for event in events] == ["Meeting"]
    assert len(found) == 1, found
    assert "1 task" in found[0] and "left out" in found[0], found


def test_control_a_calendar_without_tasks_has_no_note():
    events, found = _events(_calendar(*EVENT))
    assert [event["Subject"] for event in events] == ["Meeting"]
    assert found == []


def test_tasks_and_journal_entries_are_counted_together():
    _, found = _events(_calendar(*EVENT, *TASK, *TASK, *JOURNAL))
    assert len(found) == 1, found
    assert "2 tasks" in found[0] and "1 journal entry" in found[0], found
    assert "were left out" in found[0], found


def test_the_note_reaches_the_conversion_report(tmp_path):
    source = tmp_path / "mixed.ics"
    source.write_bytes(_calendar(*EVENT, *TASK).encode("utf-8"))
    report = Report()
    output = convert(source, "json", out_dir=tmp_path / "out", report=report)
    assert "Meeting" in output.read_text(encoding="utf-8")
    assert any("1 task" in line and "left out" in line for line in report.notes), report.notes
    assert not report.warnings, report.warnings
