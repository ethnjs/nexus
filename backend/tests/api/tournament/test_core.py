"""Tests for /tournaments/ core CRUD endpoints (app/api/routes/tournament/__init__.py)."""

from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy import null

from app.core.tournament.audit import (
    OWNERSHIP_TRANSFERRED,
    TOURNAMENT_ARCHIVED,
    TOURNAMENT_UNARCHIVED,
)
from app.models.models import (
    AuditLogEntry,
    Form,
    JoinCode,
    TournamentMembership,
    TournamentRole,
    TournamentTrackAssignment,
    University,
)
from tests.conftest import (
    FUTURE_YEAR,
    TOURNAMENT_REQUIRED_FIELDS,
    end_on_local_day,
    end_tournament,
    future_date,
    grant_role,
    login,
    pin_utc_hour,
)

# Required fields every TournamentCreate payload needs now (state/level/division
# + non-null dates). Tests that only care about other fields spread this in.
REQUIRED_FIELDS = TOURNAMENT_REQUIRED_FIELDS


# ---------------------------------------------------------------------------
# GET /tournaments/me/ — user's own tournaments
# ---------------------------------------------------------------------------


def test_list_my_tournaments_returns_own(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.get("/tournaments/me/")
    assert response.status_code == 200
    assert td_tournament.id in [t["id"] for t in response.json()]


def test_list_my_tournaments_excludes_others(
    client, td_user, td_tournament, other_user, other_tournament
):
    login(client, "td@test.com", "tdpass")
    ids = [t["id"] for t in client.get("/tournaments/me/").json()]
    assert td_tournament.id in ids
    assert other_tournament.id not in ids


def test_list_my_tournaments_includes_volunteer_membership(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    ids = [t["id"] for t in client.get("/tournaments/me/").json()]
    assert other_tournament.id in ids


def test_list_my_tournaments_admin_without_membership_sees_none(
    client, admin_user, td_tournament, other_tournament
):
    """/me reflects membership only now — admins aren't special-cased here.
    Admin has no membership in either tournament, so the list is empty; they'd
    use GET /admin/tournaments/ for the unrestricted view."""
    login(client, "admin@test.com", "adminpass")
    ids = [t["id"] for t in client.get("/tournaments/me/").json()]
    assert td_tournament.id not in ids
    assert other_tournament.id not in ids


def test_list_my_tournaments_unauthenticated(client):
    assert client.get("/tournaments/me/").status_code == 401


def test_list_my_tournaments_returns_summary_shape(client, td_user, td_tournament, other_user, db):
    """TournamentSummary — event_count/volunteer_count computed, no
    roles/owner_id leaked (those belong to the full TournamentRead detail)."""
    login(client, "td@test.com", "tdpass")
    client.post(
        f"/tournaments/{td_tournament.id}/events/",
        json={
            "tournament_id": td_tournament.id,
            "name": "Boomilever",
            "division": "C",
        },
    )
    grant_role(db, td_tournament, other_user, "Volunteer")

    data = client.get("/tournaments/me/").json()
    summary = next(t for t in data if t["id"] == td_tournament.id)

    assert summary["event_count"] == 1
    assert summary["volunteer_count"] == 2  # owner (td_user) + other_user
    assert "roles" not in summary
    assert "owner_id" not in summary


def test_list_my_tournaments_season_year_starts_in_august(client, td_user):
    login(client, "td@test.com", "tdpass")
    for name, day in [("July", future_date(7, 31)), ("August", future_date(8, 1))]:
        track = {
            "name": "Main",
            "is_primary": True,
            "start_date": day,
            "end_date": day,
            "division": ["B"],
        }
        response = client.post(
            "/tournaments/", json={**REQUIRED_FIELDS, "name": name, "tracks": [track]}
        )
        assert response.status_code == 201, response.text

    seasons = {t["name"]: t["season_year"] for t in client.get("/tournaments/me/").json()}
    assert seasons["July"] == FUTURE_YEAR
    assert seasons["August"] == FUTURE_YEAR + 1


# ---------------------------------------------------------------------------
# POST /tournaments/ — any authenticated user
# ---------------------------------------------------------------------------


def test_create_tournament_minimal(client, td_user):
    login(client, "td@test.com", "tdpass")
    response = client.post(
        "/tournaments/",
        json={
            "name": "Minimal Tournament",
            **REQUIRED_FIELDS,
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Minimal Tournament"
    assert data["is_public"] is False
    assert data["is_verified"] is False


def test_create_tournament_has_zero_roles(client, td_user):
    """New tournaments start with zero TournamentRole rows — the owner has
    full permissions via owner_id, and sets up roles later via apply-template
    or custom creation."""
    login(client, "td@test.com", "tdpass")
    response = client.post(
        "/tournaments/",
        json={
            "name": "Auto Roles",
            **REQUIRED_FIELDS,
        },
    )
    assert response.status_code == 201
    assert response.json()["roles"] == []


def test_create_tournament_auto_creates_membership_with_no_roles(client, td_user, db):
    login(client, "td@test.com", "tdpass")
    response = client.post(
        "/tournaments/",
        json={
            "name": "Auto TournamentMembership",
            **REQUIRED_FIELDS,
        },
    )
    assert response.status_code == 201
    tournament_id = response.json()["id"]
    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == td_user.id,
            TournamentMembership.tournament_id == tournament_id,
        )
        .first()
    )
    assert membership is not None
    roles_held = (
        db.query(TournamentRole)
        .join(TournamentTrackAssignment, TournamentTrackAssignment.role_id == TournamentRole.id)
        .filter(TournamentTrackAssignment.membership_id == membership.id)
        .all()
    )
    assert roles_held == []


def test_create_tournament_full(client, td_user):
    login(client, "td@test.com", "tdpass")
    response = client.post(
        "/tournaments/",
        json={
            "name": "Nationals",
            "state": "Southern California",
            "level": "nationals",
            "timezone": "America/Los_Angeles",
            "is_public": True,
            "tracks": [
                {
                    "name": "Main",
                    "is_primary": True,
                    "start_date": future_date(5, 21),
                    "end_date": future_date(5, 23),
                    "location": "USC",
                    "division": ["B", "C"],
                }
            ],
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Nationals"
    assert data["is_public"] is True
    # The schedule is derived back off the one primary track. A single track
    # spanning May 21-23 really does run on all three days, so its own range
    # expands into the list.
    assert data["dates"] == [future_date(5, 21), future_date(5, 22), future_date(5, 23)]
    assert data["is_multi_day"] is True
    assert data["location"] == "USC"
    assert data["division"] == ["B", "C"]
    assert data["season_year"] == FUTURE_YEAR
    assert len(data["tracks"]) == 1


def test_create_tournament_invalid_dates(client, td_user):
    """end_date before start_date. Both dates are in the future so this can only
    trip the end<start rule — with past dates it would 422 either way and the
    test would still pass with that validator deleted."""
    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "Bad Dates",
                "tracks": [
                    {
                        "name": "Main",
                        "is_primary": True,
                        "start_date": future_date(11, 15),
                        "end_date": future_date(11, 14),
                        "location": "Test Location",
                        "division": ["B"],
                    }
                ],
            },
        ).status_code
        == 422
    )


def test_create_tournament_starting_today_in_its_timezone(client, td_user, monkeypatch):
    """At 05:00 UTC it's still yesterday in Honolulu, so a tournament starting then isn't in the past."""
    now = pin_utc_hour(monkeypatch, 5)
    today = now.astimezone(ZoneInfo("Pacific/Honolulu")).date().isoformat()
    login(client, "td@test.com", "tdpass")
    track = {
        "name": "Main",
        "is_primary": True,
        "start_date": today,
        "end_date": today,
        "location": "Test Location",
        "division": ["C"],
    }
    response = client.post(
        "/tournaments/",
        json={
            "name": "Same Day Tournament",
            **REQUIRED_FIELDS,
            "timezone": "Pacific/Honolulu",
            "tracks": [track],
        },
    )
    assert response.status_code == 201, response.json()


def test_create_tournament_name_with_number_rejected(client, td_user):
    """name must exclude the year — it's derived from start_date instead."""
    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "Nationals 2025",
            },
        ).status_code
        == 422
    )


