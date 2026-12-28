// Both match app/core/tournament/email_quota.py.
export const DEFAULT_EMAIL_LIMIT = 500;
export const MAX_EMAIL_LIMIT = 50_000;

/** Why a tournament can't have this email limit, if it can't. */
export function emailLimitError(limit: number, min = 1): string | undefined {
  if (limit >= min && limit <= MAX_EMAIL_LIMIT) return undefined;
  return `Enter a number from ${min.toLocaleString()} to ${MAX_EMAIL_LIMIT.toLocaleString()}.`;
}

export function emailUsageColor(used: number, limit: number): string {
  const share = used / limit;
  if (share >= 1) return "var(--color-danger)";
  return share >= 0.8 ? "var(--color-warning)" : "var(--color-accent)";
}
