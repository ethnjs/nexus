"""Tests for /tournaments/{tournament_id}/zones/ and /zone-assignments/.

The resolution itself is covered in tests/core/test_zones.py; these cover the
routes around it — validation, the rules-versus-contents split in the response,
and staffing.
"""

from app.core.tournament.permissions import MANAGE_MEMBERS
from app.models.models import AuditLogEntry, TournamentRole
from tests.conftest import grant_role, login, primary_track_id


def _track(db, tournament):
    return primary_track_id(db, tournament.id)


def _day(client, tournament_id, name="Day 2"):
    """Another competition day."""
    return client.post(
        f"/tournaments/{tournament_id}/tracks/",
        json={"name": name, "is_primary": True, "division": ["C"]},
    ).json()["id"]


def _set_zone_role(client, tournament_id, track_id, role_id):
    response = client.patch(
        f"/tournaments/{tournament_id}/tracks/{track_id}/",
        json={"zone_default_role_id": role_id},
    )
    assert response.status_code == 200, response.text


def _building(client, tournament_id, track_ids, name="Rowland Hall"):
    return client.post(
        f"/tournaments/{tournament_id}/buildings/",
        json={
            "name": name,
            "track_ids": track_ids,
        },
    ).json()


def _room(client, tournament_id, building_id, name):
    rooms = client.post(
        f"/tournaments/{tournament_id}/buildings/{building_id}/rooms/",
        json={"names": [name]},
    ).json()
    return next(room["id"] for room in rooms if room["name"] == name)


