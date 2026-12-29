"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { EmailStatusBadge } from "@/components/tournament/settings/EmailStatusBadge";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import { IconChevronRight, IconMail, IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import table from "@/components/ui/Table.module.css";
import { CELL_TEXT, TwoLines } from "@/components/ui/TwoLines";
import { adminEmailFilterFields, emailKindLabel, groupAdminEmails } from "@/lib/adminEmails";
import {
  type AdminEmail,
  type AdminTournament,
  type AdminUserListItem,
  ApiError,
  adminEmailsApi,
  adminTournamentsApi,
  adminUsersApi,
  type FilterGroup,
} from "@/lib/api";
import { CodeBadge } from "@/lib/auditLog";
import { countActiveConditions, emptyFilter } from "@/lib/filters/model";
import { useSavedFilters } from "@/lib/filters/useSavedFilters";
import { loadMoreRows } from "@/lib/logGroups";
import { nameParts } from "@/lib/personDisplay";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDateTime } from "@/lib/timeFormat";
import { useDebouncedValue } from "@/lib/useDebouncedValue";

const ADMIN_EMAILS_SURFACE = "admin_emails";

// Expand / Recipient / Status / Email / Sent by / Time
const ROW_COLUMNS =
  "16px minmax(170px, 1.5fr) 96px minmax(170px, 1.5fr) minmax(110px, 1fr) minmax(172px, auto)";

function RecipientCell({ email }: { email: AdminEmail }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
      <AvatarCircle user={nameParts(email.name)} size="xs" />
      <TwoLines primary={email.name || email.email} secondary={email.name ? email.email : null} />
    </div>
  );
}

function TimeCell({ email }: { email: AdminEmail }) {
  return (
    <span style={{ ...CELL_TEXT, fontFamily: "var(--font-mono)", fontSize: "12px" }}>
      {formatDateTime(email.finished_at ?? email.created_at)}
    </span>
  );
}

function ErrorText({ email }: { email: AdminEmail }) {
  if (!email.error) return null;
  return (
    <p style={{ ...CELL_TEXT, fontSize: "12px", whiteSpace: "normal" }} title={email.error}>
      {email.error}
    </p>
  );
}

/** How many of a mass email's recipients have each status. */
function StatusCounts({ emails }: { emails: AdminEmail[] }) {
  const counts = new Map<AdminEmail["status"], number>();
  for (const { status } of emails) counts.set(status, (counts.get(status) ?? 0) + 1);
  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: "4px" }}>
      {[...counts].map(([status, count]) => (
        <EmailStatusBadge key={status} status={status} count={count} />
      ))}
    </div>
  );
}

/** One email, or a mass email that opens to its recipients. */
function EmailRow({ emails }: { emails: AdminEmail[] }) {
  const [email] = emails;
  const [expanded, setExpanded] = useState(false);
  const isGroup = emails.length > 1;
  const about =
    email.kind === "announcement"
      ? [email.subject]
      : [email.tournament_name, email.join_code_label ?? email.form_name].filter(Boolean);

  return (
    <>
      <div
        className={isGroup ? `${table.row} ${table.clickable}` : table.row}
        onClick={isGroup ? () => setExpanded((v) => !v) : undefined}
      >
        {isGroup ? (
          <button
            type="button"
            aria-label={expanded ? "Hide recipients" : "Show recipients"}
            aria-expanded={expanded}
            style={{
              display: "flex",
              padding: 0,
              border: "none",
              background: "none",
              color: "var(--color-text-tertiary)",
              cursor: "pointer",
            }}
          >
            <IconChevronRight
              size={12}
              style={{ transform: expanded ? "rotate(90deg)" : "rotate(0deg)" }}
            />
          </button>
        ) : (
          <span />
        )}
        {isGroup ? (
          <span style={{ ...CELL_TEXT, fontWeight: 600, color: "var(--color-text-primary)" }}>
            {emails.length} people
          </span>
        ) : (
          <RecipientCell email={email} />
        )}
        {isGroup ? <StatusCounts emails={emails} /> : <EmailStatusBadge status={email.status} />}
        <div style={{ minWidth: 0 }} title={email.subject}>
          <TwoLines
            primary={
              <>
                {emailKindLabel(email)}
                {email.join_code && (
                  <>
                    {" "}
                    <CodeBadge code={email.join_code} />
                  </>
                )}
              </>
            }
            secondary={about.join(", ") || null}
          />
          {!isGroup && <ErrorText email={email} />}
        </div>
        {email.from_tournament || email.announcement_id !== null ? (
          <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
            <AvatarCircle user={nameParts(email.sender_name)} size="xs" />
            <span style={CELL_TEXT}>{email.sender_name ?? "Deleted user"}</span>
          </div>
        ) : (
          <span style={{ ...CELL_TEXT, color: "var(--color-text-tertiary)" }}>NEXUS</span>
        )}
        <TimeCell email={email} />
      </div>
      {expanded &&
        emails.map((recipient) => (
          <div key={recipient.id} className={table.row}>
            <span />
            <RecipientCell email={recipient} />
            <EmailStatusBadge status={recipient.status} />
            <div style={{ gridColumn: "span 2", minWidth: 0 }}>
              <ErrorText email={recipient} />
            </div>
            <TimeCell email={recipient} />
          </div>
        ))}
    </>
  );
}

