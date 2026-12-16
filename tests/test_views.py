# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

from bs4 import BeautifulSoup
from icalendar import Calendar

from calendarorga import caldavio, events, notify

from . import samples
from .conftest import TEST_CONFIG, entries, login

CFG = TEST_CONFIG

FIRST = "20261215T090000Z"
MOVED = "20261222T090000Z"
CANCELLED = "20261229T090000Z"


def soup(response) -> BeautifulSoup:
    return BeautifulSoup(response.get_data(as_text=True), "html.parser")


def text(response) -> str:
    return soup(response).get_text(" ", strip=True)


def etag(server, uid, cal="public") -> str:
    return server.store[cal][uid][1]


def form(**changes) -> dict:
    values = {
        "calendar": "public",
        "summary": "Meetup",
        "start": "2026-12-20T10:00",
        "end": "2026-12-20T11:00",
        "location": "",
        "description": "",
        "attendees": "carol@example.com",
        "recurrence": "none",
        "reminder": "15",
    }
    return {k: v for k, v in (values | changes).items() if v is not None}


def vevents(server, uid, cal="public") -> list:
    return list(server.get(cal, uid).walk("VEVENT"))


# --- reading ------------------------------------------------------------------------------------


def test_status_is_open_and_ok(client, server):
    response = client.get("/status")
    assert (response.status_code, response.get_data(as_text=True)) == (200, "OK\n")


def test_status_when_nextcloud_is_down(client, server):
    server.down = True
    response = client.get("/status")
    assert response.status_code == 503
    assert response.get_data(as_text=True).startswith("CRITICAL: calendar public")


def test_list_shows_occurrences_with_answers(member, server):
    server.add("public", samples.single())
    server.add("public", samples.weekly())
    page = text(member.get("/c/public/?from=2026-12-14&weeks=3"))
    assert "Board call" in page
    assert "Weekly sync (later)" in page
    assert page.count("Weekly sync") == 3  # 15th, the moved 22nd, and the cancelled 29th
    assert "cancelled" in page
    assert "1 needs action, 1 accepted" in page
    assert "Tue 2026-12-15, 10:00-11:00 CET" in page


def test_list_is_limited_to_the_time_range(member, server):
    server.add("public", samples.single())
    assert "Board call" not in text(member.get("/c/public/?from=2027-02-01"))
    assert "No events in this period" in text(member.get("/c/public/?from=2027-02-01"))
    # a broken date falls back to today and a silly number of weeks is capped
    assert member.get("/c/public/?from=bad&weeks=100000").status_code == 200


def test_list_skips_broken_events(member, server):
    server.add("public", samples.single())
    server.put("public", "broken", "this is not a calendar")
    assert "Board call" in text(member.get("/c/public/?from=2026-12-14"))


def test_list_when_nextcloud_is_down(member, server):
    server.down = True
    response = member.get("/c/public/")
    assert response.status_code == 503
    assert "not available" in text(response)


def test_detail_of_a_single_event(member, server):
    uid = server.add("public", samples.single(organizer="mailto:max@example.org"))
    response = member.get(f"/c/public/e/{uid}/")
    page = text(response)
    assert "Board call" in page
    assert "Video room" in page
    assert "Alice <alice@example.com> needs action" in page
    assert "bob@example.com accepted" in page
    assert "created by max@example.org" in page  # a foreign organizer is pointed out
    assert "Edit" in page
    assert "Cancel event" in page


def test_detail_of_the_series_lists_the_next_dates(member, server):
    uid = server.add("public", samples.weekly())
    page = text(member.get(f"/c/public/e/{uid}/"))
    assert "Every week, 6 times" in page
    assert "Next dates" in page
    assert "Edit the whole series" in page
    assert "Edit this date" not in page


def test_detail_of_one_occurrence_shows_its_own_answers(member, server):
    uid = server.add("public", samples.weekly())
    response = member.get(f"/c/public/e/{uid}/?rid={MOVED}")
    page = text(response)
    assert "Weekly sync (later)" in page
    assert "alice@example.com declined" in page
    assert "Edit this date" in page
    assert "Edit the whole series" in page
    assert "Cancel this date" in page
    assert "Cancel event" in page


def test_detail_of_a_cancelled_occurrence_offers_no_actions(member, server):
    uid = server.add("public", samples.weekly())
    page = text(member.get(f"/c/public/e/{uid}/?rid={CANCELLED}"))
    assert "cancelled" in page
    assert "Actions" not in page


