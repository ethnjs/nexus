"""Tests for event staffing, stored as rows of TournamentTrackAssignment.

These are database-constraint tests, not route tests — the routes land in a
later step. What they cover is the part of the design that lives in the schema
rather than in code: the two partial unique indexes, and the composite FK that
keeps an assignment's membership_id and membership_role_id from disagreeing.
"""

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.user_emails import new_user
from app.models.models import (
    AuditLogEntry,
    TournamentEvent,
    TournamentEventShift,
    TournamentEventTrack,
    TournamentMembership,
    TournamentRole,
    TournamentShift,
    TournamentTrack,
    TournamentTrackAssignment,
)
from app.schemas.tournament.assignment import AssignmentRead
from tests.conftest import grant_role, login, primary_track_id


def _make_event(db, tournament, name="Boomilever", track_id=None):
    """An event on a track. The link is not optional decoration: an assignment
    names an event *and* a track, and its composite FK requires that pair to
    exist, so an event with no link cannot be staffed at all."""
    event = TournamentEvent(tournament_id=tournament.id, name=name, division="C")
    db.add(event)
    db.flush()
    db.add(
        TournamentEventTrack(
            tournament_event_id=event.id,
            track_id=track_id if track_id is not None else primary_track_id(db, tournament.id),
        )
    )
    db.commit()
    return event


def _make_shift(db, tournament, label="Shift 1", hour=8):
    """A shift on the tournament's primary track. Shifts only ever hang off a
    primary track — a cosmetic one has no dates for a time range to sit in."""
    start = datetime.combine(date.today(), time(hour), tzinfo=UTC)
    shift = TournamentShift(
        tournament_id=tournament.id,
        track_id=primary_track_id(db, tournament.id),
        label=label,
        start=start,
        end=start + timedelta(hours=4),
    )
    db.add(shift)
    db.commit()
    return shift


def _attach_shift(db, event, shift):
    """The bridge row that makes a shift one of this event's — without it the
    route refuses to pin an assignment to it.

    Also links the shift's track if it isn't already, mirroring what the events
    route does on a write: an event holding a shift plainly runs on that day,
    and an assignment pinned to the shift needs the pair to exist.
    """
    db.add(
        TournamentEventShift(
            tournament_event_id=event.id,
            tournament_shift_id=shift.id,
        )
    )
    exists = (
        db.query(TournamentEventTrack)
        .filter_by(
            tournament_event_id=event.id,
            track_id=shift.track_id,
        )
        .first()
    )
    if exists is None:
        db.add(
            TournamentEventTrack(
                tournament_event_id=event.id,
                track_id=shift.track_id,
            )
        )
    db.commit()


def _staffing_rows(db):
    """Event staffing only. The same table holds plain role grants and zone
    coverage since #83, and neither is an assignment for these tests'
    purposes."""
    return db.query(TournamentTrackAssignment).filter(
        TournamentTrackAssignment.tournament_event_id.isnot(None)
    )


def _staffing_count(db) -> int:
    return _staffing_rows(db).count()


def _other_track_id(db, tournament) -> int:
    """A track the fixture events do not run on, for proving the composite FK
    rejects a row whose event and track disagree."""
    track = TournamentTrack(tournament_id=tournament.id, name="Unused", is_primary=False)
    db.add(track)
    db.flush()
    return track.id


def _membership_role(db, tournament, user, role_label="Test Writer"):
    """The (membership, role) pair an assignment names.

    There is no join row to fetch any more — since #83 an assignment carries
    membership_id and role_id directly — so this grants the role and hands
    back the two ids the fixtures below need.
    """
    membership = grant_role(db, tournament, user, role_label)
    role = (
        db.query(TournamentRole)
        .filter(
            TournamentRole.tournament_id == tournament.id,
            TournamentRole.label == role_label,
        )
        .one()
    )
    return SimpleNamespace(membership_id=membership.id, role_id=role.id, id=role.id)


def _assign(db, event, membership_role, shift=None, track_id=None):
    """Every row names a track now. A pinned one takes its shift's, which is
    what the composite FK requires; an unpinned one falls back to the
    tournament's primary track, since these fixtures have no cosmetic one."""
    tournament_id = event.tournament_id
    row = TournamentTrackAssignment(
        tournament_event_id=event.id,
        membership_id=membership_role.membership_id,
        role_id=membership_role.role_id,
        tournament_shift_id=shift.id if shift else None,
        tournament_track_id=(
            shift.track_id if shift else (track_id or primary_track_id(db, tournament_id))
        ),
    )
    db.add(row)
    return row


class TestUniqueness:
    """The reason uniqueness is two partial indexes rather than one constraint:
    Postgres treats NULLs as distinct, so a plain UniqueConstraint over a
    nullable shift column would silently permit unlimited duplicates on a
    shiftless event."""

    def test_duplicate_with_shift_is_rejected(self, db, td_tournament, other_user):
        event = _make_event(db, td_tournament)
        shift = _make_shift(db, td_tournament)
        mr = _membership_role(db, td_tournament, other_user)

        _assign(db, event, mr, shift)
        db.commit()

        _assign(db, event, mr, shift)
        with pytest.raises(IntegrityError):
            db.commit()

    def test_duplicate_without_shift_is_rejected(self, db, td_tournament, other_user):
        """The case a plain UniqueConstraint would have let through."""
        event = _make_event(db, td_tournament)
        mr = _membership_role(db, td_tournament, other_user)

        _assign(db, event, mr, None)
        db.commit()

        _assign(db, event, mr, None)
        with pytest.raises(IntegrityError):
            db.commit()

    def test_same_member_and_role_on_two_shifts_is_allowed(self, db, td_tournament, other_user):
        event = _make_event(db, td_tournament)
        morning = _make_shift(db, td_tournament, label="Morning", hour=8)
        afternoon = _make_shift(db, td_tournament, label="Afternoon", hour=13)
        mr = _membership_role(db, td_tournament, other_user)

        _assign(db, event, mr, morning)
        _assign(db, event, mr, afternoon)
        db.commit()

        assert _staffing_count(db) == 2

    def test_same_member_in_two_roles_on_one_event_is_allowed(self, db, td_tournament, other_user):
        """Uniqueness is per role, not per member — one person can both write
        and review the same event."""
        event = _make_event(db, td_tournament)
        writer = _membership_role(db, td_tournament, other_user, "Test Writer")
        reviewer = _membership_role(db, td_tournament, other_user, "Test Reviewer")

        _assign(db, event, writer, None)
        _assign(db, event, reviewer, None)
        db.commit()

        assert _staffing_count(db) == 2


