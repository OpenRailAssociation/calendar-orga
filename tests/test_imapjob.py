# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest

from calendarorga import app as app_module
from calendarorga import caldavio, events, imapjob

from . import mails, samples
from .conftest import NOW, entries


@dataclass
class Message:
    raw: bytes
    seen: bool = False
    deleted: bool = False
    age_days: int = 0


@dataclass
class FakeIMAP:
    """Just enough of imaplib.IMAP4 for the job: one INBOX, other folders to move messages to."""

    inbox: dict[int, Message] = field(default_factory=dict)
    folders: dict[str, list[bytes]] = field(default_factory=dict)
    selected: str = ""
    logged_out: bool = False
    expunged: int = 0

    def add(self, raw: bytes, **kwargs) -> int:
        number = len(self.inbox) + 1
        self.inbox[number] = Message(raw, **kwargs)
        return number

    def create(self, folder: str):
        self.folders.setdefault(folder, [])
        return "OK", [b"created"]

    def select(self, folder: str):
        self.selected = folder
        return "OK", [b"1"]

    def uid(self, command: str, *args):
        if command == "SEARCH":
            charset, *criteria = args
            assert charset is None
            since = criteria[criteria.index("SINCE") + 1]
            assert since == "09-Nov-2026"  # 30 days before NOW, in English whatever the locale
            oldest = datetime.strptime(since, "%d-%b-%Y").date()
            found = [
                str(n)
                for n, m in self.inbox.items()
                if not m.deleted
                and (NOW - timedelta(days=m.age_days)).date() >= oldest
                and not ("UNSEEN" in criteria and m.seen)
            ]
            return "OK", [" ".join(found).encode()]
        number = int(args[0])
        message = self.inbox[number]
        if command == "FETCH":
            assert args[1] == "(BODY.PEEK[])"  # peeking must not mark the message as read
            return "OK", [(f"{number} (BODY[] {{{len(message.raw)}}}".encode(), message.raw), b")"]
        if command == "COPY":
            self.folders[args[1]].append(message.raw)
            return "OK", [b"copied"]
        if command == "STORE":
            assert args[1] == "+FLAGS"
            if args[2] == "(\\Deleted)":
                message.deleted = True
            else:
                assert args[2] == "(\\Seen)"
                message.seen = True
            return "OK", [b"stored"]
        raise AssertionError(command)

    def expunge(self):
        self.expunged += 1
        self.inbox = {n: m for n, m in self.inbox.items() if not m.deleted}
        return "OK", [b"expunged"]

    def logout(self):
        self.logged_out = True
        return "BYE", [b"bye"]


@pytest.fixture(name="mailbox")
def fixture_mailbox(monkeypatch) -> FakeIMAP:
    fake = FakeIMAP()
    monkeypatch.setattr(imapjob, "_connect", lambda cfg: fake)
    return fake


def run(app) -> imapjob.Summary:
    with app.app_context():
        return imapjob.process(app.config)


def answers(server, uid, cal="public", rid=None) -> dict[str, str]:
    stored = server.get(cal, uid)
    component = events.find_override(stored, rid) if rid else events.master_of(stored)
    return {a.email: a.partstat for a in events.attendees_of(component)}


@pytest.mark.parametrize("vendor", [mails.outlook, mails.gmail, mails.thunderbird])
def test_reply_is_applied_logged_and_moved(app, server, mailbox, vendor):
    uid = server.add("public", samples.single())
    mailbox.add(vendor(mails.reply_ics()))
    summary = run(app)
    assert summary == imapjob.Summary(applied=1, rejected=0, ignored=0)
    assert answers(server, uid) == {"alice@example.com": "DECLINED", "bob@example.com": "ACCEPTED"}
    assert mailbox.folders["Processed"] == [mailbox.folders["Processed"][0]]
    assert mailbox.inbox == {}  # moved: deleted and expunged
    assert mailbox.logged_out
    (entry,) = entries(app)
    assert (entry.action, entry.actor) == ("rsvp", "imap:alice@example.com")
    assert (entry.calendar_id, entry.uid, entry.summary) == (
        "public",
        uid,
        "alice@example.com: declined",
    )


def test_reply_to_an_occurrence_is_logged_with_its_key(app, server, mailbox):
    uid = server.add("public", samples.weekly())
    mailbox.add(mails.outlook(mails.reply_ics(uid=uid, rid="20261215T100000", seq=1)))
    run(app)
    assert answers(server, uid, rid="20261215T090000Z")["alice@example.com"] == "DECLINED"
    assert entries(app)[0].recurrence_id == "20261215T090000Z"


def test_event_in_another_calendar_is_found(app, server, mailbox):
    uid = server.add("internal", samples.single())
    mailbox.add(mails.outlook(mails.reply_ics()))
    run(app)
    assert answers(server, uid, cal="internal")["alice@example.com"] == "DECLINED"
    assert entries(app)[0].calendar_id == "internal"


