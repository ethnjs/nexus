from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.form import count_options_with_shifts, remove_shift_from_options
from app.core.tournament import (
    get_scoped_or_404,
    get_tournament,
    require_not_archived,
    tournament_local_date,
)
from app.core.tournament.assignments import detach_shifts_from_assignments
from app.core.tournament.audit import (
    SHIFT_CREATED,
    SHIFT_DELETED,
    SHIFT_UPDATED,
    changed_fields,
    log_action,
)
from app.core.tournament.permissions import (
    MANAGE_EVENTS,
    require_membership,
    require_permission,
)
from app.core.tournament.shifts import lock_events, require_no_overlap
from app.core.tournament.tracks import purge_pending_tracks
from app.db.session import get_db
from app.models.models import (
    TournamentMembershipAvailability,
    TournamentShift,
    TournamentTrack,
    TournamentTrackAssignment,
    User,
)
from app.schemas.tournament.shift import (
    TournamentShiftCreate,
    TournamentShiftDeleteImpact,
    TournamentShiftRead,
    TournamentShiftUpdate,
)

# Routes are nested: /tournaments/{tournament_id}/shifts/...
router = APIRouter(prefix="/tournaments/{tournament_id}/shifts", tags=["tournaments"])


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/shifts/ — any member.
#
# Not manage_events-gated: a member's signup cards need the catalog to draw
# their availability, and a shift is only a label and a time range. Any
# member who has answered an availability question has already seen these
# resolved into its options. Writes below still require manage_events.
#
# ?track_id= narrows to one track's day, which is the unit availability is
# scoped to — see shift_ids_on_track.
# ---------------------------------------------------------------------------
@router.get("/", response_model=list[TournamentShiftRead])
def list_shifts(
    tournament_id: int,
    track_id: int | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_membership()),
):
    get_tournament(tournament_id, db)
    query = (
        db.query(TournamentShift)
        .options(selectinload(TournamentShift.tournament_events))
        .filter(TournamentShift.tournament_id == tournament_id)
    )
    if track_id is not None:
        query = query.filter(TournamentShift.track_id == track_id)
    return query.order_by(TournamentShift.start).all()


# Declared before /{shift_id}/, which would otherwise take "delete-impact" as an id.
@router.get("/delete-impact/", response_model=list[TournamentShiftDeleteImpact])
def get_shift_delete_impact(
    tournament_id: int,
    ids: list[int] = Query(),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    """What deleting each of these shifts would change: member availability picks removed,
    availability options that lose the shift, and staffing rows unpinned from it."""
    get_tournament(tournament_id, db)
    shift_ids = {
        shift_id
        for (shift_id,) in db.query(TournamentShift.id).filter(
            TournamentShift.tournament_id == tournament_id, TournamentShift.id.in_(ids)
        )
    }
    availability = dict(
        db.query(
            TournamentMembershipAvailability.tournament_shift_id,
            func.count(TournamentMembershipAvailability.id),
        )
        .filter(TournamentMembershipAvailability.tournament_shift_id.in_(shift_ids))
        .group_by(TournamentMembershipAvailability.tournament_shift_id)
        .all()
    )
    assignments = dict(
        db.query(
            TournamentTrackAssignment.tournament_shift_id,
            func.count(TournamentTrackAssignment.id),
        )
        .filter(TournamentTrackAssignment.tournament_shift_id.in_(shift_ids))
        .group_by(TournamentTrackAssignment.tournament_shift_id)
        .all()
    )
    options = count_options_with_shifts(db, tournament_id, shift_ids)
    return [
        TournamentShiftDeleteImpact(
            shift_id=shift_id,
            availability_count=availability.get(shift_id, 0),
            option_count=options[shift_id],
            assignment_count=assignments.get(shift_id, 0),
        )
        for shift_id in sorted(shift_ids)
    ]


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/shifts/{shift_id}/ — any member, same gate
# as the list. The shift panel reads its own row fresh on open.
# ---------------------------------------------------------------------------
@router.get("/{shift_id}/", response_model=TournamentShiftRead)
def get_shift(
    tournament_id: int,
    shift_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_membership()),
):
    return get_scoped_or_404(db, TournamentShift, shift_id, tournament_id, "Shift")


def _label_taken(
    db: Session, track_id: int, label: str, *, excluding_id: int | None = None
) -> bool:
    """Same label, same track only — a shift's label just needs to disambiguate
    within the track it's picked from (the Add-shift list, the availability
    question), so the same label reused on a different track is fine."""
    query = db.query(TournamentShift).filter(
        TournamentShift.track_id == track_id,
        TournamentShift.label == label,
    )
    if excluding_id is not None:
        query = query.filter(TournamentShift.id != excluding_id)
    return query.first() is not None


def _resolve_track(db: Session, tournament_id: int, track_id: int) -> TournamentTrack:
    """The track a shift is being placed on, rejected unless it can actually
    hold one. A shift with no date range to sit inside is unvalidatable, and
    that happens two ways: a cosmetic track never has dates, and a primary
    track whose dates are still TBD doesn't have them yet. The two are
    reported separately — one is a permanent property of the track, the other
    is something the TD fixes by filling the dates in. A pending-delete track
    is on its way out, so adding a shift would only deepen the reference that
    blocks it."""
    track = get_scoped_or_404(db, TournamentTrack, track_id, tournament_id, "Track")
    if track.is_archived:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This track is pending deletion",
        )
    if not track.is_primary:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"'{track.name}' has no dates — only a primary track can hold shifts",
        )
    if track.start_date is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"'{track.name}' has no dates yet — set them before adding shifts",
        )
    return track


