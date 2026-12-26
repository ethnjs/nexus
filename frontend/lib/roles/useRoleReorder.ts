"use client";

import {
  closestCenter,
  type DndContext,
  type DragEndEvent,
  type DragMoveEvent,
  useDraggable,
  useDroppable,
} from "@dnd-kit/core";
import {
  type ComponentProps,
  type CSSProperties,
  useCallback,
  useMemo,
  useRef,
  useState,
} from "react";
import { ApiError, type Role, rolesApi } from "@/lib/api";
import { splitDragListeners, useListSensors, withinReach } from "@/lib/dnd";
import {
  applyDrop,
  type DropZoneKind,
  groupByRank,
  rankChanges,
  signature,
} from "@/lib/roles/roleReorder";

const collisionDetection = withinReach(closestCenter);

export type DividerState = "success" | "noop" | null;

// The DndContext props the hook owns — spread onto a <DndContext> anywhere the
// role list is rendered (settings index, future role left-nav).
type DndProps = Pick<
  ComponentProps<typeof DndContext>,
  "sensors" | "collisionDetection" | "onDragMove" | "onDragOver" | "onDragEnd" | "onDragCancel"
>;

interface UseRoleReorderOptions {
  tournamentId: number;
  /** Last-saved roles from the server; becomes the baseline the draft diffs against. */
  roles: Role[] | null;
  isLocked: (role: Role) => boolean;
  /** Called with the saved roles so the caller can adopt them without a GET. */
  onSaved?: (roles: Role[]) => void;
}

export interface RoleReorder {
  draft: Role[];
  groups: Role[][];
  isDirty: boolean;
  saving: boolean;
  error?: string;
  save: () => Promise<void>;
  cancel: () => void;
  /**
   * Declare the next `roles` change authoritative: replace the draft outright
   * instead of merging into it. For callers that persist the reorder themselves
   * (the editor page batches it with role creates/updates) and then refetch.
   */
  resetOnNextRoles: () => void;
  dndProps: DndProps;
  /** Set only while hovering a role to join its tie group; above/below show on dividers. */
  dropIndicatorFor: (role: Role) => { noop: boolean } | null;
  dividerStateFor: (prev: Role | null, next: Role | null) => DividerState;
}

