from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.discord.marks import mark_servers, mark_users
from app.core.email_codes import require_recent_code

# Aliased — this module's own GET /{tournament_id}/ route handler is also
# named get_tournament, which would otherwise collide.
from app.core.tournament import get_tournament as fetch_tournament
from app.core.tournament import require_not_archived, tournament_counts
from app.core.tournament.archive import archive_tournament as apply_archive
from app.core.tournament.audit import (
    OWNERSHIP_TRANSFERRED,
    TOURNAMENT_UNARCHIVED,
    TOURNAMENT_UPDATED,
    changed_fields,
    log_action,
)
from app.core.tournament.memberships import has_any_membership
from app.core.tournament.permissions import (
    MANAGE_TOURNAMENT,
    require_membership,
    require_permission,
)
from app.core.tournament.tracks import sync_sole_track_name
from app.db.session import get_db
from app.models.models import (
    Tournament,
    TournamentMembership,
    TournamentTrack,
    User,
    UserSession,
)
from app.schemas.tournament import (
    TournamentCreate,
    TournamentRead,
    TournamentSummary,
    TournamentUpdate,
    TransferOwnershipRequest,
)

router = APIRouter(prefix="/tournaments", tags=["tournaments"])


def _serialize(tournament: Tournament) -> dict:
    return {
        "id": tournament.id,
        "name": tournament.name,
        "short_name": tournament.short_name,
        # dates through division are derived from the primary tracks, not
        # stored — see Tournament's properties. `dates` is a list of the days
        # the tournament actually runs, never a first/last pair: a two-weekend
        # tournament does not run on the weekdays in between. `live_tracks`
        # rather than `tracks` so a pending-delete track never reaches a member.
        "dates": tournament.dates,
        "season_year": tournament.season_year,
        "university": tournament.university,
        "location": tournament.location,
        "state": tournament.state,
        "level": tournament.level,
        "division": tournament.division,
        "live_tracks": tournament.live_tracks,
        "timezone": tournament.timezone,
        "is_public": tournament.is_public,
        "is_verified": tournament.is_verified,
        "is_archived": tournament.is_archived,
        "owner_id": tournament.owner_id,
        "roles": tournament.roles,
        "collect_is_over_18": tournament.collect_is_over_18,
        "collect_is_over_21": tournament.collect_is_over_21,
        "created_at": tournament.created_at,
        "updated_at": tournament.updated_at,
    }


