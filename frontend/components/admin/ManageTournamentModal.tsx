"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { Switch } from "@/components/ui/Switch";
import { type AdminTournament, ApiError, adminTournamentsApi } from "@/lib/api";
import { DEFAULT_EMAIL_LIMIT, emailLimitError } from "@/lib/emailLimit";
import { tournamentDisplayName } from "@/lib/tournamentDisplay";
import { useToast } from "@/lib/useToast";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

/** Verifies a tournament or undoes that, and sets its email limit, without a request. */
export function ManageTournamentModal({
  tournament,
  onSaved,
  onClose,
}: {
  tournament: AdminTournament;
  onSaved: (changes: Pick<AdminTournament, "is_verified" | "daily_email_limit">) => void;
  onClose: () => void;
}) {
  const { show } = useToast();
  const [verified, setVerified] = useState(tournament.is_verified);
  const [limit, setLimit] = useState(String(tournament.daily_email_limit));
  const [limitError, setLimitError] = useState<string>();
  const [error, setError] = useState<string>();
  const [saving, setSaving] = useState(false);

  // Only a verified tournament can have its own limit, and unverifying resets it.
  const newLimit = !verified || limit === "" ? DEFAULT_EMAIL_LIMIT : Number(limit);
  const limitChanged = verified && newLimit !== tournament.daily_email_limit;
  const verifiedChanged = verified !== tournament.is_verified;

  async function save() {
    const problem = emailLimitError(newLimit);
    setLimitError(problem);
    setError(undefined);
    if (problem) return;
    setSaving(true);
    const saved = {
      is_verified: tournament.is_verified,
      daily_email_limit: tournament.daily_email_limit,
    };
    try {
      if (verifiedChanged) {
        const result = await adminTournamentsApi.setVerified(tournament.id, verified);
        saved.is_verified = result.is_verified;
        if (!result.is_verified) saved.daily_email_limit = DEFAULT_EMAIL_LIMIT;
      }
      if (limitChanged) {
        const result = await adminTournamentsApi.setEmailLimit(
          tournament.id,
          newLimit === DEFAULT_EMAIL_LIMIT ? null : newLimit,
        );
        saved.daily_email_limit = result.daily_email_limit;
      }
      onSaved(saved);
      show(`${tournamentDisplayName(tournament)} updated`, "success");
      onClose();
    } catch (err) {
      // Verifying can have worked before the limit failed.
      onSaved(saved);
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setSaving(false);
    }
  }

  return (
    <Modal title={tournamentDisplayName(tournament)} onClose={onClose}>
      <div style={{ display: "flex", flexDirection: "column", gap: "18px" }}>
        <div style={{ display: "flex", alignItems: "flex-start", gap: "12px" }}>
          <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: "2px" }}>
            <span style={{ ...textStyle, fontWeight: 500, color: "var(--color-text-primary)" }}>
              Verified
            </span>
            <span style={{ ...textStyle, fontSize: "12px" }}>
              {tournament.is_verified && !verified
                ? "It won't be able to send email, invites still waiting to go out are dropped, and its limit goes back to the default."
                : !tournament.is_verified && verified
                  ? "It will be able to send email. Everyone who can manage the tournament is emailed."
                  : "Only verified tournaments can send email or invite people from imports."}
            </span>
          </div>
          <Switch checked={verified} onChange={setVerified} locked={saving} ariaLabel="Verified" />
        </div>

        <Input
          label="Emails every 24 hours"
          charset="numeric"
          fullWidth
          locked={!verified}
          value={verified ? limit : String(DEFAULT_EMAIL_LIMIT)}
          placeholder={String(DEFAULT_EMAIL_LIMIT)}
          onChange={(e) => setLimit(e.target.value)}
          helper={
            verified
              ? `${tournament.emails_used.toLocaleString()} used in the last 24 hours. Leave blank for the default of ${DEFAULT_EMAIL_LIMIT}.`
              : "Verify the tournament to change its limit."
          }
          error={limitError}
        />

        {error && <p style={{ ...textStyle, color: "var(--color-danger)" }}>{error}</p>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
          <Button type="button" variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="primary"
            loading={saving}
            disabled={!limitChanged && !verifiedChanged}
            onClick={save}
          >
            Save
          </Button>
        </div>
      </div>
    </Modal>
  );
}
