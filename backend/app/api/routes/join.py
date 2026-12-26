from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.discord.marks import mark_users
from app.core.join_codes import find_join_code, is_join_code_expired
from app.core.tournament.audit import MEMBER_JOINED, MEMBERSHIP_ACCEPTED, log_action
from app.core.tournament.memberships import get_membership_by_user
from app.db.session import get_db
from app.models.models import (
    ChapterMembership,
    JoinCode,
    Tournament,
    TournamentMembership,
    TournamentRole,
    TournamentTrackAssignment,
    User,
)
from app.schemas.join_code import (
    JoinPreviewChapter,
    JoinPreviewResponse,
    JoinPreviewTournament,
    JoinRedeemRequest,
    JoinRedeemResponse,
)
from app.schemas.tournament.track import TournamentTrackRead
from app.schemas.university import UniversityResponse

router = APIRouter(tags=["join"])


# ---------------------------------------------------------------------------
# GET /join/preview/?code={code} — public, no auth
#
# Read-only lookup so an invite link can show what's being joined before the
# visitor is even signed in. Same dispatch shape and generic error as the
# redeem route below (see that route's docstring) — kept as a sibling rather
# than folded together since one mutates and one doesn't.
# ---------------------------------------------------------------------------
@router.get("/join/preview/", response_model=JoinPreviewResponse)
def preview_join_code(
    code: str = Query(...),
    db: Session = Depends(get_db),
):
    """Preview a tournament or chapter invite code. No auth required.

    400 if the code is invalid, deactivated, or expired — same generic
    message as POST /join/, for the same reason (don't let error specificity
    probe which codes exist).
    """
    join_code = find_join_code(db, code)
    if not join_code or not join_code.is_active or is_join_code_expired(join_code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired join code"
        )

    if join_code.tournament_id is not None:
        return _preview_tournament_code(join_code, db)
    return _preview_chapter_code(join_code, db)


def _preview_tournament_code(join_code: JoinCode, db: Session) -> JoinPreviewTournament:
    tournament = db.query(Tournament).filter(Tournament.id == join_code.tournament_id).first()
    if tournament is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired join code"
        )

    return JoinPreviewTournament(
        target_id=tournament.id,
        name=tournament.name,
        short_name=tournament.short_name,
        dates=tournament.dates,
        university=UniversityResponse.model_validate(tournament.university)
        if tournament.university
        else None,
        location=tournament.location,
        state=tournament.state,
        level=tournament.level,
        division=tournament.division,
        # An invite preview shows the venues it's inviting you to, so a
        # two-site tournament reads as two sites rather than as blank.
        tracks=[TournamentTrackRead.model_validate(t) for t in tournament.live_tracks],
        is_verified=tournament.is_verified,
        collect_is_over_18=tournament.collect_is_over_18,
        collect_is_over_21=tournament.collect_is_over_21,
        roles=[r.label for r in _grantable_roles(join_code)],
    )


def _grantable_roles(join_code: JoinCode) -> list[TournamentRole]:
    # A role that gained permissions after it was attached isn't handed out by link.
    return [r for r in join_code.roles if not r.permissions]


def _preview_chapter_code(join_code: JoinCode, db: Session) -> JoinPreviewChapter:
    # Chapter invites aren't built yet — target_id is all there is to preview.
    assert join_code.chapter_id is not None
    return JoinPreviewChapter(target_id=join_code.chapter_id)