# ---------------------------------------------------------------------------
# GET /tournaments/me — tournaments the current user has any membership in.
# ---------------------------------------------------------------------------
@router.get("/me/", response_model=list[TournamentSummary])
def list_my_tournaments(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return all tournaments the current user is a member of, including any waiting for them
    to accept."""
    linked = db.query(TournamentMembership.tournament_id).filter(
        TournamentMembership.user_id == current_user.id
    )
    tournaments = (
        db.query(Tournament)
        .filter(Tournament.id.in_(linked))
        .order_by(Tournament.created_at.desc())
        .all()
    )
    counts = tournament_counts(db, [t.id for t in tournaments])
    return [TournamentSummary(**counts[t.id], **_serialize(t)) for t in tournaments]


# ---------------------------------------------------------------------------
# POST /tournaments/ — any authenticated user
# New tournaments start with zero TournamentRole rows — the Owner already has
# full permissions via the owner_id short-circuit in get_user_permissions(),
# so they can operate immediately and set up roles later (empty-state "apply
# default template" flow, or custom roles) via the roles API.
# ---------------------------------------------------------------------------
@router.post("/", response_model=TournamentRead, status_code=status.HTTP_201_CREATED)
def create_tournament(
    payload: TournamentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    data = payload.model_dump(exclude_none=True)
    tracks = data.pop("tracks")
    tournament = Tournament(**data, owner_id=current_user.id)
    db.add(tournament)

    try:
        db.flush()  # get tournament.id before creating tracks and membership
        # Tracks are created with the tournament, not after it: a tournament
        # with no primary track has no dates, venue or divisions at all, so
        # there is no valid moment between the two writes.
        for track in tracks:
            db.add(TournamentTrack(tournament_id=tournament.id, **track))
        db.flush()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    # Membership for the creator, no roles yet — owner_id alone already grants
    # full permissions.
    membership = TournamentMembership(
        user_id=current_user.id,
        tournament_id=tournament.id,
        source="manual",
    )
    db.add(membership)

    db.commit()
    db.refresh(tournament)
    return _serialize(tournament)


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id} — any member
# ---------------------------------------------------------------------------
@router.get("/{tournament_id}/", response_model=TournamentRead)
def get_tournament(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_membership()),
):
    """Any user with a membership in this tournament can view it."""
    tournament = fetch_tournament(tournament_id, db)
    return _serialize(tournament)


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id} — manage_tournament only
# ---------------------------------------------------------------------------
@router.patch("/{tournament_id}/", response_model=TournamentRead)
def update_tournament(
    tournament_id: int,
    payload: TournamentUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    tournament = fetch_tournament(tournament_id, db)
    require_not_archived(tournament)

    # exclude_unset (not exclude_none) — an explicit null must reach setattr
    # rather than being silently dropped as "not sent".
    update_data = payload.model_dump(exclude_unset=True)

    changes = changed_fields({f: getattr(tournament, f) for f in update_data}, update_data)
    for field, value in update_data.items():
        setattr(tournament, field, value)
    # A renamed simple tournament renames its one track with it.
    if "name" in update_data or "short_name" in update_data:
        sync_sole_track_name(db, tournament)
    if changes:
        log_action(
            db,
            tournament_id,
            current_user.id,
            TOURNAMENT_UPDATED,
            target_type="tournament",
            target_id=tournament_id,
            extra_data={"changes": changes},
        )

    try:
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    db.refresh(tournament)
    return _serialize(tournament)


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id} — owner or admin only
# ---------------------------------------------------------------------------
@router.delete(
    "/{tournament_id}/",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={403: {"description": "A fresh code is needed first (detail.code step_up_required)"}},
)
def delete_tournament(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: UserSession = Depends(require_recent_code),
):
    """Only the tournament owner (creator) or an admin can delete a tournament."""
    tournament = fetch_tournament(tournament_id, db)

    # 404 if no membership (don't leak existence)
    if not has_any_membership(current_user, tournament_id, db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tournament not found")

    if current_user.role != "admin" and tournament.owner_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the tournament owner can delete this tournament",
        )

    # A platform admin may purge an archived tournament; the owner may not.
    # Archiving is a historical record the TD shouldn't be able to erase, but
    # admin cleanup has to be able to reach it.
    if current_user.role != "admin":
        require_not_archived(tournament)

    db.delete(tournament)
    db.commit()


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/archive/ — owner or admin only
# ---------------------------------------------------------------------------
@router.post("/{tournament_id}/archive/", response_model=TournamentRead)
def archive_tournament(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    tournament = fetch_tournament(tournament_id, db)

    if not has_any_membership(current_user, tournament_id, db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tournament not found")

    if current_user.role != "admin" and tournament.owner_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the tournament owner can archive this tournament",
        )

    apply_archive(db, tournament, current_user.id)

    db.commit()
    db.refresh(tournament)
    return _serialize(tournament)


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/unarchive/ — owner or admin, admin-only
# once the tournament has ended in its own timezone (has_ended). An ended
# tournament was (or will be) auto-archived as a historical record, so only an
# admin can pull it back out; one archived early by hand stays owner-unarchivable.
# ---------------------------------------------------------------------------
@router.post("/{tournament_id}/unarchive/", response_model=TournamentRead)
def unarchive_tournament(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    tournament = fetch_tournament(tournament_id, db)

    if not has_any_membership(current_user, tournament_id, db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tournament not found")

    # Read once: the check and the override must agree even if midnight passes between them.
    has_ended = tournament.has_ended

    if current_user.role != "admin":
        if has_ended:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only an admin can unarchive a tournament that has already ended",
            )
        if tournament.owner_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the tournament owner can unarchive this tournament",
            )

    tournament.is_archived = False

    if has_ended:
        tournament.archive_override_at = datetime.now(UTC)

    log_action(
        db,
        tournament_id,
        current_user.id,
        TOURNAMENT_UNARCHIVED,
        target_type="tournament",
        target_id=tournament.id,
    )
    # Its servers stopped syncing while it was archived.
    mark_servers(db, tournament_id, "full")

    db.commit()
    db.refresh(tournament)
    return _serialize(tournament)


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/transfer-ownership/ — owner or admin
# The old owner keeps whatever TournamentRole assignments they already had —
# no roles are auto-assigned or auto-removed as a side effect of transfer.
# Admins can transfer too: it's the only way to re-own a tournament whose
# owner deleted their account (owner_id is then null).
# ---------------------------------------------------------------------------
@router.post(
    "/{tournament_id}/transfer-ownership/",
    response_model=TournamentRead,
    responses={403: {"description": "A fresh code is needed first (detail.code step_up_required)"}},
)
def transfer_ownership(
    tournament_id: int,
    payload: TransferOwnershipRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: UserSession = Depends(require_recent_code),
):
    tournament = fetch_tournament(tournament_id, db)

    # 404 if no membership (don't leak existence)
    if not has_any_membership(current_user, tournament_id, db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tournament not found")

    if current_user.role != "admin" and tournament.owner_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the current owner can transfer ownership",
        )

    require_not_archived(tournament)

    new_owner_membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == payload.new_owner_id,
            TournamentMembership.tournament_id == tournament_id,
        )
        .first()
    )
    if not new_owner_membership:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="new_owner_id must already hold a membership in this tournament",
        )
    if new_owner_membership.is_pending:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="new_owner_id must have accepted their invitation to this tournament",
        )

    old_owner = tournament.owner
    tournament.owner_id = payload.new_owner_id

    def _display_name(user: User | None) -> str:
        if user is None:
            return "Deleted user"
        name = f"{user.first_name or ''} {user.last_name or ''}".strip()
        return name or user.email

    log_action(
        db,
        tournament_id,
        current_user.id,
        OWNERSHIP_TRANSFERRED,
        target_type="tournament",
        target_id=tournament.id,
        extra_data={
            # The previous owner, not the actor — an admin can transfer too.
            "old": {"id": old_owner.id if old_owner else None, "name": _display_name(old_owner)},
            "new": {"id": payload.new_owner_id, "name": _display_name(new_owner_membership.user)},
        },
    )
    # The Tournament Owner role follows ownership.
    owners = [payload.new_owner_id] + ([old_owner.id] if old_owner else [])
    mark_users(db, tournament_id, owners, [None])

    db.commit()
    db.refresh(tournament)
    return _serialize(tournament)
