from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.discord.marks import mark_event_staff, mark_memberships, mark_servers, row_scope
from app.core.field_selection import validate_requested
from app.core.form import remove_event_from_options
from app.core.tournament import get_scoped_or_404, get_tournament, require_not_archived
from app.core.tournament.assignments import detach_shifts_from_assignments
from app.core.tournament.audit import (
    EVENT_CREATED,
    EVENT_DELETED,
    EVENT_UPDATED,
    changed_fields,
    log_action,
)
from app.core.tournament.event_fields import dump_exclude, field_selection, loader_options
from app.core.tournament.permissions import (
    MANAGE_EVENTS,
    MANAGE_MEMBERS,
    require_catalog_read,
    require_permission,
)
from app.core.tournament.shifts import lock_events, require_no_overlap
from app.core.tournament.tracks import sole_live_track
from app.db.session import get_db
from app.models.models import (
    SEASON_FIELDS,
    Event,
    SeasonEvent,
    TournamentBuilding,
    TournamentEvent,
    TournamentEventStaffingNeed,
    TournamentEventTrack,
    TournamentRole,
    TournamentRoom,
    TournamentShift,
    TournamentTrack,
    TournamentTrackAssignment,
    User,
)
from app.schemas.tournament.building import sorted_rooms
from app.schemas.tournament.event import (
    EventCreate,
    EventLoadDefaultsResponse,
    EventLoadDefaultsSkipped,
    EventMemberRead,
    EventRead,
    EventStaffingNeed,
    EventTrackDetail,
    EventUpdate,
)

router = APIRouter(prefix="/tournaments/{tournament_id}/events", tags=["tournaments"])


def _validate_division(division: str | None, tournament) -> None:
    """A set division must be one of the divisions the tournament itself
    supports. SeasonEvent plays no role here — it's independent of what's
    "suggested" for the tournament."""
    if division is not None and division not in (tournament.division or []):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"division must be one of the tournament's divisions: {tournament.division}",
        )


def _season_event(
    db: Session, tournament, event_id: int | None, division: str | None
) -> SeasonEvent | None:
    if event_id is None or division is None or tournament.season_year is None:
        return None
    return (
        db.query(SeasonEvent)
        .filter(
            SeasonEvent.event_id == event_id,
            SeasonEvent.division == division,
            SeasonEvent.year == tournament.season_year,
        )
        .first()
    )


# No date-bounds check: an event has no times of its own, and each of its
# shifts is already bounded by its track's dates.


def _apply_shifts_and_tracks(
    db: Session,
    event: TournamentEvent,
    tournament_id: int,
    shift_ids: list[int] | None,
    track_details: list[EventTrackDetail] | None,
) -> None:
    """Writes an event's shift and track sets, whole-set.

    Both are properties of the event rather than sub-resources: there is no
    per-link lifecycle to manage, so a caller sets the list it wants and the
    difference is applied for it.

    Setting shifts *adds* their tracks — an event scheduled on Day 1 plainly
    runs on Day 1. Removing a shift never removes a track: a TD reshuffling a
    schedule shouldn't silently lose track membership, and an event can
    legitimately belong to a track it has no shifts on at all (Test Writing
    has no shifts to give it). A track arriving that way starts unplaced;
    only an explicit track_details entry sets a location.
    """
    if shift_ids is not None:
        lock_events(db, [event.id])
        shifts = (
            (
                db.query(TournamentShift)
                .filter(
                    TournamentShift.tournament_id == tournament_id,
                    TournamentShift.id.in_(shift_ids),
                )
                .all()
            )
            if shift_ids
            else []
        )
        missing = set(shift_ids) - {s.id for s in shifts}
        if missing:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unknown shift {sorted(missing)[0]}",
            )
        require_no_overlap(shifts)
        # Assignments that named a shift being dropped are unpinned, not
        # deleted — see detach_shifts_from_assignments. Done before the set is
        # replaced, while the outgoing ids are still readable.
        detach_shifts_from_assignments(
            db,
            event.id,
            {s.id for s in event.shifts} - {s.id for s in shifts},
        )
        event.shifts = shifts

    if track_details is None and shift_ids is None:
        return

    # None as a value means "this track stays, leave its location alone" —
    # which is what a track inherited from a shift, or one already held on an
    # untouched PATCH, should get.
    wanted: dict[int, EventTrackDetail | None] = {}
    rooms_by_id: dict[int, TournamentRoom] = {}

    if track_details is not None:
        wanted = {detail.track_id: detail for detail in track_details}
        if len(wanted) != len(track_details):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="track_details must not name the same track twice",
            )
        _validate_tracks(db, event, tournament_id, list(wanted))
        rooms_by_id = _resolve_rooms(db, tournament_id, track_details)
        _validate_need_roles(db, tournament_id, track_details)
    else:
        wanted = {detail.track_id: None for detail in event.track_details}

    # Every attached shift keeps its track linked, whatever the payload says:
    # drop the shift first to drop its track.
    for shift in event.shifts:
        wanted.setdefault(shift.track_id, None)

    existing = {detail.track_id: detail for detail in event.track_details}

    # Existing link rows are kept rather than rebuilt, so a track the payload
    # didn't mention keeps its location.
    for track_id, row in existing.items():
        if track_id not in wanted:
            event.track_details.remove(row)

    for track_id in sorted(wanted):
        detail = wanted[track_id]
        row = existing.get(track_id)
        if row is None:
            row = TournamentEventTrack(track_id=track_id)
            event.track_details.append(row)
        if detail is not None:
            row.rooms = [rooms_by_id[room_id] for room_id in detail.room_ids]
            # A floor with no room to be on is not a location.
            row.floor = detail.floor if row.rooms else None
            _set_needs(row, detail.needs)
            row.over_18_needed = detail.over_18_needed
            row.over_21_needed = detail.over_21_needed


