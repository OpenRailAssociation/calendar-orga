# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""iTIP replies (RFC 5546): find them in emails and apply them to an event.

Pure functions, no network. The mailbox handling is in `imapjob`.
"""

from email.message import Message

from icalendar import Calendar, Component, vCalAddress

from . import events

# Answers an attendee can give. NEEDS-ACTION is a no-op, DELEGATED etc. are not supported.
_ANSWERS = ("ACCEPTED", "DECLINED", "TENTATIVE")
_CALENDAR_TYPES = ("text/calendar", "application/ics")
_NO_ANSWER = "NEEDS-ACTION"


class ReplyError(Exception):
    """A reply cannot be applied. The message says why, for the log."""


def extract_replies(message: Message) -> list[Calendar]:
    """The iTIP REPLYs in an email: calendar parts with `METHOD:REPLY`.

    Parts that are not valid iCalendar, or have another METHOD, are ignored.
    """
    replies = []
    for part in message.walk():
        filename = (part.get_filename() or "").lower()
        is_calendar = part.get_content_type() in _CALENDAR_TYPES or (
            part.get_content_type() == "application/octet-stream" and filename.endswith(".ics")
        )
        if not is_calendar:
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        try:
            calendar = Calendar.from_ical(payload)
        except ValueError:
            continue
        if str(calendar.get("METHOD", "")).upper() == "REPLY" and calendar.walk("VEVENT"):
            replies.append(calendar)
    return replies


def reply_uid(reply: Calendar) -> str:
    """The UID of the event a reply is about.

    Raises:
        ReplyError: if the reply has no event
    """
    for vevent in reply.walk("VEVENT"):
        if "UID" in vevent:
            return str(vevent["UID"])
    msg = "reply has no UID"
    raise ReplyError(msg)


def _props(component: Component, email: str) -> list[vCalAddress]:
    """The ATTENDEE properties of a component that belong to the email address."""
    return [a for a in events.attendee_props(component) if events.email_of(a) == email]


def _partstat(prop: vCalAddress) -> str:
    return str(prop.params.get("PARTSTAT", _NO_ANSWER)).upper()


def _check(vevent: Component, prop: vCalAddress, target: Component, sender: str) -> str | None:
    """Whether to apply one answer. Returns the answer, None if there is none to apply.

    Raises:
        ReplyError: if the answer must not be applied
    """
    email = events.email_of(prop)
    partstat = _partstat(prop)
    if email != sender:
        msg = f"answer of {email} was sent by {sender}"
        raise ReplyError(msg)
    if partstat == _NO_ANSWER:
        return None
    if partstat not in _ANSWERS:
        msg = f"unsupported answer '{partstat}' of {email}"
        raise ReplyError(msg)
    if not _props(target, email):
        msg = f"{email} is not an attendee of the event"
        raise ReplyError(msg)
    if int(vevent.get("SEQUENCE", 0)) < int(target.get("SEQUENCE", 0)):
        msg = f"answer of {email} is older than the last change of the event"
        raise ReplyError(msg)
    return partstat


def apply_reply(cal: Calendar, reply: Calendar, sender: str) -> list[tuple[str | None, str]]:
    """Apply the answers of a reply to the event. Nothing but PARTSTAT changes.

    A reply is only accepted if it comes from the address it speaks for, if that address is
    already an attendee of the event, and if it is not older than the event. A reply without
    RECURRENCE-ID counts for the series, and also for the occurrences that still have no answer
    from that attendee.

    Args:
        cal: the stored event; changed in place
        reply: the iTIP REPLY
        sender: the lowercase address of the From header

    Returns:
        (occurrence key or None, description) for every answer that changed something

    Raises:
        ReplyError: if the reply must not be applied; `cal` may then be half changed and must
            be dropped
    """
    uid = events.uid_of(cal)
    changes: list[tuple[str | None, str]] = []
    for vevent in reply.walk("VEVENT"):
        if str(vevent.get("UID", "")) != uid:
            msg = "reply is about another event"
            raise ReplyError(msg)
        changes += _apply_vevent(cal, vevent, sender)
    return changes


def _apply_vevent(cal: Calendar, vevent: Component, sender: str) -> list[tuple[str | None, str]]:
    """Apply the answers of one VEVENT of a reply (see apply_reply)."""
    rid = vevent.get("RECURRENCE-ID")
    if rid is not None and rid.params.get("RANGE"):
        msg = "replies for 'this and following' are not supported"
        raise ReplyError(msg)
    key = events.rid_key(events.dt_of(vevent, "RECURRENCE-ID")) if rid is not None else None
    try:
        # With RECURRENCE-ID: only that occurrence. Without: the master and all overrides.
        primary, *others = [events.ensure_override(cal, key)] if key else events.vevents(cal)
    except events.EventError as e:
        raise ReplyError(str(e)) from e

    changes: list[tuple[str | None, str]] = []
    for prop in events.attendee_props(vevent):
        partstat = _check(vevent, prop, primary, sender)
        if partstat is None:
            continue
        email = events.email_of(prop)
        if _answer(primary, others, email, partstat):
            changes.append((key, f"{email}: {partstat.lower()}"))
    return changes


def _answer(primary: Component, others: list[Component], email: str, partstat: str) -> bool:
    """Set the answer of an attendee. Returns whether it changed on `primary`.

    `others` are the other occurrences of a series answer: they get it only if still open.
    """
    changed = False
    for own in _props(primary, email):
        if _partstat(own) != partstat:
            own.params["PARTSTAT"] = partstat
            changed = True
    for other in others:
        for own in _props(other, email):
            if _partstat(own) == _NO_ANSWER:
                own.params["PARTSTAT"] = partstat
    return changed
