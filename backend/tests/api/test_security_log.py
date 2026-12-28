"""The security log: what each account action records, and who can read it
(app/core/security_log.py, app/api/routes/security_log.py)."""

import json
import re
from datetime import UTC, date, datetime

import pytest

from app.core.email_outbox import queue_email
from app.models.models import OAuthIdentity, OAuthProvider, OutboxEmail, User, UserAuditEntry
from app.services.email_service import password_changed_notice
from tests.conftest import add_email, age_emails, emailed_code, login

NEW_PASSWORD = "Password@123"
MINE = "/users/me/security-log/"
ADMIN = "/admin/security-log/"
OTHER = "someone@example.com"


def _logged(db, email: str) -> list[tuple[str, dict | None, bool]]:
    """Every entry about `email`'s account but sign-ins, oldest first."""
    rows = db.query(UserAuditEntry).order_by(UserAuditEntry.id)
    return [
        (row.action, row.extra_data, row.by_admin)
        for row in rows
        if row.user_email == email and row.action != "session_created"
    ]


def _email_both(db, user: User) -> None:
    """Queues an email to each of the user's two addresses, and one to someone else."""
    add_email(db, user, "td@school.edu")
    for to in ("td@test.com", "td@school.edu", OTHER):
        queue_email(db, to, password_changed_notice())
    db.commit()


def _emailed(db) -> set[str]:
    rows = db.query(OutboxEmail.to_email).filter(OutboxEmail.kind == "password_changed")
    return {to for (to,) in rows}


def _link_token(mock_send_email) -> str:
    match = re.search(r"\?token=([\w-]+)", mock_send_email.call_args.args[2])
    assert match is not None
    return match.group(1)


def _sign_up(client, email: str) -> None:
    res = client.post(
        "/auth/register/", json={"email": email, "password": NEW_PASSWORD, "accepted_terms": True}
    )
    assert res.status_code == 201, res.text
    body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
    assert client.post("/auth/code/verify/", json=body).status_code == 200


def _filter(field: str, *values: str) -> str:
    condition = {"field": field, "op": "any_of", "values": list(values)}
    return json.dumps({"op": "and", "conditions": [condition]})


