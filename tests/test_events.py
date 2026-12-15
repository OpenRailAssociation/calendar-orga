# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

from datetime import date, datetime, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar

from calendarorga import events
from calendarorga.events import EventData, Recurrence

from . import samples
from .conftest import TEST_CONFIG

CFG = TEST_CONFIG
TZ = ZoneInfo("Europe/Berlin")
START = datetime(2026, 12, 15, 10, 0, tzinfo=TZ)
FIRST = "20261215T090000Z"  # 2026-12-15 10:00 Berlin
MOVED = "20261222T090000Z"
CANCELLED = "20261229T090000Z"
THIRD = "20261208T090000Z"  # not an occurrence of the weekly sample


def parse(text: str) -> Calendar:
    return Calendar.from_ical(text)


def data(**kwargs) -> EventData:
    values = {
        "summary": "Meetup",
        "start": START,
        "end": START + timedelta(hours=1),
        "attendees": ("carol@example.com",),
        "recurrence": Recurrence(),
    }
    return EventData(**(values | kwargs))


def components(cal: Calendar) -> list:
    return list(cal.walk("VEVENT"))


def partstats(component) -> dict[str, str]:
    return {a.email: a.partstat for a in events.attendees_of(component)}


# --- building -----------------------------------------------------------------------------------


def test_new_event_has_organizer_attendees_and_timezone():
    cal = events.new_event(data(location="Room 1"), CFG)
    (event,) = components(cal)
    assert str(event["ORGANIZER"]) == "mailto:calendar-owner@example.org"
    assert event["ORGANIZER"].params["CN"] == "Example Organisation"
    assert int(event["SEQUENCE"]) == 0
    (attendee,) = events.attendee_props(event)
    assert attendee.params["PARTSTAT"] == "NEEDS-ACTION"
    assert attendee.params["RSVP"] == "TRUE"
    assert event["DTSTART"].params["TZID"] == "Europe/Berlin"
    assert "BEGIN:VTIMEZONE" in cal.to_ical().decode()
    assert str(event["LOCATION"]) == "Room 1"
    assert "RRULE" not in event
    # what we write can be read back
    assert parse(cal.to_ical().decode()).walk("VEVENT")[0]["UID"] == event["UID"]


def test_new_event_all_day_uses_dates_with_exclusive_end():
    cal = events.new_event(data(start=date(2026, 12, 15), end=date(2026, 12, 17)), CFG)
    (event,) = components(cal)
    assert event["DTSTART"].to_ical() == b"20261215"
    assert event["DTEND"].to_ical() == b"20261217"
    occ = events.occurrence(cal, None, CFG)
    assert occ.all_day
    assert occ.end - occ.start == timedelta(days=2)


@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        ("daily", "FREQ=DAILY"),
        ("weekly", "FREQ=WEEKLY"),
        ("biweekly", "FREQ=WEEKLY;INTERVAL=2"),
        ("monthly_date", "FREQ=MONTHLY"),
        ("monthly_weekday", "FREQ=MONTHLY;BYDAY=3TU"),  # 2026-12-15 is the third Tuesday
    ],
)
def test_presets_become_rrule(preset, expected):
    cal = events.new_event(data(recurrence=Recurrence(preset, count=4)), CFG)
    rule = components(cal)[0]["RRULE"]
    parts = set(rule.to_ical().decode().split(";"))
    assert parts == {*expected.split(";"), "COUNT=4"}
    assert events.rrule_preset(rule, START, CFG) == Recurrence(preset, count=4)


def test_last_weekday_of_month_for_fifth_occurrence():
    fifth_tuesday = datetime(2026, 12, 29, 10, 0, tzinfo=TZ)
    rule = events.build_rrule(Recurrence("monthly_weekday"), fifth_tuesday, TZ)
    assert rule.to_ical() == b"FREQ=MONTHLY;BYDAY=-1TU"


def test_until_is_end_of_day_in_utc_and_comes_back_as_date():
    rec = Recurrence("weekly", until=date(2027, 1, 31))
    rule = events.build_rrule(rec, START, TZ)
    assert rule.to_ical() == b"FREQ=WEEKLY;UNTIL=20270131T225959Z"
    assert events.rrule_preset(rule, START, CFG) == rec
    all_day = events.build_rrule(rec, date(2026, 12, 15), TZ)
    assert all_day.to_ical() == b"FREQ=WEEKLY;UNTIL=20270131"


def test_custom_rule_is_recognised_and_described():
    cal = parse(samples.custom_rule())
    master = events.master_of(cal)
    assert events.rrule_preset(master["RRULE"], START, CFG).preset == "custom"
    assert events.occurrence(cal, None, CFG).recurrence_text.startswith("Custom rule")
    assert events.describe_rrule(None, START, CFG) == "Does not repeat"


