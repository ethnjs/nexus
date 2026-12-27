import secrets
from datetime import timedelta
from typing import Literal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth import TOKEN_TTL, _hash_token
from app.core.config import get_settings
from app.core.email_codes import STEP_UP_WINDOW
from app.core.email_outbox import OutboxAudit, queue_email
from app.core.tournament import tournament_display_name
from app.core.tournament.audit import MEMBER_INVITE_SENT
from app.models.models import (
    AuditLogEntry,
    OutboxEmail,
    Tournament,
    TournamentMembership,
    UserSession,
    VerificationToken,
    utcnow,
)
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


def _create_invitation_link(db: Session, tournament_id: int, membership_id: int, email: str) -> str:
    """Adds the link for a pending member's invitation in the caller's transaction, turning off
    any sent before it, and returns its raw token."""
    user_id = (
        db.query(TournamentMembership.user_id)
        .filter(TournamentMembership.id == membership_id)
        .scalar()
    )
    db.query(VerificationToken).filter(
        VerificationToken.user_id == user_id,
        VerificationToken.tournament_id == tournament_id,
        VerificationToken.purpose == "invitation",
        VerificationToken.used_at.is_(None),
    ).update({"used_at": utcnow()}, synchronize_session=False)
    raw_token = secrets.token_urlsafe(32)
    db.add(
        VerificationToken(
            user_id=user_id,
            token_hash=_hash_token(raw_token),
            purpose="invitation",
            new_email=email.lower(),
            tournament_id=tournament_id,
            expires_at=utcnow() + TOKEN_TTL["invitation"],
        )
    )
    db.flush()
    return raw_token


def find_invitation(db: Session, raw_token: str, *, lock: bool = False) -> VerificationToken | None:
    """The link with this token, even one that's expired or was replaced (see `adds_address`), or
    None once the account it was sent to isn't in the tournament."""
    query = (
        db.query(VerificationToken)
        .join(
            TournamentMembership,
            (TournamentMembership.user_id == VerificationToken.user_id)
            & (TournamentMembership.tournament_id == VerificationToken.tournament_id),
        )
        .filter(
            VerificationToken.token_hash == _hash_token(raw_token),
            VerificationToken.purpose == "invitation",
        )
    )
    if lock:
        query = query.populate_existing().with_for_update(of=VerificationToken)
    return query.first()


def is_claimed(invitation: VerificationToken) -> bool:
    """Whether the invited address is on an account someone uses."""
    return invitation.user.status != "invited"


def adds_address(invitation: VerificationToken) -> bool:
    """Whether the link can still put the invited address on another account, in place of a code
    sent there. Never once the address is on an account someone uses, so signing up uses it up;
    adding the address does too, since that deletes the invited account and its links."""
    return (
        invitation.used_at is None
        and invitation.expires_at > utcnow()
        and not is_claimed(invitation)
        and invitation.user.email == invitation.new_email
    )


def approved_by_sign_in(session: UserSession, invitation: VerificationToken) -> bool:
    """Whether the session just signed in from this link with a code sent to the primary address,
    the one time a sign-in code counts for a sensitive action."""
    if not get_settings().login_codes_required:
        return True
    return session.invitation_id == invitation.id and session.created_at > utcnow() - STEP_UP_WINDOW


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
    token = _create_invitation_link(db, tournament.id, membership_id, email)
    message = invitation_email(email, tournament_display_name(tournament), redirect, kind, token)
    queued = queue_email(db, email, message, link_token=token, audit=audit)
    return "queued" if queued else "undeliverable"
