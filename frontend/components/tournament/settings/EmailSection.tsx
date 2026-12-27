"use client";

import { useCallback, useEffect, useState } from "react";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { TournamentRequestModal } from "@/components/tournament/settings/TournamentRequestModal";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  type EmailUsage,
  type TournamentRequest,
  type TournamentRequestKind,
  tournamentsApi,
} from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/timeFormat";
import { useEmailUsage } from "@/lib/useEmailUsage";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";

function UsageBar({ usage }: { usage: EmailUsage }) {
  const share = Math.min(usage.used / usage.limit, 1);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px", width: "100%" }}>
      <div
        role="progressbar"
        aria-label="Emails used"
        aria-valuenow={usage.used}
        aria-valuemin={0}
        aria-valuemax={usage.limit}
        style={{
          height: "6px",
          borderRadius: "3px",
          background: "var(--color-accent-subtle)",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: `${share * 100}%`,
            height: "100%",
            borderRadius: "3px",
            background:
              share >= 1
                ? "var(--color-danger)"
                : share >= 0.8
                  ? "var(--color-warning)"
                  : "var(--color-accent)",
            transition: "width 200ms ease",
          }}
        />
      </div>
      <span
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          color: "var(--color-text-primary)",
        }}
      >
        {usage.used.toLocaleString()} of {usage.limit.toLocaleString()} used in the last 24 hours
      </span>
      {usage.next_freed_at && (
        <span
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "12px",
            color: "var(--color-text-tertiary)",
          }}
        >
          {usage.next_freed_count.toLocaleString()} more{" "}
          {usage.next_freed_count === 1 ? "frees" : "free"} up {formatDateTime(usage.next_freed_at)}
        </span>
      )}
    </div>
  );
}

/** What became of the last request of a kind, for its row's helper. */
function requestStatus(request: TournamentRequest | undefined): string | null {
  if (request?.status === "pending")
    return `Requested ${formatDate(request.created_at)}. We'll email whoever asked once it's reviewed.`;
  if (request?.status === "declined")
    return `Your last request was declined: ${request.decline_reason}`;
  return null;
}

/** Whether the tournament is verified, how much email it has sent, and requests for either. */
export function EmailSection({ tournamentId, locked }: { tournamentId: number; locked: boolean }) {
  const { usage } = useEmailUsage(tournamentId);
  const [requests, setRequests] = useState<TournamentRequest[] | null>(null);
  const [requesting, setRequesting] = useState<TournamentRequestKind | null>(null);

  const reload = useCallback(() => {
    tournamentsApi
      .requests(tournamentId)
      .then(setRequests)
      .catch(() => {});
  }, [tournamentId]);
  useEffect(reload, [reload]);
  useRefetchOnFocus(reload);

  const verification = requests?.find((r) => r.kind === "verification");
  const limit = requests?.find((r) => r.kind === "email_limit");

  function requestButton(kind: TournamentRequestKind, last: TournamentRequest | undefined) {
    if (last?.status === "pending") return <Badge variant="pending">Requested</Badge>;
    return (
      <Button
        type="button"
        variant="secondary"
        size="md"
        disabled={locked || !requests}
        onClick={() => setRequesting(kind)}
      >
        {last?.status === "declined"
          ? "Request again"
          : kind === "verification"
            ? "Request"
            : "Request more"}
      </Button>
    );
  }

  return (
    <SettingsSection title="Verification and Email">
      <SettingsRow
        label="Verification"
        helper={
          usage?.is_verified
            ? "NEXUS confirmed this tournament, so it can send email."
            : (requestStatus(verification) ??
              "Verified tournaments can email invites and invite people from imports.")
        }
        alignEnd
        last={!usage?.is_verified}
      >
        {usage &&
          (usage.is_verified ? (
            <Badge variant="confirmed">Verified</Badge>
          ) : (
            requestButton("verification", verification)
          ))}
      </SettingsRow>
      {usage?.is_verified && (
        <>
          <SettingsRow
            label="Email usage"
            helper="Invites and import invitations. Codes and account notices don't count."
          >
            <UsageBar usage={usage} />
          </SettingsRow>
          <SettingsRow
            label="Email limit"
            helper={
              requestStatus(limit) ??
              `This tournament can send ${usage.limit.toLocaleString()} emails every 24 hours.`
            }
            alignEnd
            last
          >
            {requestButton("email_limit", limit)}
          </SettingsRow>
        </>
      )}
      {requesting && usage && (
        <TournamentRequestModal
          tournamentId={tournamentId}
          kind={requesting}
          currentLimit={usage.limit}
          onSent={(request) => setRequests((all) => [request, ...(all ?? [])])}
          onClose={() => setRequesting(null)}
        />
      )}
    </SettingsSection>
  );
}
