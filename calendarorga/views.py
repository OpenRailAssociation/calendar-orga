# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""The pages: calendars, event list and detail, create, edit, cancel, audit log."""

from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, timedelta
from typing import Any

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from icalendar import Calendar
from markupsafe import Markup
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.wrappers import Response
from wtforms.fields import SelectChoice

from . import __version__, caldavio, events, models, notify
from .auth import current_user, login_required
from .events import Occurrence, dt_of
from .extensions import db
from .forms import EventForm
from .permissions import my_calendars, require_calendar

bp = Blueprint("main", __name__)

DEFAULT_WEEKS = 8
MAX_WEEKS = 52
LOG_ENTRIES = 200
CONFLICT_MESSAGE = (
    "Somebody else changed this event in the meantime. Your change was not saved. "
    "Please check the current state and try again."
)


@bp.app_context_processor
def _inject() -> dict[str, Any]:
    return {
        "version": __version__,
        "app_title": current_app.config["APP_TITLE"],
        "user": current_user(),
        "PRESETS": events.PRESETS,
    }


@bp.app_template_filter("html")
def _html(sanitized: str) -> Markup:
    """Mark HTML as safe. Only for text that went through `markup.sanitize()`."""
    return Markup(sanitized)  # noqa: S704  # sanitized by markup.sanitize (see Occurrence)


@bp.app_template_filter("when")
def _when(occ: Occurrence) -> str:
    """The date and time of an occurrence, as one line."""
    return events.when_text(occ)


def _cfg() -> Mapping[str, Any]:
    return current_app.config


def _actor() -> str:
    user = current_user() or {}
    return f"{user.get('name', '?')} <{user.get('email', '')}>"


def _sent_by() -> str:
    """Who sends the invitations, for the messages to the user."""
    return "by email" if notify.enabled(_cfg()) else "by Nextcloud"


def _notify(
    cal: Calendar, *, rid: str | None = None, cancelled: bool = False, before: Iterable[str] = ()
) -> None:
    """Send the mails for a saved change, if the app sends them; tell the user about failures."""
    if not notify.enabled(_cfg()):
        return
    failed = notify.notify(_cfg(), cal, rid=rid, cancelled=cancelled, before=before)
    if failed:
        flash(
            "The change was saved, but these attendees did not get their email: "
            f"{', '.join(failed)}. Check the mail settings, and save again to send it once more.",
            "error",
        )


def _resource(cal_cfg: Mapping[str, Any], uid: str) -> caldavio.Resource:
    """The event, or a 404."""
    try:
        return caldavio.get(_cfg(), cal_cfg, uid)
    except caldavio.NotFoundError:
        abort(404, "There is no such event in this calendar.")


def _occurrence(resource: caldavio.Resource, rid: str | None) -> Occurrence:
    """The occurrence the URL points to, or a 404."""
    try:
        return events.occurrence(resource.calendar, rid, _cfg())
    except events.EventError as e:
        abort(404, str(e))


def _detail_url(cal_id: str, uid: str, rid: str | None) -> str:
    return url_for("main.event_detail", cal_id=cal_id, uid=uid, rid=rid)


def _conflict(cal_id: str, uid: str, rid: str | None) -> Response:
    """Tell the user that somebody else was faster, and show the current state."""
    flash(CONFLICT_MESSAGE, "error")
    return redirect(_detail_url(cal_id, uid, rid))


def _check_version(resource: caldavio.Resource, form_etag: str | None) -> None:
    """Refuse to change an event that changed since the user's page was made.

    Raises:
        caldavio.ConflictError: if the version differs
    """
    if form_etag and resource.etag and form_etag != resource.etag:
        raise caldavio.ConflictError


@bp.get("/status")
def status() -> tuple[str, int, dict[str, str]]:
    """Plain-text health check for monitoring (Icinga): database and every calendar.

    Needs no login and shows no details, only which part failed. The details are in the log.
    """
    failed = []
    try:
        db.session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        current_app.logger.exception("Status check: database not available")
        failed.append("database")
    for cal_cfg in _cfg()["CALENDARS"]:
        try:
            caldavio.ping(_cfg(), cal_cfg)
        except caldavio.CalDAVError:
            failed.append(f"calendar {cal_cfg['id']}")
    body = f"CRITICAL: {', '.join(failed)} not available\n" if failed else "OK\n"
    return body, 503 if failed else 200, {"Content-Type": "text/plain; charset=utf-8"}


