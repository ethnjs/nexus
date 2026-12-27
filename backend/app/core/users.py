from fastapi import HTTPException, status
from sqlalchemy.orm import Session, selectinload

from app.core.auth import hash_password
from app.core.filter_conditions import validate_filter
from app.core.tournament.audit_filters import ACTIVITY_FILTER_KEYS, ADMIN_EMAIL_FILTER_KEYS
from app.core.tournament.display_config import KNOWN_SORT_DIRECTIONS
from app.core.user_emails import mark_email_verified, new_user, users_by_email
from app.models.models import (
    Tournament,
    TournamentEvent,
    TournamentMembership,
    TournamentTrackAssignment,
    User,
    UserEmail,
)
from app.schemas.tournament.display_config import DisplayConfigSurface


def check_if_email_exists(db: Session, email: str, exclude_user_id: int | None = None):
    query = db.query(UserEmail).filter(UserEmail.email == email.lower())
    if exclude_user_id is not None:
        query = query.filter(UserEmail.user_id != exclude_user_id)
    existing = query.first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )


def find_claimable_user(db: Session, email: str) -> User | None:
    """An account with no password that an emailed sign-up code or reset link takes over."""
    return (
        users_by_email(db, email)
        .filter(
            User.hashed_password.is_(None),
            User.status.in_(("active", "invited")),
        )
        .first()
    )


def claim_user(user: User, hashed_password: str, email: str) -> None:
    """Sets the first password on an account with none. The code or link that allowed it was sent
    to `email`, which proves that address."""
    user.hashed_password = hashed_password
    mark_email_verified(user, email)
    if user.status == "invited":
        user.status = "active"


def find_user_by_id(db: Session, id: int) -> User:
    user = db.query(User).filter(User.id == id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


def require_not_last_admin(db: Session, user: User) -> None:
    """Refuses to take the platform's only admin out of service.

    Belongs on the *self-service* routes, not the admin ones. An admin acting
    on somebody else is still an admin afterwards, so once the admin routes
    refuse to act on the caller themselves they can never reach zero admins.
    Self-delete and self-deactivate are the only paths that can, and both are
    one-way: nothing outside an admin can restore an account.
    """
    if user.role != "admin":
        return
    if db.query(User).filter(User.role == "admin").count() <= 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The platform must keep at least one admin account",
        )


def create_user(
    db: Session,
    email: str,
    first_name: str | None = None,
    last_name: str | None = None,
    role: str = "user",
    phone: str | None = None,
    password: str | None = None,
    status: str = "active",
    hashed_password: str | None = None,
) -> User:
    user = new_user(
        email=email,
        phone=phone,
        hashed_password=hash_password(password) if password else hashed_password,
        first_name=first_name,
        last_name=last_name,
        role=role,
        status=status,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# The surfaces User.display_config holds, each with its filter keys and sort
# fields. Admin-only surfaces are refused to everyone else on write.
ADMIN_USERS = "admin_users"
ADMIN_SECURITY_LOG = "admin_security_log"
ADMIN_EMAILS = "admin_emails"
USER_SURFACES: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    ADMIN_USERS: (
        frozenset(
            {
                "role",
                "status",
                "verified",
                "terms",
                "affiliation",
                "year_level",
                "tournament",
                "profile",
                "discord",
            }
        ),
        frozenset({"name", "joined", "affiliation", "year_level", "role", "status"}),
    ),
    ADMIN_SECURITY_LOG: (ACTIVITY_FILTER_KEYS, frozenset()),
    ADMIN_EMAILS: (ADMIN_EMAIL_FILTER_KEYS, frozenset()),
}
ADMIN_ONLY_SURFACES = frozenset({ADMIN_USERS, ADMIN_SECURITY_LOG, ADMIN_EMAILS})


def user_surface(user: User, surface: str) -> tuple[frozenset[str], frozenset[str]]:
    """The surface's filter keys and sort fields; 422 for one `user` can't use."""
    if surface not in USER_SURFACES or (surface in ADMIN_ONLY_SURFACES and user.role != "admin"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown surface '{surface}'",
        )
    return USER_SURFACES[surface]


def validate_user_display_config(user: User, payload: dict[str, DisplayConfigSurface]) -> None:
    for surface, config in payload.items():
        filter_keys, sort_fields = user_surface(user, surface)
        if config.filter is not None:
            validate_filter(config.filter, filter_keys)
        for rule in ([config.sort] if config.sort else []) + (config.sorts or []):
            if rule.field not in sort_fields:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Unknown sort field '{rule.field}'",
                )
            if rule.direction not in KNOWN_SORT_DIRECTIONS:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Unknown sort direction '{rule.direction}'",
                )


def tournament_membership_loads() -> tuple:
    """Loader options, relative to a TournamentMembership, for what
    UserTournamentMembershipResponse reads."""
    return (
        selectinload(TournamentMembership.tournament).selectinload(Tournament.tracks),
        selectinload(TournamentMembership.track_assignments)
        .joinedload(TournamentTrackAssignment.tournament_event)
        .joinedload(TournamentEvent.event),
    )
