"""Google OIDC start/callback. No network: metadata and token exchange are stubbed."""

import re
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client.apps import StarletteOAuth2App

from app.core.auth import create_session
from app.core.user_emails import MAX_EMAILS, new_user
from app.models.models import (
    EmailCode,
    EmailSuppression,
    OAuthIdentity,
    OAuthProvider,
    User,
    UserEmail,
    UserSession,
)
from tests.conftest import add_email, age_emails, emailed_code, login, sent_emails, step_up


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
def inactive_unlinked(db):
    # Age-locked, which an unlinked Google account mustn't learn.
    user = new_user(
        email="gone@test.com", role="user", status="locked", age_locked_at=datetime.now(UTC)
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def google_settings(monkeypatch):
    from app.core import oauth as oauth_mod
    from app.core.config import get_settings

    oauth_mod._oauth = None
    settings = get_settings()
    monkeypatch.setattr(settings, "google_oauth_client_id", "test-client")
    monkeypatch.setattr(settings, "google_oauth_client_secret", "test-secret")
    monkeypatch.setattr(settings, "frontend_url", "http://localhost:3000/")

    async def fake_load(self):
        self.server_metadata.update(
            {
                "issuer": "https://accounts.google.com",
                "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_endpoint": "https://oauth2.googleapis.com/token",
                "_loaded_at": time.time(),
            }
        )
        return self.server_metadata

    monkeypatch.setattr(
        "authlib.integrations.base_client.async_app.AsyncOAuth2Mixin.load_server_metadata",
        fake_load,
    )
    yield
    oauth_mod._oauth = None


def _start(client, **params):
    return client.get("/auth/oauth/google/start/", params=params or None, follow_redirects=False)


def _link_start(client):
    return client.post("/auth/oauth/google/start/")


def _age_sessions(db) -> None:
    for row in db.query(UserSession):
        row.code_verified_at -= timedelta(minutes=11)
    db.commit()


def _callback(client, monkeypatch, userinfo=None, error=None):
    async def fake(self, request, **kwargs):
        if error is not None:
            raise error
        return {"userinfo": userinfo or {}}

    monkeypatch.setattr(StarletteOAuth2App, "authorize_access_token", fake)
    return client.get(
        "/auth/oauth/google/callback/",
        params={"code": "auth-code", "state": "state"},
        follow_redirects=False,
    )


def _location(res) -> str:
    return res.headers["location"]


def _fragment(res) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(_location(res)).fragment).items()}


def _enter_code(client, res):
    return client.post(
        "/auth/code/verify/",
        json={"challenge_token": _fragment(res)["challenge_token"], "code": emailed_code()},
    )


class TestGoogleStart:
    def test_redirects_to_google_with_pkce(self, client, google_settings):
        res = _start(client, redirect="/dashboard")
        assert res.status_code == 302
        location = _location(res)
        assert location.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        query = parse_qs(urlparse(location).query)
        assert query["code_challenge_method"] == ["S256"]
        assert query["prompt"] == ["select_account"]
        assert "code_challenge" in query
        assert query["redirect_uri"] == [
            "http://localhost:3000/api/proxy/auth/oauth/google/callback"
        ]
        assert "oauth_state" in res.cookies

    def test_unconfigured_redirects_to_sign_in(self, client, monkeypatch):
        from app.core.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings, "google_oauth_client_id", "")
        monkeypatch.setattr(settings, "google_oauth_client_secret", "")
        monkeypatch.setattr(settings, "frontend_url", "http://localhost:3000/")
        res = _start(client, redirect="/join?code=ABC")
        assert res.status_code == 302
        assert _location(res).endswith(
            "/sign-in?error=google_unavailable&redirect=%2Fjoin%3Fcode%3DABC"
        )


class TestGoogleLinkStart:
    def test_returns_google_url_with_the_proxy_redirect_uri(self, client, td_user, google_settings):
        login(client, "td@test.com", "tdpass")
        res = _link_start(client)
        assert res.status_code == 200
        url = res.json()["url"]
        assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        query = parse_qs(urlparse(url).query)
        assert query["redirect_uri"] == [
            "http://localhost:3000/api/proxy/auth/oauth/google/callback"
        ]
        assert query["prompt"] == ["select_account"]
        assert query["code_challenge_method"] == ["S256"]

    def test_requires_sign_in(self, client, google_settings):
        assert _link_start(client).status_code == 401

    def test_old_session_needs_step_up(self, client, db, td_user, google_settings):
        login(client, "td@test.com", "tdpass")
        _age_sessions(db)
        res = _link_start(client)
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "step_up_required"

    def test_unconfigured_reports_unavailable(self, client, td_user, monkeypatch):
        from app.core.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings, "google_oauth_client_id", "")
        monkeypatch.setattr(settings, "google_oauth_client_secret", "")
        login(client, "td@test.com", "tdpass")
        res = _link_start(client)
        assert res.status_code == 503
        assert res.json()["detail"] == "Google sign-in isn't available right now."


