import { IconCheckCircle } from "@/components/ui/Icons";

/** Sits beside a verified tournament's name. */
export function TournamentVerifiedIcon({ size = 13 }: { size?: number }) {
  return (
    <span
      role="img"
      aria-label="Verified tournament"
      title="Verified tournament"
      style={{ display: "flex", flexShrink: 0, color: "var(--color-success)" }}
    >
      <IconCheckCircle size={size} />
    </span>
  );
}
