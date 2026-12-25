from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.discord.marks import mark_memberships, row_scope
from app.core.tournament import get_scoped_or_404, get_tournament, require_not_archived
from app.core.tournament.assignments import (
    audit_place,
    authorize_role_grant,
    log_assignment,
    places_by_member,
    resolve_assignment_track,
    validate_shift_on_event,
)
from app.core.tournament.permissions import (
    MANAGE_MEMBERS,
    require_permission,
)
from app.db.session import get_db
from app.models.models import (
    TournamentEvent,
    TournamentMembership,
    TournamentRole,
    TournamentTrack,
    TournamentTrackAssignment,
    User,
)
from app.schemas.tournament.assignment import (
    AssignmentCreate,
    AssignmentPlacement,
    AssignmentRead,
    AssignmentUpdate,
)

# Flat under the tournament, not nested under either parent: an assignment
# joins an event to a member, and the board that writes these drags between
# the two. Nesting it under one would make the other a body field for no
# reason and imply an ownership that isn't there.
router = APIRouter(prefix="/tournaments/{tournament_id}/assignments", tags=["tournaments"])


def _with_relations(query):
    """The four hops every AssignmentRead flattens. Applied to reads as well as
    to the row a write returns — without them each response is an N+1 through
    lazy loads that pydantic triggers one row at a time."""
    return query.options(
        joinedload(TournamentTrackAssignment.tournament_event).joinedload(TournamentEvent.event),
        # EventMemberRead now carries the event's shifts, so the nested event
        # needs them loaded or every assignment costs a query for them.
        joinedload(TournamentTrackAssignment.tournament_event).selectinload(TournamentEvent.shifts),
        joinedload(TournamentTrackAssignment.membership).joinedload(TournamentMembership.user),
        joinedload(TournamentTrackAssignment.membership).selectinload(TournamentMembership.person),
        # No hop for the role: it rides on the row's own lazy="joined".
        joinedload(TournamentTrackAssignment.tournament_shift),
        joinedload(TournamentTrackAssignment.track),
    )


