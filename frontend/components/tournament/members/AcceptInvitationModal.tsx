"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { thresholdCopy } from "@/components/tournament/members/AgeDisclosureModal";
import { Button } from "@/components/ui/Button";
import { Checkbox } from "@/components/ui/Checkbox";
import { Modal } from "@/components/ui/Modal";
import { ApiError, type MembershipMe, membersApi, type Tournament } from "@/lib/api";
import { tournamentDisplayName } from "@/lib/tournamentDisplay";

interface AcceptInvitationModalProps {
  tournamentId: number;
  tournament: Tournament | null;
  onResolved: (updated: MembershipMe) => void;
}

const bodyStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "14px",
  color: "var(--color-text-secondary)",
  lineHeight: 1.6,
};

// Blocking, like AgeDisclosureModal: an invited member accepts or leaves before anything else
// in this tournament. Accepting also answers the age prompt, so that one doesn't follow.
export function AcceptInvitationModal({
  tournamentId,
  tournament,
  onResolved,
}: AcceptInvitationModalProps) {
  const router = useRouter();
  const [confirmingDecline, setConfirmingDecline] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);
  const [ageConsent, setAgeConsent] = useState(false);
  const collectsAge = !!(tournament?.collect_is_over_18 || tournament?.collect_is_over_21);
  const name = tournament ? tournamentDisplayName(tournament) : "This tournament";

  async function run(action: () => Promise<void>) {
    setSubmitting(true);
    setError(undefined);
    try {
      await action();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setSubmitting(false);
    }
  }

  const accept = () =>
    run(async () => onResolved(await membersApi.acceptMe(tournamentId, ageConsent)));
  const decline = () =>
    run(async () => {
      await membersApi.leaveMe(tournamentId);
      router.replace("/dashboard");
    });

  const errorLine = error && (
    <p style={{ fontFamily: "var(--font-sans)", fontSize: "13px", color: "var(--color-danger)" }}>
      {error}
    </p>
  );

  if (confirmingDecline) {
    return (
      <Modal
        title="Decline this invitation?"
        onClose={() => {}}
        closeOnOverlayClick={false}
        variant="danger"
        width={440}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
          <p style={bodyStyle}>
            Your account will be unlinked from {name}, and any form responses you submitted are
            deleted. The details and responses its staff added for you stay with them, marked as
            declined, until they remove them.
          </p>
          {errorLine}
          <div style={{ display: "flex", gap: "10px" }}>
            <Button
              variant="secondary"
              fullWidth
              onClick={() => {
                setError(undefined);
                setConfirmingDecline(false);
              }}
              disabled={submitting}
            >
              Cancel
            </Button>
            <Button variant="danger" fullWidth loading={submitting} onClick={decline}>
              Decline
            </Button>
          </div>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title={`Join ${name}?`} onClose={() => {}} closeOnOverlayClick={false} width={440}>
      <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
        <p style={bodyStyle}>
          {name} invited you to volunteer. Right now, tournament staff only see the details they
          entered for you.
        </p>
        <p style={bodyStyle}>If you accept, they&apos;ll also see your NEXUS profile.</p>
        {collectsAge && (
          <label
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: "8px",
              padding: "12px",
              borderRadius: "8px",
              background: "var(--color-bg)",
              cursor: "pointer",
            }}
          >
            <span style={{ marginTop: "2px" }}>
              <Checkbox checked={ageConsent} onChange={setAgeConsent} />
            </span>
            <span
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "12px",
                color: "var(--color-text-secondary)",
                lineHeight: 1.5,
              }}
            >
              This tournament asks {thresholdCopy(tournament)}. I consent to sharing this with the
              tournament. My date of birth is never shared.
            </span>
          </label>
        )}
        {errorLine}
        <div style={{ display: "flex", gap: "10px" }}>
          <Button
            variant="secondary"
            fullWidth
            onClick={() => setConfirmingDecline(true)}
            disabled={submitting}
          >
            Decline
          </Button>
          <Button
            fullWidth
            loading={submitting}
            disabled={collectsAge && !ageConsent}
            onClick={accept}
          >
            Accept
          </Button>
        </div>
        {collectsAge && !ageConsent && (
          <p
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "12px",
              color: "var(--color-text-tertiary)",
              textAlign: "center",
            }}
          >
            You must consent to age disclosure to accept.
          </p>
        )}
      </div>
    </Modal>
  );
}
