import { TERMS_ICON, termsStatus } from "@/components/admin/AccountBadges";
import { FieldGrid, FieldValue, PanelField, TextField } from "@/components/profile/PanelField";
import { SectionHeading } from "@/components/profile/SectionHeading";
import type { AdminUserSlim } from "@/lib/api";
import { formatDate } from "@/lib/timeFormat";

const TERMS_TEXT = {
  current: "Accepted",
  outdated: "Accepted an older version",
  not_accepted: "Not accepted",
};

/** Admin-only, like AccountBadges. */
export function AccountSection({
  user,
}: {
  user: Pick<
    AdminUserSlim,
    "created_at" | "terms_accepted_at" | "needs_terms_acceptance" | "parent_consent_at"
  >;
}) {
  const status = termsStatus(user);
  const { Icon, color } = TERMS_ICON[status];
  return (
    <SectionHeading title="Account">
      <FieldGrid>
        <PanelField label="Terms">
          <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
            <span style={{ display: "flex", flexShrink: 0, color }}>
              <Icon size={14} />
            </span>
            <FieldValue>{TERMS_TEXT[status]}</FieldValue>
          </div>
          {user.terms_accepted_at && (
            <div
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "12px",
                color: "var(--color-text-secondary)",
                marginTop: "2px",
              }}
            >
              {formatDate(user.terms_accepted_at)}
            </div>
          )}
        </PanelField>
        <TextField label="Joined" value={formatDate(user.created_at)} />
        {user.parent_consent_at && (
          <TextField label="Parent Consent" value={formatDate(user.parent_consent_at)} />
        )}
      </FieldGrid>
    </SectionHeading>
  );
}