def test_an_answer_that_is_already_there_is_moved_without_a_change(app, server, mailbox):
    uid = server.add("public", samples.single())
    stored = server.store["public"][uid]
    mailbox.add(
        mails.outlook(
            mails.reply_ics(attendee="bob@example.com", partstat="ACCEPTED"), "bob@example.com"
        )
    )
    assert run(app).applied == 1
    assert server.store["public"][uid] == stored  # not saved
    assert not entries(app)
    assert len(mailbox.folders["Processed"]) == 1


def test_other_mail_is_left_alone(app, server, mailbox):
    server.add("public", samples.single())
    number = mailbox.add(mails.plain())
    request = mailbox.add(mails.outlook(mails.reply_ics(method="REQUEST")))
    summary = run(app)
    assert summary == imapjob.Summary(applied=0, rejected=0, ignored=2)
    assert {number, request} <= set(mailbox.inbox)
    assert not mailbox.inbox[number].seen
    assert not mailbox.folders["Processed"]


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (mails.outlook(mails.reply_ics(uid="unknown")), "no calendar has an event"),
        (
            mails.outlook(mails.reply_ics(), "mallory@example.com"),
            "was sent by mallory@example.com",
        ),
        (
            mails.outlook(mails.reply_ics(attendee="eve@example.com"), "eve@example.com"),
            "not an attendee",
        ),
        (mails.outlook(mails.reply_ics(seq=-1)), "older than"),
    ],
)
def test_replies_that_cannot_be_applied_stay_in_place_marked_as_read(
    app, server, mailbox, caplog, raw, text
):
    uid = server.add("public", samples.single())
    stored = server.store["public"][uid]
    number = mailbox.add(raw)
    with caplog.at_level(logging.WARNING):
        summary = run(app)
    assert summary == imapjob.Summary(applied=0, rejected=1, ignored=0)
    assert text in caplog.text
    assert mailbox.inbox[number].seen
    assert not mailbox.folders["Processed"]
    assert server.store["public"][uid] == stored
    assert not entries(app)


def test_a_rejected_reply_is_tried_again_but_only_warned_about_once(app, server, mailbox, caplog):
    number = mailbox.add(mails.outlook(mails.reply_ics()))  # the event does not exist yet
    with caplog.at_level(logging.WARNING):
        run(app)
    assert caplog.text.count("Cannot apply reply") == 1
    caplog.clear()
    uid = server.add("public", samples.single())  # now it does
    with caplog.at_level(logging.WARNING):
        summary = run(app)
    assert summary.applied == 1
    assert caplog.text == ""
    assert answers(server, uid)["alice@example.com"] == "DECLINED"
    assert number not in mailbox.inbox


def test_old_messages_are_not_looked_at(app, server, mailbox):
    server.add("public", samples.single())
    mailbox.add(mails.outlook(mails.reply_ics()), age_days=45)
    assert run(app) == imapjob.Summary()


def test_a_concurrent_change_is_retried_once(app, server, mailbox, monkeypatch):
    uid = server.add("public", samples.single())
    mailbox.add(mails.outlook(mails.reply_ics()))
    real_save = caldavio.Resource.save
    calls = []

    def flaky_save(self, cal):
        calls.append(1)
        if len(calls) == 1:
            raise caldavio.ConflictError
        real_save(self, cal)

    monkeypatch.setattr(caldavio.Resource, "save", flaky_save)
    assert run(app).applied == 1
    assert len(calls) == 2
    assert answers(server, uid)["alice@example.com"] == "DECLINED"


def test_a_change_that_keeps_conflicting_is_rejected_not_fatal(app, server, mailbox, monkeypatch):
    server.add("public", samples.single())
    number = mailbox.add(mails.outlook(mails.reply_ics()))

    def always_conflicting(self, cal):
        raise caldavio.ConflictError

    monkeypatch.setattr(caldavio.Resource, "save", always_conflicting)
    assert run(app).rejected == 1
    assert number in mailbox.inbox


def test_nextcloud_down_stops_the_run_and_loses_nothing(app, server, mailbox):
    server.add("public", samples.single())
    first = mailbox.add(mails.outlook(mails.reply_ics()))
    server.down = True
    with pytest.raises(caldavio.CalDAVError):
        run(app)
    assert first in mailbox.inbox
    assert not mailbox.inbox[first].deleted
    assert mailbox.logged_out


def test_the_cli_command_needs_an_imap_host(app, server, mailbox, monkeypatch):
    assert app_module._imap_process(app) == 0
    app.config["IMAP_HOST"] = ""
    assert app_module._imap_process(app) == 1


def test_the_cli_command_reports_a_failing_nextcloud(app, server, mailbox):
    server.add("public", samples.single())
    mailbox.add(mails.outlook(mails.reply_ics()))
    server.down = True
    assert app_module._imap_process(app) == 1
