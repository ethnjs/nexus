"use client";

import { type ReactNode, useEffect, useState } from "react";
import { ownerName } from "@/components/admin/AdminOwnerCell";
import { ADMIN_USER_PANEL_WIDTH, AdminUserPanel } from "@/components/admin/AdminUserPanel";
import { ReviewRequestModal } from "@/components/admin/ReviewRequestModal";
import { TournamentVerifiedIcon } from "@/components/tournament/TournamentVerifiedIcon";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ButtonGroup } from "@/components/ui/ButtonGroup";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconTrophy } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { LogPerson } from "@/components/ui/LogRow";
import type { AdminTournamentRequest, UserSlim } from "@/lib/api";
import { formatDateTime, formatDuration } from "@/lib/timeFormat";
import { formatDates, placeOf, tournamentDisplayName } from "@/lib/tournamentDisplay";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";
import styles from "./TournamentRequests.module.css";

type StatusFilter = AdminTournamentRequest["status"] | "all";

const STATUS_BADGE = {
  pending: { variant: "pending", label: "Pending" },
  approved: { variant: "confirmed", label: "Approved" },
  declined: { variant: "declined", label: "Declined" },
} as const;

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

function plural(count: number, noun: string): string {
  return `${count.toLocaleString()} ${noun}${count === 1 ? "" : "s"}`;
}

function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt style={{ ...textStyle, color: "var(--color-text-tertiary)" }}>{label}</dt>
      <dd
        style={{
          ...textStyle,
          margin: 0,
          color: "var(--color-text-primary)",
          overflowWrap: "anywhere",
        }}
      >
        {children}
      </dd>
    </>
  );
}

function Person({ user, onOpen }: { user: UserSlim | null; onOpen: (userId: number) => void }) {
  if (!user) return "Deleted account";
  return <LogPerson user={user} name={ownerName(user)} onOpen={() => onOpen(user.id)} />;
}

/** What someone wrote, under their name and when. */
function Message({
  user,
  action,
  at,
  onOpenUser,
  children,
}: {
  user: UserSlim | null;
  action?: string;
  at: string;
  onOpenUser: (userId: number) => void;
  children: ReactNode;
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <div
        style={{
          ...textStyle,
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "6px",
        }}
      >
        <span style={{ color: "var(--color-text-primary)" }}>
          <Person user={user} onOpen={onOpenUser} />
        </span>
        {action && <span>{action}</span>}
        <span
          title={formatDateTime(at)}
          style={{ fontSize: "12px", color: "var(--color-text-tertiary)" }}
        >
          {formatDuration(at)} ago
        </span>
      </div>
      {children && (
        <p
          style={{
            ...textStyle,
            fontSize: "14px",
            color: "var(--color-text-primary)",
            lineHeight: 1.6,
            whiteSpace: "pre-wrap",
            overflowWrap: "anywhere",
          }}
        >
          {children}
        </p>
      )}
    </div>
  );
}

