"""Tests for /auth routes."""

import asyncio
import hashlib
import re
from datetime import UTC, datetime, timedelta

import pytest
from pwdlib.hashers.bcrypt import BcryptHasher
from sqlalchemy import event

import app.api.routes.auth as auth_routes
import app.core.auth as auth_core
import app.core.email_codes as email_codes
from app.core.auth import consume_verification_token, create_verification_token, hash_password
from app.core.legal import TERMS_VERSION
from app.core.user_emails import new_user, set_primary_email
from app.models.models import (
    EmailCode,
    EmailSuppression,
    OAuthIdentity,
    OAuthProvider,
    TournamentMembership,
    User,
    UserSession,
    VerificationToken,
)
from tests.conftest import add_email, deliver_emails, emailed_code, login, sent_emails


@pytest.fixture
def inactive_user(db):
    user = new_user(
        email="inactive@test.com",
        hashed_password=hash_password("pass"),
        first_name="Inactive",
        last_name="User",
        role="user",
        status="deactivated",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def volunteer_no_password(db):
    user = new_user(
        email="vol@test.com",
        first_name="Volunteer",
        last_name="NoPassword",
        role="user",
        status="active",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def invited_user(db):
    """An account made for someone, with no password yet."""
    user = new_user(
        email="invited@test.com",
        first_name="Invited",
        last_name="User",
        role="user",
        status="invited",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# POST /auth/login/
# ---------------------------------------------------------------------------


class TestLogin:
    def test_login_success_sets_cookie(self, client, td_user):
        res = login(client, "td@test.com", "tdpass")
        assert res.status_code == 200
        assert "access_token" in res.cookies
        data = res.json()
        assert data["email"] == "td@test.com"
        assert data["role"] == "user"
        assert "hashed_password" not in data

    def test_login_wrong_password(self, client, td_user):
        assert login(client, "td@test.com", "wrongpass").status_code == 401

    def test_login_wrong_email(self, client):
        assert login(client, "nobody@test.com", "pass").status_code == 401

    def test_login_inactive_user(self, client, inactive_user):
        assert login(client, "inactive@test.com", "pass").status_code == 401

    def test_login_age_locked_user(self, client, db, td_user):
        td_user.status = "locked"
        td_user.age_locked_at = datetime.now(UTC)
        db.commit()
        assert login(client, "td@test.com", "wrongpass").status_code == 401
        res = login(client, "td@test.com", "tdpass")
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "under_minimum_age"

    def test_login_no_password_set(self, client, volunteer_no_password):
        assert login(client, "vol@test.com", "anything").status_code == 401

    @pytest.mark.parametrize("email", ["nobody@test.com", "vol@test.com", "inactive@test.com"])
    def test_login_without_matching_account_still_hashes(
        self, client, volunteer_no_password, inactive_user, monkeypatch, email
    ):
        # Skipping the hash would make these 401s measurably faster than a wrong password.
        calls = []
        real = auth_routes.verify_password
        monkeypatch.setattr(
            auth_routes,
            "verify_password",
            lambda plain, hashed: calls.append(hashed) or real(plain, hashed),
        )
        assert login(client, email, "pass").status_code == 401
        assert calls == [auth_core.DUMMY_PASSWORD_HASH]

    def test_login_case_insensitive_email(self, client, td_user):
        assert login(client, "TD@TEST.COM", "tdpass").status_code == 200

    def test_extra_address_signs_in_only_once_verified(self, client, db, td_user, mock_send_email):
        add_email(db, td_user, "td@gmail.com")
        add_email(db, td_user, "unproven@gmail.com", verified=False)
        body = {"email": "TD@gmail.com", "password": "tdpass"}
        res = client.post("/auth/login/", json=body)
        assert sent_emails(mock_send_email) == [("td@gmail.com", "Your NEXUS sign-in code")]

        verified = _verify(client, res.json()["challenge"]["challenge_token"], emailed_code())
        assert verified.json()["email"] == "td@test.com"
        # The code proved the extra address, not the primary.
        assert verified.json()["email_verified"] is False
        assert login(client, "unproven@gmail.com", "tdpass").status_code == 401

    def test_admin_login_returns_admin_role(self, client, admin_user):
        res = login(client, "admin@test.com", "adminpass")
        assert res.status_code == 200
        assert res.json()["role"] == "admin"

    def test_login_upgrades_legacy_bcrypt_hash(self, client, db, td_user):
        # Hashes written by the old passlib setup are bcrypt; login should
        # accept them and swap in Argon2.
        import bcrypt

        td_user.hashed_password = bcrypt.hashpw(b"tdpass", bcrypt.gensalt()).decode()
        db.commit()

        assert login(client, "td@test.com", "tdpass").status_code == 200
        db.refresh(td_user)
        assert td_user.hashed_password.startswith("$argon2")
        assert login(client, "td@test.com", "tdpass").status_code == 200

    def test_login_long_password_against_legacy_bcrypt_hash(self, client, db, td_user):
        # passlib truncated to bcrypt's 72-byte limit; bcrypt 5 raises instead.
        # A password set under passlib must still work, and a wrong long one
        # must be a 401, not a 500.
        import bcrypt

        long_password = "Aa1!" * 25  # 100 bytes
        td_user.hashed_password = bcrypt.hashpw(
            long_password.encode()[:72], bcrypt.gensalt()
        ).decode()
        db.commit()

        assert login(client, "td@test.com", "x" * 100).status_code == 401
        assert login(client, "td@test.com", long_password).status_code == 200
        db.refresh(td_user)
        assert td_user.hashed_password.startswith("$argon2")


# ---------------------------------------------------------------------------
# Sign-in codes: POST /auth/code/verify/ and /auth/code/resend/
# ---------------------------------------------------------------------------


def _start_sign_in(client, email="td@test.com", password="tdpass") -> str:
    res = client.post("/auth/login/", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["challenge"]["challenge_token"]


def _verify(client, token: str, code: str):
    return client.post("/auth/code/verify/", json={"challenge_token": token, "code": code})


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06d}"


def _age_codes(db, **fields: timedelta) -> None:
    """Moves every challenge's timestamps back, as if that much time had passed."""
    for row in db.query(EmailCode).all():
        for field, delta in fields.items():
            setattr(row, field, getattr(row, field) - delta)
    db.commit()


class TestSignInCode:
    def test_login_sends_code_and_sets_no_cookie(self, client, td_user, mock_send_email):
        res = client.post("/auth/login/", json={"email": "td@test.com", "password": "tdpass"})
        assert res.status_code == 200
        data = res.json()
        assert data["code_required"] is True
        assert data["user"] is None
        assert data["challenge"]["challenge_token"]
        assert 598 <= data["challenge"]["expires_in"] <= 600
        assert 58 <= data["challenge"]["resend_in"] <= 60
        assert "access_token" not in res.cookies
        assert sent_emails(mock_send_email) == [("td@test.com", "Your NEXUS sign-in code")]
        assert client.get("/users/me/").status_code == 401

    def test_bounced_address_gets_no_code(self, client, db, td_user, mock_send_email):
        db.add(EmailSuppression(email="td@test.com", reason="bounce"))
        db.commit()

        res = client.post("/auth/login/", json={"email": "td@test.com", "password": "tdpass"})

        assert res.status_code == 200
        assert res.json()["challenge"]["email_undeliverable"] is True
        mock_send_email.assert_not_called()

    def test_complaint_still_gets_requested_code(self, client, db, td_user, mock_send_email):
        db.add(EmailSuppression(email="td@test.com", reason="complaint"))
        db.commit()

        res = client.post("/auth/login/", json={"email": "td@test.com", "password": "tdpass"})

        assert res.json()["challenge"]["email_undeliverable"] is False
        assert sent_emails(mock_send_email) == [("td@test.com", "Your NEXUS sign-in code")]

    def test_code_signs_in_and_verifies_email(self, client, db, td_user):
        assert not td_user.email_verified
        token = _start_sign_in(client)
        res = _verify(client, token, emailed_code())
        assert res.status_code == 200
        assert "access_token" in res.cookies
        assert res.json()["email_verified"] is True
        assert client.get("/users/me/").status_code == 200

    def test_existing_unverified_user_keeps_row_and_data(self, client, db, td_user, td_tournament):
        user_id = td_user.id
        assert not td_user.email_verified
        assert login(client, "td@test.com", "tdpass").status_code == 200

        db.expire_all()
        user = db.get(User, user_id)
        assert user is not None
        assert user.email_verified
        assert (user.email, user.first_name, user.last_name) == ("td@test.com", "TD", "User")
        assert (
            db.query(TournamentMembership)
            .filter_by(user_id=user_id, tournament_id=td_tournament.id)
            .count()
            == 1
        )

    def test_wrong_code_rejected(self, client, td_user):
        token = _start_sign_in(client)
        res = _verify(client, token, _wrong(emailed_code()))
        assert res.status_code == 400
        assert "access_token" not in res.cookies

    def test_sixth_attempt_fails_even_with_right_code(self, client, td_user):
        token = _start_sign_in(client)
        code = emailed_code()
        for _ in range(4):
            assert (
                _verify(client, token, _wrong(code)).json()["detail"] == "That code is incorrect."
            )
        closed = {"code": "code_closed", "message": email_codes.TOO_MANY_ATTEMPTS}
        res = _verify(client, token, _wrong(code))
        assert (res.status_code, res.json()["detail"]) == (400, closed)
        res = _verify(client, token, code)
        assert (res.status_code, res.json()["detail"]) == (400, closed)

    def test_resend_refused_once_out_of_attempts(self, client, db, td_user):
        token = _start_sign_in(client)
        code = emailed_code()
        for _ in range(5):
            _verify(client, token, _wrong(code))
        _age_codes(db, last_sent_at=timedelta(seconds=61))
        res = client.post("/auth/code/resend/", json={"challenge_token": token})
        assert res.status_code == 400
        assert res.json()["detail"]["code"] == "code_closed"

    def test_expired_code_rejected(self, client, db, td_user):
        token = _start_sign_in(client)
        code = emailed_code()
        _age_codes(db, expires_at=timedelta(minutes=11))
        res = _verify(client, token, code)
        assert res.status_code == 400
        assert res.json()["detail"] == {"code": "code_closed", "message": email_codes.EXPIRED}

    def test_used_challenge_cannot_be_reused(self, client, td_user):
        token = _start_sign_in(client)
        code = emailed_code()
        assert _verify(client, token, code).status_code == 200
        assert _verify(client, token, code).status_code == 400

    def test_new_login_within_a_minute_rate_limited(self, client, td_user):
        _start_sign_in(client)
        res = client.post("/auth/login/", json={"email": "td@test.com", "password": "tdpass"})
        assert res.status_code == 429

    def test_new_login_after_running_out_of_attempts_rate_limited(self, client, db, td_user):
        token = _start_sign_in(client)
        code = emailed_code()
        for _ in range(5):
            _verify(client, token, _wrong(code))
        res = client.post("/auth/login/", json={"email": "td@test.com", "password": "tdpass"})
        assert res.status_code == 429

        _age_codes(db, created_at=timedelta(seconds=61))
        _start_sign_in(client)

    def test_resend_waits_a_minute_and_replaces_code(self, client, db, td_user, mock_send_email):
        token = _start_sign_in(client)
        old_code = emailed_code()
        res = client.post("/auth/code/resend/", json={"challenge_token": token})
        assert res.status_code == 429

        _age_codes(db, last_sent_at=timedelta(seconds=61))
        res = client.post("/auth/code/resend/", json={"challenge_token": token})
        assert res.status_code == 200
        assert mock_send_email.call_count == 2
        new_code = emailed_code()
        if new_code != old_code:
            assert _verify(client, token, old_code).status_code == 400
        assert _verify(client, token, new_code).status_code == 200

    def test_resend_resets_attempts(self, client, db, td_user):
        token = _start_sign_in(client)
        code = emailed_code()
        for _ in range(4):
            assert _verify(client, token, _wrong(code)).status_code == 400

        _age_codes(db, last_sent_at=timedelta(seconds=61))
        assert client.post("/auth/code/resend/", json={"challenge_token": token}).status_code == 200
        code = emailed_code()
        for _ in range(4):
            assert _verify(client, token, _wrong(code)).status_code == 400
        assert _verify(client, token, code).status_code == 200

    def test_resend_does_not_extend_expiry(self, client, db, td_user):
        token = _start_sign_in(client)
        expires_at = db.query(EmailCode).one().expires_at
        _age_codes(db, last_sent_at=timedelta(seconds=61))
        res = client.post("/auth/code/resend/", json={"challenge_token": token})
        assert datetime.fromisoformat(res.json()["expires_at"]) == expires_at
        assert 58 <= res.json()["resend_in"] <= 60

    def test_deactivated_between_steps_rejected(self, client, db, td_user):
        token = _start_sign_in(client)
        td_user.status = "deactivated"
        db.commit()
        assert _verify(client, token, emailed_code()).status_code == 400


# ---------------------------------------------------------------------------
# Step-up: POST /auth/step-up/, /auth/step-up/verify/, and the routes that need it
# ---------------------------------------------------------------------------


@pytest.fixture
def step_up_setup(db, td_user, other_user, td_tournament):
    """td_user owns td_tournament and is a site admin; other_user is a member to act on."""
    td_user.role = "admin"
    db.add(
        TournamentMembership(user_id=other_user.id, tournament_id=td_tournament.id, source="manual")
    )
    db.commit()
    return td_tournament.id, other_user.id


GUARDED_ACTIONS = {
    "request_email_change": lambda c, t, u: c.post(
        "/auth/email/request-change/", json={"new_email": "fresh@test.com"}
    ),
    "delete_tournament": lambda c, t, u: c.delete(f"/tournaments/{t}/"),
    "transfer_ownership": lambda c, t, u: c.post(
        f"/tournaments/{t}/transfer-ownership/", json={"new_owner_id": u}
    ),
    "change_site_role": lambda c, t, u: c.patch(f"/admin/users/{u}/", json={"role": "admin"}),
    "change_user_email": lambda c, t, u: c.patch(
        f"/admin/users/{u}/", json={"email": "renamed@test.com"}
    ),
    "create_sign_in_code": lambda c, t, u: c.post(f"/admin/users/{u}/sign-in-code/"),
    "delete_user": lambda c, t, u: c.delete(f"/admin/users/{u}/"),
}


def _age_sessions(db, delta=timedelta(minutes=11)) -> None:
    for row in db.query(UserSession).all():
        row.code_verified_at = row.code_verified_at - delta if row.code_verified_at else None
    db.commit()


def _step_up(client) -> None:
    res = client.post("/auth/step-up/")
    assert res.status_code == 200, res.text
    verify = client.post(
        "/auth/step-up/verify/",
        json={"challenge_token": res.json()["challenge_token"], "code": emailed_code()},
    )
    assert verify.status_code == 200, verify.text


@pytest.mark.parametrize("action", GUARDED_ACTIONS)
class TestStepUpGuards:
    def test_old_session_needs_step_up(self, client, db, step_up_setup, action):
        login(client, "td@test.com", "tdpass")
        _age_sessions(db)
        res = GUARDED_ACTIONS[action](client, *step_up_setup)
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "step_up_required"

    def test_session_from_before_codes_needs_step_up(self, client, db, step_up_setup, action):
        login(client, "td@test.com", "tdpass")
        db.query(UserSession).update({"code_verified_at": None})
        db.commit()
        assert GUARDED_ACTIONS[action](client, *step_up_setup).status_code == 403

    def test_works_right_after_code_sign_in(self, client, step_up_setup, action):
        login(client, "td@test.com", "tdpass")
        assert GUARDED_ACTIONS[action](client, *step_up_setup).status_code < 300

    def test_works_after_step_up(self, client, db, step_up_setup, action):
        login(client, "td@test.com", "tdpass")
        _age_sessions(db)
        _step_up(client)
        assert GUARDED_ACTIONS[action](client, *step_up_setup).status_code < 300


class TestStepUp:
    def test_sends_step_up_email(self, client, td_user, mock_send_email):
        login(client, "td@test.com", "tdpass")
        assert client.post("/auth/step-up/").status_code == 200
        assert sent_emails(mock_send_email) == [("td@test.com", "Confirm it's you on NEXUS")]

    def test_code_can_go_to_another_verified_address(self, client, db, td_user, mock_send_email):
        add_email(db, td_user, "td@gmail.com")
        login(client, "td@test.com", "tdpass")
        _age_sessions(db)
        assert client.post("/auth/step-up/").status_code == 200
        res = client.post("/auth/step-up/", json={"email": "TD@gmail.com"})
        assert res.status_code == 200
        assert [to for to, _ in sent_emails(mock_send_email)] == ["td@test.com", "td@gmail.com"]
        # Going back to the first address doesn't skip its one-minute wait.
        assert client.post("/auth/step-up/").status_code == 429

        body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
        assert client.post("/auth/step-up/verify/", json=body).status_code == 200

    @pytest.mark.parametrize("email", ["unproven@gmail.com", "other@test.com"])
    def test_code_refused_to_an_address_not_proven_here(
        self, client, db, td_user, other_user, mock_send_email, email
    ):
        add_email(db, td_user, "unproven@gmail.com", verified=False)
        login(client, "td@test.com", "tdpass")
        assert client.post("/auth/step-up/", json={"email": email}).status_code == 400
        mock_send_email.assert_not_called()

    def test_requires_sign_in(self, client):
        assert client.post("/auth/step-up/").status_code == 401

    def test_wrong_code_rejected(self, client, db, td_user):
        login(client, "td@test.com", "tdpass")
        _age_sessions(db)
        token = client.post("/auth/step-up/").json()["challenge_token"]
        res = client.post(
            "/auth/step-up/verify/",
            json={"challenge_token": token, "code": _wrong(emailed_code())},
        )
        assert res.status_code == 400
        db.expire_all()
        assert db.query(UserSession).one().code_verified_at < datetime.now(UTC) - timedelta(
            minutes=10
        )

    def test_challenge_cannot_be_verified_from_another_session(self, client, db, td_user):
        from fastapi.testclient import TestClient

        from app.main import app

        login(client, "td@test.com", "tdpass")
        token = client.post("/auth/step-up/").json()["challenge_token"]
        code = emailed_code()

        with TestClient(app) as other:
            other.event_hooks["response"].append(lambda _: deliver_emails(db))
            login(other, "td@test.com", "tdpass")
            res = other.post("/auth/step-up/verify/", json={"challenge_token": token, "code": code})
            assert res.status_code == 400

        res = client.post("/auth/step-up/verify/", json={"challenge_token": token, "code": code})
        assert res.status_code == 200

    def test_status_change_needs_no_step_up(self, client, db, step_up_setup):
        login(client, "td@test.com", "tdpass")
        _age_sessions(db)
        _, other_user_id = step_up_setup
        res = client.patch(f"/admin/users/{other_user_id}/", json={"status": "locked"})
        assert res.status_code == 200


# ---------------------------------------------------------------------------
# LOGIN_CODES_REQUIRED=false
# ---------------------------------------------------------------------------


@pytest.fixture
def codes_off(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "login_codes_required", False)


class TestCodesSwitchedOff:
    def test_login_signs_in_directly(self, client, td_user, codes_off, mock_send_email):
        res = client.post("/auth/login/", json={"email": "td@test.com", "password": "tdpass"})
        assert res.status_code == 200
        data = res.json()
        assert data["code_required"] is False
        assert data["challenge"] is None
        assert data["user"]["email"] == "td@test.com"
        assert "access_token" in res.cookies
        assert not mock_send_email.called
        assert client.get("/users/me/").status_code == 200

    def test_wrong_password_still_rejected(self, client, td_user, codes_off):
        assert login(client, "td@test.com", "wrong").status_code == 401

    @pytest.mark.parametrize("action", GUARDED_ACTIONS)
    def test_guarded_actions_skip_step_up(self, client, db, step_up_setup, codes_off, action):
        login(client, "td@test.com", "tdpass")
        db.query(UserSession).update({"code_verified_at": None})
        db.commit()
        assert GUARDED_ACTIONS[action](client, *step_up_setup).status_code < 300

    def test_startup_warns(self, codes_off, caplog):
        from fastapi.testclient import TestClient

        from app.main import app

        with TestClient(app):
            pass
        assert "LOGIN_CODES_REQUIRED is false" in caplog.text


# ---------------------------------------------------------------------------
# POST /auth/logout/
# ---------------------------------------------------------------------------


class TestLogout:
    def test_logout_clears_cookie(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.post("/auth/logout/")
        assert res.status_code == 200
        assert res.cookies.get("access_token", "") == ""

    def test_cannot_access_me_after_logout(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.post("/auth/logout/")
        assert client.get("/users/me/").status_code == 401

    def test_logout_without_session_still_succeeds(self, client):
        assert client.post("/auth/logout/").status_code == 200


# ---------------------------------------------------------------------------
# GET /users/me/ (default, no ?full) — slim shape, folded in from old /auth/me/
# ---------------------------------------------------------------------------


class TestMe:
    def test_me_returns_current_user(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.get("/users/me/")
        assert res.status_code == 200
        assert res.json()["email"] == "td@test.com"
        assert res.json()["role"] == "user"

    def test_me_unauthenticated(self, client):
        assert client.get("/users/me/").status_code == 401

    def test_me_admin_role(self, client, admin_user):
        login(client, "admin@test.com", "adminpass")
        res = client.get("/users/me/")
        assert res.status_code == 200
        assert res.json()["role"] == "admin"


# ---------------------------------------------------------------------------
# POST /auth/register/   (public self-registration)
# ---------------------------------------------------------------------------

VALID_PASSWORD = "Secure@123"  # satisfies all validator rules
VALID_PHONE = "9495551234"


class TestPasswordRules:
    """validate_password_strength, through every route that sets a password."""

    def _register(self, client, password):
        return client.post(
            "/auth/register/",
            json={"email": "new@test.com", "password": password, "accepted_terms": True},
        )

    def test_max_length_accepted(self, client):
        password = VALID_PASSWORD + "a" * (128 - len(VALID_PASSWORD))
        assert self._register(client, password).status_code == 201

    def test_over_max_length_rejected(self, client):
        password = VALID_PASSWORD + "a" * (129 - len(VALID_PASSWORD))
        res = self._register(client, password)
        assert res.status_code == 422
        assert "8 to 128 characters" in res.text

    @pytest.mark.parametrize(
        "password",
        [
            "Écure@123",  # only uppercase letter is non-ASCII
            "SECURE@12é",  # only lowercase letter is non-ASCII
            "Secure@abc١",  # only digit is non-ASCII (Arabic-Indic one)
            "Secure123€",  # only symbol is non-ASCII
            "Secure @123",  # space
            "Secure@123\t",  # control character
        ],
    )
    def test_non_printable_ascii_rejected(self, client, password):
        # The old validator let the first character satisfying each class skip
        # the validity check, so the first four of these were accepted.
        res = self._register(client, password)
        assert res.status_code == 422
        assert "invalid character" in res.text

    def test_all_failures_reported_together(self, client):
        res = self._register(client, "é")
        for fragment in (
            "8 to 128",
            "uppercase",
            "lowercase",
            "number",
            "special symbol",
            "invalid character",
        ):
            assert fragment in res.text

    def test_login_is_not_length_capped(self, client, td_user):
        # A wrong over-long password is an ordinary 401, not a validation error.
        assert login(client, "td@test.com", "x" * 200).status_code == 401

    def test_current_password_is_not_length_capped(self, client, db, td_user):
        # Passwords set before the cap existed may be longer than 128 characters.
        long_password = "Aa1!" * 40  # 160 characters
        td_user.hashed_password = hash_password(long_password)
        db.commit()

        login(client, "td@test.com", long_password)
        res = client.post(
            "/auth/password/change/",
            json={
                "current_password": long_password,
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 200


class TestRegister:
    def _register(self, client, email="new@test.com", password=VALID_PASSWORD):
        return client.post(
            "/auth/register/", json={"email": email, "password": password, "accepted_terms": True}
        )

    def test_rejects_unaccepted_terms(self, client, db):
        for body in (
            {"email": "new@test.com", "password": VALID_PASSWORD},
            {"email": "new@test.com", "password": VALID_PASSWORD, "accepted_terms": False},
        ):
            assert client.post("/auth/register/", json=body).status_code == 422
        assert db.query(EmailCode).count() == 0

    def test_code_records_terms_acceptance(self, client, db):
        token = self._register(client).json()["challenge_token"]
        res = _verify(client, token, emailed_code())
        assert res.json()["terms_version"] == TERMS_VERSION
        user = db.query(User).filter_by(email="new@test.com").one()
        assert user.terms_version == TERMS_VERSION
        assert user.terms_accepted_at is not None

    def test_register_sends_code_and_creates_no_user(self, client, db, mock_send_email):
        res = self._register(client)
        assert res.status_code == 201
        assert res.json()["challenge_token"]
        assert "access_token" not in res.cookies
        assert sent_emails(mock_send_email) == [("new@test.com", "Verify your email on NEXUS")]
        assert db.query(User).filter_by(email="new@test.com").count() == 0

    def test_code_creates_verified_user_and_signs_in(self, client, db):
        token = self._register(client, email="NEW@TEST.COM").json()["challenge_token"]
        res = _verify(client, token, emailed_code())
        assert res.status_code == 200
        assert "access_token" in res.cookies
        data = res.json()
        assert data["email"] == "new@test.com"
        assert data["email_verified"] is True
        assert (data["role"], data["status"]) == ("user", "active")
        assert "hashed_password" not in data
        assert client.get("/users/me/").json()["email"] == "new@test.com"

    def test_new_account_signs_in_with_its_password(self, client):
        token = self._register(client).json()["challenge_token"]
        _verify(client, token, emailed_code())
        client.post("/auth/logout/")
        assert login(client, "new@test.com", VALID_PASSWORD).status_code == 200

    def test_wrong_code_creates_no_user(self, client, db):
        token = self._register(client).json()["challenge_token"]
        assert _verify(client, token, _wrong(emailed_code())).status_code == 400
        assert db.query(User).filter_by(email="new@test.com").count() == 0

    def test_second_sign_up_replaces_pending_one(self, client, db):
        first = self._register(client, password="First@123").json()["challenge_token"]
        first_code = emailed_code()
        assert self._register(client).status_code == 429

        _age_codes(db, created_at=timedelta(seconds=61))
        second = self._register(client, password="Second@123").json()["challenge_token"]
        assert _verify(client, first, first_code).status_code == 400
        assert _verify(client, second, emailed_code()).status_code == 200
        client.post("/auth/logout/")
        assert login(client, "new@test.com", "First@123").status_code == 401
        assert login(client, "new@test.com", "Second@123").status_code == 200

    # An active account with no password is in use (a Google-only one, say), so claiming it signs
    # out its sessions and tells its owner, as Forgot password does.
    @pytest.mark.parametrize(
        ("fixture", "notified"), [("invited_user", False), ("volunteer_no_password", True)]
    )
    def test_code_claims_passwordless_account(
        self, client, db, request, mock_send_email, fixture, notified
    ):
        from app.core.auth import create_session

        user = request.getfixturevalue(fixture)
        first_name = user.first_name
        other = create_session(db, user.id)
        token = self._register(client, email=user.email.upper()).json()["challenge_token"]
        res = _verify(client, token, emailed_code())
        assert res.status_code == 200
        assert res.json()["id"] == user.id
        db.refresh(user)
        assert (user.status, user.email_verified, user.first_name) == ("active", True, first_name)
        assert user.terms_version == TERMS_VERSION
        assert db.query(User).filter_by(email=user.email).count() == 1
        added = (user.email, "A password was added to your NEXUS account")
        assert (added in sent_emails(mock_send_email)) is notified
        assert client.get("/users/me/").status_code == 200

        client.cookies.set("access_token", other)
        assert client.get("/users/me/").status_code == 401
        assert login(client, user.email, VALID_PASSWORD).status_code == 200

    def test_register_deactivated_passwordless_account_rejected(self, client, db):
        db.add(new_user(email="gone@test.com", role="user", status="deactivated"))
        db.commit()
        assert self._register(client, email="gone@test.com").status_code == 409

    def test_email_taken_before_code_entered(self, client, db):
        token = self._register(client).json()["challenge_token"]
        db.add(
            new_user(
                email="new@test.com", hashed_password=hash_password("Taken@123"), status="active"
            )
        )
        db.commit()
        assert _verify(client, token, emailed_code()).status_code == 409
        assert db.query(User).filter_by(email="new@test.com").count() == 1

    def test_email_taken_between_check_and_insert(self, client, db, monkeypatch):
        token = self._register(client).json()["challenge_token"]
        db.add(
            new_user(
                email="new@test.com", hashed_password=hash_password("Taken@123"), status="active"
            )
        )
        db.commit()
        monkeypatch.setattr(auth_routes, "check_if_email_exists", lambda *a, **k: None)
        assert _verify(client, token, emailed_code()).status_code == 409

    def test_register_duplicate_email_rejected(self, client, td_user):
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "td@test.com",
                    "password": VALID_PASSWORD,
                    "accepted_terms": True,
                },
            ).status_code
            == 409
        )

    def test_register_duplicate_email_case_insensitive_rejected(self, client, td_user):
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "TD@TEST.COM",
                    "password": VALID_PASSWORD,
                    "accepted_terms": True,
                },
            ).status_code
            == 409
        )

    def test_register_password_too_short(self, client):
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "new@test.com",
                    "password": "Ab@1",
                    "accepted_terms": True,
                },
            ).status_code
            == 422
        )

    def test_register_password_missing_uppercase(self, client):
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "new@test.com",
                    "password": "secure@123",
                    "accepted_terms": True,
                },
            ).status_code
            == 422
        )

    def test_register_password_missing_lowercase(self, client):
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "new@test.com",
                    "password": "SECURE@123",
                    "accepted_terms": True,
                },
            ).status_code
            == 422
        )

    def test_register_password_missing_number(self, client):
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "new@test.com",
                    "password": "Secure@abc",
                    "accepted_terms": True,
                },
            ).status_code
            == 422
        )

    def test_register_password_missing_symbol(self, client):
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "new@test.com",
                    "password": "Secure1234",
                    "accepted_terms": True,
                },
            ).status_code
            == 422
        )

    def test_register_password_invalid_char(self, client):
        # Control characters (ASCII < 32) should be rejected
        assert (
            client.post(
                "/auth/register/",
                json={
                    "email": "new@test.com",
                    "password": "Secure@1\x01",
                    "accepted_terms": True,
                },
            ).status_code
            == 422
        )


