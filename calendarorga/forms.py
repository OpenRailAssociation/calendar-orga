# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""The event form."""

import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from email_validator import EmailNotValidError, validate_email
from flask import current_app
from flask_wtf import FlaskForm
from wtforms import (
    BooleanField,
    DateField,
    HiddenField,
    IntegerField,
    SelectField,
    StringField,
    TextAreaField,
)
from wtforms.fields import DateTimeLocalField, SelectChoice
from wtforms.validators import InputRequired, Length, NumberRange, Optional, ValidationError

from .events import DEFAULT_REMINDER, PRESETS, REMINDERS, EventData, Recurrence
from .markup import sanitize

_DATETIME_FORMATS = ["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"]


def parse_attendees(text: str) -> tuple[str, ...]:
    """The email addresses in a text (separated by whitespace, commas or semicolons).

    Raises:
        ValueError: if an entry is not an email address
    """
    emails: dict[str, None] = {}  # a dict keeps the order and drops duplicates
    for entry in re.split(r"[\s,;]+", text.strip()):
        if not entry:
            continue
        try:
            emails[validate_email(entry, check_deliverability=False).normalized.lower()] = None
        except EmailNotValidError:
            msg = f"'{entry}' is not a valid email address"
            raise ValueError(msg) from None
    return tuple(emails)


class EventForm(FlaskForm):
    """Create or edit an event. The view removes the fields that do not apply."""

    calendar = SelectField("Calendar")
    summary = StringField("Title", validators=[InputRequired(), Length(max=200)])
    all_day = BooleanField("All day (only the dates are used, the end date is included)")
    start = DateTimeLocalField("Start", format=_DATETIME_FORMATS, validators=[InputRequired()])
    end = DateTimeLocalField("End", format=_DATETIME_FORMATS, validators=[InputRequired()])
    location = StringField("Location", validators=[Length(max=500)])
    description = HiddenField(
        "Description", validators=[Length(max=20000)]
    )  # HTML from the Trix editor; the server sanitizes it in to_data
    attendees = TextAreaField(
        "Attendees",
        description="Email addresses, one per line. They get an invitation from the calendar.",
    )
    recurrence = SelectField(
        "Repeats", choices=[SelectChoice(k, v) for k, v in PRESETS.items()], default="none"
    )
    until = DateField("Repeat until (last day, optional)", validators=[Optional()])
    count = IntegerField(
        "or number of occurrences (optional)", validators=[Optional(), NumberRange(1, 1000)]
    )
    reminder = SelectField(
        "Reminder",
        choices=[SelectChoice(k, v) for k, v in REMINDERS.items()],
        default=DEFAULT_REMINDER,
    )  # only when creating: the edit view removes it, so existing alarms stay as they are
    etag = HiddenField()  # the version the form was filled from, to catch concurrent changes

    def validate_attendees(self, field: Any) -> None:  # noqa: ANN401
        """Check the addresses, and that the app's own address is not among them."""
        try:
            emails = parse_attendees(field.data or "")
        except ValueError as e:
            raise ValidationError(str(e)) from None
        if current_app.config["ORGANIZER_EMAIL"].lower() in emails:
            msg = "The calendar's own address cannot be an attendee."
            raise ValidationError(msg)

    def validate_end(self, field: Any) -> None:  # noqa: ANN401
        """The event must not end before it starts."""
        if self.start.data is None or field.data is None:
            return
        if self.all_day.data:
            if field.data.date() < self.start.data.date():
                msg = "The end date must not be before the start date."
                raise ValidationError(msg)
        elif field.data <= self.start.data:
            msg = "The end must be after the start."
            raise ValidationError(msg)

    def validate_until(self, field: Any) -> None:  # noqa: ANN401
        """Use either an end date or a number of occurrences, and not a date before the start."""
        if field.data is None:
            return
        if self.count.data:
            msg = "Choose either an end date or a number of occurrences."
            raise ValidationError(msg)
        if self.start.data is not None and field.data < self.start.data.date():
            msg = "The last day must not be before the start."
            raise ValidationError(msg)

    def to_data(self, tz: ZoneInfo) -> EventData:
        """The validated form as event data.

        Args:
            tz: the display time zone, in which the times were entered
        """
        start, end = self.start.data, self.end.data
        if start is None or end is None:
            msg = "the form is incomplete"
            raise ValueError(msg)
        if self.all_day.data:
            start_value: datetime | date = start.date()
            end_value: datetime | date = end.date() + timedelta(days=1)  # DTEND is exclusive
        else:
            start_value, end_value = start.replace(tzinfo=tz), end.replace(tzinfo=tz)

        recurrence = None
        if "recurrence" in self:
            recurrence = Recurrence(
                self.recurrence.data or "none", self.until.data, self.count.data
            )
        reminder = None
        if "reminder" in self and self.reminder.data != "off":
            reminder = int(self.reminder.data or DEFAULT_REMINDER)
        return EventData(
            summary=self.summary.data.strip(),
            start=start_value,
            end=end_value,
            location=(self.location.data or "").strip(),
            description=sanitize((self.description.data or "").strip()),
            attendees=parse_attendees(self.attendees.data or ""),
            recurrence=recurrence,
            reminder=reminder,
        )
