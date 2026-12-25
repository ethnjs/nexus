import type { TournamentFormPrerequisites } from "@/lib/api";
import { prerequisiteSummary } from "@/lib/forms/prerequisites";

type Extra = Record<string, unknown>;
type AuditedCondition = { roles: string[]; match: "any" | "all"; inverse: boolean };

/** Who a form is for, from an entry's role conditions, which name roles instead of holding ids. */
export function auditedPrerequisites(value: unknown): string {
  const conditions = ((value as AuditedCondition[] | null) ?? []).filter((c) => c.roles.length > 0);
  const labels = conditions.flatMap((c) => c.roles);
  let next = 0;
  const prerequisites: TournamentFormPrerequisites = {
    roles: conditions.map(({ roles, match, inverse }) => ({
      ids: roles.map(() => next++),
      match,
      inverse,
    })),
  };
  return prerequisiteSummary(prerequisites, (id) => labels[id]) ?? "Everyone";
}

/** What an entry did when all it changed was the form's status, or null. */
export function formStatusChange(e: Extra): string | null {
  const changes = (e.changes as { field: string; old: unknown; new: unknown }[] | undefined) ?? [];
  if (changes.length !== 1 || changes[0].field !== "status") return null;
  if (changes[0].new === "published") return "Published";
  if (changes[0].new === "archived") return "Archived";
  return changes[0].old === "archived" ? "Unarchived" : "Unpublished";
}

/** A save of a form's questions, a line for each kind of change. */
export function questionLines(e: Extra): string[] {
  const line = (label: string, questions: unknown) => {
    const names = questions as string[];
    return names.length > 0 ? [`${label} ${names.length}: ${names.join(", ")}`] : [];
  };
  return [
    ...line("Added", e.added),
    ...line("Changed", e.changed),
    ...line("Removed", e.removed),
    ...(e.reordered ? ["Changed the order"] : []),
  ];
}
