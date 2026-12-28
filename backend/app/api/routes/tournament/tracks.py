from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.discord.marks import mark_memberships, mark_servers, row_scope
from app.core.tournament import (
    get_scoped_or_404,
    get_tournament,
    require_not_archived,
    tournament_local_date,
)
from app.core.tournament.assignments import log_assignment, places_by_member, reassign_track_role
from app.core.tournament.audit import (
    TRACK_CREATED,
    TRACK_DELETE_CANCELLED,
    TRACK_DELETE_PENDING,
    TRACK_UPDATED,
    changed_fields,
    log_action,
)
from app.core.tournament.permissions import (
    MANAGE_MEMBERS,
    MANAGE_TOURNAMENT,
    has_permission,
    require_catalog_read,
    require_permission,
)
from app.core.tournament.tracks import (
    attach_trackless_events,
    clear_track_venue,
    live_primary_track_count,
    sync_sole_track_name,
    track_blocking_references,
    track_member_data_count,
    track_shift_count,
    track_venue_usage,
)
from app.db.session import get_db
from app.models.models import (
    Tournament,
    TournamentEvent,
    TournamentRole,
    TournamentShift,
    TournamentTrack,
    TournamentTrackAssignment,
    University,
    User,
)
from app.schemas.tournament.track import (
    TournamentTrackCreate,
    TournamentTrackDeleteResult,
    TournamentTrackRead,
    TournamentTrackUpdate,
    TrackVenueUsage,
    require_primary_fields,
)

router = APIRouter(prefix="/tournaments/{tournament_id}/tracks", tags=["tournaments"])


def _name_taken(
    db: Session, tournament_id: int, name: str, *, excluding_id: int | None = None
) -> bool:
    query = db.query(TournamentTrack).filter(
        TournamentTrack.tournament_id == tournament_id,
        TournamentTrack.name == name,
    )
    if excluding_id is not None:
        query = query.filter(TournamentTrack.id != excluding_id)
    return query.first() is not None


def _check_default_role(db: Session, tournament_id: int, role_id: int | None) -> None:
    if role_id is None:
        return
    get_scoped_or_404(db, TournamentRole, role_id, tournament_id, "Role")


def _reassign_default_role(
    db: Session,
    tournament: Tournament,
    track: TournamentTrack,
    updates: dict,
    actor: User,
) -> list[TournamentTrackAssignment]:
    """Move the track's bars whose only role is its current default to the new
    one, returning the rows moved. Runs before the new default is set on the row."""
    if not has_permission(actor, tournament.id, MANAGE_MEMBERS, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        )
    new_role_id = updates.get("default_role_id")
    if new_role_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="reassign_assignments needs a new default_role_id",
        )
    old_role_id = track.default_role_id
    if old_role_id is None or old_role_id == new_role_id:
        return []
    new_role = get_scoped_or_404(db, TournamentRole, new_role_id, tournament.id, "Role")
    return reassign_track_role(db, tournament, track.id, old_role_id, new_role, actor)


def _log_reassigned(
    db: Session, tournament_id: int, moved: list[TournamentTrackAssignment], actor: User
) -> None:
    """One entry per member for the rows `_reassign_default_role` moved. Flushes."""
    # `role` still holds the old role until the row is flushed and reloaded.
    removed = places_by_member(moved)
    db.flush()
    for row in moved:
        db.expire(row, ["role"])
    added = places_by_member(moved)
    for membership in {row.membership_id: row.membership for row in moved}.values():
        log_assignment(
            db,
            tournament_id,
            actor,
            membership,
            removed=removed[membership.id],
            added=added[membership.id],
        )


