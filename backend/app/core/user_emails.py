"""An account's email addresses. See `UserEmail`."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import HTTPException, status
from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from app.core.auth import Undo, UndoEmail, UndoGoogle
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
PERSONAL_DOMAINS = frozenset(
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
    return "personal" if domain in PERSONAL_DOMAINS else None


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


def google_identity(db: Session, user: User) -> OAuthIdentity | None:
    """The user's Google connection. The address of theirs that matches its `email_at_provider`,
    if any, is the one shown as Google's."""
    return (
        db.query(OAuthIdentity)
        .filter(OAuthIdentity.user_id == user.id, OAuthIdentity.provider == OAuthProvider.google)
        .first()
    )


@dataclass
class UndoPlan:
    """What an undo link would change on the account now."""

    primary: str | None
    removed: list[str]
    put_back: list[UndoEmail]
    google_disconnected: OAuthIdentity | None
    google_reconnected: UndoGoogle | None
    # Whether another account now has an address or the Google account to put back.
    blocked: bool

    def log_details(self) -> dict[str, Any]:
        """What it changes, for the security log. Only what applies has a key."""
        details: dict[str, Any] = {}
        if self.primary is not None:
            details["primary"] = self.primary
        if self.removed:
            details["removed"] = self.removed
        if self.put_back:
            details["put_back"] = [saved["email"] for saved in self.put_back]
        if self.google_disconnected is not None:
            details["google_disconnected"] = self.google_disconnected.email_at_provider
        if self.google_reconnected is not None:
            details["google_reconnected"] = self.google_reconnected["email"]
        return details


def plan_undo(db: Session, user: User, token: VerificationToken) -> UndoPlan:
    assert token.undo is not None and token.new_email is not None
    undo = cast(Undo, token.undo)
    saved = {row["email"]: row for row in undo["emails"]}
    current = {row.email: row for row in user.emails}

    missing = [email for email in saved if email not in current]
    taken = {
        email for (email,) in db.query(UserEmail.email).filter(UserEmail.email.in_(missing)).all()
    }
    restored = [email for email in saved if email not in taken]
    # Its link proves the old primary's inbox. If that's taken, any other verified one will do.
    primary = next(
        (e for e in restored if e == token.new_email),
        next((e for e in restored if saved[e]["verified_at"] is not None), None),
    )
    keep = primary or user.email
    removed = [
        row.email
        for row in user.emails
        if row.email != keep
        and (
            row.email not in saved
            # Verified since, which is what adding an address already on the account does.
            or (row.verified_at is not None and saved[row.email]["verified_at"] is None)
        )
    ]

    google, wanted = google_identity(db, user), undo["google"]
    same_google = (
        google is not None and wanted is not None and google.provider_account_id == wanted["sub"]
    )
    google_taken = (
        wanted is not None
        and not same_google
        and db.query(OAuthIdentity)
        .filter(
            OAuthIdentity.provider == OAuthProvider.google,
            OAuthIdentity.provider_account_id == wanted["sub"],
        )
        .first()
        is not None
    )
    return UndoPlan(
        primary=primary if primary != user.email else None,
        removed=removed,
        put_back=[saved[email] for email in missing if email not in taken],
        google_disconnected=None if same_google else google,
        google_reconnected=None if same_google or google_taken else wanted,
        blocked=bool(taken) or google_taken,
    )


def undo_email_change(db: Session, user: User, token: VerificationToken) -> UndoPlan:
    """
    Restores the emails and Google connection an undo link recorded, without committing, and
    closes every later undo link, any of which may be an attacker's. Returns what it changed. The
    account must be locked (`lock_emails`).
    """
    db.query(VerificationToken).filter(
        VerificationToken.user_id == user.id,
        VerificationToken.purpose == "email_change_revert",
        VerificationToken.id > token.id,
        VerificationToken.used_at.is_(None),
    ).update({"used_at": datetime.now(UTC)}, synchronize_session=False)

    plan = plan_undo(db, user, token)
    if plan.google_disconnected is not None:
        db.delete(plan.google_disconnected)
        db.flush()
    if plan.google_reconnected is not None:
        google = plan.google_reconnected
        db.add(
            OAuthIdentity(
                user_id=user.id,
                provider=OAuthProvider.google,
                provider_account_id=google["sub"],
                email_at_provider=google["email"],
                created_at=datetime.fromisoformat(google["created_at"]),
            )
        )
    for saved in plan.put_back:
        verified_at = saved["verified_at"]
        user.emails.append(
            UserEmail(
                email=saved["email"],
                label=cast(EmailLabel | None, saved["label"]),
                created_at=datetime.fromisoformat(saved["created_at"]),
                verified_at=datetime.fromisoformat(verified_at) if verified_at else None,
            )
        )
    db.flush()
    if plan.primary is not None:
        make_primary(db, user, next(row for row in user.emails if row.email == plan.primary))
    assert token.new_email is not None
    mark_email_verified(user, token.new_email)
    for row in [row for row in user.emails if row.email in plan.removed]:
        user.emails.remove(row)
    return plan
