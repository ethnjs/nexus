"""Tests for the unified POST /join/ endpoint (app/api/routes/join.py) —
dispatches a single global join code to either tournament or chapter
redemption depending on which target it points to."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import null
from sqlalchemy.exc import IntegrityError

from app.models.models import (
    AuditLogEntry,
    ChapterMembership,
    JoinCode,
    MembershipPerson,
    TournamentMembership,
    TournamentRole,
    TournamentTrackAssignment,
)
from tests.api.chapter._helpers import make_chapter, make_university, make_user
from tests.conftest import grant_role, login


def make_tournament_join_code(db, tournament_id, created_by, **kwargs):
    defaults = {"code": "JOIN1234", "label": "Join code", "expires_at": None, "is_active": True}
    defaults.update(kwargs)
    join_code = JoinCode(tournament_id=tournament_id, created_by=created_by, **defaults)
    db.add(join_code)
    db.commit()
    db.refresh(join_code)
    return join_code


def make_chapter_join_code(db, chapter_id, created_by, **kwargs):
    defaults = {"code": "JOIN1234", "label": "Join code", "expires_at": None, "is_active": True}
    defaults.update(kwargs)
    join_code = JoinCode(chapter_id=chapter_id, created_by=created_by, **defaults)
    db.add(join_code)
    db.commit()
    db.refresh(join_code)
    return join_code


# ---------------------------------------------------------------------------
# Shared behavior — auth, missing code, unknown code
# ---------------------------------------------------------------------------


def test_join_requires_authentication(client):
    assert client.post("/join/?code=JOIN1234").status_code == 401


def test_join_rejects_missing_code(client, td_user):
    login(client, "td@test.com", "tdpass")
    assert client.post("/join/").status_code == 422


@pytest.mark.parametrize("code", ["SHORT", "TOO-LONG9", "UNKNOWN1"])
def test_join_rejects_code_that_does_not_exist(client, td_user, code):
    login(client, "td@test.com", "tdpass")
    response = client.post(f"/join/?code={code}")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid or expired join code"


# ---------------------------------------------------------------------------
# GET /join/preview/ — public, no auth
# ---------------------------------------------------------------------------


def test_preview_tournament_code_includes_age_disclosure_flags(client, td_user, td_tournament, db):
    """Unauthenticated preview must expose whether the tournament collects an
    age flag — the frontend join flow needs this before the visitor even
    signs in, to decide whether to show the consent step at all."""
    td_tournament.collect_is_over_18 = True
    db.commit()
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="PREVIEW1")

    response = client.get("/join/preview/?code=PREVIEW1")
    assert response.status_code == 200
    data = response.json()
    assert data["collect_is_over_18"] is True
    assert data["collect_is_over_21"] is False


# ---------------------------------------------------------------------------
# Tournament codes
# ---------------------------------------------------------------------------


def test_join_tournament_success_creates_interested_membership(
    client, td_user, td_tournament, other_user, db
):
    join_code = make_tournament_join_code(db, td_tournament.id, td_user.id, code="USECOUNT")
    login(client, "other@test.com", "otherpass")

    response = client.post("/join/?code=USECOUNT")
    assert response.status_code == 201
    data = response.json()
    assert data["type"] == "tournament"
    assert data["target_id"] == td_tournament.id

    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == other_user.id,
            TournamentMembership.tournament_id == td_tournament.id,
        )
        .first()
    )
    assert membership is not None
    assert membership.roles == []
    assert data["membership_id"] == membership.id

    db.refresh(join_code)
    assert join_code.use_count == 1


def test_join_tournament_code_ignores_case(client, td_user, td_tournament, other_user, db):
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="MiXed234")

    assert client.get("/join/preview/?code=mixed234").status_code == 200
    login(client, "other@test.com", "otherpass")
    assert client.post("/join/?code=MIXED234").status_code == 201


def test_join_tournament_grants_invite_roles_tournament_wide(
    client, td_user, td_tournament, other_user, db
):
    """A role that gained permissions after it was attached is neither previewed nor granted."""
    roles = {
        r.label: r
        for r in db.query(TournamentRole).filter(
            TournamentRole.tournament_id == td_tournament.id,
            TournamentRole.label.in_(["Volunteer", "Test Writer"]),
        )
    }
    make_tournament_join_code(
        db, td_tournament.id, td_user.id, code="ROLES123", roles=list(roles.values())
    )
    roles["Test Writer"].permissions = ["manage_events"]
    db.commit()

    assert client.get("/join/preview/?code=ROLES123").json()["roles"] == ["Volunteer"]

    login(client, "other@test.com", "otherpass")
    membership_id = client.post("/join/?code=ROLES123").json()["membership_id"]

    assignments = db.query(TournamentTrackAssignment).filter_by(membership_id=membership_id).all()
    assert [(a.role_id, a.is_tournament_wide) for a in assignments] == [
        (roles["Volunteer"].id, True)
    ]
    [entry] = db.query(AuditLogEntry).filter_by(action="member_joined")
    assert (entry.actor_id, entry.target_id) == (other_user.id, membership_id)
    assert entry.extra_data == {
        "join_code": "ROLES123",
        "label": "Join code",
        "roles": ["Volunteer"],
    }


def test_joining_accepts_the_invitation_waiting_for_you(
    client, td_user, td_tournament, other_user, db
):
    """Someone an import invited joins by code: the waiting membership is accepted, keeping
    what it holds, rather than a second one made."""
    waiting = TournamentMembership(
        user_id=other_user.id, tournament_id=td_tournament.id, source="import", accepted_at=null()
    )
    db.add(waiting)
    db.add(
        MembershipPerson(membership=waiting, tournament_id=td_tournament.id, email="other@test.com")
    )
    volunteer = (
        db.query(TournamentRole).filter_by(tournament_id=td_tournament.id, label="Volunteer").one()
    )
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="WAITING1", roles=[volunteer])
    login(client, "other@test.com", "otherpass")

    joined = client.post("/join/?code=WAITING1")
    assert (joined.status_code, joined.json()["membership_id"]) == (201, waiting.id)
    db.expire_all()
    linked = db.get(TournamentMembership, waiting.id)
    assert (linked.user_id, linked.accepted_at is not None, linked.person) == (
        other_user.id,
        True,
        None,
    )
    assert [r.label for r in linked.held_roles] == ["Volunteer"]
    assert db.query(TournamentMembership).filter_by(tournament_id=td_tournament.id).count() == 2
    [entry] = db.query(AuditLogEntry)
    assert (entry.action, entry.extra_data["join_code"]) == ("membership_accepted", "WAITING1")
    # Now accepted, joining again is refused like any member.
    assert client.post("/join/?code=WAITING1").status_code == 409


def test_join_tournament_rejects_deactivated_code(client, td_user, td_tournament, other_user, db):
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="INACTIVE", is_active=False)
    login(client, "other@test.com", "otherpass")

    response = client.post("/join/?code=INACTIVE")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid or expired join code"


def test_join_tournament_rejects_expired_code(client, td_user, td_tournament, other_user, db):
    expired_at = datetime.now(UTC) - timedelta(hours=1)
    make_tournament_join_code(
        db, td_tournament.id, td_user.id, code="EXPIRED1", expires_at=expired_at
    )
    login(client, "other@test.com", "otherpass")

    response = client.post("/join/?code=EXPIRED1")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid or expired join code"


def test_join_tournament_rejects_existing_member(client, td_user, td_tournament, other_user, db):
    grant_role(db, td_tournament, other_user, "Volunteer")
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="AGAIN123")
    login(client, "other@test.com", "otherpass")

    response = client.post("/join/?code=AGAIN123")
    assert response.status_code == 409
    assert response.json()["detail"] == "Already a member of this tournament"


def test_join_tournament_handles_membership_integrity_conflict(
    client, td_user, td_tournament, other_user, db, monkeypatch
):
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="RACE1234")
    login(client, "other@test.com", "otherpass")

    def raise_integrity_error():
        raise IntegrityError(
            "INSERT INTO tournament_memberships", {}, Exception("duplicate membership")
        )

    monkeypatch.setattr(db, "commit", raise_integrity_error)
    response = client.post("/join/?code=RACE1234")
    assert response.status_code == 409
    assert response.json()["detail"] == "Already a member of this tournament"


# ---------------------------------------------------------------------------
# Tournament codes — age disclosure consent
# ---------------------------------------------------------------------------


def test_join_tournament_requires_consent_when_collecting_age_flag(
    client, td_user, td_tournament, other_user, db
):
    td_tournament.collect_is_over_18 = True
    db.commit()
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="AGEGATE1")
    login(client, "other@test.com", "otherpass")

    response = client.post("/join/?code=AGEGATE1")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "age_disclosure_required"
    assert (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == other_user.id,
            TournamentMembership.tournament_id == td_tournament.id,
        )
        .first()
        is None
    )


def test_join_tournament_succeeds_with_consent_and_sets_timestamp(
    client, td_user, td_tournament, other_user, db
):
    td_tournament.collect_is_over_21 = True
    db.commit()
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="AGEGATE2")
    login(client, "other@test.com", "otherpass")

    response = client.post("/join/?code=AGEGATE2", json={"age_disclosure_consent": True})
    assert response.status_code == 201

    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == other_user.id,
            TournamentMembership.tournament_id == td_tournament.id,
        )
        .first()
    )
    assert membership.age_consented_at is not None


def test_join_tournament_ignores_consent_field_when_not_collecting(
    client, td_user, td_tournament, other_user, db
):
    """Neither flag collected — join succeeds with no consent at all, and
    age_disclosure stays null rather than being set to "consented" for a
    tournament that never asked."""
    make_tournament_join_code(db, td_tournament.id, td_user.id, code="NOGATE01")
    login(client, "other@test.com", "otherpass")

    response = client.post("/join/?code=NOGATE01")
    assert response.status_code == 201

    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == other_user.id,
            TournamentMembership.tournament_id == td_tournament.id,
        )
        .first()
    )
    assert membership.age_consented_at is None


# ---------------------------------------------------------------------------
# Chapter codes
# ---------------------------------------------------------------------------


def test_join_chapter_success_increments_use_count(client, admin_user, db):
    university = make_university(db)
    chapter = make_chapter(db, university.id)
    join_code = make_chapter_join_code(db, chapter.id, admin_user.id, code="USECOUNT")
    assert join_code.use_count == 0

    joiner = make_user(db, "usecountjoiner@example.com", password="JoinPass123!")
    login(client, "usecountjoiner@example.com", "JoinPass123!")

    response = client.post("/join/?code=USECOUNT")
    assert response.status_code == 201
    data = response.json()
    assert data["type"] == "chapter"
    assert data["target_id"] == chapter.id

    membership = db.query(ChapterMembership).filter_by(user_id=joiner.id).first()
    assert membership is not None
    assert membership.role == "member"
    assert data["membership_id"] == membership.id

    db.refresh(join_code)
    assert join_code.use_count == 1


def test_join_chapter_rejects_existing_member(client, td_user, admin_user, db):
    university = make_university(db)
    chapter = make_chapter(db, university.id)
    db.add(ChapterMembership(chapter_id=chapter.id, user_id=td_user.id, role="member"))
    db.commit()
    make_chapter_join_code(db, chapter.id, admin_user.id, code="JOIN1234")
    login(client, "td@test.com", "tdpass")

    response = client.post("/join/?code=JOIN1234")
    assert response.status_code == 400
    assert response.json()["detail"] == "User is already a member of a chapter"


def test_join_chapter_rejects_deactivated_code(client, td_user, admin_user, db):
    university = make_university(db)
    chapter = make_chapter(db, university.id)
    make_chapter_join_code(db, chapter.id, admin_user.id, code="INACTIVE", is_active=False)
    login(client, "td@test.com", "tdpass")

    response = client.post("/join/?code=INACTIVE")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid or expired join code"


def test_join_chapter_rejects_expired_code(client, td_user, admin_user, db):
    university = make_university(db)
    chapter = make_chapter(db, university.id)
    expired_at = datetime.now(UTC) - timedelta(hours=1)
    make_chapter_join_code(db, chapter.id, admin_user.id, code="EXPIRED1", expires_at=expired_at)
    login(client, "td@test.com", "tdpass")

    response = client.post("/join/?code=EXPIRED1")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid or expired join code"


def test_join_chapter_handles_membership_integrity_conflict(
    client, td_user, admin_user, db, monkeypatch
):
    university = make_university(db)
    chapter = make_chapter(db, university.id)
    make_chapter_join_code(db, chapter.id, admin_user.id)
    login(client, "td@test.com", "tdpass")

    def raise_integrity_error():
        raise IntegrityError(
            "INSERT INTO chapter_memberships", {}, Exception("duplicate membership")
        )

    monkeypatch.setattr(db, "commit", raise_integrity_error)
    response = client.post("/join/?code=JOIN1234")
    assert response.status_code == 400
    assert response.json()["detail"] == "User is already a member of a chapter"
