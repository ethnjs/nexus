"""
Authority checks for TournamentRole. Every role change is rank-bound (lower
rank = higher authority; ties are peers who can't edit each other). Grants,
meaning a permission added to a role or a role new to a member, are also
permission-bound: you can only grant permissions you hold.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.tournament.permissions import get_highest_rank, get_user_permissions

if TYPE_CHECKING:
    from app.models.models import Tournament, TournamentMembership, TournamentRole, User


# What a role can map to in each external system. Validated in the role
# schemas rather than as Postgres enums, so a new value needs no migration.
TORUS_ROLES = frozenset({"writer", "reviewer", "tournament_director", "test_coordinator"})
DUOSMIUM_ROLES = frozenset({"tournament_director", "scoremaster", "event_supervisor"})
# The RoleUpdate fields an explicit null clears. Everything else treats null
# as "not sent" — a role can't lose its label, permissions or rank.
NULLABLE_ROLE_FIELDS = frozenset({"torus_role", "duosmium_role"})


def with_member_counts(db: Session, roles: list[TournamentRole]) -> list[TournamentRole]:
    """
    Attaches member_count as a transient attribute on each role — RoleRead
    reads it via from_attributes. One grouped count query regardless of how
    many roles are passed in, so callers stay off the N+1 path.
    """
    from app.models.models import TournamentTrackAssignment

    role_ids = [r.id for r in roles]
    # Distinct memberships, not rows: since #83 one member holds a role
    # through a grant per track plus a row per event or zone they cover, and a
    # plain count would report the same person several times.
    counts = (
        dict(
            db.query(
                TournamentTrackAssignment.role_id,
                func.count(func.distinct(TournamentTrackAssignment.membership_id)),
            )
            .filter(TournamentTrackAssignment.role_id.in_(role_ids))
            .group_by(TournamentTrackAssignment.role_id)
            .all()
        )
        if role_ids
        else {}
    )
    for role in roles:
        role.member_count = counts.get(role.id, 0)
    return roles


def validate_rank_bound(user: User, tournament: Tournament, rank: int, db: Session) -> None:
    """
    Refuses a role definition at or above the actor's highest rank. The Owner
    and platform admins are exempt; they also hold every permission, which
    validate_permission_bound relies on.
    """
    from app.models.models import TournamentRole

    if user.id == tournament.owner_id or user.role == "admin":
        return

    actor_rank = get_highest_rank(user, tournament.id, db)
    if actor_rank is None or rank <= actor_rank:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot create or edit a role at or above your own rank",
        )

    # Defense in depth: a MANAGE_ROLES holder's own rank is always >= the
    # tournament's live minimum rank (their rank comes from a role that
    # exists in this tournament), so this is implied by the check above —
    # but it's checked live rather than against a hardcoded floor, since
    # ranks are sparse now and there's no fixed "1 = top" constant to lean on.
    min_rank = (
        db.query(func.min(TournamentRole.rank))
        .filter(TournamentRole.tournament_id == tournament.id)
        .scalar()
    )
    if min_rank is not None and rank < min_rank:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot create or edit a role above the tournament's highest existing role",
        )


def validate_permission_bound(
    user: User, tournament: Tournament, permissions: list[str] | set[str], db: Session
) -> None:
    """Refuses to grant `permissions` unless the actor holds every one of them."""
    if not permissions:
        return
    missing = set(permissions) - get_user_permissions(user, tournament.id, db)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Cannot grant permissions you don't hold: {', '.join(sorted(missing))}",
        )


def validate_member_target(
    actor: User, tournament: Tournament, membership: TournamentMembership, db: Session
) -> None:
    """
    Guards actions taken on a member's own row — removing them from the
    tournament, editing their day-of logistics, or (via validate_role_action)
    whether their role assignments can be touched at all. This is about who
    can be a target, not which role is involved.

    The tournament owner's membership can never be a target for anyone else,
    full stop — not even a platform admin, and even an actor with no rank of
    their own to compare against. This check runs before the owner/admin
    bypass below on purpose: platform admins are exempt from rank checks but
    not from the "don't touch the owner" rule. Rank is opt-in (the owner
    isn't required to hold a TournamentRole), so without this explicit check
    an unranked owner would be unprotected by the rank comparison below:
    get_highest_rank would return None for them, and
    "target_rank is not None and ..." silently passes on None.

    Otherwise strict `<`: a target whose highest-ranked role ties the
    actor's own is still a fair target (lets peers at the same rank, e.g.
    two Tournament Directors, act on each other) — only a target who
    strictly outranks the actor is protected. Exempt when acting on your
    own membership (you can't outrank yourself).
    """
    if membership.user_id == tournament.owner_id and actor.id != tournament.owner_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot act on the tournament owner's membership",
        )

    if actor.id == tournament.owner_id or actor.role == "admin":
        return

    if membership.user_id == actor.id:
        return

    actor_rank = get_highest_rank(actor, tournament.id, db)
    if actor_rank is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        )

    # A guest has no account to look up, but can still hold roles.
    target_rank = (
        get_highest_rank(membership.user, tournament.id, db)
        if membership.user is not None
        else min((role.rank for role in membership.held_roles), default=None)
    )
    if target_rank is not None and target_rank < actor_rank:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot act on a member who outranks you",
        )


def validate_role_action(
    actor: User,
    tournament: Tournament,
    membership: TournamentMembership,
    role: TournamentRole,
    db: Session,
) -> None:
    """
    Rank-bound checks for assigning/removing `role` on `membership`. Owner and
    platform admins bypass the rank checks below, but not the owner-target
    check, which runs first. Callers that add a role also call
    validate_permission_bound with its permissions.

    Two independent checks with different strictness, both must pass:
      1. Whether the target member can be acted on at all — delegated to
         validate_member_target (owner protection + strict-`<` rank check,
         self-exempt).
      2. The role being assigned/removed must not tie or outrank the actor's
         own highest rank — strict `<=`, same as validate_rank_bound for role
         definitions. This has no self-demotion exemption: a member can't
         remove their own top-ranked role either, since it ties their own
         rank. Stepping down from a top role requires the Owner/admin bypass
         (someone else with higher authority does it for them).
    """
    validate_member_target(actor, tournament, membership, db)

    if actor.id == tournament.owner_id or actor.role == "admin":
        return

    actor_rank = get_highest_rank(actor, tournament.id, db)
    if actor_rank is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        )

    if role.rank <= actor_rank:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot assign or remove a role that ties or outranks your own",
        )
