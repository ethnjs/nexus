"""
Shared join-code logic used by every join-code feature (chapters,
tournaments). Both share the JoinCode table — code generation, expiry
checking, updating, and deactivation are identical regardless of which
target (tournament_id/chapter_id) a given code points to.
"""

from __future__ import annotations

import secrets
import string
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.models import JoinCode

AMBIGUOUS_CHARS = set("0O1I")
ALLOWED_CHARS = "".join(
    c for c in string.ascii_uppercase + string.digits if c not in AMBIGUOUS_CHARS
)


def generate_join_code(length: int = 8) -> str:
    """Cryptographically secure random alphanumeric code, ambiguous characters excluded."""
    return "".join(secrets.choice(ALLOWED_CHARS) for _ in range(length))


def find_join_code(db: Session, code: str) -> JoinCode | None:
    """Look up a join code case-insensitively; codes from before uppercase-only generation are mixed case."""
    return db.query(JoinCode).filter(func.upper(JoinCode.code) == code.upper()).first()


def is_join_code_expired(join_code: JoinCode) -> bool:
    """Return whether a join code has passed its optional expiration time."""
    if join_code.expires_at is None:
        return False
    expires_at = join_code.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return datetime.now(UTC) > expires_at


def get_unique_join_code(db: Session, max_retries: int = 10) -> str:
    """Generate a join code guaranteed unique against JoinCode.code."""
    for _ in range(max_retries):
        code = generate_join_code()
        if not find_join_code(db, code):
            return code

    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Could not generate a unique join code. Please try again.",
    )


def apply_join_code_update(join_code: JoinCode, label: str | None, add_hours: int | None) -> None:
    """
    Apply a label change and/or extend expiry by `add_hours`. Extension is
    cumulative from the code's current expires_at (or from now, if the code
    currently never expires) — not a reset to now + add_hours.

    Deactivation is a separate operation — see deactivate_join_code().
    """
    if label is not None:
        join_code.label = label

    if add_hours is not None:
        base = join_code.expires_at or datetime.now(UTC)
        join_code.expires_at = base + timedelta(hours=add_hours)


def deactivate_join_code(join_code: JoinCode) -> None:
    """Deactivate a join code. One-way — 400 if it's already inactive."""
    if not join_code.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Join code is already deactivated",
        )
    join_code.is_active = False


def deactivate_tournament_join_codes(db: Session, tournament_id: int) -> None:
    """Bulk-deactivate every active join code for a tournament. Used when a
    tournament is archived (manually or by the auto-archive job) — an
    archived tournament shouldn't still be joinable. Does not flush/commit."""
    db.query(JoinCode).filter(
        JoinCode.tournament_id == tournament_id,
        JoinCode.is_active == True,
    ).update({"is_active": False}, synchronize_session=False)