@bp.get("/")
@login_required
def index() -> str:
    """The calendars the user may manage."""
    calendars = my_calendars()
    if not calendars:
        abort(403, "Your account is not in a group that may manage a calendar.")
    return render_template("index.html", calendars=calendars)


@bp.get("/c/<cal_id>/")
@login_required
def event_list(cal_id: str) -> str:
    """Upcoming occurrences of a calendar."""
    cal_cfg = require_calendar(cal_id)
    tz = events.tz_of(_cfg())
    try:
        first = date.fromisoformat(request.args["from"])
    except (KeyError, ValueError):
        first = events.utcnow().astimezone(tz).date()
    weeks = min(max(request.args.get("weeks", DEFAULT_WEEKS, type=int), 1), MAX_WEEKS)
    start = datetime.combine(first, time(), tzinfo=tz)
    end = start + timedelta(weeks=weeks)

    occurrences: list[Occurrence] = []
    for resource in caldavio.search(_cfg(), cal_cfg, start, end):
        try:
            occurrences += events.occurrences(resource.calendar, start, end, _cfg())
        except events.EventError:
            continue  # a broken event must not hide the others
    occurrences.sort(key=lambda o: (o.start, o.summary))
    return render_template(
        "event_list.html",
        cal=cal_cfg,
        occurrences=occurrences,
        weeks=weeks,
        first=first,
        previous=first - timedelta(weeks=weeks),
        following=first + timedelta(weeks=weeks),
    )


@bp.get("/c/<cal_id>/e/<uid>/")
@login_required
def event_detail(cal_id: str, uid: str) -> str:
    """One event or occurrence with its attendees and their answers."""
    cal_cfg = require_calendar(cal_id)
    resource = _resource(cal_cfg, uid)
    rid = request.args.get("rid") or None
    occ = _occurrence(resource, rid)
    upcoming: list[Occurrence] = []
    if occ.recurring and rid is None:  # series view: show the next dates to pick one
        now = events.utcnow()
        upcoming = events.occurrences(resource.calendar, now, now + timedelta(days=366), _cfg())[
            :10
        ]
    return render_template(
        "event_detail.html",
        cal=cal_cfg,
        occ=occ,
        rid=rid,
        etag=resource.etag or "",
        upcoming=upcoming,
        organizer_email=_cfg()["ORGANIZER_EMAIL"],
    )


