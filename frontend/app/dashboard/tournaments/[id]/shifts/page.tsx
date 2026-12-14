"use client";

import { useParams } from "next/navigation";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { DeleteShiftModal } from "@/components/tournament/events/DeleteShiftModal";
import { CellGuard, LockedCell, SelectCell } from "@/components/tournament/events/EditableCells";
import {
  MASS_SHIFT_EDITOR_WIDTH,
  MassShiftEditor,
} from "@/components/tournament/events/MassShiftEditor";
import { SHIFT_PANEL_WIDTH, ShiftPanel } from "@/components/tournament/events/ShiftPanel";
import { shiftFilterFields } from "@/components/tournament/events/shiftFilterFields";
import { PENDING_TRACK_NOTE, PendingTrackBanner } from "@/components/tournament/PendingTrackBanner";
import { trackDays } from "@/components/tournament/TrackDayPicker";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Checkbox } from "@/components/ui/Checkbox";
import { CollapsibleHeader } from "@/components/ui/CollapsibleHeader";
import { EditableText } from "@/components/ui/EditableText";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import {
  IconCalendar,
  IconCopy,
  IconLock,
  IconPlus,
  IconSearch,
  IconTrash,
} from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { SelectionBar } from "@/components/ui/SelectionBar";
import { SortableHeader } from "@/components/ui/SortableHeader";
import { SortButton } from "@/components/ui/SortButton";
import { SortModal } from "@/components/ui/SortModal";
import table from "@/components/ui/Table.module.css";
import {
  ApiError,
  type DisplayConfig,
  displayConfigApi,
  type FilterGroup,
  type TournamentEvent,
  type TournamentShift,
  type TournamentShiftInput,
  type TournamentTrack,
  tournamentEventsApi,
  tournamentShiftsApi,
  tournamentTracksApi,
} from "@/lib/api";
import { SHIFTS_TABLE } from "@/lib/displayConfigSurfaces";
import { matchesFilter } from "@/lib/filters/match";
import { countActiveConditions, emptyFilter, fieldMap, isGroup } from "@/lib/filters/model";
import { useSavedFilters } from "@/lib/filters/useSavedFilters";
import { handleGridArrows } from "@/lib/gridNav";
import { persistSurfaceView } from "@/lib/persistSurfaceView";
import { rowActivation } from "@/lib/rowActivation";
import {
  DEFAULT_SHIFT_SORT,
  isShiftSortField,
  SHIFT_SORT_OPTIONS,
  SHIFT_SORT_TIEBREAK,
  type ShiftSortField,
  shiftSortTiebreak,
  shiftSortValue,
} from "@/lib/shiftSort";
import {
  cycleSortRule,
  type SortRule,
  sameSortRules,
  sortRows,
  sortRulesFromStored,
  sortRulesToStored,
} from "@/lib/sorting";
import { stickyHeader } from "@/lib/stickyHeader";
import {
  formatDayLabel,
  formatSpan,
  formatTimeOfDay,
  fromDayAndTime,
  parseLooseTime,
  toDateInput,
  toTimeInput,
  zoneHint,
} from "@/lib/timeFormat";
import { useArchiveLock } from "@/lib/useArchiveLock";
import { useAuth } from "@/lib/useAuth";
import { useElementNarrowerThan } from "@/lib/useElementNarrowerThan";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";
import { useMyMembership } from "@/lib/useMyMembership";
import { usePanelSelection } from "@/lib/usePanelSelection";
import { useInitialPanelId, usePanelUrlSync } from "@/lib/usePanelUrl";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";
import { useToast } from "@/lib/useToast";
import { soleTrackOf, useTournament } from "@/lib/useTournament";

// Select / Label / Track / Date / Start / End / Duration / Events / Actions —
// every column (no picker: a shift has few enough fields to show them all),
// except Track with one competition day, where every row would say the same.
// The select track is always present (0px when off) so its width can
// animate, like the events table.
//
// Every data column flexes from a floor that fits its content, so spare
// width spreads across the row instead of pooling in Label and Track —
// neither holds more than a word or two. Label never truncates; the table
// scrolls sideways instead (see table.scroll).
function shiftGridColumns(selectMode: boolean, showTrack: boolean) {
  return [
    selectMode ? "28px" : "0px",
    "minmax(max-content, 1.2fr)", // label
    ...(showTrack ? ["minmax(80px, 0.8fr)"] : []), // track — one badge
    "minmax(110px, 1fr)", // date — "Sat, Feb 13"
    "minmax(90px, 1fr)", // start
    "minmax(90px, 1fr)", // end
    "minmax(80px, 0.8fr)", // duration — "1h 30m"
    "minmax(70px, 0.6fr)", // events
    "40px", // actions
  ].join(" ");
}

