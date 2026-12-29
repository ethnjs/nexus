import { deviceTimeZone } from "@/lib/timeFormat";

const VIA_PROXY = !process.env.NEXT_PUBLIC_API_URL;
const API_BASE = process.env.NEXT_PUBLIC_API_URL || "/api/proxy";

type HttpMethod = "GET" | "POST" | "PATCH" | "PUT" | "DELETE";

interface RequestOptions {
  method?: HttpMethod;
  body?: unknown;
  headers?: Record<string, string>;
  /** Lets the request outlive the page — for a last write fired as the tab
   *  closes, which the browser would otherwise cancel mid-flight. */
  keepalive?: boolean;
}

export class ApiError extends Error {
  /** The raw `detail` value from the response body (may be a string or object). */
  detail: unknown;
  constructor(
    public status: number,
    message: string,
    detail?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
    this.detail = detail;
  }
}

/** The `code` of a structured `{code, message}` error detail, if any. */
export function apiErrorCode(err: unknown): string | undefined {
  if (!(err instanceof ApiError)) return undefined;
  const code = (err.detail as { code?: unknown } | null)?.code;
  return typeof code === "string" ? code : undefined;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, headers = {}, keepalive } = options;

  // Next.js 308-redirects paths ending in "/"; the proxy route adds the slash back.
  const url = VIA_PROXY ? path.replace(/^([^?]*)\/(?=\?|$)/, "$1") : path;

  const res = await fetch(`${API_BASE}${url}`, {
    method,
    credentials: "include",
    keepalive,
    // FormData sets its own multipart Content-Type, boundary included.
    headers:
      body instanceof FormData ? headers : { "Content-Type": "application/json", ...headers },
    body: body instanceof FormData ? body : body !== undefined ? JSON.stringify(body) : undefined,
  });

  if (!res.ok) {
    let detail: unknown = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail ?? detail;
    } catch {}

    let message: string = `HTTP ${res.status}`;

    if (typeof detail === "string") {
      message = detail;
    } else if (Array.isArray(detail)) {
      message = detail[0].ctx?.reason ?? detail[0].msg;
    } else if (typeof (detail as { message?: unknown })?.message === "string") {
      // Structured {code, message, ...} details; callers branch on `detail.code`.
      message = (detail as { message: string }).message;
    }

    throw new ApiError(res.status, message, detail);
  }

  if (res.status === 204) return undefined as T;

  return res.json();
}

// Convenience methods
export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body: unknown) => request<T>(path, { method: "POST", body }),
  patch: <T>(path: string, body: unknown, options?: Pick<RequestOptions, "keepalive">) =>
    request<T>(path, { method: "PATCH", body, ...options }),
  put: <T>(path: string, body: unknown) => request<T>(path, { method: "PUT", body }),
  delete: <T>(path: string, body?: unknown) => request<T>(path, { method: "DELETE", body }),
};

// -------------------------------------------------------------------------
// Canonical Events & Categories — global list, admin-managed
// -------------------------------------------------------------------------
export interface EventCategory {
  id: number;
  name: string;
}

export interface RelatedEvent {
  id: number;
  name: string;
}

export interface CanonicalEvent {
  id: number;
  name: string;
  category: EventCategory;
  // Events on similar topics (Heredity and Designer Genes). Both ways, by name.
  related_events: RelatedEvent[];
}

// Writes are admin-only, under /admin/ — GET stays public/unauthenticated.
export const eventCategoriesApi = {
  list: () => api.get<EventCategory[]>("/event-categories/"),
  create: (body: { name: string }) => api.post<EventCategory>("/admin/event-categories/", body),
  update: (id: number, body: { name: string }) =>
    api.patch<EventCategory>(`/admin/event-categories/${id}/`, body),
  delete: (id: number) => api.delete<void>(`/admin/event-categories/${id}/`),
};

export const canonicalEventsApi = {
  list: () => api.get<CanonicalEvent[]>("/events/"),
  create: (body: { name: string; category_id: number }) =>
    api.post<CanonicalEvent>("/admin/events/", body),
  update: (id: number, body: Partial<{ name: string; category_id: number }>) =>
    api.patch<CanonicalEvent>(`/admin/events/${id}/`, body),
  delete: (id: number) => api.delete<void>(`/admin/events/${id}/`),
  /** Relates two events both ways; returns `id`'s event with its new list. */
  addRelated: (id: number, relatedEventId: number) =>
    api.post<CanonicalEvent>(`/admin/events/${id}/related/`, {
      related_event_id: relatedEventId,
    }),
  removeRelated: (id: number, relatedEventId: number) =>
    api.delete<CanonicalEvent>(`/admin/events/${id}/related/${relatedEventId}/`),
};

// -------------------------------------------------------------------------
// Canonical Universities
// -------------------------------------------------------------------------
export interface University {
  id: number;
  name: string;
  abbreviation: string | null;
  location: string | null;
}

// Matches UniversityDetailResponse, from the university routes only. "ucla.edu" covers g.ucla.edu.
export interface UniversityDetail extends University {
  email_domains: string[];
}

interface UniversityCreate {
  name: string;
  abbreviation?: string | null;
  location?: string | null;
  email_domains?: string[];
}

interface UniversityUpdate {
  name?: string;
  abbreviation?: string | null;
  location?: string | null;
  email_domains?: string[];
}

export const universitiesApi = {
  list: () => api.get<UniversityDetail[]>("/universities/"),
  create: (body: UniversityCreate) => api.post<UniversityDetail>("/admin/universities/", body),
  update: (id: number, body: UniversityUpdate) =>
    api.patch<UniversityDetail>(`/admin/universities/${id}/`, body),
  delete: (id: number) => api.delete<void>(`/admin/universities/${id}/`),
};

// -------------------------------------------------------------------------
// Auth / Users
// -------------------------------------------------------------------------
export type ROLE = "admin" | "user";
export type USER_STATUS = "active" | "invited" | "deactivated" | "locked";
export type STUDENT_STATUS = "Undergraduate" | "Graduate" | "Non-Student";
export type SHIRT_SIZE = "XS" | "S" | "M" | "L" | "XL" | "XXL";

export interface CompetitionExperience {
  id: number;
  event: CanonicalEvent;
  school: string;
  notes: string | null;
}

export interface VolunteerExperienceNotes {
  event?: string;
  other?: string;
}

export interface VolunteerExperience {
  id: number;
  tournament_name: string;
  year: number;
  event: CanonicalEvent | null;
  role: string;
  notes: VolunteerExperienceNotes | null;
}

// Matches UserTournamentMembershipResponse — a NEXUS tournament the user
// joined, with the roles and events they held there.
export interface UserTournamentMembership {
  tournament_id: number;
  tournament_name: string;
  short_name: string | null;
  year: number | null;
  is_verified: boolean;
  /** Its last day is over in its own timezone. */
  has_ended: boolean;
  assignments: { role: string; event: string | null }[];
}

// One entry of a full-list replace; `id` marks an entry that's already saved.
export interface CompetitionExperienceItem {
  id?: number;
  event_id: number;
  school: string;
  notes?: string | null;
}

export interface VolunteerExperienceItem {
  id?: number;
  tournament_name: string;
  year: number;
  role: string;
  event_id?: number | null;
  notes?: VolunteerExperienceNotes | null;
}

// Matches UserSlimResponse — minimal, public-safe identity. No account-internal
// fields (email_verified/role/status/timestamps) — those live on AdminUserSlim.
// Shown to other users (e.g. chapter members), not just self/admin views.
export interface UserSlim {
  id: number;
  first_name: string | null;
  last_name: string | null;
  email: string;
  phone: string | null;
  pronouns: string | null;
  created_at: string;
  updated_at: string;
}

// Matches AdminUserSlimResponse — slim + account-management fields. Used by
// admin user list/patch, and as the base for self-view (login/register/me).
export interface AdminUserSlim extends UserSlim {
  email_verified: boolean;
  role: ROLE;
  status: USER_STATUS;
  terms_version: string | null;
  terms_accepted_at: string | null;
  // True until they accept the current terms, including after new terms come out.
  needs_terms_acceptance: boolean;
  parent_consent_at: string | null;
  // Set while the account is locked for an under-13 date of birth.
  age_locked_at: string | null;
}

// Matches EmailSuppressionResponse. SES reported the address: a bounce stops every email to
// it, a complaint (marked as spam) stops all but those about the account's security.
export interface EmailSuppression {
  reason: "bounce" | "complaint";
  detail: string | null;
  created_at: string;
}

// Matches AdminUserEmailsResponse: every address, the primary first. email_suppression is the
// primary's.
export interface AdminUserEmails extends AdminUserSlim {
  emails: (Omit<UserEmail, "undeliverable"> & { suppression: EmailSuppression | null })[];
  email_suppression: EmailSuppression | null;
}

// GET /admin/users/ — matches AdminUserListResponse: what the users table reads.
export interface AdminUserListItem
  extends AdminUserEmails,
    Pick<UserFull, "student_status" | "university" | "year_level" | "employer"> {
  discord_username: string | null;
  tournament_ids: number[];
  // The same test as the dashboard's incomplete-profile banner.
  is_profile_complete: boolean;
}

// GET /users/me/ (default) — matches UserMeSlimResponse. No date_of_birth here.
export interface UserMeSlim extends AdminUserSlim {
  is_profile_complete: boolean;
  is_onboarding_complete: boolean;
  needs_parent_consent: boolean;
  has_password: boolean;
}

// Matches UserFullResponse — slim + profile fields. No account-internal
// fields — this is what chapter leads see on a member's profile.
export interface UserFull extends UserSlim {
  student_status: STUDENT_STATUS | null;
  university: University | null;
  major: string | null;
  year_level: number | null;
  graduation_year: number | null;

  employer: string | null;

  has_competition_experience: boolean | null;
  has_volunteer_experience: boolean | null;

  competition_experience: CompetitionExperience[];
  volunteer_experience: VolunteerExperience[];
  tournament_memberships: UserTournamentMembership[];

  shirt_size: SHIRT_SIZE | null;
  dietary_restriction: string | null;
}

/** A member's user as staff see them (MemberUserRead). For a guest or pending member it's what
 *  staff or an import entered: no account id, maybe no email, and experience as free text. */
export interface MemberUser extends Omit<UserFull, "id" | "email"> {
  id: number | null;
  email: string | null;
  /** Their primary, then their other verified addresses. Empty for a guest or pending member. */
  emails: Pick<UserEmail, "email" | "label" | "is_primary">[];
  /** Null for a guest or pending member, as staff don't see their account. */
  discord_username: string | null;
  competition_experience_text?: string | null;
  volunteer_experience_text?: string | null;
}

// GET /admin/users/{id}/ + /admin/users/by-email/{email}/ — matches AdminUserFullResponse
// A tournament the user owns — listed in the admin delete confirmation,
// since deleting the user leaves these without an owner.
export interface OwnedTournamentRef {
  id: number;
  name: string;
  short_name: string | null;
  is_archived: boolean;
}

export interface AdminUserFull extends UserFull, AdminUserEmails {
  owned_tournaments: OwnedTournamentRef[];
  discord_username: string | null;
}

// GET /users/me/?full=true — matches UserMeFullResponse
export interface UserMeFull extends UserFull, UserMeSlim {
  date_of_birth: string | null;
  missing_profile_fields: string[];
  /** From their verified emails, only while both university and student_status are blank. */
  suggested_university: University | null;
}

interface UserUpdate {
  first_name?: string;
  last_name?: string;
  phone?: string | null;
  date_of_birth?: string | null;
  pronouns?: string | null;
  student_status?: STUDENT_STATUS | null;
  university_id?: number | null;
  major?: string | null;
  year_level?: number | null;
  graduation_year?: number | null;
  employer?: string | null;
  has_competition_experience?: boolean | null;
  has_volunteer_experience?: boolean | null;
  shirt_size?: SHIRT_SIZE | null;
  dietary_restriction?: string | null;
  /** Required with a date of birth under 18 until the user has confirmed it once. */
  parent_consent?: boolean;
}

// -------------------------------------------------------------------------
// Auth
// -------------------------------------------------------------------------
export interface AuthRegister {
  email: string;
  password: string;
  accepted_terms: boolean;
}

export type EmailLabel = "school" | "work" | "personal";

// Matches UserEmailResponse
export interface UserEmail {
  id: number;
  email: string;
  label: EmailLabel | null;
  is_primary: boolean;
  verified: boolean;
  undeliverable: boolean;
  google: boolean;
}

// Matches CodeChallengeResponse: a code was emailed; send it back with challenge_token.
// expires_at and can_resend_at are rebuilt on this browser's clock as the response arrives
// (see onLocalClock), so countdowns can compare them with Date.now().
// email_undeliverable: the address bounced, so no code was sent.
export interface CodeChallenge {
  challenge_token: string;
  expires_at: string;
  can_resend_at: string;
  email_undeliverable: boolean;
}

interface SecondsLeft {
  expires_in: number;
  resend_in: number;
}

// Matches LoginResponse. When code_required, challenge is set and user is null.
export interface LoginResponse {
  code_required: boolean;
  challenge: (CodeChallenge & SecondsLeft) | null;
  user: AdminUserSlim | null;
}

// Matches InvitationResponse: what an invitation email's link is for.
export interface Invitation {
  email: string;
  tournament_id: number;
  tournament_name: string;
  /** The invited address is already on an account someone uses. */
  claimed: boolean;
  /** That account is the signed-in one. */
  yours: boolean;
  /** The link can't add the address to another account any more. */
  expired: boolean;
  needs_code: boolean;
}

// The server's timestamps are on its clock, which this browser's may not match.
export function onLocalClock<T extends SecondsLeft>(
  challenge: T,
): T & Pick<CodeChallenge, "expires_at" | "can_resend_at"> {
  const now = Date.now();
  return {
    ...challenge,
    expires_at: new Date(now + challenge.expires_in * 1000).toISOString(),
    can_resend_at: new Date(now + challenge.resend_in * 1000).toISOString(),
  };
}

/** What an undo link would change on the account now. */
export interface EmailChangeRevertPreview {
  /** The address that becomes the primary again, or null when it already is. */
  primary: string | null;
  removed: string[];
  put_back: string[];
  google_disconnected: boolean;
  google_reconnected: boolean;
}

