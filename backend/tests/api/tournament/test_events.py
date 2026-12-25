"""Tests for /tournaments/{tournament_id}/events endpoints (TournamentEvent model)."""

from datetime import date, timedelta

import pytest

from app.core.tournament.event_fields import ALL_GROUPS
from app.models.models import AuditLogEntry, SeasonEvent, TournamentRole
from tests.conftest import grant_role, login, primary_track_id

# td_tournament spans [today, today + 1 day] — event/shift times must fall
# within that window now that tournament-bounds validation exists.
EVENT_DATE = date.today().isoformat()
BEFORE_TOURNAMENT = (date.today() - timedelta(days=1)).isoformat()
AFTER_TOURNAMENT = (date.today() + timedelta(days=3)).isoformat()


def _make_event(client, tournament_id, **overrides):
    payload = {
        "tournament_id": tournament_id,
        "name": "Boomilever",
        "division": "C",
    }
    payload.update(overrides)
    return client.post(f"/tournaments/{tournament_id}/events/", json=payload)


def _make_shift(client, tournament_id, **overrides):
    tracks = client.get(f"/tournaments/{tournament_id}/tracks/?public=true").json()
    payload = {
        "track_id": next(t for t in tracks if t["is_primary"])["id"],
        "label": "Shift 1",
        "start": EVENT_DATE + "T08:00:00Z",
        "end": EVENT_DATE + "T12:00:00Z",
    }
    payload.update(overrides)
    return client.post(f"/tournaments/{tournament_id}/shifts/", json=payload)


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_event_minimal(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = _make_event(client, td_tournament.id)
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Boomilever"
    assert data["division"] == "C"
    assert data["tournament_id"] == td_tournament.id
    assert data["event_type"] == "standard"
    assert data["format"] is None
    assert data["has_impound"] is False
    assert data["has_self_schedule"] is False


def test_a_simple_tournaments_event_stays_on_its_track(client, db, td_user, td_tournament):
    """Its UI has no track controls, so an event left on no track could never be placed."""
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)

    created = _make_event(client, td_tournament.id).json()
    assert [d["track_id"] for d in created["track_details"]] == [track_id]
    patched = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/", json={"track_details": []}
    ).json()
    assert [d["track_id"] for d in patched["track_details"]] == [track_id]


