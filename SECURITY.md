<!--
SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
SPDX-License-Identifier: CC-BY-4.0
-->

# Security Policy

## Supported versions

Only the latest release of Calendar Orga receives security fixes.

## Reporting a vulnerability

Please do not report security vulnerabilities in public issues or pull requests.

Use GitHub's [private vulnerability reporting](https://github.com/OpenRailAssociation/calendar-orga/security/advisories/new) instead: open the "Security" tab of the repository and choose "Report a vulnerability". The maintainers will be notified, will get back to you, and will work with you on a fix and a coordinated disclosure.

Please include what you found, how to reproduce it, and which version is affected. Never include real credentials or personal data in a report.

## Scope

Calendar Orga edits calendars on behalf of a shared user and holds that user's credentials. Reports about the following are especially welcome: bypassing the login or the per-calendar group checks, acting on calendars without being allowed to, leaking secrets from the configuration or logs, and applying invitation replies from someone who is not the attendee.
