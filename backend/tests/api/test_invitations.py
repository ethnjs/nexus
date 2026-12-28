"""The link in an invitation email: who can use it, and what each sign-in may do with it."""

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from authlib.integrations.starlette_client.apps import StarletteOAuth2App
from sqlalchemy import null

from app.core.tournament.invitations import queue_invitation
from app.core.user_emails import MAX_EMAILS, new_user
from app.models.models import (
    MembershipPerson,
    OAuthIdentity,
    OAuthProvider,
    TournamentMembership,
    User,
    UserSession,
    VerificationToken,
)
from tests.api.test_oauth_google import google_settings  # noqa: F401
from tests.conftest import add_email, deliver_emails, emailed_code, login, sent_emails

INVITED = "sam@ucla.edu"
PASSWORD = "Password@123"


def _invite(db, tournament, actor, mock_send_email, email=INVITED) -> str:
    """Invites `email` as a pending member, as staff would, and returns the link's token."""
    user = db.query(User).filter_by(email=email).first()
    if user is None:
        user = new_user(email=email, first_name="Sam", last_name="Reyes", status="invited")
        db.add(user)
        db.flush()
    membership = (
        db.query(TournamentMembership)
        .filter_by(user_id=user.id, tournament_id=tournament.id)
        .first()
    )
    if membership is None:
        membership = TournamentMembership(
            user_id=user.id, tournament_id=tournament.id, source="import", accepted_at=null()
        )
        membership.person = MembershipPerson(
            tournament_id=tournament.id, first_name="Sam", last_name="Reyes", email=email
        )
        db.add(membership)
        db.flush()
    kind = "sign_up" if user.status == "invited" else "sign_in"
    queue_invitation(
        db,
        tournament,
        actor.id,
        membership.id,
        email=email,
        name="Sam Reyes",
        kind=kind,
        source="members",
    )
    db.commit()
    deliver_emails(db)
    match = re.search(r"/invitation\?\S+#token=([\w-]+)", mock_send_email.call_args.args[2])
    assert match is not None
    return match.group(1)


@pytest.fixture
def link(db, other_tournament, other_user, mock_send_email) -> str:
    return _invite(db, other_tournament, other_user, mock_send_email)


def _lookup(client, token):
    return client.post("/invitations/lookup/", json={"token": token})


def _add(client, token, **code):
    return client.post("/invitations/add/", json={"token": token, **code})


def _code(client, token) -> dict[str, str]:
    res = client.post("/invitations/code/", json={"token": token})
    assert res.status_code == 200, res.text
    return {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}


def _sign_in(client, token, email="td@test.com"):
    res = client.post(
        "/auth/login/", json={"email": email, "password": "tdpass", "invitation_token": token}
    )
    body = {"challenge_token": res.json()["challenge"]["challenge_token"], "code": emailed_code()}
    assert client.post("/auth/code/verify/", json=body).status_code == 200


def _emails(db, user) -> set[str]:
    db.expire_all()
    return {row.email for row in user.emails if row.verified_at is not None}


class TestSignedOut:
    def test_looking_up_says_who_it_is_for_and_does_not_use_it(self, client, link):
        for _ in range(2):
            body = _lookup(client, link).json()
            assert (body["email"], body["claimed"], body["yours"], body["expired"]) == (
                INVITED,
                False,
                False,
                False,
            )
        assert _lookup(client, "nonsense").status_code == 404

    def test_signing_in_from_the_link_lets_it_add_the_address(
        self, client, db, td_user, other_tournament, link, mock_send_email
    ):
        _sign_in(client, link)
        assert _lookup(client, link).json()["needs_code"] is False
        # Nothing happens until they confirm.
        assert _emails(db, td_user) == {"td@test.com"}
        assert _add(client, link).status_code == 200
        assert _emails(db, td_user) == {"td@test.com", INVITED}
        membership = db.query(TournamentMembership).filter_by(
            user_id=td_user.id, tournament_id=other_tournament.id
        )
        assert membership.one().accepted_at is None
        assert sent_emails(mock_send_email)[-1] == (
            "td@test.com",
            "An email was added to your NEXUS account",
        )
        # Used up, along with the invited account.
        assert db.query(User).filter_by(email=INVITED, status="invited").first() is None
        assert _add(client, link).status_code == 404

    def test_the_sign_in_code_allows_nothing_else(self, client, db, td_user, link):
        _sign_in(client, link)
        res = client.post("/users/me/emails/", json={"email": "x@test.com"})
        assert (res.status_code, res.json()["detail"]["code"]) == (403, "step_up_required")

    def test_nor_another_invitation(
        self, client, db, td_user, td_tournament, other_user, link, mock_send_email
    ):
        other = _invite(db, td_tournament, other_user, mock_send_email, "pat@ucla.edu")
        _sign_in(client, link)
        assert _add(client, other).status_code == 403
        assert _add(client, other, **_code(client, link)).status_code == 400
        assert _emails(db, td_user) == {"td@test.com"}

    def test_a_code_sent_to_another_of_their_emails_does_not_count(self, client, db, td_user, link):
        add_email(db, td_user, "td@gmail.com")
        _sign_in(client, link, "td@gmail.com")
        assert _lookup(client, link).json()["needs_code"] is True
        assert _add(client, link).status_code == 403

    def test_counts_only_for_ten_minutes(self, client, db, td_user, link):
        _sign_in(client, link)
        db.query(UserSession).update({"created_at": datetime.now(UTC) - timedelta(minutes=11)})
        db.commit()
        assert _add(client, link).status_code == 403

    def test_signing_up_leaves_the_link_unable_to_add_the_address(self, client, db, td_user, link):
        res = client.post(
            "/auth/register/",
            json={"email": INVITED, "password": PASSWORD, "accepted_terms": True},
        )
        body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
        assert client.post("/auth/code/verify/", json=body).status_code == 200
        found = _lookup(client, link).json()
        assert (found["claimed"], found["yours"]) == (True, True)

        client.cookies.clear()
        _sign_in(client, link)
        assert _lookup(client, link).json()["yours"] is False
        assert _add(client, link).status_code == 400


