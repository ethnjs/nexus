"use client";

import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { newOption } from "@/components/forms/builder/OptionsEditor";
import { newEntityOption } from "@/components/forms/tournament/EntityOptionsEditor";
import { TrackPicker } from "@/components/tournament/TrackPicker";
import { Button } from "@/components/ui/Button";
import { Dropdown } from "@/components/ui/Dropdown";
import { FormPopover } from "@/components/ui/FormPopover";
import { IconPresets, IconX } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { Switch } from "@/components/ui/Switch";
import type { FormQuestionType, TournamentTrack } from "@/lib/api";
import { hasCustomValues } from "@/lib/forms/customValues";
import { cleanOption, type EditableField } from "@/lib/forms/editableField";
import { effectiveFieldKey, isFieldKeyError, slugifyFieldKey } from "@/lib/forms/fieldKeys";
import { OPTION_BEARING_TYPES, sanitizeConfigForType } from "@/lib/forms/fieldTypes";
import {
  activePresetKind,
  buildAvailabilityFieldKey,
  buildEventPreferenceFieldKey,
  buildLunchFieldKey,
  buildTrackStatusFieldKey,
  isEntityBackedPreset,
  isPresetError,
  PRESETS,
  type PresetKind,
  parseAvailabilityFieldKey,
  parseEventPreferenceFieldKey,
  parseLunchFieldKey,
  parseTrackStatusFieldKey,
  presetIncompleteMessage,
} from "@/lib/forms/tournament/presets";
import { toPlainText } from "@/lib/markdown";
import { isSimpleMode, soleTrackOf } from "@/lib/useTournament";

type EditableOption = NonNullable<NonNullable<EditableField["config"]>["options"]>[number];

function isAssignmentList(value: unknown): boolean {
  return (
    Array.isArray(value) &&
    value.every(
      (item) => typeof item === "object" && item !== null && "id" in item && "status" in item,
    )
  );
}

// The option rows a field keeps when its preset changes — including changing
// to "no preset". Rows, labels and branch targets are the TD's work and
// always survive; only each `value` is rewritten, since the three shapes
// (freeform string, entity ids, track assignments) aren't interchangeable. A
// value that can't carry into the new shape falls back to the row's own
// label (freeform) or an empty selection (entity/track), never to a dropped
// row. Returns a single starter row only when there was nothing to keep.
function carryOptions(
  field: EditableField,
  kind: PresetKind | null,
  questionType: FormQuestionType,
): EditableOption[] {
  if (!OPTION_BEARING_TYPES.includes(questionType)) return [];
  // A preset maps every option to tournament data, so a typed Other answer has nowhere to go.
  const existing = (field.config?.options ?? []).filter((option) => !option.is_other);
  if (existing.length === 0) return [isEntityBackedPreset(kind) ? newEntityOption() : newOption()];
  // cleanOption, not a spread: a carried-over key the new shape doesn't
  // declare (branch keys on a non-branching type, anything preset-specific)
  // would 422 the save invisibly.
  return existing.map((option) => ({
    ...cleanOption(option, questionType),
    value: isEntityBackedPreset(kind)
      ? Array.isArray(option.value) && option.value.every((value) => typeof value === "number")
        ? option.value
        : []
      : kind === "track_status"
        ? isAssignmentList(option.value)
          ? option.value
          : []
        : typeof option.value === "string"
          ? option.value
          : option.label,
  }));
}

/** What a field becomes when its preset changes to `kind`, or to none. Keeps the option rows
 *  (see carryOptions), and fills in the track when the tournament has only one to choose. */
