"use client";

import { useState } from "react";
import {
  groupResults,
  type MemberResultGroup,
  MemberResultsModal,
} from "@/components/tournament/members/MemberResults";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { ApiError, type MembershipFull, membersApi } from "@/lib/api";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

const MADE_GUEST = "Now a guest";

/** Turns the selection's pending members into guests, then says what happened to each person. */
export function MakeGuestsModal({
  tournamentId,
  members,
  onChanged,
  onClose,
}: {
  tournamentId: number;
  members: MembershipFull[];
  onChanged: () => void;
  onClose: () => void;
}) {
  // Kept as chosen, so a roster refetch can't change who the results are about.
  const [chosen] = useState(members);
  const [groups, setGroups] = useState<MemberResultGroup[] | null>(null);
  const [saving, setSaving] = useState(false);
  const pending = chosen.filter((m) => m.is_pending).length;
  const skipped = chosen.length - pending;

  async function makeGuest(m: MembershipFull): Promise<string> {
    if (m.is_guest) return "Already a guest";
    if (!m.is_pending) return "Already accepted";
    try {
      await membersApi.update(tournamentId, m.id, { is_guest: true });
      return MADE_GUEST;
    } catch (err) {
      return err instanceof ApiError ? err.message : "Something went wrong";
    }
  }

  if (groups) {
    const made = groups.find((group) => group.label === MADE_GUEST)?.members.length ?? 0;
    return (
      <MemberResultsModal
        title={
          made === 0
            ? "No one was made a guest"
            : `${made} ${made === 1 ? "person is now a guest" : "people are now guests"}`
        }
        groups={groups}
        onClose={onClose}
      />
    );
  }

  async function makeGuests() {
    setSaving(true);
    const labels = await Promise.all(chosen.map(makeGuest));
    setGroups(
      groupResults(
        MADE_GUEST,
        chosen.map((member, i) => ({ member, label: labels[i] })),
      ),
    );
    onChanged();
  }

  return (
    <Modal
      title={`Make ${pending} pending ${pending === 1 ? "member a guest" : "members guests"}?`}
      onClose={onClose}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
        <p style={textStyle}>
          They won&apos;t be asked to accept, and their NEXUS accounts are unlinked from this
          tournament. No one is emailed.
        </p>
        {skipped > 0 && (
          <p style={textStyle}>
            {skipped} selected {skipped === 1 ? "person isn't" : "people aren't"} pending and will
            be skipped.
          </p>
        )}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
          <Button type="button" variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="button" variant="primary" loading={saving} onClick={makeGuests}>
            {pending === 1 ? "Make guest" : "Make guests"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
