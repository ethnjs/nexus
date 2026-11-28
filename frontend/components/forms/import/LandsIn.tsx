"use client";

import { PresetParams, presetKindUpdates } from "@/components/forms/tournament/PresetPopover";
import { useTournamentBuilder } from "@/components/forms/tournament/tournamentAddon";
import { Dropdown, type DropdownItem } from "@/components/ui/Dropdown";
import { Input } from "@/components/ui/Input";
import type { FormQuestionType, ImportDestination, ImportMapping } from "@/lib/api";
import type { EditableField } from "@/lib/forms/editableField";
import { activePresetKind, PRESETS, type PresetKind } from "@/lib/forms/tournament/presets";
import { toPlainText } from "@/lib/markdown";

const ACCOUNT: [ImportDestination, string, string][] = [
  ["email", "Account email", "Matches an account, or invites one. Every import needs it."],
  ["timestamp", "Submitted time", "Picks the newest row when an email repeats."],
];

const PROFILE: [ImportDestination, string][] = [
  ["first_name", "First name"],
  ["last_name", "Last name"],
  ["full_name", "Full name (split at the first space)"],
  ["phone", "Phone"],
  ["pronouns", "Pronouns"],
  ["affiliation", "University or employer"],
  ["student_status", "Year in school"],
  ["major", "Major"],
  ["graduation_year", "Graduation year"],
  ["shirt_size", "Shirt size"],
  ["dietary_restriction", "Dietary restriction"],
];

const PROFILE_KEYS = new Set(PROFILE.map(([key]) => key));

export function destinationLabel(key: ImportDestination): string {
  const found = [...ACCOUNT, ...PROFILE].find(([k]) => k === key);
  return found ? found[1].replace(/ \(.*\)$/, "").toLowerCase() : key;
}

// A destination takes a cell's raw text: only a one-column question with one answer per cell.
const DESTINATION_TYPES: FormQuestionType[] = [
  "short_text",
  "long_text",
  "single_select_radio",
  "single_select_dropdown",
];

const PRESET_PREFIX = "preset:";
const ANSWERS_ONLY = "";

const noteStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "12px",
  color: "var(--color-text-tertiary)",
  lineHeight: 1.5,
} as const;

/** Where a question's cells land besides its answers: the account, a new account's profile,
 *  or tournament data through a preset. Also edits the question's field key. */
export function LandsIn({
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
  const { tracks } = useTournamentBuilder();
  const presetKind = activePresetKind(field.field_key);
  const landsIn = mapping?.lands_in ?? null;

  const takesDestination =
    DESTINATION_TYPES.includes(field.question_type) && (mapping?.shape ?? "column") === "column";
  const usedBy = new Map<string, string>();
  for (const other of allFields) {
    const key = other.import_mapping?.lands_in;
    if (key && other.clientKey !== field.clientKey)
      usedBy.set(key, toPlainText(other.label) || "another question");
  }

  function destination(key: ImportDestination, label: string, subtitle?: string) {
    const owner = usedBy.get(key);
    return {
      value: key,
      label,
      subtitle: owner ? `Used by ${owner}` : subtitle,
      disabled: !!owner || !takesDestination,
    };
  }

  const options: DropdownItem[] = [
    { value: ANSWERS_ONLY, label: "Only its answers" },
    {
      group: "Account",
      options: ACCOUNT.map(([key, label, subtitle]) => destination(key, label, subtitle)),
    },
    {
      group: "Profile of accounts the import creates",
      options: PROFILE.map(([key, label]) => destination(key, label)),
    },
    {
      group: "Tournament data",
      options: (Object.keys(PRESETS) as PresetKind[]).map((kind) => ({
        value: `${PRESET_PREFIX}${kind}`,
        label: PRESETS[kind].label,
      })),
    },
  ];

  const value = landsIn ?? (presetKind ? `${PRESET_PREFIX}${presetKind}` : ANSWERS_ONLY);

  function change(next: string) {
    if (next.startsWith(PRESET_PREFIX)) {
      const kind = next.slice(PRESET_PREFIX.length) as PresetKind;
      onFieldChange({
        ...presetKindUpdates(field, kind, tracks),
        ...(mapping ? { import_mapping: { ...mapping, lands_in: null } } : {}),
      });
      return;
    }
    const key = (next || null) as ImportDestination | null;
    onFieldChange({
      ...(presetKind ? presetKindUpdates(field, null, tracks) : {}),
      import_mapping: {
        ...(mapping ?? { shape: "column", columns: [] }),
        lands_in: key,
      },
    });
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px" }}>
        <Dropdown
          label="Lands in"
          options={options}
          value={value}
          onChange={change}
          variant="secondary"
          size="sm"
          wrapOptions
          fullWidth
        />
        <Input
          label="Field key"
          value={field.field_key}
          onChange={(e) => onFieldChange({ field_key: e.target.value })}
          locked={!!presetKind}
          title={presetKind ? "Set by the preset" : undefined}
          size="sm"
          fullWidth
        />
      </div>
      {landsIn && PROFILE_KEYS.has(landsIn) && (
        <p style={noteStyle}>
          Fills only accounts this import creates, and importing again won&rsquo;t change them.
          Check the dry run before importing.
        </p>
      )}
      {presetKind && (
        <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
          <PresetParams
            field={field}
            onFieldChange={onFieldChange}
            tracks={tracks}
            showErrors={false}
          />
        </div>
      )}
    </div>
  );
}
