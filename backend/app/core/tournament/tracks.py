"""
Track lifecycle — the rules that keep a tournament's schedule coherent.

Two invariants drive everything here:

1. **A tournament always has at least one live primary track.** Its dates,
   venue and divisions are derived from those tracks (see Tournament's
   properties), so a tournament with none has no schedule at all.

2. **A track is only removed once nothing TD-authored points at it.**
   References split by who owns them:

   *TD-authored* — shifts and form fields. These block: silently deleting a
   TD's availability question because someone removed a track would destroy
   authored work, and the field would be left naming a track that no longer
   exists.

   *Member data* — track statuses, and (from B3) lunch and event-preference
   rows. These cascade: they only mean anything in the context of the track,
   so a track that's really going away takes them with it.

   So DELETE either removes the track outright or marks it pending
   (`is_archived`), and `purge_pending_tracks` finishes the job later, once
   the TD has repointed or removed the last blocking reference. That's why
   both transitions are audit-logged — the purge happens as a side effect of
   an unrelated edit, with no TD action naming the track.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.form import track_referenced_by_form_field
from app.core.tournament.audit import TRACK_PURGED, log_action
from app.models.models import (
    TournamentBuilding,
    TournamentBuildingTrack,
    TournamentEvent,
    TournamentEventTrack,
    TournamentMembershipTrackStatus,
    TournamentShift,
    TournamentTrack,
    TournamentZone,
)
from app.schemas.tournament.track import TrackVenueUsage


def track_blocking_references(db: Session, tournament_id: int, track_id: int) -> list[str]:
    """Human-readable TD-authored references that keep `track_id` alive.

    Empty means the track can be hard-deleted right now. The strings are
    surfaced straight to the TD in the delete response so they know what to
    repoint.

    Shifts block rather than cascade even though the FK would happily take
    them: a shift carries member availability, and deleting a track is not a
    licence to destroy answers people gave. The TD moves the shifts to another
    track (or deletes them, which has its own availability guard) and the
    track then purges itself."""
    blockers: list[str] = []
    shift_count = db.query(TournamentShift).filter(TournamentShift.track_id == track_id).count()
    if shift_count:
        blockers.append(f"{shift_count} shift(s)")
    event_count = (
        db.query(TournamentEventTrack).filter(TournamentEventTrack.track_id == track_id).count()
    )
    if event_count:
        blockers.append(f"{event_count} event(s)")
    if track_referenced_by_form_field(db, tournament_id, track_id):
        blockers.append("a form field")
    return blockers


def track_event_ids(db: Session, track_id: int) -> set[int]:
    """Every event that runs on this track.

    Reads the explicit bridge, not the track's shifts: a cosmetic track has
    no shifts at all, and Test Writing still has events. This is what an
    event_preference question on a track is allowed to offer."""
    return {
        event_id
        for (event_id,) in db.query(TournamentEventTrack.tournament_event_id).filter(
            TournamentEventTrack.track_id == track_id
        )
    }


def track_member_data_count(db: Session, track_id: int) -> int:
    """How many member rows a hard delete would take with it. Shown before
    the fact so a TD deleting a track knows what it costs."""
    return (
        db.query(TournamentMembershipTrackStatus)
        .filter(TournamentMembershipTrackStatus.track_id == track_id)
        .count()
    )


def track_shift_count(db: Session, track_id: int) -> int:
    """How many shifts sit on a track. Used to refuse clearing its dates back
    to TBD — a shift is bounded by its track's range, and taking the range
    away would leave it bounded by nothing with nothing to re-check it."""
    return db.query(TournamentShift).filter(TournamentShift.track_id == track_id).count()


def _buildings_only_on(db: Session, track_id: int) -> list[int]:
    other_day = (
        db.query(TournamentBuildingTrack.building_id)
        .filter(TournamentBuildingTrack.track_id != track_id)
        .scalar_subquery()
    )
    return [
        building_id
        for (building_id,) in db.query(TournamentBuildingTrack.building_id).filter(
            TournamentBuildingTrack.track_id == track_id,
            TournamentBuildingTrack.building_id.not_in(other_day),
        )
    ]


def _placements_with_rooms(db: Session, track_id: int):
    return db.query(TournamentEventTrack).filter(
        TournamentEventTrack.track_id == track_id, TournamentEventTrack.rooms.any()
    )


def track_venue_usage(db: Session, track_id: int) -> TrackVenueUsage:
    return TrackVenueUsage(
        buildings=db.query(TournamentBuildingTrack)
        .filter(TournamentBuildingTrack.track_id == track_id)
        .count(),
        buildings_deleted=len(_buildings_only_on(db, track_id)),
        placed_events=_placements_with_rooms(db, track_id).count(),
        zones=db.query(TournamentZone).filter(TournamentZone.track_id == track_id).count(),
    )


def clear_track_venue(db: Session, track_id: int) -> None:
    """Delete the track's zones, unplace its events from their rooms, and take
    it off every building, deleting buildings on no other day. Flushes but
    doesn't commit."""
    # Zone rules reference the building tags, so the zones go first.
    for zone in db.query(TournamentZone).filter(TournamentZone.track_id == track_id):
        db.delete(zone)
    for placement in _placements_with_rooms(db, track_id):
        placement.rooms = []
        placement.floor = None
    only_here = _buildings_only_on(db, track_id)
    for building in db.query(TournamentBuilding).filter(TournamentBuilding.id.in_(only_here)):
        db.delete(building)
    db.flush()
    db.query(TournamentBuildingTrack).filter(TournamentBuildingTrack.track_id == track_id).delete(
        synchronize_session=False
    )