// Its own route rather than a tab under Events: a shift belongs to a track,
// not to an event, and it is the thing availability is collected against —
// it outranks being a sub-view of the event catalog.
export default function ShiftsPage() {
  const params = useParams();
  const tournamentId = Number(params.id);

  const { user: currentUser } = useAuth();
  const { membership, hasPermission, loading: membershipLoading } = useMyMembership();

  const isAdmin = currentUser?.role === "admin";
  const isOwner = !!membership?.is_owner;
  const canManageEvents = isAdmin || isOwner || hasPermission("manage_events");

  const { isArchived, archivedReason } = useArchiveLock();
  const { timeZone, days: tournamentDays } = useTournament();
  const [shifts, setShifts] = useState<TournamentShift[] | null>(null);
  // Only competition days can hold shifts — a cosmetic track has no range to
  // validate against, so it never appears in the filter or the panel.
  // Pending-delete days stay in: their shifts still exist and still need a
  // name, and the panel filters them out of its own picker.
  const [tracks, setTracks] = useState<TournamentTrack[]>([]);
  // Fetched once so the panel's Events section can filter locally instead of
  // a round-trip per shift.
  const [events, setEvents] = useState<TournamentEvent[] | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const savedFilters = useSavedFilters(SHIFTS_TABLE, tournamentId);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const [sortRules, setSortRules] = useState<SortRule<ShiftSortField>[]>(DEFAULT_SHIFT_SORT);
  const [showSortModal, setShowSortModal] = useState(false);
  // The table waits for the saved view, so it doesn't render unfiltered and
  // then jump.
  const [viewReady, setViewReady] = useState(false);
  // Labelled buttons until the toolbar runs out of room, then icons.
  const [toolbarRef, compactToolbar] = useElementNarrowerThan<HTMLDivElement>(900);
  const [creatingNew, setCreatingNew] = useState(false);
  // Bumped per Add click and used as the create panel's key. After a save the
  // panel stays open on the new shift, so without a remount Add is a no-op.
  const [createKey, setCreateKey] = useState(0);
  // One shift from a row's trash button, or the whole selection from the toolbar.
  const [deleteTargets, setDeleteTargets] = useState<TournamentShift[] | null>(null);
  const [duplicating, setDuplicating] = useState(false);
  const { show } = useToast();
  // Bumped when the tab regains focus, so collaborators' changes show up.
  const [refreshKey, setRefreshKey] = useState(0);
  useRefetchOnFocus(() => setRefreshKey((k) => k + 1));

  const initialShiftId = useInitialPanelId("shift");
  const {
    focusedId,
    selectMode,
    selectedIds,
    massPanelOpen,
    panelDirty,
    setPanelDirty,
    focusItem,
    clearFocus,
    startExternalFlow,
    getPrevNext,
    toggleSelectMode,
    toggleSelected,
    toggleSelectAll,
    openMassPanel,
    clearSelection,
    forgetItem,
  } = usePanelSelection({
    onClearExternal: () => setCreatingNew(false),
    initialFocusedId: initialShiftId,
  });
  // The URL mirrors whichever shift's panel is open, so a refresh comes back
  // to it.
  usePanelUrlSync("shift", focusedId);

  // Stable identity: it's a dependency of the layout-panel effect below, and
  // a fresh closure each render would re-register the panel every render.
  const clearCreatingNew = useCallback(() => {
    setCreatingNew(false);
    setPanelDirty(false);
  }, [setPanelDirty]);

  // Refetched after any write that could have been the last thing holding a
  // pending track: the backend purges it the moment its final reference is
  // repointed, so a cached catalog would keep offering a track that is gone
  // and keep the warning banner up after the work is done.
  const loadTracks = useCallback(() => {
    tournamentTracksApi
      .list(tournamentId, { public: true })
      .then((all) => setTracks(all.filter((t) => t.is_primary)))
      .catch(() => setTracks([]));
  }, [tournamentId]);

  // Gated on the permission, and re-run when it lands: the table used to be a
  // child that only mounted once the check had passed, so unmounted meant
  // unfetched. Inlined, this effect runs on the first render too — while
  // membership is still loading and the answer is a provisional false.
  useEffect(() => {
    if (!canManageEvents) return;
    tournamentShiftsApi
      .list(tournamentId)
      .then(setShifts)
      .catch((err) => {
        setLoadError(err instanceof ApiError ? err.message : "Failed to load shifts.");
        setShifts([]);
      });
    tournamentEventsApi
      .list(tournamentId)
      .then(setEvents)
      .catch(() => setEvents([]));
    loadTracks();
  }, [tournamentId, canManageEvents, loadTracks, refreshKey]);

  // This viewer's saved filters and sort. Read once: later saves come from here.
  useEffect(() => {
    if (!canManageEvents) return;
    let current = true;
    displayConfigApi
      .get(tournamentId)
      .catch(() => ({}) as DisplayConfig)
      .then((config) => {
        if (!current) return;
        const surface = config?.[SHIFTS_TABLE];
        setFilter(surface?.filter ?? emptyFilter());
        // A saved chain whose every field has since been dropped is no chain.
        const stored = sortRulesFromStored(surface?.sorts, isShiftSortField);
        setSortRules(stored.length > 0 ? stored : DEFAULT_SHIFT_SORT);
        setViewReady(true);
      });
    return () => {
      current = false;
    };
  }, [tournamentId, canManageEvents]);

  const applyFilter = useCallback(
    (next: FilterGroup) => {
      setFilter(next);
      persistSurfaceView(tournamentId, SHIFTS_TABLE, { filter: next });
    },
    [tournamentId],
  );

  const filterFields = useMemo(
    () => shiftFilterFields(shifts ?? [], tracks, events ?? [], timeZone),
    [shifts, tracks, events, timeZone],
  );
  const filterFieldMap = useMemo(() => fieldMap(filterFields), [filterFields]);
  // Narrowed to one day, new shifts go on it: the filter already says which
  // day the TD is working on.
  const filteredTrackId = useMemo(() => {
    if (filter.op !== "and") return null;
    const tracksPicked = filter.conditions.filter(
      (c) => !isGroup(c) && c.field === "track" && c.op === "any_of",
    );
    const [only] = tracksPicked;
    return tracksPicked.length === 1 && !isGroup(only) && only.values.length === 1
      ? Number(only.values[0])
      : null;
  }, [filter]);

  const applySort = useCallback(
    (next: SortRule<ShiftSortField>[]) => {
      setSortRules(next);
      persistSurfaceView(tournamentId, SHIFTS_TABLE, { sorts: sortRulesToStored(next) });
    },
    [tournamentId],
  );

  const showTrack = tracks.length > 1;
  const trackById = useCallback(
    (trackId: number) => tracks.find((t) => t.id === trackId),
    [tracks],
  );

  const visibleShifts = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = (shifts ?? []).filter(
      (s) => (!q || s.label.toLowerCase().includes(q)) && matchesFilter(s, filter, filterFieldMap),
    );
    return sortRows(
      list,
      sortRules,
      (shift, field) => shiftSortValue(shift, field, trackById, timeZone),
      shiftSortTiebreak,
    );
  }, [shifts, search, filter, filterFieldMap, sortRules, trackById, timeZone]);

  const selectedShifts = useMemo(
    () => (shifts ?? []).filter((s) => selectedIds.has(s.id)),
    [shifts, selectedIds],
  );

  const { hasPrev, hasNext, prevId, nextId } = getPrevNext(visibleShifts, (s) => s.id);

  const shiftTracks = useMemo(() => {
    const ids = new Set((shifts ?? []).map((s) => s.track_id));
    return tracks.filter((t) => ids.has(t.id));
  }, [shifts, tracks]);

  // Lists, so a mass edit or bulk delete reloads tracks once rather than per row.
  const handleSaved = useCallback(
    (saved: TournamentShift[]) => {
      const byId = new Map(saved.map((s) => [s.id, s]));
      setShifts((prev) => {
        const list = prev ?? [];
        const known = new Set(list.map((s) => s.id));
        return [...list.map((s) => byId.get(s.id) ?? s), ...saved.filter((s) => !known.has(s.id))];
      });
      // Moving a shift off a pending track can be what purges it.
      loadTracks();
    },
    [loadTracks],
  );

  // forgetItem drops a gone row out of the selection and closes a panel on it.
  const handleDeleted = useCallback(
    (ids: number[]) => {
      const gone = new Set(ids);
      setShifts((prev) => (prev ?? []).filter((s) => !gone.has(s.id)));
      forgetItem(ids);
      loadTracks();
    },
    [loadTracks, forgetItem],
  );

  // An event's shift set changed from inside the panel. Both lists are kept
  // locally, so the shifts' own event_count has to be recomputed alongside —
  // it's what the delete-confirm warning counts.
  const handleEventUpdated = useCallback(
    (updated: TournamentEvent) => {
      setEvents((prev) => {
        const before = (prev ?? []).find((e) => e.id === updated.id);
        const next = (prev ?? []).map((e) => (e.id === updated.id ? updated : e));
        const beforeIds = new Set((before?.shifts ?? []).map((s) => s.id));
        const afterIds = new Set(updated.shifts.map((s) => s.id));
        setShifts((cur) =>
          (cur ?? []).map((s) => {
            if (beforeIds.has(s.id) && !afterIds.has(s.id))
              return { ...s, event_count: Math.max(0, s.event_count - 1) };
            if (!beforeIds.has(s.id) && afterIds.has(s.id))
              return { ...s, event_count: s.event_count + 1 };
            return s;
          }),
        );
        return next;
      });
      // Detaching a shift from the last event on a pending track can purge it.
      loadTracks();
    },
    [loadTracks],
  );

  // Inline edits save one field at a time and swap the server's copy in, like
  // the events table — no optimistic write, so a rejected change never lands.
  const updateShift = useCallback(
    async (shift: TournamentShift, patch: Partial<TournamentShiftInput>) => {
      const saved = await tournamentShiftsApi.update(tournamentId, shift.id, patch);
      handleSaved([saved]);
    },
    [tournamentId, handleSaved],
  );

  const editContext = useMemo<ShiftEditContext | undefined>(
    () =>
      canManageEvents
        ? {
            // Select mode's click toggles the box, so the cells step aside.
            lockReason:
              archivedReason ?? (selectMode ? "Leave Select mode to edit in the table" : undefined),
            update: updateShift,
            tracks,
          }
        : undefined,
    [canManageEvents, archivedReason, selectMode, updateShift, tracks],
  );

  const { setPanel, clearPanel } = useSetLayoutPanel();

  // The editor doesn't render here — it's pushed into the layout shell's
  // panel slot, which floats it over <main> without a backdrop, leaving the
  // table clickable.
  useEffect(() => {
    // Same reason as the fetch above — an effect on this page now runs even
    // when the render below is the no-access card, and that page has no
    // panel to dock.
    if (!canManageEvents) return;
    if (events === null) return;
    const locked = !canManageEvents || isArchived;

    if (creatingNew) {
      setPanel(
        <ShiftPanel
          key={`new-${createKey}`}
          tournamentId={tournamentId}
          shift={null}
          tracks={tracks}
          events={events}
          defaultTrackId={filteredTrackId ?? soleTrackOf(tracks)?.id ?? null}
          locked={locked}
          onClose={clearCreatingNew}
          onDirtyChange={setPanelDirty}
          onSaved={(s) => handleSaved([s])}
          onDeleted={(id) => handleDeleted([id])}
          onEventUpdated={handleEventUpdated}
        />,
        SHIFT_PANEL_WIDTH,
      );
      return;
    }

    if (focusedId !== null) {
      // Not loaded is not the same as not there — see the same guard in
      // the events page. `shifts` is its own fetch, so the guard above (events)
      // does not cover it.
      if (shifts === null) return;
      const shift = shifts.find((s) => s.id === focusedId);
      if (!shift) {
        clearFocus();
        return;
      }
      // Keyed on the id so clicking another row remounts the panel — its
      // draft is seeded from props via useState, which wouldn't re-read.
      setPanel(
        <ShiftPanel
          key={shift.id}
          tournamentId={tournamentId}
          shift={shift}
          tracks={tracks}
          events={events}
          locked={locked}
          onClose={clearFocus}
          onDirtyChange={setPanelDirty}
          onSaved={(s) => handleSaved([s])}
          onDeleted={(id) => handleDeleted([id])}
          onEventUpdated={handleEventUpdated}
          onPrev={() => prevId !== null && focusItem(prevId)}
          onNext={() => nextId !== null && focusItem(nextId)}
          hasPrev={hasPrev}
          hasNext={hasNext}
        />,
        SHIFT_PANEL_WIDTH,
      );
      return;
    }

    // Select mode: one shift gets the full panel, several get the mass editor.
    if (massPanelOpen && selectedShifts.length === 1) {
      const shift = selectedShifts[0];
      setPanel(
        <ShiftPanel
          key={shift.id}
          tournamentId={tournamentId}
          shift={shift}
          tracks={tracks}
          events={events}
          locked={locked}
          onClose={clearSelection}
          onDirtyChange={setPanelDirty}
          onSaved={(s) => handleSaved([s])}
          onDeleted={(id) => handleDeleted([id])}
          onEventUpdated={handleEventUpdated}
        />,
        SHIFT_PANEL_WIDTH,
      );
      return;
    }

    if (massPanelOpen && selectedShifts.length > 1) {
      setPanel(
        <MassShiftEditor
          tournamentId={tournamentId}
          shifts={selectedShifts}
          tracks={tracks}
          onClose={clearSelection}
          onDirtyChange={setPanelDirty}
          onSaved={handleSaved}
        />,
        MASS_SHIFT_EDITOR_WIDTH,
      );
      return;
    }

    clearPanel();
  }, [
    creatingNew,
    createKey,
    focusedId,
    massPanelOpen,
    selectedShifts,
    clearSelection,
    shifts,
    events,
    tracks,
    filteredTrackId,
    tournamentId,
    canManageEvents,
    isArchived,
    prevId,
    nextId,
    hasPrev,
    hasNext,
    focusItem,
    clearFocus,
    clearCreatingNew,
    setPanelDirty,
    handleSaved,
    handleDeleted,
    handleEventUpdated,
    setPanel,
    clearPanel,
  ]);

  // Unmount only (e.g. switching away from this tab) — the panel belongs to
  // the layout, so leaving without this would strand it there.
  useEffect(() => clearPanel, [clearPanel]);

  // Every early return below sits after every hook above, which is the whole
  // constraint the flattening had to respect: a gate that returned before
  // them would change the hook order between renders.
  if (membershipLoading) {
    return <LoadingState />;
  }

  if (!canManageEvents) {
    return (
      <div>
        <CollapsibleHeader heading="Shifts" />
        <EmptyState
          card
          icon={<IconLock size={28} />}
          title="No access"
          description="You need the manage events permission to view this page."
        />
      </div>
    );
  }

  if (shifts === null || !viewReady) {
    return (
      <div>
        <CollapsibleHeader heading="Shifts" />
        <LoadingState />
      </div>
    );
  }

  // Permission alone decides whether write controls render; archiving only
  // locks them (see useArchiveLock).
  const canEdit = canManageEvents;
  // Blocked while the panel is dirty and clears whatever else is open —
  // otherwise this silently replaces an in-progress edit with a blank draft.
  const addShift = () =>
    startExternalFlow(() => {
      setCreatingNew(true);
      setCreateKey((k) => k + 1);
    });

  // Exact copies with "(copy)" on the label — same track and times, so the TD
  // edits the copies rather than re-entering everything.
  async function duplicateSelected() {
    setDuplicating(true);
    const outcomes = await Promise.allSettled(
      selectedShifts.map((s) =>
        tournamentShiftsApi.create(tournamentId, {
          track_id: s.track_id,
          label: `${s.label} (copy)`,
          start: s.start,
          end: s.end,
        }),
      ),
    );
    const created = outcomes.flatMap((o) => (o.status === "fulfilled" ? [o.value] : []));
    if (created.length > 0) handleSaved(created);
    const failed = outcomes.length - created.length;
    if (failed > 0) show(`Duplicated ${created.length}, ${failed} failed.`, "error");
    else show(`Duplicated ${created.length} shift${created.length === 1 ? "" : "s"}.`);
    setDuplicating(false);
  }

  // The default chain isn't shown as a header state — it's the absence of a
  // choice, and clicking replaces it (see cycleSortRule).
  const headerSortRules = sameSortRules(sortRules, DEFAULT_SHIFT_SORT) ? [] : sortRules;
  const sortableHeader = (
    field: ShiftSortField,
    label: string,
    align: "start" | "center" = "start",
  ) => {
    const index = headerSortRules.findIndex((rule) => rule.field === field);
    return (
      <span
        style={{
          display: "flex",
          minWidth: 0,
          justifyContent: align === "start" ? "flex-start" : "center",
        }}
      >
        <SortableHeader
          label={label}
          align={align}
          rule={
            index < 0 ? null : { direction: headerSortRules[index].direction, position: index + 1 }
          }
          showPosition={headerSortRules.length > 1}
          onClick={() => applySort(cycleSortRule(sortRules, field, DEFAULT_SHIFT_SORT))}
        />
      </span>
    );
  };

  return (
    <div>
      <CollapsibleHeader
        heading="Shifts"
        subheading={zoneHint(timeZone, tournamentDays[0]) ?? undefined}
      />

      {loadError && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
            marginBottom: "10px",
          }}
        >
          {loadError}
        </p>
      )}

      {/* Only the tracks these shifts are actually on. */}
      <PendingTrackBanner tracks={shiftTracks} subject="shifts" />

      {/* Same layout as the events toolbar: search and view controls on the
          left, the one create action on the right. */}
      {shifts.length > 0 && (
        <div
          ref={toolbarRef}
          style={{
            display: "flex",
            alignItems: "flex-end",
            justifyContent: "space-between",
            gap: "10px",
            marginBottom: "12px",
            flexWrap: "wrap",
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "flex-end",
              gap: "10px",
              flexWrap: "wrap",
              flex: "1 1 auto",
              minWidth: 0,
            }}
          >
            {/* Grows into the room the toolbar leaves, and gives it back first. */}
            <div style={{ flex: "1 1 220px", minWidth: "180px", maxWidth: "460px" }}>
              <Input
                aria-label="Search shifts"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                onClear={() => setSearch("")}
                placeholder="Search shift name"
                icon={<IconSearch size={14} />}
                font="sans"
                size="md"
                variant="secondary"
                fullWidth
              />
            </div>
            <FilterButton
              iconOnly={compactToolbar}
              count={countActiveConditions(filter)}
              onOpen={() => setShowFilterModal(true)}
              onClear={() => applyFilter(emptyFilter())}
              saved={savedFilters}
              applied={filter}
              onApplySaved={applyFilter}
              hotkey
            />
            <SortButton
              iconOnly={compactToolbar}
              active={!sameSortRules(sortRules, DEFAULT_SHIFT_SORT)}
              onOpen={() => setShowSortModal(true)}
              onReset={() => applySort(DEFAULT_SHIFT_SORT)}
            />
            {canEdit && (
              <Button
                type="button"
                variant={selectMode ? "primary" : "secondary"}
                size="md"
                onClick={toggleSelectMode}
                disabled={panelDirty || isArchived}
                title={
                  archivedReason ?? (panelDirty ? "Save or discard your changes first" : undefined)
                }
              >
                Select
              </Button>
            )}
          </div>
          {canEdit && (
            <Button
              type="button"
              variant="primary"
              size="md"
              iconOnly={compactToolbar}
              onClick={addShift}
              disabled={isArchived}
              title={archivedReason ?? (compactToolbar ? "Add shift" : undefined)}
            >
              <IconPlus size={14} />
              {!compactToolbar && " Add shift"}
            </Button>
          )}
        </div>
      )}

      {shifts.length === 0 ? (
        <EmptyState
          card
          icon={<IconCalendar size={28} />}
          title="No shifts yet"
          description="Shifts are time windows you can attach to events, like &ldquo;Morning — 8am to noon&rdquo;. Each one belongs to a competition day."
          action={
            canEdit ? (
              <Button
                type="button"
                variant="primary"
                size="sm"
                onClick={addShift}
                disabled={isArchived}
                title={archivedReason}
              >
                <IconPlus size={12} /> Add shift
              </Button>
            ) : undefined
          }
        />
      ) : (
        <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
          {/* One grid owns the tracks; header and rows are subgrids of it, so
              toggling Select mode resolves the template once instead of once
              per row. */}
          <div
            className={`${table.table} ${table.animatedTracks}`}
            style={{ gridTemplateColumns: shiftGridColumns(selectMode, showTrack) }}
            // Arrow keys move between cells (see gridNav); Tab still walks the same stops.
            onKeyDown={handleGridArrows}
          >
            <div ref={stickyHeader} className={table.header}>
              <span
                className={`${table.collapsible} ${selectMode ? "" : table.collapsed}`}
                style={{ display: "flex", justifyContent: "center" }}
                title={panelDirty ? "Save or discard your changes first" : undefined}
              >
                <Checkbox
                  checked={
                    visibleShifts.length > 0 && visibleShifts.every((s) => selectedIds.has(s.id))
                  }
                  locked={panelDirty}
                  onChange={(checked) =>
                    toggleSelectAll(
                      visibleShifts.map((s) => s.id),
                      checked,
                    )
                  }
                />
              </span>
              {sortableHeader("label", `Shifts — ${visibleShifts.length}`)}
              {showTrack && sortableHeader("track", "Track")}
              {sortableHeader("date", "Date")}
              {sortableHeader("start", "Start")}
              {sortableHeader("end", "End")}
              {sortableHeader("duration", "Duration")}
              {sortableHeader("events", "Events", "center")}
              <span />
            </div>

            {visibleShifts.length === 0 && (
              <EmptyState
                title="No matching shifts"
                description="Try adjusting your search or filters."
              />
            )}
            {visibleShifts.map((shift) => (
              <ShiftRow
                key={shift.id}
                shift={shift}
                track={trackById(shift.track_id)}
                showTrack={showTrack}
                focused={focusedId === shift.id}
                canEdit={canEdit}
                deleteLockedReason={archivedReason}
                onClick={() => focusItem(shift.id)}
                onDelete={() => setDeleteTargets([shift])}
                selectMode={selectMode}
                selected={selectedIds.has(shift.id)}
                selectionLocked={panelDirty}
                onToggleSelect={() =>
                  toggleSelected(
                    shift.id,
                    visibleShifts.map((s) => s.id),
                  )
                }
                edit={editContext}
              />
            ))}
          </div>
        </Card>
      )}

      {/* Stays up while boxes are checked; Edit is what opens a panel. */}
      <SelectionBar
        visible={selectMode && !massPanelOpen}
        count={selectedIds.size}
        onEdit={openMassPanel}
        onCancel={toggleSelectMode}
        actions={
          <>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title="Duplicate selected"
              disabled={selectedIds.size === 0}
              loading={duplicating}
              onClick={duplicateSelected}
            >
              <IconCopy size={13} />
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title="Delete selected"
              disabled={selectedIds.size === 0}
              onClick={() => setDeleteTargets(selectedShifts)}
            >
              <IconTrash size={13} style={{ color: "var(--color-danger)" }} />
            </Button>
          </>
        }
      />

      {showSortModal && (
        <SortModal
          title="Sort shifts"
          fields={
            showTrack ? SHIFT_SORT_OPTIONS : SHIFT_SORT_OPTIONS.filter((o) => o.value !== "track")
          }
          rules={sortRules}
          defaults={DEFAULT_SHIFT_SORT}
          tiebreakLabel={SHIFT_SORT_TIEBREAK}
          onApply={(next) => applySort(next as SortRule<ShiftSortField>[])}
          onClose={() => setShowSortModal(false)}
        />
      )}

      {showFilterModal && (
        <FilterBuilderModal
          title="Filter shifts"
          fields={filterFields}
          filter={filter}
          saved={savedFilters}
          onApply={applyFilter}
          onClose={() => setShowFilterModal(false)}
        />
      )}

      {deleteTargets && (
        <DeleteShiftModal
          tournamentId={tournamentId}
          shifts={deleteTargets}
          onClose={() => setDeleteTargets(null)}
          onDeleted={handleDeleted}
        />
      )}
    </div>
  );
}

