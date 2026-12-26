"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  EmailVerifiedIcon,
  STATUS_VARIANT,
  SUPPRESSION_LABEL,
  TermsIcon,
} from "@/components/admin/AccountBadges";
import { ADMIN_USER_PANEL_WIDTH, AdminUserPanel } from "@/components/admin/AdminUserPanel";
import {
  adminUserFilterFields,
  affiliationOptions,
  type TournamentFilterOption,
} from "@/components/admin/adminUserFilterFields";
import { DeleteUserModal } from "@/components/admin/DeleteUserModal";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import { HoverCard } from "@/components/ui/HoverCard";
import {
  IconDotsVertical,
  IconEdit,
  IconKey,
  IconLock,
  IconMembers,
  IconRestore,
  IconSearch,
  IconShield,
  IconTrash,
  IconUser,
  IconUserShield,
  IconXCircle,
} from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { Modal } from "@/components/ui/Modal";
import { PageHeader } from "@/components/ui/PageHeader";
import { Popover } from "@/components/ui/Popover";
import { SortButton } from "@/components/ui/SortButton";
import { SortModal } from "@/components/ui/SortModal";
import table from "@/components/ui/Table.module.css";
import {
  ADMIN_USER_SORT_OPTIONS,
  ADMIN_USER_SORT_TIEBREAK,
  type AdminUserSortField,
  adminUserSortTiebreak,
  adminUserSortValue,
  DEFAULT_ADMIN_USER_SORT,
  isAdminUserSortField,
} from "@/lib/adminUserSort";
import {
  type AdminSignInCode,
  type AdminTournament,
  type AdminUserEmails,
  type AdminUserListItem,
  type AdminUserSlim,
  ApiError,
  adminTournamentsApi,
  adminUsersApi,
  type FilterGroup,
  usersApi,
} from "@/lib/api";
import { formatPhone } from "@/lib/auth";
import { matchesFilter } from "@/lib/filters/match";
import { countActiveConditions, emptyFilter, fieldMap } from "@/lib/filters/model";
import { useSavedFilters } from "@/lib/filters/useSavedFilters";
import { userAffiliation, userYearLevel } from "@/lib/personDisplay";
import {
  type SortRule,
  sameSortRules,
  sortRows,
  sortRulesFromStored,
  sortRulesToStored,
} from "@/lib/sorting";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDate, formatDuration } from "@/lib/timeFormat";
import { formatDates } from "@/lib/tournamentDisplay";
import { useActionToast } from "@/lib/useActionToast";
import { useAuth } from "@/lib/useAuth";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";
import { useStepUp } from "@/lib/useStepUp";

// Every track carries a floor *and* an `fr` weight, so the slack on a wide
// display spreads across every column in proportion to what they hold. Two `fr`
// columns among five fixed ones dumped it all into Name and Email; capping
// them instead just moved the gap to the right of Actions. The floor is what
// stops a narrow window squeezing a cell until it wraps — an `fr` alone
// shrinks to nothing.
const COLUMNS = [
  "minmax(190px, 1.4fr)", // name — avatar + gap eat ~36px before the name
  "minmax(200px, 1.6fr)", // email — the longest content, so the largest share
  "minmax(124px, 0.8fr)", // phone — widest formatted number is ~108px
  "minmax(120px, 0.8fr)", // discord
  "minmax(120px, 0.8fr)", // affiliation — a school's short name or an employer
  "112px", // year level — "Not a student", the widest value
  "minmax(92px, 0.6fr)", // role — one badge
  "minmax(104px, 0.7fr)", // status — one badge
  "56px", // terms — one icon
  "minmax(96px, 0.7fr)", // joined
  // Sized to exactly what it holds: three sm iconOnly buttons are 28px square
  // (Button's sm height) with 4px gaps — 3*28 + 2*4. At that width "centred"
  // and "flush right" are the same thing, so the header sits over the buttons
  // and the track still ends at the card's right edge. An `fr` share here left
  // the buttons floating in a 250px track with the header adrift from them.
  "92px", // actions — 3 * 28px buttons + 2 * 4px gaps
].join(" ");

