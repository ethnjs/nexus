"""An account's email addresses. See `UserEmail`."""

import re
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from app.core.auth import Undo
from app.models.models import (
    EmailCode,
    EmailLabel,
    OAuthIdentity,
    OAuthProvider,
    User,
    UserEmail,
    VerificationToken,
    utcnow,
)

MAX_EMAILS = 5

_SCHOOL_DOMAIN = re.compile(r"\.edu$|(^|\.)k12\.[a-z]{2}\.us$")
_PERSONAL_DOMAINS = frozenset(
    {
        "aol.com",
        "gmail.com",
        "googlemail.com",
        "hotmail.com",
        "icloud.com",
        "live.com",
        "mac.com",
        "me.com",
        "msn.com",
        "outlook.com",
        "proton.me",
        "protonmail.com",
        "yahoo.com",
    }
)


def clear_label(email: str) -> EmailLabel | None:
    """The label an address gets on its own, or None when its domain doesn't make it clear."""
    domain = email.lower().rpartition("@")[2]
    if _SCHOOL_DOMAIN.search(domain):
        return "school"
    return "personal" if domain in _PERSONAL_DOMAINS else None


def new_user(*, email: str, email_verified: bool = False, **columns: Any) -> User:
    """An unsaved account with `email` as its primary address. Every account is made here, since
    nothing in the database requires one to have a primary."""
    primary = UserEmail(
        email=email.lower(),
        label=clear_label(email),
        is_primary=True,
        verified_at=utcnow() if email_verified else None,
    )
    return User(emails=[primary], **columns)


# The addresses an account can be found by.
USABLE_EMAIL = or_(UserEmail.is_primary, UserEmail.verified_at.is_not(None))


def is_unclaimed(row: UserEmail) -> bool:
    """Whether `row` is on an account that an import or invitation made and nobody has signed up
    for yet. Proving the inbox lets another account take the address and the invitations."""
    return row.user.status == "invited"


def users_by_email(db: Session, email: str) -> Query[User]:
    """The account that can sign in with `email`, as a query that matches at most one: any of its
    verified addresses works, and its primary even while unverified."""
    return (
        db.query(User)
        .join(UserEmail, UserEmail.user_id == User.id)
        .filter(UserEmail.email == email.lower(), USABLE_EMAIL)
    )


def can_sign_in_with(user: User, email: str) -> bool:
    """The same rule as `users_by_email`, for an account already loaded."""
    return any(
        row.email == email.lower() and (row.is_primary or row.verified_at is not None)
        for row in user.emails
    )


def set_primary_email(user: User, email: str, *, verified: bool) -> None:
    primary = user.primary_email
    if primary.email != email.lower():
        primary.email = email.lower()
        primary.label = clear_label(email)
    primary.verified_at = utcnow() if verified else None


def mark_email_verified(user: User, email: str) -> None:
    """Records that `email`'s inbox was proven. Does nothing if the account no longer has it."""
    for row in user.emails:
        if row.email == email.lower() and row.verified_at is None:
            row.verified_at = utcnow()


def own_email(user: User, email_id: int) -> UserEmail:
    row = next((row for row in user.emails if row.id == email_id), None)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Email not found")
    return row


def lock_emails(db: Session, user: User) -> None:
    """Holds the account until the transaction ends and reloads its addresses, so two requests
    can't both change them."""
    db.refresh(user, with_for_update=True)


def make_primary(db: Session, user: User, row: UserEmail) -> None:
    old = user.primary_email
    if old is row:
        return
    old.is_primary = False
    # Flushed first, since the index refuses two primaries even mid-transaction.
    db.flush()
    row.is_primary = True
    db.flush()


