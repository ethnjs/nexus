"""The outbox's queue, claims, and drain (app/core/email_outbox.py). Routes' use of it is tested
through the API; these cover the failure modes no route can reach."""

import asyncio
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import func, text

from app.core import email_outbox
from app.core.auth import create_verification_token
from app.core.config import get_settings
from app.core.email_codes import start_challenge
from app.core.email_outbox import (
    EmailDrain,
    OutboxAudit,
    claim_next,
    mark_sent,
    oldest_overdue,
    purge_finished,
    queue_email,
)
from app.core.tournament.audit import INVITE_EMAIL_SENT
from app.models.models import AuditLogEntry, EmailSuppression, JoinCode, OutboxEmail
from app.services.email_service import (
    invite_email,
    password_changed_notice,
    password_reset_email,
    sign_in_code_email,
    tournament_verified,
)
from tests.conftest import deliver_emails


def _rows(db) -> list[OutboxEmail]:
    db.expire_all()
    return db.query(OutboxEmail).order_by(OutboxEmail.id).all()


def _age(db, column: str, by: timedelta, row_id: int | None = None) -> None:
    """Moves a timestamp column back by `by`, as if that much time had passed."""
    where = "WHERE id = :id" if row_id is not None else ""
    db.execute(
        text(f"UPDATE email_outbox SET {column} = {column} - :by {where}"),
        {"by": by, "id": row_id},
    )
    db.commit()


def _drain(db, interval: float = 0) -> EmailDrain:
    return EmailDrain(interval=interval, session_scope=lambda: nullcontext(db))


def _ses_error(code: str, message: str = "test", status: int = 400) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "SendEmail",
    )


def _invite(db, tournament, actor) -> tuple[JoinCode, OutboxAudit]:
    join_code = JoinCode(
        tournament_id=tournament.id, code="OUTBOX01", label="Join code", created_by=actor.id
    )
    db.add(join_code)
    db.flush()
    audit = OutboxAudit(
        tournament_id=tournament.id,
        actor_id=actor.id,
        action=INVITE_EMAIL_SENT,
        target_type="join_code",
        target_id=join_code.id,
        extra_data={"join_code": join_code.code, "label": join_code.label},
    )
    return join_code, audit


def _invite_statuses(db) -> list[str]:
    return [
        e.extra_data["recipients"][0]["status"]
        for e in db.query(AuditLogEntry).filter_by(action=INVITE_EMAIL_SENT).order_by("id")
    ]


def test_rolled_back_request_queues_nothing(db, mock_send_email):
    queue_email(db, "a@example.com", password_changed_notice())
    db.rollback()

    deliver_emails(db)

    assert _rows(db) == []
    mock_send_email.assert_not_called()


def test_sent_row_drops_its_body_and_keeps_the_message_id(db, mock_send_email):
    mock_send_email.return_value = "ses-id-1"
    queue_email(db, "a@example.com", password_reset_email("tok"))
    db.commit()

    deliver_emails(db)

    (row,) = _rows(db)
    assert (row.status, row.ses_message_id, row.attempts) == ("sent", "ses-id-1", 1)
    assert row.body_text is None and row.body_html is None
    assert row.finished_at is not None
    to, subject, body_text, _ = mock_send_email.call_args.args
    assert (to, subject) == ("a@example.com", "Reset your password on NEXUS")
    assert "token=tok" in body_text


def test_account_email_jumps_ahead_of_queued_invites(db, td_user, td_tournament, mock_send_email):
    _, audit = _invite(db, td_tournament, td_user)
    email = invite_email("Test Invitational", "https://nexus.example/join", [])
    for i in range(3):
        queue_email(db, f"v{i}@example.com", email, audit=audit)
    queue_email(db, "td@test.com", password_changed_notice())
    db.commit()

    deliver_emails(db)

    sent_to = [call.args[0] for call in mock_send_email.call_args_list]
    assert sent_to == ["td@test.com", "v0@example.com", "v1@example.com", "v2@example.com"]