# --- reading ------------------------------------------------------------------------------------


def test_occurrences_apply_overrides_and_show_answers_per_occurrence():
    cal = parse(samples.weekly())
    start = datetime(2026, 12, 1, tzinfo=TZ)
    found = events.occurrences(cal, start, start + timedelta(days=60), CFG)
    assert [o.rid for o in found][:3] == [FIRST, MOVED, CANCELLED]
    assert len(found) == 6
    moved = found[1]
    assert (moved.start.hour, moved.summary) == (12, "Weekly sync (later)")
    assert moved.overridden
    assert found[2].cancelled
    assert not found[0].cancelled
    # alice has not answered the series, but declined the moved date
    assert {a.email: a.partstat for a in found[0].attendees}["alice@example.com"] == "NEEDS-ACTION"
    assert {a.email: a.partstat for a in moved.attendees}["alice@example.com"] == "DECLINED"
    assert moved.rsvp_counts() == {"DECLINED": 1, "ACCEPTED": 1}
    assert found[0].recurrence_text == "Every week, 6 times"


def test_single_event_has_no_rid_and_flags_foreign_organizer():
    cal = parse(samples.single(organizer="mailto:max@example.org"))
    (found,) = events.occurrences(
        cal, datetime(2026, 12, 1, tzinfo=TZ), datetime(2027, 1, 1, tzinfo=TZ), CFG
    )
    assert found.rid is None
    assert found.foreign_organizer
    assert not events.occurrence(parse(samples.single()), None, CFG).foreign_organizer


def test_occurrence_lookup():
    cal = parse(samples.weekly())
    assert events.occurrence(cal, FIRST, CFG).start == START
    assert events.occurrence(cal, MOVED, CFG).overridden
    series = events.occurrence(cal, None, CFG)
    assert series.rid is None
    assert series.recurring
    for bad in (THIRD, "garbage"):
        with pytest.raises(events.EventError):
            events.occurrence(cal, bad, CFG)
    with pytest.raises(events.EventError):
        events.occurrence(parse(samples.single()), FIRST, CFG)


# --- editing ------------------------------------------------------------------------------------


def test_update_series_keeps_unknown_parts_and_answers():
    cal = parse(samples.single(organizer="mailto:max@example.org", seq=3))
    new = data(summary="Board call (moved)", attendees=("alice@example.com", "carol@example.com"))
    events.update_series(cal, new, CFG)
    (event,) = components(cal)
    assert str(event["SUMMARY"]) == "Board call (moved)"
    assert str(event["X-CUSTOM"]) == "keep me"
    assert event.walk("VALARM")
    assert int(event["SEQUENCE"]) == 4
    assert str(event["ORGANIZER"]) == "mailto:calendar-owner@example.org"  # taken over
    # alice stays (and keeps her name), bob is removed, carol is new
    assert partstats(event) == {
        "alice@example.com": "NEEDS-ACTION",
        "carol@example.com": "NEEDS-ACTION",
    }
    assert events.attendees_of(event)[0].name == "Alice"
    assert event["LAST-MODIFIED"].dt == events.utcnow()


def test_update_series_removes_empty_optional_fields():
    cal = parse(samples.single())
    events.update_series(cal, data(location="", description=""), CFG)
    event = components(cal)[0]
    assert "LOCATION" not in event
    assert "DESCRIPTION" not in event


def test_update_series_applies_attendees_to_overrides_and_keeps_their_answers():
    cal = parse(samples.weekly())
    new = data(attendees=("alice@example.com", "carol@example.com"), recurrence=None)
    events.update_series(cal, new, CFG)
    master, moved, cancelled = components(cal)
    assert partstats(moved) == {
        "alice@example.com": "DECLINED",
        "carol@example.com": "NEEDS-ACTION",
    }
    assert (
        set(partstats(master))
        == set(partstats(cancelled))
        == {"alice@example.com", "carol@example.com"}
    )
    assert int(moved["SEQUENCE"]) == 3  # changed, so a new revision
    assert str(moved["SUMMARY"]) == "Weekly sync (later)"  # their own text is kept


def test_update_series_can_change_and_remove_the_rule():
    cal = parse(samples.weekly())
    events.update_series(cal, data(recurrence=Recurrence("daily", count=3)), CFG)
    assert components(cal)[0]["RRULE"].to_ical() == b"FREQ=DAILY;COUNT=3"
    assert len(components(cal)) == 3  # overrides stay while there is a rule

    events.update_series(cal, data(recurrence=Recurrence("none")), CFG)
    (only,) = components(cal)
    assert "RRULE" not in only  # no rule: nothing left to override


