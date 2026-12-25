from datetime import UTC, date, datetime, time, timedelta

from app.models.models import (
    AuditLogEntry,
    Form,
    FormField,
    TournamentEvent,
    TournamentEventTrack,
    TournamentMembership,
    TournamentMembershipTrackStatus,
    TournamentRole,
    TournamentShift,
    TournamentTrack,
    TournamentTrackAssignment,
    University,
)
from tests.conftest import grant_role, login


def _create_track(client, tournament_id: int, name: str, **fields):
    return client.post(f"/tournaments/{tournament_id}/tracks/", json={"name": name, **fields})


def _primary_fields(**overrides):
    """A fully settled primary track. Only `division` is actually required —
    the rest may be absent, which is how a track says TBD."""
    return {
        "is_primary": True,
        "start_date": str(date.today() + timedelta(days=30)),
        "end_date": str(date.today() + timedelta(days=31)),
        "location": "Somewhere",
        "division": ["B"],
        **overrides,
    }


def _track_form_field(db, td_user, tournament_id: int, track_id: int) -> None:
    """A track_status field naming `track_id` — the TD-authored reference that
    blocks a delete."""
    form = Form(
        owner_type="tournament",
        tournament_id=tournament_id,
        chapter_id=None,
        name="Track form",
        created_by=td_user.id,
    )
    db.add(form)
    db.flush()
    db.add(
        FormField(
            form_id=form.id,
            order=1,
            field_key="track_status_interest",
            label="Track status",
            question_type="single_select_radio",
            config={
                "required": True,
                "options": [
                    {
                        "option_id": "interested",
                        "label": "Interested",
                        "value": [{"id": track_id, "status": "interested"}],
                    }
                ],
            },
        )
    )
    db.commit()


def test_manage_tournament_can_create_list_and_update_tracks(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")

    created = _create_track(client, td_tournament.id, "  Test Writing  ")
    assert created.status_code == 201
    track = created.json()
    assert track["name"] == "Test Writing"
    assert track["is_primary"] is False
    assert track["is_archived"] is False

    listed = client.get(f"/tournaments/{td_tournament.id}/tracks/")
    assert listed.status_code == 200
    # The conftest tournament already has its "Main" primary track.
    assert {row["name"] for row in listed.json()} == {"Main", "Test Writing"}

    updated = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track['id']}/",
        json={"name": "Question Writing"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Question Writing"


def test_track_is_archived_is_not_patchable(client, td_user, td_tournament):
    """Pending-delete is set by DELETE and cleared by /restore/. A TD toggling
    it as a field would let them hide a track without the lifecycle ever
    checking what still references it."""
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Test Writing").json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track['id']}/",
        json={"is_archived": True},
    )
    assert response.status_code == 422


