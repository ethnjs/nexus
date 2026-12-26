from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.discord.marks import mark_memberships, mark_role_holders, mark_servers
from app.core.tournament import get_scoped_or_404, get_tournament, require_not_archived
from app.core.tournament.assignments import audit_person
from app.core.tournament.audit import (
    MEMBER_ROLES_UPDATED,
    ROLE_CREATED,
    ROLE_DELETED,
    ROLE_UPDATED,
    log_action,
)
from app.core.tournament.permissions import (
    DEFAULT_ROLES,
    MANAGE_FORMS,
    MANAGE_MEMBERS,
    MANAGE_ROLES,
    require_any_permission,
    require_permission,
)
from app.core.tournament.roles import (
    NULLABLE_ROLE_FIELDS,
    validate_permission_bound,
    validate_rank_bound,
    validate_role_action,
    with_member_counts,
)
from app.db.session import get_db
from app.models.models import (
    TournamentMembership,
    TournamentRole,
    TournamentTrack,
    TournamentTrackAssignment,
    User,
)
from app.schemas.tournament.membership import MembershipFullResponse
from app.schemas.tournament.role import (
    RoleAssignmentUpdate,
    RoleBulkReorder,
    RoleDefinition,
    RoleUpdate,
    RoleWithMemberCount,
)

# Routes are nested: /tournaments/{tournament_id}/roles/...
# tournament_id is always present in the path, which drives the permission check.
router = APIRouter(prefix="/tournaments/{tournament_id}/roles", tags=["tournaments"])


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/roles/apply-template/ — manage_roles
# Bulk-creates DEFAULT_ROLES as real TournamentRole rows. Only valid when the
# tournament has zero roles — this is the empty-state action, not a merge/
# top-up; once any role exists, further changes go through the normal
# create/update/reorder routes below (single source of truth for rank math,
# rather than the frontend replicating it to offer an editable preview).
# Logs one ordinary role_created entry per row — no separate
# roles_template_applied audit action.
# Registered before "/{role_id}/" so the literal path always wins.
# ---------------------------------------------------------------------------
@router.post(
    "/apply-template/",
    response_model=list[RoleWithMemberCount],
    status_code=status.HTTP_201_CREATED,
)
def apply_default_role_template(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_ROLES)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    existing = (
        db.query(TournamentRole).filter(TournamentRole.tournament_id == tournament_id).first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tournament already has roles — apply-template is only valid when starting from zero",
        )

    roles = [TournamentRole(tournament_id=tournament_id, **r) for r in DEFAULT_ROLES]
    db.add_all(roles)
    db.flush()  # get role ids before logging

    for role in roles:
        log_action(
            db,
            tournament_id,
            current_user.id,
            ROLE_CREATED,
            target_type="role",
            target_id=role.id,
            extra_data={
                "label": role.label,
                "rank": role.rank,
                "permissions": role.permissions,
                "torus_role": role.torus_role,
                "duosmium_role": role.duosmium_role,
            },
        )

    mark_servers(db, tournament_id, "structure")
    db.commit()
    for role in roles:
        db.refresh(role)
    return with_member_counts(db, roles)


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/roles/reorder-bulk/ — manage_roles (rank-bound)
# Final ranks are computed client-side (drag-and-drop preview); this just
# validates rank-bound authority and applies them atomically.
# Registered before "/{role_id}/" so the literal path always wins.
# ---------------------------------------------------------------------------
@router.patch("/reorder-bulk/", response_model=list[RoleWithMemberCount])
def reorder_roles_bulk(
    tournament_id: int,
    payload: RoleBulkReorder,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_ROLES)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    roles_by_id = {
        item.role_id: get_scoped_or_404(db, TournamentRole, item.role_id, tournament_id, "Role")
        for item in payload.roles
    }

    # Snapshot every role, not just the moved ones: a role can be dragged to
    # sit under an untouched role without changing that role's rank, so a
    # delta-only log gives the reader no fixed anchor to read the move against.
    def snapshot() -> list[dict]:
        roles = (
            db.query(TournamentRole)
            .filter(TournamentRole.tournament_id == tournament_id)
            .order_by(TournamentRole.rank, TournamentRole.label)
            .all()
        )
        return [{"role_id": r.id, "label": r.label, "rank": r.rank} for r in roles]

    before = snapshot()

    changed = False
    for item in payload.roles:
        role = roles_by_id[item.role_id]
        # Both the current and destination rank must be within the actor's authority.
        validate_rank_bound(current_user, tournament, role.rank, db)
        validate_rank_bound(current_user, tournament, item.rank, db)
        if role.rank != item.rank:
            changed = True
            role.rank = item.rank

    if changed:
        db.flush()  # so the post-update snapshot query sees the new ranks
        log_action(
            db,
            tournament_id,
            current_user.id,
            ROLE_UPDATED,
            target_type="role",
            extra_data={"bulk_reorder": {"before": before, "after": snapshot()}},
        )

    db.commit()
    for role in roles_by_id.values():
        db.refresh(role)
    ordered = [roles_by_id[item.role_id] for item in payload.roles]
    return with_member_counts(db, ordered)


