from typing import Literal

from sqlalchemy.orm import Session

from app.core.email_outbox import OutboxAudit, queue_email
from app.core.tournament import tournament_display_name
from app.core.tournament.audit import MEMBER_INVITE_SENT
from app.models.models import Tournament
from app.services.email_service import InvitationKind, invitation_email

# What sent the invitation: an import, the members table, or switching a guest to pending.
type InviteSource = Literal["import", "members", "switch"]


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
) -> bool:
    """Queues a pending member's invitation in the caller's transaction, with the
    `member_invite_sent` entry it gets once it's sent or fails. `form` is the importing form's
    (id, name). Returns False when the address can't be emailed (see `queue_email`)."""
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
    return queue_email(db, email, message, audit=audit)