class TestSignedIn:
    def test_needs_its_own_code_even_after_a_recent_one(self, client, db, td_user, link):
        login(client, "td@test.com", "tdpass", stepped_up=True)
        assert _lookup(client, link).json()["needs_code"] is True
        res = _add(client, link)
        assert (res.status_code, res.json()["detail"]["code"]) == (403, "step_up_required")

        assert _add(client, link, **_code(client, link)).status_code == 200
        assert INVITED in _emails(db, td_user)

    def test_code_goes_to_the_primary(self, client, td_user, link, mock_send_email):
        login(client, "td@test.com", "tdpass")
        _code(client, link)
        assert sent_emails(mock_send_email) == [("td@test.com", "Confirm adding an email on NEXUS")]

    def test_full_account_is_refused_before_a_code(self, client, db, td_user, link):
        for i in range(MAX_EMAILS - 1):
            add_email(db, td_user, f"td{i}@test.com")
        login(client, "td@test.com", "tdpass")
        assert client.post("/invitations/code/", json={"token": link}).status_code == 400


def test_expired_link_cannot_add_the_address(client, db, td_user, link):
    db.query(VerificationToken).filter_by(purpose="invitation").update(
        {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    db.commit()
    _sign_in(client, link)
    assert _lookup(client, link).json()["expired"] is True
    assert _add(client, link).status_code == 400


def test_inviting_again_turns_off_the_older_link(
    client, db, td_user, other_tournament, other_user, link, mock_send_email
):
    newer = _invite(db, other_tournament, other_user, mock_send_email)
    assert _lookup(client, link).json()["expired"] is True
    assert _lookup(client, newer).json()["expired"] is False


def test_link_stops_working_once_the_invitation_is_withdrawn(client, db, link):
    db.query(TournamentMembership).filter(TournamentMembership.accepted_at.is_(None)).delete()
    db.commit()
    assert _lookup(client, link).status_code == 404


@pytest.mark.usefixtures("google_settings")
class TestGoogle:
    def _finish(self, client, monkeypatch, token, email, *, new_account, sub="sub"):
        """Goes through Google and returns (the authorize URL's params, where it lands)."""
        res = client.post(
            "/auth/oauth/google/invitation/", json={"token": token, "new_account": new_account}
        )
        assert res.status_code == 200, res.text

        async def fake(self, request, **kwargs):
            return {"userinfo": {"email": email, "sub": sub, "email_verified": True}}

        monkeypatch.setattr(StarletteOAuth2App, "authorize_access_token", fake)
        landed = client.get(
            "/auth/oauth/google/callback/",
            params={"code": "c", "state": "s"},
            follow_redirects=False,
        )
        return parse_qs(urlparse(res.json()["url"]).query), landed.headers["location"]

    def test_new_account_takes_only_the_invited_email(self, client, monkeypatch, link):
        sent, landed = self._finish(
            client, monkeypatch, link, "someone@gmail.com", new_account=True
        )
        assert sent["login_hint"] == [INVITED]
        assert "/sign-up?error=google_invited_email" in landed

        _, landed = self._finish(client, monkeypatch, link, INVITED, new_account=True)
        assert "challenge_token=" in landed and "redirect=%2Finvitation" in landed

    def test_existing_account_takes_only_its_own_google(
        self, client, db, monkeypatch, td_user, other_user, other_tournament, mock_send_email
    ):
        for user, sub in ((td_user, "td-sub"), (other_user, "other-sub")):
            db.add(
                OAuthIdentity(
                    user_id=user.id,
                    provider=OAuthProvider.google,
                    provider_account_id=sub,
                    email_at_provider=user.email,
                )
            )
        token = _invite(db, other_tournament, other_user, mock_send_email, "td@test.com")
        for email, sub in (("other@test.com", "other-sub"), ("new@gmail.com", "new-sub")):
            sent, landed = self._finish(
                client, monkeypatch, token, email, new_account=False, sub=sub
            )
            assert sent["login_hint"] == ["td-sub"]
            assert "/sign-in?error=google_invited_account" in landed
        _, landed = self._finish(
            client, monkeypatch, token, "td@test.com", new_account=False, sub="td-sub"
        )
        assert "challenge_token=" in landed

    def test_another_account_can_use_any_google_and_then_add_the_address(
        self, client, db, monkeypatch, td_user, link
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
        sent, landed = self._finish(
            client, monkeypatch, link, "td@test.com", new_account=False, sub="td-sub"
        )
        assert "login_hint" not in sent
        challenge = parse_qs(urlparse(landed).fragment)["challenge_token"][0]
        body = {"challenge_token": challenge, "code": emailed_code()}
        assert client.post("/auth/code/verify/", json=body).status_code == 200
        assert _add(client, link).status_code == 200
        assert INVITED in _emails(db, td_user)