def _require_events_within(
    db: Session, tournament: Tournament, track: TournamentTrack, division_after: list[str] | None
) -> None:
    """Refuses a change that leaves `track` contributing `division_after` (None: nothing) to
    the tournament's divisions, if that takes away a division its events are still in."""
    divisions = {
        division
        for other in tournament.primary_tracks
        if other.id != track.id
        for division in other.division or []
    } | set(division_after or [])
    stranded = (
        db.query(TournamentEvent.division, func.count())
        .filter(
            TournamentEvent.tournament_id == tournament.id,
            TournamentEvent.division.not_in(divisions),
        )
        .group_by(TournamentEvent.division)
        .order_by(TournamentEvent.division)
        .all()
    )
    if stranded:
        counts = " and ".join(f"{count} Division {division}" for division, count in stranded)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"{counts} event(s) would be in a division the tournament no longer has. "
                "Change their division or delete them first"
            ),
        )


def _audit_fields(db: Session, track: TournamentTrack) -> dict:
    """The track's editable fields as an audit entry records them, with names for ids."""
    university = db.get(University, track.university_id) if track.university_id else None
    roles = {
        field: db.get(TournamentRole, role_id) if role_id else None
        for field, role_id in (
            ("default_role", track.default_role_id),
            ("zone_default_role", track.zone_default_role_id),
        )
    }
    return {
        "name": track.name,
        "is_primary": track.is_primary,
        "start_date": track.start_date.isoformat() if track.start_date else None,
        "end_date": track.end_date.isoformat() if track.end_date else None,
        "university": university.name if university else None,
        "location": track.location,
        "division": track.division,
        **{field: role.label if role else None for field, role in roles.items()},
    }


def _validate_state(track: TournamentTrack) -> None:
    """Runs the primary/cosmetic invariant against the track as it will be
    stored. A PATCH can't be judged on its own — sending only `location`
    still has to hold against the row's existing dates and division — so the
    check happens after the merge, not in the payload schema."""
    try:
        require_primary_fields(track)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/tracks/ — manage_tournament, or any member
