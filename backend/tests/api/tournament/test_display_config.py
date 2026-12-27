"""Tests for GET/PUT /tournaments/{tournament_id}/display-config/
(app/api/routes/tournament/display_config.py)."""

from datetime import UTC, datetime

import pytest

from app.core.tournament.display_config import DEFAULT_SECTION_ORDER
from app.core.user_emails import new_user
from app.models.models import (
    Form,
    FormField,
    TournamentMembership,
    TournamentMembershipEventPreference,
    TournamentMembershipLunch,
    TournamentMembershipTrackStatus,
    TournamentRole,
    TournamentTrack,
)
from tests.conftest import grant_role, login, primary_track_id, set_display_config


def _cond(field, *values, group=None, op="any_of") -> dict:
    return {"field": field, "group": group, "op": op, "values": list(values)}


def _filter(*conditions) -> dict:
    return {"op": "and", "conditions": list(conditions)}


# ---------------------------------------------------------------------------
# GET — manage_members, lenient on read
# ---------------------------------------------------------------------------


def test_get_display_config_defaults_to_empty(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/display-config/")
    assert response.status_code == 200
    assert response.json() == {}


def test_get_display_config_requires_manage_members(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/display-config/").status_code == 403


def test_get_display_config_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/display-config/").status_code == 404


def test_get_display_config_lenient_on_stale_data(client, td_user, td_tournament, db):
    """A deleted track (or a surface key from a since-removed UI location)
    leaves a dangling reference behind — reading it back must never 500."""
    set_display_config(
        db,
        td_tournament,
        td_user,
        {
            "unknown_surface": {"hidden": ["track:999", "not_a_real_namespace:x"]},
        },
    )
    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/display-config/")
    assert response.status_code == 200
    # Every optional field comes back as
    # None: absent means "use the defaults", which is why they aren't empty.
    assert response.json() == {
        "unknown_surface": {
            "hidden": ["track:999", "not_a_real_namespace:x"],
            "columns": None,
            "sections": None,
            "filter": None,
            "sort": None,
            "sorts": None,
            "collapsed": None,
            "assign_role_ids": None,
        },
    }


# ---------------------------------------------------------------------------
# PUT — manage_members, strict on write
# ---------------------------------------------------------------------------


def test_put_display_config_saves_valid_config(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    payload = {
        "members_panel": {"hidden": ["track:3", "lunch:3:entree"]},
        "member_page": {"hidden": ["event_pref:3"]},
    }
    response = client.put(f"/tournaments/{td_tournament.id}/display-config/", json=payload)
    assert response.status_code == 200
    saved = {
        surface: {
            **config,
            "columns": None,
            "sections": None,
            "filter": None,
            "sort": None,
            "sorts": None,
            "collapsed": None,
            "assign_role_ids": None,
        }
        for surface, config in payload.items()
    }
    assert response.json() == saved

    follow_up = client.get(f"/tournaments/{td_tournament.id}/display-config/")
    assert follow_up.json() == saved


def test_display_config_is_per_viewer(client, td_user, other_user, td_tournament, db):
    """Two coordinators on the same roster each keep their own columns."""
    grant_role(db, td_tournament, other_user, "Tournament Director")
    login(client, "td@test.com", "tdpass")
    client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"columns": ["email"]}},
    )

    login(client, "other@test.com", "otherpass")
    assert client.get(f"/tournaments/{td_tournament.id}/display-config/").json() == {}
    client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"columns": ["phone"]}},
    )

    login(client, "td@test.com", "tdpass")
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()
    assert saved["members_table"]["columns"] == ["email"]


def test_admin_who_never_joined_keeps_their_own_config(client, admin_user, td_user, td_tournament):
    login(client, "admin@test.com", "adminpass")
    base = f"/tournaments/{td_tournament.id}"
    for hidden in (["card_field:roles"], ["card_field:age"]):
        payload = {"assignment_card:all": {"hidden": hidden}}
        response = client.put(f"{base}/display-config/", json=payload)
        assert response.status_code == 200, response.json()
        saved = client.get(f"{base}/display-config/").json()
        assert saved["assignment_card:all"]["hidden"] == hidden

    login(client, "td@test.com", "tdpass")
    assert client.get(f"{base}/display-config/").json() == {}


ROLE_AND_TRACK = _filter(_cond("role", "3"), _cond("track", "confirmed", group="7"))


def test_put_display_config_saves_filters_and_sort(client, td_user, td_tournament):
    """Filters and sort ride along in the same surface blob — they're the
    same "how this coordinator reads the roster" state the columns are."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "members_table": {
                "filter": ROLE_AND_TRACK,
                "sort": {"field": "last_name", "direction": "desc"},
            }
        },
    )
    assert response.status_code == 200
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()
    assert saved["members_table"]["filter"] == ROLE_AND_TRACK
    assert saved["members_table"]["sort"] == {"field": "last_name", "direction": "desc"}


def test_put_display_config_saves_assigned_filter(client, td_user, td_tournament):
    """Every roster filter field has to be storable, or the filter applies but
    silently fails to persist — the write is fire-and-forget, so a rejected
    field is invisible to the coordinator who set it."""
    login(client, "td@test.com", "tdpass")
    unassigned = _filter(_cond("assigned", group="3", op="empty"))
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"filter": unassigned}},
    )
    assert response.status_code == 200
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()
    assert saved["members_table"]["filter"] == unassigned


def test_put_display_config_rejects_unknown_filter(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"filter": _filter(_cond("not_a_filter", "x"))}},
    )
    assert response.status_code == 422


def test_put_display_config_saves_filter_conditions(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    group = {
        "op": "and",
        "conditions": [
            {"field": "track", "group": "7", "op": "none_of", "values": ["declined"]},
            {
                "op": "or",
                "conditions": [
                    {"field": "role", "group": None, "op": "any_of", "values": ["3"]},
                    {"field": "affiliation", "group": None, "op": "empty", "values": []},
                    {
                        "field": "field_key:shirt",
                        "group": None,
                        "op": "contains_any_of",
                        "values": ["xl"],
                    },
                ],
            },
        ],
    }
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"filter": group}},
    )
    assert response.status_code == 200
    assert response.json()["members_table"]["filter"] == group


@pytest.mark.parametrize(
    "condition",
    [
        {"field": "not_a_filter", "op": "any_of", "values": ["x"]},
        {"field": "role", "op": "contains", "values": ["x"]},
        {"field": "affiliation", "op": "empty", "values": ["x"]},
        {"field": "role", "op": "before", "values": ["yesterday"]},
        {"field": "role", "op": "within_last", "values": ["-3"]},
        {"field": "role", "op": "within_next", "values": ["soon"]},
        {"op": "or", "conditions": [{"op": "and", "conditions": []}]},
        {"op": "xor", "conditions": []},
        {"field": "track", "values": ["declined"]},
        {"field": "role", "group": "7", "values": ["3"]},
        {"field": "age", "op": "empty"},
        {"field": "field_key:", "values": ["x"]},
        {"field": "field_key:lunch_1_dietary", "values": ["x"]},
        {"field": "role", "op": "contains_any_of", "values": ["x"]},
    ],
)
def test_put_display_config_rejects_malformed_filter(client, td_user, td_tournament, condition):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"filter": {"op": "and", "conditions": [condition]}}},
    )
    assert response.status_code == 422


def test_put_display_config_keeps_unresolvable_filter_values(client, td_user, td_tournament):
    """Values stay opaque on purpose: a track deleted after someone filtered
    by it is inert on the roster, and must not 422 every later save."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"filter": _filter(_cond("track", "confirmed", group="99999"))}},
    )
    assert response.status_code == 200


