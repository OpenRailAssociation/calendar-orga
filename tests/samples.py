# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""iCalendar samples as Nextcloud would store them."""

ORGANIZER = "mailto:calendar-owner@example.org"


def calendar(*vevents: str) -> str:
    """A VCALENDAR around VEVENT blocks."""
    body = "\n".join(v.strip() for v in vevents)
    return f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Nextcloud//EN\n{body}\nEND:VCALENDAR\n"


def single(uid: str = "single-1", organizer: str = ORGANIZER, seq: int = 0) -> str:
    """One event with two attendees, 2026-12-15 10:00-11:00 Berlin."""
    return calendar(f"""
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T080000Z
DTSTART;TZID=Europe/Berlin:20261215T100000
DTEND;TZID=Europe/Berlin:20261215T110000
SUMMARY:Board call
LOCATION:Video room
DESCRIPTION:Quarterly board call
SEQUENCE:{seq}
ORGANIZER;CN=Somebody:{organizer}
ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT=NEEDS-ACTION;RSVP=TRUE;CN=Alice:mailto:alice@example.com
ATTENDEE;CUTYPE=INDIVIDUAL;PARTSTAT=ACCEPTED;RSVP=TRUE:mailto:bob@example.com
X-CUSTOM:keep me
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
DESCRIPTION:Reminder
END:VALARM
END:VEVENT
""")


def allday(uid: str = "allday-1") -> str:
    """A two-day all-day event, 2026-12-15 and 2026-12-16."""
    return calendar(f"""
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T080000Z
DTSTART;VALUE=DATE:20261215
DTEND;VALUE=DATE:20261217
SUMMARY:Conference
ORGANIZER:{ORGANIZER}
END:VEVENT
""")


def weekly(uid: str = "weekly-1", organizer: str = ORGANIZER) -> str:
    """Tuesdays 10:00 Berlin from 2026-12-15, 6 times; 12-22 moved to 12:00, 12-29 cancelled."""
    attendees = (
        "ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:alice@example.com\n"
        "ATTENDEE;PARTSTAT=ACCEPTED;RSVP=TRUE:mailto:bob@example.com"
    )
    return calendar(
        f"""
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T080000Z
DTSTART;TZID=Europe/Berlin:20261215T100000
DTEND;TZID=Europe/Berlin:20261215T110000
RRULE:FREQ=WEEKLY;COUNT=6
SUMMARY:Weekly sync
SEQUENCE:1
ORGANIZER:{organizer}
{attendees}
END:VEVENT
""",
        f"""
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T080000Z
RECURRENCE-ID;TZID=Europe/Berlin:20261222T100000
DTSTART;TZID=Europe/Berlin:20261222T120000
DTEND;TZID=Europe/Berlin:20261222T130000
SUMMARY:Weekly sync (later)
SEQUENCE:2
ORGANIZER:{organizer}
ATTENDEE;PARTSTAT=DECLINED;RSVP=TRUE:mailto:alice@example.com
ATTENDEE;PARTSTAT=ACCEPTED;RSVP=TRUE:mailto:bob@example.com
END:VEVENT
""",
        f"""
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T080000Z
RECURRENCE-ID;TZID=Europe/Berlin:20261229T100000
DTSTART;TZID=Europe/Berlin:20261229T100000
DTEND;TZID=Europe/Berlin:20261229T110000
SUMMARY:Weekly sync
STATUS:CANCELLED
SEQUENCE:2
ORGANIZER:{organizer}
{attendees}
END:VEVENT
""",
    )


def custom_rule(uid: str = "custom-1") -> str:
    """An event with a rule the presets cannot express."""
    return calendar(f"""
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T080000Z
DTSTART;TZID=Europe/Berlin:20261215T100000
DTEND;TZID=Europe/Berlin:20261215T110000
RRULE:FREQ=WEEKLY;BYDAY=TU,TH
SUMMARY:Twice a week
ORGANIZER:{ORGANIZER}
END:VEVENT
""")
