import { type EditableOption, newOption } from "@/components/forms/builder/OptionsEditor";
import type {
  FormField,
  FormFieldConfig,
  FormFieldInput,
  FormFieldOption,
  FormQuestionType,
} from "@/lib/api";
import { effectiveFieldKey } from "@/lib/forms/fieldKeys";
import {
  BRANCHING_TYPES,
  GRID_TYPES,
  OPTION_BEARING_TYPES,
  OTHER_TYPES,
  sanitizeConfigForType,
} from "@/lib/forms/fieldTypes";
import { randomId } from "@/lib/randomId";

// A field being edited in the builder — same shape as FormField, but `id`
// is null for a not-yet-saved field (PUT .../fields/ creates it on Save,
// per the Edit Lifecycle: an entry with no id means "create"). clientKey is
// the stable React/accordion identity regardless of whether id exists yet.
// showDescription is draft-only UI state: while the description is toggled
// off the text is kept (so re-toggling restores it), and Save is what
// discards it — send `description: showDescription ? description : null`.
// branchingEnabled/customValuesEnabled are the same kind of draft-only UI
// state, now living on the field (not a component's local useState) so they
// survive FieldToolbar remounting on every expanded-field switch — see
// deriveBranchingEnabled (branching.ts) and deriveCustomValuesEnabled
// (customValues.ts) for how a loaded field's initial value is worked out.
export type EditableField = Omit<FormField, "id"> & {
  id: string | null;
  clientKey: string;
  showDescription: boolean;
  branchingEnabled: boolean;
  customValuesEnabled: boolean;
  /** Draft-only: config a type switch dropped, kept so switching back restores it. Never saved. */
  stashedConfig?: FormFieldConfig;
};

type StagedOption = FormFieldOption & { clientKey?: string };

// Rebuilds an option from only the keys the backend's option schemas declare.
// They're extra="forbid", so a stray key — even `next_field_id: null` on a
// checkbox — 422s the whole save with nothing on screen pointing at it.
// Branch keys survive only on a type that branches.
export function cleanOption(option: StagedOption, questionType: FormQuestionType): StagedOption {
  const branching = BRANCHING_TYPES.includes(questionType);
  return {
    ...(option.clientKey !== undefined ? { clientKey: option.clientKey } : {}),
    option_id: option.option_id,
    value: option.value,
    label: option.label,
    ...(option.is_archived !== undefined ? { is_archived: option.is_archived } : {}),
    ...(option.is_other && OTHER_TYPES.includes(questionType) ? { is_other: true } : {}),
    ...(branching && option.next_field_id !== undefined
      ? { next_field_id: option.next_field_id }
      : {}),
    ...(branching && option.action !== undefined ? { action: option.action } : {}),
  };
}

// Attaches a stable clientKey to every option in a loaded field's config —
// options fetched from the server have a real option_id (usable as the key)
// but no clientKey, which OptionsEditor's rows and dnd-kit both need.
export function withOptionClientKeys(field: FormField): FormField {
  if (!field.config) return field;
  const keyed = (options: FormFieldOption[]) =>
    options.map((opt) => ({ ...opt, clientKey: opt.option_id }) as EditableOption);
  const { options, rows, columns } = field.config;
  return {
    ...field,
    config: {
      ...field.config,
      ...(options ? { options: keyed(options) } : {}),
      ...(rows ? { rows: keyed(rows) } : {}),
      ...(columns ? { columns: keyed(columns) } : {}),
    },
  };
}

// A grid row or column, with only the keys GridChoice declares.
function cleanGridChoice(choice: StagedOption): FormFieldOption {
  return {
    option_id: choice.option_id,
    value: choice.value,
    label: choice.label,
    ...(choice.is_archived !== undefined ? { is_archived: choice.is_archived } : {}),
  };
}

/** What a field becomes when its type changes. Nothing the TD wrote is lost: config the new
 *  type can't hold waits in `stashedConfig` for a switch back, and choices carry across where
 *  the types share them (options and a grid's columns, the first option and a confirmation). */
