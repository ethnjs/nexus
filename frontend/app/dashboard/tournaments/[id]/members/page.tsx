"use client";

import { useParams } from "next/navigation";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ExportButton } from "@/components/tournament/exports/ExportButton";
import { ImportFormModal } from "@/components/tournament/forms/ImportFormModal";
import { AddGuestPanel } from "@/components/tournament/members/AddGuestPanel";
import { InviteMembersModal } from "@/components/tournament/members/InviteMembersModal";
import { MakeGuestsModal } from "@/components/tournament/members/MakeGuestsModal";
import { MEMBER_PANEL_WIDTH, MemberPanel } from "@/components/tournament/members/MemberPanel";
import { memberStatusBadges } from "@/components/tournament/members/MemberStatusBadges";
import styles from "@/components/tournament/members/MembersTable.module.css";
import {
  COLUMN_WIDTHS,
  type MemberColumn,
  resolveColumns,
} from "@/components/tournament/members/memberColumns";
import { memberFilterFields } from "@/components/tournament/members/memberFilterFields";
import { RemoveMemberModal } from "@/components/tournament/members/RemoveMemberModal";
import { RemoveMembersModal } from "@/components/tournament/members/RemoveMembersModal";
import { SelfRemoveRedirectModal } from "@/components/tournament/members/SelfRemoveRedirectModal";
import { TableColumnsModal } from "@/components/tournament/members/TableColumnsModal";
import {
  MASS_ROLE_EDITOR_WIDTH,
  MassRoleEditor,
} from "@/components/tournament/roles/MassRoleEditor";
import { RolesCell } from "@/components/tournament/roles/RolesCell";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Checkbox } from "@/components/ui/Checkbox";
import { CollapsibleHeader } from "@/components/ui/CollapsibleHeader";
import { DisplayButton } from "@/components/ui/DisplayButton";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import {
  IconGuest,
  IconLock,
  IconMail,
  IconMembers,
  IconPlus,
  IconSearch,
  IconTrash,
  IconUpload,
} from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { SelectionBar } from "@/components/ui/SelectionBar";
import { SortableHeader } from "@/components/ui/SortableHeader";
import { SortButton } from "@/components/ui/SortButton";
import { SortModal } from "@/components/ui/SortModal";
import { SplitButton } from "@/components/ui/SplitButton";
import {
  ApiError,
  type DisplayConfig,
  type DisplayConfigCatalogItem,
  type DisplayConfigSurface,
  displayConfigApi,
  type FilterGroup,
  type FilterOptionGroup,
  type FormListItem,
  formsApi,
  type MembershipFull,
  membersApi,
  type Role,
  rolesApi,
} from "@/lib/api";
import { MEMBERS_TABLE } from "@/lib/displayConfigSurfaces";
import { countActiveConditions, emptyFilter } from "@/lib/filters/model";
import { useMemberFilterOptions } from "@/lib/filters/useMemberFilterOptions";
import { useSavedFilters } from "@/lib/filters/useSavedFilters";
import {
  DEFAULT_MEMBER_SORT,
  isMemberSortField,
  legacyMemberSortRules,
  MEMBER_SORT_TIEBREAK,
  type MemberSortField,
  memberSortDataMissing,
  memberSortOptions,
  memberSortTiebreak,
  memberSortValue,
} from "@/lib/memberSort";
import { matchesMemberSearch } from "@/lib/membershipDisplay";
import { persistSurfaceView } from "@/lib/persistSurfaceView";
import { useMemberRoleLock } from "@/lib/roles/useMemberRoleLock";
import { rowActivation } from "@/lib/rowActivation";
import {
  cycleSortRule,
  type SortRule,
  sameSortRules,
  sortRows,
  sortRulesFromStored,
  sortRulesToStored,
} from "@/lib/sorting";
import { stickyHeader } from "@/lib/stickyHeader";
import { ARCHIVED_REASON } from "@/lib/useArchiveLock";
import { useAuth } from "@/lib/useAuth";
import { useElementNarrowerThan } from "@/lib/useElementNarrowerThan";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";
import { useMyMembership } from "@/lib/useMyMembership";
import { usePanelSelection } from "@/lib/usePanelSelection";
import { useInitialPanelId, usePanelUrlSync } from "@/lib/usePanelUrl";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";
import { useTournament } from "@/lib/useTournament";

// Always present as a grid track (never conditionally added/removed) so its
// width can transition between 0 and full instead of popping in — animating
// grid-template-columns only works when the track count stays constant.
const SELECT_COLUMN_WIDTH = "28px";

// Mirrors the backend's DEFAULT_COLUMNS — what a tournament with nothing
// saved shows, i.e. roughly the table as it was before it became configurable.
const DEFAULT_TABLE_COLUMNS = ["email", "phone", "account_age", "joined", "method"];

// Select / Name / ...configured columns... / Roles / Actions. Name, roles and
// actions aren't configurable: they're the row's identity and its controls,
// not data a TD would turn off.
function memberColumns(selectMode: boolean, columns: MemberColumn[]) {
  return [
    selectMode ? SELECT_COLUMN_WIDTH : "0px",
    COLUMN_WIDTHS.name,
    ...columns.map((column) => column.width),
    COLUMN_WIDTHS.roles,
    COLUMN_WIDTHS.actions,
  ].join(" ");
}

const DIRTY_TITLE = "Save or discard your changes first";

