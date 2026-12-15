# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Flask app and CLI for calendarorga."""

import argparse
import logging
import secrets
import sys
from datetime import timedelta
from logging.config import dictConfig
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, g, render_template, request
from flask_migrate import Migrate, check, downgrade, migrate, upgrade
from flask_wtf import CSRFProtect
from sqlalchemy import inspect
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from . import __version__, auth, caldavio, imapjob, models
from .config import AppConfig, default_config_path, default_database_uri
from .extensions import db
from .views import bp

DEFAULT_PORT = 5263


def configure_logging(debug: bool) -> None:
    """Configure logging."""
    dictConfig(
        {
            "version": 1,
            "formatters": {
                "default": {"format": "[%(asctime)s] %(levelname)s in %(module)s: %(message)s"}
            },
            "handlers": {
                "wsgi": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://flask.logging.wsgi_errors_stream",
                    "formatter": "default",
                }
            },
            "root": {"level": "DEBUG" if debug else "INFO", "handlers": ["wsgi"]},
        }
    )


def _register_error_handlers(app: Flask) -> None:
    """Render all errors with the friendly error page."""

    @app.errorhandler(HTTPException)
    def http_error(e: HTTPException) -> tuple[str, int]:
        return render_template("error.html", status=e.code, message=e.description), e.code or 500

    @app.errorhandler(caldavio.CalDAVError)
    def caldav_error(e: caldavio.CalDAVError) -> tuple[str, int]:
        logging.error("CalDAV error: %s", e)
        message = "The calendar server is not available right now. Please try again in a moment."
        return render_template("error.html", status=503, message=message), 503


def create_app(
    config_overrides: dict | None = None,
    yaml_config_path: str | None = None,
    debug: bool = False,
) -> Flask:
    """Create Flask app.

    Args:
        config_overrides (dict): optional dict to update app.config before DB init (e.g. for tests)
        yaml_config_path (str): optional path to YAML configuration file
        debug (bool): if True, enable debug mode

    Returns:
        Flask: the Flask application
    """
    app = Flask(__name__)

    appconfig = AppConfig.from_yaml(yaml_config_path) if yaml_config_path else AppConfig()
    app.config.from_object(appconfig)
    app.debug = debug
    app.config["DEBUG"] = debug
    if config_overrides:
        app.config.update(config_overrides)

    # Fail fast if SECRET_KEY is not set: an empty key makes sessions and CSRF trivially forgeable
    if not app.config.get("TESTING") and not app.config.get("SECRET_KEY"):
        msg = "SECRET_KEY must be set and non-empty in your config.yaml"
        raise ValueError(msg)

    # Database. Default: next to the config file in the user config directory, as for the config
    if "SQLALCHEMY_DATABASE_URI" not in app.config:
        app.config["SQLALCHEMY_DATABASE_URI"] = app.config["DATABASE_URI"] or default_database_uri()
    logging.info("Using database at %s", app.config["SQLALCHEMY_DATABASE_URI"])
    db.init_app(app)
    Migrate(app=app, db=db, directory=str(Path(__file__).parent.resolve() / "migrations"))

    # Trust headers from the reverse proxy: the OIDC redirect URL needs the real scheme and host
    if hops := app.config["TRUSTED_PROXIES"]:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops, x_prefix=hops)

    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=not debug,
        SESSION_COOKIE_SAMESITE="Lax",  # Lax, not Strict: the login comes back from Authentik
        PERMANENT_SESSION_LIFETIME=timedelta(hours=app.config["SESSION_HOURS"]),
    )
    CSRFProtect(app)

    auth.init_app(app)
    app.register_blueprint(bp)
    _register_error_handlers(app)

    @app.before_request
    def make_csp_nonce() -> None:
        g.csp_nonce = secrets.token_urlsafe(16)  # lets Trix insert its <style> (see base.html)

    @app.context_processor
    def inject_csp_nonce() -> dict[str, str]:
        return {"csp_nonce": g.get("csp_nonce", "")}

    @app.after_request
    def set_security_headers(response: Response) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        # "same-origin", not "no-referrer": Flask-WTF checks the Referer of form posts over HTTPS
        response.headers["Referrer-Policy"] = "same-origin"
        # form-action also covers redirects after a form post: logout redirects to Authentik
        issuer = urlsplit(app.config["OIDC_ISSUER"])
        form_action = f"'self' {issuer.scheme}://{issuer.netloc}" if issuer.netloc else "'self'"
        # img-src data: is for the icons of the Trix toolbar; the nonce for the <style> it injects
        nonce = f" 'nonce-{g.csp_nonce}'" if "csp_nonce" in g else ""
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; img-src 'self' data:; style-src 'self'{nonce}; "
            f"frame-ancestors 'none'; form-action {form_action}"
        )
        # Pages contain event details and names: only static files may be cached
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    return app


def create_app_wrapper(app_config_path: str, debug: bool) -> Flask:
    """Create the app from arguments. Used by the CLI and by WSGI (gunicorn)."""
    configure_logging(debug)
    return create_app(yaml_config_path=app_config_path, debug=debug)


def _imap_process(app: Flask) -> int:
    """Run the IMAP job once. Returns the exit code."""
    with app.app_context():
        if not app.config["IMAP_HOST"]:
            logging.error("IMAP_HOST is not set in the configuration, nothing to do")
            return 1
        try:
            summary = imapjob.process(app.config)
        except caldavio.CalDAVError:
            logging.exception("Nextcloud is not available, stopped")
            return 1
        logging.info(
            "Replies: %d applied, %d could not be applied, %d other emails ignored",
            summary.applied,
            summary.rejected,
            summary.ignored,
        )
    return 0


def main() -> None:
    """Run the app, or one of its one-off commands."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    parser.add_argument(
        "-c",
        "--app-config",
        type=str,
        help="Path to YAML configuration file",
        default=default_config_path(),
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    parser.add_argument(
        "--debug", action="store_true", help="Run in debug mode (may leak sensitive information)"
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    serve = commands.add_parser("serve", help="Run the development server (the default)")
    serve.add_argument("-H", "--host", type=str, help="Host of Flask app", default="127.0.0.1")
    serve.add_argument("-p", "--port", type=int, help="Port of Flask app", default=DEFAULT_PORT)
    db_cmd = commands.add_parser(
        "db", help="Database commands. Run `db upgrade` before first start"
    )
    db_cmd.add_argument("action", choices=["check", "upgrade", "downgrade"])
    db_migrate = commands.add_parser("db-migrate", help="Create a DB migration")
    db_migrate.add_argument("message", type=str, help="Message of the migration")
    commands.add_parser(
        "imap-process",
        help="Apply invitation replies from the IMAP mailbox to the events (run from cron)",
    )
    args = parser.parse_args()

    app = create_app_wrapper(app_config_path=args.app_config, debug=args.debug)

    if args.command in ("db", "db-migrate"):
        with app.app_context():
            if args.command == "db-migrate":
                migrate(message=args.message)
            elif args.action == "check":
                check()
            elif args.action == "upgrade":
                upgrade()
            elif args.action == "downgrade":
                downgrade()
        return

    if args.command == "imap-process":
        sys.exit(_imap_process(app))

    with app.app_context():
        if not inspect(db.engine).has_table(models.AuditEntry.__tablename__):
            logging.critical("The database is not initialized. Run with `db upgrade` first.")
            return

    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", DEFAULT_PORT)
    app.run(host=host, port=port, debug=args.debug)


if __name__ == "__main__":
    main()