export const authApi = {
  login: (email: string, password: string, invitationToken: string | null = null) =>
    api
      .post<LoginResponse>("/auth/login/", { email, password, invitation_token: invitationToken })
      .then((res) => (res.challenge ? { ...res, challenge: onLocalClock(res.challenge) } : res)),
  logout: () => api.post<void>("/auth/logout/", {}),
  register: (body: AuthRegister) =>
    api.post<CodeChallenge & SecondsLeft>("/auth/register/", body).then(onLocalClock),
  verifyCode: (challengeToken: string, code: string) =>
    api.post<AdminUserSlim>("/auth/code/verify/", { challenge_token: challengeToken, code }),
  resendCode: (challengeToken: string) =>
    api
      .post<CodeChallenge & SecondsLeft>("/auth/code/resend/", { challenge_token: challengeToken })
      .then(onLocalClock),
  // A 403 step_up_required unless a code was entered recently, for withStepUp to ask for one.
  checkStepUp: () => api.get<void>("/auth/step-up/"),
  startStepUp: () => api.post<CodeChallenge & SecondsLeft>("/auth/step-up/", {}).then(onLocalClock),
  verifyStepUp: (challengeToken: string, code: string) =>
    api.post<void>("/auth/step-up/verify/", { challenge_token: challengeToken, code }),

  changePassword: (currentPassword: string, newPassword: string) =>
    api.post<void>("/auth/password/change/", {
      current_password: currentPassword,
      new_password: newPassword,
    }),
  requestPasswordReset: (email: string) =>
    api.post<void>("/auth/password/reset/request/", { email }),
  confirmPasswordReset: (token: string, newPassword: string) =>
    api.post<void>("/auth/password/reset/confirm/", { token, new_password: newPassword }),

  setPassword: (newPassword: string) =>
    api.post<void>("/auth/password/set/", { new_password: newPassword }),

  // Full navigation, not fetch — the backend answers with a redirect to Google.
  googleStartUrl: (redirect?: string | null) =>
    `${API_BASE}/auth/oauth/google/start/${redirect ? `?${new URLSearchParams({ redirect })}` : ""}`,

  // Send the browser to the returned Google URL. Only the invited address's Google account works,
  // unless they're signing in to add the address to another account.
  startInvitedGoogle: (token: string, newAccount: boolean) =>
    api.post<{ url: string }>("/auth/oauth/google/invitation/", { token, new_account: newAccount }),
  lookUpInvitation: (token: string) => api.post<Invitation>("/invitations/lookup/", { token }),
  sendInvitationCode: (token: string) =>
    api.post<CodeChallenge & SecondsLeft>("/invitations/code/", { token }).then(onLocalClock),
  addInvitedEmail: (token: string, challengeToken?: string, code?: string) =>
    api.post<void>("/invitations/add/", { token, challenge_token: challengeToken, code }),

  // Send the browser to the returned Google URL; Google comes back to Security settings.
  startGoogleLink: () => api.post<{ url: string }>("/auth/oauth/google/start/", undefined),

  lookUpEmailChangeRevert: (token: string) =>
    api.post<EmailChangeRevertPreview>("/auth/email/revert/lookup/", { token }),
  revertEmailChange: (token: string, newPassword: string) =>
    api.post<{ restored: boolean }>("/auth/email/revert/", { token, new_password: newPassword }),

  // Send the browser to the returned Discord URL; Discord comes back to `redirect`.
  startDiscordLink: (redirect?: string) =>
    api.post<{ url: string }>(
      `/auth/oauth/discord/start/${redirect ? `?${new URLSearchParams({ redirect })}` : ""}`,
      undefined,
    ),
};

// -------------------------------------------------------------------------
// Users
// -------------------------------------------------------------------------
export interface UserSession {
  id: number;
  user_agent: string | null;
  ip_address: string | null;
  created_at: string;
  last_active_at: string | null;
  is_current: boolean;
}

// Matches MySecurityLogEntry: a sign-in or security change on the viewer's own account.
export interface MySecurityLogEntry {
  id: number;
  action: string;
  extra_data: Record<string, unknown> | null;
  by_admin: boolean;
  // Always null for an admin's action.
  ip_address: string | null;
  user_agent: string | null;
  // Whether it was done from the session making the request.
  is_current: boolean;
  created_at: string;
}

export interface MySecurityLogPage {
  items: MySecurityLogEntry[];
  next_before_id: number | null;
}

export interface OAuthIdentity {
  provider: "google" | "discord";
  email_at_provider: string | null;
  username_at_provider: string | null;
  created_at: string;
}

export const usersApi = {
  // GET /users/me/ (default) — matches UserMeSlimResponse
  me: () => api.get<UserMeSlim>("/users/me/"),
  identities: () => api.get<OAuthIdentity[]>("/users/me/identities/"),
  // The list calls below return every address, as listEmails does, the primary first.
  listEmails: () => api.get<UserEmail[]>("/users/me/emails/"),
  startAddingEmail: (email: string) =>
    api.post<CodeChallenge & SecondsLeft>("/users/me/emails/", { email }).then(onLocalClock),
  verifyEmail: (challengeToken: string, code: string, label: EmailLabel | null) =>
    api.post<UserEmail[]>("/users/me/emails/verify/", {
      challenge_token: challengeToken,
      code,
      label,
    }),
  updateEmail: (id: number, body: { label?: EmailLabel; is_primary?: true }) =>
    api.patch<UserEmail[]>(`/users/me/emails/${id}/`, body),
  removeEmail: (id: number) => api.delete<UserEmail[]>(`/users/me/emails/${id}/`),
  unlinkGoogle: () => api.delete<void>("/users/me/identities/google/"),
  unlinkDiscord: () => api.delete<void>("/users/me/identities/discord/"),
  // GET /users/me/?full=true — matches UserMeFullResponse
  meFull: () => api.get<UserMeFull>("/users/me/?full=true"),
  // PATCH /users/me/ — matches UserMeFullResponse
  updateMe: (body: Partial<UserUpdate>) => api.patch<UserMeFull>("/users/me/", body),
  // The caller's config for surfaces outside any tournament (admin_users).
  getDisplayConfig: () => api.get<DisplayConfig>("/users/me/display-config/"),
  setDisplayConfig: (config: DisplayConfig) =>
    api.put<DisplayConfig>("/users/me/display-config/", config),
  // Named filters on surfaces outside any tournament (admin_users, admin_security_log,
  // admin_emails).
  listSavedFilters: (surface?: string) =>
    api.get<SavedFilter[]>(
      `/users/me/saved-filters/${surface ? `?surface=${encodeURIComponent(surface)}` : ""}`,
    ),
  createSavedFilter: (body: SavedFilterInput) =>
    api.post<SavedFilter>("/users/me/saved-filters/", body),
  updateSavedFilter: (id: number, body: Partial<Omit<SavedFilterInput, "surface">>) =>
    api.patch<SavedFilter>(`/users/me/saved-filters/${id}/`, body),
  deleteSavedFilter: (id: number) => api.delete<void>(`/users/me/saved-filters/${id}/`),
  // POST /users/me/accept-terms/ — matches UserMeSlimResponse
  acceptTerms: (parentConsent = false) =>
    api.post<UserMeSlim>("/users/me/accept-terms/", { parent_consent: parentConsent }),

  addCompetitionExperience: (body: { event_id: number; school: string; notes?: string | null }) =>
    api.post<CompetitionExperience>("/users/me/competition-experience/", body),
  updateCompetitionExperience: (
    id: number,
    body: Partial<{ event_id: number; school: string; notes: string | null }>,
  ) => api.patch<CompetitionExperience>(`/users/me/competition-experience/${id}/`, body),
  deleteCompetitionExperience: (id: number) =>
    api.delete<void>(`/users/me/competition-experience/${id}/`),
  replaceCompetitionExperience: (items: CompetitionExperienceItem[]) =>
    api.put<CompetitionExperience[]>("/users/me/competition-experience/", items),

  addVolunteerExperience: (body: {
    tournament_name: string;
    year: number;
    role: string;
    event_id?: number | null;
    notes?: VolunteerExperienceNotes | null;
  }) => api.post<VolunteerExperience>("/users/me/volunteer-experience/", body),
  updateVolunteerExperience: (
    id: number,
    body: Partial<{
      tournament_name: string;
      year: number;
      role: string;
      event_id: number | null;
      notes: VolunteerExperienceNotes | null;
    }>,
  ) => api.patch<VolunteerExperience>(`/users/me/volunteer-experience/${id}/`, body),
  deleteVolunteerExperience: (id: number) =>
    api.delete<void>(`/users/me/volunteer-experience/${id}/`),
  replaceVolunteerExperience: (items: VolunteerExperienceItem[]) =>
    api.put<VolunteerExperience[]>("/users/me/volunteer-experience/", items),

  getForTournament: (tournamentId: number, userId: number) =>
    api.get<UserSlim>(`/tournaments/${tournamentId}/users/${userId}/`),

  listSessions: () => api.get<UserSession[]>("/users/me/sessions/"),
  // The newest 10, or the 10 before an entry.
  securityLog: (beforeId?: number) =>
    api.get<MySecurityLogPage>(
      `/users/me/security-log/${beforeId === undefined ? "" : `?before_id=${beforeId}`}`,
    ),
  logoutOtherSessions: () => api.post<void>("/users/me/sessions/logout-others/", {}),
  deactivateAccount: (currentPassword: string) =>
    api.post<void>("/users/me/deactivate/", { password: currentPassword }),
  deleteAccount: (currentPassword: string) =>
    api.delete<void>("/users/me/", { password: currentPassword }),
};

// -------------------------------------------------------------------------
// Admin — Users
// -------------------------------------------------------------------------
interface AdminUserUpdate {
  role?: ROLE;
  status?: USER_STATUS;
  email?: string;
}

// Matches AdminSignInCodeResponse. Shown once; the backend keeps only a hash.
export interface AdminSignInCode {
  code: string;
  expires_at: string;
}

export const adminUsersApi = {
  list: () => api.get<AdminUserListItem[]>("/admin/users/"),
  get: (id: number) => api.get<AdminUserFull>(`/admin/users/${id}/`),
  getByEmail: (email: string) =>
    api.get<AdminUserFull>(`/admin/users/by-email/${encodeURIComponent(email)}/`),
  update: (id: number, body: AdminUserUpdate) =>
    api.patch<AdminUserEmails>(`/admin/users/${id}/`, body),
  removeEmail: (id: number, emailId: number) =>
    api.delete<AdminUserEmails>(`/admin/users/${id}/emails/${emailId}/`),
  // under13 also erases their security log and the records of emails sent to them.
  delete: (id: number, under13: boolean) =>
    api.delete<void>(`/admin/users/${id}/${under13 ? "?under_13=true" : ""}`),
  // Sends the same email the public forgot-password flow does, but reports
  // real errors (400 no password / 429 rate-limited) instead of a uniform 200
  // — enumeration isn't a concern for a user picked off the admin list.
  sendPasswordReset: (id: number) => api.post<void>(`/admin/users/${id}/password-reset/`, {}),
  createSignInCode: (id: number) =>
    api.post<AdminSignInCode>(`/admin/users/${id}/sign-in-code/`, {}),
  clearEmailSuppression: (id: number, emailId: number) =>
    api.delete<void>(`/admin/users/${id}/emails/${emailId}/suppression/`),
};

// -------------------------------------------------------------------------
// Tournaments
// -------------------------------------------------------------------------
export const TOURNAMENT_LEVELS = ["invitational", "regionals", "state", "nationals"] as const;
export type TournamentLevel = (typeof TOURNAMENT_LEVELS)[number];

export const TOURNAMENT_DIVISIONS = ["A", "B", "C"] as const;
export type TournamentDivision = (typeof TOURNAMENT_DIVISIONS)[number];

export const TOURNAMENT_STATES = [
  "Alabama",
  "Alaska",
  "Arizona",
  "Arkansas",
  "Colorado",
  "Connecticut",
  "Delaware",
  "Florida",
  "Georgia",
  "Hawaii",
  "Idaho",
  "Illinois",
  "Indiana",
  "Iowa",
  "Kansas",
  "Kentucky",
  "Louisiana",
  "Maine",
  "Maryland",
  "Massachusetts",
  "Michigan",
  "Minnesota",
  "Mississippi",
  "Missouri",
  "Montana",
  "Nebraska",
  "Nevada",
  "New Hampshire",
  "New Jersey",
  "New Mexico",
  "New York",
  "North Carolina",
  "North Dakota",
  "Ohio",
  "Oklahoma",
  "Oregon",
  "Pennsylvania",
  "Rhode Island",
  "South Carolina",
  "South Dakota",
  "Tennessee",
  "Texas",
  "Utah",
  "Vermont",
  "Virginia",
  "Washington",
  "West Virginia",
  "Wisconsin",
  "Wyoming",
  "Southern California",
  "Northern California",
] as const;
export type TournamentState = (typeof TOURNAMENT_STATES)[number];

// A track is a tournament's unit of when/where/what. A *primary* track is a
// real competition day and carries all of start_date/end_date/division plus
// exactly one of university/location; a *cosmetic* one (e.g. "Test Writing")
// carries none of them. The tournament derives its own dates/location/division
// from its primary tracks — see Tournament below.
export interface TournamentTrack {
  id: number;
  tournament_id: number;
  name: string;
  is_primary: boolean;
  start_date: string | null;
  end_date: string | null;
  university: University | null;
  location: string | null;
  division: TournamentDivision[] | null;
  // Pending delete, NOT a TD-facing archive: set by DELETE /tracks/ when
  // something still references the track, cleared by POST .../restore/.
  // Never PATCH-able, and only ever visible in the settings listing.
  is_archived: boolean;
  // The role the assignments board grants a member placed on this track with
  // no role picked yet. Every track can carry one, cosmetic or not — Test
  // Writing's is often Test Writer.
  default_role_id: number | null;
  // What a zone assignment grants when it names no role.
  zone_default_role_id: number | null;
  created_at: string;
  updated_at: string;
}

// Sent on POST /tournaments/ and POST /tracks/. The primary/cosmetic
// invariant is enforced server-side (422), so a form that lets a user set
// dates without is_primary will be rejected rather than silently dropped.
export interface TournamentTrackCreate {
  name: string;
  is_primary?: boolean;
  start_date?: string | null;
  end_date?: string | null;
  university_id?: number | null;
  location?: string | null;
  division?: TournamentDivision[] | null;
  default_role_id?: number | null;
  zone_default_role_id?: number | null;
}

export type TournamentTrackUpdate = Partial<TournamentTrackCreate> & {
  /** With a new default_role_id, also moves the track's assignments in the old
   *  default role to the new one, in the same request. Needs manage_members. */
  reassign_assignments?: boolean;
};

// What DELETE /tracks/{id}/ actually did — 200 with a body, not 204.
// purged: false means the track is now pending-delete and `blocked_by`
// names the TD-authored references holding it there.
/** What turning off is_primary on a track would remove. */
export interface TrackVenueUsage {
  buildings: number;
  /** Of `buildings`, those on no other day, which are deleted with their rooms. */
  buildings_deleted: number;
  placed_events: number;
  zones: number;
}

export interface TournamentTrackDeleteResult {
  purged: boolean;
  blocked_by: string[];
  member_rows_deleted: number;
}

// Shared fields — mirrors backend TournamentPublic, the base for
// Tournament, TournamentSummary (dashboard list), and JoinPreviewTournament
// (public join preview).
export interface TournamentPublic {
  name: string;
  short_name: string | null;
  // Every day the tournament actually runs — a list, never a range. Day 1 on
  // Feb 13 and Day 2 on Feb 20 means those two days, not the eight between
  // them. Derived from the primary tracks; there is no start_date/end_date.
  dates: string[];
  // Resolve only when there is exactly one primary track — two venues have
  // no single answer, and a caller renders `tracks` per row instead.
  university: University | null;
  location: string | null;
  state: TournamentState;
  level: TournamentLevel;
  // Union across the primary tracks.
  division: TournamentDivision[];
  // Live tracks only — pending-delete ones are excluded everywhere except
  // the settings listing (tournamentTracksApi.list without `public`).
  tracks: TournamentTrack[];
  is_verified: boolean;
  // TD opt-in to collecting each age threshold — surfaced here (not just on
  // Tournament) so the join flow can decide whether to show the consent
  // step before the visitor even signs in.
  collect_is_over_18: boolean;
  collect_is_over_21: boolean;
}

export interface Tournament extends TournamentPublic {
  id: number;
  // Named for the spring it ends in; null until a primary track has dates.
  season_year: number | null;
  timezone: string;
  is_multi_day: boolean;
  is_archived: boolean;
  /** null once the owner deleted their account — an admin can transfer it. */
  owner_id: number | null;
  roles: Role[];
  created_at: string;
  updated_at: string;
}

// GET /tournaments/me/ — lightweight card view, no roles/owner
export interface TournamentSummary extends TournamentPublic {
  id: number;
  season_year: number | null;
  is_archived: boolean;
  event_count: number;
  volunteer_count: number;
  created_at: string;
  updated_at: string;
}

// GET /admin/tournaments/ — the platform-admin audience. A separate type
// because the audience differs, not the caller: an admin reads tournaments it
// holds no membership in and is the only reader entitled to the owner by name.
// No track count — `tracks` is already here, so use primaryTracks() to count.
export interface AdminTournament extends Tournament {
  owner: UserSlim | null;
  event_count: number;
  volunteer_count: number;
  /** Emails it can send every 24 hours, and how many count toward that now. */
  daily_email_limit: number;
  emails_used: number;
}