class TestOwnActions:
    def test_sign_up_and_sign_in_record_the_device(self, client):
        client.headers["user-agent"] = "Firefox"
        client.headers["x-forwarded-for"] = "203.0.113.7, 10.0.0.1"
        _sign_up(client, "new@example.com")

        signed_in, created = client.get(MINE).json()["items"]

        assert created["action"] == "account_created"
        assert signed_in["action"] == "session_created"
        assert signed_in["extra_data"] == {"email": "new@example.com"}
        assert signed_in["is_current"] is True
        for entry in (created, signed_in):
            assert (entry["ip_address"], entry["user_agent"]) == ("203.0.113.7", "Firefox")

    def test_password_change_and_reset(self, client, db, td_user, mock_send_email):
        login(client, "td@test.com", "tdpass")
        body = {"current_password": "tdpass", "new_password": NEW_PASSWORD}
        assert client.post("/auth/password/change/", json=body).status_code == 200
        client.post("/auth/password/reset/request/", json={"email": "td@test.com"})
        body = {"token": _link_token(mock_send_email), "new_password": "Password@456"}
        assert client.post("/auth/password/reset/confirm/", json=body).status_code == 200

        assert _logged(db, "td@test.com") == [
            ("password_changed", None, False),
            ("password_reset", None, False),
        ]

    def test_reset_link_that_claims_an_invited_account_is_a_sign_up(
        self, client, db, td_user, mock_send_email
    ):
        td_user.status = "invited"
        td_user.hashed_password = None
        db.commit()
        client.post("/auth/password/reset/request/", json={"email": "td@test.com"})
        body = {"token": _link_token(mock_send_email), "new_password": NEW_PASSWORD}
        assert client.post("/auth/password/reset/confirm/", json=body).status_code == 200

        assert _logged(db, "td@test.com") == [("account_created", None, False)]

    def test_email_changes_and_undo(self, client, db, td_user, mock_send_email):
        add_email(db, td_user, "td@school.edu")
        age_emails(db)
        extra_id = next(row.id for row in td_user.emails if row.email == "td@school.edu")
        login(client, "td@test.com", "tdpass")

        url = f"/users/me/emails/{extra_id}/"
        assert client.patch(url, json={"is_primary": True}).status_code == 200
        token = _link_token(mock_send_email)
        body = {"token": token, "new_password": NEW_PASSWORD}
        assert client.post("/auth/email/revert/", json=body).json() == {"restored": True}

        assert _logged(db, "td@school.edu") == [
            ("primary_email_changed", {"old": "td@test.com", "new": "td@school.edu"}, False)
        ]
        assert _logged(db, "td@test.com") == [
            (
                "change_undone",
                {
                    "change": "primary",
                    "email": "td@school.edu",
                    "restored": True,
                    "primary": "td@test.com",
                },
                False,
            )
        ]

    def test_undo_records_everything_it_changed(
        self, client, db, td_user, other_user, mock_send_email
    ):
        for email in ("td@school.edu", "td@work.com"):
            add_email(db, td_user, email)
        age_emails(db)
        login(client, "td@test.com", "tdpass")
        res = client.post("/users/me/emails/", json={"email": "new@evil.com"})
        body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
        emails = client.post("/users/me/emails/verify/", json=body).json()
        token = _link_token(mock_send_email)
        ids = {row["email"]: row["id"] for row in emails}
        client.patch(f"/users/me/emails/{ids['new@evil.com']}/", json={"is_primary": True})
        for email in ("td@school.edu", "td@work.com"):
            client.delete(f"/users/me/emails/{ids[email]}/")
        # Another account takes one of them, so it can't go back.
        add_email(db, other_user, "td@work.com")
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="sub",
                email_at_provider="new@evil.com",
            )
        )
        db.commit()
        body = {"token": token, "new_password": NEW_PASSWORD}
        assert client.post("/auth/email/revert/", json=body).json() == {"restored": False}

        entry = db.query(UserAuditEntry).filter_by(action="change_undone").one()
        assert entry.extra_data == {
            "change": "added",
            "email": "new@evil.com",
            "restored": False,
            "primary": "td@test.com",
            "removed": ["new@evil.com"],
            "put_back": ["td@school.edu"],
            "google_disconnected": "new@evil.com",
        }

    def test_adding_an_email_and_removing_googles(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.post("/users/me/emails/", json={"email": "td@gmail.com"})
        body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
        emails = client.post("/users/me/emails/verify/", json=body).json()
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="sub",
                email_at_provider="td@gmail.com",
            )
        )
        db.commit()
        assert client.delete(f"/users/me/emails/{emails[1]['id']}/").status_code == 200

        details = {"email": "td@gmail.com"}
        assert _logged(db, "td@test.com") == [
            ("email_added", details, False),
            ("email_removed", details, False),
            ("google_disconnected", details, False),
        ]

    def test_signing_out_other_devices(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        client.post("/users/me/sessions/logout-others/")
        assert _logged(db, "td@test.com") == [("other_sessions_revoked", None, False)]


class TestAdminActions:
    def test_changes_are_logged_against_the_user(self, client, db, admin_user, td_user):
        login(client, "admin@test.com", "adminpass")
        url = f"/admin/users/{td_user.id}/"
        # The unchanged status isn't an entry.
        assert client.patch(url, json={"role": "admin", "status": "active"}).status_code == 200
        assert client.patch(url, json={"status": "locked"}).status_code == 200
        assert client.post(f"{url}sign-in-code/").status_code == 201
        assert client.post(f"{url}password-reset/").status_code == 200
        assert client.patch(url, json={"email": "fixed@test.com"}).status_code == 200

        assert _logged(db, "td@test.com") == [
            ("role_updated", {"old": "user", "new": "admin"}, True),
            ("status_updated", {"old": "active", "new": "locked"}, True),
            ("sign_in_code_issued", None, True),
            ("password_reset_sent", {"email": "td@test.com"}, True),
        ]
        assert _logged(db, "fixed@test.com") == [
            ("email_replaced", {"old": "td@test.com", "new": "fixed@test.com"}, True)
        ]
        assert _logged(db, "admin@test.com") == []

    def test_refused_change_is_not_logged(self, client, db, admin_user):
        login(client, "admin@test.com", "adminpass")
        body = {"email": "other@test.com", "role": "user"}
        assert client.patch(f"/admin/users/{admin_user.id}/", json=body).status_code == 400
        db.rollback()
        assert db.query(UserAuditEntry).filter(UserAuditEntry.by_admin).count() == 0

    def test_sign_in_with_an_admin_code_says_so(self, client, db, admin_user, td_user):
        login(client, "admin@test.com", "adminpass")
        code = client.post(f"/admin/users/{td_user.id}/sign-in-code/").json()["code"]
        res = client.post("/auth/login/", json={"email": "td@test.com", "password": "tdpass"})
        body = {"challenge_token": res.json()["challenge"]["challenge_token"], "code": code}
        assert client.post("/auth/code/verify/", json=body).status_code == 200

        [signed_in, issued] = client.get(MINE).json()["items"]
        assert signed_in["extra_data"] == {"email": "td@test.com", "admin_code": True}
        assert issued["by_admin"] is True


class TestDeletedAccounts:
    def test_entries_outlive_the_account(self, client, db, admin_user, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.request("DELETE", "/users/me/", json={"password": "tdpass"})
        assert res.status_code == 200
        login(client, "admin@test.com", "adminpass")

        items = client.get(ADMIN, params={"q": "td@test.com"}).json()["items"]

        assert [entry["action"] for entry in items] == ["account_deleted", "session_created"]
        assert {(e["user_id"], e["user_name"]) for e in items} == {(None, "TD User")}

    @pytest.mark.parametrize(
        ("age_locked", "params", "erased"),
        [(True, {}, True), (False, {"under_13": True}, True), (False, {}, False)],
    )
    def test_admin_delete_erases_only_an_under_13_account(
        self, client, db, admin_user, td_user, age_locked, params, erased
    ):
        login(client, "td@test.com", "tdpass")
        td_user.age_locked_at = datetime.now(UTC) if age_locked else None
        db.commit()
        _email_both(db, td_user)
        login(client, "admin@test.com", "adminpass")
        assert client.delete(f"/admin/users/{td_user.id}/", params=params).status_code == 204

        rows = db.query(UserAuditEntry).filter(UserAuditEntry.user_email == "td@test.com")
        assert [row.action for row in rows.order_by(UserAuditEntry.id)] == (
            [] if erased else ["session_created", "account_deleted"]
        )
        assert _emailed(db) == ({OTHER} if erased else {"td@test.com", "td@school.edu", OTHER})

    def test_first_birthday_under_13_erases_the_entries(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        assert db.query(UserAuditEntry).count() == 1
        _email_both(db, td_user)
        birthday = date(date.today().year - 10, 1, 1).isoformat()
        assert client.patch("/users/me/", json={"date_of_birth": birthday}).status_code == 403

        assert db.query(User).filter(User.id == td_user.id).count() == 0
        assert db.query(UserAuditEntry).count() == 0
        assert _emailed(db) == {OTHER}


class TestReading:
    def test_user_sees_only_their_own_and_nothing_about_the_admin(
        self, client, db, admin_user, td_user, other_user
    ):
        client.headers["user-agent"] = "Admin browser"
        client.headers["x-forwarded-for"] = "203.0.113.7"
        login(client, "admin@test.com", "adminpass")
        client.post(f"/admin/users/{other_user.id}/password-reset/")
        client.post(f"/admin/users/{td_user.id}/password-reset/")
        client.headers["user-agent"] = "My browser"
        client.headers["x-forwarded-for"] = "198.51.100.1"
        login(client, "td@test.com", "tdpass")

        res = client.get(MINE)

        stored = db.query(UserAuditEntry).filter(
            UserAuditEntry.by_admin, UserAuditEntry.user_id == td_user.id
        )
        assert [(e.ip_address, e.user_agent) for e in stored] == [("203.0.113.7", "Admin browser")]
        assert [e["action"] for e in res.json()["items"]] == [
            "session_created",
            "password_reset_sent",
        ]
        for hidden in ("admin@test.com", "Admin User", "203.0.113.7", "Admin browser"):
            assert hidden not in res.text

    def test_admin_sees_ip_and_browser_only_on_admin_actions(self, client, admin_user, td_user):
        client.headers["user-agent"] = "User browser"
        client.headers["x-forwarded-for"] = "198.51.100.1"
        login(client, "td@test.com", "tdpass")
        client.headers["user-agent"] = "Admin browser"
        client.headers["x-forwarded-for"] = "203.0.113.7"
        login(client, "admin@test.com", "adminpass")
        client.post(f"/admin/users/{td_user.id}/password-reset/")

        items = client.get(ADMIN).json()["items"]

        assert [(e["action"], e["ip_address"], e["user_agent"]) for e in items] == [
            ("password_reset_sent", "203.0.113.7", "Admin browser"),
            ("session_created", None, None),
            ("session_created", None, None),
        ]

    def test_requires_admin(self, client, td_user):
        assert client.get(MINE).status_code == 401
        login(client, "td@test.com", "tdpass")
        assert client.get(ADMIN).status_code == 403

    def test_pages_and_filters(self, client, admin_user, td_user):
        login(client, "td@test.com", "tdpass")
        login(client, "admin@test.com", "adminpass")
        client.post(f"/admin/users/{td_user.id}/password-reset/")

        def actions(**params) -> list[str]:
            res = client.get(ADMIN, params=params)
            assert res.status_code == 200, res.text
            return [entry["action"] for entry in res.json()["items"]]

        first = client.get(ADMIN, params={"limit": 2}).json()
        assert len(first["items"]) == 2
        rest = client.get(ADMIN, params={"limit": 2, "before_id": first["next_before_id"]}).json()
        assert [e["user_email"] for e in rest["items"]] == ["td@test.com"]
        assert rest["next_before_id"] is None

        assert actions(filter=_filter("action", "password_reset_sent")) == ["password_reset_sent"]
        assert actions(filter=_filter("person", str(td_user.id))) == ["session_created"]
        # By whoever acted as well as whose account it is.
        assert actions(q="admin td") == ["password_reset_sent"]
