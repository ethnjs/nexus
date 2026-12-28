from datetime import UTC, datetime, timedelta

from app.core.auth import _hash_token
from app.core.email_codes import purge_expired
from app.core.email_outbox import queue_email
from app.models.models import EmailCode, OutboxEmail, VerificationToken
from app.services.email_service import password_changed_notice
from tests.conftest import deliver_emails


def test_purge_keeps_open_invitation_and_queued_rows(db, admin_user):
    now = datetime.now(UTC)
    expired, open_ = now - timedelta(minutes=1), now + timedelta(minutes=1)
    codes = {
        name: EmailCode(
            purpose="sign_up", email=f"{name}@example.com", code_hash=name, expires_at=expires_at
        )
        for name, expires_at in [("old", expired), ("open", open_), ("emailed", expired)]
    }
    links = {
        name: VerificationToken(
            user_id=admin_user.id,
            token_hash=_hash_token(name),
            purpose=purpose,
            expires_at=expires_at,
        )
        for name, purpose, expires_at in [
            ("old-undo", "email_change_revert", expired),
            ("open-undo", "email_change_revert", open_),
            ("emailed-undo", "email_change_revert", expired),
            ("old-reset", "password_reset", expired),
            ("old-invitation", "invitation", expired),
        ]
    }
    db.add_all([*codes.values(), *links.values()])
    db.flush()
    notice = password_changed_notice()
    queue_email(db, "a@example.com", notice, email_code=codes["emailed"])
    queue_email(db, "b@example.com", notice, link_token="emailed-undo")
    db.commit()

    assert purge_expired(db) == 3

    assert {hash_ for (hash_,) in db.query(EmailCode.code_hash)} == {"open", "emailed"}
    assert {hash_ for (hash_,) in db.query(VerificationToken.token_hash)} == {
        _hash_token(name) for name in ("open-undo", "emailed-undo", "old-invitation")
    }
    assert db.query(OutboxEmail).count() == 2


def test_purge_deletes_a_sent_code_or_link_and_keeps_its_email(db, admin_user):
    expires_at = datetime.now(UTC) + timedelta(minutes=10)
    code = EmailCode(
        purpose="sign_up", email="a@example.com", code_hash="sent", expires_at=expires_at
    )
    link = VerificationToken(
        user_id=admin_user.id,
        token_hash=_hash_token("sent"),
        purpose="password_reset",
        expires_at=expires_at,
    )
    db.add_all([code, link])
    db.flush()
    queue_email(db, "a@example.com", password_changed_notice(), email_code=code)
    queue_email(db, "b@example.com", password_changed_notice(), link_token="sent")
    db.commit()
    deliver_emails(db)
    code.expires_at = link.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()

    assert purge_expired(db) == 2

    assert [status for (status,) in db.query(OutboxEmail.status)] == ["sent", "sent"]
