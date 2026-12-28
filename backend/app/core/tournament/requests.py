"""Requests a tournament makes to site admins: to be verified, or to send more email a day."""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.email_outbox import queue_email
from app.core.tournament import tournament_display_name
from app.core.tournament.audit import (
    EMAIL_LIMIT_UPDATED,
    TOURNAMENT_REQUEST_DECLINED,
    TOURNAMENT_VERIFIED,
    log_action,
)
from app.core.tournament.email_quota import daily_email_limit, lock_email_settings
from app.core.tournament.permissions import MANAGE_TOURNAMENT, users_with_permission
from app.models.models import Tournament, TournamentRequest, User, utcnow
from app.services.email_service import tournament_request_decision, tournament_verified


def get_pending_request_or_404(db: Session, request_id: int) -> TournamentRequest:
    """The request, locked along with its tournament so two admins can't both decide it."""
    tournament = (
        db.query(Tournament)
        .join(TournamentRequest, TournamentRequest.tournament_id == Tournament.id)
        .filter(TournamentRequest.id == request_id)
        .first()
    )
    if tournament is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    # Before the request, the order an admin setting either one directly takes them in.
    lock_email_settings(db, tournament)
    request = (
        db.query(TournamentRequest)
        .filter(TournamentRequest.id == request_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if request is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    if request.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This request was already reviewed"
        )
    return request


def require_verified(tournament: Tournament) -> None:
    if not tournament.is_verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verify the tournament before changing its email limit",
        )


def _pending_request(db: Session, tournament_id: int, kind: str) -> TournamentRequest | None:
    return (
        db.query(TournamentRequest)
        .filter(
            TournamentRequest.tournament_id == tournament_id,
            TournamentRequest.kind == kind,
            TournamentRequest.status == "pending",
        )
        .with_for_update()
        .first()
    )


def _close_request(db: Session, request: TournamentRequest, admin: User) -> None:
    """Records who decided the request. Does not commit."""
    request.reviewed_by_id = admin.id
    request.reviewed_at = utcnow()


def _email_decision(db: Session, request: TournamentRequest) -> None:
    if request.requested_by is not None:
        email = tournament_request_decision(
            tournament_display_name(request.tournament),
            request.tournament_id,
            request.kind,
            approved_limit=request.approved_limit,
            decline_reason=request.decline_reason,
        )
        queue_email(db, request.requested_by.email, email, tournament_id=request.tournament_id)


def set_verified(db: Session, tournament: Tournament, is_verified: bool, admin: User) -> None:
    """Verifying also approves a pending verification request, and emails everyone who can manage
    the tournament if it wasn't verified before. Undoing it returns the email limit to the
    default. The tournament must be locked (`lock_email_settings`). Does not commit."""
    changed = is_verified != tournament.is_verified
    tournament.is_verified = is_verified
    if changed:
        log_action(
            db,
            tournament.id,
            admin.id,
            TOURNAMENT_VERIFIED,
            target_type="tournament",
            target_id=tournament.id,
            extra_data={"is_verified": is_verified},
        )
    if not is_verified:
        _change_limit(db, tournament, None, admin)
    request = _pending_request(db, tournament.id, "verification") if is_verified else None
    if request is not None:
        request.status = "approved"
        _close_request(db, request, admin)
    if changed and is_verified:
        email = tournament_verified(tournament_display_name(tournament), tournament.id)
        for user in users_with_permission(db, tournament, MANAGE_TOURNAMENT):
            queue_email(db, user.email, email, tournament_id=tournament.id)


def _change_limit(db: Session, tournament: Tournament, limit: int | None, admin: User) -> None:
    before = daily_email_limit(tournament)
    tournament.daily_email_limit = limit
    after = daily_email_limit(tournament)
    if after != before:
        log_action(
            db,
            tournament.id,
            admin.id,
            EMAIL_LIMIT_UPDATED,
            target_type="tournament",
            target_id=tournament.id,
            extra_data={"old": before, "new": after},
        )


def set_email_limit(
    db: Session,
    tournament: Tournament,
    limit: int | None,
    admin: User,
    *,
    approving: TournamentRequest | None = None,
) -> None:
    """None returns the tournament to the default. Approves `approving`, or else a pending request
    that asked for no more than the new limit. The tournament must be verified and locked
    (`lock_email_settings`). Does not commit."""
    _change_limit(db, tournament, limit, admin)
    after = daily_email_limit(tournament)
    request = approving or _pending_request(db, tournament.id, "email_limit")
    if request is None:
        return
    if approving is not None or (request.requested_limit or 0) <= after:
        request.status = "approved"
        request.approved_limit = after
        _close_request(db, request, admin)
        _email_decision(db, request)


def decline_request(db: Session, request: TournamentRequest, reason: str, admin: User) -> None:
    """Does not commit."""
    request.status = "declined"
    request.decline_reason = reason
    log_action(
        db,
        request.tournament_id,
        admin.id,
        TOURNAMENT_REQUEST_DECLINED,
        target_type="tournament_request",
        target_id=request.id,
        extra_data={"kind": request.kind, "reason": reason},
    )
    _close_request(db, request, admin)
    _email_decision(db, request)