const MIN_TABLE_WIDTH = 1420;

const ADMIN_USERS_SURFACE = "admin_users";

const NUM_CELL: React.CSSProperties = {
  fontFamily: "var(--font-mono)",
  fontSize: "12px",
  color: "var(--color-text-secondary)",
  textAlign: "center",
};

const TEXT_CELL: React.CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  minWidth: 0,
};

function tournamentFilterOptions(tournaments: AdminTournament[]): TournamentFilterOption[] {
  return [...tournaments]
    .sort((a, b) => (b.season_year ?? 0) - (a.season_year ?? 0))
    .map((t) => {
      const name = t.short_name || t.name;
      const owner = [t.owner?.first_name, t.owner?.last_name].filter(Boolean).join(" ");
      return {
        value: String(t.id),
        label: t.season_year ? `${t.season_year} ${name}` : name,
        subtitle: [owner || "No owner", formatDates(t.dates)].filter(Boolean).join(", "),
      };
    });
}

function userName(user: AdminUserSlim): string {
  return [user.first_name, user.last_name].filter(Boolean).join(" ") || user.email;
}

function UserRow({
  user,
  isSelf,
  isOpen,
  onOpen,
  onAction,
}: {
  user: AdminUserListItem;
  /** The account doing the looking — the backend refuses every one of these on yourself. */
  isSelf: boolean;
  /** This row is the one the panel is showing. */
  isOpen: boolean;
  onOpen: () => void;
  onAction: (kind: PendingAction["kind"]) => void;
}) {
  const isActive = user.status === "active";
  const selfTitle = "You can't do this to your own account";
  const menuItems: MenuKey[] = [
    user.role === "admin" ? "demote" : "promote",
    "email",
    "reset",
    ...(user.email_suppression ? (["allowEmail"] as const) : []),
    "delete",
  ];

  return (
    <div
      className={`${table.row} ${table.clickable}`}
      // Deliberately not dimmed. A dimmed row reads as "unavailable to you",
      // which is backwards here: a locked account is exactly the one an admin
      // needs to act on. The Status badge carries the state instead.
      data-active={isOpen ? "true" : undefined}
      onClick={onOpen}
      title="Open profile"
    >
      <span style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
        <AvatarCircle user={user} size="sm" />
        <span style={{ ...TEXT_CELL, color: "var(--color-text-primary)", fontWeight: 500 }}>
          {userName(user)}
        </span>
      </span>

      <span style={{ display: "flex", alignItems: "center", gap: "6px", minWidth: 0 }}>
        <span style={TEXT_CELL} title={user.email}>
          {user.email}
        </span>
        {user.email_suppression ? (
          <span
            style={{ display: "flex", flexShrink: 0, color: "var(--color-danger)" }}
            title={SUPPRESSION_LABEL[user.email_suppression.reason]}
          >
            <IconXCircle size={13} />
          </span>
        ) : (
          <EmailVerifiedIcon verified={user.email_verified} />
        )}
      </span>

      <span style={{ ...NUM_CELL, textAlign: "left" }}>
        {user.phone ? formatPhone(user.phone) : "—"}
      </span>

      {user.discord_username ? (
        <span
          style={{ ...TEXT_CELL, fontFamily: "var(--font-sans)" }}
          title={`@${user.discord_username}`}
        >
          @{user.discord_username}
        </span>
      ) : (
        <span style={TEXT_CELL}>—</span>
      )}

      <span style={TEXT_CELL} title={userAffiliation(user) ?? undefined}>
        {userAffiliation(user, true) ?? "—"}
      </span>

      <span style={{ ...TEXT_CELL, textAlign: "center" }}>{userYearLevel(user) ?? "—"}</span>

      <span style={{ display: "flex", justifyContent: "center" }}>
        <Badge variant={user.role === "admin" ? "admin" : "default"}>
          {user.role === "admin" ? "Admin" : "User"}
        </Badge>
      </span>

      <span style={{ display: "flex", justifyContent: "center" }}>
        <Badge
          variant={STATUS_VARIANT[user.status]}
          title={user.age_locked_at ? `Locked ${formatDate(user.age_locked_at)}` : undefined}
        >
          {user.age_locked_at ? "under 13" : user.status}
        </Badge>
      </span>

      <TermsIcon user={user} />

      <HoverCard
        width="fit"
        style={{ justifyContent: "center", width: "100%" }}
        content={
          <span style={{ fontFamily: "var(--font-sans)", fontSize: "12px", whiteSpace: "nowrap" }}>
            Joined{" "}
            {new Date(user.created_at).toLocaleString("en-US", {
              weekday: "short",
              month: "short",
              day: "numeric",
              year: "numeric",
              hour: "numeric",
              minute: "2-digit",
            })}
          </span>
        }
      >
        <span
          style={{
            ...NUM_CELL,
            borderBottom: "1px dotted var(--color-border-strong)",
            cursor: "help",
          }}
        >
          {formatDuration(user.created_at)} ago
        </span>
      </HoverCard>

      {/* What the backend refuses on your own account is disabled on your row,
          rather than letting a click come back a 400. The empty title stops the
          row's "Open profile" from showing on these controls and the menu. */}
      <div
        style={{ display: "flex", justifyContent: "center", gap: "4px" }}
        title=""
        onClick={(e) => e.stopPropagation()}
      >
        {isActive ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            disabled={isSelf}
            title={isSelf ? selfTitle : "Lock account"}
            onClick={() => onAction("lock")}
          >
            <IconLock size={13} />
          </Button>
        ) : (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            disabled={isSelf || user.status === "invited"}
            title={
              isSelf
                ? selfTitle
                : user.status === "invited"
                  ? "An invited account becomes active when its owner signs up"
                  : "Restore to active"
            }
            onClick={() => onAction("activate")}
          >
            <IconRestore size={13} />
          </Button>
        )}

        <Button
          type="button"
          variant="secondary"
          size="sm"
          iconOnly
          title="Create a one-time sign-in code"
          onClick={() => onAction("signInCode")}
        >
          <IconShield size={13} />
        </Button>

        <Popover
          trigger={
            <Button type="button" variant="secondary" size="sm" iconOnly title="More options">
              <IconDotsVertical size={16} />
            </Button>
          }
          items={menuItems}
          getKey={(key) => key}
          renderLabel={(key) => {
            const Icon = MENU_ICONS[key];
            const danger = key === "delete" && !isSelf;
            return (
              <span
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: "8px",
                  color: danger ? "var(--color-danger)" : undefined,
                }}
              >
                <Icon size={13} />
                {MENU_LABELS[key]}
              </span>
            );
          }}
          isDisabled={(key) => isSelf && SELF_REFUSED.has(key)}
          disabledReason={() => selfTitle}
          onSelect={onAction}
          width={210}
        />
      </div>
    </div>
  );
}

