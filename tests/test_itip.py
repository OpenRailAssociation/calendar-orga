# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

import email
import email.policy

import pytest
from icalendar import Calendar

from calendarorga import events, itip

from . import mails, samples

FIRST = "20261215T090000Z"
OPEN_DATE = "20261215T100000"  # RECURRENCE-ID as the attendee writes it (Berlin time)
MOVED_DATE = "20261222T100000"


def replies(raw: bytes) -> list[Calendar]:
    return itip.extract_replies(email.message_from_bytes(raw, policy=email.policy.default))


def apply(stored: str, ics: str, sender: str = "alice@example.com"):
    cal = Calendar.from_ical(stored)
    changes = itip.apply_reply(cal, Calendar.from_ical(ics), sender)
    return cal, changes


def answers(component) -> dict[str, str]:
    return {a.email: a.partstat for a in events.attendees_of(component)}


# --- finding replies in emails ------------------------------------------------------------------


@pytest.mark.parametrize("vendor", [mails.outlook, mails.gmail, mails.thunderbird])
def test_replies_are_found_whatever_the_wrapping(vendor):
    found = replies(vendor(mails.reply_ics()))
    assert len(found) >= 1
    assert all(itip.reply_uid(r) == "single-1" for r in found)
    assert str(found[0].walk("VEVENT")[0]["ATTENDEE"].params["PARTSTAT"]) == "DECLINED"


def test_other_mail_and_other_methods_are_not_replies():
    assert replies(mails.plain()) == []
    assert replies(mails.outlook(mails.reply_ics(method="REQUEST"))) == []
    assert replies(mails.outlook(mails.reply_ics(method="CANCEL"))) == []


def test_broken_calendar_parts_are_ignored():
    assert replies(mails.outlook("this is not a calendar")) == []


def test_reply_without_uid():
    reply = Calendar.from_ical(mails.reply_ics().replace("UID:single-1\r\n", ""))
    with pytest.raises(itip.ReplyError, match="no UID"):
        itip.reply_uid(reply)


# --- applying -----------------------------------------------------------------------------------


def test_answer_is_applied_and_nothing_else_changes():
    cal, changes = apply(samples.single(), mails.reply_ics())
    (event,) = cal.walk("VEVENT")
    assert changes == [(None, "alice@example.com: declined")]
    assert answers(event) == {"alice@example.com": "DECLINED", "bob@example.com": "ACCEPTED"}
    before = Calendar.from_ical(samples.single()).walk("VEVENT")[0]
    for name in ("SEQUENCE", "SUMMARY", "DTSTART", "ORGANIZER", "X-CUSTOM"):
        assert event[name] == before[name]
    assert events.attendees_of(event)[0].name == "Alice"


def test_an_answer_that_is_already_there_changes_nothing():
    _, changes = apply(samples.single(), mails.reply_ics(partstat="NEEDS-ACTION"))
    assert changes == []
    _, changes = apply(
        samples.single(),
        mails.reply_ics(attendee="bob@example.com", partstat="ACCEPTED"),
        "bob@example.com",
    )
    assert changes == []


def test_address_case_does_not_matter():
    ics = mails.reply_ics(attendee="Alice@Example.COM")
    _, changes = apply(samples.single(), ics, "alice@example.com")
    assert changes == [(None, "alice@example.com: declined")]


@pytest.mark.parametrize(
    ("ics", "sender", "message"),
    [
        (mails.reply_ics(), "mallory@example.com", "was sent by mallory@example.com"),
        (mails.reply_ics(attendee="eve@example.com"), "eve@example.com", "not an attendee"),
        (mails.reply_ics(uid="other"), "alice@example.com", "another event"),
        (mails.reply_ics(partstat="DELEGATED"), "alice@example.com", "unsupported answer"),
    ],
)
def test_replies_that_must_not_be_applied(ics, sender, message):
    with pytest.raises(itip.ReplyError, match=message):
        apply(samples.single(), ics, sender)


def test_reply_older_than_the_event_is_rejected():
    with pytest.raises(itip.ReplyError, match="older than the last change"):
        apply(samples.single(seq=2), mails.reply_ics(seq=1))
    _, changes = apply(samples.single(seq=2), mails.reply_ics(seq=2))
    assert changes


def test_reply_to_one_occurrence_creates_its_override():
    cal, changes = apply(samples.weekly(), mails.reply_ics(uid="weekly-1", rid=OPEN_DATE, seq=1))
    assert changes == [(FIRST, "alice@example.com: declined")]
    assert answers(events.find_override(cal, FIRST))["alice@example.com"] == "DECLINED"
    assert answers(events.master_of(cal))["alice@example.com"] == "NEEDS-ACTION"  # series unchanged


def test_reply_to_an_existing_override():
    ics = mails.reply_ics(uid="weekly-1", rid=MOVED_DATE, partstat="ACCEPTED", seq=2)
    cal, changes = apply(samples.weekly(), ics)
    assert changes == [("20261222T090000Z", "alice@example.com: accepted")]
    assert answers(events.find_override(cal, "20261222T090000Z"))["alice@example.com"] == "ACCEPTED"


def test_series_answer_fills_in_only_the_open_occurrences():
    cal, changes = apply(
        samples.weekly(), mails.reply_ics(uid="weekly-1", partstat="ACCEPTED", seq=2)
    )
    assert changes == [(None, "alice@example.com: accepted")]
    assert answers(events.master_of(cal))["alice@example.com"] == "ACCEPTED"
    # the cancelled date had no answer yet, the moved date was declined on purpose
    assert answers(events.find_override(cal, "20261229T090000Z"))["alice@example.com"] == "ACCEPTED"
    assert answers(events.find_override(cal, "20261222T090000Z"))["alice@example.com"] == "DECLINED"


def test_reply_for_a_date_the_series_does_not_have():
    with pytest.raises(itip.ReplyError, match="no such occurrence"):
        apply(samples.weekly(), mails.reply_ics(uid="weekly-1", rid="20261208T100000", seq=2))
    with pytest.raises(itip.ReplyError, match="does not repeat"):
        apply(samples.single(), mails.reply_ics(rid=OPEN_DATE))


def test_this_and_following_is_not_supported():
    ics = mails.reply_ics(uid="weekly-1", rid=OPEN_DATE, seq=2).replace(
        "RECURRENCE-ID;", "RECURRENCE-ID;RANGE=THISANDFUTURE;"
    )
    with pytest.raises(itip.ReplyError, match="this and following"):
        apply(samples.weekly(), ics)