def test_put_display_config_rejects_unknown_sort_field(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"sort": {"field": "shoe_size", "direction": "asc"}}},
    )
    assert response.status_code == 422


def test_put_display_config_rejects_unknown_sort_direction(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"sort": {"field": "joined", "direction": "sideways"}}},
    )
    assert response.status_code == 422


def test_put_display_config_rejects_unknown_surface(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"not_a_surface": {"hidden": []}},
    )
    assert response.status_code == 422


def test_put_display_config_rejects_unknown_namespace(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_panel": {"hidden": ["not_a_namespace:1"]}},
    )
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# The assignments board's two surfaces — event rows and the belt card
# ---------------------------------------------------------------------------


def test_put_assignments_board_surfaces_round_trip(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    payload = {
        "assignments_events:all": {
            "hidden": [],
            "columns": ["division", "time"],
            "filter": _filter(_cond("staffing", "staffed"), _cond("track", "3")),
        },
        "assignment_card:all": {
            "hidden": ["card_field:availability", "card_track:event_preferences:7"],
            "filter": _filter(_cond("assigned", group="7", op="empty"), _cond("age", "over_18")),
        },
    }
    response = client.put(f"/tournaments/{td_tournament.id}/display-config/", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["assignments_events:all"]["columns"] == ["division", "time"]
    assert body["assignment_card:all"]["hidden"] == [
        "card_field:availability",
        "card_track:event_preferences:7",
    ]
    assert client.get(f"/tournaments/{td_tournament.id}/display-config/").json() == body


def test_put_assignments_events_rejects_foreign_column(client, td_user, td_tournament):
    """A column the events *table* has but a board row doesn't — surfaces
    don't fall through to each other's vocabularies."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignments_events:all": {"hidden": [], "columns": ["category"]}},
    )
    assert response.status_code == 422


def test_put_assignments_events_saves_sort_chain(client, td_user, td_tournament):
    """The board sorts by several keys at once, so it stores `sorts` (an
    ordered chain) rather than the tables' single `sort`."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "assignments_events:all": {
                "sorts": [
                    {"field": "staffing", "direction": "desc"},
                    {"field": "start", "direction": "asc"},
                ]
            }
        },
    )
    assert response.status_code == 200
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()
    assert saved["assignments_events:all"]["sorts"] == [
        {"field": "staffing", "direction": "desc"},
        {"field": "start", "direction": "asc"},
    ]


def test_put_assignments_events_rejects_unknown_sort_field(client, td_user, td_tournament):
    """Every entry in the chain is checked, not just the first — a bad key
    buried at position two would otherwise be stored and then silently ignored
    by the client that reads it back."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "assignments_events:all": {
                "sorts": [
                    {"field": "name", "direction": "asc"},
                    {"field": "shoe_size", "direction": "asc"},
                ]
            }
        },
    )
    assert response.status_code == 422


def test_put_assignments_events_hides_tracks(client, td_user, td_tournament):
    """A row's hideable items are its tracks — hiding one drops its shifts
    from the timeline, or its column from the no-shift area."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignments_events:all": {"hidden": ["track:3"]}},
    )
    assert response.status_code == 200
    assert response.json()["assignments_events:all"]["hidden"] == ["track:3"]


def test_put_assignments_events_rejects_non_track_hidden_items(client, td_user, td_tournament):
    """Only tracks. A row has no lunch categories or form fields to hide."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignments_events:all": {"hidden": ["lunch:3:entree"]}},
    )
    assert response.status_code == 422


def test_put_buildings_events_saves_card_fields_and_filters(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "buildings_events:track:3": {
                "hidden": ["event_field:format", "event_field:shifts"],
                "filter": _filter(_cond("division", "C"), _cond("category", "5")),
            }
        },
    )
    assert response.status_code == 200
    saved = response.json()["buildings_events:track:3"]
    assert saved["hidden"] == ["event_field:format", "event_field:shifts"]
    assert saved["filter"] == _filter(_cond("division", "C"), _cond("category", "5"))


def test_put_buildings_events_rejects_unknown_card_fields(client, td_user, td_tournament):
    """Name and division always show, so neither is hideable."""
    login(client, "td@test.com", "tdpass")
    for item in ("event_field:division", "track:3"):
        response = client.put(
            f"/tournaments/{td_tournament.id}/display-config/",
            json={"buildings_events:track:3": {"hidden": [item]}},
        )
        assert response.status_code == 422, item


def test_put_buildings_events_requires_a_tab(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"buildings_events": {"hidden": []}},
    )
    assert response.status_code == 422


def test_put_zones_members_takes_the_member_card_settings(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "zones_members:track:3": {
                "hidden": ["card_field:availability"],
                "filter": _filter(_cond("role", "2")),
                "sorts": [{"field": "last_name", "direction": "asc"}],
            }
        },
    )
    assert response.status_code == 200, response.text
    saved = response.json()["zones_members:track:3"]
    assert saved["hidden"] == ["card_field:availability"]
    assert saved["filter"] == _filter(_cond("role", "2"))


def test_put_zones_members_requires_a_tab(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"zones_members": {"hidden": []}},
    )
    assert response.status_code == 422


def test_put_assignments_board_accepts_a_per_track_tab(client, td_user, td_tournament):
    """The board is tabbed per track, so its surfaces are a family of keys
    rather than one each. A track id isn't checked against the catalog — a
    deleted track's tab is inert, like every other saved id here."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignments_events:track:7": {"columns": ["division"]}},
    )
    assert response.status_code == 200
    assert response.json()["assignments_events:track:7"]["columns"] == ["division"]