/** Every email NEXUS sent or tried to send, with each mass email as one row. */
export function SentEmails() {
  const [emails, setEmails] = useState<AdminEmail[] | null>(null);
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [users, setUsers] = useState<AdminUserListItem[] | null>(null);
  const [tournaments, setTournaments] = useState<AdminTournament[] | null>(null);
  const [search, setSearch] = useState("");
  const query = useDebouncedValue(search.trim());
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const savedFilters = useSavedFilters(ADMIN_EMAILS_SURFACE);
  const filterFields = useMemo(
    () => adminEmailFilterFields(users ?? [], tournaments ?? []),
    [users, tournaments],
  );
  const filterCount = countActiveConditions(filter);
  const filtered = !!query || filterCount > 0;
  const rows = useMemo(() => groupAdminEmails(emails ?? []), [emails]);
  // Changes with the filters, so a load they interrupted is dropped.
  const loadId = useRef(0);

  useEffect(() => {
    adminUsersApi
      .list()
      .then(setUsers)
      .catch(() => setUsers([]));
    adminTournamentsApi
      .list()
      .then(setTournaments)
      .catch(() => setTournaments([]));
  }, []);

  useEffect(() => {
    const id = ++loadId.current;
    setNextBeforeId(null);
    setError(null);
    loadMoreRows(
      { items: [], next_before_id: null },
      (page) => adminEmailsApi.list({ ...page, q: query, filter }),
      groupAdminEmails,
    )
      .then((page) => {
        if (id !== loadId.current) return;
        setEmails(page.items);
        setNextBeforeId(page.next_before_id);
      })
      .catch((e) => {
        if (id !== loadId.current) return;
        setError(e instanceof ApiError ? e.message : "Failed to load emails.");
      });
  }, [query, filter]);

  async function handleLoadMore() {
    if (emails === null || nextBeforeId === null) return;
    const id = loadId.current;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await loadMoreRows(
        { items: emails, next_before_id: nextBeforeId },
        (next) => adminEmailsApi.list({ ...next, q: query, filter }),
        groupAdminEmails,
      );
      if (id !== loadId.current) return;
      setEmails(page.items);
      setNextBeforeId(page.next_before_id);
    } catch (e) {
      if (id !== loadId.current) return;
      setError(e instanceof ApiError ? e.message : "Failed to load more emails.");
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", marginBottom: "14px" }}>
        <div style={{ flex: "1 1 220px", minWidth: "180px" }}>
          <Input
            aria-label="Search emails"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => setSearch("")}
            placeholder="Search recipients, senders, tournaments, and invite codes"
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
          title="Filter emails"
          fields={filterFields}
          loading={users === null || tournaments === null}
          filter={filter}
          saved={savedFilters}
          onApply={setFilter}
          onClose={() => setShowFilterModal(false)}
        />
      )}

      {error && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
            marginBottom: "10px",
          }}
        >
          {error}
        </p>
      )}

      {emails === null ? (
        !error && <LoadingState />
      ) : emails.length === 0 ? (
        <EmptyState
          card
          icon={<IconMail size={28} />}
          title={filtered ? "No matching emails" : "No recent emails"}
          description={
            filtered ? "No emails match the current filters." : "Emails show up here for 30 days."
          }
        />
      ) : (
        <>
          <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
            <div className={table.table} style={{ gridTemplateColumns: ROW_COLUMNS }}>
              <div ref={stickyHeader} className={table.header}>
                <span />
                <span>Recipient</span>
                <span>Status</span>
                <span>Email</span>
                <span>Sent by</span>
                <span>Time</span>
              </div>
              {rows.map((row) => (
                <EmailRow key={row[0].id} emails={row} />
              ))}
            </div>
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
  );
}
