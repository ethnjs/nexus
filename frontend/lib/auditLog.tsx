import type { ReactNode } from "react";
import { Badge } from "@/components/ui/Badge";
import type { AuditLogEntry, MembershipField } from "@/lib/api";
import { assignedPerson, describeAssignment } from "@/lib/auditLogAssignments";
import {
  type AuditLogContext,
  changeLines,
  eventOf,
  shiftOf,
  shiftTimes,
  shiftZoneHint,
  zoneOf,
} from "@/lib/auditLogChanges";
import { formStatusChange, questionLines } from "@/lib/auditLogForms";
import type { GroupedAction } from "@/lib/auditLogGroups";
import { externalRoleLabel, externalSystemFor } from "@/lib/exports/externalSystems";
import { personName } from "@/lib/personDisplay";

// Mirrors backend/app/core/tournament/audit.py's ALL_ACTIONS — kept in sync
// by hand since there's no shared codegen between the two.
export const ALL_AUDIT_ACTIONS = [
  "role_created",
  "role_updated",
  "role_deleted",
  "join_code_created",
  "join_code_updated",
  "join_code_deactivated",
  "invite_email_sent",
  "tournament_updated",
  "tournament_verified",
  "tournament_archived",
  "tournament_unarchived",
  "ownership_transferred",
  "track_created",
  "track_updated",
  "track_delete_pending",
  "track_delete_cancelled",
  "track_purged",
  "event_created",
  "event_updated",
  "event_deleted",
  "shift_created",
  "shift_updated",
  "shift_deleted",
  "zone_created",
  "zone_updated",
  "zone_deleted",
  "assignment_created",
  "assignment_updated",
  "assignment_deleted",
  "building_created",
  "building_updated",
  "building_deleted",
  "room_created",
  "room_updated",
  "room_deleted",
  "form_created",
  "form_updated",
  "form_questions_updated",
  "form_question_deleted",
  "form_deleted",
  "form_response_deleted",
  "onboarding_form_added",
  "onboarding_form_removed",
  "onboarding_reordered",
  "discord_server_linked",
  "discord_server_unlinked",
  "discord_settings_updated",
  "form_imported",
  "account_created",
  "member_joined",
  "member_added",
  "member_removed",
  "member_left",
  "membership_accepted",
  "membership_declined",
  "member_details_updated",
  "member_switched",
  "member_roles_updated",
  "member_invite_sent",
  "data_exported",
] as const;

// "join_code_*" stays the backend/wire action name — display text says
// "invite" per the frontend's join-code -> invite rename.
export const ACTION_LABELS: Record<string, string> = {
  role_created: "Role created",
  role_updated: "Role updated",
  role_deleted: "Role deleted",
  join_code_created: "Invite created",
  join_code_updated: "Invite updated",
  join_code_deactivated: "Invite deactivated",
  invite_email_sent: "Invite email sent",
  tournament_updated: "Tournament edited",
  tournament_verified: "Verification changed",
  tournament_archived: "Tournament archived",
  tournament_unarchived: "Tournament unarchived",
  ownership_transferred: "Ownership transferred",
  track_created: "Track added",
  track_updated: "Track edited",
  track_delete_pending: "Track deletion",
  track_delete_cancelled: "Track restored",
  track_purged: "Track deleted",
  event_created: "Event added",
  event_updated: "Event edited",
  event_deleted: "Event deleted",
  shift_created: "Shift added",
  shift_updated: "Shift edited",
  shift_deleted: "Shift deleted",
  zone_created: "Zone added",
  zone_updated: "Zone edited",
  zone_deleted: "Zone deleted",
  assignment_created: "Assigned",
  assignment_updated: "Assignment changed",
  assignment_deleted: "Unassigned",
  building_created: "Building added",
  building_updated: "Building edited",
  building_deleted: "Building deleted",
  room_created: "Room added",
  room_updated: "Room edited",
  room_deleted: "Room deleted",
  form_created: "Form created",
  form_updated: "Form edited",
  form_questions_updated: "Form questions edited",
  form_question_deleted: "Form question deleted",
  form_deleted: "Form deleted",
  form_response_deleted: "Response deleted",
  onboarding_form_added: "Onboarding form added",
  onboarding_form_removed: "Onboarding form removed",
  onboarding_reordered: "Onboarding reordered",
  discord_server_linked: "Discord server linked",
  discord_server_unlinked: "Discord server unlinked",
  discord_settings_updated: "Discord settings changed",
  form_imported: "Form imported",
  account_created: "Account created",
  member_joined: "Member joined",
  member_added: "Member added",
  member_removed: "Member removed",
  member_left: "Member left",
  membership_accepted: "Membership accepted",
  membership_declined: "Membership declined",
  member_details_updated: "Member details edited",
  member_switched: "Member switched",
  member_roles_updated: "Member roles changed",
  member_invite_sent: "Member invite sent",
  data_exported: "Data exported",
};

const EXPORT_FIELD_LABELS: Record<MembershipField, string> = {
  contact: "Contact info",
  profile: "Profile",
  roles: "Roles",
  membership: "Membership",
  tracks: "Tracks",
  availability: "Availability",
  lunch: "Lunch",
  event_prefs: "Event preferences",
  custom: "Form answers",
  notes: "Notes",
  age: "Age",
  assignments: "Assignments",
  onboarding: "Onboarding",
  discord_servers: "Discord servers",
};