class TestCompositeForeignKey:
    def test_membership_id_disagreeing_with_the_role_row_is_rejected(
        self, db, td_tournament, td_user, other_user
    ):
        """Since #83 there is no join row for membership_id to drift from —
        the assignment names the member and the role directly. What the
        composite FK stops now is the row claiming a track its event does not
        run on, and that must fail in the database rather than rely on every
        write path remembering to check."""
        event = _make_event(db, td_tournament)
        theirs = _membership_role(db, td_tournament, other_user)
        someone_else = (
            db.query(TournamentMembership)
            .filter_by(tournament_id=td_tournament.id, user_id=td_user.id)
            .one()
        )

        db.add(
            TournamentTrackAssignment(
                tournament_event_id=event.id,
                membership_id=someone_else.id,
                role_id=theirs.role_id,
                # A track the event does not run on — the composite FK's job now
                # that there is no join row for membership_id to disagree with.
                tournament_track_id=_other_track_id(db, td_tournament),
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


class TestCascades:
    def test_deleting_the_event_removes_its_assignments(self, db, td_tournament, other_user):
        event = _make_event(db, td_tournament)
        mr = _membership_role(db, td_tournament, other_user)
        _assign(db, event, mr, None)
        db.commit()

        db.delete(event)
        db.commit()

        assert _staffing_count(db) == 0

    def test_deleting_the_role_itself_removes_the_staffing(self, db, td_tournament, other_user):
        """Since #83 there is no join row to drop — the staffing row *is* the
        record that the member holds the role. What still cascades is deleting
        the role from the tournament, which takes every row naming it.

        Revoking a role from one member is a different thing and deliberately
        does not do this: the roles route removes their grant row and leaves
        the staffing alone, so nobody is silently pulled off an event."""
        event = _make_event(db, td_tournament)
        mr = _membership_role(db, td_tournament, other_user)
        _assign(db, event, mr, None)
        db.commit()

        role = db.query(TournamentRole).filter_by(id=mr.role_id).one()
        db.delete(role)
        db.commit()

        assert _staffing_count(db) == 0


class TestReadSchema:
    """An assignment is a join, so it reads as the things it joins — nested
    event/member/role/shift objects, every one of them a type that already
    existed. No flattened event_name/first_name/role_label."""

    def test_it_nests_the_event_member_role_and_shift(self, db, td_tournament, other_user):
        event = _make_event(db, td_tournament, name="Anatomy")
        shift = _make_shift(db, td_tournament, label="Morning")
        mr = _membership_role(db, td_tournament, other_user, "Test Writer")
        row = _assign(db, event, mr, shift)
        db.commit()

        read = AssignmentRead.from_row(row)

        assert read.event.name == "Anatomy"
        assert read.event.division == "C"
        assert read.member.user_id == other_user.id
        assert read.member.membership_id == mr.membership_id
        assert (read.member.first_name, read.member.last_name) == (
            other_user.first_name,
            other_user.last_name,
        )
        assert read.role.label == "Test Writer"
        assert read.shift is not None
        assert read.shift.label == "Morning"
        assert read.shift.track_id == primary_track_id(db, td_tournament.id)

    def test_the_member_carries_no_role_list(self, db, td_tournament, other_user):
        """PersonNameRef, not PersonRefResponse: the assignment names its own
        role, and PersonRefResponse's `roles: null` would positively assert
        "holds no membership here", which is false for an assigned member."""
        event = _make_event(db, td_tournament)
        mr = _membership_role(db, td_tournament, other_user)
        row = _assign(db, event, mr, None)
        db.commit()

        assert "roles" not in AssignmentRead.from_row(row).member.model_dump()

    def test_the_nested_shift_omits_event_count(self, db, td_tournament, other_user):
        """TournamentShiftBase, not TournamentShiftRead — event_count drives
        the shift catalog's delete warning and would cost a join per shift
        here to count events nobody asked about."""
        event = _make_event(db, td_tournament)
        shift = _make_shift(db, td_tournament)
        mr = _membership_role(db, td_tournament, other_user)
        row = _assign(db, event, mr, shift)
        db.commit()

        nested = AssignmentRead.from_row(row).shift
        assert nested is not None
        assert "event_count" not in nested.model_dump()

    def test_event_name_resolves_through_the_catalog_row(
        self, db, td_tournament, other_user, event_factory, event_category
    ):
        """A catalog-linked event carries its name on the joined Event row and
        reads back nameless off `.name` — from_row must use display_name."""
        catalog = event_factory(event_category, name="Codebusters")
        event = TournamentEvent(tournament_id=td_tournament.id, event_id=catalog.id, division="C")
        db.add(event)
        db.flush()
        # Built by hand rather than through _make_event, to keep event_id set —
        # but it still needs the track link any staffed event has.
        db.add(
            TournamentEventTrack(
                tournament_event_id=event.id,
                track_id=primary_track_id(db, td_tournament.id),
            )
        )
        db.commit()

        mr = _membership_role(db, td_tournament, other_user)
        row = _assign(db, event, mr, None)
        db.commit()

        assert AssignmentRead.from_row(row).event.name == "Codebusters"

    def test_shift_is_null_not_omitted_when_the_assignment_has_none(
        self, db, td_tournament, other_user
    ):
        """Null means "no shift" — a real answer, distinct from a field the
        caller didn't ask for, which `fields` expresses by absence instead."""
        event = _make_event(db, td_tournament)
        mr = _membership_role(db, td_tournament, other_user)
        row = _assign(db, event, mr, None)
        db.commit()

        read = AssignmentRead.from_row(row)
        assert read.shift is None
        assert "shift" in read.model_dump()


class TestShiftDetach:
    """Decision 4: a shift leaving an event unpins the assignments that named
    it. Nothing at the schema level does this — the FK is to the shift, which
    still exists — so without the route step those assignments keep naming a
    time the event no longer runs, and read as real staffing."""

    def _event_with_shift(self, client, db, tournament, user):
        event = _make_event(db, tournament)
        shift = _make_shift(db, tournament, label="Morning")
        db.add(
            TournamentEventShift(
                tournament_event_id=event.id,
                tournament_shift_id=shift.id,
            )
        )
        db.commit()
        mr = _membership_role(db, tournament, user)
        assignment = _assign(db, event, mr, shift)
        db.commit()
        return event, shift, assignment

    def test_dropping_the_shift_from_the_event_unpins_the_assignment(
        self, client, db, td_user, td_tournament, other_user
    ):
        login(client, "td@test.com", "tdpass")
        event, _, assignment = self._event_with_shift(client, db, td_tournament, other_user)

        response = client.patch(
            f"/tournaments/{td_tournament.id}/events/{event.id}/",
            json={"shift_ids": []},
        )

        assert response.status_code == 200
        db.refresh(assignment)
        assert assignment.tournament_shift_id is None

    def test_the_assignment_itself_survives(self, client, db, td_user, td_tournament, other_user):
        """A TD reshuffling a schedule is not saying the person is off the
        event — losing staffing silently during a schedule edit is the kind of
        thing nobody notices until the day."""
        login(client, "td@test.com", "tdpass")
        event, _, _ = self._event_with_shift(client, db, td_tournament, other_user)

        client.patch(
            f"/tournaments/{td_tournament.id}/events/{event.id}/",
            json={"shift_ids": []},
        )

        assert _staffing_count(db) == 1

    def test_a_shift_that_stays_is_left_alone(self, client, db, td_user, td_tournament, other_user):
        """Only the outgoing shifts are unpinned — replacing the set must not
        clear assignments on shifts that survived the edit."""
        login(client, "td@test.com", "tdpass")
        event, kept, assignment = self._event_with_shift(client, db, td_tournament, other_user)
        added = _make_shift(db, td_tournament, label="Afternoon", hour=13)

        response = client.patch(
            f"/tournaments/{td_tournament.id}/events/{event.id}/",
            json={"shift_ids": [kept.id, added.id]},
        )

        assert response.status_code == 200
        db.refresh(assignment)
        assert assignment.tournament_shift_id == kept.id


# ---------------------------------------------------------------------------
# Route tests — /tournaments/{tournament_id}/assignments/
# ---------------------------------------------------------------------------
def _role_id(db, tournament, label):
    return db.query(TournamentRole).filter_by(tournament_id=tournament.id, label=label).one().id


def _membership_id(db, tournament, user):
    return (
        db.query(TournamentMembership)
        .filter_by(tournament_id=tournament.id, user_id=user.id)
        .one()
        .id
    )


def _post(client, db, tournament, **body):
    """An unpinned assignment has to name its track (a shift names its own),
    so this fills in the primary one for the cases that only care about the
    member and the role."""
    if body.get("tournament_shift_id") is None and "tournament_track_id" not in body:
        body["tournament_track_id"] = primary_track_id(db, tournament.id)
    return client.post(f"/tournaments/{tournament.id}/assignments/", json=body)


class TestTrack:
    """Which track a row is for. Derivable from the shift when there is one,
    and otherwise carried only by this column — a cosmetic track has no shifts
    at all, so before it there was nothing on the row saying "Test Writing"."""

    def _cosmetic(self, db, tournament, name="Test Writing"):
        track = TournamentTrack(tournament_id=tournament.id, name=name)
        db.add(track)
        db.commit()
        return track

    def test_a_shift_sets_the_track_itself(self, client, db, td_user, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament, name="Anatomy")
        shift = _make_shift(db, td_tournament)
        _attach_shift(db, event, shift)
        login(client, "td@test.com", "tdpass")

        body = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
            tournament_shift_id=shift.id,
        ).json()
        assert body["track"]["id"] == shift.track_id
        assert body["track"]["is_primary"] is True

    def test_an_unpinned_row_must_name_a_track(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament, name="Anatomy")
        login(client, "td@test.com", "tdpass")

        response = client.post(
            f"/tournaments/{td_tournament.id}/assignments/",
            json={
                "tournament_event_id": event.id,
                "membership_id": _membership_id(db, td_tournament, other_user),
                "role_id": _role_id(db, td_tournament, "Test Writer"),
            },
        )
        assert response.status_code == 422

    def test_a_shift_and_a_contradicting_track_is_rejected(
        self,
        client,
        db,
        td_user,
        td_tournament,
        other_user,
    ):
        """Naming both and disagreeing is a confused client, not a second
        opinion — the database would refuse the row anyway."""
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament, name="Anatomy")
        shift = _make_shift(db, td_tournament)
        _attach_shift(db, event, shift)
        cosmetic = self._cosmetic(db, td_tournament)
        login(client, "td@test.com", "tdpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
            tournament_shift_id=shift.id,
            tournament_track_id=cosmetic.id,
        )
        assert response.status_code == 422

    def test_the_same_role_on_two_cosmetic_tracks_is_two_rows(
        self,
        client,
        db,
        td_user,
        td_tournament,
        other_user,
    ):
        """The case the old uniqueness key could not express: one person, one
        role, one event, two workstreams."""
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament, name="Anatomy")
        writing = self._cosmetic(db, td_tournament, "Test Writing")
        reviewing = self._cosmetic(db, td_tournament, "Test Reviewing")
        # The event has to run on a track before anyone can be staffed there —
        # the assignment's composite FK requires the pair to exist.
        for track in (writing, reviewing):
            db.add(
                TournamentEventTrack(
                    tournament_event_id=event.id,
                    track_id=track.id,
                )
            )
        db.commit()
        login(client, "td@test.com", "tdpass")

        body = {
            "tournament_event_id": event.id,
            "membership_id": _membership_id(db, td_tournament, other_user),
            "role_id": _role_id(db, td_tournament, "Test Writer"),
        }
        assert (
            _post(client, db, td_tournament, **body, tournament_track_id=writing.id).status_code
            == 201
        )
        assert (
            _post(client, db, td_tournament, **body, tournament_track_id=reviewing.id).status_code
            == 201
        )
        # ...but the same track twice is still the duplicate it always was.
        assert (
            _post(client, db, td_tournament, **body, tournament_track_id=writing.id).status_code
            == 409
        )

    def test_a_track_from_another_tournament_is_a_404(
        self,
        client,
        db,
        td_user,
        td_tournament,
        other_tournament,
        other_user,
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament, name="Anatomy")
        foreign = self._cosmetic(db, other_tournament, "Elsewhere")
        login(client, "td@test.com", "tdpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
            tournament_track_id=foreign.id,
        )
        assert response.status_code == 404

    def test_unpinning_keeps_the_track_it_was_on(
        self,
        client,
        db,
        td_user,
        td_tournament,
        other_user,
    ):
        """ "Still Day 1, no particular shift" — the same state a shift leaving
        an event leaves behind (see detach_shifts_from_assignments)."""
        membership_role = _membership_role(db, td_tournament, other_user)
        event = _make_event(db, td_tournament, name="Anatomy")
        shift = _make_shift(db, td_tournament)
        _attach_shift(db, event, shift)
        row = _assign(db, event, membership_role, shift=shift)
        db.commit()
        login(client, "td@test.com", "tdpass")

        body = client.patch(
            f"/tournaments/{td_tournament.id}/assignments/{row.id}/",
            json={"tournament_shift_id": None},
        ).json()
        assert body["shift"] is None
        assert body["track"]["id"] == shift.track_id


