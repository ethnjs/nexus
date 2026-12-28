"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { RichTextInput } from "@/components/ui/RichTextInput";
import {
  ApiError,
  type SentTournamentRequest,
  type TournamentRequestKind,
  tournamentsApi,
} from "@/lib/api";
import { emailLimitError } from "@/lib/emailLimit";
import { toPlainText } from "@/lib/markdown";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

const MAX_NOTE = 2000;

/** Asks NEXUS admins to verify the tournament, or to let it send more email. */
export function TournamentRequestModal({
  tournamentId,
  kind,
  currentLimit,
  onSent,
  onClose,
}: {
  tournamentId: number;
  kind: TournamentRequestKind;
  currentLimit: number;
  onSent: (request: SentTournamentRequest) => void;
  onClose: () => void;
}) {
  const verifying = kind === "verification";
  const [note, setNote] = useState("");
  const [amount, setAmount] = useState("");
  const [errors, setErrors] = useState<{ note?: string; amount?: string }>({});
  const [error, setError] = useState<string>();
  const [sending, setSending] = useState(false);

  async function send() {
    const limit = Number(amount);
    const problems: typeof errors = {};
    if (!toPlainText(note, "rich").trim()) problems.note = "Cannot be empty.";
    else if (note.trim().length > MAX_NOTE)
      problems.note = `Shorten this to ${MAX_NOTE.toLocaleString()} characters. Formatting and links count.`;
    const amountProblem = verifying ? undefined : emailLimitError(limit, currentLimit + 1);
    if (amountProblem) problems.amount = amountProblem;
    setErrors(problems);
    setError(undefined);
    if (Object.keys(problems).length > 0) return;

    setSending(true);
    try {
      onSent(
        await tournamentsApi.sendRequest(tournamentId, {
          kind,
          note: note.trim(),
          ...(!verifying && { requested_limit: limit }),
        }),
      );
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setSending(false);
    }
  }

  return (
    <Modal
      title={verifying ? "Request verification" : "Request more email"}
      onClose={onClose}
      closeOnOverlayClick={false}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
        <p style={textStyle}>
          {verifying
            ? "Tell us who you are and how we can confirm this tournament is real, such as a link to its website. We'll email you once we've looked at it."
            : `This tournament can send ${currentLimit.toLocaleString()} emails every 24 hours. We'll email you once we've looked at your request.`}
        </p>
        {!verifying && (
          <Input
            label="Emails every 24 hours"
            charset="numeric"
            fullWidth
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            error={errors.amount}
            autoFocus
          />
        )}
        <RichTextInput
          label={verifying ? "About your tournament" : "Why you need more"}
          variant="rich"
          fullWidth
          style={{ minHeight: "112px" }}
          value={note}
          onChange={setNote}
          error={errors.note}
          autoFocus={verifying}
        />
        {error && <p style={{ ...textStyle, color: "var(--color-danger)" }}>{error}</p>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
          <Button type="button" variant="secondary" onClick={onClose} disabled={sending}>
            Cancel
          </Button>
          <Button type="button" variant="primary" loading={sending} onClick={send}>
            Send request
          </Button>
        </div>
      </div>
    </Modal>
  );
}