def test_put_assignments_board_tabs_are_saved_independently(client, td_user, td_tournament):
    """The whole point of per-tab keys: narrowing Day 1 must not touch All."""
    login(client, "td@test.com", "tdpass")
    client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "assignments_events:all": {"columns": ["division", "time"]},
            "assignments_events:track:7": {"columns": ["room"]},
        },
    )
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()
    assert saved["assignments_events:all"]["columns"] == ["division", "time"]
    assert saved["assignments_events:track:7"]["columns"] == ["room"]


def test_put_assignments_board_rejects_the_bare_surface(client, td_user, td_tournament):
    """The All tab is spelled ":all". The migration moved existing blobs
    there, so a bare key means a client that never learned about tabs."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignments_events": {"columns": ["division"]}},
    )
    assert response.status_code == 422


def test_put_assignments_board_rejects_a_non_numeric_tab(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignments_events:track:day-one": {"columns": ["division"]}},
    )
    assert response.status_code == 422


def test_put_rejects_a_tab_on_a_flat_surface(client, td_user, td_tournament):
    """Only the board is tabbed — the roster has one of itself."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table:all": {"columns": ["email"]}},
    )
    assert response.status_code == 422


def test_put_event_panel_hides_tracks(client, td_user, td_tournament):
    """The event panel hides a track's location and staffing block."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"event_panel": {"hidden": ["track:3"]}},
    )
    assert response.status_code == 200
    assert response.json()["event_panel"]["hidden"] == ["track:3"]


def test_put_event_panel_rejects_non_track_hidden_items(client, td_user, td_tournament):
    """Only tracks — the panel's other sections are fixed."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"event_panel": {"hidden": ["lunch:3:entree"]}},
    )
    assert response.status_code == 422


def test_put_event_panel_rejects_columns(client, td_user, td_tournament):
    """A panel has sections, not columns — the events table's vocabulary does
    not fall through to it."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"event_panel": {"hidden": [], "columns": ["division"]}},
    )
    assert response.status_code == 422


def test_put_assignment_card_rejects_unknown_field(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignment_card:all": {"hidden": ["card_field:email"]}},
    )
    assert response.status_code == 422


def test_put_assignment_card_accepts_user_fields(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    hidden = [
        "card_field:affiliation",
        "card_field:year_level",
        "card_field:competition_experience",
        "card_field:volunteer_experience",
    ]
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignment_card:all": {"hidden": hidden}},
    )
    assert response.status_code == 200, response.json()
    assert response.json()["assignment_card:all"]["hidden"] == hidden


def test_put_assignment_card_rejects_track_slice_of_scalar_field(client, td_user, td_tournament):
    """`age` is one value, not a per-track list, so it has no track slices."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignment_card:all": {"hidden": ["card_track:age:3"]}},
    )
    assert response.status_code == 422


def test_put_display_config_requires_manage_members(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{other_tournament.id}/display-config/",
        json={"members_panel": {"hidden": []}},
    )
    assert response.status_code == 403


def test_put_display_config_allowed_on_archived_tournament(client, td_user, td_tournament, db):
    """Cosmetic and per viewer — archiving freezes data, not how you view it."""
    td_tournament.is_archived = True
    db.commit()
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_panel": {"hidden": []}},
    )
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# GET .../catalog/ — every toggleable item, surface-agnostic
# ---------------------------------------------------------------------------


def _make_user(db, email="alice@example.com"):
    user = new_user(first_name="Alice", last_name="Smith", email=email)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _make_membership(db, tournament_id, user_id):
    membership = TournamentMembership(user_id=user_id, tournament_id=tournament_id, source="manual")
    db.add(membership)
    db.commit()
    db.refresh(membership)
    return membership


def test_get_display_config_catalog_bare_tournament(client, td_user, td_tournament):
    """The barest a tournament gets: no availability, lunch, event prefs or
    custom fields. Tracks are the exception - there is always at least one,
    since that is where a tournament's dates, venue and divisions live."""
    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/")
    assert response.status_code == 200
    body = response.json()
    main = next(t for t in td_tournament.tracks if t.name == "Main")
    assert [t["label"] for t in body["tracks"]] == ["Main"]
    assert body["availability"] == []
    assert body["lunch_categories"] == []
    assert body["event_preferences"] == []
    assert body["custom_fields"] == []
    # Fixed columns exist regardless of tournament data; each track adds one.
    assert [c["key"] for c in body["columns"]] == [
        "email",
        "phone",
        "discord",
        "account_age",
        "joined",
        "method",
        "age",
        "shirt_size",
        "affiliation",
        "year_level",
        "onboarding",
        "dietary_restriction",
        f"track:{main.id}",
    ]
    # Custom Responses is no longer built in — it's seeded as a deletable
    # custom section instead, so it doesn't appear in the catalog.
    assert [s["id"] for s in body["sections"]][:2] == ["membership", "availability"]
    assert "custom_responses" not in [s["id"] for s in body["sections"]]
    # Membership offers its static fields plus one entry per track.
    assert [f["key"] for f in body["sections"][0]["fields"]] == [
        "joined",
        "join_method",
        "roles",
        "age",
        "onboarding",
        f"track:{main.id}",
    ]
    # Assignments hides a track's timeline under its own key, so turning off a
    # track's status in Membership doesn't take its assignments with it.
    assignments = next(s for s in body["sections"] if s["id"] == "assignments")
    assert [f["key"] for f in assignments["fields"]] == [
        "availability",
        f"assignment_track:{main.id}",
    ]