def _flush_or_conflict(db: Session) -> None:
    """Turn the partial unique indexes into a 409 instead of a 500.

    Uniqueness is enforced in the database rather than by a pre-check, which
    is the right call — a check-then-insert races. The cost is that the
    violation surfaces as an IntegrityError, and a duplicate drag on the board
    is an ordinary thing for a TD to do, not a server fault.

    Guards the flush, not the commit: the INSERT is what trips the index, and
    it is emitted at flush time.
    """
    try:
        db.flush()
    except IntegrityError as error:
        db.rollback()
        # Only a unique-index violation is a duplicate drag. A foreign-key
        # violation here means the row's event, shift or track disagree with
        # each other, and reporting that as "already assigned" sent whoever
        # hit it looking in entirely the wrong place.
        if "uq_track_assignment" not in str(error.orig):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "That event, shift and track don't belong together — the "
                    "event must run on the track, and a shift must be on it too"
                ),
            ) from error
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This member is already assigned to that event in that role and shift",
        ) from error


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/assignments/ — manage_members
#
# Both filters are optional and compose — the board reads the whole tournament,
# a member panel reads one person, an event drawer reads one event. That's a
# query parameter, not three routes.
# ---------------------------------------------------------------------------
@router.get("/", response_model=list[AssignmentRead])
def list_assignments(
    tournament_id: int,
    event_id: int | None = Query(default=None),
    membership_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    get_tournament(tournament_id, db)

    # tournament_event_id IS NOT NULL is what makes this event staffing: the
    # same table also holds plain role grants and zone coverage, and neither
    # belongs in a list of who is on which event.
    query = _with_relations(
        db.query(TournamentTrackAssignment)
        .join(TournamentEvent, TournamentTrackAssignment.tournament_event_id == TournamentEvent.id)
        .filter(TournamentEvent.tournament_id == tournament_id)
    )
    if event_id is not None:
        query = query.filter(TournamentTrackAssignment.tournament_event_id == event_id)
    if membership_id is not None:
        query = query.filter(TournamentTrackAssignment.membership_id == membership_id)

    rows = query.order_by(TournamentTrackAssignment.id).all()
    return [AssignmentRead.from_row(row) for row in rows]


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/assignments/ — manage_members
#
# The body names a role, not the member's join row. If they don't hold it yet
# this grants it first (rank- and permission-bound — see authorize_role_grant),
# so staffing someone as a Test Writer is one action rather than a detour
# through the roster.
#
# Nothing here checks whether the member is available, confirmed on the track,
# or already booked at that hour. Those are warnings the board renders, never
# refusals — see core/tournament/assignments.py.
# ---------------------------------------------------------------------------
@router.post("/", response_model=AssignmentRead, status_code=status.HTTP_201_CREATED)
def create_assignment(
    tournament_id: int,
    payload: AssignmentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    event = get_scoped_or_404(
        db,
        TournamentEvent,
        payload.tournament_event_id,
        tournament_id,
        "Event",
    )
    membership = get_scoped_or_404(
        db,
        TournamentMembership,
        payload.membership_id,
        tournament_id,
        "Membership",
    )
    role = get_scoped_or_404(db, TournamentRole, payload.role_id, tournament_id, "Role")

    shift = validate_shift_on_event(db, event, payload.tournament_shift_id, tournament_id)
    track_id = resolve_assignment_track(
        db,
        shift,
        payload.tournament_track_id,
        tournament_id,
    )

    authorize_role_grant(db, tournament, membership, role, current_user)

    assignment = TournamentTrackAssignment(
        tournament_event_id=event.id,
        membership_id=membership.id,
        role_id=role.id,
        tournament_shift_id=payload.tournament_shift_id,
        tournament_track_id=track_id,
    )
    db.add(assignment)
    _flush_or_conflict(db)
    log_assignment(
        db, tournament_id, current_user, membership, removed=[], added=[audit_place(assignment)]
    )
    mark_memberships(db, tournament_id, [row_scope(assignment)])
    db.commit()

    return AssignmentRead.from_row(
        _with_relations(db.query(TournamentTrackAssignment)).filter_by(id=assignment.id).one()
    )


# ---------------------------------------------------------------------------
# PUT /tournaments/{tournament_id}/assignments/placements/ — manage_members
#
# Sets several placements in one transaction. A placement is one member on one
# event and track, and its `cells` list every (shift, role) row they should
# have there. The existing rows are diffed against it, so a row that stays
# keeps its id. A board gesture can touch more than one placement (a drag
# between events clears one and fills another), and any 403, 404, 409 or 422
# leaves all of them as they were.
# ---------------------------------------------------------------------------
@router.put("/placements/", response_model=list[AssignmentRead])
def set_placements(
    tournament_id: int,
    payload: list[AssignmentPlacement],
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    scopes = [(p.membership_id, p.tournament_event_id, p.tournament_track_id) for p in payload]
    if len(set(scopes)) != len(scopes):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Each member, event and track can appear in only one placement",
        )

    # Everything is checked before any row changes: authorize_role_grant asks
    # which roles the member already holds, and a delete earlier in this same
    # request must not change its answer.
    kept_ids: list[int] = []
    to_delete: list[TournamentTrackAssignment] = []
    to_add: list[TournamentTrackAssignment] = []
    roles: dict[int, TournamentRole] = {}
    authorized: set[tuple[int, int]] = set()
    for placement in payload:
        event = get_scoped_or_404(
            db, TournamentEvent, placement.tournament_event_id, tournament_id, "Event"
        )
        membership = get_scoped_or_404(
            db, TournamentMembership, placement.membership_id, tournament_id, "Membership"
        )
        get_scoped_or_404(
            db, TournamentTrack, placement.tournament_track_id, tournament_id, "Track"
        )

        existing = {
            (row.tournament_shift_id, row.role_id): row
            for row in db.query(TournamentTrackAssignment).filter_by(
                membership_id=membership.id,
                tournament_event_id=event.id,
                tournament_track_id=placement.tournament_track_id,
            )
        }
        wanted = dict.fromkeys((cell.tournament_shift_id, cell.role_id) for cell in placement.cells)
        for cell, row in existing.items():
            if cell in wanted:
                kept_ids.append(row.id)
            else:
                to_delete.append(row)

        for shift_id, role_id in wanted:
            if (shift_id, role_id) in existing:
                continue
            if role_id not in roles:
                roles[role_id] = get_scoped_or_404(
                    db, TournamentRole, role_id, tournament_id, "Role"
                )
            shift = validate_shift_on_event(db, event, shift_id, tournament_id)
            track_id = resolve_assignment_track(
                db, shift, placement.tournament_track_id, tournament_id
            )
            if (membership.id, role_id) not in authorized:
                authorize_role_grant(db, tournament, membership, roles[role_id], current_user)
                authorized.add((membership.id, role_id))
            to_add.append(
                TournamentTrackAssignment(
                    tournament_event_id=event.id,
                    membership_id=membership.id,
                    role_id=role_id,
                    tournament_shift_id=shift_id,
                    tournament_track_id=track_id,
                )
            )

    # Per member, so moving someone from one placement to another is one entry.
    removed = places_by_member(to_delete)
    mark_memberships(db, tournament_id, [row_scope(row) for row in to_delete + to_add])
    for row in to_delete:
        db.delete(row)
    db.add_all(to_add)
    _flush_or_conflict(db)
    ids = kept_ids + [row.id for row in to_add]
    added = places_by_member(to_add)
    for membership_id in removed | added:
        log_assignment(
            db,
            tournament_id,
            current_user,
            get_scoped_or_404(db, TournamentMembership, membership_id, tournament_id, "Membership"),
            removed=removed.get(membership_id, []),
            added=added.get(membership_id, []),
        )
    db.commit()

    rows = (
        _with_relations(db.query(TournamentTrackAssignment))
        .filter(TournamentTrackAssignment.id.in_(ids))
        .order_by(TournamentTrackAssignment.id)
        .all()
    )
    return [AssignmentRead.from_row(row) for row in rows]


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/assignments/{assignment_id}/ — manage_members
#
# `tournament_shift_id` is nullable *and* optional, which are different things:
# omitting it leaves the shift alone, sending an explicit null clears it. The
# type can't express that, so this reads model_fields_set — the only way to
# tell "don't touch" from "unset it" on a nullable field.
# ---------------------------------------------------------------------------
@router.patch("/{assignment_id}/", response_model=AssignmentRead)
def update_assignment(
    tournament_id: int,
    assignment_id: int,
    payload: AssignmentUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    assignment = _scoped_assignment(db, assignment_id, tournament_id)
    scope_before = row_scope(assignment)
    place_before = audit_place(assignment)

    if payload.role_id is not None:
        role = get_scoped_or_404(db, TournamentRole, payload.role_id, tournament_id, "Role")
        authorize_role_grant(db, tournament, assignment.membership, role, current_user)
        assignment.role_id = role.id

    if "tournament_shift_id" in payload.model_fields_set:
        # _scoped_assignment inner-joins the event, so this is never None.
        assert assignment.tournament_event is not None
        shift = validate_shift_on_event(
            db,
            assignment.tournament_event,
            payload.tournament_shift_id,
            tournament_id,
        )
        # Pinning to a shift takes that shift's track. Unpinning keeps the
        # track the row already had unless the caller names another — "still
        # Day 1, no particular shift" is a real state, and it is exactly what
        # detach_shifts_from_assignments leaves behind when a shift drops off
        # an event, so the two paths should not disagree.
        if shift is not None or payload.tournament_track_id is not None:
            assignment.tournament_track_id = resolve_assignment_track(
                db,
                shift,
                payload.tournament_track_id,
                tournament_id,
            )
        assignment.tournament_shift_id = payload.tournament_shift_id
    elif payload.tournament_track_id is not None:
        # Re-tracking without touching the shift: only meaningful while there
        # isn't one, since a pinned row's track is its shift's.
        assignment.tournament_track_id = resolve_assignment_track(
            db,
            assignment.tournament_shift,
            payload.tournament_track_id,
            tournament_id,
        )

    _flush_or_conflict(db)
    # Its relationships still hold the old role, shift and track.
    db.expire(assignment)
    log_assignment(
        db,
        tournament_id,
        current_user,
        assignment.membership,
        removed=[place_before],
        added=[audit_place(assignment)],
    )
    mark_memberships(db, tournament_id, [scope_before, row_scope(assignment)])
    db.commit()

    return AssignmentRead.from_row(
        _with_relations(db.query(TournamentTrackAssignment)).filter_by(id=assignment.id).one()
    )


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id}/assignments/{assignment_id}/ — manage_members
#
# Since #83 this can remove the member's role on that track — the row was
# the record that they held it. It only does so when nothing else claims it:
# another event, a zone, or a plain grant row all keep the role alive. A TD
# who wants it kept regardless leaves a grant row on the track.
# ---------------------------------------------------------------------------
@router.delete("/{assignment_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_assignment(
    tournament_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    assignment = _scoped_assignment(db, assignment_id, tournament_id)
    log_assignment(
        db,
        tournament_id,
        current_user,
        assignment.membership,
        removed=[audit_place(assignment)],
        added=[],
    )
    mark_memberships(db, tournament_id, [row_scope(assignment)])
    db.delete(assignment)
    db.commit()


def _scoped_assignment(
    db: Session,
    assignment_id: int,
    tournament_id: int,
) -> TournamentTrackAssignment:
    """get_scoped_or_404 can't be reused here: it scopes on the row's own
    tournament_id column, and an assignment has none — it reaches its
    tournament through the event. Same 404-on-either-miss behaviour, so a
    cross-tournament id is indistinguishable from a missing one."""
    assignment = (
        _with_relations(db.query(TournamentTrackAssignment))
        .join(TournamentEvent, TournamentTrackAssignment.tournament_event_id == TournamentEvent.id)
        .filter(
            TournamentTrackAssignment.id == assignment_id,
            TournamentEvent.tournament_id == tournament_id,
        )
        .first()
    )
    if assignment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assignment not found")
    return assignment