# with ?public=true.
#
# Both audiences see pending-delete tracks — they carry `is_archived`, so a
# caller that only wants the live catalog can say so. Hiding them here meant
# a reader couldn't even name a track something still references, which is
# precisely the state a pending delete exists to describe. They sort last.
# ---------------------------------------------------------------------------
@router.get("/", response_model=list[TournamentTrackRead])
def list_tracks(
    tournament_id: int,
    db: Session = Depends(get_db),
    # ?public=true is read by the dependency, not here — both audiences now
    # get the same rows, so it only decides which permission is required.
    current_user: User = Depends(require_catalog_read(MANAGE_TOURNAMENT)),
):
    get_tournament(tournament_id, db)
    query = db.query(TournamentTrack).filter(TournamentTrack.tournament_id == tournament_id)
    return query.order_by(
        TournamentTrack.is_archived, TournamentTrack.is_primary.desc(), TournamentTrack.name
    ).all()


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/tracks/ — adds a track to an existing
# tournament. Names are unique within a tournament.
# ---------------------------------------------------------------------------
@router.post("/", response_model=TournamentTrackRead, status_code=status.HTTP_201_CREATED)
def create_track(
    tournament_id: int,
    payload: TournamentTrackCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    if _name_taken(db, tournament_id, payload.name):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A track with this name already exists"
        )
    _check_default_role(db, tournament_id, payload.default_role_id)
    _check_default_role(db, tournament_id, payload.zone_default_role_id)

    track = TournamentTrack(tournament_id=tournament_id, **payload.model_dump())
    try:
        db.add(track)
        db.flush()
        log_action(
            db,
            tournament_id,
            current_user.id,
            TRACK_CREATED,
            target_type="track",
            target_id=track.id,
            extra_data={"name": track.name},
        )
        db.commit()
        db.refresh(track)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A track with this name already exists"
        ) from None
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    return track


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/tracks/{track_id}/ — edit a track's name,
# schedule, venue, divisions, default roles or self-confirm flag.
#
# `reassign_assignments` also moves the bars whose only role is the old
# default to the new one, in the same commit.
#
# `is_archived` is not editable here: pending-delete is set by DELETE and
# cleared by /restore/, never by a TD toggling a field.
# ---------------------------------------------------------------------------
@router.patch("/{track_id}/", response_model=TournamentTrackRead)
def update_track(
    tournament_id: int,
    track_id: int,
    payload: TournamentTrackUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    track = get_scoped_or_404(db, TournamentTrack, track_id, tournament_id, "Track")
    before = _audit_fields(db, track)

    updates = payload.model_dump(exclude_unset=True, exclude={"reassign_assignments"})
    if "name" in updates and _name_taken(db, tournament_id, updates["name"], excluding_id=track.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A track with this name already exists"
        )
    for field in ("default_role_id", "zone_default_role_id"):
        if field in updates:
            _check_default_role(db, tournament_id, updates[field])

    # Clearing dates back to TBD with shifts still on the track would leave
    # them bounded by nothing, and re-dating it later re-checks nothing. The
    # TD moves or deletes the shifts first, exactly as they would to delete
    # the track. Checked before the merge so a refusal leaves the row clean.
    clearing_dates = any(
        field in updates and updates[field] is None for field in ("start_date", "end_date")
    )
    if clearing_dates and track.start_date is not None:
        shift_count = track_shift_count(db, track.id)
        if shift_count:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"'{track.name}' has {shift_count} shift(s). Move or delete them "
                    "before clearing its dates"
                ),
            )

    # Moving the dates would strand shifts outside them, and nothing re-checks a shift until
    # it's next saved.
    new_start = updates.get("start_date", track.start_date)
    new_end = updates.get("end_date", track.end_date)
    moving_dates = (new_start, new_end) != (track.start_date, track.end_date)
    if moving_dates and not clearing_dates and track.start_date is not None:
        assert new_start is not None and new_end is not None
        outside = sum(
            1
            for shift in db.query(TournamentShift).filter(TournamentShift.track_id == track.id)
            if tournament_local_date(tournament, shift.start) < new_start
            or tournament_local_date(tournament, shift.end) > new_end
        )
        if outside:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"'{track.name}' has {outside} shift(s) outside its new dates. "
                    "Move or delete them first"
                ),
            )

    # Demoting the last primary track would leave the tournament with no
    # dates, venue or divisions at all — the same hole deleting it would.
    demoting = updates.get("is_primary") is False and track.is_primary
    if demoting and live_primary_track_count(db, tournament_id, excluding_id=track.id) == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A tournament needs at least one primary track; make another track primary first",
        )

    if "division" in updates or demoting:
        stays_primary = updates.get("is_primary", track.is_primary) and not track.is_archived
        division_after = updates.get("division", track.division) if stays_primary else None
        _require_events_within(db, tournament, track, division_after)

    # Marked in one call, so its locks are taken in the same order as every other writer's.
    scopes = []
    if payload.reassign_assignments:
        moved = _reassign_default_role(db, tournament, track, updates, current_user)
        scopes += [row_scope(row) for row in moved]
        _log_reassigned(db, tournament_id, moved, current_user)

    # Buildings and zones exist only on competition days.
    if demoting:
        # Its zones go, and the zone assignments cascade without marks of their own.
        zoned = db.query(TournamentTrackAssignment).filter(
            TournamentTrackAssignment.tournament_track_id == track.id,
            TournamentTrackAssignment.zone_id.isnot(None),
        )
        scopes += [row_scope(row) for row in zoned]
        clear_track_venue(db, track.id)
    mark_memberships(db, tournament_id, scopes)
    if demoting:
        mark_servers(db, tournament_id, "structure", track_id=track.id)
    for field, value in updates.items():
        setattr(track, field, value)
    _validate_state(track)
    # A simple tournament's only track takes the tournament's name, so a
    # rename of it here is put back rather than refused.
    sync_sole_track_name(db, tournament)

    try:
        db.flush()
        changes = changed_fields(before, _audit_fields(db, track))
        if changes:
            log_action(
                db,
                tournament_id,
                current_user.id,
                TRACK_UPDATED,
                target_type="track",
                target_id=track.id,
                extra_data={"name": track.name, "changes": changes},
            )
        db.commit()
        db.refresh(track)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A track with this name already exists"
        ) from None
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    return track


