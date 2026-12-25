import type { ComponentProps, ReactNode } from "react";
import { STATUS_VARIANT } from "@/components/admin/AccountBadges";
import { Badge } from "@/components/ui/Badge";

type MemberStatus = "is_invited" | "is_pending" | "is_guest" | "is_declined" | "also_member";

const BADGES: Record<
  MemberStatus,
  { label: string; title: string; variant: ComponentProps<typeof Badge>["variant"] }
> = {
  is_invited: {
    label: "Invited",
    title:
      "Hasn't signed up yet. Their account was created for them, so they can claim it with this email.",
    variant: STATUS_VARIANT.invited,
  },
  is_pending: {
    label: "Pending",
    title: "Hasn't accepted joining yet. You see what was entered for them until they do.",
    variant: "pending",
  },
  is_guest: {
    label: "Guest",
    title: "Added without a NEXUS account, and never asked to make one.",
    variant: "default",
  },
  is_declined: {
    label: "Declined",
    title: "Turned down the invitation, so they're a guest now. Staff-entered details are kept.",
    variant: "declined",
  },
  also_member: {
    label: "Also a member",
    title:
      "A member's account has this guest's email, so they may be listed twice. Remove the guest if so.",
    variant: "warning",
  },
};

/** The status badges beside a member's name on the roster row, the member panel and the
 *  member page, or undefined when none applies, so ProfileHeader leaves out its badge row. */
export function memberStatusBadges(
  membership: Partial<Record<MemberStatus, boolean>>,
): ReactNode | undefined {
  const shown = (Object.keys(BADGES) as MemberStatus[]).filter(
    // Declined replaces Guest, whose title says they were never asked.
    (status) => membership[status] && !(status === "is_guest" && membership.is_declined),
  );
  if (shown.length === 0) return undefined;
  return shown.map((status) => (
    <span
      key={status}
      title={BADGES[status].title}
      style={{ display: "inline-flex", flexShrink: 0 }}
    >
      <Badge variant={BADGES[status].variant}>{BADGES[status].label}</Badge>
    </span>
  ));
}