def _keep_on_sole_track(db: Session, event: TournamentEvent, tournament_id: int) -> None:
    """A single-track tournament's UI has no track controls, so an event left on no track there
    could never be placed or staffed: it goes on the one track instead."""
    if event.track_details:
        return
    track = sole_live_track(db, tournament_id)
    if track is not None:
        event.track_details.append(TournamentEventTrack(track_id=track.id))


def _validate_tracks(
    db: Session,
    event: TournamentEvent,
    tournament_id: int,
    track_ids: list[int],
) -> None:
    """Every named track exists in this tournament, and no *new* link points
    at one pending deletion."""
    tracks = (
        (
            db.query(TournamentTrack)
            .filter(
                TournamentTrack.tournament_id == tournament_id,
                TournamentTrack.id.in_(track_ids),
            )
            .all()
        )
        if track_ids
        else []
    )

    missing = set(track_ids) - {t.id for t in tracks}
    if missing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown track {sorted(missing)[0]}",
        )

    # Keeping a pending-delete link is allowed — that is what a round-trip
    # does, and dropping it silently would unblock a purge the TD hasn't
    # asked for. Adding a *new* one isn't: the track is on its way out.
    held = {detail.track_id for detail in event.track_details}
    newly_archived = sorted(t.id for t in tracks if t.is_archived and t.id not in held)
    if newly_archived:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Track {newly_archived[0]} is pending deletion; restore it first",
        )


def _resolve_rooms(
    db: Session,
    tournament_id: int,
    details: list[EventTrackDetail],
) -> dict[int, TournamentRoom]:
    """The named rooms by id, or a 422 naming what's wrong: a room that isn't
    in this tournament, rooms in two buildings for one track, or a building
    that isn't on the track."""
    wanted = {room_id for detail in details for room_id in detail.room_ids}
    if not wanted:
        return {}
    rooms = {
        room.id: room
        for room in db.query(TournamentRoom)
        .join(TournamentBuilding, TournamentBuilding.id == TournamentRoom.building_id)
        .options(selectinload(TournamentRoom.building).selectinload(TournamentBuilding.tracks))
        .filter(TournamentRoom.id.in_(wanted), TournamentBuilding.tournament_id == tournament_id)
    }
    for detail in details:
        missing = [room_id for room_id in detail.room_ids if room_id not in rooms]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unknown room {missing[0]}",
            )
        buildings = {rooms[room_id].building for room_id in detail.room_ids}
        if len(buildings) > 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"An event's rooms on track {detail.track_id} must be in one building",
            )
        for building in buildings:
            if detail.track_id not in {track.id for track in building.tracks}:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=(
                        f"{building.name} is not available on track {detail.track_id}; "
                        f"tag it with that track first"
                    ),
                )
    return rooms