// No dates/venue/divisions here — those belong to tracks, and at least one
// track must be primary. Both Create and Update are extra="forbid" on the
// backend: sending the old flat fields is a 422, not a silent drop.
export interface TournamentCreate {
  name: string;
  short_name?: string | null;
  state: TournamentState;
  level: TournamentLevel;
  tracks: TournamentTrackCreate[];
  // IANA name, picked once at creation; there is no update path.
  timezone: string;
}

export interface TournamentUpdate {
  name?: string;
  short_name?: string | null;
  state?: TournamentState;
  level?: TournamentLevel;
  collect_is_over_18?: boolean;
  collect_is_over_21?: boolean;
}

export type TournamentRequestKind = "verification" | "email_limit";

/** A request to NEXUS admins, to verify the tournament or raise its email limit. */
export interface TournamentRequest {
  id: number;
  kind: TournamentRequestKind;
  status: "pending" | "approved" | "declined";
  note: string;
  requested_limit: number | null;
  approved_limit: number | null;
  decline_reason: string | null;
  created_at: string;
  reviewed_at: string | null;
}

export interface SentTournamentRequest extends TournamentRequest {
  /** Null once their account is deleted. */
  requested_by_name: string | null;
}

export interface AdminTournamentRequest extends TournamentRequest {
  tournament: AdminTournament;
  /** Null once their account is deleted. */
  requested_by: UserSlim | null;
  reviewed_by: UserSlim | null;
}

export interface TournamentRequestCreate {
  kind: TournamentRequestKind;
  note: string;
  /** Emails every 24 hours; only for email_limit. */
  requested_limit?: number;
}

export interface EmailUsageCount {
  limit: number;
  /** Queued or sent in the last 24 hours. */
  used: number;
  /** When the oldest of those stop counting, and how many do. */
  next_freed_at: string | null;
  next_freed_count: number;
}

export interface EmailUsage extends EmailUsageCount {
  is_verified: boolean;
  /** 0 while unverified. */
  left: number;
}

export const tournamentsApi = {
  // GET /tournaments/me/ — tournaments the current user has any membership in
  list: () => api.get<TournamentSummary[]>("/tournaments/me/"),
  get: (id: number) => api.get<Tournament>(`/tournaments/${id}/`),
  create: (body: TournamentCreate) => api.post<Tournament>("/tournaments/", body),
  update: (id: number, body: TournamentUpdate) =>
    api.patch<Tournament>(`/tournaments/${id}/`, body),
  delete: (id: number) => api.delete<void>(`/tournaments/${id}/`),
  transferOwnership: (id: number, newOwnerId: number) =>
    api.post<Tournament>(`/tournaments/${id}/transfer-ownership/`, { new_owner_id: newOwnerId }),
  archive: (id: number) => api.post<Tournament>(`/tournaments/${id}/archive/`, {}),
  unarchive: (id: number) => api.post<Tournament>(`/tournaments/${id}/unarchive/`, {}),
  emailUsage: (id: number) => api.get<EmailUsage>(`/tournaments/${id}/email-usage/`),
  // Newest first.
  requests: (id: number) => api.get<SentTournamentRequest[]>(`/tournaments/${id}/requests/`),
  sendRequest: (id: number, body: TournamentRequestCreate) =>
    api.post<SentTournamentRequest>(`/tournaments/${id}/requests/`, body),
};

// -------------------------------------------------------------------------
// Admin — Tournaments
// -------------------------------------------------------------------------
export const adminTournamentsApi = {
  // GET /admin/tournaments/ — every tournament, regardless of membership
  list: () => api.get<AdminTournament[]>("/admin/tournaments/"),
  setVerified: (id: number, is_verified: boolean) =>
    api.patch<{ id: number; is_verified: boolean }>(`/admin/tournaments/${id}/verify/`, {
      is_verified,
    }),
  /** Null returns the tournament to the default limit. */
  setEmailLimit: (id: number, daily_email_limit: number | null) =>
    api.patch<{ id: number; daily_email_limit: number }>(`/admin/tournaments/${id}/email-limit/`, {
      daily_email_limit,
    }),
  // Newest first.
  requests: () => api.get<AdminTournamentRequest[]>("/admin/tournaments/requests/"),
  /** `daily_email_limit` only for an email_limit request, to approve another amount than asked. */
  approveRequest: (requestId: number, body: { daily_email_limit?: number } = {}) =>
    api.post<AdminTournamentRequest>(`/admin/tournaments/requests/${requestId}/approve/`, body),
  declineRequest: (requestId: number, reason: string) =>
    api.post<AdminTournamentRequest>(`/admin/tournaments/requests/${requestId}/decline/`, {
      reason,
    }),
};

// -------------------------------------------------------------------------
// Tournament Shifts — nested under /tournaments/{id}/shifts/, and attached
// to events via /tournaments/{id}/events/{eventId}/shifts/{shiftId}/
// -------------------------------------------------------------------------
/** A shift reduced to when and where it is — what a reader that only needs to
 *  name a shift gets (a member-facing event, an assignment). */
export interface TournamentShiftBase {
  id: number;
  tournament_id: number;
  // The primary track whose day this shift falls on. Required — a shift with
  // no track has no date range to validate against.
  track_id: number;
  label: string;
  start: string;
  end: string;
}

export interface TournamentShift extends TournamentShiftBase {
  // How many TournamentEvents this shift is currently attached to — drives
  // the "attached to N events" delete-confirm warning. Absent from the base:
  // it costs a join per shift and means nothing outside the shift catalog.
  event_count: number;
  created_at: string;
  updated_at: string;
}

export interface TournamentShiftInput {
  track_id: number;
  label: string;
  start: string;
  end: string;
}

// GET /tournaments/{id}/shifts/delete-impact/ — what deleting a shift would change.
export interface ShiftDeleteImpact {
  shift_id: number;
  availability_count: number;
  option_count: number;
  // Staffing rows pinned to the shift; they stay on the event, unpinned.
  assignment_count: number;
}

// Reading the shift catalog is membership-gated, not manage_events — a
// member's signup cards need it, and TournamentShift carries nothing
// confidential. Writes still require manage_events, so there is no `public`
// variant of this one.
export const tournamentShiftsApi = {
  list: (tournamentId: number, opts: { trackId?: number } = {}) =>
    api.get<TournamentShift[]>(
      `/tournaments/${tournamentId}/shifts/${opts.trackId ? `?track_id=${opts.trackId}` : ""}`,
    ),
  get: (tournamentId: number, id: number) =>
    api.get<TournamentShift>(`/tournaments/${tournamentId}/shifts/${id}/`),
  create: (tournamentId: number, body: TournamentShiftInput) =>
    api.post<TournamentShift>(`/tournaments/${tournamentId}/shifts/`, body),
  update: (tournamentId: number, id: number, body: Partial<TournamentShiftInput>) =>
    api.patch<TournamentShift>(`/tournaments/${tournamentId}/shifts/${id}/`, body),
  deleteImpact: (tournamentId: number, ids: number[]) => {
    const params = new URLSearchParams();
    for (const id of ids) params.append("ids", String(id));
    return api.get<ShiftDeleteImpact[]>(
      `/tournaments/${tournamentId}/shifts/delete-impact/?${params.toString()}`,
    );
  },
  // Never refused: see deleteImpact for what it takes with it.
  delete: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/shifts/${id}/`),
};

// -------------------------------------------------------------------------
// Tournament Events — nested under /tournaments/{id}/events/
// -------------------------------------------------------------------------
// name is set only for custom (event_id-less) events — a catalog-linked
// event's display name comes from the joined `event` field instead.
export interface TournamentEvent {
  id: number;
  tournament_id: number;
  name: string | null;
  division: TournamentDivision | null;
  event_type: "standard" | "trial";
  // Copied from the season event on creation, then the TD's to change.
  format: EventFormat | null;
  has_impound: boolean;
  has_self_schedule: boolean;
  event_id: number | null;
  // Joined canonical event — set only when event_id is set. Carries
  // category, since TournamentEvent has no category field of its own.
  event: CanonicalEvent | null;
  // Where the event happens and how many of each role it needs — per track,
  // one entry per track it runs on. Replaces the old flat building/room/floor
  // and volunteers_needed, which could only describe a one-day tournament.
  track_details: EventTrackDetailRead[];
  shifts: TournamentShift[];
  // The tracks this event belongs to, in schedule order. Not derived from
  // shifts: a cosmetic track has none, so the link is stated outright. Full
  // objects, not ids — readers want the name and dates too. Written back as
  // track_ids (see TournamentEventInput).
  tracks: TournamentTrack[];
  created_at: string;
  updated_at: string;
}

/** How many people in one role an event wants on one track. The role is
 *  required: a need with no role is a number nobody can act on, so "any
 *  volunteer" is a role the TD creates rather than a hole here. */
export interface EventStaffingNeed {
  role_id: number;
  /** At least 1. */
  count: number;
}

/** The read shape — carries the role's label because nothing else in an event
 *  response can supply it. */
export interface EventStaffingNeedRead extends EventStaffingNeed {
  role_label: string;
}

/** One track an event runs on, plus where it happens there: its rooms (all
 *  in one building on that track) and an optional floor override. No rooms
 *  means not placed yet. */
export interface EventTrackDetail {
  track_id: number;
  floor?: string | null;
  room_ids?: number[];
  needs?: EventStaffingNeed[];
  /** Across roles, how many assigned people must be 18+ / 21+. Null is none. */
  over_18_needed?: number | null;
  over_21_needed?: number | null;
}

/** The read shape, with the building the rooms are in spelled out. */
export interface EventTrackDetailRead extends EventTrackDetail {
  building_id: number | null;
  building_name: string | null;
  building_short_name: string | null;
  floor: string | null;
  room_ids: number[];
  /** Naturally sorted, like `room_ids`. */
  rooms: TournamentRoom[];
  needs: EventStaffingNeedRead[];
  over_18_needed: number | null;
  over_21_needed: number | null;
}

export interface TournamentEventInput {
  name?: string | null;
  division?: TournamentDivision | null;
  event_type?: "standard" | "trial";
  // Left out on create, these are copied from the matching season event.
  format?: EventFormat | null;
  has_impound?: boolean;
  has_self_schedule?: boolean;
  event_id?: number | null;
  // Both whole-set: a PATCH sending shift_ids replaces the event's shifts
  // rather than adding to them. Omit either to leave it alone. Setting
  // shift_ids also adds those shifts' tracks to track_details; clearing a
  // shift never removes a track.
  shift_ids?: number[];
  // Replaces the old track_ids: a list of ids and a list of ids-with-location
  // are two ways to write the same thing, and the pair would have to define
  // which wins. Whole-set, and whole-set *within* each entry too — an entry
  // with no `room_ids` clears the rooms, an entry with no `needs` clears the
  // needs, and a track left out is unlinked. Omit the field to leave every
  // track alone; to change one, resend all (see lib/eventTrackDetails).
  track_details?: EventTrackDetail[];
}

export interface EventLoadDefaultsSkipped {
  event_id: number;
  division: string;
  name: string;
  reason: string;
}

export interface EventLoadDefaultsResponse {
  created: TournamentEvent[];
  skipped: EventLoadDefaultsSkipped[];
}

/** Which field groups an event read returns. Omit for everything; pass [] for
 *  identity only. There is no 'assignments' group — an event nesting its
 *  assignments, each nesting that same event, is circular; fetch them from
 *  assignmentsApi and join by event id. */
export type EventField = "shifts" | "tracks" | "location";

export interface AssignmentInput {
  tournament_event_id: number;
  membership_id: number;
  // The role to place them in. If they don't hold it, the server grants it
  // first (rank-bound) rather than making the caller do it separately.
  role_id: number;
  tournament_shift_id?: number | null;
  /** Required when there's no shift, ignored when there is — a shift already
   *  names its track and the server takes that as the answer. Naming one that
   *  contradicts the shift is a 422, not a silent correction. */
  tournament_track_id?: number | null;
}

/** Every row one member should have on one event and track. Empty `cells`
 *  clears the placement. */
export interface AssignmentPlacement {
  membership_id: number;
  tournament_event_id: number;
  tournament_track_id: number;
  cells: { tournament_shift_id: number | null; role_id: number }[];
}

export const assignmentsApi = {
  // Both filters optional and composable: no args reads the whole tournament
  // (what the board wants), eventId reads one event's staffing, membershipId
  // reads one person's.
  list: (tournamentId: number, opts: { eventId?: number; membershipId?: number } = {}) => {
    const params = new URLSearchParams();
    if (opts.eventId !== undefined) params.set("event_id", String(opts.eventId));
    if (opts.membershipId !== undefined) params.set("membership_id", String(opts.membershipId));
    const query = params.toString();
    return api.get<Assignment[]>(
      `/tournaments/${tournamentId}/assignments/${query ? `?${query}` : ""}`,
    );
  },
  create: (tournamentId: number, body: AssignmentInput) =>
    api.post<Assignment>(`/tournaments/${tournamentId}/assignments/`, body),
  // Omitting tournament_shift_id leaves the shift alone; sending an explicit
  // null clears it. Those are different requests — don't collapse them.
  update: (
    tournamentId: number,
    id: number,
    body: {
      role_id?: number;
      tournament_shift_id?: number | null;
      tournament_track_id?: number | null;
    },
  ) => api.patch<Assignment>(`/tournaments/${tournamentId}/assignments/${id}/`, body),
  // Since #83 a member's roles are derived from these rows, so removing the
  // last one for a (role, track) does drop the role on that track. Intended:
  // being staffed and holding the role are one fact, not two. A tournament-
  // wide grant is a row of its own and is never touched by this.
  delete: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/assignments/${id}/`),
  /** Sets every placement in one transaction: all of them land or none do.
   *  Returns the rows the placements now hold; unchanged rows keep their ids. */
  setPlacements: (tournamentId: number, placements: AssignmentPlacement[]) =>
    api.put<Assignment[]>(`/tournaments/${tournamentId}/assignments/placements/`, placements),
};

