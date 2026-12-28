"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ADMIN_USER_PANEL_WIDTH, AdminUserPanel } from "@/components/admin/AdminUserPanel";
import { FactTable } from "@/components/tournament/settings/AuditLogParts";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import { IconSearch, IconShield } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { LogPerson, LogRow } from "@/components/ui/LogRow";
import { PageHeader } from "@/components/ui/PageHeader";
import {
  type AdminSecurityLogEntry,
  type AdminUserListItem,
  ApiError,
  adminSecurityLogApi,
  adminUsersApi,
  type FilterGroup,
} from "@/lib/api";
import { countActiveConditions, emptyFilter } from "@/lib/filters/model";
import { useSavedFilters } from "@/lib/filters/useSavedFilters";
import { nameParts } from "@/lib/personDisplay";
import {
  describeSecurityEntry,
  securityActionIcon,
  securityActionLabel,
  securityLogFilterFields,
} from "@/lib/securityLog";
import { formatDateTime, parseUserAgent } from "@/lib/timeFormat";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";

const PAGE_SIZE = 50;
const ADMIN_SECURITY_LOG_SURFACE = "admin_security_log";

function SecurityLogRow({
  entry,
  isLast,
  onOpenUser,
}: {
  entry: AdminSecurityLogEntry;
  isLast: boolean;
  onOpenUser: (userId: number) => void;
}) {
  function person(id: number | null, name: string | null, email: string) {
    return (
      <LogPerson
        user={nameParts(name)}
        name={name ?? email}
        title={email}
        onOpen={id === null ? undefined : () => onOpenUser(id)}
      />
    );
  }
  const owner = person(entry.user_id, entry.user_name, entry.user_email);
  const facts: Parameters<typeof FactTable>[0]["facts"] = [["Account", entry.user_email]];
  if (entry.by_admin) {
    facts.push(
      ["Admin", entry.actor_email],
      ["Admin's IP address", entry.ip_address ?? "Unknown"],
      ["Admin's browser", parseUserAgent(entry.user_agent)],
    );
  }
  facts.push(["Time", formatDateTime(entry.created_at)]);

  return (
    <LogRow
      icon={securityActionIcon(entry.action)}
      label={securityActionLabel(entry.action)}
      details={<FactTable facts={facts} />}
      at={entry.created_at}
      isLast={isLast}
    >
      {describeSecurityEntry(entry, {
        actor: person(entry.actor_id, entry.actor_name, entry.actor_email),
        their: entry.by_admin ? <>{owner}'s</> : "their",
        them: owner,
        Their: <>{owner}'s</>,
      })}
    </LogRow>
  );
}

export default function AdminSecurityLogPage() {
  const [entries, setEntries] = useState<AdminSecurityLogEntry[] | null>(null);
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [users, setUsers] = useState<AdminUserListItem[] | null>(null);
  const [search, setSearch] = useState("");
  const query = useDebouncedValue(search.trim());
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const savedFilters = useSavedFilters(ADMIN_SECURITY_LOG_SURFACE);
  const filterFields = useMemo(() => securityLogFilterFields(users ?? []), [users]);
  const filterCount = countActiveConditions(filter);
  const filtered = !!query || filterCount > 0;
  // Changes with the filters, so a load they interrupted is dropped.
  const loadId = useRef(0);

  const { setPanel, clearPanel } = useSetLayoutPanel();
  const [panelUserId, setPanelUserId] = useState<number | null>(null);

  useEffect(() => {
    if (panelUserId === null) {
      clearPanel();
      return;
    }
    setPanel(
      <AdminUserPanel userId={panelUserId} onClose={() => setPanelUserId(null)} />,
      ADMIN_USER_PANEL_WIDTH,
    );
  }, [panelUserId, setPanel, clearPanel]);
  useEffect(() => clearPanel, [clearPanel]);

  useEffect(() => {
    adminUsersApi
      .list()
      .then(setUsers)
      .catch(() => setUsers([]));
  }, []);

  useEffect(() => {
    const id = ++loadId.current;
    setNextBeforeId(null);
    setLoadError(null);
    adminSecurityLogApi
      .list({ limit: PAGE_SIZE, q: query, filter })
      .then((page) => {
        if (id !== loadId.current) return;
        setEntries(page.items);
        setNextBeforeId(page.next_before_id);
      })
      .catch((e) => {
        if (id !== loadId.current) return;
        setLoadError(e instanceof ApiError ? e.message : "Failed to load the security log.");
      });
  }, [query, filter]);

  async function handleLoadMore() {
    if (nextBeforeId === null) return;
    const id = loadId.current;
    setLoadingMore(true);
    setLoadError(null);
    try {
      const page = await adminSecurityLogApi.list({
        limit: PAGE_SIZE,
        before_id: nextBeforeId,
        q: query,
        filter,
      });
      if (id !== loadId.current) return;
      setEntries((prev) => [...(prev ?? []), ...page.items]);
      setNextBeforeId(page.next_before_id);
    } catch (e) {
      if (id !== loadId.current) return;
      setLoadError(e instanceof ApiError ? e.message : "Failed to load more entries.");
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <div>
      <PageHeader heading="Security log" />

      <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", marginBottom: "14px" }}>
        <div style={{ flex: "1 1 220px", minWidth: "180px" }}>
          <Input
            aria-label="Search the security log"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => setSearch("")}
            placeholder="Search names, emails, and Discord usernames"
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
          title="Filter security log"
          fields={filterFields}
          loading={users === null}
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
          icon={<IconShield size={28} />}
          title={filtered ? "No matching activity" : "No activity yet"}
          description={
            filtered
              ? "No entries match the current filters."
              : "Sign-ins and account security changes will show up here."
          }
        />
      ) : (
        <>
          <Card radius="lg" style={{ padding: "8px 12px" }}>
            {entries.map((entry, i) => (
              <SecurityLogRow
                key={entry.id}
                entry={entry}
                isLast={i === entries.length - 1}
                onOpenUser={setPanelUserId}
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
    </div>
  );
}