def _set_needs(row: TournamentEventTrack, needs: list[EventStaffingNeed]) -> None:
    """Replace this link's staffing needs, reusing the row for a role that
    stays so a count edit is an update rather than a delete and an insert."""
    wanted = {need.role_id: need.count for need in needs}
    existing = {need.role_id: need for need in row.needs}

    for role_id, need in existing.items():
        if role_id not in wanted:
            row.needs.remove(need)
    for role_id, count in wanted.items():
        need = existing.get(role_id)
        if need is None:
            row.needs.append(TournamentEventStaffingNeed(role_id=role_id, count=count))
        else:
            need.count = count


def _validate_need_roles(
    db: Session,
    tournament_id: int,
    details: list[EventTrackDetail],
) -> None:
    """Every role named by a need belongs to this tournament.

    The role FK alone would accept another tournament's role — it points at
    tournament_roles with no tournament scoping — so unlike the building rule
    this is the *only* thing enforcing it, not a friendlier version of a
    database check.
    """
    role_ids = {need.role_id for detail in details for need in detail.needs}
    if not role_ids:
        return

    found = {
        row_id
        for (row_id,) in db.query(TournamentRole.id).filter(
            TournamentRole.tournament_id == tournament_id,
            TournamentRole.id.in_(role_ids),
        )
    }
    missing = sorted(role_ids - found)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown role {missing[0]}",
        )


def _audit_fields(event: TournamentEvent) -> tuple[dict, dict[str, dict]]:
    """The event's editable fields as an audit entry records them, with names for ids, and the
    same for each track it runs on, by track name. The event must be flushed."""
    fields = {
        "name": event.display_name,
        "division": event.division,
        "event_type": event.event_type,
        "format": event.format,
        "has_impound": event.has_impound,
        "has_self_schedule": event.has_self_schedule,
        "catalog_event": event.event.name if event.event else None,
        "tracks": sorted(detail.track.name for detail in event.track_details),
        "shifts": [{"label": shift.label, "track": shift.track.name} for shift in event.shifts],
    }
    by_track = {
        detail.track.name: {
            "building": detail.building.name if detail.building else None,
            "rooms": [room.name for room in sorted_rooms(detail.rooms)],
            "floor": detail.floor,
            "needs": sorted(f"{need.count} {need.role.label}" for need in detail.needs),
            "over_18_needed": detail.over_18_needed,
            "over_21_needed": detail.over_21_needed,
        }
        for detail in event.track_details
    }
    return fields, by_track


# What an event has on a track it isn't on, or was only just added to.
_UNPLACED = {"rooms": [], "needs": []}


def _log_event(
    db: Session, tournament_id: int, actor: User, action: str, event: TournamentEvent, **extra
) -> None:
    log_action(
        db,
        tournament_id,
        actor.id,
        action,
        target_type="event",
        target_id=event.id,
        extra_data={"name": event.display_name, "division": event.division, **extra},
    )


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/events/ — manage_events, or any member
# with ?public=true
#
# The one catalog whose two audiences get different shapes: the member view
# is EventMemberRead, which drops the room assignment and staffing numbers.
# That's why there's no static response_model here — FastAPI resolves one per
# route, and returning the models directly still serializes correctly; the
# cost is a looser OpenAPI schema for this route.
#
# `public` and `fields` are different axes and both apply: `public` picks the
# audience (which shape), `fields` narrows within the staff shape (how much of
# it). A member read is already minimal, so `fields` is ignored there rather
# than given a second meaning.
# ---------------------------------------------------------------------------
@router.get("/", response_model=None)
def list_events(
    tournament_id: int,
    public: bool = Query(False),
    requested: frozenset[str] | None = Depends(field_selection),
    db: Session = Depends(get_db),
    # MANAGE_MEMBERS too: exports filter by event, and the export gate is the
    # roster's. Mirrors GET /assignments/. Event writes stay MANAGE_EVENTS.
    current_user: User = Depends(require_catalog_read(MANAGE_EVENTS, MANAGE_MEMBERS)),
) -> list[EventRead] | list[EventMemberRead] | list[dict]:
    """List all events for a tournament, ordered by division then name."""
    get_tournament(tournament_id, db)

    query = db.query(TournamentEvent)
    if public:
        query = query.options(joinedload(TournamentEvent.event))
        # Shifts without the hop to their events: the member shape has no event_count.
        query = query.options(selectinload(TournamentEvent.shifts))
    else:
        query = query.options(
            *Event.load_related_events(joinedload(TournamentEvent.event)),
            *loader_options(requested),
        )
    events = (
        query.filter(TournamentEvent.tournament_id == tournament_id)
        .order_by(TournamentEvent.division, TournamentEvent.name)
        .all()
    )
    if public:
        return [EventMemberRead.from_row(event) for event in events]
    return _dump(events, requested)


