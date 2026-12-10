# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Who may do what with a calendar.

Today: a member of any group listed for a calendar may see and manage it. Every access check goes
through this module, so a split into view and manage groups, or an admin group, only changes it.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from flask import current_app
from werkzeug.exceptions import Forbidden, NotFound

from .auth import current_user


def allowed_calendars(
    groups: Iterable[str], calendars: Iterable[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The calendars that members of the given groups may manage."""
    user_groups = set(groups)
    return [c for c in calendars if user_groups & set(c["groups"])]


def my_calendars() -> list[Mapping[str, Any]]:
    """The calendars the logged-in user may manage."""
    user = current_user()
    if user is None:
        return []
    return allowed_calendars(user["groups"], current_app.config["CALENDARS"])


def require_calendar(calendar_id: str) -> Mapping[str, Any]:
    """The configured calendar, if the logged-in user may manage it.

    Raises:
        werkzeug.exceptions.NotFound: if there is no such calendar
        werkzeug.exceptions.Forbidden: if the user's groups do not allow it
    """
    for calendar in current_app.config["CALENDARS"]:
        if calendar["id"] == calendar_id:
            if calendar not in my_calendars():
                msg = "Your groups do not allow access to this calendar."
                raise Forbidden(msg)
            return calendar
    msg = "There is no such calendar."
    raise NotFound(msg)
