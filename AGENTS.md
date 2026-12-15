<!--
  SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
  SPDX-License-Identifier: CC-BY-4.0
-->

# calendarorga — Agent Instructions

Web interface to manage shared Nextcloud calendars as a team. Users log in through Authentik, and the app edits the calendars over CalDAV as the owning Nextcloud user, so that it is always the organizer. See [README.md](README.md).

- **Stack:** Python 3.11–3.15, Flask, SQLAlchemy (SQLite, audit log only), Authlib (OIDC), caldav, icalendar, recurring-ical-events
- **Package manager:** uv — always use `uv run` / `uv sync`; never `pip` directly
- **Entry points** (do not rename): `calendarorga-cli` (dev server, `db`, `db-migrate`, `imap-process`), `calendarorga` (gunicorn/WSGI)

## Quick Commands

```sh
uv sync                                               # install / sync deps
mise run test-all                                     # all checks at once (ruff, ty, reuse, pytest)
mise run fix-all                                      # auto-fix lint/format issues
uv run calendarorga-cli -c config.yaml db upgrade     # create or migrate the database
uv run calendarorga-cli -c config.yaml --debug        # dev server (copy config.example.yaml to config.yaml first)
uv run calendarorga-cli -c config.yaml imap-process   # apply invitation replies from the mailbox once
```

## Architecture

| Layer                               | Key file(s)                                      |
| ----------------------------------- | ------------------------------------------------ |
| App factory & CLI                   | `calendarorga/app.py`                            |
| WSGI / gunicorn                     | `calendarorga/wsgi.py`, `gunicorn.conf.py`       |
| Config loading & schema             | `calendarorga/config.py`, `config_schema.json`   |
| Login (Authentik OIDC), session     | `calendarorga/auth.py`                           |
| Who may use which calendar          | `calendarorga/permissions.py`                    |
| Events as iCalendar (pure functions)| `calendarorga/events.py`                         |
| CalDAV access (the only network code for Nextcloud) | `calendarorga/caldavio.py`       |
| iTIP replies (pure functions)       | `calendarorga/itip.py`                           |
| Mailbox job                         | `calendarorga/imapjob.py`                        |
| Invitations by SMTP (optional)      | `calendarorga/notify.py`                         |
| Pages, form                         | `calendarorga/views.py`, `forms.py`, `templates/`|
| Audit log model                     | `calendarorga/models.py`                         |
| Tests (in-memory CalDAV and IMAP)   | `tests/`                                         |

Flow of a change: `views` checks the login and `permissions.require_calendar()` → `caldavio.get()` reads the resource (one VCALENDAR: master VEVENT plus override VEVENTs) → `events.*` changes the `icalendar.Calendar` in place → `Resource.save()` writes it with `If-Match` → `models.record()` writes the audit entry. Nextcloud sends the emails to attendees by itself when it sees the organizer's write, unless `SMTP_HOST` is set: then `views._notify()` → `notify.notify()` sends them after the audit entry, and `caldavio` sends `X-NC-Scheduling: false` so that Nextcloud stays quiet.

Identification of an occurrence: `events.rid_key()` (the `RECURRENCE-ID` as UTC text, e.g. `20261215T090000Z`) is used in URLs (`?rid=`), forms and the audit log. A single (non-recurring) event has no rid.

## Conventions

- **Docstrings:** Required on all functions/classes in `calendarorga/` — **Google style**, enforced by ruff. Tests are exempt.
- **Type annotations:** Required; checked by `ty`. Scope: `calendarorga/` (migrations excluded). The icalendar library is loosely typed: use the helpers `events.dt_of()`, `events.duration_of()` instead of `.dt` on properties.
- **Line length:** 100 characters.
- **REUSE:** Every new file needs an SPDX header (or a `REUSE.toml` annotation). Run `uv run reuse lint` to verify.
- **Permissions:** Every access check goes through `permissions.py`. A new route that touches a calendar calls `require_calendar()` first. The split into view/manage groups or an admin group is meant to be added there.
- **Config:** A new setting needs an entry in `config_schema.json`, a default in `config.py`, a documented example in `config.example.yaml`, and a mention in the README if users must know about it.
- **DB migrations:** Any schema change requires a new Alembic migration (`uv run calendarorga-cli -c config.yaml db-migrate "message"`). Migrations must not import application code.
- **Commits:** Conventional commits (`feat:`, `fix:`, `docs:` …); release-please builds the changelog from them.
- **Conservative changes:** Prefer minimal, well-tested edits. Mark deliberate shortcuts with a `ponytail:` comment that names the ceiling and the upgrade path.

