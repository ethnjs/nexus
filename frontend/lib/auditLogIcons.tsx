import type { ComponentType } from "react";
import {
  IconArchive,
  IconBan,
  IconCheck,
  IconDiscord,
  IconEdit,
  IconExport,
  IconForms,
  IconKey,
  IconMail,
  IconMinus,
  IconPlus,
  IconRestore,
  IconSort,
  IconSwap,
  IconTrash,
  IconUpload,
  IconUserShield,
} from "@/components/ui/Icons";
import type { AuditLogEntry } from "@/lib/api";

type Icon = ComponentType<{ size?: number }>;
export type AuditLogTone = "added" | "removed" | "neutral";

const ICONS: Record<string, [Icon, AuditLogTone]> = {
  join_code_deactivated: [IconBan, "removed"],
  invite_email_sent: [IconMail, "neutral"],
  member_invite_sent: [IconMail, "neutral"],
  tournament_verified: [IconCheck, "neutral"],
  tournament_request_created: [IconMail, "neutral"],
  tournament_request_declined: [IconBan, "removed"],
  email_limit_updated: [IconEdit, "neutral"],
  tournament_archived: [IconArchive, "neutral"],
  tournament_unarchived: [IconRestore, "neutral"],
  ownership_transferred: [IconKey, "neutral"],
  track_delete_pending: [IconTrash, "removed"],
  track_delete_cancelled: [IconRestore, "neutral"],
  track_purged: [IconTrash, "removed"],
  assignment_updated: [IconSwap, "neutral"],
  assignment_deleted: [IconMinus, "removed"],
  onboarding_form_removed: [IconMinus, "removed"],
  onboarding_reordered: [IconSort, "neutral"],
  discord_server_linked: [IconDiscord, "added"],
  discord_server_unlinked: [IconDiscord, "removed"],
  discord_settings_updated: [IconDiscord, "neutral"],
  form_response_submitted: [IconForms, "added"],
  form_imported: [IconUpload, "added"],
  member_joined: [IconPlus, "added"],
  member_removed: [IconMinus, "removed"],
  member_left: [IconMinus, "removed"],
  membership_accepted: [IconCheck, "added"],
  membership_declined: [IconBan, "removed"],
  member_switched: [IconSwap, "neutral"],
  member_roles_updated: [IconUserShield, "neutral"],
  data_exported: [IconExport, "neutral"],
};

export function auditLogIcon(entry: AuditLogEntry): [Icon, AuditLogTone] {
  if (entry.extra_data?.bulk_reorder) return [IconSort, "neutral"];
  const icon = ICONS[entry.action];
  if (icon) return icon;
  if (/_(created|added)$/.test(entry.action)) return [IconPlus, "added"];
  if (entry.action.endsWith("_deleted")) return [IconTrash, "removed"];
  return [IconEdit, "neutral"];
}
