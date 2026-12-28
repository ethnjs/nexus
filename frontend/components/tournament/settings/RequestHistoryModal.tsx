import { Badge } from "@/components/ui/Badge";
import { FormattedText } from "@/components/ui/FormattedText";
import { Modal } from "@/components/ui/Modal";
import type { SentTournamentRequest } from "@/lib/api";
import { formatDateTime } from "@/lib/timeFormat";

const STATUS_BADGE = {
  pending: { variant: "pending", label: "Requested" },
  approved: { variant: "confirmed", label: "Approved" },
  declined: { variant: "declined", label: "Declined" },
} as const;

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  lineHeight: 1.6,
  color: "var(--color-text-secondary)",
  overflowWrap: "anywhere",
} as const;

function answerOf(request: SentTournamentRequest): string | null {
  if (!request.reviewed_at) return null;
  const at = formatDateTime(request.reviewed_at);
  if (request.status === "declined") return `Declined ${at}:`;
  if (request.approved_limit === null) return `Verified ${at}`;
  return `Approved for ${request.approved_limit.toLocaleString()} emails every 24 hours, ${at}`;
}

function RequestEntry({ request }: { request: SentTournamentRequest }) {
  const status = STATUS_BADGE[request.status];
  const answer = answerOf(request);
  return (
    <li
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "8px",
        padding: "16px 0",
        borderTop: "1px solid var(--color-border)",
      }}
    >
      <div style={{ display: "flex", alignItems: "flex-start", gap: "12px" }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <p style={{ ...textStyle, fontWeight: 600, color: "var(--color-text-primary)" }}>
            {request.requested_limit === null
              ? "Verification"
              : `${request.requested_limit.toLocaleString()} emails every 24 hours`}
          </p>
          <p style={{ ...textStyle, fontSize: "12px", color: "var(--color-text-tertiary)" }}>
            {request.requested_by_name ?? "Deleted account"}, {formatDateTime(request.created_at)}
          </p>
        </div>
        <Badge variant={status.variant}>{status.label}</Badge>
      </div>
      <div style={{ ...textStyle, color: "var(--color-text-primary)", whiteSpace: "pre-wrap" }}>
        <FormattedText markdown={request.note} variant="rich" />
      </div>
      {answer && (
        <div style={{ ...textStyle, whiteSpace: "pre-wrap" }}>
          {answer}
          {request.decline_reason && (
            <FormattedText markdown={request.decline_reason} variant="rich" />
          )}
        </div>
      )}
    </li>
  );
}

/** Everything the tournament has asked NEXUS for, newest first, with the answers. */
export function RequestHistoryModal({
  requests,
  onClose,
}: {
  requests: SentTournamentRequest[];
  onClose: () => void;
}) {
  return (
    <Modal title="Requests" onClose={onClose} width={520}>
      <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {requests.map((request) => (
          <RequestEntry key={request.id} request={request} />
        ))}
      </ul>
    </Modal>
  );
}
