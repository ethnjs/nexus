import type { EmailUsageCount } from "@/lib/api";
import { formatDateTime } from "@/lib/timeFormat";

export function EmailUsageBar({ usage }: { usage: EmailUsageCount }) {
  const share = Math.min(usage.used / usage.limit, 1);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px", width: "100%" }}>
      <div
        role="progressbar"
        aria-label="Emails used"
        aria-valuenow={usage.used}
        aria-valuemin={0}
        aria-valuemax={usage.limit}
        style={{
          height: "6px",
          borderRadius: "3px",
          background: "var(--color-accent-subtle)",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: `${share * 100}%`,
            height: "100%",
            borderRadius: "3px",
            background:
              share >= 1
                ? "var(--color-danger)"
                : share >= 0.8
                  ? "var(--color-warning)"
                  : "var(--color-accent)",
            transition: "width 200ms ease",
          }}
        />
      </div>
      <span
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          color: "var(--color-text-primary)",
        }}
      >
        {usage.used.toLocaleString()} of {usage.limit.toLocaleString()} used in the last 24 hours
      </span>
      {usage.next_freed_at && (
        <span
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "12px",
            color: "var(--color-text-tertiary)",
          }}
        >
          {usage.next_freed_count.toLocaleString()} more{" "}
          {usage.next_freed_count === 1 ? "frees" : "free"} up {formatDateTime(usage.next_freed_at)}
        </span>
      )}
    </div>
  );
}