def test_create_event_full(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = _make_event(
        client,
        td_tournament.id,
        name="Hovercraft",
        division="B",
        event_type="trial",
    )
    assert response.status_code == 201
    data = response.json()
    assert data["event_type"] == "trial"


def test_create_event_with_catalog_link_inherits_category(client, td_user, td_tournament, event):
    """Setting event_id joins the canonical Event — category comes from
    the join, not a column on TournamentEvent."""
    login(client, "td@test.com", "tdpass")
    response = _make_event(client, td_tournament.id, name=None, event_id=event.id)
    assert response.status_code == 201
    data = response.json()
    assert data["event_id"] == event.id
    assert data["event"]["category"]["name"] == event.category.name


def test_create_catalog_event_copies_its_season_event(client, td_user, td_tournament, event, db):
    db.add(
        SeasonEvent(
            event_id=event.id,
            year=td_tournament.season_year,
            division="C",
            format="build",
            has_impound=True,
        )
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    data = _make_event(
        client, td_tournament.id, name=None, event_id=event.id, has_self_schedule=True
    ).json()
    assert data["format"] == "build"
    assert data["has_impound"] is True
    # Sent explicitly, so the season event's false doesn't overwrite it.
    assert data["has_self_schedule"] is True


def test_create_catalog_event_ignores_other_seasons(client, td_user, td_tournament, event, db):
    db.add(
        SeasonEvent(
            event_id=event.id, year=td_tournament.season_year - 1, division="C", format="build"
        )
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    data = _make_event(client, td_tournament.id, name=None, event_id=event.id).json()
    assert data["format"] is None


def test_update_event_format_and_flags(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_event(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"format": "hybrid", "has_impound": True},
    )
    assert response.status_code == 200
    assert response.json()["format"] == "hybrid"
    assert response.json()["has_impound"] is True


def test_update_event_rejects_null_flag(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_event(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"has_self_schedule": None},
    )
    assert response.status_code == 422


def test_create_event_without_catalog_link_has_no_category(client, td_user, td_tournament):
    """Custom (event_id-less) events have no category — nothing fabricated."""
    login(client, "td@test.com", "tdpass")
    response = _make_event(client, td_tournament.id)
    assert response.status_code == 201
    assert response.json()["event"] is None


def test_create_event_duplicate_catalog_division_rejected(client, td_user, td_tournament, event):
    login(client, "td@test.com", "tdpass")
    first = _make_event(client, td_tournament.id, name=None, event_id=event.id, division="C")
    assert first.status_code == 201
    second = _make_event(client, td_tournament.id, name=None, event_id=event.id, division="C")
    assert second.status_code == 409


def test_create_event_duplicate_with_tracks_rejected(client, db, td_user, td_tournament, event):
    """The track checks query, which flushes the new row early; the duplicate is still a 409."""
    login(client, "td@test.com", "tdpass")
    details = [{"track_id": primary_track_id(db, td_tournament.id)}]
    kwargs = {"name": None, "event_id": event.id, "division": "C", "track_details": details}
    assert _make_event(client, td_tournament.id, **kwargs).status_code == 201
    assert _make_event(client, td_tournament.id, **kwargs).status_code == 409


def test_update_event_into_a_duplicate_with_tracks_rejected(
    client, db, td_user, td_tournament, event
):
    login(client, "td@test.com", "tdpass")
    details = [{"track_id": primary_track_id(db, td_tournament.id)}]
    _make_event(client, td_tournament.id, name=None, event_id=event.id, division="C")
    other = _make_event(client, td_tournament.id, name=None, event_id=event.id, division="B")
    res = client.patch(
        f"/tournaments/{td_tournament.id}/events/{other.json()['id']}/",
        json={"division": "C", "track_details": details},
    )
    assert res.status_code == 409


def test_create_event_two_custom_events_same_name_both_succeed(client, td_user, td_tournament):
    """Custom events have no uniqueness constraint at all."""
    login(client, "td@test.com", "tdpass")
    first = _make_event(client, td_tournament.id, name="Boomilever", division="C")
    second = _make_event(client, td_tournament.id, name="Boomilever", division="C")
    assert first.status_code == 201
    assert second.status_code == 201


def test_create_event_division_not_in_tournament_divisions(client, td_user, td_tournament):
    """td_tournament only supports divisions B/C."""
    login(client, "td@test.com", "tdpass")
    response = _make_event(client, td_tournament.id, division="A")
    assert response.status_code == 422


def test_create_event_has_no_times_of_its_own(client, td_user, td_tournament):
    """An event's schedule is the union of its shifts. It has no start_time or
    end_time to be out of bounds, so there is no bounds check here at all —
    each shift is bounded by its own track's range instead (test_shifts.py).

    That also closes a hole the old check couldn't: an event on a gap day
    between two tracks passed the tournament-wide span. No shift can exist on
    a gap day, so it is now unreachable rather than merely discouraged."""
    login(client, "td@test.com", "tdpass")
    body = _make_event(client, td_tournament.id).json()
    assert body["shifts"] == []
    assert "start_time" not in body and "end_time" not in body


def test_event_shifts_come_back_in_time_order(client, td_user, td_tournament):
    """Attach order is not schedule order. The assignments board lays an
    event's shifts out left to right as a timeline, so a shift added late but
    starting early (Impound, 7-8am, attached after Morning) has to sort into
    its place rather than print the day as 8am, 12pm, 4pm, 8am."""
    login(client, "td@test.com", "tdpass")
    # Track bounds are checked in the tournament's Pacific time, so these stay
    # well inside EVENT_DATE there in both standard and daylight time.
    morning = _make_shift(
        client,
        td_tournament.id,
        label="Morning",
        start=EVENT_DATE + "T16:00:00Z",
        end=EVENT_DATE + "T20:00:00Z",
    ).json()["id"]
    afternoon = _make_shift(
        client,
        td_tournament.id,
        label="Afternoon",
        start=EVENT_DATE + "T20:00:00Z",
        end=EVENT_DATE + "T23:00:00Z",
    ).json()["id"]
    impound = _make_shift(
        client,
        td_tournament.id,
        label="Impound",
        start=EVENT_DATE + "T15:00:00Z",
        end=EVENT_DATE + "T16:00:00Z",
    ).json()["id"]

    body = _make_event(
        client,
        td_tournament.id,
        shift_ids=[morning, afternoon, impound],
    ).json()
    assert [s["label"] for s in body["shifts"]] == ["Impound", "Morning", "Afternoon"]

    row = client.get(f"/tournaments/{td_tournament.id}/events/{body['id']}/").json()
    assert [s["label"] for s in row["shifts"]] == ["Impound", "Morning", "Afternoon"]


def test_create_event_rejects_the_old_time_fields(client, td_user, td_tournament):
    """A caller still sending times gets a 422 rather than a silent drop."""
    login(client, "td@test.com", "tdpass")
    assert (
        _make_event(
            client,
            td_tournament.id,
            start_time=EVENT_DATE + "T08:00:00Z",
        ).status_code
        == 422
    )


def test_create_event_with_tracks(client, td_user, td_tournament):
    """The Test Writing case: an event on a track that has no shifts at all."""
    login(client, "td@test.com", "tdpass")
    track = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()
    body = _make_event(
        client,
        td_tournament.id,
        track_details=[{"track_id": track["id"]}],
    ).json()
    assert [t["id"] for t in body["tracks"]] == [track["id"]]
    # The whole track object rides along, not just its id.
    assert body["tracks"][0]["name"] == "Test Writing"


def test_create_event_with_unknown_track_rejected(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert (
        _make_event(
            client,
            td_tournament.id,
            track_details=[{"track_id": 9999}],
        ).status_code
        == 422
    )


def test_create_event_tournament_id_mismatch(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.post(
        f"/tournaments/{td_tournament.id}/events/",
        json={
            "tournament_id": 9999,
            "name": "Boomilever",
            "division": "C",
        },
    )
    assert response.status_code == 400


def test_create_event_non_member_forbidden(client, td_user, other_tournament):
    """Non-members get 404 — membership existence check fires before permission."""
    login(client, "td@test.com", "tdpass")
    assert _make_event(client, other_tournament.id).status_code == 404


def test_create_event_volunteer_member_forbidden(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert _make_event(client, other_tournament.id).status_code == 403


def test_create_event_unauthenticated(client, td_tournament):
    assert _make_event(client, td_tournament.id).status_code == 401


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------


def test_list_events(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    _make_event(client, td_tournament.id, name="Boomilever", division="C")
    _make_event(client, td_tournament.id, name="Hovercraft", division="C")
    response = client.get(f"/tournaments/{td_tournament.id}/events/")
    assert response.status_code == 200
    assert len(response.json()) == 2


def test_list_events_ordered_by_division_name(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    _make_event(client, td_tournament.id, name="Hovercraft", division="C")
    _make_event(client, td_tournament.id, name="Boomilever", division="C")
    _make_event(client, td_tournament.id, name="Anatomy", division="B")
    names = [e["name"] for e in client.get(f"/tournaments/{td_tournament.id}/events/").json()]
    assert names[0] == "Anatomy"
    assert names[1] == "Boomilever"
    assert names[2] == "Hovercraft"


def test_list_events_requires_manage_events(client, td_user, other_tournament, db):
    """There's no separate read-only view_events tier — listing requires
    manage_events or manage_members (exports read it). A no-permission role
    is forbidden."""
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/events/").status_code == 403


def test_list_events_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/events/").status_code == 404


def test_manage_members_alone_can_list_but_not_write_events(client, td_user, other_tournament, db):
    """Exports filter by event, and the export gate is manage_members — so
    that alone opens the staff read. Writes still need manage_events."""
    from app.models.models import TournamentRole

    db.add(
        TournamentRole(
            tournament_id=other_tournament.id,
            label="Roster Only",
            permissions=["manage_members"],
            rank=25,
        )
    )
    db.commit()
    grant_role(db, other_tournament, td_user, "Roster Only")
    login(client, "td@test.com", "tdpass")

    assert client.get(f"/tournaments/{other_tournament.id}/events/").status_code == 200
    assert _make_event(client, other_tournament.id).status_code == 403


# ---------------------------------------------------------------------------
# ?public=true — the member-facing read
# ---------------------------------------------------------------------------


class TestFieldSelection:
    """The three rules the `fields` registry exists to keep: absent means
    everything, an unrequested group is absent rather than null, and identity
    is never a group."""

    def _one_event(self, client, tournament_id):
        shift_id = _make_shift(client, tournament_id).json()["id"]
        _make_event(
            client,
            tournament_id,
            name="Boomilever",
            division="C",
            shift_ids=[shift_id],
        )

    @pytest.mark.parametrize("group", sorted(ALL_GROUPS))
    def test_each_group_alone_reads_nothing_unrequested(
        self, group, client, td_user, td_tournament
    ):
        """Unrequested relationships raise when read, so serializing one
        outside its group turns a narrowed read into a 500."""
        login(client, "td@test.com", "tdpass")
        self._one_event(client, td_tournament.id)
        event_id = client.get(f"/tournaments/{td_tournament.id}/events/").json()[0]["id"]

        base = f"/tournaments/{td_tournament.id}/events"
        for path in ("/", f"/{event_id}/"):
            assert client.get(f"{base}{path}?fields={group}").status_code == 200

    def test_omitting_fields_returns_everything(self, client, td_user, td_tournament):
        login(client, "td@test.com", "tdpass")
        self._one_event(client, td_tournament.id)

        row = client.get(f"/tournaments/{td_tournament.id}/events/").json()[0]

        assert {"shifts", "tracks", "track_details"} <= set(row)

    def test_an_unrequested_group_is_absent_not_null(self, client, td_user, td_tournament):
        """The distinction the whole scheme rests on: null means "no value",
        a missing key means "you didn't ask"."""
        login(client, "td@test.com", "tdpass")
        self._one_event(client, td_tournament.id)

        row = client.get(f"/tournaments/{td_tournament.id}/events/?fields=shifts").json()[0]

        assert "shifts" in row
        assert "track_details" not in row
        assert "tracks" not in row

    def test_identity_survives_the_narrowest_request(self, client, td_user, td_tournament):
        """An empty `fields` is a real answer — identity and nothing else —
        and a caller must never be handed a row it cannot identify."""
        login(client, "td@test.com", "tdpass")
        self._one_event(client, td_tournament.id)

        row = client.get(f"/tournaments/{td_tournament.id}/events/?fields=").json()[0]

        assert {"id", "tournament_id", "name", "division", "event_type"} <= set(row)
        assert "shifts" not in row

    def test_an_unknown_group_is_rejected(self, client, td_user, td_tournament):
        """A typo should fail the request, not silently drop a section."""
        login(client, "td@test.com", "tdpass")

        response = client.get(f"/tournaments/{td_tournament.id}/events/?fields=shifts,bogus")

        assert response.status_code == 422
        assert "bogus" in response.json()["detail"]

    def test_it_narrows_the_single_event_read_too(self, client, td_user, td_tournament):
        login(client, "td@test.com", "tdpass")
        self._one_event(client, td_tournament.id)
        event_id = client.get(f"/tournaments/{td_tournament.id}/events/").json()[0]["id"]

        row = client.get(
            f"/tournaments/{td_tournament.id}/events/{event_id}/?fields=location"
        ).json()

        assert "track_details" in row
        assert "shifts" not in row

    def test_fields_does_not_apply_to_the_member_shape(self, client, td_user, td_tournament):
        """`public` picks the audience, `fields` narrows within the staff
        shape. The member read is already minimal, so `fields` is ignored
        rather than given a second meaning there."""
        login(client, "td@test.com", "tdpass")
        self._one_event(client, td_tournament.id)

        row = client.get(
            f"/tournaments/{td_tournament.id}/events/?public=true&fields=location"
        ).json()[0]

        assert set(row) == {
            "id",
            "name",
            "division",
            "event_type",
            "format",
            "has_impound",
            "has_self_schedule",
            "shifts",
        }


def test_list_events_public_readable_by_plain_member(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/events/?public=true").status_code == 200


def test_list_events_public_omits_location_and_staffing(client, td_user, td_tournament):
    """Room assignment stays staff-side until the day, and staffing needs
    are a planning target. Shifts and the kind of event are *not* withheld:
    members already answer availability questions built from these same
    shifts, and should know what they're signing up for."""
    login(client, "td@test.com", "tdpass")
    _make_event(client, td_tournament.id, name="Boomilever", division="C")
    rows = client.get(f"/tournaments/{td_tournament.id}/events/?public=true").json()
    assert set(rows[0]) == {
        "id",
        "name",
        "division",
        "event_type",
        "format",
        "has_impound",
        "has_self_schedule",
        "shifts",
    }


def test_list_events_public_carries_shifts_without_event_count(
    client,
    td_user,
    td_tournament,
):
    """TournamentShiftBase, not TournamentShiftRead — event_count exists for
    the shift catalog's delete warning and would cost a join per shift here."""
    login(client, "td@test.com", "tdpass")
    shift_id = _make_shift(client, td_tournament.id).json()["id"]
    _make_event(client, td_tournament.id, name="Boomilever", division="C", shift_ids=[shift_id])

    rows = client.get(f"/tournaments/{td_tournament.id}/events/?public=true").json()
    shift = rows[0]["shifts"][0]

    assert shift["id"] == shift_id
    assert "event_count" not in shift
    assert {"track_id", "label", "start", "end"} <= set(shift)


def test_list_events_public_uses_display_name_for_catalog_events(
    client,
    td_user,
    td_tournament,
    db,
):
    """A catalog-linked event leaves its own name column null and carries the
    name on the joined canonical event — the member read has to resolve it."""
    from app.models.models import Event, EventCategory, TournamentEvent

    category = EventCategory(name="Build")
    db.add(category)
    db.flush()
    canonical = Event(name="Air Trajectory", category_id=category.id)
    db.add(canonical)
    db.flush()
    db.add(
        TournamentEvent(
            tournament_id=td_tournament.id,
            name=None,
            division="C",
            event_id=canonical.id,
        )
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    rows = client.get(f"/tournaments/{td_tournament.id}/events/?public=true").json()
    assert rows[0]["name"] == "Air Trajectory"


def test_list_events_public_still_requires_membership(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/events/?public=true").status_code == 404


def test_list_events_public_false_still_gates_the_permission(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/events/?public=false").status_code == 403


# ---------------------------------------------------------------------------
# Get single
# ---------------------------------------------------------------------------


def test_get_event(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_event(client, td_tournament.id).json()
    response = client.get(f"/tournaments/{td_tournament.id}/events/{created['id']}/")
    assert response.status_code == 200
    assert response.json()["name"] == "Boomilever"


def test_get_event_wrong_tournament_404(
    client, td_user, td_tournament, other_user, other_tournament, db
):
    grant_role(db, other_tournament, td_user, "Test Coordinator")
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id).json()
    assert (
        client.get(f"/tournaments/{other_tournament.id}/events/{event['id']}/").status_code == 404
    )


def test_get_event_not_found(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{td_tournament.id}/events/9999/").status_code == 404


# ---------------------------------------------------------------------------
# PATCH
# ---------------------------------------------------------------------------


def test_update_event(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_event(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"name": "Renamed"},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Renamed"


def test_update_event_division_not_in_tournament_divisions(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_event(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"division": "A"},
    )
    assert response.status_code == 422


def test_update_event_rejects_the_old_time_fields(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_event(client, td_tournament.id).json()
    response = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"start_time": EVENT_DATE + "T12:00:00Z"},
    )
    assert response.status_code == 422


def test_update_event_replaces_the_whole_track_set(client, td_user, td_tournament):
    """track_details is whole-set, not additive — a PATCH says what the
    event's tracks *are*."""
    login(client, "td@test.com", "tdpass")
    first = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()
    second = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Review"},
    ).json()
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[{"track_id": first["id"]}],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"track_details": [{"track_id": second["id"]}]},
    ).json()
    assert [t["id"] for t in body["tracks"]] == [second["id"]]


def test_update_event_volunteer_cannot_patch(client, td_user, other_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "other@test.com", "otherpass")
    event = _make_event(client, other_tournament.id).json()
    login(client, "td@test.com", "tdpass")
    assert (
        client.patch(
            f"/tournaments/{other_tournament.id}/events/{event['id']}/",
            json={"name": "Nope"},
        ).status_code
        == 403
    )


# ---------------------------------------------------------------------------
# DELETE
# ---------------------------------------------------------------------------


def test_delete_event(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    created = _make_event(client, td_tournament.id).json()
    assert (
        client.delete(f"/tournaments/{td_tournament.id}/events/{created['id']}/").status_code == 204
    )
    assert client.get(f"/tournaments/{td_tournament.id}/events/{created['id']}/").status_code == 404


def test_delete_event_not_found(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.delete(f"/tournaments/{td_tournament.id}/events/9999/").status_code == 404


def _preference_options(db, track_id):
    from app.models.models import FormField

    field = db.query(FormField).filter(FormField.field_key == f"event_preference_{track_id}").one()
    return {o["option_id"]: (o["value"], o["is_archived"]) for o in field.config["options"]}


def test_dropping_a_track_takes_the_event_out_of_that_tracks_preference_question(
    client, db, td_user, td_tournament
):
    """A stale option would fail validation on every later save of the form."""
    on_track, kept_track = (
        _pref_track(db, td_tournament, "AntSO"),
        _pref_track(db, td_tournament, "Test Writing"),
    )
    login(client, "td@test.com", "tdpass")
    both = [{"track_id": on_track}, {"track_id": kept_track}]
    solo, grouped, partner = (
        _make_event(client, td_tournament.id, name=name, track_details=both).json()["id"]
        for name in ("Anatomy", "Astronomy", "Botany")
    )
    for track_id in (on_track, kept_track):
        _add_event_preference_field(
            db,
            td_tournament.id,
            td_user.id,
            track_id,
            [
                ("opt_solo", "Anatomy", [solo], False),
                ("opt_group", "Space", [grouped, partner], False),
            ],
        )

    for event_id in (solo, grouped):
        res = client.patch(
            f"/tournaments/{td_tournament.id}/events/{event_id}/",
            json={"track_details": [{"track_id": kept_track}]},
        )
        assert res.status_code == 200

    # An option left with no events is archived, not kept as an empty choice named after it.
    assert _preference_options(db, on_track) == {
        "opt_solo": ([], True),
        "opt_group": ([partner], False),
    }
    assert _preference_options(db, kept_track) == {
        "opt_solo": ([solo], False),
        "opt_group": ([grouped, partner], False),
    }


def test_delete_event_takes_it_out_of_every_preference_question(client, db, td_user, td_tournament):
    track_id = _pref_track(db, td_tournament, "AntSO")
    login(client, "td@test.com", "tdpass")
    # Off the question's track, as an option left stale before cleanup existed would be.
    doomed = _make_event(client, td_tournament.id, name="Anatomy").json()["id"]
    kept = _make_event(
        client, td_tournament.id, name="Astronomy", track_details=[{"track_id": track_id}]
    ).json()["id"]
    _add_event_preference_field(
        db, td_tournament.id, td_user.id, track_id, [("opt_1", "Life", [doomed, kept], False)]
    )

    assert client.delete(f"/tournaments/{td_tournament.id}/events/{doomed}/").status_code == 204
    assert _preference_options(db, track_id) == {"opt_1": ([kept], False)}


# ---------------------------------------------------------------------------
# Membership event preferences — grouped read on members/me/ and
# members/{id}/. See app/schemas/tournament/membership.py's
# MembershipEventPreferenceRead.
# ---------------------------------------------------------------------------


def _td_membership(db, td_user, td_tournament):
    from app.models.models import TournamentMembership

    return (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == td_user.id,
            TournamentMembership.tournament_id == td_tournament.id,
        )
        .one()
    )


def _add_preference(db, membership_id, track_id, event_id, rank):
    from app.models.models import TournamentMembershipEventPreference

    db.add(
        TournamentMembershipEventPreference(
            membership_id=membership_id,
            track_id=track_id,
            tournament_event_id=event_id,
            rank=rank,
        )
    )
    db.commit()


def _pref_track(db, tournament, name):
    """A track to scope preferences by. Cosmetic — these tests only need
    somewhere for the rows to hang off, and Test Writing is the real case
    for a track with no shifts of its own."""
    from app.models.models import TournamentTrack

    track = TournamentTrack(tournament_id=tournament.id, name=name)
    db.add(track)
    db.commit()
    return track.id


def _add_event_preference_field(
    db, tournament_id, created_by, track_id, options, field_archived=False
):
    """A published tournament form carrying one event_preference_{track} field.
    `options` is [(option_id, label, [event ids], is_archived)] — the grouping
    build_event_preferences reverses when reading answers back."""
    from app.models.models import Form, FormField

    form = Form(
        name=f"form-{track_id}",
        title=f"Form {track_id}",
        owner_type="tournament",
        tournament_id=tournament_id,
        status="published",
        created_by=created_by,
    )
    db.add(form)
    db.flush()
    db.add(
        FormField(
            form_id=form.id,
            order=0,
            label=f"Events {track_id}",
            question_type="ranked_choice",
            field_key=f"event_preference_{track_id}",
            is_archived=field_archived,
            config={
                "options": [
                    {"option_id": oid, "label": label, "value": ids, "is_archived": archived}
                    for oid, label, ids, archived in options
                ]
            },
        )
    )
    db.commit()


def test_event_preferences_group_by_the_option_the_member_picked(
    client, db, td_user, td_tournament
):
    morning_track = _pref_track(db, td_tournament, "Morning")
    """One option grouping several events reads back as one entry, not one per
    event — the whole point of the option-grouped shape."""
    login(client, "td@test.com", "tdpass")
    e1 = _make_event(client, td_tournament.id, name="Anatomy").json()
    e2 = _make_event(client, td_tournament.id, name="Astronomy").json()
    membership = _td_membership(db, td_user, td_tournament)
    _add_event_preference_field(
        db,
        td_tournament.id,
        td_user.id,
        morning_track,
        [("opt_1", "Life & Space Science", [e1["id"], e2["id"]], False)],
    )
    _add_preference(db, membership.id, morning_track, e1["id"], 1)
    _add_preference(db, membership.id, morning_track, e2["id"], 1)

    res = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/")
    assert res.status_code == 200
    options = res.json()["event_preferences"][0]["options"]
    assert len(options) == 1
    assert options[0]["label"] == "Life & Space Science"
    assert options[0]["is_archived"] is False
    assert [e["id"] for e in options[0]["events"]] == sorted([e1["id"], e2["id"]])


def test_event_preferences_flag_answers_to_an_archived_option(client, db, td_user, td_tournament):
    morning_track = _pref_track(db, td_tournament, "Morning")
    """An answer given before the TD reworked the question still renders, but
    is flagged so the panel can warn it's out of date."""
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id, name="Anatomy").json()
    membership = _td_membership(db, td_user, td_tournament)
    _add_event_preference_field(
        db,
        td_tournament.id,
        td_user.id,
        morning_track,
        [("opt_1", "Retired Group", [event["id"]], True)],
    )
    _add_preference(db, membership.id, morning_track, event["id"], 1)

    res = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/")
    assert res.status_code == 200
    option = res.json()["event_preferences"][0]["options"][0]
    assert option["label"] == "Retired Group"
    assert option["is_archived"] is True


def test_member_reads_their_own_event_preferences_grouped(client, db, td_user, td_tournament):
    morning_track = _pref_track(db, td_tournament, "Morning")
    login(client, "td@test.com", "tdpass")
    e1 = _make_event(client, td_tournament.id, name="Anatomy").json()
    e2 = _make_event(client, td_tournament.id, name="Astronomy").json()
    membership = _td_membership(db, td_user, td_tournament)
    # Ranked entries deliberately out of order to check the response sorts.
    _add_preference(db, membership.id, morning_track, e2["id"], 2)
    _add_preference(db, membership.id, morning_track, e1["id"], 1)

    res = client.get(f"/tournaments/{td_tournament.id}/members/me/")
    assert res.status_code == 200
    # No form field defines these options, so each event is its own group,
    # labelled by the event and flagged archived (see build_event_preferences).
    assert res.json()["event_preferences"] == [
        {
            "track_id": morning_track,
            "track_name": "Morning",
            "options": [
                {
                    "option_id": None,
                    "label": "Anatomy",
                    "rank": 1,
                    "is_archived": True,
                    "events": [{"id": e1["id"], "name": "Anatomy", "division": "C", "rank": 1}],
                },
                {
                    "option_id": None,
                    "label": "Astronomy",
                    "rank": 2,
                    "is_archived": True,
                    "events": [{"id": e2["id"], "name": "Astronomy", "division": "C", "rank": 2}],
                },
            ],
        }
    ]


def test_member_event_preferences_unranked_ordered_by_event_id(client, db, td_user, td_tournament):
    afternoon_track = _pref_track(db, td_tournament, "Afternoon")
    login(client, "td@test.com", "tdpass")
    e1 = _make_event(client, td_tournament.id, name="Anatomy").json()
    e2 = _make_event(client, td_tournament.id, name="Astronomy").json()
    membership = _td_membership(db, td_user, td_tournament)
    # Inserted in reverse id order — checkbox rows carry no rank, so they
    # must fall back to ordering by event id.
    _add_preference(db, membership.id, afternoon_track, e2["id"], None)
    _add_preference(db, membership.id, afternoon_track, e1["id"], None)

    res = client.get(f"/tournaments/{td_tournament.id}/members/me/")
    assert res.status_code == 200
    ids = [o["events"][0]["id"] for o in res.json()["event_preferences"][0]["options"]]
    assert ids == sorted([e1["id"], e2["id"]])


def test_member_event_preferences_grouped_by_key_sorted(client, db, td_user, td_tournament):
    morning_track = _pref_track(db, td_tournament, "Morning")
    afternoon_track = _pref_track(db, td_tournament, "Afternoon")
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id).json()
    membership = _td_membership(db, td_user, td_tournament)
    _add_preference(db, membership.id, morning_track, event["id"], 1)
    _add_preference(db, membership.id, afternoon_track, event["id"], 1)

    res = client.get(f"/tournaments/{td_tournament.id}/members/me/")
    assert res.status_code == 200
    assert [g["track_name"] for g in res.json()["event_preferences"]] == ["Afternoon", "Morning"]


def test_member_detail_carries_event_preferences(client, db, td_user, td_tournament):
    morning_track = _pref_track(db, td_tournament, "Morning")
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id, name="Anatomy").json()
    membership = _td_membership(db, td_user, td_tournament)
    _add_preference(db, membership.id, morning_track, event["id"], 1)

    res = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/")
    assert res.status_code == 200
    assert res.json()["event_preferences"] == [
        {
            "track_id": morning_track,
            "track_name": "Morning",
            "options": [
                {
                    "option_id": None,
                    "label": "Anatomy",
                    "rank": 1,
                    "is_archived": True,
                    "events": [{"id": event["id"], "name": "Anatomy", "division": "C", "rank": 1}],
                }
            ],
        }
    ]


def test_roster_returns_event_preferences_only_when_asked_for(client, db, td_user, td_tournament):
    """A surface resolves to the groups its columns need, and no default
    column reads event preferences, so the table leaves them out; naming the
    group brings them back on the same route."""
    morning_track = _pref_track(db, td_tournament, "Morning")
    login(client, "td@test.com", "tdpass")
    event = _make_event(client, td_tournament.id).json()
    membership = _td_membership(db, td_user, td_tournament)
    _add_preference(db, membership.id, morning_track, event["id"], 1)

    res = client.post(
        f"/tournaments/{td_tournament.id}/members/query/", json={"surface": "members_table"}
    )
    assert res.status_code == 200
    assert "event_preferences" not in res.json()[0]

    res = client.post(
        f"/tournaments/{td_tournament.id}/members/query/", json={"fields": ["event_prefs"]}
    )
    row = next(r for r in res.json() if r["id"] == membership.id)
    assert [group["track_name"] for group in row["event_preferences"]] == ["Morning"]


# ---------------------------------------------------------------------------
# Per-track location (track_details)
# ---------------------------------------------------------------------------


def _building(client, tournament_id, track_ids, name="Rowland Hall"):
    return client.post(
        f"/tournaments/{tournament_id}/buildings/",
        json={
            "name": name,
            "track_ids": track_ids,
        },
    ).json()


def _rooms(client, tournament_id, building, *names):
    """Room ids by name, created in `building`."""
    rows = client.post(
        f"/tournaments/{tournament_id}/buildings/{building['id']}/rooms/",
        json={"names": list(names)},
    ).json()
    return {row["name"]: row["id"] for row in rows}


def _room_names(detail):
    return [room["name"] for room in detail["rooms"]]


def _details(body):
    """track_details keyed by track, for asserting without depending on order
    beyond the one case that tests it."""
    return {d["track_id"]: d for d in body["track_details"]}


def test_one_event_holds_a_different_room_on_each_track(client, db, td_user, td_tournament):
    """The whole point of the move: a single column could only ever hold one
    day's answer."""
    login(client, "td@test.com", "tdpass")
    day1 = primary_track_id(db, td_tournament.id)
    day2 = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Day 2", "is_primary": True, "division": ["C"]},
    ).json()["id"]
    rowland = _building(client, td_tournament.id, [day1])
    steinhaus = _building(client, td_tournament.id, [day2], name="Steinhaus")
    upstairs = _rooms(client, td_tournament.id, rowland, "210", "212")
    downstairs = _rooms(client, td_tournament.id, steinhaus, "105")

    body = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": day1,
                "floor": "2",
                "room_ids": [upstairs["210"], upstairs["212"]],
            },
            {
                "track_id": day2,
                "floor": "1",
                "room_ids": [downstairs["105"]],
            },
        ],
    ).json()

    by_track = _details(body)
    assert by_track[day1]["building_name"] == "Rowland Hall"
    assert _room_names(by_track[day1]) == ["210", "212"]
    assert by_track[day2]["building_name"] == "Steinhaus"
    assert by_track[day2]["rooms"] == [{"id": downstairs["105"], "name": "105", "floor": None}]


def test_placement_rooms_are_deduped_and_naturally_sorted(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    building = _building(client, td_tournament.id, [track_id])
    rooms = _rooms(client, td_tournament.id, building, "B10", "B9", "B2")
    body = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": track_id,
                "room_ids": [rooms["B10"], rooms["B2"], rooms["B10"], rooms["B9"]],
            },
        ],
    ).json()
    detail = _details(body)[track_id]
    assert _room_names(detail) == ["B2", "B9", "B10"]
    assert detail["room_ids"] == [rooms["B2"], rooms["B9"], rooms["B10"]]


def test_rooms_in_two_buildings_are_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    rowland = _building(client, td_tournament.id, [track_id])
    steinhaus = _building(client, td_tournament.id, [track_id], name="Steinhaus")
    here = _rooms(client, td_tournament.id, rowland, "210")
    there = _rooms(client, td_tournament.id, steinhaus, "105")

    response = _make_event(
        client,
        td_tournament.id,
        track_details=[{"track_id": track_id, "room_ids": [here["210"], there["105"]]}],
    )
    assert response.status_code == 422
    assert "one building" in response.json()["detail"]


def test_a_room_from_another_tournament_is_rejected(
    client, db, td_user, td_tournament, other_tournament
):
    grant_role(db, other_tournament, td_user, "Tournament Director")
    login(client, "td@test.com", "tdpass")
    other_track = primary_track_id(db, other_tournament.id)
    elsewhere = _rooms(
        client, other_tournament.id, _building(client, other_tournament.id, [other_track]), "105"
    )

    response = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": primary_track_id(db, td_tournament.id), "room_ids": [elsewhere["105"]]}
        ],
    )
    assert response.status_code == 422
    assert "Unknown room" in response.json()["detail"]