class TestGoogleCallback:
    # Google's email_verified claim plays no part: only the emailed code proves the inbox.
    def test_new_google_account_creates_nothing_until_the_code(
        self, client, db, google_settings, monkeypatch, mock_send_email
    ):
        _start(client, redirect="/join")
        res = _callback(
            client,
            monkeypatch,
            {
                "sub": "google-sub-1",
                "email": "Ada@Example.com",
                "given_name": "Ada",
                "family_name": "Lovelace",
            },
        )
        assert res.status_code == 302
        assert _location(res).startswith("http://localhost:3000/sign-in?redirect=%2Fjoin#")
        fragment = _fragment(res)
        assert fragment["email"] == "ada@example.com"
        assert fragment["google"] == "sign_up"
        assert 590 < int(fragment["expires_in"]) <= 600
        assert 50 < int(fragment["resend_in"]) <= 60
        assert "access_token" not in res.cookies
        assert sent_emails(mock_send_email) == [
            ("ada@example.com", "Your NEXUS code to continue with Google")
        ]
        assert db.query(User).filter(User.email == "ada@example.com").count() == 0
        assert db.query(OAuthIdentity).count() == 0

        verified = _enter_code(client, res)
        assert verified.status_code == 200
        assert "access_token" in verified.cookies
        user = db.query(User).filter(User.email == "ada@example.com").one()
        assert (user.first_name, user.last_name) == ("Ada", "Lovelace")
        assert user.email_verified is True
        assert user.hashed_password is None
        identity = db.query(OAuthIdentity).filter_by(user_id=user.id).one()
        assert identity.provider_account_id == "google-sub-1"
        assert identity.email_at_provider == "ada@example.com"

    def test_resend_sends_the_google_code_email(
        self, client, db, google_settings, monkeypatch, mock_send_email
    ):
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "new-sub", "email": "new@example.com"})
        db.query(EmailCode).update({"last_sent_at": EmailCode.last_sent_at - timedelta(minutes=2)})
        db.commit()
        resent = client.post(
            "/auth/code/resend/", json={"challenge_token": _fragment(res)["challenge_token"]}
        )
        assert resent.status_code == 200
        assert sent_emails(mock_send_email)[-1] == (
            "new@example.com",
            "Your NEXUS code to continue with Google",
        )

    def test_returning_user_gets_a_code_at_the_google_address_and_no_session(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="td-sub",
                email_at_provider="td@gmail.com",
            )
        )
        db.commit()
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "td-sub", "email": "td@gmail.com"})
        assert _location(res).startswith("http://localhost:3000/sign-in#")
        assert _fragment(res)["email"] == "td@gmail.com"
        assert "google" not in _fragment(res)
        assert sent_emails(mock_send_email) == [("td@gmail.com", "Your NEXUS sign-in code")]
        assert client.get("/users/me/").status_code == 401

        verified = _enter_code(client, res).json()
        # The code proved the Google address, not the primary.
        assert (verified["email"], verified["email_verified"]) == ("td@test.com", False)
        assert client.get("/users/me/").status_code == 200

    def test_extra_address_links_to_its_account(
        self, client, db, td_user, google_settings, monkeypatch
    ):
        add_email(db, td_user, "td@gmail.com")
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "td-sub", "email": "td@gmail.com"})
        assert _fragment(res)["google"] == "link"
        assert _enter_code(client, res).json()["email"] == "td@test.com"
        assert db.query(OAuthIdentity).one().user_id == td_user.id

    def test_bounced_address_gets_no_code_and_says_so(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="td-sub",
                email_at_provider="td@test.com",
            )
        )
        db.add(EmailSuppression(email="td@test.com", reason="bounce"))
        db.commit()
        _start(client)
        res = _callback(
            client, monkeypatch, {"sub": "td-sub", "email": "td@test.com", "email_verified": True}
        )

        assert _fragment(res)["email_undeliverable"] == "1"
        mock_send_email.assert_not_called()

    def test_second_attempt_within_a_minute_reopens_the_open_code(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="td-sub",
                email_at_provider="td@test.com",
            )
        )
        db.commit()
        claims = {"sub": "td-sub", "email": "td@test.com", "email_verified": True}
        _start(client)
        first = _callback(client, monkeypatch, claims)
        _start(client)
        second = _callback(client, monkeypatch, claims)
        assert _location(second) == "http://localhost:3000/sign-in#email=td%40test.com"
        assert mock_send_email.await_count == 1
        assert _enter_code(client, first).status_code == 200

    def test_signs_in_directly_while_codes_are_off(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        from app.core.config import get_settings

        monkeypatch.setattr(get_settings(), "login_codes_required", False)
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="td-sub",
                email_at_provider="td@test.com",
            )
        )
        db.commit()
        _start(client)
        res = _callback(
            client, monkeypatch, {"sub": "td-sub", "email": "td@test.com", "email_verified": True}
        )
        assert _location(res) == "http://localhost:3000/onboarding"
        assert "access_token" in res.cookies
        assert mock_send_email.await_count == 0

        # An unlinked Google account still needs the code, which proves the inbox.
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "new-sub", "email": "new@example.com"})
        assert _fragment(res)["google"] == "sign_up"
        assert "access_token" not in res.cookies
        assert db.query(User).filter(User.email == "new@example.com").count() == 0

    def test_password_account_is_linked_only_after_the_code(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        other = create_session(db, td_user.id)
        _start(client, redirect="/join?code=ABC")
        res = _callback(client, monkeypatch, {"sub": "td-google", "email": "td@test.com"})
        assert _location(res).startswith(
            "http://localhost:3000/sign-in?redirect=%2Fjoin%3Fcode%3DABC#"
        )
        assert _fragment(res)["google"] == "link"
        assert db.query(OAuthIdentity).count() == 0

        assert _enter_code(client, res).status_code == 200
        assert client.get("/users/me/").json()["email"] == "td@test.com"
        identity = db.query(OAuthIdentity).one()
        assert (identity.user_id, identity.provider_account_id) == (td_user.id, "td-google")
        assert sent_emails(mock_send_email)[-1] == (
            "td@test.com",
            "Google was connected to your NEXUS account",
        )
        # As with Forgot password, the code alone took the account over, so its devices sign out.
        client.cookies.set("access_token", other)
        assert client.get("/users/me/").status_code == 401
        assert login(client, "td@test.com", "tdpass").status_code == 200

    # An active account is in use, so taking it over tells its owner and signs out its sessions;
    # an invite has never been used.
    @pytest.mark.parametrize(("status", "in_use"), [("invited", False), ("active", True)])
    def test_passwordless_account_is_claimed_after_the_code(
        self, client, db, google_settings, monkeypatch, mock_send_email, status, in_use
    ):
        user = new_user(email="invitee@test.com", first_name="Invited", role="user", status=status)
        db.add(user)
        db.commit()
        other = create_session(db, user.id)
        _start(client)
        res = _callback(
            client,
            monkeypatch,
            {"sub": "invitee-sub", "email": "invitee@test.com", "family_name": "Guest"},
        )
        assert _fragment(res)["google"] == "sign_up"
        db.refresh(user)
        assert user.status == status

        assert _enter_code(client, res).status_code == 200
        db.refresh(user)
        assert (user.status, user.email_verified) == ("active", True)
        assert (user.first_name, user.last_name) == ("Invited", "Guest")
        assert db.query(OAuthIdentity).filter_by(user_id=user.id).count() == 1
        assert db.query(User).filter(User.email == "invitee@test.com").count() == 1
        notice = ("invitee@test.com", "Google was connected to your NEXUS account")
        assert (notice in sent_emails(mock_send_email)) is in_use
        client.cookies.set("access_token", other)
        assert (client.get("/users/me/").status_code == 401) is in_use

    def test_account_with_another_google_account_is_refused_before_a_code(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        db.add(
            OAuthIdentity(
                user_id=td_user.id, provider=OAuthProvider.google, provider_account_id="old-sub"
            )
        )
        db.commit()
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "new-sub", "email": "td@test.com"})
        assert _location(res).endswith("/sign-in?error=google_link_exists")
        mock_send_email.assert_not_called()

    def test_inactive_account_is_refused_before_a_code(
        self, client, db, inactive_unlinked, google_settings, monkeypatch, mock_send_email
    ):
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "gone-sub", "email": "gone@test.com"})
        assert _location(res).endswith("/sign-in?error=google_account_inactive")
        mock_send_email.assert_not_called()

    def test_google_account_linked_elsewhere_before_the_code(
        self, client, db, td_user, google_settings, monkeypatch
    ):
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "race-sub", "email": "new@example.com"})
        db.add(
            OAuthIdentity(
                user_id=td_user.id, provider=OAuthProvider.google, provider_account_id="race-sub"
            )
        )
        db.commit()

        verified = _enter_code(client, res)
        assert verified.status_code == 409
        assert "access_token" not in verified.cookies
        assert db.query(User).filter(User.email == "new@example.com").count() == 0

    def test_same_google_account_linked_before_the_code_signs_in(
        self, client, db, td_user, google_settings, monkeypatch
    ):
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "td-google", "email": "td@test.com"})
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="td-google",
                email_at_provider="td@test.com",
            )
        )
        db.commit()

        assert _enter_code(client, res).status_code == 200
        assert client.get("/users/me/").json()["email"] == "td@test.com"
        assert db.query(OAuthIdentity).count() == 1

    def test_account_deactivated_before_the_code(
        self, client, db, td_user, google_settings, monkeypatch
    ):
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "td-google", "email": "td@test.com"})
        td_user.status = "deactivated"
        db.commit()

        assert _enter_code(client, res).status_code == 400
        assert db.query(OAuthIdentity).count() == 0

    # An age lock is told only to a linked Google account, as only a correct password learns it.
    @pytest.mark.parametrize(
        ("status", "age_locked", "path"),
        [
            ("deactivated", False, "/sign-in?error=google_account_inactive"),
            ("locked", True, "/account-unavailable?reason=locked"),
        ],
    )
    def test_inactive_user_rejected(
        self, client, db, google_settings, monkeypatch, status, age_locked, path
    ):
        user = new_user(
            email="gone@test.com",
            first_name="Gone",
            last_name="User",
            role="user",
            status=status,
            age_locked_at=datetime.now(UTC) if age_locked else None,
        )
        db.add(user)
        db.flush()
        db.add(
            OAuthIdentity(
                user_id=user.id,
                provider=OAuthProvider.google,
                provider_account_id="gone-sub",
                email_at_provider="gone@test.com",
            )
        )
        db.commit()
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "gone-sub", "email": "gone@test.com"})
        assert _location(res) == f"http://localhost:3000{path}"

    def test_provider_cancel(self, client, google_settings):
        _start(client, redirect="/dashboard")
        res = client.get(
            "/auth/oauth/google/callback/",
            params={"error": "access_denied"},
            follow_redirects=False,
        )
        assert _location(res).endswith("/sign-in?error=google_cancelled&redirect=%2Fdashboard")

    def test_state_mismatch(self, client, google_settings, monkeypatch):
        _start(client)
        res = _callback(client, monkeypatch, error=OAuthError(error="mismatching_state"))
        assert _location(res).endswith("/sign-in?error=google_failed")

    # Browsers read a backslash as a slash and drop tabs and newlines, so the last two become
    # "//evil.example/phish", another site.
    @pytest.mark.parametrize(
        "redirect",
        ["https://evil.example/phish", "/\\evil.example/phish", "/\t/evil.example/phish"],
    )
    def test_unsafe_redirect_is_ignored(self, client, google_settings, monkeypatch, redirect):
        _start(client, redirect=redirect)
        res = _callback(
            client,
            monkeypatch,
            {
                "sub": "new-sub",
                "email": "new@example.com",
                "email_verified": True,
                "given_name": "New",
                "family_name": "User",
            },
        )
        assert "evil.example" not in _location(res)
        assert _location(res).startswith("http://localhost:3000/sign-in#")


