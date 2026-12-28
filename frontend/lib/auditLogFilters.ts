import {
  EMAIL_STATUSES,
  emailStatusLabel,
} from "@/components/tournament/settings/EmailStatusBadge";
import type {
  AuditLogActor,
  FilterCondition,
  FilterGroup,
  FilterOptionItem,
  TournamentEmail,
} from "@/lib/api";
import { ACTION_LABELS } from "@/lib/auditLog";
import { type FilterField, isGroup } from "@/lib/filters/model";
import { personName } from "@/lib/personDisplay";

/** Every action, by what it was about. */
const ACTION_GROUPS: [group: string, actions: string[]][] = [
  [
    "Members",
    [
      "member_joined",
      "member_added",
      "member_removed",
      "member_left",
      "membership_accepted",
      "membership_declined",
      "member_details_updated",
      "member_switched",
      "member_roles_updated",
      "account_created",
    ],
  ],
  ["Assignments", ["assignment_created", "assignment_updated", "assignment_deleted"]],
  [
    "Invites and emails",
    [
      "join_code_created",
      "join_code_updated",
      "join_code_deactivated",
      "invite_email_sent",
      "member_invite_sent",
    ],
  ],
  [
    "Forms and onboarding",
    [
      "form_created",
      "form_updated",
      "form_questions_updated",
      "form_question_deleted",
      "form_deleted",
      "form_response_submitted",
      "form_response_updated",
      "form_response_deleted",
      "form_imported",
      "onboarding_form_added",
      "onboarding_form_removed",
      "onboarding_reordered",
    ],
  ],
  ["Events", ["event_created", "event_updated", "event_deleted"]],
  ["Shifts", ["shift_created", "shift_updated", "shift_deleted"]],
  [
    "Tracks",
    [
      "track_created",
      "track_updated",
      "track_delete_pending",
      "track_delete_cancelled",
      "track_purged",
    ],
  ],
  ["Zones", ["zone_created", "zone_updated", "zone_deleted"]],
  [
    "Buildings and rooms",
    [
      "building_created",
      "building_updated",
      "building_deleted",
      "room_created",
      "room_updated",
      "room_deleted",
    ],
  ],
  ["Roles", ["role_created", "role_updated", "role_deleted"]],
  [
    "Tournament",
    [
      "tournament_updated",
      "tournament_verified",
      "tournament_request_created",
      "tournament_request_declined",
      "email_limit_updated",
      "tournament_archived",
      "tournament_unarchived",
      "ownership_transferred",
    ],
  ],
  ["Discord", ["discord_server_linked", "discord_server_unlinked", "discord_settings_updated"]],
  ["Exports", ["data_exported"]],
];

// An option standing for every action of a group; expandActionGroups swaps it for them.
const GROUP_PREFIX = "group:";

const ACTION_OPTIONS: FilterOptionItem[] = ACTION_GROUPS.flatMap(([group, actions]) => [
  ...(actions.length > 1 ? [{ value: `${GROUP_PREFIX}${group}`, label: `${group} (all)` }] : []),
  ...actions.map((action) => ({
    value: action,
    label:
      action === "form_updated"
        ? "Form edited, published, or archived"
        : (ACTION_LABELS[action] ?? action),
  })),
]);

/** The filter with each whole group of actions named one by one, as the backend reads it. */
export function expandActionGroups(filter: FilterGroup): FilterGroup {
  const expand = (condition: FilterCondition): FilterCondition => ({
    ...condition,
    values: condition.values.flatMap((value) =>
      value.startsWith(GROUP_PREFIX)
        ? (ACTION_GROUPS.find(([group]) => group === value.slice(GROUP_PREFIX.length))?.[1] ?? [])
        : [value],
    ),
  });
  return {
    ...filter,
    conditions: filter.conditions.map((item) =>
      isGroup(item) ? expandActionGroups(item) : expand(item),
    ),
  };
}

function personField(label: string, actors: AuditLogActor[]): FilterField {
  return {
    key: "person",
    label,
    ops: ["any_of", "none_of"],
    control: "chips",
    searchable: true,
    options: actors.map(({ actor }) => ({
      value: String(actor.user_id),
      label: personName(actor),
    })),
  };
}

export function dateField(label: string): FilterField {
  return { key: "date", label, kind: "date", ops: ["within_last", "after", "before"] };
}

/** The Activity tab's filter fields. Keys are the backend's ACTIVITY_FILTER_KEYS. */
export function activityFilterFields(actors: AuditLogActor[]): FilterField[] {
  return [
    {
      key: "action",
      label: "Action",
      ops: ["any_of", "none_of"],
      control: "chips",
      searchable: true,
      options: ACTION_OPTIONS,
    },
    personField("Person", actors),
    dateField("Date"),
  ];
}

const PURPOSE_OPTIONS: (FilterOptionItem & { value: TournamentEmail["purpose"] })[] = [
  { value: "join_code", label: "Invite" },
  { value: "members", label: "Member invite" },
  { value: "import", label: "Added by an import" },
  { value: "switch", label: "Guest invite" },
];

/** The Emails tab's filter fields. Keys are the backend's EMAIL_FILTER_KEYS. */
export function emailFilterFields(actors: AuditLogActor[]): FilterField[] {
  return [
    {
      key: "status",
      label: "Status",
      ops: ["any_of", "none_of"],
      control: "buttons",
      options: EMAIL_STATUSES.map((status) => ({
        value: status,
        label: emailStatusLabel(status),
      })),
    },
    {
      key: "purpose",
      label: "For",
      ops: ["any_of", "none_of"],
      control: "buttons",
      options: PURPOSE_OPTIONS,
    },
    personField("Sent by", actors),
    dateField("Date"),
  ];
}