def test_detail_unknown_event_or_date(member, server):
    uid = server.add("public", samples.weekly())
    assert member.get("/c/public/e/nope/").status_code == 404
    assert member.get(f"/c/public/e/{uid}/?rid=20260101T000000Z").status_code == 404
    assert member.get(f"/c/public/e/{uid}/?rid=junk").status_code == 404


# --- creating -----------------------------------------------------------------------------------


def test_create_event(member, server, app):
    response = member.post(
        "/new", data=form(location="Room 1", attendees="carol@example.com\nDan@Example.com")
    )
    uid = server.only_uid("public")
    assert response.status_code == 302
    assert response.headers["Location"] == f"/c/public/e/{uid}/"
    (event,) = vevents(server, uid)
    assert str(event["SUMMARY"]) == "Meetup"
    assert event["DTSTART"].dt.isoformat() == "2026-12-20T10:00:00+01:00"
    assert str(event["ORGANIZER"]) == "mailto:calendar-owner@example.org"
    assert [a.email for a in events.attendees_of(event)] == ["carol@example.com", "dan@example.com"]
    (entry,) = entries(app)
    assert (entry.action, entry.calendar_id, entry.uid) == ("create", "public", uid)
    assert entry.actor == "Max Mehl <max@example.org>"
    assert 'Created "Meetup"' in entry.summary
    assert "event was created" in text(member.get(response.headers["Location"]))


def test_create_all_day_event_includes_the_last_day(member, server):
    member.post("/new", data=form(all_day="y", start="2026-12-20T00:00", end="2026-12-21T00:00"))
    (event,) = vevents(server, server.only_uid("public"))
    assert event["DTSTART"].to_ical() == b"20261220"
    assert event["DTEND"].to_ical() == b"20261222"  # exclusive


def test_create_recurring_event(member, server):
    member.post("/new", data=form(recurrence="biweekly", count="5"))
    rule = vevents(server, server.only_uid("public"))[0]["RRULE"]
    assert set(rule.to_ical().decode().split(";")) == {"FREQ=WEEKLY", "INTERVAL=2", "COUNT=5"}


def test_create_form_offers_only_the_users_calendars(member, client):
    page = soup(member.get("/new?calendar=public"))
    assert [o["value"] for o in page.select("select[name=calendar] option")] == ["public"]


def test_cannot_create_in_a_calendar_of_another_group(member, server, app):
    response = member.post("/new", data=form(calendar="internal"))
    assert response.status_code == 200  # form shown again with an error
    assert "Not a valid choice" in text(response)
    assert not server.store["internal"]
    assert not entries(app)


def test_create_validates_the_form(member, server):
    cases = {
        "attendees": ("not-an-address", "not a valid email address"),
        "end": ("2026-12-20T09:00", "end must be after the start"),
        "summary": ("", "required"),
    }
    for field, (value, message) in cases.items():
        response = member.post("/new", data=form(**{field: value}))
        assert message in text(response).replace("This field is required", "required"), field
    own = member.post("/new", data=form(attendees="calendar-owner@example.org"))
    assert "own address cannot be an attendee" in text(own)
    both = member.post("/new", data=form(recurrence="weekly", count="3", until="2027-01-31"))
    assert "either an end date or a number" in text(both)
    assert not server.store["public"]


def test_create_when_nextcloud_is_down(member, server, app):
    server.down = True
    response = member.post("/new", data=form())
    assert response.status_code == 200
    assert "Nextcloud is not available" in text(response)
    assert not entries(app)


# --- editing ------------------------------------------------------------------------------------


def test_edit_form_is_filled_from_the_event(member, server):
    uid = server.add("public", samples.weekly())
    page = soup(member.get(f"/c/public/e/{uid}/edit"))
    assert page.select_one("input[name=summary]")["value"] == "Weekly sync"
    assert page.select_one("input[name=start]")["value"] == "2026-12-15T10:00"
    assert page.select_one("textarea[name=attendees]").text.split() == [
        "alice@example.com",
        "bob@example.com",
    ]
    assert page.select_one("select[name=recurrence] option[selected]")["value"] == "weekly"
    assert page.select_one("input[name=count]")["value"] == "6"
    assert page.select_one("input[name=etag]")["value"] == etag(server, uid)
    assert page.select_one("select[name=calendar]") is None


