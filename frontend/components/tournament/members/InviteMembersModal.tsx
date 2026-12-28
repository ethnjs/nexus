"use client";

import { useState } from "react";
import { EmailQuotaNote } from "@/components/tournament/EmailQuotaNote";
import {
  groupResults,
  type MemberResultGroup,
  MemberResultsModal,
  memberName,
} from "@/components/tournament/members/MemberResults";
import { Button } from "@/components/ui/Button";
import { CheckboxRow } from "@/components/ui/CheckboxRow";
import { Modal } from "@/components/ui/Modal";
import {
  ApiError,
  type InviteInclude,
  type MemberInvite,
  type MembershipFull,
  membersApi,
} from "@/lib/api";
import { useEmailUsage } from "@/lib/useEmailUsage";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

const EMAILED = "Emailed";

function outcome(invite: MemberInvite | undefined, m: MembershipFull): string {
  switch (invite?.result) {
    case "queued":
      return EMAILED;
    case "recently_invited":
      return "Already invited in the last 24 hours";
    case "undeliverable":
      return "Email bounced or reported an invite as spam";
    case "outranked":
      return "You can't manage them";
    case "cannot_invite":
      return invite.detail?.replace(/\.$/, "") ?? "Couldn't be invited";
    case "not_pending":
      if (m.is_declined) return "Declined, not invited";
      if (m.is_guest) return "Guest, not invited";
      return m.is_pending ? "No longer pending" : "Already accepted";
    default:
      return "No longer in this tournament";
  }
}

function people(count: number): string {
  return `${count} ${count === 1 ? "person" : "people"}`;
}

/** Emails pending members their invitation again, and invites guests and people who declined when
 *  asked to, then says what happened to each. */
export function InviteMembersModal({
  tournamentId,
  members,
  onInvited,
  onClose,
}: {
  tournamentId: number;
  members: MembershipFull[];
  /** After the invitations go out, which can have made guests pending. */
  onInvited: () => void;
  onClose: () => void;
}) {
  // Kept as chosen, so a roster refetch can't change who the results are about.
  const [chosen] = useState(members);
  const only = chosen.length === 1 ? chosen[0] : null;
  const pending = chosen.filter((m) => m.is_pending);
  const declined = chosen.filter((m) => m.is_declined);
  const guests = chosen.filter((m) => m.is_guest && !m.is_declined);
  const accepted = chosen.length - pending.length - declined.length - guests.length;

  // One person was picked on purpose, so there's nothing more to ask. Only the status shown is
  // included, so someone who has since declined isn't invited again.
  const [withGuests, setWithGuests] = useState(!!only && guests.length > 0);
  const [withDeclined, setWithDeclined] = useState(!!only && declined.length > 0);
  const { usage } = useEmailUsage(tournamentId);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string>();
  const [groups, setGroups] = useState<MemberResultGroup[] | null>(null);

  const inviting =
    pending.length + (withGuests ? guests.length : 0) + (withDeclined ? declined.length : 0);

  async function send() {
    setError(undefined);
    setSending(true);
    try {
      const include: InviteInclude[] = [];
      if (withGuests) include.push("guest");
      if (withDeclined) include.push("declined");
      const invites = await membersApi.invite(
        tournamentId,
        chosen.map((m) => m.id),
        include,
      );
      const byId = new Map(invites.map((invite) => [invite.membership_id, invite]));
      setGroups(
        groupResults(
          EMAILED,
          chosen.map((member) => ({ member, label: outcome(byId.get(member.id), member) })),
        ),
      );
      onInvited();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't send the invitations. Try again.");
    } finally {
      setSending(false);
    }
  }

  if (groups) {
    const emailed = groups.find((group) => group.label === EMAILED)?.members.length ?? 0;
    return (
      <MemberResultsModal
        title={emailed === 0 ? "No one was emailed" : `${people(emailed)} emailed`}
        groups={groups}
        onClose={onClose}
      />
    );
  }

  return (
    <Modal
      title={only ? `Invite ${memberName(only)}?` : "Invite selected people?"}
      onClose={onClose}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
        {only && !only.is_pending ? (
          <p style={textStyle}>
            {only.is_declined ? "They declined an earlier invitation. " : ""}
            They&apos;ll become pending and be emailed an invitation right away.
          </p>
        ) : (
          <p style={textStyle}>
            {only
              ? "They'll get another email asking them to join, unless they were invited in the last 24 hours."
              : pending.length > 0
                ? `${pending.length} pending ${pending.length === 1 ? "member gets" : "members get"} another email asking them to join. Anyone invited in the last 24 hours is skipped.`
                : "No one selected is pending."}
          </p>
        )}
        {!only && (guests.length > 0 || declined.length > 0) && (
          <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
            {guests.length > 0 && (
              <CheckboxRow
                label={`Also invite ${guests.length} ${guests.length === 1 ? "guest" : "guests"}`}
                checked={withGuests}
                onChange={() => setWithGuests(!withGuests)}
              />
            )}
            {declined.length > 0 && (
              <CheckboxRow
                label={`Also invite ${people(declined.length)} who declined`}
                checked={withDeclined}
                onChange={() => setWithDeclined(!withDeclined)}
              />
            )}
            <span style={{ ...textStyle, fontSize: "12px", color: "var(--color-text-tertiary)" }}>
              They become pending and are emailed right away.
            </span>
          </div>
        )}
        {accepted > 0 && (
          <p style={textStyle}>{people(accepted)} already accepted and will be skipped.</p>
        )}
        <EmailQuotaNote tournamentId={tournamentId} usage={usage} />
        {error && <p style={{ ...textStyle, color: "var(--color-danger)" }}>{error}</p>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
          <Button type="button" variant="secondary" onClick={onClose} disabled={sending}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="primary"
            loading={sending}
            disabled={inviting === 0 || usage?.left === 0}
            onClick={send}
          >
            {only ? "Email invite" : `Email ${people(inviting)}`}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