def test_update_series_without_recurrence_keeps_the_rule():
    cal = parse(samples.custom_rule())
    events.update_series(cal, data(recurrence=None), CFG)
    assert components(cal)[0]["RRULE"].to_ical() == b"FREQ=WEEKLY;BYDAY=TU,TH"


def test_update_occurrence_creates_an_override_from_the_master():
    cal = parse(samples.weekly())
    later = datetime(2026, 12, 15, 14, 0, tzinfo=TZ)
    events.update_occurrence(
        cal, FIRST, data(summary="Special", start=later, end=later + timedelta(hours=1)), CFG
    )
    master = events.master_of(cal)
    override = events.find_override(cal, FIRST)
    assert override is not None
    assert int(master["SEQUENCE"]) == 1  # the series itself is untouched
    assert "RRULE" not in override
    assert override["RECURRENCE-ID"].dt == START
    assert str(override["SUMMARY"]) == "Special"
    assert override["DTSTART"].dt == later
    assert int(override["SEQUENCE"]) == 2
    assert str(override["ORGANIZER"]) == "mailto:calendar-owner@example.org"
    assert events.occurrence(cal, FIRST, CFG).start == later
    assert events.occurrence(cal, None, CFG).summary == "Weekly sync"


def test_update_occurrence_updates_an_existing_override():
    cal = parse(samples.weekly())
    events.update_occurrence(cal, MOVED, data(summary="Again"), CFG)
    overrides = [c for c in components(cal) if "RECURRENCE-ID" in c]
    assert len(overrides) == 2  # no third override
    moved = next(c for c in overrides if events.rid_key(c["RECURRENCE-ID"].dt) == MOVED)
    assert str(moved["SUMMARY"]) == "Again"
    assert int(moved["SEQUENCE"]) == 3


def test_update_occurrence_rejects_unknown_dates():
    cal = parse(samples.weekly())
    with pytest.raises(events.EventError):
        events.update_occurrence(cal, THIRD, data(), CFG)
    with pytest.raises(events.EventError):
        events.update_occurrence(parse(samples.single()), FIRST, data(), CFG)


# --- cancelling ---------------------------------------------------------------------------------


def test_cancel_single_event():
    cal = parse(samples.single(seq=1))
    events.cancel_series(cal, CFG)
    (event,) = components(cal)
    assert str(event["STATUS"]) == "CANCELLED"
    assert int(event["SEQUENCE"]) == 2
    assert events.occurrence(cal, None, CFG).cancelled


def test_cancel_series_cancels_master_and_overrides():
    cal = parse(samples.weekly())
    events.cancel_series(cal, CFG)
    assert [str(c["STATUS"]) for c in components(cal)] == ["CANCELLED"] * 3
    assert [int(c["SEQUENCE"]) for c in components(cal)] == [2, 3, 3]


def test_cancel_occurrence_uses_an_override_not_an_exdate():
    cal = parse(samples.weekly())
    events.cancel_occurrence(cal, FIRST, CFG)
    master = events.master_of(cal)
    assert "EXDATE" not in master
    assert "STATUS" not in master
    override = events.find_override(cal, FIRST)
    assert override is not None
    assert str(override["STATUS"]) == "CANCELLED"
    assert int(override["SEQUENCE"]) == 2
    assert events.occurrence(cal, FIRST, CFG).cancelled
    assert not events.occurrence(cal, MOVED, CFG).cancelled


def test_a_new_override_is_placed_on_the_date_of_its_occurrence():
    cal = parse(samples.weekly())
    before_the_series = "20260105T090000Z"
    with pytest.raises(events.EventError):
        events.cancel_occurrence(cal, before_the_series, CFG)
    fourth = "20270105T090000Z"
    events.cancel_occurrence(cal, fourth, CFG)
    override = events.find_override(cal, fourth)
    assert override["DTSTART"].dt == datetime(2027, 1, 5, 10, 0, tzinfo=TZ)
    assert override["DTEND"].dt == datetime(2027, 1, 5, 11, 0, tzinfo=TZ)
    found = events.occurrences(
        cal, datetime(2027, 1, 1, tzinfo=TZ), datetime(2027, 1, 31, tzinfo=TZ), CFG
    )
    assert [(o.rid, o.cancelled) for o in found] == [
        (fourth, True),
        ("20270112T090000Z", False),
        ("20270119T090000Z", False),
    ]


def test_a_new_override_of_an_event_with_a_duration_gets_an_end():
    ics = samples.weekly().replace("DTEND;TZID=Europe/Berlin:20261215T110000", "DURATION:PT1H")
    cal = parse(ics)
    events.cancel_occurrence(cal, FIRST, CFG)
    override = events.find_override(cal, FIRST)
    assert "DURATION" not in override
    assert override["DTEND"].dt == START + timedelta(hours=1)


