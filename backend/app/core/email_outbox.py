"""The email outbox: every email NEXUS sends is a row in `email_outbox`, written in the caller's
transaction by `queue_email` and sent by the leader's drain. See docs/email-outbox.md.

Only the leader sends, so pacing at SES_MAX_SEND_RATE is account-wide. A claim leases its row
with FOR UPDATE SKIP LOCKED, so two leaders overlapping in a handover never send one row at once,
and a leader that dies mid-send leaves the row to be retried when the lease runs out. Delivery is
at least once: SES has no idempotency key, so a crash between SES accepting and the row being
marked sent sends it again.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parseaddr
from typing import Any, Literal

import psycopg
from botocore.exceptions import ClientError, NoCredentialsError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.auth import _hash_token
from app.core.config import get_settings
from app.core.email_suppression import blocking_suppression
from app.core.join_codes import is_join_code_expired
from app.core.tournament.audit import INVITE_EMAIL_SENT, MEMBER_INVITE_SENT, log_action
from app.core.user_emails import can_sign_in_with
from app.models.models import (
    Announcement,
    EmailCode,
    JoinCode,
    OutboxEmail,
    Tournament,
    TournamentMembership,
    User,
    VerificationToken,
)
from app.services import email_service
from app.services.email_service import Email

log = logging.getLogger(__name__)

CHANNEL = "email_outbox"
# Longer than one send can take: botocore's 4 attempts at 5 s to connect and 10 s to read, plus
# its backoff between them.
LEASE = timedelta(minutes=2)
# Notices and invites; a code or link stops at its own expiry.
LIFETIME = timedelta(days=3)
MAX_BACKOFF = timedelta(hours=1)
# How long the drain stops after SES refuses the whole account (quota, suspension, setup).
PAUSE = 15 * 60.0
# A due row older than this means the drain is stuck or paused.
STUCK = timedelta(minutes=10)
STUCK_CHECK = 5 * 60.0
# The admin Emails page says this when it is empty.
KEEP_FINISHED = timedelta(days=30)

_SUPPRESSED = {"bounce": "bounced", "complaint": "complained"}

ACCOUNT_PRIORITY = 0
INVITE_PRIORITY = 1

SessionScope = Callable[[], contextlib.AbstractContextManager[Session]]


def _default_session_scope() -> Session:
    from app.db.session import SessionLocal

    return SessionLocal()


def _db_now(db: Session) -> datetime:
    now = db.scalar(select(func.clock_timestamp()))
    assert now is not None
    return now


# ---------------------------------------------------------------------------
# Queuing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OutboxAudit:
    """The audit entry an invite or import email gets once it's sent or fails. The drain adds
    the outcome to `extra_data` (see `_audit_extra`)."""

    tournament_id: int
    actor_id: int
    action: str
    target_type: str
    target_id: int
    extra_data: dict[str, Any]


def _audit_extra(
    action: str, extra: dict[str, Any], to: str, status: str, message_id: str | None
) -> dict[str, Any]:
    if message_id is not None:
        # record_ses_event finds the entry by it when the email bounces or is reported.
        extra = {**extra, "message_id": message_id}
    if action == INVITE_EMAIL_SENT:
        return {**extra, "recipients": [{"email": to, "status": status}]}
    return {**extra, "status": status}


def _log_outcome(
    db: Session,
    tournament_id: int,
    actor_id: int | None,
    audit: dict[str, Any],
    to: str,
    status: Literal["sent", "failed"],
    message_id: str | None = None,
) -> None:
    log_action(
        db,
        tournament_id,
        actor_id,
        audit["action"],
        target_type=audit["target_type"],
        target_id=audit["target_id"],
        extra_data=_audit_extra(audit["action"], audit["extra_data"], to, status, message_id),
    )


def queue_email(
    db: Session,
    to: str,
    email: Email,
    *,
    email_code: EmailCode | None = None,
    link_token: str | None = None,
    audit: OutboxAudit | None = None,
    tournament_id: int | None = None,
    announcement: Announcement | None = None,
) -> bool:
    """Adds `email` to the outbox in the caller's transaction, which must commit for it to go out.
    Pass the code's challenge or the link's raw token so the email is dropped once that's dead,
    and `tournament_id` for NEXUS's own email about a tournament, which `audit` has already.
    Returns False when the address bounced (or complained, unless the email is about the
    account's security): the email is
    then recorded as skipped, and `audit`'s entry is written as failed straight away."""
    suppression = blocking_suppression(
        db, to, unsolicited=email_service.blocked_by_complaint(email.kind, email.unsolicited)
    )
    if suppression is not None:
        log.warning("Not emailing %s: the address %s", to, _SUPPRESSED[suppression.reason])
        if audit is not None:
            _log_outcome(db, audit.tournament_id, audit.actor_id, _audit_json(audit), to, "failed")

    expires_at: Any = func.clock_timestamp() + LIFETIME
    token_id = None
    if email_code is not None:
        expires_at = email_code.expires_at
        # A resent code replaces the one in any email still waiting.
        db.query(OutboxEmail).filter(
            OutboxEmail.email_code_id == email_code.id, OutboxEmail.status == "queued"
        ).update(
            {
                "status": "skipped",
                "last_error": "Replaced by a newer code",
                "finished_at": func.clock_timestamp(),
                "body_text": None,
                "body_html": None,
                "email_code_id": None,
            },
            synchronize_session=False,
        )
    if link_token is not None:
        token = (
            db.query(VerificationToken)
            .filter(VerificationToken.token_hash == _hash_token(link_token))
            .one()
        )
        token_id = token.id
        # An invitation's link outlives how long its email is worth sending late.
        if not email.unsolicited:
            expires_at = token.expires_at

    actor_id = None
    if audit is not None:
        actor_id = audit.actor_id
    elif announcement is not None:
        actor_id = announcement.sent_by_id

    subject, body_text, body_html = email_service.render(email)
    db.add(
        OutboxEmail(
            to_email=to,
            subject=subject,
            kind=email.kind,
            body_text=body_text if suppression is None else None,
            body_html=body_html if suppression is None else None,
            status="queued" if suppression is None else "skipped",
            finished_at=func.clock_timestamp() if suppression is not None else None,
            last_error=(
                f"The address had already {_SUPPRESSED[suppression.reason]}"
                if suppression is not None
                else None
            ),
            priority=INVITE_PRIORITY if email.unsolicited else ACCOUNT_PRIORITY,
            unsolicited=email.unsolicited,
            next_attempt_at=func.clock_timestamp(),
            expires_at=expires_at,
            email_code_id=(
                email_code.id if email_code is not None and suppression is None else None
            ),
            verification_token_id=token_id if suppression is None else None,
            tournament_id=audit.tournament_id if audit is not None else tournament_id,
            announcement_id=announcement.id if announcement is not None else None,
            actor_id=actor_id,
            audit=_audit_json(audit) if audit is not None else None,
        )
    )
    db.flush()
    if suppression is not None:
        return False
    db.execute(text("SELECT pg_notify(:channel, '')"), {"channel": CHANNEL})
    return True


def _audit_json(audit: OutboxAudit) -> dict[str, Any]:
    return {
        "action": audit.action,
        "target_type": audit.target_type,
        "target_id": audit.target_id,
        "extra_data": audit.extra_data,
    }


# ---------------------------------------------------------------------------
# Claiming and finishing. Each function is one transaction, run by the drain in a thread.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Claimed:
    id: int
    to: str
    subject: str
    body_text: str
    body_html: str
    attempts: int


def _finish(
    db: Session,
    row: OutboxEmail,
    status: Literal["sent", "failed", "skipped"],
    now: datetime,
    *,
    error: str | None = None,
    message_id: str | None = None,
) -> None:
    row.status = status
    row.finished_at = now
    row.last_error = error[:2000] if error else None
    row.ses_message_id = message_id
    row.body_text = row.body_html = None
    # Deleting a code or link deletes the rows on it, and this one has to outlive it.
    row.email_code_id = row.verification_token_id = None
    if status == "failed":
        log.warning("Email to %s failed for good: %s (%s)", row.to_email, row.subject, error)
    if row.audit is not None and row.tournament_id is not None:
        outcome: Literal["sent", "failed"] = "sent" if status == "sent" else "failed"
        _log_outcome(
            db, row.tournament_id, row.actor_id, row.audit, row.to_email, outcome, message_id
        )


def _dead(
    db: Session, row: OutboxEmail, now: datetime
) -> tuple[Literal["failed", "skipped"], str] | None:
    """Why a due row must not be sent, as (status, reason), or None to send it."""
    if row.expires_at <= now:
        return "failed", "Expired before it could be sent"
    suppression = blocking_suppression(
        db,
        row.to_email,
        unsolicited=email_service.blocked_by_complaint(row.kind, row.unsolicited),
    )
    if suppression is not None:
        return "skipped", f"The address {_SUPPRESSED[suppression.reason]} while the email waited"
    if row.unsolicited and row.tournament_id is not None:
        tournament = db.get(Tournament, row.tournament_id)
        if tournament is None or not tournament.is_verified:
            return "skipped", "The tournament stopped being verified before the email was sent"
    if row.email_code_id is not None:
        code = db.get(EmailCode, row.email_code_id)
        if code is None or code.consumed_at is not None or code.expires_at <= now:
            return "skipped", "The code was used or replaced before it was sent"
    if row.verification_token_id is not None:
        token = db.get(VerificationToken, row.verification_token_id)
        if token is None or token.used_at is not None or token.expires_at <= now:
            return "skipped", "The link was used or replaced before it was sent"
    if row.audit is not None and row.audit["target_type"] == "join_code":
        join_code = db.get(JoinCode, row.audit["target_id"])
        if join_code is None or not join_code.is_active or is_join_code_expired(join_code):
            return "skipped", "The invite was turned off before the email was sent"
    if row.audit is not None and row.audit["action"] == MEMBER_INVITE_SENT:
        membership = db.get(TournamentMembership, row.audit["target_id"])
        if membership is None or not membership.is_pending:
            return "skipped", "They were no longer pending when the email was due"
        person, account = membership.member_user, membership.user
        entered = person is not None and (person.email or "").lower() == row.to_email.lower()
        # An import can match someone by another of their addresses, which replaces the entered
        # one without inviting them again.
        if not entered and (account is None or not can_sign_in_with(account, row.to_email)):
            return "skipped", "Their email changed before the invitation was sent"
    return None


def claim_next(db: Session) -> Claimed | None:
    """Leases the next due email, lowest priority first, and commits. Due rows that mustn't be
    sent any more are finished on the way."""
    while True:
        now = _db_now(db)
        row = (
            db.query(OutboxEmail)
            .filter(OutboxEmail.status == "queued", OutboxEmail.next_attempt_at <= now)
            .order_by(OutboxEmail.priority, OutboxEmail.next_attempt_at, OutboxEmail.id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .first()
        )
        if row is None:
            db.rollback()
            return None
        dead = _dead(db, row, now)
        if dead is not None:
            status, reason = dead
            _finish(db, row, status, now, error=reason)
            db.commit()
            continue
        assert row.body_text is not None and row.body_html is not None
        row.next_attempt_at = now + LEASE
        row.attempts += 1
        claimed = Claimed(
            row.id, row.to_email, row.subject, row.body_text, row.body_html, row.attempts
        )
        db.commit()
        return claimed


def _locked(db: Session, row_id: int) -> OutboxEmail | None:
    """The row, locked, if it's still queued: another leader may have finished it after this
    one's lease ran out."""
    return (
        db.query(OutboxEmail)
        .filter(OutboxEmail.id == row_id, OutboxEmail.status == "queued")
        .with_for_update()
        .populate_existing()
        .first()
    )


def mark_sent(db: Session, row_id: int, message_id: str | None) -> None:
    row = _locked(db, row_id)
    if row is not None:
        _finish(db, row, "sent", _db_now(db), message_id=message_id)
    db.commit()


def mark_failed(db: Session, row_id: int, error: str) -> None:
    row = _locked(db, row_id)
    if row is not None:
        _finish(db, row, "failed", _db_now(db), error=error)
    db.commit()


def backoff(attempts: int) -> timedelta:
    return min(timedelta(seconds=5 * 2**attempts), MAX_BACKOFF)


def retry_later(db: Session, row_id: int, error: str) -> None:
    """Backs the row off, or fails it if the next try would come after it expires."""
    row = _locked(db, row_id)
    if row is not None:
        now = _db_now(db)
        retry_at = now + backoff(row.attempts)
        if retry_at >= row.expires_at:
            _finish(db, row, "failed", now, error=error)
        else:
            row.next_attempt_at = retry_at
            row.last_error = error[:2000]
    db.commit()


def release(db: Session, row_id: int, error: str | None = None) -> None:
    """Makes a claimed row due again at once, as if it had never been claimed."""
    row = _locked(db, row_id)
    if row is not None:
        row.next_attempt_at = _db_now(db)
        row.attempts = max(row.attempts - 1, 0)
        if error is not None:
            row.last_error = error[:2000]
    db.commit()


def oldest_overdue(db: Session) -> tuple[int, datetime | None]:
    """How many queued emails have been due for longer than STUCK, and the longest-waiting one's
    due time."""
    count, oldest = db.execute(
        select(func.count(), func.min(OutboxEmail.next_attempt_at)).where(
            OutboxEmail.status == "queued",
            OutboxEmail.next_attempt_at <= func.clock_timestamp() - STUCK,
        )
    ).one()
    db.commit()
    return count, oldest


def erase_emails_to(db: Session, user: User) -> None:
    """Deletes every email to one of the user's addresses, sent or not. For under-13 accounts,
    whose details can't be kept. Doesn't commit."""
    db.query(OutboxEmail).filter(OutboxEmail.to_email.in_([e.email for e in user.emails])).delete(
        synchronize_session=False
    )


def purge_finished(db: Session) -> int:
    """Deletes sent, skipped, and failed emails after KEEP_FINISHED. Commits. Returns how many
    were deleted."""
    now = _db_now(db)
    deleted = (
        db.query(OutboxEmail)
        .filter(OutboxEmail.status != "queued", OutboxEmail.finished_at < now - KEEP_FINISHED)
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted


# ---------------------------------------------------------------------------
# SES errors
# ---------------------------------------------------------------------------

# Errors that would refuse every email, not just this one: the drain pauses instead of burning
# every row's retries. A 401 or 403 is a credential or permission error (SES v2's common errors).
# SES documents an exhausted daily quota and an unverified address only by their messages: the
# quota on the same throttling error as the per-second rate, which is retried.
_ACCOUNT_ERRORS = {
    "AccountSuspendedException",
    "SendingPausedException",
    "MailFromDomainNotVerifiedException",
    # Only the configuration set names a resource that could be missing.
    "NotFoundException",
}
_REJECTED = {"MessageRejected", "BadRequestException"}

type ErrorKind = Literal["account", "rejected", "transient"]


def classify(exc: Exception) -> ErrorKind:
    """account: pause the drain. rejected: this email can never go out. transient: retry it."""
    if isinstance(exc, NoCredentialsError):
        return "account"
    if not isinstance(exc, ClientError):
        return "transient"
    error = exc.response.get("Error", {})
    code = error.get("Code", "")
    message = error.get("Message", "").lower()
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if code in _ACCOUNT_ERRORS or status in (401, 403) or "daily message quota" in message:
        return "account"
    # "Email address is not verified. The following identities failed the check ...": the sender
    # fails every email; a recipient (in the sandbox) only this one.
    sender = parseaddr(get_settings().email_from_address)[1].lower()
    if "not verified" in message and sender and sender in message:
        return "account"
    if code in _REJECTED:
        return "rejected"
    return "transient"


def _describe(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        return f"{error.get('Code', 'ClientError')}: {error.get('Message', '')}"
    return str(exc) or type(exc).__name__


# ---------------------------------------------------------------------------
# The drain
# ---------------------------------------------------------------------------


class EmailDrain:
    """The leader's sender. It wakes on the `email_outbox` notification `queue_email` sends, or
    every `wait` seconds, and sends what's due one email at a time, `interval` seconds apart."""

    def __init__(
        self,
        dsn: str | None = None,
        *,
        wait: float = 5.0,
        interval: float | None = None,
        session_scope: SessionScope = _default_session_scope,
    ) -> None:
        self._dsn = dsn
        self._wait = wait
        self._interval = interval if interval is not None else 1 / get_settings().ses_max_send_rate
        self._scope = session_scope
        self._next_send = 0.0
        self.paused_until = 0.0
        self._next_stuck_check = 0.0

    async def _in_db[T](self, fn: Callable[[Session], T]) -> T:
        def run() -> T:
            with self._scope() as db:
                return fn(db)

        return await asyncio.to_thread(run)

    async def run(self) -> None:
        assert self._dsn is not None
        conn: psycopg.Connection | None = None
        try:
            while True:
                try:
                    if conn is None:
                        conn = await asyncio.to_thread(self._listen)
                    await asyncio.to_thread(self._receive, conn)
                except psycopg.Error:
                    log.exception("Lost the %s listener connection; reconnecting", CHANNEL)
                    if conn is not None:
                        await asyncio.to_thread(conn.close)
                    conn = None
                    await asyncio.sleep(5)
                    continue
                try:
                    await self._check_stuck()
                    await self.send_due()
                except Exception:
                    # Most likely the database; a claimed row's lease runs out and it's retried.
                    log.exception("The email drain failed")
        finally:
            if conn is not None:
                await asyncio.to_thread(conn.close)

    async def send_due(self) -> None:
        """Sends due emails until none is left or SES refuses the account."""
        while time.monotonic() >= self.paused_until:
            delay = self._next_send - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            claimed = await self._in_db(claim_next)
            if claimed is None:
                return
            self._next_send = time.monotonic() + self._interval
            await self._send(claimed)

    async def _send(self, claimed: Claimed) -> None:
        try:
            message_id = await email_service._send(
                claimed.to, claimed.subject, claimed.body_text, claimed.body_html
            )
        except asyncio.CancelledError:
            # The leader is stopping, likely for a deploy: hand the row straight to the next one
            # rather than make it wait out the lease. If SES got it, it goes out twice.
            await self._in_db(lambda db: release(db, claimed.id))
            raise
        except Exception as exc:
            error = _describe(exc)
            kind = classify(exc)
            if kind == "account":
                log.error(
                    "SES refused the account (%s); pausing email for %d minutes", error, PAUSE // 60
                )
                self.paused_until = time.monotonic() + PAUSE
                await self._in_db(lambda db: release(db, claimed.id, error))
            elif kind == "rejected":
                await self._in_db(lambda db: mark_failed(db, claimed.id, error))
            else:
                log.warning("Email to %s failed, will retry: %s", claimed.to, error)
                await self._in_db(lambda db: retry_later(db, claimed.id, error))
            return
        await self._in_db(lambda db: mark_sent(db, claimed.id, message_id))

    async def _check_stuck(self) -> None:
        if time.monotonic() < self._next_stuck_check:
            return
        self._next_stuck_check = time.monotonic() + STUCK_CHECK
        count, oldest = await self._in_db(oldest_overdue)
        if count:
            log.error("%d queued emails are overdue, the oldest since %s", count, oldest)

    def _listen(self) -> psycopg.Connection:
        assert self._dsn is not None
        # Keepalives notice a connection dropped without an error, which LISTEN alone never would.
        conn = psycopg.connect(
            self._dsn,
            autocommit=True,
            connect_timeout=10,
            application_name="nexus-email-outbox",
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
        )
        conn.execute(f"LISTEN {CHANNEL}")
        return conn

    def _receive(self, conn: psycopg.Connection) -> None:
        # stop_after returns as soon as one arrives; without it this waits out the whole timeout.
        for _ in conn.notifies(timeout=self._wait, stop_after=1):
            pass
