# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Configuration for calendarorga."""

import json
import logging
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from jsonschema import FormatChecker, validate
from jsonschema.exceptions import ValidationError
from platformdirs import user_config_path

APP_NAME = "calendarorga"


def _load_config_schema() -> dict:
    """Load the configuration schema from JSON file.

    Returns:
        Dictionary with the configuration schema
    """
    schema_path = Path(__file__).parent / "config_schema.json"
    with schema_path.open(encoding="utf-8") as f:
        return json.load(f)


CONFIG_SCHEMA = _load_config_schema()


def default_config_path() -> str:
    """Where the configuration file is looked for if no path is given.

    This is the user config directory of the platform, e.g. `~/.config/calendarorga/config.yaml`
    on Linux. Unlike a relative path, it does not depend on the directory the app is started
    from. Nothing is created.
    """
    return str(user_config_path(appname=APP_NAME) / "config.yaml")


def default_database_uri() -> str:
    """Database URI used if the config sets no DATABASE_URI: SQLite next to the config file.

    The directory is created if needed, because SQLite cannot do that.
    """
    directory = user_config_path(appname=APP_NAME)
    directory.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{directory / 'calendarorga.db'}"


class AppConfig:  # pylint: disable=too-few-public-methods
    """Flask configuration from YAML file with some defaults."""

    # App settings
    DATABASE_URI: str = ""  # Empty here; app setup falls back to SQLite in the user config dir.
    SECRET_KEY: str = ""  # Empty here; production startup requires a non-empty value.
    TRUSTED_PROXIES: int = 1  # Number of reverse proxies in front (ProxyFix); 0 disables
    TIMEZONE: str = "UTC"  # IANA time zone in which events are entered and shown
    SESSION_HOURS: float = 8  # Login lifetime; groups are only re-read at login
    APP_TITLE: str = "Calendar Orga"  # Shown in the navigation bar and the page titles

    # CalDAV (Nextcloud) and the identity the app acts as
    CALDAV_URL: str = ""
    CALDAV_USER: str = ""
    CALDAV_APP_PASSWORD: str = ""
    ORGANIZER_EMAIL: str = ""  # Must be an address of CALDAV_USER, so Nextcloud treats it as owner
    ORGANIZER_NAME: str = ""

    # OIDC (Authentik)
    OIDC_ISSUER: str = ""
    OIDC_CLIENT_ID: str = ""
    OIDC_CLIENT_SECRET: str = ""
    OIDC_GROUPS_CLAIM: str = "groups"
    OIDC_SCOPE: str = "openid profile email"

    # Calendars: [{id, name, url, groups}]
    CALENDARS: ClassVar[list[dict[str, Any]]] = []

    # IMAP (replies to invitations that arrive by email only). Empty IMAP_HOST disables it.
    IMAP_HOST: str = ""
    IMAP_PORT: int = 993
    IMAP_USER: str = ""
    IMAP_PASSWORD: str = ""
    IMAP_FOLDER: str = "INBOX"
    IMAP_PROCESSED_FOLDER: str = "Processed"
    IMAP_LOOKBACK_DAYS: int = 30

    # SMTP (invitations, updates and cancellations). Empty SMTP_HOST: Nextcloud sends them.
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_SECURITY: str = "starttls"  # starttls, ssl or none

    @classmethod
    def validate_config_schema(cls, cfg: dict, schema: dict) -> None:
        """Validate the config against a JSON schema."""
        try:
            validate(instance=cfg, schema=schema, format_checker=FormatChecker())
        except ValidationError as e:
            logging.critical("Config validation failed: %s", e.message)
            raise ValueError(e) from None
        logging.debug("Config validated successfully against schema.")

    @classmethod
    def validate_semantics(cls, cfg: dict) -> None:
        """Validate what a JSON schema cannot: time zone, unique calendars, IMAP and SMTP.

        Raises:
            ValueError: with a readable message if a value is invalid
        """
        tz = cfg.get("TIMEZONE", cls.TIMEZONE)
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            msg = f"TIMEZONE '{tz}' is not a known IANA time zone (e.g. Europe/Berlin)"
            raise ValueError(msg) from None

        ids = [c["id"] for c in cfg.get("CALENDARS", [])]
        if len(ids) != len(set(ids)):
            msg = "CALENDARS: every calendar needs a unique id"
            raise ValueError(msg)

        if cfg.get("IMAP_HOST"):
            for key in ("IMAP_USER", "IMAP_PASSWORD"):
                if not cfg.get(key):
                    msg = f"{key} must be set if IMAP_HOST is set"
                    raise ValueError(msg)

        if cfg.get("SMTP_USER") and not cfg.get("SMTP_PASSWORD"):
            msg = "SMTP_PASSWORD must be set if SMTP_USER is set"
            raise ValueError(msg)
        if cfg.get("SMTP_HOST") and not cfg.get("ORGANIZER_EMAIL"):
            msg = "ORGANIZER_EMAIL must be set if SMTP_HOST is set (it is the sender)"
            raise ValueError(msg)

    @classmethod
    def load_from_yaml(cls, yaml_path: str | Path) -> dict[str, Any]:
        """Load and validate configuration from YAML file.

        Args:
            yaml_path: Path to YAML configuration file

        Returns:
            Dictionary with configuration values
        """
        logging.debug("Loading configuration from YAML file: %s", yaml_path)
        try:
            with Path(yaml_path).open(encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except FileNotFoundError:
            logging.critical("Configuration file not found: %s", yaml_path)
            raise
        except yaml.YAMLError as e:
            logging.critical("Error parsing YAML configuration file: %s", e)
            raise
        cls.validate_config_schema(data, CONFIG_SCHEMA)
        cls.validate_semantics(data)
        return data

    @classmethod
    def from_yaml(cls, yaml_path: str | Path) -> "AppConfig":
        """Create Config instance from YAML file, overriding class defaults.

        Args:
            yaml_path (str | Path): Path to YAML configuration file

        Returns:
            Config instance with merged configuration
        """
        config = cls()
        for key, value in cls.load_from_yaml(yaml_path).items():
            setattr(config, key, value)
        return config
