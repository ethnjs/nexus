"""The security log: sign-ins and changes to an account's sign-in details, by its owner or an
admin. See docs/security-log.md."""

from __future__ import annotations

from typing import Any, NamedTuple

from sqlalchemy.orm import Session

from app.models.models import User, UserAuditEntry, UserSession

ACCOUNT_CREATED = "account_created"
SESSION_CREATED = "session_created"
OTHER_SESSIONS_REVOKED = "other_sessions_revoked"
PASSWORD_SET = "password_set"
PASSWORD_CHANGED = "password_changed"
PASSWORD_RESET = "password_reset"
EMAIL_ADDED = "email_added"
EMAIL_VERIFIED = "email_verified"
EMAIL_REPLACED = "email_replaced"
EMAIL_REMOVED = "email_removed"
PRIMARY_EMAIL_CHANGED = "primary_email_changed"
GOOGLE_CONNECTED = "google_connected"
GOOGLE_DISCONNECTED = "google_disconnected"
DISCORD_CONNECTED = "discord_connected"
DISCORD_DISCONNECTED = "discord_disconnected"
CHANGE_UNDONE = "change_undone"
ACCOUNT_DEACTIVATED = "account_deactivated"
ACCOUNT_LOCKED = "account_locked"
ACCOUNT_DELETED = "account_deleted"
# Only admins do these.
ROLE_UPDATED = "role_updated"
STATUS_UPDATED = "status_updated"
SIGN_IN_CODE_ISSUED = "sign_in_code_issued"
PASSWORD_RESET_SENT = "password_reset_sent"
EMAIL_UNBLOCKED = "email_unblocked"


class RequestClient(NamedTuple):
    """Where a request came from."""

    ip_address: str | None = None
    user_agent: str | None = None


def full_name(user: User) -> str | None:
    return f"{user.first_name or ''} {user.last_name or ''}".strip() or None


def log_security_action(
    db: Session,
    user: User,
    action: str,
    *,
    client: RequestClient | None = None,
    session: UserSession | None = None,
    extra_data: dict[str, Any] | None = None,
) -> None:
    """Records something `user` did to their own account. Flushes without committing."""
    _add_entry(db, user, user, action, client or RequestClient(), session, extra_data)


def log_admin_action(
    db: Session,
    user: User,
    action: str,
    *,
    client: RequestClient,
    session: UserSession,
    extra_data: dict[str, Any] | None = None,
) -> None:
    """Records something the admin signed in to `session` did to `user`'s account. The user can
    read the entry, so its route leaves out who the admin is and their IP address and browser.
    Flushes without committing."""
    _add_entry(db, user, session.user, action, client, session, extra_data, by_admin=True)


def _add_entry(
    db: Session,
    user: User,
    actor: User,
    action: str,
    client: RequestClient,
    session: UserSession | None,
    extra_data: dict[str, Any] | None,
    *,
    by_admin: bool = False,
) -> None:
    db.add(
        UserAuditEntry(
            user_id=user.id,
            user_name=full_name(user),
            user_email=user.email,
            actor_id=actor.id,
            actor_name=full_name(actor),
            actor_email=actor.email,
            by_admin=by_admin,
            action=action,
            extra_data=extra_data,
            session_id=session.id if session is not None else None,
            ip_address=client.ip_address[:45] if client.ip_address else None,
            user_agent=client.user_agent[:255] if client.user_agent else None,
        )
    )
    # Nothing relates the two for the ORM, so a delete of `user` that follows could run first.
    db.flush()


def erase_security_log(db: Session, user: User) -> None:
    """Deletes the user's entries, which otherwise outlive the account. For under-13 accounts,
    whose details can't be kept. Doesn't commit."""
    db.query(UserAuditEntry).filter(UserAuditEntry.user_id == user.id).delete(
        synchronize_session=False
    )
