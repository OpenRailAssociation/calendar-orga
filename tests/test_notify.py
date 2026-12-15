# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from icalendar import Calendar

from calendarorga import events, notify
from calendarorga.events import EventData, Recurrence

from . import samples
from .conftest import TEST_CONFIG, FakeSMTP

CFG = TEST_CONFIG | {"SMTP_HOST": "smtp.example.org"}
TZ = ZoneInfo("Europe/Berlin")
START = datetime(2026, 12, 15, 10, 0, tzinfo=TZ)
HTML = (
    '<div><strong>Join</strong> <a href="https://x.org">here</a></div>'
    "<ul><li>One</li><li>Two</li></ul>"
)
FIRST = "20261215T090000Z"


def data(**kwargs) -> EventData:
    values = {
        "summary": "Meetup",
        "start": START,
        "end": START + timedelta(hours=1),
        "attendees": ("carol@example.com", "dan@example.com"),
        "recurrence": Recurrence(),
        "location": "Room 1",
        "description": HTML,
        "reminder": 15,
    }
    return EventData(**(values | kwargs))


def ics_of(msg: EmailMessage) -> Calendar:
    """The invitation of a mail, checking that the alternative and the attachment are the same."""
    part = msg.get_body(("calendar",))
    attachment = next(msg.iter_attachments())
    assert attachment.get_content_type() == "application/ics"
    assert part is not None
    assert part.get_content().replace("\r\n", "\n") == attachment.get_content().decode().replace(
        "\r\n", "\n"
    )
    return Calendar.from_ical(part.get_content())


def method_of(msg: EmailMessage) -> str:
    part = msg.get_body(("calendar",))
    assert part is not None
    return part.get_param("method")


def to(messages: list[EmailMessage]) -> list[str]:
    return [str(m["To"]) for m in messages]


# --- new and changed events ------------------------------------------------------------------


def test_new_event_mails_every_attendee_alone_with_three_parts_and_the_invitation():
    cal = events.new_event(data(), CFG)
    messages = notify.build(CFG, cal)
    assert to(messages) == ["carol@example.com", "dan@example.com"]
    msg = messages[0]
    assert str(msg["From"]) == "Example Organisation <calendar-owner@example.org>"
    assert msg["Subject"] == "Invitation: Meetup"
    assert msg["Message-ID"].endswith("@example.org>")
    assert method_of(msg) == "REQUEST"

    plain = msg.get_body(("plain",)).get_content()
    # the description first, the facts below it, no intro text
    assert plain == (
        "Join here (https://x.org)\n\n- One\n- Two\n\n"
        "When: Tue 2026-12-15, 10:00-11:00 CET\nWhere: Room 1\n"
    )

    html = msg.get_body(("html",)).get_content()
    assert html.index("<strong>Join</strong>") < html.index("<strong>When:</strong>")
    assert 'href="https://x.org"' in html
    assert "<ul><li>One</li>" in html

    invitation = ics_of(msg)
    assert str(invitation["METHOD"]) == "REQUEST"
    (event,) = invitation.walk("VEVENT")
    assert str(event["ORGANIZER"]) == "mailto:calendar-owner@example.org"
    assert [a.email for a in events.attendees_of(event)] == ["carol@example.com", "dan@example.com"]
    assert len(event.walk("VALARM")) == 1  # the reminder travels with the invitation
    assert invitation.walk("VTIMEZONE")


def test_event_without_attendees_sends_nothing():
    assert notify.build(CFG, events.new_event(data(attendees=()), CFG)) == []


def test_the_organizer_address_is_never_a_recipient():
    cal = events.new_event(data(attendees=("calendar-owner@example.org", "carol@example.com")), CFG)
    assert to(notify.build(CFG, cal)) == ["carol@example.com"]


def test_update_is_marked_and_whoever_was_removed_gets_a_cancellation_only_for_themselves():
    cal = events.new_event(data(), CFG)
    before = notify.recipients(cal, None)
    events.update_series(cal, data(attendees=("carol@example.com", "erin@example.com")), CFG)
    messages = notify.build(CFG, cal, before=before)
    assert to(messages) == ["carol@example.com", "erin@example.com", "dan@example.com"]

    update, _, removed = messages
    assert update["Subject"] == "Updated invitation: Meetup"
    assert method_of(update) == "REQUEST"

    assert removed["Subject"] == "Cancelled: Meetup"
    assert method_of(removed) == "CANCEL"
    (event,) = ics_of(removed).walk("VEVENT")
    assert str(event["STATUS"]) == "CANCELLED"
    assert [a.email for a in events.attendees_of(event)] == ["dan@example.com"]
    assert not event.walk("VALARM")


