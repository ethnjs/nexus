import type { CSSProperties, ReactNode } from "react";

/** A table cell's text, cut off with an ellipsis. */
export const CELL_TEXT: CSSProperties = {
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
};

/** A table cell with a smaller, lighter second line when there is one. */
export function TwoLines({ primary, secondary }: { primary: ReactNode; secondary: string | null }) {
  return (
    <div style={{ minWidth: 0 }}>
      <p style={{ ...CELL_TEXT, color: "var(--color-text-primary)" }}>{primary}</p>
      {secondary && (
        <p
          title={secondary}
          style={{ ...CELL_TEXT, fontSize: "12px", color: "var(--color-text-tertiary)" }}
        >
          {secondary}
        </p>
      )}
    </div>
  );
}
