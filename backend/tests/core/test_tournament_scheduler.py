"""Tests for app/core/tournament/scheduler.py — the hourly auto-archive job."""

from datetime import UTC, datetime

import pytest

from app.core.tournament.scheduler import archive_ended_tournaments
from tests.conftest import end_on_local_day, pin_utc_hour


@pytest.mark.parametrize(
    ("utc_hour", "timezone", "days_ago", "archived"),
    [
        # Kiritimati (UTC+14) is a day ahead at 15:00 UTC, so its yesterday is UTC's today.
        (15, "Pacific/Kiritimati", 1, True),
        # Honolulu's today is UTC's yesterday at 05:00 UTC; it hasn't ended there yet.
        (5, "Pacific/Honolulu", 0, False),
    ],
)
def test_auto_archive_once_last_day_is_over_locally(
    db, td_tournament, monkeypatch, utc_hour, timezone, days_ago, archived
):
    now = pin_utc_hour(monkeypatch, utc_hour)
    end_on_local_day(db, td_tournament, timezone, days_ago, now)

    assert archive_ended_tournaments(db) == int(archived)
    db.refresh(td_tournament)
    assert td_tournament.is_archived is archived


def test_auto_archive_skips_overridden(db, td_tournament):
    end_on_local_day(db, td_tournament, "America/Los_Angeles", 3)
    td_tournament.archive_override_at = datetime.now(UTC)
    db.commit()

    assert archive_ended_tournaments(db) == 0
