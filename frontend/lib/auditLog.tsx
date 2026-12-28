import { Fragment, type ReactNode } from "react";
import {
  BadgeList,
  type ChangeRow,
  ChangeTable,
  DataTable,
  DiffBadges,
  EventLabel,
  FactTable,
  NumberedOrder,
  PeopleList,
  PersonLabel,
  Sections,
  SideBySide,
  ValueBadge,
} from "@/components/tournament/settings/AuditLogParts";
import { EmailStatusBadge } from "@/components/tournament/settings/EmailStatusBadge";
import { Badge } from "@/components/ui/Badge";
import { FormattedText } from "@/components/ui/FormattedText";
import {
  type AuditLogEntry,
  type MembershipField,
  PERMISSION_INFO,
  type Permission,
  type TournamentEmail,
} from "@/lib/api";
import { assignmentMove, assignmentTable, describeAssignment } from "@/lib/auditLogAssignments";
import {
  type AuditLogContext,
  changeRows,
  eventOf,
  shiftTimes,
  shiftZoneHint,
} from "@/lib/auditLogChanges";
import { formStatusChange, questionRows } from "@/lib/auditLogForms";
import type { GroupedAction } from "@/lib/auditLogGroups";
import { externalRoleLabel, externalSystemFor } from "@/lib/exports/externalSystems";
import { personName } from "@/lib/personDisplay";
import { deviceTimeZone, formatTime } from "@/lib/timeFormat";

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
  tournament_request_created: "Request sent to NEXUS",
  tournament_request_declined: "Request declined",
  email_limit_updated: "Email limit changed",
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
  form_response_submitted: "Form filled out",
  form_response_updated: "Response edited",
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
  /** What was done, as the rest of a sentence that starts with the actor's name. */
  summary: ReactNode;
  /** Shown once the row is opened. */
  details?: ReactNode;
  /** True when the summary is a whole sentence: the logged actor didn't do it (e.g. the hourly auto-archive job), or several people did. */
  hideActor?: boolean;
}

function fmtDuration(hours: number): string {
  const [count, unit] = hours % 24 === 0 ? [hours / 24, "day"] : [hours, "hour"];
  return `${count} ${unit}${count === 1 ? "" : "s"}`;
}

/** An invite's code in its real case, which Badge would otherwise uppercase. */
export function CodeBadge({ code }: { code: string }) {
  return (
    <Badge variant="default" className="font-mono" style={{ textTransform: "none" }}>
      {code}
    </Badge>
  );
}

type RoleTier = string[];

function permissionLabel(permission: string): string {
  return PERMISSION_INFO[permission as Permission]?.label ?? permission;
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

type Extra = Record<string, unknown>;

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

const DISCORD_SETTING_LABELS: Record<string, string> = {
  merge_divisions: "Division merge",
  category_grouping: "Categories by",
};

type RawChange = { field: string; old?: unknown; new?: unknown };

function rawValue(value: unknown): string | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "boolean") return value ? "On" : "Off";
  return String(value);
}

/** Rows for `changes` whose values need no formatting of their own. */
function rawRows(e: Extra, labels: Record<string, string>): ChangeRow[] {
  return ((e.changes as RawChange[] | undefined) ?? []).map((c) => ({
    label: labels[c.field] ?? c.field,
    old: rawValue(c.old),
    new: rawValue(c.new),
  }));
}

function Name({ children }: { children: ReactNode }) {
  return <strong>{children}</strong>;
}

function onTrack(e: Extra, { isSimple }: AuditLogContext): ReactNode {
  return isSimple || !e.track ? null : ` on ${e.track as string}`;
}

function eventLabel(e: Extra): ReactNode {
  return <EventLabel name={e.name as string | null} division={e.division as string | null} />;
}

function roomLabel(e: Extra): ReactNode {
  return (
    <>
      <Name>{e.name as string}</Name> in <Name>{e.building as string}</Name>
    </>
  );
}

function formName(e: Extra): ReactNode {
  return <Name>{e.form_name as string}</Name>;
}

/** The person an entry names, or `fallback` for entries logged before they recorded who it was. */
function personOf(e: Extra, fallback = "someone"): ReactNode {
  if (!e.name && !e.email) return fallback;
  return <PersonLabel name={e.name as string | null} email={e.email as string | null} />;
}

