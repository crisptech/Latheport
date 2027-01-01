"""Calendar tables keep an event's link and its reminder, and say what they had to leave out."""

import json

import pytest

from latheport import registry
from latheport.assurance import Report
from latheport.converters import contacts
from latheport.pipeline import convert

LINK = "https://example.com/booking/42?seats=1,2;room=3"


def _alarm(trigger: str = "TRIGGER:-PT15M", *more: str, action: str = "DISPLAY") -> list[str]:
    return ["BEGIN:VALARM", f"ACTION:{action}", trigger, *more, "END:VALARM"]


def _calendar(*lines: str) -> str:
    """One event with these lines, and one with neither a link nor a reminder."""
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "BEGIN:VEVENT", "UID:1", "DTSTART:20260105T090000Z", "SUMMARY:Planning", *lines, "END:VEVENT",
        "BEGIN:VEVENT", "UID:2", "DTSTART:20260106T090000Z", "SUMMARY:Lunch", "END:VEVENT",
        "END:VCALENDAR", ""])


def _noted(run, value) -> tuple:
    found: list = []
    tokens = registry.running({}, found, [])
    try:
        return run(value), found
    finally:
        registry.reset(tokens)


@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_link_and_reminder_survive_the_round_trip(tmp_path, fmt):
    src = tmp_path / "meeting.ics"
    alarm = _alarm("TRIGGER:-PT15M", r"DESCRIPTION:Leave\, now")
    src.write_bytes(_calendar(f"URL:{LINK}", *alarm, "DESCRIPTION:Agenda").encode())
    report = Report()
    table = convert(src, fmt, out_dir=tmp_path / "table", report=report)
    assert not report.notes and not report.warnings
    back = convert(table, "ics", out_dir=tmp_path / "back", report=report).read_bytes().decode()
    assert not report.notes and not report.warnings
    assert f"\r\nURL:{LINK}\r\n" in back
    assert "\r\n".join(["", *alarm, ""]) in back
    assert back.count("URL:") == back.count("BEGIN:VALARM") == 1  # nothing added to the other event
    planning, lunch = contacts.read_events(back)
    assert (planning["URL"], planning["Reminder"], planning["Reminder text"]) == (LINK, 15, "Leave, now")
    assert planning["Description"] == "Agenda"
    assert not {"URL", "Reminder", "Reminder text"} & set(lunch)


@pytest.mark.parametrize(("trigger", "minutes"), [
    ("TRIGGER:-PT1H30M", 90), ("TRIGGER;RELATED=START:-P1D", 1440), ("TRIGGER;VALUE=DURATION:-P1W", 10080),
    ("TRIGGER:-P0DT0H10M0S", 10), ("TRIGGER:-PT120S", 2), ("TRIGGER:PT0S", 0),
])


def test_times_before_the_start_become_minutes(trigger, minutes):
    (event, _), found = _noted(contacts.read_events, _calendar(*_alarm(trigger)))
    assert event["Reminder"] == minutes and not found
    again = contacts.read_events(contacts.write_events([event]))[0]
    assert again["Reminder"] == minutes
    assert again["Reminder text"] == "Planning"  # a display alarm needs a text, so it gets the subject


@pytest.mark.parametrize("alarm", [
    _alarm("TRIGGER;VALUE=DATE-TIME:20260105T084500Z"), _alarm("TRIGGER;RELATED=END:-PT15M"),
    _alarm("TRIGGER:PT15M"), _alarm("TRIGGER:-PT90S"), _alarm(f"TRIGGER:-P{'9' * 20}W"), _alarm("TRIGGER:soon"),
    _alarm("TRIGGER:-PT15M", "REPEAT:2", "DURATION:PT5M"), _alarm(action="AUDIO"), _alarm(action="EMAIL"),
])


def test_a_reminder_the_table_cannot_hold_is_counted(alarm):
    (event, _), found = _noted(contacts.read_events, _calendar(*alarm))
    assert "Reminder" not in event
    assert len(found) == 1 and "1 reminder was left out" in found[0], found


def test_the_first_reminder_that_fits_is_kept_and_the_others_are_counted(tmp_path):
    src = tmp_path / "meeting.ics"
    src.write_bytes(_calendar(*_alarm(action="EMAIL"), *_alarm("TRIGGER:-PT1H", "DESCRIPTION:Pack"),
                              *_alarm("TRIGGER:-PT5M", "DESCRIPTION:Go")).encode())
    report = Report()
    table = convert(src, "json", out_dir=tmp_path / "out", report=report)
    event = json.loads(table.read_text(encoding="utf-8"))[0]
    assert (event["Reminder"], event["Reminder text"]) == (60, "Pack")
    assert len(report.notes) == 1 and "2 reminders were left out" in report.notes[0], report.notes


def test_an_alarm_that_only_says_there_is_no_reminder_is_not_counted():
    alarm = _alarm("TRIGGER;VALUE=DATE-TIME:19760401T005545Z", action="NONE")
    (event, _), found = _noted(contacts.read_events, _calendar(*alarm))
    assert "Reminder" not in event and not found


def test_folded_link_and_reminder():
    link, text = "https://example.com/" + "a1;b2,/" * 20, "Straße, Tor 3; " * 10 + "\nHof"
    event = {"UID": "1", "Start": "2026-01-05", "Subject": "Planning", "URL": link,
             "Reminder": "30", "Reminder text": text}
    ics = contacts.write_events([event])
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))
    back, = contacts.read_events(ics.replace("TRIGGER:-PT30M", "TRIG\r\n GER:-PT\r\n\t30M"))
    assert (back["URL"], back["Reminder"], back["Reminder text"]) == (link, 30, text)


def test_table_cells_that_cannot_be_written_are_reported():
    rows = [{"Start": "2026-01-05", "Subject": "A", "Reminder": "15 minutes"},
            {"Start": "2026-01-06", "Subject": "B", "Reminder": -5, "URL": f"{LINK}\nEND:VEVENT"},
            {"Start": "2026-01-07", "Subject": "C", "Reminder": 0}]
    ics, found = _noted(contacts.write_events, rows)
    assert len(contacts.read_events(ics)) == 3
    assert "URL:" not in ics and ics.count("BEGIN:VALARM") == 1 and "TRIGGER:-PT0M" in ics
    assert any("2 reminders were left out" in note for note in found), found
    assert any("Links" in note and "left out" in note for note in found), found
