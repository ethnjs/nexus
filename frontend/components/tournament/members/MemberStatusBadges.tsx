import type { ReactNode } from "react";
import { InvitedBadge } from "@/components/tournament/members/InvitedBadge";
import { PendingBadge } from "@/components/tournament/members/PendingBadge";

/** The Invited and Pending badges beside a member's name, or undefined when neither applies,
 *  so ProfileHeader leaves out its badge row. */
export function memberStatusBadges(membership: {
  is_invited?: boolean;
  is_pending?: boolean;
}): ReactNode | undefined {
  if (!membership.is_invited && !membership.is_pending) return undefined;
  return (
    <>
      {membership.is_invited && <InvitedBadge />}
      {membership.is_pending && <PendingBadge />}
    </>
  );
}
