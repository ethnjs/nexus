"""An account's email addresses. See `UserEmail`."""

import re
from typing import Any

from sqlalchemy.orm import Query, Session

from app.models.models import EmailLabel, User, UserEmail, utcnow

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


def users_by_email(db: Session, email: str) -> Query[User]:
    """The account whose primary address is `email`, as a query that matches at most one."""
    return (
        db.query(User)
        .join(UserEmail, UserEmail.user_id == User.id)
        .filter(UserEmail.email == email.lower(), UserEmail.is_primary)
    )


def set_primary_email(user: User, email: str, *, verified: bool) -> None:
    primary = user.primary_email
    if primary.email != email.lower():
        primary.email = email.lower()
        primary.label = clear_label(email)
    primary.verified_at = utcnow() if verified else None


def mark_email_verified(user: User) -> None:
    if user.primary_email.verified_at is None:
        user.primary_email.verified_at = utcnow()