const EXPORT_FILE_TYPES: Record<string, string> = { csv: "CSV", txt: "text" };

export interface AuditLogDescription {
  summary: ReactNode;
  /** Present only for multi-field/list entries — UI shows a chevron to expand into these lines. */
  details?: ReactNode[];
  /** True for system-triggered entries (e.g. the hourly auto-archive job) — the logged actor_id isn't who actually did this, so the row shouldn't attribute it to them. */
  hideActor?: boolean;
}

function fmtDuration(hours: number): string {
  return hours % 24 === 0 ? `${hours / 24}d` : `${hours}h`;
}

/** An invite's code in its real case, which Badge would otherwise uppercase. */
export function CodeBadge({ code }: { code: string }) {
  return (
    <Badge variant="default" className="font-mono" style={{ textTransform: "none" }}>
      {code}
    </Badge>
  );
}

function RoleBadge({ label }: { label: string }) {
  return <Badge variant="default">{label}</Badge>;
}

// Git-diff style: "+2 / -1" counts on one line, the actual added (green)/
// removed (red) permission badges on the line below.
function PermissionDiff({ added, removed }: { added: string[]; removed: string[] }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
        Updated permissions
        <Badge variant="confirmed">+{added.length}</Badge>/
        <Badge variant="declined">-{removed.length}</Badge>
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: "4px", alignItems: "center" }}>
        {added.map((p) => (
          <Badge key={`+${p}`} variant="confirmed">
            + {p}
          </Badge>
        ))}
        {removed.map((p) => (
          <Badge key={`-${p}`} variant="declined">
            - {p}
          </Badge>
        ))}
      </div>
    </div>
  );
}

/** One tier of a hierarchy: the roles that sat at the same rank, i.e. tied with each other. */
type RoleTier = string[];

const TIER_LABEL_STYLE = {
  fontFamily: "var(--font-sans)",
  fontSize: "10px",
  fontWeight: 600,
  textTransform: "uppercase",
  letterSpacing: "0.06em",
  color: "var(--color-text-tertiary)",
} as const;

// One side of the order diff: tiers top-to-bottom, each prefixed by its
// position number. Tied roles share a number, which is what communicates
// "these are equal" without ever printing a rank value.
function RoleOrderColumn({
  heading,
  tiers,
  movers,
  moverVariant,
}: {
  heading: string;
  tiers: RoleTier[];
  movers: Set<string>;
  moverVariant: "declined" | "confirmed";
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "5px", minWidth: 0 }}>
      <span style={TIER_LABEL_STYLE}>{heading}</span>
      {tiers.map((labels, i) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: tiers are positional
        <div key={i} style={{ display: "flex", gap: "6px", alignItems: "flex-start" }}>
          <span
            style={{
              fontFamily: "var(--font-mono)",
              fontSize: "11px",
              lineHeight: "18px",
              color: "var(--color-text-tertiary)",
              flexShrink: 0,
            }}
          >
            {i + 1}
          </span>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "3px", minWidth: 0 }}>
            {labels.map((label) => (
              <Badge key={label} variant={movers.has(label) ? moverVariant : "default"}>
                {label}
              </Badge>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

// Before on the left, after on the right, with the tiers numbered on each
// side so the change reads as a position swap. Only the moved roles are
// colored (red where they left, green where they landed) — coloring every
// badge would imply every role was touched, when the rest are just
// renumbering or untouched anchors.
function RoleOrderDiff({
  before,
  after,
  movers,
}: {
  before: RoleTier[];
  after: RoleTier[];
  movers: Set<string>;
}) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
        gap: "8px",
        alignItems: "start",
        marginTop: "2px",
      }}
    >
      <RoleOrderColumn heading="Before" tiers={before} movers={movers} moverVariant="declined" />
      <RoleOrderColumn heading="After" tiers={after} movers={movers} moverVariant="confirmed" />
    </div>
  );
}

/** One role as snapshotted in a bulk-reorder log entry. */
type RoleSnapshot = { role_id: number; label: string; rank: number };

// Current shape is a full before/after snapshot of every role. Entries logged
// before that change carry only the roles whose rank moved, as a flat list of
// {old,new} — still renderable, just without unmoved anchor roles.
type BulkReorderExtra =
  | { before: RoleSnapshot[]; after: RoleSnapshot[] }
  | { role_id: number; label: string; old: number; new: number }[];

function normalizeBulkReorder(raw: BulkReorderExtra): {
  before: RoleSnapshot[];
  after: RoleSnapshot[];
} {
  if (Array.isArray(raw)) {
    return {
      before: raw.map((r) => ({ role_id: r.role_id, label: r.label, rank: r.old })),
      after: raw.map((r) => ({ role_id: r.role_id, label: r.label, rank: r.new })),
    };
  }
  return raw;
}