def test_edit_a_single_event(member, server, app):
    uid = server.add("public", samples.single(organizer="mailto:max@example.org", seq=2))
    response = member.post(
        f"/c/public/e/{uid}/edit",
        data=form(summary="Board call 2", attendees="alice@example.com", etag=etag(server, uid)),
    )
    assert response.headers["Location"] == f"/c/public/e/{uid}/"
    (event,) = vevents(server, uid)
    assert str(event["SUMMARY"]) == "Board call 2"
    assert int(event["SEQUENCE"]) == 3
    assert str(event["ORGANIZER"]) == "mailto:calendar-owner@example.org"
    assert [a.email for a in events.attendees_of(event)] == ["alice@example.com"]
    (entry,) = entries(app)
    assert (entry.action, entry.recurrence_id) == ("update", None)
    assert 'Edited event "Board call 2"' in entry.summary


def test_edit_the_series(member, server, app):
    uid = server.add("public", samples.weekly())
    member.post(
        f"/c/public/e/{uid}/edit",
        data=form(summary="Renamed", recurrence="weekly", count="6", attendees="alice@example.com"),
    )
    master = events.master_of(server.get("public", uid))
    assert str(master["SUMMARY"]) == "Renamed"
    assert int(master["SEQUENCE"]) == 2
    assert 'Edited the series "Renamed"' in entries(app)[0].summary


def test_edit_one_occurrence(member, server, app):
    uid = server.add("public", samples.weekly())
    response = member.post(
        f"/c/public/e/{uid}/edit?rid={FIRST}",
        data=form(
            summary="Special",
            start="2026-12-15T14:00",
            end="2026-12-15T15:00",
            etag=etag(server, uid),
        )
        | {"attendees": "alice@example.com\nbob@example.com"},
    )
    assert response.headers["Location"] == f"/c/public/e/{uid}/?rid={FIRST}"
    cal = server.get("public", uid)
    assert str(events.master_of(cal)["SUMMARY"]) == "Weekly sync"
    assert events.occurrence(cal, FIRST, CFG).summary == "Special"
    (entry,) = entries(app)
    assert entry.recurrence_id == FIRST
    assert "this occurrence of" in entry.summary


def test_edit_form_of_an_occurrence_has_no_recurrence_fields(member, server):
    uid = server.add("public", samples.weekly())
    page = soup(member.get(f"/c/public/e/{uid}/edit?rid={MOVED}"))
    assert page.select_one("input[name=summary]")["value"] == "Weekly sync (later)"
    assert page.select_one("input[name=start]")["value"] == "2026-12-22T12:00"
    assert page.select_one("select[name=recurrence]") is None


def test_edit_keeps_a_custom_rule(member, server):
    uid = server.add("public", samples.custom_rule())
    page = soup(member.get(f"/c/public/e/{uid}/edit"))
    assert page.select_one("select[name=recurrence]") is None
    assert "cannot be changed here" in page.get_text()
    member.post(
        f"/c/public/e/{uid}/edit", data=form(summary="Renamed", attendees="") | {"recurrence": None}
    )
    master = events.master_of(server.get("public", uid))
    assert str(master["SUMMARY"]) == "Renamed"
    assert master["RRULE"].to_ical() == b"FREQ=WEEKLY;BYDAY=TU,TH"


def test_edit_all_day_event_shows_the_included_end_date(member, server):
    uid = server.add("public", samples.allday())
    page = soup(member.get(f"/c/public/e/{uid}/edit"))
    assert page.select_one("input[name=all_day]").has_attr("checked")
    assert page.select_one("input[name=end]")["value"] == "2026-12-16T00:00"


def test_edit_refuses_a_stale_version(member, server, app):
    uid = server.add("public", samples.single())
    stale = etag(server, uid)
    server.put("public", uid, server.store["public"][uid][0])  # somebody saved in between
    response = member.post(f"/c/public/e/{uid}/edit", data=form(etag=stale), follow_redirects=True)
    assert "Somebody else changed this event" in text(response)
    assert str(vevents(server, uid)[0]["SUMMARY"]) == "Board call"
    assert not entries(app)


def test_edit_refuses_a_change_that_happens_during_the_save(member, server, app, monkeypatch):
    uid = server.add("public", samples.single())
    real_get = caldavio.get

    def racing_get(cfg, cal_cfg, uid_):
        resource = real_get(cfg, cal_cfg, uid_)
        server.put("public", uid_, server.store["public"][uid_][0])  # lost the race after reading
        return resource

    monkeypatch.setattr(caldavio, "get", racing_get)
    response = member.post(f"/c/public/e/{uid}/edit", data=form(), follow_redirects=True)
    assert "Somebody else changed this event" in text(response)
    assert not entries(app)


