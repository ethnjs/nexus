"""Guests and pending members: memberships whose person is what staff or an import entered
(`MembershipPerson`) rather than an account. A guest never has an account; a pending member's is
linked, but staff see only the entered details until they accept. See
backend/docs/guests-and-pending-members.md."""

from typing import Any, Literal

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.tournament.audit import MEMBER_LEFT, MEMBER_REMOVED, MEMBER_SWITCHED, log_action
from app.core.user_emails import USABLE_EMAIL, new_user, users_by_email
from app.models.models import (
    AuditLogEntry,
    Form,
    FormResponse,
    MembershipPerson,
    TournamentMembership,
    University,
    User,
    UserEmail,
    utcnow,
)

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

# An email whose account is in these states can be invited; its owner couldn't sign in to accept
# in any other.
INVITABLE_STATUSES = ("active", "invited")

# The ones a new invited account copies; experience is free text here but rows on an account.
_ACCOUNT_COLUMNS = tuple(c for c in PERSON_COLUMNS if not c.endswith("_experience"))


def set_person(
    db: Session, membership: TournamentMembership, values: dict[str, Any]
) -> list[dict[str, Any]]:
    """Replaces what's entered for a guest or pending member with `values` (missing columns
    become null), and returns what changed as {field, old, new}, for the audit log: the
    university by name, as `university`."""
    university_id = values.get("university_id")
    if university_id is not None and db.get(University, university_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="University not found")
    record = membership.person
    if record is None:
        record = MembershipPerson(membership=membership, tournament_id=membership.tournament_id)
        db.add(record)
    changes = []
    for column in PERSON_COLUMNS:
        old, new = getattr(record, column), values.get(column)
        if old != new:
            setattr(record, column, new)
            if column == "university_id":
                column, old, new = (
                    "university",
                    _university_name(db, old),
                    _university_name(db, new),
                )
            changes.append({"field": column, "old": old, "new": new})
    return changes


def _university_name(db: Session, university_id: int | None) -> str | None:
    university = db.get(University, university_id) if university_id is not None else None
    return university.name if university is not None else None


def audit_person(membership: TournamentMembership) -> dict[str, str | None]:
    """Who a guest or pending member is, as entered, for an audit entry about them."""
    person = membership.person
    if person is None:
        return {"name": "", "email": None}
    return {
        "name": f"{person.first_name or ''} {person.last_name or ''}".strip(),
        "email": person.email,
    }


def make_guest(membership: TournamentMembership) -> None:
    """A guest has no account, so the pending member's is unlinked. An invited one stays in the
    admin users table."""
    membership.user_id = None
    membership.is_guest = True


def absorb_invited_account(db: Session, user: User, email: str) -> None:
    """
    Deletes the unclaimed invited account with `email`, if there is one, after moving its pending
    memberships and their answers to `user`, so the address can go on that account. Where `user`
    is already in the tournament, the invited membership becomes a guest instead. Doesn't commit.
    Only call it once the inbox is proven.
    """
    held = db.query(UserEmail.user_id).filter(UserEmail.email == email).scalar()
    if held is None or held == user.id:
        return
    # Locked, so its owner can't claim it by signing up partway through.
    invited = (
        db.query(User).filter(User.id == held).populate_existing().with_for_update().one_or_none()
    )
    if invited is None or invited.status != "invited":
        return
    joined = {
        tournament_id
        for (tournament_id,) in db.query(TournamentMembership.tournament_id).filter(
            TournamentMembership.user_id == user.id
        )
    }
    for membership in (
        db.query(TournamentMembership).filter(TournamentMembership.user_id == invited.id).all()
    ):
        if membership.tournament_id not in joined:
            membership.user_id = user.id
            continue
        make_guest(membership)
        # Staff may not know whose address this is, so the entry names the person as entered.
        person = audit_person(membership)
        entry = log_action(
            db,
            membership.tournament_id,
            None,
            MEMBER_SWITCHED,
            target_type="membership",
            target_id=membership.id,
            extra_data={**person, "to": "guest"},
        )
        entry.actor_name = person["name"] or person["email"]
        entry.actor_email = person["email"]
    db.flush()
    # Reloaded without the memberships that moved, or deleting it would delete them too.
    db.expire(invited)
    db.delete(invited)
    db.flush()


def make_declined(db: Session, membership: TournamentMembership) -> None:
    """Turns a pending member who declined into a guest marked as declined. What staff entered,
    imported and assigned stays; any response they submitted themselves is deleted."""
    submitted = (
        db.query(FormResponse)
        .join(Form, Form.id == FormResponse.form_id)
        .filter(FormResponse.membership_id == membership.id, Form.kind != "import")
    )
    for response in submitted:
        db.delete(response)
    make_guest(membership)
    membership.declined_at = utcnow()


def make_pending(db: Session, membership: TournamentMembership) -> Literal["sign_up", "sign_in"]:
    """Turns a guest into a pending member linked to the account with their entered email, or,
    with none, to an invited account made from the entered details, as an import does. Returns
    which email would invite them."""
    person = membership.person
    if person is None or person.email is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Add an email before inviting them to accept.",
        )
    user = users_by_email(db, person.email).first()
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
    if user is not None and user.status not in INVITABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This email can't be added.",
        )
    if user is None:
        if db.query(UserEmail).filter(UserEmail.email == person.email.lower()).first() is not None:
            # Someone's account has it unverified, so nothing says whose it is.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This email can't be added.",
            )
        user = new_user(
            status="invited", **{column: getattr(person, column) for column in _ACCOUNT_COLUMNS}
        )
        db.add(user)
        db.flush()
    membership.user_id = user.id
    membership.is_guest = False
    membership.declined_at = None
    # The invitation link reads the account back from the database.
    db.flush()
    return "sign_up" if user.status == "invited" else "sign_in"


def departed_people(
    db: Session, tournament_id: int
) -> list[tuple[str | None, str, Literal["removed", "left"]]]:
    """The (email, name, reason) of everyone staff ever removed from the tournament or who left it,
    oldest first. Either deletes the membership, so only the audit log remembers."""
    entries = (
        db.query(AuditLogEntry)
        .filter(
            AuditLogEntry.tournament_id == tournament_id,
            AuditLogEntry.action.in_([MEMBER_REMOVED, MEMBER_LEFT]),
        )
        .order_by(AuditLogEntry.id)
    )
    people: list[tuple[str | None, str, Literal["removed", "left"]]] = []
    for entry in entries:
        if entry.action == MEMBER_LEFT:
            people.append((entry.actor_email, entry.actor_name or "", "left"))
        elif entry.extra_data is not None:
            people.append((entry.extra_data["email"], entry.extra_data["name"], "removed"))
    return people


def guests_also_members(db: Session, tournament_id: int, memberships: list) -> set[int]:
    """Which of `memberships` are guests whose entered email is on a member's account here: likely
    the same person twice, after a guest joined on their own."""
    emails = {
        m.person.email.lower(): m.id
        for m in memberships
        if m.is_guest and m.person is not None and m.person.email is not None
    }
    if not emails:
        return set()
    matched = (
        db.query(UserEmail.email)
        .join(TournamentMembership, TournamentMembership.user_id == UserEmail.user_id)
        .filter(
            TournamentMembership.tournament_id == tournament_id,
            UserEmail.email.in_(emails),
            USABLE_EMAIL,
        )
    )
    return {emails[email] for (email,) in matched}
