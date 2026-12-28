import re
from datetime import UTC, datetime, timedelta

import pytest

from app.core.user_emails import MAX_EMAILS
from app.models.models import (
    EmailSuppression,
    OAuthIdentity,
    OAuthProvider,
    UserEmail,
    UserSession,
    VerificationToken,
)
from tests.conftest import add_email, age_emails, emailed_code, login, sent_emails

VALID_PASSWORD = "Password@123"


def _add(client, email, label=None):
    """Adds `email` with its code, returning the verify response."""
    res = client.post("/users/me/emails/", json={"email": email})
    assert res.status_code == 200, res.text
    body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
    return client.post("/users/me/emails/verify/", json={**body, "label": label})


def _row(user, email) -> UserEmail:
    return next(row for row in user.emails if row.email == email)


def _undo_token(mock_send_email) -> str:
    """The token in the last email sent."""
    match = re.search(r"/revert-email-change\?token=([\w-]+)", mock_send_email.call_args.args[2])
    assert match is not None
    return match.group(1)


def _undo(client, token, password=VALID_PASSWORD):
    return client.post("/auth/email/revert/", json={"token": token, "new_password": password})


def _preview(client, token) -> dict:
    return client.post("/auth/email/revert/lookup/", json={"token": token}).json()


@pytest.fixture
def signed_in(client, td_user):
    login(client, "td@test.com", "tdpass")
    return client


class TestAdd:
    def test_added_only_once_the_code_is_entered(self, signed_in, db, td_user, mock_send_email):
        res = signed_in.post("/users/me/emails/", json={"email": "TD@gmail.com"})
        assert sent_emails(mock_send_email) == [
            ("td@gmail.com", "Your code to verify this email on NEXUS")
        ]
        assert [e["email"] for e in signed_in.get("/users/me/emails/").json()] == ["td@test.com"]

        body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
        emails = signed_in.post("/users/me/emails/verify/", json={**body, "label": "work"}).json()
        assert [(e["email"], e["label"], e["is_primary"], e["verified"]) for e in emails] == [
            ("td@test.com", None, True, True),
            ("td@gmail.com", "work", False, True),
        ]
        assert sent_emails(mock_send_email)[-1] == (
            "td@test.com",
            "An email was added to your NEXUS account",
        )

    def test_another_accounts_email_refused(self, signed_in, db, other_user, mock_send_email):
        add_email(db, other_user, "extra@test.com", verified=False)
        for email in ("Other@test.com", "extra@test.com"):
            assert signed_in.post("/users/me/emails/", json={"email": email}).status_code == 409
        mock_send_email.assert_not_called()

    def test_email_taken_while_the_code_was_open_is_refused(self, signed_in, db, other_user):
        res = signed_in.post("/users/me/emails/", json={"email": "td@gmail.com"})
        code = emailed_code()
        add_email(db, other_user, "td@gmail.com")
        body = {"challenge_token": res.json()["challenge_token"], "code": code}
        assert signed_in.post("/users/me/emails/verify/", json=body).status_code == 409

    def test_email_taken_after_the_check_is_refused(self, signed_in, db, other_user, monkeypatch):
        res = signed_in.post("/users/me/emails/", json={"email": "td@gmail.com"})
        code = emailed_code()
        add_email(db, other_user, "td@gmail.com")
        # As if the other account's insert landed between the check and this one's.
        monkeypatch.setattr("app.api.routes.user_emails._require_addable", lambda *_: None)
        body = {"challenge_token": res.json()["challenge_token"], "code": code}
        assert signed_in.post("/users/me/emails/verify/", json=body).status_code == 409

    @pytest.mark.parametrize(("reason", "status_code"), [("bounce", 400), ("complaint", 200)])
    def test_bounced_email_refused(self, signed_in, db, reason, status_code):
        db.add(EmailSuppression(email="td@gmail.com", reason=reason))
        db.commit()
        res = signed_in.post("/users/me/emails/", json={"email": "TD@gmail.com"})
        assert res.status_code == status_code

    def test_limit_does_not_stop_verifying_an_email_already_there(self, signed_in, db, td_user):
        for i in range(MAX_EMAILS - 1):
            add_email(db, td_user, f"td{i}@test.com", verified=i > 0)
        assert signed_in.post("/users/me/emails/", json={"email": "x@test.com"}).status_code == 400
        assert (
            signed_in.post("/users/me/emails/", json={"email": "td1@test.com"}).status_code == 400
        )

        assert _add(signed_in, "td0@test.com").status_code == 200
        db.refresh(td_user)
        assert _row(td_user, "td0@test.com").verified_at is not None
        assert len(td_user.emails) == MAX_EMAILS

    def test_a_sign_in_code_does_not_add_an_email(self, signed_in, db, td_user):
        """Another purpose's challenge must not work here, even from the same session."""
        res = signed_in.post("/auth/step-up/")
        body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
        assert signed_in.post("/users/me/emails/verify/", json=body).status_code == 400