def _dump(events: list[TournamentEvent], requested: frozenset[str] | None):
    """Serialize the staff shape, reading and returning only the requested
    groups. Plain dicts when narrowing: an unrequested group must be absent
    from the JSON, and a model always carries every declared field."""
    exclude = dump_exclude(requested)
    reads = [validate_requested(EventRead, event, exclude) for event in events]
    if exclude is None:
        return reads
    return [read.model_dump(exclude=exclude) for read in reads]


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/events/{event_id} — manage_events
# ---------------------------------------------------------------------------
@router.get("/{event_id}/", response_model=None)
def get_event(
    tournament_id: int,
    event_id: int,
    requested: frozenset[str] | None = Depends(field_selection),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    event = get_scoped_or_404(
        db,
        TournamentEvent,
        event_id,
        tournament_id,
        "Event",
        *Event.load_related_events(joinedload(TournamentEvent.event)),
        *loader_options(requested),
    )
    return _dump([event], requested)[0]


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/events/ — manage_events
# ---------------------------------------------------------------------------
@router.post("/", response_model=EventRead, status_code=status.HTTP_201_CREATED)
def create_event(
    tournament_id: int,
    payload: EventCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    if payload.tournament_id != tournament_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="tournament_id in body does not match URL",
        )

    _validate_division(payload.division, tournament)

    data = payload.model_dump()
    season_event = _season_event(db, tournament, payload.event_id, payload.division)
    if season_event is not None:
        for field in SEASON_FIELDS:
            if field not in payload.model_fields_set:
                data[field] = getattr(season_event, field)
    shift_ids = data.pop("shift_ids")
    # From the payload, not the dump: model_dump would hand back plain dicts,
    # and the link writer works in EventTrackDetail.
    data.pop("track_details")
    event = TournamentEvent(**data)
    db.add(event)
    try:
        # A duplicate catalog event fails at the first flush, which may come before the commit.
        _apply_shifts_and_tracks(db, event, tournament_id, shift_ids, payload.track_details)
        _keep_on_sole_track(db, event, tournament_id)
        if event.track_details:
            mark_servers(db, tournament_id, "structure")
        db.flush()
        _log_event(db, tournament_id, current_user, EVENT_CREATED, event, source="manual")
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This catalog event already exists in this tournament for this division",
        ) from None
    db.refresh(event)
    return event


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/events/{event_id} — manage_events
# ---------------------------------------------------------------------------
@router.patch("/{event_id}/", response_model=EventRead)
def update_event(
    tournament_id: int,
    event_id: int,
    payload: EventUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    event = get_scoped_or_404(db, TournamentEvent, event_id, tournament_id, "Event")
    before, before_by_track = _audit_fields(event)
    # Read before any change: dropping a track cascades its assignments on flush.
    tracks_before = {detail.track_id for detail in event.track_details}
    staff_before = [
        row_scope(row)
        for row in db.query(TournamentTrackAssignment).filter(
            TournamentTrackAssignment.tournament_event_id == event.id
        )
    ]

    update_data = payload.model_dump(exclude_unset=True)
    if "division" in update_data:
        _validate_division(update_data["division"], tournament)

    shift_ids = update_data.pop("shift_ids", None)
    update_data.pop("track_details", None)
    for field, value in update_data.items():
        setattr(event, field, value)
    try:
        # A duplicate catalog event fails at the first flush, which may come before the commit.
        # payload.track_details rather than the dumped copy — see create. None
        # still means "not sent", which model_dump(exclude_unset) can't express
        # once the value has become a list of dicts.
        _apply_shifts_and_tracks(db, event, tournament_id, shift_ids, payload.track_details)
        _keep_on_sole_track(db, event, tournament_id)

        if event.name is None and event.event_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Cannot clear both name and event_id — at least one must be set",
            )

        tracks_after = {detail.track_id for detail in event.track_details}
        relaid = any(field in update_data for field in ("name", "division", "event_id", "format"))
        dropped = tracks_before - tracks_after
        if dropped:
            remove_event_from_options(db, tournament_id, event.id, dropped)
        # Member marks before structure marks, as every writer takes them, so two can't deadlock.
        mark_memberships(db, tournament_id, [s for s in staff_before if s[1] in dropped])
        # Shifts can add tracks too, so compare the sets rather than check for track_details.
        if relaid or payload.track_details is not None or tracks_after != tracks_before:
            mark_servers(db, tournament_id, "structure")
        db.flush()
        # Still the old catalog event when event_id changed.
        db.expire(event, ["event"])
        after, after_by_track = _audit_fields(event)
        changes = changed_fields(before, after)
        for track_name, fields in after_by_track.items():
            changes += [
                {**change, "track": track_name}
                for change in changed_fields(before_by_track.get(track_name, _UNPLACED), fields)
            ]
        if changes:
            _log_event(db, tournament_id, current_user, EVENT_UPDATED, event, changes=changes)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This catalog event already exists in this tournament for this division",
        ) from None
    db.refresh(event)
    return event


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id}/events/{event_id} — manage_events
# ---------------------------------------------------------------------------
@router.delete("/{event_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(
    tournament_id: int,
    event_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    event = get_scoped_or_404(db, TournamentEvent, event_id, tournament_id, "Event")
    # Before the cascade removes the rows that say who staffed it.
    mark_event_staff(db, tournament_id, event.id)
    mark_servers(db, tournament_id, "structure")
    remove_event_from_options(db, tournament_id, event.id)
    _log_event(db, tournament_id, current_user, EVENT_DELETED, event)
    db.delete(event)
    db.commit()


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/events/load-defaults/ — manage_events
# Bulk-creates TournamentEvent rows from every active SeasonEvent in the
# tournament's season whose division the tournament supports.
# ---------------------------------------------------------------------------
@router.post(
    "/load-defaults/", response_model=EventLoadDefaultsResponse, status_code=status.HTTP_201_CREATED
)
def load_default_events(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_EVENTS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)
    if tournament.season_year is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Set the tournament's dates first. Its season decides which events load.",
        )

    active_season_events = (
        db.query(SeasonEvent)
        .options(*Event.load_related_events(joinedload(SeasonEvent.event)))
        .filter(
            SeasonEvent.year == tournament.season_year,
            SeasonEvent.is_active.is_(True),
            SeasonEvent.division.in_(tournament.division or []),
        )
        .all()
    )

    existing_pairs = {
        (te.event_id, te.division)
        for te in db.query(TournamentEvent).filter(
            TournamentEvent.tournament_id == tournament_id,
            TournamentEvent.event_id.isnot(None),
        )
    }

    created: list[TournamentEvent] = []
    skipped: list[EventLoadDefaultsSkipped] = []
    seen_pairs: set[tuple[int, str]] = set()
    # A single-track tournament has no track controls to add one later.
    sole_track = sole_live_track(db, tournament_id)

    for season_event in active_season_events:
        key = (season_event.event_id, season_event.division)
        if key in existing_pairs or key in seen_pairs:
            skipped.append(
                EventLoadDefaultsSkipped(
                    event_id=season_event.event_id,
                    division=season_event.division,
                    name=season_event.event.name,
                )
            )
            continue
        seen_pairs.add(key)

        event = TournamentEvent(
            tournament_id=tournament_id,
            event_id=season_event.event_id,
            division=season_event.division,
            name=season_event.event.name,
            **{field: getattr(season_event, field) for field in SEASON_FIELDS},
        )
        if sole_track is not None:
            event.track_details.append(TournamentEventTrack(track_id=sole_track.id))
        db.add(event)
        created.append(event)

    if sole_track is not None and created:
        mark_servers(db, tournament_id, "structure", track_id=sole_track.id)
    db.flush()
    for event in created:
        _log_event(db, tournament_id, current_user, EVENT_CREATED, event, source="season")
    db.commit()
    for event in created:
        db.refresh(event)

    return EventLoadDefaultsResponse(created=created, skipped=skipped)