// Roles sharing a rank were tied with each other — grouping by rank and
// sorting groups by that rank turns the raw numbers into a pure ordering
// (who's before whom), with no rank value ever surfaced. Labels are sorted
// within a tier since a tie has no internal order; that also keeps a tier
// rendering identically on both sides.
function orderedTiers(rows: RoleSnapshot[]): RoleTier[] {
  const groups = new Map<number, string[]>();
  for (const r of rows) {
    if (!groups.has(r.rank)) groups.set(r.rank, []);
    groups.get(r.rank)!.push(r.label);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => a - b)
    .map(([, labels]) => [...labels].sort((a, b) => a.localeCompare(b)));
}

/** Maps role_id -> its tier's position (0-based) within the rank ordering. */
function tierIndexByRole(rows: RoleSnapshot[]): Map<number, number> {
  const ranks = [...new Set(rows.map((r) => r.rank))].sort((a, b) => a - b);
  const positions = new Map(ranks.map((rank, i) => [rank, i]));
  return new Map(rows.map((r) => [r.role_id, positions.get(r.rank)!]));
}

// Which roles did the user actually drag? Rank deltas alone can't tell: a
// reorder renumbers bystanders for spacing, and a mover can land in a tier
// whose rank never changed (joining an untouched role's tie group).
//
// The real signal is pairwise: for any two roles that DIDN'T move, their
// relative order — and whether they're tied — must be identical before and
// after. A pair that disagrees is a "conflict", and at least one of the two
// must be a mover. So the movers are a minimal set of roles whose removal
// clears every conflict — a minimum vertex cover of the conflict graph.
//
// Exact min-cover is NP-hard; the standard greedy (repeatedly remove the
// highest-conflict role) is used instead, which is exact on the small,
// sparse graphs a real reorder produces. Only rank-changed roles are
// eligible: two rank-unchanged roles compare identically on both sides and
// so can never conflict, meaning this restriction can never strand an
// uncoverable conflict.
function findMovers(before: RoleSnapshot[], after: RoleSnapshot[]): Set<number> {
  const beforeTier = tierIndexByRole(before);
  const afterTier = tierIndexByRole(after);
  const beforeRank = new Map(before.map((r) => [r.role_id, r.rank]));
  const afterRank = new Map(after.map((r) => [r.role_id, r.rank]));
  // Roles created/deleted between the two sides have nothing to compare against.
  const ids = after.map((r) => r.role_id).filter((id) => beforeTier.has(id));

  const order = (m: Map<number, number>, x: number, y: number) => Math.sign(m.get(x)! - m.get(y)!);
  const conflicts = new Map<number, Set<number>>(ids.map((id) => [id, new Set<number>()]));
  for (let i = 0; i < ids.length; i++) {
    for (let j = i + 1; j < ids.length; j++) {
      const [x, y] = [ids[i], ids[j]];
      if (order(beforeTier, x, y) !== order(afterTier, x, y)) {
        conflicts.get(x)!.add(y);
        conflicts.get(y)!.add(x);
      }
    }
  }

  const movers = new Set<number>();
  const openDegree = (id: number) =>
    [...conflicts.get(id)!].filter((other) => !movers.has(other)).length;
  // Tie-break on tier displacement: between two equally-conflicted roles, the
  // one that travelled further is the likelier drag target (the other is
  // usually just riding the uniform renumber shift).
  const displacement = (id: number) => Math.abs(afterTier.get(id)! - beforeTier.get(id)!);

  for (;;) {
    const eligible = ids.filter(
      (id) => !movers.has(id) && beforeRank.get(id) !== afterRank.get(id) && openDegree(id) > 0,
    );
    if (eligible.length === 0) break;
    eligible.sort(
      (a, b) => openDegree(b) - openDegree(a) || displacement(b) - displacement(a) || a - b,
    );
    movers.add(eligible[0]);
  }
  return movers;
}

// One renderer per action, working off the extra_data shapes confirmed
// against every log_action() call site (see backend/docs/audit-log-conventions.md).
// Entries logged before they recorded who it was have neither key.
function switchedPerson(e: Record<string, unknown>, fallback: string): string {
  return "name" in e || "email" in e ? personOf(e) : fallback;
}

const PERSON_FIELD_LABELS: Record<string, string> = {
  first_name: "First name",
  last_name: "Last name",
  email: "Email",
  phone: "Phone",
  pronouns: "Pronouns",
  student_status: "Student status",
  university: "University",
  employer: "Employer",
  year_level: "Year level",
  major: "Major",
  graduation_year: "Projected graduation year",
  shirt_size: "Shirt size",
  dietary_restriction: "Dietary restriction",
  competition_experience: "Competition experience",
  volunteer_experience: "Volunteer experience",
};

function shownValue(value: unknown): string {
  return value === null || value === undefined || value === "" ? "—" : String(value);
}

/** "Ann Lee (ann@example.com)", or the email alone for a person with no name. */
function personOf(e: Record<string, unknown>): string {
  if (!e.email) return (e.name as string) || "someone";
  return e.name ? `${e.name as string} (${e.email as string})` : (e.email as string);
}

