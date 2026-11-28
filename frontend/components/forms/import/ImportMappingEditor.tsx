"use client";

import { useEffect } from "react";
import { useImportSource } from "@/components/forms/import/importAddon";
import { destinationLabel, SavesTo } from "@/components/forms/import/SavesTo";
import { Dropdown } from "@/components/ui/Dropdown";
import { Input } from "@/components/ui/Input";
import type {
  FormFieldOption,
  FormQuestionType,
  ImportColumn,
  ImportMapping,
  ImportMappingShape,
} from "@/lib/api";
import type { AddonFieldFooterProps } from "@/lib/forms/builderAddon";
import type { EditableField } from "@/lib/forms/editableField";
import { toPlainText } from "@/lib/markdown";

const SHAPES: { shape: ImportMappingShape; label: string; types: FormQuestionType[] }[] = [
  {
    shape: "column",
    label: "One column",
    types: [
      "short_text",
      "long_text",
      "acknowledgment",
      "single_select_radio",
      "single_select_dropdown",
      "multi_select_checkbox",
    ],
  },
  { shape: "grid", label: "A column per row", types: ["grid_single", "grid_multiple"] },
  {
    shape: "grid_column",
    label: "A column per option, picked by its text",
    types: ["multi_select_checkbox", "single_select_radio"],
  },
  {
    shape: "ranked_rows",
    label: "A column per option, holding its rank",
    types: ["ranked_choice"],
  },
  {
    shape: "ranked_cells",
    label: "A column per rank, naming the option",
    types: ["ranked_choice"],
  },
];

const NO_COLUMN = "";

const labelStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "11px",
  fontWeight: 600,
  textTransform: "uppercase",
  letterSpacing: "0.07em",
  color: "var(--color-text-tertiary)",
} as const;

const noteStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "12px",
  color: "var(--color-text-tertiary)",
} as const;

function shapesFor(type: FormQuestionType) {
  return SHAPES.filter((s) => s.types.includes(type));
}

function newMapping(shape: ImportMappingShape, field: EditableField): ImportMapping {
  const ranks = field.config?.ranks ?? 1;
  return {
    shape,
    columns: [],
    ...(field.import_mapping?.from_google_form ? { from_google_form: true } : {}),
    ...(shape === "grid_column" ? { match: "" } : {}),
    ...(shape === "ranked_rows"
      ? { rank_labels: Array.from({ length: ranks }, (_, i) => String(i + 1)) }
      : {}),
  };
}

/** The options (or a grid's rows) a per-option mapping gives a column each. */
function targetsOf(field: EditableField, shape: ImportMappingShape): FormFieldOption[] {
  const list = shape === "grid" ? field.config?.rows : field.config?.options;
  return (list ?? []).filter((o) => !o.is_archived && !o.is_other);
}

// The backend keeps any option_id it's sent, so a not-yet-saved option gets one here when a
// column is pointed at it: the mapping has to name it before the save that creates it.
function newOptionId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(5)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}

function summary(mapping: ImportMapping | null | undefined): string {
  if (!mapping || mapping.columns.length === 0) return "No column picked yet";
  if (mapping.shape === "column")
    return mapping.lands_in
      ? `Reads ${mapping.columns[0].header} into ${destinationLabel(mapping.lands_in)}`
      : `Reads ${mapping.columns[0].header}`;
  return `Reads ${mapping.columns.length} columns`;
}

