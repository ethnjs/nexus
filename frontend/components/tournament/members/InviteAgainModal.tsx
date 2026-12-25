"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { ApiError, type MemberInviteResult, type MembershipFull, membersApi } from "@/lib/api";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

function nameOf(m: MembershipFull): string {
  return (
    [m.user.first_name, m.user.last_name].filter(Boolean).join(" ") || (m.user.email ?? "No name")
  );
}

function skipReason(result: Exclude<MemberInviteResult, "queued">, m: MembershipFull): string {
  switch (result) {
    case "recently_invited":
      return "Already invited in the last 24 hours";
    case "undeliverable":
      return "Their email bounced or reported an invite as spam";
    case "outranked":
      return "You can't manage this member";
    case "not_found":
      return "No longer in this tournament";
    case "not_pending":
      if (m.is_declined) return "Declined the invitation";
      if (m.is_guest) return "Guests aren't asked to join";
      return m.is_pending ? "No longer pending" : "Already accepted";
  }
}

/** Emails pending members their invitation again, then says who was emailed and why anyone wasn't. */
export function InviteAgainModal({
  tournamentId,
  members,
  onClose,
}: {
  tournamentId: number;
  members: MembershipFull[];
  onClose: () => void;
}) {
  // Kept as chosen, so a roster refetch can't change the names behind the results.
  const [chosen] = useState(members);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string>();
  const [emailed, setEmailed] = useState<MembershipFull[] | null>(null);
  const [skipped, setSkipped] = useState<[reason: string, members: MembershipFull[]][]>([]);

  const pending = chosen.filter((m) => m.is_pending);
  const others = chosen.length - pending.length;

  async function send() {
    setError(undefined);
    setSending(true);
    try {
      const results = await membersApi.inviteAgain(
        tournamentId,
        chosen.map((m) => m.id),
      );
      const byId = new Map(results.map((r) => [r.membership_id, r.result]));
      const sent: MembershipFull[] = [];
      const reasons = new Map<string, MembershipFull[]>();
      for (const m of chosen) {
        const result = byId.get(m.id) ?? "not_found";
        if (result === "queued") {
          sent.push(m);
          continue;
        }
        const reason = skipReason(result, m);
        reasons.set(reason, [...(reasons.get(reason) ?? []), m]);
      }
      setEmailed(sent);
      setSkipped([...reasons]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't send the invitations. Try again.");
    } finally {
      setSending(false);
    }
  }

  if (emailed) {
    const groups: [string, MembershipFull[]][] = [
      ...(emailed.length > 0 ? [["Emailed", emailed] as [string, MembershipFull[]]] : []),
      ...skipped,
    ];
    return (
      <Modal
        title={
          emailed.length === 0
            ? "No one was emailed"
            : `${emailed.length} ${emailed.length === 1 ? "person" : "people"} emailed`
        }
        onClose={onClose}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              gap: "12px",
              maxHeight: "320px",
              overflowY: "auto",
            }}
          >
            {groups.map(([label, people]) => (
              <div key={label} style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
                <span style={{ ...textStyle, fontWeight: 600, color: "var(--color-text-primary)" }}>
                  {label} ({people.length})
                </span>
                <span style={textStyle}>{people.map(nameOf).join(", ")}</span>
              </div>
            ))}
          </div>
          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <Button type="button" variant="primary" onClick={onClose}>
              Done
            </Button>
          </div>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title="Email invite again?" onClose={onClose}>
      <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
        <p style={textStyle}>
          {chosen.length === 1
            ? `${nameOf(chosen[0])} will get another email asking them to join.`
            : `${pending.length} pending ${pending.length === 1 ? "member" : "members"} will get another email asking them to join.`}{" "}
          Anyone already invited in the last 24 hours is skipped.
        </p>
        {others > 0 && (
          <p style={textStyle}>
            {others} selected {others === 1 ? "person isn't" : "people aren't"} pending and will be
            skipped.
          </p>
        )}
        {error && <p style={{ ...textStyle, color: "var(--color-danger)" }}>{error}</p>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
          <Button type="button" variant="secondary" onClick={onClose} disabled={sending}>
            Cancel
          </Button>
          <Button type="button" variant="primary" loading={sending} onClick={send}>
            Email invite
          </Button>
        </div>
      </div>
    </Modal>
  );
}