def test_a_placement_reads_its_buildings_short_name(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    building = _building(client, td_tournament.id, [track_id])
    client.patch(
        f"/tournaments/{td_tournament.id}/buildings/{building['id']}/", json={"short_name": "RH"}
    )
    room = _rooms(client, td_tournament.id, building, "210")["210"]
    body = _make_event(
        client, td_tournament.id, track_details=[{"track_id": track_id, "room_ids": [room]}]
    ).json()

    detail = _details(body)[track_id]
    assert detail["building_name"] == "Rowland Hall"
    assert detail["building_short_name"] == "RH"


def test_a_floor_with_no_room_is_dropped(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    body = _make_event(
        client, td_tournament.id, track_details=[{"track_id": track_id, "floor": "2"}]
    ).json()
    assert _details(body)[track_id]["floor"] is None


def test_deleting_an_events_only_room_unplaces_it(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    building = _building(client, td_tournament.id, [track_id])
    rooms = _rooms(client, td_tournament.id, building, "210")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": track_id,
                "floor": "2",
                "room_ids": [rooms["210"]],
            },
        ],
    ).json()

    client.delete(
        f"/tournaments/{td_tournament.id}/buildings/{building['id']}/rooms/{rooms['210']}/"
    )

    body = client.get(f"/tournaments/{td_tournament.id}/events/{created['id']}/").json()
    detail = _details(body)[track_id]
    assert detail["building_id"] is None
    assert detail["floor"] is None
    assert detail["rooms"] == []


