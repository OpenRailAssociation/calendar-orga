# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""The only module that talks CalDAV. Tests replace `_open` with an in-memory calendar."""

import functools
import logging
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import datetime
from typing import Any, cast

from caldav.collection import Calendar as DAVCalendar
from caldav.davclient import DAVClient
from caldav.lib import error as dav_error
from icalendar import Calendar


class CalDAVError(Exception):
    """The calendar server could not be reached or refused the request."""


class ConflictError(CalDAVError):
    """The event was changed by somebody else since it was read."""


class NotFoundError(CalDAVError):
    """There is no such event."""


@contextmanager
def _translate() -> Generator[None]:
    """Turn the errors of the caldav library into ours."""
    try:
        yield
    except (dav_error.ETagMismatchError, dav_error.ScheduleTagMismatchError) as e:
        raise ConflictError(str(e)) from e
    except dav_error.NotFoundError as e:
        raise NotFoundError(str(e)) from e
    except (dav_error.DAVError, OSError) as e:
        logging.error("CalDAV request failed: %s", e)  # noqa: TRY400
        raise CalDAVError(str(e)) from e


@functools.lru_cache(maxsize=2)
def _client(url: str, user: str, password: str, own_mail: bool) -> DAVClient:
    """One client per process: it keeps the connection to Nextcloud open.

    With `own_mail`, every request carries `X-NC-Scheduling: false`: Nextcloud then creates no
    iTIP messages (neither emails nor deliveries to local attendees) for what the app writes,
    because the app sends the mails itself (notify.py).
    """
    headers = {"X-NC-Scheduling": "false"} if own_mail else {}
    return DAVClient(url=url, username=user, password=password, headers=headers)


def _open(cfg: Mapping[str, Any], cal_cfg: Mapping[str, Any]) -> DAVCalendar:
    """The CalDAV calendar of a configured calendar. No request is made yet."""
    client = _client(
        cfg["CALDAV_URL"],
        cfg["CALDAV_USER"],
        cfg["CALDAV_APP_PASSWORD"],
        bool(cfg.get("SMTP_HOST")),
    )
    return client.calendar(url=cal_cfg["url"])


class Resource:
    """One event resource on the server (a VCALENDAR) and the ETag it was read with."""

    def __init__(self, obj: Any) -> None:  # noqa: ANN401
        """Wrap a caldav event object.

        Raises:
            ValueError: if the data is not valid iCalendar
        """
        self._obj = obj
        self.calendar: Calendar = Calendar.from_ical(obj.data)

    @property
    def etag(self) -> str | None:
        """The version of the resource this object was read at."""
        return self._obj.etag

    def save(self, cal: Calendar) -> None:
        """Write the changed resource back, but only if nobody changed it meanwhile.

        Raises:
            ConflictError: if the event changed on the server since it was read
            CalDAVError: if saving fails
        """
        self._obj.data = cal.to_ical().decode()
        with _translate():
            # If-Match on the ETag, no SEQUENCE bump: the SEQUENCE is managed by events.py
            self._obj.save(precondition="etag", increase_seqno=False, only_this_recurrence=False)
        self.calendar = cal


def ping(cfg: Mapping[str, Any], cal_cfg: Mapping[str, Any]) -> None:
    """Check that the calendar answers (one PROPFIND on the calendar itself).

    Raises:
        CalDAVError: if the server or the calendar is not available
    """
    with _translate():
        _open(cfg, cal_cfg).get_display_name()


def search(
    cfg: Mapping[str, Any], cal_cfg: Mapping[str, Any], start: datetime, end: datetime
) -> list[Resource]:
    """The events that have an occurrence in the time range. Recurring ones are not expanded."""
    with _translate():
        found = cast("list[Any]", _open(cfg, cal_cfg).search(event=True, start=start, end=end))
    resources = []
    for obj in found:
        try:
            resources.append(Resource(obj))
        except ValueError:
            logging.warning("Skipping unreadable event %s", obj.url)
    return resources


def get(cfg: Mapping[str, Any], cal_cfg: Mapping[str, Any], uid: str) -> Resource:
    """One event by UID.

    Raises:
        NotFoundError: if the calendar has no such event
    """
    with _translate():
        obj = _open(cfg, cal_cfg).get_event_by_uid(uid)
    try:
        return Resource(obj)
    except ValueError as e:
        msg = f"event {uid} is not valid iCalendar"
        raise CalDAVError(msg) from e


def create(cfg: Mapping[str, Any], cal_cfg: Mapping[str, Any], cal: Calendar) -> None:
    """Store a new event. Nextcloud sends the invitations, unless SMTP_HOST is set (notify.py)."""
    with _translate():
        _open(cfg, cal_cfg).save_event(
            ical=cal.to_ical().decode(), no_overwrite=True, increase_seqno=False
        )
