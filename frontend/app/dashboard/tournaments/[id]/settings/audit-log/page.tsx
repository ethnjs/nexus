"use client";

import { useParams } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { MEMBER_PANEL_WIDTH, MemberPanel } from "@/components/tournament/members/MemberPanel";
import { EmailsTab } from "@/components/tournament/settings/EmailsTab";
import { SettingsPageHeader } from "@/components/tournament/settings/SettingsPageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import { IconGavel, IconLock, IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { LogPerson, LogRow } from "@/components/ui/LogRow";
import { TabStrip } from "@/components/ui/TabStrip";
import {
  ApiError,
  type AuditLogActor,
  type AuditLogEntry,
  type AuditLogPage,
  type AuditLogParams,
  auditLogApi,
  type FilterGroup,
  type PersonRef,
  type Role,
  rolesApi,
} from "@/lib/api";
import { ACTION_LABELS, auditActorName, describeAuditLogRow } from "@/lib/auditLog";
import { activityFilterFields, expandActionGroups } from "@/lib/auditLogFilters";
import { groupAuditLogEntries } from "@/lib/auditLogGroups";
import { auditLogIcon } from "@/lib/auditLogIcons";
import { AUDIT_LOG } from "@/lib/displayConfigSurfaces";
import { countActiveConditions, emptyFilter } from "@/lib/filters/model";
import { useSavedFilters } from "@/lib/filters/useSavedFilters";
import { nameParts } from "@/lib/personDisplay";
import { useMemberRoleLock } from "@/lib/roles/useMemberRoleLock";
import { useAuth } from "@/lib/useAuth";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";
import { useMediaQuery } from "@/lib/useMediaQuery";
import { useMyMembership } from "@/lib/useMyMembership";
import { useTournament } from "@/lib/useTournament";

const PAGE_SIZE = 200;
const MIN_NEW_ROWS = 25;
const MAX_REQUESTS = 5;

type Tab = "activity" | "emails";

/** Adds pages after `loaded` until enough new rows show, since a whole page can fall in one group. */
async function loadMoreRows(
  tournamentId: number,
  filters: AuditLogParams,
  loaded: AuditLogPage,
): Promise<AuditLogPage> {
  const targetRows = groupAuditLogEntries(loaded.items).length + MIN_NEW_ROWS;
  let { items, next_before_id } = loaded;
  for (let request = 0; request < MAX_REQUESTS; request++) {
    const page = await auditLogApi.list(tournamentId, {
      ...filters,
      limit: PAGE_SIZE,
      before_id: next_before_id ?? undefined,
    });
    items = [...items, ...page.items];
    next_before_id = page.next_before_id;
    if (next_before_id === null || groupAuditLogEntries(items).length >= targetRows) break;
  }
  return { items, next_before_id };
}

function AuditLogRow({
  entries,
  isLast,
  onOpenMember,
}: {
  entries: AuditLogEntry[];
  isLast: boolean;
  /** Opens the actor's member panel. Omit when the viewer can't see members. */
  onOpenMember?: (actor: PersonRef) => void;
}) {
  const [entry] = entries;
  const { timeZone, isSimple } = useTournament();
  const { summary, details, hideActor } = describeAuditLogRow(entries, { timeZone, isSimple });
  const onOpen =
    onOpenMember && entry.actor.membership_id !== null
      ? () => onOpenMember(entry.actor)
      : undefined;

  return (
    <LogRow
      icon={auditLogIcon(entry)}
      label={ACTION_LABELS[entry.action] ?? entry.action}
      details={details}
      at={entry.created_at}
      isLast={isLast}
    >
      {!hideActor && (
        <>
          <LogPerson
            user={entry.actor.user_id === null ? nameParts(entry.actor_name) : entry.actor}
            name={auditActorName(entry)}
            // The panel shows the address, so only names that can't open one carry it.
            title={onOpen ? undefined : (entry.actor_email ?? undefined)}
            onOpen={onOpen}
          />{" "}
        </>
      )}
      {summary}
    </LogRow>
  );
}