function people(count: number): ReactNode {
  return <Name>{count === 1 ? "1 person" : `${count} people`}</Name>;
}

function emailStatus(e: Extra): TournamentEmail["status"] {
  if (e.report === "bounce") return "bounced";
  if (e.report === "complaint") return "complained";
  return e.status as "sent" | "failed";
}

function undeliveredBadges(emails: Extra[]): ReactNode {
  return (["failed", "bounced", "complained"] as const).map((status) => {
    const count = emails.filter((email) => emailStatus(email) === status).length;
    return (
      count > 0 && (
        <Fragment key={status}>
          <EmailStatusBadge status={status} count={count} />{" "}
        </Fragment>
      )
    );
  });
}

function roleBadges(roles: string[]): ReactNode {
  return roles.length > 0 ? <BadgeList values={roles} /> : "None";
}

/** The invite's label and the roles it gave. */
function joinDetails(e: Extra): ReactNode {
  const roles = (e.roles as string[] | undefined) ?? [];
  const facts: Fact[] = [
    ...(e.label ? [["Invite", e.label as string] as Fact] : []),
    ...(roles.length > 0 ? [["Roles", roleBadges(roles)] as Fact] : []),
  ];
  return facts.length > 0 ? <FactTable facts={facts} /> : undefined;
}

type Fact = [label: string, value: ReactNode];

function discordServer(e: Extra): ReactNode {
  return <Name>{(e.guild_name as string | null) ?? (e.guild_id as string)}</Name>;
}

function orderDetails(before: string[][], after: string[][], moved: Set<string>): ReactNode {
  return (
    <SideBySide
      left={{
        heading: "Before",
        content: <NumberedOrder tiers={before} marked={moved} tone="removed" />,
      }}
      right={{
        heading: "After",
        content: <NumberedOrder tiers={after} marked={moved} tone="added" />,
      }}
    />
  );
}

/** Edits, by action: what was edited, and the entry's change rows. */
const EDITS: Record<
  string,
  { target: (e: Extra, context: AuditLogContext) => ReactNode; plural: string }
> = {
  event_updated: { target: eventLabel, plural: "events" },
  shift_updated: {
    target: (e, context) => (
      <>
        <Name>{e.label as string}</Name>
        {onTrack(e, context)}
      </>
    ),
    plural: "shifts",
  },
  zone_updated: {
    target: (e, context) => (
      <>
        <Name>{e.name as string}</Name>
        {onTrack(e, context)}
      </>
    ),
    plural: "zones",
  },
  building_updated: { target: (e) => <Name>{e.name as string}</Name>, plural: "buildings" },
  room_updated: { target: roomLabel, plural: "rooms" },
  track_updated: { target: (e) => <Name>{e.name as string}</Name>, plural: "tracks" },
};

function describeEdit(noun: string): Describer {
  return (e, entry, context) => ({
    summary: (
      <>
        edited {noun} {EDITS[entry.action].target(e, context)}
      </>
    ),
    details: <ChangeTable rows={changeRows(e, context)} />,
  });
}

type Describer = (e: Extra, entry: AuditLogEntry, context: AuditLogContext) => AuditLogDescription;

function describeShift(verb: string): Describer {
  return (e, _entry, context) => ({
    summary: (
      <>
        {verb} shift <Name>{e.label as string}</Name>
        {onTrack(e, context)}
      </>
    ),
    details: <FactTable facts={[["Time", shiftTimes(e, context)]]} />,
  });
}

function describeZone(verb: string): Describer {
  return (e, _entry, context) => ({
    summary: (
      <>
        {verb} zone <Name>{e.name as string}</Name>
        {onTrack(e, context)}
      </>
    ),
  });
}

function roleChange(e: Extra): { added: string[]; removed: string[] } {
  return { added: e.added as string[], removed: e.removed as string[] };
}

function roleScope(e: Extra): string {
  return (e.track as string | null) ?? "Whole tournament";
}

