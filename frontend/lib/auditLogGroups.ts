import type { AuditLogEntry } from "@/lib/api";

const MIN_GROUP_SIZE = 3;
const MAX_GAP_MS = 60_000;

/** The actions that group, each with the `extra_data` fields its entries must share. */
const GROUPED_ACTIONS = {
  account_created: ["form_id"],
  member_added: ["source", "form_id", "guest"],
  member_invite_sent: ["source", "form_id"],
  member_switched: ["to"],
  member_removed: [],
  event_created: ["source"],
  event_updated: [],
  event_deleted: [],
  shift_created: [],
  shift_updated: [],
  shift_deleted: [],
  zone_created: [],
  zone_updated: [],
  zone_deleted: [],
  building_created: [],
  building_updated: [],
  building_deleted: [],
  room_created: ["building"],
  room_updated: ["building"],
  room_deleted: ["building"],
  form_updated: ["form_id"],
  form_questions_updated: ["form_id"],
  form_response_submitted: ["form_id"],
  onboarding_form_added: [],
  onboarding_form_removed: [],
  member_roles_updated: [],
  assignment_created: [],
  assignment_updated: [],
  assignment_deleted: [],
} satisfies Record<string, string[]>;

// Grouped across the people who did them.
const ANY_ACTOR: ReadonlySet<string> = new Set<GroupedAction>(["form_response_submitted"]);

export type GroupedAction = keyof typeof GROUPED_ACTIONS;

function groupKey(entry: AuditLogEntry): string | null {
  const fields = (GROUPED_ACTIONS as Record<string, string[] | undefined>)[entry.action];
  if (!fields) return null;
  return JSON.stringify([
    entry.action,
    // The email tells deleted accounts apart, which all have a null user_id.
    ...(ANY_ACTOR.has(entry.action) ? [] : [entry.actor.user_id, entry.actor_email]),
    ...fields.map((field) => entry.extra_data?.[field] ?? null),
  ]);
}

/**
 * Splits entries, newest first, into the log's rows: one entry each, or several similar ones
 * logged close together. A group sits where its newest entry was, and other entries between
 * its own don't break it up.
 */
export function groupAuditLogEntries(entries: AuditLogEntry[]): AuditLogEntry[][] {
  const runs: AuditLogEntry[][] = [];
  const latestRunByKey = new Map<string, AuditLogEntry[]>();
  const runByEntryId = new Map<number, AuditLogEntry[]>();

  for (const entry of entries) {
    const key = groupKey(entry);
    let run = key === null ? undefined : latestRunByKey.get(key);
    const previous = run?.at(-1);
    if (
      !run ||
      !previous ||
      Date.parse(previous.created_at) - Date.parse(entry.created_at) > MAX_GAP_MS
    ) {
      run = [];
      runs.push(run);
      if (key !== null) latestRunByKey.set(key, run);
    }
    run.push(entry);
    runByEntryId.set(entry.id, run);
  }

  return entries.flatMap((entry) => {
    const run = runByEntryId.get(entry.id) ?? [entry];
    if (run.length < MIN_GROUP_SIZE) return [[entry]];
    return run[0] === entry ? [run] : [];
  });
}
