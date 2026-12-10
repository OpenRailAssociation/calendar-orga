# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Gunicorn configuration file."""

# Server socket. Localhost only: the app is meant to sit behind a reverse proxy that terminates
# TLS (Uberspace's web server). Login is handled by the app itself (Authentik), but the proxy must
# still be the only way in, as the app trusts its X-Forwarded-* headers (TRUSTED_PROXIES).
# Override with `--bind HOST:PORT`.
bind = "127.0.0.1:5263"

# Worker processes. All state is in the signed session cookie and in the database, so several
# workers are fine; two keep the app responsive while one waits for Nextcloud.
workers = 2
worker_class = "sync"
timeout = 60  # slow CalDAV requests must not kill the worker
# Restart workers after handling this many requests to prevent memory leaks
max_requests = 500
max_requests_jitter = 50

# Logging
accesslog = "-"  # Log to stdout
errorlog = "-"  # Log to stderr
loglevel = "info"

# Process naming
proc_name = "calendarorga"
