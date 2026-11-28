import { STATUS_VARIANT } from "@/components/admin/AccountBadges";
import { Badge } from "@/components/ui/Badge";

/** A member whose account an import created and its owner hasn't claimed. Shared by the roster
 *  row, the member panel and the member page. */
export function InvitedBadge({ style }: { style?: React.CSSProperties }) {
  return (
    <span
      title="Hasn't signed up yet. Their account was created for them, so they can claim it with this email."
      style={{ display: "inline-flex", flexShrink: 0, ...style }}
    >
      <Badge variant={STATUS_VARIANT.invited}>Invited</Badge>
    </span>
  );
}