class TestUpdate:
    def test_label_changes_without_a_recent_code_but_primary_does_not(self, signed_in, db, td_user):
        add_email(db, td_user, "td@gmail.com")
        db.query(UserSession).update({"code_verified_at": None})
        db.commit()
        url = f"/users/me/emails/{_row(td_user, 'td@gmail.com').id}/"
        assert signed_in.patch(url, json={"label": "work"}).json()[1]["label"] == "work"
        res = signed_in.patch(url, json={"is_primary": True})
        assert (res.status_code, res.json()["detail"]["code"]) == (403, "step_up_required")

    def test_make_primary(self, signed_in, db, td_user, mock_send_email):
        add_email(db, td_user, "td@gmail.com")
        url = f"/users/me/emails/{_row(td_user, 'td@gmail.com').id}/"
        emails = signed_in.patch(url, json={"is_primary": True}).json()
        assert [(e["email"], e["is_primary"]) for e in emails] == [
            ("td@gmail.com", True),
            ("td@test.com", False),
        ]
        assert signed_in.get("/users/me/").json()["email"] == "td@gmail.com"
        # The notice goes to the address that was the primary.
        assert sent_emails(mock_send_email) == [
            ("td@test.com", "Your primary email on NEXUS was changed")
        ]

    def test_code_open_at_the_old_primary_stops_working(self, signed_in, db, td_user):
        add_email(db, td_user, "td@gmail.com")
        res = signed_in.post("/auth/step-up/")
        body = {"challenge_token": res.json()["challenge_token"], "code": emailed_code()}
        url = f"/users/me/emails/{_row(td_user, 'td@gmail.com').id}/"
        assert signed_in.patch(url, json={"is_primary": True}).status_code == 200
        assert signed_in.post("/auth/step-up/verify/", json=body).status_code == 400

    def test_unverified_email_cannot_be_primary(self, signed_in, db, td_user):
        add_email(db, td_user, "td@gmail.com", verified=False)
        url = f"/users/me/emails/{_row(td_user, 'td@gmail.com').id}/"
        assert signed_in.patch(url, json={"is_primary": True}).status_code == 400

    def test_another_accounts_email_not_found(self, signed_in, db, other_user):
        add_email(db, other_user, "extra@test.com")
        url = f"/users/me/emails/{_row(other_user, 'extra@test.com').id}/"
        assert signed_in.patch(url, json={"label": "work"}).status_code == 404
        assert signed_in.delete(url).status_code == 404


class TestRemove:
    def test_removes_and_closes_its_open_reset_link(self, signed_in, db, td_user, mock_send_email):
        add_email(db, td_user, "td@gmail.com")
        signed_in.post("/auth/password/reset/request/", json={"email": "td@gmail.com"})
        match = re.search(r"token=([\w-]+)", mock_send_email.call_args.args[2])
        assert match is not None

        url = f"/users/me/emails/{_row(td_user, 'td@gmail.com').id}/"
        assert [e["email"] for e in signed_in.delete(url).json()] == ["td@test.com"]
        assert sent_emails(mock_send_email)[-1] == (
            "td@test.com",
            "An email was removed from your NEXUS account",
        )
        body = {"token": match.group(1), "new_password": VALID_PASSWORD}
        assert signed_in.post("/auth/password/reset/confirm/", json=body).status_code == 400

    def test_primary_cannot_be_removed(self, signed_in, td_user):
        assert signed_in.delete(f"/users/me/emails/{td_user.emails[0].id}/").status_code == 400


