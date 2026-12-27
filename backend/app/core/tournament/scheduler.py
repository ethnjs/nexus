"""
Hourly auto-archive job — tournaments whose last day is over in their own
timezone are archived automatically, same as POST /archive/ but attributed to
the owner and flagged as automatic in extra_data. Skips tournaments already
archived and ones with an archive_override_at set (a human already unarchived
a past-due tournament — see Tournament.archive_override_at for the rationale).
"""

from __future__ import annotations

from datetime import UTC, datetime

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.email_codes import purge_expired
from app.core.email_outbox import purge_finished
from app.core.tournament.archive import archive_tournament
from app.models.models import Tournament, TournamentTrack


def archive_ended_tournaments(db: Session) -> int:
    """Archive every non-archived, non-overridden tournament whose last day is
    over in its own timezone. Commits. Returns the number archived."""
    # last_day in SQL, compared to UTC's date: no zone's date is more than a day
    # ahead of UTC's, so this keeps every tournament that has ended; has_ended decides.
    ended = (
        db.query(TournamentTrack.tournament_id)
        .filter(
            TournamentTrack.is_primary.is_(True),
            TournamentTrack.is_archived.is_(False),
            TournamentTrack.end_date.isnot(None),
        )
        .group_by(TournamentTrack.tournament_id)
        .having(func.max(TournamentTrack.end_date) <= datetime.now(UTC).date())
        .subquery()
    )

    candidates = (
        db.query(Tournament)
        .filter(
            Tournament.id.in_(db.query(ended.c.tournament_id)),
            Tournament.is_archived.is_(False),
            Tournament.archive_override_at.is_(None),
        )
        .all()
    )
    tournaments = [t for t in candidates if t.has_ended]

    for tournament in tournaments:
        archive_tournament(db, tournament, tournament.owner_id, extra_data={"auto_archived": True})

    db.commit()
    return len(tournaments)


def start_scheduler() -> BackgroundScheduler:
    """Starts the scheduled jobs. Only the leader process runs this (core/discord/leader.py)."""
    from app.db.session import SessionLocal

    def run_archive_job() -> None:
        with SessionLocal() as db:
            archive_ended_tournaments(db)

    def run_purge_job() -> None:
        with SessionLocal() as db:
            purge_finished(db)
            purge_expired(db)

    scheduler = BackgroundScheduler()
    scheduler.add_job(run_archive_job, "cron", minute=5, id="archive_ended_tournaments")
    scheduler.add_job(run_purge_job, "cron", minute=35, id="purge_email")
    scheduler.start()
    return scheduler