export function presetKindUpdates(
  field: EditableField,
  kind: PresetKind | null,
  tracks: TournamentTrack[],
): Partial<EditableField> {
  if (kind === null) {
    // Clearing is just another kind change: keep the rows, drop back to
    // freeform values, and only seed a starter row if there was nothing
    // to keep. track_status_enabled and show_shift_times go with the
    // preset: both are availability-only, and the backend rejects
    // track_status_enabled on any other key.
    const options = carryOptions(field, null, field.question_type);
    return {
      field_key: slugifyFieldKey(toPlainText(field.label)),
      // Re-derived, not kept: an entity value (an id list) just became the
      // row's label, so the custom-value list it came from is gone.
      customValuesEnabled: hasCustomValues(options),
      config: {
        ...sanitizeConfigForType(field.config, field.question_type),
        track_status_enabled: undefined,
        show_shift_times: undefined,
        // Only when the type actually takes options: the text config
        // schemas are extra="forbid", so even an empty array 422s the save.
        ...(OPTION_BEARING_TYPES.includes(field.question_type) ? { options } : {}),
      },
    };
  }
  const meta = PRESETS[kind];
  const questionType = meta.allowedQuestionTypes.includes(field.question_type)
    ? field.question_type
    : meta.defaultQuestionType;
  // A tournament with exactly one track has nothing to actually choose, so
  // it's filled in immediately rather than leaving a "pick the one option
  // you have" control behind. Availability is the exception: only a
  // competition day can hold shifts, so a sole *cosmetic* track is not an
  // answer for it.
  const soleTrack = soleTrackOf(tracks);
  const soleAvailabilityTrack = soleTrack?.is_primary ? soleTrack : undefined;
  const fieldKey =
    kind === "availability"
      ? buildAvailabilityFieldKey(soleAvailabilityTrack?.id ?? null)
      : kind === "lunch"
        ? buildLunchFieldKey(soleTrack?.id ?? null, "")
        : kind === "event_preference"
          ? buildEventPreferenceFieldKey(soleTrack?.id ?? null)
          : "track_status_";
  // Seeds one starter row for the option-bearing types — entity-shaped (an
  // empty id array to fill in via the picker) for availability/
  // event_preference, plain freeform for lunch — rather than leaving the TD
  // looking at an empty list with nothing to click but "Add option."
  // Lunch also allows short_text/long_text, which take no options at all;
  // carryOptions returns [] for those, and it must not reach the config
  // since TextConfig is extra="forbid" and rejects even an empty array.
  const options = carryOptions(field, kind, questionType);
  return {
    field_key: fieldKey,
    question_type: questionType,
    customValuesEnabled: hasCustomValues(options),
    config: {
      ...sanitizeConfigForType(field.config, questionType),
      required: kind === "track_status" ? true : (field.config?.required ?? false),
      // Only availability opts into track statuses via this flag; every
      // other kind (track_status included — its key alone enables them)
      // must not carry it over.
      track_status_enabled:
        kind === "availability" ? field.config?.track_status_enabled : undefined,
      show_shift_times: kind === "availability" ? field.config?.show_shift_times : undefined,
      ...(OPTION_BEARING_TYPES.includes(questionType) ? { options } : {}),
    },
  };
}

const SAME_FORM_DUPLICATE_MESSAGE: Record<PresetKind, string> = {
  availability: "Another question here already uses this track and key. Change one of them.",
  event_preference:
    "Another question here already asks for this track's events. Pick another track.",
  lunch: "Another question here already asks this track and category. Change one of them.",
  track_status: "Another question here already uses this key. Change it.",
};

const KIND_OPTIONS: { value: PresetKind; label: string }[] = [
  { value: "availability", label: "Availability" },
  { value: "event_preference", label: "Event" },
  { value: "lunch", label: "Lunch" },
  { value: "track_status", label: "Track Status" },
];

