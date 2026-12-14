"use client";

import { useEffect, useRef, useState } from "react";
import { ProfileCard } from "@/components/profile/ProfileCard";
import {
  DietaryRestrictionField,
  dietaryRestrictionError,
  EmployerField,
  GraduationYearField,
  MajorField,
  PronounsField,
  ShirtSizeField,
  StudentStatusField,
  UniversityField,
  YearLevelField,
} from "@/components/profile/ProfileFields";
import { Input } from "@/components/ui/Input";
import { Textarea } from "@/components/ui/Textarea";
import {
  ApiError,
  type MembershipPersonWrite,
  type MemberUser,
  type SHIRT_SIZE,
  type University,
  universitiesApi,
} from "@/lib/api";

/** The form's state: what's sent, plus the school as typed until it matches a university. */
export type PersonDraft = MembershipPersonWrite & { university_name: string };

type PersonField = keyof MembershipPersonWrite;

/** A message per field, shown under it. */
export type PersonErrors = Partial<Record<PersonField, string>>;

// Top to bottom, for scrolling to the first error.
const FIELD_ORDER: PersonField[] = [
  "first_name",
  "last_name",
  "email",
  "phone",
  "pronouns",
  "student_status",
  "university_id",
  "major",
  "year_level",
  "graduation_year",
  "employer",
  "competition_experience",
  "volunteer_experience",
  "shirt_size",
  "dietary_restriction",
];

const NAME_OR_EMAIL = "Enter a name or an email.";

export function personDraft(user?: MemberUser | null): PersonDraft {
  return {
    first_name: user?.first_name ?? null,
    last_name: user?.last_name ?? null,
    email: user?.email ?? null,
    phone: user?.phone ?? null,
    pronouns: user?.pronouns ?? null,
    student_status: user?.student_status ?? null,
    university_id: user?.university?.id ?? null,
    university_name: user?.university?.name ?? "",
    employer: user?.employer ?? null,
    year_level: user?.year_level ?? null,
    major: user?.major ?? null,
    graduation_year: user?.graduation_year ?? null,
    shirt_size: user?.shirt_size ?? null,
    dietary_restriction: user?.dietary_restriction ?? null,
    competition_experience: user?.competition_experience_text ?? null,
    volunteer_experience: user?.volunteer_experience_text ?? null,
  };
}

/** The request body, keeping only the education fields that fit the student status, as the
 *  profile editor does. */
export function personWrite(draft: PersonDraft): MembershipPersonWrite {
  const { university_name: _, ...person } = draft;
  const student = person.student_status === "Undergraduate" || person.student_status === "Graduate";
  return {
    ...person,
    university_id: student ? person.university_id : null,
    major: student ? person.major : null,
    year_level: student ? person.year_level : null,
    graduation_year: student ? person.graduation_year : null,
    employer: person.student_status === "Non-Student" ? person.employer : null,
  };
}

/** What's wrong with the draft before it's sent, by field. Mirrors MembershipPersonWrite. */
export function personDraftErrors(draft: PersonDraft): PersonErrors {
  const errors: PersonErrors = {};
  if (!draft.first_name?.trim() && !draft.last_name?.trim() && !draft.email?.trim())
    errors.first_name = NAME_OR_EMAIL;
  if (draft.email?.trim() && !/^\S+@\S+\.\S+$/.test(draft.email.trim()))
    errors.email = "Enter a valid email.";
  const student = draft.student_status === "Undergraduate" || draft.student_status === "Graduate";
  if (student && draft.university_name.trim() && draft.university_id === null)
    errors.university_id = "Select a university from the list.";
  const year = draft.graduation_year;
  if (student && year !== null && (year < 1900 || year > 2100))
    errors.graduation_year = "Must be a valid year.";
  const dietary = dietaryRestrictionError(draft.dietary_restriction);
  if (dietary) errors.dietary_restriction = dietary;
  return errors;
}

/** A save's error as field messages where the server named the field (a 422's `loc`, or a
 *  taken email), and otherwise as one message for the save bar. */
export function personErrorsFrom(err: unknown): { errors: PersonErrors; message?: string } {
  if (!(err instanceof ApiError)) return { errors: {}, message: "Couldn't save." };
  if (err.status === 409 && /email/i.test(err.message)) return { errors: { email: err.message } };
  if (err.status === 422 && Array.isArray(err.detail)) {
    const errors: PersonErrors = {};
    for (const item of err.detail as { loc?: unknown[]; msg?: string }[]) {
      const loc = item.loc ?? [];
      const at = loc.indexOf("person");
      if (at === -1) continue;
      const field = loc[at + 1];
      const message = (item.msg ?? "").replace(/^Value error, /, "");
      if (typeof field === "string" && FIELD_ORDER.includes(field as PersonField))
        errors[field as PersonField] ??= message;
      else errors.first_name ??= message;
    }
    if (Object.keys(errors).length > 0) return { errors };
  }
  return { errors: {}, message: err.message };
}

/** Every detail staff enter for a guest or pending member. `guest` explains that a guest's
 *  email never links them to an account. A field's error clears once it's edited, and each
 *  new set of errors scrolls the first into view. */
