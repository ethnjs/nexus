import { Badge } from "@/components/ui/Badge";
import { HoverCard } from "@/components/ui/HoverCard";
import { IconCheckCircle, IconClock, IconXCircle } from "@/components/ui/Icons";
import type { AdminUserSlim, EmailSuppression, ROLE, USER_STATUS } from "@/lib/api";
import { formatDate } from "@/lib/timeFormat";

/**
 * Colour per account status. Shared so the users table's Status column and
 * every badge strip agree — a locked account has to look the same wherever
 * it's named.
 */
export const STATUS_VARIANT: Record<USER_STATUS, "confirmed" | "pending" | "removed" | "declined"> =
  {
    active: "confirmed",
    invited: "pending",
    deactivated: "removed",
    locked: "declined",
  };

type TermsUser = Pick<AdminUserSlim, "terms_accepted_at" | "needs_terms_acceptance">;

export type TermsStatus = "current" | "outdated" | "not_accepted";

export function termsStatus(user: TermsUser): TermsStatus {
  if (!user.terms_accepted_at) return "not_accepted";
  return user.needs_terms_acceptance ? "outdated" : "current";
}

function termsLabel(user: TermsUser): string {
  if (!user.terms_accepted_at) return "Terms not accepted";
  const date = formatDate(user.terms_accepted_at);
  return user.needs_terms_acceptance
    ? `Accepted an older version of the terms on ${date}`
    : `Accepted terms on ${date}`;
}

export const TERMS_ICON: Record<TermsStatus, { Icon: typeof IconCheckCircle; color: string }> = {
  current: { Icon: IconCheckCircle, color: "var(--color-success)" },
  outdated: { Icon: IconClock, color: "var(--color-warning)" },
  not_accepted: { Icon: IconXCircle, color: "var(--color-danger)" },
};

export function TermsIcon({ user }: { user: TermsUser }) {
  const { Icon, color } = TERMS_ICON[termsStatus(user)];
  return (
    <HoverCard
      width="fit"
      style={{ justifyContent: "center", width: "100%" }}
      content={
        <span style={{ fontFamily: "var(--font-sans)", fontSize: "12px", whiteSpace: "nowrap" }}>
          {termsLabel(user)}
        </span>
      }
    >
      <span role="img" aria-label={termsLabel(user)} style={{ display: "flex", color }}>
        <Icon size={14} />
      </span>
    </HoverCard>
  );
}

/** Sits beside an email. Admin-only, like AccountBadges. */
export function EmailVerifiedIcon({ verified }: { verified: boolean }) {
  return (
    <span
      style={{
        display: "flex",
        flexShrink: 0,
        color: verified ? "var(--color-success)" : "var(--color-warning)",
      }}
      title={verified ? "Email verified" : "Email not verified"}
    >
      {verified ? <IconCheckCircle size={13} /> : <IconXCircle size={13} />}
    </span>
  );
}

export const SUPPRESSION_LABEL: Record<EmailSuppression["reason"], string> = {
  bounce: "Email bouncing",
  complaint: "Marked as spam",
};

/**
 * Role and status, for ProfileHeader's `badges` slot. Admin-only, enforced by the callers:
 * /profile/[id] shows the same header to any signed-in viewer.
 */
export function AccountBadges({
  user,
}: {
  user: {
    role: ROLE;
    status: USER_STATUS;
    age_locked_at?: string | null;
    email_suppression?: EmailSuppression | null;
  };
}) {
  return (
    <>
      <Badge variant={user.role === "admin" ? "admin" : "default"}>
        {user.role === "admin" ? "Admin" : "User"}
      </Badge>
      <Badge variant={STATUS_VARIANT[user.status]}>{user.status}</Badge>
      {user.age_locked_at && (
        <Badge variant="declined">Under 13, locked {formatDate(user.age_locked_at)}</Badge>
      )}
      {user.email_suppression && (
        <Badge variant="declined">{SUPPRESSION_LABEL[user.email_suppression.reason]}</Badge>
      )}
    </>
  );
}
