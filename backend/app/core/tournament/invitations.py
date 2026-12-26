from datetime import timedelta
from typing import Literal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.email_outbox import OutboxAudit, queue_email
from app.core.tournament import tournament_display_name
from app.core.tournament.audit import MEMBER_INVITE_SENT
from app.models.models import AuditLogEntry, OutboxEmail, Tournament, utcnow
from app.schemas.tournament.membership import InviteResult
from app.services.email_service import InvitationKind, invitation_email

# What sent the invitation: an import, the members table, or switching a guest to pending.
type InviteSource = Literal["import", "members", "switch"]

COOLDOWN = timedelta(hours=24)


def already_invited(
    db: Session, tournament_id: int, emails: list[str], within: timedelta | None = None
) -> set[str]:
    """Which of `emails`, lowercased, were sent an invitation to the tournament (in the last
    `within`, if given) or have one queued. A failed one doesn't count."""
    wanted = {email.lower() for email in emails}
    logged_email = func.lower(AuditLogEntry.extra_data["email"].as_string())
    sent = db.query(logged_email).filter(
        AuditLogEntry.tournament_id == tournament_id,
        AuditLogEntry.action == MEMBER_INVITE_SENT,
        AuditLogEntry.extra_data["status"].as_string() == "sent",
        logged_email.in_(wanted),
    )
    if within is not None:
        sent = sent.filter(AuditLogEntry.created_at > utcnow() - within)
    queued_email = func.lower(OutboxEmail.to_email)
    queued = db.query(queued_email).filter(
        OutboxEmail.tournament_id == tournament_id,
        OutboxEmail.status == "queued",
        OutboxEmail.audit["action"].as_string() == MEMBER_INVITE_SENT,
        queued_email.in_(wanted),
    )
    # The queue is read first, or an email sent between the two reads would be in neither.
    return {email for (email,) in [*queued, *sent]}


def recently_invited(db: Session, tournament_id: int, email: str) -> bool:
    """Whether staff must wait before inviting `email` again. Only for a repeat of the same
    invitation: adding someone, or making a guest pending, always emails them."""
    return bool(already_invited(db, tournament_id, [email], COOLDOWN))


def queue_invitation(
    db: Session,
    tournament: Tournament,
    actor_id: int,
    membership_id: int,
    *,
    email: str,
    name: str,
    kind: InvitationKind,
    source: InviteSource,
    form: tuple[str, str] | None = None,
) -> InviteResult:
    """Queues a pending member's invitation in the caller's transaction, with the
    `member_invite_sent` entry it gets once it's sent or fails. `form` is the importing form's
    (id, name)."""
    redirect = f"/dashboard/tournaments/{tournament.id}/overview"
    audit = OutboxAudit(
        tournament_id=tournament.id,
        actor_id=actor_id,
        action=MEMBER_INVITE_SENT,
        target_type="membership",
        target_id=membership_id,
        extra_data={
            "email": email,
            "name": name,
            "kind": kind,
            "source": source,
            **({"form_id": form[0], "form_name": form[1]} if form else {}),
        },
    )
    message = invitation_email(email, tournament_display_name(tournament), redirect, kind)
    return "queued" if queue_email(db, email, message, audit=audit) else "undeliverable"