export default function AuditLogSettingsPage() {
  const params = useParams();
  const tournamentId = Number(params.id);

  const { user: currentUser } = useAuth();
  const { membership, hasPermission, loading: membershipLoading } = useMyMembership();
  const canViewAuditLog =
    currentUser?.role === "admin" || !!membership?.is_owner || hasPermission("manage_tournament");

  const [tab, setTab] = useState<Tab>("activity");
  const [entries, setEntries] = useState<AuditLogEntry[] | null>(null);
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [actors, setActors] = useState<AuditLogActor[] | null>(null);
  const [search, setSearch] = useState("");
  const query = useDebouncedValue(search.trim());
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const savedFilters = useSavedFilters(AUDIT_LOG, tournamentId);
  const filterFields = useMemo(() => activityFilterFields(actors ?? []), [actors]);
  const filterCount = countActiveConditions(filter);
  const filtered = !!query || filterCount > 0;
  const filters = useMemo<AuditLogParams>(
    () => ({ q: query, filter: expandActionGroups(filter) }),
    [query, filter],
  );
  // Changes with the filters, so a load they interrupted is dropped.
  const loadId = useRef(0);

  const { canManageMembers, isArchived, canTouchRole, canGrantRole, canEditMember } =
    useMemberRoleLock();
  const { selectedTournament } = useTournament();
  const { setPanel, clearPanel } = useSetLayoutPanel();
  // Beside the panel, a narrower window would leave the log too thin to read.
  const panelCovers = useMediaQuery("(max-width: 1279px)");
  const [openMember, setOpenMember] = useState<PersonRef | null>(null);
  const [roles, setRoles] = useState<Role[]>([]);

  useEffect(() => {
    if (!canManageMembers) return;
    rolesApi
      .list(tournamentId)
      .then(setRoles)
      .catch(() => setRoles([]));
  }, [tournamentId, canManageMembers]);

  useEffect(() => {
    if (!openMember || openMember.membership_id === null) {
      clearPanel();
      return;
    }
    const panel = (
      <MemberPanel
        key={openMember.membership_id}
        tournamentId={tournamentId}
        membershipId={openMember.membership_id}
        allRoles={roles}
        canTouchRole={canTouchRole}
        canGrantRole={canGrantRole}
        canEditMember={canEditMember}
        collectIsOver18={!!selectedTournament?.collect_is_over_18}
        collectIsOver21={!!selectedTournament?.collect_is_over_21}
        isArchived={isArchived}
        isSelf={currentUser?.id === openMember.user_id}
        onClose={() => setOpenMember(null)}
      />
    );
    if (panelCovers) setPanel(panel, MEMBER_PANEL_WIDTH);
    else setPanel(null, 0, { content: panel, width: MEMBER_PANEL_WIDTH });
  }, [
    openMember,
    panelCovers,
    tournamentId,
    roles,
    canTouchRole,
    canGrantRole,
    canEditMember,
    selectedTournament,
    isArchived,
    currentUser?.id,
    setPanel,
    clearPanel,
  ]);
  useEffect(() => clearPanel, [clearPanel]);

  useEffect(() => {
    if (!canViewAuditLog) return;
    auditLogApi
      .actors(tournamentId)
      .then(setActors)
      .catch(() => setActors([]));
  }, [tournamentId, canViewAuditLog]);

  useEffect(() => {
    if (!canViewAuditLog) return;
    const id = ++loadId.current;
    setLoadError(null);
    loadMoreRows(tournamentId, filters, { items: [], next_before_id: null })
      .then((page) => {
        if (id !== loadId.current) return;
        setEntries(page.items);
        setNextBeforeId(page.next_before_id);
      })
      .catch((e) => {
        if (id !== loadId.current) return;
        setLoadError(e instanceof ApiError ? e.message : "Failed to load the audit log.");
      });
  }, [tournamentId, canViewAuditLog, filters]);

  async function handleLoadMore() {
    if (entries === null || nextBeforeId === null) return;
    const id = loadId.current;
    setLoadingMore(true);
    try {
      const page = await loadMoreRows(tournamentId, filters, {
        items: entries,
        next_before_id: nextBeforeId,
      });
      if (id !== loadId.current) return;
      setEntries(page.items);
      setNextBeforeId(page.next_before_id);
    } catch (e) {
      if (id !== loadId.current) return;
      setLoadError(e instanceof ApiError ? e.message : "Failed to load more entries.");
    } finally {
      setLoadingMore(false);
    }
  }

  if (membershipLoading) {
    return <LoadingState />;
  }

  if (!canViewAuditLog) {
    return (
      <div>
        <SettingsPageHeader page="audit-log" heading="Audit Log" />
        <EmptyState
          card
          icon={<IconLock size={28} />}
          title="No access"
          description="You need the manage tournament permission to view this page."
        />
      </div>
    );
  }

  const rows = groupAuditLogEntries(entries ?? []);

  return (
    <div>
      <SettingsPageHeader page="audit-log" heading="Audit Log" />

      <TabStrip
        tabs={[
          { key: "activity", label: "Activity" },
          { key: "emails", label: "Emails" },
        ]}
        activeKey={tab}
        onChange={setTab}
      />

      {tab === "emails" ? (
        <EmailsTab tournamentId={tournamentId} actors={actors} />
      ) : (
        <>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", marginBottom: "14px" }}>
            <div style={{ flex: "1 1 220px", minWidth: "180px" }}>
              <Input
                aria-label="Search activity"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                onClear={() => setSearch("")}
                placeholder="Search names, emails, forms, events, and invite codes"
                icon={<IconSearch size={14} />}
                font="sans"
                variant="secondary"
                size="md"
                fullWidth
              />
            </div>
            <FilterButton
              count={filterCount}
              onOpen={() => setShowFilterModal(true)}
              onClear={() => setFilter(emptyFilter())}
              saved={savedFilters}
              applied={filter}
              onApplySaved={setFilter}
              hotkey
            />
          </div>

          {showFilterModal && (
            <FilterBuilderModal
              title="Filter activity"
              fields={filterFields}
              loading={actors === null}
              filter={filter}
              saved={savedFilters}
              onApply={setFilter}
              onClose={() => setShowFilterModal(false)}
            />
          )}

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

          {entries === null ? (
            !loadError && <LoadingState />
          ) : entries.length === 0 ? (
            <EmptyState
              card
              icon={<IconGavel size={28} />}
              title={filtered ? "No matching activity" : "No activity yet"}
              description={
                filtered
                  ? "No entries match the current filters."
                  : "Actions taken in this tournament will show up here."
              }
            />
          ) : (
            <>
              <Card radius="lg" style={{ padding: "8px 12px" }}>
                {rows.map((row, i) => (
                  <AuditLogRow
                    key={row[0].id}
                    entries={row}
                    isLast={i === rows.length - 1}
                    onOpenMember={canManageMembers ? setOpenMember : undefined}
                  />
                ))}
              </Card>

              {nextBeforeId !== null && (
                <div style={{ display: "flex", justifyContent: "center", marginTop: "14px" }}>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    loading={loadingMore}
                    onClick={handleLoadMore}
                  >
                    Load more
                  </Button>
                </div>
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}
