"use client";

import { useRouter } from "next/navigation";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import type { EmailUsage } from "@/lib/api";
import { formatDateTime } from "@/lib/timeFormat";
import { useMyMembership } from "@/lib/useMyMembership";

/** Above a send button: how many emails are left, or why none can go out. */
export function EmailQuotaNote({
  tournamentId,
  usage,
}: {
  tournamentId: number;
  usage: EmailUsage | null;
}) {
  const router = useRouter();
  const { membership, hasPermission } = useMyMembership();
  if (!usage) return null;

  if (usage.left > 0) {
    return (
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "12px",
          color: "var(--color-text-tertiary)",
        }}
      >
        {usage.left.toLocaleString()} of {usage.limit.toLocaleString()} emails left. Each one frees
        up 24 hours after it&rsquo;s sent.
      </p>
    );
  }

  const canRequest = !!membership?.is_owner || hasPermission("manage_tournament");
  return (
    <Banner
      variant="warning"
      message={
        usage.is_verified
          ? `This tournament has used all ${usage.limit.toLocaleString()} of its emails.${
              usage.next_freed_at
                ? ` ${usage.next_freed_count.toLocaleString()} more ${usage.next_freed_count === 1 ? "frees" : "free"} up ${formatDateTime(usage.next_freed_at)}.`
                : ""
            }`
          : "This tournament has to be verified before it can send email."
      }
      action={
        canRequest && (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => router.push(`/dashboard/tournaments/${tournamentId}/settings/general`)}
          >
            {usage.is_verified ? "Request more" : "Get verified"}
          </Button>
        )
      }
    />
  );
}