# ---------------------------------------------------------------------------
# POST /auth/email/request-change/
# ---------------------------------------------------------------------------


class TestRequestEmailChange:
    def test_request_change_success(self, client, td_user, mock_send_email):
        login(client, "td@test.com", "tdpass")
        res = client.post("/auth/email/request-change/", json={"new_email": "tdnew@test.com"})
        assert res.status_code == 200
        assert sent_emails(mock_send_email) == [
            ("tdnew@test.com", "Confirm your new email on NEXUS"),
            ("td@test.com", "Your NEXUS account email is being changed"),
        ]

    def test_request_change_returns_pending_state(self, client, td_user, mock_send_email):
        login(client, "td@test.com", "tdpass")
        res = client.post("/auth/email/request-change/", json={"new_email": "tdnew@test.com"})
        body = res.json()
        assert body["new_email"] == "tdnew@test.com"
        assert body["can_resend_at"] is not None

    @pytest.mark.parametrize(("reason", "status_code"), [("bounce", 400), ("complaint", 200)])
    def test_bounced_new_email_refused(
        self, client, td_user, db, mock_send_email, reason, status_code
    ):
        """A bounce means the confirmation link could never arrive; a complaint doesn't block an
        email the user asked for."""
        db.add(EmailSuppression(email="tdnew@test.com", reason=reason))
        db.commit()
        login(client, "td@test.com", "tdpass")
        mock_send_email.reset_mock()

        res = client.post("/auth/email/request-change/", json={"new_email": "TDnew@test.com"})

        assert res.status_code == status_code
        if reason == "bounce":
            assert "has bounced" in res.json()["detail"]
            assert mock_send_email.call_count == 0
            # Nothing was written, so another address isn't rate-limited.
            res = client.post("/auth/email/request-change/", json={"new_email": "td2@test.com"})
            assert res.status_code == 200

    def test_duplicate_email_rejected(self, client, td_user, other_user):
        login(client, "td@test.com", "tdpass")
        res = client.post("/auth/email/request-change/", json={"new_email": "other@test.com"})
        assert res.status_code == 409

    def test_own_current_email_allowed(self, client, td_user):
        # Requesting a "change" to the same email isn't a conflict with self
        login(client, "td@test.com", "tdpass")
        res = client.post("/auth/email/request-change/", json={"new_email": "td@test.com"})
        assert res.status_code == 200

    def test_rate_limited_on_repeat_request(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        client.post("/auth/email/request-change/", json={"new_email": "tdnew@test.com"})
        res = client.post("/auth/email/request-change/", json={"new_email": "tdnew2@test.com"})
        assert res.status_code == 429

    def test_rate_limit_after_a_confirmed_change_leaves_nothing_pending(
        self, client, td_user, db, mock_send_email
    ):
        # A change confirmed moments ago leaves its revert token unused.
        create_verification_token(db, td_user.id, "email_change_revert", new_email="td@test.com")
        login(client, "td@test.com", "tdpass")

        res = client.post("/auth/email/request-change/", json={"new_email": "tdnew@test.com"})

        assert res.status_code == 429
        assert client.get("/auth/email/pending-change/").json()["new_email"] is None
        assert not mock_send_email.called

    def test_unauthenticated_forbidden(self, client):
        assert (
            client.post("/auth/email/request-change/", json={"new_email": "x@test.com"}).status_code
            == 401
        )


# ---------------------------------------------------------------------------
# GET /auth/email/pending-change/
# ---------------------------------------------------------------------------


class TestPendingEmailChange:
    def test_nothing_pending_returns_nulls(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.get("/auth/email/pending-change/")
        assert res.status_code == 200
        assert res.json() == {"new_email": None, "can_resend_at": None}

    def test_pending_change_reflects_request(self, client, td_user, mock_send_email):
        login(client, "td@test.com", "tdpass")
        client.post("/auth/email/request-change/", json={"new_email": "tdnew@test.com"})

        res = client.get("/auth/email/pending-change/")
        assert res.status_code == 200
        body = res.json()
        assert body["new_email"] == "tdnew@test.com"
        assert body["can_resend_at"] is not None

    def test_consumed_token_not_reported_as_pending(self, client, td_user, db):
        token = create_verification_token(
            db, td_user.id, "email_change", new_email="tdnew@test.com"
        )
        client.get(f"/auth/email/confirm-change/?token={token}")

        login(client, "tdnew@test.com", "tdpass")
        res = client.get("/auth/email/pending-change/")
        assert res.json() == {"new_email": None, "can_resend_at": None}

    def test_unauthenticated_forbidden(self, client):
        assert client.get("/auth/email/pending-change/").status_code == 401


# ---------------------------------------------------------------------------
# GET /auth/email/confirm-change/
# ---------------------------------------------------------------------------


class TestConfirmEmailChange:
    def test_valid_token_confirms_change(self, client, td_user, db):
        token = create_verification_token(
            db, td_user.id, "email_change", new_email="tdnew@test.com"
        )
        res = client.get(f"/auth/email/confirm-change/?token={token}")
        assert res.status_code == 200
        db.refresh(td_user)
        assert td_user.email == "tdnew@test.com"
        assert td_user.email_verified is True

    def test_invalid_token_rejected(self, client):
        assert client.get("/auth/email/confirm-change/?token=garbage").status_code == 400

    def test_token_already_used_rejected(self, client, td_user, db):
        token = create_verification_token(
            db, td_user.id, "email_change", new_email="tdnew@test.com"
        )
        assert client.get(f"/auth/email/confirm-change/?token={token}").status_code == 200
        assert client.get(f"/auth/email/confirm-change/?token={token}").status_code == 400

    def test_wrong_purpose_token_rejected(self, client, td_user, db):
        # A token for another purpose shouldn't be usable here
        token = create_verification_token(db, td_user.id, "password_reset")
        assert client.get(f"/auth/email/confirm-change/?token={token}").status_code == 400


# ---------------------------------------------------------------------------
# POST /auth/email/revert/
# ---------------------------------------------------------------------------


class TestRevertEmailChange:
    def test_reverts_applied_change_resets_password_and_disconnects_google(
        self, client, td_user, db
    ):
        # Change already confirmed: user.email holds the new address, and Google may be theirs.
        set_primary_email(td_user, "attacker@test.com", verified=True)
        db.add(
            OAuthIdentity(
                user_id=td_user.id, provider=OAuthProvider.google, provider_account_id="their-sub"
            )
        )
        db.commit()
        token = create_verification_token(
            db, td_user.id, "email_change_revert", new_email="td@test.com"
        )

        res = client.post(
            "/auth/email/revert/", json={"token": token, "new_password": VALID_PASSWORD}
        )
        assert res.status_code == 200
        db.refresh(td_user)
        assert td_user.email == "td@test.com"
        assert db.query(OAuthIdentity).filter_by(user_id=td_user.id).count() == 0
        assert login(client, "td@test.com", "tdpass").status_code == 401
        assert login(client, "td@test.com", VALID_PASSWORD).status_code == 200

    def test_cancels_pending_change(self, client, td_user, db):
        change_token = create_verification_token(
            db, td_user.id, "email_change", new_email="attacker@test.com"
        )
        revert_token = create_verification_token(
            db, td_user.id, "email_change_revert", new_email="td@test.com"
        )

        res = client.post(
            "/auth/email/revert/", json={"token": revert_token, "new_password": VALID_PASSWORD}
        )
        assert res.status_code == 200
        assert client.get(f"/auth/email/confirm-change/?token={change_token}").status_code == 400
        db.refresh(td_user)
        assert td_user.email == "td@test.com"

    def test_revokes_existing_sessions(self, client, td_user, db):
        login(client, "td@test.com", "tdpass")
        token = create_verification_token(
            db, td_user.id, "email_change_revert", new_email="td@test.com"
        )
        client.post("/auth/email/revert/", json={"token": token, "new_password": VALID_PASSWORD})
        assert client.get("/users/me/").status_code == 401

    def test_invalid_token_rejected(self, client):
        res = client.post(
            "/auth/email/revert/", json={"token": "garbage", "new_password": VALID_PASSWORD}
        )
        assert res.status_code == 400

    def test_token_already_used_rejected(self, client, td_user, db):
        token = create_verification_token(
            db, td_user.id, "email_change_revert", new_email="td@test.com"
        )
        assert (
            client.post(
                "/auth/email/revert/", json={"token": token, "new_password": VALID_PASSWORD}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/auth/email/revert/", json={"token": token, "new_password": "Another@123"}
            ).status_code
            == 400
        )


# ---------------------------------------------------------------------------
# POST /auth/password/change/
# ---------------------------------------------------------------------------


class TestChangePassword:
    def test_change_password_success(self, client, td_user, mock_send_email):
        login(client, "td@test.com", "tdpass")
        res = client.post(
            "/auth/password/change/",
            json={
                "current_password": "tdpass",
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 200
        assert sent_emails(mock_send_email) == [("td@test.com", "Your NEXUS password was changed")]
        client.post("/auth/logout/")
        assert login(client, "td@test.com", "tdpass").status_code == 401
        assert login(client, "td@test.com", VALID_PASSWORD).status_code == 200

    def test_wrong_current_password_rejected(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.post(
            "/auth/password/change/",
            json={
                "current_password": "wrongpass",
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 401

    def test_new_password_same_as_current_rejected(self, client, db, td_user):
        td_user.hashed_password = hash_password(VALID_PASSWORD)
        db.commit()
        login(client, "td@test.com", VALID_PASSWORD)
        res = client.post(
            "/auth/password/change/",
            json={
                "current_password": VALID_PASSWORD,
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 422
        assert res.json()["detail"] == "New password must be different from your current password."

    def test_weak_new_password_rejected(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        res = client.post(
            "/auth/password/change/",
            json={
                "current_password": "tdpass",
                "new_password": "weak",
            },
        )
        assert res.status_code == 422

    def test_unauthenticated_forbidden(self, client):
        res = client.post(
            "/auth/password/change/",
            json={
                "current_password": "x",
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 401


# ---------------------------------------------------------------------------
# POST /auth/password/reset/request/
# ---------------------------------------------------------------------------


class TestRequestPasswordReset:
    def test_active_user_with_password_sends_email(self, client, td_user, mock_send_email):
        res = client.post("/auth/password/reset/request/", json={"email": "td@test.com"})
        assert res.status_code == 200
        assert sent_emails(mock_send_email) == [("td@test.com", "Reset your password on NEXUS")]

    def test_failed_send_returns_generic_200_and_is_logged(
        self, client, td_user, mock_send_email, caplog
    ):
        mock_send_email.side_effect = RuntimeError("provider down")
        res = client.post("/auth/password/reset/request/", json={"email": "td@test.com"})
        assert res.status_code == 200
        assert "Email to td@test.com failed, will retry: provider down" in caplog.text

    def test_unknown_email_returns_generic_200_no_email_sent(self, client, mock_send_email):
        res = client.post("/auth/password/reset/request/", json={"email": "nobody@test.com"})
        assert res.status_code == 200
        assert not mock_send_email.called

    @pytest.mark.parametrize("fixture", ["invited_user", "volunteer_no_password"])
    def test_passwordless_user_sends_email(self, client, request, fixture, mock_send_email):
        email = request.getfixturevalue(fixture).email
        res = client.post("/auth/password/reset/request/", json={"email": email})
        assert res.status_code == 200
        assert sent_emails(mock_send_email) == [(email, "Reset your password on NEXUS")]

    def test_google_only_user_sends_email(self, client, db, volunteer_no_password, mock_send_email):
        db.add(
            OAuthIdentity(
                user_id=volunteer_no_password.id,
                provider=OAuthProvider.google,
                provider_account_id="vol-sub",
            )
        )
        db.commit()
        res = client.post("/auth/password/reset/request/", json={"email": "vol@test.com"})
        assert res.status_code == 200
        assert sent_emails(mock_send_email) == [("vol@test.com", "Reset your password on NEXUS")]

    def test_deactivated_user_excluded_no_email_sent(self, client, inactive_user, mock_send_email):
        res = client.post("/auth/password/reset/request/", json={"email": "inactive@test.com"})
        assert res.status_code == 200
        assert not mock_send_email.called

    def test_rate_limit_swallowed_as_generic_200(self, client, td_user):
        client.post("/auth/password/reset/request/", json={"email": "td@test.com"})
        res = client.post("/auth/password/reset/request/", json={"email": "td@test.com"})
        assert res.status_code == 200


# ---------------------------------------------------------------------------
# POST /auth/password/reset/confirm/
# ---------------------------------------------------------------------------


class TestConfirmPasswordReset:
    def test_valid_token_resets_password(self, client, td_user, db, mock_send_email):
        token = create_verification_token(db, td_user.id, "password_reset")
        res = client.post(
            "/auth/password/reset/confirm/",
            json={
                "token": token,
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 200
        assert sent_emails(mock_send_email) == [("td@test.com", "Your NEXUS password was changed")]
        assert login(client, "td@test.com", "tdpass").status_code == 401
        assert login(client, "td@test.com", VALID_PASSWORD).status_code == 200

    def test_reset_claims_invited_account(self, client, invited_user, db):
        token = create_verification_token(db, invited_user.id, "password_reset")
        res = client.post(
            "/auth/password/reset/confirm/", json={"token": token, "new_password": VALID_PASSWORD}
        )
        assert res.status_code == 200
        db.refresh(invited_user)
        assert (invited_user.status, invited_user.email_verified) == ("active", True)
        assert login(client, "invited@test.com", VALID_PASSWORD).status_code == 200

    def test_reset_link_goes_to_the_verified_address_typed(
        self, client, db, invited_user, mock_send_email
    ):
        add_email(db, invited_user, "invited@gmail.com")
        add_email(db, invited_user, "unproven@gmail.com", verified=False)
        for email in ("unproven@gmail.com", "Invited@gmail.com"):
            res = client.post("/auth/password/reset/request/", json={"email": email})
            assert res.status_code == 200
        assert [to for to, _ in sent_emails(mock_send_email)] == ["invited@gmail.com"]

        match = re.search(r"token=([\w-]+)", mock_send_email.call_args.args[2])
        assert match is not None
        body = {"token": match.group(1), "new_password": VALID_PASSWORD}
        assert client.post("/auth/password/reset/confirm/", json=body).status_code == 200
        db.refresh(invited_user)
        # The link proved only the address it went to, and the notice goes to the primary.
        assert (invited_user.status, invited_user.email_verified) == ("active", False)
        assert sent_emails(mock_send_email)[-1][0] == "invited@test.com"

    def test_reset_leaves_deactivated_passwordless_account_deactivated(self, client, db):
        user = new_user(email="gone@test.com", role="user", status="deactivated")
        db.add(user)
        db.commit()
        token = create_verification_token(db, user.id, "password_reset")
        client.post(
            "/auth/password/reset/confirm/", json={"token": token, "new_password": VALID_PASSWORD}
        )
        db.refresh(user)
        assert user.status == "deactivated"
        assert user.hashed_password is not None

    def test_first_password_sends_the_added_notice(
        self, client, db, volunteer_no_password, mock_send_email
    ):
        token = create_verification_token(db, volunteer_no_password.id, "password_reset")
        res = client.post(
            "/auth/password/reset/confirm/", json={"token": token, "new_password": VALID_PASSWORD}
        )
        assert res.status_code == 200
        assert sent_emails(mock_send_email) == [
            ("vol@test.com", "A password was added to your NEXUS account")
        ]

    def test_invalid_token_rejected(self, client):
        res = client.post(
            "/auth/password/reset/confirm/",
            json={
                "token": "garbage",
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 400

    def test_token_already_used_rejected(self, client, td_user, db):
        token = create_verification_token(db, td_user.id, "password_reset")
        client.post(
            "/auth/password/reset/confirm/", json={"token": token, "new_password": VALID_PASSWORD}
        )
        res = client.post(
            "/auth/password/reset/confirm/", json={"token": token, "new_password": "Another@123"}
        )
        assert res.status_code == 400

    def test_weak_new_password_rejected(self, client, td_user, db):
        token = create_verification_token(db, td_user.id, "password_reset")
        res = client.post(
            "/auth/password/reset/confirm/", json={"token": token, "new_password": "weak"}
        )
        assert res.status_code == 422


# ---------------------------------------------------------------------------
# consume_verification_token
# ---------------------------------------------------------------------------


class TestConsumeVerificationToken:
    def test_stores_sha256_digest(self, td_user, db):
        token = create_verification_token(db, td_user.id, "password_reset")
        row = db.query(VerificationToken).filter(VerificationToken.user_id == td_user.id).one()
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()

    def test_single_update_without_password_hashing(self, td_user, db, monkeypatch):
        # Lookup and consume are one indexed UPDATE ... RETURNING, never a
        # loop of password-hash checks over pending tokens.
        def fail(*args, **kwargs):
            raise AssertionError("password hasher called while checking a token")

        token = create_verification_token(db, td_user.id, "password_reset")
        monkeypatch.setattr(auth_core, "verify_password", fail)
        monkeypatch.setattr(auth_core, "hash_password", fail)
        monkeypatch.setattr(auth_core.pwd_context, "verify", fail)

        statements = []
        conn = db.connection()

        def record(conn, cursor, statement, parameters, context, executemany):
            if "verification_tokens" in statement:
                statements.append(statement)

        event.listen(conn, "before_cursor_execute", record)
        try:
            row = consume_verification_token(db, token, "password_reset")
        finally:
            event.remove(conn, "before_cursor_execute", record)

        assert row is not None
        assert len(statements) == 1
        assert statements[0].lstrip().upper().startswith("UPDATE")
        assert "RETURNING" in statements[0].upper()

    def test_returns_row_and_marks_used(self, td_user, db):
        token = create_verification_token(
            db, td_user.id, "email_change", new_email="tdnew@test.com"
        )
        row = consume_verification_token(db, token, "email_change")
        assert row is not None
        assert row.user_id == td_user.id
        assert row.new_email == "tdnew@test.com"
        assert row.used_at is not None

    def test_second_consume_returns_none(self, td_user, db):
        token = create_verification_token(db, td_user.id, "password_reset")
        assert consume_verification_token(db, token, "password_reset") is not None
        assert consume_verification_token(db, token, "password_reset") is None

    def test_wrong_purpose_rejected_and_token_left_usable(self, td_user, db):
        token = create_verification_token(db, td_user.id, "password_reset")
        assert consume_verification_token(db, token, "email_change") is None
        assert consume_verification_token(db, token, "password_reset") is not None

    def test_expired_token_rejected(self, td_user, db):
        token = create_verification_token(db, td_user.id, "password_reset")
        row = db.query(VerificationToken).filter(VerificationToken.user_id == td_user.id).one()
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
        assert consume_verification_token(db, token, "password_reset") is None

    @pytest.mark.parametrize(
        "legacy_hash",
        [
            pytest.param(lambda raw: hash_password(raw), id="argon2"),
            pytest.param(lambda raw: BcryptHasher().hash(raw), id="bcrypt"),
        ],
    )
    def test_legacy_password_hashed_token_rejected(self, td_user, db, legacy_hash):
        # Tokens issued before the switch to SHA-256 are deliberately not
        # migrated or verified with a fallback: users request a new link.
        raw = "legacy-token-issued-before-sha256"
        db.add(
            VerificationToken(
                user_id=td_user.id,
                token_hash=legacy_hash(raw),
                purpose="password_reset",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        db.commit()
        assert consume_verification_token(db, raw, "password_reset") is None


# ---------------------------------------------------------------------------
# Password hashing stays off the event loop
# ---------------------------------------------------------------------------


@pytest.fixture
def loop_spy(monkeypatch):
    """Records (name, ran_on_event_loop) for each call the auth routes make to
    the password hasher. A threadpool worker has no running loop; the thread
    serving async routes does."""
    calls = []

    def spy(name):
        real = getattr(auth_routes, name)

        def wrapper(*args, **kwargs):
            try:
                asyncio.get_running_loop()
                calls.append((name, True))
            except RuntimeError:
                calls.append((name, False))
            return real(*args, **kwargs)

        monkeypatch.setattr(auth_routes, name, wrapper)

    for name in ("hash_password", "verify_password"):
        spy(name)
    return calls


def _ran_off_loop(calls, name):
    seen = [on_loop for n, on_loop in calls if n == name]
    return bool(seen) and not any(seen)


class TestOffEventLoop:
    def test_change_password(self, client, td_user, loop_spy):
        login(client, "td@test.com", "tdpass")
        res = client.post(
            "/auth/password/change/",
            json={
                "current_password": "tdpass",
                "new_password": VALID_PASSWORD,
            },
        )
        assert res.status_code == 200
        assert _ran_off_loop(loop_spy, "verify_password")
        assert _ran_off_loop(loop_spy, "hash_password")

    def test_confirm_password_reset(self, client, td_user, db, loop_spy):
        token = create_verification_token(db, td_user.id, "password_reset")
        res = client.post(
            "/auth/password/reset/confirm/", json={"token": token, "new_password": VALID_PASSWORD}
        )
        assert res.status_code == 200
        assert _ran_off_loop(loop_spy, "hash_password")

    def test_revert_email_change(self, client, td_user, db, loop_spy):
        token = create_verification_token(
            db, td_user.id, "email_change_revert", new_email="td@test.com"
        )
        res = client.post(
            "/auth/email/revert/", json={"token": token, "new_password": VALID_PASSWORD}
        )
        assert res.status_code == 200
        assert _ran_off_loop(loop_spy, "hash_password")


# ---------------------------------------------------------------------------
# POST /auth/password/set/
# ---------------------------------------------------------------------------


class TestSetPassword:
    def test_set_password_then_login(self, client, db, volunteer_no_password, mock_send_email):
        from app.core.auth import create_session

        other = create_session(db, volunteer_no_password.id)
        token = create_session(db, volunteer_no_password.id, code_verified=True)
        client.cookies.set("access_token", token)
        assert client.get("/users/me/").json()["has_password"] is False

        res = client.post("/auth/password/set/", json={"new_password": VALID_PASSWORD})
        assert res.status_code == 200
        db.refresh(volunteer_no_password)
        assert volunteer_no_password.hashed_password is not None
        assert client.get("/users/me/").json()["has_password"] is True
        assert sent_emails(mock_send_email) == [
            ("vol@test.com", "A password was added to your NEXUS account")
        ]
        client.cookies.set("access_token", other)
        assert client.get("/users/me/").status_code == 401

        assert login(client, "vol@test.com", VALID_PASSWORD).status_code == 200

    def test_set_password_needs_a_recent_code(self, client, db, volunteer_no_password):
        from app.core.auth import create_session

        client.cookies.set("access_token", create_session(db, volunteer_no_password.id))
        res = client.post("/auth/password/set/", json={"new_password": VALID_PASSWORD})
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "step_up_required"
        db.refresh(volunteer_no_password)
        assert volunteer_no_password.hashed_password is None

    def test_set_password_rejected_when_one_exists(self, client, td_user):
        login(client, "td@test.com", "tdpass")
        assert client.get("/users/me/").json()["has_password"] is True
        res = client.post("/auth/password/set/", json={"new_password": VALID_PASSWORD})
        assert res.status_code == 400