def test_get_display_config_catalog_includes_tracks(client, td_user, td_tournament, db):
    track = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
    archived = TournamentTrack(
        tournament_id=td_tournament.id, name="Retired Track", is_archived=True
    )
    db.add_all([track, archived])
    db.commit()

    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/")
    assert response.status_code == 200
    tracks = response.json()["tracks"]
    assert {"key": f"track:{track.id}", "label": "Test Writing"} in tracks
    # A pending-delete track is on its way out — nothing to configure.
    assert all(item["key"] != f"track:{archived.id}" for item in tracks)


def test_get_display_config_catalog_includes_lunch_categories_deduped(
    client, td_user, td_tournament, db
):
    u1 = _make_user(db, "a@example.com")
    u2 = _make_user(db, "b@example.com")
    m1 = _make_membership(db, td_tournament.id, u1.id)
    m2 = _make_membership(db, td_tournament.id, u2.id)
    db.add_all(
        [
            TournamentMembershipLunch(
                membership_id=m1.id,
                track_id=primary_track_id(db, td_tournament.id),
                category="entree",
                value="veggie",
                label="Veggie wrap",
            ),
            TournamentMembershipLunch(
                membership_id=m2.id,
                track_id=primary_track_id(db, td_tournament.id),
                category="entree",
                value="turkey",
                label="Turkey sandwich",
            ),
        ]
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/")
    assert response.status_code == 200
    # Labelled by the category, not by either member's selection.
    track_id = primary_track_id(db, td_tournament.id)
    assert response.json()["lunch_categories"] == [
        {"key": f"lunch:{track_id}:entree", "label": "Main \u2014 Entree"},
    ]


def test_get_display_config_catalog_includes_event_preferences(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    event = client.post(
        f"/tournaments/{td_tournament.id}/events/",
        json={
            "tournament_id": td_tournament.id,
            "name": "Boomilever",
            "division": "C",
        },
    ).json()
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.add(
        TournamentMembershipEventPreference(
            membership_id=m.id,
            tournament_event_id=event["id"],
            track_id=primary_track_id(db, td_tournament.id),
            rank=1,
        )
    )
    db.commit()

    response = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/")
    assert response.status_code == 200
    track_id = primary_track_id(db, td_tournament.id)
    assert response.json()["event_preferences"] == [
        {"key": f"event_pref:{track_id}", "label": "Main"},
    ]


def test_get_display_config_catalog_includes_custom_fields_excludes_reserved(
    client, td_user, td_tournament, db
):
    form = Form(
        owner_type="tournament",
        tournament_id=td_tournament.id,
        chapter_id=None,
        name="Volunteer interest",
        title="Volunteer interest",
        status="published",
        created_by=td_user.id,
    )
    db.add(form)
    db.flush()
    custom_field = FormField(
        form_id=form.id,
        order=1,
        label="Favorite color",
        question_type="single_select_dropdown",
        field_key="favorite_color",
        config={"required": False, "options": []},
    )
    reserved_field = FormField(
        form_id=form.id,
        order=2,
        label="Track status",
        question_type="single_select_radio",
        field_key="track_status_writer",
        config={"required": False, "options": []},
    )
    other_form = Form(
        owner_type="tournament",
        tournament_id=td_tournament.id,
        chapter_id=None,
        name="Follow-up",
        title="Follow-up",
        status="published",
        created_by=td_user.id,
    )
    db.add(other_form)
    db.flush()
    shared_field = FormField(
        form_id=other_form.id,
        order=1,
        label="Still your favorite color?",
        question_type="short_text",
        field_key="favorite_color",
        config={"required": False},
    )
    closed_form = Form(
        owner_type="tournament",
        tournament_id=td_tournament.id,
        chapter_id=None,
        name="Last season",
        title="Last season",
        status="archived",
        created_by=td_user.id,
    )
    db.add(closed_form)
    db.flush()
    closed_field = FormField(
        form_id=closed_form.id,
        order=1,
        label="Returning?",
        question_type="single_select_radio",
        field_key="returning",
        config={"required": False, "options": []},
    )
    db.add_all([custom_field, reserved_field, shared_field, closed_field])
    db.commit()

    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/")
    assert response.status_code == 200
    # One item per key, unslugged — not the question label, and not per form.
    favorite_color = {
        "key": "field_key:favorite_color",
        "label": "Favorite Color",
        "question_types": ["short_text", "single_select_dropdown"],
    }
    # An archived form's answers stay on members' records, so its keys stay too.
    assert response.json()["custom_fields"] == [
        favorite_color,
        {
            "key": "field_key:returning",
            "label": "Returning",
            "question_types": ["single_select_radio"],
        },
    ]
    assert favorite_color in response.json()["columns"]


def test_get_display_config_catalog_requires_manage_members(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert (
        client.get(f"/tournaments/{other_tournament.id}/display-config/catalog/").status_code == 403
    )


def test_get_display_config_catalog_includes_availability_days(client, td_user, td_tournament, db):
    """One item per day the tournament runs shifts on, deduped across shifts."""
    from app.models.models import TournamentShift

    db.add_all(
        [
            TournamentShift(
                tournament_id=td_tournament.id,
                track_id=primary_track_id(db, td_tournament.id),
                label="Morning",
                start=datetime(2026, 3, 1, 15, 0, tzinfo=UTC),
                end=datetime(2026, 3, 1, 19, 0, tzinfo=UTC),
            ),
            TournamentShift(
                tournament_id=td_tournament.id,
                track_id=primary_track_id(db, td_tournament.id),
                label="Afternoon",
                start=datetime(2026, 3, 1, 20, 0, tzinfo=UTC),
                end=datetime(2026, 3, 1, 23, 0, tzinfo=UTC),
            ),
            TournamentShift(
                tournament_id=td_tournament.id,
                track_id=primary_track_id(db, td_tournament.id),
                label="Day two",
                start=datetime(2026, 3, 2, 15, 0, tzinfo=UTC),
                end=datetime(2026, 3, 2, 19, 0, tzinfo=UTC),
            ),
        ]
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/")
    assert response.status_code == 200
    keys = [item["key"] for item in response.json()["availability"]]
    # One entry per *track* with shifts, not per day: two sites running the
    # same Saturday are separate questions, and a day-keyed toggle would
    # hide both at once.
    assert keys == [f"availability_track:{primary_track_id(db, td_tournament.id)}"]


def test_membership_panel_pads_tracks_with_pending(client, td_user, td_tournament, db):
    """Every live track appears on the panel, answered or not — an unanswered
    one reads as "pending" rather than being missing."""
    answered = TournamentTrack(tournament_id=td_tournament.id, name="Answered Track")
    unanswered = TournamentTrack(tournament_id=td_tournament.id, name="Unanswered Track")
    retired = TournamentTrack(
        tournament_id=td_tournament.id, name="Retired Track", is_archived=True
    )
    db.add_all([answered, unanswered, retired])
    db.flush()
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.add(
        TournamentMembershipTrackStatus(
            membership_id=m.id,
            track_id=answered.id,
            status="confirmed",
        )
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/members/{m.id}/")
    assert response.status_code == 200
    by_name = {t["name"]: t["status"] for t in response.json()["track_statuses"]}
    assert by_name == {
        "Answered Track": "confirmed",
        "Unanswered Track": "pending",
        "Main": "pending",  # the fixture's primary track, also unanswered
    }
    # An archived track nobody answered isn't pending anything.
    assert "Retired Track" not in by_name


def test_hidden_track_stays_hidden_even_when_pending(client, td_user, td_tournament, db):
    """The padding runs before display config, so hiding a track drops it
    whether or not the member ever answered it."""
    hidden_track = TournamentTrack(tournament_id=td_tournament.id, name="Hidden Track")
    shown = TournamentTrack(tournament_id=td_tournament.id, name="Shown Track")
    db.add_all([hidden_track, shown])
    db.flush()
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.commit()

    login(client, "td@test.com", "tdpass")
    assert (
        client.put(
            f"/tournaments/{td_tournament.id}/display-config/",
            json={"members_panel": {"hidden": [f"track:{hidden_track.id}"]}},
        ).status_code
        == 200
    )

    response = client.get(f"/tournaments/{td_tournament.id}/members/{m.id}/?surface=members_panel")
    assert response.status_code == 200
    assert [t["name"] for t in response.json()["track_statuses"]] == ["Main", "Shown Track"]


def test_panel_surface_carries_contact(client, td_user, td_tournament, db):
    """The panel's header shows email and phone, so its surface has to ask for
    them — no section maps to contact, and deriving the payload from the
    section list alone left the header rendering fields that weren't there."""
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.commit()

    login(client, "td@test.com", "tdpass")
    for surface in ("members_panel", "member_page"):
        body = client.get(
            f"/tournaments/{td_tournament.id}/members/{m.id}/?surface={surface}"
        ).json()
        assert body["user"]["email"] == u.email, surface
        assert "phone" in body["user"], surface


def test_panel_contact_survives_hiding_every_section(client, td_user, td_tournament, db):
    """Contact is the header, not a section — hiding all of them empties the
    body without taking the name and email above it."""
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.commit()

    login(client, "td@test.com", "tdpass")
    every_section_off = [{"id": section_id, "hidden": True} for section_id in DEFAULT_SECTION_ORDER]
    assert (
        client.put(
            f"/tournaments/{td_tournament.id}/display-config/",
            json={"members_panel": {"sections": every_section_off}},
        ).status_code
        == 200
    )

    body = client.get(
        f"/tournaments/{td_tournament.id}/members/{m.id}/?surface=members_panel"
    ).json()
    assert body["user"]["email"] == u.email
    assert "roles" not in body
    assert "shirt_size" not in body["user"]


def test_panel_loads_exactly_the_sections_it_renders(client, td_user, td_tournament, db):
    """A section turned off by its own flag isn't loaded, and a built-in
    missing from the saved list is, because the panel appends and renders it."""
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.commit()

    login(client, "td@test.com", "tdpass")
    assert (
        client.put(
            f"/tournaments/{td_tournament.id}/display-config/",
            json={"members_panel": {"sections": [{"id": "membership", "hidden": True}]}},
        ).status_code
        == 200
    )

    body = client.get(
        f"/tournaments/{td_tournament.id}/members/{m.id}/?surface=members_panel"
    ).json()
    for key in ("roles", "track_statuses", "source", "onboarding"):
        assert key not in body, key
    for key in ("availability", "assignments", "lunch", "event_preferences"):
        assert key in body, key
    assert "shirt_size" in body["user"]
    # Custom sections aren't appended: a saved list without one has none.
    assert "custom_responses" not in body


def test_hidden_sections_reports_only_what_filtering_emptied(client, td_user, td_tournament, db):
    """The panel renders a section even when a member has no data for it, so
    an empty list no longer means "hidden" — hidden_sections is what says a
    section was actually filtered away."""
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.add(
        TournamentMembershipLunch(
            membership_id=m.id,
            track_id=primary_track_id(db, td_tournament.id),
            category="entree",
            value="veggie",
            label="Veggie wrap",
        )
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    assert (
        client.put(
            f"/tournaments/{td_tournament.id}/display-config/",
            json={
                "members_panel": {
                    "hidden": [f"lunch:{primary_track_id(db, td_tournament.id)}:entree"]
                }
            },
        ).status_code
        == 200
    )

    body = client.get(
        f"/tournaments/{td_tournament.id}/members/{m.id}/?surface=members_panel"
    ).json()
    assert body["lunch"] == []
    assert body["hidden_sections"] == ["lunch"]
    # This member simply has no event preferences — that is not "hidden".
    assert body["event_preferences"] == []
    assert "event_preferences" not in body["hidden_sections"]


def test_hidden_sections_empty_when_filtering_removes_nothing(client, td_user, td_tournament, db):
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.add(
        TournamentMembershipLunch(
            membership_id=m.id,
            track_id=primary_track_id(db, td_tournament.id),
            category="entree",
            value="veggie",
            label="Veggie wrap",
        )
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    body = client.get(
        f"/tournaments/{td_tournament.id}/members/{m.id}/?surface=members_panel"
    ).json()
    assert len(body["lunch"]) == 1
    assert body["hidden_sections"] == []


# ---------------------------------------------------------------------------
# Columns and sections — write validation
# ---------------------------------------------------------------------------


def test_put_accepts_columns_and_sections(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    payload = {
        "members_table": {"hidden": [], "columns": ["email", "joined", "track:1"]},
        "members_panel": {
            "hidden": [],
            "sections": [
                {
                    "id": "membership",
                    "hidden": False,
                    "hidden_fields": ["age"],
                    "title": None,
                    "fields": [],
                },
                {
                    "id": "custom:abc123",
                    "hidden": False,
                    "hidden_fields": [],
                    "title": "Dietary Notes",
                    "fields": ["field_key:xyz"],
                },
            ],
        },
    }
    response = client.put(f"/tournaments/{td_tournament.id}/display-config/", json=payload)
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["members_table"]["columns"] == ["email", "joined", "track:1"]
    assert body["members_panel"]["sections"][1]["title"] == "Dietary Notes"


def test_put_rejects_unknown_column(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"columns": ["not_a_column"]}},
    )
    assert response.status_code == 422
    assert "not_a_column" in response.json()["detail"]


def test_put_rejects_unknown_section(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_panel": {"sections": [{"id": "not_a_section"}]}},
    )
    assert response.status_code == 422


def test_put_rejects_duplicate_section(client, td_user, td_tournament):
    """Order is the array's own order, so a repeated id has no meaning."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_panel": {"sections": [{"id": "lunch"}, {"id": "lunch"}]}},
    )
    assert response.status_code == 422
    assert "Duplicate" in response.json()["detail"]


def test_put_rejects_field_not_in_its_section(client, td_user, td_tournament):
    """hidden_fields is checked against the section it's on — "shirt_size"
    belongs to Logistics, not Membership."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "members_panel": {
                "sections": [
                    {"id": "membership", "hidden_fields": ["shirt_size"]},
                ]
            }
        },
    )
    assert response.status_code == 422
    assert "shirt_size" in response.json()["detail"]


def test_put_rejects_fields_on_a_builtin_section(client, td_user, td_tournament):
    """A built-in section's contents are fixed — accepting an assignment there
    would silently do nothing."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "members_panel": {
                "sections": [
                    {"id": "lunch", "fields": ["field_key:xyz"]},
                ]
            }
        },
    )
    assert response.status_code == 422
    assert "built-in" in response.json()["detail"]


def test_section_fields_include_one_entry_per_entity(client, td_user, td_tournament, db):
    """A section's pieces are its static fields plus the entities it actually
    renders — one per track / lunch category, not a single all-or-nothing
    switch over the lot."""
    track = TournamentTrack(tournament_id=td_tournament.id, name="Test Writing")
    db.add(track)
    db.flush()
    u = _make_user(db)
    m = _make_membership(db, td_tournament.id, u.id)
    db.add(
        TournamentMembershipLunch(
            membership_id=m.id,
            track_id=primary_track_id(db, td_tournament.id),
            category="entree",
            value="veggie",
            label="Veggie wrap",
        )
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    sections = {
        s["id"]: s
        for s in client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/").json()[
            "sections"
        ]
    }

    main = next(t for t in td_tournament.tracks if t.name == "Main")
    assert [f["key"] for f in sections["membership"]["fields"]] == [
        "joined",
        "join_method",
        "roles",
        "age",
        "onboarding",
        f"track:{main.id}",
        f"track:{track.id}",
    ]
    assert [f["key"] for f in sections["lunch"]["fields"]] == [
        "dietary_restriction",
        f"lunch:{primary_track_id(db, td_tournament.id)}:entree",
    ]


# ---------------------------------------------------------------------------
# Events table surface
#
# The second table configured through this route. Its point is that the two
# vocabularies are separate: the same key is legal on one surface and a 422
# on the other, so these tests assert both directions rather than just that
# the events keys are accepted.
# ---------------------------------------------------------------------------


def test_put_accepts_events_table_columns_filters_and_sort(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "events_table": {
                "columns": ["division", "category", "tracks", "shifts"],
                "filter": _filter(_cond("division", "A"), _cond("category", "Life Science")),
                "sort": {"field": "day", "direction": "asc"},
            }
        },
    )
    assert response.status_code == 200
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()["events_table"]
    assert saved["columns"] == ["division", "category", "tracks", "shifts"]
    assert saved["filter"] == _filter(_cond("division", "A"), _cond("category", "Life Science"))
    assert saved["sort"] == {"field": "day", "direction": "asc"}


def test_events_table_accepts_the_boards_filter_keys(client, td_user, td_tournament):
    """The table and the board filter with one predicate, so they share keys."""
    login(client, "td@test.com", "tdpass")
    board_filter = _filter(
        _cond("track", "3"),
        _cond("shift", "9", group="3"),
        _cond("location", "building:5", "room:12", group="3"),
        _cond("staffing", "short", "empty", group="all"),
        _cond("staffing", "short", group="over_18_needed"),
    )
    for surface in ("events_table", "assignments_events:all"):
        response = client.put(
            f"/tournaments/{td_tournament.id}/display-config/",
            json={surface: {"hidden": [], "filter": board_filter}},
        )
        assert response.status_code == 200, surface


def test_event_surfaces_accept_format_impound_and_self_schedule(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    details = _filter(
        _cond("format", "build"), _cond("impound", "yes"), _cond("self_schedule", "no")
    )
    sorts = [
        {"field": "format", "direction": "asc"},
        {"field": "impound", "direction": "desc"},
        {"field": "self_schedule", "direction": "asc"},
    ]
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "events_table": {
                "columns": ["format", "impound", "self_schedule"],
                "filter": details,
                "sorts": sorts,
            },
            "assignments_events:all": {"hidden": [], "filter": details, "sorts": sorts},
        },
    )
    assert response.status_code == 200, response.text


def test_events_table_saves_a_sort_chain(client, td_user, td_tournament):
    """The table sorts by the board's fields, as an ordered chain."""
    login(client, "td@test.com", "tdpass")
    chain = [{"field": "staffing", "direction": "desc"}, {"field": "location", "direction": "asc"}]
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"hidden": [], "sorts": chain}},
    )
    assert response.status_code == 200
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()["events_table"]
    assert saved["sorts"] == chain


