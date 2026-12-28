"""Tests for /admin/users and /users/me endpoints."""

from datetime import date, timedelta
from typing import Any

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from app.core import email_suppression
from app.core.auth import consume_verification_token, create_verification_token, hash_password
from app.core.legal import TERMS_VERSION
from app.core.user_emails import new_user
from app.models.models import (
    EmailCode,
    EmailSuppression,
    Event,
    EventCategory,
    OAuthIdentity,
    OAuthProvider,
    University,
    User,
    UserCompetitionExperience,
    UserVolunteerExperience,
)
from tests.conftest import add_email, end_tournament, form_response, grant_role, login

VALID_PHONE = "9495551234"


def _born_years_ago(years: int) -> date:
    """A birth date that makes the user exactly `years` old today."""
    return date(date.today().year - years, 1, 1)


def _db_user(db, email="alice@example.com", **kwargs):
    """Create a user directly in the DB for test setup."""
    defaults: dict[str, Any] = {
        "first_name": "Alice",
        "last_name": "Smith",
        "email": email,
        "hashed_password": hash_password("Password@1"),
        "role": "user",
        "status": "active",
    }
    defaults.update(kwargs)
    user = new_user(**defaults)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# GET /admin/users/ — admin only
# ---------------------------------------------------------------------------


class TestAdminListUsers:
    def test_admin_can_list_users(self, client, admin_user, td_user):
        login(client, "admin@test.com", "adminpass")
        res = client.get("/admin/users/")
        assert res.status_code == 200
        assert len(res.json()) >= 2

    def test_list_carries_each_users_profile(self, client, admin_user, td_user, db):
        """The table's affiliation and year level columns read these straight
        off the list, rather than fetching every user."""
        from app.models.models import University

        ucla = University(name="University of California, Los Angeles", abbreviation="UCLA")
        db.add(ucla)
        db.flush()
        td_user.student_status = "Undergraduate"
        td_user.university_id = ucla.id
        td_user.year_level = 2
        db.commit()

        login(client, "admin@test.com", "adminpass")
        row = next(u for u in client.get("/admin/users/").json() if u["id"] == td_user.id)
        assert row["student_status"] == "Undergraduate"
        assert row["university"]["abbreviation"] == "UCLA"
        assert row["year_level"] == 2
        assert row["employer"] is None

    def test_list_says_whether_each_profile_is_complete(self, client, admin_user, td_user, db):
        """Complete means what the dashboard's banner means: pronouns aren't
        required, and "yes, I have experience" needs at least one entry."""
        from datetime import date

        from app.models.models import UserVolunteerExperience

        td_user.first_name, td_user.last_name = "Tess", "Director"
        td_user.phone = "5555550100"
        td_user.date_of_birth = date(1990, 1, 1)
        td_user.shirt_size = "M"
        td_user.dietary_restriction = "None"
        td_user.student_status = "Non-Student"
        td_user.employer = "Acme"
        td_user.has_competition_experience = False
        td_user.has_volunteer_experience = True
        db.commit()

        login(client, "admin@test.com", "adminpass")
        rows = {u["id"]: u for u in client.get("/admin/users/").json()}
        # Says yes to volunteering, but has logged none yet.
        assert rows[td_user.id]["is_profile_complete"] is False
        assert rows[admin_user.id]["is_profile_complete"] is False

        db.add(
            UserVolunteerExperience(
                user_id=td_user.id, tournament_name="Regionals", year=2024, role="Proctor"
            )
        )
        db.commit()
        rows = {u["id"]: u for u in client.get("/admin/users/").json()}
        assert rows[td_user.id]["is_profile_complete"] is True

    def test_non_admin_forbidden(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.get("/admin/users/").status_code == 403

    def test_unauthenticated_forbidden(self, client):
        assert client.get("/admin/users/").status_code == 401


# ---------------------------------------------------------------------------
# GET /admin/users/{id}/ — admin only
# ---------------------------------------------------------------------------


class TestAdminGetUser:
    def test_admin_can_get_user(self, client, admin_user, db):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        assert client.get(f"/admin/users/{alice.id}/").status_code == 200

    def test_non_admin_forbidden(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.get("/admin/users/1/").status_code == 403

    def test_not_found(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert client.get("/admin/users/9999/").status_code == 404

    def test_unauthenticated_forbidden(self, client):
        assert client.get("/admin/users/1/").status_code == 401


# ---------------------------------------------------------------------------
# GET /admin/users/by-email/{email}/ — admin only
# ---------------------------------------------------------------------------


class TestAdminGetUserByEmail:
    def test_admin_can_get_by_email(self, client, admin_user, db):
        _db_user(db)
        login(client, "admin@test.com", "adminpass")
        assert client.get("/admin/users/by-email/alice@example.com/").status_code == 200

    def test_not_found(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert client.get("/admin/users/by-email/nobody@example.com/").status_code == 404

    def test_non_admin_forbidden(self, client, td_user, db):
        _db_user(db)
        login(client, "td@test.com", "tdpass")
        assert client.get("/admin/users/by-email/alice@example.com/").status_code == 403

    def test_unauthenticated_forbidden(self, client, db):
        _db_user(db)
        assert client.get("/admin/users/by-email/alice@example.com/").status_code == 401


# ---------------------------------------------------------------------------
# PATCH /admin/users/{id} — admin only, role + status only
# ---------------------------------------------------------------------------


class TestAdminUpdateUser:
    def test_admin_can_change_role(self, client, admin_user, db):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"role": "admin"})
        assert res.status_code == 200
        assert res.json()["role"] == "admin"

    def test_admin_can_disable_user(self, client, admin_user, db):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"status": "deactivated"})
        assert res.status_code == 200
        assert res.json()["status"] == "deactivated"

    def test_accounts_cannot_be_moved_into_or_out_of_invited(self, client, admin_user, db):
        alice = _db_user(db)
        alice.status = "invited"
        bob = _db_user(db, email="bob@example.com")
        db.commit()
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"status": "active"})
        assert res.status_code == 400
        res = client.patch(f"/admin/users/{bob.id}/", json={"status": "invited"})
        assert res.status_code == 400
        db.expire_all()
        assert (db.get(User, alice.id).status, db.get(User, bob.id).status) == ("invited", "active")

    def test_disabled_user_cannot_login(self, client, admin_user, db):
        # Confirms disabling actually revokes access, not just flips a flag
        alice = _db_user(db, email="alice@example.com")
        login(client, "admin@test.com", "adminpass")
        client.patch(f"/admin/users/{alice.id}/", json={"status": "deactivated"})
        assert login(client, "alice@example.com", "Password@1").status_code == 401

    def test_invalid_role_rejected(self, client, admin_user, db):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        assert (
            client.patch(f"/admin/users/{alice.id}/", json={"role": "superuser"}).status_code == 422
        )

    def test_locking_revokes_existing_session(self, client, admin_user, db):
        # Every move off "active" cuts off an already-logged-in device
        # immediately rather than only blocking future logins.
        alice = _db_user(db, email="alice@example.com")
        login(client, "alice@example.com", "Password@1")
        alice_cookie = client.cookies.get("access_token")
        assert client.get("/users/me/").status_code == 200

        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"status": "locked"})
        assert res.status_code == 200
        assert res.json()["status"] == "locked"

        client.cookies.set("access_token", alice_cookie)
        assert client.get("/users/me/").status_code == 401

    def test_deactivating_revokes_existing_session(self, client, admin_user, db):
        """Deactivation is not a "future logins only" flag — an admin-set
        deactivation has to drop the live session the same way locking does."""
        alice = _db_user(db, email="alice@example.com")
        login(client, "alice@example.com", "Password@1")
        alice_cookie = client.cookies.get("access_token")
        assert client.get("/users/me/").status_code == 200

        login(client, "admin@test.com", "adminpass")
        assert (
            client.patch(f"/admin/users/{alice.id}/", json={"status": "deactivated"}).status_code
            == 200
        )

        client.cookies.set("access_token", alice_cookie)
        assert client.get("/users/me/").status_code == 401

    def test_admin_can_reactivate_user(self, client, admin_user, db):
        """Admin-only reactivation is the only way back from deactivated or
        locked — there is no logged-out self-service path."""
        alice = _db_user(db, email="alice@example.com", status="deactivated")
        assert login(client, "alice@example.com", "Password@1").status_code == 401

        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"status": "active"})
        assert res.status_code == 200
        assert res.json()["status"] == "active"

        assert login(client, "alice@example.com", "Password@1").status_code == 200

    def test_reactivating_does_not_revoke_admin_session(self, client, admin_user, db):
        """Only a move *off* active revokes. Restoring a user must not knock
        the acting admin's own session out."""
        alice = _db_user(db, status="locked")
        login(client, "admin@test.com", "adminpass")
        assert (
            client.patch(f"/admin/users/{alice.id}/", json={"status": "active"}).status_code == 200
        )
        assert client.get("/users/me/").status_code == 200

    def test_role_only_update_leaves_sessions_alone(self, client, admin_user, db):
        """A role change is not a status change — promoting a user must not
        sign them out."""
        alice = _db_user(db, email="alice@example.com")
        login(client, "alice@example.com", "Password@1")
        alice_cookie = client.cookies.get("access_token")

        login(client, "admin@test.com", "adminpass")
        assert client.patch(f"/admin/users/{alice.id}/", json={"role": "admin"}).status_code == 200

        client.cookies.set("access_token", alice_cookie)
        assert client.get("/users/me/").status_code == 200

    def test_cannot_demote_self(self, client, admin_user, db):
        """The demote would drop the very permission needed to undo it."""
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{admin_user.id}/", json={"role": "user"})
        assert res.status_code == 400
        db.refresh(admin_user)
        assert admin_user.role == "admin"

    def test_cannot_deactivate_self(self, client, admin_user, db):
        """A misclick on your own row would revoke your session on the way out."""
        login(client, "admin@test.com", "adminpass")
        assert (
            client.patch(
                f"/admin/users/{admin_user.id}/", json={"status": "deactivated"}
            ).status_code
            == 400
        )
        assert (
            client.patch(f"/admin/users/{admin_user.id}/", json={"status": "locked"}).status_code
            == 400
        )
        db.refresh(admin_user)
        assert admin_user.status == "active"

    def test_can_still_promote_self_noop(self, client, admin_user):
        """Only *losing* role or status is guarded — setting what you already
        have must not 400."""
        login(client, "admin@test.com", "adminpass")
        assert (
            client.patch(f"/admin/users/{admin_user.id}/", json={"role": "admin"}).status_code
            == 200
        )
        assert (
            client.patch(f"/admin/users/{admin_user.id}/", json={"status": "active"}).status_code
            == 200
        )

    def test_can_demote_another_admin(self, client, admin_user, db):
        """The guard is about acting on yourself, not about admins generally."""
        other = _db_user(db, email="other@example.com", role="admin")
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{other.id}/", json={"role": "user"})
        assert res.status_code == 200
        assert res.json()["role"] == "user"

    def test_non_admin_forbidden(self, client, td_user, db):
        alice = _db_user(db)
        login(client, "td@test.com", "tdpass")
        assert client.patch(f"/admin/users/{alice.id}/", json={"role": "admin"}).status_code == 403

    def test_not_found(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert client.patch("/admin/users/9999/", json={"role": "user"}).status_code == 404


# ---------------------------------------------------------------------------
# DELETE /admin/users/{id}/ — admin only
# ---------------------------------------------------------------------------


class TestAdminDeleteUser:
    def test_admin_can_delete_user(self, client, admin_user, db):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{alice.id}/").status_code == 204
        assert client.get(f"/admin/users/{alice.id}/").status_code == 404

    def test_non_admin_forbidden(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.delete("/admin/users/1/").status_code == 403

    def test_cannot_delete_self(self, client, admin_user, db):
        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{admin_user.id}/").status_code == 400
        assert db.query(User).filter(User.id == admin_user.id).first() is not None

    def test_can_delete_another_admin(self, client, admin_user, db):
        other = _db_user(db, email="other@example.com", role="admin")
        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{other.id}/").status_code == 204

    def test_not_found(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert client.delete("/admin/users/9999/").status_code == 404

    def test_unauthenticated_forbidden(self, client):
        assert client.delete("/admin/users/1/").status_code == 401

    def test_deletes_form_responses(self, client, admin_user, td_tournament, db):
        """Used to 500: the ORM nulled the response's owner instead of letting
        the DB cascade it."""
        from app.core.tournament.audit import (
            FORM_RESPONSE_SUBMITTED,
            FORM_RESPONSE_UPDATED,
            log_action,
        )
        from app.models.models import AuditLogEntry, Form, FormResponse

        alice = _db_user(db)
        grant_role(db, td_tournament, alice, "Volunteer")
        form = Form(
            owner_type="tournament",
            tournament_id=td_tournament.id,
            name="Signup",
            created_by=td_tournament.owner_id,
            status="published",
        )
        db.add(form)
        db.flush()
        db.add(form_response(db, form, alice.id))
        log_action(db, td_tournament.id, alice.id, FORM_RESPONSE_SUBMITTED)
        log_action(db, td_tournament.id, alice.id, FORM_RESPONSE_UPDATED)
        db.commit()

        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{alice.id}/").status_code == 204
        db.expire_all()
        # The entry holding their answers goes with the response.
        assert [e.action for e in db.query(AuditLogEntry)] == [FORM_RESPONSE_SUBMITTED]
        assert db.query(FormResponse).filter(FormResponse.form_id == form.id).count() == 0
        assert db.query(Form).filter(Form.id == form.id).first() is not None

    def test_owned_tournament_survives_ownerless(
        self, client, admin_user, td_user, td_tournament, db
    ):
        from app.core.tournament.audit import TOURNAMENT_ARCHIVED, log_action
        from app.models.models import AuditLogEntry, Form, Tournament

        form = Form(
            owner_type="tournament",
            tournament_id=td_tournament.id,
            name="Signup",
            created_by=td_user.id,
        )
        db.add(form)
        log_action(db, td_tournament.id, td_user.id, TOURNAMENT_ARCHIVED, target_type="tournament")
        db.commit()

        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{td_user.id}/").status_code == 204
        db.expire_all()
        tournament = db.query(Tournament).filter(Tournament.id == td_tournament.id).first()
        assert tournament is not None
        assert tournament.owner_id is None
        assert db.query(Form).filter(Form.id == form.id).one().created_by is None
        entry = (
            db.query(AuditLogEntry).filter(AuditLogEntry.tournament_id == td_tournament.id).first()
        )
        assert entry.actor_id is None

    def test_deleted_actor_reads_as_null_ref(self, client, admin_user, td_user, td_tournament, db):
        from app.core.tournament.audit import TOURNAMENT_ARCHIVED, log_action

        log_action(db, td_tournament.id, td_user.id, TOURNAMENT_ARCHIVED, target_type="tournament")
        db.commit()
        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{td_user.id}/").status_code == 204

        res = client.get(f"/tournaments/{td_tournament.id}/audit-log/")
        assert res.status_code == 200
        assert res.json()["items"][0]["actor"]["user_id"] is None
        # Not filterable, so not offered as a filter.
        assert client.get(f"/tournaments/{td_tournament.id}/audit-log/actors/").json() == []


class TestAdminGetUserOwnedTournaments:
    def test_lists_owned_tournaments(self, client, admin_user, td_user, td_tournament):
        login(client, "admin@test.com", "adminpass")
        owned = client.get(f"/admin/users/{td_user.id}/").json()["owned_tournaments"]
        assert [t["id"] for t in owned] == [td_tournament.id]

    def test_empty_for_non_owner(self, client, admin_user, other_user):
        login(client, "admin@test.com", "adminpass")
        assert client.get(f"/admin/users/{other_user.id}/").json()["owned_tournaments"] == []


class TestUserTournamentMemberships:
    def test_list_carries_tournament_ids(
        self, client, admin_user, other_user, td_tournament, other_tournament, db
    ):
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "admin@test.com", "adminpass")
        rows = {u["id"]: u for u in client.get("/admin/users/").json()}
        assert sorted(rows[other_user.id]["tournament_ids"]) == sorted(
            [td_tournament.id, other_tournament.id]
        )
        assert rows[admin_user.id]["tournament_ids"] == []

    def test_profile_lists_memberships_with_roles(
        self, client, admin_user, other_user, td_tournament, db
    ):
        """Upcoming tournaments too, which only admins see."""
        grant_role(db, td_tournament, other_user, "Runner")
        login(client, "admin@test.com", "adminpass")
        memberships = client.get(f"/admin/users/{other_user.id}/").json()["tournament_memberships"]
        here = next(m for m in memberships if m["tournament_id"] == td_tournament.id)
        assert here["tournament_name"] == td_tournament.name
        assert here["is_verified"] is True
        assert here["has_ended"] is False
        assert here["assignments"] == [{"role": "Runner", "event": None}]

    def test_own_full_profile_lists_only_ended_tournaments(
        self, client, db, td_user, td_tournament
    ):
        login(client, "td@test.com", "tdpass")

        def listed() -> list[int]:
            memberships = client.get("/users/me/?full=true").json()["tournament_memberships"]
            return [m["tournament_id"] for m in memberships]

        assert td_tournament.id not in listed()
        end_tournament(db, td_tournament)
        assert td_tournament.id in listed()


class TestMyDisplayConfig:
    CONFIG = {
        "admin_users": {
            "filter": {
                "op": "and",
                "conditions": [
                    {"field": "status", "group": None, "op": "any_of", "values": ["active"]},
                    {"field": "tournament", "group": None, "op": "none_of", "values": ["4"]},
                ],
            },
            "sorts": [{"field": "joined", "direction": "desc"}],
        }
    }

    def test_empty_by_default(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert client.get("/users/me/display-config/").json() == {}

    def test_admin_saves_and_reads_back(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert client.put("/users/me/display-config/", json=self.CONFIG).status_code == 200
        saved = client.get("/users/me/display-config/").json()["admin_users"]
        assert saved["filter"] == self.CONFIG["admin_users"]["filter"]
        assert saved["sorts"] == [{"field": "joined", "direction": "desc"}]

    def test_non_admin_cannot_save_admin_surface(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.put("/users/me/display-config/", json=self.CONFIG).status_code == 422

    def test_rejects_unknown_surface(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        res = client.put("/users/me/display-config/", json={"nope": {}})
        assert res.status_code == 422

    def test_saves_the_profile_filter(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        group = {
            "op": "and",
            "conditions": [
                {"field": "profile", "group": None, "op": "any_of", "values": ["incomplete"]}
            ],
        }
        res = client.put("/users/me/display-config/", json={"admin_users": {"filter": group}})
        assert res.status_code == 200
        assert res.json()["admin_users"]["filter"] == group

    def test_rejects_unknown_filter_key(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        res = client.put(
            "/users/me/display-config/",
            json={"admin_users": {"filter": {"conditions": [{"field": "shirt", "values": ["M"]}]}}},
        )
        assert res.status_code == 422

    def test_saves_filter_conditions(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        group = {
            "op": "or",
            "conditions": [
                {"field": "tournament", "group": None, "op": "none_of", "values": ["4"]},
                {"field": "affiliation", "group": None, "op": "empty", "values": []},
            ],
        }
        res = client.put("/users/me/display-config/", json={"admin_users": {"filter": group}})
        assert res.status_code == 200
        assert res.json()["admin_users"]["filter"] == group

    def test_rejects_unknown_sort_field(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        res = client.put(
            "/users/me/display-config/",
            json={"admin_users": {"sorts": [{"field": "phone", "direction": "asc"}]}},
        )
        assert res.status_code == 422


class TestMySavedFilters:
    FILTER = {
        "op": "and",
        "conditions": [{"field": "tournament", "group": None, "op": "none_of", "values": ["4"]}],
    }

    def _create(self, client, name="Not at Regionals"):
        return client.post(
            "/users/me/saved-filters/",
            json={"surface": "admin_users", "name": name, "filter": self.FILTER},
        )

    def test_admin_creates_lists_renames_and_deletes(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        created = self._create(client)
        assert created.status_code == 201
        saved_id = created.json()["id"]
        assert created.json()["filter"] == self.FILTER

        listed = client.get("/users/me/saved-filters/?surface=admin_users").json()
        assert [s["name"] for s in listed] == ["Not at Regionals"]

        renamed = client.patch(f"/users/me/saved-filters/{saved_id}/", json={"name": "Renamed"})
        assert renamed.json()["name"] == "Renamed"

        assert client.delete(f"/users/me/saved-filters/{saved_id}/").status_code == 204
        assert client.get("/users/me/saved-filters/").json() == []

    def test_duplicate_name_conflicts(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert self._create(client).status_code == 201
        assert self._create(client).status_code == 409

    def test_non_admin_cannot_save_on_admin_surface(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert self._create(client).status_code == 422

    def test_rejects_unknown_field(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        res = client.post(
            "/users/me/saved-filters/",
            json={
                "surface": "admin_users",
                "name": "x",
                "filter": {"op": "and", "conditions": [{"field": "shirt", "values": ["M"]}]},
            },
        )
        assert res.status_code == 422

    def test_tournament_saved_filters_are_not_listed(self, client, td_user, td_tournament):
        login(client, "td@test.com", "tdpass")
        res = client.post(
            f"/tournaments/{td_tournament.id}/saved-filters/",
            json={
                "surface": "events_table",
                "name": "Division C",
                "filter": {"op": "and", "conditions": [{"field": "division", "values": ["C"]}]},
            },
        )
        assert res.status_code == 201
        assert client.get("/users/me/saved-filters/").json() == []
        assert client.delete(f"/users/me/saved-filters/{res.json()['id']}/").status_code == 404


class TestAdminTransferOwnerless:
    def test_admin_can_reown_ownerless_tournament(
        self, client, admin_user, td_user, td_tournament, db
    ):
        from app.models.models import Tournament

        alice = _db_user(db)
        grant_role(db, td_tournament, alice, "Volunteer")
        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{td_user.id}/").status_code == 204

        res = client.post(
            f"/tournaments/{td_tournament.id}/transfer-ownership/",
            json={"new_owner_id": alice.id},
        )
        assert res.status_code == 200
        assert res.json()["owner_id"] == alice.id
        db.expire_all()
        assert (
            db.query(Tournament).filter(Tournament.id == td_tournament.id).one().owner_id
            == alice.id
        )


# ---------------------------------------------------------------------------
# POST /admin/users/{id}/password-reset/ — admin only
# ---------------------------------------------------------------------------


class TestAdminSendPasswordReset:
    @pytest.mark.parametrize("password", [hash_password("Password@1"), None])
    def test_admin_can_send_reset(self, client, admin_user, db, mock_send_email, password):
        alice = _db_user(db, hashed_password=password)
        login(client, "admin@test.com", "adminpass")
        res = client.post(f"/admin/users/{alice.id}/password-reset/")
        assert res.status_code == 200
        to, subject = mock_send_email.call_args.args[:2]
        assert to == alice.email
        assert subject == "Reset your password on NEXUS"

    def test_bounced_address_refused(self, client, admin_user, db, mock_send_email):
        alice = _db_user(db)
        db.add(EmailSuppression(email=alice.email, reason="bounce"))
        db.commit()
        login(client, "admin@test.com", "adminpass")
        mock_send_email.reset_mock()

        res = client.post(f"/admin/users/{alice.id}/password-reset/")

        assert res.status_code == 409
        assert "Allow email again" in res.json()["detail"]
        assert mock_send_email.call_count == 0

    def test_deactivated_user_allowed(self, client, admin_user, db, mock_send_email):
        """Status isn't a gate — reset-then-reactivate is a real sequence."""
        alice = _db_user(db, status="deactivated")
        login(client, "admin@test.com", "adminpass")
        assert client.post(f"/admin/users/{alice.id}/password-reset/").status_code == 200

    def test_rate_limited_on_repeat(self, client, admin_user, db, mock_send_email):
        """Surfaced as a real 429, unlike the public route's uniform 200."""
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        client.post(f"/admin/users/{alice.id}/password-reset/")
        assert client.post(f"/admin/users/{alice.id}/password-reset/").status_code == 429

    def test_non_admin_forbidden(self, client, td_user, db):
        alice = _db_user(db)
        login(client, "td@test.com", "tdpass")
        assert client.post(f"/admin/users/{alice.id}/password-reset/").status_code == 403

    def test_not_found(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        assert client.post("/admin/users/9999/password-reset/").status_code == 404

    def test_unauthenticated_forbidden(self, client):
        assert client.post("/admin/users/1/password-reset/").status_code == 401


# ---------------------------------------------------------------------------
# PATCH /admin/users/{id}/ with email
# ---------------------------------------------------------------------------


class TestAdminEditEmail:
    def test_admin_changes_email_and_clears_verification(self, client, admin_user, db):
        alice = _db_user(db, email_verified=True)
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"email": "Alice.New@Example.com"})
        assert res.status_code == 200
        assert res.json()["email"] == "alice.new@example.com"
        assert res.json()["email_verified"] is False

    def test_same_email_keeps_verification(self, client, admin_user, db):
        alice = _db_user(db, email_verified=True)
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"email": "ALICE@example.com"})
        assert res.status_code == 200
        assert res.json()["email_verified"] is True

    def test_email_of_another_account_rejected(self, client, admin_user, db):
        alice = _db_user(db)
        _db_user(db, email="bob@example.com")
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{alice.id}/", json={"email": "Bob@Example.com"})
        assert res.status_code == 409
        db.refresh(alice)
        assert alice.email == "alice@example.com"

    def test_old_address_codes_and_links_stop_working(self, client, admin_user, db):
        alice = _db_user(db)
        token = _start_sign_in(client)
        reset = create_verification_token(db, alice.id, "password_reset")
        login(client, "admin@test.com", "adminpass")
        client.patch(f"/admin/users/{alice.id}/", json={"email": "alice.new@example.com"})

        db.query(EmailCode).update({"last_sent_at": EmailCode.last_sent_at - timedelta(seconds=61)})
        db.commit()
        res = client.post("/auth/code/resend/", json={"challenge_token": token})
        assert res.json()["detail"]["code"] == "code_closed"
        assert consume_verification_token(db, reset, "password_reset") is None

    def test_new_email_verified_at_next_sign_in(self, client, admin_user, db, mock_send_email):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        client.patch(f"/admin/users/{alice.id}/", json={"email": "alice.new@example.com"})
        client.post("/auth/logout/")
        res = login(client, "alice.new@example.com", "Password@1")
        assert res.status_code == 200
        assert res.json()["email_verified"] is True

    def test_entering_another_of_their_emails_switches_to_it(self, client, admin_user, db):
        alice = _db_user(db, email_verified=True)
        add_email(db, alice, "alice@school.edu")
        _connect_google(db, alice, "alice@example.com")
        undo = create_verification_token(
            db, alice.id, "email_change_revert", new_email="alice@example.com"
        )
        login(client, "admin@test.com", "adminpass")

        res = client.patch(f"/admin/users/{alice.id}/", json={"email": "Alice@School.edu"})

        assert res.status_code == 200
        assert [(e["email"], e["is_primary"], e["verified"]) for e in res.json()["emails"]] == [
            ("alice@school.edu", True, True),
            ("alice@example.com", False, True),
        ]
        assert db.query(OAuthIdentity).filter_by(user_id=alice.id).count() == 1
        assert consume_verification_token(db, undo, "email_change_revert") is None

    @pytest.mark.parametrize("google_email, kept", [("alice@example.com", 0), ("a@gmail.com", 1)])
    def test_replacing_googles_address_disconnects_google(
        self, client, admin_user, db, google_email, kept
    ):
        alice = _db_user(db)
        _connect_google(db, alice, google_email)
        login(client, "admin@test.com", "adminpass")
        client.patch(f"/admin/users/{alice.id}/", json={"email": "alice.new@example.com"})
        assert db.query(OAuthIdentity).filter_by(user_id=alice.id).count() == kept


# ---------------------------------------------------------------------------
# DELETE /admin/users/{id}/emails/{email_id}/ — admin only
# ---------------------------------------------------------------------------


def _connect_google(db, user: User, email: str) -> None:
    db.add(
        OAuthIdentity(
            user_id=user.id,
            provider=OAuthProvider.google,
            provider_account_id=f"sub-{user.id}",
            email_at_provider=email,
        )
    )
    db.commit()


class TestAdminRemoveEmail:
    def _url(self, user: User, index: int) -> str:
        return f"/admin/users/{user.id}/emails/{user.emails[index].id}/"

    def test_removes_it_with_google_even_without_a_password(self, client, admin_user, db):
        alice = _db_user(db, hashed_password=None)
        add_email(db, alice, "alice@gmail.com")
        _connect_google(db, alice, "alice@gmail.com")
        undo = create_verification_token(
            db, alice.id, "email_change_revert", new_email="alice@example.com"
        )
        login(client, "admin@test.com", "adminpass")
        listed = next(u for u in client.get("/admin/users/").json() if u["id"] == alice.id)
        assert [e["google"] for e in listed["emails"]] == [False, True]

        db.refresh(alice)
        res = client.delete(self._url(alice, 1))

        assert res.status_code == 200
        assert [e["email"] for e in res.json()["emails"]] == ["alice@example.com"]
        assert db.query(OAuthIdentity).filter_by(user_id=alice.id).count() == 0
        assert consume_verification_token(db, undo, "email_change_revert") is None

    def test_primary_refused(self, client, admin_user, db):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        assert client.delete(self._url(alice, 0)).status_code == 400

    def test_needs_a_recent_code(self, client, admin_user, db):
        alice = _db_user(db)
        add_email(db, alice, "alice@school.edu")
        db.refresh(alice)
        login(client, "admin@test.com", "adminpass", stepped_up=False)
        res = client.delete(self._url(alice, 1))
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "step_up_required"

    def test_requires_admin(self, client, td_user, db):
        alice = _db_user(db)
        login(client, "td@test.com", "tdpass")
        assert client.delete(self._url(alice, 0)).status_code == 403


# ---------------------------------------------------------------------------
# POST /admin/users/{id}/sign-in-code/ — admin only
# ---------------------------------------------------------------------------


def _start_sign_in(client, email="alice@example.com", password="Password@1") -> str:
    res = client.post("/auth/login/", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["challenge"]["challenge_token"]


def _verify(client, token: str, code: str):
    return client.post("/auth/code/verify/", json={"challenge_token": token, "code": code})


class TestAdminSignInCode:
    def _issue(self, client, db, alice) -> str:
        login(client, "admin@test.com", "adminpass")
        res = client.post(f"/admin/users/{alice.id}/sign-in-code/")
        assert res.status_code == 201, res.text
        client.post("/auth/logout/")
        return res.json()["code"]

    def test_code_works_once_at_the_sign_in_code_step(self, client, admin_user, db):
        alice = _db_user(db)
        code = self._issue(client, db, alice)

        assert _verify(client, _start_sign_in(client), code).status_code == 200
        client.post("/auth/logout/")
        assert _verify(client, _start_sign_in(client), code).status_code == 400

    def test_code_is_not_a_session_by_itself(self, client, admin_user, db):
        alice = _db_user(db)
        self._issue(client, db, alice)
        assert client.get("/users/me/").status_code == 401

    def test_expires_after_30_minutes(self, client, admin_user, db):
        alice = _db_user(db)
        code = self._issue(client, db, alice)
        row = db.query(EmailCode).filter_by(purpose="admin_sign_in").one()
        row.expires_at -= timedelta(minutes=31)
        db.commit()
        assert _verify(client, _start_sign_in(client), code).status_code == 400

    def test_only_for_that_user(self, client, admin_user, db):
        alice = _db_user(db)
        _db_user(db, email="bob@example.com")
        code = self._issue(client, db, alice)
        token = _start_sign_in(client, email="bob@example.com")
        assert _verify(client, token, code).status_code == 400

    def test_issuing_is_logged(self, client, admin_user, db, caplog):
        alice = _db_user(db)
        self._issue(client, db, alice)
        assert f"issued a one-time sign-in code for user {alice.id}" in caplog.text

    def test_user_without_password_or_google_rejected(self, client, admin_user, db):
        alice = _db_user(db, hashed_password=None)
        login(client, "admin@test.com", "adminpass")
        assert client.post(f"/admin/users/{alice.id}/sign-in-code/").status_code == 400

    def test_google_only_user_gets_a_code(self, client, admin_user, db):
        alice = _db_user(db, hashed_password=None)
        db.add(
            OAuthIdentity(
                user_id=alice.id, provider=OAuthProvider.google, provider_account_id="alice-sub"
            )
        )
        db.commit()
        login(client, "admin@test.com", "adminpass")
        assert client.post(f"/admin/users/{alice.id}/sign-in-code/").status_code == 201

    def test_non_admin_forbidden(self, client, td_user, db):
        alice = _db_user(db)
        login(client, "td@test.com", "tdpass")
        assert client.post(f"/admin/users/{alice.id}/sign-in-code/").status_code == 403

    def test_new_code_replaces_earlier_one(self, client, admin_user, db):
        alice = _db_user(db)
        first = self._issue(client, db, alice)
        second = self._issue(client, db, alice)
        token = _start_sign_in(client)
        if first != second:
            assert _verify(client, token, first).status_code == 400
        assert _verify(client, token, second).status_code == 200

    def test_code_does_not_verify_the_email(self, client, admin_user, db):
        alice = _db_user(db, email_verified=False)
        code = self._issue(client, db, alice)

        res = _verify(client, _start_sign_in(client), code)

        assert res.status_code == 200
        assert res.json()["email_verified"] is False

    def test_bounced_user_can_sign_in_with_code(self, client, admin_user, db, mock_send_email):
        alice = _db_user(db)
        db.add(EmailSuppression(email=alice.email, reason="bounce"))
        db.commit()
        code = self._issue(client, db, alice)
        mock_send_email.reset_mock()

        res = client.post(
            "/auth/login/", json={"email": "alice@example.com", "password": "Password@1"}
        )
        challenge = res.json()["challenge"]

        assert challenge["email_undeliverable"] is True
        mock_send_email.assert_not_called()
        assert _verify(client, challenge["challenge_token"], code).status_code == 200


# ---------------------------------------------------------------------------
# DELETE /admin/users/{id}/emails/{email_id}/suppression/ — admin only
# ---------------------------------------------------------------------------


def _suppression_url(user: User, email_id: int | None = None) -> str:
    return f"/admin/users/{user.id}/emails/{email_id or user.emails[0].id}/suppression/"


class TestClearEmailSuppression:
    def _suppress(self, db, email, reason="bounce"):
        db.add(EmailSuppression(email=email, reason=reason, detail="General"))
        db.commit()

    def test_list_and_detail_show_suppression(self, client, admin_user, db):
        alice = _db_user(db)
        self._suppress(db, alice.email)
        login(client, "admin@test.com", "adminpass")

        listed = next(u for u in client.get("/admin/users/").json() if u["id"] == alice.id)
        detail = client.get(f"/admin/users/{alice.id}/").json()

        assert listed["email_suppression"]["reason"] == "bounce"
        assert detail["email_suppression"]["detail"] == "General"
        assert client.get(f"/admin/users/{admin_user.id}/").json()["email_suppression"] is None

    def test_clears_only_the_chosen_address(self, client, admin_user, db, monkeypatch):
        removed = []
        monkeypatch.setattr(email_suppression, "remove_from_ses_suppression_list", removed.append)
        alice = _db_user(db)
        add_email(db, alice, "alice@school.edu", verified=False)
        self._suppress(db, alice.email)
        self._suppress(db, "alice@school.edu")
        login(client, "admin@test.com", "adminpass")

        detail = client.get(f"/admin/users/{alice.id}/").json()
        assert [e["suppression"]["reason"] for e in detail["emails"]] == ["bounce", "bounce"]
        extra = detail["emails"][1]
        assert client.delete(_suppression_url(alice, extra["id"])).status_code == 204

        assert removed == ["alice@school.edu"]
        assert [row.email for row in db.query(EmailSuppression)] == ["alice@example.com"]

    def test_address_of_another_user_not_found(self, client, admin_user, db):
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")
        res = client.delete(_suppression_url(alice, admin_user.emails[0].id))
        assert res.status_code == 404

    def test_clears_row_and_ses_entry(self, client, admin_user, db, monkeypatch):
        removed = []
        monkeypatch.setattr(email_suppression, "remove_from_ses_suppression_list", removed.append)
        alice = _db_user(db)
        self._suppress(db, alice.email)
        login(client, "admin@test.com", "adminpass")

        res = client.delete(_suppression_url(alice))

        assert res.status_code == 204
        assert removed == ["alice@example.com"]
        assert db.query(EmailSuppression).count() == 0

    @pytest.mark.parametrize(
        "error",
        [
            ClientError({"Error": {"Code": "TooManyRequestsException"}}, "Delete"),
            ReadTimeoutError(endpoint_url="https://email.us-west-2.amazonaws.com"),
        ],
    )
    def test_ses_failure_keeps_the_row(self, client, admin_user, db, monkeypatch, error):
        def fail(email):
            raise error

        monkeypatch.setattr(email_suppression, "remove_from_ses_suppression_list", fail)
        alice = _db_user(db)
        self._suppress(db, alice.email)
        login(client, "admin@test.com", "adminpass")

        res = client.delete(_suppression_url(alice))

        assert res.status_code == 502
        assert db.query(EmailSuppression).count() == 1

    def test_unsuppressed_user_is_a_no_op(self, client, admin_user, db, monkeypatch):
        monkeypatch.setattr(email_suppression, "remove_from_ses_suppression_list", pytest.fail)
        alice = _db_user(db)
        login(client, "admin@test.com", "adminpass")

        assert client.delete(_suppression_url(alice)).status_code == 204

    def test_requires_admin(self, client, td_user, db):
        alice = _db_user(db)
        login(client, "td@test.com", "tdpass")

        assert client.delete(_suppression_url(alice)).status_code == 403


# ---------------------------------------------------------------------------
# POST /users/me/deactivate/ — authenticated self-service deactivation
# ---------------------------------------------------------------------------


class TestDeactivateMe:
    def test_deactivate_success(self, client, td_user, db):
        login(client, "td@test.com", "tdpass")
        res = client.post("/users/me/deactivate/", json={"password": "tdpass"})
        assert res.status_code == 200
        db.refresh(td_user)
        assert td_user.status == "deactivated"

    def test_wrong_password_rejected(self, client, td_user, db):
        login(client, "td@test.com", "tdpass")
        res = client.post("/users/me/deactivate/", json={"password": "wrongpass"})
        assert res.status_code == 400
        db.refresh(td_user)
        assert td_user.status == "active"

    def test_deactivate_revokes_session(self, client, td_user):
        # The session used to make this request should itself be dead
        # afterward, not just future logins blocked.
        login(client, "td@test.com", "tdpass")
        assert client.post("/users/me/deactivate/", json={"password": "tdpass"}).status_code == 200
        assert client.get("/users/me/").status_code == 401

    def test_deactivated_user_cannot_login(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.post("/users/me/deactivate/", json={"password": "tdpass"})
        assert login(client, "td@test.com", "tdpass").status_code == 401

    def test_last_admin_cannot_deactivate(self, client, admin_user, db):
        """Deactivation is only reversible by an admin, so the last one
        deactivating themselves locks every admin out of the platform."""
        login(client, "admin@test.com", "adminpass")
        res = client.post("/users/me/deactivate/", json={"password": "adminpass"})
        assert res.status_code == 400
        db.refresh(admin_user)
        assert admin_user.status == "active"

    def test_admin_can_deactivate_when_another_admin_exists(self, client, admin_user, db):
        _db_user(db, email="second@example.com", role="admin")
        login(client, "admin@test.com", "adminpass")
        assert (
            client.post("/users/me/deactivate/", json={"password": "adminpass"}).status_code == 200
        )

    def test_unauthenticated_forbidden(self, client):
        assert (
            client.post("/users/me/deactivate/", json={"password": "whatever"}).status_code == 401
        )


# ---------------------------------------------------------------------------
# DELETE /users/me/ — authenticated self-service hard delete
# ---------------------------------------------------------------------------


class TestDeleteMe:
    def test_delete_success(self, client, td_user, db):
        login(client, "td@test.com", "tdpass")
        res = client.request("DELETE", "/users/me/", json={"password": "tdpass"})
        assert res.status_code == 200
        assert db.query(User).filter(User.id == td_user.id).first() is None

    def test_wrong_password_rejected(self, client, td_user, db):
        login(client, "td@test.com", "tdpass")
        res = client.request("DELETE", "/users/me/", json={"password": "wrongpass"})
        assert res.status_code == 400
        assert db.query(User).filter(User.id == td_user.id).first() is not None

    def test_delete_cascades_membership(self, client, admin_user, td_tournament, db):
        from app.models.models import TournamentMembership

        grant_role(db, td_tournament, admin_user, "Volunteer")
        # A second admin so the last-admin guard doesn't block the delete —
        # this test is about the membership cascade, not about that rule.
        _db_user(db, email="second@example.com", role="admin")

        login(client, "admin@test.com", "adminpass")
        assert (
            db.query(TournamentMembership)
            .filter(TournamentMembership.user_id == admin_user.id)
            .count()
            > 0
        )
        assert (
            client.request("DELETE", "/users/me/", json={"password": "adminpass"}).status_code
            == 200
        )
        assert (
            db.query(TournamentMembership)
            .filter(TournamentMembership.user_id == admin_user.id)
            .count()
            == 0
        )

    def test_owner_can_delete_and_tournament_survives(self, client, td_user, td_tournament, db):
        from app.models.models import Tournament

        login(client, "td@test.com", "tdpass")
        assert (
            client.request("DELETE", "/users/me/", json={"password": "tdpass"}).status_code == 200
        )
        db.expire_all()
        assert db.query(Tournament).filter(Tournament.id == td_tournament.id).one().owner_id is None

    def test_last_admin_cannot_delete(self, client, admin_user, db):
        """Nothing outside an admin can create one, so deleting the last admin
        leaves the platform permanently without one."""
        login(client, "admin@test.com", "adminpass")
        res = client.request("DELETE", "/users/me/", json={"password": "adminpass"})
        assert res.status_code == 400
        assert db.query(User).filter(User.id == admin_user.id).first() is not None

    def test_admin_can_delete_when_another_admin_exists(self, client, admin_user, db):
        _db_user(db, email="second@example.com", role="admin")
        login(client, "admin@test.com", "adminpass")
        assert (
            client.request("DELETE", "/users/me/", json={"password": "adminpass"}).status_code
            == 200
        )

    def test_non_admin_delete_unaffected_by_admin_guard(self, client, td_user, db):
        """The guard keys off the caller's own role — a regular user deleting
        their account never consults the admin count."""
        login(client, "td@test.com", "tdpass")
        assert (
            client.request("DELETE", "/users/me/", json={"password": "tdpass"}).status_code == 200
        )

    def test_unauthenticated_forbidden(self, client):
        assert (
            client.request("DELETE", "/users/me/", json={"password": "whatever"}).status_code == 401
        )


# ---------------------------------------------------------------------------
# GET /users/me/sessions/ — list active sessions
# ---------------------------------------------------------------------------


class TestListMySessions:
    def test_lists_active_session_with_current_flag(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.get("/users/me/sessions/")
        assert res.status_code == 200
        sessions = res.json()
        assert len(sessions) == 1
        assert sessions[0]["is_current"] is True

    def test_second_login_creates_separate_session(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        login(client, "td@test.com", "tdpass")  # simulates a second device
        res = client.get("/users/me/sessions/")
        sessions = res.json()
        assert len(sessions) == 2
        assert sum(s["is_current"] for s in sessions) == 1

    def test_unauthenticated_forbidden(self, client):
        assert client.get("/users/me/sessions/").status_code == 401


# ---------------------------------------------------------------------------
# POST /users/me/sessions/logout-others/ — "log out everywhere" except here
# ---------------------------------------------------------------------------


class TestLogoutOtherSessions:
    def test_revokes_other_sessions_keeps_current(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        first_cookie = client.cookies.get("access_token")

        login(client, "td@test.com", "tdpass")  # second device, now current
        second_cookie = client.cookies.get("access_token")

        res = client.post("/users/me/sessions/logout-others/")
        assert res.status_code == 200

        client.cookies.set("access_token", first_cookie)
        assert client.get("/users/me/").status_code == 401

        client.cookies.set("access_token", second_cookie)
        assert client.get("/users/me/").status_code == 200

    def test_unauthenticated_forbidden(self, client):
        assert client.post("/users/me/sessions/logout-others/").status_code == 401


# ---------------------------------------------------------------------------
# GET /users/me/ (default, no ?full) — slim shape, folded in from old /auth/me/
# ---------------------------------------------------------------------------


class TestGetMe:
    def test_returns_current_user(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.get("/users/me/")
        assert res.status_code == 200
        data = res.json()
        assert data["email"] == "td@test.com"
        assert "is_profile_complete" in data
        # Slim shape — full-only fields must not be present.
        assert "missing_profile_fields" not in data
        assert "competition_experience" not in data

    def test_unauthenticated_forbidden(self, client):
        assert client.get("/users/me/").status_code == 401

    def test_needs_terms_acceptance_until_current_version_accepted(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.get("/users/me/").json()["needs_terms_acceptance"] is True

        td_user.terms_version = "2000-01-01"
        db.commit()
        assert client.get("/users/me/").json()["needs_terms_acceptance"] is True

        td_user.terms_version = TERMS_VERSION
        db.commit()
        assert client.get("/users/me/").json()["needs_terms_acceptance"] is False

    def test_stored_birth_date_under_13_locks_account(self, client, db, td_user):
        td_user.date_of_birth = _born_years_ago(12)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.get("/users/me/")
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "under_minimum_age"
        db.refresh(td_user)
        assert td_user.status == "locked"
        assert td_user.age_locked_at is not None
        assert client.get("/users/me/").status_code == 401


# ---------------------------------------------------------------------------
# POST /users/me/accept-terms/
# ---------------------------------------------------------------------------


class TestAcceptTerms:
    def test_records_current_version(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.post("/users/me/accept-terms/")
        assert res.status_code == 200
        assert res.json()["needs_terms_acceptance"] is False
        assert res.json()["terms_version"] == TERMS_VERSION
        db.refresh(td_user)
        assert td_user.terms_version == TERMS_VERSION
        assert td_user.terms_accepted_at is not None

    def test_unauthenticated_forbidden(self, client):
        assert client.post("/users/me/accept-terms/").status_code == 401

    def test_minor_needs_parent_consent(self, client, db, td_user):
        td_user.date_of_birth = _born_years_ago(16)
        db.commit()
        login(client, "td@test.com", "tdpass")
        assert client.get("/users/me/").json()["needs_parent_consent"] is True

        res = client.post("/users/me/accept-terms/")
        assert res.status_code == 422
        assert res.json()["detail"]["code"] == "parent_consent_required"

        res = client.post("/users/me/accept-terms/", json={"parent_consent": True})
        assert res.status_code == 200
        assert res.json()["needs_parent_consent"] is False
        db.refresh(td_user)
        assert td_user.parent_consent_at is not None
        assert td_user.terms_version == TERMS_VERSION


# ---------------------------------------------------------------------------
# GET /users/me/?full=true — full shape with experience lists eagerly loaded
# ---------------------------------------------------------------------------


class TestGetMeFull:
    def test_returns_full_shape(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.get("/users/me/?full=true")
        assert res.status_code == 200
        data = res.json()
        assert data["email"] == "td@test.com"
        assert "missing_profile_fields" in data
        assert "competition_experience" in data
        assert "volunteer_experience" in data
        # UserMeFullResponse inherits from UserMeSlimResponse for the shared
        # account fields (email_verified/role/status/timestamps), so these
        # onboarding flags come along too — same info as the slim response.
        assert "is_profile_complete" in data

    def test_unauthenticated_forbidden(self, client):
        assert client.get("/users/me/?full=true").status_code == 401

    def test_competition_and_volunteer_experience_populated(self, client, td_user, db):
        category = EventCategory(name="Chemistry")
        db.add(category)
        db.commit()
        event = Event(name="Boomilever", category_id=category.id)
        db.add(event)
        db.commit()

        db.add(UserCompetitionExperience(user_id=td_user.id, event_id=event.id, school="MIT"))
        db.add(
            UserVolunteerExperience(
                user_id=td_user.id,
                event_id=event.id,
                tournament_name="Regionals",
                year=2025,
                role="Event Supervisor",
            )
        )
        db.commit()

        login(client, "td@test.com", "tdpass")
        data = client.get("/users/me/?full=true").json()

        assert len(data["competition_experience"]) == 1
        assert data["competition_experience"][0]["school"] == "MIT"
        assert data["competition_experience"][0]["event"]["id"] == event.id

        assert len(data["volunteer_experience"]) == 1
        assert data["volunteer_experience"][0]["tournament_name"] == "Regionals"
        assert data["volunteer_experience"][0]["year"] == 2025
        assert data["volunteer_experience"][0]["role"] == "Event Supervisor"

    def test_no_experience_rows_returns_empty_lists(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        data = client.get("/users/me/?full=true").json()
        assert data["competition_experience"] == []
        assert data["volunteer_experience"] == []


# ---------------------------------------------------------------------------
# PATCH /users/me/ — authenticated user updates own profile
# ---------------------------------------------------------------------------


class TestUpdateMe:
    def test_can_update_name(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.patch("/users/me/", json={"first_name": "Updated"})
        assert res.status_code == 200
        assert res.json()["first_name"] == "Updated"

    def test_unset_fields_unchanged(self, client, td_user):
        # exclude_unset=True — omitted fields must not overwrite existing data
        login(client, "td@test.com", "tdpass")
        client.patch("/users/me/", json={"first_name": "Updated"})
        assert client.get("/users/me/").json()["last_name"] == "User"

    def test_email_field_ignored(self, client, td_user):
        # Emails change only at /users/me/emails/, which proves each one first.
        login(client, "td@test.com", "tdpass")
        res = client.patch(
            "/users/me/", json={"email": "newemail@test.com", "first_name": "Updated"}
        )
        assert res.status_code == 200
        assert res.json()["email"] == "td@test.com"
        assert res.json()["first_name"] == "Updated"

    def test_null_clears_optional_field(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.patch("/users/me/", json={"pronouns": "she/her"})
        res = client.patch("/users/me/", json={"pronouns": None})
        assert res.status_code == 200
        assert res.json()["pronouns"] is None

    def test_null_first_name_rejected(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.patch("/users/me/", json={"first_name": None}).status_code == 422

    def test_null_last_name_rejected(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.patch("/users/me/", json={"last_name": None}).status_code == 422

    def test_null_phone_rejected(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.patch("/users/me/", json={"phone": None}).status_code == 422

    def test_phone_stored_as_digits(self, client, td_user):
        # Formatted input should be normalized to raw digits
        login(client, "td@test.com", "tdpass")
        res = client.patch("/users/me/", json={"phone": "(949) 555-1234"})
        assert res.status_code == 200
        assert res.json()["phone"] == "9495551234"

    def test_invalid_phone_rejected(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.patch("/users/me/", json={"phone": "notaphone"}).status_code == 422

    @pytest.mark.parametrize(
        ("field", "limit"),
        [
            ("first_name", 100),
            ("last_name", 100),
            ("pronouns", 100),
            ("major", 255),
            ("employer", 255),
            ("shirt_size", 16),
            ("dietary_restriction", 500),
        ],
    )
    def test_text_fields_capped_at_column_length(self, client, td_user, field, limit):
        login(client, "td@test.com", "tdpass")
        assert client.patch("/users/me/", json={field: "a" * limit}).status_code == 200
        assert client.patch("/users/me/", json={field: "a" * (limit + 1)}).status_code == 422

    def test_unauthenticated_forbidden(self, client):
        assert client.patch("/users/me/", json={"first_name": "X"}).status_code == 401

    def test_first_birth_date_under_13_deletes_account(self, client, db, td_user):
        user_id = td_user.id
        login(client, "td@test.com", "tdpass")
        res = client.patch("/users/me/", json={"date_of_birth": _born_years_ago(12).isoformat()})
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "under_minimum_age"
        db.expire_all()
        assert db.get(User, user_id) is None
        assert client.get("/users/me/").status_code == 401

    def test_changed_birth_date_under_13_locks_account(self, client, db, td_user):
        td_user.date_of_birth = _born_years_ago(30)
        db.commit()
        login(client, "td@test.com", "tdpass")
        res = client.patch("/users/me/", json={"date_of_birth": _born_years_ago(12).isoformat()})
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "under_minimum_age"
        db.refresh(td_user)
        assert td_user.status == "locked"
        assert td_user.age_locked_at is not None
        assert client.get("/users/me/").status_code == 401

    def test_reactivating_age_lock_clears_birth_date(self, client, db, td_user, admin_user):
        td_user.date_of_birth = _born_years_ago(12)
        td_user.status = "locked"
        td_user.age_locked_at = td_user.created_at
        db.commit()
        login(client, "admin@test.com", "adminpass")
        res = client.patch(f"/admin/users/{td_user.id}/", json={"status": "active"})
        assert res.status_code == 200
        assert res.json()["age_locked_at"] is None
        db.refresh(td_user)
        assert td_user.date_of_birth is None

    def test_minor_without_parent_consent_rejected(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.patch("/users/me/", json={"date_of_birth": _born_years_ago(16).isoformat()})
        assert res.status_code == 422
        assert res.json()["detail"]["code"] == "parent_consent_required"
        db.refresh(td_user)
        assert td_user.date_of_birth is None

    def test_minor_with_parent_consent_saved_once(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.patch(
            "/users/me/",
            json={"date_of_birth": _born_years_ago(16).isoformat(), "parent_consent": True},
        )
        assert res.status_code == 200
        db.refresh(td_user)
        assert td_user.parent_consent_at is not None

        res = client.patch("/users/me/", json={"date_of_birth": _born_years_ago(17).isoformat()})
        assert res.status_code == 200

    def test_adult_needs_no_parent_consent(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.patch("/users/me/", json={"date_of_birth": _born_years_ago(18).isoformat()})
        assert res.status_code == 200
        db.refresh(td_user)
        assert td_user.parent_consent_at is None


# ---------------------------------------------------------------------------
# missing_profile_fields — computed field on UserResponse
# ---------------------------------------------------------------------------


class TestMissingProfileFields:
    def test_fresh_user_has_missing_fields(self, client, td_user):
        # td_user has no profile data — phone and student_status should be missing
        login(client, "td@test.com", "tdpass")
        missing = client.get("/users/me/?full=true").json()["missing_profile_fields"]
        assert "phone" in missing
        assert "student_status" in missing

    def test_non_student_complete_profile(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.patch(
            "/users/me/",
            json={
                "phone": VALID_PHONE,
                "date_of_birth": "2000-01-01",
                "pronouns": "she/her",
                "student_status": "Non-Student",
                "employer": "Acme Corp",
                "has_competition_experience": False,
                "has_volunteer_experience": False,
                "shirt_size": "M",
                "dietary_restriction": "None",
            },
        )
        assert client.get("/users/me/?full=true").json()["missing_profile_fields"] == []

    def test_student_complete_profile(self, client, td_user, db):
        university = University(name="MIT")
        db.add(university)
        db.commit()

        login(client, "td@test.com", "tdpass")
        client.patch(
            "/users/me/",
            json={
                "phone": VALID_PHONE,
                "date_of_birth": "2000-01-01",
                "pronouns": "she/her",
                "student_status": "Undergraduate",
                "university_id": university.id,
                "major": "CS",
                "year_level": 2,
                "graduation_year": 2027,
                "has_competition_experience": False,
                "has_volunteer_experience": False,
                "shirt_size": "L",
                "dietary_restriction": "None",
            },
        )
        assert client.get("/users/me/?full=true").json()["missing_profile_fields"] == []

    def test_student_missing_school_fields(self, client, td_user):
        # student_status answered but university/major not filled in yet
        login(client, "td@test.com", "tdpass")
        client.patch("/users/me/", json={"phone": VALID_PHONE, "student_status": "Undergraduate"})
        missing = client.get("/users/me/?full=true").json()["missing_profile_fields"]
        assert "university" in missing
        assert "major" in missing

    def test_non_student_does_not_require_university(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.patch(
            "/users/me/",
            json={
                "phone": VALID_PHONE,
                "date_of_birth": "2000-01-01",
                "pronouns": "she/her",
                "student_status": "Non-Student",
                "employer": "Acme Corp",
                "has_competition_experience": False,
                "has_volunteer_experience": False,
                "shirt_size": "M",
                "dietary_restriction": "None",
            },
        )
        missing = client.get("/users/me/?full=true").json()["missing_profile_fields"]
        assert "university" not in missing
        assert "major" not in missing


# ---------------------------------------------------------------------------
# is_profile_complete — boolean field on UserMeSlimResponse (GET /users/me/)
# ---------------------------------------------------------------------------


class TestIsProfileComplete:
    def test_fresh_user_is_not_complete(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.get("/users/me/").json()["is_profile_complete"] is False

    def test_non_student_complete_profile(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.patch(
            "/users/me/",
            json={
                "phone": VALID_PHONE,
                "date_of_birth": "2000-01-01",
                "pronouns": "she/her",
                "student_status": "Non-Student",
                "employer": "Acme Corp",
                "has_competition_experience": False,
                "has_volunteer_experience": False,
                "shirt_size": "M",
                "dietary_restriction": "None",
            },
        )
        assert client.get("/users/me/").json()["is_profile_complete"] is True

    def test_student_complete_profile(self, client, td_user, db):
        university = University(name="MIT")
        db.add(university)
        db.commit()

        login(client, "td@test.com", "tdpass")
        client.patch(
            "/users/me/",
            json={
                "phone": VALID_PHONE,
                "date_of_birth": "2000-01-01",
                "pronouns": "she/her",
                "student_status": "Undergraduate",
                "university_id": university.id,
                "major": "CS",
                "year_level": 2,
                "graduation_year": 2027,
                "has_competition_experience": False,
                "has_volunteer_experience": False,
                "shirt_size": "L",
                "dietary_restriction": "None",
            },
        )
        assert client.get("/users/me/").json()["is_profile_complete"] is True

    def test_student_missing_school_fields_is_not_complete(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.patch("/users/me/", json={"phone": VALID_PHONE, "student_status": "Undergraduate"})
        assert client.get("/users/me/").json()["is_profile_complete"] is False

    def test_partial_update_does_not_flip_to_complete(self, client, td_user):
        # Only phone answered — plenty of other required fields still missing.
        login(client, "td@test.com", "tdpass")
        client.patch("/users/me/", json={"phone": VALID_PHONE})
        assert client.get("/users/me/").json()["is_profile_complete"] is False