function RequestCard({
  request,
  onOpenUser,
  onReview,
}: {
  request: AdminTournamentRequest;
  onOpenUser: (userId: number) => void;
  onReview: (decision: "approve" | "decline") => void;
}) {
  const { tournament } = request;
  const verifying = request.kind === "verification";
  const status = STATUS_BADGE[request.status];

  return (
    <Card radius="lg" className={styles.card} style={{ padding: "20px 24px" }}>
      <div
        style={{
          display: "flex",
          alignItems: "flex-start",
          gap: "12px",
          flexWrap: "wrap",
          marginBottom: "18px",
        }}
      >
        <div style={{ flex: "1 1 260px", display: "flex", flexDirection: "column", gap: "4px" }}>
          <span style={{ display: "flex", alignItems: "center", gap: "7px" }}>
            <a
              href={`/dashboard/tournaments/${tournament.id}/overview`}
              target="_blank"
              rel="noopener"
              title="Open in a new tab"
              style={{
                fontFamily: "var(--font-serif)",
                fontSize: "19px",
                color: "var(--color-text-primary)",
                textDecoration: "none",
              }}
            >
              {tournamentDisplayName(tournament)}
            </a>
            {tournament.is_verified && <TournamentVerifiedIcon size={16} />}
          </span>
          <span style={textStyle}>
            {verifying
              ? "Asked to be verified"
              : `Asked for ${request.requested_limit?.toLocaleString()} emails every 24 hours`}
          </span>
        </div>
        {request.status === "pending" ? (
          <div style={{ display: "flex", gap: "8px" }}>
            <Button type="button" variant="secondary" size="sm" onClick={() => onReview("decline")}>
              Decline
            </Button>
            <Button type="button" variant="primary" size="sm" onClick={() => onReview("approve")}>
              {verifying ? "Verify" : "Approve"}
            </Button>
          </div>
        ) : (
          <Badge variant={status.variant}>{status.label}</Badge>
        )}
      </div>

      <div className={styles.body}>
        <div style={{ display: "flex", flexDirection: "column", gap: "18px", minWidth: 0 }}>
          <Message user={request.requested_by} at={request.created_at} onOpenUser={onOpenUser}>
            {request.note}
          </Message>
          {request.reviewed_at && (
            <Message
              user={request.reviewed_by}
              action={
                request.approved_limit !== null
                  ? `approved ${request.approved_limit.toLocaleString()} emails every 24 hours`
                  : request.status
              }
              at={request.reviewed_at}
              onOpenUser={onOpenUser}
            >
              {request.decline_reason}
            </Message>
          )}
        </div>

        <dl className={styles.details}>
          <Detail label="Owner">
            <Person user={tournament.owner} onOpen={onOpenUser} />
          </Detail>
          <Detail label="Dates">{formatDates(tournament.dates) ?? "Not decided"}</Detail>
          <Detail label="Venue">{placeOf(tournament) ?? "Not decided"}</Detail>
          <Detail label="Level">
            {tournament.level[0].toUpperCase() + tournament.level.slice(1)}
          </Detail>
          <Detail label="State">{tournament.state}</Detail>
          <Detail label="Size">
            {plural(tournament.volunteer_count, "member")},{" "}
            {plural(tournament.event_count, "event")}
          </Detail>
          {tournament.is_verified && (
            <Detail label="Emails">
              {tournament.emails_used.toLocaleString()} of{" "}
              {tournament.daily_email_limit.toLocaleString()} used
            </Detail>
          )}
        </dl>
      </div>
    </Card>
  );
}

/** Requests from tournaments to be verified or to send more email, to approve or decline. */
export function TournamentRequests({
  requests,
  error,
  onReviewed,
}: {
  requests: AdminTournamentRequest[] | null;
  error?: string;
  onReviewed: () => void;
}) {
  const [status, setStatus] = useState<StatusFilter>("pending");
  const [reviewing, setReviewing] = useState<{
    request: AdminTournamentRequest;
    decision: "approve" | "decline";
  } | null>(null);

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

  const visible = (requests ?? []).filter((r) => status === "all" || r.status === status);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      <ButtonGroup
        options={[
          { value: "pending", label: "Pending" },
          { value: "approved", label: "Approved" },
          { value: "declined", label: "Declined" },
          { value: "all", label: "All" },
        ]}
        value={status}
        onChange={(value) => setStatus(value as StatusFilter)}
      />

      {error && <p style={{ ...textStyle, color: "var(--color-danger)" }}>{error}</p>}

      {requests === null ? (
        !error && <LoadingState />
      ) : visible.length === 0 ? (
        <EmptyState
          card
          icon={<IconTrophy size={26} />}
          title={status === "pending" ? "Nothing to review" : "No requests"}
          description={
            status === "pending"
              ? "New requests show up here, and every admin is emailed."
              : "No requests match this status."
          }
        />
      ) : (
        visible.map((request) => (
          <RequestCard
            key={request.id}
            request={request}
            onOpenUser={setPanelUserId}
            onReview={(decision) => setReviewing({ request, decision })}
          />
        ))
      )}

      {reviewing && (
        <ReviewRequestModal
          {...reviewing}
          onReviewed={onReviewed}
          onClose={() => setReviewing(null)}
        />
      )}
    </div>
  );
}