def test_edit_unknown_event_and_date(member, server):
    uid = server.add("public", samples.single())
    assert member.post("/c/public/e/nope/edit", data=form()).status_code == 404
    assert member.get(f"/c/public/e/{uid}/edit?rid={FIRST}").status_code == 404


def test_edit_when_nextcloud_is_down_during_the_save(member, server, app, monkeypatch):
    uid = server.add("public", samples.single())

    def failing_save(self, cal):
        msg = "down"
        raise caldavio.CalDAVError(msg)

    monkeypatch.setattr(caldavio.Resource, "save", failing_save)
    response = member.post(f"/c/public/e/{uid}/edit", data=form(etag=etag(server, uid)))
    assert "Nextcloud is not available" in text(response)
    assert not entries(app)


# --- cancelling ---------------------------------------------------------------------------------


def test_cancel_a_single_event(member, server, app):
    uid = server.add("public", samples.single(organizer="mailto:max@example.org", seq=1))
    response = member.post(f"/c/public/e/{uid}/cancel", data={"etag": etag(server, uid)})
    assert response.headers["Location"] == f"/c/public/e/{uid}/"
    (event,) = vevents(server, uid)
    assert str(event["STATUS"]) == "CANCELLED"
    assert int(event["SEQUENCE"]) == 2
    assert str(event["ORGANIZER"]) == "mailto:calendar-owner@example.org"
    (entry,) = entries(app)
    assert entry.action == "cancel"
    assert 'Cancelled event "Board call"' in entry.summary
    page = text(member.get(response.headers["Location"]))
    assert "cancelled" in page
    assert "Cancel event" not in page


def test_cancel_one_occurrence(member, server, app):
    uid = server.add("public", samples.weekly())
    response = member.post(
        f"/c/public/e/{uid}/cancel", data={"rid": FIRST, "etag": etag(server, uid)}
    )
    assert response.headers["Location"] == f"/c/public/e/{uid}/?rid={FIRST}"
    master = events.master_of(server.get("public", uid))
    assert "STATUS" not in master
    assert "EXDATE" not in master
    override = events.find_override(server.get("public", uid), FIRST)
    assert str(override["STATUS"]) == "CANCELLED"
    (entry,) = entries(app)
    assert (entry.recurrence_id, "this occurrence of" in entry.summary) == (FIRST, True)


def test_cancel_the_series(member, server, app):
    uid = server.add("public", samples.weekly())
    member.post(f"/c/public/e/{uid}/cancel", data={"etag": etag(server, uid)})
    assert {str(c["STATUS"]) for c in vevents(server, uid)} == {"CANCELLED"}
    assert 'Cancelled the series "Weekly sync"' in entries(app)[0].summary


def test_cancel_refuses_a_stale_version(member, server, app):
    uid = server.add("public", samples.single())
    stale = etag(server, uid)
    server.put("public", uid, server.store["public"][uid][0])
    response = member.post(f"/c/public/e/{uid}/cancel", data={"etag": stale}, follow_redirects=True)
    assert "Somebody else changed this event" in text(response)
    assert "STATUS" not in vevents(server, uid)[0]
    assert not entries(app)


def test_cancel_unknown_event_or_date(member, server):
    uid = server.add("public", samples.weekly())
    assert member.post("/c/public/e/nope/cancel").status_code == 404
    assert (
        member.post(f"/c/public/e/{uid}/cancel", data={"rid": "20260101T000000Z"}).status_code
        == 404
    )
    assert member.post(f"/c/public/e/{uid}/cancel", data={"rid": "bad"}).status_code == 404


def test_cancel_requires_login(client, server):
    assert client.post("/c/public/e/x/cancel").status_code == 302


# --- log ----------------------------------------------------------------------------------------


def test_log_lists_the_changes_of_one_calendar_newest_first(client, server, app):
    login(client, ["admins"])
    client.post("/new", data=form(summary="First"))
    client.post("/new", data=form(summary="Second", calendar="internal"))
    uid = server.only_uid("public")
    client.post(f"/c/public/e/{uid}/cancel")
    page = soup(client.get("/c/public/log"))
    rows = [tr.get_text(" ", strip=True) for tr in page.select("tbody tr")]
    assert len(rows) == 2
    assert 'Cancelled event "First"' in rows[0]
    assert 'Created "First"' in rows[1]
    assert "Max Mehl <max@example.org>" in rows[0]
    assert "Second" not in page.get_text()
    assert "Second" in text(client.get("/c/internal/log"))