export function useRoleReorder({
  tournamentId,
  roles,
  isLocked,
  onSaved,
}: UseRoleReorderOptions): RoleReorder {
  const [draft, setDraft] = useState<Role[]>(roles ?? []);
  const [dropZone, setDropZone] = useState<{
    id: number;
    zone: DropZoneKind;
    noop: boolean;
  } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);

  // Synced during render, not in an effect — an effect runs after React
  // commits and paints, so a stale `draft` from the *previous* `roles` would
  // otherwise be visible for one frame (isDirty flashes true, flashing the
  // save bar) every time `roles` changes, mount included. Comparing against
  // the last-seen `roles` reference lets this catch up synchronously, before
  // the render with the new `roles` is ever painted. See "adjusting state
  // when a prop changes": react.dev/learn/you-might-not-need-an-effect
  //
  // `reset` is true on mount and right after a save — a clean reset onto the
  // new `roles` is correct there. Any other `roles` change (e.g. another part
  // of the page creating a role) means someone else's action shouldn't
  // silently discard an in-progress unsaved drag — merge instead: take the new
  // `roles`, but keep the pending rank of every role the user has moved.
  //
  // It lives in state rather than a ref precisely because this runs during
  // render: React may call a component body more than once for a single
  // update (StrictMode double-invokes it in dev to surface exactly this), and
  // a ref flipped here would be consumed by the first call, leaving the second
  // to take the merge branch and win. State is the same value in both calls,
  // so the branch taken is stable.
  const [synced, setSynced] = useState<{ roles: Role[] | null; reset: boolean }>({
    roles,
    reset: true,
  });
  if (roles !== synced.roles) {
    setSynced({ roles, reset: false });
    // An unsaved role sits at the end of `roles` whatever its rank.
    const source = [...(roles ?? [])].sort((a, b) => a.rank - b.rank);
    if (synced.reset) {
      setDraft(source);
    } else {
      const moved = new Map(rankChanges(synced.roles ?? [], draft).map((c) => [c.role_id, c.rank]));
      const merged = source
        .map((r) => ({ ...r, rank: moved.get(r.id) ?? r.rank }))
        .sort((a, b) => a.rank - b.rank);
      // Once the dragged role is gone, the ranks it pushed down are no longer a change.
      const unchanged = signature(groupByRank(merged)) === signature(groupByRank(source));
      setDraft(unchanged ? source : merged);
    }
    setError(undefined);
  }

  // Drag handlers read live values through refs so their identity stays stable
  // across the many re-renders a single drag causes.
  const draftRef = useRef(draft);
  const lockedRef = useRef(isLocked);
  const dropZoneRef = useRef(dropZone);
  draftRef.current = draft;
  lockedRef.current = isLocked;
  dropZoneRef.current = dropZone;

  const sensors = useListSensors();

  // Wired to onDragMove as well as onDragOver: dnd-kit only fires onDragOver
  // when over.id *changes*, which sampled the zone once per row crossing — so
  // "above" on the first row, "below" on the last, and "join" anywhere were
  // unreachable, since nothing is ever crossed into there.
  const handleDragOver = useCallback((event: DragMoveEvent) => {
    const { active, over } = event;
    if (!over || active.id === over.id) {
      setDropZone(null);
      return;
    }

    const rect = active.rect.current.translated;
    if (!rect) {
      setDropZone(null);
      return;
    }

    const centerY = rect.top + rect.height / 2;
    const relative = (centerY - over.rect.top) / over.rect.height;
    const zone: DropZoneKind = relative < 0.3 ? "above" : relative > 0.7 ? "below" : "join";

    const targetId = Number(over.id);
    const noop =
      applyDrop(draftRef.current, Number(active.id), targetId, zone, lockedRef.current) === null;
    // Runs on every pointer move — keep the object identity stable when nothing
    // changed so memoized rows and dividers don't re-render.
    setDropZone((prev) =>
      prev && prev.id === targetId && prev.zone === zone && prev.noop === noop
        ? prev
        : { id: targetId, zone, noop },
    );
  }, []);

  const handleDragEnd = useCallback((event: DragEndEvent) => {
    const zone = dropZoneRef.current;
    setDropZone(null);
    if (!zone) return;
    // Target comes from the previewed zone, not the event's `over`, so what
    // gets applied is always what the indicator was showing.
    const next = applyDrop(
      draftRef.current,
      Number(event.active.id),
      zone.id,
      zone.zone,
      lockedRef.current,
    );
    if (next) setDraft(next);
  }, []);

  const dndProps = useMemo<DndProps>(
    () => ({
      sensors,
      collisionDetection,
      onDragMove: handleDragOver,
      onDragOver: handleDragOver,
      onDragEnd: handleDragEnd,
      onDragCancel: () => setDropZone(null),
    }),
    [sensors, handleDragOver, handleDragEnd],
  );

  const groups = useMemo(() => groupByRank(draft), [draft]);

  const isDirty = useMemo(() => {
    const key = (list: Role[]) => JSON.stringify(list.map((r) => [r.id, r.rank]));
    return key(roles ?? []) !== key(draft);
  }, [roles, draft]);

  const dropIndicatorFor = useCallback(
    (role: Role) =>
      dropZone?.id === role.id && dropZone.zone === "join" ? { noop: dropZone.noop } : null,
    [dropZone],
  );

  // A divider between `prev` and `next` lights up if the drop zone points at
  // either side of that same boundary — hovering the bottom of `prev` and the
  // top of `next` mean the same insertion point.
  const dividerStateFor = useCallback(
    (prev: Role | null, next: Role | null): DividerState => {
      if (!dropZone) return null;
      // Never light a boundary internal to a tie group.
      if (prev && next && prev.rank === next.rank) return null;
      const matches =
        (prev && dropZone.id === prev.id && dropZone.zone === "below") ||
        (next && dropZone.id === next.id && dropZone.zone === "above");
      if (!matches) return null;
      return dropZone.noop ? "noop" : "success";
    },
    [dropZone],
  );

  const save = useCallback(async () => {
    const changes = rankChanges(roles ?? [], draftRef.current);
    if (changes.length === 0) return;
    setSaving(true);
    setError(undefined);
    try {
      const updated = await rolesApi.reorderBulk(tournamentId, changes);
      // Adopt the server's ranks as the new baseline instead of re-GETting.
      setSynced((cur) => ({ ...cur, reset: true }));
      const ranks = new Map(updated.map((r) => [r.id, r.rank]));
      onSaved?.(
        draftRef.current.map((r) => {
          const rank = ranks.get(r.id);
          return rank === undefined ? r : { ...r, rank };
        }),
      );
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to save role order.");
    } finally {
      setSaving(false);
    }
  }, [tournamentId, roles, onSaved]);

  const cancel = useCallback(() => {
    setDraft(roles ?? []);
    setDropZone(null);
    setError(undefined);
  }, [roles]);

  // Arms the reset for whenever `roles` next changes. Safe to call before the
  // new list exists (the caller usually refetches right after) — the flag only
  // gets read on the render where `roles` actually changed identity.
  const resetOnNextRoles = useCallback(() => {
    setSynced((cur) => (cur.reset ? cur : { ...cur, reset: true }));
  }, []);

  return {
    draft,
    groups,
    isDirty,
    saving,
    error,
    save,
    cancel,
    resetOnNextRoles,
    dndProps,
    dropIndicatorFor,
    dividerStateFor,
  };
}

// Per-row drag/drop wiring. Kept separate because useDraggable/useDroppable
// must run inside the row component itself, not the list that owns the state.
export function useRoleRowDrag(roleId: number, locked: boolean) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, isDragging } = useDraggable({
    id: roleId,
    disabled: locked,
  });
  const { setNodeRef: setDroppableRef } = useDroppable({ id: roleId, disabled: locked });
  const { rowListeners, gripListeners } = splitDragListeners(listeners);
  const setDropRef = useCallback(
    (node: HTMLElement | null) => {
      setNodeRef(node);
      setDroppableRef(node);
    },
    [setNodeRef, setDroppableRef],
  );

  // The row stays in place as a placeholder; the overlay is what follows the pointer.
  const dragStyle: CSSProperties = isDragging ? { opacity: 0.5 } : {};

  return {
    setGripRef: setActivatorNodeRef,
    gripProps: { ...attributes, ...gripListeners },
    setDropRef,
    rowProps: rowListeners,
    dragStyle,
    isDragging,
  };
}