// One renderer per action, working off the extra_data shapes in
// backend/docs/audit-log-conventions.md. extra_data is untyped JSON, so each casts what it reads.
//
// Rank numbers are internal spacing (10/20/30, rebalanced on every reorder) and never shown.
const DESCRIBERS: Record<string, Describer> = {
  role_created: (e, entry) => {
    const permissions = entry.role?.permissions ?? (e.permissions as string[] | undefined) ?? [];
    return {
      summary: (
        <>
          created role <ValueBadge>{entry.role?.label ?? (e.label as string)}</ValueBadge>
        </>
      ),
      details:
        permissions.length > 0 ? (
          <FactTable facts={[["Permissions", roleBadges(permissions.map(permissionLabel))]]} />
        ) : undefined,
    };
  },

  role_updated: (e, entry) => {
    if (e.bulk_reorder) {
      const { before, after } = normalizeBulkReorder(e.bulk_reorder as BulkReorderExtra);
      // Empty when a save only renumbered ranks.
      const moverIds = findMovers(before, after);
      const moved = after.filter((r) => moverIds.has(r.role_id)).map((r) => r.label);
      return {
        summary:
          moved.length > 0 ? (
            <>
              moved{" "}
              {moved.map((label, i) => (
                <Fragment key={label}>
                  {i > 0 && " "}
                  <ValueBadge>{label}</ValueBadge>
                </Fragment>
              ))}{" "}
              in the role order
            </>
          ) : (
            "reordered the roles"
          ),
        details: orderDetails(orderedTiers(before), orderedTiers(after), new Set(moved)),
      };
    }
    const changes =
      (e.changes as (RawChange & { added?: string[]; removed?: string[] })[] | undefined) ?? [];
    // entry.role is looked up live, so it's null once the role is deleted; a rename still names it.
    const label =
      entry.role?.label ?? (changes.find((c) => c.field === "label")?.new as string | undefined);
    const rows = changes.map((c): ChangeRow => {
      if (c.field === "permissions") {
        return {
          label: "Permissions",
          added: (c.added ?? []).map(permissionLabel),
          removed: (c.removed ?? []).map(permissionLabel),
        };
      }
      if (c.field === "rank") return { label: "Position", note: "Changed" };
      const system = externalSystemFor(c.field);
      if (system) {
        const value = (stored: unknown) =>
          stored ? externalRoleLabel(system.field, stored as string) : null;
        return { label: `${system.label} role`, old: value(c.old), new: value(c.new) };
      }
      return {
        label: c.field === "label" ? "Name" : c.field,
        old: rawValue(c.old),
        new: rawValue(c.new),
      };
    });
    return {
      summary: label ? (
        <>
          edited role <ValueBadge>{label}</ValueBadge>
        </>
      ) : (
        "edited a role"
      ),
      details: <ChangeTable rows={rows} />,
    };
  },

  role_deleted: (e) => {
    const affected = e.members_affected as number;
    return {
      summary: (
        <>
          deleted role <ValueBadge>{e.label as string}</ValueBadge>
          {affected > 0 && ` held by ${affected} ${affected === 1 ? "member" : "members"}`}
        </>
      ),
    };
  },

  join_code_created: (e) => {
    const hours = e.expires_in_hours as number | null;
    const roles = (e.roles as string[] | undefined) ?? [];
    return {
      summary: (
        <>
          created invite <CodeBadge code={e.code as string} />
        </>
      ),
      details: (
        <FactTable
          facts={[
            ...(e.label ? [["Label", e.label as string] as Fact] : []),
            ["Expires", hours === null ? "Never" : `After ${fmtDuration(hours)}`],
            ["Roles", roleBadges(roles)],
          ]}
        />
      ),
    };
  },

  join_code_updated: (e) => {
    const changes = e.changes as
      | {
          label?: { old: string | null; new: string | null };
          roles?: { old: string[]; new: string[] };
        }
      | undefined;
    const { label, roles } = changes ?? {};
    const rows: ChangeRow[] = [
      ...(label ? [{ label: "Label", old: label.old, new: label.new }] : []),
      ...(roles
        ? [
            {
              label: "Roles",
              added: roles.new.filter((role) => !roles.old.includes(role)),
              removed: roles.old.filter((role) => !roles.new.includes(role)),
            },
          ]
        : []),
      ...(typeof e.add_hours === "number"
        ? [{ label: "Expires", note: `${fmtDuration(e.add_hours)} later` }]
        : []),
    ];
    return {
      summary: "edited an invite",
      details: rows.length > 0 ? <ChangeTable rows={rows} /> : undefined,
    };
  },

  join_code_deactivated: (e) => ({
    summary: (
      <>
        deactivated invite <CodeBadge code={e.code as string} />
      </>
    ),
  }),

  invite_email_sent: (e) => {
    const recipients = (e.recipients as Extra[] | undefined) ?? [];
    // Older entries have no batch_size: they list every address of their request.
    const total = typeof e.batch_size === "number" ? e.batch_size : recipients.length;
    const code = <CodeBadge code={e.join_code as string} />;
    if (total === 1 && recipients.length === 1) {
      return {
        summary: (
          <>
            emailed invite {code} to {personOf(recipients[0])}{" "}
            <EmailStatusBadge status={emailStatus(recipients[0])} />
          </>
        ),
      };
    }
    return {
      summary: (
        <>
          emailed invite {code} to{" "}
          {recipients.length < total ? (
            <>
              <Name>
                {recipients.length} of {total} people
              </Name>{" "}
              so far
            </>
          ) : (
            people(total)
          )}{" "}
          {undeliveredBadges(recipients)}
        </>
      ),
      details: emailTable(recipients),
    };
  },

  tournament_updated: (e, _entry, context) => ({
    summary: "edited the tournament's details",
    details: <ChangeTable rows={changeRows(e, context)} />,
  }),

  tournament_verified: (e) => ({
    summary: `marked the tournament ${e.is_verified ? "verified" : "unverified"}`,
  }),

  tournament_request_created: (e) => ({
    summary:
      e.kind === "verification"
        ? "asked NEXUS to verify the tournament"
        : `asked NEXUS for ${(e.requested_limit as number).toLocaleString("en-US")} emails every 24 hours`,
    details: (
      <FactTable
        facts={[["Note", <FormattedText key="note" markdown={e.note as string} variant="rich" />]]}
      />
    ),
  }),

  tournament_request_declined: (e) => ({
    summary: `declined the request ${
      e.kind === "verification" ? "to verify the tournament" : "for more email"
    }`,
    details: (
      <FactTable
        facts={[
          ["Reason", <FormattedText key="reason" markdown={e.reason as string} variant="rich" />],
        ]}
      />
    ),
  }),

  email_limit_updated: (e) => ({
    summary: `changed the email limit from ${(e.old as number).toLocaleString("en-US")} to ${(e.new as number).toLocaleString("en-US")} every 24 hours`,
  }),

  tournament_archived: (e) =>
    e.auto_archived
      ? { summary: "The tournament was archived automatically after it ended", hideActor: true }
      : { summary: "archived the tournament" },

  tournament_unarchived: () => ({ summary: "unarchived the tournament" }),

  ownership_transferred: (e) => ({
    summary: (
      <>
        transferred ownership from {personOf(e.old as Extra)} to {personOf(e.new as Extra)}
      </>
    ),
  }),

  track_created: (e) => ({
    summary: (
      <>
        added track <Name>{e.name as string}</Name>
      </>
    ),
  }),

  track_updated: describeEdit("track"),

  track_delete_pending: (e) => {
    const blockers = e.blocked_by as string[];
    const track = <Name>{e.name as string}</Name>;
    if (blockers.length === 0) return { summary: <>deleted track {track}</> };
    return {
      summary: <>asked to delete track {track}, which is still in use</>,
      details: <FactTable facts={[["Used by", <BadgeList key="used" values={blockers} />]]} />,
    };
  },

  track_delete_cancelled: (e) => ({
    summary: (
      <>
        restored track <Name>{e.name as string}</Name>, which was waiting to be deleted
      </>
    ),
  }),

  track_purged: (e) => ({
    summary: (
      <>
        deleted track <Name>{e.name as string}</Name>, now that nothing uses it
      </>
    ),
  }),

  event_created: (e) => ({
    summary: (
      <>
        added event {eventLabel(e)}
        {e.source === "season" && " from the season's events"}
      </>
    ),
  }),
  event_updated: describeEdit("event"),
  event_deleted: (e) => ({ summary: <>deleted event {eventLabel(e)}</> }),

  shift_created: describeShift("added"),
  shift_updated: describeEdit("shift"),
  shift_deleted: describeShift("deleted"),

  zone_created: describeZone("added"),
  zone_updated: describeEdit("zone"),
  zone_deleted: describeZone("deleted"),

  assignment_created: (e, _entry, context) => describeAssignment(e, context),
  assignment_updated: (e, _entry, context) => describeAssignment(e, context),
  assignment_deleted: (e, _entry, context) => describeAssignment(e, context),

  building_created: (e, _entry, { isSimple }) => ({
    summary: (
      <>
        added building <Name>{e.name as string}</Name>
      </>
    ),
    details: isSimple ? undefined : (
      <FactTable facts={[["Tracks", <BadgeList key="tracks" values={e.tracks as string[]} />]]} />
    ),
  }),
  building_updated: describeEdit("building"),
  building_deleted: (e) => {
    const [rooms, cleared] = [e.rooms as number, e.locations_cleared as number];
    return {
      summary: (
        <>
          deleted building <Name>{e.name as string}</Name>
          {rooms > 0 && ` with its ${rooms} ${rooms === 1 ? "room" : "rooms"}`}
        </>
      ),
      details:
        cleared > 0 ? <FactTable facts={[["Event locations cleared", cleared]]} /> : undefined,
    };
  },

  room_created: (e) => ({ summary: <>added room {roomLabel(e)}</> }),
  room_updated: describeEdit("room"),
  room_deleted: (e) => ({ summary: <>deleted room {roomLabel(e)}</> }),

  form_created: (e) => ({
    summary: (
      <>
        created {e.kind === "import" ? "import form" : "form"} {formName(e)}
      </>
    ),
  }),

  form_updated: (e, _entry, context) => {
    const status = formStatusChange(e);
    return {
      summary: (
        <>
          {status ?? "edited"} form {formName(e)}
        </>
      ),
      details: status ? undefined : <ChangeTable rows={changeRows(e, context)} />,
    };
  },

  form_questions_updated: (e) => ({
    summary: <>edited the questions of {formName(e)}</>,
    details: <ChangeTable rows={questionRows(e)} />,
  }),

  form_question_deleted: (e) => {
    const answers = e.answers as number;
    return {
      summary: (
        <>
          permanently deleted a question from {formName(e)}
          {answers > 0 && ` with its ${answers} ${answers === 1 ? "answer" : "answers"}`}
        </>
      ),
      details: (
        <FactTable
          facts={[
            [
              "Question",
              <ValueBadge key="question" tone="removed">
                {e.question as string}
              </ValueBadge>,
            ],
          ]}
        />
      ),
    };
  },

  form_deleted: (e) => ({ summary: <>deleted form {formName(e)}</> }),

  form_response_submitted: (e) => ({ summary: <>filled out {formName(e)}</> }),

  form_response_updated: (e) => ({
    summary: <>edited their response to {formName(e)}</>,
    details: (
      <ChangeTable
        rows={(e.changes as { question: string; old: string | null; new: string | null }[]).map(
          (change) => ({ label: change.question, old: change.old, new: change.new }),
        )}
      />
    ),
  }),

  form_response_deleted: (e) => ({
    summary: (
      <>
        deleted the response of {personOf({ name: e.respondent_name })} to {formName(e)}
      </>
    ),
  }),

  onboarding_form_added: (e) => ({ summary: <>added {formName(e)} to onboarding</> }),
  onboarding_form_removed: (e) => ({ summary: <>removed {formName(e)} from onboarding</> }),
  onboarding_reordered: (e) => {
    const [before, after] = [e.before as string[], e.after as string[]];
    return {
      summary: "reordered the onboarding forms",
      details: orderDetails(
        before.map((name) => [name]),
        after.map((name) => [name]),
        new Set(after.filter((name, i) => before[i] !== name)),
      ),
    };
  },

  discord_server_linked: (e) => ({
    summary: (
      <>
        {e.readded ? "added lobot back to" : "linked"} Discord server {discordServer(e)}{" "}
        {e.readded ? "for" : "to"} <Name>{e.track_name as string}</Name>
      </>
    ),
  }),
  discord_server_unlinked: (e) => ({
    summary: (
      <>
        unlinked Discord server {discordServer(e)} from <Name>{e.track_name as string}</Name>
      </>
    ),
  }),
  discord_settings_updated: (e) => ({
    summary: (
      <>
        edited the Discord settings of <Name>{e.track_name as string}</Name>
      </>
    ),
    details: <ChangeTable rows={rawRows(e, DISCORD_SETTING_LABELS)} />,
  }),

  form_imported: (e) => {
    const invited = (e.invited_user_ids as number[]).length;
    const emailed = (e.emailed as string[]).length;
    return {
      summary: (
        <>
          imported{" "}
          <Name>
            {e.imported as number} of {e.rows as number} rows
          </Name>{" "}
          into {formName(e)}
        </>
      ),
      details: (
        <FactTable
          facts={[
            ["New accounts", invited],
            ["People emailed", emailed],
          ]}
        />
      ),
    };
  },

  account_created: (e) => ({
    summary: (
      <>
        created an account for {personOf(e)} by importing {formName(e)}
      </>
    ),
  }),

  member_joined: (e) => ({
    summary: (
      <>
        joined with invite <CodeBadge code={e.join_code as string} />
      </>
    ),
    details: joinDetails(e),
  }),

  member_added: (e) => ({
    summary: (
      <>
        added {personOf(e)}
        {(e.guest || e.source === "manual") && " as a guest"}
        {e.source === "import" && <> by importing {formName(e)}</>}
      </>
    ),
  }),

  member_removed: (e) => ({ summary: <>removed {personOf(e)} from the tournament</> }),
  member_left: () => ({ summary: "left the tournament" }),

  membership_accepted: (e) => ({
    summary: (
      <>
        accepted the invitation to join
        {e.join_code ? (
          <>
            {" "}
            using invite <CodeBadge code={e.join_code as string} />
          </>
        ) : null}
      </>
    ),
    details: joinDetails(e),
  }),

  membership_declined: () => ({ summary: "declined the invitation to join" }),

  member_details_updated: (e) => ({
    summary: <>edited the details entered for {personOf(e, "a guest")}</>,
    details: <ChangeTable rows={rawRows(e, PERSON_FIELD_LABELS)} />,
  }),

  member_switched: (e) => ({
    summary:
      e.to === "guest" ? (
        <>made {personOf(e, "a member")} a guest</>
      ) : (
        <>asked {personOf(e, "a guest")} to make an account and accept</>
      ),
  }),

  member_roles_updated: (e, _entry, { isSimple }) => ({
    summary: <>changed the roles of {personOf(e)}</>,
    details: (
      <FactTable
        facts={[
          ["Roles", <DiffBadges key="roles" {...roleChange(e)} />],
          ...(isSimple ? [] : [["For", roleScope(e)] as Fact]),
        ]}
      />
    ),
  }),

  member_invite_sent: (e) => ({
    summary: (
      <>
        emailed {personOf(e)}{" "}
        {e.kind === "sign_up"
          ? "to sign up"
          : e.kind === "sign_in"
            ? "to sign in"
            : "an invitation"}
        {emailReason(e)} <EmailStatusBadge status={emailStatus(e)} />
      </>
    ),
  }),

  data_exported: (e) => {
    const fields = (e.fields as MembershipField[]).map((f) => EXPORT_FIELD_LABELS[f] ?? f);
    const columns = e.columns as string[] | undefined;
    const fileType = EXPORT_FILE_TYPES[e.output as string];
    return {
      summary: (
        <>
          {fileType ? "downloaded" : "copied"} <Name>{e.preset as string}</Name>
          {fileType && ` as ${fileType}`}
        </>
      ),
      details: (
        <FactTable
          facts={[
            ...(e.track ? [["Track", e.track as string] as Fact] : []),
            ...(e.role ? [["Role", e.role as string] as Fact] : []),
            ...(e.division ? [["Division", e.division as string] as Fact] : []),
            [
              columns ? "Columns" : "Includes",
              <BadgeList key="columns" values={columns ?? fields} />,
            ],
          ]}
        />
      ),
    };
  },
};