def test_events_table_rejects_an_unknown_sort_field(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"hidden": [], "sorts": [{"field": "email", "direction": "asc"}]}},
    )
    assert response.status_code == 422


def test_put_accepts_per_track_shift_columns(client, td_user, td_tournament):
    """A column per competition track — and the bare key, which still means
    every one of them, so a config saved before the split keeps working."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"hidden": [], "columns": ["division", "shifts:7", "shifts"]}},
    )
    assert response.status_code == 200


def test_put_accepts_every_per_track_column_family(client, td_user, td_tournament):
    """Location and staffing are per track the same way shifts are. Time is
    one column now, but its old per-track keys still save."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "events_table": {
                "hidden": [],
                "columns": [
                    "time:7",
                    "location:7",
                    "staffing:7",
                    "time",
                    "location",
                    "staffing",
                ],
            }
        },
    )
    assert response.status_code == 200


def test_put_rejects_an_unknown_per_track_family(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"hidden": [], "columns": ["division:7"]}},
    )
    assert response.status_code == 422


def test_put_rejects_a_non_numeric_shift_column(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"hidden": [], "columns": ["shifts:day-one"]}},
    )
    assert response.status_code == 422


def test_shift_columns_are_events_table_only(client, td_user, td_tournament):
    """The roster has no shifts column — the namespace doesn't leak across."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"hidden": [], "columns": ["shifts:7"]}},
    )
    assert response.status_code == 422


def test_events_table_and_members_table_are_saved_independently(client, td_user, td_tournament):
    """One PUT carries both tables; neither validates against the other's
    vocabulary, and both survive the round trip."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "members_table": {
                "columns": ["email"],
                "sort": {"field": "last_name", "direction": "asc"},
            },
            "events_table": {
                "columns": ["division"],
                "sort": {"field": "name", "direction": "asc"},
            },
        },
    )
    assert response.status_code == 200
    saved = response.json()
    assert saved["members_table"]["columns"] == ["email"]
    assert saved["events_table"]["columns"] == ["division"]