def _event(client, tournament_id, track_id, name="Anatomy", building_id=None, floor=None):
    """Placed in a room of its own in `building_id`, named after the event."""
    detail = {"track_id": track_id}
    if building_id is not None:
        detail["room_ids"] = [_room(client, tournament_id, building_id, name)]
    if floor is not None:
        detail["floor"] = floor
    response = client.post(
        f"/tournaments/{tournament_id}/events/",
        json={
            "tournament_id": tournament_id,
            "name": name,
            "division": "C",
            "track_details": [detail],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _zone(client, tournament_id, track_id, name="North", **overrides):
    payload = {"track_id": track_id, "name": name}
    payload.update(overrides)
    return client.post(f"/tournaments/{tournament_id}/zones/", json=payload)


def _coverage(client, tournament_id, track_id):
    return client.get(f"/tournaments/{tournament_id}/zones/?track_id={track_id}").json()


def _role(client, tournament_id, label):
    roles = client.get(f"/tournaments/{tournament_id}/roles/").json()
    return next(r for r in roles if r["label"] == label)["id"]


# ---------------------------------------------------------------------------
# Zone CRUD
# ---------------------------------------------------------------------------


def test_create_zone(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    response = _zone(client, td_tournament.id, track)
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "North"
    assert body["track_id"] == track
    assert body["members"] == []
    assert body["event_ids"] == []


def test_zone_names_are_unique_per_track(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    assert _zone(client, td_tournament.id, track).status_code == 201
    assert _zone(client, td_tournament.id, track).status_code == 409


def test_the_same_zone_name_is_fine_on_another_track(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    day1 = _track(db, td_tournament)
    day2 = _day(client, td_tournament.id)
    assert _zone(client, td_tournament.id, day1).status_code == 201
    assert _zone(client, td_tournament.id, day2).status_code == 201


def test_a_zone_needs_a_competition_day(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    writing = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()["id"]
    response = _zone(client, td_tournament.id, writing)
    assert response.status_code == 422
    assert "competition day" in response.json()["detail"]


def test_rename_zone(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    zone = _zone(client, td_tournament.id, track).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/zones/{zone['id']}/",
        json={"name": "North Wing"},
    ).json()
    assert body["name"] == "North Wing"


def test_delete_zone(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    zone = _zone(client, td_tournament.id, track).json()
    assert client.delete(f"/tournaments/{td_tournament.id}/zones/{zone['id']}/").status_code == 204
    assert _coverage(client, td_tournament.id, track)["zones"] == []


# ---------------------------------------------------------------------------
# Rules versus contents
# ---------------------------------------------------------------------------


def test_members_are_rules_and_event_ids_are_contents(client, db, td_user, td_tournament):
    """The distinction the response exists to make: one is what the TD drew,
    the other is what it currently resolves to."""
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    anatomy = _event(client, td_tournament.id, track, "Anatomy", building["id"], "2")
    chem = _event(client, td_tournament.id, track, "Chemistry", building["id"], "1")

    body = _zone(
        client,
        td_tournament.id,
        track,
        members=[
            {"kind": "building", "building_id": building["id"]},
        ],
    ).json()

    assert len(body["members"]) == 1
    assert body["members"][0]["building_name"] == "Rowland Hall"
    assert sorted(body["event_ids"]) == sorted([anatomy["id"], chem["id"]])


def test_moving_an_event_changes_contents_with_no_zone_edit(
    client,
    db,
    td_user,
    td_tournament,
):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    rowland = _building(client, td_tournament.id, [track])
    steinhaus = _building(client, td_tournament.id, [track], name="Steinhaus")
    anatomy = _event(client, td_tournament.id, track, "Anatomy", rowland["id"], "2")

    _zone(
        client,
        td_tournament.id,
        track,
        "North",
        members=[
            {"kind": "building", "building_id": rowland["id"]},
        ],
    )
    _zone(
        client,
        td_tournament.id,
        track,
        "South",
        members=[
            {"kind": "building", "building_id": steinhaus["id"]},
        ],
    )
    assert _coverage(client, td_tournament.id, track)["zones"][0]["event_ids"] == [anatomy["id"]]

    client.patch(
        f"/tournaments/{td_tournament.id}/events/{anatomy['id']}/",
        json={
            "track_details": [
                {
                    "track_id": track,
                    "room_ids": [_room(client, td_tournament.id, steinhaus["id"], "105")],
                    "floor": "1",
                },
            ]
        },
    )

    zones = {z["name"]: z for z in _coverage(client, td_tournament.id, track)["zones"]}
    assert zones["North"]["event_ids"] == []
    assert zones["South"]["event_ids"] == [anatomy["id"]]


def test_an_explicit_event_rule_outranks_a_building_rule(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    anatomy = _event(client, td_tournament.id, track, "Anatomy", building["id"], "2")

    _zone(
        client,
        td_tournament.id,
        track,
        "North",
        members=[
            {"kind": "building", "building_id": building["id"]},
        ],
    )
    _zone(
        client,
        td_tournament.id,
        track,
        "South",
        members=[
            {"kind": "event", "tournament_event_id": anatomy["id"]},
        ],
    )

    zones = {z["name"]: z for z in _coverage(client, td_tournament.id, track)["zones"]}
    assert zones["North"]["event_ids"] == []
    assert zones["South"]["event_ids"] == [anatomy["id"]]


# ---------------------------------------------------------------------------
# Coverage gaps
# ---------------------------------------------------------------------------


def test_unzoned_and_unplaced_are_reported_separately(client, db, td_user, td_tournament):
    """Different problems with different fixes — one wants a rule, the other
    wants a location."""
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    covered_b = _building(client, td_tournament.id, [track])
    other_b = _building(client, td_tournament.id, [track], name="Steinhaus")

    covered = _event(client, td_tournament.id, track, "Anatomy", covered_b["id"], "2")
    placed_but_unzoned = _event(client, td_tournament.id, track, "Chemistry", other_b["id"], "1")
    unplaced = _event(client, td_tournament.id, track, "Write-ups")

    _zone(
        client,
        td_tournament.id,
        track,
        "North",
        members=[
            {"kind": "building", "building_id": covered_b["id"]},
        ],
    )

    body = _coverage(client, td_tournament.id, track)
    assert covered["id"] not in body["unzoned_event_ids"]
    assert placed_but_unzoned["id"] in body["unzoned_event_ids"]
    assert unplaced["id"] in body["unzoned_event_ids"]
    # Only the one with no building at all shows up here.
    assert body["unplaced_event_ids"] == [unplaced["id"]]


def test_an_unplaced_event_can_still_be_zoned_explicitly(client, db, td_user, td_tournament):
    """Which is why unplaced isn't a subset of unzoned."""
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    floating = _event(client, td_tournament.id, track, "Write-ups")
    _zone(
        client,
        td_tournament.id,
        track,
        "North",
        members=[
            {"kind": "event", "tournament_event_id": floating["id"]},
        ],
    )

    body = _coverage(client, td_tournament.id, track)
    assert floating["id"] not in body["unzoned_event_ids"]
    assert floating["id"] in body["unplaced_event_ids"]


# ---------------------------------------------------------------------------
# Rule validation
# ---------------------------------------------------------------------------


def test_a_malformed_rule_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    response = _zone(
        client,
        td_tournament.id,
        track,
        members=[
            {"kind": "building", "building_id": building["id"], "floor": "2"},
        ],
    )
    assert response.status_code == 422


def test_a_floor_rule_needs_a_floor(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    assert (
        _zone(
            client,
            td_tournament.id,
            track,
            members=[
                {"kind": "floor", "building_id": building["id"]},
            ],
        ).status_code
        == 422
    )


def test_a_building_not_on_this_track_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    other = _day(client, td_tournament.id)
    building = _building(client, td_tournament.id, [other])

    response = _zone(
        client,
        td_tournament.id,
        track,
        members=[
            {"kind": "building", "building_id": building["id"]},
        ],
    )
    assert response.status_code == 422
    assert "not available on this track" in response.json()["detail"]


def test_an_event_not_on_this_track_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    other = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()["id"]
    event = _event(client, td_tournament.id, other, "Write-ups")

    response = _zone(
        client,
        td_tournament.id,
        track,
        members=[
            {"kind": "event", "tournament_event_id": event["id"]},
        ],
    )
    assert response.status_code == 422
    assert "does not run on this track" in response.json()["detail"]


def test_a_room_rule_fills_in_its_building_and_claims_its_events(
    client, db, td_user, td_tournament
):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    anatomy = _event(client, td_tournament.id, track, "Anatomy", building["id"])
    _event(client, td_tournament.id, track, "Chemistry", building["id"])
    room = anatomy["track_details"][0]["room_ids"][0]

    body = _zone(
        client,
        td_tournament.id,
        track,
        members=[{"kind": "room", "room_id": room}],
    ).json()

    assert body["members"][0]["building_id"] == building["id"]
    assert body["members"][0]["room_name"] == "Anatomy"
    assert body["event_ids"] == [anatomy["id"]]


def test_an_unknown_room_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    response = _zone(
        client,
        td_tournament.id,
        track,
        members=[{"kind": "room", "room_id": 999999}],
    )
    assert response.status_code == 422
    assert "not found" in response.json()["detail"]


def test_a_room_in_a_building_not_on_this_track_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [_day(client, td_tournament.id)])
    room = _room(client, td_tournament.id, building["id"], "210")

    response = _zone(
        client,
        td_tournament.id,
        track,
        members=[{"kind": "room", "room_id": room}],
    )
    assert response.status_code == 422
    assert "not available on this track" in response.json()["detail"]


def test_two_zones_cannot_claim_the_same_room(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    room = _room(client, td_tournament.id, building["id"], "210")
    rule = [{"kind": "room", "room_id": room}]

    assert _zone(client, td_tournament.id, track, "North", members=rule).status_code == 201
    assert _zone(client, td_tournament.id, track, "South", members=rule).status_code == 409


def test_repeating_a_rule_in_one_payload_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    response = _zone(
        client,
        td_tournament.id,
        track,
        members=[
            {"kind": "building", "building_id": building["id"]},
            {"kind": "building", "building_id": building["id"]},
        ],
    )
    assert response.status_code == 422


def test_two_zones_cannot_claim_the_same_building(client, db, td_user, td_tournament):
    """The partial unique index, surfaced as a 409 rather than a 500."""
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    assert (
        _zone(
            client,
            td_tournament.id,
            track,
            "North",
            members=[
                {"kind": "building", "building_id": building["id"]},
            ],
        ).status_code
        == 201
    )

    response = _zone(
        client,
        td_tournament.id,
        track,
        "South",
        members=[
            {"kind": "building", "building_id": building["id"]},
        ],
    )
    assert response.status_code == 409
    assert "already claims" in response.json()["detail"]


def test_members_are_whole_set_on_patch(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    rowland = _building(client, td_tournament.id, [track])
    steinhaus = _building(client, td_tournament.id, [track], name="Steinhaus")
    zone = _zone(
        client,
        td_tournament.id,
        track,
        members=[
            {"kind": "building", "building_id": rowland["id"]},
        ],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/zones/{zone['id']}/",
        json={"members": [{"kind": "building", "building_id": steinhaus["id"]}]},
    ).json()
    assert [m["building_id"] for m in body["members"]] == [steinhaus["id"]]


def test_omitting_members_on_patch_leaves_them_alone(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    zone = _zone(
        client,
        td_tournament.id,
        track,
        members=[
            {"kind": "building", "building_id": building["id"]},
        ],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/zones/{zone['id']}/",
        json={"name": "Renamed"},
    ).json()
    assert len(body["members"]) == 1


# ---------------------------------------------------------------------------
# Zone assignments
# ---------------------------------------------------------------------------


def test_assigning_a_member_uses_the_tracks_zone_role(
    client,
    db,
    td_user,
    other_user,
    td_tournament,
):
    """Not the track's default_role_id, which is for placing someone on the
    track itself."""
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    runner = _role(client, td_tournament.id, "Runner")
    client.patch(
        f"/tournaments/{td_tournament.id}/tracks/{track}/",
        json={"default_role_id": _role(client, td_tournament.id, "Volunteer")},
    )
    _set_zone_role(client, td_tournament.id, track, runner)
    zone = _zone(client, td_tournament.id, track).json()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")

    response = client.post(
        f"/tournaments/{td_tournament.id}/zone-assignments/",
        json={
            "zone_id": zone["id"],
            "membership_id": membership.id,
        },
    )
    assert response.status_code == 201
    assert response.json()["role"]["label"] == "Runner"
    assert response.json()["zone_name"] == "North"


def test_assigning_grants_a_role_the_member_lacks(
    client,
    db,
    td_user,
    other_user,
    td_tournament,
):
    """Same one-action behaviour event assignments have — no detour through
    the roster."""
    from app.models.models import TournamentTrackAssignment

    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    runner = _role(client, td_tournament.id, "Runner")
    _set_zone_role(client, td_tournament.id, track, runner)
    zone = _zone(client, td_tournament.id, track).json()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")

    client.post(
        f"/tournaments/{td_tournament.id}/zone-assignments/",
        json={
            "zone_id": zone["id"],
            "membership_id": membership.id,
        },
    )
    db.expire_all()
    held = {
        row.role_id
        for row in db.query(TournamentTrackAssignment).filter_by(
            membership_id=membership.id,
        )
    }
    assert runner in held


def test_assigning_refuses_a_role_with_permissions_the_actor_lacks(
    client,
    db,
    td_user,
    other_user,
    td_tournament,
):
    from app.models.models import TournamentRole, TournamentTrackAssignment

    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    runner = _role(client, td_tournament.id, "Runner")
    _set_zone_role(client, td_tournament.id, track, runner)
    zone = _zone(client, td_tournament.id, track).json()
    db.query(TournamentRole).filter_by(id=runner).one().permissions = ["manage_tournament"]
    membership = grant_role(db, td_tournament, other_user, "Volunteer Coordinator")
    login(client, "other@test.com", "otherpass")

    response = client.post(
        f"/tournaments/{td_tournament.id}/zone-assignments/",
        json={"zone_id": zone["id"], "membership_id": membership.id},
    )
    assert response.status_code == 403
    assert not db.query(TournamentTrackAssignment).filter_by(role_id=runner).count()


def test_a_day_with_no_zone_role_needs_one_named(
    client,
    db,
    td_user,
    other_user,
    td_tournament,
):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    zone = _zone(client, td_tournament.id, track).json()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")
    url = f"/tournaments/{td_tournament.id}/zone-assignments/"
    body = {"zone_id": zone["id"], "membership_id": membership.id}

    response = client.post(url, json=body)
    assert response.status_code == 422
    assert "no zone role" in response.json()["detail"]

    runner = _role(client, td_tournament.id, "Runner")
    response = client.post(url, json={**body, "role_id": runner})
    assert response.status_code == 201
    assert response.json()["role"]["label"] == "Runner"


def test_the_same_member_and_role_cannot_be_added_twice(
    client,
    db,
    td_user,
    other_user,
    td_tournament,
):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    _set_zone_role(client, td_tournament.id, track, _role(client, td_tournament.id, "Runner"))
    zone = _zone(client, td_tournament.id, track).json()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")
    body = {"zone_id": zone["id"], "membership_id": membership.id}

    assert (
        client.post(
            f"/tournaments/{td_tournament.id}/zone-assignments/",
            json=body,
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/tournaments/{td_tournament.id}/zone-assignments/",
            json=body,
        ).status_code
        == 409
    )


def test_zone_assignments_filter_by_track(client, db, td_user, other_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    day1 = _track(db, td_tournament)
    day2 = _day(client, td_tournament.id)
    runner = _role(client, td_tournament.id, "Runner")
    for day in (day1, day2):
        _set_zone_role(client, td_tournament.id, day, runner)
    zone1 = _zone(client, td_tournament.id, day1, "North").json()
    zone2 = _zone(client, td_tournament.id, day2, "North").json()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")

    for zone in (zone1, zone2):
        client.post(
            f"/tournaments/{td_tournament.id}/zone-assignments/",
            json={
                "zone_id": zone["id"],
                "membership_id": membership.id,
            },
        )

    rows = client.get(f"/tournaments/{td_tournament.id}/zone-assignments/?track_id={day1}").json()
    assert [r["zone_id"] for r in rows] == [zone1["id"]]
    assert len(client.get(f"/tournaments/{td_tournament.id}/zone-assignments/").json()) == 2


def test_deleting_a_zone_removes_its_assignments(
    client,
    db,
    td_user,
    other_user,
    td_tournament,
):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    _set_zone_role(client, td_tournament.id, track, _role(client, td_tournament.id, "Runner"))
    zone = _zone(client, td_tournament.id, track).json()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")
    client.post(
        f"/tournaments/{td_tournament.id}/zone-assignments/",
        json={
            "zone_id": zone["id"],
            "membership_id": membership.id,
        },
    )

    client.delete(f"/tournaments/{td_tournament.id}/zones/{zone['id']}/")
    assert client.get(f"/tournaments/{td_tournament.id}/zone-assignments/").json() == []


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


def test_zone_routes_deny_volunteers(client, db, td_user, other_tournament):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    base = f"/tournaments/{other_tournament.id}/zones/"
    assert client.get(f"{base}?track_id=1").status_code == 403
    assert client.post(base, json={"track_id": 1, "name": "Sneaky"}).status_code == 403
    assert client.patch(f"{base}1/", json={"name": "Nope"}).status_code == 403
    assert client.delete(f"{base}1/").status_code == 403


def test_zone_assignment_routes_require_manage_members(client, db, td_user, other_tournament):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    base = f"/tournaments/{other_tournament.id}/zone-assignments/"
    assert client.get(base).status_code == 403
    assert client.post(base, json={"zone_id": 1, "membership_id": 1}).status_code == 403
    assert client.delete(f"{base}1/").status_code == 403


def test_manage_members_alone_can_list_zones_but_not_edit_them(
    client, db, td_user, other_tournament
):
    db.add(
        TournamentRole(
            tournament_id=other_tournament.id,
            label="Roster Only",
            permissions=[MANAGE_MEMBERS],
            rank=25,
        )
    )
    db.commit()
    grant_role(db, other_tournament, td_user, "Roster Only")
    login(client, "td@test.com", "tdpass")
    base = f"/tournaments/{other_tournament.id}/zones/"
    track = _track(db, other_tournament)

    assert client.get(f"{base}?track_id={track}").status_code == 200
    assert client.post(base, json={"track_id": track, "name": "Sneaky"}).status_code == 403
    assert client.patch(f"{base}1/", json={"name": "Nope"}).status_code == 403
    rule = {"kind": "event", "tournament_event_id": 1}
    assert client.post(f"{base}1/rules/", json=rule).status_code == 403
    assert client.delete(f"{base}1/").status_code == 403


def test_archived_tournament_blocks_zone_writes(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    zone = _zone(client, td_tournament.id, track).json()
    td_tournament.is_archived = True
    db.commit()

    base = f"/tournaments/{td_tournament.id}/zones/"
    assert client.get(f"{base}?track_id={track}").status_code == 200
    assert client.post(base, json={"track_id": track, "name": "Later"}).status_code == 403
    assert client.patch(f"{base}{zone['id']}/", json={"name": "Nope"}).status_code == 403
    assert client.delete(f"{base}{zone['id']}/").status_code == 403


def test_adding_a_rule_keeps_the_ones_already_there(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    anatomy = _event(client, td_tournament.id, track, "Anatomy")
    chem = _event(client, td_tournament.id, track, "Chemistry")
    first = {"kind": "event", "tournament_event_id": anatomy["id"]}
    zone = _zone(client, td_tournament.id, track, members=[first]).json()

    response = client.patch(
        f"/tournaments/{td_tournament.id}/zones/{zone['id']}/",
        json={"members": [first, {"kind": "event", "tournament_event_id": chem["id"]}]},
    )
    assert response.status_code == 200, response.text
    assert sorted(response.json()["event_ids"]) == sorted([anatomy["id"], chem["id"]])


def _add_rule(client, tournament_id, zone_id, rule):
    return client.post(f"/tournaments/{tournament_id}/zones/{zone_id}/rules/", json=rule)


def test_adding_a_rule_another_zone_holds_moves_it(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    anatomy = _event(client, td_tournament.id, track, "Anatomy", building_id=building["id"])
    rule = {"kind": "building", "building_id": building["id"]}
    north = _zone(client, td_tournament.id, track, "North", members=[rule]).json()
    south = _zone(client, td_tournament.id, track, "South").json()

    response = _add_rule(client, td_tournament.id, south["id"], rule)
    assert response.status_code == 200, response.text
    assert response.json()["event_ids"] == [anatomy["id"]]

    zones = {z["name"]: z for z in _coverage(client, td_tournament.id, track)["zones"]}
    assert zones["North"]["members"] == []
    assert zones["North"]["event_ids"] == []
    assert [m["building_id"] for m in zones["South"]["members"]] == [building["id"]]
    assert north["id"] == zones["North"]["id"]


def test_adding_a_rule_keeps_the_zones_other_rules(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    room = _room(client, td_tournament.id, building["id"], "210")
    zone = _zone(
        client,
        td_tournament.id,
        track,
        members=[{"kind": "floor", "building_id": building["id"], "floor": "3"}],
    ).json()

    response = _add_rule(client, td_tournament.id, zone["id"], {"kind": "room", "room_id": room})
    assert response.status_code == 200, response.text
    assert sorted(m["kind"] for m in response.json()["members"]) == ["floor", "room"]


def test_adding_a_rule_the_zone_already_holds_changes_nothing(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    rule = {"kind": "building", "building_id": building["id"]}
    zone = _zone(client, td_tournament.id, track, members=[rule]).json()

    response = _add_rule(client, td_tournament.id, zone["id"], rule)
    assert response.status_code == 200, response.text
    assert len(response.json()["members"]) == 1


def test_adding_a_rule_validates_it_against_the_zones_track(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    other_day = _day(client, td_tournament.id)
    building = _building(client, td_tournament.id, [other_day])
    zone = _zone(client, td_tournament.id, track).json()

    response = _add_rule(
        client, td_tournament.id, zone["id"], {"kind": "building", "building_id": building["id"]}
    )
    assert response.status_code == 422


def test_zone_changes_and_coverage_are_logged(client, db, td_user, other_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track = _track(db, td_tournament)
    building = _building(client, td_tournament.id, [track])
    event = _event(client, td_tournament.id, track)
    north = _zone(client, td_tournament.id, track).json()
    south = _zone(client, td_tournament.id, track, "South").json()
    url = f"/tournaments/{td_tournament.id}/zones"
    rules = [
        {"kind": "floor", "building_id": building["id"], "floor": "2"},
        {"kind": "event", "tournament_event_id": event["id"]},
    ]
    client.patch(f"{url}/{north['id']}/", json={"members": rules})
    client.patch(f"{url}/{north['id']}/", json={"members": rules})
    # Moves the rule out of North, so both zones changed.
    client.post(f"{url}/{south['id']}/rules/", json=rules[0])
    member = grant_role(db, td_tournament, other_user, "Volunteer")
    runner = _role(client, td_tournament.id, "Runner")
    client.post(
        f"/tournaments/{td_tournament.id}/zone-assignments/",
        json={"zone_id": south["id"], "membership_id": member.id, "role_id": runner},
    )
    client.delete(f"{url}/{north['id']}/")

    entries = (
        db.query(AuditLogEntry)
        .filter(AuditLogEntry.action.like("zone_%") | AuditLogEntry.action.like("assignment_%"))
        .order_by(AuditLogEntry.id)
        .all()
    )
    logged = [(e.action, e.extra_data) for e in entries]
    floor, anatomy = "Rowland Hall floor 2", "Anatomy C"

    def contents(name, old, new):
        changes = [{"field": "contents", "old": old, "new": new}]
        return ("zone_updated", {"name": name, "track": "Main", "changes": changes})

    assert logged[:5] == [
        ("zone_created", {"name": "North", "track": "Main"}),
        ("zone_created", {"name": "South", "track": "Main"}),
        contents("North", [], [anatomy, floor]),
        contents("North", [anatomy, floor], [anatomy]),
        contents("South", [], [floor]),
    ]
    assert (logged[5][0], logged[5][1]["added"]) == (
        "assignment_created",
        [{"zone": "South", "track": "Main", "role": "Runner"}],
    )
    assert logged[6:] == [("zone_deleted", {"name": "North", "track": "Main"})]