def test_deleting_one_of_an_events_rooms_keeps_it_in_the_building(
    client, db, td_user, td_tournament
):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    building = _building(client, td_tournament.id, [track_id])
    rooms = _rooms(client, td_tournament.id, building, "210", "212")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": track_id,
                "room_ids": [rooms["210"], rooms["212"]],
            },
        ],
    ).json()

    deleted = client.delete(
        f"/tournaments/{td_tournament.id}/buildings/{building['id']}/rooms/{rooms['210']}/"
    )
    assert deleted.status_code == 204

    body = client.get(f"/tournaments/{td_tournament.id}/events/{created['id']}/").json()
    detail = _details(body)[track_id]
    assert detail["building_id"] == building["id"]
    assert _room_names(detail) == ["212"]


def test_a_building_not_on_that_track_is_rejected_with_a_useful_message(
    client,
    db,
    td_user,
    td_tournament,
):
    login(client, "td@test.com", "tdpass")
    day1 = primary_track_id(db, td_tournament.id)
    other = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Day 2", "is_primary": True, "division": ["C"]},
    ).json()["id"]
    building = _building(client, td_tournament.id, [other])
    rooms = _rooms(client, td_tournament.id, building, "210")

    response = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": day1, "room_ids": [rooms["210"]]},
        ],
    )
    assert response.status_code == 422
    assert "not available on track" in response.json()["detail"]


