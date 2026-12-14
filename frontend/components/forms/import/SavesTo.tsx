"use client";

import { neverRequired } from "@/components/forms/import/importAddon";
import { PresetParams, presetKindUpdates } from "@/components/forms/tournament/PresetPopover";
import { useTournamentBuilder } from "@/components/forms/tournament/tournamentAddon";
import { Dropdown, type DropdownItem } from "@/components/ui/Dropdown";
import { Input } from "@/components/ui/Input";
import type { FormQuestionType, ImportDestination, ImportMapping } from "@/lib/api";
import type { EditableField } from "@/lib/forms/editableField";
import { slugifyFieldKey } from "@/lib/forms/fieldKeys";
import { activePresetKind, PRESETS, type PresetKind } from "@/lib/forms/tournament/presets";
import { toPlainText } from "@/lib/markdown";

const ACCOUNT: [ImportDestination, string, string?][] = [
  ["email", "Email", "Matches an account, or invites one. Every import needs it."],
  ["timestamp", "Submitted time", "Picks the newest row when an email repeats."],
  ["first_name", "First name"],
  ["last_name", "Last name"],
  ["full_name", "Full name", "Split at the first space."],
  ["phone", "Phone"],
  ["pronouns", "Pronouns"],
  [
    "affiliation",
    "Affiliation",
    "A university or an employer in one column, decided by student status.",
  ],
  ["university", "University", "Only for students. Must be on the university list."],
  ["employer", "Employer", "Only for non-students."],
  [
    "student_status",
    "Student status",
    'Undergraduate, Graduate, or Non-Student. "Junior" or "2nd year" sets the year too.',
  ],
  ["year_level", "Year in school", '"3", "3rd year", "Junior", or "Graduate".'],
  ["major", "Major"],
  ["graduation_year", "Graduation year"],
  ["shirt_size", "Shirt size"],
  ["dietary_restriction", "Dietary restriction"],
];

// The combined column and the separate ones would both fill the same profile fields.
const CLASHES: Partial<Record<ImportDestination, ImportDestination[]>> = {
  affiliation: ["university", "employer"],
  university: ["affiliation"],
  employer: ["affiliation"],
};

// The details entered for people who haven't accepted; email and the submitted time apply to
// every row.
const PROFILE = new Set<ImportDestination>(
  ACCOUNT.map(([key]) => key).filter((key) => key !== "email" && key !== "timestamp"),
);

// An account field takes a cell's raw text: only a one-column question with one answer per cell.
const ACCOUNT_TYPES: FormQuestionType[] = [
  "short_text",
  "long_text",
  "single_select_radio",
  "single_select_dropdown",
];

const ACCOUNT_PREFIX = "account:";
const PRESET_PREFIX = "preset:";
const KEY_PREFIX = "key:";
const NEW_KEY = "custom";

const noteStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "12px",
  color: "var(--color-text-tertiary)",
  lineHeight: 1.5,
} as const;

export function destinationLabel(key: ImportDestination): string {
  return (ACCOUNT.find(([k]) => k === key)?.[1] ?? key).toLowerCase();
}

/** An account question's key: fixed, since its answers stay off members' records. */
function accountKey(key: ImportDestination): string {
  return `account_${key}`;
}

/** Where a question's cells are saved besides its response: an account field, tournament data
 *  through a preset, or the question's own key (which other forms may share). */