function emailReason(e: Extra): ReactNode {
  if (e.source === "import") return <> after importing {formName(e)}</>;
  return e.source === "switch" && " after switching them from a guest";
}

function emailTable(recipients: Extra[]): ReactNode {
  return (
    <DataTable
      headers={["Recipient", "Status"]}
      rows={recipients.map((r) => [
        personOf(r),
        <EmailStatusBadge key="status" status={emailStatus(r)} />,
      ])}
    />
  );
}

/** The live name, or the one saved on the entry once the account is deleted. */
export function auditActorName(entry: AuditLogEntry): string {
  if (entry.actor.user_id === null && entry.actor_name) return entry.actor_name;
  return personName(entry.actor);
}

function describeAuditLogEntry(
  entry: AuditLogEntry,
  context: AuditLogContext,
): AuditLogDescription {
  const describe = DESCRIBERS[entry.action];
  if (!describe) return { summary: entry.action };
  return describe(entry.extra_data ?? {}, entry, context);
}

function describeEditGroup(
  entries: AuditLogEntry[],
  context: AuditLogContext,
): AuditLogDescription {
  const { target, plural } = EDITS[entries[0].action];
  const byTarget = new Map<number | null, AuditLogEntry[]>();
  for (const entry of entries) {
    byTarget.set(entry.target_id, [...(byTarget.get(entry.target_id) ?? []), entry]);
  }
  const rowsOf = (edits: AuditLogEntry[]) =>
    edits.flatMap((entry) => changeRows(entry.extra_data ?? {}, context));
  // The panels save each field as it's edited, so one event, shift, zone, building, or room can
  // fill a group.
  if (byTarget.size === 1) {
    return {
      ...describeAuditLogEntry(entries[0], context),
      details: <ChangeTable rows={rowsOf(entries)} />,
    };
  }
  return {
    summary: (
      <>
        edited{" "}
        <Name>
          {byTarget.size} {plural}
        </Name>
      </>
    ),
    details: (
      <Sections
        sections={[...byTarget.values()].map((edits) => ({
          heading: target(edits[0].extra_data ?? {}, context),
          content: <ChangeTable rows={rowsOf(edits)} />,
        }))}
      />
    ),
  };
}