def test_log_when_empty(member):
    assert "Nothing has been changed yet" in text(member.get("/c/public/log"))


def _triggers(server) -> list[str]:
    (event,) = vevents(server, server.only_uid("public"))
    return [a["TRIGGER"].to_ical().decode() for a in event.walk("VALARM")]


def test_create_adds_a_reminder_of_15_minutes_by_default(member, server):
    member.post("/new", data=form())
    assert _triggers(server) == ["-PT15M"]


def test_create_reminder_is_configurable(member, server):
    member.post("/new", data=form(reminder="1440"))
    assert _triggers(server) == ["-P1D"]


def test_create_reminder_can_be_disabled(member, server):
    member.post("/new", data=form(reminder="off"))
    assert _triggers(server) == []


def test_edit_leaves_the_reminder_alone(member, server):
    member.post("/new", data=form())
    uid = server.only_uid("public")
    page = soup(member.get(f"/c/public/e/{uid}/edit"))
    assert not page.select("select[name=reminder]")
    member.post(f"/c/public/e/{uid}/edit", data=form(summary="Renamed", reminder="off"))
    assert _triggers(server) == ["-PT15M"]


# --- description: rich text -----------------------------------------------------------------------

RICH = '<div><strong>Join</strong> <a href="https://x.org">here</a><script>x()</script></div>'


def test_create_stores_the_sanitized_description_in_three_forms(member, server):
    member.post("/new", data=form(description=RICH))
    (event,) = vevents(server, server.only_uid("public"))
    assert str(event["DESCRIPTION"]) == "Join here (https://x.org)"
    assert "script" not in str(event["X-ALT-DESC"])
    assert "<strong>Join</strong>" in str(event["X-ALT-DESC"])
    assert "ALTREP" in event["DESCRIPTION"].params


def test_detail_shows_the_formatting_as_real_markup(member, server):
    member.post("/new", data=form(description=RICH))
    uid = server.only_uid("public")
    page = soup(member.get(f"/c/public/e/{uid}/"))
    description = page.select_one("div.description")
    assert description.select_one("strong").get_text() == "Join"
    link = description.select_one("a")
    assert link["href"] == "https://x.org"
    assert set(link["rel"]) == {"noopener", "noreferrer"}
    assert not description.select("script")


def test_detail_keeps_foreign_html_inert(member, server):
    evil = samples.single().replace(
        "DESCRIPTION:Quarterly board call",
        "DESCRIPTION:hi\nX-ALT-DESC;FMTTYPE=text/html:<html><body>hi<script>alert(1)</script>"
        '<img src=x onerror=alert(1)><a href="javascript:alert(1)">x</a></body></html>',
    )
    uid = server.add("public", evil)
    html = member.get(f"/c/public/e/{uid}/").get_data(as_text=True)
    assert "<script>alert" not in html
    assert "onerror" not in html
    assert "javascript:" not in html


def test_plain_description_of_other_clients_is_shown_escaped_and_linked(member, server):
    other = samples.single().replace(
        "DESCRIPTION:Quarterly board call", "DESCRIPTION:Call <b>now</b> https://x.org"
    )
    uid = server.add("public", other)
    description = soup(member.get(f"/c/public/e/{uid}/")).select_one("div.description")
    assert description.select_one("b") is None
    assert "<b>now</b>" in description.get_text()
    assert description.select_one("a")["href"] == "https://x.org"


def test_form_has_the_editor_and_the_description_as_hidden_input(member):
    page = soup(member.get("/new"))
    editor = page.select_one("trix-editor#description-editor")
    assert editor["input"] == "description"
    assert page.select_one("label[for=description-editor]").get_text() == "Description"
    assert page.select_one("input[type=hidden][name=description]") is not None
    sources = [s["src"] for s in page.select("script")]
    assert sources == ["/static/description-editor.js", "/static/vendor/trix/trix.umd.min.js"]
    assert all(s.get("src") for s in page.select("script"))  # no inline script (CSP)
    assert page.select_one("meta[name=csp-nonce]")["content"]