def test_put_rejects_members_column_on_events_table(client, td_user, td_tournament):
    """ "email" is a real column — just not one an event has."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"columns": ["email"]}},
    )
    assert response.status_code == 422


def test_put_rejects_events_column_on_members_table(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"columns": ["division"]}},
    )
    assert response.status_code == 422


def test_put_rejects_roster_filter_on_events_table(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"filter": _filter(_cond("role", "3"))}},
    )
    assert response.status_code == 422


def test_put_rejects_roster_sort_field_on_events_table(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"sort": {"field": "last_name", "direction": "asc"}}},
    )
    assert response.status_code == 422


def test_put_rejects_filters_on_a_surface_that_has_none(client, td_user, td_tournament):
    """The panel is not a table — a filter saved against it would be weight
    nothing ever reads."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_panel": {"filter": _filter(_cond("role", "3"))}},
    )
    assert response.status_code == 422


def test_put_keeps_unresolvable_events_filter_values(client, td_user, td_tournament):
    """Same opacity rule as the roster: a category that no longer exists is
    inert on the events table, not a 422 on every later save."""
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"filter": _filter(_cond("category", "A Category Since Renamed"))}},
    )
    assert response.status_code == 200


def test_catalog_serves_event_columns(client, td_user, td_tournament):
    """The fixed columns, with each per-track family expanded in its bare
    key's place: competition tracks only, except staffing, which takes all."""
    login(client, "td@test.com", "tdpass")
    body = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/").json()
    live = sorted((t for t in td_tournament.tracks if not t.is_archived), key=lambda t: t.name)
    primary = [t for t in live if t.is_primary]
    assert [c["key"] for c in body["event_columns"]] == [
        "division",
        "type",
        "format",
        "impound",
        "self_schedule",
        "category",
        "tracks",
        "time",
        *[f"shifts:{t.id}" for t in primary],
        *[f"location:{t.id}" for t in primary],
        *[f"staffing:{t.id}" for t in live],
    ]
    # Separate universes: no events column leaks into the roster's list.
    assert "division" not in [c["key"] for c in body["columns"]]


