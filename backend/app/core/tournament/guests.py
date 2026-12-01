"""Guests and pending members: memberships whose person is what staff or an import entered
(`MembershipPerson`) rather than an account. A guest never has an account; a pending member gets
one linked when they accept. See backend/docs/guests-and-pending-members.md."""

from typing import Any, Literal

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.models import MembershipPerson, TournamentMembership, User

# The entered columns, in the order changes are reported.
PERSON_COLUMNS = (
    "first_name",
    "last_name",
    "email",
    "phone",
    "pronouns",
    "student_status",
    "university_id",
    "employer",
    "year_level",
    "major",
    "graduation_year",
    "shirt_size",
    "dietary_restriction",
    "competition_experience",
    "volunteer_experience",
)

# The ones a new invited account copies; experience is free text here but rows on an account.
_ACCOUNT_COLUMNS = tuple(c for c in PERSON_COLUMNS if not c.endswith("_experience"))


def set_person(
    db: Session, membership: TournamentMembership, values: dict[str, Any]
) -> list[dict[str, Any]]:
    """Replaces what's entered for a guest or pending member with `values` (missing columns
    become null), and returns what changed as {field, old, new}."""
    record = membership.person
    if record is None:
        record = MembershipPerson(membership=membership, tournament_id=membership.tournament_id)
        db.add(record)
    changes = []
    for column in PERSON_COLUMNS:
        old, new = getattr(record, column), values.get(column)
        if old != new:
            changes.append({"field": column, "old": old, "new": new})
            setattr(record, column, new)
    return changes


def make_guest(membership: TournamentMembership) -> None:
    """A guest has no account, so an invited one an import linked is let go; it stays in the
    admin users table, in no tournament."""
    membership.user_id = None
    membership.is_guest = True


def make_pending(db: Session, membership: TournamentMembership) -> Literal["sign_up", "sign_in"]:
    """Turns a guest into a pending member, invited by their entered email: an account with
    that email links when its owner accepts; with none, an invited account is made from the
    entered details and linked now, as an import does. Returns which email would invite them."""
    person = membership.person
    if person is None or person.email is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Add an email before inviting them to accept.",
        )
    user = db.query(User).filter(func.lower(User.email) == person.email.lower()).first()
    if user is not None and (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.tournament_id == membership.tournament_id,
            TournamentMembership.user_id == user.id,
        )
        .first()
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Someone with this email is already a member. Remove the guest instead.",
        )
    if user is not None and user.status not in ("active", "invited"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"The account for this email is {user.status}.",
        )
    membership.is_guest = False
    if user is None:
        user = User(
            status="invited", **{column: getattr(person, column) for column in _ACCOUNT_COLUMNS}
        )
        db.add(user)
        db.flush()
        membership.user_id = user.id
    return "sign_up" if user.status == "invited" else "sign_in"


def guests_also_members(db: Session, tournament_id: int, memberships: list) -> set[int]:
    """Which of `memberships` are guests whose entered email is a member's account email here:
    likely the same person twice, after a guest joined on their own."""
    emails = {
        m.person.email.lower(): m.id
        for m in memberships
        if m.is_guest and m.person is not None and m.person.email is not None
    }
    if not emails:
        return set()
    matched = (
        db.query(func.lower(User.email))
        .join(TournamentMembership, TournamentMembership.user_id == User.id)
        .filter(
            TournamentMembership.tournament_id == tournament_id,
            func.lower(User.email).in_(emails),
        )
    )
    return {emails[email] for (email,) in matched}
