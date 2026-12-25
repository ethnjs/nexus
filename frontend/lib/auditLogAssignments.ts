import type { AuditLogContext } from "@/lib/auditLogChanges";
import { eventNameWithDivision } from "@/lib/eventDisplay";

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
type Place = { where: string; role: string };

function placesOf(rows: Assignment[], { isSimple }: AuditLogContext): Place[] {
  const places = new Map<string, { target: string; role: string; shifts: string[] }>();
  for (const row of rows) {
    const name = row.zone
      ? `zone ${row.zone}`
      : eventNameWithDivision({ name: row.event ?? null, division: row.division ?? null });
    const target = isSimple ? name : `${name} on ${row.track}`;
    const key = JSON.stringify([target, row.role]);
    const place = places.get(key) ?? { target, role: row.role, shifts: [] };
    if (row.shift) place.shifts.push(row.shift);
    places.set(key, place);
  }
  return [...places.values()].map(({ target, role, shifts }) => ({
    where: [target, ...shifts].join(", "),
    role,
  }));
}

const withRole = ({ where, role }: Place) => `${where}, as ${role}`;

/** Who was assigned. Entries from before names were recorded have neither field. */
export function assignedPerson(e: Extra): string {
  return (e.name as string) || (e.email as string) || "someone";
}

/** An assignment entry as a sentence, with a line for each place when there are several. */
export function describeAssignment(
  e: Extra,
  context: AuditLogContext,
): { summary: string; details?: string[] } {
  const person = assignedPerson(e);
  const removed = placesOf((e.removed as Assignment[] | undefined) ?? [], context);
  const added = placesOf((e.added as Assignment[] | undefined) ?? [], context);

  if (removed.length === 0 && added.length === 0) return { summary: `Changed ${person}'s events` };
  if (removed.length === 0 && added.length === 1) {
    return { summary: `Assigned ${person} to ${withRole(added[0])}` };
  }
  if (added.length === 0 && removed.length === 1) {
    return { summary: `Removed ${person} from ${withRole(removed[0])}` };
  }
  if (removed.length === 1 && added.length === 1) {
    const [from, to] = [removed[0], added[0]];
    if (from.where === to.where) {
      return {
        summary: `Changed ${person}'s role from ${from.role} to ${to.role} for ${to.where}`,
      };
    }
    return {
      summary:
        from.role === to.role
          ? `Moved ${person} from ${from.where} to ${withRole(to)}`
          : `Moved ${person} from ${withRole(from)} to ${withRole(to)}`,
    };
  }
  const summary =
    removed.length === 0
      ? `Assigned ${person} to ${added.length} places`
      : added.length === 0
        ? `Removed ${person} from ${removed.length} places`
        : `Changed ${person}'s assignments`;
  return {
    summary,
    details: [
      ...removed.map((place) => `Removed from ${withRole(place)}`),
      ...added.map((place) => `Assigned to ${withRole(place)}`),
    ],
  };
}