type MenuKey = "promote" | "demote" | "email" | "reset" | "allowEmail" | "delete";

const MENU_LABELS: Record<MenuKey, string> = {
  promote: "Promote to admin",
  demote: "Demote to user",
  email: "Edit email",
  reset: "Send password reset email",
  allowEmail: "Allow email again",
  delete: "Delete account",
};

const MENU_ICONS: Record<MenuKey, typeof IconEdit> = {
  promote: IconUserShield,
  demote: IconUser,
  email: IconEdit,
  reset: IconKey,
  allowEmail: IconRestore,
  delete: IconTrash,
};

const SELF_REFUSED = new Set<MenuKey>(["promote", "demote", "delete"]);

type PendingAction = {
  kind:
    | "lock"
    | "activate"
    | "promote"
    | "demote"
    | "email"
    | "reset"
    | "allowEmail"
    | "signInCode"
    | "delete";
  user: AdminUserListItem;
};

export default function AdminUsersPage() {
  const { user: currentUser } = useAuth();
  const run = useActionToast();
  const { withStepUp, stepUpModal } = useStepUp();
  const [users, setUsers] = useState<AdminUserListItem[] | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const savedFilters = useSavedFilters(ADMIN_USERS_SURFACE);
  const [sortRules, setSortRules] =
    useState<SortRule<AdminUserSortField>[]>(DEFAULT_ADMIN_USER_SORT);
  const [tournamentOptions, setTournamentOptions] = useState<TournamentFilterOption[]>([]);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const [showSortModal, setShowSortModal] = useState(false);

  const [panelUserId, setPanelUserId] = useState<number | null>(null);
  const [pending, setPending] = useState<PendingAction | null>(null);
  const [emailDraft, setEmailDraft] = useState("");
  const [emailError, setEmailError] = useState<string | undefined>(undefined);
  const [emailSaving, setEmailSaving] = useState(false);
  const [issuedCode, setIssuedCode] = useState<{
    user: AdminUserSlim;
    code: AdminSignInCode;
  } | null>(null);
  const { setPanel, clearPanel } = useSetLayoutPanel();

  const [refreshKey, setRefreshKey] = useState(0);
  useRefetchOnFocus(() => setRefreshKey((k) => k + 1));

  useEffect(() => {
    adminUsersApi
      .list()
      .then(setUsers)
      .catch((err: unknown) => {
        setUsers((prev) => prev ?? []);
        setLoadError(err instanceof ApiError ? err.message : "Couldn't load users.");
      });
  }, [refreshKey]);

  useEffect(() => {
    usersApi
      .getDisplayConfig()
      .then((config) => {
        const surface = config[ADMIN_USERS_SURFACE];
        setFilter(surface?.filter ?? emptyFilter());
        const sorts = sortRulesFromStored(surface?.sorts, isAdminUserSortField);
        if (sorts.length > 0) setSortRules(sorts);
      })
      .catch(() => {});
    adminTournamentsApi
      .list()
      .then((tournaments) => {
        setTournamentOptions(tournamentFilterOptions(tournaments));
      })
      .catch(() => {});
  }, []);

  // Re-reads before writing, since a PUT replaces every surface at once. Never
  // rejects: failing to remember a sort isn't worth interrupting the table.
  const persistView = useCallback(
    (patch: { filter?: FilterGroup; sortRules?: SortRule<AdminUserSortField>[] }) =>
      usersApi
        .getDisplayConfig()
        .then((fresh) => {
          const surface = { ...{ hidden: [] }, ...fresh[ADMIN_USERS_SURFACE] };
          if (patch.filter) surface.filter = patch.filter;
          if (patch.sortRules) surface.sorts = sortRulesToStored(patch.sortRules);
          return usersApi.setDisplayConfig({ ...fresh, [ADMIN_USERS_SURFACE]: surface });
        })
        .catch(() => {}),
    [],
  );

  function applyFilter(next: FilterGroup) {
    setFilter(next);
    persistView({ filter: next });
  }

  const filterFields = useMemo(
    () => adminUserFilterFields(affiliationOptions(users ?? []), tournamentOptions),
    [users, tournamentOptions],
  );
  const filterFieldMap = useMemo(() => fieldMap(filterFields), [filterFields]);

  function applySort(next: SortRule<AdminUserSortField>[]) {
    setSortRules(next);
    persistView({ sortRules: next });
  }

  // The slot lives in the layout and would outlive this table otherwise.
  useEffect(() => clearPanel, [clearPanel]);

  const visible = useMemo(() => {
    const rows = users ?? [];
    const query = search.trim().toLowerCase();
    const matching = rows.filter((u) => {
      if (!matchesFilter(u, filter, filterFieldMap)) return false;
      if (!query) return true;
      return (
        userName(u).toLowerCase().includes(query) ||
        u.emails.some((e) => e.email.toLowerCase().includes(query)) ||
        (u.phone?.includes(query) ?? false) ||
        (u.discord_username?.toLowerCase().includes(query) ?? false)
      );
    });
    return sortRows(matching, sortRules, adminUserSortValue, adminUserSortTiebreak);
  }, [users, search, filter, filterFieldMap, sortRules]);

  // Position in the *filtered* order, so the arrows step through what the
  // reader is actually looking at rather than the unfiltered list.
  const panelIndex = panelUserId === null ? -1 : visible.findIndex((u) => u.id === panelUserId);
  const prevUser = panelIndex > 0 ? visible[panelIndex - 1] : null;
  const nextUser =
    panelIndex >= 0 && panelIndex < visible.length - 1 ? visible[panelIndex + 1] : null;

  useEffect(() => {
    if (panelUserId === null) {
      clearPanel();
      return;
    }
    setPanel(
      <AdminUserPanel
        userId={panelUserId}
        onClose={() => setPanelUserId(null)}
        onPrev={() => prevUser && setPanelUserId(prevUser.id)}
        onNext={() => nextUser && setPanelUserId(nextUser.id)}
        hasPrev={prevUser !== null}
        hasNext={nextUser !== null}
      />,
      ADMIN_USER_PANEL_WIDTH,
    );
    // Re-registers when the neighbours change (a search narrowing the list
    // moves them) — LayoutPanelSlot only re-arms its open animation when the
    // panel goes absent->present, so this doesn't restart the slide.
  }, [panelUserId, prevUser, nextUser, setPanel, clearPanel]);

  // Merged, not swapped: the PATCH answers with the slim user, and the row
  // still needs the profile the list loaded.
  function replaceRow(updated: AdminUserEmails) {
    setUsers((prev) => (prev ?? []).map((u) => (u.id === updated.id ? { ...u, ...updated } : u)));
  }

  function removeRows(ids: (number | string)[]) {
    setUsers((prev) => (prev ?? []).filter((u) => !ids.includes(u.id)));
    // A deleted user's panel has nothing left to show.
    if (panelUserId !== null && ids.includes(panelUserId)) setPanelUserId(null);
  }

  const filterCount = countActiveConditions(filter);
  const isFiltered = search.trim() !== "" || filterCount > 0;

  return (
    <>
      {stepUpModal}
      <PageHeader heading="Users" />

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

      <div style={{ display: "flex", gap: "10px", alignItems: "center", marginBottom: "16px" }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <Input
            placeholder="Search name, email, phone, or Discord"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => setSearch("")}
            icon={<IconSearch size={16} />}
            size="md"
            font="sans"
            variant="secondary"
            fullWidth
          />
        </div>
        <FilterButton
          count={filterCount}
          onOpen={() => setShowFilterModal(true)}
          onClear={() => applyFilter(emptyFilter())}
          saved={savedFilters}
          applied={filter}
          onApplySaved={applyFilter}
          hotkey
        />
        <SortButton
          active={!sameSortRules(sortRules, DEFAULT_ADMIN_USER_SORT)}
          onOpen={() => setShowSortModal(true)}
          onReset={() => applySort(DEFAULT_ADMIN_USER_SORT)}
        />
      </div>

      {showFilterModal && (
        <FilterBuilderModal
          title="Filter users"
          fields={filterFields}
          filter={filter}
          saved={savedFilters}
          onApply={applyFilter}
          onClose={() => setShowFilterModal(false)}
        />
      )}
      {showSortModal && (
        <SortModal
          title="Sort users"
          fields={ADMIN_USER_SORT_OPTIONS}
          rules={sortRules}
          defaults={DEFAULT_ADMIN_USER_SORT}
          tiebreakLabel={ADMIN_USER_SORT_TIEBREAK}
          onApply={(next) => applySort(next as SortRule<AdminUserSortField>[])}
          onClose={() => setShowSortModal(false)}
        />
      )}

      {users === null ? (
        <LoadingState />
      ) : visible.length === 0 ? (
        <Card radius="lg" style={{ padding: "8px 12px" }}>
          <EmptyState
            icon={<IconMembers size={26} />}
            title={isFiltered ? "No matching users" : "No users yet"}
            description={
              isFiltered ? "Try adjusting your search or filters." : "Nobody has signed up."
            }
          />
        </Card>
      ) : (
        <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
          <div
            className={table.table}
            style={{ gridTemplateColumns: COLUMNS, minWidth: `${MIN_TABLE_WIDTH}px` }}
          >
            <div ref={stickyHeader} className={table.header}>
              <span>Name</span>
              <span>Email</span>
              <span>Phone</span>
              <span>Discord</span>
              <span>Affiliation</span>
              <span style={{ textAlign: "center" }}>Year Level</span>
              <span style={{ textAlign: "center" }}>Role</span>
              <span style={{ textAlign: "center" }}>Status</span>
              <span style={{ textAlign: "center" }}>Terms</span>
              <span style={{ textAlign: "center" }}>Joined</span>
              <span style={{ textAlign: "center" }}>Actions</span>
            </div>

            {visible.map((u) => (
              <UserRow
                key={u.id}
                user={u}
                isSelf={currentUser?.id === u.id}
                isOpen={panelUserId === u.id}
                onOpen={() => setPanelUserId(u.id)}
                onAction={(kind) => {
                  setPending({ kind, user: u });
                  setEmailDraft(u.email);
                  setEmailError(undefined);
                }}
              />
            ))}
          </div>
        </Card>
      )}

      {pending?.kind === "lock" && (
        <ConfirmModal
          title="Lock account"
          confirmLabel="Lock account"
          description={
            <>
              Lock <strong>{userName(pending.user)}</strong>? They lose access immediately — every
              session they hold is ended and they can&rsquo;t sign in. Only an admin can undo this.
            </>
          }
          onConfirm={() =>
            run(`${userName(pending.user)} locked`, () =>
              adminUsersApi.update(pending.user.id, { status: "locked" }).then(replaceRow),
            )
          }
          onClose={() => setPending(null)}
        />
      )}

      {pending?.kind === "activate" && (
        <ConfirmModal
          title="Restore account"
          variant="primary"
          confirmLabel="Restore"
          description={
            <>
              Restore <strong>{userName(pending.user)}</strong> to active? They&rsquo;ll be able to
              sign in again with their existing password.
            </>
          }
          onConfirm={() =>
            run(`${userName(pending.user)} restored`, () =>
              adminUsersApi.update(pending.user.id, { status: "active" }).then(replaceRow),
            )
          }
          onClose={() => setPending(null)}
        />
      )}

      {pending?.kind === "promote" && (
        <ConfirmModal
          title="Promote to admin"
          confirmLabel="Promote"
          description={
            <>
              Make <strong>{userName(pending.user)}</strong> a platform admin? They&rsquo;ll be able
              to see and act on every tournament, account, and event on the platform, including this
              page.
            </>
          }
          onConfirm={() =>
            run(`${userName(pending.user)} is now an admin`, () =>
              withStepUp(() => adminUsersApi.update(pending.user.id, { role: "admin" })).then(
                replaceRow,
              ),
            )
          }
          onClose={() => setPending(null)}
        />
      )}

      {pending?.kind === "demote" && (
        <ConfirmModal
          title="Demote to user"
          variant="primary"
          confirmLabel="Demote"
          description={
            <>
              Remove admin from <strong>{userName(pending.user)}</strong>? They keep their
              per-tournament roles and lose platform-wide access.
            </>
          }
          onConfirm={() =>
            run(`${userName(pending.user)} is no longer an admin`, () =>
              withStepUp(() => adminUsersApi.update(pending.user.id, { role: "user" })).then(
                replaceRow,
              ),
            )
          }
          onClose={() => setPending(null)}
        />
      )}

      {pending?.kind === "email" && (
        <Modal title="Edit email" onClose={() => setPending(null)}>
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              setEmailError(undefined);
              setEmailSaving(true);
              try {
                await run("Email updated", () =>
                  withStepUp(() =>
                    adminUsersApi.update(pending.user.id, { email: emailDraft.trim() }),
                  ).then(replaceRow),
                );
                setPending(null);
              } catch (err: unknown) {
                setEmailError(err instanceof ApiError ? err.message : "Something went wrong.");
              } finally {
                setEmailSaving(false);
              }
            }}
            style={{ display: "flex", flexDirection: "column", gap: "14px" }}
          >
            <p
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "13px",
                color: "var(--color-text-secondary)",
              }}
            >
              Change the email for <strong>{userName(pending.user)}</strong>. The new address is
              unverified until they sign in with a code sent to it.
            </p>
            <Input
              label="Email"
              type="email"
              font="sans"
              fullWidth
              value={emailDraft}
              onChange={(e) => setEmailDraft(e.target.value)}
              error={emailError}
              autoFocus
            />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
              <Button type="button" variant="secondary" onClick={() => setPending(null)}>
                Cancel
              </Button>
              <Button type="submit" loading={emailSaving}>
                Save
              </Button>
            </div>
          </form>
        </Modal>
      )}

      {pending?.kind === "signInCode" && (
        <ConfirmModal
          title="Create sign-in code"
          variant="primary"
          confirmLabel="Create code"
          description={
            <>
              Create a one-time code for <strong>{userName(pending.user)}</strong> to use if our
              emails aren&rsquo;t reaching them. They still need their password. Share it only after
              confirming who you&rsquo;re talking to.
            </>
          }
          onConfirm={() =>
            withStepUp(() => adminUsersApi.createSignInCode(pending.user.id)).then((code) =>
              setIssuedCode({ user: pending.user, code }),
            )
          }
          onClose={() => setPending(null)}
        />
      )}

      {issuedCode && (
        <Modal title="One-time sign-in code" onClose={() => setIssuedCode(null)}>
          <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
            <p
              style={{
                fontFamily: "var(--font-mono)",
                fontSize: "32px",
                letterSpacing: "0.3em",
                textAlign: "center",
                color: "var(--color-text-primary)",
                margin: 0,
              }}
            >
              {issuedCode.code.code}
            </p>
            <p
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "13px",
                color: "var(--color-text-secondary)",
                margin: 0,
              }}
            >
              {userName(issuedCode.user)} enters this after their password, where the emailed code
              goes. It works once and expires at{" "}
              {new Date(issuedCode.code.expires_at).toLocaleTimeString("en-US", {
                hour: "numeric",
                minute: "2-digit",
              })}
              . It won&rsquo;t be shown again.
            </p>
            <Button fullWidth onClick={() => setIssuedCode(null)}>
              Done
            </Button>
          </div>
        </Modal>
      )}

      {pending?.kind === "reset" && (
        <ConfirmModal
          title="Send password reset"
          variant="primary"
          confirmLabel="Send email"
          description={
            <>
              Email a password reset link to <strong>{pending.user.email}</strong>?
              <br />
              Their current password keeps working until they use it.
            </>
          }
          onConfirm={() =>
            run(`Password reset sent to ${pending.user.email}`, () =>
              adminUsersApi.sendPasswordReset(pending.user.id),
            )
          }
          onClose={() => setPending(null)}
        />
      )}

      {pending?.kind === "allowEmail" && (
        <ConfirmModal
          title="Allow email again"
          variant="primary"
          confirmLabel="Allow email"
          description={
            <>
              {pending.user.email_suppression?.reason === "complaint"
                ? "This address marked a NEXUS email as spam, so invites to it are skipped."
                : "Email to this address bounced, so NEXUS stopped sending to it."}{" "}
              Only allow it again once <strong>{pending.user.email}</strong> is confirmed to work.
              If it bounces again, it&rsquo;s blocked again.
            </>
          }
          onConfirm={() =>
            run(`Email allowed for ${pending.user.email}`, () =>
              adminUsersApi
                .clearEmailSuppression(pending.user.id, pending.user.emails[0].id)
                .then(() =>
                  setUsers((prev) =>
                    (prev ?? []).map((u) =>
                      u.id === pending.user.id
                        ? {
                            ...u,
                            email_suppression: null,
                            emails: u.emails.map((e) =>
                              e.is_primary ? { ...e, suppression: null } : e,
                            ),
                          }
                        : u,
                    ),
                  ),
                ),
            )
          }
          onClose={() => setPending(null)}
        />
      )}

      {pending?.kind === "delete" && (
        <DeleteUserModal
          user={pending.user}
          onDelete={(u) =>
            run(`${userName(u)} deleted`, () => withStepUp(() => adminUsersApi.delete(u.id)))
          }
          onClose={() => setPending(null)}
          onDeleted={removeRows}
        />
      )}
    </>
  );
}