export const tournamentEventsApi = {
  list: (tournamentId: number, fields?: EventField[]) => {
    const query = fields ? `?fields=${fields.join(",")}` : "";
    return api.get<TournamentEvent[]>(`/tournaments/${tournamentId}/events/${query}`);
  },
  // The one catalog whose member shape differs — no room assignment, no
  // staffing target.
  listPublic: (tournamentId: number) =>
    api.get<TournamentEventMember[]>(`/tournaments/${tournamentId}/events/?public=true`),
  get: (tournamentId: number, id: number, fields?: EventField[]) => {
    const query = fields ? `?fields=${fields.join(",")}` : "";
    return api.get<TournamentEvent>(`/tournaments/${tournamentId}/events/${id}/${query}`);
  },
  create: (tournamentId: number, body: TournamentEventInput & { tournament_id: number }) =>
    api.post<TournamentEvent>(`/tournaments/${tournamentId}/events/`, body),
  update: (
    tournamentId: number,
    id: number,
    body: Partial<TournamentEventInput>,
    options?: { keepalive?: boolean },
  ) => api.patch<TournamentEvent>(`/tournaments/${tournamentId}/events/${id}/`, body, options),
  delete: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/events/${id}/`),
  // Bulk-creates events from every active SeasonEvent whose division the
  // tournament supports. Skips anything already loaded rather than erroring.
  loadDefaults: (tournamentId: number) =>
    api.post<EventLoadDefaultsResponse>(`/tournaments/${tournamentId}/events/load-defaults/`, {}),
};

// -------------------------------------------------------------------------
// Season Events — admin-curated per-year/division active event list, drives
// tournamentEventsApi.loadDefaults(). GET is public; writes are admin-only.
// -------------------------------------------------------------------------
export const EVENT_FORMATS = ["test", "hybrid", "build"] as const;
export type EventFormat = (typeof EVENT_FORMATS)[number];
export const EVENT_FORMAT_LABELS: Record<EventFormat, string> = {
  test: "Test",
  hybrid: "Hybrid",
  build: "Build",
};

export interface SeasonEvent {
  id: number;
  year: number;
  division: TournamentDivision;
  is_active: boolean;
  format: EventFormat | null;
  has_impound: boolean;
  has_self_schedule: boolean;
  event: CanonicalEvent;
  created_at: string;
}

export interface SeasonEventInput {
  event_id: number;
  year: number;
  division: TournamentDivision;
  is_active?: boolean;
  format?: EventFormat | null;
  has_impound?: boolean;
  has_self_schedule?: boolean;
}

export const seasonEventsApi = {
  list: (params: { year?: number; division?: TournamentDivision | TournamentDivision[] } = {}) => {
    const qs = new URLSearchParams();
    if (params.year !== undefined) qs.set("year", String(params.year));
    if (params.division) {
      for (const d of Array.isArray(params.division) ? params.division : [params.division])
        qs.append("division", d);
    }
    const query = qs.toString();
    return api.get<SeasonEvent[]>(`/season-events/${query ? `?${query}` : ""}`);
  },
  create: (body: SeasonEventInput) => api.post<SeasonEvent>("/admin/season-events/", body),
  update: (id: number, body: Partial<SeasonEventInput>) =>
    api.patch<SeasonEvent>(`/admin/season-events/${id}/`, body),
  delete: (id: number) => api.delete<void>(`/admin/season-events/${id}/`),
};

// -------------------------------------------------------------------------
// Memberships
// -------------------------------------------------------------------------
// One member's status on one track — matches MembershipTrackStatusRead.
// Carries the track's name so a renderer needs no separate catalog fetch, and
// is_archived so a retired track's history can be shown as such.
export interface MembershipTrackStatus {
  track_id: number;
  name: string;
  is_archived: boolean;
  // "pending" is read-only — a track the member has no row for at all. It is
  // never writable, hence TrackStatus (the write-side union) not carrying it.
  status: TrackStatus | "pending";
  // Null on a pending entry: no row, so nothing has been updated.
  updated_at: string | null;
}

// How a membership was created. "manual" covers staff-add, owner-on-create,
// and sync import — collapsed into one value until manual add-by-staff is
// actually removed.
export type MembershipSource = "join_code" | "public" | "manual" | "import";

export interface AvailabilitySlot {
  date: string;
  start: string;
  end: string;
}

// Matches MembershipAvailabilityRead — a shift a member marked themselves
// available for, resolved to its label/start/end (the row itself only
// carries the shift id).
export interface MembershipAvailability {
  shift_id: number;
  // What availability is scoped to. Two sites running the same Saturday are
  // separate tracks, so the members table keys its columns off this, not off
  // `day` — which stays only for display grouping.
  track_id: number;
  label: string;
  start: string;
  end: string;
  // The tournament-local calendar date the shift falls on, resolved
  // server-side. Never derive this from `start` here: that's an instant and
  // the viewer's timezone need not match the tournament's, so a local
  // conversion drifts a day near midnight. Display grouping only — the
  // members table's availability columns key off `track_id`.
  day: string;
}

// Matches MembershipLunchRead
export interface MembershipLunch {
  track_id: number;
  // Rides along so a renderer never needs a second catalog request.
  track_name: string;
  category: string;
  // The short canonical form ("Sofritas"), not the form's full option text
  // ("Sofritas (Vegan)") — see MembershipLunchRead.
  value: string;
  // The source question's type — the only thing distinguishing a typed
  // answer from a picked option, since both land in `value`. Null when the
  // field is gone.
  question_type?: string | null;
}

// Matches MembershipEventPreferenceEventRead
export interface MembershipEventPreferenceEvent {
  id: number;
  name: string | null;
  division: string | null;
  rank: number | null;
}

// Matches MembershipEventPreferenceOptionRead — one option the member picked,
// with the events it groups nested inside. The API returns the picked option
// rather than the flat event rows because one option can group 20+ events.
export interface MembershipEventPreferenceOption {
  option_id: string | null;
  label: string;
  rank: number | null;
  // The option (or its field) was archived, or no option matched at all —
  // i.e. the form changed after this answer was given.
  is_archived: boolean;
  events: MembershipEventPreferenceEvent[];
}

// Matches MembershipEventPreferenceRead — one event_preference_{track_id}
// question's answer, grouped by track then by the option picked. Each track
// is its own axis: a member ranks Day 1's events separately from Test
// Writing's, so the response is a list.
export interface MembershipEventPreference {
  track_id: number;
  track_name: string;
  options: MembershipEventPreferenceOption[];
}

// Matches MembershipCustomAnswerRead — one answer to a form field that
// isn't availability/lunch/track_status/event_preference.
export interface MembershipCustomAnswer {
  form_title: string;
  field_label: string;
  /** The answer's identity: forms may share a key, and this is the member's
   *  latest answer to it. Also what the panel labels by. */
  field_key: string;
  question_type: string;
  value: unknown;
  /** Grids only: the rows `value` is keyed by. */
  rows?: { option_id: string; label: string }[] | null;
}

// Matches RoleRead
export interface Role {
  id: number;
  tournament_id: number;
  label: string;
  permissions: string[];
  rank: number;
  // What this role is in TORUS / Duosmium, for the exports. null = unmapped.
  torus_role: TorusRole | null;
  duosmium_role: DuosmiumRole | null;
  created_at: string;
  updated_at: string;
}

// Mirror TORUS_ROLES / DUOSMIUM_ROLES in core/tournament/roles.py.
export type TorusRole = "writer" | "reviewer" | "tournament_director" | "test_coordinator";
export type DuosmiumRole = "tournament_director" | "scoremaster" | "event_supervisor";

// Matches RoleWithMemberCount — only the role list/CRUD endpoints compute
// this count; roles nested inside membership responses stay plain Role.
export interface RoleWithMemberCount extends Role {
  member_count: number;
}

/** Matches MemberRoleRead — a role as one *member* holds it. Its own type
 *  rather than two more fields on Role, because Role is also the tournament's
 *  role catalog, where "which tracks" isn't a question.
 *
 *  Since #83 a member's roles are derived from their track assignments rather
 *  than stored: being staffed on a track *is* holding the role there. */
export interface MemberRole extends Role {
  /** Held across the whole tournament rather than on particular days. */
  is_tournament_wide: boolean;
  /** Which tracks it's held on. Empty when tournament-wide — the role applies
   *  everywhere, so listing today's tracks would read as a narrower claim.
   *  This is what the roster's role chip hangs its track pill menu off. */
  track_ids: number[];
}

// Matches MembershipJoinCodeInfo — resolved join-code info embedded on a
// membership response (code/label + who created it). Only present when
// source === "join_code". Codes are never hard-deleted, so this is always
// populated for a join_code-sourced membership.
/** One role on a person reference — label and id only, never permissions or rank. */
export interface PersonRole {
  id: number | null;
  label: string;
}

/**
 * Who someone is, with no claim about what they do here. Used where the
 * surrounding row already establishes their role — an assignment names its
 * own, so the member's whole role list would be noise.
 */
export interface PersonNameRef {
  /** null when the account was deleted — the name is null with it. */
  user_id: number | null;
  /** null when they hold no membership in this tournament/chapter. */
  membership_id: number | null;
  first_name: string | null;
  last_name: string | null;
}

/**
 * How the backend credits an action: a join code's creator, an audit actor, a
 * form's author. Name and roles only — see PersonRefResponse for why it isn't
 * the whole membership.
 */
export interface PersonRef extends PersonNameRef {
  /** null = no membership here; [] = a member with no roles; absent = the viewer isn't entitled to them. */
  roles?: PersonRole[] | null;
}

export interface MembershipJoinCodeInfo {
  id: number;
  code: string;
  label: string | null;
  creator: PersonRef;
}

// The `fields` vocabulary — mirrors field_groups.GROUPS. Identity (id,
// created_at, the member's name) is never in a group and always comes back;
// these select membership *data*.
export type MembershipField =
  | "contact"
  | "profile"
  | "roles"
  | "membership"
  | "tracks"
  | "availability"
  | "lunch"
  | "event_prefs"
  | "custom"
  | "notes"
  | "age"
  | "assignments"
  | "onboarding"
  | "discord_servers";

export interface MembershipDiscordServer {
  track_id: number;
  name: string;
  state: "not_joined" | "joined" | "verified";
}

export interface MembershipOnboardingStep {
  form_id: string;
  name: string;
  status: "published" | "archived";
  completed: boolean;
}

/** The steps on this member's onboarding path, in order. */
export interface MembershipOnboarding {
  completed: number;
  total: number;
  steps: MembershipOnboardingStep[];
}

// Matches MembershipBaseResponse — the membership data the member themselves
// owns: what they answered, what they were assigned, what they're available
// for. MembershipFull and MembershipMe both extend it, and it is what a
// component wanting "a membership" should take.
//
// Every group is optional because `fields` decides what a response carries:
// an absent key means the caller didn't ask for that group. `null`/`[]` keep
// their ordinary meanings — no value, and no rows — so never treat a missing
// key as empty. Omit `fields` entirely to get everything.
export interface MembershipBase {
  /** null on GET /members/me/ only, for a caller with no membership row. */
  id: number | null;
  // When they joined THIS tournament — distinct from user.created_at
  // (their NEXUS account age).
  created_at: string | null;
  updated_at: string | null;
  user: MemberUser | null;

  roles?: MemberRole[];
  track_statuses?: MembershipTrackStatus[];
  // Omitted (not null) unless the tournament collects the flag and the member
  // has consented — see gate_age_flags. Never treat `undefined` as `false`.
  is_over_18?: boolean | null;
  is_over_21?: boolean | null;
  availability?: MembershipAvailability[];
  lunch?: MembershipLunch[];
  event_preferences?: MembershipEventPreference[];
  custom_responses?: MembershipCustomAnswer[];
}

// Matches MembershipFullResponse — POST /members/query/ and GET /members/{id}/, both
// manage_members. The roster row and the detail panel are the same type;
// what differs between them is the `fields` each asks for.
export interface MembershipFull extends MembershipBase {
  // Always present here: a row that couldn't say who it was about would be
  // meaningless. MembershipBase widens these for the no-membership /me case.
  id: number;
  created_at: string;
  updated_at: string;
  user: MemberUser;

  tournament_id: number;
  source?: MembershipSource;
  /** An import created the account and its owner hasn't claimed it. */
  is_invited: boolean;
  /** Invited and hasn't accepted: `user` is the details entered for them, not their account. */
  is_pending: boolean;
  /** Added by staff with no account, and never asked to make one. */
  is_guest: boolean;
  /** A guest who turned down an invitation. */
  is_declined: boolean;
  /** A guest whose entered email is a member's account email here: likely one person twice. */
  also_member: boolean;
  join_code?: MembershipJoinCodeInfo | null;
  // null = unanswered. Declining ends the membership, so there's no declined value.
  age_disclosure?: "consented" | null;
  notes?: string | null;
  // What this member is staffing. On MembershipFull, not MembershipBase:
  // members don't see their own assignments, and the base is what /members/me
  // returns. Optional like every other group — absent unless asked for.
  assignments?: Assignment[];
  // null when the tournament has no live onboarding steps — nothing to report.
  onboarding?: MembershipOnboarding | null;
  /** One per built track server with lobot in it; empty unless the account is linked to Discord. */
  discord_servers?: MembershipDiscordServer[];
  // Sections this surface's display config emptied out. A section renders
  // even with no data ("No info yet"), so an empty list no longer means
  // "hidden" — this is what says so. Reports display_config removals only:
  // a group never requested via `fields` is absent, which is not the same.
  hidden_sections?: string[];
}

// What a component rendering "a member's record" can take: the shared
// membership data, plus the staff-side fields when the caller happened to
// have them. Both MembershipFull (a manager's read) and MembershipMe (your
// own) satisfy it, which is what lets the member page render the same
// sections whichever route it fetched from.
export type MembershipView = Omit<MembershipBase, "id" | "created_at" | "updated_at" | "user"> & {
  // Narrowed from MembershipBase: a view of a membership implies there is
  // one. MembershipBase widens these for the one case that has none — a
  // GET /members/me/ by someone who never joined — and asMembershipView
  // is where that case gets ruled out.
  id: number;
  created_at: string;
  updated_at: string;
  user: MemberUser;
} & Partial<
    Pick<
      MembershipFull,
      | "source"
      | "is_invited"
      | "is_pending"
      | "is_guest"
      | "is_declined"
      | "also_member"
      | "join_code"
      | "hidden_sections"
      | "assignments"
      | "onboarding"
      | "discord_servers"
    >
  >;

/** A MembershipMe as the member sections can render it, or null when the
 *  caller holds no membership in this tournament — nothing to show. */
export function asMembershipView(me: MembershipMe): MembershipView | null {
  if (me.id === null || me.created_at === null || me.updated_at === null || me.user === null) {
    return null;
  }
  return { ...me, id: me.id, created_at: me.created_at, updated_at: me.updated_at, user: me.user };
}

// PATCH .../members/{id}/ — manage_members override, day-of logistics only
/** What staff enter for a guest or pending member (MembershipPersonWrite); replaces it whole. */
export interface MembershipPersonWrite {
  first_name: string | null;
  last_name: string | null;
  /** For a guest, only how staff reach them: it never links them to an account. */
  email: string | null;
  phone: string | null;
  pronouns: string | null;
  student_status: STUDENT_STATUS | null;
  university_id: number | null;
  employer: string | null;
  year_level: number | null;
  major: string | null;
  graduation_year: number | null;
  shirt_size: string | null;
  dietary_restriction: string | null;
  competition_experience: string | null;
  volunteer_experience: string | null;
}

export interface MembershipCoordinatorUpdate {
  notes?: string | null;
  person?: MembershipPersonWrite;
  /** False on a guest emails them an invitation right away. */
  is_guest?: boolean;
}

/** Matches MembershipUpdateResponse. */
export interface MembershipUpdated extends MembershipFull {
  /** Null unless the edit invited a guest. */
  invite_result: "queued" | "undeliverable" | null;
}

export type MemberInviteResult =
  | "queued"
  | "undeliverable"
  /** Invited in the last 24 hours, or still queued. */
  | "recently_invited"
  | "not_pending"
  /** `detail` says why. */
  | "cannot_invite"
  | "outranked"
  | "not_found";

export interface MemberInvite {
  membership_id: number;
  result: MemberInviteResult;
  detail: string | null;
}

/** Who besides pending members to invite; `guest` leaves out people who declined. */
export type InviteInclude = "guest" | "declined";

// Matches MembershipMeResponse — GET /members/me/, the caller's own row plus
// what they may do here. The membership data is identical to what
// manage_members reads about someone else; only the extras below differ.
export interface MembershipMe extends MembershipBase {
  is_owner: boolean;
  permissions: Permission[];
  // True while the tournament collects an age flag and this non-owner member
  // hasn't answered yet — drives the blocking consent modal.
  needs_age_consent: boolean;
  // True while they owe an onboarding step and hold no tournament permission.
  needs_onboarding: boolean;
  // Invited and hasn't accepted; drives the blocking accept-or-leave modal, which comes before
  // the age prompt.
  needs_acceptance: boolean;
}

// Matches MemberSummaryResponse — GET /members/summary/, manage_members.
// Counts only; the roster is where the people are.
export interface MemberSummaryAvailabilityOption {
  option_id: string;
  label: string;
  confirmed: number;
  interested: number;
}

export interface MemberSummaryTrack {
  track_id: number;
  name: string;
  confirmed: number;
  interested: number;
  declined: number;
  pending: number;
  // Each member counts once, under the largest option their shifts fully
  // cover — an all-day volunteer isn't also counted as morning.
  availability: MemberSummaryAvailabilityOption[];
}

export interface MemberSummary {
  member_count: number;
  // null when the tournament has no live onboarding steps.
  onboarding: { steps: number; completed: number; started: number } | null;
  tracks: MemberSummaryTrack[];
}

// Matches build_filter_options — every value is a {value,label} pair whose
// `value` is exactly what the matching query param takes.
export interface MemberFilterOptions {
  tracks: FilterOptionItem[];
  // Tracks whose Discord server is built with lobot in it.
  discord_servers: FilterOptionItem[];
  // Shifts grouped by their track — the param value is "{trackId}:{shiftId}"
  // (or ":__any__"). Named for the group, not the day, since two sites can
  // run the same Saturday.
  shift_days: FilterOptionGroup[];
  lunch_categories: FilterOptionGroup[];
  custom_fields: CustomFieldFilterOption[];
  event_preferences: FilterOptionGroup[];
  // Per track, the events a member can be assigned to there.
  assignments: FilterOptionGroup[];
  competition_events: FilterOptionItem[];
  volunteer_events: FilterOptionItem[];
  // Schools' short names and employers, merged where they read the same.
  affiliations: FilterOptionItem[];
  // The ways anyone here joined.
  join_methods: MembershipSource[];
  collect_is_over_18: boolean;
  collect_is_over_21: boolean;
  // Whether there are onboarding steps to filter by.
  has_onboarding: boolean;
}

export interface FilterOptionItem {
  value: string;
  label: string;
}

// A custom response key: the question types forms asked it as, and the
// options of its choice questions, merged by stored value.
export interface CustomFieldFilterOption {
  value: string;
  label: string;
  question_types: string[];
  options: FilterOptionItem[];
  has_other: boolean;
}

// A paired filter's left half (a day, a lunch category, an event-preference
// question) carrying the right halves it can be narrowed to. The query param
// takes them joined: "{group}:{option}", or "{group}:__any__" for a group
// added but not yet narrowed.
export interface FilterOptionGroup {
  value: string;
  label: string;
  options: FilterOptionItem[];
}

export interface MembersQuery {
  // Drops the surface's hidden items and, without `fields`, decides which groups the rows carry.
  surface?: string;
  // Omit for everything (or what `surface` implies); [] for identity only.
  fields?: MembershipField[];
  filter?: FilterGroup;
  role_id?: number;
  exclude_role_id?: number;
  max_rank?: number;
}

export const membersApi = {
  query: (tournamentId: number, { filter, ...body }: MembersQuery = {}) =>
    api.post<MembershipFull[]>(`/tournaments/${tournamentId}/members/query/`, {
      ...body,
      ...(filter && filter.conditions.length > 0 ? { filter } : {}),
    }),

  // What the roster's filter modal can offer, derived from what the
  // tournament actually holds.
  filterOptions: (tournamentId: number) =>
    api.get<MemberFilterOptions>(`/tournaments/${tournamentId}/members/filter-options/`),
  summary: (tournamentId: number) =>
    api.get<MemberSummary>(`/tournaments/${tournamentId}/members/summary/`),
  // surface applies display_config's hidden-item filtering server-side for
  // that UI location — omit it to get the unfiltered response.
  get: (tournamentId: number, id: number, surface?: string, fields?: MembershipField[]) => {
    const qs = new URLSearchParams();
    if (surface) qs.set("surface", surface);
    if (fields) qs.set("fields", fields.join(","));
    const suffix = qs.toString() ? `?${qs}` : "";
    return api.get<MembershipFull>(`/tournaments/${tournamentId}/members/${id}/${suffix}`);
  },
  getMe: (tournamentId: number, fields?: MembershipField[]) => {
    const suffix = fields ? `?fields=${fields.join(",")}` : "";
    return api.get<MembershipMe>(`/tournaments/${tournamentId}/members/me/${suffix}`);
  },
  // consent=false removes the caller from the tournament; the response has id=null.
  setAgeDisclosure: (tournamentId: number, consent: boolean) =>
    api.post<MembershipMe>(`/tournaments/${tournamentId}/members/me/age-disclosure/`, { consent }),
  acceptMe: (tournamentId: number, ageDisclosureConsent = false) =>
    api.post<MembershipMe>(`/tournaments/${tournamentId}/members/me/accept/`, {
      age_disclosure_consent: ageDisclosureConsent,
    }),
  leaveMe: (tournamentId: number) => api.delete<void>(`/tournaments/${tournamentId}/members/me/`),
  addGuest: (tournamentId: number, person: MembershipPersonWrite) =>
    api.post<MembershipFull>(`/tournaments/${tournamentId}/members/`, { person }),
  update: (tournamentId: number, id: number, body: Partial<MembershipCoordinatorUpdate>) =>
    api.patch<MembershipUpdated>(`/tournaments/${tournamentId}/members/${id}/`, body),
  /** Each member gets their own result; only `queued` ones are emailed. */
  invite: (tournamentId: number, membershipIds: number[], include: InviteInclude[]) =>
    api.post<MemberInvite[]>(`/tournaments/${tournamentId}/members/invites/`, {
      membership_ids: membershipIds,
      include,
    }),
  delete: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/members/${id}/`),
  // A grant has to say where it applies: exactly one of `track_id` or
  // `is_tournament_wide`. The flag is explicit rather than inferred from a
  // missing track_id — a forgotten field would otherwise silently grant a
  // permission-bearing role across the whole tournament.
  updateRoles: (
    tournamentId: number,
    membershipId: number,
    body: { add?: number[]; remove?: number[] } & (
      | { track_id: number; is_tournament_wide?: false }
      | { is_tournament_wide: true; track_id?: null }
    ),
  ) =>
    api.patch<MembershipFull>(`/tournaments/${tournamentId}/members/${membershipId}/roles/`, body),
};

