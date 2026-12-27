"""
app/core/tournament/permissions.py

Permission constants, default role definitions, and the runtime
permission-checking helper used by route dependencies.

ADDING A NEW PERMISSION:
  1. Add a constant string below in the PERMISSIONS section.
  2. Add it to DEFAULT_ROLES for whichever roles should have it.
  3. Wire it up in the relevant route via require_permission().

ADDING A NEW DEFAULT ROLE:
  1. Add a RoleDefinition-shaped entry to DEFAULT_ROLES, including rank.
  2. It's bulk-created via POST /tournaments/{id}/roles/apply-template/, the
     empty-state action — not auto-populated on create.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.tournament.memberships import has_any_membership
from app.db.session import get_db

if TYPE_CHECKING:
    from app.models.models import Tournament, User


# ---------------------------------------------------------------------------
# Permission constants
# Treat these as the canonical source of truth — import from here everywhere.
# ---------------------------------------------------------------------------

MANAGE_TOURNAMENT = (
    "manage_tournament"  # tournament settings and the audit log; grants nothing below
)
MANAGE_ROLES = "manage_roles"  # role *definitions* only — create/edit/delete a role, reorder rank
MANAGE_MEMBERS = "manage_members"  # membership data — roster + assign member roles
MANAGE_EVENTS = "manage_events"  # read + write events page
MANAGE_INVITES = "manage_invites"  # invites and invite emails
MANAGE_FORMS = "manage_forms"  # forms creation and editing
MANAGE_DISCORD = "manage_discord"  # link, build, reset, and sync Discord servers

# Ordered list for documentation / UI display purposes
ALL_PERMISSIONS: list[str] = [
    MANAGE_TOURNAMENT,
    MANAGE_ROLES,
    MANAGE_MEMBERS,
    MANAGE_EVENTS,
    MANAGE_INVITES,
    MANAGE_FORMS,
    MANAGE_DISCORD,
]


# ---------------------------------------------------------------------------
# Default role definitions
# NOT auto-populated on tournament create — new tournaments start with zero
# roles (the Owner still has full permissions via Tournament.owner_id, so
# nothing breaks). This list is served as a preview via
# GET /tournaments/{id}/roles/default-template/ for the TD to review, edit,
# and save (looping the existing POST/PATCH role routes) from the roles UI's
# empty state.
#
# Rank tiers (lower = higher authority; sparse gaps of 10 to leave room for
# drag-to-reorder without a full rebalance)
#
# Owner is NOT in this list — it's never a role, it's Tournament.owner_id.
# ---------------------------------------------------------------------------

DEFAULT_ROLES: list[dict] = [
    {
        "label": "Tournament Director",
        "rank": 10,
        "permissions": [
            MANAGE_TOURNAMENT,
            MANAGE_ROLES,
            MANAGE_MEMBERS,
            MANAGE_EVENTS,
            MANAGE_INVITES,
            MANAGE_FORMS,
            MANAGE_DISCORD,
        ],
        "torus_role": "tournament_director",
        "duosmium_role": "tournament_director",
    },
    {
        "label": "Volunteer Coordinator",
        "rank": 20,
        "permissions": [
            MANAGE_MEMBERS,
            MANAGE_ROLES,
            MANAGE_EVENTS,
            MANAGE_INVITES,
            MANAGE_FORMS,
            MANAGE_DISCORD,
        ],
    },
    {
        "label": "Test Coordinator",
        "rank": 20,
        "permissions": [
            MANAGE_MEMBERS,
            MANAGE_EVENTS,
            MANAGE_ROLES,
            MANAGE_INVITES,
            MANAGE_FORMS,
            MANAGE_DISCORD,
        ],
        "torus_role": "test_coordinator",
    },
    {
        "label": "Runner",
        "rank": 30,
        "permissions": [],
    },
    {
        "label": "Scoremaster",
        "rank": 30,
        "permissions": [],
        "duosmium_role": "scoremaster",
    },
    {
        "label": "Lead Event Supervisor",
        "rank": 40,
        "permissions": [],
        "duosmium_role": "event_supervisor",
    },
    {
        "label": "Volunteer",
        "rank": 50,
        "permissions": [],
    },
    {
        "label": "Scoring",
        "rank": 50,
        "permissions": [],
    },
    {
        "label": "Arbitrations",
        "rank": 50,
        "permissions": [],
    },
    {
        "label": "Awards",
        "rank": 50,
        "permissions": [],
    },
    {
        "label": "Test Writer",
        "rank": 50,
        "permissions": [],
        "torus_role": "writer",
    },
    {
        "label": "Test Reviewer",
        "rank": 50,
        "permissions": [],
        "torus_role": "reviewer",
    },
]


# ---------------------------------------------------------------------------
# Runtime permission helpers
# ---------------------------------------------------------------------------


def get_user_permissions(
    user: User,
    tournament_id: int,
    db: Session,
) -> set[str]:
    """
    Return the full set of effective permissions for `user` in `tournament_id`.

    - admin users get all permissions without a DB lookup.
    - the tournament owner gets all permissions — ownership sits structurally
      above the role/rank system, not implemented as a role.
    - Everyone else: load their membership, take the distinct roles across
      their track assignments, and union those roles' permissions. Each
      role's permission list is explicit (no implied expansion), and a
      role held on any one track counts tournament-wide.

    Returns an empty set if the user has no accepted membership in this tournament.
    """
    from app.models.models import Tournament, TournamentMembership, TournamentRole

    if user.role == "admin":
        return set(ALL_PERMISSIONS)

    tournament = db.query(Tournament).filter(Tournament.id == tournament_id).first()
    if not tournament:
        return set()

    if user.id == tournament.owner_id:
        return set(ALL_PERMISSIONS)

    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == user.id,
            TournamentMembership.tournament_id == tournament_id,
            # A pending member's roles count only once they accept.
            TournamentMembership.accepted_at.isnot(None),
        )
        .first()
    )
    if not membership:
        return set()

    # Distinct roles across the member's track assignments. Deliberately
    # track-blind: a role held on one day grants its permissions across the
    # whole tournament (#83), so which track it was granted on is not a
    # question this function asks.
    role_ids = [role.id for role in membership.held_roles]
    roles = db.query(TournamentRole).filter(TournamentRole.id.in_(role_ids)).all()

    effective: set[str] = set()
    for role in roles:
        effective.update(role.permissions or [])

    return effective


def has_permission(
    user: User,
    tournament_id: int,
    permission: str,
    db: Session,
) -> bool:
    """Return True if the user holds `permission` in `tournament_id`."""
    return permission in get_user_permissions(user, tournament_id, db)


def users_with_permission(db: Session, tournament: Tournament, permission: str) -> list[User]:
    """The tournament's owner and accepted members whose roles hold `permission`, active accounts
    only. Leaves out site admins, who hold every permission everywhere."""
    from app.models.models import (
        TournamentMembership,
        TournamentRole,
        TournamentTrackAssignment,
        User,
    )

    roles = db.query(TournamentRole).filter(TournamentRole.tournament_id == tournament.id)
    role_ids = [role.id for role in roles if permission in (role.permissions or [])]
    holders = (
        select(TournamentMembership.user_id)
        .join(
            TournamentTrackAssignment,
            TournamentTrackAssignment.membership_id == TournamentMembership.id,
        )
        .where(
            TournamentMembership.tournament_id == tournament.id,
            TournamentMembership.accepted_at.isnot(None),
            TournamentTrackAssignment.role_id.in_(role_ids),
        )
    )
    return (
        db.query(User)
        .filter(or_(User.id == tournament.owner_id, User.id.in_(holders)), User.status == "active")
        .order_by(User.id)
        .all()
    )


def get_highest_rank(
    user: User,
    tournament_id: int,
    db: Session,
) -> int | None:
    """
    Lowest TournamentRole.rank number (= highest authority) among `user`'s own
    role assignments in `tournament_id`. Lower number = higher authority.

    Returns None if the user has no accepted membership or holds no roles — callers
    should treat None as "no rank," i.e. the most restrictive case, not as
    unbounded authority.
    """
    from sqlalchemy import func

    from app.models.models import TournamentMembership, TournamentRole

    membership = (
        db.query(TournamentMembership)
        .filter(
            TournamentMembership.user_id == user.id,
            TournamentMembership.tournament_id == tournament_id,
            TournamentMembership.accepted_at.isnot(None),
        )
        .first()
    )
    if not membership:
        return None

    # Distinct roles across the member's track assignments. Deliberately
    # track-blind: a role held on one day grants its permissions across the
    # whole tournament (#83), so which track it was granted on is not a
    # question this function asks.
    role_ids = [role.id for role in membership.held_roles]
    if not role_ids:
        return None

    return db.query(func.min(TournamentRole.rank)).filter(TournamentRole.id.in_(role_ids)).scalar()


# ---------------------------------------------------------------------------
# FastAPI dependency factories
# ---------------------------------------------------------------------------


def require_membership(tournament_id_param: str = "tournament_id"):
    """
    Dependency factory — requires the current user to have ANY membership
    in the tournament identified by `tournament_id_param` path parameter.

    Usage:
        @router.get("/{tournament_id}/events")
        def list_events(
            tournament_id: int,
            ...
            _: None = Depends(require_membership()),
        ):
    """

    def _dependency(
        tournament_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if not has_any_membership(current_user, tournament_id, db):
            # 404 to avoid leaking tournament existence
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tournament not found",
            )
        return current_user

    return _dependency


def require_permission(
    permission: str,
    tournament_id_param: str = "tournament_id",
):
    """
    Dependency factory — requires the current user to hold `permission`
    in the tournament identified by `tournament_id_param` path parameter.

    Usage:
        @router.post("/{tournament_id}/events")
        def create_event(
            tournament_id: int,
            ...
            _: None = Depends(require_permission(MANAGE_EVENTS)),
        ):
    """

    def _dependency(
        tournament_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        # First check membership exists (404 before 403)
        if not has_any_membership(current_user, tournament_id, db):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tournament not found",
            )
        if not has_permission(current_user, tournament_id, permission, db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return _dependency


def require_catalog_read(*permissions: str, tournament_id_param: str = "tournament_id"):
    """Dependency factory for a catalog GET that serves two audiences.

    `?public=true` is the member-facing read: holding a membership is the
    whole gate, and the route answers with the member-facing shape. Anything
    else is the staff read and needs any one of `permissions`.

    A query param rather than a parallel /me/ route because it is one
    collection either way — and because the two shapes are the same for most
    catalogs, so a second route would be pure duplication. The cost is that
    the handler can't declare a static response_model where the shapes
    differ (events); see the note there.
    """

    def _dependency(
        tournament_id: int,
        public: bool = Query(False),
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        # Membership first either way, so a non-member can't tell a
        # permission failure from a tournament that doesn't exist.
        if not has_any_membership(current_user, tournament_id, db):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tournament not found",
            )
        if not public and not any(
            has_permission(current_user, tournament_id, p, db) for p in permissions
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return _dependency


def require_any_permission(*permissions: str):
    """Same as require_permission, but any one of `permissions` will do.

    For a resource two jobs legitimately need from different directions —
    the role catalog is read both to assign roles (manage_members) and to
    define them (manage_roles), and neither implies the other.
    """

    def _dependency(
        tournament_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if not has_any_membership(current_user, tournament_id, db):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tournament not found",
            )
        if not any(has_permission(current_user, tournament_id, p, db) for p in permissions):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return _dependency


def require_all_permissions(*permissions: str):
    """Same as require_permission, but every one of `permissions` is needed. An import writes
    both a form's answers (manage_forms) and who belongs to the tournament (manage_members)."""

    def _dependency(
        tournament_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if not has_any_membership(current_user, tournament_id, db):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tournament not found",
            )
        held = get_user_permissions(current_user, tournament_id, db)
        if not all(p in held for p in permissions):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return _dependency