// extra_data is untyped JSON from the backend — cast per-field rather than
// validating strictly, same pragmatic trust already given elsewhere in
// this codebase to backend-shaped response data.
//
// Rank numbers are internal spacing (10/20/30, rebalanced on every reorder)
// — never surfaced to the user, here or anywhere else in these renderers.
const DESCRIBERS: Record<
  string,
  (
    extra: Record<string, unknown>,
    entry: AuditLogEntry,
    context: AuditLogContext,
  ) => AuditLogDescription
> = {
  role_created: (e, entry) => {
    const permissions = entry.role?.permissions ?? (e.permissions as string[] | undefined) ?? [];
    return {
      summary: (
        <>
          Created role <RoleBadge label={entry.role?.label ?? (e.label as string)} />
        </>
      ),
      details: [
        permissions.length === 0 ? (
          "No permissions"
        ) : (
          <span
            key="permissions"
            style={{ display: "inline-flex", flexWrap: "wrap", gap: "6px", alignItems: "center" }}
          >
            Permissions
            {permissions.map((p) => (
              <Badge key={p} variant="default">
                {p}
              </Badge>
            ))}
          </span>
        ),
      ],
    };
  },

  role_updated: (e, entry) => {
    if (e.bulk_reorder) {
      const snapshot = normalizeBulkReorder(e.bulk_reorder as BulkReorderExtra);

      // One save can bundle several independent drags, so this is a set, not
      // a single role. Empty means the reorder was pure renumbering with no
      // identifiable individual mover — render it neutral rather than guess.
      const moverIds = findMovers(snapshot.before, snapshot.after);
      const moved = snapshot.after.filter((r) => moverIds.has(r.role_id));
      const movers = new Set(moved.map((r) => r.label));

      return {
        summary:
          moved.length > 0 ? (
            <>
              Moved{" "}
              {moved.map((r, i) => (
                <span key={r.role_id}>
                  {i > 0 ? ", " : ""}
                  <RoleBadge label={r.label} />
                </span>
              ))}
            </>
          ) : (
            "Reordered roles"
          ),
        details: [
          <RoleOrderDiff
            key="order"
            before={orderedTiers(snapshot.before)}
            after={orderedTiers(snapshot.after)}
            movers={movers}
          />,
        ],
      };
    }
    const changes =
      (e.changes as {
        field: string;
        old?: unknown;
        new?: unknown;
        added?: string[];
        removed?: string[];
      }[]) ?? [];
    // entry.role is a LIVE server-side lookup by target_id, so it's null once
    // the role has been deleted. The rename recorded in `changes` still names
    // it, and is what the role was called after this very entry — a better
    // fallback than dropping the name entirely.
    const renamedTo = changes.find((c) => c.field === "label")?.new as string | undefined;
    const shownLabel = entry.role?.label ?? renamedTo;
    return {
      summary: shownLabel ? (
        <>
          Updated role <RoleBadge label={shownLabel} />
        </>
      ) : (
        "Updated a role"
      ),
      details: changes.map((c) => {
        if (c.field === "permissions") {
          return <PermissionDiff key={c.field} added={c.added ?? []} removed={c.removed ?? []} />;
        }
        if (c.field === "rank") return "Rank changed";
        if (c.field === "label") return `Renamed: ${c.old} → ${c.new}`;
        const system = externalSystemFor(c.field);
        if (system) {
          const field = system.field;
          return `${system.label} role: ${externalRoleLabel(field, c.old as string | null)} → ${externalRoleLabel(field, c.new as string | null)}`;
        }
        return `${c.field}: ${c.old} → ${c.new}`;
      }),
    };
  },

  role_deleted: (e) => ({
    // entry.role is always null here — the row is gone by the time this
    // logs, so extra_data's snapshot is the only source for its label.
    summary: (
      <>
        Deleted role <RoleBadge label={e.label as string} />
        {(e.members_affected as number) > 0
          ? ` — ${e.members_affected} member${e.members_affected === 1 ? "" : "s"} affected`
          : ""}
      </>
    ),
  }),

  join_code_created: (e) => {
    const details: string[] = [];
    if (e.label) details.push(`Label: ${e.label as string}`);
    const hours = e.expires_in_hours as number | null;
    details.push(hours === null ? "Never expires" : `Expires in ${fmtDuration(hours)}`);
    const roles = (e.roles as string[] | undefined) ?? [];
    if (roles.length > 0) details.push(`Roles: ${roles.join(", ")}`);
    return {
      summary: (
        <>
          Created invite <CodeBadge code={e.code as string} />
        </>
      ),
      details,
    };
  },

  join_code_updated: (e) => {
    const details: string[] = [];
    const changes = e.changes as
      | {
          label?: { old: string | null; new: string | null };
          roles?: { old: string[]; new: string[] };
        }
      | undefined;
    if (changes?.label)
      details.push(`Label: ${changes.label.old ?? "—"} → ${changes.label.new ?? "—"}`);
    if (changes?.roles)
      details.push(
        `Roles: ${changes.roles.old.join(", ") || "—"} → ${changes.roles.new.join(", ") || "—"}`,
      );
    if (typeof e.add_hours === "number") details.push(`Extended by ${e.add_hours}h`);
    return { summary: "Updated an invite", details: details.length > 0 ? details : undefined };
  },

  join_code_deactivated: (e) => ({
    summary: (
      <>
        Deactivated invite <CodeBadge code={e.code as string} />
      </>
    ),
  }),

  invite_email_sent: (e) => {
    const recipients = (e.recipients as InviteRecipient[]) ?? [];
    const failed = recipients.filter((r) => r.status === "failed").length;
    // Older entries have no batch_size: they list every address of their request.
    const total = typeof e.batch_size === "number" ? e.batch_size : recipients.length;
    const code = <CodeBadge code={e.join_code as string} />;
    if (total === 1 && recipients.length === 1) {
      return {
        summary: (
          <>
            Emailed invite {code} to {recipients[0].email}
            {failed > 0 ? " (failed)" : ""}
          </>
        ),
      };
    }
    const count =
      recipients.length < total
        ? `${recipients.length} of ${total} people so far`
        : `${total} people`;
    return {
      summary: (
        <>
          Emailed invite {code} to {count}
          {failed > 0 ? ` (${failed} failed)` : ""}
        </>
      ),
      details: recipients.map((r) => (r.status === "failed" ? `${r.email} (failed)` : r.email)),
    };
  },

  tournament_updated: (e, _entry, context) => ({
    summary: "Edited the tournament's details",
    details: changeLines(e, context),
  }),

  tournament_verified: (e) => ({
    summary: e.is_verified ? "Marked tournament verified" : "Marked tournament unverified",
  }),

  tournament_archived: (e) =>
    // The auto-archive job logs under the owner's actor_id (a real user row
    // is required), but they didn't take this action — don't attribute it.
    e?.auto_archived
      ? { summary: "Tournament was automatically archived after it ended", hideActor: true }
      : { summary: "Archived tournament" },

  tournament_unarchived: () => ({
    summary: "Unarchived tournament",
  }),

  ownership_transferred: (e) => {
    const oldOwner = e.old as { name: string };
    const newOwner = e.new as { name: string };
    return { summary: `Transferred ownership from ${oldOwner.name} to ${newOwner.name}` };
  },

  track_created: (e) => ({ summary: `Added track ${e.name as string}` }),

  track_updated: (e, _entry, context) => ({
    summary: `Edited track ${e.name as string}`,
    details: changeLines(e, context),
  }),

  track_delete_pending: (e) => {
    const blockers = e.blocked_by as string[];
    if (blockers.length === 0) return { summary: `Deleted track ${e.name as string}` };
    return {
      summary: `Asked to delete track ${e.name as string}, which is still in use`,
      details: [`Used by: ${blockers.join(", ")}`],
    };
  },

  track_delete_cancelled: (e) => ({
    summary: `Restored track ${e.name as string}, which was waiting to be deleted`,
  }),

  track_purged: (e) => ({
    summary: `Deleted track ${e.name as string}, now that nothing uses it`,
  }),

  event_created: (e) => ({
    summary: `Added event ${eventOf(e)}${e.source === "season" ? " from the season's events" : ""}`,
  }),

  event_updated: (e, _entry, context) => ({
    summary: `Edited event ${eventOf(e)}`,
    details: changeLines(e, context),
  }),

  event_deleted: (e) => ({ summary: `Deleted event ${eventOf(e)}` }),

  shift_created: (e, _entry, context) => ({
    summary: `Added shift ${shiftOf(e, context)}`,
    details: [shiftTimes(e, context)],
  }),

  shift_updated: (e, _entry, context) => ({
    summary: `Edited shift ${shiftOf(e, context)}`,
    details: changeLines(e, context),
  }),

  shift_deleted: (e, _entry, context) => ({
    summary: `Deleted shift ${shiftOf(e, context)}`,
    details: [shiftTimes(e, context)],
  }),

  zone_created: (e, _entry, context) => ({ summary: `Added zone ${zoneOf(e, context)}` }),

  zone_updated: (e, _entry, context) => ({
    summary: `Edited zone ${zoneOf(e, context)}`,
    details: changeLines(e, context),
  }),

  zone_deleted: (e, _entry, context) => ({ summary: `Deleted zone ${zoneOf(e, context)}` }),

  assignment_created: (e, _entry, context) => describeAssignment(e, context),
  assignment_updated: (e, _entry, context) => describeAssignment(e, context),
  assignment_deleted: (e, _entry, context) => describeAssignment(e, context),

  building_created: (e, _entry, { isSimple }) => ({
    summary: `Added building ${e.name as string}`,
    details: isSimple ? undefined : [`Tracks: ${(e.tracks as string[]).join(", ")}`],
  }),

  building_updated: (e, _entry, context) => ({
    summary: `Edited building ${e.name as string}`,
    details: changeLines(e, context),
  }),

  building_deleted: (e) => {
    const [rooms, cleared] = [e.rooms as number, e.locations_cleared as number];
    const details = [
      ...(rooms > 0 ? [`Rooms deleted with it: ${rooms}`] : []),
      ...(cleared > 0 ? [`Event locations cleared: ${cleared}`] : []),
    ];
    return {
      summary: `Deleted building ${e.name as string}`,
      details: details.length > 0 ? details : undefined,
    };
  },

  room_created: (e) => ({ summary: `Added room ${roomOf(e)}` }),

  room_updated: (e, _entry, context) => ({
    summary: `Edited room ${roomOf(e)}`,
    details: changeLines(e, context),
  }),

  room_deleted: (e) => ({ summary: `Deleted room ${roomOf(e)}` }),

  form_created: (e) => ({
    summary: `Created ${e.kind === "import" ? "import form" : "form"} ${e.form_name as string}`,
  }),

  form_updated: (e, _entry, context) => {
    const status = formStatusChange(e);
    return status
      ? { summary: `${status} form ${e.form_name as string}` }
      : { summary: `Edited form ${e.form_name as string}`, details: changeLines(e, context) };
  },

  form_questions_updated: (e) => ({
    summary: `Edited the questions of ${e.form_name as string}`,
    details: questionLines(e),
  }),

  form_question_deleted: (e) => {
    const answers = e.answers as number;
    return {
      summary: `Deleted a question from ${e.form_name as string} for good${answers > 0 ? `, with its ${answers} ${answers === 1 ? "answer" : "answers"}` : ""}`,
      details: [e.question as string],
    };
  },

  form_deleted: (e) => ({ summary: `Deleted form ${e.form_name as string}` }),

  onboarding_form_added: (e) => ({ summary: `Added ${e.form_name as string} to onboarding` }),

  onboarding_form_removed: (e) => ({
    summary: `Removed ${e.form_name as string} from onboarding`,
  }),

  onboarding_reordered: (e) => ({
    summary: "Changed the order of the onboarding forms",
    details: [
      `Before: ${(e.before as string[]).join(", ")}`,
      `After: ${(e.after as string[]).join(", ")}`,
    ],
  }),

  form_response_deleted: (e) => ({
    summary: `Deleted ${e.respondent_name as string}'s response to ${e.form_name as string}`,
  }),

  discord_server_linked: (e) => ({
    summary: `${e.readded ? "Added lobot back to" : "Linked"} Discord server ${discordServerName(e)} ${e.readded ? "for" : "to"} ${e.track_name as string}`,
  }),

  discord_server_unlinked: (e) => ({
    summary: `Unlinked Discord server ${discordServerName(e)} from ${e.track_name as string}`,
  }),

  discord_settings_updated: (e) => {
    const changes = (e.changes as { field: string; old: unknown; new: unknown }[]) ?? [];
    return {
      summary: `Changed Discord settings for ${e.track_name as string}`,
      details: changes.map(
        (c) =>
          `${DISCORD_SETTING_LABELS[c.field] ?? c.field}: ${discordSettingValue(c.old)} → ${discordSettingValue(c.new)}`,
      ),
    };
  },

  form_imported: (e) => {
    const invited = (e.invited_user_ids as number[]).length;
    const emailed = (e.emailed as string[]).length;
    const details = [
      invited > 0 ? `${invited} new ${invited === 1 ? "account" : "accounts"}` : null,
      emailed > 0 ? `${emailed} emailed` : null,
    ].filter(Boolean);
    return {
      summary: `Imported ${e.imported as number} of ${e.rows as number} rows into ${e.form_name as string}${details.length ? ` (${details.join(", ")})` : ""}`,
    };
  },

  account_created: (e) => ({
    summary: `Created an account for ${personOf(e)} by importing ${e.form_name as string}`,
  }),

  member_joined: (e) => ({
    summary: (
      <>
        Joined with invite <CodeBadge code={e.join_code as string} />
      </>
    ),
    details: joinDetails(e),
  }),

  member_added: (e) => ({
    summary:
      e.source === "manual"
        ? `Added ${personOf(e)} as a guest`
        : `Added ${personOf(e)} to the tournament${e.guest ? " as a guest" : ""} by importing ${e.form_name as string}`,
  }),

  member_removed: (e) => ({
    summary: `Removed ${personOf(e)} from the tournament`,
  }),

  member_left: () => ({
    summary: "Left the tournament",
  }),

  membership_accepted: (e) => ({
    summary: e.join_code ? (
      <>
        Accepted the invitation to join, using invite <CodeBadge code={e.join_code as string} />
      </>
    ) : (
      "Accepted the invitation to join, so staff now see their own profile"
    ),
    details: joinDetails(e),
  }),

  member_details_updated: (e) => {
    const changes = e.changes as { field: string; old: unknown; new: unknown }[];
    const count = changes.length;
    return {
      summary: `Edited ${count} ${count === 1 ? "detail" : "details"} entered for ${switchedPerson(e, "a guest")}`,
      details: changes.map(
        (c) =>
          `${PERSON_FIELD_LABELS[c.field] ?? c.field}: ${shownValue(c.old)} → ${shownValue(c.new)}`,
      ),
    };
  },

  member_switched: (e) => ({
    summary:
      e.to === "guest"
        ? `Made ${switchedPerson(e, "a member")} a guest`
        : `Asked ${switchedPerson(e, "a guest")} to make an account and accept${e.emailed ? ", by email" : ""}`,
  }),

  member_roles_updated: (e, _entry, context) => describeRoleChange(e, context),

  membership_declined: () => ({
    summary: "Declined the invitation to join",
  }),

  member_invite_sent: (e) => {
    const ask =
      e.kind === "sign_up"
        ? " to sign up"
        : e.kind === "sign_in"
          ? " to sign in"
          : " an invitation";
    const after =
      e.source === "import"
        ? ` after importing ${e.form_name as string}`
        : e.source === "switch"
          ? " after switching them from a guest"
          : "";
    return {
      summary: `Emailed ${personOf(e)}${ask}${after}${e.status === "failed" ? " (failed)" : ""}`,
    };
  },

  data_exported: (e) => {
    const fields = (e.fields as MembershipField[]).map((f) => EXPORT_FIELD_LABELS[f] ?? f);
    const columns = e.columns as string[] | undefined;
    const fileType = EXPORT_FILE_TYPES[e.output as string];
    const preset = <RoleBadge label={e.preset as string} />;
    return {
      summary: fileType ? (
        <>
          Downloaded {preset} as {fileType}
        </>
      ) : (
        <>Copied {preset}</>
      ),
      details: [
        ...(e.track ? [`Track: "${e.track as string}"`] : []),
        ...(e.role ? [`Role: ${e.role as string}`] : []),
        ...(e.division ? [`Division: ${e.division as string}`] : []),
        columns ? `Columns: ${columns.join(", ")}` : `Includes: ${fields.join(", ")}`,
      ],
    };
  },
};

