# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest
import yaml

from calendarorga.app import create_app
from calendarorga.config import AppConfig

EXAMPLE = Path(__file__).parent.parent / "config.example.yaml"


def write(tmp_path: Path, **changes) -> Path:
    """The example config with secrets filled in, and then the given changes."""
    values = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    values |= {
        "SECRET_KEY": "k" * 40,
        "CALDAV_APP_PASSWORD": "pw",
        "OIDC_CLIENT_ID": "id",
        "OIDC_CLIENT_SECRET": "secret",
        "DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
    }
    values |= changes
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({k: v for k, v in values.items() if v is not None}))
    return path


def test_example_config_is_valid_once_filled_in(tmp_path):
    config = AppConfig.from_yaml(write(tmp_path))
    assert config.CALENDARS[0]["id"] == "public"
    assert config.TIMEZONE == "Europe/Berlin"
    assert config.OIDC_GROUPS_CLAIM == "groups"  # default
    assert config.IMAP_PORT == 993
    assert not config.IMAP_HOST  # switched off in the example


def test_example_config_as_shipped_is_rejected():
    with pytest.raises(ValueError, match="too short"):
        AppConfig.from_yaml(EXAMPLE)


@pytest.mark.parametrize(
    "key",
    [
        "SECRET_KEY",
        "CALDAV_URL",
        "CALDAV_USER",
        "CALDAV_APP_PASSWORD",
        "ORGANIZER_EMAIL",
        "OIDC_ISSUER",
        "OIDC_CLIENT_ID",
        "OIDC_CLIENT_SECRET",
        "CALENDARS",
    ],
)
def test_missing_required_key(tmp_path, key):
    with pytest.raises(ValueError, match=key):
        AppConfig.from_yaml(write(tmp_path, **{key: None}))


def test_unknown_key_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="TYPO"):
        AppConfig.from_yaml(write(tmp_path, TYPO=1))


def test_calendar_needs_groups(tmp_path):
    calendars = [{"id": "x", "name": "X", "url": "https://x.example.org/", "groups": []}]
    with pytest.raises(ValueError, match=r"non-empty|too short"):
        AppConfig.from_yaml(write(tmp_path, CALENDARS=calendars))


def test_calendar_ids_must_be_unique(tmp_path):
    calendar = {"id": "x", "name": "X", "url": "https://x.example.org/", "groups": ["g"]}
    with pytest.raises(ValueError, match="unique id"):
        AppConfig.from_yaml(write(tmp_path, CALENDARS=[calendar, calendar]))


def test_unknown_timezone(tmp_path):
    with pytest.raises(ValueError, match="not a known IANA time zone"):
        AppConfig.from_yaml(write(tmp_path, TIMEZONE="Mars/Base"))


def test_imap_needs_credentials(tmp_path):
    with pytest.raises(ValueError, match="IMAP_USER must be set"):
        AppConfig.from_yaml(write(tmp_path, IMAP_HOST="imap.example.org"))


def test_app_starts_from_a_config_file(tmp_path):
    app = create_app(yaml_config_path=str(write(tmp_path)))
    assert [c["id"] for c in app.config["CALENDARS"]] == ["public", "internal"]


def test_missing_config_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        AppConfig.from_yaml(tmp_path / "nope.yaml")


def test_smtp_is_off_by_default_and_has_defaults(tmp_path):
    config = AppConfig.from_yaml(write(tmp_path))
    assert not config.SMTP_HOST
    assert (config.SMTP_PORT, config.SMTP_SECURITY) == (587, "starttls")


def test_smtp_settings_are_accepted(tmp_path):
    path = write(
        tmp_path,
        SMTP_HOST="smtp.example.org",
        SMTP_USER="u",
        SMTP_PASSWORD="p",
        SMTP_SECURITY="ssl",
        SMTP_PORT=465,
    )
    assert AppConfig.from_yaml(path).SMTP_SECURITY == "ssl"


def test_smtp_user_needs_a_password(tmp_path):
    with pytest.raises(ValueError, match="SMTP_PASSWORD"):
        AppConfig.from_yaml(write(tmp_path, SMTP_HOST="smtp.example.org", SMTP_USER="u"))


def test_smtp_security_must_be_a_known_value(tmp_path):
    with pytest.raises(ValueError, match="starttls"):
        AppConfig.from_yaml(write(tmp_path, SMTP_SECURITY="tls"))