def live_primary_track_count(
    db: Session, tournament_id: int, *, excluding_id: int | None = None
) -> int:
    query = db.query(TournamentTrack).filter(
        TournamentTrack.tournament_id == tournament_id,
        TournamentTrack.is_primary.is_(True),
        TournamentTrack.is_archived.is_(False),
    )
    if excluding_id is not None:
        query = query.filter(TournamentTrack.id != excluding_id)
    return query.count()


def purge_pending_tracks(db: Session, tournament_id: int, actor_id: int) -> list[int]:
    """Hard-delete every pending track nothing TD-authored points at any more.

    Called after any write that could have cleared the last reference — a
    shift moving to another track, a form field being re-bound or archived.
    Does not commit; the caller's own commit carries it, so a failed edit
    can't purge a track as a side effect. Returns the purged track ids."""
    pending = (
        db.query(TournamentTrack)
        .filter(
            TournamentTrack.tournament_id == tournament_id,
            TournamentTrack.is_archived.is_(True),
        )
        .all()
    )

    purged: list[int] = []
    for track in pending:
        if track_blocking_references(db, tournament_id, track.id):
            continue
        log_action(
            db,
            tournament_id,
            actor_id,
            TRACK_PURGED,
            target_type="track",
            target_id=track.id,
            extra_data={
                "name": track.name,
                "member_rows_deleted": track_member_data_count(db, track.id),
            },
        )
        db.delete(track)
        purged.append(track.id)

    return purged


def sole_track_name(tournament) -> str:
    """What a single-track tournament's track is called: the short name where
    the TD set one, else the full name — the same preference the header and
    the new-tournament form use."""
    return (tournament.short_name or "").strip() or tournament.name


def sole_live_track(db: Session, tournament_id: int) -> TournamentTrack | None:
    """The tournament's one live track, or None when it has several."""
    live = (
        db.query(TournamentTrack)
        .filter(
            TournamentTrack.tournament_id == tournament_id, TournamentTrack.is_archived.is_(False)
        )
        .limit(2)
        .all()
    )
    return live[0] if len(live) == 1 else None


def attach_trackless_events(db: Session, tournament_id: int) -> int | None:
    """Puts every event on no track onto a single-track tournament's one track.

    That tournament's UI has no track controls, so an event left on no track
    there (say, its only track was deleted) could never be placed or staffed.
    Returns that track's id if any event moved onto it. Does not commit."""
    track = sole_live_track(db, tournament_id)
    if track is None:
        return None
    trackless = db.query(TournamentEvent.id).filter(
        TournamentEvent.tournament_id == tournament_id, ~TournamentEvent.track_details.any()
    )
    event_ids = [event_id for (event_id,) in trackless]
    for event_id in event_ids:
        db.add(TournamentEventTrack(tournament_event_id=event_id, track_id=track.id))
    return track.id if event_ids else None


def sync_sole_track_name(db: Session, tournament) -> None:
    """Names a simple tournament's one track after the tournament.

    A tournament with exactly one live track shows no Tracks list, so the
    track's name is never the TD's to choose — it is the tournament's, and
    stays so through renames, short-name changes and deletes down to one.
    Called after each of those writes. Does not commit.

    The name is unique per tournament, pending-delete tracks included; if one
    of those holds it, the sole track keeps its name until that one is purged.
    """
    track = sole_live_track(db, tournament.id)
    if track is None:
        return
    name = sole_track_name(tournament)
    if track.name == name:
        return
    taken = (
        db.query(TournamentTrack.id)
        .filter(
            TournamentTrack.tournament_id == tournament.id,
            TournamentTrack.name == name,
            TournamentTrack.id != track.id,
        )
        .first()
    )
    if taken is None:
        track.name = name