def test_naming_the_same_track_twice_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    response = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id},
            {"track_id": track_id},
        ],
    )
    assert response.status_code == 422
    assert "same track twice" in response.json()["detail"]


def test_patching_other_fields_leaves_locations_alone(client, db, td_user, td_tournament):
    """None means "not sent" — renaming an event must not unplace it."""
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    building = _building(client, td_tournament.id, [track_id])
    rooms = _rooms(client, td_tournament.id, building, "210")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": track_id,
                "floor": "2",
                "room_ids": [rooms["210"]],
            },
        ],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"name": "Renamed"},
    ).json()
    assert _room_names(_details(body)[track_id]) == ["210"]
    assert _details(body)[track_id]["building_id"] == building["id"]


def test_adding_a_track_keeps_the_location_on_the_one_that_stays(
    client,
    db,
    td_user,
    td_tournament,
):
    """A track the payload does name is rewritten; one it doesn't is left
    alone. Here both are named, and only the new one is bare."""
    login(client, "td@test.com", "tdpass")
    day1 = primary_track_id(db, td_tournament.id)
    writing = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()["id"]
    building = _building(client, td_tournament.id, [day1])
    rooms = _rooms(client, td_tournament.id, building, "210")
    placed = {
        "track_id": day1,
        "floor": "2",
        "room_ids": [rooms["210"]],
    }
    created = _make_event(client, td_tournament.id, track_details=[placed]).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"track_details": [placed, {"track_id": writing}]},
    ).json()

    by_track = _details(body)
    assert _room_names(by_track[day1]) == ["210"]
    assert by_track[writing]["building_id"] is None