# ---------------------------------------------------------------------------
# GET /tournaments/{tournament_id}/roles/ — manage_members, manage_roles or
# manage_forms
#
# The catalog is staff-facing: it carries every role's rank, permissions and
# member count, which is org structure a rank-and-file member has no reason
# to enumerate — their own roles already come back on their membership.
#
# Three jobs need it and none implies another: manage_members assigns roles,
# manage_roles defines them, and manage_forms sets the role prerequisites
# that decide who sees a form.
# ---------------------------------------------------------------------------
@router.get("/", response_model=list[RoleWithMemberCount])
def list_roles(
    tournament_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(
        require_any_permission(MANAGE_MEMBERS, MANAGE_ROLES, MANAGE_FORMS)
    ),
):
    roles = (
        db.query(TournamentRole)
        .filter(TournamentRole.tournament_id == tournament_id)
        .order_by(TournamentRole.rank, TournamentRole.label)
        .all()
    )
    return with_member_counts(db, roles)


# ---------------------------------------------------------------------------
# POST /tournaments/{tournament_id}/roles/ — manage_roles (rank-bound)
# ---------------------------------------------------------------------------
@router.post("/", response_model=RoleWithMemberCount, status_code=status.HTTP_201_CREATED)
def create_role(
    tournament_id: int,
    payload: RoleDefinition,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_ROLES)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    validate_rank_bound(current_user, tournament, payload.rank, db)
    validate_permission_bound(current_user, tournament, payload.permissions, db)

    existing = (
        db.query(TournamentRole)
        .filter(
            TournamentRole.tournament_id == tournament_id, TournamentRole.label == payload.label
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Role '{payload.label}' already exists in this tournament",
        )

    role = TournamentRole(tournament_id=tournament_id, **payload.model_dump())
    db.add(role)
    db.flush()  # get role.id before logging

    log_action(
        db,
        tournament_id,
        current_user.id,
        ROLE_CREATED,
        target_type="role",
        target_id=role.id,
        extra_data={
            "label": role.label,
            "rank": role.rank,
            "permissions": role.permissions,
            "torus_role": role.torus_role,
            "duosmium_role": role.duosmium_role,
        },
    )

    # A new role has no holders yet; its Discord role is all that changes.
    mark_servers(db, tournament_id, "structure")
    db.commit()
    db.refresh(role)
    role.member_count = 0  # brand new — no memberships can hold it yet
    return role


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/roles/{role_id}/ — manage_roles (rank-bound)
# ---------------------------------------------------------------------------
@router.patch("/{role_id}/", response_model=RoleWithMemberCount)
def update_role(
    tournament_id: int,
    role_id: int,
    payload: RoleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_ROLES)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    role = get_scoped_or_404(db, TournamentRole, role_id, tournament_id, "Role")
    updates = {
        field: value
        for field, value in payload.model_dump(exclude_unset=True).items()
        if value is not None or field in NULLABLE_ROLE_FIELDS
    }

    target_rank = updates.get("rank", role.rank)
    validate_rank_bound(current_user, tournament, target_rank, db)
    if "permissions" in updates:
        added = set(updates["permissions"]) - set(role.permissions or [])
        validate_permission_bound(current_user, tournament, added, db)

    if "label" in updates and updates["label"] != role.label:
        existing = (
            db.query(TournamentRole)
            .filter(
                TournamentRole.tournament_id == tournament_id,
                TournamentRole.label == updates["label"],
            )
            .first()
        )
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Role '{updates['label']}' already exists in this tournament",
            )

    changes = []
    for field, value in updates.items():
        old_value = getattr(role, field)
        if old_value == value:
            continue
        if field == "permissions":
            old_set, new_set = set(old_value or []), set(value or [])
            changes.append(
                {
                    "field": "permissions",
                    "added": sorted(new_set - old_set),
                    "removed": sorted(old_set - new_set),
                }
            )
        else:
            changes.append({"field": field, "old": old_value, "new": value})

    for field, value in updates.items():
        setattr(role, field, value)

    if changes:
        log_action(
            db,
            tournament_id,
            current_user.id,
            ROLE_UPDATED,
            target_type="role",
            target_id=role.id,
            extra_data={"changes": changes},
        )
    # Renames reach Discord through the sync; permission changes wait for /reset.
    if any(change["field"] == "label" for change in changes):
        mark_servers(db, tournament_id, "structure")

    db.commit()
    db.refresh(role)
    return with_member_counts(db, [role])[0]