function memberName(m: MembershipFull): string {
  return `${m.user.first_name ?? ""} ${m.user.last_name ?? ""}`.trim() || (m.user.email ?? "");
}

// memo'd because the parent re-renders on every keystroke in Search, every
// selection change and every panel re-registration. Without it each of those
// re-rendered every row's AvatarCircle, Tooltip and RolesCell subtree. All
// callback props below are id-based and reference-stable in the parent, which
// is what makes the memo actually hold.
const MemberRow = memo(function MemberRow({
  tournamentId,
  membership,
  allRoles,
  canTouchRole,
  canGrantRole,
  locked,
  lockedReason,
  isSelf,
  isArchived,
  onUpdated,
  onFocus,
  onRemove,
  onSelfRemove,
  selectMode,
  selected,
  selectionLocked,
  onToggleSelect,
  focused,
  rolesReadOnly,
  columns,
}: {
  tournamentId: number;
  membership: MembershipFull;
  allRoles: Role[];
  canTouchRole: (role: Role) => boolean;
  canGrantRole: (role: Role) => boolean;
  /** Shared gate for both role editing and removal — mirrors the backend's validate_member_target: archived, target is the tournament owner, or target outranks the actor. */
  locked: boolean;
  /** Which of those it was, for the roles cell's locked add control. */
  lockedReason?: string;
  /** This row is the current user's own membership — removal always redirects to the General Settings leave flow instead of using this gate. */
  isSelf: boolean;
  /** Archived tournaments hide the remove control entirely rather than showing it disabled. */
  isArchived: boolean;
  onUpdated: (updated: MembershipFull) => void;
  onFocus: (id: number) => void;
  onRemove: (membership: MembershipFull) => void;
  onSelfRemove: (membership: MembershipFull) => void;
  selectMode: boolean;
  selected: boolean;
  /** Open panel has unsaved changes — switching focus/selection is frozen until it resolves. */
  selectionLocked: boolean;
  onToggleSelect: (id: number) => void;
  /** This row is the one currently shown in the single-member panel. */
  focused: boolean;
  /** This row's roles are open in the docked panel — don't offer a second, inline way to edit the same thing. */
  rolesReadOnly: boolean;
  /** The configured columns, already resolved from the saved display config. */
  columns: MemberColumn[];
}) {
  const { user } = membership;
  const name = `${user.first_name ?? ""} ${user.last_name ?? ""}`.trim() || "—";

  // The row itself is the way in: a click toggles the box in Select mode and
  // opens (or switches) the panel otherwise. Frozen while the panel is dirty.
  const handleRowClick = selectionLocked
    ? undefined
    : selectMode
      ? () => onToggleSelect(membership.id)
      : () => onFocus(membership.id);
  const highlighted = selectMode ? selected : focused;
  const lockedTitle = selectionLocked ? DIRTY_TITLE : undefined;

  return (
    <div
      className={styles.row}
      // Hover is styled in CSS; only the "this row is the open one" state
      // needs to reach the stylesheet from React.
      data-active={highlighted ? "true" : undefined}
      onClick={handleRowClick}
      // A Shift-click selects a range of rows, not the text between them.
      onMouseDown={selectMode ? (e) => e.shiftKey && e.preventDefault() : undefined}
      {...rowActivation(handleRowClick)}
      title={lockedTitle}
      style={{ cursor: selectionLocked ? "not-allowed" : "pointer" }}
    >
      <span
        className={`${styles.collapsible} ${selectMode ? "" : styles.collapsed}`}
        style={{ display: "flex", justifyContent: "center" }}
        onClick={(e) => e.stopPropagation()}
      >
        <Checkbox
          checked={selected}
          locked={selectionLocked}
          onChange={() => onToggleSelect(membership.id)}
        />
      </span>
      <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
        <AvatarCircle user={user} size="sm" />
        <span
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            fontWeight: 500,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          {name}
        </span>
        {memberStatusBadges(membership)}
      </div>
      {columns.map((column) => (
        <div
          key={column.key}
          style={{
            minWidth: 0,
            display: "flex",
            justifyContent: column.align === "start" ? "flex-start" : "center",
          }}
        >
          {column.render(membership)}
        </div>
      ))}
      {/* Stops row clicks only for a chip, a button or the open picker — the
          bare space around the chips still opens the panel. */}
      <div
        className={styles.rolesCell}
        onClick={(e) => {
          if ((e.target as HTMLElement).closest("[data-chip], [data-popover-panel], button"))
            e.stopPropagation();
        }}
      >
        <RolesCell
          tournamentId={tournamentId}
          membership={membership}
          allRoles={allRoles}
          canTouchRole={canTouchRole}
          canGrantRole={canGrantRole}
          locked={locked}
          lockedReason={lockedReason}
          readOnly={rolesReadOnly}
          emptyLabel="None"
          addButtonOnHover
          onUpdated={onUpdated}
        />
      </div>
      <div
        className={styles.actionsCell}
        style={{ display: "flex", justifyContent: "center", gap: "4px" }}
        onClick={(e) => e.stopPropagation()}
      >
        <Button
          type="button"
          variant="secondary"
          size="sm"
          iconOnly
          title={
            isArchived
              ? ARCHIVED_REASON
              : isSelf
                ? "Leave tournament"
                : locked
                  ? "You can't remove this member."
                  : "Remove member"
          }
          disabled={isArchived || (!isSelf && locked)}
          onClick={() => (isSelf ? onSelfRemove(membership) : onRemove(membership))}
        >
          <IconTrash size={13} style={{ color: "var(--color-danger)" }} />
        </Button>
      </div>
    </div>
  );
});

