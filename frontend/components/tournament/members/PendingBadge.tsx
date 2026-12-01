import { Badge } from "@/components/ui/Badge";

/** A member an import added onto their existing account who hasn't accepted. Shared by the
 *  roster row, the member panel and the member page. */
export function PendingBadge({ style }: { style?: React.CSSProperties }) {
  return (
    <span
      title="Imported onto their existing account. Their contact info and profile show once they accept."
      style={{ display: "inline-flex", flexShrink: 0, ...style }}
    >
      <Badge variant="pending">Pending</Badge>
    </span>
  );
}