def close_codes_and_links(db: Session, user: User, *, email: str | None = None) -> None:
    """Stops the user's open emailed codes and password reset links from working, or only those
    sent to `email`. Admin-issued codes and undo links stay open."""
    now = datetime.now(UTC)
    codes = db.query(EmailCode).filter(
        EmailCode.user_id == user.id,
        EmailCode.purpose != "admin_sign_in",
        EmailCode.consumed_at.is_(None),
    )
    links = db.query(VerificationToken).filter(
        VerificationToken.user_id == user.id,
        VerificationToken.purpose == "password_reset",
        VerificationToken.used_at.is_(None),
    )
    if email is not None:
        codes = codes.filter(EmailCode.email == email)
        links = links.filter(VerificationToken.new_email == email)
    codes.update({"consumed_at": now}, synchronize_session=False)
    links.update({"used_at": now}, synchronize_session=False)


def _ensure_email(
    db: Session, user: User, email: str, *, label: EmailLabel | None, verified: bool
) -> UserEmail | None:
    """The account's row for `email`, added back if it's gone. None when another account has it."""
    row = db.query(UserEmail).filter(UserEmail.email == email).first()
    if row is None:
        row = UserEmail(email=email, label=label, verified_at=utcnow() if verified else None)
        user.emails.append(row)
        db.flush()
    return row if row.user_id == user.id else None


def google_identity(db: Session, user: User) -> OAuthIdentity | None:
    """The user's Google connection. The address of theirs that matches its `email_at_provider`,
    if any, is the one shown as Google's."""
    return (
        db.query(OAuthIdentity)
        .filter(OAuthIdentity.user_id == user.id, OAuthIdentity.provider == OAuthProvider.google)
        .first()
    )


def _reconnect_google(db: Session, user: User, sub: str, email: str) -> bool:
    """Puts back a Google account that was disconnected, in place of any connected since. False
    when another account now has it."""
    current = google_identity(db, user)
    taken = (
        db.query(OAuthIdentity)
        .filter(
            OAuthIdentity.provider == OAuthProvider.google,
            OAuthIdentity.provider_account_id == sub,
        )
        .first()
    )
    if taken is not None:
        return taken.user_id == user.id
    if current is not None:
        db.delete(current)
        db.flush()
    db.add(
        OAuthIdentity(
            user_id=user.id,
            provider=OAuthProvider.google,
            provider_account_id=sub,
            email_at_provider=email,
        )
    )
    db.flush()
    return True


def undo_email_change(db: Session, user: User, token: VerificationToken) -> bool:
    """
    Reverses the one change an undo link is for, without committing. Returns False when it can't
    be reversed because another account now has the address or Google account to put back. The account must be
    locked (`lock_emails`).
    """
    assert token.undo is not None and token.new_email is not None
    undo = cast(Undo, token.undo)
    # An address that was briefly the primary may have been sent undo links of its own.
    db.query(VerificationToken).filter(
        VerificationToken.user_id == user.id,
        VerificationToken.purpose == "email_change_revert",
        VerificationToken.id > token.id,
        VerificationToken.new_email != token.new_email,
        VerificationToken.used_at.is_(None),
    ).update({"used_at": datetime.now(UTC)}, synchronize_session=False)

    if undo["change"] == "removed":
        label = cast(EmailLabel | None, undo["label"])
        restored = (
            _ensure_email(db, user, undo["email"], label=label, verified=undo["verified"])
            is not None
        )
        if undo["google_sub"] is not None:
            return _reconnect_google(db, user, undo["google_sub"], undo["email"]) and restored
        return restored

    if undo["change"] == "google_disconnected":
        assert undo["google_sub"] is not None
        return _reconnect_google(db, user, undo["google_sub"], undo["email"])

    if undo["change"] == "google_connected":
        connected = google_identity(db, user)
        if connected is not None and connected.provider_account_id == undo["google_sub"]:
            db.delete(connected)
        if not undo["address_added"]:
            return True

    changed = next((row for row in user.emails if row.email == undo["email"]), None)
    if undo["change"] == "primary" or (changed is not None and changed.is_primary):
        # The link was sent to the old primary, so opening it proves that inbox.
        old = _ensure_email(
            db, user, token.new_email, label=clear_label(token.new_email), verified=True
        )
        if old is None:
            return False
        make_primary(db, user, old)
        mark_email_verified(user, old.email)
    if undo["change"] != "primary" and changed is not None:
        user.emails.remove(changed)
    return True