// -------------------------------------------------------------------------
// Tournament Roles — nested under /tournaments/{id}/roles/
// -------------------------------------------------------------------------
// Matches ALL_PERMISSIONS in app/core/tournament/permissions.py
export type Permission =
  | "manage_tournament"
  | "manage_roles"
  | "manage_members"
  | "manage_events"
  | "manage_invites"
  | "manage_forms"
  | "manage_discord";

export const ALL_PERMISSIONS: Permission[] = [
  "manage_tournament",
  "manage_roles",
  "manage_members",
  "manage_events",
  "manage_invites",
  "manage_forms",
  "manage_discord",
];

export const PERMISSION_INFO: Record<Permission, { label: string; description: string }> = {
  manage_tournament: {
    label: "Manage Tournament",
    description: "Edit tournament settings and view the audit log.",
  },
  manage_roles: {
    label: "Manage Roles",
    description: "Create, edit, and delete role definitions, and reorder rank.",
  },
  manage_members: {
    label: "Manage Members",
    description: "View and manage the member roster, and assign roles to members.",
  },
  manage_events: {
    label: "Manage Events",
    description:
      "Create and manage events, assign events to buildings, add event shifts, and manage event start and end times.",
  },
  manage_invites: {
    label: "Manage Invites",
    description: "Create invite links to the tournament and manage existing ones.",
  },
  manage_forms: {
    label: "Manage Forms",
    description: "Create and edit forms, and manage their published state.",
  },
  manage_discord: {
    label: "Manage Discord",
    description:
      "Add lobot to Discord servers, and build, reset, and sync them. In Discord, members with this role are staff and see every channel.",
  },
};

export interface RoleDefinition {
  label: string;
  permissions: Permission[];
  rank: number;
  torus_role?: TorusRole | null;
  duosmium_role?: DuosmiumRole | null;
}

// Matches RoleBulkReorder — final ranks are computed client-side by the
// drag-and-drop preview, the backend only rank-bound checks and writes them.
export interface RoleRankAssignment {
  role_id: number;
  rank: number;
}

export const rolesApi = {
  list: (tournamentId: number) =>
    api.get<RoleWithMemberCount[]>(`/tournaments/${tournamentId}/roles/`),
  create: (tournamentId: number, body: RoleDefinition) =>
    api.post<RoleWithMemberCount>(`/tournaments/${tournamentId}/roles/`, body),
  update: (tournamentId: number, id: number, body: Partial<RoleDefinition>) =>
    api.patch<RoleWithMemberCount>(`/tournaments/${tournamentId}/roles/${id}/`, body),
  delete: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/roles/${id}/`),
  applyTemplate: (tournamentId: number) =>
    api.post<RoleWithMemberCount[]>(`/tournaments/${tournamentId}/roles/apply-template/`, {}),
  reorderBulk: (tournamentId: number, roles: RoleRankAssignment[]) =>
    api.patch<RoleWithMemberCount[]>(`/tournaments/${tournamentId}/roles/reorder-bulk/`, { roles }),
};

// -------------------------------------------------------------------------
// Invites — nested under /tournaments/{id}/join-codes/ (backend route name
// unchanged; "invite" is the frontend-facing term)
// -------------------------------------------------------------------------
export interface InviteRole {
  id: number;
  label: string;
  // The role gained permissions after it was attached, so joining skips it.
  has_permissions: boolean;
}

export interface Invite {
  id: number;
  code: string;
  label: string | null;
  expires_at: string | null;
  created_at: string;
  use_count: number;
  creator: PersonRef;
  roles: InviteRole[];
}

export interface InviteCreate {
  label?: string | null;
  expires_in_hours?: number | null;
  role_ids?: number[];
}

export interface InviteUpdate {
  label?: string | null;
  add_hours?: number | null;
  role_ids?: number[];
}

export interface InviteEmailResponse {
  queued: string[];
  // Addresses that bounced or reported spam before, which are never emailed.
  failed: string[];
}

// -------------------------------------------------------------------------
// Discord — per-track server links, under /tournaments/{id}/tracks/{track_id}/discord/
// -------------------------------------------------------------------------
export type DiscordCategoryGrouping = "building" | "zone" | "category" | "format";

// Matches DiscordLinkResponse. guild_id is a string: Discord ids exceed JS integer precision.
export interface DiscordLink {
  guild_id: string;
  guild_name: string | null;
  merge_divisions: boolean;
  category_grouping: DiscordCategoryGrouping;
  installed_by_name: string | null;
  built_at: string | null;
  bot_removed_at: string | null;
  last_build_at: string | null;
  last_build_status: string | null;
  last_build_error: string | null;
  last_sync_error: string | null;
  // The last sync succeeded but skipped something, such as roles above the bot's.
  last_sync_warning: string | null;
  created_at: string;
}

export interface DiscordTrackStatus {
  track_id: number;
  link: DiscordLink | null;
}

// Matches DiscordBuildPreview: a dry run of the build, grouped under headings.
export interface DiscordBuildPreview {
  groups: { title: string; items: string[] }[];
  warnings: string[];
  blockers: string[];
  preview_token: string | null;
}

export interface DiscordLinkSettings {
  merge_divisions: boolean;
  category_grouping: DiscordCategoryGrouping;
}

export const discordApi = {
  // 404 when Discord is off on this deployment.
  status: (tournamentId: number, trackId: number) =>
    api.get<DiscordTrackStatus>(`/tournaments/${tournamentId}/tracks/${trackId}/discord/`),
  update: (tournamentId: number, trackId: number, body: Partial<DiscordLinkSettings>) =>
    api.patch<DiscordTrackStatus>(`/tournaments/${tournamentId}/tracks/${trackId}/discord/`, body),
  unlink: (tournamentId: number, trackId: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/tracks/${trackId}/discord/`),
  previewBuild: (tournamentId: number, trackId: number, reset: boolean) =>
    api.post<DiscordBuildPreview>(`/tournaments/${tournamentId}/tracks/${trackId}/discord/build/`, {
      reset,
      dry_run: true,
    }),
  // Starts the build in the background; poll status() for last_build_status.
  startBuild: (tournamentId: number, trackId: number, reset: boolean, previewToken: string) =>
    api.post<DiscordTrackStatus>(`/tournaments/${tournamentId}/tracks/${trackId}/discord/build/`, {
      reset,
      dry_run: false,
      preview_token: previewToken,
    }),
  // A full navigation, not fetch: the backend redirects to Discord's bot install screen.
  installUrl: (tournamentId: number, trackId: number, settings: DiscordLinkSettings) =>
    `/api/proxy/tournaments/${tournamentId}/tracks/${trackId}/discord/install?${new URLSearchParams(
      {
        merge_divisions: String(settings.merge_divisions),
        category_grouping: settings.category_grouping,
      },
    )}`,
};

