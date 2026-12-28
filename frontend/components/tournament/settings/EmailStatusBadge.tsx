import { Badge } from "@/components/ui/Badge";
import type { AdminEmail, TournamentEmail } from "@/lib/api";

const STATUS_BADGES = {
  queued: {
    variant: "pending",
    label: "Queued",
    title: "Waiting to go out. Its time is when it was queued.",
  },
  sent: {
    variant: "confirmed",
    label: "Sent",
    title: "Accepted by the email provider. It can still bounce.",
  },
  failed: {
    variant: "declined",
    label: "Failed",
    title:
      "It couldn't be sent: the address bounced or reported spam before, the invite was turned off, or the email provider refused it.",
  },
  bounced: {
    variant: "declined",
    label: "Bounced",
    title: "The address refused the email. NEXUS won't email it again.",
  },
  complained: {
    variant: "warning",
    label: "Spam",
    title: "The recipient reported it as spam. NEXUS won't email them any more invites.",
  },
  skipped: {
    variant: "pending",
    label: "Not sent",
    title: "NEXUS decided not to send it.",
  },
} as const;

/** The statuses a tournament's emails can have. Only the admin list has "skipped". */
export const EMAIL_STATUSES: TournamentEmail["status"][] = [
  "queued",
  "sent",
  "failed",
  "bounced",
  "complained",
];

export function emailStatusLabel(status: AdminEmail["status"]): string {
  return STATUS_BADGES[status].label;
}

export function EmailStatusBadge({
  status,
  count,
}: {
  status: AdminEmail["status"];
  /** How many emails have it, for a row that stands for several. */
  count?: number;
}) {
  const { variant, label, title } = STATUS_BADGES[status];
  return (
    <Badge variant={variant} title={title} style={{ justifySelf: "start" }}>
      {count === undefined ? label : `${count} ${label}`}
    </Badge>
  );
}
