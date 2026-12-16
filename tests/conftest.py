# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Fixtures: an app on an in-memory database, a fake CalDAV server and a fixed clock."""

import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from caldav.lib import error as dav_error
from flask import Flask
from flask.testing import FlaskClient
from icalendar import Calendar

from calendarorga import caldavio, events, models, notify
from calendarorga.app import create_app
from calendarorga.extensions import db

FIXTURES = Path(__file__).parent / "fixtures"
# Wednesday 2026-12-09, 13:00 in Berlin (CET)
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

CALENDARS = [
    {
        "id": "public",
        "name": "Public events",
        "url": "https://cloud.example.org/dav/public/",
        "groups": ["orga", "admins"],
    },
    {
        "id": "internal",
        "name": "Internal",
        "url": "https://cloud.example.org/dav/internal/",
        "groups": ["admins"],
    },
]

TEST_CONFIG: dict[str, Any] = {
    "TESTING": True,
    "SECRET_KEY": "x" * 32,
    "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
    "WTF_CSRF_ENABLED": False,
    "SESSION_COOKIE_SECURE": False,
    "TRUSTED_PROXIES": 0,
    "TIMEZONE": "Europe/Berlin",
    "CALDAV_URL": "https://cloud.example.org/dav/",
    "CALDAV_USER": "calendar-owner",
    "CALDAV_APP_PASSWORD": "secret",
    "ORGANIZER_EMAIL": "calendar-owner@example.org",
    "ORGANIZER_NAME": "Example Organisation",
    "OIDC_ISSUER": "https://auth.example.org/application/o/calendarorga/",
    "OIDC_CLIENT_ID": "client",
    "OIDC_CLIENT_SECRET": "client-secret",
    "CALENDARS": CALENDARS,
    "IMAP_HOST": "imap.example.org",
    "IMAP_USER": "calendar-owner@example.org",
    "IMAP_PASSWORD": "secret",
}


class FakeObject:
    """An event the way the caldav library hands it out: `data`, `etag`, `save()`."""

    def __init__(self, server: "FakeServer", cal_id: str, uid: str) -> None:
        self.server = server
        self.cal_id = cal_id
        self.uid = uid
        self.url = f"{cal_id}/{uid}.ics"
        self.data, self.etag = server.store[cal_id][uid]

    def save(self, precondition: str = "auto", increase_seqno: bool = True, **kwargs: Any) -> None:
        """Like caldav's save with If-Match: refuses if the stored version moved on."""
        assert precondition == "etag"
        assert increase_seqno is False  # SEQUENCE is managed by the app
        assert kwargs.get("only_this_recurrence") is False
        if self.server.store[self.cal_id][self.uid][1] != self.etag:
            raise dav_error.ETagMismatchError(self.url, "412")
        self.etag = self.server.put(self.cal_id, self.uid, str(self.data))


class FakeCalendar:
    """The few methods of caldav's Calendar that the app uses."""

    def __init__(self, server: "FakeServer", cal_id: str) -> None:
        self.server = server
        self.cal_id = cal_id

    def get_display_name(self) -> str:
        """What a PROPFIND on the calendar returns."""
        return self.cal_id

    def search(self, event: bool, start: datetime, end: datetime) -> list[FakeObject]:
        """All events; the app itself picks the occurrences in the range."""
        return [FakeObject(self.server, self.cal_id, uid) for uid in self.server.store[self.cal_id]]

    def get_event_by_uid(self, uid: str) -> FakeObject:
        """One event, or caldav's NotFoundError."""
        if uid not in self.server.store[self.cal_id]:
            raise dav_error.NotFoundError(uid)
        return FakeObject(self.server, self.cal_id, uid)

    def save_event(self, ical: str, no_overwrite: bool, increase_seqno: bool) -> None:
        """Create an event."""
        assert no_overwrite
        assert increase_seqno is False
        uid = str(Calendar.from_ical(ical).walk("VEVENT")[0]["UID"])
        assert uid not in self.server.store[self.cal_id]
        self.server.put(self.cal_id, uid, ical)


