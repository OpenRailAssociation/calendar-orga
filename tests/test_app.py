# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

import subprocess
import sys

import pytest

from calendarorga import wsgi
from calendarorga.app import create_app

from .conftest import TEST_CONFIG


def test_empty_secret_key_is_refused():
    with pytest.raises(ValueError, match="SECRET_KEY"):
        create_app(config_overrides={"SECRET_KEY": "", "SQLALCHEMY_DATABASE_URI": "sqlite://"})


def test_security_headers_and_no_caching(client):
    response = client.get("/logged-out")
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    # the logout form redirects to Authentik, which form-action also governs
    assert response.headers["Content-Security-Policy"].endswith(
        "form-action 'self' https://auth.example.org"
    )
    assert response.headers["Referrer-Policy"] == "same-origin"
    assert response.headers["Cache-Control"] == "no-store"
    assert "no-store" not in client.get("/static/style.css").headers.get("Cache-Control", "")


def test_csp_allows_the_editor_but_no_inline_script(client):
    csp = client.get("/logged-out").headers["Content-Security-Policy"]
    assert "img-src 'self' data:" in csp  # icons of the Trix toolbar
    assert "script-src" not in csp  # scripts fall back to 'self': no inline script
    assert "unsafe-inline" not in csp
    nonce = csp.split("'nonce-")[1].split("'")[0]
    assert (
        nonce
        != client.get("/logged-out")
        .headers["Content-Security-Policy"]
        .split("'nonce-")[1]
        .split("'")[0]
    )


def test_errors_use_the_friendly_page(client):
    response = client.get("/nothing-here")
    assert response.status_code == 404
    assert b"404" in response.data


def test_favicon_is_linked_and_served(client):
    page = client.get("/logged-out").get_data(as_text=True)
    assert 'rel="icon" href="/static/favicon.png"' in page
    response = client.get("/static/favicon.png")
    assert response.status_code == 200
    assert response.data.startswith(b"\x89PNG")


def test_footer_links_to_the_project(client):
    page = client.get("/logged-out").get_data(as_text=True)
    assert 'href="https://github.com/OpenRailAssociation/calendar-orga"' in page


def test_title_is_configurable(app, client):
    page = client.get("/logged-out").get_data(as_text=True)
    assert "<title>Logged out · Calendar Orga</title>" in page
    app.config["APP_TITLE"] = "Team Calendars"
    page = client.get("/logged-out").get_data(as_text=True)
    assert "<title>Logged out · Team Calendars</title>" in page
    assert 'class="brand"' in page
    assert ">Team Calendars</a>" in page


def test_session_cookie_flags(app, client):
    assert app.config["SESSION_COOKIE_HTTPONLY"]
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert app.config["PERMANENT_SESSION_LIFETIME"].total_seconds() == 8 * 3600
    assert TEST_CONFIG["SESSION_COOKIE_SECURE"] is False  # tests only; the default is secure


def test_gunicorn_command_line(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, check: calls.append(cmd))
    monkeypatch.setattr(sys, "argv", ["calendarorga", "-c", "/etc/co.yaml", "-b", "127.0.0.1:9"])
    wsgi.gunicorn()
    (cmd,) = calls
    assert cmd[cmd.index("-b") + 1] == "127.0.0.1:9"
    assert "calendarorga.wsgi:main()" in cmd
    assert "CONFIG_FILE=/etc/co.yaml" in cmd


def test_wsgi_main_needs_a_config_file(monkeypatch):
    monkeypatch.delenv("CONFIG_FILE", raising=False)
    assert wsgi.main() is None
    monkeypatch.setenv("CONFIG_FILE", "/does/not/exist.yaml")
    assert wsgi.main() is None
