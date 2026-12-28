from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.email_outbox import queue_email
from app.core.security_log import full_name
from app.core.tournament import get_tournament, require_not_archived, tournament_display_name
from app.core.tournament.audit import TOURNAMENT_REQUEST_CREATED, log_action
from app.core.tournament.email_quota import daily_email_limit
from app.core.tournament.permissions import MANAGE_TOURNAMENT, require_permission
from app.db.session import get_db
from app.models.models import TournamentRequest, User
from app.schemas.tournament.request import (
    SentTournamentRequestRead,
    TournamentRequestCreate,
    TournamentRequestRead,
)
from app.services.email_service import tournament_request_notice

router = APIRouter(prefix="/tournaments/{tournament_id}/requests", tags=["tournaments"])


def _serialize(request: TournamentRequest) -> SentTournamentRequestRead:
    sender = request.requested_by
    return SentTournamentRequestRead(
        **TournamentRequestRead.model_validate(request).model_dump(),
        requested_by_name=(full_name(sender) or sender.email) if sender else None,
    )


@router.get("/", response_model=list[SentTournamentRequestRead])
def list_requests(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
) -> list[SentTournamentRequestRead]:
    """The tournament's requests to be verified or to send more email, newest first."""
    requests = (
        db.query(TournamentRequest)
        .options(joinedload(TournamentRequest.requested_by))
        .filter(TournamentRequest.tournament_id == tournament_id)
        .order_by(TournamentRequest.id.desc())
    )
    return [_serialize(request) for request in requests]


@router.post("/", response_model=SentTournamentRequestRead, status_code=status.HTTP_201_CREATED)
def create_request(
    tournament_id: int,
    payload: TournamentRequestCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
) -> SentTournamentRequestRead:
    """Ask NEXUS to verify the tournament, or once it's verified, to raise how many emails it can
    send every 24 hours. Emails every site admin. Only one of each kind can be pending."""
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    if payload.kind == "verification":
        if tournament.is_verified:
            raise HTTPException(status_code=400, detail="This tournament is already verified")
    else:
        if not tournament.is_verified:
            raise HTTPException(
                status_code=400, detail="Get the tournament verified before asking for more email"
            )
        current = daily_email_limit(tournament)
        if payload.requested_limit is not None and payload.requested_limit <= current:
            raise HTTPException(
                status_code=400,
                detail=f"This tournament can already send {current:,} emails every 24 hours",
            )

    request = TournamentRequest(
        tournament_id=tournament_id,
        kind=payload.kind,
        note=payload.note,
        requested_limit=payload.requested_limit,
        requested_by_id=current_user.id,
    )
    db.add(request)
    try:
        db.flush()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A request is already waiting to be reviewed",
        ) from error

    log_action(
        db,
        tournament_id,
        current_user.id,
        TOURNAMENT_REQUEST_CREATED,
        target_type="tournament_request",
        target_id=request.id,
        extra_data={
            "kind": request.kind,
            "note": request.note,
            "requested_limit": request.requested_limit,
        },
    )
    email = tournament_request_notice(
        tournament_display_name(tournament),
        full_name(current_user) or current_user.email,
        request.kind,
        request.note,
        request.requested_limit,
    )
    for admin in db.query(User).filter(User.role == "admin", User.status == "active"):
        queue_email(db, admin.email, email, tournament_id=tournament_id)
    db.commit()
    return _serialize(request)
