# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Read invitation replies from the organizer's mailbox and apply them to the events.

Attendees who answer from their own calendar program (Outlook, Gmail, ...) send an iTIP REPLY by
email instead of using the link in Nextcloud's invitation. Nextcloud does not process the mailbox
of a plain user, so this job does: `calendarorga-cli imap-process`, run from cron.
"""

import email
import email.policy
import imaplib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import Message
from email.utils import parseaddr
from typing import Any

from icalendar import Calendar

from . import caldavio, itip, models

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_SEEN = "(\\Seen)"
_DELETED = "(\\Deleted)"


@dataclass
class Summary:
    """What a run did."""

    applied: int = 0  # replies applied (or already reflected) and moved away
    rejected: int = 0  # replies that cannot be applied, left in place
    ignored: int = 0  # emails that are no replies, untouched


def _connect(cfg: Mapping[str, Any]) -> imaplib.IMAP4:
    """Log in to the mailbox. A function so that tests can replace it."""
    imap = imaplib.IMAP4_SSL(cfg["IMAP_HOST"], cfg["IMAP_PORT"])
    imap.login(cfg["IMAP_USER"], cfg["IMAP_PASSWORD"])
    return imap


def _imap_date(moment: datetime) -> str:
    """A date in IMAP SEARCH format. Not strftime, which depends on the locale."""
    return f"{moment.day:02d}-{_MONTHS[moment.month - 1]}-{moment.year}"


def _ids(imap: imaplib.IMAP4, *criteria: str) -> list[bytes]:
    status, data = imap.uid("SEARCH", None, *criteria)  # ty: ignore[invalid-argument-type]
    if status != "OK":
        msg = f"IMAP search failed: {data}"
        raise imaplib.IMAP4.error(msg)
    return data[0].split() if data and data[0] else []


def _fetch(imap: imaplib.IMAP4, uid: bytes) -> Message | None:
    """One message, without marking it as read."""
    status, data = imap.uid("FETCH", uid.decode(), "(BODY.PEEK[])")
    if status != "OK" or not data or not isinstance(data[0], tuple):
        return None
    return email.message_from_bytes(data[0][1], policy=email.policy.default)


def _apply_one(
    cfg: Mapping[str, Any],
    reply: Calendar,
    sender: str,
) -> list[tuple[str, str | None, str, str]]:
    """Apply a reply to the event in whichever calendar has it.

    Returns:
        (calendar id, occurrence key, event UID, description) of every change

    Raises:
        itip.ReplyError: if no calendar has the event, or the reply must not be applied
        caldavio.CalDAVError: if Nextcloud fails
    """
    uid = itip.reply_uid(reply)
    for cal_cfg in cfg["CALENDARS"]:
        for attempt in (1, 2):  # once more if somebody saved the event in between
            try:
                resource = caldavio.get(cfg, cal_cfg, uid)
            except caldavio.NotFoundError:
                break
            cal = resource.calendar
            before = cal.to_ical()
            changes = itip.apply_reply(cal, reply, sender)
            if cal.to_ical() != before:
                try:
                    resource.save(cal)
                except caldavio.ConflictError:
                    if attempt == 1:
                        continue
                    msg = "the event keeps changing, try again later"
                    raise itip.ReplyError(msg) from None
            return [(cal_cfg["id"], key, uid, text) for key, text in changes]
    msg = f"no calendar has an event with UID {uid}"
    raise itip.ReplyError(msg)


def _move(imap: imaplib.IMAP4, uid: bytes, folder: str) -> None:
    """Move a message to another folder (copy, then delete the original)."""
    imap.uid("COPY", uid.decode(), folder)
    imap.uid("STORE", uid.decode(), "+FLAGS", _DELETED)


def process(cfg: Mapping[str, Any]) -> Summary:
    """Process the replies in the mailbox. Needs an app context (for the audit log).

    Replies that were applied move to IMAP_PROCESSED_FOLDER. Replies that cannot be applied stay
    where they are, marked as read, and are tried again at the next run for as long as they are
    in the look-back window. Other emails are not touched.

    Args:
        cfg: app config

    Returns:
        What was done

    Raises:
        caldavio.CalDAVError: if Nextcloud is not reachable; the rest of the run is skipped
    """
    summary = Summary()
    imap = _connect(cfg)
    try:
        imap.create(cfg["IMAP_PROCESSED_FOLDER"])  # fails harmlessly if it exists
        imap.select(cfg["IMAP_FOLDER"])
        since = _imap_date(models.utcnow() - timedelta(days=cfg["IMAP_LOOKBACK_DAYS"]))
        # ponytail: looks at every message of the window on each run. Upgrade path: remember the
        # highest UID handled (and the UIDVALIDITY) in the database.
        unseen = set(_ids(imap, "UNSEEN", "SINCE", since))
        for uid in _ids(imap, "SINCE", since):
            message = _fetch(imap, uid)
            replies = itip.extract_replies(message) if message is not None else []
            if message is None or not replies:
                summary.ignored += 1
                continue
            sender = parseaddr(str(message["From"]))[1].lower()
            try:
                done = [c for reply in replies for c in _apply_one(cfg, reply, sender)]
            except itip.ReplyError as e:
                summary.rejected += 1
                logging.log(
                    logging.WARNING if uid in unseen else logging.DEBUG,
                    "Cannot apply reply from %s: %s",
                    sender,
                    e,
                )
                imap.uid("STORE", uid.decode(), "+FLAGS", _SEEN)
                continue
            for calendar_id, key, event_uid, text in done:
                models.record(
                    f"imap:{sender}", calendar_id, event_uid, models.ACTION_RSVP, text, key
                )
            _move(imap, uid, cfg["IMAP_PROCESSED_FOLDER"])
            summary.applied += 1
    finally:
        try:
            imap.expunge()  # removes what _move marked as deleted, also if the run was cut short
            imap.logout()
        except (imaplib.IMAP4.error, OSError):
            logging.debug("IMAP cleanup failed", exc_info=True)
    return summary