class TestUndo:
    def test_undo_added(self, signed_in, db, td_user, mock_send_email):
        db.add(
            OAuthIdentity(
                user_id=td_user.id,
                provider=OAuthProvider.google,
                provider_account_id="sub",
                created_at=datetime.now(UTC) - timedelta(days=30),
            )
        )
        db.commit()
        _add(signed_in, "td@gmail.com")
        token = _undo_token(mock_send_email)

        assert _undo(signed_in, token).json() == {"restored": True}
        db.refresh(td_user)
        assert [row.email for row in td_user.emails] == ["td@test.com"]
        # Always secures the account.
        assert signed_in.get("/users/me/").status_code == 401
        assert login(signed_in, "td@test.com", "tdpass").status_code == 401
        assert login(signed_in, "td@test.com", VALID_PASSWORD).status_code == 200
        assert db.query(OAuthIdentity).filter_by(user_id=td_user.id).count() == 1
        assert _undo(signed_in, token).status_code == 400

    def test_undo_restores_label_and_verification_of_all_removed_since(
        self, signed_in, db, td_user, mock_send_email
    ):
        add_email(db, td_user, "td@work.com")
        add_email(db, td_user, "unproven@work.com", verified=False)
        _row(td_user, "td@work.com").label = "work"
        db.commit()
        age_emails(db)
        tokens = []
        for email in ("td@work.com", "unproven@work.com"):
            signed_in.delete(f"/users/me/emails/{_row(td_user, email).id}/")
            tokens.append(_undo_token(mock_send_email))
        assert _undo(signed_in, tokens[0]).json() == {"restored": True}
        db.refresh(td_user)
        back = _row(td_user, "td@work.com")
        assert (back.label, back.verified_at is not None, back.is_primary) == ("work", True, False)
        assert _row(td_user, "unproven@work.com").verified_at is None

    @pytest.mark.parametrize("used", ["added", "primary"])
    def test_either_link_undoes_a_whole_takeover(
        self, signed_in, db, td_user, mock_send_email, used
    ):
        """An attacker adds two addresses, makes one the primary, and removes the owner's."""
        add_email(db, td_user, "td@school.edu")
        age_emails(db)
        _add(signed_in, "attacker@evil.com")
        links = {"added": _undo_token(mock_send_email)}
        _add(signed_in, "spare@evil.com")
        db.refresh(td_user)
        ids = {row.email: row.id for row in td_user.emails}
        signed_in.patch(f"/users/me/emails/{ids['attacker@evil.com']}/", json={"is_primary": True})
        links["primary"] = _undo_token(mock_send_email)
        for email in ("td@test.com", "td@school.edu"):
            signed_in.delete(f"/users/me/emails/{ids[email]}/")
        assert sent_emails(mock_send_email)[-1][0] == "attacker@evil.com"
        attackers = _undo_token(mock_send_email)

        preview = _preview(signed_in, links[used])
        assert preview["primary"] == "td@test.com"
        assert set(preview["removed"]) == {"attacker@evil.com", "spare@evil.com"}
        assert set(preview["put_back"]) == {"td@test.com", "td@school.edu"}

        assert _undo(signed_in, links[used]).json() == {"restored": True}
        db.refresh(td_user)
        assert td_user.email == "td@test.com"
        assert {row.email for row in td_user.emails} == {"td@test.com", "td@school.edu"}
        assert _undo(signed_in, attackers, "Attacker@123").status_code == 400

    def test_an_attackers_link_does_not_stop_the_owners(
        self, signed_in, db, td_user, mock_send_email
    ):
        _add(signed_in, "attacker@evil.com")
        db.refresh(td_user)
        ids = {row.email: row.id for row in td_user.emails}
        signed_in.patch(f"/users/me/emails/{ids['attacker@evil.com']}/", json={"is_primary": True})
        owners = _undo_token(mock_send_email)
        signed_in.delete(f"/users/me/emails/{ids['td@test.com']}/")
        assert _undo(signed_in, _undo_token(mock_send_email), "Attacker@123").status_code == 200

        assert _undo(signed_in, owners).json() == {"restored": True}
        db.refresh(td_user)
        assert [row.email for row in td_user.emails] == ["td@test.com"]

    def test_address_now_on_another_account_still_secures_this_one(
        self, signed_in, db, td_user, other_user, mock_send_email
    ):
        add_email(db, td_user, "td@gmail.com")
        signed_in.delete(f"/users/me/emails/{_row(td_user, 'td@gmail.com').id}/")
        token = _undo_token(mock_send_email)
        add_email(db, other_user, "td@gmail.com")

        assert _undo(signed_in, token).json() == {"restored": False}
        assert signed_in.get("/users/me/").status_code == 401
        assert login(signed_in, "td@test.com", VALID_PASSWORD).status_code == 200

    def test_expired_link_refused(self, signed_in, db, td_user, mock_send_email):
        _add(signed_in, "td@gmail.com")
        db.query(VerificationToken).update({"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
        db.commit()
        assert _undo(signed_in, _undo_token(mock_send_email)).status_code == 400