def test_a_track_inherited_from_a_shift_starts_unplaced(client, db, td_user, td_tournament):
    """Setting shifts adds their tracks — but only an explicit track_details
    entry sets a location."""
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    created = _make_event(client, td_tournament.id).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"shift_ids": [shift["id"]]},
    ).json()

    by_track = _details(body)
    assert by_track[shift["track_id"]]["building_id"] is None
    assert by_track[shift["track_id"]]["rooms"] == []


def test_dropping_a_track_drops_its_location(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    building = _building(client, td_tournament.id, [track_id])
    rooms = _rooms(client, td_tournament.id, building, "210")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id, "room_ids": [rooms["210"]]},
        ],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"track_details": []},
    ).json()
    # A simple tournament's event goes back on its one track, without the old room.
    by_track = _details(body)
    assert list(by_track) == [track_id]
    assert (by_track[track_id]["building_id"], by_track[track_id]["rooms"]) == (None, [])


def test_track_details_sort_by_schedule_with_cosmetic_tracks_last(
    client,
    db,
    td_user,
    td_tournament,
):
    """Same order `tracks` uses — a dateless track has no place in a schedule
    and sorts to the end."""
    login(client, "td@test.com", "tdpass")
    day1 = primary_track_id(db, td_tournament.id)
    writing = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()["id"]

    body = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": writing},
            {"track_id": day1},
        ],
    ).json()
    assert [d["track_id"] for d in body["track_details"]] == [day1, writing]