## Pitfalls

- **Save the whole resource:** `Resource.save()` writes the full VCALENDAR with `increase_seqno=False` and `only_this_recurrence=False`. `SEQUENCE` is managed in `events._touch()` (+1 per save, per touched component), not by the caldav library. Never let both bump it.
- **Overrides need their own times:** a new override is a copy of the master, so `events.ensure_override()` moves its `DTSTART`/`DTEND` to the occurrence. Anything creating overrides must go through it.
- **Answers do not bump SEQUENCE:** `itip.apply_reply()` only sets `PARTSTAT`. Bumping would make Nextcloud treat it as a significant change and mail the attendees.
- **Cancel = override, not EXDATE:** cancelling one date writes an override with `STATUS:CANCELLED`, so that attendees receive a cancellation.
- **Description is written in three places:** `DESCRIPTION` (plain), its `ALTREP` data URL and `X-ALT-DESC`, only through `events._set_description()` (called by `_fill`). The HTML comes from the Trix editor and passes `markup.sanitize()` in `forms.to_data`. Anything read from a foreign event goes through `events.description_html()`, which sanitizes again, before it is shown or put in the form. Only then may the `html` template filter mark it safe.
- **Own mail and Nextcloud's scheduling go together:** `SMTP_HOST` set means the app sends every invitation (`notify.py`) and `caldavio._client` adds `X-NC-Scheduling: false`; empty means Nextcloud sends and the app sends nothing. Never one without the other, or attendees get double mails or none. Mail goes out only through `notify`, after the save succeeded; a failure is shown to the user, never raised. `build()` needs `recipients()` from before the change, to find attendees who were removed. The REQUEST for one date contains only its override; a removed attendee's CANCEL has just that attendee (`events.new_attendee`), because they are no longer in the resource.
- **CSP and Trix:** Trix injects `<style>` elements (allowed by a per-request nonce, `<meta name="csp-nonce">` in `event_form.html`) and its toolbar icons are `data:` images (`img-src 'self' data:`). Do not add inline scripts; the editor setup lives in `static/description-editor.js`.
- **Optimistic concurrency:** forms carry the ETag they were filled from (`etag` field); views compare it with the current one (`_check_version`), and the save itself sends `If-Match`. Both are needed.
- **Referrer policy:** it is `same-origin` on purpose. Flask-WTF checks the `Referer` of form posts over HTTPS, `no-referrer` would break every form in production.
- **Tests fake the network at small seams:** `caldavio._open` (CalDAV server, see `FakeServer` in `tests/conftest.py`), `imapjob._connect` (`FakeIMAP`), `notify._connect` (`FakeSMTP`, fixture `mail`, which also sets `SMTP_HOST`), `auth._client` (Authentik), `events.utcnow` / `models.utcnow` (clock, fixed to 2026-12-09 12:00 UTC by an autouse fixture). Do not patch deeper.
- **Radicale for CalDAV smoke tests:** the fake server cannot tell whether the caldav library's calls are right. For changes in `caldavio.py`, run a real CalDAV server locally (`uvx radicale --storage-filesystem-folder /tmp/radicale --auth-type none`) and try create, search, get, save and a stale save against it. It does not do scheduling (emails).
- **Test database:** the in-memory SQLite uses one shared connection. Call `db.session.remove()` after querying in a test and before issuing requests (the `entries()` helper does this).
- **mise:** In a fresh clone `mise` asks to trust `mise.toml` (`mise trust`) before `uv` shims work.

## Validation Checklist Before PR

```sh
uv sync
mise run test-all
```

All steps must pass. Fix failures; do not disable tests.