class TestGoogleLink:
    def test_links_a_different_email(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        login(client, "td@test.com", "tdpass")
        _link_start(client)
        res = _callback(
            client,
            monkeypatch,
            {
                "sub": "personal-sub",
                "email": "personal@gmail.com",
                "email_verified": True,
            },
        )
        assert _location(res).endswith("/settings/security?linked=google")
        db.refresh(td_user)
        assert td_user.email == "td@test.com"
        identity = db.query(OAuthIdentity).filter_by(user_id=td_user.id).one()
        assert identity.email_at_provider == "personal@gmail.com"
        assert mock_send_email.await_count == 1

    def test_sub_already_linked_elsewhere(
        self, client, db, td_user, other_user, google_settings, monkeypatch
    ):
        db.add(
            OAuthIdentity(
                user_id=other_user.id,
                provider=OAuthProvider.google,
                provider_account_id="taken-sub",
                email_at_provider="other@test.com",
            )
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        _link_start(client)
        res = _callback(
            client,
            monkeypatch,
            {
                "sub": "taken-sub",
                "email": "other@test.com",
                "email_verified": True,
            },
        )
        assert _location(res).endswith("/settings/security?error=google_already_linked")

    def test_second_google_link_rejected(self, client, db, td_user, google_settings, monkeypatch):
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="first-sub",
                email_at_provider="td@test.com",
            )
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        _link_start(client)
        res = _callback(
            client,
            monkeypatch,
            {
                "sub": "second-sub",
                "email": "second@gmail.com",
                "email_verified": True,
            },
        )
        assert _location(res).endswith("/settings/security?error=google_link_exists")

    def test_relinking_the_same_account_succeeds_quietly(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email
    ):
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="td-sub",
                email_at_provider="old@gmail.com",
            )
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        mock_send_email.reset_mock()
        _link_start(client)
        res = _callback(client, monkeypatch, {"sub": "td-sub", "email": "new@gmail.com"})
        assert _location(res).endswith("/settings/security?linked=google")
        assert db.query(OAuthIdentity).one().email_at_provider == "new@gmail.com"
        mock_send_email.assert_not_called()

    def test_session_changed_between_start_and_callback(
        self, client, db, td_user, other_user, google_settings, monkeypatch
    ):
        login(client, "td@test.com", "tdpass")
        _link_start(client)
        login(client, "other@test.com", "otherpass")
        res = _callback(
            client,
            monkeypatch,
            {
                "sub": "hijack-sub",
                "email": "hijack@gmail.com",
                "email_verified": True,
            },
        )
        assert _location(res).endswith("/settings/security?error=google_failed")
        assert db.query(OAuthIdentity).count() == 0


