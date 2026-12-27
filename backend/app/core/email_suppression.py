import logging
from typing import Any, Literal

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.tournament.audit import INVITE_EMAIL_SENT, MEMBER_INVITE_SENT
from app.models.models import AuditLogEntry, EmailSuppression, OutboxEmail, UserEmail

logger = logging.getLogger(__name__)


def find_suppression(db: Session, email: str) -> EmailSuppression | None:
    return db.query(EmailSuppression).filter(EmailSuppression.email == email.lower()).first()


def blocking_suppression(
    db: Session, email: str, *, unsolicited: bool = False
) -> EmailSuppression | None:
    """The suppression that stops an email to `email`, or None. A complaint blocks only email the
    recipient didn't ask for, since codes and resets are requested moments before they're sent."""
    suppression = find_suppression(db, email)
    if suppression is not None and (suppression.reason == "bounce" or unsolicited):
        return suppression
    return None


def suppressed_emails(db: Session, emails: list[str]) -> set[str]:
    """Which of `emails`, lowercased, unsolicited email can't go to."""
    wanted = {email.lower() for email in emails}
    rows = db.query(EmailSuppression.email).filter(EmailSuppression.email.in_(wanted))
    return {email for (email,) in rows}


def _recipients(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["emailAddress"].lower() for entry in entries if entry.get("emailAddress")]


def _note_report(
    db: Session, message_id: str | None, report: Literal["bounce", "complaint"]
) -> None:
    """Notes the report on the outbox row of the email it's about, and on its audit entry if a
    tournament sent it."""
    if message_id is None:
        return
    # A bounce outranks a complaint, as on the suppression.
    emails = db.query(OutboxEmail).filter(OutboxEmail.ses_message_id == message_id)
    for email in emails:
        if report == "bounce" or email.report is None:
            email.report = report
    entries = db.query(AuditLogEntry).filter(
        AuditLogEntry.action.in_((INVITE_EMAIL_SENT, MEMBER_INVITE_SENT)),
        AuditLogEntry.extra_data["message_id"].as_string() == message_id,
    )
    for entry in entries:
        extra = entry.extra_data or {}
        if report == "bounce" or "report" not in extra:
            entry.extra_data = {**extra, "report": report}


def record_ses_event(db: Session, event: dict[str, Any]) -> None:
    """Records the permanent bounces and complaints in an SES event, on the addresses, the
    outbox row, and the audit entry of a tournament email, and commits.

    Accepts both configuration set events (eventType) and identity notifications
    (notificationType). Transient bounces are ignored, since SES retries those itself.
    """
    event_type = event.get("eventType") or event.get("notificationType")
    message_id = event.get("mail", {}).get("messageId")

    if event_type == "Bounce":
        bounce = event.get("bounce", {})
        if bounce.get("bounceType") != "Permanent":
            return
        emails = _recipients(bounce.get("bouncedRecipients", []))
        for email in emails:
            row = {
                "email": email,
                "reason": "bounce",
                "detail": bounce.get("bounceSubType"),
                "ses_message_id": message_id,
            }
            # A bounce outranks an earlier complaint: the address can't receive anything.
            db.execute(
                insert(EmailSuppression)
                .values(**row)
                .on_conflict_do_update(index_elements=["email"], set_=row)
            )
        if emails:
            db.query(UserEmail).filter(UserEmail.email.in_(emails)).update(
                {"verified_at": None}, synchronize_session=False
            )
        _note_report(db, message_id, "bounce")
        logger.warning("SES permanent bounce, suppressing %s", ", ".join(emails))
    elif event_type == "Complaint":
        complaint = event.get("complaint", {})
        emails = _recipients(complaint.get("complainedRecipients", []))
        for email in emails:
            db.execute(
                insert(EmailSuppression)
                .values(
                    email=email,
                    reason="complaint",
                    detail=complaint.get("complaintFeedbackType"),
                    ses_message_id=message_id,
                )
                .on_conflict_do_nothing(index_elements=["email"])
            )
        _note_report(db, message_id, "complaint")
        logger.warning("SES complaint, suppressing unrequested email to %s", ", ".join(emails))
    else:
        return

    db.commit()
