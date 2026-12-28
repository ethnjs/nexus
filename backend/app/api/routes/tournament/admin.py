from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session, contains_eager, joinedload, selectinload

from app.api.routes.tournament import _serialize
from app.core.auth import require_admin
from app.core.tournament import get_tournament, require_not_archived, tournament_counts
from app.core.tournament.email_quota import (
    daily_email_limit,
    emails_used,
    lock_email_settings,
)
from app.core.tournament.requests import (
    decline_request,
    get_pending_request_or_404,
    require_verified,
    set_email_limit,
    set_verified,
)
from app.db.session import get_db
from app.models.models import Tournament, TournamentRequest, User
from app.schemas.tournament import AdminTournamentRead
from app.schemas.tournament.request import (
    AdminTournamentRequestRead,
    EmailLimitRead,
    EmailLimitUpdate,
    RequestApprove,
    RequestDecline,
    RequestStatus,
    TournamentRequestRead,
)

router = APIRouter(prefix="/admin/tournaments", tags=["tournaments"])


class VerifyRequest(BaseModel):
    is_verified: bool


def _serialize_for_admin(
    db: Session, tournaments: list[Tournament]
) -> dict[int, AdminTournamentRead]:
    ids = [t.id for t in tournaments]
    counts = tournament_counts(db, ids)
    used = emails_used(db, ids)
    return {
        t.id: AdminTournamentRead(
            **counts[t.id],
            **_serialize(t),
            owner=t.owner,
            daily_email_limit=daily_email_limit(t),
            emails_used=used.get(t.id, 0),
        )
        for t in tournaments
    }


# ---------------------------------------------------------------------------
# GET /admin/tournaments/ — platform admin only (global list)
# ---------------------------------------------------------------------------
@router.get("/", response_model=list[AdminTournamentRead])
def list_all_tournaments(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """List every tournament, regardless of membership. Admin only.

    Carries the owner and the event, volunteer, and email counts so the admin table can
    judge a tournament without opening it. Owner and tracks are eager-loaded
    and the counts come from three grouped queries, so the response costs a
    fixed number of queries no matter how many tournaments exist.
    """
    tournaments = (
        db.query(Tournament)
        .options(joinedload(Tournament.owner), selectinload(Tournament.tracks))
        .order_by(Tournament.created_at.desc())
        .all()
    )
    return list(_serialize_for_admin(db, tournaments).values())


@router.patch("/{tournament_id}/verify/")
def set_tournament_verified(
    tournament_id: int,
    payload: VerifyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Verify a tournament, or undo that. Verifying approves its pending verification request and
    emails everyone who can manage the tournament. Undoing it returns the email limit to the
    default. Admin only."""
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    lock_email_settings(db, tournament)
    set_verified(db, tournament, payload.is_verified, current_user)
    db.commit()
    return {"id": tournament.id, "is_verified": tournament.is_verified}


@router.patch("/{tournament_id}/email-limit/", response_model=EmailLimitRead)
def update_email_limit(
    tournament_id: int,
    payload: EmailLimitUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> EmailLimitRead:
    """Set how many emails a verified tournament can send every 24 hours, or null for the default.
    Approves a pending request that asked for no more than that. Admin only."""
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    lock_email_settings(db, tournament)
    require_verified(tournament)
    set_email_limit(db, tournament, payload.daily_email_limit, current_user)
    db.commit()
    return EmailLimitRead(id=tournament.id, daily_email_limit=daily_email_limit(tournament))


def _serialize_requests(
    db: Session, requests: list[TournamentRequest]
) -> list[AdminTournamentRequestRead]:
    tournaments = _serialize_for_admin(db, [r.tournament for r in requests])
    return [
        AdminTournamentRequestRead(
            **TournamentRequestRead.model_validate(r).model_dump(),
            tournament=tournaments[r.tournament_id],
            requested_by=r.requested_by,
            reviewed_by=r.reviewed_by,
        )
        for r in requests
    ]


@router.get("/requests/", response_model=list[AdminTournamentRequestRead])
def list_tournament_requests(
    status: RequestStatus | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> list[AdminTournamentRequestRead]:
    """Every request to be verified or to send more email, newest first. An archived tournament's
    pending ones are left out, since they can't be reviewed until it's unarchived. Admin only."""
    query = (
        db.query(TournamentRequest)
        .join(TournamentRequest.tournament)
        .options(
            contains_eager(TournamentRequest.tournament).options(
                joinedload(Tournament.owner), selectinload(Tournament.tracks)
            ),
            joinedload(TournamentRequest.requested_by),
            joinedload(TournamentRequest.reviewed_by),
        )
        .filter(or_(TournamentRequest.status != "pending", Tournament.is_archived.is_(False)))
    )
    if status is not None:
        query = query.filter(TournamentRequest.status == status)
    return _serialize_requests(db, query.order_by(TournamentRequest.id.desc()).all())


@router.post("/requests/{request_id}/approve/", response_model=AdminTournamentRequestRead)
def approve_tournament_request(
    request_id: int,
    payload: RequestApprove,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> AdminTournamentRequestRead:
    """Approve a request. Emails whoever asked for a higher limit, or for verification, everyone
    who can manage the tournament. Admin only."""
    request = get_pending_request_or_404(db, request_id)
    tournament = request.tournament
    require_not_archived(tournament)
    if request.kind == "verification":
        set_verified(db, tournament, True, current_user)
    else:
        require_verified(tournament)
        limit = payload.daily_email_limit or request.requested_limit
        assert limit is not None
        if limit <= daily_email_limit(tournament):
            raise HTTPException(
                status_code=400,
                detail=f"The tournament can already send {daily_email_limit(tournament):,} emails "
                "every 24 hours. Enter more than that, or decline the request.",
            )
        set_email_limit(db, tournament, limit, current_user, approving=request)
    db.commit()
    return _serialize_requests(db, [request])[0]


@router.post("/requests/{request_id}/decline/", response_model=AdminTournamentRequestRead)
def decline_tournament_request(
    request_id: int,
    payload: RequestDecline,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
) -> AdminTournamentRequestRead:
    """Decline a request, and email the reason to whoever made it. Admin only."""
    request = get_pending_request_or_404(db, request_id)
    require_not_archived(request.tournament)
    decline_request(db, request, payload.reason, current_user)
    db.commit()
    return _serialize_requests(db, [request])[0]
