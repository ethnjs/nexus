import type { EmailLabel } from "@/lib/api";

export const EMAIL_LABELS: { value: EmailLabel; label: string }[] = [
  { value: "school", label: "School" },
  { value: "work", label: "Work" },
  { value: "personal", label: "Personal" },
];

// Mirrors clear_label in backend/app/core/user_emails.py, which leaves other domains blank.
const SCHOOL_DOMAIN = /\.edu$|(^|\.)k12\.[a-z]{2}\.us$/;
const PERSONAL_DOMAINS = new Set([
  "aol.com",
  "gmail.com",
  "googlemail.com",
  "hotmail.com",
  "icloud.com",
  "live.com",
  "mac.com",
  "me.com",
  "msn.com",
  "outlook.com",
  "proton.me",
  "protonmail.com",
  "yahoo.com",
]);

/** The label to preselect for a complete address. */
export function suggestEmailLabel(email: string): EmailLabel {
  const domain = email.trim().toLowerCase().split("@").pop() ?? "";
  if (SCHOOL_DOMAIN.test(domain)) return "school";
  return PERSONAL_DOMAINS.has(domain) ? "personal" : "work";
}