def test_cancel_occurrence_of_a_single_event_is_rejected():
    with pytest.raises(events.EventError):
        events.cancel_occurrence(parse(samples.single()), FIRST, CFG)


# --- description: plain text, ALTREP and X-ALT-DESC -----------------------------------------------

HTML = '<div><strong>Join</strong> <a href="https://x.org" rel="noopener noreferrer">here</a></div>'


def with_description(*lines: str) -> Calendar:
    """The single sample with its DESCRIPTION replaced by the given raw lines."""
    ics = samples.single().replace("DESCRIPTION:Quarterly board call\n", "\n".join(lines) + "\n")
    return parse(ics)


def test_new_event_writes_description_in_three_forms_and_survives_a_round_trip():
    cal = parse(events.new_event(data(description=HTML), CFG).to_ical().decode())  # serialize+parse
    (event,) = components(cal)
    assert str(event["DESCRIPTION"]) == "Join here (https://x.org)"
    altrep = event["DESCRIPTION"].params["ALTREP"]
    assert altrep.startswith("data:text/html,")
    assert unquote(altrep.removeprefix("data:text/html,")) == HTML
    assert event["X-ALT-DESC"].params["FMTTYPE"] == "text/html"
    assert str(event["X-ALT-DESC"]) == f"<html><body>{HTML}</body></html>"
    assert events.description_html(event) == HTML


def test_update_replaces_a_stale_description_of_another_client():
    cal = with_description(
        'DESCRIPTION;ALTREP="data:text/html,%3Cb%3Eold%3C%2Fb%3E":old',
        "X-ALT-DESC;FMTTYPE=text/html:<html><body><b>old</b></body></html>",
    )
    events.update_series(cal, data(description="<div>new</div>"), CFG)
    (event,) = components(cal)
    assert str(event["DESCRIPTION"]) == "new"
    assert unquote(event["DESCRIPTION"].params["ALTREP"].removeprefix("data:text/html,")) == (
        "<div>new</div>"
    )
    assert str(event["X-ALT-DESC"]) == "<html><body><div>new</div></body></html>"
    assert len(event.walk("VALARM")) == 1  # the alarm's own DESCRIPTION stays


def test_clearing_the_description_removes_all_three():
    cal = events.new_event(data(description=HTML), CFG)
    events.update_series(cal, data(description=""), CFG)
    (event,) = components(cal)
    assert "DESCRIPTION" not in event
    assert "X-ALT-DESC" not in event
    cal = events.new_event(data(description="<div><br></div>"), CFG)  # no text at all
    assert "DESCRIPTION" not in components(cal)[0]


def test_update_occurrence_writes_the_description_to_the_override_only():
    cal = parse(samples.weekly())
    events.update_occurrence(cal, FIRST, data(description=HTML), CFG)
    master, *overrides = components(cal)
    assert "DESCRIPTION" not in master
    override = next(
        c for c in overrides if events.rid_key(events.dt_of(c, "RECURRENCE-ID")) == FIRST
    )
    assert events.description_html(override) == HTML


def test_description_html_from_plain_text_only():
    (event,) = components(parse(samples.single()))
    assert events.description_html(event) == "Quarterly board call"
    event = components(with_description("DESCRIPTION:a <b> https://x.org"))[0]
    out = events.description_html(event)
    assert "&lt;b&gt;" in out
    assert '<a href="https://x.org" rel="noopener noreferrer">https://x.org</a>' in out


def test_description_html_of_foreign_html_is_sanitized():
    evil = (
        "%3Cdiv%3Ehi%3C%2Fdiv%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E"
        "%3Ca%20href%3D%22javascript%3Ax%22%3Eok%3C%2Fa%3E"
    )
    cal = with_description(f'DESCRIPTION;ALTREP="data:text/html,{evil}":hi ok')
    out = events.description_html(components(cal)[0])
    assert out == '<div>hi</div><a rel="noopener noreferrer">ok</a>'
    cal = with_description(
        "DESCRIPTION:hi",
        "X-ALT-DESC;FMTTYPE=text/html:"
        "<html><body><div onclick=x>hi</div><script>x</script></body></html>",
    )
    assert events.description_html(components(cal)[0]) == "<div>hi</div>"


def test_description_html_ignores_html_that_does_not_match_the_plain_text():
    cal = with_description(
        'DESCRIPTION;ALTREP="data:text/html,%3Cb%3Eold%3C%2Fb%3E":edited elsewhere',
        "X-ALT-DESC;FMTTYPE=text/html:<html><body><b>old</b></body></html>",
    )
    assert events.description_html(components(cal)[0]) == "edited elsewhere"