// Reserved-key presets (availability_{track_id}, event_preference_{track_id},
// lunch_{track_id}_{category}), separate from FieldKeyPopover's free-text key
// because a preset takes its own parameters. Changing the preset keeps the
// option rows and their branch targets; see carryOptions.
export function PresetPopover({
  field,
  onFieldChange,
  tracks,
  onOpen,
  errors,
  saveAttempt,
  demandComplete,
  open,
  onOpenChange,
  allFields,
}: {
  field: EditableField;
  onFieldChange: (updates: Partial<EditableField>) => void;
  /** The form's staged questions, for the live same-form duplicate check. */
  allFields: EditableField[];
  /** The tournament's live tracks — every reserved key but track_status is
      scoped to one. Empty while still loading (or on a chapter-owned form
      with no tournament). */
  tracks: TournamentTrack[];
  /** Fires when the panel opens, so the tracks are refetched rather than read
      from a snapshot that a long-open tab may have let go stale. */
  onOpen?: () => void;
  errors: string[];
  /** Bumped by FieldList each time a Save attempt fails validation — see
      FieldKeyPopover's identical prop for why this (not just `errors`) is
      what drives auto-opening. */
  saveAttempt: number;
  /** Set when the card body sent the TD here because a picker needs the
      preset finished — shows the incomplete-preset error without waiting for
      a save attempt, since the thing they just clicked is already blocked. */
  demandComplete?: boolean;
  /** Owned by FieldToolbar (shared with FieldKeyPopover) — only one of the
      two can be open at a time, so this can't be local state. */
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const presetKind = activePresetKind(field.field_key);
  const incompleteError =
    errors.find(isPresetError) ??
    (demandComplete && presetKind && field.field_key.endsWith("_")
      ? presetIncompleteMessage(presetKind)
      : undefined);
  // A field_key collision with another form's field is only ever caught at
  // Save (FieldKeyPopover's own client-side blur check can't see across
  // forms) — see useFormValidation's handle422. Once this field is
  // preset-keyed, that's a preset-parameter problem, not a plain-key one, so
  // it's this popover's to show rather than FieldKeyPopover's (which locks
  // its input the moment a preset is active).
  const rawDuplicateError = presetKind ? errors.find(isFieldKeyError) : undefined;
  // Unlike incompleteError (whose displayed text is re-derived live per input
  // — see AvailabilityParams etc.), the collision message itself is a static
  // snapshot from the last failed Save, naming whatever key was rejected
  // then. Once the TD changes any preset parameter that key is stale, so it's
  // dismissed the same way FieldKeyPopover clears its own localError: on the
  // next field_key change, not on the next validate() pass.
  const [dupDismissed, setDupDismissed] = useState(false);
  const [prevFieldKey, setPrevFieldKey] = useState(field.field_key);
  if (field.field_key !== prevFieldKey) {
    setPrevFieldKey(field.field_key);
    setDupDismissed(true);
  }
  // Checked live, unlike the cross-form collision above: a duplicated question
  // starts out sharing its source's preset, and should say so right away.
  const sameFormDuplicate =
    !!presetKind &&
    !field.field_key.endsWith("_") &&
    allFields.some(
      (other) =>
        other.clientKey !== field.clientKey && effectiveFieldKey(other) === field.field_key,
    );
  const duplicateError =
    presetKind && sameFormDuplicate
      ? SAME_FORM_DUPLICATE_MESSAGE[presetKind]
      : dupDismissed
        ? undefined
        : rawDuplicateError;
  const keyError = incompleteError ?? duplicateError;

  const attemptFailed = saveAttempt > 0 && !!(incompleteError || rawDuplicateError);
  // Starts at 0, not saveAttempt: a popover mounted after a failed Save still shows its error.
  const [seenAttempt, setSeenAttempt] = useState(0);
  if (saveAttempt !== seenAttempt) {
    setSeenAttempt(saveAttempt);
    if (attemptFailed) setDupDismissed(false);
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs on each save attempt, not on every input change
  useEffect(() => {
    if (attemptFailed) onOpenChange(true);
  }, [saveAttempt]);

  function applyPresetKind(kind: PresetKind | null) {
    onFieldChange(presetKindUpdates(field, kind, tracks));
  }

  return (
    <FormPopover
      trigger={
        <Button
          type="button"
          variant={keyError ? "danger" : open ? "primary" : "secondary"}
          size="sm"
          iconOnly
          title="Presets"
        >
          <IconPresets size={14} />
        </Button>
      }
      width={250}
      side="right"
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (next) onOpen?.();
      }}
      closeOnOutsideClick={false}
    >
      {() => (
        <div style={{ display: "flex", flexDirection: "column", gap: "12px" }}>
          <div>
            <span
              style={{
                display: "block",
                marginBottom: "8px",
                fontFamily: "var(--font-sans)",
                fontSize: "11px",
                fontWeight: 600,
                textTransform: "uppercase",
                letterSpacing: "0.07em",
                color: "var(--color-text-tertiary)",
              }}
            >
              Preset
            </span>
            <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
              <Dropdown
                options={KIND_OPTIONS}
                value={presetKind ?? ""}
                onChange={(value) => applyPresetKind(value as PresetKind)}
                placeholder="No preset"
                size="sm"
                fullWidth
              />
              {presetKind && (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  iconOnly
                  title="Clear preset"
                  onClick={() => applyPresetKind(null)}
                  style={{ width: "28px", height: "28px", padding: 0, flexShrink: 0 }}
                >
                  <IconX size={14} />
                </Button>
              )}
            </div>
          </div>
          {duplicateError && (
            <p
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "12px",
                color: "var(--color-danger)",
              }}
            >
              {duplicateError}
            </p>
          )}
          {presetKind && (
            <PresetParams
              field={field}
              onFieldChange={onFieldChange}
              tracks={tracks}
              showErrors={!!incompleteError}
            />
          )}
        </div>
      )}
    </FormPopover>
  );
}