def test_sends_are_spaced_by_the_rate(db, mock_send_email):
    sent_at = []
    mock_send_email.side_effect = lambda *args: sent_at.append(time.monotonic())
    for i in range(3):
        queue_email(db, f"v{i}@example.com", password_changed_notice())
    db.commit()

    asyncio.run(_drain(db, interval=0.1).send_due())

    gaps = [later - earlier for earlier, later in zip(sent_at, sent_at[1:], strict=False)]
    assert len(gaps) == 2
    assert all(gap >= 0.08 for gap in gaps), gaps


def test_lease_keeps_a_claimed_row_from_a_second_leader_until_it_runs_out(db, mock_send_email):
    queue_email(db, "a@example.com", password_changed_notice())
    db.commit()

    # One leader claims it, then dies before marking it sent.
    first = claim_next(db)
    assert first is not None
    assert claim_next(db) is None

    _age(db, "next_attempt_at", email_outbox.LEASE + timedelta(seconds=1))
    second = claim_next(db)

    assert second is not None and second.id == first.id
    assert second.attempts == 2


def test_finishing_a_row_another_leader_finished_writes_nothing(
    db, td_user, td_tournament, mock_send_email
):
    _, audit = _invite(db, td_tournament, td_user)
    queue_email(db, "a@example.com", invite_email("T", "https://x", []), audit=audit)
    db.commit()
    claimed = claim_next(db)
    assert claimed is not None

    mark_sent(db, claimed.id, "first")
    mark_sent(db, claimed.id, "second")

    assert _rows(db)[0].ses_message_id == "first"
    assert _invite_statuses(db) == ["sent"]


def test_transient_failure_backs_off_then_fails_at_expiry(
    db, td_user, td_tournament, mock_send_email
):
    _, audit = _invite(db, td_tournament, td_user)
    queue_email(db, "a@example.com", invite_email("T", "https://x", []), audit=audit)
    db.commit()
    mock_send_email.side_effect = _ses_error("TooManyRequestsException", "Maximum sending rate")

    deliver_emails(db)

    (row,) = _rows(db)
    assert row.status == "queued"
    assert row.last_error == "TooManyRequestsException: Maximum sending rate"
    retry_in = row.next_attempt_at - datetime.now(UTC)
    assert timedelta(seconds=5) < retry_in <= email_outbox.backoff(1)
    assert _invite_statuses(db) == []

    # Its next try would come after it expires, so it fails for good.
    _age(db, "expires_at", email_outbox.LIFETIME - timedelta(seconds=5))
    _age(db, "next_attempt_at", timedelta(minutes=1))
    deliver_emails(db)

    (row,) = _rows(db)
    assert row.status == "failed" and row.body_html is None
    assert _invite_statuses(db) == ["failed"]


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        _ses_error("ThrottlingException", "Maximum sending rate exceeded."),
        # A resource-count limit, not a sending quota.
        _ses_error("LimitExceededException"),
    ],
)
def test_transient_errors_are_retried(db, mock_send_email, error):
    queue_email(db, "a@example.com", password_changed_notice())
    db.commit()
    mock_send_email.side_effect = error

    deliver_emails(db)

    assert _rows(db)[0].status == "queued"


@pytest.mark.parametrize(
    "error",
    [
        _ses_error(
            "MessageRejected",
            "Email address is not verified. The following identities failed the check in"
            " region US-WEST-2: a@example.com",
        ),
        _ses_error("BadRequestException"),
    ],
)
def test_rejected_email_fails_at_once(db, mock_send_email, error):
    queue_email(db, "a@example.com", password_changed_notice())
    queue_email(db, "b@example.com", password_changed_notice())
    db.commit()
    mock_send_email.side_effect = [error, None]

    deliver_emails(db)

    first, second = _rows(db)
    assert first.status == "failed" and first.last_error is not None
    assert second.status == "sent"


# Read from settings, since a developer's .env may set its own.
_SENDER = parseaddr(get_settings().email_from_address)[1]


