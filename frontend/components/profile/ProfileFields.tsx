"use client";

import { ButtonGroup } from "@/components/ui/ButtonGroup";
import { Combobox } from "@/components/ui/Combobox";
import { Dropdown } from "@/components/ui/Dropdown";
import { Input } from "@/components/ui/Input";
import { Textarea } from "@/components/ui/Textarea";
import type { SHIRT_SIZE, STUDENT_STATUS, University } from "@/lib/api";
import { YEAR_LEVEL_OPTIONS } from "@/lib/personDisplay";

// -------------------------------------------------------------------------
// Pronouns
// -------------------------------------------------------------------------
const COMMON_PRONOUNS = ["he/him", "she/her", "they/them", "prefer not to say"];

interface PronounsFieldProps {
  label?: string;
  value: string;
  onChange: (value: string) => void;
  error?: string;
}

export function PronounsField({ value, onChange, error, label }: PronounsFieldProps) {
  return (
    <Combobox
      options={COMMON_PRONOUNS}
      getId={(p) => p}
      getLabel={(p) => p}
      value={value}
      allowFreeText
      placeholder="Type your pronouns..."
      error={error}
      label={label}
      font="sans"
      onChange={(text) => onChange(text.slice(0, 100))}
    />
  );
}

// -------------------------------------------------------------------------
// Student status
// -------------------------------------------------------------------------
interface StudentStatusFieldProps {
  label?: string;
  value: STUDENT_STATUS | undefined;
  onChange: (value: STUDENT_STATUS) => void;
}

export function StudentStatusField({ value, onChange, label }: StudentStatusFieldProps) {
  return (
    <Dropdown
      value={value ?? ""}
      onChange={(v) => onChange(v as STUDENT_STATUS)}
      options={[
        { value: "Undergraduate", label: "Undergraduate" },
        { value: "Graduate", label: "Graduate" },
        { value: "Non-Student", label: "Non-Student" },
      ]}
      label={label}
      variant="primary"
      fullWidth
    />
  );
}

// -------------------------------------------------------------------------
// Education (university / major / year level / graduation year)
// -------------------------------------------------------------------------
export interface EducationDraft {
  university_id?: number;
  major?: string;
  year_level?: number;
  graduation_year?: number;
}

export interface EducationErrors {
  university?: string;
  major?: string;
  year_level?: string;
  graduation_year?: string;
}

interface UniversityFieldProps {
  label?: string;
  universities: University[];
  value: string;
  onChange: (text: string, universityId: number | null) => void;
  error?: string;
}

export function UniversityField({
  universities,
  value,
  onChange,
  error,
  label,
}: UniversityFieldProps) {
  return (
    <Combobox
      options={universities}
      getId={(u) => u.id}
      getLabel={(u) => u.name}
      getSearchText={(u) => `${u.name} ${u.abbreviation ?? ""}`}
      value={value}
      allowFreeText={false}
      error={error}
      label={label}
      font="sans"
      onChange={(text, matched) => onChange(text, matched ? matched.id : null)}
    />
  );
}

interface MajorFieldProps {
  label?: string;
  value: string | undefined;
  onChange: (value: string) => void;
  error?: string;
}

export function MajorField({ value, onChange, error, label }: MajorFieldProps) {
  return (
    <Input
      type="text"
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value.slice(0, 255))}
      maxLength={255}
      error={error}
      label={label}
      font="sans"
      fullWidth
    />
  );
}

interface YearLevelFieldProps {
  label?: string;
  value: number | undefined;
  onChange: (value: number) => void;
  error?: string;
}

export function YearLevelField({ value, onChange, error, label }: YearLevelFieldProps) {
  return (
    <Dropdown
      value={value !== undefined ? String(value) : ""}
      onChange={(v) => onChange(Number(v))}
      options={YEAR_LEVEL_OPTIONS}
      error={error}
      label={label}
      variant="primary"
      fullWidth
    />
  );
}

interface GraduationYearFieldProps {
  label?: string;
  value: number | undefined;
  onChange: (value: number | undefined) => void;
  error?: string;
  onValidate?: (error: string | undefined) => void;
}

export function GraduationYearField({
  value,
  onChange,
  error,
  onValidate,
  label,
}: GraduationYearFieldProps) {
  return (
    <Input
      type="text"
      charset="numeric"
      maxLength={4}
      value={value ?? ""}
      onChange={(e) => {
        const raw = e.target.value;
        onValidate?.(raw.length > 0 && raw.length < 4 ? "Must be a valid year." : undefined);
        onChange(raw ? Number(raw) : undefined);
      }}
      error={error}
      label={label}
      font="sans"
      fullWidth
    />
  );
}

// -------------------------------------------------------------------------
// Employer
// -------------------------------------------------------------------------
interface EmployerFieldProps {
  label?: string;
  value: string | undefined;
  onChange: (value: string) => void;
  error?: string;
}

