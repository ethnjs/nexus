"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import { CreatorHoverCard } from "@/components/tournament/CreatorHoverCard";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconMail, IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import table from "@/components/ui/Table.module.css";
import { ApiError, auditLogApi, type TournamentEmail } from "@/lib/api";
import { CodeBadge } from "@/lib/auditLog";
import { personName } from "@/lib/personDisplay";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDateTime } from "@/lib/timeFormat";

const PAGE_SIZE = 50;
const SEARCH_DELAY_MS = 250;

// Recipient / Status / For / Sent by / Time
const ROW_COLUMNS = "minmax(170px, 1.6fr) 84px minmax(130px, 1.3fr) minmax(110px, 1.1fr) 156px";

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

const STATUS_BADGES = {
  queued: {
    variant: "pending",
    label: "Queued",
    title: "Waiting to go out. Its time is when it was queued.",
  },
  sent: {
    variant: "confirmed",
    label: "Sent",
    title: "Accepted by the email provider. It can still bounce.",
  },
  failed: {
    variant: "declined",
    label: "Failed",
    title:
      "It couldn't be sent: the address bounced or reported spam before, the invite was turned off, or the email provider refused it.",
  },
  bounced: {
    variant: "declined",
    label: "Bounced",
    title: "The address refused the email. NEXUS won't email it again.",
  },
  complained: {
    variant: "warning",
    label: "Spam",
    title: "The recipient reported it as spam. NEXUS won't email them any more invites.",
  },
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
  const badge = STATUS_BADGES[email.status];
  // The name is saved whole, so its first and last words give the initials.
  const nameWords = email.name?.trim().split(/\s+/) ?? [];
  return (
    <div className={table.row}>
      <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
        <AvatarCircle
          user={{
            first_name: nameWords[0],
            last_name: nameWords.length > 1 ? nameWords.at(-1) : null,
          }}
          size="xs"
        />
        <TwoLines
          primary={email.name || email.email || "Address not recorded"}
          secondary={email.name ? email.email : null}
        />
      </div>
      <Badge variant={badge.variant} title={badge.title} style={{ justifySelf: "start" }}>
        {badge.label}
      </Badge>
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
export function EmailsTab({ tournamentId }: { tournamentId: number }) {
  const [emails, setEmails] = useState<TournamentEmail[] | null>(null);
  const [nextBefore, setNextBefore] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  // The search the list shows, which follows the input once typing pauses.
  const [query, setQuery] = useState("");
  // Changes with the search, so a load it interrupted is dropped.
  const loadId = useRef(0);

  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    const id = ++loadId.current;
    setError(null);
    auditLogApi
      .emails(tournamentId, { limit: PAGE_SIZE, q: query })
      .then((page) => {
        if (id !== loadId.current) return;
        setEmails(page.items);
        setNextBefore(page.next_before);
      })
      .catch((e) => {
        if (id !== loadId.current) return;
        setError(e instanceof ApiError ? e.message : "Failed to load emails.");
      });
  }, [tournamentId, query]);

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
      <div style={{ marginBottom: "10px" }}>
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
          title={query ? "No matching emails" : "No emails sent yet"}
          description={
            query
              ? "No emails match your search."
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
