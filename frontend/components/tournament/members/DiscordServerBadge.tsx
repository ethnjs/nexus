import { Badge } from "@/components/ui/Badge";
import type { MembershipDiscordServer } from "@/lib/api";

const LABELS: Record<MembershipDiscordServer["state"], string> = {
  not_joined: "Not joined",
  joined: "Joined",
  verified: "Verified",
};

const VARIANTS = {
  not_joined: "pending",
  joined: "interested",
  verified: "confirmed",
} as const;

export function DiscordServerBadge({ state }: { state: MembershipDiscordServer["state"] }) {
  return <Badge variant={VARIANTS[state]}>{LABELS[state]}</Badge>;
}