def test_manage_events_alone_can_read_and_write_display_config(
    client,
    td_tournament,
    other_user,
    db,
):
    """The events table is configured by people who may hold no roster
    permission at all, so either permission opens this route."""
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
    login(client, "other@test.com", "otherpass")

    assert client.get(f"/tournaments/{td_tournament.id}/display-config/").status_code == 200
    assert client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/").status_code == 200
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"events_table": {"columns": ["division"]}},
    )
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Shifts table
# ---------------------------------------------------------------------------


def test_put_accepts_shifts_table_filters_and_sort(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    shift_filter = _filter(
        _cond("track", "3"),
        _cond("day", "2026-03-14"),
        _cond("time", "08:00", "", op="between"),
        _cond("events", "12", op="all_of"),
        _cond("events", op="empty"),
    )
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "shifts_table": {
                "hidden": [],
                "filter": shift_filter,
                "sorts": [
                    {"field": "start", "direction": "asc"},
                    {"field": "label", "direction": "desc"},
                ],
            }
        },
    )
    assert response.status_code == 200
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()["shifts_table"]
    assert saved["filter"] == shift_filter
    assert saved["sorts"][0] == {"field": "start", "direction": "asc"}


@pytest.mark.parametrize(
    "values",
    [["08:00"], ["", ""], ["8am", ""], ["24:00", ""], ["08:00", "12:00", "13:00"]],
)
def test_shifts_table_rejects_malformed_time_range(client, td_user, td_tournament, values):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "shifts_table": {"hidden": [], "filter": _filter(_cond("time", *values, op="between"))}
        },
    )
    assert response.status_code == 422


def test_shifts_table_rejects_columns_and_another_tables_vocabulary(client, td_user, td_tournament):
    """No columns at all (the table shows every one), and no category filter
    or staffing sort — those are the events table's."""
    login(client, "td@test.com", "tdpass")
    for body in (
        {"hidden": [], "columns": ["track"]},
        {"hidden": [], "filter": _filter(_cond("category", "x"))},
        {"hidden": [], "sorts": [{"field": "staffing", "direction": "asc"}]},
    ):
        response = client.put(
            f"/tournaments/{td_tournament.id}/display-config/", json={"shifts_table": body}
        )
        assert response.status_code == 422, body


