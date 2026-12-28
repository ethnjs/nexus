"use client";

import { type ReactNode, useCallback, useEffect, useState } from "react";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { EmailUsageBar } from "@/components/tournament/EmailUsageBar";
import { RequestHistoryModal } from "@/components/tournament/settings/RequestHistoryModal";
import { TournamentRequestModal } from "@/components/tournament/settings/TournamentRequestModal";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { FormattedText } from "@/components/ui/FormattedText";
import {
  type SentTournamentRequest,
  type TournamentRequest,
  type TournamentRequestKind,
  tournamentsApi,
} from "@/lib/api";
import { formatDate } from "@/lib/timeFormat";
import { useEmailUsage } from "@/lib/useEmailUsage";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";

/** What became of the last request of a kind, for its row's helper. */
function requestStatus(request: TournamentRequest | undefined): ReactNode {
  if (request?.status === "pending")
    return `Requested ${formatDate(request.created_at)}. We'll email whoever asked once it's reviewed.`;
  if (request?.status === "declined")
    return (
      <>
        Your last request was declined:
        <FormattedText markdown={request.decline_reason ?? ""} variant="rich" />
      </>
    );
  return null;
}

/** Whether the tournament is verified, how much email it has sent, and requests for either. */
export function EmailSection({ tournamentId, locked }: { tournamentId: number; locked: boolean }) {
  const { usage } = useEmailUsage(tournamentId);
  const [requests, setRequests] = useState<SentTournamentRequest[] | null>(null);
  const [requesting, setRequesting] = useState<TournamentRequestKind | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const hasHistory = !!requests?.length;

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
        last={!usage?.is_verified && !hasHistory}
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
            <EmailUsageBar usage={usage} />
          </SettingsRow>
          <SettingsRow
            label="Email limit"
            helper={
              requestStatus(limit) ??
              `This tournament can send ${usage.limit.toLocaleString()} emails every 24 hours.`
            }
            alignEnd
            last={!hasHistory}
          >
            {requestButton("email_limit", limit)}
          </SettingsRow>
        </>
      )}
      {hasHistory && (
        <SettingsRow
          label="Past requests"
          helper="What this tournament has asked NEXUS for, and the answers."
          alignEnd
          last
        >
          <Button type="button" variant="secondary" size="md" onClick={() => setShowHistory(true)}>
            View
          </Button>
        </SettingsRow>
      )}
      {showHistory && requests && (
        <RequestHistoryModal requests={requests} onClose={() => setShowHistory(false)} />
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
