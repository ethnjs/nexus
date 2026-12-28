"use client";

import { useState } from "react";
import { FactTable } from "@/components/tournament/settings/AuditLogParts";
import { Button } from "@/components/ui/Button";
import { LogPerson, LogRow } from "@/components/ui/LogRow";
import { ApiError, type MySecurityLogEntry, type MySecurityLogPage, usersApi } from "@/lib/api";
import { describeSecurityEntry, securityActionIcon, securityActionLabel } from "@/lib/securityLog";
import { formatDateTime, parseUserAgent } from "@/lib/timeFormat";
import { useAuth } from "@/lib/useAuth";

const MESSAGE_STYLE = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-tertiary)",
  paddingBottom: "20px",
} as const;

function entryFacts(entry: MySecurityLogEntry): [label: string, value: string][] {
  const time: [string, string] = ["Time", formatDateTime(entry.created_at)];
  if (entry.by_admin) return [time];
  const device = parseUserAgent(entry.user_agent);
  return [
    ["Device", entry.is_current ? `${device} (this device)` : device],
    ["IP address", entry.ip_address ?? "Unknown"],
    time,
  ];
}

export function RecentActivity({
  initialPage,
}: {
  /** null when it failed to load. */
  initialPage: MySecurityLogPage | null;
}) {
  const { user } = useAuth();
  const [page, setPage] = useState(initialPage);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleLoadMore() {
    if (!page || page.next_before_id === null) return;
    setLoadingMore(true);
    setError(null);
    try {
      const next = await usersApi.securityLog(page.next_before_id);
      setPage({ ...next, items: [...page.items, ...next.items] });
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
    } finally {
      setLoadingMore(false);
    }
  }

  if (!page) return <p style={MESSAGE_STYLE}>Failed to load recent activity.</p>;
  if (page.items.length === 0) {
    return <p style={MESSAGE_STYLE}>Sign-ins and changes to your account will show up here.</p>;
  }

  return (
    <div>
      {/* Pulls the rows' own padding out to the section's edge. */}
      <div style={{ margin: "8px -12px" }}>
        {page.items.map((entry, i) => (
          <LogRow
            key={entry.id}
            icon={securityActionIcon(entry.action)}
            label={securityActionLabel(entry.action)}
            details={<FactTable facts={entryFacts(entry)} />}
            at={entry.created_at}
            isLast={i === page.items.length - 1}
          >
            {describeSecurityEntry(entry, {
              actor: entry.by_admin ? (
                <strong>A NEXUS admin</strong>
              ) : (
                <LogPerson user={user ?? {}} name="You" />
              ),
              their: "your",
              them: "you",
              Their: "Your",
            })}
          </LogRow>
        ))}
      </div>
      {error && <p style={{ ...MESSAGE_STYLE, color: "var(--color-danger)" }}>{error}</p>}
      {page.next_before_id !== null && (
        <div style={{ display: "flex", justifyContent: "center", paddingBottom: "20px" }}>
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
    </div>
  );
}
