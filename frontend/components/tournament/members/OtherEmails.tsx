import type { ReactNode } from "react";
import { Badge } from "@/components/ui/Badge";
import { Popover } from "@/components/ui/Popover";
import type { MemberUser } from "@/lib/api";
import { EMAIL_LABELS } from "@/lib/emailLabels";
import { useToast } from "@/lib/useToast";

/** "+2" beside someone's primary email, opening the list of all of them. Picking one copies it. */
export function OtherEmails<T extends MemberUser["emails"][number]>({
  emails,
  renderExtra,
}: {
  emails: T[];
  /** Set right after each address in the list. */
  renderExtra?: (email: T) => ReactNode;
}) {
  const { show } = useToast();
  if (emails.length < 2) return null;

  return (
    <Popover
      align="left"
      width="auto"
      trigger={
        <button
          type="button"
          title="Show all emails"
          style={{ display: "flex", padding: 0, border: "none", background: "none" }}
        >
          <Badge>+{emails.length - 1}</Badge>
        </button>
      }
      items={emails}
      getKey={(e) => e.email}
      renderLabel={(e) => {
        const label = EMAIL_LABELS.find((l) => l.value === e.label)?.label;
        return (
          <span style={{ display: "flex", alignItems: "center", gap: "8px" }}>
            {e.email}
            {renderExtra?.(e)}
            {e.is_primary && <Badge>Primary</Badge>}
            {label && <Badge>{label}</Badge>}
          </span>
        );
      }}
      onSelect={async (e) => {
        await navigator.clipboard.writeText(e.email);
        show("Email copied", "success");
      }}
    />
  );
}