def _google(db, user, email, sub="td-sub"):
    db.add(
        OAuthIdentity(
            user_id=user.id,
            provider=OAuthProvider.google,
            provider_account_id=sub,
            email_at_provider=email,
        )
    )
    db.commit()


def _emails(db, user) -> list[tuple[str, bool, bool]]:
    db.expire_all()
    return [(row.email, row.is_primary, row.verified_at is not None) for row in user.emails]


def _connect(client, monkeypatch, email, **claims):
    login(client, "td@test.com", "tdpass")
    _link_start(client)
    info = {"sub": "new-sub", "email": email, "email_verified": True, **claims}
    return _location(_callback(client, monkeypatch, info))


class TestGoogleAddress:
    @pytest.mark.parametrize(
        "email,claims,verified",
        [
            ("td@gmail.com", {}, True),
            ("td@school.edu", {"hd": "school.edu"}, True),
            ("td@yahoo.com", {}, False),
            ("td@school.edu", {"hd": "school.edu", "email_verified": False}, False),
        ],
    )
    def test_connecting_adds_the_address(
        self, client, db, td_user, google_settings, monkeypatch, email, claims, verified
    ):
        assert _connect(client, monkeypatch, email, **claims).endswith("?linked=google")
        assert _emails(db, td_user) == [("td@test.com", True, True), (email, False, verified)]
        rows = client.get("/users/me/emails/").json()
        assert [row["google"] for row in rows] == [False, True]

    def test_connecting_a_bounced_address_leaves_it_unverified(
        self, client, db, td_user, google_settings, monkeypatch
    ):
        db.add(EmailSuppression(email="td@gmail.com", reason="bounce"))
        db.commit()
        _connect(client, monkeypatch, "td@gmail.com")
        assert _emails(db, td_user)[1] == ("td@gmail.com", False, False)

    def test_another_accounts_address_refuses_the_connection(
        self, client, db, td_user, other_user, google_settings, monkeypatch, mock_send_email
    ):
        add_email(db, other_user, "taken@gmail.com", verified=False)
        path = _connect(client, monkeypatch, "taken@gmail.com")
        assert path.endswith("?error=google_email_taken")
        assert db.query(OAuthIdentity).count() == 0
        mock_send_email.assert_not_called()

    @pytest.mark.parametrize("email,connected", [("in@gmail.com", True), ("in@yahoo.com", False)])
    def test_an_invited_address_is_taken_over_only_when_proven(
        self, client, db, td_user, google_settings, monkeypatch, email, connected
    ):
        db.add(new_user(email=email, status="invited"))
        db.commit()
        path = _connect(client, monkeypatch, email)
        assert path.endswith("?linked=google" if connected else "?error=google_email_invited")
        assert db.query(User).filter(User.status == "invited").count() == (0 if connected else 1)
        assert len(_emails(db, td_user)) == (2 if connected else 1)

    def test_refused_at_the_limit_unless_already_added(
        self, client, db, td_user, google_settings, monkeypatch
    ):
        for i in range(MAX_EMAILS - 1):
            add_email(db, td_user, f"td{i}@gmail.com")
        path = _connect(client, monkeypatch, "td@gmail.com")
        assert path.endswith("?error=google_email_limit")
        assert db.query(OAuthIdentity).count() == 0
        assert len(_emails(db, td_user)) == MAX_EMAILS
        assert _connect(client, monkeypatch, "td0@gmail.com").endswith("?linked=google")

    def test_sign_up_with_an_address_held_unverified_is_refused(
        self, client, db, other_user, google_settings, monkeypatch, mock_send_email
    ):
        add_email(db, other_user, "taken@gmail.com", verified=False)
        _start(client)
        res = _callback(client, monkeypatch, {"sub": "s", "email": "taken@gmail.com"})
        assert "error=google_email_taken" in _location(res)
        mock_send_email.assert_not_called()

    @pytest.mark.parametrize("primary", [True, False])
    def test_renamed_address_replaces_the_old_one(
        self, client, db, td_user, google_settings, monkeypatch, mock_send_email, primary
    ):
        old = "td@test.com" if primary else "old@school.edu"
        if not primary:
            add_email(db, td_user, old)
        _google(db, td_user, old)
        _start(client)
        claims = {"email": "new@school.edu", "email_verified": True, "hd": "school.edu"}
        _callback(client, monkeypatch, {"sub": "td-sub", **claims})
        assert ("new@school.edu", primary, True) in _emails(db, td_user)
        assert old not in [email for email, _, _ in _emails(db, td_user)]
        assert (old, "Your Google email changed on NEXUS") in sent_emails(mock_send_email)

    def test_unproven_rename_never_replaces_the_primary(
        self, client, db, td_user, google_settings, monkeypatch
    ):
        _google(db, td_user, "td@test.com")
        _start(client)
        _callback(client, monkeypatch, {"sub": "td-sub", "email": "new@yahoo.com"})
        assert _emails(db, td_user) == [
            ("td@test.com", True, False),
            ("new@yahoo.com", False, False),
        ]

    def test_rename_to_another_accounts_address_changes_nothing(
        self, client, db, td_user, other_user, google_settings, monkeypatch, mock_send_email
    ):
        _google(db, td_user, "td@test.com")
        _start(client)
        claims = {"sub": "td-sub", "email": "other@test.com", "email_verified": True, "hd": "x"}
        res = _callback(client, monkeypatch, claims)
        assert "/sign-in#" in _location(res)
        assert _emails(db, td_user) == [("td@test.com", True, False)]
        assert _emails(db, other_user) == [("other@test.com", True, False)]

    def test_rename_to_an_address_taken_since_the_check_still_signs_in(
        self, client, db, td_user, other_user, google_settings, monkeypatch
    ):
        def taken_meanwhile(*_, **__) -> None:
            db.add(UserEmail(user_id=other_user.id, email="new@school.edu"))
            db.flush()

        _google(db, td_user, "td@test.com")
        monkeypatch.setattr("app.core.oauth.close_codes_and_links", taken_meanwhile)
        _start(client)
        claims = {"email": "new@school.edu", "email_verified": True, "hd": "school.edu"}
        res = _callback(client, monkeypatch, {"sub": "td-sub", **claims})
        assert "/sign-in#" in _location(res)
        assert _emails(db, td_user) == [("td@test.com", True, False)]
        assert db.query(OAuthIdentity).one().email_at_provider == "new@school.edu"

    def test_removing_the_address_disconnects_google_and_undo_restores_both(
        self, client, db, td_user, mock_send_email
    ):
        add_email(db, td_user, "td@gmail.com")
        _google(db, td_user, "td@gmail.com")
        login(client, "td@test.com", "tdpass")
        email_id = client.get("/users/me/emails/").json()[1]["id"]
        assert client.delete(f"/users/me/emails/{email_id}/").status_code == 200
        assert db.query(OAuthIdentity).count() == 0

        assert _undo(client, mock_send_email).json() == {"restored": True}
        assert _emails(db, td_user)[1] == ("td@gmail.com", False, True)
        assert db.query(OAuthIdentity).one().provider_account_id == "td-sub"

    def test_removing_the_address_needs_a_password(self, client, db, volunteer_no_password):
        add_email(db, volunteer_no_password, "vol@gmail.com")
        _google(db, volunteer_no_password, "vol@gmail.com")
        token = create_session(db, volunteer_no_password.id)
        step_up(db, token)
        client.cookies.set("access_token", token)
        email_id = client.get("/users/me/emails/").json()[1]["id"]
        assert client.delete(f"/users/me/emails/{email_id}/").status_code == 400
        assert db.query(OAuthIdentity).count() == 1

    @pytest.mark.parametrize("already_added", [True, False])
    def test_undo_connecting(
        self,
        client,
        db,
        td_user,
        google_settings,
        monkeypatch,
        mock_send_email,
        already_added,
    ):
        if already_added:
            add_email(db, td_user, "td@gmail.com")
            age_emails(db)
        _connect(client, monkeypatch, "td@gmail.com")
        assert _undo(client, mock_send_email).json() == {"restored": True}
        assert db.query(OAuthIdentity).count() == 0
        assert len(_emails(db, td_user)) == (2 if already_added else 1)
        assert client.get("/users/me/").status_code == 401

    def test_undo_disconnecting_replaces_a_google_account_connected_since(
        self, client, db, td_user, mock_send_email
    ):
        add_email(db, td_user, "td@gmail.com")
        _google(db, td_user, "td@gmail.com")
        login(client, "td@test.com", "tdpass")
        client.delete("/users/me/identities/google/")
        assert ("td@gmail.com", False, True) in _emails(db, td_user)
        _google(db, td_user, "attacker@gmail.com", sub="attacker-sub")
        assert _undo(client, mock_send_email).json() == {"restored": True}
        assert db.query(OAuthIdentity).one().provider_account_id == "td-sub"


