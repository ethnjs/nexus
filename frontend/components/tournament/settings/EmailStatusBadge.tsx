import { Badge } from "@/components/ui/Badge";
import type { TournamentEmail } from "@/lib/api";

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
} as const;

export const EMAIL_STATUSES = Object.keys(STATUS_BADGES) as TournamentEmail["status"][];

export function emailStatusLabel(status: TournamentEmail["status"]): string {
  return STATUS_BADGES[status].label;
}

export function EmailStatusBadge({ status }: { status: TournamentEmail["status"] }) {
  const { variant, label, title } = STATUS_BADGES[status];
  return (
    <Badge variant={variant} title={title} style={{ justifySelf: "start" }}>
      {label}
    </Badge>
  );
}