export const invitesApi = {
  list: (tournamentId: number) => api.get<Invite[]>(`/tournaments/${tournamentId}/join-codes/`),
  create: (tournamentId: number, body: InviteCreate) =>
    api.post<Invite>(`/tournaments/${tournamentId}/join-codes/`, body),
  update: (tournamentId: number, id: number, body: InviteUpdate) =>
    api.patch<Invite>(`/tournaments/${tournamentId}/join-codes/${id}/`, body),
  // Deactivates the invite (one-way) — does not delete the row, history stays visible via GET.
  deactivate: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/join-codes/${id}/`),
  sendEmails: (tournamentId: number, id: number, emails: string[]) =>
    api.post<InviteEmailResponse>(`/tournaments/${tournamentId}/join-codes/${id}/emails/`, {
      emails,
    }),
};

// -------------------------------------------------------------------------
// Audit log — /tournaments/{id}/audit-log/. Keyset-paginated (before_id/
// limit, not page=) — pass the response's next_before_id back for the next
// page; null means no more results.
// -------------------------------------------------------------------------
export interface AuditLogEntry {
  id: number;
  tournament_id: number;
  action: string;
  target_type: string | null;
  target_id: number | null;
  extra_data: Record<string, unknown> | null;
  created_at: string;
  // The actor's membership in this tournament — falls back to the bare user
  // when they have none (e.g. a site admin acting without ever joining).
  actor: PersonRef;
  // Copied when the entry was written; the name is the fallback once the
  // actor's account is deleted and `actor` carries no name.
  actor_name: string | null;
  actor_email: string | null;
  // Current role state — populated only when target_type === "role" and the
  // role still exists (null for role_deleted, and for role_updated's
  // bulk-reorder variant, which has no single target_id).
  role: Role | null;
}

export interface AuditLogPage {
  items: AuditLogEntry[];
  next_before_id: number | null;
}

export interface AuditLogActor {
  actor: PersonRef;
  // Total entries this actor has in this tournament's log — sorted
  // most-active first by the backend, feeds the "Filter by User" dropdown.
  count: number;
}

export interface AuditLogParams {
  limit?: number;
  before_id?: number;
  action?: string;
  target_type?: string;
  target_id?: number;
  actor_id?: number;
  q?: string;
  filter?: FilterGroup;
  since?: string;
  until?: string;
}

// Matches TournamentEmailRead: an invite code or a member invitation the tournament emailed.
export interface TournamentEmail {
  // Null on some older invitations, which didn't record it.
  email: string | null;
  name: string | null;
  purpose: "join_code" | "import" | "members" | "switch";
  // "sent" means the email provider accepted it, not that it was delivered.
  status: "queued" | "sent" | "failed" | "bounced" | "complained";
  sender: PersonRef;
  sender_name: string | null;
  // When it was sent or failed, or queued if it's still waiting.
  at: string;
  join_code: string | null;
  join_code_label: string | null;
  form_name: string | null;
}

export interface TournamentEmailPage {
  items: TournamentEmail[];
  next_before: string | null;
}

// Matches DataExportLog: an export the browser just copied or downloaded.
export interface DataExportLog {
  preset: string;
  track?: string;
  role?: string;
  division?: string;
  output: ExportOutput;
  fields: MembershipField[];
  columns?: string[];
}

/** Adds an audit log filter, whose days are the viewer's, as the log's times are. */
function setAuditFilter(qs: URLSearchParams, filter: FilterGroup | undefined) {
  if (!filter || filter.conditions.length === 0) return;
  qs.set("filter", JSON.stringify(filter));
  qs.set("time_zone", deviceTimeZone());
}

export const auditLogApi = {
  list: (tournamentId: number, params: AuditLogParams = {}) => {
    const qs = new URLSearchParams();
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.before_id !== undefined) qs.set("before_id", String(params.before_id));
    if (params.action) qs.set("action", params.action);
    if (params.target_type) qs.set("target_type", params.target_type);
    if (params.target_id !== undefined) qs.set("target_id", String(params.target_id));
    if (params.actor_id !== undefined) qs.set("actor_id", String(params.actor_id));
    if (params.q) qs.set("q", params.q);
    setAuditFilter(qs, params.filter);
    if (params.since) qs.set("since", params.since);
    if (params.until) qs.set("until", params.until);
    return api.get<AuditLogPage>(`/tournaments/${tournamentId}/audit-log/?${qs.toString()}`);
  },
  actors: (tournamentId: number) =>
    api.get<AuditLogActor[]>(`/tournaments/${tournamentId}/audit-log/actors/`),
  emails: (
    tournamentId: number,
    params: { limit: number; before?: string; q?: string; filter?: FilterGroup },
  ) => {
    const qs = new URLSearchParams({ limit: String(params.limit) });
    if (params.before) qs.set("before", params.before);
    if (params.q) qs.set("q", params.q);
    setAuditFilter(qs, params.filter);
    return api.get<TournamentEmailPage>(
      `/tournaments/${tournamentId}/audit-log/emails/?${qs.toString()}`,
    );
  },
  logExport: (tournamentId: number, data: DataExportLog) =>
    api.post<void>(`/tournaments/${tournamentId}/audit-log/exports/`, data),
};

// -------------------------------------------------------------------------
// Admin — Security log
// -------------------------------------------------------------------------
// Matches AdminSecurityLogEntry.
export interface AdminSecurityLogEntry {
  id: number;
  action: string;
  extra_data: Record<string, unknown> | null;
  // Null once the account is deleted; the names and emails stay.
  user_id: number | null;
  user_name: string | null;
  user_email: string;
  actor_id: number | null;
  actor_name: string | null;
  actor_email: string;
  by_admin: boolean;
  // The admin's. Always null for what a user did themselves.
  ip_address: string | null;
  user_agent: string | null;
  created_at: string;
}

interface LogParams {
  limit: number;
  before_id?: number;
  q?: string;
  filter?: FilterGroup;
}

function logQuery(params: LogParams): URLSearchParams {
  const qs = new URLSearchParams({ limit: String(params.limit) });
  if (params.before_id !== undefined) qs.set("before_id", String(params.before_id));
  if (params.q) qs.set("q", params.q);
  setAuditFilter(qs, params.filter);
  return qs;
}

export const adminSecurityLogApi = {
  list: (params: LogParams) =>
    api.get<{ items: AdminSecurityLogEntry[]; next_before_id: number | null }>(
      `/admin/security-log/?${logQuery(params).toString()}`,
    ),
};

// -------------------------------------------------------------------------
// Admin — Emails
// -------------------------------------------------------------------------
// Matches AdminEmailRead: one email to one recipient.
export interface AdminEmail {
  id: number;
  email: string;
  name: string | null;
  subject: string;
  // The backend's EmailKind. Null on emails from before it was recorded.
  kind: string | null;
  // "skipped" means it was never sent; `error` says why.
  status: TournamentEmail["status"] | "skipped";
  error: string | null;
  created_at: string;
  // Null while it's queued.
  finished_at: string | null;
  // Null for a test of an announcement.
  announcement_id: number | null;
  // The tournament that sent it, or that NEXUS's own email is about. Null for an account email.
  tournament_id: number | null;
  tournament_name: string | null;
  // Whether the tournament's staff sent it, rather than NEXUS.
  from_tournament: boolean;
  // Null when NEXUS sent it, as are the invite and form, and once the sender's account is deleted.
  sender_id: number | null;
  sender_name: string | null;
  join_code: string | null;
  join_code_label: string | null;
  form_id: string | null;
  form_name: string | null;
}

// Matches BlockedEmailRead: an address that bounced or reported spam.
export interface BlockedEmail extends EmailSuppression {
  id: number;
  email: string;
  // The account that has the address, if one does.
  account: { id: number; name: string | null } | null;
}

export const adminEmailsApi = {
  list: (params: LogParams) =>
    api.get<{ items: AdminEmail[]; next_before_id: number | null }>(
      `/admin/emails/?${logQuery(params).toString()}`,
    ),
  /** Across every tournament and account, out of the SES account's quota. */
  usage: () => api.get<EmailUsageCount>("/admin/emails/usage/"),
  listBlocked: (params: Omit<LogParams, "filter">) =>
    api.get<{ items: BlockedEmail[]; next_before_id: number | null }>(
      `/admin/emails/blocked/?${logQuery(params).toString()}`,
    ),
  allowBlocked: (id: number) => api.delete<void>(`/admin/emails/blocked/${id}/`),
};

// -------------------------------------------------------------------------
// Admin — Announcements
// -------------------------------------------------------------------------
export interface AnnouncementContent {
  subject: string;
  heading: string;
  // Markdown, in lib/markdown.ts's "rich" subset.
  body: string;
  // Both or neither.
  button_label: string | null;
  button_url: string | null;
}

// Matches AnnouncementRead: an email sent to every active user.
export interface Announcement extends AnnouncementContent {
  id: number;
  recipient_count: number;
  // Null once the sender's account is deleted.
  sender_id: number | null;
  sender_name: string | null;
  created_at: string;
}

export interface AnnouncementAudience {
  recipient_count: number;
  emails_left: number;
}

export const adminAnnouncementsApi = {
  list: (params: Omit<LogParams, "q" | "filter">) =>
    api.get<{ items: Announcement[]; next_before_id: number | null }>(
      `/admin/announcements/?${logQuery(params).toString()}`,
    ),
  audience: () => api.get<AnnouncementAudience>("/admin/announcements/audience/"),
  preview: (content: AnnouncementContent) =>
    api.post<{ html: string }>("/admin/announcements/preview/", content),
  /** Emails only the signed-in admin. */
  sendTest: (content: AnnouncementContent) => api.post<void>("/admin/announcements/test/", content),
  /** Needs a step-up code. Sending a `send_key` again emails no one. */
  send: (content: AnnouncementContent & { send_key: string }) =>
    api.post<Announcement>("/admin/announcements/", content),
};

// -------------------------------------------------------------------------
// Setup checklist — /tournaments/{id}/setup-checklist/
// -------------------------------------------------------------------------
export interface SetupChecklistItem {
  item_key: string;
  label: string;
  status: "not_started" | "complete";
}

export interface SetupChecklistResponse {
  items: SetupChecklistItem[];
  completed_count: number;
  total_count: number;
}

export const setupChecklistApi = {
  get: (tournamentId: number) =>
    api.get<SetupChecklistResponse>(`/tournaments/${tournamentId}/setup-checklist/`),
};

// -------------------------------------------------------------------------
// Join — single redemption entry point shared by tournament & chapter codes
// -------------------------------------------------------------------------
export interface JoinRedeemResponse {
  type: "tournament" | "chapter";
  target_id: number;
  membership_id: number;
}

// GET /join/preview/ — discriminated on `type`, mirrors the backend's
// JoinPreviewTournament/JoinPreviewChapter split.
export interface JoinPreviewTournament extends TournamentPublic {
  type: "tournament";
  target_id: number;
  // Labels of the roles joining grants.
  roles: string[];
}

export interface JoinPreviewChapter {
  type: "chapter";
  target_id: number;
}

export type JoinPreviewResponse = JoinPreviewTournament | JoinPreviewChapter;

export const joinApi = {
  redeem: (code: string, ageDisclosureConsent = false) =>
    api.post<JoinRedeemResponse>(`/join/?code=${encodeURIComponent(code)}`, {
      age_disclosure_consent: ageDisclosureConsent,
    }),
  preview: (code: string) =>
    api.get<JoinPreviewResponse>(`/join/preview/?code=${encodeURIComponent(code)}`),
};

// -------------------------------------------------------------------------
// Forms — see backend/docs/form-question-types-reference.md for the full
// question_type/config/reserved-field_key shape reference this mirrors.
// -------------------------------------------------------------------------
export type FormQuestionType =
  | "acknowledgment"
  | "single_select_radio"
  | "single_select_dropdown"
  | "multi_select_checkbox"
  | "ranked_choice"
  | "short_text"
  | "long_text"
  | "grid_single"
  | "grid_multiple";

export type FormStatus = "draft" | "published" | "archived";
export type FormOwnerType = "tournament" | "chapter";
/** An import form is filled only by imports: never published, and its responses are read-only. */
export type FormKind = "standard" | "import";

// value is normally TD-facing display text; for an entity-backed reserved
// field_key (availability → TournamentShift ids, event_preference →
// TournamentEvent ids) it's the raw list[int] while editing, but GET
// /forms/{id}/ (non-raw) resolves it server-side into ResolvedShiftOption[]/
// ResolvedEventOption[] instead — see resolve_field_options in
// backend/app/core/form/__init__.py.
export interface FormFieldOption {
  option_id: string;
  value:
    | string
    | number[]
    | TrackStatusAssignment[]
    | AvailabilityTrackStatusValue
    | ResolvedTrackStatusAssignment[]
    | ResolvedShiftOption[]
    | ResolvedEventOption[];
  label: string;
  is_archived?: boolean;
  /** The respondent types their own answer in place of picking this option's label. */
  is_other?: boolean;
  // single_select_radio/dropdown only — mutually exclusive with each other.
  next_field_id?: string | null;
  action?: "submit_form" | null;
}

export type TrackStatus = "interested" | "confirmed" | "declined";
export interface TrackStatusAssignment {
  id: number;
  status: TrackStatus;
}
export interface ResolvedTrackStatusAssignment extends TrackStatusAssignment {
  name: string;
}
export interface AvailabilityTrackStatusValue {
  shift_ids?: number[];
  shifts?: ResolvedShiftOption[];
  /** The statuses this option sets — on any of the tournament's tracks, not
   *  only the one in the field's key. */
  track_statuses: TrackStatusAssignment[];
}

// value shape after GET-time resolution for availability/event_preference —
// one entry per grouped entity, kept separate rather than collapsed.
export interface ResolvedShiftOption {
  id: number;
  label: string;
  start: string;
  end: string;
}

export interface ResolvedEventOption {
  id: number;
  name: string;
  division: string;
}

export interface FormFieldConfig {
  required?: boolean;
  confirm_label?: string;
  options?: FormFieldOption[];
  ranks?: number;
  /** ranked_choice, when required: every rank must be filled, else at least one. Omitted means true. */
  require_all_ranks?: boolean;
  max_length?: number;
  // single_select_radio and multi_select_checkbox only — long option labels
  // don't fit ButtonGroup's pill layout well, so the TD can fall back to a
  // plain radio/checkbox list. single_select_dropdown has no equivalent
  // (always a closed Dropdown control, not a style choice).
  display_style?: "buttons" | "list";
  track_status_enabled?: boolean;
  /** Availability only: append each option's shift times. Omitted means shown. */
  show_shift_times?: boolean;
  /** Grids only. Archived ones stay so past answers keep their labels. */
  rows?: FormFieldOption[];
  columns?: FormFieldOption[];
  /** grid_single only: each column may be picked in at most one row. */
  one_per_column?: boolean;
}

export interface FormField {
  id: string;
  form_id: string;
  field_key: string;
  order: number;
  label: string;
  description: string | null;
  question_type: FormQuestionType;
  is_archived: boolean;
  config: FormFieldConfig | null;
  created_at: string;
  updated_at: string;
  /** Builder state for an import form's questions, merged in from importsApi.getSettings: no
   *  form read carries it. Undefined on every other form. */
  import_mapping?: ImportMapping | null;
}

// One entry in a PUT .../fields/ bulk-update payload — the full target state
// for one question. `id` omitted = create. `id` present names an existing
// field, archived ones included: naming an archived field unarchives it.
// Omitting `field_key` on an update leaves the key alone; sending one renames.
// See BulkFieldEntry in backend/app/schemas/form.py.
export interface FormFieldInput {
  id?: string;
  field_key?: string;
  label: string;
  description?: string | null;
  question_type: FormQuestionType;
  config?: FormFieldConfig | null;
  /** Import forms only. Omitted or null, the question takes no data. */
  import_mapping?: ImportMapping | null;
}

/** A key live on one or more forms. Forms may share a key; a member's latest answer to it wins. */
export interface FieldKeyUsage {
  field_key: string;
  forms: { id: string; name: string }[];
}

/** Holds any (or all) of `ids`; `inverse` flips the result. */
export interface RolePrerequisite {
  ids: number[];
  match: "any" | "all";
  inverse: boolean;
}

/** Every condition must pass. */
export interface TournamentFormPrerequisites {
  roles: RolePrerequisite[];
}

/** The member-facing event shape (?public=true), and what any response embeds
 *  when it needs to name an event — an assignment, say. Still not the staff
 *  shape: no building/room/floor, no volunteers_needed. */
export interface TournamentEventMember {
  id: number;
  name: string | null;
  division: string | null;
  event_type: string;
  format: EventFormat | null;
  has_impound: boolean;
  has_self_schedule: boolean;
  shifts: TournamentShiftBase[];
}

/** The assigned member, plus what an event's 18+ / 21+ staffing needs. Each
 *  flag is null unless the tournament collects it and the member consented —
 *  null is unknown, never "under". */
export interface AssignmentMemberRef extends PersonNameRef {
  is_over_18: boolean | null;
  is_over_21: boolean | null;
}

/** One member staffing one event in one role, optionally within one shift.
 *  The same shape from the assignments collection, from a write, and nested
 *  on a membership under `fields=assignments`. */
export interface Assignment {
  id: number;
  event: TournamentEventMember;
  member: AssignmentMemberRef;
  /** PersonRole, not the full role: permissions and rank are the tournament's
   *  authorization model and have no business on a staffing chip. */
  role: PersonRole;
  /** Null means genuinely unpinned — test writing has no shifts at all. */
  shift: TournamentShiftBase | null;
  /** Never null, unlike the shift: every row is for a track. A pinned row
   *  repeats what its shift says; an unpinned one carries the only record of
   *  which of an event's workstreams it belongs to. */
  track: TournamentTrackRef;
  created_at: string;
  updated_at: string;
}

/** A track reduced to naming it — mirrors TournamentTrackRef on the server. */
export interface TournamentTrackRef {
  id: number;
  name: string;
  is_primary: boolean;
}

export interface FlowStep {
  form_id: string;
  name: string;
  status: FormStatus;
  completed: boolean;
  /** Onboarding: on the member's path. Other forms: their roles pass the prerequisites. */
  applies: boolean;
}

/** One member's forms as a manager previews them, drafts included. */
export interface MemberFormFlow {
  exempt_from_onboarding: boolean;
  /** Still owes a published onboarding step, so other forms wait. */
  held_to_onboarding: boolean;
  onboarding: FlowStep[];
  forms: FlowStep[];
}

export interface MemberForm {
  id: string;
  name: string;
  title: string | null;
  description: string | null;
  status: FormStatus;
  kind: FormKind;
  is_onboarding: boolean;
  completed: boolean;
  eligible: boolean;
  /** Whether a completed response can be revised — drives the Edit button. */
  allow_response_edits: boolean;
}

export interface Form {
  id: string;
  name: string;
  title: string | null;
  description: string | null;
  status: FormStatus;
  kind: FormKind;
  owner_type: FormOwnerType;
  tournament_id: number | null;
  chapter_id: number | null;
  /** null once the creator's account is deleted. */
  created_by: number | null;
  /** Members may revise their answers after submitting. */
  allow_response_edits: boolean;
  created_at: string;
  updated_at: string;
  response_count: number;
  prerequisites: TournamentFormPrerequisites | null;
  /** Step number in the onboarding sequence; null when the form isn't one. */
  onboarding_order: number | null;
  fields: FormField[];
  /** null for a chapter form — there's no tournament to be archived. */
  tournament_is_archived: boolean | null;
  /** The tournament's IANA timezone; null for a chapter form. */
  tournament_timezone: string | null;
}

// Matches ChapterMemberResponse — no chapter dashboard exists yet, so this
// exists only to type FormListItem.creator for chapter-owned forms.
export interface ChapterMember extends UserSlim {
  membership_id: number;
  role: string;
  joined_at: string;
}

// GET /tournaments/{id}/forms/ and /chapters/{id}/forms/ — a lighter row
// shape than Form: no fields array, and creator resolved server-side the
// same way Invite.creator/AuditLogEntry.actor are.
export interface FormListItem {
  id: string;
  name: string;
  title: string | null;
  description: string | null;
  status: FormStatus;
  kind: FormKind;
  owner_type: FormOwnerType;
  tournament_id: number | null;
  chapter_id: number | null;
  creator: PersonRef;
  allow_response_edits: boolean;
  created_at: string;
  updated_at: string;
  response_count: number;
  prerequisites: TournamentFormPrerequisites | null;
  /** Step number in the onboarding sequence; null when the form isn't one. */
  onboarding_order: number | null;
}

export interface FormCreateInput {
  name: string;
  title?: string | null;
  description?: string | null;
  owner_type: FormOwnerType;
  tournament_id?: number | null;
  chapter_id?: number | null;
}

export interface FormUpdateInput {
  name?: string;
  title?: string;
  description?: string;
  status?: FormStatus;
  allow_response_edits?: boolean;
}

export interface FormAnswer {
  id: string;
  field_id: string;
  value: unknown;
}

export interface FormAnswerInput {
  field_id: string;
  value: unknown;
}

export interface FormResponse {
  id: string;
  form_id: string;
  /** The respondent: a membership on a tournament form, a user on a chapter form. */
  membership_id: number | null;
  user_id: number | null;
  submitted_at: string;
  updated_at: string;
  answers: FormAnswer[];
}

/** Who submitted a response — matches FormRespondentRead. Managers only. */
export interface FormRespondent extends PersonNameRef {
  email: string;
}

/** GET /forms/{id}/responses/ — the managers' view, adding who answered. */
export interface FormResponseManager extends FormResponse {
  respondent: FormRespondent;
}

// Matches OnboardingFormRead — a tournament form selected into the ordered
// member onboarding sequence.
export interface OnboardingForm extends FormListItem {
  order: number | null;
}

export interface TournamentOnboardingProgress {
  next_form_id: string | null;
  onboarded_at: string | null;
}

// Matches AdminDiscordLink.
export interface AdminDiscordLink extends DiscordLink {
  tournament_id: number;
  tournament_name: string;
  /** null while the tournament has no dates. */
  tournament_year: number | null;
  track_id: number;
  track_name: string;
  build_running: boolean;
  sync_running: boolean;
}

// Matches AdminDiscordServer.
export interface AdminDiscordServer {
  guild_id: string;
  name: string | null;
  icon_url: string | null;
  /** Whether lobot is in the server; null when Discord is off or couldn't be reached. */
  in_server: boolean | null;
  link: AdminDiscordLink | null;
}

export interface AdminDiscordServers {
  discord_enabled: boolean;
  /** Discord didn't answer, so only linked servers are listed. */
  discord_unreachable: boolean;
  servers: AdminDiscordServer[];
}

export const adminDiscordApi = {
  // GET /admin/discord/servers/ — lobot's servers and every linked one, linked first
  servers: () => api.get<AdminDiscordServers>("/admin/discord/servers/"),
};

export const formsApi = {
  listForTournament: (tournamentId: number) =>
    api.get<FormListItem[]>(`/tournaments/${tournamentId}/forms/`),
  listMineForTournament: (tournamentId: number) =>
    api.get<MemberForm[]>(`/tournaments/${tournamentId}/forms/me/`),
  listForChapter: (chapterId: number) => api.get<FormListItem[]>(`/chapters/${chapterId}/forms/`),
  // Every live field_key on this tournament's forms, with the forms using it —
  // the builder's key picker suggests reusing them.
  listFieldKeysForTournament: (tournamentId: number) =>
    api.get<FieldKeyUsage[]>(`/tournaments/${tournamentId}/forms/field-keys/`),
  updatePrerequisites: (
    tournamentId: number,
    formId: string,
    prerequisites: TournamentFormPrerequisites,
  ) =>
    api.patch<Form>(`/tournaments/${tournamentId}/forms/${formId}/prerequisites/`, prerequisites),
  memberFlow: (tournamentId: number, membershipId: number) =>
    api.get<MemberFormFlow>(
      `/tournaments/${tournamentId}/forms/flow/?membership_id=${membershipId}`,
    ),
  previewPrerequisites: (tournamentId: number, prerequisites: TournamentFormPrerequisites) =>
    api.post<PersonRef[]>(
      `/tournaments/${tournamentId}/forms/prerequisites/preview/`,
      prerequisites,
    ),
  createForTournament: (
    tournamentId: number,
    body: { name: string; title?: string | null; description?: string | null },
  ) =>
    api.post<Form>(`/tournaments/${tournamentId}/forms/`, {
      ...body,
      owner_type: "tournament",
      tournament_id: tournamentId,
    }),
  createForChapter: (
    chapterId: number,
    body: { name: string; title?: string | null; description?: string | null },
  ) =>
    api.post<Form>(`/chapters/${chapterId}/forms/`, {
      ...body,
      owner_type: "chapter",
      chapter_id: chapterId,
    }),
  // Renders with option values already resolved (availability/event_preference) —
  // for a respondent-facing view, not the builder. Archived questions are
  // included in their slot; skip them anywhere the form is filled out.
  get: (formId: string) => api.get<Form>(`/forms/${formId}/`),
  // Unresolved — option `value` comes back exactly as stored (plain
  // shift/event ids, not `get`'s hydrated {id, label, start, end} objects),
  // which is what the builder needs since it's what PUT .../fields/ expects
  // back. Using `get`'s hydrated shape here would round-trip into a 422 the
  // moment an untouched entity-backed option got saved again.
  // Manager-only — 403s for anyone without manage access to the form.
  getForEdit: (formId: string) => api.get<Form>(`/forms/${formId}/?raw=true`),
  update: (formId: string, body: FormUpdateInput) => api.patch<Form>(`/forms/${formId}/`, body),
  // 409s if the form has any responses — check response_count client-side first.
  delete: (formId: string) => api.delete<void>(`/forms/${formId}/`),
  // Full ordered target field list — see FormFieldInput and
  // backend/docs/form-edit-lifecycle.md.
  //
  // The submitted config is authoritative, options included. An existing
  // option must be echoed back by its option_id — send it with
  // `is_archived: true` to archive it (stops being offered, past answers stay
  // valid); leave it out entirely and it's *invalidated*, removed from storage
  // with whoever picked it asked to answer again. Dropping archived options
  // before saving therefore destroys them.
  //
  // A live field omitted from the list is archived; naming an archived field
  // brings it back.
  putFields: (formId: string, fields: FormFieldInput[]) =>
    api.put<FormField[]>(`/forms/${formId}/fields/`, { fields }),
  // Questions taken out of use. Config comes back raw, so an entry can go
  // straight back into putFields — which is how a question is unarchived.
  listArchivedFields: (formId: string) => api.get<FormField[]>(`/forms/${formId}/fields/archived/`),
  // Destroys the question and every answer to it, permanently. Archiving —
  // omitting the field from putFields — is the undoable alternative. 409s
  // while another question's option still branches to this one.
  deleteField: (formId: string, fieldId: string) =>
    api.delete<void>(`/forms/${formId}/fields/${fieldId}/`),
  // First submission only; 409s once a response exists. Later edits go
  // through patchResponse.
  submitResponse: (formId: string, answers: FormAnswerInput[]) =>
    api.post<FormResponse>(`/forms/${formId}/responses/`, { answers }),
  // Edits a submitted response; 403s unless the form allows response edits.
  // Send only the questions being changed; the rest is left alone.
  patchResponse: (formId: string, answers: FormAnswerInput[]) =>
    api.patch<FormResponse>(`/forms/${formId}/responses/me/`, { answers }),
  listResponses: (formId: string) => api.get<FormResponseManager[]>(`/forms/${formId}/responses/`),
  // Manager-only. Answers go with it; roster data the
  // response wrote through (availability, lunch…) stays. 409s on an archived form.
  deleteResponse: (formId: string, responseId: string) =>
    api.delete<void>(`/forms/${formId}/responses/${responseId}/`),
  getMyResponse: (formId: string) => api.get<FormResponse>(`/forms/${formId}/responses/me/`),
};

export type ImportMappingShape = "column" | "grid" | "ranked_rows" | "ranked_cells";

/** Where a column question's cells land besides its answers: the account they match or invite,
 *  the submitted time, or a profile column of an account the import creates. */
export type ImportDestination =
  | "email"
  | "timestamp"
  | "first_name"
  | "last_name"
  | "full_name"
  | "phone"
  | "pronouns"
  | "affiliation"
  | "university"
  | "employer"
  | "student_status"
  | "year_level"
  | "major"
  | "graduation_year"
  | "shirt_size"
  | "dietary_restriction";

export interface ImportColumn {
  header: string;
  /** The option (or grid row) this column fills; unset where the column is the whole question or a rank. */
  option_id?: string | null;
}

/** How one question on an import form reads the source. See ImportMapping in the backend. */
export interface ImportMapping {
  shape: ImportMappingShape;
  columns: ImportColumn[];
  /** ranked_rows only: cell text for rank 1, 2, 3... */
  rank_labels?: string[] | null;
  /** Each destination is one question's. */
  lands_in?: ImportDestination | null;
  /** The question came from the Google Form, so its wording and options stay as the form's. */
  from_google_form?: boolean | null;
}

export interface ImportSource {
  kind: "upload" | "google_sheet";
  file_type?: "csv" | "xlsx" | null;
  spreadsheet_id?: string | null;
  sheet_tab?: string | null;
  /** Set when a Google Form supplied the questions; their option labels are then locked. */
  google_form_id?: string | null;
  /** The source's column headers as last read; every dry run or import refreshes them. */
  headers: string[];
  /** Rows become guests, who never make an account, instead of pending members. */
  as_guests: boolean;
}

export interface ImportSettingsUpdate {
  sheet_tab?: string;
  as_guests?: boolean;
}

export interface ImportSettings {
  source: ImportSource;
  /** By field id. */
  mappings: Record<string, ImportMapping>;
}

export interface ImportProblem {
  /** The spreadsheet row (the header is row 1), or null for a problem with the source. */
  row: number | null;
  email: string | null;
  message: string;
  /** The whole row was left out, not just part of its answers. */
  skipped: boolean;
}

export interface ImportReport {
  dry_run: boolean;
  rows: number;
  imported: number;
  invited_users: number;
  existing_users: number;
  new_memberships: number;
  overwritten_responses: number;
  /** How many of the `invited` people are asked to sign up, and how many to sign in. */
  sign_up_emails: number;
  sign_in_emails: number;
  /** Why a real run would be refused. Only on a dry run. */
  refusal: string | null;
  problems: ImportProblem[];
  people: ImportPerson[];
  held_back: ImportHeldBack[];
  /** A dry run's members-panel reads by row number, for a sample of people or the one asked for. */
  member_previews: Record<number, MembershipFull>;
}

export interface ImportPerson {
  row: number;
  /** Null for a guest row without one. */
  email: string | null;
  /** As the row gives it. */
  name: string;
  new_account: boolean;
  new_member: boolean;
  guest: boolean;
  replaces_response: boolean;
  /** The import emails them an invitation. */
  invited: boolean;
}

/** Someone the import adds or invites only when `addBack` has their key. Otherwise a decliner
 *  stays a guest, and anyone else's row is skipped. */
export interface ImportHeldBack {
  key: string;
  row: number;
  /** Null for a guest row without one. */
  email: string | null;
  name: string;
  reason: "declined" | "removed" | "left";
  added: boolean;
}

/** A file upload or a Google Sheets link: where an import reads its rows. */
export type ImportSourceInput = { file: File } | { sheetUrl: string };

function sourceFormData(source: ImportSourceInput): FormData {
  const data = new FormData();
  if ("file" in source) data.append("file", source.file);
  else data.append("sheet_url", source.sheetUrl);
  return data;
}

export const importsApi = {
  /** 422 when Google imports aren't set up on this server. */
  serviceAccount: (tournamentId: number) =>
    api.get<{ email: string }>(`/tournaments/${tournamentId}/imports/service-account/`),
  /** A CSV has no tabs. */
  tabs: (tournamentId: number, source: ImportSourceInput) =>
    api.post<{ tabs: string[]; selected: string | null }>(
      `/tournaments/${tournamentId}/imports/tabs/`,
      sourceFormData(source),
    ),
  create: (
    tournamentId: number,
    body: {
      name: string;
      source: ImportSourceInput;
      tab?: string | null;
      formUrl?: string | null;
      emailColumn?: string | null;
    },
  ) => {
    const data = sourceFormData(body.source);
    data.append("name", body.name);
    if (body.tab) data.append("tab", body.tab);
    if (body.formUrl) data.append("form_url", body.formUrl);
    if (body.emailColumn) data.append("email_column", body.emailColumn);
    return api.post<Form>(`/tournaments/${tournamentId}/forms/imports/`, data);
  },
  getSettings: (formId: string) => api.get<ImportSettings>(`/forms/${formId}/import/`),
  updateSettings: (formId: string, body: ImportSettingsUpdate) =>
    api.patch<ImportSettings>(`/forms/${formId}/import/`, body),
  /** An upload source needs the file again; a Google Sheet is fetched. Dry run unless told otherwise. */
  run: (
    formId: string,
    body: { dryRun: boolean; addBack?: Iterable<string>; file?: File | null; previewRow?: number },
  ) => {
    const data = new FormData();
    data.append("dry_run", String(body.dryRun));
    for (const key of body.addBack ?? []) data.append("add_back", key);
    if (body.file) data.append("file", body.file);
    if (body.previewRow !== undefined) data.append("preview_row", String(body.previewRow));
    return api.post<ImportReport>(`/forms/${formId}/import/`, data);
  },
};

export const tournamentOnboardingApi = {
  listForms: (tournamentId: number) =>
    api.get<OnboardingForm[]>(`/tournaments/${tournamentId}/onboarding-forms/`),
  addForm: (tournamentId: number, formId: string) =>
    api.post<OnboardingForm>(`/tournaments/${tournamentId}/onboarding-forms/`, { form_id: formId }),
  reorderForms: (tournamentId: number, formIds: string[]) =>
    api.patch<OnboardingForm[]>(`/tournaments/${tournamentId}/onboarding-forms/reorder/`, {
      forms: formIds.map((form_id, index) => ({ form_id, order: index + 1 })),
    }),
  removeForm: (tournamentId: number, formId: string) =>
    api.delete<void>(`/tournaments/${tournamentId}/onboarding-forms/${formId}/`),
  progress: (tournamentId: number) =>
    api.post<TournamentOnboardingProgress>(`/tournaments/${tournamentId}/onboarding/progress/`, {}),
};

// `public: true` is the member-facing read: same rows, membership alone is
// the gate. Both listings include pending-delete tracks, flagged by
// `is_archived` — filter them out wherever a picker offers a *new* link,
// since the backend refuses one.
export const tournamentTracksApi = {
  list: (tournamentId: number, opts: { public?: boolean } = {}) =>
    api.get<TournamentTrack[]>(
      `/tournaments/${tournamentId}/tracks/${opts.public ? "?public=true" : ""}`,
    ),
  create: (tournamentId: number, body: TournamentTrackCreate) =>
    api.post<TournamentTrack>(`/tournaments/${tournamentId}/tracks/`, body),
  update: (tournamentId: number, trackId: number, body: TournamentTrackUpdate) =>
    api.patch<TournamentTrack>(`/tournaments/${tournamentId}/tracks/${trackId}/`, body),
  // 200 with a body, not 204 — `purged: false` means it went pending-delete
  // instead, and `blocked_by` says what the TD has to repoint first.
  delete: (tournamentId: number, trackId: number) =>
    api.delete<TournamentTrackDeleteResult>(`/tournaments/${tournamentId}/tracks/${trackId}/`),
  restore: (tournamentId: number, trackId: number) =>
    api.post<TournamentTrack>(`/tournaments/${tournamentId}/tracks/${trackId}/restore/`, {}),
  venueUsage: (tournamentId: number, trackId: number) =>
    api.get<TrackVenueUsage>(`/tournaments/${tournamentId}/tracks/${trackId}/venue-usage/`),
};

// -------------------------------------------------------------------------
// Tournament Buildings — nested under /tournaments/{id}/buildings/
// -------------------------------------------------------------------------
// A tournament's venue catalog: buildings and the rooms inside them. Every
// route is gated on manage_events.

/** `floor` is an override; null means it comes from the name ("210" -> "2"). */
export interface TournamentRoom {
  id: number;
  name: string;
  floor: string | null;
}

/** Ids rather than embedded track rows, unlike TournamentEvent.tracks: every
 *  reader of a building already holds the track catalog, so embedding would
 *  repeat the same handful of rows once per building. */
export interface TournamentBuilding {
  id: number;
  tournament_id: number;
  name: string;
  /** What event locations show when set ("RH 210"), else `name`. */
  short_name: string | null;
  /** Which tracks this building is in use on; never empty. */
  track_ids: number[];
  /** Naturally sorted ("9" before "10"). Available on every track above. */
  rooms: TournamentRoom[];
  created_at: string;
  updated_at: string;
}

export interface TournamentBuildingInput {
  name: string;
  /** null or blank clears it. */
  short_name?: string | null;
  /** Whole-set, like an event's shift_ids: sending it replaces the tags. */
  track_ids?: number[];
}

/** What the delete cost. A building still holding events can be removed, but
 *  the number of event locations it blanked is reported rather than left to
 *  be discovered. */
export interface TournamentBuildingDeleteResult {
  locations_cleared: number;
}

export const buildingsApi = {
  list: (tournamentId: number) =>
    api.get<TournamentBuilding[]>(`/tournaments/${tournamentId}/buildings/`),
  create: (tournamentId: number, body: TournamentBuildingInput) =>
    api.post<TournamentBuilding>(`/tournaments/${tournamentId}/buildings/`, body),
  // Partial: omit a field to leave it alone. Untagging a track an event is
  // placed on in this building is a 409.
  update: (tournamentId: number, buildingId: number, body: Partial<TournamentBuildingInput>) =>
    api.patch<TournamentBuilding>(`/tournaments/${tournamentId}/buildings/${buildingId}/`, body),
  // 200 with a body, not 204 — same as deleting a track.
  delete: (tournamentId: number, buildingId: number) =>
    api.delete<TournamentBuildingDeleteResult>(
      `/tournaments/${tournamentId}/buildings/${buildingId}/`,
    ),
  /** Names the building already has are skipped. Returns all of its rooms. */
  addRooms: (tournamentId: number, buildingId: number, names: string[]) =>
    api.post<TournamentRoom[]>(`/tournaments/${tournamentId}/buildings/${buildingId}/rooms/`, {
      names,
    }),
  /** `floor: null` goes back to deriving it from the name. */
  updateRoom: (
    tournamentId: number,
    buildingId: number,
    roomId: number,
    body: { name?: string; floor?: string | null },
  ) =>
    api.patch<TournamentRoom>(
      `/tournaments/${tournamentId}/buildings/${buildingId}/rooms/${roomId}/`,
      body,
    ),
  deleteRoom: (tournamentId: number, buildingId: number, roomId: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/buildings/${buildingId}/rooms/${roomId}/`),
};

