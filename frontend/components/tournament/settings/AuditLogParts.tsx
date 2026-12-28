import type { CSSProperties, ReactNode } from "react";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { Badge } from "@/components/ui/Badge";
import { eventName } from "@/lib/eventDisplay";
import { nameParts } from "@/lib/personDisplay";

/** One line of an entry's change table. */
export type ChangeRow = { label: string } & (
  | { old: string | null; new: string | null }
  | { added: string[]; removed: string[] }
  | { values: string[] }
  | { note: string }
);

const WRAP: CSSProperties = {
  display: "flex",
  flexWrap: "wrap",
  alignItems: "center",
  gap: "4px",
  minWidth: 0,
};

const STACK: CSSProperties = { display: "flex", flexDirection: "column", gap: "12px" };

const MUTED: CSSProperties = { color: "var(--color-text-tertiary)" };

const HEADING: CSSProperties = {
  fontSize: "11px",
  fontWeight: 600,
  color: "var(--color-text-tertiary)",
};

type Tone = "default" | "added" | "removed";

const TONE_VARIANTS = { default: "default", added: "confirmed", removed: "declined" } as const;

/** A name or value in its real case, which Badge would otherwise uppercase. */
export function ValueBadge({ tone = "default", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <Badge
      variant={TONE_VARIANTS[tone]}
      style={{ textTransform: "none", letterSpacing: "normal", overflowWrap: "break-word" }}
    >
      {children}
    </Badge>
  );
}

export function BadgeList({ values, tone }: { values: string[]; tone?: Tone }) {
  return (
    <div style={WRAP}>
      {values.map((value, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: values can repeat and never reorder
        <ValueBadge key={i} tone={tone}>
          {value}
        </ValueBadge>
      ))}
    </div>
  );
}

export function DiffBadges({ added, removed }: { added: string[]; removed: string[] }) {
  return (
    <div style={WRAP}>
      {added.map((value, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: values can repeat and never reorder
        <ValueBadge key={i} tone="added">
          + {value}
        </ValueBadge>
      ))}
      {removed.map((value, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: values can repeat and never reorder
        <ValueBadge key={i} tone="removed">
          − {value}
        </ValueBadge>
      ))}
    </div>
  );
}

const DIVISION_VARIANTS: Record<string, "divisionA" | "divisionB" | "divisionC"> = {
  A: "divisionA",
  B: "divisionB",
  C: "divisionC",
};

export function EventLabel({
  name,
  division,
}: {
  name: string | null;
  division: string | null | undefined;
}) {
  return (
    <>
      <strong>{eventName({ name })}</strong>
      {division && (
        <>
          {" "}
          <Badge variant={DIVISION_VARIANTS[division] ?? "default"}>{division}</Badge>
        </>
      )}
    </>
  );
}

/** Someone as the entry recorded them: avatar and name, or their address when they have none. */
export function PersonLabel({ name, email }: { name?: string | null; email?: string | null }) {
  return (
    <span
      title={(name && email) || undefined}
      style={{ display: "inline-flex", alignItems: "center", gap: "5px", verticalAlign: "bottom" }}
    >
      <AvatarCircle user={nameParts(name)} size="2xs" />
      <strong>{name || email || "someone"}</strong>
    </span>
  );
}

function ChangeValue({ row }: { row: ChangeRow }) {
  if ("note" in row) return <span>{row.note}</span>;
  if ("values" in row) return <BadgeList values={row.values} />;
  if ("added" in row) return <DiffBadges added={row.added} removed={row.removed} />;
  return (
    <div style={WRAP}>
      {row.old === null ? (
        <span style={MUTED}>None</span>
      ) : (
        <ValueBadge tone="removed">{row.old}</ValueBadge>
      )}
      <span style={MUTED}>→</span>
      {row.new === null ? (
        <span style={MUTED}>None</span>
      ) : (
        <ValueBadge tone="added">{row.new}</ValueBadge>
      )}
    </div>
  );
}

export function ChangeTable({ rows }: { rows: ChangeRow[] }) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "fit-content(40%) minmax(0, 1fr)",
        gap: "6px 16px",
        alignItems: "center",
      }}
    >
      {rows.map((row, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: an entry's changes are static
        <div key={i} style={{ display: "contents" }}>
          <span style={MUTED}>{row.label}</span>
          <ChangeValue row={row} />
        </div>
      ))}
    </div>
  );
}

/** Facts about something added or removed, as a label and its value. */
export function FactTable({ facts }: { facts: [label: string, value: ReactNode][] }) {
  return (
    <DataTable rows={facts.map(([label, value]) => [<Muted key="l">{label}</Muted>, value])} />
  );
}

function Muted({ children }: { children: ReactNode }) {
  return <span style={MUTED}>{children}</span>;
}

export function DataTable({ headers, rows }: { headers?: string[]; rows: ReactNode[][] }) {
  const columns = headers?.length ?? 2;
  return (
    <div style={{ overflowX: "auto" }}>
      <div
        style={{
          display: "grid",
          gridTemplateColumns: headers
            ? `repeat(${columns}, minmax(110px, auto))`
            : "fit-content(40%) minmax(0, 1fr)",
          justifyContent: "start",
          gap: "8px 20px",
          alignItems: "center",
        }}
      >
        {headers?.map((header) => (
          <span key={header} style={HEADING}>
            {header}
          </span>
        ))}
        {rows.map((cells, row) =>
          cells.map((cell, column) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: an entry's rows are static
            <div key={`${row}-${column}`} style={{ minWidth: 0 }}>
              {cell}
            </div>
          )),
        )}
      </div>
    </div>
  );
}

/** Two titled columns, for a move or a new order. */
export function SideBySide({
  left,
  right,
}: {
  left: { heading: string; content: ReactNode };
  right: { heading: string; content: ReactNode };
}) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(auto-fit, minmax(min(200px, 100%), 1fr))",
        gap: "16px",
        alignItems: "start",
      }}
    >
      {[left, right].map(({ heading, content }) => (
        <div
          key={heading}
          style={{ display: "flex", flexDirection: "column", gap: "6px", minWidth: 0 }}
        >
          <span style={HEADING}>{heading}</span>
          {content}
        </div>
      ))}
    </div>
  );
}

/** A numbered order. Each tier holds the names tied at that position; `marked` ones are colored. */
export function NumberedOrder({
  tiers,
  marked,
  tone,
}: {
  tiers: string[][];
  marked: Set<string>;
  tone: "added" | "removed";
}) {
  return tiers.map((names, i) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: tiers are positional
    <div key={i} style={{ display: "flex", gap: "6px", alignItems: "baseline" }}>
      <span style={{ ...MUTED, fontFamily: "var(--font-mono)", fontSize: "11px", flexShrink: 0 }}>
        {i + 1}
      </span>
      <div style={WRAP}>
        {names.map((name) => (
          <ValueBadge key={name} tone={marked.has(name) ? tone : "default"}>
            {name}
          </ValueBadge>
        ))}
      </div>
    </div>
  ));
}

/** A group's entries that each need more than a badge, under what each one is about. */
export function Sections({ sections }: { sections: { heading: ReactNode; content: ReactNode }[] }) {
  return (
    <div style={STACK}>
      {sections.map(({ heading, content }, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: an entry's sections are static
        <div key={i} style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
          <div style={{ color: "var(--color-text-primary)" }}>{heading}</div>
          {content}
        </div>
      ))}
    </div>
  );
}

export function PeopleList({ people }: { people: ReactNode[] }) {
  return <div style={{ ...WRAP, gap: "8px 16px" }}>{people}</div>;
}