def test_create_tournament_invalid_state_rejected(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "Bad State",
                "state": "California",  # not valid — must be Southern/Northern California
            },
        ).status_code
        == 422
    )


def test_create_tournament_both_location_and_university_id_rejected(client, td_user, db):
    """The venue XOR moved onto the track along with the venue itself."""
    university = University(name="MIT")
    db.add(university)
    db.commit()

    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "Both Sources",
                "tracks": [
                    {
                        "name": "Main",
                        "is_primary": True,
                        "start_date": future_date(5, 21),
                        "end_date": future_date(5, 23),
                        "location": "Test Location",
                        "university_id": university.id,
                        "division": ["B"],
                    }
                ],
            },
        ).status_code
        == 422
    )


def test_create_tournament_with_neither_location_nor_university_id_is_tbd(client, td_user):
    """A venue is often signed weeks after the date is set, so a tournament
    is creatable without one — the track reads as TBD until it has one."""
    login(client, "td@test.com", "tdpass")
    response = client.post(
        "/tournaments/",
        json={
            **REQUIRED_FIELDS,
            "name": "No Source",
            "tracks": [
                {
                    "name": "Main",
                    "is_primary": True,
                    "start_date": future_date(5, 21),
                    "end_date": future_date(5, 23),
                    "division": ["B"],
                }
            ],
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["location"] is None
    assert body["university"] is None
    assert body["dates"]


def test_create_tournament_with_an_undated_track_is_tbd(client, td_user):
    """The other axis: "we're running, we don't know when". The past-date
    check has no date to judge and must not trip over its absence."""
    login(client, "td@test.com", "tdpass")
    response = client.post(
        "/tournaments/",
        json={
            **REQUIRED_FIELDS,
            "name": "No Dates",
            "tracks": [
                {
                    "name": "Main",
                    "is_primary": True,
                    "location": "Test Location",
                    "division": ["B"],
                }
            ],
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["dates"] == []
    assert body["season_year"] is None
    assert body["is_multi_day"] is False
    assert body["location"] == "Test Location"


def test_create_tournament_without_primary_track_rejected(client, td_user):
    """A tournament with no primary track has no dates, venue or divisions at
    all - every derived property would come back empty."""
    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "No Primary",
                "tracks": [{"name": "Test Writing"}],
            },
        ).status_code
        == 422
    )


def test_create_tournament_cosmetic_track_with_dates_rejected(client, td_user):
    """A cosmetic track carrying a venue would show up in the tournament's
    derived location without ever being a real competition day."""
    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "Cosmetic With Venue",
                "tracks": [
                    {
                        "name": "Main",
                        "is_primary": True,
                        "start_date": future_date(5, 21),
                        "end_date": future_date(5, 23),
                        "location": "USC",
                        "division": ["B"],
                    },
                    {"name": "Test Writing", "location": "Somewhere"},
                ],
            },
        ).status_code
        == 422
    )