class TestCreateRoute:
    def test_assigns_a_member_holding_the_role(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament, name="Anatomy")
        login(client, "td@test.com", "tdpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
        )

        assert response.status_code == 201
        body = response.json()
        assert body["event"]["name"] == "Anatomy"
        assert body["role"]["label"] == "Test Writer"
        assert body["shift"] is None

    def test_grants_the_role_when_the_member_does_not_hold_it(
        self, client, db, td_user, td_tournament, other_user
    ):
        """The whole point of naming a role rather than a join row: staffing
        someone should not require leaving the board to grant a role first."""
        membership = TournamentMembership(
            user_id=other_user.id,
            tournament_id=td_tournament.id,
            source="manual",
        )
        db.add(membership)
        db.commit()
        event = _make_event(db, td_tournament)
        login(client, "td@test.com", "tdpass")

        role_id = _role_id(db, td_tournament, "Test Writer")
        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=membership.id,
            role_id=role_id,
        )

        assert response.status_code == 201
        assert (
            db.query(TournamentTrackAssignment)
            .filter_by(
                membership_id=membership.id,
                role_id=role_id,
            )
            .count()
            == 1
        )

    def test_a_rank_violating_auto_grant_is_refused(self, client, db, td_tournament, other_user):
        """The auto-grant is a real role grant, so the same rank rule binds it —
        a coordinator cannot hand out Tournament Director through it."""
        grant_role(db, td_tournament, other_user, "Volunteer Coordinator")
        event = _make_event(db, td_tournament)
        login(client, "other@test.com", "otherpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Tournament Director"),
        )

        assert response.status_code == 403
        assert _staffing_count(db) == 0

    def test_an_auto_grant_of_permissions_the_actor_lacks_is_refused(
        self, client, db, td_tournament, other_user
    ):
        """A coordinator can't staff themselves in a lower role that carries a
        permission they lack, but can still re-staff someone who already holds it."""
        runner = (
            db.query(TournamentRole).filter_by(tournament_id=td_tournament.id, label="Runner").one()
        )
        runner.permissions = ["manage_tournament"]
        grant_role(db, td_tournament, other_user, "Volunteer Coordinator")
        holder_user = new_user(email="holder@test.com", first_name="Ho", last_name="Lder")
        db.add(holder_user)
        db.flush()
        holder = grant_role(db, td_tournament, holder_user, "Runner")
        event = _make_event(db, td_tournament)
        login(client, "other@test.com", "otherpass")

        escalate = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=runner.id,
        )
        assert escalate.status_code == 403
        assert _staffing_count(db) == 0

        restaff = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=holder.id,
            role_id=runner.id,
        )
        assert restaff.status_code == 201

    def test_a_shift_not_on_the_event_is_rejected(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament)
        unattached = _make_shift(db, td_tournament, label="Morning")
        login(client, "td@test.com", "tdpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
            tournament_shift_id=unattached.id,
        )

        assert response.status_code == 422
        assert "Morning" in response.json()["detail"]

    def test_an_attached_shift_is_accepted(self, client, db, td_user, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament)
        shift = _make_shift(db, td_tournament, label="Morning")
        db.add(TournamentEventShift(tournament_event_id=event.id, tournament_shift_id=shift.id))
        db.commit()
        login(client, "td@test.com", "tdpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
            tournament_shift_id=shift.id,
        )

        assert response.status_code == 201
        assert response.json()["shift"]["label"] == "Morning"

    def test_a_duplicate_is_a_conflict_not_a_server_error(
        self, client, db, td_user, td_tournament, other_user
    ):
        """Uniqueness lives in the database (a pre-check would race), so the
        route has to translate the IntegrityError — a TD dragging the same
        person twice is ordinary, not a 500."""
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament)
        login(client, "td@test.com", "tdpass")
        body = dict(
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
        )

        assert _post(client, db, td_tournament, **body).status_code == 201
        assert _post(client, db, td_tournament, **body).status_code == 409
        assert _staffing_count(db) == 1

    def test_another_tournaments_event_is_not_found(
        self, client, db, td_user, td_tournament, other_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        foreign_event = _make_event(db, other_tournament)
        login(client, "td@test.com", "tdpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=foreign_event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
        )

        assert response.status_code == 404


class TestOverridesAreAllowed:
    """Issue #70's central rule: an assignment that contradicts what a member
    said is legal. These are warnings the board renders, never refusals."""

    def test_a_member_who_declined_the_track_can_still_be_assigned(
        self, client, db, td_user, td_tournament, other_user
    ):
        from app.models.models import TournamentMembershipTrackStatus

        grant_role(db, td_tournament, other_user, "Test Writer")
        membership_id = _membership_id(db, td_tournament, other_user)
        db.add(
            TournamentMembershipTrackStatus(
                membership_id=membership_id,
                track_id=primary_track_id(db, td_tournament.id),
                status="declined",
            )
        )
        db.commit()
        event = _make_event(db, td_tournament)
        login(client, "td@test.com", "tdpass")

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=membership_id,
            role_id=_role_id(db, td_tournament, "Test Writer"),
        )

        assert response.status_code == 201

    def test_a_member_unavailable_for_the_shift_can_still_be_assigned(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament)
        shift = _make_shift(db, td_tournament)
        db.add(TournamentEventShift(tournament_event_id=event.id, tournament_shift_id=shift.id))
        db.commit()
        login(client, "td@test.com", "tdpass")

        # No TournamentMembershipAvailability row for this shift at all.
        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
            tournament_shift_id=shift.id,
        )

        assert response.status_code == 201

    def test_double_booking_across_events_is_allowed(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        shift = _make_shift(db, td_tournament)
        first = _make_event(db, td_tournament, name="Anatomy")
        second = _make_event(db, td_tournament, name="Astronomy")
        for event in (first, second):
            db.add(
                TournamentEventShift(
                    tournament_event_id=event.id,
                    tournament_shift_id=shift.id,
                )
            )
        db.commit()
        login(client, "td@test.com", "tdpass")

        body = dict(
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Test Writer"),
            tournament_shift_id=shift.id,
        )
        assert (
            _post(client, db, td_tournament, tournament_event_id=first.id, **body).status_code
            == 201
        )
        assert (
            _post(client, db, td_tournament, tournament_event_id=second.id, **body).status_code
            == 201
        )


class TestPermissions:
    def test_manage_events_alone_can_neither_read_nor_write(
        self, client, db, td_tournament, other_user
    ):
        db.add(
            TournamentRole(
                tournament_id=td_tournament.id,
                label="Schedule Only",
                permissions=["manage_events"],
                rank=25,
            )
        )
        db.commit()
        grant_role(db, td_tournament, other_user, "Schedule Only")
        event = _make_event(db, td_tournament)
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/tournaments/{td_tournament.id}/assignments/").status_code == 403

        response = _post(
            client,
            db,
            td_tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, td_tournament, other_user),
            role_id=_role_id(db, td_tournament, "Schedule Only"),
        )
        assert response.status_code == 403

    def test_a_plain_member_can_do_neither(self, client, db, td_tournament, other_user):
        grant_role(db, td_tournament, other_user, "Volunteer")
        login(client, "other@test.com", "otherpass")

        assert client.get(f"/tournaments/{td_tournament.id}/assignments/").status_code == 403


