# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Database models: the audit log."""

import logging
from datetime import UTC, datetime

from sqlalchemy import DateTime, Dialect, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from .extensions import db

# Actions written to the log
ACTION_CREATE = "create"
ACTION_UPDATE = "update"
ACTION_CANCEL = "cancel"
ACTION_RSVP = "rsvp"


class UTCDateTime(TypeDecorator):
    """Timezone-aware datetimes. Stored as naive UTC, because SQLite drops tzinfo."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:  # noqa: ARG002
        """Convert to naive UTC before storing."""
        if value is None:
            return None
        if value.tzinfo is None:
            msg = "Naive datetime given, expected timezone-aware"
            raise ValueError(msg)
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:  # noqa: ARG002
        """Attach UTC to what was read."""
        return None if value is None else value.replace(tzinfo=UTC)


def utcnow() -> datetime:
    """The current time, timezone-aware. A function so that tests can replace it."""
    return datetime.now(UTC)


class AuditEntry(db.Model):  # type: ignore[ty:unsupported-base]
    """Who did what to which event."""

    __tablename__ = "audit_entry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(500), nullable=False)
    calendar_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    uid: Mapped[str] = mapped_column(String(255), nullable=False)
    recurrence_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)


def record(  # noqa: PLR0913
    actor: str,
    calendar_id: str,
    uid: str,
    action: str,
    summary: str,
    recurrence_id: str | None = None,
) -> None:
    """Write an audit log entry. Never raises: the change in Nextcloud has already happened.

    Args:
        actor: who did it (a user, or `imap:<sender>`)
        calendar_id: ID of the calendar in the config
        uid: UID of the event
        action: one of the ACTION_* constants
        summary: short human-readable description
        recurrence_id: the occurrence, if the action concerned only one
    """
    try:
        db.session.add(
            AuditEntry(
                timestamp=utcnow(),
                actor=actor[:500],
                calendar_id=calendar_id,
                uid=uid[:255],
                recurrence_id=recurrence_id,
                action=action,
                summary=summary[:500],
            )
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        logging.exception(
            "Could not write audit log entry: %s %s %s by %s", action, calendar_id, uid, actor
        )
