import type { MembershipFull, MembershipSource } from "@/lib/api";

export const SOURCE_LABELS: Record<MembershipSource, string> = {
  join_code: "Invite",
  public: "Public",
  manual: "Manual",
  import: "Import",
};

/** Whether a member's name, any of their emails, or Discord username contains `search`, ignoring case. */
export function matchesMemberSearch(member: Pick<MembershipFull, "user">, search: string): boolean {
  const q = search.trim().toLowerCase();
  if (!q) return true;
  const { first_name, last_name, email, emails, discord_username } = member.user;
  return [
    `${first_name ?? ""} ${last_name ?? ""}`,
    email,
    ...emails.map((e) => e.email),
    discord_username,
  ].some((text) => (text ?? "").toLowerCase().includes(q));
}