class TestListRoute:
    def test_filters_compose_and_default_to_the_whole_tournament(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        anatomy = _make_event(db, td_tournament, name="Anatomy")
        astronomy = _make_event(db, td_tournament, name="Astronomy")
        membership_id = _membership_id(db, td_tournament, other_user)
        login(client, "td@test.com", "tdpass")
        for event in (anatomy, astronomy):
            _post(
                client,
                db,
                td_tournament,
                tournament_event_id=event.id,
                membership_id=membership_id,
                role_id=_role_id(db, td_tournament, "Test Writer"),
            )

        url = f"/tournaments/{td_tournament.id}/assignments/"
        assert len(client.get(url).json()) == 2
        assert len(client.get(f"{url}?event_id={anatomy.id}").json()) == 1
        assert len(client.get(f"{url}?membership_id={membership_id}").json()) == 2

    def _member_on_event(self, client, db, tournament, user, *, consented):
        grant_role(db, tournament, user, "Test Writer")
        user.date_of_birth = date(1980, 1, 1)
        membership = (
            db.query(TournamentMembership)
            .filter(
                TournamentMembership.tournament_id == tournament.id,
                TournamentMembership.user_id == user.id,
            )
            .one()
        )
        membership.age_consented_at = datetime.now(UTC) if consented else None
        tournament.collect_is_over_18 = False
        tournament.collect_is_over_21 = True
        db.commit()
        login(client, "td@test.com", "tdpass")
        _post(
            client,
            db,
            tournament,
            tournament_event_id=_make_event(db, tournament).id,
            membership_id=membership.id,
            role_id=_role_id(db, tournament, "Test Writer"),
        )
        return client.get(f"/tournaments/{tournament.id}/assignments/").json()[0]["member"]

    def test_a_member_carries_only_the_age_flags_collected_and_consented_to(
        self, client, db, td_user, td_tournament, other_user
    ):
        member = self._member_on_event(client, db, td_tournament, other_user, consented=True)
        assert member["is_over_21"] is True
        assert member["is_over_18"] is None

    def test_a_member_who_did_not_consent_carries_no_age_flags(
        self, client, db, td_user, td_tournament, other_user
    ):
        member = self._member_on_event(client, db, td_tournament, other_user, consented=False)
        assert member["is_over_18"] is None
        assert member["is_over_21"] is None


class TestUpdateAndDeleteRoutes:
    def _existing(self, client, db, tournament, user):
        grant_role(db, tournament, user, "Test Writer")
        event = _make_event(db, tournament)
        shift = _make_shift(db, tournament, label="Morning")
        db.add(TournamentEventShift(tournament_event_id=event.id, tournament_shift_id=shift.id))
        db.commit()
        created = _post(
            client,
            db,
            tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, tournament, user),
            role_id=_role_id(db, tournament, "Test Writer"),
            tournament_shift_id=shift.id,
        )
        return created.json(), event, shift

    def test_omitting_the_shift_leaves_it_alone(
        self, client, db, td_user, td_tournament, other_user
    ):
        """Omitted and explicit-null are different requests on a nullable
        field — this is the half model_fields_set exists to protect."""
        login(client, "td@test.com", "tdpass")
        assignment, _, shift = self._existing(client, db, td_tournament, other_user)

        response = client.patch(
            f"/tournaments/{td_tournament.id}/assignments/{assignment['id']}/",
            json={"role_id": _role_id(db, td_tournament, "Test Reviewer")},
        )

        assert response.status_code == 200
        assert response.json()["role"]["label"] == "Test Reviewer"
        assert response.json()["shift"]["id"] == shift.id

    def test_an_explicit_null_clears_the_shift(
        self, client, db, td_user, td_tournament, other_user
    ):
        login(client, "td@test.com", "tdpass")
        assignment, _, _ = self._existing(client, db, td_tournament, other_user)

        response = client.patch(
            f"/tournaments/{td_tournament.id}/assignments/{assignment['id']}/",
            json={"tournament_shift_id": None},
        )

        assert response.status_code == 200
        assert response.json()["shift"] is None

    def test_delete_removes_the_assignment_but_keeps_the_role(
        self, client, db, td_user, td_tournament, other_user
    ):
        """The grant was a fact about the member, not a detail of one
        placement — revoking it here would unstaff every other event."""
        login(client, "td@test.com", "tdpass")
        assignment, _, _ = self._existing(client, db, td_tournament, other_user)
        membership_id = _membership_id(db, td_tournament, other_user)

        response = client.delete(f"/tournaments/{td_tournament.id}/assignments/{assignment['id']}/")

        assert response.status_code == 204
        assert _staffing_count(db) == 0
        # The role survives because grant_role left a tournament-wide row
        # behind. Had the staffing row been the member's only claim on it,
        # deleting it would have removed the role too — which is the
        # behaviour #83 chose deliberately.
        assert (
            db.query(TournamentTrackAssignment)
            .filter_by(
                membership_id=membership_id,
                role_id=_role_id(db, td_tournament, "Test Writer"),
            )
            .count()
            == 1
        )

    def test_an_assignment_is_invisible_from_another_tournament(
        self, client, db, td_user, td_tournament, other_tournament, other_user
    ):
        """An assignment has no tournament_id of its own — it reaches one
        through its event — so scoping is a join, and getting it wrong would
        let an id from one tournament be edited through another."""
        login(client, "td@test.com", "tdpass")
        assignment, _, _ = self._existing(client, db, td_tournament, other_user)
        grant_role(db, other_tournament, td_user, "Tournament Director")

        response = client.delete(
            f"/tournaments/{other_tournament.id}/assignments/{assignment['id']}/"
        )

        assert response.status_code == 404
        assert _staffing_count(db) == 1


