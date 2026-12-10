# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from authlib.integrations.base_client import OAuthError
from flask import redirect

from calendarorga import auth, permissions

from .conftest import CALENDARS, login


class FakeAuthentik:
    """Stands in for the Authlib client: no network, the tokens are set by the test."""

    def __init__(self, userinfo: dict | None, fetched: dict | None = None, error: bool = False):
        self.token = {"userinfo": userinfo}
        self.fetched = fetched or {}
        self.error = error
        self.redirect_uri = ""
        self.userinfo_calls = 0
        self.metadata: dict | Exception = {
            "end_session_endpoint": "https://auth.example.org/application/o/calendarorga/end-session/"
        }

    def load_server_metadata(self) -> dict:
        if isinstance(self.metadata, Exception):
            raise self.metadata
        return self.metadata

    def authorize_redirect(self, redirect_uri: str) -> Any:
        self.redirect_uri = redirect_uri
        return redirect("https://auth.example.org/authorize")

    def authorize_access_token(self) -> dict:
        if self.error:
            raise OAuthError("access_denied")
        return self.token

    def userinfo(self, token: dict) -> dict:
        self.userinfo_calls += 1
        return self.fetched


@pytest.fixture(name="authentik")
def fixture_authentik(monkeypatch):
    fake = FakeAuthentik(
        {"sub": "s1", "name": "Max Mehl", "email": "max@example.org", "groups": ["orga"]}
    )
    monkeypatch.setattr(auth, "_client", lambda: fake)
    return fake


def test_visitors_are_sent_to_the_login_and_back(client):
    response = client.get("/c/public/?weeks=2")
    assert response.status_code == 302
    location = urlsplit(response.headers["Location"])
    assert location.path == "/login"
    assert parse_qs(location.query) == {"next": ["/c/public/?weeks=2"]}


def test_login_redirects_to_authentik_with_the_callback(client, authentik):
    response = client.get("/login?next=/c/public/")
    assert response.headers["Location"] == "https://auth.example.org/authorize"
    assert authentik.redirect_uri == "http://localhost/auth/callback"


def test_callback_logs_in_and_goes_to_the_page_asked_for(client, authentik):
    client.get("/login?next=/c/public/")
    response = client.get("/auth/callback")
    assert response.headers["Location"] == "/c/public/"
    with client.session_transaction() as session:
        assert session["user"] == {
            "sub": "s1",
            "name": "Max Mehl",
            "email": "max@example.org",
            "groups": ["orga"],
        }
        assert session.permanent
    assert authentik.userinfo_calls == 0


@pytest.mark.parametrize("target", ["https://evil.example.com/", "//evil.example.com/", "/\\evil"])
def test_login_does_not_redirect_to_other_sites(client, authentik, target):
    client.get("/login", query_string={"next": target})
    assert client.get("/auth/callback").headers["Location"] == "/"


def test_callback_asks_the_userinfo_endpoint_if_groups_are_missing(client, authentik):
    authentik.token = {"userinfo": {"sub": "s1", "preferred_username": "max"}}
    authentik.fetched = {"groups": ["admins"]}
    client.get("/login")
    client.get("/auth/callback")
    with client.session_transaction() as session:
        assert session["user"]["groups"] == ["admins"]
        assert session["user"]["name"] == "max"
    assert authentik.userinfo_calls == 1


def test_callback_with_a_single_group_string(client, authentik):
    authentik.token = {"userinfo": {"sub": "s1", "groups": "orga"}}
    client.get("/auth/callback")
    with client.session_transaction() as session:
        assert session["user"]["groups"] == ["orga"]


def test_failed_login_is_a_401(client, authentik):
    authentik.error = True
    response = client.get("/auth/callback")
    assert response.status_code == 401
    with client.session_transaction() as session:
        assert "user" not in session


def test_logout_ends_the_session_and_goes_to_authentiks_end_session_page(client, authentik):
    login(client, ["orga"])
    response = client.post("/logout")
    assert response.headers["Location"] == authentik.metadata["end_session_endpoint"]
    with client.session_transaction() as session:
        assert "user" not in session
    assert client.get("/").status_code == 302


@pytest.mark.parametrize("metadata", [{}, OAuthError("down"), OSError("down")])
def test_logout_falls_back_to_a_local_page(client, authentik, metadata):
    authentik.metadata = metadata
    login(client, ["orga"])
    response = client.post("/logout")
    assert response.headers["Location"] == "/logged-out"
    with client.session_transaction() as session:
        assert "user" not in session


# --- who sees which calendar --------------------------------------------------------------------


def test_allowed_calendars_by_group():
    ids = lambda groups: [c["id"] for c in permissions.allowed_calendars(groups, CALENDARS)]
    assert ids(["orga"]) == ["public"]
    assert ids(["admins"]) == ["public", "internal"]
    assert ids(["orga", "other"]) == ["public"]
    assert ids(["other"]) == []
    assert ids([]) == []


def test_index_lists_only_the_calendars_of_the_users_groups(client):
    login(client, ["orga"])
    page = client.get("/").get_data(as_text=True)
    assert "Public events" in page
    assert "Internal" not in page
    login(client, ["admins"])
    page = client.get("/").get_data(as_text=True)
    assert "Public events" in page
    assert "Internal" in page


def test_user_without_a_matching_group_gets_a_403(client):
    login(client, ["strangers"])
    for url in ("/", "/new"):
        response = client.get(url)
        assert response.status_code == 403
        assert "not in a group" in response.get_data(as_text=True)


@pytest.mark.parametrize(
    "path", ["/c/internal/", "/c/internal/log", "/c/internal/e/x/", "/c/internal/e/x/edit"]
)
def test_other_calendars_are_forbidden(member, server, path):
    assert member.get(path).status_code == 403


def test_other_calendars_cannot_be_changed_either(member, server):
    assert member.post("/c/internal/e/x/cancel").status_code == 403


def test_unknown_calendar_is_a_404(member, server):
    assert member.get("/c/nope/").status_code == 404
