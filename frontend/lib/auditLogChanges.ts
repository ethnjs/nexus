import { auditedPrerequisites } from "@/lib/auditLogForms";
import { eventNameWithDivision } from "@/lib/eventDisplay";
import {
  formatDayLabel,
  formatTime,
  formatTimeRange,
  toDateInput,
  zoneHint,
} from "@/lib/timeFormat";
import { formatDayRange } from "@/lib/tournamentDisplay";

/** What wording an entry needs from the tournament it's in. */
export interface AuditLogContext {
  timeZone: string;
  /** Track names are left out in simple mode, as everywhere else. */
  isSimple: boolean;
}

type Extra = Record<string, unknown>;
type Change = { field: string; old: unknown; new: unknown; track?: string };
type ShiftRef = { label: string; track: string };

const FIELD_LABELS: Record<string, string> = {
  name: "Name",
  short_name: "Short name",
  state: "State",
  level: "Level",
  is_public: "Visibility",
  collect_is_over_18: "Collect 18+ status",
  collect_is_over_21: "Collect 21+ status",
  is_primary: "Competition day",
  university: "University",
  location: "Location",
  division: "Division",
  default_role: "Default role",
  zone_default_role: "Default zone role",
  event_type: "Type",
  format: "Format",
  has_impound: "Impound",
  has_self_schedule: "Self-schedule",
  catalog_event: "Event",
  building: "Building",
  rooms: "Rooms",
  floor: "Floor",
  needs: "Staff needed",
  over_18_needed: "18+ needed",
  over_21_needed: "21+ needed",
  label: "Name",
  track: "Track",
  tracks: "Tracks",
  start: "Start",
  end: "End",
  contents: "Contents",
  title: "Title",
  status: "Status",
  allow_response_edits: "Members can edit their answers",
  prerequisites: "Who it's for",
  as_guests: "Add people as guests",
  sheet_tab: "Sheet",
};

const CAPITALIZED_FIELDS = new Set(["level", "event_type", "format", "status"]);

export function eventOf(e: Extra): string {
  return eventNameWithDivision({
    name: e.name as string | null,
    division: e.division as string | null,
  });
}

export function zoneOf(e: Extra, { isSimple }: AuditLogContext): string {
  return isSimple ? (e.name as string) : `${e.name as string} on ${e.track as string}`;
}

export function shiftOf(e: Extra, { isSimple }: AuditLogContext): string {
  return isSimple ? (e.label as string) : `${e.label as string} on ${e.track as string}`;
}

function dayAndTime(iso: string, timeZone: string): string {
  return `${formatDayLabel(toDateInput(iso, timeZone))}, ${formatTime(iso, timeZone)}`;
}

export function shiftTimes(e: Extra, { timeZone }: AuditLogContext): string {
  const [start, end] = [e.start as string, e.end as string];
  const day = toDateInput(start, timeZone);
  return day === toDateInput(end, timeZone)
    ? `${formatDayLabel(day)}, ${formatTimeRange([{ start, end }], timeZone)}`
    : `${dayAndTime(start, timeZone)} to ${dayAndTime(end, timeZone)}`;
}

/** Which timezone a shift entry's times are in, or null when it has none or the viewer's
 *  clock matches. */
export function shiftZoneHint(e: Extra, { timeZone }: AuditLogContext): string | null {
  const changes = (e.changes as Change[] | undefined) ?? [];
  const time = e.start ?? changes.find((c) => c.field === "start" || c.field === "end")?.new;
  return time ? zoneHint(timeZone, toDateInput(time as string, timeZone)) : null;
}

function changedValue(field: string, value: unknown, { timeZone }: AuditLogContext): string {
  if (field === "prerequisites") return auditedPrerequisites(value);
  if (Array.isArray(value)) return value.length > 0 ? value.join(", ") : "none";
  if (value === null || value === undefined || value === "") return "none";
  if (field === "is_public") return value ? "Public" : "Private";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (field === "start" || field === "end") return dayAndTime(value as string, timeZone);
  const text = String(value);
  return CAPITALIZED_FIELDS.has(field) ? text[0].toUpperCase() + text.slice(1) : text;
}

/** "Shifts: added Shift 1, removed Shift 2", for a list worth reading as a difference. */
function listDifference(label: string, before: string[], after: string[]): string {
  const added = after.filter((name) => !before.includes(name));
  const removed = before.filter((name) => !after.includes(name));
  const parts = [
    ...(added.length > 0 ? [`added ${added.join(", ")}`] : []),
    ...(removed.length > 0 ? [`removed ${removed.join(", ")}`] : []),
  ];
  return `${label}: ${parts.join("; ")}`;
}

/** An entry's `changes`, a line each. */
export function changeLines(e: Extra, context: AuditLogContext): string[] {
  const changes = (e.changes as Change[] | undefined) ?? [];
  const lines: string[] = [];

  const start = changes.find((c) => c.field === "start_date");
  const end = changes.find((c) => c.field === "end_date");
  if (start || end) {
    const both = (side: "old" | "new") => {
      const [from, to] = [start?.[side], end?.[side]] as (string | null | undefined)[];
      return formatDayRange(from ?? null, to ?? null) ?? "TBD";
    };
    if (start && end) lines.push(`Dates: ${both("old")} → ${both("new")}`);
    else {
      const [name, change] = start ? ["First day", start] : ["Last day", end as Change];
      const day = (value: unknown) => (value ? formatDayLabel(value as string) : "TBD");
      lines.push(`${name}: ${day(change.old)} → ${day(change.new)}`);
    }
  }

  for (const change of changes) {
    const { field, track } = change;
    if (field === "start_date" || field === "end_date") continue;
    if (field === "tracks" || field === "contents") {
      lines.push(
        listDifference(FIELD_LABELS[field], change.old as string[], change.new as string[]),
      );
      continue;
    }
    if (field === "description") {
      const verb = !change.old ? "added" : !change.new ? "removed" : "edited";
      lines.push(`Description ${verb}`);
      continue;
    }
    if (field === "shifts") {
      const names = (shifts: unknown) =>
        (shifts as ShiftRef[]).map((s) => (context.isSimple ? s.label : `${s.label} (${s.track})`));
      lines.push(listDifference("Shifts", names(change.old), names(change.new)));
      continue;
    }
    const label = FIELD_LABELS[field] ?? field;
    const where = track && !context.isSimple ? ` on ${track}` : "";
    lines.push(
      `${label}${where}: ${changedValue(field, change.old, context)} → ${changedValue(field, change.new, context)}`,
    );
  }
  return lines;
}