/** What an editable shift cell needs from the page. Absent = the table is read-only. */
interface ShiftEditContext {
  /** Page-wide reason the cells are locked; the row adds "open in the panel" itself. */
  lockReason?: string;
  /** Saves one change. Rejects with the server's message, which the cell shows. */
  update: (shift: TournamentShift, patch: Partial<TournamentShiftInput>) => Promise<void>;
  /** Every competition day, pending ones included — the row narrows to what it can move to. */
  tracks: TournamentTrack[];
}

const LABEL_TEXT = { fontFamily: "var(--font-sans)", fontSize: "13px", fontWeight: 500 } as const;
const DATE_TEXT = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  whiteSpace: "nowrap",
} as const;
const TIME_TEXT = {
  fontFamily: "var(--font-mono)",
  fontSize: "12px",
  fontWeight: 400,
  color: "var(--color-text-secondary)",
} as const;
const TIME_HINT = "try 930, 9:30a, or 14:15";

/** Both ends moved by whole days so `start` lands on `day`, each keeping its
 *  own clock time — per end, not by milliseconds, so a DST change between
 *  the two days can't shift the times by an hour. */
function moveToDay(
  shift: TournamentShift,
  day: string,
  timeZone: string,
): { start: string; end: string } {
  const offset = Math.round(
    (Date.parse(day) - Date.parse(toDateInput(shift.start, timeZone))) / 86400000,
  );
  const move = (iso: string) => {
    const d = new Date(`${toDateInput(iso, timeZone)}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() + offset);
    return fromDayAndTime(d.toISOString().slice(0, 10), toTimeInput(iso, timeZone), timeZone)!;
  };
  return { start: move(shift.start), end: move(shift.end) };
}

/** Same rule as ShiftPanel: keep the date if the new track has it, else its first day. */
function moveToTrack(
  shift: TournamentShift,
  track: TournamentTrack,
  timeZone: string,
): Partial<TournamentShiftInput> {
  const days = trackDays(track);
  const day = toDateInput(shift.start, timeZone);
  if (days.length === 0 || days.includes(day)) return { track_id: track.id };
  return { track_id: track.id, ...moveToDay(shift, days[0], timeZone) };
}

// Label, track, date and times edit in place; everything else (events,
// delete confirm) stays in the panel, which a click outside those cells opens.
function ShiftRow({
  shift,
  track,
  showTrack,
  focused,
  canEdit,
  deleteLockedReason,
  onClick,
  onDelete,
  selectMode,
  selected,
  selectionLocked,
  onToggleSelect,
  edit,
}: {
  shift: TournamentShift;
  /** Undefined only while the catalog is still loading. */
  track: TournamentTrack | undefined;
  showTrack: boolean;
  focused: boolean;
  canEdit: boolean;
  deleteLockedReason?: string;
  onClick: () => void;
  onDelete: () => void;
  selectMode: boolean;
  selected: boolean;
  /** Open panel has unsaved changes — focus and selection are frozen until it resolves. */
  selectionLocked: boolean;
  onToggleSelect: () => void;
  /** Given, the cells edit in place. */
  edit?: ShiftEditContext;
}) {
  const { timeZone } = useTournament();
  // In select mode a click toggles the box; otherwise it opens the panel.
  const handleRowClick = selectionLocked ? undefined : selectMode ? onToggleSelect : onClick;
  const highlighted = selectMode ? selected : focused;
  const lockedTitle = selectionLocked ? "Save or discard your changes first" : undefined;
  // The panel's draft and a cell save would overwrite each other.
  const lockReason = edit?.lockReason ?? (focused ? "Being edited in the panel" : undefined);

  // Locked keeps the same EditableText, just inert, so text doesn't shift
  // when the row opens in the panel.
  const guard = (content: ReactNode) =>
    lockReason ? (
      <LockedCell align="start">{content}</LockedCell>
    ) : (
      <CellGuard align="start">{content}</CellGuard>
    );

  const labelCell = edit
    ? guard(
        <EditableText
          value={shift.label}
          // Empty reaches onSave so it can say Required, like the panel, rather
          // than silently reverting.
          allowEmpty
          onSave={(label) => {
            if (!label) throw new Error("Required");
            return edit.update(shift, { label });
          }}
          locked={!!lockReason}
          errorToast
          textStyle={LABEL_TEXT}
          title={lockReason ?? "Click to rename"}
        />,
      )
    : shift.label;

  const badge = (
    <Badge
      variant={track?.is_archived ? "warning" : "default"}
      title={track?.is_archived ? PENDING_TRACK_NOTE : undefined}
    >
      {track?.name ?? "—"}
    </Badge>
  );
  // A pending-delete track can't take a shift (409), so it's only listed as
  // the one this shift is already on.
  const trackOptions =
    edit?.tracks
      .filter((t) => !t.is_archived || t.id === shift.track_id)
      .map((t) => ({ value: String(t.id), label: t.name })) ?? [];

  const days = trackDays(track);
  const dateText = (
    <span style={DATE_TEXT}>{formatDayLabel(toDateInput(shift.start, timeZone))}</span>
  );

  const timeCell = (which: "start" | "end") => {
    const iso = shift[which];
    const hhmm = toTimeInput(iso, timeZone);
    const display = formatTimeOfDay(hhmm);
    if (!edit) return <span style={TIME_TEXT}>{display}</span>;
    return guard(
      <EditableText
        value={display}
        locked={!!lockReason}
        errorToast
        textStyle={TIME_TEXT}
        title={lockReason ?? `Click to edit — ${TIME_HINT}`}
        onSave={async (typed) => {
          const parsed = parseLooseTime(typed, hhmm);
          if (!parsed) throw new Error(`Couldn't read that time — ${TIME_HINT}`);
          if (parsed === hhmm) return;
          // The day stays the shift's own; Date is its own cell.
          const next = fromDayAndTime(toDateInput(iso, timeZone), parsed, timeZone)!;
          // The panel's check, against the end this edit leaves alone.
          if (which === "start" && new Date(next) >= new Date(shift.end))
            throw new Error("Must be before the end.");
          if (which === "end" && new Date(next) <= new Date(shift.start))
            throw new Error("Must be after the start.");
          await edit.update(shift, { [which]: next });
        }}
      />,
    );
  };

  return (
    <div
      className={table.row}
      data-nav-row
      data-active={highlighted ? "true" : undefined}
      data-pending={track?.is_archived ? "true" : undefined}
      onClick={handleRowClick}
      // A Shift-click selects a range of rows, not the text between them.
      onMouseDown={selectMode ? (e) => e.shiftKey && e.preventDefault() : undefined}
      {...rowActivation(handleRowClick)}
      title={lockedTitle}
      style={{ cursor: selectionLocked ? "not-allowed" : "pointer" }}
    >
      <span
        className={`${table.collapsible} ${selectMode ? "" : table.collapsed}`}
        style={{ display: "flex", justifyContent: "center" }}
        onClick={(e) => e.stopPropagation()}
      >
        <Checkbox checked={selected} locked={selectionLocked} onChange={onToggleSelect} />
      </span>
      <span data-nav-col="label" style={{ ...LABEL_TEXT, whiteSpace: "nowrap" }}>
        {labelCell}
      </span>
      {showTrack && (
        <span data-nav-col="track" style={{ display: "flex", minWidth: 0 }}>
          {edit && track ? (
            <SelectCell
              display={badge}
              value={String(shift.track_id)}
              options={trackOptions}
              lockReason={lockReason}
              align="start"
              onPick={async (id) => {
                const next = edit.tracks.find((t) => t.id === Number(id));
                if (next) await edit.update(shift, moveToTrack(shift, next, timeZone));
              }}
            />
          ) : (
            badge
          )}
        </span>
      )}
      {/* Only a multi-day track has another day to move to. */}
      <span data-nav-col="date" style={{ display: "flex", minWidth: 0 }}>
        {edit && days.length > 1 ? (
          <SelectCell
            display={dateText}
            value={toDateInput(shift.start, timeZone)}
            options={days.map((d) => ({ value: d, label: formatDayLabel(d) }))}
            lockReason={lockReason}
            align="start"
            onPick={(day) => edit.update(shift, moveToDay(shift, day, timeZone))}
          />
        ) : (
          dateText
        )}
      </span>
      <span data-nav-col="start" style={{ display: "flex", minWidth: 0 }}>
        {timeCell("start")}
      </span>
      <span data-nav-col="end" style={{ display: "flex", minWidth: 0 }}>
        {timeCell("end")}
      </span>
      <span data-nav-col="duration" style={TIME_TEXT}>
        {formatSpan(shift.start, shift.end)}
      </span>
      <span
        data-nav-col="events"
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "12px",
          color: "var(--color-text-tertiary)",
          textAlign: "center",
        }}
      >
        {shift.event_count}
      </span>
      {/* Opening is the row's own click; delete keeps its own confirm. */}
      <div
        data-nav-col="actions"
        style={{ display: "flex", justifyContent: "center", gap: "4px" }}
        onClick={(e) => e.stopPropagation()}
      >
        {canEdit && (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            onClick={onDelete}
            disabled={!!deleteLockedReason}
            title={deleteLockedReason ?? "Delete shift"}
          >
            <IconTrash size={13} style={{ color: "var(--color-danger)" }} />
          </Button>
        )}
      </div>
    </div>
  );
}