def test_catalog_offers_lunch_column_from_a_published_question_nobody_answered(
    client, td_user, td_tournament, db
):
    track_id = primary_track_id(db, td_tournament.id)
    published = Form(
        owner_type="tournament",
        tournament_id=td_tournament.id,
        chapter_id=None,
        name="Lunch",
        title="Lunch",
        status="published",
        created_by=td_user.id,
    )
    draft = Form(
        owner_type="tournament",
        tournament_id=td_tournament.id,
        chapter_id=None,
        name="Lunch draft",
        title="Lunch draft",
        status="draft",
        created_by=td_user.id,
    )
    db.add_all([published, draft])
    db.flush()
    db.add_all(
        [
            FormField(
                form_id=published.id,
                order=1,
                label="Entree",
                question_type="single_select_dropdown",
                field_key=f"lunch_{track_id}_entree",
                config={"required": False, "options": []},
            ),
            # A draft isn't asking anyone yet, so it offers no column.
            FormField(
                form_id=draft.id,
                order=1,
                label="Dessert",
                question_type="single_select_dropdown",
                field_key=f"lunch_{track_id}_dessert",
                config={"required": False, "options": []},
            ),
        ]
    )
    db.commit()

    login(client, "td@test.com", "tdpass")
    body = client.get(f"/tournaments/{td_tournament.id}/display-config/catalog/").json()
    assert [c["key"] for c in body["columns"] if c["key"].startswith("lunch:")] == [
        f"lunch:{track_id}:entree"
    ]


def test_put_accepts_event_preference_column_on_members_table(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"hidden": [], "columns": ["email", "event_pref:1"]}},
    )
    assert response.status_code == 200, response.json()
    assert response.json()["members_table"]["columns"] == ["email", "event_pref:1"]


def test_shifts_table_accepts_date_sort(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"shifts_table": {"hidden": [], "sorts": [{"field": "date", "direction": "asc"}]}},
    )
    assert response.status_code == 200, response.json()


def test_members_table_accepts_per_track_sorts(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    sorts = [
        {"field": field, "direction": "asc"}
        for field in (
            "onboarding",
            "track:3",
            "availability_track:3",
            "event_pref:3:47",
            "lunch:3:protein",
        )
    ]
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"hidden": [], "sorts": sorts}},
    )
    assert response.status_code == 200, response.json()


def test_members_table_rejects_malformed_per_track_sorts(client, td_user, td_tournament):
    """A preference sort is by one event's rank, so the bare track (the
    column key) isn't a sort; and per-track keys are the roster's alone."""
    login(client, "td@test.com", "tdpass")
    for surface, field in (
        ("members_table", "event_pref:3"),
        ("members_table", "lunch:3:Protein"),
        ("members_table", "track:abc"),
        ("events_table", "track:3"),
    ):
        response = client.put(
            f"/tournaments/{td_tournament.id}/display-config/",
            json={surface: {"hidden": [], "sorts": [{"field": field, "direction": "asc"}]}},
        )
        assert response.status_code == 422, (surface, field)


def test_saved_sort_loads_its_data_onto_the_roster(client, td_user, td_tournament, db):
    """Sorting is client-side, so a sort by onboarding needs the onboarding
    group on the rows even with no Onboarding column."""
    set_display_config(
        db,
        td_tournament,
        td_user,
        {
            "members_table": {
                "hidden": [],
                "columns": ["email"],
                "sorts": [{"field": "onboarding", "direction": "asc"}],
            },
        },
    )
    login(client, "td@test.com", "tdpass")
    rows = client.post(
        f"/tournaments/{td_tournament.id}/members/query/", json={"surface": "members_table"}
    ).json()
    assert rows and all("onboarding" in row for row in rows)


def test_members_table_saves_affiliation_and_year_level(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={
            "members_table": {
                "hidden": [],
                "columns": ["affiliation", "year_level"],
                "filter": _filter(
                    _cond("affiliation", "UCLA"), _cond("year_level", "1", "graduate")
                ),
                "sorts": [
                    {"field": "affiliation", "direction": "asc"},
                    {"field": "year_level", "direction": "desc"},
                ],
            }
        },
    )
    assert response.status_code == 200, response.json()


def test_year_level_sort_loads_the_profile_onto_the_roster(client, td_user, td_tournament, db):
    """Both values live on the profile, so a sort with neither column showing
    still has to pull it."""
    set_display_config(
        db,
        td_tournament,
        td_user,
        {
            "members_table": {
                "hidden": [],
                "columns": ["email"],
                "sorts": [{"field": "year_level", "direction": "asc"}],
            },
        },
    )
    login(client, "td@test.com", "tdpass")
    rows = client.post(
        f"/tournaments/{td_tournament.id}/members/query/", json={"surface": "members_table"}
    ).json()
    assert rows and all("student_status" in row["user"] for row in rows)


def test_assignment_card_accepts_new_fields_custom_hides_and_member_sorts(
    client, td_user, td_tournament
):
    login(client, "td@test.com", "tdpass")
    body = {
        "hidden": [
            "card_field:onboarding",
            "card_field:dietary_restriction",
            "card_field:custom_fields",
            "card_track:lunch:3",
            "card_custom:abc123",
        ],
        "sorts": [
            {"field": "first_name", "direction": "asc"},
            {"field": "event_pref:3:47", "direction": "asc"},
        ],
    }
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/", json={"assignment_card:all": body}
    )
    assert response.status_code == 200, response.json()


def test_assignment_card_rejects_a_malformed_custom_hide(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignment_card:all": {"hidden": ["card_custom:"]}},
    )
    assert response.status_code == 422


def test_page_header_saves_collapsed(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"page_header": {"hidden": [], "collapsed": True}},
    )
    assert response.status_code == 200, response.json()
    assert (
        client.get(f"/tournaments/{td_tournament.id}/display-config/").json()["page_header"][
            "collapsed"
        ]
        is True
    )


def test_collapsed_is_page_header_only(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"members_table": {"hidden": [], "collapsed": True}},
    )
    assert response.status_code == 422


def test_assignments_board_saves_assign_role_ids(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignments_board": {"hidden": [], "assign_role_ids": [3, 7]}},
    )
    assert response.status_code == 200, response.json()
    saved = client.get(f"/tournaments/{td_tournament.id}/display-config/").json()
    assert saved["assignments_board"]["assign_role_ids"] == [3, 7]


def test_assign_role_ids_is_assignments_board_only(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.put(
        f"/tournaments/{td_tournament.id}/display-config/",
        json={"assignment_card:all": {"hidden": [], "assign_role_ids": [3]}},
    )
    assert response.status_code == 422
