"use client";

import { useMemo } from "react";
import type { MembershipView, Permission, Role } from "@/lib/api";
import { ARCHIVED_REASON } from "@/lib/useArchiveLock";
import { useAuth } from "@/lib/useAuth";
import { useMyMembership } from "@/lib/useMyMembership";
import { useTournament } from "@/lib/useTournament";

/** Why `canTouchRole` said no. One string for every caller: the rule is the
 *  same whoever the target is — including yourself, so don't special-case
 *  self with a "your own highest-ranked role" message. That reads as "only
 *  this one role of yours is protected" when in fact every role at or above
 *  your rank is, on anyone. */
export const RANK_LOCK_REASON =
  "You can't touch a role that ties or outranks your own highest role.";

/** Why `canGrantRole` said no when `canTouchRole` said yes. */
export const PERMISSION_LOCK_REASON =
  "This role has permissions you don't hold, so you can't grant it.";

/** Why `canEditMember` said no, for a control that stays visible and locked
 *  rather than disappearing — a missing button says nothing about why. */
export const OWNER_LOCK_REASON = "Only the tournament owner can change the owner's roles.";
export const MEMBER_RANK_LOCK_REASON =
  "This member's roles tie or outrank your own, so you can't change them.";
export const NO_RANK_LOCK_REASON = "You hold no ranked role, so you can't change anyone's roles.";

export interface MemberRoleLock {
  canManageMembers: boolean;
  isArchived: boolean;
  membershipLoading: boolean;
  /** Lowest (= highest-authority) rank among the current user's own roles, or null if they hold none. */
  ownRank: number | null;
  /** Owner and platform admins bypass rank-bound checks entirely — mirrors validate_role_action's actor.id == owner_id / actor.role == "admin" bypass. */
  bypassRankBound: boolean;
  /** Whether `role` can be added to or removed from any member — mirrors validate_role_action check 1 (a role that ties or outranks the actor's own highest rank can never be touched, not even removing your own top role from yourself). */
  canTouchRole: (role: Role) => boolean;
  /** Whether `role` can be added — canTouchRole plus the backend's validate_permission_bound: every permission the role carries must be one the actor holds. Removing needs only canTouchRole. */
  canGrantRole: (role: Role) => boolean;
  /** Whether the actor can act on `target`'s membership at all — gates role editing and removal alike, mirroring the backend's validate_member_target: never while archived, never the owner's row (even an unranked owner), never a member who outranks the actor; ties and self are fine. */
  canEditMember: (target: MembershipView) => boolean;
  /** The same rule as canEditMember, said out loud — undefined when editable. */
  memberLockReason: (target: MembershipView) => string | undefined;
}

export function useMemberRoleLock(): MemberRoleLock {
  const { user: currentUser } = useAuth();
  const { isArchived, selectedTournament } = useTournament();
  const { membership, hasPermission, loading: membershipLoading } = useMyMembership();

  const isAdmin = currentUser?.role === "admin";
  const isOwner = !!membership?.is_owner;
  const canManageMembers = isAdmin || isOwner || hasPermission("manage_members");
  const bypassRankBound = isAdmin || isOwner;

  const ownRank = useMemo(() => {
    if (!membership?.roles?.length) return null;
    return Math.min(...membership.roles.map((r) => r.rank));
  }, [membership]);

  function canTouchRole(role: Role): boolean {
    if (bypassRankBound) return true;
    if (ownRank === null) return false;
    return role.rank > ownRank;
  }

  function canGrantRole(role: Role): boolean {
    if (!canTouchRole(role)) return false;
    return bypassRankBound || (role.permissions as Permission[]).every(hasPermission);
  }

  function canEditMember(target: MembershipView): boolean {
    if (isArchived) return false;
    if (bypassRankBound) return true;
    if (selectedTournament && target.user.id === selectedTournament.owner_id) return false;
    if (ownRank === null) return false;
    if (currentUser && target.user.id === currentUser.id) return true;
    if (!target.roles?.length) return true;
    const targetRank = Math.min(...target.roles.map((r) => r.rank));
    return targetRank >= ownRank;
  }

  function memberLockReason(target: MembershipView): string | undefined {
    if (canEditMember(target)) return undefined;
    if (isArchived) return ARCHIVED_REASON;
    if (selectedTournament && target.user.id === selectedTournament.owner_id)
      return OWNER_LOCK_REASON;
    if (ownRank === null) return NO_RANK_LOCK_REASON;
    return MEMBER_RANK_LOCK_REASON;
  }

  return {
    canManageMembers,
    isArchived,
    membershipLoading,
    ownRank,
    bypassRankBound,
    canTouchRole,
    canGrantRole,
    canEditMember,
    memberLockReason,
  };
}
