import {
  EMAIL_STATUSES,
  emailStatusLabel,
} from "@/components/tournament/settings/EmailStatusBadge";
import type { AdminEmail, AdminTournament, AdminUserListItem, BlockedEmail } from "@/lib/api";
import { dateField } from "@/lib/auditLogFilters";
import type { FilterField } from "@/lib/filters/model";
import { groupNearby } from "@/lib/logGroups";
import { userName } from "@/lib/personDisplay";
import { tournamentDisplayName } from "@/lib/tournamentDisplay";

// Keyed by the backend's EmailKind (app/services/email_service.py).
const KIND_LABELS: Record<string, string> = {
  announcement: "Announcement",
  tournament_invite: "Invite",
  member_invitation: "Member invite",
  tournament_request: "Tournament request",
  tournament_request_decision: "Tournament request decision",
  tournament_verified: "Tournament verified",
  sign_in_code: "Sign-in code",
  sign_up_code: "Sign-up code",
  google_sign_up_code: "Google sign-in code",
  step_up_code: "Confirmation code",
  add_email_code: "Code to verify an email",
  invitation_code: "Code to add an invited email",
  password_reset: "Password reset",
  password_changed: "Password changed",
  password_set: "Password added",
  email_added: "Email added",
  email_removed: "Email removed",
  primary_email_changed: "Primary email changed",
  google_address_changed: "Google email changed",
  google_connected: "Google connected",
  google_disconnected: "Google disconnected",
  discord_connected: "Discord connected",
  discord_disconnected: "Discord disconnected",
};

/** What an email was, or its subject when it's from before that was recorded. */
export function emailKindLabel(email: AdminEmail): string {
  if (email.kind === null) return email.subject;
  return KIND_LABELS[email.kind] ?? email.kind;
}

/** Splits emails into rows, with an announcement or a tournament's mass email as one. Account
 *  emails stay apart: several people signing in at once aren't one send. */
export function groupAdminEmails(emails: AdminEmail[]): AdminEmail[][] {
  return groupNearby(emails, (email) =>
    email.tournament_id === null && email.announcement_id === null
      ? null
      : JSON.stringify([
          email.kind,
          email.announcement_id,
          email.tournament_id,
          email.sender_id,
          email.join_code,
          email.form_id,
        ]),
  );
}

/** The Sent tab's filter fields. Keys are the backend's ADMIN_EMAIL_FILTER_KEYS. */
export function adminEmailFilterFields(
  users: AdminUserListItem[],
  tournaments: AdminTournament[],
): FilterField[] {
  return [
    {
      key: "status",
      label: "Status",
      ops: ["any_of", "none_of"],
      control: "buttons",
      options: [...EMAIL_STATUSES, "skipped" as const].map((status) => ({
        value: status,
        label: emailStatusLabel(status),
      })),
    },
    {
      key: "kind",
      label: "Email",
      ops: ["any_of", "none_of"],
      control: "chips",
      searchable: true,
      options: Object.entries(KIND_LABELS).map(([value, label]) => ({ value, label })),
    },
    {
      key: "tournament",
      label: "Tournament",
      ops: ["any_of", "none_of"],
      control: "chips",
      searchable: true,
      options: tournaments.map((tournament) => ({
        value: String(tournament.id),
        label: tournamentDisplayName(tournament),
      })),
    },
    {
      key: "person",
      label: "Sent by",
      ops: ["any_of", "none_of"],
      control: "chips",
      searchable: true,
      options: users.map((user) => ({ value: String(user.id), label: userName(user) })),
    },
    dateField("Date"),
  ];
}

// SES's bounce subtypes and complaint feedback types.
const BLOCKED_DETAILS: Record<string, string> = {
  General: "The mail server refused it",
  NoEmail: "The mailbox doesn't exist",
  Suppressed: "It bounced for other Amazon SES senders",
  OnAccountSuppressionList: "It was already on the Amazon SES block list",
  abuse: "Reported as spam",
  "auth-failure": "Failed an authentication check",
  fraud: "Reported as fraud",
  virus: "Reported as containing a virus",
};

/** Why an address is blocked, in words where SES's own value has them. */
export function blockedEmailDetail({ reason, detail }: BlockedEmail): string {
  if (detail && detail in BLOCKED_DETAILS) return BLOCKED_DETAILS[detail];
  return detail ?? (reason === "bounce" ? "No reason given" : "Reported as spam");
}
