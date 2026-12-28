"""Resolution and validation for tournament event assignments.

Kept out of the route module because other routes need parts of it: the
events route detaches shifts that leave an event, and the tracks route
reassigns a track's default role.

The line this module holds is that **only structural errors raise**. An
assignment that contradicts what a member said about their availability, their
track status, or their existing commitments is legal and stays legal — the
board shows it as a warning. TDs override reality constantly, and a hard block
there makes the tool unusable (issue #70).
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, selectinload

from app.core.tournament import get_scoped_or_404
from app.core.tournament.audit import (
    ASSIGNMENT_CREATED,
    ASSIGNMENT_DELETED,
    ASSIGNMENT_UPDATED,
    log_action,
)
from app.core.tournament.roles import validate_permission_bound, validate_role_action
from app.models.models import (
    Tournament,
    TournamentEvent,
    TournamentEventShift,
    TournamentMembership,
    TournamentRole,
    TournamentShift,
    TournamentTrack,
    TournamentTrackAssignment,
    User,
)


def authorize_role_grant(
    db: Session,
    tournament: Tournament,
    membership: TournamentMembership,
    role: TournamentRole,
    actor: User,
) -> None:
    """Check that `actor` may put `membership` in `role`, if this would be new.

    Staffing someone in a role they don't hold grants it, so it goes through
    the same rank and permission checks as the roles route. Skipped when the
    member already holds the role anywhere in the tournament: re-staffing is
    not a grant, and re-checking would stop a coordinator moving their own
    peers between events.
    """
    already_held = any(assignment.role_id == role.id for assignment in membership.track_assignments)
    if already_held:
        return
    validate_role_action(actor, tournament, membership, role, db)
    validate_permission_bound(actor, tournament, role.permissions, db)


def audit_place(row: TournamentTrackAssignment) -> dict:
    """Where an event or zone assignment puts someone, by name, for an audit entry. The row
    must be flushed."""
    assert row.track is not None
    place = {"track": row.track.name, "role": row.role.label}
    if row.zone is not None:
        return {"zone": row.zone.name, **place}
    assert row.tournament_event is not None
    return {
        "event": row.tournament_event.display_name,
        "division": row.tournament_event.division,
        "shift": row.tournament_shift.label if row.tournament_shift else None,
        **place,
    }


def places_by_member(rows: list[TournamentTrackAssignment]) -> dict[int, list[dict]]:
    """Each member's `audit_place`s, in shift order so the same shifts always read the same."""
    places: dict[int, list[dict]] = {}
    unpinned = [row for row in rows if row.tournament_shift is None]
    pinned = [(row.tournament_shift.start, row.id, row) for row in rows if row.tournament_shift]
    for row in [*unpinned, *(row for _, _, row in sorted(pinned))]:
        places.setdefault(row.membership_id, []).append(audit_place(row))
    return places


def audit_person(membership: TournamentMembership) -> dict:
    """The member as staff see them, for an audit entry: a pending member's account stays
    hidden."""
    person = membership.member_user
    assert person is not None
    return {
        "name": f"{person.first_name or ''} {person.last_name or ''}".strip(),
        "email": person.email,
    }


def log_assignment(
    db: Session,
    tournament_id: int,
    actor: User,
    membership: TournamentMembership,
    *,
    removed: list[dict],
    added: list[dict],
) -> None:
    """Log one member's change of assignments as one entry, given the `audit_place`s they left
    and gained. Logs nothing when both are the same."""
    if removed == added:
        return
    if not removed:
        action, places = ASSIGNMENT_CREATED, {"added": added}
    elif not added:
        action, places = ASSIGNMENT_DELETED, {"removed": removed}
    else:
        action, places = ASSIGNMENT_UPDATED, {"removed": removed, "added": added}
    log_action(
        db,
        tournament_id,
        actor.id,
        action,
        target_type="membership",
        target_id=membership.id,
        extra_data={**audit_person(membership), **places},
    )


def validate_shift_on_event(
    db: Session,
    event: TournamentEvent,
    shift_id: int | None,
    tournament_id: int,
) -> TournamentShift | None:
    """A shift must be one this event actually runs in.

    The one structural rule here. Assigning someone to a shift the event isn't
    attached to isn't an override of anything a member said — it's a statement
    about the schedule that the schedule contradicts, and nothing downstream
    could render it sensibly.

    `None` is always valid, including on an event that has shifts: it means
    "on this event, no particular shift", which is the only thing test writing
    can mean and a legitimate intermediate state elsewhere.

    Returns the shift it validated (None for an unpinned row), so a caller
    that also needs the track it falls on doesn't fetch it a second time.
    """
    if shift_id is None:
        return None

    shift = get_scoped_or_404(db, TournamentShift, shift_id, tournament_id, "Shift")
    attached = (
        db.query(TournamentEventShift)
        .filter_by(tournament_event_id=event.id, tournament_shift_id=shift.id)
        .first()
    )
    if attached is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"'{shift.label}' is not one of this event's shifts",
        )
    return shift