def test_create_tournament_multi_track(client, td_user):
    """Two sites a week apart. `dates` is the union of the two days, NOT the
    span between them - the tournament does not run on Feb 14-19, and a range
    would claim it does. Divisions are the union; location stays null because
    there is no one answer, so the caller renders `tracks` instead."""
    login(client, "td@test.com", "tdpass")
    response = client.post(
        "/tournaments/",
        json={
            **REQUIRED_FIELDS,
            "name": "Orange County Regional",
            "tracks": [
                {
                    "name": "Day 1",
                    "is_primary": True,
                    "start_date": future_date(2, 13),
                    "end_date": future_date(2, 13),
                    "location": "UCI",
                    "division": ["C"],
                },
                {
                    "name": "Day 2",
                    "is_primary": True,
                    "start_date": future_date(2, 20),
                    "end_date": future_date(2, 20),
                    "location": "Northwood HS",
                    "division": ["B"],
                },
                {"name": "Test Writing"},
            ],
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["dates"] == [future_date(2, 13), future_date(2, 20)]
    assert data["division"] == ["B", "C"]
    assert data["location"] is None
    assert len(data["tracks"]) == 3


def test_multi_track_dates_exclude_the_gap(client, td_user):
    """A tournament with a track on Feb 13 and another on Feb 20 runs on two
    days. Nothing anywhere may report the six days between them as tournament
    days - that is why `dates` is a list and there is no start/end pair."""
    login(client, "td@test.com", "tdpass")
    data = client.post(
        "/tournaments/",
        json={
            **REQUIRED_FIELDS,
            "name": "Gapped",
            "tracks": [
                {
                    "name": "Day 1",
                    "is_primary": True,
                    "start_date": future_date(2, 13),
                    "end_date": future_date(2, 13),
                    "location": "UCI",
                    "division": ["C"],
                },
                {
                    "name": "Day 2",
                    "is_primary": True,
                    "start_date": future_date(2, 20),
                    "end_date": future_date(2, 20),
                    "location": "Northwood HS",
                    "division": ["B"],
                },
            ],
        },
    ).json()
    assert data["dates"] == [future_date(2, 13), future_date(2, 20)]
    assert future_date(2, 16) not in data["dates"]
    assert "start_date" not in data and "end_date" not in data


def test_track_spanning_days_contributes_each_one(client, td_user):
    """A single track really can run a whole weekend, so its own range does
    expand - the list is a union of per-track ranges, not of start dates."""
    login(client, "td@test.com", "tdpass")
    data = client.post(
        "/tournaments/",
        json={
            **REQUIRED_FIELDS,
            "name": "Weekend",
            "tracks": [
                {
                    "name": "Weekend",
                    "is_primary": True,
                    "start_date": future_date(3, 6),
                    "end_date": future_date(3, 8),
                    "location": "UCI",
                    "division": ["C"],
                }
            ],
        },
    ).json()
    assert data["dates"] == [future_date(3, 6), future_date(3, 7), future_date(3, 8)]


def test_create_tournament_invalid_division_rejected(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "Bad Division",
                "tracks": [
                    {
                        "name": "Main",
                        "is_primary": True,
                        "start_date": future_date(5, 21),
                        "end_date": future_date(5, 23),
                        "location": "Test Location",
                        "division": ["D"],
                    }
                ],
            },
        ).status_code
        == 422
    )