def _validate_track_bounds(shift: TournamentShift, track: TournamentTrack, tournament) -> None:
    """A shift belongs to one track's day(s), so it's bounded by that track's
    own range rather than the tournament's. That distinction is the point of
    tracks: with Day 1 on Feb 13 and Day 2 on Feb 20, the tournament spans
    both, but a Day 1 shift on Feb 20 is a mistake.

    Compared in the tournament's own timezone — a track's start/end are naive
    local dates, not UTC ones."""
    if tournament_local_date(tournament, shift.start) < track.start_date:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Shift start falls before '{track.name}' begins",
        )
    if tournament_local_date(tournament, shift.end) > track.end_date:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Shift end falls after '{track.name}' ends",
        )


def _audit_fields(shift: TournamentShift, track: TournamentTrack) -> dict:
    return {
        "label": shift.label,
        "track": track.name,
        "start": shift.start.astimezone(UTC).isoformat(),
        "end": shift.end.astimezone(UTC).isoformat(),
    }


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/shifts/ — manage_events
# ---------------------------------------------------------------------------
@router.post("/", response_model=TournamentShiftRead, status_code=status.HTTP_201_CREATED)
def create_shift(
    tournament_id: int,
    payload: TournamentShiftCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    track = _resolve_track(db, tournament_id, payload.track_id)
    if _label_taken(db, payload.track_id, payload.label):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A shift named '{payload.label}' already exists on '{track.name}'",
        )
    shift = TournamentShift(tournament_id=tournament_id, **payload.model_dump())
    _validate_track_bounds(shift, track, tournament)
    db.add(shift)
    try:
        db.flush()
        log_action(
            db,
            tournament_id,
            current_user.id,
            SHIFT_CREATED,
            target_type="shift",
            target_id=shift.id,
            extra_data=_audit_fields(shift, track),
        )
        db.commit()
        db.refresh(shift)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A shift named '{payload.label}' already exists on '{track.name}'",
        ) from None
    return shift


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/shifts/{shift_id}/ — manage_events
# ---------------------------------------------------------------------------
@router.patch("/{shift_id}/", response_model=TournamentShiftRead)
def update_shift(
    tournament_id: int,
    shift_id: int,
    payload: TournamentShiftUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    shift = get_scoped_or_404(db, TournamentShift, shift_id, tournament_id, "Shift")
    previous_track_id = shift.track_id
    before = _audit_fields(shift, shift.track)

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(shift, field, value)

    # Checked after the merge: the schema only sees both ends when both are
    # sent, so a start-only patch could otherwise land past the stored end.
    if shift.end <= shift.start:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="End must be after the start",
        )

    track = _resolve_track(db, tournament_id, shift.track_id)
    if _label_taken(db, shift.track_id, shift.label, excluding_id=shift.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A shift named '{shift.label}' already exists on '{track.name}'",
        )
    _validate_track_bounds(shift, track, tournament)
    events = shift.tournament_events
    lock_events(db, [event.id for event in events])
    for event in events:
        require_no_overlap(event.shifts, event)

    changes = changed_fields(before, _audit_fields(shift, track))
    if changes:
        log_action(
            db,
            tournament_id,
            current_user.id,
            SHIFT_UPDATED,
            target_type="shift",
            target_id=shift.id,
            extra_data={"label": shift.label, "track": track.name, "changes": changes},
        )

    # Moving the shift off a track may have cleared the last reference
    # keeping a pending-delete track alive. Same transaction as the move, so a
    # failed edit can't purge a track as a side effect.
    if shift.track_id != previous_track_id:
        purge_pending_tracks(db, tournament_id, current_user.id)

    try:
        db.commit()
        db.refresh(shift)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A shift named '{shift.label}' already exists on '{track.name}'",
        ) from None
    return shift


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id}/shifts/{shift_id}/ — manage_events
# Nothing blocks it; the delete-impact route above is what the TD is warned with.
# ---------------------------------------------------------------------------
@router.delete("/{shift_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_shift(
    tournament_id: int,
    shift_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    shift = get_scoped_or_404(db, TournamentShift, shift_id, tournament_id, "Shift")

    # Members' availability picks and event attachments go with the shift by cascade.
    # Staffing rows would cascade too, taking the member off the event, so they're unpinned first.
    for event in shift.tournament_events:
        detach_shifts_from_assignments(db, event.id, {shift.id})
    remove_shift_from_options(db, tournament_id, shift.id)

    log_action(
        db,
        tournament_id,
        current_user.id,
        SHIFT_DELETED,
        target_type="shift",
        target_id=shift.id,
        extra_data=_audit_fields(shift, shift.track),
    )
    db.delete(shift)
    db.flush()
    # That may have been the track's last shift — see the PATCH above.
    purge_pending_tracks(db, tournament_id, current_user.id)
    db.commit()


# An event's shifts are set through the event itself (EventCreate/EventUpdate's
# shift_ids), not through attach/detach routes here. Their overlap check runs there,
# and in update_shift above when a shift's times change.