/** The invite's label and the roles it gave. */
function joinDetails(e: Record<string, unknown>): string[] {
  const roles = (e.roles as string[] | undefined) ?? [];
  return [
    ...(e.label ? [`Label: ${e.label as string}`] : []),
    ...(roles.length > 0 ? [`Roles: ${roles.join(", ")}`] : []),
  ];
}

function roomOf(e: Record<string, unknown>): string {
  return `${e.building as string} ${e.name as string}`;
}

function describeRoleChange(
  e: Record<string, unknown>,
  { isSimple }: AuditLogContext,
): { summary: string; details?: string[] } {
  const person = assignedPerson(e);
  const [added, removed] = [e.added as string[], e.removed as string[]];
  const scope = isSimple ? "" : e.track ? ` on ${e.track as string}` : " for the whole tournament";
  const named = (roles: string[]) =>
    `the ${roles.length === 1 ? "role" : "roles"} ${roles.join(", ")}`;
  if (removed.length === 0) return { summary: `Gave ${person} ${named(added)}${scope}` };
  if (added.length === 0) return { summary: `Took ${named(removed)} from ${person}${scope}` };
  return {
    summary: `Changed ${person}'s roles${scope}`,
    details: [`Added: ${added.join(", ")}`, `Removed: ${removed.join(", ")}`],
  };
}