# ---------------------------------------------------------------------------
# DELETE /tournaments/{tournament_id}/roles/{role_id}/ — manage_roles (rank-bound)
# Cascades to MembershipRole rows (FK ondelete="CASCADE") — no blocking check
# for roles currently assigned to members.
# ---------------------------------------------------------------------------
@router.delete("/{role_id}/", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(
    tournament_id: int,
    role_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_ROLES)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    role = get_scoped_or_404(db, TournamentRole, role_id, tournament_id, "Role")
    validate_rank_bound(current_user, tournament, role.rank, db)

    # Count before delete — the FK cascade removes these rows, so this is
    # the only chance to record how many memberships lose the role.
    # Distinct memberships, not rows: one member can hold a role through a
    # grant on each track plus a row per event they cover, and "8 members lose
    # this" is the number a TD needs.
    members_affected = (
        db.query(TournamentTrackAssignment.membership_id)
        .filter(TournamentTrackAssignment.role_id == role.id)
        .distinct()
        .count()
    )

    log_action(
        db,
        tournament_id,
        current_user.id,
        ROLE_DELETED,
        target_type="role",
        target_id=role.id,
        extra_data={"label": role.label, "rank": role.rank, "members_affected": members_affected},
    )

    # Before the cascade removes the rows that say who held it.
    mark_role_holders(db, tournament_id, role.id)
    mark_servers(db, tournament_id, "structure")
    db.delete(role)
    db.commit()


# ---------------------------------------------------------------------------
# Membership role assignment — a sub-resource of memberships, so nested under
# /tournaments/{tournament_id}/members/{membership_id}/roles/. Gated on
# MANAGE_MEMBERS (assigning a role to a member is member data, not a
# role-definition edit — see core/tournament/permissions.py), but kept in
# this module rather than memberships.py since it shares get_scoped_or_404
# usage and rank-bound logic with the role CRUD routes above.
# ---------------------------------------------------------------------------
membership_roles_router = APIRouter(
    prefix="/tournaments/{tournament_id}/members/{membership_id}/roles",
    tags=["tournaments"],
)


# ---------------------------------------------------------------------------
# PATCH /tournaments/{tournament_id}/members/{membership_id}/roles/
# manage_members, rank- and permission-bound (see core/tournament/roles.py)
#
# Assigning/removing a role on a member is member data (this member's role
# assignments), not a role-definition edit — see the MANAGE_ROLES vs
# MANAGE_MEMBERS split documented in core/tournament/permissions.py. Rank
# bounds still apply: a MANAGE_MEMBERS holder can only touch roles strictly
# below their own rank, and can only add roles whose permissions they hold.
#
# Batch add/remove in one call — staff commonly add or remove several roles
# (or a mix of both) on a member at once, so one PATCH covers it instead of
# one POST/DELETE per role. Also keeps the audit log to a single entry per
# staff action rather than one row per role touched.
#
# add/remove entries that are already no-ops (adding a role already held,
# removing one not held) are silently skipped rather than erroring — this is
# a batch operation, one stale entry in a list shouldn't fail the rest.
# Rank-bound validation still runs against every role_id in the request,
# add or remove, whether or not it ends up being a no-op.
# ---------------------------------------------------------------------------
@membership_roles_router.patch("/", response_model=MembershipFullResponse)
def update_membership_roles(
    tournament_id: int,
    membership_id: int,
    payload: RoleAssignmentUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission(MANAGE_MEMBERS)),
):
    tournament = get_tournament(tournament_id, db)
    require_not_archived(tournament)

    m = get_scoped_or_404(db, TournamentMembership, membership_id, tournament_id, "Membership")

    touched_role_ids = set(payload.add) | set(payload.remove)
    roles_by_id = {
        role_id: get_scoped_or_404(db, TournamentRole, role_id, tournament_id, "Role")
        for role_id in touched_role_ids
    }

    for role in roles_by_id.values():
        validate_role_action(current_user, tournament, m, role, db)
    # Permissions are track-blind, so adding a role the member holds anywhere,
    # staffing included, grants nothing new; skipping it lets a role move
    # between tracks. Same rule as authorize_role_grant.
    held_anywhere = {a.role_id for a in m.track_assignments}
    for role_id in set(payload.add) - held_anywhere:
        validate_permission_bound(current_user, tournament, roles_by_id[role_id].permissions, db)

    track = None
    if payload.track_id is not None:
        track = get_scoped_or_404(db, TournamentTrack, payload.track_id, tournament_id, "Track")

    # Scoped to the grant rows for *this* scope, not every row carrying the
    # role. A member staffed on an event in a role holds it through that row
    # too; removing the grant here leaves that staffing alone, so the role
    # survives until they are unstaffed. Revoking a role must never silently
    # pull someone off an event.
    grant_rows = db.query(TournamentTrackAssignment).filter(
        TournamentTrackAssignment.membership_id == m.id,
        TournamentTrackAssignment.tournament_event_id.is_(None),
        TournamentTrackAssignment.zone_id.is_(None),
        TournamentTrackAssignment.is_tournament_wide == payload.is_tournament_wide,
    )
    if payload.is_tournament_wide:
        grant_rows = grant_rows.filter(TournamentTrackAssignment.tournament_track_id.is_(None))
    else:
        grant_rows = grant_rows.filter(
            TournamentTrackAssignment.tournament_track_id == payload.track_id
        )

    currently_held_ids = {row.role_id for row in grant_rows.all()}

    to_add = [rid for rid in payload.add if rid not in currently_held_ids]
    to_remove = [rid for rid in payload.remove if rid in currently_held_ids]

    for role_id in to_add:
        db.add(
            TournamentTrackAssignment(
                membership_id=m.id,
                role_id=role_id,
                is_tournament_wide=payload.is_tournament_wide,
                tournament_track_id=payload.track_id,
            )
        )

    if to_remove:
        grant_rows.filter(
            TournamentTrackAssignment.role_id.in_(to_remove),
        ).delete(synchronize_session=False)
    if to_add or to_remove:
        track_id = None if payload.is_tournament_wide else payload.track_id
        mark_memberships(db, tournament_id, [(m.id, track_id)])
        log_action(
            db,
            tournament_id,
            current_user.id,
            MEMBER_ROLES_UPDATED,
            target_type="membership",
            target_id=m.id,
            extra_data={
                **audit_person(m),
                "track": track.name if track else None,
                "added": sorted(roles_by_id[role_id].label for role_id in to_add),
                "removed": sorted(roles_by_id[role_id].label for role_id in to_remove),
            },
        )

    db.commit()
    db.refresh(m)
    return MembershipFullResponse.model_validate(m)