def _initial(occ: Occurrence, master: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """The form values for an existing event."""
    rec = events.rrule_preset(master.get("RRULE"), dt_of(master, "DTSTART"), cfg)
    last = occ.end - timedelta(days=1) if occ.all_day else occ.end
    return {
        "summary": occ.summary,
        "all_day": occ.all_day,
        "start": occ.start.replace(tzinfo=None),
        "end": last.replace(tzinfo=None),
        "location": occ.location,
        "description": occ.description_html,
        "attendees": "\n".join(a.email for a in occ.attendees),
        "recurrence": rec.preset,
        "until": rec.until,
        "count": rec.count,
    }


@bp.route("/new", methods=["GET", "POST"])
@login_required
def event_new() -> str | Response:
    """Create an event in one of the user's calendars."""
    calendars = my_calendars()
    if not calendars:
        abort(403, "Your account is not in a group that may manage a calendar.")
    form = EventForm()
    form.calendar.choices = [SelectChoice(c["id"], c["name"]) for c in calendars]
    del form.etag
    if request.method == "GET" and request.args.get("calendar") in {c["id"] for c in calendars}:
        form.calendar.data = request.args["calendar"]

    if form.validate_on_submit():
        cal_cfg = require_calendar(str(form.calendar.data))
        data = form.to_data(events.tz_of(_cfg()))
        cal = events.new_event(data, _cfg())
        try:
            caldavio.create(_cfg(), cal_cfg, cal)
        except caldavio.CalDAVError:
            flash("The event could not be saved, Nextcloud is not available.", "error")
        else:
            uid = events.uid_of(cal)
            models.record(
                _actor(), cal_cfg["id"], uid, models.ACTION_CREATE, f'Created "{data.summary}"'
            )
            flash(f"The event was created. Invitations are sent {_sent_by()}.", "success")
            _notify(cal)
            return redirect(_detail_url(cal_cfg["id"], uid, None))
    return render_template("event_form.html", form=form, cal=None, occ=None, rid=None)


@bp.route("/c/<cal_id>/e/<uid>/edit", methods=["GET", "POST"])
@login_required
def event_edit(cal_id: str, uid: str) -> str | Response:
    """Edit an event, the whole series, or one occurrence (`?rid=`)."""
    cal_cfg = require_calendar(cal_id)
    resource = _resource(cal_cfg, uid)
    rid = request.args.get("rid") or None
    occ = _occurrence(resource, rid)
    master = events.master_of(resource.calendar)

    form = EventForm(data=_initial(occ, master, _cfg()) | {"etag": resource.etag or ""})
    del form.calendar, form.reminder
    rule = events.rrule_preset(master.get("RRULE"), dt_of(master, "DTSTART"), _cfg())
    if rid or rule.preset == "custom":  # an occurrence has no rule; a custom rule is kept as is
        del form.recurrence, form.until, form.count

    if form.validate_on_submit():
        data = form.to_data(events.tz_of(_cfg()))
        cal = resource.calendar
        before = notify.recipients(cal, rid)  # to find who is removed by this edit
        try:
            _check_version(resource, form.etag.data)
            if rid:
                events.update_occurrence(cal, rid, data, _cfg())
            else:
                events.update_series(cal, data, _cfg())
            resource.save(cal)
        except caldavio.ConflictError:
            return _conflict(cal_id, uid, rid)
        except events.EventError as e:
            abort(400, str(e))
        except caldavio.CalDAVError:
            flash("The event could not be saved, Nextcloud is not available.", "error")
        else:
            what = "this occurrence of" if rid else "the series" if occ.recurring else "event"
            models.record(
                _actor(),
                cal_id,
                uid,
                models.ACTION_UPDATE,
                f'Edited {what} "{data.summary}"',
                rid,
            )
            flash(f"The changes were saved. Attendees are notified {_sent_by()}.", "success")
            _notify(cal, rid=rid, before=before)
            return redirect(_detail_url(cal_id, uid, rid))
    return render_template("event_form.html", form=form, cal=cal_cfg, occ=occ, rid=rid)


@bp.post("/c/<cal_id>/e/<uid>/cancel")
@login_required
def event_cancel(cal_id: str, uid: str) -> Response:
    """Cancel an event, the whole series, or one occurrence (`rid` in the form)."""
    cal_cfg = require_calendar(cal_id)
    resource = _resource(cal_cfg, uid)
    rid = request.form.get("rid") or None
    occ = _occurrence(resource, rid)
    cal = resource.calendar
    try:
        _check_version(resource, request.form.get("etag"))
        if rid:
            events.cancel_occurrence(cal, rid, _cfg())
        else:
            events.cancel_series(cal, _cfg())
        resource.save(cal)
    except caldavio.ConflictError:
        return _conflict(cal_id, uid, rid)
    except events.EventError as e:
        abort(400, str(e))
    except caldavio.CalDAVError:
        flash("The event could not be cancelled, Nextcloud is not available.", "error")
        return redirect(_detail_url(cal_id, uid, rid))
    what = "this occurrence of" if rid else "the series" if occ.recurring else "event"
    models.record(
        _actor(), cal_id, uid, models.ACTION_CANCEL, f'Cancelled {what} "{occ.summary}"', rid
    )
    flash(f"The event was cancelled. Attendees are notified {_sent_by()}.", "success")
    _notify(cal, rid=rid, cancelled=True)
    return redirect(_detail_url(cal_id, uid, rid))


@bp.get("/c/<cal_id>/log")
@login_required
def audit_log(cal_id: str) -> str:
    """Who changed what in this calendar, newest first."""
    cal_cfg = require_calendar(cal_id)
    entries = db.session.scalars(
        select(models.AuditEntry)
        .where(models.AuditEntry.calendar_id == cal_id)
        .order_by(models.AuditEntry.timestamp.desc(), models.AuditEntry.id.desc())
        .limit(LOG_ENTRIES)
    ).all()
    return render_template(
        "audit_log.html", cal=cal_cfg, entries=entries, tz=events.tz_of(_cfg()), limit=LOG_ENTRIES
    )