const DISCORD_SETTING_LABELS: Record<string, string> = {
  merge_divisions: "Division merge",
  category_grouping: "Categories by",
};

function discordServerName(e: Record<string, unknown>): string {
  return (e.guild_name as string | null) ?? (e.guild_id as string);
}

function discordSettingValue(value: unknown): string {
  if (typeof value === "boolean") return value ? "on" : "off";
  return String(value);
}

/** The live name, or the one saved on the entry once the account is deleted. */
export function auditActorName(entry: AuditLogEntry): string {
  if (entry.actor.user_id === null && entry.actor_name) return entry.actor_name;
  return personName(entry.actor);
}

type InviteRecipient = { email: string; status: "sent" | "failed" };

function describeAuditLogEntry(
  entry: AuditLogEntry,
  context: AuditLogContext,
): AuditLogDescription {
  const describe = DESCRIBERS[entry.action];
  if (!describe) return { summary: entry.action };
  return describe(entry.extra_data ?? {}, entry, context);
}

function assignedPeople(e: Record<string, unknown>, count: number): string {
  return count === 1 ? assignedPerson(e) : `${count} people`;
}

// Reads only the fields a group's entries share, plus how many there are.
const GROUP_SUMMARIES: Record<
  GroupedAction,
  (e: Record<string, unknown>, count: number) => string