class FakeServer:
    """An in-memory CalDAV server with one calendar per configured calendar."""

    def __init__(self) -> None:
        self.store: dict[str, dict[str, tuple[str, str]]] = {c["id"]: {} for c in CALENDARS}
        self.version = 0
        self.down = False

    def put(self, cal_id: str, uid: str, data: str) -> str:
        """Store a version, with a new ETag."""
        self.version += 1
        etag = f'"{self.version}"'
        self.store[cal_id][uid] = (data, etag)
        return etag

    def add(self, cal_id: str, ics: str) -> str:
        """Add an event given as iCalendar text. Returns its UID."""
        uid = str(Calendar.from_ical(ics).walk("VEVENT")[0]["UID"])
        self.put(cal_id, uid, ics)
        return uid

    def get(self, cal_id: str, uid: str) -> Calendar:
        """The stored event, parsed."""
        return Calendar.from_ical(self.store[cal_id][uid][0])

    def only_uid(self, cal_id: str) -> str:
        """The UID of the single event in a calendar."""
        assert len(self.store[cal_id]) == 1
        return next(iter(self.store[cal_id]))

    def open(self, cfg: Any, cal_cfg: Any) -> FakeCalendar:
        """Stand-in for caldavio._open."""
        if self.down:
            raise dav_error.DAVError("down")
        return FakeCalendar(self, cal_cfg["id"])


class FakeSMTP:
    """The SMTP server: collects the mails; `fail_for` refuses recipients, `down` the connection."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []
        self.fail_for: set[str] = set()
        self.down = False

    def connect(self, cfg: Any) -> "FakeSMTP":
        """Stand-in for notify._connect."""
        if self.down:
            raise OSError("down")
        return self

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def send_message(self, msg: EmailMessage) -> None:
        """Take a mail, or refuse it like a server that rejects the recipient."""
        to = str(msg["To"])
        if to in self.fail_for:
            raise smtplib.SMTPRecipientsRefused({to: (550, b"no such user")})
        self.sent.append(msg)

    def to(self) -> list[str]:
        """The recipients of the mails sent so far."""
        return [str(m["To"]) for m in self.sent]


@pytest.fixture(name="mail")
def fixture_mail(app: Flask, monkeypatch: pytest.MonkeyPatch) -> FakeSMTP:
    """Let the app send the mails itself (SMTP_HOST is set) into a fake SMTP server."""
    smtp = FakeSMTP()
    app.config.update(SMTP_HOST="smtp.example.org")
    monkeypatch.setattr(notify, "_connect", smtp.connect)
    return smtp


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """A fixed clock."""
    monkeypatch.setattr(events, "utcnow", lambda: NOW)
    monkeypatch.setattr(models, "utcnow", lambda: NOW)
    return NOW


@pytest.fixture(name="server")
def fixture_server(monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    """Replace Nextcloud by an in-memory server."""
    server = FakeServer()
    monkeypatch.setattr(caldavio, "_open", server.open)
    return server


@pytest.fixture(name="app")
def fixture_app() -> Flask:
    """An app on an empty in-memory database."""
    app = create_app(config_overrides=dict(TEST_CONFIG))
    with app.app_context():
        db.create_all()
    return app


@pytest.fixture(name="client")
def fixture_client(app: Flask) -> FlaskClient:
    """A test client that is not logged in."""
    return app.test_client()


def login(client: FlaskClient, groups: list[str], name: str = "Max Mehl") -> None:
    """Log in without going through Authentik."""
    with client.session_transaction() as session:
        session["user"] = {
            "sub": "u1",
            "name": name,
            "email": "max@example.org",
            "groups": groups,
        }


@pytest.fixture(name="member")
def fixture_member(client: FlaskClient) -> FlaskClient:
    """A client logged in as a member of the group `orga` (the public calendar only)."""
    login(client, ["orga"])
    return client


def entries(app: Flask) -> list[models.AuditEntry]:
    """The audit log, oldest first."""
    with app.app_context():
        db.session.remove()
        return list(db.session.scalars(db.select(models.AuditEntry).order_by(models.AuditEntry.id)))
