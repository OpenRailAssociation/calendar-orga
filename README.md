<!--
SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
SPDX-License-Identifier: CC-BY-4.0
-->

# Calendar Orga

[![OpenRail Administrative Project](https://openrailassociation.org/badges/openrail-project-admin.svg)](https://link.openrailassociation.org/admin-projects)
[![Test suites](https://github.com/OpenRailAssociation/calendar-orga/actions/workflows/test.yaml/badge.svg)](https://github.com/OpenRailAssociation/calendar-orga/actions/workflows/test.yaml)
[![REUSE status](https://api.reuse.software/badge/github.com/OpenRailAssociation/calendar-orga)](https://api.reuse.software/info/github.com/OpenRailAssociation/calendar-orga)
[![The latest version can be found on PyPI.](https://img.shields.io/pypi/v/calendar-orga.svg)](https://pypi.org/project/calendar-orga/)

A small web interface for managing shared Nextcloud calendars as a team, without sharing the credentials of the Nextcloud user that owns them.

Organisations often keep their events in calendars of a shared Nextcloud user, shared with a group. That breaks down as soon as an event has attendees: CalDAV gives the full control of such an event to its organizer only, so whoever created it can edit and cancel it, and nobody else. Replies from invited people also go to a mailbox not everybody can read.

Calendar Orga solves both: team members log in with the organisation's identity provider (Authentik), and the app edits the calendars **as the calendar user**. The address of that user is always the organizer, so everybody who may manage a calendar can change or cancel every event in it. The answers of the attendees are shown in the app, also those that were only sent by email.

## What it does

- Login only through Authentik (OIDC). Access is per calendar: members of the Authentik groups configured for a calendar can see and manage it, others do not see it.
- List, create, edit and cancel events, with attendees. The invitations, updates and cancellations are sent by Nextcloud, or by the app itself if you set `SMTP_*` (see [Invitations by email](#invitations-by-email)).
- Recurring events: choose a preset when creating (daily, weekly, every 2 weeks, monthly by date or by weekday, with an end date or a number of occurrences). Edit or cancel the whole series, or a single date.
- Answers of the attendees, per attendee and per date.
- A reminder (default 15 minutes before the start, or none) can be chosen when an event is created. Editing an event leaves its reminders alone. Nextcloud removes reminders from the invitations it sends, so attendees only get them if you set `SMTP_*` (see [Invitations by email](#invitations-by-email)), and even then their mail program may use its own default instead.
- The description has a small rich-text editor (bold, italic, links, lists). It needs JavaScript; calendar programs without HTML support show a plain-text version.
- Replies that attendees send by email from their own calendar program (Outlook, Gmail, ...) are read from the mailbox of the organizer address by a cron job and applied to the events.
- A change log (who did what) per calendar.

Not included: editing "this and following" dates, repetition rules beyond the presets (existing ones are kept as they are), a calendar grid view, separate view and manage permissions.

## How it works

```mermaid
flowchart LR
  U[Team member] -->|OIDC| A[Authentik]
  U --> F[Calendar Orga<br/>gunicorn]
  F -->|CalDAV as the calendar user| N[Nextcloud]
  F --> S[(SQLite change log)]
  C[cron: imap-process] -->|iTIP replies| M[IMAP mailbox]
  C -->|update answers| N
  C --> S
  N -->|invitations, updates, cancellations| E[Attendees]
  F -.->|"invitations by SMTP (optional)"| E
```

- Every change is a CalDAV write with `If-Match` on the ETag. The pages also carry the version they were made from, so a change is refused if somebody else changed the event meanwhile.
- The app is the organizer of everything it saves, also of events that somebody else created. The detail page warns about that case.
- Every save raises `SEQUENCE`, so that attendees' programs accept the update.
- Cancelling sets `STATUS:CANCELLED` (the event stays visible as cancelled). Cancelling one date creates an override for that date with `STATUS:CANCELLED` instead of an `EXDATE`, so attendees get a cancellation for exactly that date.
- The answer of an attendee only changes `PARTSTAT`, never `SEQUENCE`.

## Setup

### 1. Nextcloud

- The user that owns the calendars needs an email address in its profile. This is `ORGANIZER_EMAIL`. It must be an address of that user, otherwise Nextcloud does not treat the app as the organizer.
- Create an app password for it (Settings > Security > Devices & sessions) and use it as `CALDAV_APP_PASSWORD`. Remember that an app password gives access to the whole account, not only to the calendars. Keep `config.yaml` readable only for the app user.
- Nextcloud must be able to send email, as it sends the invitations. This is not needed if you set `SMTP_*`: then the app sends them and asks Nextcloud not to.
- The calendar URLs look like `https://cloud.example.org/remote.php/dav/calendars/<user>/<calendar>/` (Calendar > settings of the calendar > copy private link, without the `?export`).

### 2. Authentik

Create an OAuth2/OpenID provider and an application:

- Client type: confidential. Redirect URI (strict): `https://<your host>/auth/callback`.
- Scopes: `openid`, `email`, `profile`. The default `profile` scope mapping of Authentik contains the `groups` claim; if you changed that, add the claim to the mapping or set `OIDC_GROUPS_CLAIM`.
- Issuer mode: each provider has a different issuer. `OIDC_ISSUER` is then `https://<authentik>/application/o/<application slug>/`.
- Create the groups that may manage the calendars and name them in `CALENDARS[].groups`. Optionally bind the groups to the application, so that others cannot even log in.

Group memberships are read at login. A change in Authentik takes effect after the session ended (`SESSION_HOURS`, default 8) or after logging out and in.

### 3. Configure and run

```sh
uv sync
cp config.example.yaml config.yaml && chmod 600 config.yaml   # then edit it
uv run calendarorga-cli -c config.yaml db upgrade             # create the change log database; repeat after updates
uv run calendarorga-cli -c config.yaml --debug                # development server on http://127.0.0.1:5263
```

The development server needs the redirect URI `http://127.0.0.1:5263/auth/callback` in Authentik. For production use gunicorn: `uv run calendarorga -c config.yaml` (listens on `127.0.0.1:5263`, see `calendarorga/gunicorn.conf.py`; `-b HOST:PORT` changes it).

By default the config is looked for in the user config directory (`~/.config/calendarorga/config.yaml` on Linux) and the database is stored next to it. See `config.example.yaml` for all settings.

## Deployment

The app is published on PyPI as `calendar-orga`. Install it with [uv](https://docs.astral.sh/uv/) as a tool, which also fetches a suitable Python if the system has none:

```sh
uv tool install calendar-orga                    # puts calendarorga and calendarorga-cli into ~/.local/bin
mkdir -p ~/.config/calendarorga && chmod 700 ~/.config/calendarorga
# create ~/.config/calendarorga/config.yaml from config.example.yaml, with chmod 600
calendarorga-cli -c ~/.config/calendarorga/config.yaml db upgrade
```

Run it as a service, behind a reverse proxy that provides TLS and forwards to `127.0.0.1:5263`. The paths below are examples, adapt them to your system. With supervisord:

```ini
[program:calendarorga]
directory=/home/USER/.config/calendarorga
command=/home/USER/.local/bin/calendarorga -c /home/USER/.config/calendarorga/config.yaml
autostart=yes
autorestart=yes
```

Or as a systemd user unit (`~/.config/systemd/user/calendarorga.service`), then `systemctl --user daemon-reload && systemctl --user enable --now calendarorga`:

```ini
[Unit]
Description=Calendar Orga

[Service]
WorkingDirectory=%h/.config/calendarorga
ExecStart=%h/.local/bin/calendarorga -c %h/.config/calendarorga/config.yaml
Restart=on-failure

[Install]
WantedBy=default.target
```

Keep `TRUSTED_PROXIES: 1` (the number of proxies in front), so that the app knows it is served over HTTPS. That is needed for the login redirect and the secure session cookie. The app listens on `127.0.0.1:5263` only; `-b HOST:PORT` changes it.

To process replies sent by email, set the `IMAP_*` options and run `imap-process` regularly, for example from cron (`crontab -e`). `flock` keeps runs from overlapping:

```cron
*/5 * * * * flock -n $HOME/.config/calendarorga/imap.lock $HOME/.local/bin/calendarorga-cli -c $HOME/.config/calendarorga/config.yaml imap-process >> $HOME/calendarorga-imap.log 2>&1
```

For monitoring (Icinga, Uptime Kuma, …) `GET /status` needs no login. It checks the database and every configured calendar with one cheap CalDAV request each, and answers `200` with `OK`, or `503` with `CRITICAL: <what failed> not available` (details are in the log). For Icinga: `check_http -H calendar.example.org -S -u /status -e 200 -s OK`.

To update: `uv tool install --force calendar-orga==<version>` and `calendarorga-cli -c ~/.config/calendarorga/config.yaml db upgrade`, then restart the service.

## Invitations by email

By default Nextcloud sends the invitations when it sees the organizer's write. That has three drawbacks: the description loses its line breaks in the HTML part of Nextcloud's email (the plain text part is fine), nothing of its formatting survives, and Nextcloud silently removes the reminder (`VALARM`) from the invitations it sends, so the reminder you choose in the app only exists in the organizer's own calendar. With `SMTP_HOST` set, the app sends the emails itself and tells Nextcloud not to (it adds the header `X-NC-Scheduling: false` to its CalDAV requests). Leave `SMTP_HOST` empty to keep the behaviour of Nextcloud.

- **Who gets what:** after every save every attendee gets one email of their own: `REQUEST` for a new or changed event ("Invitation", "Updated invitation"), `CANCEL` for a cancellation. Attendees who were removed in an edit get a `CANCEL` for themselves. Changing or cancelling one date of a series sends only that date (the override).
- **Parts of the mail:** a plain text part, an HTML part (the description keeps its formatting), the invitation as `text/calendar; method=...` (for the buttons of mail clients) and the same file as attachment. The reminder travels in the file, but mail programs may ignore it and use their own default.
- **Sender:** `ORGANIZER_EMAIL` with `ORGANIZER_NAME`. The organizer of the event is that address too, so the answers come back to the mailbox that `IMAP_*` reads. Set up SPF and DKIM for the domain of that address on the SMTP server you use.
- **Failures:** the change is saved first. If a mail is refused or the server is unreachable, the page tells you which attendees did not get theirs. Saving the event again sends everybody a new update. There is no queue and no retry.
- **Nextcloud users as attendees** get the email like everybody else. Nextcloud does not put the event into their calendar, because its scheduling is switched off. Answering works as for all other attendees: from their mail program, picked up by `imap-process`.
- **What is lost compared to Nextcloud's emails:** the Accept and Decline links of Nextcloud's invitation. Answers come only as iTIP replies by email.

## Replies by email

Attendees who answer in Nextcloud, or with the links in Nextcloud's invitation, update the event directly. Attendees who answer from their own calendar program send an iTIP reply by email to the organizer address. Nextcloud does not process the mailbox of a plain user, so `calendarorga-cli imap-process` does:

- It looks at the messages of the last `IMAP_LOOKBACK_DAYS` days in `IMAP_FOLDER` and picks the ones with a calendar part with `METHOD:REPLY`. Other mail is not touched, and not marked as read.
- A reply is applied if the `From` address is the address of the attendee it speaks for, the attendee is already invited to the event, and the reply is not older than the last change of the event (`SEQUENCE`). Only the answer (`PARTSTAT`) of the attendee changes.
- Applied replies are moved to `IMAP_PROCESSED_FOLDER`, which is created if missing, and are written to the change log with the actor `imap:<sender>`. Use folder names without spaces.
- Replies that cannot be applied stay where they are and are marked as read. A warning with the reason is logged once. They are tried again at every run as long as they are in the look-back window, for example when the event is created later.

## Things to check against your Nextcloud

The app is tested with an in-memory CalDAV server. The CalDAV calls (create, search, get, save with ETag, single dates of a series) were also checked by hand against a real CalDAV server (Radicale). Radicale does not do scheduling, so the behaviour of Nextcloud's scheduling (the emails) was **not** verified. Check this once with your instance, with a test calendar and your own email address as attendee:

| Check | Expected | Status |
| --- | --- | --- |
| Create an event with an attendee in the app | Invitation email arrives, the event shows the calendar user as organizer in Nextcloud | not yet checked |
| Edit the event in the app | The attendee receives an update | not yet checked |
| Cancel a whole event (`STATUS:CANCELLED` on the event) | The attendee receives a cancellation. If Nextcloud sends none, this app has to delete the event instead of marking it cancelled | not yet checked |
| Cancel one date of a series | The attendee receives a cancellation for that date only | not yet checked |
| Answer as the attendee by email (and let `imap-process` run) | The answer shows in the app, and Nextcloud sends **no** email to the other attendees about it | not yet checked |
| Answer through the link in the invitation email | The answer shows in the app | not yet checked |
| With `SMTP_HOST` set: create, edit and cancel an event with an attendee | The attendee gets the invitation, the update and the cancellation from the app, Nextcloud sends nothing, and the answers still arrive through `imap-process` | not yet checked (the `X-NC-Scheduling` header and the mails were checked against Radicale and a local SMTP server only) |
| Open the edit page, change the event in Nextcloud Calendar, then save in the app | The app refuses with "Somebody else changed this event" | verified against Radicale only |
| Edit an event that another Nextcloud user created in the shared calendar | Saving works, the organizer changes to the calendar user | not yet checked |

## Security notes

- The Nextcloud app password and the OIDC client secret are in `config.yaml`. Anyone who can read it can act as the calendar user. Use `chmod 600`.
- Anybody who may manage a calendar can change or cancel every event in it, and invite arbitrary email addresses from the organisation's address. The change log shows who did it. It only records changes made through this app.
- The sender check for replies by email relies on the `From` address and does not verify DKIM or DMARC. Somebody who can forge the sender of an attendee could set that attendee's answer.
- The session lives in a signed cookie (`HttpOnly`, `Secure`, `SameSite=Lax`). Logging out ends the session of this app and then sends you to Authentik's end-session page, where you can also log out of Authentik, as after logging out of Nextcloud. If the provider has no end-session endpoint or cannot be reached, a local "logged out" page is shown instead.

## Development

```sh
uv sync
mise run test-all     # ruff (lint, format), ty, reuse and pytest
mise run fix-all      # fix lint and format issues
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to contribute and [AGENTS.md](AGENTS.md) for the layout of the code and conventions. Please report security issues as described in [SECURITY.md](SECURITY.md). The project is governed as described in [GOVERNANCE.md](GOVERNANCE.md), its maintainers are listed in [MAINTAINERS.md](MAINTAINERS.md).

Licensed under Apache-2.0, documentation under CC-BY-4.0, following the [REUSE](https://reuse.software) specification. Calendar Orga is an [OpenRail Administrative Project](https://link.openrailassociation.org/admin-projects).