def test_edit_form_is_prefilled_with_the_html_and_saves_it_again(member, server):
    member.post("/new", data=form(description=RICH))
    uid = server.only_uid("public")
    page = soup(member.get(f"/c/public/e/{uid}/edit"))
    value = page.select_one("input[name=description]")["value"]
    assert "<strong>Join</strong>" in value
    assert "script" not in value
    member.post(
        f"/c/public/e/{uid}/edit",
        data=form(description=value, summary="Renamed")
        | {"etag": page.select_one("[name=etag]")["value"]},
    )
    (event,) = vevents(server, uid)
    assert str(event["SUMMARY"]) == "Renamed"
    assert str(event["DESCRIPTION"]) == "Join here (https://x.org)"


def test_edit_form_prefills_plain_descriptions_of_other_clients(member, server):
    uid = server.add("public", samples.single())
    page = soup(member.get(f"/c/public/e/{uid}/edit"))
    assert page.select_one("input[name=description]")["value"] == "Quarterly board call"


# --- the app sends the invitations itself (SMTP_HOST set) -----------------------------------------


def methods(mail) -> list[str]:
    return [m.get_body(("calendar",)).get_param("method") for m in mail.sent]


def test_create_mails_the_attendees_and_says_so(member, server, mail):
    response = member.post(
        "/new", data=form(attendees="carol@example.com\ndan@example.com"), follow_redirects=True
    )
    assert "Invitations are sent by email." in text(response)
    assert mail.to() == ["carol@example.com", "dan@example.com"]
    assert methods(mail) == ["REQUEST", "REQUEST"]
    assert mail.sent[0]["Subject"] == "Invitation: Meetup"


def test_without_smtp_host_nextcloud_sends_and_the_app_does_not(member, server, monkeypatch):
    def refuse(cfg):
        msg = "the app must not send mail without SMTP_HOST"
        raise AssertionError(msg)

    monkeypatch.setattr(notify, "_connect", refuse)
    response = member.post("/new", data=form(), follow_redirects=True)
    assert "Invitations are sent by Nextcloud." in text(response)


def test_edit_mails_an_update_and_cancels_for_removed_attendees(member, server, mail):
    member.post("/new", data=form(attendees="carol@example.com\ndan@example.com"))
    uid = server.only_uid("public")
    mail.sent.clear()
    page = soup(member.get(f"/c/public/e/{uid}/edit"))
    response = member.post(
        f"/c/public/e/{uid}/edit",
        data=form(summary="Renamed", attendees="carol@example.com")
        | {"etag": page.select_one("[name=etag]")["value"]},
        follow_redirects=True,
    )
    assert "Attendees are notified by email." in text(response)
    assert mail.to() == ["carol@example.com", "dan@example.com"]
    assert methods(mail) == ["REQUEST", "CANCEL"]
    assert mail.sent[0]["Subject"] == "Updated invitation: Renamed"
    assert mail.sent[1]["Subject"] == "Cancelled: Renamed"


def test_cancel_mails_a_cancellation(member, server, mail):
    uid = server.add("public", samples.single())
    member.post(f"/c/public/e/{uid}/cancel", data={"etag": etag(server, uid)})
    assert mail.to() == ["alice@example.com", "bob@example.com"]
    assert methods(mail) == ["CANCEL", "CANCEL"]


def test_cancelling_one_date_mails_only_that_date(member, server, mail):
    uid = server.add("public", samples.weekly())
    member.post(f"/c/public/e/{uid}/cancel", data={"etag": etag(server, uid), "rid": FIRST})
    assert methods(mail) == ["CANCEL", "CANCEL"]
    invitation = Calendar.from_ical(mail.sent[0].get_body(("calendar",)).get_content())
    (event,) = invitation.walk("VEVENT")
    assert events.rid_key(events.dt_of(event, "RECURRENCE-ID")) == FIRST


def test_a_failed_mail_is_reported_but_the_change_is_saved(member, server, mail, app):
    mail.fail_for = {"dan@example.com"}
    response = member.post(
        "/new", data=form(attendees="carol@example.com\ndan@example.com"), follow_redirects=True
    )
    page = text(response)
    assert "did not get their email: dan@example.com" in page
    assert mail.to() == ["carol@example.com"]
    assert server.only_uid("public")  # the event exists
    assert [e.action for e in entries(app)] == ["create"]


def test_unreachable_smtp_server_is_reported(member, server, mail):
    mail.down = True
    page = text(member.post("/new", data=form(), follow_redirects=True))
    assert "did not get their email: carol@example.com" in page
    assert server.only_uid("public")