export function EmployerField({ value, onChange, error, label }: EmployerFieldProps) {
  return (
    <Input
      type="text"
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value.slice(0, 255))}
      maxLength={255}
      error={error}
      label={label}
      font="sans"
      fullWidth
    />
  );
}

// -------------------------------------------------------------------------
// Yes/No toggle (used for competed-before / volunteered-before / has-dietary)
// -------------------------------------------------------------------------
interface YesNoFieldProps {
  value: boolean | null;
  onChange: (value: boolean) => void;
  locked?: boolean;
}

export function YesNoField({ value, onChange, locked }: YesNoFieldProps) {
  return (
    <ButtonGroup
      options={[
        { value: "yes", label: "Yes" },
        { value: "no", label: "No" },
      ]}
      value={value === true ? "yes" : value === false ? "no" : ""}
      onChange={(v) => onChange(v === "yes")}
      locked={locked}
    />
  );
}

// -------------------------------------------------------------------------
// Shirt size
// -------------------------------------------------------------------------
interface ShirtSizeFieldProps {
  label?: string;
  value: SHIRT_SIZE | undefined;
  onChange: (value: SHIRT_SIZE) => void;
}

export function ShirtSizeField({ value, onChange, label }: ShirtSizeFieldProps) {
  return (
    <ButtonGroup
      options={["XS", "S", "M", "L", "XL", "XXL"].map((size) => ({ value: size, label: size }))}
      value={value ?? ""}
      onChange={(v) => onChange(v as SHIRT_SIZE)}
      label={label}
    />
  );
}

// -------------------------------------------------------------------------
// Dietary restriction text
// -------------------------------------------------------------------------
// Matches the column and schema limit on the backend.
const DIETARY_RESTRICTION_MAX_LENGTH = 500;

export function dietaryRestrictionError(value: string | null | undefined) {
  return (value?.length ?? 0) > DIETARY_RESTRICTION_MAX_LENGTH
    ? `Keep this to ${DIETARY_RESTRICTION_MAX_LENGTH} characters or fewer.`
    : undefined;
}

interface ProfileAnswers {
  student_status?: STUDENT_STATUS | null;
  university_id?: number | null;
  university_name?: string;
  major?: string | null;
  year_level?: number | null;
  graduation_year?: number | null;
  employer?: string | null;
  dietary_restriction?: string | null;
}

/** Scrolls the topmost of these elements on the page into view; nulls are skipped. */
export function scrollToTopmost(elements: (Element | null)[]) {
  const [first] = elements
    .filter((el): el is Element => !!el)
    .sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
  first?.scrollIntoView({ behavior: "smooth", block: "center" });
}

/** What's missing or wrong in the profile answers the backend counts toward a complete
 *  profile, by field. Onboarding and profile edit both check them before saving. */
export function profileAnswerErrors(
  p: ProfileAnswers,
  hasDietary: boolean | null,
): Record<string, string> {
  const errors: Record<string, string> = {};
  if (p.student_status === "Undergraduate" || p.student_status === "Graduate") {
    if (!p.university_id) {
      errors.university = p.university_name?.trim()
        ? "Select a university from the list."
        : "Cannot be empty.";
    }
    if (!p.major?.trim()) errors.major = "Cannot be empty.";
    if (!p.year_level) errors.year_level = "Cannot be empty.";
    if (!p.graduation_year) errors.graduation_year = "Cannot be empty.";
    else if (p.graduation_year < 1000 || p.graduation_year > 9999)
      errors.graduation_year = "Must be a valid year.";
  }
  if (p.student_status === "Non-Student" && !p.employer?.trim()) {
    errors.employer = "Cannot be empty.";
  }
  if (hasDietary) {
    const tooLong = dietaryRestrictionError(p.dietary_restriction);
    if (!p.dietary_restriction?.trim()) errors.dietary_restriction = "Cannot be empty.";
    else if (tooLong) errors.dietary_restriction = tooLong;
  }
  return errors;
}

interface DietaryRestrictionFieldProps {
  label?: string;
  value: string | undefined;
  onChange: (value: string) => void;
  error?: string;
}

export function DietaryRestrictionField({
  value,
  onChange,
  error,
  label,
}: DietaryRestrictionFieldProps) {
  const length = value?.length ?? 0;
  const over = length > DIETARY_RESTRICTION_MAX_LENGTH;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
      <Textarea
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value)}
        // Over the limit, the red counter is the message.
        error={over || error}
        label={label}
        font="sans"
      />
      {length >= DIETARY_RESTRICTION_MAX_LENGTH * 0.8 && (
        <p
          aria-live="polite"
          style={{
            alignSelf: "flex-end",
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: over ? "var(--color-danger)" : "var(--color-text-tertiary)",
          }}
        >
          {length} / {DIETARY_RESTRICTION_MAX_LENGTH}
        </p>
      )}
    </div>
  );
}