def test_create_tournament_rejects_old_flat_shape(client, td_user):
    """A caller still sending start_date/location/division at the tournament
    level gets a 422, not a tournament with no schedule."""
    login(client, "td@test.com", "tdpass")
    assert (
        client.post(
            "/tournaments/",
            json={
                **REQUIRED_FIELDS,
                "name": "Old Shape",
                "location": "Test Location",
            },
        ).status_code
        == 422
    )


def test_create_tournament_unauthenticated(client):
    assert (
        client.post(
            "/tournaments/",
            json={
                "name": "Sneaky",
                **REQUIRED_FIELDS,
            },
        ).status_code
        == 401
    )


# ---------------------------------------------------------------------------
# GET /tournaments/{id}/ — any member
# ---------------------------------------------------------------------------


def test_get_tournament_member_can_access(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.get(f"/tournaments/{td_tournament.id}/")
    assert response.status_code == 200
    assert response.json()["name"] == td_tournament.name


def test_get_tournament_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/").status_code == 404


def test_get_tournament_admin_can_access_any(client, admin_user, td_tournament):
    login(client, "admin@test.com", "adminpass")
    assert client.get(f"/tournaments/{td_tournament.id}/").status_code == 200


def test_get_tournament_volunteer_member_can_access(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert client.get(f"/tournaments/{other_tournament.id}/").status_code == 200


def test_get_tournament_not_found(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert client.get("/tournaments/9999/").status_code == 404


# ---------------------------------------------------------------------------
# PATCH /tournaments/{id}/ — manage_tournament only
# ---------------------------------------------------------------------------


def test_update_tournament_td_can_patch(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.patch(f"/tournaments/{td_tournament.id}/", json={"name": "New Name"})
    assert response.status_code == 200
    assert response.json()["name"] == "New Name"


def test_update_tournament_volunteer_member_cannot_patch(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    assert (
        client.patch(f"/tournaments/{other_tournament.id}/", json={"name": "Sneaky"}).status_code
        == 403
    )


def test_update_tournament_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert (
        client.patch(f"/tournaments/{other_tournament.id}/", json={"name": "Ghost"}).status_code
        == 404
    )


def test_update_tournament_is_public(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.patch(f"/tournaments/{td_tournament.id}/", json={"is_public": True})
    assert response.status_code == 200
    assert response.json()["is_public"] is True


# ---------------------------------------------------------------------------
# Age disclosure collection toggles — manage_tournament read/write
# ---------------------------------------------------------------------------


def test_update_tournament_sets_collection_toggles(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.patch(
        f"/tournaments/{td_tournament.id}/",
        json={"collect_is_over_18": True, "collect_is_over_21": True},
    )
    assert response.status_code == 200
    assert response.json()["collect_is_over_18"] is True
    assert response.json()["collect_is_over_21"] is True


def test_update_tournament_toggles_default_false(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    data = client.get(f"/tournaments/{td_tournament.id}/").json()
    assert data["collect_is_over_18"] is False
    assert data["collect_is_over_21"] is False


def test_update_tournament_toggles_require_manage_tournament(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    response = client.patch(
        f"/tournaments/{other_tournament.id}/",
        json={"collect_is_over_18": True},
    )
    assert response.status_code == 403


def test_turning_toggle_on_does_not_retroactively_expose_unconsented_members(
    client,
    td_user,
    td_tournament,
    other_user,
    db,
):
    """The whole privacy promise of this feature: an existing member who
    never answered the consent prompt stays hidden the instant a TD flips
    the toggle on — 2.3's gate keys off consent, not collection alone, but
    this proves the two combine correctly end to end."""
    other_user.date_of_birth = date(2000, 1, 1)
    db.commit()
    membership = grant_role(db, td_tournament, other_user, "Volunteer")
    login(client, "td@test.com", "tdpass")

    # Before: not collected, unanswered — omitted either way.
    data = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/").json()
    assert "is_over_18" not in data

    # TD turns it on.
    response = client.patch(f"/tournaments/{td_tournament.id}/", json={"collect_is_over_18": True})
    assert response.status_code == 200

    # After: collected now, but still never consented — still omitted, not null.
    data = client.get(f"/tournaments/{td_tournament.id}/members/{membership.id}/").json()
    assert "is_over_18" not in data


def test_update_tournament_rejects_moved_fields(client, td_user, td_tournament):
    """Dates, venue and divisions are edited per track now. TournamentUpdate
    doesn't declare them, so sending one is a hard 422 rather than a silent
    no-op that leaves the TD thinking it saved."""
    login(client, "td@test.com", "tdpass")
    for field, value in (
        ("location", "Somewhere"),
        ("start_date", "2030-06-01"),
        ("division", ["A"]),
    ):
        response = client.patch(f"/tournaments/{td_tournament.id}/", json={field: value})
        assert response.status_code == 422, field


# ---------------------------------------------------------------------------
# DELETE /tournaments/{id}/ — owner or admin only
# ---------------------------------------------------------------------------


def test_delete_tournament_owner_can_delete(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.delete(f"/tournaments/{td_tournament.id}/").status_code == 204


def test_delete_tournament_admin_can_delete(client, admin_user, td_tournament):
    login(client, "admin@test.com", "adminpass")
    assert client.delete(f"/tournaments/{td_tournament.id}/").status_code == 204


def test_delete_tournament_non_owner_member_cannot_delete(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Tournament Director")
    login(client, "td@test.com", "tdpass")
    assert client.delete(f"/tournaments/{other_tournament.id}/").status_code == 403


def test_delete_tournament_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.delete(f"/tournaments/{other_tournament.id}/").status_code == 404


def test_delete_tournament_not_found(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert client.delete("/tournaments/9999/").status_code == 404


# ---------------------------------------------------------------------------
# POST /tournaments/{id}/archive/ — owner or admin only
# ---------------------------------------------------------------------------


def _make_join_code(db, tournament_id, created_by, code="ARCHIVE1"):
    join_code = JoinCode(
        tournament_id=tournament_id,
        created_by=created_by,
        code=code,
        label="Join code",
        expires_at=None,
        is_active=True,
    )
    db.add(join_code)
    db.commit()
    return join_code


def test_archive_tournament_owner_can_archive(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    response = client.post(f"/tournaments/{td_tournament.id}/archive/")
    assert response.status_code == 200
    assert response.json()["is_archived"] is True


def test_archive_tournament_admin_can_archive(client, admin_user, td_tournament):
    login(client, "admin@test.com", "adminpass")
    assert client.post(f"/tournaments/{td_tournament.id}/archive/").status_code == 200


def test_archive_tournament_non_owner_member_cannot_archive(client, td_user, other_tournament, db):
    """Even a Tournament Director (manage_tournament) can't archive — archive is
    gated on ownership, not permission."""
    grant_role(db, other_tournament, td_user, "Tournament Director")
    login(client, "td@test.com", "tdpass")
    assert client.post(f"/tournaments/{other_tournament.id}/archive/").status_code == 403


def test_archive_tournament_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.post(f"/tournaments/{other_tournament.id}/archive/").status_code == 404


def test_archive_tournament_deactivates_join_codes(client, td_user, td_tournament, db):
    """An archived tournament shouldn't still be joinable."""
    join_code = _make_join_code(db, td_tournament.id, td_user.id)
    login(client, "td@test.com", "tdpass")
    assert client.post(f"/tournaments/{td_tournament.id}/archive/").status_code == 200

    db.refresh(join_code)
    assert join_code.is_active is False


def _make_tournament_form(db, tournament, created_by, status):
    form = Form(
        owner_type="tournament",
        tournament_id=tournament.id,
        chapter_id=None,
        name=f"{status} form",
        status=status,
        created_by=created_by,
    )
    db.add(form)
    db.commit()
    return form


def test_archive_tournament_archives_every_form(client, td_user, td_tournament, db):
    """Drafts too — an archived tournament's form statuses are frozen."""
    draft = _make_tournament_form(db, td_tournament, td_user.id, "draft")
    published = _make_tournament_form(db, td_tournament, td_user.id, "published")
    login(client, "td@test.com", "tdpass")
    assert client.post(f"/tournaments/{td_tournament.id}/archive/").status_code == 200

    db.refresh(draft)
    db.refresh(published)
    assert draft.status == "archived"
    assert published.status == "archived"


def test_unarchive_tournament_leaves_forms_archived(client, td_user, td_tournament, db):
    """The TD republishes deliberately rather than everything reopening at once."""
    form = _make_tournament_form(db, td_tournament, td_user.id, "published")
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")
    assert client.post(f"/tournaments/{td_tournament.id}/unarchive/").status_code == 200

    db.refresh(form)
    assert form.status == "archived"


def test_archive_tournament_writes_audit_entry(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")

    entry = (
        db.query(AuditLogEntry)
        .filter(
            AuditLogEntry.tournament_id == td_tournament.id,
            AuditLogEntry.action == TOURNAMENT_ARCHIVED,
        )
        .one()
    )
    assert entry.actor_id == td_user.id
    assert entry.target_type == "tournament"
    assert entry.target_id == td_tournament.id


def test_archived_tournament_rejects_patch(client, td_user, td_tournament):
    """require_not_archived — archived tournaments stay readable but frozen."""
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")

    assert (
        client.patch(f"/tournaments/{td_tournament.id}/", json={"name": "Renamed"}).status_code
        == 403
    )


def test_archived_tournament_still_readable(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")

    response = client.get(f"/tournaments/{td_tournament.id}/")
    assert response.status_code == 200
    assert response.json()["is_archived"] is True


def test_archived_tournament_rejects_delete(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")

    assert client.delete(f"/tournaments/{td_tournament.id}/").status_code == 403


def test_archived_tournament_admin_can_delete(client, admin_user, td_tournament, db):
    """Admin cleanup has to reach archived tournaments — the owner-facing
    403 above is about not letting a TD erase a historical record."""
    td_tournament.is_archived = True
    db.commit()

    login(client, "admin@test.com", "adminpass")
    assert client.delete(f"/tournaments/{td_tournament.id}/").status_code == 204


# ---------------------------------------------------------------------------
# POST /tournaments/{id}/unarchive/ — owner or admin, admin-only once ended
# ---------------------------------------------------------------------------


def test_unarchive_tournament_owner_can_unarchive_before_end_date(client, td_user, td_tournament):
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")

    response = client.post(f"/tournaments/{td_tournament.id}/unarchive/")
    assert response.status_code == 200
    assert response.json()["is_archived"] is False


def test_unarchive_tournament_owner_forbidden_once_ended(client, td_user, td_tournament, db):
    """A tournament past its end_date is a historical record — admin only."""
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")
    end_tournament(db, td_tournament)

    response = client.post(f"/tournaments/{td_tournament.id}/unarchive/")
    assert response.status_code == 403
    assert "admin" in response.json()["detail"].lower()


def test_unarchive_tournament_admin_can_unarchive_ended(client, admin_user, td_tournament, db):
    end_tournament(db, td_tournament)
    login(client, "admin@test.com", "adminpass")
    td_tournament.is_archived = True
    db.commit()

    response = client.post(f"/tournaments/{td_tournament.id}/unarchive/")
    assert response.status_code == 200
    assert response.json()["is_archived"] is False


def test_unarchive_ended_tournament_sets_archive_override(client, admin_user, td_tournament, db):
    """archive_override_at stops the auto-archive job from immediately
    re-archiving a tournament an admin just pulled back out."""
    end_tournament(db, td_tournament)
    td_tournament.is_archived = True
    db.commit()

    login(client, "admin@test.com", "adminpass")
    client.post(f"/tournaments/{td_tournament.id}/unarchive/")

    db.refresh(td_tournament)
    assert td_tournament.archive_override_at is not None


def test_unarchive_before_end_date_leaves_override_unset(client, td_user, td_tournament, db):
    """Only an ended tournament needs the override — a manual archive doesn't."""
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")
    client.post(f"/tournaments/{td_tournament.id}/unarchive/")

    db.refresh(td_tournament)
    assert td_tournament.archive_override_at is None


def test_unarchive_tournament_non_owner_member_forbidden(client, td_user, other_tournament, db):
    grant_role(db, other_tournament, td_user, "Tournament Director")
    other_tournament.is_archived = True
    db.commit()

    login(client, "td@test.com", "tdpass")
    assert client.post(f"/tournaments/{other_tournament.id}/unarchive/").status_code == 403


def test_unarchive_tournament_non_member_gets_404(client, td_user, other_tournament):
    login(client, "td@test.com", "tdpass")
    assert client.post(f"/tournaments/{other_tournament.id}/unarchive/").status_code == 404


def test_unarchive_tournament_writes_audit_entry(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")
    client.post(f"/tournaments/{td_tournament.id}/unarchive/")

    entry = (
        db.query(AuditLogEntry)
        .filter(
            AuditLogEntry.tournament_id == td_tournament.id,
            AuditLogEntry.action == TOURNAMENT_UNARCHIVED,
        )
        .one()
    )
    assert entry.actor_id == td_user.id


def test_unarchive_owner_allowed_on_last_day_in_tournament_timezone(
    client, td_user, td_tournament, db, monkeypatch
):
    """At 05:00 UTC, Honolulu's today is UTC's yesterday; it hasn't ended until it ends there."""
    now = pin_utc_hour(monkeypatch, 5)
    login(client, "td@test.com", "tdpass")
    client.post(f"/tournaments/{td_tournament.id}/archive/")
    end_on_local_day(db, td_tournament, "Pacific/Honolulu", 0, now)

    response = client.post(f"/tournaments/{td_tournament.id}/unarchive/")
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# POST /tournaments/{id}/transfer-ownership/ — owner only
# ---------------------------------------------------------------------------


def test_transfer_ownership_owner_can_transfer(client, td_user, td_tournament, other_user, db):
    grant_role(db, td_tournament, other_user, "Volunteer")
    login(client, "td@test.com", "tdpass")

    response = client.post(
        f"/tournaments/{td_tournament.id}/transfer-ownership/",
        json={"new_owner_id": other_user.id},
    )
    assert response.status_code == 200
    assert response.json()["owner_id"] == other_user.id


def test_transfer_ownership_rejected_on_archived_tournament(
    client, td_user, td_tournament, other_user, db
):
    grant_role(db, td_tournament, other_user, "Volunteer")
    td_tournament.is_archived = True
    db.commit()
    login(client, "td@test.com", "tdpass")

    response = client.post(
        f"/tournaments/{td_tournament.id}/transfer-ownership/",
        json={"new_owner_id": other_user.id},
    )
    assert response.status_code == 403


def test_transfer_ownership_requires_an_accepted_new_owner(
    client, td_user, td_tournament, other_user, db
):
    """Can't hand a tournament to someone who isn't in it, or who was invited and hasn't
    accepted."""
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}/transfer-ownership/"
    assert client.post(url, json={"new_owner_id": other_user.id}).status_code == 400

    db.add(
        TournamentMembership(
            tournament_id=td_tournament.id,
            user_id=other_user.id,
            source="import",
            accepted_at=null(),
        )
    )
    db.commit()
    response = client.post(url, json={"new_owner_id": other_user.id})
    assert response.status_code == 400
    assert "accepted" in response.json()["detail"]
    db.refresh(td_tournament)
    assert td_tournament.owner_id == td_user.id


def test_transfer_ownership_non_owner_member_forbidden(client, td_user, other_tournament, db):
    """manage_tournament isn't enough — transfer is owner-only."""
    grant_role(db, other_tournament, td_user, "Tournament Director")
    login(client, "td@test.com", "tdpass")

    response = client.post(
        f"/tournaments/{other_tournament.id}/transfer-ownership/",
        json={"new_owner_id": td_user.id},
    )
    assert response.status_code == 403


def test_transfer_ownership_non_member_gets_404(client, td_user, other_tournament, other_user):
    login(client, "td@test.com", "tdpass")
    response = client.post(
        f"/tournaments/{other_tournament.id}/transfer-ownership/",
        json={"new_owner_id": other_user.id},
    )
    assert response.status_code == 404


def test_transfer_ownership_old_owner_keeps_roles(client, td_user, td_tournament, other_user, db):
    """Transfer moves owner_id only — no roles are auto-added or auto-removed."""
    grant_role(db, td_tournament, other_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    client.post(
        f"/tournaments/{td_tournament.id}/transfer-ownership/",
        json={"new_owner_id": other_user.id},
    )

    old_owner_membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.tournament_id == td_tournament.id,
            TournamentMembership.user_id == td_user.id,
        )
        .one()
    )
    # membership.roles is the distinct TournamentRole list itself now, so
    # there is no join row to look the label up through.
    labels = [role.label for role in old_owner_membership.roles]
    assert labels == ["Tournament Director"]


def test_transfer_ownership_logs_both_parties(client, td_user, td_tournament, other_user, db):
    """extra_data carries old/new names so the log stays readable after a
    user is renamed or deleted."""
    grant_role(db, td_tournament, other_user, "Volunteer")
    login(client, "td@test.com", "tdpass")
    client.post(
        f"/tournaments/{td_tournament.id}/transfer-ownership/",
        json={"new_owner_id": other_user.id},
    )

    entry = (
        db.query(AuditLogEntry)
        .filter(
            AuditLogEntry.tournament_id == td_tournament.id,
            AuditLogEntry.action == OWNERSHIP_TRANSFERRED,
        )
        .one()
    )
    assert entry.extra_data["old"]["id"] == td_user.id
    assert entry.extra_data["new"]["id"] == other_user.id
    assert entry.extra_data["new"]["name"] == "Other User"


def test_update_tournament_logs_only_what_changed(client, td_user, td_tournament, db):
    login(client, "td@test.com", "tdpass")
    url = f"/tournaments/{td_tournament.id}/"
    client.patch(url, json={"level": td_tournament.level})
    client.patch(url, json={"level": "state", "is_public": True, "name": td_tournament.name})

    [entry] = db.query(AuditLogEntry).filter_by(action="tournament_updated")
    assert entry.actor_id == td_user.id
    assert entry.extra_data == {
        "changes": [
            {"field": "level", "old": "invitational", "new": "state"},
            {"field": "is_public", "old": False, "new": True},
        ]
    }