# ---------------------------------------------------------------------------
# Per-role staffing needs
# ---------------------------------------------------------------------------


def _role(client, tournament_id, label):
    """A role by label from the tournament's own catalog — every tournament is
    seeded with DEFAULT_ROLES."""
    roles = client.get(f"/tournaments/{tournament_id}/roles/").json()
    return next(r for r in roles if r["label"] == label)["id"]


def test_needs_differ_per_track(client, db, td_user, td_tournament):
    """What volunteers_needed could never say: 6 volunteers and 2 lead ESes on
    Day 1, 8 and 2 on Day 2."""
    login(client, "td@test.com", "tdpass")
    day1 = primary_track_id(db, td_tournament.id)
    day2 = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Day 2"},
    ).json()["id"]
    volunteer = _role(client, td_tournament.id, "Volunteer")
    lead = _role(client, td_tournament.id, "Lead Event Supervisor")

    body = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": day1,
                "needs": [
                    {"role_id": volunteer, "count": 6},
                    {"role_id": lead, "count": 2},
                ],
            },
            {
                "track_id": day2,
                "needs": [
                    {"role_id": volunteer, "count": 8},
                    {"role_id": lead, "count": 2},
                ],
            },
        ],
    ).json()

    by_track = _details(body)
    assert {n["role_id"]: n["count"] for n in by_track[day1]["needs"]} == {
        volunteer: 6,
        lead: 2,
    }
    assert {n["role_id"]: n["count"] for n in by_track[day2]["needs"]} == {
        volunteer: 8,
        lead: 2,
    }


def test_a_need_carries_its_role_label(client, db, td_user, td_tournament):
    """Nothing else in an event response can name the role."""
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")

    body = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id, "needs": [{"role_id": volunteer, "count": 3}]},
        ],
    ).json()
    assert _details(body)[track_id]["needs"][0]["role_label"] == "Volunteer"


def test_a_count_below_one_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")
    assert (
        _make_event(
            client,
            td_tournament.id,
            track_details=[
                {"track_id": track_id, "needs": [{"role_id": volunteer, "count": 0}]},
            ],
        ).status_code
        == 422
    )


def test_naming_the_same_role_twice_on_one_track_is_rejected(
    client,
    db,
    td_user,
    td_tournament,
):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")
    response = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": track_id,
                "needs": [
                    {"role_id": volunteer, "count": 1},
                    {"role_id": volunteer, "count": 2},
                ],
            },
        ],
    )
    assert response.status_code == 422
    assert "same role twice" in str(response.json()["detail"])


def test_a_role_from_another_tournament_is_rejected(
    client,
    db,
    td_user,
    td_tournament,
    other_tournament,
):
    """The role FK isn't tournament-scoped, so this check is the only thing
    stopping it."""
    from app.models.models import TournamentRole

    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    foreign_role = (
        db.query(TournamentRole)
        .filter(
            TournamentRole.tournament_id == other_tournament.id,
        )
        .first()
        .id
    )

    response = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id, "needs": [{"role_id": foreign_role, "count": 2}]},
        ],
    )
    assert response.status_code == 422
    assert "Unknown role" in response.json()["detail"]