def test_track_names_are_unique_per_tournament(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert _create_track(client, td_tournament.id, "Day 1").status_code == 201

    duplicate = _create_track(client, td_tournament.id, "Day 1")
    assert duplicate.status_code == 409


def test_track_routes_require_manage_tournament(client, db, td_tournament, other_user):
    grant_role(db, td_tournament, other_user, "Runner")
    login(client, "other@test.com", "otherpass")

    assert _create_track(client, td_tournament.id, "Day 1").status_code == 403
    assert client.get(f"/tournaments/{td_tournament.id}/tracks/").status_code == 403


def test_list_tracks_public_readable_by_plain_member(client, db, td_tournament, other_user):
    """Same shape as the staff read for now — a member needs the catalog to
    know which tracks exist and which of them they may confirm on."""
    grant_role(db, td_tournament, other_user, "Runner")
    login(client, "other@test.com", "otherpass")
    response = client.get(f"/tournaments/{td_tournament.id}/tracks/?public=true")
    assert response.status_code == 200


def test_list_tracks_public_still_requires_membership(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/tracks/?public=true").status_code == 404


def test_track_is_scoped_to_its_tournament(client, db, td_user, td_tournament, other_tournament):
    other_track = TournamentTrack(tournament_id=other_tournament.id, name="Other tournament track")
    db.add(other_track)
    db.commit()
    login(client, "td@test.com", "tdpass")

    assert (
        client.patch(
            f"/tournaments/{td_tournament.id}/tracks/{other_track.id}/",
            json={"name": "Nope"},
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# The primary/cosmetic invariant
# ---------------------------------------------------------------------------


def test_primary_track_requires_division(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    fields = _primary_fields()
    fields.pop("division")
    response = _create_track(client, td_tournament.id, "No division", **fields)
    assert response.status_code == 422


def test_primary_track_may_be_tbd(client, td_user, td_tournament):
    """Absent dates and an absent venue are how a primary track says TBD —
    there is no separate flag. Divisions stay required."""
    login(client, "td@test.com", "tdpass")
    fields = _primary_fields()
    for absent in ("start_date", "end_date", "location"):
        fields.pop(absent)

    response = _create_track(client, td_tournament.id, "Day 2", **fields)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["start_date"] is None
    assert body["end_date"] is None
    assert body["location"] is None
    assert body["university"] is None
    assert body["division"] == ["B"]


def test_primary_track_may_be_tbd_on_one_axis_only(client, td_user, td_tournament):
    """Date and venue are independent: a venue booked before the date is
    fixed, or the reverse, are both ordinary."""
    login(client, "td@test.com", "tdpass")

    no_venue = _primary_fields()
    no_venue.pop("location")
    assert _create_track(client, td_tournament.id, "Dated", **no_venue).status_code == 201

    no_dates = _primary_fields()
    no_dates.pop("start_date")
    no_dates.pop("end_date")
    assert _create_track(client, td_tournament.id, "Sited", **no_dates).status_code == 201


def test_primary_track_dates_are_all_or_nothing(client, td_user, td_tournament):
    """One date without the other is a half-filled row, not a TBD."""
    login(client, "td@test.com", "tdpass")
    for missing in ("start_date", "end_date"):
        fields = _primary_fields()
        fields.pop(missing)
        response = _create_track(client, td_tournament.id, f"Half {missing}", **fields)
        assert response.status_code == 422, missing


def test_primary_track_still_rejects_two_venues(client, db, td_user, td_tournament):
    """Relaxed to *at most* one of university/location, not to neither rule
    at all."""
    login(client, "td@test.com", "tdpass")
    university = University(name="MIT")
    db.add(university)
    db.commit()
    response = _create_track(
        client,
        td_tournament.id,
        "Two venues",
        **_primary_fields(university_id=university.id),
    )
    assert response.status_code == 422


def test_a_tbd_track_can_be_given_its_dates_later(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    fields = _primary_fields()
    fields.pop("start_date")
    fields.pop("end_date")
    track = _create_track(client, td_tournament.id, "Day 2", **fields).json()

    start = str(date.today() + timedelta(days=60))
    end = str(date.today() + timedelta(days=61))
    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track['id']}/",
        json={"start_date": start, "end_date": end},
    )
    assert response.status_code == 200, response.text
    assert response.json()["start_date"] == start


def test_cosmetic_track_cannot_carry_a_venue(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = _create_track(client, td_tournament.id, "Test Writing", location="Somewhere")
    assert response.status_code == 422


def test_patch_is_validated_against_the_stored_row(client, td_user, td_tournament, db):
    """A PATCH sending only `is_primary` can't be judged by the payload alone
    — the invariant is checked after the merge, against the track's existing
    (empty) division. Its empty dates are fine now; they just mean TBD."""
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Test Writing").json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track['id']}/",
        json={"is_primary": True},
    )
    assert response.status_code == 422


def test_cannot_demote_the_last_primary_track(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    main = next(t for t in td_tournament.tracks if t.is_primary)
    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{main.id}/",
        json={
            "is_primary": False,
            "start_date": None,
            "end_date": None,
            "location": None,
            "division": None,
        },
    )
    assert response.status_code == 409


def test_cannot_delete_the_last_primary_track(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    main = next(t for t in td_tournament.tracks if t.is_primary)
    assert client.delete(f"/tournaments/{td_tournament.id}/tracks/{main.id}/").status_code == 409


def test_demoting_is_allowed_once_another_primary_exists(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    assert (
        _create_track(
            client,
            td_tournament.id,
            "Day 2",
            **_primary_fields(),
        ).status_code
        == 201
    )

    main = next(t for t in td_tournament.tracks if t.name == "Main")
    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{main.id}/",
        json={
            "is_primary": False,
            "start_date": None,
            "end_date": None,
            "location": None,
            "division": None,
        },
    )
    assert response.status_code == 200
    assert response.json()["is_primary"] is False


def _demote(client, tournament_id, track_id):
    return client.patch(
        f"/tournaments/{tournament_id}/tracks/{track_id}/",
        json={
            "is_primary": False,
            "start_date": None,
            "end_date": None,
            "location": None,
            "division": None,
        },
    )


def _venue_on_main(client, tournament_id, main_id, day_2_id):
    """Rowland only on Main, Kerckhoff on both days, Anatomy placed in a
    Kerckhoff room on Main, and a zone on Main."""
    base = f"/tournaments/{tournament_id}"
    client.post(f"{base}/buildings/", json={"name": "Rowland", "track_ids": [main_id]})
    kerckhoff = client.post(
        f"{base}/buildings/", json={"name": "Kerckhoff", "track_ids": [main_id, day_2_id]}
    ).json()
    room = client.post(
        f"{base}/buildings/{kerckhoff['id']}/rooms/", json={"names": ["210"]}
    ).json()[0]
    event = client.post(
        f"{base}/events/",
        json={
            "tournament_id": tournament_id,
            "name": "Anatomy",
            "division": "C",
            "track_details": [{"track_id": main_id, "room_ids": [room["id"]], "floor": "3"}],
        },
    )
    assert event.status_code == 201, event.text
    zone = client.post(
        f"{base}/zones/",
        json={
            "track_id": main_id,
            "name": "North",
            "members": [{"kind": "building", "building_id": kerckhoff["id"]}],
        },
    )
    assert zone.status_code == 201, zone.text
    return event.json()


def test_venue_usage_counts_what_demoting_removes(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    day_2 = _create_track(client, td_tournament.id, "Day 2", **_primary_fields()).json()
    main = next(t for t in td_tournament.tracks if t.name == "Main")
    _venue_on_main(client, td_tournament.id, main.id, day_2["id"])

    response = client.get(f"/tournaments/{td_tournament.id}/tracks/{main.id}/venue-usage/")
    assert response.status_code == 200
    assert response.json() == {
        "buildings": 2,
        "buildings_deleted": 1,
        "placed_events": 1,
        "zones": 1,
    }


def test_demoting_removes_the_tracks_buildings_rooms_and_zones(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    day_2 = _create_track(
        client, td_tournament.id, "Day 2", **_primary_fields(division=["B", "C"])
    ).json()
    main = next(t for t in td_tournament.tracks if t.name == "Main")
    event = _venue_on_main(client, td_tournament.id, main.id, day_2["id"])

    assert _demote(client, td_tournament.id, main.id).status_code == 200

    buildings = client.get(f"/tournaments/{td_tournament.id}/buildings/").json()
    assert [(b["name"], b["track_ids"]) for b in buildings] == [("Kerckhoff", [day_2["id"]])]
    events = client.get(f"/tournaments/{td_tournament.id}/events/").json()
    detail = next(e for e in events if e["id"] == event["id"])["track_details"][0]
    assert detail["room_ids"] == []
    assert detail["floor"] is None
    coverage = client.get(f"/tournaments/{td_tournament.id}/zones/?track_id={main.id}").json()
    assert coverage["zones"] == []


# ---------------------------------------------------------------------------
# Delete lifecycle
# ---------------------------------------------------------------------------


def test_unreferenced_track_is_purged_immediately(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    unused = _create_track(client, td_tournament.id, "Unused").json()

    response = client.delete(f"/tournaments/{td_tournament.id}/tracks/{unused['id']}/")
    assert response.status_code == 200
    assert response.json() == {"purged": True, "blocked_by": [], "member_rows_deleted": 0}
    assert db.query(TournamentTrack).filter(TournamentTrack.id == unused["id"]).count() == 0


def test_referenced_track_is_marked_pending_not_deleted(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    referenced = _create_track(client, td_tournament.id, "Referenced").json()
    _track_form_field(db, td_user, td_tournament.id, referenced["id"])

    response = client.delete(f"/tournaments/{td_tournament.id}/tracks/{referenced['id']}/")
    assert response.status_code == 200
    body = response.json()
    assert body["purged"] is False
    assert body["blocked_by"] == ["a form field"]

    row = db.query(TournamentTrack).filter(TournamentTrack.id == referenced["id"]).one()
    db.refresh(row)
    assert row.is_archived is True


def test_delete_reports_the_member_rows_it_will_destroy(client, db, td_user, td_tournament):
    """The cost of the delete is stated before the fact, whether it happens
    now or once the blocker clears."""
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Day 1").json()
    membership = _td_membership(db, td_user, td_tournament)
    _set_status(db, membership.id, track["id"], "confirmed")

    response = client.delete(f"/tournaments/{td_tournament.id}/tracks/{track['id']}/")
    assert response.json()["member_rows_deleted"] == 1


def test_pending_track_can_be_restored(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    referenced = _create_track(client, td_tournament.id, "Referenced").json()
    _track_form_field(db, td_user, td_tournament.id, referenced["id"])
    client.delete(f"/tournaments/{td_tournament.id}/tracks/{referenced['id']}/")

    restored = client.post(f"/tournaments/{td_tournament.id}/tracks/{referenced['id']}/restore/")
    assert restored.status_code == 200
    assert restored.json()["is_archived"] is False


def test_restoring_a_live_track_is_a_conflict(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Day 1").json()
    assert (
        client.post(f"/tournaments/{td_tournament.id}/tracks/{track['id']}/restore/").status_code
        == 409
    )


def test_pending_track_is_listed_for_both_audiences(client, db, td_user, td_tournament):
    """A pending-delete track still exists and is still referenced, so both
    reads name it — flagged, not hidden, and sorted last."""
    login(client, "td@test.com", "tdpass")
    referenced = _create_track(client, td_tournament.id, "Referenced").json()
    _track_form_field(db, td_user, td_tournament.id, referenced["id"])
    client.delete(f"/tournaments/{td_tournament.id}/tracks/{referenced['id']}/")

    for url in (
        f"/tournaments/{td_tournament.id}/tracks/?public=true",
        f"/tournaments/{td_tournament.id}/tracks/",
    ):
        rows = client.get(url).json()
        pending = [row for row in rows if row["id"] == referenced["id"]]
        assert pending and pending[0]["is_archived"] is True
        assert rows[-1]["id"] == referenced["id"]


def test_deleting_a_track_takes_its_member_statuses_with_it(client, db, td_user, td_tournament):
    """No form references it, so the TD is removing it for good — leaving
    orphaned statuses would let a re-created track of the same name inherit
    them."""
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Day 1").json()
    membership = _td_membership(db, td_user, td_tournament)
    _set_status(db, membership.id, track["id"], "confirmed")

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/tracks/{track['id']}/").status_code == 200
    )
    assert (
        db.query(TournamentMembershipTrackStatus)
        .filter(TournamentMembershipTrackStatus.track_id == track["id"])
        .count()
        == 0
    )


# ---------------------------------------------------------------------------
# Member-facing status reads
# ---------------------------------------------------------------------------


def _set_status(db, membership_id, track_id, status):
    db.add(
        TournamentMembershipTrackStatus(
            membership_id=membership_id,
            track_id=track_id,
            status=status,
        )
    )
    db.commit()


def _td_membership(db, td_user, td_tournament):
    return (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == td_user.id,
            TournamentMembership.tournament_id == td_tournament.id,
        )
        .one()
    )


def test_member_reads_their_own_track_statuses(client, db, td_user, td_tournament):
    """members/me/ carries them so a member sees their own without
    manage_tournament, and with the track name resolved."""
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Test Writing").json()
    membership = _td_membership(db, td_user, td_tournament)
    _set_status(db, membership.id, track["id"], "confirmed")

    res = client.get(f"/tournaments/{td_tournament.id}/members/me/")
    assert res.status_code == 200
    entry = next(s for s in res.json()["track_statuses"] if s["track_id"] == track["id"])
    assert entry == {
        "track_id": track["id"],
        "name": "Test Writing",
        "is_archived": False,
        "status": "confirmed",
        "updated_at": entry["updated_at"],
    }


def test_member_detail_carries_track_statuses(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Day 1").json()
    membership = _td_membership(db, td_user, td_tournament)
    _set_status(db, membership.id, track["id"], "interested")

    res = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/")
    assert res.status_code == 200
    statuses = {(s["name"], s["status"]) for s in res.json()["track_statuses"]}
    # The unanswered "Main" track pads in as pending — absence would be
    # ambiguous with "this track doesn't exist".
    assert statuses == {("Day 1", "interested"), ("Main", "pending")}


def test_pending_delete_track_drops_out_of_member_statuses(client, db, td_user, td_tournament):
    """A track on its way out isn't something to show a member a status on —
    the row is about to be cascaded away regardless."""
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Retired").json()
    membership = _td_membership(db, td_user, td_tournament)
    _set_status(db, membership.id, track["id"], "confirmed")
    _track_form_field(db, td_user, td_tournament.id, track["id"])
    client.delete(f"/tournaments/{td_tournament.id}/tracks/{track['id']}/")

    res = client.get(f"/tournaments/{td_tournament.id}/members/me/")
    assert res.status_code == 200
    assert track["id"] not in [s["track_id"] for s in res.json()["track_statuses"]]


# ---------------------------------------------------------------------------
# A simple tournament's sole track is named after the tournament
# ---------------------------------------------------------------------------


def _sole_track(db, tournament_id: int) -> TournamentTrack:
    db.expire_all()
    return (
        db.query(TournamentTrack)
        .filter(
            TournamentTrack.tournament_id == tournament_id,
            TournamentTrack.is_archived.is_(False),
        )
        .one()
    )


def test_renaming_a_simple_tournament_renames_its_track(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    client.patch(f"/tournaments/{td_tournament.id}/", json={"name": "SoCal State Tournament"})
    assert _sole_track(db, td_tournament.id).name == "SoCal State Tournament"

    # The short name wins once there is one, and the full name returns without it.
    client.patch(f"/tournaments/{td_tournament.id}/", json={"short_name": "SoCal States"})
    assert _sole_track(db, td_tournament.id).name == "SoCal States"
    client.patch(f"/tournaments/{td_tournament.id}/", json={"short_name": None})
    assert _sole_track(db, td_tournament.id).name == "SoCal State Tournament"


def test_a_simple_tournaments_track_keeps_the_tournament_name(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _sole_track(db, td_tournament.id)
    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track.id}/", json={"name": "Day 1"}
    )
    assert response.status_code == 200
    assert response.json()["name"] == td_tournament.name


def test_deleting_down_to_one_track_renames_it_and_takes_its_events(
    client, db, td_user, td_tournament
):
    login(client, "td@test.com", "tdpass")
    extra = _create_track(client, td_tournament.id, "Test Writing").json()
    # Taken off every track while there were two; an event on the deleted
    # track would block the delete instead.
    stranded = TournamentEvent(tournament_id=td_tournament.id, name="Codebusters", division="C")
    db.add(stranded)
    db.commit()
    # Two tracks: names are the TD's own.
    assert {
        t.name for t in db.query(TournamentTrack).filter_by(tournament_id=td_tournament.id)
    } == {"Main", "Test Writing"}

    assert (
        client.delete(f"/tournaments/{td_tournament.id}/tracks/{extra['id']}/").status_code == 200
    )
    sole = _sole_track(db, td_tournament.id)
    assert sole.name == td_tournament.name
    assert [d.track_id for d in db.get(TournamentEvent, stranded.id).track_details] == [sole.id]


# ---------------------------------------------------------------------------
# reassign_assignments: changing a track's default role moves the people
# staffed in the old one, in the same commit.
# ---------------------------------------------------------------------------
def _role(db, tournament, label) -> TournamentRole:
    return db.query(TournamentRole).filter_by(tournament_id=tournament.id, label=label).one()


def _event_on(db, tournament, track_id, name="Anatomy") -> TournamentEvent:
    event = TournamentEvent(tournament_id=tournament.id, name=name, division="C")
    db.add(event)
    db.flush()
    db.add(TournamentEventTrack(tournament_event_id=event.id, track_id=track_id))
    db.flush()
    return event


def _shift_on(db, tournament, track_id, label, hour) -> TournamentShift:
    start = datetime.combine(date.today(), time(hour), tzinfo=UTC)
    shift = TournamentShift(
        tournament_id=tournament.id,
        track_id=track_id,
        label=label,
        start=start,
        end=start + timedelta(hours=4),
    )
    db.add(shift)
    db.flush()
    return shift


def _staff(db, membership, event, track_id, role, shift=None) -> TournamentTrackAssignment:
    row = TournamentTrackAssignment(
        membership_id=membership.id,
        role_id=role.id,
        tournament_event_id=event.id,
        tournament_shift_id=shift.id if shift else None,
        tournament_track_id=track_id,
    )
    db.add(row)
    db.flush()
    return row


def _track_with_default(db, tournament, label="Volunteer") -> TournamentTrack:
    track = _sole_track(db, tournament.id)
    track.default_role_id = _role(db, tournament, label).id
    db.commit()
    return track


def _reassign(client, tournament, track, role, **extra):
    return client.patch(
        f"/tournaments/{tournament.id}/tracks/{track.id}/",
        json={"default_role_id": role.id, "reassign_assignments": True, **extra},
    )


def test_reassign_moves_only_bars_whose_only_role_is_the_old_default(
    client, db, td_user, td_tournament, other_user
):
    """Checked per bar, so one member can move on one event and stay on
    another."""
    track = _track_with_default(db, td_tournament)
    other_track = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
    db.add(other_track)
    db.flush()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")
    volunteer = _role(db, td_tournament, "Volunteer")
    runner = _role(db, td_tournament, "Runner")
    morning = _shift_on(db, td_tournament, track.id, "Morning", 8)
    afternoon = _shift_on(db, td_tournament, track.id, "Afternoon", 13)
    anatomy = _event_on(db, td_tournament, track.id)
    astronomy = _event_on(db, td_tournament, track.id, name="Astronomy")
    elsewhere = _event_on(db, td_tournament, other_track.id, name="Circuit Lab")
    moved = [
        _staff(db, membership, anatomy, track.id, volunteer, morning),
        _staff(db, membership, anatomy, track.id, volunteer, afternoon),
    ]
    mixed = [
        _staff(db, membership, astronomy, track.id, volunteer, morning),
        _staff(db, membership, astronomy, track.id, runner, afternoon),
    ]
    other_track_row = _staff(db, membership, elsewhere, other_track.id, volunteer)
    db.commit()
    login(client, "td@test.com", "tdpass")

    response = _reassign(client, td_tournament, track, _role(db, td_tournament, "Test Writer"))

    assert response.status_code == 200
    assert response.json()["default_role_id"] == _role(db, td_tournament, "Test Writer").id
    db.expire_all()
    assert [row.role.label for row in moved] == ["Test Writer", "Test Writer"]
    assert [row.role.label for row in mixed] == ["Volunteer", "Runner"]
    assert other_track_row.role.label == "Volunteer"
    # One entry for the member, though two of their rows moved.
    [entry] = db.query(AuditLogEntry).filter_by(action="assignment_updated")
    assert [(p["shift"], p["role"]) for p in entry.extra_data["removed"]] == [
        ("Morning", "Volunteer"),
        ("Afternoon", "Volunteer"),
    ]
    assert [(p["shift"], p["role"]) for p in entry.extra_data["added"]] == [
        ("Morning", "Test Writer"),
        ("Afternoon", "Test Writer"),
    ]


def test_reassign_leaves_a_bar_that_also_holds_the_new_role(
    client, db, td_user, td_tournament, other_user
):
    track = _track_with_default(db, td_tournament)
    membership = grant_role(db, td_tournament, other_user, "Volunteer")
    event = _event_on(db, td_tournament, track.id)
    _staff(db, membership, event, track.id, _role(db, td_tournament, "Volunteer"))
    _staff(db, membership, event, track.id, _role(db, td_tournament, "Runner"))
    db.commit()
    login(client, "td@test.com", "tdpass")

    response = _reassign(client, td_tournament, track, _role(db, td_tournament, "Runner"))

    assert response.status_code == 200
    rows = db.query(TournamentTrackAssignment).filter_by(tournament_event_id=event.id).all()
    assert sorted(row.role.label for row in rows) == ["Runner", "Volunteer"]


def test_without_the_flag_assignments_keep_their_role(
    client, db, td_user, td_tournament, other_user
):
    track = _track_with_default(db, td_tournament)
    membership = grant_role(db, td_tournament, other_user, "Volunteer")
    event = _event_on(db, td_tournament, track.id)
    row = _staff(db, membership, event, track.id, _role(db, td_tournament, "Volunteer"))
    db.commit()
    login(client, "td@test.com", "tdpass")

    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track.id}/",
        json={"default_role_id": _role(db, td_tournament, "Runner").id},
    )

    assert response.status_code == 200
    db.expire_all()
    assert row.role.label == "Volunteer"


def test_reassign_needs_manage_members(client, db, td_tournament, other_user):
    db.add(
        TournamentRole(
            tournament_id=td_tournament.id,
            label="Settings Only",
            permissions=["manage_tournament"],
            rank=25,
        )
    )
    db.commit()
    track = _track_with_default(db, td_tournament)
    membership = grant_role(db, td_tournament, other_user, "Settings Only")
    event = _event_on(db, td_tournament, track.id)
    row = _staff(db, membership, event, track.id, _role(db, td_tournament, "Volunteer"))
    db.commit()
    login(client, "other@test.com", "otherpass")

    response = _reassign(client, td_tournament, track, _role(db, td_tournament, "Runner"))

    assert response.status_code == 403
    db.expire_all()
    assert track.default_role_id == _role(db, td_tournament, "Volunteer").id
    assert row.role.label == "Volunteer"


def test_reassign_is_rank_checked_before_anything_changes(client, db, td_tournament, other_user):
    db.add(
        TournamentRole(
            tournament_id=td_tournament.id,
            label="Track Manager",
            permissions=["manage_tournament", "manage_members"],
            rank=25,
        )
    )
    db.commit()
    track = _track_with_default(db, td_tournament)
    membership = grant_role(db, td_tournament, other_user, "Track Manager")
    event = _event_on(db, td_tournament, track.id)
    row = _staff(db, membership, event, track.id, _role(db, td_tournament, "Volunteer"))
    db.commit()
    login(client, "other@test.com", "otherpass")

    response = _reassign(
        client, td_tournament, track, _role(db, td_tournament, "Tournament Director")
    )

    assert response.status_code == 403
    db.expire_all()
    assert track.default_role_id == _role(db, td_tournament, "Volunteer").id
    assert row.role.label == "Volunteer"


def test_reassign_needs_a_new_default_role(client, db, td_user, td_tournament):
    track = _track_with_default(db, td_tournament)
    login(client, "td@test.com", "tdpass")

    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track.id}/",
        json={"reassign_assignments": True},
    )

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Zone default role
# ---------------------------------------------------------------------------


def test_zone_role_is_set_and_cleared_separately_from_the_default_role(
    client, db, td_user, td_tournament
):
    track = _track_with_default(db, td_tournament)
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}/tracks/{track.id}/"
    runner = _role(db, td_tournament, "Runner").id

    body = client.patch(url, json={"zone_default_role_id": runner}).json()
    assert body["zone_default_role_id"] == runner
    assert body["default_role_id"] == _role(db, td_tournament, "Volunteer").id

    assert (
        client.patch(url, json={"zone_default_role_id": None}).json()["zone_default_role_id"]
        is None
    )


def test_zone_role_must_be_a_role_of_this_tournament(client, db, td_user, td_tournament):
    track = _sole_track(db, td_tournament.id)
    login(client, "td@test.com", "tdpass")
    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track.id}/",
        json={"zone_default_role_id": 999999},
    )
    assert response.status_code == 404


def _div_b_event(db, tournament) -> None:
    db.add(TournamentEvent(tournament_id=tournament.id, name="Anatomy", division="B"))
    db.commit()


def test_cannot_drop_a_division_events_are_in(client, db, td_user, td_tournament):
    _div_b_event(db, td_tournament)
    main = _sole_track(db, td_tournament.id)
    login(client, "td@test.com", "tdpass")

    url = f"/tournaments/{td_tournament.id}/tracks/{main.id}/"
    response = client.patch(url, json={"division": ["C"]})
    assert response.status_code == 409
    assert "1 Division B event(s)" in response.json()["detail"]
    assert client.get(f"/tournaments/{td_tournament.id}/tracks/").json()[0]["division"] == [
        "B",
        "C",
    ]


def test_a_division_another_primary_track_keeps_can_be_dropped(client, db, td_user, td_tournament):
    _div_b_event(db, td_tournament)
    main = _sole_track(db, td_tournament.id)
    login(client, "td@test.com", "tdpass")
    assert _create_track(client, td_tournament.id, "Day 2", **_primary_fields()).status_code == 201

    response = client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{main.id}/", json={"division": ["C"]}
    )
    assert response.status_code == 200, response.text


def test_cannot_demote_or_delete_the_track_holding_a_division_events_are_in(
    client, db, td_user, td_tournament
):
    _div_b_event(db, td_tournament)
    main = _sole_track(db, td_tournament.id)
    login(client, "td@test.com", "tdpass")
    fields = _primary_fields(division=["C"])
    assert _create_track(client, td_tournament.id, "Day 2", **fields).status_code == 201

    assert _demote(client, td_tournament.id, main.id).status_code == 409
    response = client.delete(f"/tournaments/{td_tournament.id}/tracks/{main.id}/")
    assert response.status_code == 409
    assert "Division B" in response.json()["detail"]


def test_cannot_move_a_tracks_dates_away_from_its_shifts(client, db, td_user, td_tournament):
    main = _sole_track(db, td_tournament.id)
    _shift_on(db, td_tournament, main.id, "Afternoon", 20)
    db.commit()
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}/tracks/{main.id}/"

    later = str(date.today() + timedelta(days=30))
    response = client.patch(url, json={"start_date": later, "end_date": later})
    assert response.status_code == 409
    assert "1 shift(s)" in response.json()["detail"]

    longer = str(date.today() + timedelta(days=1))
    assert client.patch(url, json={"end_date": longer}).status_code == 200


def test_track_changes_are_logged_by_name(client, td_user, td_tournament, db):
    university = University(name="Test University")
    db.add(university)
    db.commit()
    role = db.query(TournamentRole).filter_by(tournament_id=td_tournament.id).first()
    login(client, "td@test.com", "tdpass")
    track = _create_track(client, td_tournament.id, "Day 2", **_primary_fields()).json()
    url = f"/tournaments/{td_tournament.id}/tracks/{track['id']}/"
    patch = {
        "name": "Finals",
        "location": None,
        "university_id": university.id,
        "default_role_id": role.id,
        "end_date": track["start_date"],
    }
    client.patch(url, json=patch)
    client.patch(url, json=patch)

    entries = db.query(AuditLogEntry).order_by(AuditLogEntry.id).all()
    assert [(e.action, e.target_id, e.extra_data) for e in entries] == [
        ("track_created", track["id"], {"name": "Day 2"}),
        (
            "track_updated",
            track["id"],
            {
                "name": "Finals",
                "changes": [
                    {"field": "name", "old": "Day 2", "new": "Finals"},
                    {"field": "end_date", "old": track["end_date"], "new": track["start_date"]},
                    {"field": "university", "old": None, "new": "Test University"},
                    {"field": "location", "old": "Somewhere", "new": None},
                    {"field": "default_role", "old": None, "new": role.label},
                ],
            },
        ),
    ]
