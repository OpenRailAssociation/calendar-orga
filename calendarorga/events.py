# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Pure functions on iCalendar objects: read, build, edit and cancel events.

A CalDAV resource is one `VCALENDAR` with one UID: a master `VEVENT` plus, for recurring events,
override `VEVENT`s (they carry a `RECURRENCE-ID`). Nothing here talks to the network.
"""

import copy
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any, cast
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import recurring_ical_events
from icalendar import Alarm, Calendar, Component, Event, vCalAddress, vRecur

from .markup import from_plain, sanitize, to_plain

PRODID = "-//calendar-orga//calendarorga//EN"
STATUS_CANCELLED = "CANCELLED"
_ALTREP_PREFIX = "data:text/html,"

# Recurrence presets offered in the interface. "none" removes recurrence.
PRESETS = {
    "none": "Does not repeat",
    "daily": "Every day",
    "weekly": "Every week",
    "biweekly": "Every 2 weeks",
    "monthly_date": "Every month on the same date",
    "monthly_weekday": "Every month on the same weekday",
}
_PRESET_RULES = {
    "daily": "FREQ=DAILY",
    "weekly": "FREQ=WEEKLY",
    "biweekly": "FREQ=WEEKLY;INTERVAL=2",
    "monthly_date": "FREQ=MONTHLY",
}
# ponytail: RRULEs beyond these presets are kept as they are, not editable. Upgrade path: a
# general rule editor.

# Reminder choices for new events: form value -> label. "off" means no alarm, else minutes before.
REMINDERS = {
    "off": "No reminder",
    "0": "At the start",
    "5": "5 minutes before",
    "10": "10 minutes before",
    "15": "15 minutes before",
    "30": "30 minutes before",
    "60": "1 hour before",
    "120": "2 hours before",
    "1440": "1 day before",
    "2880": "2 days before",
}
DEFAULT_REMINDER = "15"

PARTSTATS = ("ACCEPTED", "DECLINED", "TENTATIVE", "NEEDS-ACTION")


class EventError(Exception):
    """An event cannot be read or changed as requested (unknown occurrence, no master, ...)."""


def utcnow() -> datetime:
    """The current time, timezone-aware. A function so that tests can replace it."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class Recurrence:
    """What the user chose for repetition. `preset` is a key of PRESETS."""

    preset: str = "none"
    until: date | None = None  # last day, inclusive
    count: int | None = None


@dataclass(frozen=True)
class EventData:
    """What the event form delivers. All-day events use `date`s, with `end` exclusive."""

    summary: str
    start: datetime | date
    end: datetime | date
    location: str = ""
    description: str = ""  # sanitized HTML (see markup.sanitize)
    attendees: tuple[str, ...] = ()
    recurrence: Recurrence | None = None  # None: leave the rule as it is
    reminder: int | None = None  # minutes before the start, only for new events; None: no alarm


@dataclass(frozen=True)
class Attendee:
    """An attendee and their answer."""

    email: str
    name: str
    partstat: str
    role: str


@dataclass
class Occurrence:
    """One event, or one occurrence of a recurring event, ready to be displayed."""

    uid: str
    rid: str | None  # key of the occurrence; None if the event does not repeat
    summary: str
    start: datetime  # in the display time zone (all-day: midnight)
    end: datetime
    all_day: bool
    cancelled: bool
    location: str = ""
    description: str = ""
    description_html: str = ""  # sanitized
    organizer: str = ""
    foreign_organizer: bool = False
    recurring: bool = False
    recurrence_text: str = ""
    overridden: bool = False
    attendees: list[Attendee] = field(default_factory=list)

    def rsvp_counts(self) -> dict[str, int]:
        """How many attendees gave which answer."""
        counts: dict[str, int] = {}
        for attendee in self.attendees:
            counts[attendee.partstat] = counts.get(attendee.partstat, 0) + 1
        return counts


# ---------------------------------------------------------------------------------------------
# Helpers for values
# ---------------------------------------------------------------------------------------------


def tz_of(cfg: Mapping[str, Any]) -> ZoneInfo:
    """The display time zone."""
    return ZoneInfo(cfg["TIMEZONE"])