/** Edits how one question on an import form reads the source, and summarizes it when collapsed. */
export function ImportMappingEditor({
  field,
  onFieldChange,
  expanded,
  allFields,
}: AddonFieldFooterProps) {
  const source = useImportSource();
  const fitting = shapesFor(field.question_type);
  const stored = field.import_mapping ?? null;
  const fits = !stored || fitting.some((s) => s.shape === stored.shape);
  // A type change can leave a mapping the new type can't take, which would fail the save.
  // Likewise a removed option, or a grid row dragged into the columns, leaves a column naming
  // an option the question no longer has.
  const liveIds = stored ? new Set(targetsOf(field, stored.shape).map((o) => o.option_id)) : null;
  const pruned = stored?.columns.filter((c) => !c.option_id || liveIds?.has(c.option_id));
  const stale = !!stored && !!pruned && pruned.length !== stored.columns.length;
  useEffect(() => {
    if (!fits) onFieldChange({ import_mapping: null });
    else if (stale && stored && pruned)
      onFieldChange({ import_mapping: { ...stored, columns: pruned } });
  }, [fits, stale, stored, pruned, onFieldChange]);
  // With one shape to choose from there's nothing to pick: go straight to its columns.
  const mapping =
    fits && stored ? stored : fitting.length === 1 ? newMapping(fitting[0].shape, field) : null;
  const known = new Set(source.headers);
  const missing =
    source.headers.length > 0
      ? (mapping?.columns ?? []).map((c) => c.header).filter((h) => !known.has(h))
      : [];

  if (!expanded) {
    return (
      <p
        style={{
          ...noteStyle,
          marginTop: "12px",
          color: missing.length ? "var(--color-danger)" : noteStyle.color,
        }}
      >
        {missing.length ? `The source has no column ${missing[0]}.` : summary(mapping)}
      </p>
    );
  }

  function setMapping(next: ImportMapping | null) {
    onFieldChange({ import_mapping: next });
  }

  function columnOptions(current: string | undefined) {
    const options = [
      { value: NO_COLUMN, label: "None" },
      ...source.headers.map((h) => ({ value: h, label: h })),
    ];
    if (current && !known.has(current))
      options.splice(1, 0, { value: current, label: `${current} (not in the source)` });
    return options;
  }

  // One column per option: set or clear the column for `option`, naming it by option_id.
  function setOptionColumn(option: FormFieldOption, header: string) {
    if (!mapping) return;
    const key = mapping.shape === "grid" ? "rows" : "options";
    let optionId = option.option_id;
    let config = field.config;
    if (!optionId) {
      optionId = newOptionId();
      const list = (config?.[key] ?? []).map((o) =>
        o === option ? { ...o, option_id: optionId } : o,
      );
      config = { ...config, [key]: list };
    }
    const others = mapping.columns.filter((c) => c.option_id !== optionId);
    const columns: ImportColumn[] = header ? [...others, { header, option_id: optionId }] : others;
    // Kept in the question's option order, so the mapping reads the way the question does.
    const order = (config?.[key] ?? []).map((o) => o.option_id);
    columns.sort((a, b) => order.indexOf(a.option_id ?? "") - order.indexOf(b.option_id ?? ""));
    onFieldChange({ config, import_mapping: { ...mapping, columns } });
  }

  const shapes = shapesFor(field.question_type);
  const shapeOptions = shapes.map((s) => ({ value: s.shape, label: s.label }));

  return (
    <div
      style={{
        marginTop: "18px",
        padding: "14px 16px",
        borderRadius: "8px",
        background: "var(--color-bg)",
        display: "flex",
        flexDirection: "column",
        gap: "12px",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span style={labelStyle}>Reads from the source</span>
        {shapes.length > 1 && (
          <Dropdown
            options={shapeOptions}
            value={mapping?.shape ?? ""}
            onChange={(value) => setMapping(newMapping(value as ImportMappingShape, field))}
            placeholder="Pick how it reads the source"
            variant="secondary"
            size="sm"
            width={300}
          />
        )}
      </div>
      {source.headers.length === 0 && (
        <p style={noteStyle}>Run a dry run to load the source&rsquo;s columns.</p>
      )}

      {mapping?.shape === "column" && (
        <Dropdown
          label="Column"
          options={columnOptions(mapping.columns[0]?.header)}
          value={mapping.columns[0]?.header ?? NO_COLUMN}
          onChange={(header) => setMapping({ ...mapping, columns: header ? [{ header }] : [] })}
          variant="secondary"
          searchable
          wrapOptions
          fullWidth
        />
      )}

      {mapping?.shape === "grid_column" && (
        <Input
          font="sans"
          variant="secondary"
          label="Picked when its cell includes"
          value={mapping.match ?? ""}
          onChange={(e) => setMapping({ ...mapping, match: e.target.value })}
          placeholder="e.g. Saturday"
          helper="Each option's column is checked for this text."
          fullWidth
        />
      )}

      {mapping?.shape === "ranked_rows" && (
        <Input
          font="sans"
          variant="secondary"
          label="Cell text for each rank"
          value={(mapping.rank_labels ?? []).join(", ")}
          onChange={(e) =>
            setMapping({
              ...mapping,
              rank_labels: e.target.value.split(",").map((label) => label.trim()),
            })
          }
          placeholder="1st choice, 2nd choice, 3rd choice"
          helper="Rank 1 first, separated by commas."
          fullWidth
        />
      )}

      {(mapping?.shape === "grid" ||
        mapping?.shape === "grid_column" ||
        mapping?.shape === "ranked_rows") && (
        <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          {targetsOf(field, mapping.shape).map((option, index) => {
            const column = option.option_id
              ? mapping.columns.find((c) => c.option_id === option.option_id)
              : undefined;
            return (
              <ColumnRow
                key={option.option_id || index}
                label={
                  toPlainText(option.label) ||
                  `${mapping.shape === "grid" ? "Row" : "Option"} ${index + 1}`
                }
                options={columnOptions(column?.header)}
                value={column?.header ?? NO_COLUMN}
                onChange={(header) => setOptionColumn(option, header)}
              />
            );
          })}
        </div>
      )}

      {mapping?.shape === "ranked_cells" && (
        <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          {Array.from({ length: field.config?.ranks ?? 1 }, (_, rank) => {
            const column = mapping.columns[rank];
            // Ranks are read in order, so a rank's column is set only once the one before is.
            const reachable = rank <= mapping.columns.length;
            return (
              <ColumnRow
                // biome-ignore lint/suspicious/noArrayIndexKey: ranks are positions
                key={rank}
                label={`Rank ${rank + 1}`}
                options={columnOptions(column?.header)}
                value={column?.header ?? NO_COLUMN}
                locked={!reachable}
                onChange={(header) =>
                  setMapping({
                    ...mapping,
                    columns: header
                      ? [
                          ...mapping.columns.slice(0, rank),
                          { header },
                          ...mapping.columns.slice(rank + 1),
                        ]
                      : mapping.columns.slice(0, rank),
                  })
                }
              />
            );
          })}
        </div>
      )}

      <SavesTo
        field={field}
        mapping={mapping}
        allFields={allFields}
        onFieldChange={onFieldChange}
      />

      {missing.length > 0 && (
        <p style={{ ...noteStyle, color: "var(--color-danger)" }}>
          The source has no column {missing.join(", ")}. Those answers are left out until it&rsquo;s
          fixed.
        </p>
      )}
    </div>
  );
}

function ColumnRow({
  label,
  options,
  value,
  onChange,
  locked,
}: {
  label: string;
  options: { value: string; label: string }[];
  value: string;
  onChange: (header: string) => void;
  locked?: boolean;
}) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
      <span
        style={{
          flex: "0 0 38%",
          minWidth: 0,
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
        }}
        title={label}
      >
        {label}
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <Dropdown
          options={options}
          value={value}
          onChange={onChange}
          locked={locked}
          variant="secondary"
          size="sm"
          searchable
          wrapOptions
          fullWidth
        />
      </div>
    </div>
  );
}
