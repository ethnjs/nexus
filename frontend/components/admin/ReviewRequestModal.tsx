"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { Textarea } from "@/components/ui/Textarea";
import { type AdminTournamentRequest, ApiError, adminTournamentsApi } from "@/lib/api";
import { emailLimitError } from "@/lib/emailLimit";
import { tournamentDisplayName } from "@/lib/tournamentDisplay";
import { useToast } from "@/lib/useToast";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

const MAX_REASON = 2000;

/** Approves a request, at another limit than asked if need be, or declines it with a reason. */
export function ReviewRequestModal({
  request,
  decision,
  onReviewed,
  onClose,
}: {
  request: AdminTournamentRequest;
  decision: "approve" | "decline";
  onReviewed: () => void;
  onClose: () => void;
}) {
  const { show } = useToast();
  const { tournament } = request;
  const name = tournamentDisplayName(tournament);
  const verifying = request.kind === "verification";
  const approving = decision === "approve";
  const [amount, setAmount] = useState(String(request.requested_limit ?? ""));
  const [reason, setReason] = useState("");
  const [fieldError, setFieldError] = useState<string>();
  const [error, setError] = useState<string>();
  const [saving, setSaving] = useState(false);

  async function submit() {
    const problem = approving
      ? verifying
        ? undefined
        : emailLimitError(Number(amount), tournament.daily_email_limit + 1)
      : reason.trim()
        ? undefined
        : "Cannot be empty.";
    setFieldError(problem);
    setError(undefined);
    if (problem) return;
    setSaving(true);
    try {
      if (approving)
        await adminTournamentsApi.approveRequest(
          request.id,
          verifying ? {} : { daily_email_limit: Number(amount) },
        );
      else await adminTournamentsApi.declineRequest(request.id, reason.trim());
      show(approving ? "Request approved" : "Request declined", "success");
      onReviewed();
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setSaving(false);
    }
  }

  return (
    <Modal
      title={
        approving ? (verifying ? "Verify tournament" : "Raise email limit") : "Decline request"
      }
      onClose={onClose}
      closeOnOverlayClick={false}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
        <p style={textStyle}>
          {!approving ? (
            <>
              Whoever sent the request for <strong>{name}</strong> is emailed your reason, and can
              ask again.
            </>
          ) : verifying ? (
            <>
              <strong>{name}</strong> will be able to send up to{" "}
              {tournament.daily_email_limit.toLocaleString()} emails every 24 hours. Everyone who
              can manage the tournament is emailed.
            </>
          ) : (
            <>
              <strong>{name}</strong> can send {tournament.daily_email_limit.toLocaleString()} now.
              The new limit stays until it&rsquo;s changed. Whoever asked is emailed.
            </>
          )}
        </p>
        {approving && !verifying && (
          <Input
            label="Emails every 24 hours"
            charset="numeric"
            fullWidth
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            error={fieldError}
            autoFocus
          />
        )}
        {!approving && (
          <Textarea
            label="Reason"
            font="sans"
            fullWidth
            maxLength={MAX_REASON}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            error={fieldError}
            autoFocus
          />
        )}
        {error && <p style={{ ...textStyle, color: "var(--color-danger)" }}>{error}</p>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
          <Button type="button" variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button
            type="button"
            variant={approving ? "primary" : "danger"}
            loading={saving}
            onClick={submit}
          >
            {approving ? (verifying ? "Verify" : "Approve") : "Decline"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
