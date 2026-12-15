# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

from typing import ClassVar

import pytest

from calendarorga import caldavio

from .conftest import CALENDARS, TEST_CONFIG


class RecordingClient:
    """Stands in for DAVClient: remembers how it was made."""

    made: ClassVar[list[dict]] = []

    def __init__(self, **kwargs) -> None:
        self.made.append(kwargs)

    def calendar(self, url: str) -> str:
        return url


@pytest.fixture(autouse=True)
def recording_client(monkeypatch):
    RecordingClient.made = []
    caldavio._client.cache_clear()
    monkeypatch.setattr(caldavio, "DAVClient", RecordingClient)
    yield RecordingClient
    caldavio._client.cache_clear()


def test_nextcloud_is_told_not_to_schedule_when_the_app_sends_the_mails(recording_client):
    cfg = TEST_CONFIG | {"SMTP_HOST": "smtp.example.org"}
    caldavio._open(cfg, CALENDARS[0])
    assert recording_client.made[0]["headers"] == {"X-NC-Scheduling": "false"}


def test_nextcloud_schedules_as_before_without_smtp_host(recording_client):
    caldavio._open(TEST_CONFIG | {"SMTP_HOST": ""}, CALENDARS[0])
    assert recording_client.made[0]["headers"] == {}


def test_the_client_is_reused_per_setting(recording_client):
    cfg = TEST_CONFIG | {"SMTP_HOST": "smtp.example.org"}
    caldavio._open(cfg, CALENDARS[0])
    caldavio._open(cfg, CALENDARS[1])
    assert len(recording_client.made) == 1