export function SavesTo({
  field,
  mapping,
  allFields,
  onFieldChange,
}: {
  field: EditableField;
  /** The mapping as the editor shows it, which may not be stored yet. */
  mapping: ImportMapping | null;
  allFields: EditableField[];
  onFieldChange: (updates: Partial<EditableField>) => void;
}) {
  const { tracks, sharedFieldKeys } = useTournamentBuilder();
  const presetKind = activePresetKind(field.field_key);
  const landsIn = mapping?.lands_in ?? null;
  const sharedKey = sharedFieldKeys.find((usage) => usage.field_key === field.field_key);

  const takesAccount =
    ACCOUNT_TYPES.includes(field.question_type) && (mapping?.shape ?? "column") === "column";
  const usedBy = new Map<string, string>();
  for (const other of allFields) {
    const key = other.import_mapping?.lands_in;
    if (key && other.clientKey !== field.clientKey)
      usedBy.set(key, toPlainText(other.label) || "another question");
  }

  const options: DropdownItem[] = [
    {
      group: "Account",
      options: ACCOUNT.map(([key, label, subtitle]) => {
        const owner = usedBy.get(key);
        const clash = CLASHES[key]?.find((other) => usedBy.has(other));
        return {
          value: `${ACCOUNT_PREFIX}${key}`,
          label,
          subtitle: owner
            ? `Used by ${owner}`
            : clash
              ? `Not with ${destinationLabel(clash)}, used by ${usedBy.get(clash)}`
              : subtitle,
          disabled: !!owner || !!clash || !takesAccount,
        };
      }),
    },
    {
      group: "Tournament data presets",
      options: (Object.keys(PRESETS) as PresetKind[]).map((kind) => ({
        value: `${PRESET_PREFIX}${kind}`,
        label: PRESETS[kind].label,
      })),
    },
    {
      group: "Custom tournament data",
      options: [
        { value: NEW_KEY, label: "Its own field key", subtitle: "Shows on members' records" },
        ...sharedFieldKeys.map((usage) => ({
          value: `${KEY_PREFIX}${usage.field_key}`,
          label: usage.field_key,
          subtitle: `On ${usage.forms.map((f) => f.name).join(", ")}`,
        })),
      ],
    },
  ];

  const value = landsIn
    ? `${ACCOUNT_PREFIX}${landsIn}`
    : presetKind
      ? `${PRESET_PREFIX}${presetKind}`
      : sharedKey
        ? `${KEY_PREFIX}${sharedKey.field_key}`
        : NEW_KEY;

  function withMapping(lands: ImportDestination | null) {
    return mapping || lands
      ? { import_mapping: { ...(mapping ?? { shape: "column", columns: [] }), lands_in: lands } }
      : {};
  }

  function change(next: string) {
    // Leaving a preset or an account field drops its key; leaving a shared key keeps nothing.
    const cleared = presetKind ? presetKindUpdates(field, null, tracks) : {};
    const ownKey = slugifyFieldKey(toPlainText(field.label));
    if (next.startsWith(PRESET_PREFIX)) {
      const kind = next.slice(PRESET_PREFIX.length) as PresetKind;
      onFieldChange(
        neverRequired({ ...presetKindUpdates(field, kind, tracks), ...withMapping(null) }),
      );
    } else if (next.startsWith(ACCOUNT_PREFIX)) {
      const key = next.slice(ACCOUNT_PREFIX.length) as ImportDestination;
      onFieldChange({ ...cleared, field_key: accountKey(key), ...withMapping(key) });
    } else if (next.startsWith(KEY_PREFIX)) {
      onFieldChange({ ...cleared, field_key: next.slice(KEY_PREFIX.length), ...withMapping(null) });
    } else {
      onFieldChange({ ...cleared, field_key: ownKey, ...withMapping(null) });
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px" }}>
        <Dropdown
          label="Saves to"
          options={options}
          value={value}
          onChange={change}
          variant="secondary"
          size="sm"
          searchable
          wrapOptions
          fullWidth
        />
        <Input
          label="Field key"
          value={field.field_key}
          onChange={(e) => onFieldChange({ field_key: e.target.value })}
          locked={!!presetKind || !!landsIn}
          title={
            presetKind
              ? "Set by the preset"
              : landsIn
                ? "Saved to the person's details, so it isn't shown as an answer"
                : undefined
          }
          variant="secondary"
          size="sm"
          fullWidth
        />
      </div>
      {landsIn && PROFILE.has(landsIn) && (
        <p style={noteStyle}>
          Fills the details of people who haven&rsquo;t accepted yet, and importing again replaces
          them. Once someone accepts, their own profile is shown. Check the dry run before
          importing.
        </p>
      )}
      {sharedKey && (
        <p style={noteStyle}>
          Other forms use this key. A member&rsquo;s latest answer to it is the one their record
          shows, so this import&rsquo;s answers replace older ones.
        </p>
      )}
      {presetKind && (
        <PresetParams
          field={field}
          onFieldChange={(updates) => onFieldChange(neverRequired(updates))}
          tracks={tracks}
          showErrors={false}
          variant="secondary"
        />
      )}
    </div>
  );
}
