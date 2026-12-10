# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Invitation replies as the common calendar programs wrap them (structure, not real captures)."""

from email.message import EmailMessage
from email.utils import format_datetime

from .conftest import NOW


def reply_ics(
    uid: str = "single-1",
    attendee: str = "alice@example.com",
    partstat: str = "DECLINED",
    rid: str | None = None,
    seq: int = 0,
    method: str = "REPLY",
) -> str:
    """An iTIP message with one attendee answer."""
    recurrence = f"RECURRENCE-ID;TZID=Europe/Berlin:{rid}\r\n" if rid else ""
    return (
        "BEGIN:VCALENDAR\r\nPRODID:-//Test//EN\r\nVERSION:2.0\r\n"
        f"METHOD:{method}\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        f"{recurrence}"
        "DTSTAMP:20261209T120000Z\r\n"
        "DTSTART;TZID=Europe/Berlin:20261215T100000\r\n"
        f"SEQUENCE:{seq}\r\n"
        "ORGANIZER:mailto:community-orga@example.org\r\n"
        f"ATTENDEE;PARTSTAT={partstat}:mailto:{attendee}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def _base(sender: str, subject: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = f"Somebody <{sender}>"
    message["To"] = "community-orga@example.org"
    message["Subject"] = subject
    message["Date"] = format_datetime(NOW)
    return message


def outlook(ics: str, sender: str = "alice@example.com") -> bytes:
    """multipart/alternative with an inline text/calendar part."""
    message = _base(sender, "Declined: Board call")
    message.set_content("Alice declined.")
    message.add_alternative(ics, subtype="calendar", params={"method": "REPLY", "charset": "utf-8"})
    return message.as_bytes()


def gmail(ics: str, sender: str = "alice@example.com") -> bytes:
    """Text and calendar alternatives, plus the same ICS as an application/ics attachment."""
    message = _base(sender, "Declined: Board call")
    message.set_content("Alice declined.")
    message.add_alternative(ics, subtype="calendar", params={"method": "REPLY"})
    message.add_attachment(
        ics.encode(), maintype="application", subtype="ics", filename="invite.ics"
    )
    return message.as_bytes()


def thunderbird(ics: str, sender: str = "alice@example.com") -> bytes:
    """Plain text plus the ICS as a base64 attachment of a generic type."""
    message = _base(sender, "Declined: Board call")
    message.set_content("Alice declined.")
    message.add_attachment(
        ics.encode(), maintype="application", subtype="octet-stream", filename="invite.ics"
    )
    return message.as_bytes()


def plain(sender: str = "friend@example.com") -> bytes:
    """An ordinary email."""
    message = _base(sender, "Lunch?")
    message.set_content("Hello")
    return message.as_bytes()