class TestPlacementsRoute:
    """PUT /assignments/placements/ — one board gesture, however many rows it
    touches, in one transaction."""

    def _url(self, tournament):
        return f"/tournaments/{tournament.id}/assignments/placements/"

    def _event_with_shifts(self, db, tournament, user):
        grant_role(db, tournament, user, "Test Writer")
        grant_role(db, tournament, user, "Test Reviewer")
        event = _make_event(db, tournament, name="Anatomy")
        morning = _make_shift(db, tournament, label="Morning", hour=8)
        afternoon = _make_shift(db, tournament, label="Afternoon", hour=13)
        _attach_shift(db, event, morning)
        _attach_shift(db, event, afternoon)
        return event, morning, afternoon

    def _placement(self, db, tournament, user, event, cells, track_id=None):
        return {
            "membership_id": _membership_id(db, tournament, user),
            "tournament_event_id": event.id,
            "tournament_track_id": track_id or primary_track_id(db, tournament.id),
            "cells": [{"tournament_shift_id": shift, "role_id": role} for shift, role in cells],
        }

    def _cells(self, body):
        return {(row["shift"]["id"] if row["shift"] else None, row["role"]["id"]) for row in body}

    def test_adds_removes_and_keeps_rows_with_stable_ids(
        self, client, db, td_user, td_tournament, other_user
    ):
        event, morning, afternoon = self._event_with_shifts(db, td_tournament, other_user)
        writer = _role_id(db, td_tournament, "Test Writer")
        reviewer = _role_id(db, td_tournament, "Test Reviewer")
        login(client, "td@test.com", "tdpass")

        def put(cells):
            response = client.put(
                self._url(td_tournament),
                json=[self._placement(db, td_tournament, other_user, event, cells)],
            )
            assert response.status_code == 200
            return response.json()

        first = put([(morning.id, writer)])
        kept_id = first[0]["id"]

        grown = put([(morning.id, writer), (afternoon.id, writer), (morning.id, reviewer)])
        assert self._cells(grown) == {
            (morning.id, writer),
            (afternoon.id, writer),
            (morning.id, reviewer),
        }
        ids = {(row["shift"]["id"], row["role"]["id"]): row["id"] for row in grown}
        assert ids[(morning.id, writer)] == kept_id

        shrunk = put([(afternoon.id, writer)])
        assert [row["id"] for row in shrunk] == [ids[(afternoon.id, writer)]]
        assert _staffing_count(db) == 1

    def test_leaves_rows_outside_the_placement_alone(
        self, client, db, td_user, td_tournament, other_user
    ):
        event, morning, _ = self._event_with_shifts(db, td_tournament, other_user)
        other_event = _make_event(db, td_tournament, name="Astronomy")
        writer = _role_id(db, td_tournament, "Test Writer")
        untouched = _assign(
            db,
            other_event,
            SimpleNamespace(
                membership_id=_membership_id(db, td_tournament, other_user), role_id=writer
            ),
        )
        db.commit()
        login(client, "td@test.com", "tdpass")

        response = client.put(
            self._url(td_tournament),
            json=[self._placement(db, td_tournament, other_user, event, [(morning.id, writer)])],
        )

        assert response.status_code == 200
        assert db.get(TournamentTrackAssignment, untouched.id) is not None
        assert _staffing_count(db) == 2

    def test_empty_cells_clear_the_placement(self, client, db, td_user, td_tournament, other_user):
        event, morning, afternoon = self._event_with_shifts(db, td_tournament, other_user)
        writer = _role_id(db, td_tournament, "Test Writer")
        login(client, "td@test.com", "tdpass")
        client.put(
            self._url(td_tournament),
            json=[
                self._placement(
                    db,
                    td_tournament,
                    other_user,
                    event,
                    [(morning.id, writer), (afternoon.id, writer)],
                )
            ],
        )

        response = client.put(
            self._url(td_tournament),
            json=[self._placement(db, td_tournament, other_user, event, [])],
        )

        assert response.status_code == 200
        assert response.json() == []
        assert _staffing_count(db) == 0

    def test_a_move_between_events_is_one_request(
        self, client, db, td_user, td_tournament, other_user
    ):
        source = _make_event(db, td_tournament, name="Anatomy")
        target = _make_event(db, td_tournament, name="Astronomy")
        grant_role(db, td_tournament, other_user, "Test Writer")
        writer = _role_id(db, td_tournament, "Test Writer")
        login(client, "td@test.com", "tdpass")
        client.put(
            self._url(td_tournament),
            json=[self._placement(db, td_tournament, other_user, source, [(None, writer)])],
        )

        response = client.put(
            self._url(td_tournament),
            json=[
                self._placement(db, td_tournament, other_user, source, []),
                self._placement(db, td_tournament, other_user, target, [(None, writer)]),
            ],
        )

        assert response.status_code == 200
        assert [row["event"]["id"] for row in response.json()] == [target.id]
        assert [row.tournament_event_id for row in _staffing_rows(db)] == [target.id]

    def test_a_forbidden_placement_rolls_back_the_rest(self, client, db, td_tournament, other_user):
        """The second placement grants a role that outranks the actor, so the
        first, which on its own is fine, must not land either."""
        grant_role(db, td_tournament, other_user, "Volunteer Coordinator")
        anatomy = _make_event(db, td_tournament, name="Anatomy")
        astronomy = _make_event(db, td_tournament, name="Astronomy")
        login(client, "other@test.com", "otherpass")

        response = client.put(
            self._url(td_tournament),
            json=[
                self._placement(
                    db,
                    td_tournament,
                    other_user,
                    anatomy,
                    [(None, _role_id(db, td_tournament, "Test Writer"))],
                ),
                self._placement(
                    db,
                    td_tournament,
                    other_user,
                    astronomy,
                    [(None, _role_id(db, td_tournament, "Tournament Director"))],
                ),
            ],
        )

        assert response.status_code == 403
        assert _staffing_count(db) == 0

    def test_a_conflict_rolls_back_the_rest(
        self, client, db, td_user, td_tournament, other_user, monkeypatch
    ):
        """The route diffs against what is there, so a 409 only comes from a
        write landing between its read and its flush. This makes one."""
        from app.api.routes.tournament import assignments as route

        grant_role(db, td_tournament, other_user, "Test Writer")
        grant_role(db, td_tournament, other_user, "Test Reviewer")
        anatomy = _make_event(db, td_tournament, name="Anatomy")
        astronomy = _make_event(db, td_tournament, name="Astronomy")
        writer = _role_id(db, td_tournament, "Test Writer")
        reviewer = _role_id(db, td_tournament, "Test Reviewer")
        membership_id = _membership_id(db, td_tournament, other_user)

        real = route.authorize_role_grant

        def racing(db_, tournament, membership, role, actor):
            real(db_, tournament, membership, role, actor)
            if role.id == reviewer:
                _assign(
                    db_, astronomy, SimpleNamespace(membership_id=membership_id, role_id=reviewer)
                )

        monkeypatch.setattr(route, "authorize_role_grant", racing)
        login(client, "td@test.com", "tdpass")

        response = client.put(
            self._url(td_tournament),
            json=[
                self._placement(db, td_tournament, other_user, anatomy, [(None, writer)]),
                self._placement(db, td_tournament, other_user, astronomy, [(None, reviewer)]),
            ],
        )

        assert response.status_code == 409
        assert _staffing_count(db) == 0

    def test_an_event_off_the_named_track_rolls_back_the_rest(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        anatomy = _make_event(db, td_tournament, name="Anatomy")
        astronomy = _make_event(db, td_tournament, name="Astronomy")
        writer = _role_id(db, td_tournament, "Test Writer")
        unused_track = _other_track_id(db, td_tournament)
        db.commit()
        login(client, "td@test.com", "tdpass")

        response = client.put(
            self._url(td_tournament),
            json=[
                self._placement(db, td_tournament, other_user, anatomy, [(None, writer)]),
                self._placement(
                    db,
                    td_tournament,
                    other_user,
                    astronomy,
                    [(None, writer)],
                    track_id=unused_track,
                ),
            ],
        )

        assert response.status_code == 422
        assert _staffing_count(db) == 0

    def test_the_same_placement_twice_is_rejected(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament)
        writer = _role_id(db, td_tournament, "Test Writer")
        login(client, "td@test.com", "tdpass")
        placement = self._placement(db, td_tournament, other_user, event, [(None, writer)])

        response = client.put(self._url(td_tournament), json=[placement, placement])

        assert response.status_code == 422
        assert _staffing_count(db) == 0

    def test_an_archived_tournament_is_refused(
        self, client, db, td_user, td_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament)
        writer = _role_id(db, td_tournament, "Test Writer")
        td_tournament.is_archived = True
        db.commit()
        login(client, "td@test.com", "tdpass")

        response = client.put(
            self._url(td_tournament),
            json=[self._placement(db, td_tournament, other_user, event, [(None, writer)])],
        )

        assert response.status_code == 403
        assert _staffing_count(db) == 0

    def test_another_tournaments_event_is_not_found(
        self, client, db, td_user, td_tournament, other_tournament, other_user
    ):
        grant_role(db, td_tournament, other_user, "Test Writer")
        event = _make_event(db, td_tournament, name="Anatomy")
        foreign_event = _make_event(db, other_tournament, name="Astronomy")
        writer = _role_id(db, td_tournament, "Test Writer")
        login(client, "td@test.com", "tdpass")

        response = client.put(
            self._url(td_tournament),
            json=[
                self._placement(db, td_tournament, other_user, event, [(None, writer)]),
                self._placement(db, td_tournament, other_user, foreign_event, [(None, writer)]),
            ],
        )

        assert response.status_code == 404
        assert _staffing_count(db) == 0


class TestMembershipReads:
    """What the board's belt and the member panel read: the `assigned` filter
    and the `assignments` field group on the roster route."""

    def _assign_other_user(self, client, db, tournament, user):
        grant_role(db, tournament, user, "Test Writer")
        event = _make_event(db, tournament, name="Anatomy")
        return _post(
            client,
            db,
            tournament,
            tournament_event_id=event.id,
            membership_id=_membership_id(db, tournament, user),
            role_id=_role_id(db, tournament, "Test Writer"),
        )

    def _staffed_track_id(self, db):
        return _staffing_rows(db).one().tournament_track_id

    def _roster(self, client, tournament, *conditions) -> list[int]:
        group = {"conditions": list(conditions)}
        rows = client.post(f"/tournaments/{tournament.id}/members/query/", json={"filter": group})
        return [m["user"]["id"] for m in rows.json()]

    def _assigned(self, track_id, op, *values) -> dict:
        return {
            "field": "assigned",
            "group": str(track_id),
            "op": op,
            "values": [str(v) for v in values],
        }

    def test_assigned_filters_by_track(self, client, db, td_user, td_tournament, other_user):
        login(client, "td@test.com", "tdpass")
        self._assign_other_user(client, db, td_tournament, other_user)
        track_id = self._staffed_track_id(db)

        assigned = self._roster(client, td_tournament, self._assigned(track_id, "not_empty"))
        unassigned = self._roster(client, td_tournament, self._assigned(track_id, "empty"))

        assert assigned == [other_user.id]
        assert other_user.id not in unassigned
        # The TD themselves is a member too, and has no assignments.
        assert td_user.id in unassigned

    def test_unassigned_is_scoped_to_its_track(
        self, client, db, td_user, td_tournament, other_user
    ):
        """Staffed on one track is still unassigned on another."""
        login(client, "td@test.com", "tdpass")
        self._assign_other_user(client, db, td_tournament, other_user)

        rows = self._roster(client, td_tournament, self._assigned(999999, "empty"))

        assert other_user.id in rows

    def test_assigned_events_on_a_track(self, client, db, td_user, td_tournament, other_user):
        login(client, "td@test.com", "tdpass")
        self._assign_other_user(client, db, td_tournament, other_user)
        row = _staffing_rows(db).one()
        track_id, event_id = row.tournament_track_id, row.tournament_event_id

        def on(op, *events):
            return self._roster(client, td_tournament, self._assigned(track_id, op, *events))

        assert on("any_of", event_id) == [other_user.id]
        assert on("all_of", event_id) == [other_user.id]
        assert other_user.id not in on("none_of", event_id)
        # The same event, asked about on another track, matches nobody.
        other_track = self._assigned(999999, "any_of", event_id)
        assert self._roster(client, td_tournament, other_track) == []

    def test_the_assignments_group_carries_them(
        self, client, db, td_user, td_tournament, other_user
    ):
        login(client, "td@test.com", "tdpass")
        self._assign_other_user(client, db, td_tournament, other_user)
        track_id = self._staffed_track_id(db)

        assigned = self._assigned(track_id, "not_empty")
        rows = client.post(
            f"/tournaments/{td_tournament.id}/members/query/",
            json={"fields": ["assignments"], "filter": {"conditions": [assigned]}},
        ).json()

        assert rows[0]["assignments"][0]["event"]["name"] == "Anatomy"
        assert rows[0]["assignments"][0]["role"]["label"] == "Test Writer"

    def test_an_unrequested_assignments_group_is_absent(
        self, client, db, td_user, td_tournament, other_user
    ):
        login(client, "td@test.com", "tdpass")
        self._assign_other_user(client, db, td_tournament, other_user)

        rows = client.post(
            f"/tournaments/{td_tournament.id}/members/query/", json={"fields": ["roles"]}
        ).json()

        assert "assignments" not in rows[0]

    def test_the_member_does_not_see_their_own_assignments(
        self, client, db, td_user, td_tournament, other_user
    ):
        """Scope for this run is TD-facing only — the group is declared on the
        manager response, not the shared base that /members/me returns."""
        login(client, "td@test.com", "tdpass")
        self._assign_other_user(client, db, td_tournament, other_user)
        client.post("/auth/logout/")
        login(client, "other@test.com", "otherpass")

        me = client.get(f"/tournaments/{td_tournament.id}/members/me/").json()

        assert "assignments" not in me


class TestAssignmentCardSurface:
    def test_it_narrows_to_the_card_face(self, client, db, td_user, td_tournament, other_user):
        """Per #70 the card is name, event preferences and a compressed
        experience summary. No email or phone — no room, and neither informs
        an assignment decision."""
        grant_role(db, td_tournament, other_user, "Test Writer")
        login(client, "td@test.com", "tdpass")

        row = client.post(
            f"/tournaments/{td_tournament.id}/members/query/",
            json={"surface": "assignment_card:all"},
        ).json()[0]

        assert "event_preferences" in row
        assert "track_statuses" in row
        assert "email" not in row["user"]
        assert "phone" not in row["user"]

    def test_identity_survives_the_narrowing(self, client, db, td_user, td_tournament, other_user):
        login(client, "td@test.com", "tdpass")

        row = client.post(
            f"/tournaments/{td_tournament.id}/members/query/",
            json={"surface": "assignment_card:all"},
        ).json()[0]

        assert row["user"]["first_name"]
        assert row["id"]


def test_placements_log_one_entry_per_member(client, db, td_user, td_tournament, other_user):
    """Moving someone between events is one entry saying both, and saving again adds none."""
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    shift = _make_shift(db, td_tournament)
    old, new = (_make_event(db, td_tournament, name) for name in ("Anatomy", "Astronomy"))
    _attach_shift(db, new, shift)
    member = grant_role(db, td_tournament, other_user, "Volunteer")
    role = db.query(TournamentRole).filter_by(tournament_id=td_tournament.id, label="Runner").one()

    def save(event, shift_ids):
        return {
            "membership_id": member.id,
            "tournament_event_id": event.id,
            "tournament_track_id": track_id,
            "cells": [{"tournament_shift_id": s, "role_id": role.id} for s in shift_ids],
        }

    url = f"/tournaments/{td_tournament.id}/assignments/placements/"
    for body in (
        [save(old, [None])],
        [save(old, []), save(new, [shift.id])],
        [save(old, []), save(new, [shift.id])],
        [save(new, [])],
    ):
        assert client.put(url, json=body).status_code == 200

    was = {"event": "Anatomy", "division": "C", "shift": None, "track": "Main", "role": "Runner"}
    now = {**was, "event": "Astronomy", "shift": "Shift 1"}
    who = {"name": f"{other_user.first_name} {other_user.last_name}", "email": "other@test.com"}
    entries = db.query(AuditLogEntry).order_by(AuditLogEntry.id).all()
    assert [(e.action, e.target_id, e.extra_data) for e in entries] == [
        ("assignment_created", member.id, {**who, "added": [was]}),
        ("assignment_updated", member.id, {**who, "removed": [was], "added": [now]}),
        ("assignment_deleted", member.id, {**who, "removed": [now]}),
    ]


def test_editing_an_assignment_logs_its_new_role(client, db, td_user, td_tournament, other_user):
    login(client, "td@test.com", "tdpass")
    event = _make_event(db, td_tournament)
    member = grant_role(db, td_tournament, other_user, "Volunteer")
    roles = {
        r.label: r.id for r in db.query(TournamentRole).filter_by(tournament_id=td_tournament.id)
    }
    url = f"/tournaments/{td_tournament.id}/assignments/"
    body = {
        "tournament_event_id": event.id,
        "membership_id": member.id,
        "role_id": roles["Volunteer"],
        "tournament_track_id": primary_track_id(db, td_tournament.id),
    }
    row = client.post(url, json=body).json()

    client.patch(f"{url}{row['id']}/", json={"role_id": roles["Runner"]})
    client.patch(f"{url}{row['id']}/", json={"role_id": roles["Runner"]})

    [entry] = db.query(AuditLogEntry).filter_by(action="assignment_updated")
    assert [p["role"] for p in entry.extra_data["removed"]] == ["Volunteer"]
    assert [p["role"] for p in entry.extra_data["added"]] == ["Runner"]