/** The settings a preset takes (its track, key and switches), for whichever preset the field has. */
// The params' field background: the default gray in the preset popover, white where they sit
// on a gray section (an import question's source section).
const ParamsVariant = createContext<"primary" | "secondary">("primary");

export function PresetParams({
  field,
  onFieldChange,
  tracks,
  showErrors,
  variant = "primary",
}: {
  field: EditableField;
  onFieldChange: (updates: Partial<EditableField>) => void;
  tracks: TournamentTrack[];
  showErrors: boolean;
  /** The params' field background; see ParamsVariant. */
  variant?: "primary" | "secondary";
}) {
  const presetKind = activePresetKind(field.field_key);
  return (
    <ParamsVariant.Provider value={variant}>
      {presetKind === "availability" && (
        <>
          <AvailabilityParams
            field={field}
            onFieldChange={onFieldChange}
            tracks={tracks}
            showErrors={showErrors}
          />
          <SwitchRow label="Show shift times">
            <Switch
              checked={field.config?.show_shift_times !== false}
              onChange={(checked) =>
                onFieldChange({ config: { ...field.config, show_shift_times: checked } })
              }
            />
          </SwitchRow>
          <SwitchRow label="Also update track status">
            <Switch
              checked={!!field.config?.track_status_enabled}
              onChange={(checked) =>
                onFieldChange({
                  config: {
                    ...field.config,
                    track_status_enabled: checked,
                    options: field.config?.options?.map((option) => {
                      if (checked && Array.isArray(option.value)) {
                        const shiftIds = option.value.every((value) => typeof value === "number")
                          ? (option.value as number[])
                          : [];
                        return {
                          ...option,
                          value: { shift_ids: shiftIds, track_statuses: [] },
                        };
                      }
                      if (
                        !checked &&
                        typeof option.value === "object" &&
                        !Array.isArray(option.value)
                      ) {
                        return { ...option, value: option.value.shift_ids ?? [] };
                      }
                      return option;
                    }),
                  },
                })
              }
            />
          </SwitchRow>
        </>
      )}
      {presetKind === "event_preference" && (
        <EventPreferenceParams
          field={field}
          onFieldChange={onFieldChange}
          tracks={tracks}
          showErrors={showErrors}
        />
      )}
      {presetKind === "lunch" && (
        <LunchParams
          field={field}
          onFieldChange={onFieldChange}
          tracks={tracks}
          showErrors={showErrors}
        />
      )}
      {presetKind === "track_status" && (
        <TrackStatusParams field={field} onFieldChange={onFieldChange} showErrors={showErrors} />
      )}
    </ParamsVariant.Provider>
  );
}

function TrackStatusParams({
  field,
  onFieldChange,
  showErrors,
}: {
  field: EditableField;
  onFieldChange: (updates: Partial<EditableField>) => void;
  showErrors: boolean;
}) {
  const variant = useContext(ParamsVariant);
  const { suffix: parsedSuffix } = parseTrackStatusFieldKey(field.field_key);
  const [suffix, setSuffix] = useState(parsedSuffix);
  function handleChange(value: string) {
    setSuffix(value);
    onFieldChange({ field_key: buildTrackStatusFieldKey(value) });
  }
  return (
    <Input
      variant={variant}
      label="Key"
      required
      placeholder="e.g. volunteer interest"
      value={suffix}
      onChange={(e) => handleChange(e.target.value)}
      size="sm"
      fullWidth
      error={showErrors && !parsedSuffix ? "Key is required." : undefined}
    />
  );
}

// Local suffix state, synced FROM field_key but not read straight back out
// of it on every keystroke — same reasoning as LunchParams' category below.
// Unlike lunch's category, the suffix here is optional: it only exists to
// disambiguate two fields sharing a date across different forms, so leaving
// it blank is a valid, complete field_key on its own.
function AvailabilityParams({
  field,
  onFieldChange,
  tracks,
  showErrors,
}: {
  field: EditableField;
  onFieldChange: (updates: Partial<EditableField>) => void;
  tracks: TournamentTrack[];
  showErrors: boolean;
}) {
  const variant = useContext(ParamsVariant);
  const parsed = parseAvailabilityFieldKey(field.field_key);
  const [suffix, setSuffixState] = useState(parsed.suffix);
  // Competition days only: a cosmetic track has no shifts, so an
  // availability question on one could never offer anything to pick.
  const shiftTracks = tracks.filter((track) => track.is_primary);

  function setTrack(trackId: number) {
    onFieldChange({ field_key: buildAvailabilityFieldKey(trackId, suffix) });
  }

  function setSuffix(newSuffix: string) {
    setSuffixState(newSuffix);
    onFieldChange({ field_key: buildAvailabilityFieldKey(parsed.trackId, newSuffix) });
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
      <PresetTrackPicker
        value={parsed.trackId}
        tracks={shiftTracks}
        allTracks={tracks}
        onChange={setTrack}
        showErrors={showErrors}
        soleReason="Only one competition day track"
      />
      <Input
        variant={variant}
        label="Key (optional)"
        placeholder="e.g. confirmation"
        value={suffix}
        onChange={(e) => setSuffix(e.target.value)}
        size="sm"
        fullWidth
      />
    </div>
  );
}