// -------------------------------------------------------------------------
// Tournament Zones — nested under /tournaments/{id}/zones/
// -------------------------------------------------------------------------
// A named area of one competition day that members can be staffed to,
// primarily for runners. A zone stores rules, not events: its event list is
// resolved on read, so an event that moves rooms moves zones.

export type ZoneMemberKind = "building" | "floor" | "room" | "event";

/** One rule saying what a zone contains:
 *
 *      building   building_id
 *      floor      building_id and floor
 *      room       room_id (the server fills in building_id)
 *      event      tournament_event_id
 */
export interface ZoneMember {
  kind: ZoneMemberKind;
  building_id?: number | null;
  floor?: string | null;
  room_id?: number | null;
  tournament_event_id?: number | null;
}

export interface ZoneMemberRead extends ZoneMember {
  id: number;
  building_name: string | null;
  room_name: string | null;
  event_name: string | null;
}

export interface ZoneInput {
  track_id: number;
  name: string;
  /** Whole-set: sending it replaces the zone's rules. */
  members?: ZoneMember[];
}

export interface Zone {
  id: number;
  tournament_id: number;
  track_id: number;
  name: string;
  members: ZoneMemberRead[];
  /** Resolved, not stored. Precedence is event > room > floor > building. */
  event_ids: number[];
  created_at: string;
  updated_at: string;
}