function describeGroup(entries: AuditLogEntry[], context: AuditLogContext): AuditLogDescription {
  const action = entries[0].action as GroupedAction;
  if (action in EDITS) return describeEditGroup(entries, context);

  const extras = entries.map((entry) => entry.extra_data ?? {});
  // Its entries share the fields GROUPED_ACTIONS lists, so any of them can speak for those.
  const [e] = extras;
  const count = entries.length;
  const members = new Set(entries.map((entry) => entry.target_id)).size;
  const things = (noun: string) => (
    <Name>
      {count} {noun}
    </Name>
  );
  const names = <BadgeList values={extras.map((extra) => extra.name as string)} />;
  const peopleList = (
    <PeopleList
      people={extras.map((extra, i) => <Fragment key={entries[i].id}>{personOf(extra)}</Fragment>)}
    />
  );

  switch (action) {
    case "account_created":
      return {
        summary: (
          <>
            created {things("accounts")} by importing {formName(e)}
          </>
        ),
        details: peopleList,
      };
    case "member_added":
      return {
        summary: (
          <>
            added {e.source === "manual" ? things("guests") : people(count)}
            {e.source === "import" && (
              <>
                {e.guest ? " as guests" : ""} by importing {formName(e)}
              </>
            )}
          </>
        ),
        details: peopleList,
      };
    case "member_removed":
      return { summary: <>removed {people(count)} from the tournament</>, details: peopleList };
    case "member_switched":
      return {
        summary:
          e.to === "guest" ? (
            <>made {things("members")} guests</>
          ) : (
            <>asked {things("guests")} to make an account and accept</>
          ),
        details: peopleList,
      };
    case "member_invite_sent":
      return {
        summary: (
          <>
            emailed {people(count)} an invitation
            {e.source === "switch" ? " after switching them from guests" : emailReason(e)}{" "}
            {undeliveredBadges(extras)}
          </>
        ),
        details: emailTable(extras),
      };
    case "member_roles_updated":
      return {
        summary: <>changed the roles of {members === 1 ? personOf(e) : people(members)}</>,
        details: (
          <DataTable
            headers={["Person", "Roles", ...(context.isSimple ? [] : ["For"])]}
            rows={extras.map((extra) => [
              personOf(extra),
              <DiffBadges key="roles" {...roleChange(extra)} />,
              ...(context.isSimple ? [] : [roleScope(extra)]),
            ])}
          />
        ),
      };

    case "assignment_created":
      return {
        summary: <>assigned {members === 1 ? personOf(e) : people(members)}</>,
        details: assignmentTable(extras, context),
      };
    case "assignment_deleted":
      return {
        summary: <>unassigned {members === 1 ? personOf(e) : people(members)}</>,
        details: assignmentTable(extras, context),
      };
    case "assignment_updated":
      return {
        summary: <>changed the assignments of {members === 1 ? personOf(e) : people(members)}</>,
        details: (
          <Sections
            sections={extras.map((extra) => ({
              heading: personOf(extra),
              content: assignmentMove(extra, context),
            }))}
          />
        ),
      };

    case "event_created":
    case "event_deleted":
      return {
        summary: (
          <>
            {action === "event_created" ? "added" : "deleted"} {things("events")}
            {e.source === "season" && " from the season's events"}
          </>
        ),
        details: <BadgeList values={extras.map(eventOf)} />,
      };
    case "shift_created":
    case "shift_deleted":
      return {
        summary: (
          <>
            {action === "shift_created" ? "added" : "deleted"} {things("shifts")}
          </>
        ),
        details: (
          <DataTable
            headers={["Shift", ...(context.isSimple ? [] : ["Track"]), "Time"]}
            rows={extras.map((extra) => [
              <Name key="shift">{extra.label as string}</Name>,
              ...(context.isSimple ? [] : [extra.track as string]),
              shiftTimes(extra, context),
            ])}
          />
        ),
      };
    case "zone_created":
    case "zone_deleted":
      return {
        summary: (
          <>
            {action === "zone_created" ? "added" : "deleted"} {things("zones")}
          </>
        ),
        details: (
          <BadgeList
            values={extras.map((extra) =>
              context.isSimple
                ? (extra.name as string)
                : `${extra.name as string} (${extra.track as string})`,
            )}
          />
        ),
      };
    case "building_created":
    case "building_deleted":
      return {
        summary: (
          <>
            {action === "building_created" ? "added" : "deleted"} {things("buildings")}
          </>
        ),
        details: names,
      };
    case "room_created":
    case "room_deleted":
      return {
        summary: (
          <>
            {action === "room_created" ? "added" : "deleted"} {things("rooms")}{" "}
            {action === "room_created" ? "to" : "from"} <Name>{e.building as string}</Name>
          </>
        ),
        details: names,
      };

    case "form_updated":
      return {
        summary: <>edited form {formName(e)}</>,
        details: <ChangeTable rows={extras.flatMap((extra) => changeRows(extra, context))} />,
      };
    case "form_questions_updated":
      return {
        summary: (
          <>
            edited the questions of {formName(e)} <Name>{count} times</Name>
          </>
        ),
        details: <ChangeTable rows={extras.flatMap(questionRows)} />,
      };
    case "form_response_submitted":
      return {
        summary: (
          <>
            {people(members)} filled out {formName(e)}
          </>
        ),
        details: (
          <DataTable
            headers={["Person", "Time"]}
            rows={entries.map((entry) => [
              <PersonLabel key="person" name={auditActorName(entry)} email={entry.actor_email} />,
              formatTime(entry.created_at, deviceTimeZone()),
            ])}
          />
        ),
        hideActor: true,
      };
    case "onboarding_form_added":
    case "onboarding_form_removed":
      return {
        summary: (
          <>
            {action === "onboarding_form_added" ? "added" : "removed"} {things("forms")}{" "}
            {action === "onboarding_form_added" ? "to" : "from"} onboarding
          </>
        ),
        details: <BadgeList values={extras.map((extra) => extra.form_name as string)} />,
      };
    default:
      return describeAuditLogEntry(entries[0], context);
  }
}

/** Describes a row from `groupAuditLogEntries`: one entry, or several alike. */
export function describeAuditLogRow(
  entries: AuditLogEntry[],
  context: AuditLogContext,
): AuditLogDescription {
  const description =
    entries.length === 1
      ? describeAuditLogEntry(entries[0], context)
      : describeGroup(entries, context);
  const hint = entries
    .filter((entry) => entry.action.startsWith("shift_"))
    .map((entry) => shiftZoneHint(entry.extra_data ?? {}, context))
    .find(Boolean);
  if (!hint) return description;
  return {
    ...description,
    details: (
      <>
        {description.details}
        <p style={{ marginTop: "8px", color: "var(--color-text-tertiary)" }}>{hint}</p>
      </>
    ),
  };
}