// The track a preset binds to. A simple tournament's one track has nothing to
// choose, so once TrackPicker has filled it in the picker hides. Otherwise,
// when `tracks` narrows to one, it stays visible but locked, with `soleReason`.
function PresetTrackPicker({
  value,
  tracks,
  allTracks,
  onChange,
  showErrors,
  soleReason,
}: {
  value: number | null;
  /** The tracks this preset may bind to. */
  tracks: TournamentTrack[];
  /** Every live track, which decides whether the tournament is simple. */
  allTracks: TournamentTrack[];
  onChange: (trackId: number) => void;
  showErrors: boolean;
  soleReason: string;
}) {
  const variant = useContext(ParamsVariant);
  if (isSimpleMode(allTracks) && value !== null) return null;
  return (
    <TrackPicker
      variant={variant}
      label="Track"
      required
      size="sm"
      fullWidth
      emptyPlaceholder="Loading tracks…"
      value={value}
      tracks={tracks}
      onChange={onChange}
      error={showErrors && value === null ? "Track is required." : undefined}
      helper={tracks.length === 1 ? soleReason : undefined}
    />
  );
}

function EventPreferenceParams({
  field,
  onFieldChange,
  tracks,
  showErrors,
}: {
  field: EditableField;
  onFieldChange: (updates: Partial<EditableField>) => void;
  tracks: TournamentTrack[];
  showErrors: boolean;
}) {
  const { trackId } = parseEventPreferenceFieldKey(field.field_key);

  return (
    <PresetTrackPicker
      value={trackId}
      tracks={tracks}
      allTracks={tracks}
      onChange={(next) => onFieldChange({ field_key: buildEventPreferenceFieldKey(next) })}
      showErrors={showErrors}
      soleReason="Only one track"
    />
  );
}

// Local date/category state, synced FROM field_key but not read straight
// back out of it on every keystroke — buildLunchFieldKey collapses to the
// bare "lunch_" sentinel whenever *either* half is still missing (there's no
// valid "lunch_{date}_" partial shape), so deriving the category input's
// value straight from field_key would make it snap back to empty on every
// character typed until a date happens to already be set too. Local state
// lets each half hold what was actually typed regardless of whether the
// other one is filled in yet.
function LunchParams({
  field,
  onFieldChange,
  tracks,
  showErrors,
}: {
  field: EditableField;
  onFieldChange: (updates: Partial<EditableField>) => void;
  tracks: TournamentTrack[];
  showErrors: boolean;
}) {
  const variant = useContext(ParamsVariant);
  const parsed = parseLunchFieldKey(field.field_key);
  const [trackId, setTrackIdState] = useState(parsed.trackId);
  const [category, setCategoryState] = useState(parsed.category);

  function setTrack(next: number) {
    setTrackIdState(next);
    onFieldChange({ field_key: buildLunchFieldKey(next, category) });
  }

  function setCategory(newCategory: string) {
    setCategoryState(newCategory);
    onFieldChange({ field_key: buildLunchFieldKey(trackId, newCategory) });
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
      <PresetTrackPicker
        value={trackId}
        tracks={tracks}
        allTracks={tracks}
        onChange={setTrack}
        showErrors={showErrors}
        soleReason="Only one track"
      />
      <Input
        variant={variant}
        font="sans"
        label="Category"
        required
        placeholder="e.g. Protein"
        value={category}
        onChange={(e) => setCategory(e.target.value)}
        size="sm"
        fullWidth
        error={showErrors && !category ? "Category is required." : undefined}
      />
    </div>
  );
}

function SwitchRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: "12px",
      }}
    >
      <span
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "12px",
          color: "var(--color-text-secondary)",
        }}
      >
        {label}
      </span>
      {children}
    </div>
  );
}