@pytest.mark.parametrize(
    "error",
    [
        _ses_error("ThrottlingException", "Daily message quota exceeded"),
        _ses_error("TooManyRequestsException", "Daily message quota exceeded."),
        _ses_error("AccountSuspendedException"),
        _ses_error("SendingPausedException"),
        _ses_error("NotFoundException", status=404),
        # Credential and permission errors, whatever their code.
        _ses_error("AccessDeniedException", status=403),
        _ses_error("SignatureDoesNotMatch", status=403),
        # The sender address, under whichever code SES gives it.
        _ses_error(
            "MessageRejected",
            "Email address is not verified. The following identities failed the check in"
            f" region US-WEST-2: {_SENDER}",
        ),
        _ses_error(
            "BadRequestException",
            "Email address is not verified. The following identities failed the check in"
            f" region US-WEST-2: {_SENDER}, a@example.com",
        ),
    ],
)
def test_account_wide_refusal_pauses_the_drain_and_keeps_the_row(db, mock_send_email, error):
    queue_email(db, "a@example.com", password_changed_notice())
    queue_email(db, "b@example.com", password_changed_notice())
    db.commit()
    mock_send_email.side_effect = error
    drain = _drain(db)

    asyncio.run(drain.send_due())

    assert mock_send_email.call_count == 1
    assert drain.paused_until > time.monotonic() + email_outbox.PAUSE - 60
    first, _ = _rows(db)
    # Released untouched, so it goes first once the pause ends.
    assert (first.status, first.attempts) == ("queued", 0)
    assert first.next_attempt_at <= datetime.now(UTC)

    asyncio.run(drain.send_due())
    assert mock_send_email.call_count == 1


def test_cancelled_send_hands_the_row_back(db, mock_send_email):
    queue_email(db, "a@example.com", password_changed_notice())
    db.commit()

    async def cancel_mid_send(*args):
        raise asyncio.CancelledError

    mock_send_email.side_effect = cancel_mid_send

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_drain(db).send_due())

    (row,) = _rows(db)
    assert row.status == "queued" and row.next_attempt_at <= datetime.now(UTC)


@pytest.mark.parametrize(
    ("reason", "unsolicited", "sent"),
    [("bounce", False, False), ("complaint", False, True), ("complaint", True, False)],
)
def test_address_suppressed_while_queued(
    db, td_user, td_tournament, mock_send_email, reason, unsolicited, sent
):
    _, audit = _invite(db, td_tournament, td_user)
    if unsolicited:
        queue_email(db, "A@Example.com", invite_email("T", "https://x", []), audit=audit)
    else:
        queue_email(db, "A@Example.com", password_changed_notice())
    db.add(EmailSuppression(email="a@example.com", reason=reason))
    db.commit()

    deliver_emails(db)

    assert mock_send_email.called is sent
    (row,) = _rows(db)
    assert row.status == ("sent" if sent else "skipped")
    if not sent:
        verb = {"bounce": "bounced", "complaint": "complained"}[reason]
        assert row.last_error == f"The address {verb} while the email waited"
    if unsolicited:
        assert _invite_statuses(db) == ["failed"]


def test_suppressed_address_is_recorded_but_not_queued(db, td_user, td_tournament):
    _, audit = _invite(db, td_tournament, td_user)
    db.add(EmailSuppression(email="a@example.com", reason="complaint"))
    db.flush()

    queued_notice = queue_email(db, "a@example.com", password_changed_notice())
    queued_invite = queue_email(db, "a@example.com", invite_email("T", "u", []), audit=audit)

    assert (queued_notice, queued_invite) == (True, False)
    notice, invite = _rows(db)
    assert (notice.status, invite.status) == ("queued", "skipped")
    assert invite.last_error == "The address had already complained"
    assert invite.body_text is None and invite.body_html is None
    # Without it, the row would never be purged.
    assert invite.finished_at is not None
    assert _invite_statuses(db) == ["failed"]


def test_complaint_blocks_notices_about_a_tournament(db, td_tournament, mock_send_email):
    email = tournament_verified("T", td_tournament.id)
    queue_email(db, "a@example.com", email, tournament_id=td_tournament.id)
    db.add(EmailSuppression(email="a@example.com", reason="complaint"))
    db.flush()

    assert queue_email(db, "a@example.com", email, tournament_id=td_tournament.id) is False
    db.commit()
    deliver_emails(db)

    assert not mock_send_email.called
    assert [row.status for row in _rows(db)] == ["skipped", "skipped"]