def test_editing_a_count_keeps_the_other_needs(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")
    lead = _role(client, td_tournament.id, "Lead Event Supervisor")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {
                "track_id": track_id,
                "needs": [
                    {"role_id": volunteer, "count": 6},
                    {"role_id": lead, "count": 2},
                ],
            },
        ],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={
            "track_details": [
                {
                    "track_id": track_id,
                    "needs": [
                        {"role_id": volunteer, "count": 9},
                        {"role_id": lead, "count": 2},
                    ],
                }
            ]
        },
    ).json()
    assert {n["role_id"]: n["count"] for n in _details(body)[track_id]["needs"]} == {
        volunteer: 9,
        lead: 2,
    }


def test_an_entry_without_needs_clears_them(client, db, td_user, td_tournament):
    """Whole-set within the entry: an explicit entry states what the event's
    arrangement on that track *is*, needs included."""
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id, "needs": [{"role_id": volunteer, "count": 6}]},
        ],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"track_details": [{"track_id": track_id}]},
    ).json()
    assert _details(body)[track_id]["needs"] == []


def test_age_counts_are_set_per_track_and_cleared_by_an_entry_without_them(
    client, db, td_user, td_tournament
):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[{"track_id": track_id, "over_18_needed": 4, "over_21_needed": 2}],
    ).json()
    detail = _details(created)[track_id]
    assert (detail["over_18_needed"], detail["over_21_needed"]) == (4, 2)

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"track_details": [{"track_id": track_id}]},
    ).json()
    detail = _details(body)[track_id]
    assert (detail["over_18_needed"], detail["over_21_needed"]) == (None, None)


def test_an_age_count_below_one_is_rejected(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    res = _make_event(
        client,
        td_tournament.id,
        track_details=[{"track_id": track_id, "over_21_needed": 0}],
    )
    assert res.status_code == 422


def test_leaving_a_track_out_of_a_patch_keeps_its_needs(client, db, td_user, td_tournament):
    """The other half of the rule: omit the track entirely and nothing about
    it changes."""
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id, "needs": [{"role_id": volunteer, "count": 6}]},
        ],
    ).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"name": "Renamed"},
    ).json()
    assert _details(body)[track_id]["needs"][0]["count"] == 6


def test_dropping_a_track_drops_its_needs(client, db, td_user, td_tournament):
    """The composite FK cascades — no route code deletes these."""
    from app.models.models import TournamentEventStaffingNeed

    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id, "needs": [{"role_id": volunteer, "count": 6}]},
        ],
    ).json()

    client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"track_details": []},
    )
    db.expire_all()
    assert (
        db.query(TournamentEventStaffingNeed)
        .filter(
            TournamentEventStaffingNeed.tournament_event_id == created["id"],
        )
        .count()
        == 0
    )


def test_needs_ride_in_the_location_field_group(client, db, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    track_id = primary_track_id(db, td_tournament.id)
    volunteer = _role(client, td_tournament.id, "Volunteer")
    created = _make_event(
        client,
        td_tournament.id,
        track_details=[
            {"track_id": track_id, "needs": [{"role_id": volunteer, "count": 6}]},
        ],
    ).json()

    row = client.get(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/?fields=location"
    ).json()
    assert row["track_details"][0]["needs"][0]["count"] == 6
    assert "shifts" not in row


def test_a_track_a_shift_needs_cannot_be_dropped(client, db, td_user, td_tournament):
    """Regression: a PATCH sending tracks alone used to drop a track the
    event's shifts still sat on, leaving it scheduled on a day it wasn't
    linked to. Detaching the shift is the way to remove the track."""
    login(client, "td@test.com", "tdpass")
    shift = _make_shift(client, td_tournament.id).json()
    writing = client.post(
        f"/tournaments/{td_tournament.id}/tracks/",
        json={"name": "Test Writing"},
    ).json()["id"]
    created = _make_event(client, td_tournament.id, shift_ids=[shift["id"]]).json()

    body = client.patch(
        f"/tournaments/{td_tournament.id}/events/{created['id']}/",
        json={"track_details": [{"track_id": writing}]},
    ).json()

    kept = {d["track_id"] for d in body["track_details"]}
    assert shift["track_id"] in kept
    assert writing in kept


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------


def _event_log(db, action):
    return [e.extra_data for e in db.query(AuditLogEntry).filter_by(action=action)]


def test_event_changes_are_logged_by_name(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}"
    track_id = primary_track_id(db, td_tournament.id)
    today = date.today().isoformat()
    shift = client.post(
        f"{url}/shifts/",
        json={
            "track_id": track_id,
            "label": "Morning",
            "start": f"{today}T18:00:00Z",
            "end": f"{today}T20:00:00Z",
        },
    ).json()
    role = db.query(TournamentRole).filter_by(tournament_id=td_tournament.id).first()
    body = {"tournament_id": td_tournament.id, "name": "Boomilever", "division": "C"}
    event = client.post(f"{url}/events/", json=body).json()
    event_url = f"{url}/events/{event['id']}/"

    patch = {
        "name": "Towers",
        "division": "C",
        "shift_ids": [shift["id"]],
        "track_details": [{"track_id": track_id, "needs": [{"role_id": role.id, "count": 2}]}],
    }
    client.patch(event_url, json=patch)
    # The same save again changes nothing, so it logs nothing.
    client.patch(event_url, json=patch)
    client.delete(event_url)

    assert _event_log(db, "event_created") == [
        {"name": "Boomilever", "division": "C", "source": "manual"}
    ]
    assert _event_log(db, "event_updated") == [
        {
            "name": "Towers",
            "division": "C",
            "changes": [
                {"field": "name", "old": "Boomilever", "new": "Towers"},
                {"field": "shifts", "old": [], "new": [{"label": "Morning", "track": "Main"}]},
                {"field": "needs", "old": [], "new": [f"2 {role.label}"], "track": "Main"},
            ],
        }
    ]
    assert _event_log(db, "event_deleted") == [{"name": "Towers", "division": "C"}]


def test_changing_the_catalog_event_logs_its_new_name(
    client, td_user, td_tournament, db, event_factory, event_category
):
    old, new = (event_factory(event_category, name) for name in ("Old Event", "New Event"))
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}/events/"
    body = {"tournament_id": td_tournament.id, "event_id": old.id, "division": "C"}
    event = client.post(url, json=body).json()

    client.patch(f"{url}{event['id']}/", json={"event_id": new.id})

    [entry] = _event_log(db, "event_updated")
    assert entry["name"] == "New Event"
    assert {c["field"]: (c["old"], c["new"]) for c in entry["changes"]} == {
        "name": ("Old Event", "New Event"),
        "catalog_event": ("Old Event", "New Event"),
    }
