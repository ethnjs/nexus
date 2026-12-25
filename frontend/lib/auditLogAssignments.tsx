import type { ReactNode } from "react";
import {
  BadgeList,
  DataTable,
  EventLabel,
  FactTable,
  PersonLabel,
  SideBySide,
  ValueBadge,
} from "@/components/tournament/settings/AuditLogParts";
import type { AuditLogContext } from "@/lib/auditLogChanges";

type Extra = Record<string, unknown>;

/** One assignment row as logged: an event and maybe a shift, or a zone. */
type Assignment = {
  event?: string | null;
  division?: string | null;
  shift?: string | null;
  zone?: string;
  track: string;
  role: string;
};

/** Rows alike but for their shift, read as one. */
type Place = Omit<Assignment, "shift"> & { target: string; shifts: string[] };

function placesOf(rows: unknown): Place[] {
  const places = new Map<string, Place>();
  for (const { shift, ...row } of (rows as Assignment[] | undefined) ?? []) {
    const target = JSON.stringify([row.zone, row.event, row.division, row.track]);
    const key = JSON.stringify([target, row.role]);
    const place = places.get(key) ?? { ...row, target, shifts: [] };
    if (shift) place.shifts.push(shift);
    places.set(key, place);
  }
  return [...places.values()];
}

/** Who was assigned. Entries from before names were recorded have neither field. */
export function assignedPerson(e: Extra): ReactNode {
  return <PersonLabel name={e.name as string | null} email={e.email as string | null} />;
}

function PlaceLabel({ place }: { place: Place }) {
  if (place.zone) {
    return (
      <>
        zone <strong>{place.zone}</strong>
      </>
    );
  }
  return <EventLabel name={place.event ?? null} division={place.division} />;
}

/** One side of a move. Colors only what differs when both sides are in the same place. */
function MoveSide({
  place,
  other,
  tone,
  isSimple,
}: {
  place: Place;
  other: Place | null;
  tone: "added" | "removed";
  isSimple: boolean;
}) {
  const samePlace = other?.target === place.target;
  const shiftTone = (shift: string) =>
    samePlace && other?.shifts.includes(shift) ? "default" : tone;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <div style={{ color: "var(--color-text-primary)" }}>
        <PlaceLabel place={place} />
        {!isSimple && ` on ${place.track}`}
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "4px" }}>
        {place.shifts.map((shift) => (
          <ValueBadge key={shift} tone={shiftTone(shift)}>
            {shift}
          </ValueBadge>
        ))}
        <ValueBadge tone={other?.role === place.role ? "default" : tone}>{place.role}</ValueBadge>
      </div>
    </div>
  );
}

function assignmentCells(place: Place, isSimple: boolean): ReactNode[] {
  return [
    <PlaceLabel key="place" place={place} />,
    ...(isSimple ? [] : [place.track]),
    <BadgeList key="shifts" values={place.shifts} />,
    <ValueBadge key="role">{place.role}</ValueBadge>,
  ];
}

const placeHeaders = (isSimple: boolean) => [
  "Place",
  ...(isSimple ? [] : ["Track"]),
  "Shifts",
  "Role",
];

/** Who was assigned where, for entries that only add or only remove. */
export function assignmentTable(extras: Extra[], { isSimple }: AuditLogContext): ReactNode {
  return (
    <DataTable
      headers={["Person", ...placeHeaders(isSimple)]}
      rows={extras.flatMap((e) =>
        [...placesOf(e.added), ...placesOf(e.removed)].map((place) => [
          assignedPerson(e),
          ...assignmentCells(place, isSimple),
        ]),
      )}
    />
  );
}

/** Where someone was and is now, for an entry that does both. */
export function assignmentMove(e: Extra, { isSimple }: AuditLogContext): ReactNode {
  const [removed, added] = [placesOf(e.removed), placesOf(e.added)];
  const isPair = removed.length === 1 && added.length === 1;
  const side = (places: Place[], others: Place[], tone: "added" | "removed") => (
    <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
      {places.map((place) => (
        <MoveSide
          key={`${place.target}${place.role}`}
          place={place}
          other={isPair ? others[0] : (others.find((o) => o.target === place.target) ?? null)}
          tone={tone}
          isSimple={isSimple}
        />
      ))}
    </div>
  );
  return (
    <SideBySide
      left={{ heading: isPair ? "From" : "Removed", content: side(removed, added, "removed") }}
      right={{ heading: isPair ? "To" : "Added", content: side(added, removed, "added") }}
    />
  );
}

export function describeAssignment(
  e: Extra,
  context: AuditLogContext,
): { summary: ReactNode; details?: ReactNode } {
  const person = assignedPerson(e);
  const [removed, added] = [placesOf(e.removed), placesOf(e.added)];
  if (removed.length === 0 && added.length === 0)
    return { summary: <>changed {person}'s events</> };

  if (removed.length > 0 && added.length > 0) {
    const [from, to] = [removed[0], added[0]];
    const isPair = removed.length === 1 && added.length === 1;
    return {
      summary: !isPair ? (
        <>changed {person}'s assignments</>
      ) : from.target === to.target ? (
        <>
          changed {person}'s {from.role === to.role ? "shifts" : "role"} in{" "}
          <PlaceLabel place={to} />
        </>
      ) : (
        <>
          moved {person} from <PlaceLabel place={from} /> to <PlaceLabel place={to} />
        </>
      ),
      details: assignmentMove(e, context),
    };
  }

  const isAdding = added.length > 0;
  const places = isAdding ? added : removed;
  const [verb, preposition] = isAdding ? ["assigned", "to"] : ["removed", "from"];
  if (places.length > 1) {
    return {
      summary: (
        <>
          {verb} {person} {preposition} <strong>{places.length} places</strong>
        </>
      ),
      details: (
        <DataTable
          headers={placeHeaders(context.isSimple)}
          rows={places.map((place) => assignmentCells(place, context.isSimple))}
        />
      ),
    };
  }
  const [place] = places;
  const facts: [string, ReactNode][] = [
    ...(context.isSimple ? [] : [["Track", place.track] as [string, ReactNode]]),
    ...(place.shifts.length > 0
      ? [["Shifts", <BadgeList key="shifts" values={place.shifts} />] as [string, ReactNode]]
      : []),
  ];
  return {
    summary: (
      <>
        {verb} {person} {preposition} <PlaceLabel place={place} /> as{" "}
        <ValueBadge>{place.role}</ValueBadge>
      </>
    ),
    details: facts.length > 0 ? <FactTable facts={facts} /> : undefined,
  };
}