> = {
  account_created: (e, count) => `Created ${count} accounts by importing ${e.form_name as string}`,

  member_added: (e, count) =>
    e.source === "manual"
      ? `Added ${count} guests`
      : `Added ${count} people to the tournament${e.guest ? " as guests" : ""} by importing ${e.form_name as string}`,

  member_removed: (_e, count) => `Removed ${count} people from the tournament`,

  member_switched: (e, count) =>
    e.to === "guest"
      ? `Made ${count} members guests`
      : `Asked ${count} guests to make an account and accept`,

  member_invite_sent: (e, count) => {
    const after =
      e.source === "import"
        ? ` after importing ${e.form_name as string}`
        : e.source === "switch"
          ? " after switching them from guests"
          : "";
    return `Emailed ${count} people an invitation${after}`;
  },

  event_created: (e, count) =>
    `Added ${count} events${e.source === "season" ? " from the season's events" : ""}`,
  event_updated: (_e, count) => `Edited ${count} events`,
  event_deleted: (_e, count) => `Deleted ${count} events`,
  shift_created: (_e, count) => `Added ${count} shifts`,
  shift_updated: (_e, count) => `Edited ${count} shifts`,
  shift_deleted: (_e, count) => `Deleted ${count} shifts`,
  zone_created: (_e, count) => `Added ${count} zones`,
  zone_updated: (_e, count) => `Edited ${count} zones`,
  zone_deleted: (_e, count) => `Deleted ${count} zones`,

  building_created: (_e, count) => `Added ${count} buildings`,
  building_updated: (_e, count) => `Edited ${count} buildings`,
  building_deleted: (_e, count) => `Deleted ${count} buildings`,
  room_created: (e, count) => `Added ${count} rooms to ${e.building as string}`,
  room_updated: (e, count) => `Edited ${count} rooms in ${e.building as string}`,
  room_deleted: (e, count) => `Deleted ${count} rooms from ${e.building as string}`,

  form_updated: (e) => `Edited form ${e.form_name as string}`,
  form_questions_updated: (e, count) =>
    `Edited the questions of ${e.form_name as string} ${count} times`,
  onboarding_form_added: (_e, count) => `Added ${count} forms to onboarding`,
  onboarding_form_removed: (_e, count) => `Removed ${count} forms from onboarding`,

  member_roles_updated: (e, count) =>
    count === 1 ? `Changed ${assignedPerson(e)}'s roles` : `Changed the roles of ${count} people`,

  assignment_created: (e, count) => `Assigned ${assignedPeople(e, count)}`,
  assignment_updated: (e, count) =>
    count === 1
      ? `Changed ${assignedPerson(e)}'s assignments`
      : `Changed the assignments of ${count} people`,
  assignment_deleted: (e, count) => `Removed ${assignedPeople(e, count)} from their assignments`,
};

