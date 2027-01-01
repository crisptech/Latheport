import re

import pytest

from latheport.converters import contacts

MEETING = r"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:planning@example.com
DTSTART;TZID=Europe/London:20260601T100000
SUMMARY:Planning
RRULE:FREQ=WEEKLY;COUNT=6
ORGANIZER;CN="Lee, Sam":mailto:sam@example.com
ATTENDEE;CN="Research; East":mailto:team@example.com
ATTENDEE:mailto:pat@example.com
ATTENDEE:sip:alice@example.com;transport=tcp
CATEGORIES:Team,Planning
CATEGORIES:Research\, East
EXDATE;TZID=Europe/London:20260608T100000,20260615T100000
EXDATE:20260622T090000Z
EXDATE;TZID=Europe/Paris:20260629T110000
EXDATE;TZID="(UTC+01:00) Amsterdam, Berlin, Rome":20261217T100000
EXDATE;TZID="Zone [Std], Fiji":20261218T100000
EXDATE;TZID=Europe/London:20261224T090000
EXDATE:20260706T100000
END:VEVENT
END:VCALENDAR
"""


@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_calendar_file_round_trip(tmp_path, fmt):
    src = tmp_path / "meeting.ics"
    table = tmp_path / f"meeting.{fmt}"
    dst = tmp_path / "out.ics"
    src.write_text(MEETING, encoding="utf-8")
    event, = contacts.read_events(MEETING)
    assert "sam@example.com" in event["Organizer"]
    assert "team@example.com" in event["Attendees"] and "pat@example.com" in event["Attendees"]
    assert "2026-06-15T10:00:00" in event["Excluded dates"]
    contacts.to_table(src, table, "ics", fmt)
    contacts.from_table(table, dst, fmt, "ics")
    out = dst.read_text(encoding="utf-8")
    assert contacts.read_events(out) == [event]
    assert 'ORGANIZER;CN="Lee, Sam":mailto:sam@example.com' in out
    assert 'ATTENDEE;CN="Research; East":mailto:team@example.com' in out
    assert "ATTENDEE:mailto:pat@example.com" in out
    assert "ATTENDEE:sip:alice@example.com;transport=tcp" in out
    assert r"CATEGORIES:Team,Planning,Research\, East" in out
    assert "EXDATE;TZID=Europe/London:20260608T100000" in out
    assert "20260615T100000" in out
    assert "EXDATE:20260622T090000Z" in out
    assert "EXDATE;TZID=Europe/Paris:20260629T110000" in out
    assert 'EXDATE;TZID="(UTC+01:00) Amsterdam, Berlin, Rome":20261217T100000' in out
    assert 'EXDATE;TZID="Zone [Std], Fiji":20261218T100000' in out
    assert "EXDATE;TZID=Europe/London:20261224T090000" in out
    assert "EXDATE:20260706T100000" in out


@pytest.mark.parametrize("next_zone", ["Europe/Paris", "Zone ]East", "Zone [Std], Fiji"])
def test_literal_open_bracket_in_zone_keeps_the_next_exclusion(next_zone):
    dates = f"2026-06-08T10:00:00[Zone [West], 2026-06-15T10:00:00[{next_zone}]"
    out = contacts.write_events([{"Start": "2026-06-01", "Excluded dates": dates}])
    assert out.count("EXDATE;") == 2
    assert contacts.read_events(out)[0]["Excluded dates"] == dates


def test_literal_open_bracket_before_day_first_exclusion():
    dates = "2026-06-08T10:00:00[Zone [West], 15/06/2026"
    out = contacts.write_events([{"Start": "14/06/2026", "Excluded dates": dates}])
    assert "EXDATE;VALUE=DATE:20260615" in out


def test_all_day_exclusions_and_plain_event():
    event = {"UID": "all-day", "Start": "2026-06-01", "Subject": "Planning"}
    plain = contacts.write_events([event])
    assert re.sub(r"DTSTAMP:\d{8}T\d{6}Z", "DTSTAMP:<now>", plain) == (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Crisp Tech//Latheport//EN\r\n"
        "CALSCALE:GREGORIAN\r\nBEGIN:VEVENT\r\nUID:all-day\r\nDTSTAMP:<now>\r\n"
        "DTSTART;VALUE=DATE:20260601\r\nDTEND;VALUE=DATE:20260602\r\nSUMMARY:Planning\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    with_exclusion = contacts.write_events([event | {"Excluded dates": "2026-06-08"}])
    assert "EXDATE;VALUE=DATE:20260608" in with_exclusion
    assert contacts.read_events(with_exclusion)[0]["Excluded dates"] == "2026-06-08"