def resolve_assignment_track(
    db: Session,
    shift: TournamentShift | None,
    track_id: int | None,
    tournament_id: int,
) -> int:
    """Which track a row is for — always answered, never guessed.

    A pinned row's shift already carries it, and the database enforces the
    pair (see fk_assignment_shift_track), so the shift is taken as the answer
    rather than checked against whatever the caller sent alongside. Sending
    both and disagreeing is a confused client, not a second opinion, so it is
    rejected rather than silently resolved one way.

    An unpinned row has nothing else to go on, which is the whole reason the
    column exists: a cosmetic track has no shifts, so "Test Writing" was
    previously recoverable only by matching the row's role against each
    track's default — ambiguous whenever two tracks share one.
    """
    if shift is not None:
        if track_id is not None and track_id != shift.track_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"'{shift.label}' is not on the track this assignment names",
            )
        return shift.track_id

    if track_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="An assignment with no shift must name the track it is for",
        )
    get_scoped_or_404(db, TournamentTrack, track_id, tournament_id, "Track")
    return track_id


def reassign_track_role(
    db: Session,
    tournament: Tournament,
    track_id: int,
    old_role_id: int,
    new_role: TournamentRole,
    actor: User,
) -> list[TournamentTrackAssignment]:
    """Move this track's bars whose only role is `old_role_id` to `new_role`,
    without committing, and return the rows moved.

    A bar is one member on one event. One that holds any other role as well
    was set up by hand, so it is left alone. Every member is rank- and
    permission-checked before any row changes, so a refusal leaves them all
    alone.
    """
    rows = (
        db.query(TournamentTrackAssignment)
        .options(
            selectinload(TournamentTrackAssignment.membership).selectinload(
                TournamentMembership.track_assignments
            )
        )
        .filter(
            TournamentTrackAssignment.tournament_track_id == track_id,
            TournamentTrackAssignment.tournament_event_id.isnot(None),
        )
        .all()
    )
    bars: dict[tuple[int, int | None], list[TournamentTrackAssignment]] = {}
    for row in rows:
        bars.setdefault((row.membership_id, row.tournament_event_id), []).append(row)
    moving = [
        row for bar in bars.values() if {row.role_id for row in bar} == {old_role_id} for row in bar
    ]

    for membership in {row.membership for row in moving}:
        authorize_role_grant(db, tournament, membership, new_role, actor)

    for row in moving:
        row.role_id = new_role.id
    return moving


def detach_shifts_from_assignments(
    db: Session,
    event_id: int,
    shift_ids: set[int],
) -> int:
    """Null the shift on this event's assignments that pointed at one of
    `shift_ids`, returning how many were touched. A row whose member already
    has an unpinned row for the same role, event and track is deleted instead,
    since uq_track_assignment_event allows only one.

    Called when shifts leave an event or are deleted. Without it those assignments keep
    naming a shift the event no longer runs — the row stays valid (the shift
    itself still exists) and nothing complains, so it reads as real staffing
    at a time that is no longer on the schedule.

    Nulling rather than deleting: a TD reshuffling a schedule is not saying
    the person is off the event. Losing staffing silently during a schedule
    edit is exactly the kind of thing nobody notices until the day.
    """
    if not shift_ids:
        return 0

    rows = (
        db.query(TournamentTrackAssignment)
        .filter(
            TournamentTrackAssignment.tournament_event_id == event_id,
            TournamentTrackAssignment.tournament_shift_id.in_(shift_ids),
        )
        .all()
    )
    for row in rows:
        unpinned_twin = (
            db.query(TournamentTrackAssignment.id)
            .filter_by(
                membership_id=row.membership_id,
                role_id=row.role_id,
                tournament_event_id=event_id,
                tournament_track_id=row.tournament_track_id,
                tournament_shift_id=None,
            )
            .first()
        )
        if unpinned_twin is None:
            row.tournament_shift_id = None
        else:
            db.delete(row)
        # The session doesn't autoflush, and the next row's twin lookup must see this one.
        db.flush()
    return len(rows)