export function MemberDetailsForm({
  draft,
  onChange,
  guest,
  errors = {},
  onErrorsChange,
}: {
  draft: PersonDraft;
  onChange: (draft: PersonDraft) => void;
  guest: boolean;
  errors?: PersonErrors;
  onErrorsChange?: (errors: PersonErrors) => void;
}) {
  const [universities, setUniversities] = useState<University[]>([]);
  const container = useRef<HTMLDivElement>(null);
  // Set while an edit clears an error, so fixing one field doesn't jump to the next.
  const clearing = useRef(false);

  useEffect(() => {
    universitiesApi
      .list()
      .then(setUniversities)
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (clearing.current) {
      clearing.current = false;
      return;
    }
    const first = FIELD_ORDER.find((field) => errors[field]);
    if (!first) return;
    container.current
      ?.querySelector(`[data-field="${first}"]`)
      ?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [errors]);

  function clearError(field: PersonField) {
    // One message covers the name and email together, so typing in any of them clears it.
    const nameRule =
      errors.first_name === NAME_OR_EMAIL && ["first_name", "last_name", "email"].includes(field);
    if (!errors[field] && !nameRule) return;
    clearing.current = true;
    onErrorsChange?.({
      ...errors,
      [field]: undefined,
      ...(nameRule && { first_name: undefined }),
    });
  }

  function set<K extends PersonField>(key: K, value: PersonDraft[K]) {
    onChange({ ...draft, [key]: value });
    clearError(key);
  }
  const text = (value: string) => value || null;
  const student = draft.student_status === "Undergraduate" || draft.student_status === "Graduate";

  return (
    <div ref={container} style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      <ProfileCard>
        <div style={{ display: "flex", gap: "12px" }}>
          <div data-field="first_name" style={{ flex: 1 }}>
            <Input
              label="First name"
              value={draft.first_name ?? ""}
              onChange={(e) => set("first_name", text(e.target.value.slice(0, 100)))}
              maxLength={100}
              error={errors.first_name}
              font="sans"
              fullWidth
            />
          </div>
          <div data-field="last_name" style={{ flex: 1 }}>
            <Input
              label="Last name"
              value={draft.last_name ?? ""}
              onChange={(e) => set("last_name", text(e.target.value.slice(0, 100)))}
              maxLength={100}
              error={errors.last_name}
              font="sans"
              fullWidth
            />
          </div>
        </div>
        <div data-field="email">
          <Input
            label="Email"
            type="email"
            value={draft.email ?? ""}
            onChange={(e) => set("email", text(e.target.value))}
            error={errors.email}
            helper={
              guest
                ? "Only for reaching them. A guest's email never links them to a NEXUS account."
                : "They accept by signing in with this email."
            }
            font="sans"
            fullWidth
          />
        </div>
        <div data-field="phone">
          <Input
            label="Phone"
            type="tel"
            value={draft.phone ?? ""}
            onChange={(e) => set("phone", text(e.target.value))}
            error={errors.phone}
            font="sans"
            fullWidth
          />
        </div>
        <div data-field="pronouns">
          <PronounsField
            label="Pronouns"
            value={draft.pronouns ?? ""}
            onChange={(v) => set("pronouns", text(v))}
            error={errors.pronouns}
          />
        </div>
      </ProfileCard>

      <ProfileCard>
        <div data-field="student_status">
          <StudentStatusField
            label="Student status"
            value={draft.student_status ?? undefined}
            onChange={(v) => set("student_status", v)}
          />
        </div>
        {student && (
          <>
            <div data-field="university_id">
              <UniversityField
                label="University"
                universities={universities}
                value={draft.university_name}
                onChange={(name, universityId) => {
                  onChange({ ...draft, university_name: name, university_id: universityId });
                  clearError("university_id");
                }}
                error={errors.university_id}
              />
            </div>
            <div data-field="major">
              <MajorField
                label="Major"
                value={draft.major ?? undefined}
                onChange={(v) => set("major", text(v))}
                error={errors.major}
              />
            </div>
            <div data-field="year_level">
              <YearLevelField
                label="Year level"
                value={draft.year_level ?? undefined}
                onChange={(v) => set("year_level", v)}
                error={errors.year_level}
              />
            </div>
            <div data-field="graduation_year">
              <GraduationYearField
                label="Projected graduation year"
                value={draft.graduation_year ?? undefined}
                onChange={(v) => set("graduation_year", v ?? null)}
                error={errors.graduation_year}
              />
            </div>
          </>
        )}
        {draft.student_status === "Non-Student" && (
          <div data-field="employer">
            <EmployerField
              label="Employer"
              value={draft.employer ?? undefined}
              onChange={(v) => set("employer", text(v))}
              error={errors.employer}
            />
          </div>
        )}
      </ProfileCard>

      <ProfileCard>
        <div data-field="competition_experience">
          <Textarea
            label="Competition experience"
            value={draft.competition_experience ?? ""}
            onChange={(e) => set("competition_experience", text(e.target.value))}
            error={errors.competition_experience}
            font="sans"
            rows={3}
            fullWidth
          />
        </div>
        <div data-field="volunteer_experience">
          <Textarea
            label="Volunteer experience"
            value={draft.volunteer_experience ?? ""}
            onChange={(e) => set("volunteer_experience", text(e.target.value))}
            error={errors.volunteer_experience}
            font="sans"
            rows={3}
            fullWidth
          />
        </div>
      </ProfileCard>

      <ProfileCard>
        <div data-field="shirt_size">
          <ShirtSizeField
            label="Shirt size"
            value={(draft.shirt_size as SHIRT_SIZE | null) ?? undefined}
            onChange={(v) => set("shirt_size", v)}
          />
        </div>
        <div data-field="dietary_restriction">
          <DietaryRestrictionField
            label="Dietary restriction"
            value={draft.dietary_restriction ?? undefined}
            onChange={(v) => set("dietary_restriction", text(v))}
            error={errors.dietary_restriction}
          />
        </div>
      </ProfileCard>
    </div>
  );
}
