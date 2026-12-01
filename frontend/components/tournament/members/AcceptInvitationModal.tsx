"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { thresholdCopy } from "@/components/tournament/members/AgeDisclosureModal";
import { Button } from "@/components/ui/Button";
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
  const [confirmingLeave, setConfirmingLeave] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);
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

  const accept = () => run(async () => onResolved(await membersApi.acceptMe(tournamentId)));
  const leave = () =>
    run(async () => {
      await membersApi.leaveMe(tournamentId);
      router.replace("/dashboard");
    });

  const errorLine = error && (
    <p style={{ fontFamily: "var(--font-sans)", fontSize: "13px", color: "var(--color-danger)" }}>
      {error}
    </p>
  );

  if (confirmingLeave) {
    return (
      <Modal
        title="Leave this tournament?"
        onClose={() => {}}
        closeOnOverlayClick={false}
        variant="danger"
        width={440}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
          <p style={bodyStyle}>
            This can&apos;t be undone. You&apos;ll be removed from {name} and your responses to its
            forms are deleted.
          </p>
          {errorLine}
          <div style={{ display: "flex", gap: "10px" }}>
            <Button
              variant="secondary"
              fullWidth
              onClick={() => {
                setError(undefined);
                setConfirmingLeave(false);
              }}
              disabled={submitting}
            >
              Cancel
            </Button>
            <Button variant="danger" fullWidth loading={submitting} onClick={leave}>
              Leave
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
          {name} invited you to volunteer. So far its staff see only the details they entered for
          you.
        </p>
        <p style={bodyStyle}>
          If you accept, they&apos;ll also see your contact info and NEXUS profile
          {collectsAge
            ? `, and ${thresholdCopy(tournament)}. They only see the answer; your date of birth is never shared.`
            : "."}
        </p>
        {errorLine}
        <div style={{ display: "flex", gap: "10px" }}>
          <Button
            variant="secondary"
            fullWidth
            onClick={() => setConfirmingLeave(true)}
            disabled={submitting}
          >
            Leave
          </Button>
          <Button fullWidth loading={submitting} onClick={accept}>
            Accept
          </Button>
        </div>
      </div>
    </Modal>
  );
}