/** One track's whole zone picture in a single read — the /zones page renders
 *  from exactly this. */
export interface ZoneCoverage {
  track_id: number;
  zones: Zone[];
  /** Events on this track that no zone's rules reach. Flagged in the UI, not
   *  an error — a tournament may deliberately zone only part of a venue. */
  unzoned_event_ids: number[];
  /** Events on this track with no building at all. Not a subset of
   *  unzoned_event_ids: an explicit `event` rule zones an unplaced event. */
  unplaced_event_ids: number[];
}

export interface ZoneAssignmentInput {
  zone_id: number;
  membership_id: number;
  /** Omit to use the track's zone_default_role_id; with neither, it's a 422. */
  role_id?: number | null;
}

/** Someone covering a zone for a whole track day. No shift and no target: a
 *  zone assignment is "you have this area", not a slot to fill. */
export interface ZoneAssignment {
  id: number;
  zone_id: number;
  zone_name: string;
  track_id: number;
  member: PersonNameRef;
  role: PersonRole;
  created_at: string;
  updated_at: string;
}

export const zonesApi = {
  // track_id is required: zones are per track, and there is no cross-track
  // view of them to ask for.
  list: (tournamentId: number, trackId: number) =>
    api.get<ZoneCoverage>(`/tournaments/${tournamentId}/zones/?track_id=${trackId}`),
  create: (tournamentId: number, body: ZoneInput) =>
    api.post<Zone>(`/tournaments/${tournamentId}/zones/`, body),
  // track_id is not updatable — a zone's rules are scoped to its track, so
  // moving one would mean revalidating every rule against a different venue.
  update: (tournamentId: number, zoneId: number, body: Partial<Omit<ZoneInput, "track_id">>) =>
    api.patch<Zone>(`/tournaments/${tournamentId}/zones/${zoneId}/`, body),
  // Takes the rule from whichever zone on the track held it, atomically.
  addRule: (tournamentId: number, zoneId: number, rule: ZoneMember) =>
    api.post<Zone>(`/tournaments/${tournamentId}/zones/${zoneId}/rules/`, rule),
  delete: (tournamentId: number, zoneId: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/zones/${zoneId}/`),
};

export const zoneAssignmentsApi = {
  // Flat under the tournament rather than nested under a zone: the board
  // wants every zone's coverage for a track in one read.
  list: (tournamentId: number, opts: { trackId?: number } = {}) => {
    const query = opts.trackId !== undefined ? `?track_id=${opts.trackId}` : "";
    return api.get<ZoneAssignment[]>(`/tournaments/${tournamentId}/zone-assignments/${query}`);
  },
  create: (tournamentId: number, body: ZoneAssignmentInput) =>
    api.post<ZoneAssignment>(`/tournaments/${tournamentId}/zone-assignments/`, body),
  delete: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/zone-assignments/${id}/`),
};

// Namespaced strings — "track:3", "lunch:3:entree", "event_pref:3",
// "field_key:{key}" — see backend/app/core/tournament/display_config.py.
// One panel section, in the order the TD arranged them. Built-in sections
// carry only `id` plus what's off inside; a TD-created "custom:{uuid}" one
// also carries a title and the custom fields assigned to it.
export interface DisplayConfigSection {
  id: string;
  hidden?: boolean;
  hidden_fields?: string[];
  title?: string | null;
  fields?: string[];
}

export interface DisplayConfigSort {
  field: string;
  direction: "asc" | "desc";
}

// One surface's config for the *current viewer*. Every field is per member:
// two coordinators on the same roster keep their own columns, filters and
// sort rather than overwriting each other.
export interface DisplayConfigSurface {
  hidden: string[];
  // Either table: visible columns in display order. null means "use that
  // table's defaults" — an empty array means "no data columns", so they
  // differ. Which keys are legal depends on the surface.
  columns?: string[] | null;
  // Member panel: section order and per-section visibility. null means the
  // default order with everything shown.
  sections?: DisplayConfigSection[] | null;
  // Either table: the viewer's applied filter, in that table's fields.
  filter?: FilterGroup | null;
  // Either table: the viewer's sort. null means the page's own default.
  sort?: DisplayConfigSort | null;
  // Surfaces that sort by more than one key, in precedence order — the first
  // sorts, the rest break its ties. Separate from `sort` so the single-sort
  // tables keep reading exactly what they wrote.
  sorts?: DisplayConfigSort[] | null;
  /** page_header only: the page header is folded into the Topbar. */
  collapsed?: boolean | null;
  /** assignments_board only: the roles a member placed from the belt gets,
   *  in place of the track's default role. Empty or null means the default. */
  assign_role_ids?: number[] | null;
}

export type DisplayConfig = Record<string, DisplayConfigSurface>;

// The assignments board is tabbed per track, and each tab keeps its own
// columns, filters and sort for both halves of the board. So its two surfaces
// are a family of keys rather than one each — "assignments_events:all",
// "assignments_events:track:3", and the same for the card.
//
// Encoded in the key rather than as a field inside the blob because the
// storage is a flat surface -> config map, and every reader already keys off
// that string. The bare "assignments_events" is no longer accepted: the All
// tab is spelled ":all", and the migration moved existing blobs to it.
export const ASSIGNMENTS_EVENTS_SURFACE = "assignments_events";
export const ASSIGNMENT_CARD_SURFACE = "assignment_card";
// The board's own settings, shared by every tab, so not tab-scoped.
export const ASSIGNMENTS_BOARD_SURFACE = "assignments_board";

/** The stored key for one tab. Pass no track for the All tab. */
export function tabSurface(base: string, trackId?: number | null): string {
  return trackId == null ? `${base}:all` : `${base}:track:${trackId}`;
}

export interface DisplayConfigCatalogItem {
  key: string;
  label: string;
  /** Custom fields only: every type the key is asked as across forms. */
  question_types?: string[];
}

export interface DisplayConfigCatalog {
  tracks: DisplayConfigCatalogItem[];
  lunch_categories: DisplayConfigCatalogItem[];
  availability: DisplayConfigCatalogItem[];
  event_preferences: DisplayConfigCatalogItem[];
  custom_fields: DisplayConfigCatalogItem[];
  discord_servers: DisplayConfigCatalogItem[];
  // Members table: every column that can be turned on, fixed ones first.
  columns: DisplayConfigCatalogItem[];
  // Events table: its own column universe, sharing no keys with `columns`.
  event_columns: DisplayConfigCatalogItem[];
  // Member panel: built-in sections and their individually hideable fields.
  sections: DisplayConfigSectionCatalogItem[];
}

export interface DisplayConfigSectionCatalogItem {
  id: string;
  label: string;
  fields: DisplayConfigCatalogItem[];
}

// Matches FilterCondition / FilterGroup. A paired roster field (track status,
// assignments, availability, lunch, event preferences) names its track or
// lunch category in `group`; every other field leaves it null.
export type FilterOp =
  | "any_of"
  | "all_of"
  | "none_of"
  | "contains_any_of"
  | "contains_all_of"
  | "contains_none_of"
  | "empty"
  | "not_empty"
  | "before"
  | "after"
  | "within_last"
  | "within_next"
  | "between";

export interface FilterCondition {
  field: string;
  group?: string | null;
  op: FilterOp;
  values: string[];
}

// The top-level group may hold groups of conditions, one level deep.
export interface FilterGroup {
  op: "and" | "or";
  conditions: (FilterCondition | FilterGroup)[];
}

// Matches SavedFilterRead. `surface` is the bare table key, never a tab.
export interface SavedFilter {
  id: number;
  surface: string;
  name: string;
  filter: FilterGroup;
  created_at: string;
  updated_at: string;
}

export interface SavedFilterInput {
  surface: string;
  name: string;
  filter: FilterGroup;
}

export const savedFiltersApi = {
  list: (tournamentId: number, surface?: string) =>
    api.get<SavedFilter[]>(
      `/tournaments/${tournamentId}/saved-filters/${surface ? `?surface=${encodeURIComponent(surface)}` : ""}`,
    ),
  create: (tournamentId: number, body: SavedFilterInput) =>
    api.post<SavedFilter>(`/tournaments/${tournamentId}/saved-filters/`, body),
  update: (tournamentId: number, id: number, body: Partial<Omit<SavedFilterInput, "surface">>) =>
    api.patch<SavedFilter>(`/tournaments/${tournamentId}/saved-filters/${id}/`, body),
  delete: (tournamentId: number, id: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/saved-filters/${id}/`),
};

export const displayConfigApi = {
  get: (tournamentId: number) =>
    api.get<DisplayConfig>(`/tournaments/${tournamentId}/display-config/`),
  set: (tournamentId: number, config: DisplayConfig) =>
    api.put<DisplayConfig>(`/tournaments/${tournamentId}/display-config/`, config),
  // Every item a TD could hide — surface-agnostic, see build_catalog's docstring.
  getCatalog: (tournamentId: number) =>
    api.get<DisplayConfigCatalog>(`/tournaments/${tournamentId}/display-config/catalog/`),
};

// -------------------------------------------------------------------------
// Export presets — nested under /tournaments/{id}/export-presets/
// -------------------------------------------------------------------------
// Saved custom exports, shared by every staff member of the tournament. The
// built-ins (TORUS, Duosmium, email list) are frontend code, never rows here.

/** What one exported row is: a member, or an event with its members. */
export type ExportRowType = "member" | "event";

/** How a column writes its values. Shift-like columns: shift names or
 *  `08:00-12:00`. The per-event Members column: full name or email. */
export type ExportColumnMode = "names" | "times" | "full_name" | "email";

export type ExportOutput = "copy" | "csv" | "txt";

export interface ExportPresetColumn {
  key: string;
  mode?: ExportColumnMode | null;
}

// Matches ExportPresetCreate. Lists and dicts are whole-value on update.
export interface ExportPresetInput {
  name: string;
  row_type: ExportRowType;
  columns: ExportPresetColumn[];
  // Who it covers: the roster's filter, and the event lists' filter.
  member_filter: FilterGroup;
  event_filter: FilterGroup;
  // Every field must be one of `columns`' keys.
  sorts: DisplayConfigSort[];
  include_header: boolean;
  // Where the Export menu sends this preset.
  output_type: ExportOutput;
}

// Matches ExportPresetRead. Read leniently server-side, so a column whose
// track or form field was deleted can still be here — skip what won't resolve.
export interface ExportPreset extends ExportPresetInput {
  id: number;
  tournament_id: number;
  created_by: number | null;
  created_at: string;
  updated_at: string;
}

export const exportPresetsApi = {
  list: (tournamentId: number) =>
    api.get<ExportPreset[]>(`/tournaments/${tournamentId}/export-presets/`),
  create: (tournamentId: number, body: ExportPresetInput) =>
    api.post<ExportPreset>(`/tournaments/${tournamentId}/export-presets/`, body),
  update: (tournamentId: number, presetId: number, body: Partial<ExportPresetInput>) =>
    api.patch<ExportPreset>(`/tournaments/${tournamentId}/export-presets/${presetId}/`, body),
  delete: (tournamentId: number, presetId: number) =>
    api.delete<void>(`/tournaments/${tournamentId}/export-presets/${presetId}/`),
};