/** One entry of a group, as a line of its details. */
function groupLine(entry: AuditLogEntry, context: AuditLogContext): string {
  const e = entry.extra_data ?? {};
  switch (entry.action as GroupedAction) {
    case "event_created":
    case "event_deleted":
      return eventOf(e);
    case "event_updated":
      return `${eventOf(e)}: ${changeLines(e, context).join("; ")}`;
    case "shift_created":
    case "shift_deleted":
      return `${shiftOf(e, context)}: ${shiftTimes(e, context)}`;
    case "zone_created":
    case "zone_deleted":
      return zoneOf(e, context);
    case "zone_updated":
      return `${zoneOf(e, context)}: ${changeLines(e, context).join("; ")}`;
    case "assignment_created":
    case "assignment_updated":
    case "assignment_deleted": {
      const { summary, details } = describeAssignment(e, context);
      return details ? `${summary}: ${details.join("; ")}` : summary;
    }
    case "building_created":
    case "building_deleted":
    case "room_created":
    case "room_deleted":
      return e.name as string;
    case "building_updated":
    case "room_updated":
      return `${e.name as string}: ${changeLines(e, context).join("; ")}`;
    case "form_updated":
      return changeLines(e, context).join("; ");
    case "form_questions_updated":
      return questionLines(e).join("; ");
    case "onboarding_form_added":
    case "onboarding_form_removed":
      return e.form_name as string;
    case "member_roles_updated": {
      const { summary, details } = describeRoleChange(e, context);
      return details ? `${summary}: ${details.join("; ")}` : summary;
    }
    case "shift_updated":
      return `${shiftOf(e, context)}: ${changeLines(e, context).join("; ")}`;
    default:
      return e.status === "failed" ? `${personOf(e)} (failed)` : personOf(e);
  }
}

function describeEntries(entries: AuditLogEntry[], context: AuditLogContext): AuditLogDescription {
  const [newest] = entries;
  if (entries.length === 1) return describeAuditLogEntry(newest, context);
  const isEdit = [
    "event_updated",
    "shift_updated",
    "zone_updated",
    "building_updated",
    "room_updated",
  ].includes(newest.action);
  const countsPeople =
    newest.action.startsWith("assignment_") || newest.action === "member_roles_updated";
  const targets = new Set(entries.map((entry) => entry.target_id));
  // The panels save each field as it's edited, so one event, shift, zone, building, or
  // room can fill a group.
  if (isEdit && targets.size === 1) {
    return {
      ...describeAuditLogEntry(newest, context),
      details: entries.flatMap((entry) => changeLines(entry.extra_data ?? {}, context)),
    };
  }
  const summary = GROUP_SUMMARIES[newest.action as GroupedAction](
    newest.extra_data ?? {},
    isEdit || countsPeople ? targets.size : entries.length,
  );
  const failed = entries.filter((entry) => entry.extra_data?.status === "failed").length;
  return {
    summary: failed > 0 ? `${summary} (${failed} failed)` : summary,
    details: entries.map((entry) => groupLine(entry, context)),
  };
}

/** Describes a row from `groupAuditLogEntries`, listing each entry of a group in `details`. */
export function describeAuditLogRow(
  entries: AuditLogEntry[],
  context: AuditLogContext,
): AuditLogDescription {
  const description = describeEntries(entries, context);
  const hint = entries
    .filter((entry) => entry.action.startsWith("shift_"))
    .map((entry) => shiftZoneHint(entry.extra_data ?? {}, context))
    .find(Boolean);
  if (!hint) return description;
  return { ...description, details: [...(description.details ?? []), hint] };
}