export function switchQuestionType(
  field: EditableField,
  to: FormQuestionType,
  starterOption: () => EditableOption,
): Partial<EditableField> {
  const from = field.question_type;
  const held: FormFieldConfig = { ...field.stashedConfig, ...field.config };
  const config = sanitizeConfigForType(held, to);
  const choices = ((field.config?.options ?? []) as EditableOption[]).filter(
    (o) => !o.is_archived && !o.is_other,
  );
  const columns = ((field.config?.columns ?? []) as EditableOption[]).filter((o) => !o.is_archived);
  const asText = (o: EditableOption): EditableOption => ({
    ...o,
    value: typeof o.value === "string" ? o.value : o.label,
  });

  if (GRID_TYPES.includes(to) && OPTION_BEARING_TYPES.includes(from) && choices.length)
    config.columns = choices.map(asText);
  if (OPTION_BEARING_TYPES.includes(to) && GRID_TYPES.includes(from) && columns.length)
    config.options = columns.map(asText);
  if (to === "acknowledgment" && !config.confirm_label && choices.length)
    config.confirm_label = choices[0].label;
  if (OPTION_BEARING_TYPES.includes(to) && from === "acknowledgment" && field.config?.confirm_label)
    config.options ??= [
      { ...starterOption(), label: field.config.confirm_label, value: field.config.confirm_label },
    ];

  // Per-option keys too: a radio's branch keys on a checkbox option 422 the save.
  if (config.options)
    config.options = config.options
      .filter((option) => !option.is_other || OTHER_TYPES.includes(to))
      .map((option) => cleanOption(option, to));
  if (OPTION_BEARING_TYPES.includes(to) && !config.options?.length)
    config.options = [starterOption()];
  if (GRID_TYPES.includes(to)) {
    if (!config.rows?.length) config.rows = [newOption()];
    if (!config.columns?.length) config.columns = [newOption()];
  }
  return { question_type: to, config, stashedConfig: held };
}

export function newField(order: number): EditableField {
  return {
    clientKey: randomId(),
    id: null,
    showDescription: false,
    branchingEnabled: false,
    customValuesEnabled: false,
    form_id: "",
    field_key: "",
    order,
    label: "",
    description: null,
    question_type: "short_text",
    is_archived: false,
    config: { required: false, max_length: 500 },
    created_at: "",
    updated_at: "",
  };
}

// Builds one PUT .../fields/ payload entry from a staged field. Strips the
// client-only clientKey off every option (the backend's option schemas use
// extra='forbid' — an unrecognized key would 422 the whole batch) and fills
// in the handful of config keys that are Pydantic-required but have no
// corresponding builder control yet (ranks/allow_duplicates/max_length
// default silently; confirm_label doesn't — an empty one is caught by
// useFormValidation before a save is ever attempted). max_length in
// particular can go missing when a field switches types and back — e.g.
// short_text -> ranked_choice -> short_text leaves it stripped by
// sanitizeConfigForType on the way in, since ranked_choice's config schema
// doesn't carry it either.
export function toFieldInput(field: EditableField): FormFieldInput {
  const config: FormFieldConfig = { ...(field.config ?? {}) };
  // A type that takes no options must not carry the key at all — the text
  // config schemas are extra="forbid", so even `options: []` 422s the whole
  // batch. Enforced here as well as at each staging site so no editing path
  // can produce a payload the server refuses.
  if (!OPTION_BEARING_TYPES.includes(field.question_type)) delete config.options;
  if (GRID_TYPES.includes(field.question_type)) {
    config.rows = (config.rows ?? []).map(cleanGridChoice);
    config.columns = (config.columns ?? []).map(cleanGridChoice);
  } else {
    delete config.rows;
    delete config.columns;
  }
  // Last line of defence: whatever path staged the options, only schema keys
  // (and never clientKey) leave the browser.
  if (config.options) {
    config.options = (config.options as EditableOption[]).map((option) => {
      const { clientKey, ...rest } = cleanOption(option, field.question_type);
      void clientKey;
      return rest;
    });
  }
  if (field.question_type === "ranked_choice") {
    if (config.ranks === undefined) config.ranks = 1;
    if (config.allow_duplicates === undefined) config.allow_duplicates = false;
  }
  if (
    (field.question_type === "short_text" || field.question_type === "long_text") &&
    config.max_length === undefined
  ) {
    config.max_length = 500;
  }
  // FieldCard auto-syncs field_key from label live, but that's a UI
  // convenience, not a guarantee — a duplicated field or one whose label
  // was pasted in without ever touching the label input again could still
  // reach Save with an empty key. Same fallback either way: the label's
  // own slug, matching what the TD would see if they'd typed it themselves.
  const fieldKey = effectiveFieldKey(field);
  return {
    id: field.id ?? undefined,
    field_key: fieldKey,
    label: field.label.trim(),
    description: field.showDescription ? field.description : null,
    question_type: field.question_type,
    config,
    // A shape picked before any column is set saves as no mapping.
    ...(field.import_mapping !== undefined
      ? { import_mapping: field.import_mapping?.columns.length ? field.import_mapping : null }
      : {}),
  };
}
