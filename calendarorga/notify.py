# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Invitations, updates and cancellations by email (iTIP), if SMTP_HOST is set.

Without SMTP_HOST, Nextcloud sends them when it sees the organizer's write. With it, the app asks
Nextcloud not to (see `caldavio._client`) and sends the mails itself: every attendee gets one mail
with a plain text part, an HTML part (the description keeps its formatting), the invitation as
`text/calendar; method=...` (for the buttons of mail clients) and the same file as attachment.
The answers come back to the organizer address, where `imapjob` reads them.

ponytail: the mails go out right after the save, without a queue or retry. A failure is reported to
the user, who can save again to send once more. Upgrade path: an outbox table and a cron job.
"""

import copy
import logging
import smtplib
import ssl
from collections.abc import Iterable, Mapping
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape
from typing import Any

from icalendar import Calendar, Component

from . import events

METHOD_REQUEST = "REQUEST"  # new or changed event
METHOD_CANCEL = "CANCEL"
SMTP_TIMEOUT = 15


def enabled(cfg: Mapping[str, Any]) -> bool:
    """Whether the app sends the mails itself."""
    return bool(cfg.get("SMTP_HOST"))


def _touched(cal: Calendar, rid: str | None) -> list[Component]:
    """The components a change is about: all of them, or the one occurrence."""
    if rid is None:
        return events.vevents(cal)
    override = events.find_override(cal, rid)
    return [override] if override is not None else [events.master_of(cal)]


def recipients(cal: Calendar, rid: str | None) -> list[str]:
    """The attendees of what a change is about. Call it before the change, to find who left."""
    return events.attendee_emails(_touched(cal, rid))


def _ics(components: Iterable[Component], method: str, only: str | None = None) -> bytes:
    """The iCalendar file of a message: copies of the components with the iTIP METHOD.

    Args:
        components: the VEVENTs to send
        method: METHOD_REQUEST or METHOD_CANCEL
        only: for a cancellation to one attendee who was removed: keep just this attendee
    """
    cal = Calendar()
    cal.add("PRODID", events.PRODID)
    cal.add("VERSION", "2.0")
    cal.add("CALSCALE", "GREGORIAN")
    cal.add("METHOD", method)
    for component in components:
        copied = copy.deepcopy(component)
        if method == METHOD_CANCEL:
            copied.subcomponents = []  # no alarms in a cancellation
            copied.pop("STATUS", None)
            copied.add("STATUS", events.STATUS_CANCELLED)
        if only is not None:  # not in the resource any more: the PARTSTAT is of no use to them
            copied.pop("ATTENDEE", None)
            copied.add("ATTENDEE", events.new_attendee(only))
        cal.add_component(copied)
    cal.add_missing_timezones()
    return cal.to_ical()


def _one_line(text: str) -> str:
    """Collapse whitespace, so that a title cannot break a header."""
    return " ".join(text.split())


def _facts(occ: events.Occurrence, whole_series: bool) -> list[tuple[str, str]]:
    """The labelled lines below the description."""
    facts = [("When", events.when_text(occ))]
    if occ.recurring and whole_series:
        facts.append(("Repeats", occ.recurrence_text))
    if occ.location:
        facts.append(("Where", occ.location))
    return facts


def _text(facts: list[tuple[str, str]], occ: events.Occurrence) -> str:
    """The plain text part: the description, then the facts."""
    blocks = [occ.description] if occ.description else []
    blocks.append("\n".join(f"{label}: {value}" for label, value in facts))
    return "\n\n".join(blocks) + "\n"


def _html(facts: list[tuple[str, str]], occ: events.Occurrence) -> str:
    """The HTML part. The description is sanitized HTML, everything else is escaped."""
    rows = "".join(
        f"<p><strong>{escape(label)}:</strong> {escape(value)}</p>" for label, value in facts
    )
    return f"<html><body>{occ.description_html}{rows}</body></html>"


def _message(  # noqa: PLR0913
    cfg: Mapping[str, Any],
    occ: events.Occurrence,
    method: str,
    ics: bytes,
    recipient: str,
    updated: bool,
    whole_series: bool,
) -> EmailMessage:
    """One mail to one attendee. The subject says what happened, the body has no intro text."""
    organizer = cfg["ORGANIZER_EMAIL"]
    facts = _facts(occ, whole_series)
    if method == METHOD_CANCEL:
        prefix = "Cancelled"
    else:
        prefix = "Updated invitation" if updated else "Invitation"

    msg = EmailMessage()
    msg["From"] = Address(cfg.get("ORGANIZER_NAME") or "", addr_spec=organizer)
    msg["To"] = Address(addr_spec=recipient)
    msg["Subject"] = f"{prefix}: {_one_line(occ.summary)}"
    msg["Date"] = formatdate()
    msg["Message-ID"] = make_msgid(domain=organizer.rpartition("@")[2])
    msg.set_content(_text(facts, occ))
    msg.add_alternative(_html(facts, occ), subtype="html")
    msg.add_alternative(ics.decode(), subtype="calendar", params={"method": method})
    msg.add_attachment(ics, maintype="application", subtype="ics", filename="invitation.ics")
    return msg


def build(
    cfg: Mapping[str, Any],
    cal: Calendar,
    *,
    rid: str | None = None,
    cancelled: bool = False,
    before: Iterable[str] = (),
) -> list[EmailMessage]:
    """The mails for a change that was just saved.

    Args:
        cfg: app config
        cal: the resource after the change
        rid: key of the occurrence if only that one changed or was cancelled
        cancelled: the event (or the occurrence) was cancelled
        before: `recipients()` from before the change; whoever is no longer an attendee gets a
            cancellation
    """
    components = _touched(cal, rid)
    occ = events.occurrence(cal, rid, cfg)
    method = METHOD_CANCEL if cancelled else METHOD_REQUEST
    updated = any(int(c.get("SEQUENCE", 0)) > 0 for c in components)
    organizer = cfg["ORGANIZER_EMAIL"].lower()
    current = [e for e in events.attendee_emails(components) if e != organizer]

    jobs = [(email, method, _ics(components, method), updated) for email in current]
    if not cancelled:
        jobs.extend(
            (email, METHOD_CANCEL, _ics(components, METHOD_CANCEL, email), True)
            for email in before
            if email not in current and email != organizer
        )

    messages = []
    for email, job_method, ics, job_updated in jobs:
        try:
            messages.append(_message(cfg, occ, job_method, ics, email, job_updated, rid is None))
        except ValueError:  # an address of a foreign event that cannot be used in a header
            logging.warning("Not sending to %r: not a usable address", email)
    return messages


def _connect(cfg: Mapping[str, Any]) -> smtplib.SMTP:
    """Connect and log in. A function so that tests can replace it."""
    context = ssl.create_default_context()
    if cfg["SMTP_SECURITY"] == "ssl":
        smtp: smtplib.SMTP = smtplib.SMTP_SSL(
            cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=SMTP_TIMEOUT, context=context
        )
    else:
        smtp = smtplib.SMTP(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=SMTP_TIMEOUT)
        if cfg["SMTP_SECURITY"] == "starttls":
            smtp.starttls(context=context)
    if cfg["SMTP_USER"]:
        smtp.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
    return smtp


def _recipient(msg: EmailMessage) -> str:
    """The address a mail goes to."""
    return str(msg["To"]).strip("<>")


def send(cfg: Mapping[str, Any], messages: list[EmailMessage]) -> list[str]:
    """Send the mails over one SMTP connection. A refused one does not stop the others.

    Returns:
        The addresses that did not get their mail. Errors are logged, never raised.
    """
    if not messages:
        return []
    try:
        smtp = _connect(cfg)
    except (smtplib.SMTPException, OSError):
        logging.exception("Cannot connect to the SMTP server")
        return [_recipient(m) for m in messages]
    failed = []
    with smtp:
        for msg in messages:
            try:
                smtp.send_message(msg)
            except (smtplib.SMTPException, OSError):
                logging.exception("Mail to %s failed", msg["To"])
                failed.append(_recipient(msg))
    return failed


def notify(
    cfg: Mapping[str, Any],
    cal: Calendar,
    *,
    rid: str | None = None,
    cancelled: bool = False,
    before: Iterable[str] = (),
) -> list[str]:
    """Send the mails for a saved change (see `build`).

    Returns:
        The addresses that did not get their mail; empty if all went well or nobody is invited
    """
    try:
        return send(cfg, build(cfg, cal, rid=rid, cancelled=cancelled, before=before))
    except events.EventError:
        logging.exception("Could not build the mails")
        return ["(all attendees)"]