def dt_of(component: Component, name: str) -> datetime | date:
    """The value of a date or date-time property such as DTSTART."""
    return cast("datetime | date", cast("Any", component[name]).dt)


def duration_of(component: Component) -> timedelta:
    """The value of the DURATION property."""
    return cast("timedelta", cast("Any", component["DURATION"]).dt)


def rid_key(value: datetime | date) -> str:
    """A stable text for a RECURRENCE-ID value, used in URLs and for matching.

    Aware datetimes become UTC, so that the same instant always gives the same key.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.strftime("%Y%m%dT%H%M%S")
        return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return value.strftime("%Y%m%d")


def _parse_rid(key: str, like: datetime | date) -> datetime | date:
    """The value of a rid key, in the form of `like` (the DTSTART of the master)."""
    try:
        if isinstance(like, datetime):
            if key.endswith("Z"):
                parsed = datetime.strptime(key, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
                return parsed.astimezone(like.tzinfo) if like.tzinfo else parsed
            return datetime.strptime(key, "%Y%m%dT%H%M%S")  # noqa: DTZ007  # floating time
        return datetime.strptime(key, "%Y%m%d").date()  # noqa: DTZ007
    except ValueError:
        msg = f"'{key}' is not a valid occurrence"
        raise EventError(msg) from None


def email_of(address: object) -> str:
    """The lowercase email of a calendar address like `mailto:Jane@Example.org`."""
    return re.sub(r"^mailto:", "", str(address).strip(), flags=re.IGNORECASE).lower()


def _set(component: Component, name: str, value: object) -> None:
    """Replace a property, or remove it if the value is empty."""
    component.pop(name, None)
    if value is not None and value != "":
        component.add(name, value)


def _local(value: datetime | date, tz: tzinfo) -> datetime:
    """Any DTSTART/DTEND value as an aware datetime in the display time zone."""
    if isinstance(value, datetime):
        return value.astimezone(tz) if value.tzinfo else value.replace(tzinfo=tz)
    return datetime.combine(value, time(), tzinfo=tz)


def _is_all_day(value: object) -> bool:
    """Whether a DTSTART value is a date without a time."""
    return not isinstance(value, datetime)


# ---------------------------------------------------------------------------------------------
# Structure of a resource
# ---------------------------------------------------------------------------------------------


def vevents(cal: Calendar) -> list[Component]:
    """All events of the resource, master first."""
    return sorted(cal.walk("VEVENT"), key=lambda c: "RECURRENCE-ID" in c)


def master_of(cal: Calendar) -> Component:
    """The master event.

    Raises:
        EventError: if the resource has none
    """
    for component in cal.walk("VEVENT"):
        if "RECURRENCE-ID" not in component:
            return component
    msg = "The event has no main component"
    raise EventError(msg)


def _overrides(cal: Calendar) -> list[Component]:
    return [c for c in cal.walk("VEVENT") if "RECURRENCE-ID" in c]


def is_recurring(master: Component) -> bool:
    """Whether the master repeats."""
    return "RRULE" in master or "RDATE" in master


def when_text(occ: Occurrence) -> str:
    """The date and time of an occurrence, as one line."""
    day = "%a %Y-%m-%d"
    if occ.all_day:
        last = occ.end - timedelta(days=1)
        if last.date() <= occ.start.date():
            return f"{occ.start:{day}} (all day)"
        return f"{occ.start:{day}} - {last:{day}} (all day)"
    if occ.start.date() == occ.end.date():
        return f"{occ.start:{day}}, {occ.start:%H:%M}-{occ.end:%H:%M} {occ.start:%Z}"
    return f"{occ.start:{day} %H:%M} - {occ.end:{day} %H:%M} {occ.start:%Z}"


def attendee_emails(components: Iterable[Component]) -> list[str]:
    """The addresses of all attendees of the components, in order, without duplicates."""
    emails: dict[str, None] = {}
    for component in components:
        for attendee in attendees_of(component):
            emails[attendee.email] = None
    return list(emails)


def find_override(cal: Calendar, key: str) -> Component | None:
    """The override for the occurrence with this key, if there is one."""
    for component in _overrides(cal):
        if rid_key(dt_of(component, "RECURRENCE-ID")) == key:
            return component
    return None


def uid_of(cal: Calendar) -> str:
    """The UID of the resource."""
    return str(master_of(cal)["UID"])


# ---------------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------------


def attendee_props(component: Component) -> list[vCalAddress]:
    """The raw ATTENDEE properties of a component (one, several or none)."""
    raw = component.get("ATTENDEE", [])
    return raw if isinstance(raw, list) else [raw]


def attendees_of(component: Component) -> list[Attendee]:
    """The attendees of an event component."""
    result = []
    for item in attendee_props(component):
        params = item.params
        email = email_of(item)
        result.append(
            Attendee(
                email=email,
                name=str(params.get("CN", "")),
                partstat=str(params.get("PARTSTAT", "NEEDS-ACTION")).upper(),
                role=str(params.get("ROLE", "REQ-PARTICIPANT")).upper(),
            )
        )
    return result


def _read(
    component: Component,
    master: Component,
    key: str | None,
    cfg: Mapping[str, Any],
    *,
    overridden: bool,
) -> Occurrence:
    """Turn an (expanded or master) component into an Occurrence."""
    tz = tz_of(cfg)
    start_value = dt_of(component, "DTSTART")
    all_day = _is_all_day(start_value)
    start = _local(start_value, tz)
    if "DTEND" in component:
        end = _local(dt_of(component, "DTEND"), tz)
    elif "DURATION" in component:
        end = start + duration_of(component)
    else:
        end = start + (timedelta(days=1) if all_day else timedelta())
    organizer = email_of(component["ORGANIZER"]) if "ORGANIZER" in component else ""
    recurring = is_recurring(master)
    return Occurrence(
        uid=str(component["UID"]),
        rid=key if recurring else None,
        summary=str(component.get("SUMMARY", "")),
        start=start,
        end=end,
        all_day=all_day,
        cancelled=str(component.get("STATUS", "")).upper() == STATUS_CANCELLED,
        location=str(component.get("LOCATION", "")),
        description=str(component.get("DESCRIPTION", "")),
        description_html=description_html(component),
        organizer=organizer,
        foreign_organizer=bool(organizer) and organizer != cfg["ORGANIZER_EMAIL"].lower(),
        recurring=recurring,
        recurrence_text=(
            describe_rrule(master.get("RRULE"), dt_of(master, "DTSTART"), cfg) if recurring else ""
        ),
        overridden=overridden,
        attendees=attendees_of(component),
    )


def _occurrence_key(component: Component) -> str | None:
    """The key of an expanded occurrence (the library sets RECURRENCE-ID on all of them)."""
    value = component.get("RECURRENCE-ID")
    return rid_key(dt_of(component, "RECURRENCE-ID")) if value is not None else None


def occurrences(
    cal: Calendar, start: datetime, end: datetime, cfg: Mapping[str, Any]
) -> list[Occurrence]:
    """The occurrences of the resource that touch the time range, with overrides applied."""
    master = master_of(cal)
    overridden_keys = {rid_key(dt_of(c, "RECURRENCE-ID")) for c in _overrides(cal)}
    result = []
    for component in recurring_ical_events.of(cal).between(start, end):
        key = _occurrence_key(component)
        result.append(_read(component, master, key, cfg, overridden=key in overridden_keys))
    return result


def occurrence(cal: Calendar, rid: str | None, cfg: Mapping[str, Any]) -> Occurrence:
    """One occurrence (or the whole non-recurring event).

    Args:
        cal: the resource
        rid: key of the occurrence; None for the master (the series, or a single event)
        cfg: app config

    Raises:
        EventError: if there is no such occurrence
    """
    master = master_of(cal)
    if rid is None:
        return _read(master, master, None, cfg, overridden=False)
    if not is_recurring(master):
        msg = "The event does not repeat"
        raise EventError(msg)
    if (override := find_override(cal, rid)) is not None:
        return _read(override, master, rid, cfg, overridden=True)
    return _read(_generated(cal, master, rid), master, rid, cfg, overridden=False)


def _generated(cal: Calendar, master: Component, rid: str) -> Component:
    """The occurrence the master's rule generates at `rid`.

    Raises:
        EventError: if the rule generates none there
    """
    value = _parse_rid(rid, dt_of(master, "DTSTART"))
    if isinstance(value, datetime):
        window = (value, value + timedelta(seconds=1))
    else:
        window = (value, value + timedelta(days=1))
    for component in recurring_ical_events.of(cal).between(*window):
        if _occurrence_key(component) == rid:
            return component
    msg = "There is no such occurrence"
    raise EventError(msg)


# ---------------------------------------------------------------------------------------------
# Recurrence rules
# ---------------------------------------------------------------------------------------------


def _weekday_rule(start: datetime | date) -> str:
    """`FREQ=MONTHLY;BYDAY=2TU` for the weekday of `start` (5th weekday: the last)."""
    nth = (start.day - 1) // 7 + 1
    code = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")[start.weekday()]
    return f"FREQ=MONTHLY;BYDAY={-1 if nth == 5 else nth}{code}"  # noqa: PLR2004


def build_rrule(rec: Recurrence, start: datetime | date, tz: tzinfo) -> vRecur | None:
    """The RRULE for a preset, or None for "does not repeat"."""
    if rec.preset == "none":
        return None
    base = _weekday_rule(start) if rec.preset == "monthly_weekday" else _PRESET_RULES[rec.preset]
    if rec.until is not None:
        if isinstance(start, datetime):
            last = datetime.combine(rec.until, time(23, 59, 59), tzinfo=tz).astimezone(UTC)
            base += f";UNTIL={last:%Y%m%dT%H%M%SZ}"
        else:
            base += f";UNTIL={rec.until:%Y%m%d}"
    elif rec.count is not None:
        base += f";COUNT={rec.count}"
    return vRecur.from_ical(base)


def rrule_preset(
    rrule: vRecur | None, start: datetime | date, cfg: Mapping[str, Any]
) -> Recurrence:
    """The preset an existing rule corresponds to, or a Recurrence with preset "custom".

    "none" for no rule; "custom" for everything the presets cannot express.
    """
    if rrule is None:
        return Recurrence("none")
    until = rrule.get("UNTIL", [None])[0]
    count = rrule.get("COUNT", [None])[0]
    if isinstance(until, datetime):
        until = until.astimezone(tz_of(cfg)).date()
    rest = {
        key: [str(v) for v in values]
        for key, values in rrule.items()
        if key not in {"UNTIL", "COUNT"}
    }
    for preset, rule in {**_PRESET_RULES, "monthly_weekday": _weekday_rule(start)}.items():
        parsed = vRecur.from_ical(rule)
        if rest == {key: [str(v) for v in values] for key, values in parsed.items()}:
            return Recurrence(preset, until=until, count=count)
    return Recurrence("custom")


def describe_rrule(rrule: vRecur | None, start: datetime | date, cfg: Mapping[str, Any]) -> str:
    """A short description of the repetition, for display."""
    if rrule is None:
        return PRESETS["none"]
    rec = rrule_preset(rrule, start, cfg)
    if rec.preset == "custom":
        return f"Custom rule ({rrule.to_ical().decode()})"
    text = PRESETS[rec.preset]
    if rec.until:
        text += f", until {rec.until:%Y-%m-%d}"
    elif rec.count:
        text += f", {rec.count} times"
    return text


# ---------------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------------


def _organizer(cfg: Mapping[str, Any]) -> vCalAddress:
    organizer = vCalAddress(f"mailto:{cfg['ORGANIZER_EMAIL']}")
    if cfg.get("ORGANIZER_NAME"):
        organizer.params["CN"] = cfg["ORGANIZER_NAME"]
    return organizer


def new_attendee(email: str) -> vCalAddress:
    """An ATTENDEE that has not answered yet."""
    attendee = vCalAddress(f"mailto:{email}")
    attendee.params["CUTYPE"] = "INDIVIDUAL"
    attendee.params["ROLE"] = "REQ-PARTICIPANT"
    attendee.params["PARTSTAT"] = "NEEDS-ACTION"
    attendee.params["RSVP"] = "TRUE"
    return attendee


def _set_attendees(component: Component, emails: tuple[str, ...]) -> bool:
    """Make the attendee list match `emails`, keeping the answers of those who stay.

    Returns:
        Whether the list changed
    """
    existing = {email_of(a): a for a in attendee_props(component)}
    component.pop("ATTENDEE", None)
    for email in emails:
        component.add("ATTENDEE", existing.get(email) or new_attendee(email))
    return set(existing) != set(emails)


def _touch(component: Component, cfg: Mapping[str, Any]) -> None:
    """Mark a component as a new revision of ours: stamp, SEQUENCE and ORGANIZER.

    The organizer is always the app's identity, also for events somebody else created: only the
    organizer can send updates and cancellations that attendees honour.
    """
    now = utcnow()
    _set(component, "DTSTAMP", now)
    _set(component, "LAST-MODIFIED", now)
    _set(component, "SEQUENCE", int(component.get("SEQUENCE", 0)) + 1)
    _set(component, "ORGANIZER", _organizer(cfg))


def _set_description(component: Component, html: str) -> None:
    """Write the description in its three forms, or remove all of them if it is empty.

    `DESCRIPTION` gets the plain text (for clients without HTML) with the HTML as an `ALTREP`
    data URL (Thunderbird); `X-ALT-DESC` carries the HTML for Outlook and Exchange.
    """
    component.pop("DESCRIPTION", None)
    component.pop("X-ALT-DESC", None)
    plain = to_plain(html)
    if not plain:
        return
    altrep = _ALTREP_PREFIX + quote(html, safe="!~*'()")
    component.add("DESCRIPTION", plain, parameters={"ALTREP": altrep})
    component.add(
        "X-ALT-DESC",
        f"<html><body>{html}</body></html>",
        parameters={"FMTTYPE": "text/html"},
    )


def description_html(component: Component) -> str:
    """The sanitized HTML of the description of a component, also if only plain text exists.

    HTML from `ALTREP` or `X-ALT-DESC` is used only if its text still equals `DESCRIPTION`;
    otherwise a client changed one without the other and the plain text wins.

    ponytail: another client's plain text can differ from ours for the same HTML (links, lists),
    then its formatting is not shown here. Upgrade path: compare more loosely.
    """
    raw = component.get("DESCRIPTION", "")
    prop = raw[0] if isinstance(raw, list) and raw else raw
    plain = str(prop)
    if not plain.strip():
        return ""
    candidates = []
    altrep = str(getattr(prop, "params", {}).get("ALTREP", ""))
    if altrep.startswith(_ALTREP_PREFIX):
        candidates.append(unquote(altrep[len(_ALTREP_PREFIX) :]))
    alt = component.get("X-ALT-DESC")
    if alt is not None:
        candidates.append(re.sub(r"(?is)^.*?<body[^>]*>|</body>.*$", "", str(alt)))
    for candidate in candidates:
        clean = sanitize(candidate)
        if _squash(to_plain(clean)) == _squash(plain):
            return clean
    return from_plain(plain)


def _squash(text: str) -> str:
    """The text without whitespace differences, to compare two plain texts."""
    return re.sub(r"\s+", " ", text).strip()


def _fill(component: Component, data: EventData) -> None:
    """Write the fields of the form into a component. Everything else stays as it is."""
    _set(component, "SUMMARY", data.summary)
    _set(component, "LOCATION", data.location)
    _set_description(component, data.description)
    component.pop("DURATION", None)
    _set(component, "DTSTART", data.start)
    _set(component, "DTEND", data.end)


def _finish(cal: Calendar) -> Calendar:
    """Add the time zone definitions the resource refers to, as clients expect them."""
    cal.add_missing_timezones()
    return cal


def new_event(data: EventData, cfg: Mapping[str, Any]) -> Calendar:
    """A new resource for the event.

    Args:
        data: what the form delivered; its recurrence must be set
        cfg: app config
    """
    cal = Calendar()
    cal.add("PRODID", PRODID)
    cal.add("VERSION", "2.0")
    event = Event()
    event.add("UID", str(uuid.uuid4()))
    event.add("SEQUENCE", 0)
    _fill(event, data)
    _set(event, "ORGANIZER", _organizer(cfg))
    event.add("DTSTAMP", utcnow())
    event.add("CREATED", utcnow())
    _set_attendees(event, data.attendees)
    rule = build_rrule(data.recurrence or Recurrence(), data.start, tz_of(cfg))
    if rule is not None:
        event.add("RRULE", rule)
    if data.reminder is not None:
        alarm = Alarm()
        alarm.add("ACTION", "DISPLAY")
        alarm.add("DESCRIPTION", "Reminder")
        alarm.add("TRIGGER", -timedelta(minutes=data.reminder))
        event.add_component(alarm)
    cal.add_component(event)
    return _finish(cal)


def update_series(cal: Calendar, data: EventData, cfg: Mapping[str, Any]) -> Calendar:
    """Change the master (or the single event). Overrides keep their own times and texts.

    The attendee list is shared by all occurrences, so it is applied to the overrides too.
    """
    master = master_of(cal)
    _fill(master, data)
    _set_attendees(master, data.attendees)
    _touch(master, cfg)

    if data.recurrence is not None and data.recurrence.preset != "custom":
        rule = build_rrule(data.recurrence, data.start, tz_of(cfg))
        master.pop("RRULE", None)
        master.pop("RDATE", None)
        master.pop("EXDATE", None)
        if rule is not None:
            master.add("RRULE", rule)
        else:  # nothing to override any more
            cal.subcomponents = [c for c in cal.subcomponents if c is master or c.name != "VEVENT"]
    for override in _overrides(cal):
        if _set_attendees(override, data.attendees):
            _touch(override, cfg)
    return _finish(cal)


def ensure_override(cal: Calendar, rid: str) -> Component:
    """The override for an occurrence; created from the master if there is none yet.

    Raises:
        EventError: if the event does not repeat or has no such occurrence
    """
    master = master_of(cal)
    if not is_recurring(master):
        msg = "The event does not repeat"
        raise EventError(msg)
    if (override := find_override(cal, rid)) is not None:
        return override
    generated = _generated(cal, master, rid)  # raises if the rule produces no occurrence there
    override = copy.deepcopy(master)
    for name in ("RRULE", "RDATE", "EXRULE", "EXDATE", "DURATION"):
        override.pop(name, None)
    # The copy still has the master's times: move it to the date of the occurrence
    _set(override, "DTSTART", dt_of(generated, "DTSTART"))
    _set(override, "DTEND", dt_of(generated, "DTEND") if "DTEND" in generated else None)
    override.add("RECURRENCE-ID", _parse_rid(rid, dt_of(master, "DTSTART")))
    cal.add_component(override)  # the copy carries the master's SEQUENCE; callers touch it
    return override


def update_occurrence(cal: Calendar, rid: str, data: EventData, cfg: Mapping[str, Any]) -> Calendar:
    """Change one occurrence of a recurring event (creates or updates its override)."""
    override = ensure_override(cal, rid)
    _fill(override, data)
    _set_attendees(override, data.attendees)
    _touch(override, cfg)
    return _finish(cal)


def cancel_series(cal: Calendar, cfg: Mapping[str, Any]) -> Calendar:
    """Cancel the whole event: the master and all overrides."""
    for component in vevents(cal):
        _set(component, "STATUS", STATUS_CANCELLED)
        _touch(component, cfg)
    return _finish(cal)


def cancel_occurrence(cal: Calendar, rid: str, cfg: Mapping[str, Any]) -> Calendar:
    """Cancel one occurrence. It becomes an override with STATUS:CANCELLED, not an EXDATE.

    That way Nextcloud sends the attendees a cancellation for exactly this date.
    """
    override = ensure_override(cal, rid)
    _set(override, "STATUS", STATUS_CANCELLED)
    _touch(override, cfg)
    return _finish(cal)