def _undo(client, mock_send_email):
    match = re.search(r"/revert-email-change\?token=([\w-]+)", mock_send_email.call_args.args[2])
    assert match is not None
    body = {"token": match.group(1), "new_password": "Password@123"}
    return client.post("/auth/email/revert/", json=body)


class TestIdentities:
    def test_list_and_unlink(self, client, db, td_user, mock_send_email):
        login(client, "td@test.com", "tdpass")
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="list-sub",
                email_at_provider="td@gmail.com",
            )
        )
        db.commit()

        listed = client.get("/users/me/identities/")
        assert listed.status_code == 200
        body = listed.json()
        assert body[0]["provider"] == "google"
        assert body[0]["email_at_provider"] == "td@gmail.com"
        assert "created_at" in body[0]

        res = client.delete("/users/me/identities/google/")
        assert res.status_code == 200
        assert db.query(OAuthIdentity).count() == 0
        assert mock_send_email.await_count == 1

    def test_unlink_on_an_old_session_needs_step_up(self, client, db, td_user):
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="old-sub",
                email_at_provider="td@gmail.com",
            )
        )
        db.commit()
        login(client, "td@test.com", "tdpass")
        _age_sessions(db)
        res = client.delete("/users/me/identities/google/")
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "step_up_required"
        assert db.query(OAuthIdentity).count() == 1

    def test_unlink_blocked_without_password(self, client, db, volunteer_no_password):
        token = create_session(db, volunteer_no_password.id)
        step_up(db, token)
        client.cookies.set("access_token", token)
        db.add(
            OAuthIdentity(
                user_id=volunteer_no_password.id,
                provider=OAuthProvider.google,
                provider_account_id="only-sub",
                email_at_provider="vol@test.com",
            )
        )
        db.commit()
        res = client.delete("/users/me/identities/google/")
        assert res.status_code == 400
        assert db.query(OAuthIdentity).count() == 1
