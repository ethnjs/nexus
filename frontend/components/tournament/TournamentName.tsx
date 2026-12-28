import { IconCheckCircle } from "@/components/ui/Icons";

/** A tournament's name, with a check after its last word when it's verified. */
export function TournamentName({
  name,
  verified,
  iconSize = 13,
}: {
  name: string;
  verified: boolean;
  iconSize?: number;
}) {
  if (!verified) return name;
  const lastWord = name.lastIndexOf(" ") + 1;
  return (
    <>
      {name.slice(0, lastWord)}
      {/* Keeps a wrapping name from leaving the check alone on a line. */}
      <span style={{ whiteSpace: "nowrap" }}>
        {name.slice(lastWord)}
        <span
          role="img"
          aria-label="Verified tournament"
          title="Verified tournament"
          style={{
            display: "inline-flex",
            marginLeft: "0.35em",
            // Centers it on the capital letters.
            verticalAlign: `calc(0.35em - ${iconSize / 2}px)`,
            color: "var(--color-success)",
          }}
        >
          <IconCheckCircle size={iconSize} />
        </span>
      </span>
    </>
  );
}