@router.get("/{track_id}/venue-usage/", response_model=TrackVenueUsage)
def get_track_venue_usage(
    tournament_id: int,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    """What turning off `is_primary` on this track would remove: buildings and
    zones exist only on competition days, so that PATCH takes the track off
    every building, unplaces its events from their rooms and deletes its
    zones."""
    get_tournament(tournament_id, db)
    track = get_scoped_or_404(db, TournamentTrack, track_id, tournament_id, "Track")
    return track_venue_usage(db, track.id)


def _attach_trackless_events(db: Session, tournament_id: int) -> None:
    moved_to = attach_trackless_events(db, tournament_id)
    if moved_to is not None:
        mark_servers(db, tournament_id, "structure", track_id=moved_to)


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id}/tracks/{track_id}/
#
# Two outcomes, both a 200 rather than a 204 — the caller needs to know which
# happened, and what is still in the way:
#
#   purged     nothing TD-authored referenced the track. Gone, along with
#              every member's data for it.
#   pending    shifts or form fields still point here. The track is hidden
#              from everyone but tournament settings and hard-deleted
#              automatically once the last of those is repointed (see
#              purge_pending_tracks). Restorable until then.
# ---------------------------------------------------------------------------
@router.delete("/{track_id}/", response_model=TournamentTrackDeleteResult)
def delete_track(
    tournament_id: int,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    track = get_scoped_or_404(db, TournamentTrack, track_id, tournament_id, "Track")

    if track.is_primary and live_primary_track_count(db, tournament_id, excluding_id=track.id) == 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A tournament needs at least one primary track; make another track primary first",
        )

    if track.is_primary and not track.is_archived:
        _require_events_within(db, tournament, track, None)

    blockers = track_blocking_references(db, tournament_id, track.id)
    member_rows = track_member_data_count(db, track.id)

    if blockers:
        if not track.is_archived:
            track.is_archived = True
            log_action(
                db,
                tournament_id,
                current_user.id,
                TRACK_DELETE_PENDING,
                target_type="track",
                target_id=track.id,
                extra_data={"name": track.name, "blocked_by": blockers},
            )
        # Down to one live track: it now carries the tournament's name.
        sync_sole_track_name(db, tournament)
        _attach_trackless_events(db, tournament_id)
        db.commit()
        return TournamentTrackDeleteResult(
            purged=False,
            blocked_by=blockers,
            member_rows_deleted=member_rows,
        )

    log_action(
        db,
        tournament_id,
        current_user.id,
        TRACK_DELETE_PENDING,
        target_type="track",
        target_id=track.id,
        extra_data={"name": track.name, "blocked_by": [], "purged_immediately": True},
    )
    db.delete(track)
    db.flush()
    sync_sole_track_name(db, tournament)
    _attach_trackless_events(db, tournament_id)
    db.commit()
    return TournamentTrackDeleteResult(purged=True, blocked_by=[], member_rows_deleted=member_rows)


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/tracks/{track_id}/restore/ — undo a
# pending delete. Only reachable while the track is still blocked; once the
# last reference clears it is already gone.
# ---------------------------------------------------------------------------
@router.post("/{track_id}/restore/", response_model=TournamentTrackRead)
def restore_track(
    tournament_id: int,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_TOURNAMENT)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    track = get_scoped_or_404(db, TournamentTrack, track_id, tournament_id, "Track")
    if not track.is_archived:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This track is not pending deletion",
        )

    track.is_archived = False
    log_action(
        db,
        tournament_id,
        current_user.id,
        TRACK_DELETE_CANCELLED,
        target_type="track",
        target_id=track.id,
        extra_data={"name": track.name},
    )
    # Its server stopped syncing while the track was pending deletion.
    mark_servers(db, tournament_id, "full", track_id=track.id)
    db.commit()
    db.refresh(track)
    return track