def test_text_is_escaped_in_html_and_headers_stay_on_one_line():
    cal = events.new_event(
        data(
            summary="<b>Hi</b>\nBcc: evil@example.com",
            location="A & B",
            description="<div>ok</div><script>alert(1)</script>",
        ),
        CFG,
    )
    msg = notify.build(CFG, cal)[0]
    assert msg["Subject"] == "Invitation: <b>Hi</b> Bcc: evil@example.com"
    assert "Bcc" not in msg
    html = msg.get_body(("html",)).get_content()
    assert "<script>" not in html
    assert "A &amp; B" in html


def test_unusable_address_of_a_foreign_event_is_skipped():
    ics = samples.single().replace("mailto:bob@example.com", "mailto:bob smith@example.com")
    cal = Calendar.from_ical(ics)
    assert to(notify.build(CFG, cal)) == ["alice@example.com"]


# --- cancelling ---------------------------------------------------------------------------------


def test_cancelling_the_series_sends_cancel_for_everything():
    cal = Calendar.from_ical(samples.weekly())
    events.cancel_series(cal, CFG)
    messages = notify.build(CFG, cal, cancelled=True)
    assert to(messages) == ["alice@example.com", "bob@example.com"]
    msg = messages[0]
    assert msg["Subject"] == "Cancelled: Weekly sync"
    assert method_of(msg) == "CANCEL"
    plain = msg.get_body(("plain",)).get_content()
    assert plain.startswith("When: ")  # no description: the facts come first, no intro text
    invitation = ics_of(msg)
    assert len(invitation.walk("VEVENT")) == 3  # master and both overrides
    assert {str(e["STATUS"]) for e in invitation.walk("VEVENT")} == {"CANCELLED"}


def test_cancelling_one_date_sends_only_that_occurrence():
    cal = Calendar.from_ical(samples.weekly())
    before = notify.recipients(cal, FIRST)
    events.cancel_occurrence(cal, FIRST, CFG)
    msg = notify.build(CFG, cal, rid=FIRST, cancelled=True, before=before)[0]
    assert method_of(msg) == "CANCEL"
    (event,) = ics_of(msg).walk("VEVENT")
    assert events.rid_key(events.dt_of(event, "RECURRENCE-ID")) == FIRST
    assert str(event["STATUS"]) == "CANCELLED"
    plain = msg.get_body(("plain",)).get_content()
    assert "Repeats" not in plain
    assert "Tue 2026-12-15, 10:00-11:00 CET" in plain


# --- recurring events ----------------------------------------------------------------------------


def test_series_mail_says_how_it_repeats_and_carries_all_components():
    cal = events.new_event(data(recurrence=Recurrence("weekly", count=4)), CFG)
    msg = notify.build(CFG, cal)[0]
    assert "Repeats: Every week, 4 times" in msg.get_body(("plain",)).get_content()
    assert "RRULE" in ics_of(msg).walk("VEVENT")[0]


def test_changing_one_date_sends_just_its_override():
    cal = Calendar.from_ical(samples.weekly())
    before = notify.recipients(cal, FIRST)
    events.update_occurrence(cal, FIRST, data(summary="Weekly sync (special)"), CFG)
    messages = notify.build(CFG, cal, rid=FIRST, before=before)
    # carol and dan are the new attendees of this date, alice and bob are removed from it
    assert to(messages) == [
        "carol@example.com",
        "dan@example.com",
        "alice@example.com",
        "bob@example.com",
    ]
    request, _, cancel, _ = messages
    assert request["Subject"] == "Updated invitation: Weekly sync (special)"
    (event,) = ics_of(request).walk("VEVENT")
    assert events.rid_key(events.dt_of(event, "RECURRENCE-ID")) == FIRST
    assert method_of(cancel) == "CANCEL"


# --- sending -------------------------------------------------------------------------------------


def _patch(monkeypatch, smtp: FakeSMTP) -> None:
    monkeypatch.setattr(notify, "_connect", smtp.connect)


def test_send_reports_the_addresses_that_failed_and_still_sends_the_others(monkeypatch):
    smtp = FakeSMTP()
    smtp.fail_for = {"carol@example.com"}
    _patch(monkeypatch, smtp)
    cal = events.new_event(data(), CFG)
    assert notify.notify(CFG, cal) == ["carol@example.com"]
    assert smtp.to() == ["dan@example.com"]


def test_send_reports_everybody_if_the_server_is_down(monkeypatch):
    smtp = FakeSMTP()
    smtp.down = True
    _patch(monkeypatch, smtp)
    cal = events.new_event(data(), CFG)
    assert notify.notify(CFG, cal) == ["carol@example.com", "dan@example.com"]


def test_nothing_to_send_does_not_even_connect(monkeypatch):
    def refuse(cfg):
        msg = "connected without a mail to send"
        raise AssertionError(msg)

    monkeypatch.setattr(notify, "_connect", refuse)
    assert notify.notify(CFG, events.new_event(data(attendees=()), CFG)) == []


def test_enabled_follows_smtp_host():
    assert notify.enabled(CFG)
    assert not notify.enabled(TEST_CONFIG | {"SMTP_HOST": ""})
    assert not notify.enabled(TEST_CONFIG)