def test_code_used_or_resent_before_sending_is_dropped(db, td_user, mock_send_email):
    _, code, challenge = start_challenge(db, "sign_in", user=td_user, email=td_user.email)
    queue_email(db, td_user.email, sign_in_code_email(code), email_code=challenge)
    # A resend's newer code replaces it.
    queue_email(db, td_user.email, sign_in_code_email("999999"), email_code=challenge)
    db.commit()
    replaced, newer = _rows(db)
    assert (replaced.status, replaced.body_text) == ("skipped", None)

    challenge.consumed_at = datetime.now(UTC)
    db.commit()
    deliver_emails(db)

    mock_send_email.assert_not_called()
    assert _rows(db)[1].status == "skipped"

    # Deleting the user deletes the challenge, and only an email still waiting goes with it.
    _, code, waiting = start_challenge(db, "sign_in", user=td_user, email=td_user.email)
    queue_email(db, td_user.email, sign_in_code_email(code), email_code=waiting)
    db.commit()
    db.delete(td_user)
    db.commit()
    assert [row.status for row in _rows(db)] == ["skipped", "skipped"]


def test_code_expires_with_its_challenge(db, td_user, mock_send_email):
    _, code, challenge = start_challenge(db, "sign_in", user=td_user, email=td_user.email)
    queue_email(db, td_user.email, sign_in_code_email(code), email_code=challenge)
    db.commit()
    assert _rows(db)[0].expires_at == challenge.expires_at

    _age(db, "expires_at", timedelta(minutes=11))
    deliver_emails(db)

    mock_send_email.assert_not_called()
    assert _rows(db)[0].status == "failed"


def test_link_reissued_before_sending_is_dropped(db, td_user, mock_send_email):
    token = create_verification_token(db, td_user.id, "password_reset")
    queue_email(db, td_user.email, password_reset_email(token), link_token=token)
    db.commit()
    db.execute(text("UPDATE verification_tokens SET used_at = now()"))
    db.commit()

    deliver_emails(db)

    mock_send_email.assert_not_called()
    assert _rows(db)[0].status == "skipped"


def test_invite_turned_off_before_sending_is_dropped(db, td_user, td_tournament, mock_send_email):
    join_code, audit = _invite(db, td_tournament, td_user)
    queue_email(db, "a@example.com", invite_email("T", "https://x", []), audit=audit)
    join_code.is_active = False
    db.commit()

    deliver_emails(db)

    mock_send_email.assert_not_called()
    assert _invite_statuses(db) == ["failed"]


def test_overdue_rows_are_counted(db):
    queue_email(db, "a@example.com", password_changed_notice())
    queue_email(db, "b@example.com", password_changed_notice())
    db.commit()
    assert oldest_overdue(db)[0] == 0

    first = _rows(db)[0]
    _age(db, "next_attempt_at", email_outbox.STUCK + timedelta(minutes=1), first.id)

    count, oldest = oldest_overdue(db)
    assert count == 1 and oldest is not None


def test_purge_keeps_queued_and_recent_rows(db):
    for to in ["sent-old", "sent-new", "skipped-old", "skipped-new", "failed-old", "queued-old"]:
        queue_email(db, f"{to}@example.com", password_changed_notice())
    db.commit()
    statuses = ["sent", "sent", "skipped", "skipped", "failed", "queued"]
    ages = [31, 29, 31, 29, 31, 40]
    for row, status, days in zip(_rows(db), statuses, ages, strict=True):
        row.status = status  # ty: ignore[invalid-assignment]
        row.finished_at = None if status == "queued" else func.clock_timestamp()
        row.created_at = datetime.now(UTC) - timedelta(days=days)
        db.commit()
        _age(db, "finished_at", timedelta(days=days), row.id)

    assert purge_finished(db) == 3

    assert [r.to_email.split("@")[0] for r in _rows(db)] == [
        "sent-new",
        "skipped-new",
        "queued-old",
    ]