export default function MembersPage() {
  const params = useParams();
  const tournamentId = Number(params.id);

  // Filters aren't in the URL — they're saved server-side in this viewer's
  // display config, which already survives a refresh.
  const initialMemberId = useInitialPanelId("member");

  const { user: currentUser } = useAuth();
  const { selectedTournament, isSimple } = useTournament();
  const { membership: myMembership, hasPermission } = useMyMembership();
  const [importing, setImporting] = useState(false);
  // The tournament's import forms, which the Import button's menu opens.
  const [importForms, setImportForms] = useState<FormListItem[]>([]);
  const {
    canManageMembers,
    isArchived,
    membershipLoading,
    canTouchRole,
    canGrantRole,
    canEditMember,
    memberLockReason,
  } = useMemberRoleLock();
  // An import makes a form as well as members, so it needs both permissions, as on Forms.
  const canImport =
    canManageMembers &&
    (currentUser?.role === "admin" || !!myMembership?.is_owner || hasPermission("manage_forms"));
  const loadImportForms = useCallback(() => {
    formsApi
      .listForTournament(tournamentId)
      .then((forms) => setImportForms(forms.filter((form) => form.kind === "import")))
      .catch(() => {});
  }, [tournamentId]);
  useEffect(() => {
    if (canImport) loadImportForms();
  }, [canImport, loadImportForms]);

  const [members, setMembers] = useState<MembershipFull[] | null>(null);
  const [allRoles, setAllRoles] = useState<Role[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Unfiltered roster size. `members` is already server-filtered, so it
  // can't supply the "of N" half of the count.
  const [totalMembers, setTotalMembers] = useState<number | null>(null);
  // Bumped when the browser tab regains focus, so collaborators' changes show up.
  const [refreshKey, setRefreshKey] = useState(0);
  useRefetchOnFocus(() => setRefreshKey((k) => k + 1));
  const [search, setSearch] = useState("");
  // Committed filters only — the modal keeps its own draft until Apply.
  // Filters, sort and columns are all this viewer's own display config now,
  // so they arrive in the one GET below and are written back by persistView.
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const {
    options: filterOptions,
    error: filterOptionsError,
    load: loadFilterOptions,
  } = useMemberFilterOptions(tournamentId);
  const savedFilters = useSavedFilters(MEMBERS_TABLE, tournamentId);
  // The whole config as last read, so a write can lay this surface's view
  // state over the other surfaces instead of replacing them.
  const [viewReady, setViewReady] = useState(false);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const [showTableColumnsModal, setShowTableColumnsModal] = useState(false);
  // Bumped on save so the open MemberPanel remounts and refetches with the
  // just-changed hidden set — its own effect only re-runs on id changes.
  const [displayConfigVersion, setDisplayConfigVersion] = useState(0);
  // null = nothing saved, so use DEFAULT_TABLE_COLUMNS. An empty array is a
  // real answer ("show no data columns") and must not fall back.
  const [columnKeys, setColumnKeys] = useState<string[] | null>(null);
  const [columnCatalog, setColumnCatalog] = useState<DisplayConfigCatalogItem[]>([]);
  // Saved with the filters, and for the same reason: a coordinator who sorts
  // by last name is still sorting by last name tomorrow, on any device.
  const [sortRules, setSortRules] = useState<SortRule<MemberSortField>[]>(DEFAULT_MEMBER_SORT);
  const [showSortModal, setShowSortModal] = useState(false);
  // Each track's preference events, for the per-event sorts. From the filter
  // options, fetched the first time the Sort modal opens — nothing else here needs them.
  const [eventPrefGroups, setEventPrefGroups] = useState<FilterOptionGroup[] | null>(null);
  // Labelled buttons until the toolbar runs out of room, then icons.
  const [toolbarRef, compactToolbar] = useElementNarrowerThan<HTMLDivElement>(900);

  const [removeTarget, setRemoveTarget] = useState<MembershipFull | null>(null);
  const [selfRemoveTarget, setSelfRemoveTarget] = useState<MembershipFull | null>(null);
  const [bulkRemoveOpen, setBulkRemoveOpen] = useState(false);
  const [inviting, setInviting] = useState(false);
  const [makingGuests, setMakingGuests] = useState(false);

  // The panel flows ("Expand" a single member, Select mode, or adding a
  // guest) and the dirty gate that freezes them, shared with the Events tab.
  const [addingGuest, setAddingGuest] = useState(false);
  const {
    focusedId,
    selectMode,
    selectedIds,
    massPanelOpen,
    panelDirty,
    setPanelDirty,
    focusItem,
    toggleSelectMode,
    toggleSelected,
    toggleSelectAll,
    openMassPanel,
    clearFocus,
    clearSelection,
    forgetItem,
    startExternalFlow,
    getPrevNext,
  } = usePanelSelection({
    initialFocusedId: initialMemberId,
    onClearExternal: () => setAddingGuest(false),
  });

  usePanelUrlSync("member", focusedId);

  // useMemberRoleLock hands back fresh closures every render, which would
  // re-register the docked panel in a loop if they went straight into the
  // effect's deps. These wrappers are stable and read the latest ones.
  const roleLockRef = useRef({ canTouchRole, canGrantRole, canEditMember });
  useEffect(() => {
    roleLockRef.current = { canTouchRole, canGrantRole, canEditMember };
  });
  const canTouchRoleStable = useCallback(
    (role: Role) => roleLockRef.current.canTouchRole(role),
    [],
  );
  const canGrantRoleStable = useCallback(
    (role: Role) => roleLockRef.current.canGrantRole(role),
    [],
  );
  const canEditMemberStable = useCallback(
    (target: MembershipFull) => roleLockRef.current.canEditMember(target),
    [],
  );

  // Same ref trick, for a different reason: toggleSelected's identity changes
  // every time the selection does, and focusItem's whenever the dirty flag
  // does. Handed straight to a memo'd MemberRow those would defeat the memo
  // and re-render every row on each checkbox click.
  const selectionRef = useRef({ focusItem, toggleSelected });
  useEffect(() => {
    selectionRef.current = { focusItem, toggleSelected };
  });
  // The visible rows in display order, for a Shift range — set once they're sorted below.
  const visibleOrderRef = useRef<number[]>([]);
  const focusItemStable = useCallback((id: number) => selectionRef.current.focusItem(id), []);
  const toggleSelectedStable = useCallback(
    (id: number) => selectionRef.current.toggleSelected(id, visibleOrderRef.current),
    [],
  );

  // Held until the saved filters have been read: filtering runs server-side,
  // so firing on the initial empty state would put an unfiltered request in
  // flight alongside the filtered one — and the unfiltered one, being the
  // bigger query, tends to land second and win.
  useEffect(() => {
    if (!canManageMembers || !viewReady) return;
    // A filter change mid-flight has the same race on a smaller scale, so a
    // superseded response is dropped rather than allowed to overwrite.
    let current = true;
    membersApi
      .query(tournamentId, {
        surface: MEMBERS_TABLE,
        filter,
      })
      .then((rows) => {
        if (current) setMembers(rows);
      })
      .catch((e) => {
        if (current) setLoadError(e instanceof ApiError ? e.message : "Failed to load members.");
      });
    rolesApi
      .list(tournamentId)
      .then((roles) => {
        if (current) setAllRoles(roles);
      })
      .catch(() => setAllRoles([]));
    return () => {
      current = false;
    };
  }, [tournamentId, canManageMembers, viewReady, displayConfigVersion, filter, refreshKey]);

  // Identity-only (fields: []) since only the length is used.
  useEffect(() => {
    if (!canManageMembers) return;
    let current = true;
    membersApi
      .query(tournamentId, { fields: [] })
      .then((rows) => {
        if (current) setTotalMembers(rows.length);
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [tournamentId, canManageMembers, refreshKey]);

  // This viewer's saved view of the table — columns, filters and sort — plus
  // the catalog that names each column key. Both halves are needed before a
  // column can render: the config says which, the catalog says what to call
  // them. Filters gate the roster fetch below, so this has to land first.
  useEffect(() => {
    if (!canManageMembers) return;
    Promise.all([
      displayConfigApi.get(tournamentId).catch(() => ({}) as DisplayConfig),
      displayConfigApi.getCatalog(tournamentId).catch(() => null),
    ]).then(([config, catalog]) => {
      const surface = config?.[MEMBERS_TABLE];
      setColumnKeys(surface?.columns ?? null);
      setColumnCatalog(catalog?.columns ?? []);
      // Only on the first load: a re-read after a Display save must not
      // stomp filters the coordinator changed while that modal was open.
      setViewReady((already) => {
        if (already) return true;
        setFilter(surface?.filter ?? emptyFilter());
        // A chain whose every field has since been dropped is no chain.
        const stored = surface?.sorts
          ? sortRulesFromStored(surface.sorts, isMemberSortField)
          : null;
        setSortRules(
          stored && stored.length > 0
            ? stored
            : (legacyMemberSortRules(surface?.sort) ?? DEFAULT_MEMBER_SORT),
        );
        return true;
      });
    });
  }, [tournamentId, canManageMembers, displayConfigVersion]);

  // Write-back for the view state this page owns (filters, sort, a reset of
  // columns) — see persistSurfaceView for why it re-reads first.
  const persistView = useCallback(
    (patch: Partial<DisplayConfigSurface>) =>
      persistSurfaceView(tournamentId, MEMBERS_TABLE, patch),
    [tournamentId],
  );

  const applyFilter = useCallback(
    (next: FilterGroup) => {
      setFilter(next);
      persistView({ filter: next });
    },
    [persistView],
  );

  const openFilterModal = useCallback(() => {
    setShowFilterModal(true);
    loadFilterOptions();
  }, [loadFilterOptions]);

  // Clears the legacy `sort` as it writes the chain, so the two never disagree.
  // The roster only carries the data its saved columns and sorts need, so a
  // sort by something the rows lack (onboarding with no Onboarding column)
  // reloads them once the server has the new sort to read.
  const applySort = useCallback(
    (next: SortRule<MemberSortField>[]) => {
      setSortRules(next);
      const sample = members?.[0];
      const missing = !!sample && next.some((rule) => memberSortDataMissing(sample, rule.field));
      persistView({ sorts: sortRulesToStored(next), sort: null }).then((saved) => {
        if (saved && missing) setRefreshKey((k) => k + 1);
      });
    },
    [persistView, members],
  );

  const openSortModal = useCallback(() => {
    setShowSortModal(true);
    if (eventPrefGroups === null) {
      membersApi
        .filterOptions(tournamentId)
        .then((options) => setEventPrefGroups(options.event_preferences))
        .catch(() => setEventPrefGroups([]));
    }
  }, [eventPrefGroups, tournamentId]);

  const sortFields = useMemo(
    () => memberSortOptions(columnCatalog, eventPrefGroups ?? []),
    [columnCatalog, eventPrefGroups],
  );

  const tableColumns = useMemo(() => {
    const catalog = new Map(columnCatalog.map((item) => [item.key, item]));
    // A saved list of [] means "no columns"; only a missing one falls back to
    // the defaults, which is why null and [] are kept apart.
    const keys = columnKeys ?? DEFAULT_TABLE_COLUMNS;
    return resolveColumns(
      keys,
      catalog,
      !!selectedTournament?.collect_is_over_18,
      !!selectedTournament?.collect_is_over_21,
      isSimple,
    );
  }, [columnKeys, columnCatalog, selectedTournament, isSimple]);

  // Off-default is what the Display button reports, compared after resolving
  // so a saved copy of the defaults doesn't read as a change.
  const displayActive = useMemo(() => {
    const keys = (cols: string[]) =>
      resolveColumns(
        cols,
        new Map(),
        !!selectedTournament?.collect_is_over_18,
        !!selectedTournament?.collect_is_over_21,
        false,
      )
        .map((c) => c.key)
        .join();
    return keys(columnKeys ?? DEFAULT_TABLE_COLUMNS) !== keys(DEFAULT_TABLE_COLUMNS);
  }, [columnKeys, selectedTournament]);
  const resetDisplay = useCallback(() => {
    setColumnKeys(null);
    persistView({ columns: null });
  }, [persistView]);

  const visibleMembers = useMemo(() => {
    if (!members) return [];
    // Filters run on the server; search only reads fields already on the row.
    const filtered = members.filter((m) => matchesMemberSearch(m, search));
    return sortRows(filtered, sortRules, memberSortValue, memberSortTiebreak);
  }, [members, search, sortRules]);
  useEffect(() => {
    visibleOrderRef.current = visibleMembers.map((m) => m.id);
  }, [visibleMembers]);

  const roleFilterOptions = useMemo(
    () => allRoles.map((r) => ({ value: String(r.id), label: r.label })),
    [allRoles],
  );
  const filterFields = useMemo(
    () => memberFilterFields(filterOptions, roleFilterOptions),
    [filterOptions, roleFilterOptions],
  );

  // Roles only — every caller is a roles PATCH, whose response carries none of
  // the built groups; swapping the whole row would blank the row's columns.
  const handleMemberUpdated = useCallback((updated: MembershipFull) => {
    const { roles, user, is_guest, is_pending, is_invited, is_declined, also_member } = updated;
    setMembers(
      (prev) =>
        prev?.map((m) =>
          m.id === updated.id
            ? {
                ...m,
                roles,
                user: { ...m.user, ...user },
                is_guest,
                is_pending,
                is_invited,
                is_declined,
                also_member,
              }
            : m,
        ) ?? null,
    );
  }, []);

  const closeAddGuest = useCallback(() => {
    setAddingGuest(false);
    setPanelDirty(false);
  }, [setPanelDirty]);

  const handleGuestAdded = useCallback(
    (added: MembershipFull) => {
      setMembers((prev) => (prev ? [...prev, added] : [added]));
      setTotalMembers((n) => (n === null ? n : n + 1));
      setAddingGuest(false);
      focusItem(added.id);
    },
    [focusItem],
  );

  // Steps through the table's own current filter/sort order, so switching
  // sort or narrowing a filter mid-edit still lands somewhere sensible.
  const { hasPrev, hasNext, prevId, nextId } = getPrevNext(visibleMembers, (m) => m.id);

  // Only meaningful for the Select-mode flow — the panel there only opens
  // once "Edit" is pressed in the SelectionBar, not as soon as one row is
  // checked (see massPanelOpen).
  const selectedMembers = useMemo(
    () => (members ?? []).filter((m) => selectedIds.has(m.id)),
    [members, selectedIds],
  );

  const { setPanel, clearPanel } = useSetLayoutPanel();

  // The panels don't render here — they're pushed into the layout shell's
  // panel slot, which floats them over <main> without a backdrop, leaving
  // the table clickable. Re-runs whenever anything the panel is built from
  // changes, so the element never closes over stale props.
  useEffect(() => {
    if (addingGuest) {
      setPanel(
        <AddGuestPanel
          tournamentId={tournamentId}
          onClose={closeAddGuest}
          onAdded={handleGuestAdded}
          onDirtyChange={setPanelDirty}
        />,
        MEMBER_PANEL_WIDTH,
      );
      return;
    }

    if (focusedId !== null) {
      // Nothing loaded yet says nothing about whether the row exists — on a
      // refresh into ?member=, focus is seeded before the roster arrives, and
      // treating "not in an empty list" as "gone" would drop it every time.
      if (members === null) return;
      const membership = members.find((m) => m.id === focusedId);
      if (!membership) {
        clearFocus();
        return;
      }
      setPanel(
        <MemberPanel
          key={`${membership.id}-${displayConfigVersion}`}
          tournamentId={tournamentId}
          membershipId={membership.id}
          allRoles={allRoles}
          canTouchRole={canTouchRoleStable}
          canGrantRole={canGrantRoleStable}
          canEditMember={canEditMemberStable}
          collectIsOver18={!!selectedTournament?.collect_is_over_18}
          collectIsOver21={!!selectedTournament?.collect_is_over_21}
          isArchived={isArchived}
          isSelf={currentUser?.id === membership.user.id}
          onRemove={setRemoveTarget}
          onSelfRemove={setSelfRemoveTarget}
          onClose={clearFocus}
          onUpdated={handleMemberUpdated}
          onPrev={() => prevId !== null && focusItem(prevId)}
          onNext={() => nextId !== null && focusItem(nextId)}
          hasPrev={hasPrev}
          hasNext={hasNext}
        />,
        MEMBER_PANEL_WIDTH,
      );
      return;
    }

    // One row checked in Select mode gets the same detail panel the focus
    // flow shows — the mass editor would be a worse view of a single member.
    if (massPanelOpen && selectedMembers.length === 1) {
      setPanel(
        <MemberPanel
          key={`${selectedMembers[0].id}-${displayConfigVersion}`}
          tournamentId={tournamentId}
          membershipId={selectedMembers[0].id}
          allRoles={allRoles}
          canTouchRole={canTouchRoleStable}
          canGrantRole={canGrantRoleStable}
          canEditMember={canEditMemberStable}
          collectIsOver18={!!selectedTournament?.collect_is_over_18}
          collectIsOver21={!!selectedTournament?.collect_is_over_21}
          isArchived={isArchived}
          isSelf={currentUser?.id === selectedMembers[0].user.id}
          onRemove={setRemoveTarget}
          onSelfRemove={setSelfRemoveTarget}
          onClose={clearSelection}
          onUpdated={handleMemberUpdated}
        />,
        MEMBER_PANEL_WIDTH,
      );
      return;
    }

    if (massPanelOpen && selectedMembers.length > 1) {
      setPanel(
        <MassRoleEditor
          tournamentId={tournamentId}
          memberships={selectedMembers}
          allRoles={allRoles}
          canTouchRole={canTouchRoleStable}
          canGrantRole={canGrantRoleStable}
          onClose={clearSelection}
          onDirtyChange={setPanelDirty}
          onUpdated={handleMemberUpdated}
        />,
        MASS_ROLE_EDITOR_WIDTH,
      );
      return;
    }

    clearPanel();
  }, [
    addingGuest,
    closeAddGuest,
    handleGuestAdded,
    focusedId,
    members,
    massPanelOpen,
    selectedMembers,
    tournamentId,
    allRoles,
    prevId,
    nextId,
    hasPrev,
    hasNext,
    focusItem,
    setPanelDirty,
    displayConfigVersion,
    canTouchRoleStable,
    canGrantRoleStable,
    canEditMemberStable,
    handleMemberUpdated,
    isArchived,
    currentUser?.id,
    clearFocus,
    clearSelection,
    setPanel,
    clearPanel,
    selectedTournament?.collect_is_over_18,
    selectedTournament?.collect_is_over_21,
  ]);

  // Unmount only (e.g. navigating off the Members page) — clearing in the
  // effect above's cleanup instead would tear the panel down on every re-run.
  useEffect(() => () => clearPanel(), [clearPanel]);

  if (membershipLoading) {
    return <LoadingState />;
  }

  if (!canManageMembers) {
    return (
      <div>
        <CollapsibleHeader heading="Members" />
        <EmptyState
          card
          icon={<IconLock size={28} />}
          title="No access"
          description="You need the manage members permission to view this page."
        />
      </div>
    );
  }

  if (members === null) {
    return (
      <div>
        <CollapsibleHeader heading="Members" />
        <LoadingState />
      </div>
    );
  }

  const total = totalMembers ?? members.length;
  // The toolbar's Remove skips yourself (leaving has its own flow) and
  // anyone the per-row Remove would refuse.
  const selfSelected = selectedMembers.some((m) => m.user.id === currentUser?.id);
  const removableSelected = selectedMembers.filter(
    (m) => m.user.id !== currentUser?.id && canEditMember(m),
  );
  const pendingSelected = selectedMembers.some((m) => m.is_pending);
  const invitableSelected = selectedMembers.some((m) => m.is_pending || m.is_guest);
  const filterCount = countActiveConditions(filter);
  const isFiltered = search.trim() !== "" || filterCount > 0;

  // The default chain isn't shown as a header state — it's the absence of a
  // choice, and clicking replaces it (see cycleSortRule).
  const headerSortRules = sameSortRules(sortRules, DEFAULT_MEMBER_SORT) ? [] : sortRules;
  const sortableHeader = (field: MemberSortField, label: string, align: "start" | "center") => {
    const index = headerSortRules.findIndex((rule) => rule.field === field);
    return (
      <SortableHeader
        label={label}
        align={align}
        rule={
          index < 0 ? null : { direction: headerSortRules[index].direction, position: index + 1 }
        }
        showPosition={headerSortRules.length > 1}
        onClick={() => applySort(cycleSortRule(sortRules, field, DEFAULT_MEMBER_SORT))}
      />
    );
  };

  return (
    <div>
      <CollapsibleHeader heading="Members" />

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

      {total === 0 ? (
        <EmptyState
          card
          icon={<IconMembers size={28} />}
          title="No members yet"
          description="Members who join this tournament will show up here."
        />
      ) : (
        <>
          <div
            ref={toolbarRef}
            style={{
              display: "flex",
              alignItems: "flex-end",
              gap: "10px",
              marginBottom: "12px",
              flexWrap: "wrap",
            }}
          >
            {/* Takes all the room the buttons leave, and is the first thing to give it back,
                so the buttons only wrap once the search is at its minimum. */}
            <div style={{ flex: "1 1 220px", minWidth: "180px" }}>
              <Input
                // No visible label — the placeholder and icon say it.
                aria-label="Search members"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                onClear={() => setSearch("")}
                placeholder="Search name, email, or Discord"
                icon={<IconSearch size={14} />}
                font="sans"
                size="md"
                variant="secondary"
                fullWidth
              />
            </div>
            <FilterButton
              iconOnly={compactToolbar}
              count={filterCount}
              onOpen={openFilterModal}
              onClear={() => applyFilter(emptyFilter())}
              saved={savedFilters}
              applied={filter}
              onApplySaved={applyFilter}
              hotkey
            />
            <DisplayButton
              iconOnly={compactToolbar}
              active={displayActive}
              onOpen={() => setShowTableColumnsModal(true)}
              onReset={resetDisplay}
            />
            <SortButton
              iconOnly={compactToolbar}
              active={!sameSortRules(sortRules, DEFAULT_MEMBER_SORT)}
              onOpen={openSortModal}
              onReset={() => applySort(DEFAULT_MEMBER_SORT)}
            />
            {/* Exports exactly what the roster's filters show; no event filters here. */}
            {selectedTournament && (
              <ExportButton
                iconOnly={compactToolbar}
                tournament={selectedTournament}
                trackId={null}
              />
            )}
            {canManageMembers && (
              <Button
                type="button"
                variant={selectMode ? "primary" : "secondary"}
                size="md"
                onClick={toggleSelectMode}
                disabled={panelDirty || isArchived}
                title={isArchived ? ARCHIVED_REASON : panelDirty ? DIRTY_TITLE : undefined}
              >
                Select
              </Button>
            )}
            {canImport && (
              <SplitButton
                label="Import"
                icon={<IconUpload size={14} />}
                size="md"
                onClick={() => setImporting(true)}
                disabled={isArchived}
                title={isArchived ? ARCHIVED_REASON : undefined}
                options={
                  importForms.length > 0
                    ? importForms.map((form) => ({
                        label: form.name,
                        action: () => {
                          window.open(`/forms/${form.id}/edit`, "_blank", "noopener,noreferrer");
                        },
                      }))
                    : [
                        {
                          label: "No imports yet",
                          action: () => {},
                          disabled: true,
                          disabledReason: "Choose Import to set one up.",
                        },
                      ]
                }
              />
            )}
            {canManageMembers && (
              <Button
                type="button"
                variant="primary"
                size="md"
                onClick={() => startExternalFlow(() => setAddingGuest(true))}
                disabled={panelDirty || isArchived}
                title={isArchived ? ARCHIVED_REASON : panelDirty ? DIRTY_TITLE : undefined}
              >
                <IconPlus size={14} /> Add guest
              </Button>
            )}
          </div>

          <Card radius="lg" className={styles.scroll} style={{ padding: "8px 12px" }}>
            {/* One grid for the whole table: header and rows are subgrids, so
                a resize costs one track resolution instead of one per row. */}
            <div
              className={styles.table}
              style={{ gridTemplateColumns: memberColumns(selectMode, tableColumns) }}
            >
              <div ref={stickyHeader} className={styles.header}>
                <span
                  className={`${styles.collapsible} ${selectMode ? "" : styles.collapsed}`}
                  style={{ display: "flex", justifyContent: "center" }}
                  title={panelDirty ? DIRTY_TITLE : undefined}
                >
                  <Checkbox
                    checked={
                      visibleMembers.length > 0 &&
                      visibleMembers.every((m) => selectedIds.has(m.id))
                    }
                    locked={panelDirty}
                    onChange={(checked) =>
                      toggleSelectAll(
                        visibleMembers.map((m) => m.id),
                        checked,
                      )
                    }
                  />
                </span>
                {sortableHeader(
                  "first_name",
                  `Members — ${isFiltered ? `${visibleMembers.length} of ${total}` : total}`,
                  "start",
                )}
                {tableColumns.map((column) =>
                  column.sortField ? (
                    <span
                      key={column.key}
                      // Same alignment as the column's cells, so the header sits over them.
                      style={{
                        display: "flex",
                        minWidth: 0,
                        justifyContent: column.align === "start" ? "flex-start" : "center",
                      }}
                    >
                      {sortableHeader(
                        column.sortField,
                        column.label,
                        column.align === "start" ? "start" : "center",
                      )}
                    </span>
                  ) : (
                    <span
                      key={column.key}
                      style={{
                        textAlign: column.align === "start" ? "left" : "center",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                      title={column.label}
                    >
                      {column.label}
                    </span>
                  ),
                )}
                <span className={styles.rolesCell}>Roles</span>
                {/* Ellipses like every other header rather than spilling past
                    the card edge if the grid is ever squeezed past its floors. */}
                <span className={styles.actionsCell} />
              </div>

              {visibleMembers.map((m) => (
                <MemberRow
                  key={m.id}
                  tournamentId={tournamentId}
                  membership={m}
                  allRoles={allRoles}
                  canTouchRole={canTouchRoleStable}
                  canGrantRole={canGrantRoleStable}
                  locked={!canEditMember(m)}
                  lockedReason={memberLockReason(m)}
                  isSelf={currentUser?.id === m.user.id}
                  isArchived={isArchived}
                  onUpdated={handleMemberUpdated}
                  onFocus={focusItemStable}
                  onRemove={setRemoveTarget}
                  onSelfRemove={setSelfRemoveTarget}
                  selectMode={selectMode}
                  selected={selectedIds.has(m.id)}
                  selectionLocked={panelDirty}
                  onToggleSelect={toggleSelectedStable}
                  focused={focusedId === m.id}
                  // Whichever row the open panel is editing shows its roles
                  // read-only here, so the same roles can't be edited from
                  // two places at once.
                  columns={tableColumns}
                  rolesReadOnly={focusedId === m.id || (massPanelOpen && selectedIds.has(m.id))}
                />
              ))}
            </div>

            {visibleMembers.length === 0 && (
              <EmptyState
                title="No matching members"
                description="Try adjusting your search or filters."
              />
            )}
          </Card>
        </>
      )}

      {showFilterModal && (
        <FilterBuilderModal
          title="Filter members"
          fields={filterFields}
          loading={filterOptions === null}
          loadError={filterOptionsError}
          filter={filter}
          saved={savedFilters}
          onApply={applyFilter}
          onClose={() => setShowFilterModal(false)}
        />
      )}

      {showSortModal && (
        <SortModal
          title="Sort members"
          fields={sortFields}
          rules={sortRules}
          defaults={DEFAULT_MEMBER_SORT}
          tiebreakLabel={MEMBER_SORT_TIEBREAK}
          onApply={(next) => applySort(next as SortRule<MemberSortField>[])}
          onClose={() => setShowSortModal(false)}
        />
      )}

      {/* The page's Display button configures the *table*. The panel has its
          own button in its own header — each surface is edited where it's
          visible, rather than one modal serving both. */}
      {showTableColumnsModal && (
        <TableColumnsModal
          tournamentId={tournamentId}
          onSaved={() => setDisplayConfigVersion((v) => v + 1)}
          onClose={() => setShowTableColumnsModal(false)}
        />
      )}

      {/* Stays up through the whole "checking boxes" phase — the panel only
          opens once Edit is pressed here, not as soon as one row is checked. */}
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
              title={isArchived ? ARCHIVED_REASON : "Email invite to selected"}
              disabled={isArchived || !invitableSelected}
              onClick={() => setInviting(true)}
            >
              <IconMail size={13} />
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title={isArchived ? ARCHIVED_REASON : "Make selected guests"}
              disabled={isArchived || !pendingSelected}
              onClick={() => setMakingGuests(true)}
            >
              <IconGuest size={13} />
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title={isArchived ? ARCHIVED_REASON : "Remove selected"}
              disabled={isArchived || removableSelected.length === 0}
              onClick={() => setBulkRemoveOpen(true)}
            >
              <IconTrash size={13} style={{ color: "var(--color-danger)" }} />
            </Button>
          </>
        }
      />

      {importing && (
        <ImportFormModal
          tournamentId={tournamentId}
          onClose={() => setImporting(false)}
          onCreated={(form) => {
            // As on Forms: the new import's builder opens in a new tab.
            window.open(`/forms/${form.id}/edit`, "_blank", "noopener,noreferrer");
            setImporting(false);
            loadImportForms();
          }}
        />
      )}

      {inviting && (
        <InviteMembersModal
          tournamentId={tournamentId}
          members={selectedMembers}
          onInvited={() => setRefreshKey((k) => k + 1)}
          onClose={() => setInviting(false)}
        />
      )}

      {makingGuests && (
        <MakeGuestsModal
          tournamentId={tournamentId}
          members={selectedMembers}
          onChanged={() => setRefreshKey((k) => k + 1)}
          onClose={() => setMakingGuests(false)}
        />
      )}

      {bulkRemoveOpen && (
        <RemoveMembersModal
          tournamentId={tournamentId}
          members={removableSelected}
          lockedCount={selectedMembers.length - removableSelected.length - (selfSelected ? 1 : 0)}
          includesSelf={selfSelected}
          onClose={() => setBulkRemoveOpen(false)}
          onRemoved={(ids) => {
            const gone = new Set(ids);
            setMembers((prev) => prev?.filter((m) => !gone.has(m.id)) ?? null);
            setTotalMembers((n) => (n === null ? n : n - ids.length));
            forgetItem(ids);
          }}
        />
      )}

      {removeTarget && (
        <RemoveMemberModal
          tournamentId={tournamentId}
          membershipId={removeTarget.id}
          memberName={memberName(removeTarget)}
          onClose={() => setRemoveTarget(null)}
          onRemoved={() => {
            setMembers((prev) => prev?.filter((m) => m.id !== removeTarget.id) ?? null);
            setTotalMembers((n) => (n === null ? n : n - 1));
            // Otherwise a removed-but-still-selected/focused row would keep a
            // panel open against a member who no longer exists.
            forgetItem(removeTarget.id);
            setRemoveTarget(null);
          }}
        />
      )}

      {selfRemoveTarget && (
        <SelfRemoveRedirectModal
          tournamentId={tournamentId}
          isOwner={selectedTournament?.owner_id === selfRemoveTarget.user.id}
          onClose={() => setSelfRemoveTarget(null)}
        />
      )}
    </div>
  );
}
