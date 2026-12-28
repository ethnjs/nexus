"""How much email a tournament can send. Only verified tournaments can send any, up to their limit
every 24 hours, counted from their rows in the email outbox. Account email isn't a tournament's,
but counts toward the SES account's own quota."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, func
from sqlalchemy.orm import InstrumentedAttribute, Query, Session

from app.models.models import OutboxEmail, Tournament, utcnow

DEFAULT_DAILY_EMAIL_LIMIT = 500
# The SES account's own daily quota, which every tournament shares.
MAX_DAILY_EMAIL_LIMIT = 50_000
WINDOW = timedelta(hours=24)

UNVERIFIED = (
    "Only verified tournaments can send email. Request verification in the tournament's settings."
)


def daily_email_limit(tournament: Tournament) -> int:
    if tournament.daily_email_limit is not None:
        return tournament.daily_email_limit
    return DEFAULT_DAILY_EMAIL_LIMIT


@dataclass(frozen=True)
class EmailQuota:
    limit: int
    used: int

    @property
    def left(self) -> int:
        # An admin can lower the limit below what was already sent.
        return max(0, self.limit - self.used)

    def shortfall(self, needed: int) -> str | None:
        """Why `needed` more emails can't be sent, or None when they can."""
        if needed <= self.left:
            return None
        return (
            f"This would send {needed:,} {'email' if needed == 1 else 'emails'}, but the "
            f"tournament has {self.left:,} left of its {self.limit:,} every 24 hours."
        )


def _counted(db: Session, tournament_ids: Sequence[int]) -> Query[OutboxEmail]:
    # A skipped email never reached SES, and one that isn't unsolicited is NEXUS's own, about the
    # tournament.
    return db.query(OutboxEmail).filter(
        OutboxEmail.tournament_id.in_(tournament_ids),
        OutboxEmail.unsolicited,
        OutboxEmail.status != "skipped",
        OutboxEmail.created_at > utcnow() - WINDOW,
    )


def emails_used(db: Session, tournament_ids: Sequence[int]) -> dict[int, int]:
    """How many of each tournament's emails count now. One with none is left out."""
    rows = (
        _counted(db, tournament_ids)
        .with_entities(OutboxEmail.tournament_id, func.count())
        .group_by(OutboxEmail.tournament_id)
    )
    return {id_: count for id_, count in rows if id_ is not None}


def email_quota(db: Session, tournament: Tournament) -> EmailQuota:
    return EmailQuota(daily_email_limit(tournament), _counted(db, [tournament.id]).count())


def lock_email_settings(db: Session, tournament: Tournament) -> None:
    """Locks the tournament until the commit, and rereads whether it's verified and its limit."""
    # key_share lets other requests keep adding rows that reference the tournament.
    db.refresh(
        tournament, ["is_verified", "daily_email_limit"], with_for_update={"key_share": True}
    )


def lock_email_quota(db: Session, tournament: Tournament) -> EmailQuota:
    """The quota for a request about to queue email, refusing an unverified tournament. Locks the
    tournament until the commit, so two requests can't both take the last of it: call it before
    changing any membership, so requests take their locks in one order."""
    lock_email_settings(db, tournament)
    if not tournament.is_verified:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=UNVERIFIED)
    return email_quota(db, tournament)


def require_quota(db: Session, quota: EmailQuota, queued: int) -> None:
    """Undoes the request and refuses it when the `queued` emails are over `quota`, as it was
    before they were queued."""
    shortfall = quota.shortfall(queued)
    if shortfall is not None:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=shortfall)


def _next_freed(
    counted: Query[OutboxEmail],
    counted_from: InstrumentedAttribute[datetime] | ColumnElement[datetime],
) -> tuple[datetime, int] | None:
    oldest = counted.with_entities(func.min(counted_from)).scalar()
    if oldest is None:
        return None
    last, count = (
        counted.filter(counted_from <= oldest + timedelta(minutes=1))
        .with_entities(func.max(counted_from), func.count())
        .one()
    )
    return last + WINDOW, count


def next_freed(db: Session, tournament_id: int) -> tuple[datetime, int] | None:
    """When the oldest counted emails stop counting, and how many do. Emails queued within a
    minute of each other, as one request's are, count as freed together."""
    return _next_freed(_counted(db, [tournament_id]), OutboxEmail.created_at)


def account_usage(db: Session) -> tuple[int, tuple[datetime, int] | None]:
    """How much of the SES account's quota is taken, and what `next_freed` says of it. SES counts
    an email from when it's sent, not queued, and one still waiting is about to count."""
    now = utcnow()
    sent_at = func.coalesce(OutboxEmail.finished_at, now)
    counted = db.query(OutboxEmail).filter(
        OutboxEmail.status.in_(("queued", "sent")), sent_at > now - WINDOW
    )
    return counted.count(), _next_freed(counted, sent_at)
