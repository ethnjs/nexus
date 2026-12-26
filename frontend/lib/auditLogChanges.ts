import type { ChangeRow } from "@/components/tournament/settings/AuditLogParts";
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
  shifts: "Shifts",
  description: "Description",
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

function changedValue(field: string, value: unknown, { timeZone }: AuditLogContext): string | null {
  if (field === "prerequisites") return auditedPrerequisites(value);
  if (Array.isArray(value)) return value.length > 0 ? value.join(", ") : null;
  if (value === null || value === undefined || value === "") return null;
  if (field === "is_public") return value ? "Public" : "Private";
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (field === "start" || field === "end") return dayAndTime(value as string, timeZone);
  const text = String(value);
  return CAPITALIZED_FIELDS.has(field) ? text[0].toUpperCase() + text.slice(1) : text;
}

/** What a list gained and lost, or null when only its order changed. */
function listDifference(before: string[], after: string[]) {
  const added = after.filter((name) => !before.includes(name));
  const removed = before.filter((name) => !after.includes(name));
  return added.length + removed.length > 0 ? { added, removed } : null;
}

/** An entry's `changes`, a row each. */
export function changeRows(e: Extra, context: AuditLogContext): ChangeRow[] {
  const changes = (e.changes as Change[] | undefined) ?? [];
  const rows: ChangeRow[] = [];

  const start = changes.find((c) => c.field === "start_date");
  const end = changes.find((c) => c.field === "end_date");
  if (start && end) {
    const both = (side: "old" | "new") =>
      formatDayRange(start[side] as string | null, end[side] as string | null) ?? "TBD";
    rows.push({ label: "Dates", old: both("old"), new: both("new") });
  } else if (start || end) {
    const change = (start ?? end) as Change;
    const day = (value: unknown) => (value ? formatDayLabel(value as string) : "TBD");
    rows.push({
      label: start ? "First day" : "Last day",
      old: day(change.old),
      new: day(change.new),
    });
  }

  for (const { field, track, old, new: value } of changes) {
    if (field === "start_date" || field === "end_date") continue;
    const where = track && !context.isSimple ? ` on ${track}` : "";
    const label = `${FIELD_LABELS[field] ?? field}${where}`;
    if (field === "description") {
      rows.push({ label, note: !old ? "Added" : !value ? "Removed" : "Edited" });
      continue;
    }
    if (field !== "prerequisites" && (Array.isArray(old) || Array.isArray(value))) {
      const names = (list: unknown) =>
        ((list as (string | ShiftRef)[] | null) ?? []).map((item) =>
          typeof item === "string"
            ? item
            : context.isSimple
              ? item.label
              : `${item.label} (${item.track})`,
        );
      const difference = listDifference(names(old), names(value));
      if (difference) {
        rows.push({ label, ...difference });
        continue;
      }
    }
    rows.push({
      label,
      old: changedValue(field, old, context),
      new: changedValue(field, value, context),
    });
  }
  return rows;
}