# ---------------------------------------------------------------------------
# POST /join/?code={code} — any authenticated user
#
# Single entry point for both tournament and chapter invite codes. `code` is
# globally unique across JoinCode (tournament_id/chapter_id are mutually
# exclusive), so one lookup is enough to know which onboarding flow to run —
# the frontend no longer needs to guess which endpoint to hit.
#
# Deliberately generic errors on the initial lookup — 400 without
# distinguishing invalid vs. expired vs. deactivated, so a caller can't use
# error specificity to probe which codes exist.
# ---------------------------------------------------------------------------
@router.post("/join/", response_model=JoinRedeemResponse, status_code=status.HTTP_201_CREATED)
def redeem_join_code(
    code: str = Query(...),
    body: JoinRedeemRequest = JoinRedeemRequest(),  # noqa: B008
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Redeem a tournament or chapter invite code. Authenticated.

    Looks the code up once against the shared JoinCode table, then dispatches
    to the matching redemption flow based on which target it points to.
    400 if the code is invalid, deactivated, or expired.
    """
    join_code = find_join_code(db, code)
    if not join_code or not join_code.is_active or is_join_code_expired(join_code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired join code"
        )

    if join_code.tournament_id is not None:
        return _redeem_tournament_code(join_code, current_user, db, body.age_disclosure_consent)
    return _redeem_chapter_code(join_code, current_user, db)


def _redeem_tournament_code(
    join_code: JoinCode,
    current_user: User,
    db: Session,
    age_disclosure_consent: bool,
) -> JoinRedeemResponse:
    """Creates a TournamentMembership holding the invite's roles tournament-wide, or accepts
    the pending one an import made for the caller and adds the roles to it. Per-track
    participation comes from form write-through."""
    assert join_code.tournament_id is not None
    existing = get_membership_by_user(db, join_code.tournament_id, current_user.id)
    if existing and not existing.is_pending:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Already a member of this tournament"
        )

    tournament = db.query(Tournament).filter(Tournament.id == join_code.tournament_id).first()
    collects_age_flag = tournament is not None and (
        tournament.collect_is_over_18 or tournament.collect_is_over_21
    )
    if collects_age_flag and not age_disclosure_consent:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "age_disclosure_required",
                "message": "This tournament requires age disclosure consent to join.",
            },
        )

    now = datetime.now(UTC)
    if existing is not None:
        # Joining is accepting: the import's membership keeps its responses and data.
        membership = existing
        membership.accepted_at = now
        # Detached rather than deleted outright: the add below would cascade onto a deleted row.
        membership.person = None
    else:
        membership = TournamentMembership(
            user_id=current_user.id,
            tournament_id=join_code.tournament_id,
            source="join_code",
            join_code_id=join_code.id,
        )
    if collects_age_flag:
        membership.age_consented_at = now
    held = {a.role_id for a in membership.track_assignments if a.is_tournament_wide}
    new_roles = [role for role in _grantable_roles(join_code) if role.id not in held]
    membership.track_assignments += [
        TournamentTrackAssignment(role_id=role.id, is_tournament_wide=True) for role in new_roles
    ]
    join_code.use_count += 1

    try:
        db.add(membership)
        db.flush()
        log_action(
            db,
            join_code.tournament_id,
            current_user.id,
            MEMBER_JOINED if existing is None else MEMBERSHIP_ACCEPTED,
            target_type="membership",
            target_id=membership.id,
            extra_data={
                "join_code": join_code.code,
                "label": join_code.label,
                "roles": [role.label for role in new_roles],
            },
        )
        mark_users(db, join_code.tournament_id, [current_user.id], [None])
        db.commit()
        db.refresh(membership)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Already a member of this tournament"
        ) from None

    return JoinRedeemResponse(
        type="tournament", target_id=membership.tournament_id, membership_id=membership.id
    )


def _redeem_chapter_code(
    join_code: JoinCode, current_user: User, db: Session
) -> JoinRedeemResponse:
    """One chapter per user — unlike tournaments, membership is role='member' immediately."""
    existing_membership = (
        db.query(ChapterMembership).filter(ChapterMembership.user_id == current_user.id).first()
    )
    if existing_membership:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="User is already a member of a chapter"
        )

    membership = ChapterMembership(
        user_id=current_user.id,
        chapter_id=join_code.chapter_id,
        role="member",
    )
    join_code.use_count += 1

    try:
        db.add(membership)
        db.commit()
        db.refresh(membership)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="User is already a member of a chapter"
        ) from None

    return JoinRedeemResponse(
        type="chapter", target_id=membership.chapter_id, membership_id=membership.id
    )
