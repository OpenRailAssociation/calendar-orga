# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Login through Authentik (OIDC). The user and their groups live in the session."""

import logging
from collections.abc import Callable
from functools import wraps
from typing import Any

from authlib.integrations.base_client import OAuthError
from authlib.integrations.flask_client import OAuth
from flask import (
    Blueprint,
    Flask,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.wrappers import Response

SESSION_USER = "user"
SESSION_NEXT = "next"
_EXTENSION = "calendarorga_oauth"

bp = Blueprint("auth", __name__)


def init_app(app: Flask) -> None:
    """Register the Authentik client on the app."""
    oauth = OAuth(app)
    issuer = str(app.config["OIDC_ISSUER"]).rstrip("/")
    oauth.register(
        name="authentik",
        client_id=app.config["OIDC_CLIENT_ID"],
        client_secret=app.config["OIDC_CLIENT_SECRET"],
        server_metadata_url=f"{issuer}/.well-known/openid-configuration",
        client_kwargs={"scope": app.config["OIDC_SCOPE"]},
    )
    app.extensions[_EXTENSION] = oauth
    app.register_blueprint(bp)


def _client() -> Any:  # noqa: ANN401
    """The Authentik client. A function so that tests can replace it."""
    return current_app.extensions[_EXTENSION].authentik


def current_user() -> dict[str, Any] | None:
    """The logged-in user: sub, name, email and groups; None if not logged in."""
    return session.get(SESSION_USER)


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Send visitors without a session to the login."""

    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        if current_user() is None:
            target = request.full_path.rstrip("?") if request.method == "GET" else ""
            return redirect(url_for("auth.login", next=target))
        return view(*args, **kwargs)

    return wrapper


def _is_local_path(path: str) -> bool:
    """Whether a `next` target stays on this site (no open redirect)."""
    return path.startswith("/") and not path.startswith(("//", "/\\"))


def _claims(token: dict[str, Any]) -> dict[str, Any]:
    """The user's claims: from the ID token, plus the userinfo endpoint if groups are missing."""
    claims = dict(token.get("userinfo") or {})
    if current_app.config["OIDC_GROUPS_CLAIM"] not in claims:
        claims.update(_client().userinfo(token=token))
    return claims


@bp.get("/login")
def login() -> Response:
    """Start the login at Authentik."""
    target = request.args.get("next", "")
    session[SESSION_NEXT] = target if _is_local_path(target) else ""
    return _client().authorize_redirect(url_for("auth.callback", _external=True))


@bp.get("/auth/callback")
def callback() -> Response:
    """Finish the login: read the user and groups from the tokens."""
    target = session.get(SESSION_NEXT, "")
    try:
        claims = _claims(_client().authorize_access_token())
    except OAuthError as e:
        logging.warning("Login failed: %s", e)
        abort(401, "The login failed. Please try again.")

    groups = claims.get(current_app.config["OIDC_GROUPS_CLAIM"], [])
    session.clear()
    session.permanent = True
    session[SESSION_USER] = {
        "sub": claims.get("sub", ""),
        "name": claims.get("name") or claims.get("preferred_username") or claims.get("email", ""),
        "email": claims.get("email", ""),
        "groups": [groups] if isinstance(groups, str) else list(groups),
    }
    return redirect(target if _is_local_path(target) else url_for("main.index"))


@bp.post("/logout")
def logout() -> Response:
    """End the local session, then send the user to Authentik's end-session page.

    There they can also end their Authentik session (as after logging out of Nextcloud). If the
    provider does not announce an end-session endpoint, or cannot be reached, a local page is shown.
    """
    session.clear()
    try:
        endpoint = _client().load_server_metadata().get("end_session_endpoint")
    except (OAuthError, OSError) as e:
        logging.warning("Could not read the end-session endpoint: %s", e)
        endpoint = None
    return redirect(endpoint or url_for("auth.logged_out"))


@bp.get("/logged-out")
def logged_out() -> str:
    """A page for those who logged out, with a way back in."""
    return render_template("logged_out.html")
