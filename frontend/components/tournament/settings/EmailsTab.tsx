"use client";

import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { CreatorHoverCard } from "@/components/tournament/CreatorHoverCard";
import { EmailStatusBadge } from "@/components/tournament/settings/EmailStatusBadge";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import { IconMail, IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import table from "@/components/ui/Table.module.css";
import {
  ApiError,
  type AuditLogActor,
  auditLogApi,
  type FilterGroup,
  type TournamentEmail,
} from "@/lib/api";
import { CodeBadge } from "@/lib/auditLog";
import { emailFilterFields } from "@/lib/auditLogFilters";
import { AUDIT_LOG_EMAILS } from "@/lib/displayConfigSurfaces";
import { countActiveConditions, emptyFilter } from "@/lib/filters/model";
import { useSavedFilters } from "@/lib/filters/useSavedFilters";
import { nameParts, personName } from "@/lib/personDisplay";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDateTime } from "@/lib/timeFormat";
import { useDebouncedValue } from "@/lib/useDebouncedValue";

const PAGE_SIZE = 50;

// Recipient / Status / For / Sent by / Time
const ROW_COLUMNS = "minmax(170px, 1.6fr) 84px minmax(130px, 1.3fr) minmax(110px, 1.1fr) 172px";

const ELLIPSIS = {
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
} as const;

const CELL_TEXT = {
  ...ELLIPSIS,
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

/** What the email was for, as a line of text and an optional second line. */
function describePurpose(email: TournamentEmail): { title: string; detail: string | null } {
  switch (email.purpose) {
    case "join_code":
      return { title: "Invite", detail: email.join_code_label };
    case "import":
      return { title: "Added by an import", detail: email.form_name };
    case "members":
      return { title: "Member invite", detail: null };
    case "switch":
      return { title: "Guest invite", detail: null };
  }
}

function senderName(email: TournamentEmail): string {
  return email.sender.user_id === null
    ? (email.sender_name ?? "Deleted user")
    : personName(email.sender);
}

function TwoLines({ primary, secondary }: { primary: ReactNode; secondary: string | null }) {
  return (
    <div style={{ minWidth: 0 }}>
      <p style={{ ...CELL_TEXT, color: "var(--color-text-primary)" }}>{primary}</p>
      {secondary && (
        <p style={{ ...CELL_TEXT, fontSize: "12px", color: "var(--color-text-tertiary)" }}>
          {secondary}
        </p>
      )}
    </div>
  );
}

function EmailRow({ email }: { email: TournamentEmail }) {
  const purpose = describePurpose(email);
  return (
    <div className={table.row}>
      <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
        <AvatarCircle user={nameParts(email.name)} size="xs" />
        <TwoLines
          primary={email.name || email.email || "Address not recorded"}
          secondary={email.name ? email.email : null}
        />
      </div>
      <EmailStatusBadge status={email.status} />
      <TwoLines
        primary={
          <>
            {purpose.title}
            {email.join_code && (
              <>
                {" "}
                <CodeBadge code={email.join_code} />
              </>
            )}
          </>
        }
        secondary={purpose.detail}
      />
      {email.sender.user_id === null ? (
        <span style={CELL_TEXT}>{senderName(email)}</span>
      ) : (
        <CreatorHoverCard
          creator={email.sender}
          noMembershipLabel="No membership in this tournament"
        />
      )}
      <span style={{ ...CELL_TEXT, fontFamily: "var(--font-mono)", fontSize: "12px" }}>
        {formatDateTime(email.at)}
      </span>
    </div>
  );
}

/** Every email the tournament has sent, a page at a time. Reloads each time it's mounted. */
export function EmailsTab({
  tournamentId,
  actors,
}: {
  tournamentId: number;
  /** Who a filter can name as the sender; null while they load. */
  actors: AuditLogActor[] | null;
}) {
  const [emails, setEmails] = useState<TournamentEmail[] | null>(null);
  const [nextBefore, setNextBefore] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const query = useDebouncedValue(search.trim());
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const savedFilters = useSavedFilters(AUDIT_LOG_EMAILS, tournamentId);
  const filterFields = useMemo(() => emailFilterFields(actors ?? []), [actors]);
  const filterCount = countActiveConditions(filter);
  const filtered = !!query || filterCount > 0;
  // Changes with the filters, so a load it interrupted is dropped.
  const loadId = useRef(0);

  useEffect(() => {
    const id = ++loadId.current;
    setNextBefore(null);
    setError(null);
    auditLogApi
      .emails(tournamentId, { limit: PAGE_SIZE, q: query, filter })
      .then((page) => {
        if (id !== loadId.current) return;
        setEmails(page.items);
        setNextBefore(page.next_before);
      })
      .catch((e) => {
        if (id !== loadId.current) return;
        setError(e instanceof ApiError ? e.message : "Failed to load emails.");
      });
  }, [tournamentId, query, filter]);

  async function handleLoadMore() {
    if (nextBefore === null) return;
    const id = loadId.current;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await auditLogApi.emails(tournamentId, {
        limit: PAGE_SIZE,
        before: nextBefore,
        q: query,
        filter,
      });
      if (id !== loadId.current) return;
      setEmails((prev) => [...(prev ?? []), ...page.items]);
      setNextBefore(page.next_before);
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
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => setSearch("")}
            placeholder="Search emails"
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
          loading={actors === null}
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
          title={filtered ? "No matching emails" : "No emails sent yet"}
          description={
            filtered
              ? "No emails match the current filters."
              : "Invites and member invitations this tournament emails will show up here."
          }
        />
      ) : (
        <>
          <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
            <div className={table.table} style={{ gridTemplateColumns: ROW_COLUMNS }}>
              <div ref={stickyHeader} className={table.header}>
                <span>Recipient</span>
                <span>Status</span>
                <span>For</span>
                <span>Sent by</span>
                <span>Time</span>
              </div>
              {emails.map((email, i) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: one send can email an address twice at the same time, and rows hold no state
                <EmailRow key={`${email.at}-${email.email}-${i}`} email={email} />
              ))}
            </div>
          </Card>

          {nextBefore !== null && (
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
