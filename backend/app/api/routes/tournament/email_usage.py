from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.tournament import get_tournament
from app.core.tournament.email_quota import email_quota, next_freed
from app.core.tournament.permissions import (
    MANAGE_INVITES,
    MANAGE_MEMBERS,
    MANAGE_TOURNAMENT,
    require_any_permission,
)
from app.db.session import get_db
from app.models.models import User
from app.schemas.tournament.email_usage import EmailUsageRead

router = APIRouter(prefix="/tournaments/{tournament_id}/email-usage", tags=["tournaments"])


@router.get("/", response_model=EmailUsageRead)
def get_email_usage(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(MANAGE_TOURNAMENT, MANAGE_INVITES, MANAGE_MEMBERS)
    ),
) -> EmailUsageRead:
    """How many emails the tournament has sent in the last 24 hours, out of how many it can."""
    tournament = get_tournament(tournament_id, db)
    quota = email_quota(db, tournament)
    freed = next_freed(db, tournament_id)
    return EmailUsageRead(
        is_verified=tournament.is_verified,
        limit=quota.limit,
        used=quota.used,
        left=quota.left if tournament.is_verified else 0,
        next_freed_at=freed[0] if freed else None,
        next_freed_count=freed[1] if freed else 0,
    )
