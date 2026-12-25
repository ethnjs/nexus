"use client";

import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { EmailsTab } from "@/components/tournament/settings/EmailsTab";
import { SettingsPageHeader } from "@/components/tournament/settings/SettingsPageHeader";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dropdown } from "@/components/ui/Dropdown";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconChevronRight, IconGavel, IconLock } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { TabStrip } from "@/components/ui/TabStrip";
import {
  ApiError,
  type AuditLogActor,
  type AuditLogEntry,
  type AuditLogPage,
  type AuditLogParams,
  auditLogApi,
} from "@/lib/api";
import {
  ACTION_LABELS,
  ALL_AUDIT_ACTIONS,
  auditActorName,
  describeAuditLogRow,
} from "@/lib/auditLog";
import { groupAuditLogEntries } from "@/lib/auditLogGroups";
import { personName } from "@/lib/personDisplay";
import { formatRelativeTime } from "@/lib/timeFormat";
import { useAuth } from "@/lib/useAuth";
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

function AuditLogRow({ entries, isLast }: { entries: AuditLogEntry[]; isLast: boolean }) {
  const [entry] = entries;
  const [hovered, setHovered] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const { timeZone, isSimple } = useTournament();
  const { summary, details, hideActor } = describeAuditLogRow(entries, { timeZone, isSimple });
  const hasDetails = !!details && details.length > 0;

  return (
    <div
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onClick={() => hasDetails && setExpanded((v) => !v)}
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: "10px",
        padding: "10px 12px",
        borderBottom: isLast ? "none" : "1px solid var(--color-border)",
        background: hovered ? "var(--color-bg)" : "transparent",
        transition: "background 100ms ease",
        cursor: hasDetails ? "pointer" : "default",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          width: "16px",
          height: "22px",
          flexShrink: 0,
          color: "var(--color-text-tertiary)",
        }}
      >
        {hasDetails && (
          <IconChevronRight
            size={12}
            style={{ transform: expanded ? "rotate(90deg)" : "rotate(0deg)" }}
          />
        )}
      </div>
      {hideActor ? (
        <div style={{ width: "28px", flexShrink: 0 }} />
      ) : (
        <AvatarCircle user={entry.actor} size="sm" />
      )}
      <div style={{ flex: 1, minWidth: 0 }}>
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-text-primary)",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {hideActor ? (
            summary
          ) : (
            <>
              <strong>{auditActorName(entry)}</strong>
              {entry.actor_email && (
                <span style={{ marginLeft: "6px", color: "var(--color-text-tertiary)" }}>
                  {entry.actor_email}
                </span>
              )}{" "}
              — {summary}
            </>
          )}
        </p>
        <span
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "11px",
            fontWeight: 600,
            textTransform: "uppercase",
            letterSpacing: "0.06em",
            color: "var(--color-text-tertiary)",
          }}
        >
          {ACTION_LABELS[entry.action] ?? entry.action}
        </span>

        {expanded && hasDetails && (
          <ol
            style={{
              margin: "8px 0 0",
              paddingLeft: "18px",
              display: "flex",
              flexDirection: "column",
              gap: "4px",
            }}
          >
            {details.map((d, i) => (
              <li
                // biome-ignore lint/suspicious/noArrayIndexKey: an entry's details are static and never reordered
                key={i}
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "12px",
                  color: "var(--color-text-secondary)",
                }}
              >
                {d}
              </li>
            ))}
          </ol>
        )}
      </div>
      <span
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "12px",
          color: "var(--color-text-tertiary)",
          whiteSpace: "nowrap",
          flexShrink: 0,
        }}
      >
        {formatRelativeTime(entry.created_at)}
      </span>
    </div>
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
  const [actionFilter, setActionFilter] = useState("");
  const [userFilter, setUserFilter] = useState("");
  // Changes with the filters, so a load they interrupted is dropped.
  const loadId = useRef(0);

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
    setEntries(null);
    setLoadError(null);
    loadMoreRows(
      tournamentId,
      {
        action: actionFilter || undefined,
        actor_id: userFilter ? Number(userFilter) : undefined,
      },
      { items: [], next_before_id: null },
    )
      .then((page) => {
        if (id !== loadId.current) return;
        setEntries(page.items);
        setNextBeforeId(page.next_before_id);
      })
      .catch((e) => {
        if (id !== loadId.current) return;
        setLoadError(e instanceof ApiError ? e.message : "Failed to load the audit log.");
      });
  }, [tournamentId, canViewAuditLog, actionFilter, userFilter]);

  async function handleLoadMore() {
    if (entries === null || nextBeforeId === null) return;
    const id = loadId.current;
    setLoadingMore(true);
    try {
      const page = await loadMoreRows(
        tournamentId,
        {
          action: actionFilter || undefined,
          actor_id: userFilter ? Number(userFilter) : undefined,
        },
        { items: entries, next_before_id: nextBeforeId },
      );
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

  const actionOptions = [
    { value: "", label: "All actions" },
    ...ALL_AUDIT_ACTIONS.map((a) => ({ value: a, label: ACTION_LABELS[a] ?? a })),
  ];
  const userOptions = [
    { value: "", label: "All users" },
    ...(actors ?? []).map((a) => ({
      value: String(a.actor.user_id),
      label: personName(a.actor),
    })),
  ];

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
        <EmailsTab tournamentId={tournamentId} />
      ) : (
        <>
          <div style={{ display: "flex", gap: "10px", marginBottom: "14px" }}>
            <Dropdown
              value={actionFilter}
              onChange={setActionFilter}
              options={actionOptions}
              placeholder="Filter by action"
              size="md"
              variant="secondary"
            />
            <Dropdown
              value={userFilter}
              onChange={setUserFilter}
              options={userOptions}
              placeholder="Filter by user"
              size="md"
              variant="secondary"
            />
          </div>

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
            <LoadingState />
          ) : entries.length === 0 ? (
            <EmptyState
              card
              icon={<IconGavel size={28} />}
              title="No activity yet"
              description={
                actionFilter || userFilter
                  ? "No entries match the current filters."
                  : "Actions taken in this tournament will show up here."
              }
            />
          ) : (
            <>
              <Card radius="lg" style={{ padding: "8px 12px" }}>
                {rows.map((row, i) => (
                  <AuditLogRow key={row[0].id} entries={row} isLast={i === rows.length - 1} />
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
