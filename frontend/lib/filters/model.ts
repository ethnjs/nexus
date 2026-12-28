import type { ReactNode } from "react";
import type {
  FilterCondition,
  FilterGroup,
  FilterOp,
  FilterOptionGroup,
  FilterOptionItem,
} from "@/lib/api";
import { formatTimeOfDay } from "@/lib/timeFormat";

/**
 * One field a table can be filtered by.
 *
 * Client-side tables give `rowValues`, which the matcher reads; the roster
 * filters on the server and leaves it out.
 */
export interface FilterField<Row = never> {
  key: string;
  label: string;
  icon?: ReactNode;
  /** Heading the field is listed under in the field picker. */
  section?: string;
  ops: readonly FilterOp[];
  /** What a value is: picked from `options` (or a group's), a date, or a
   *  time of day ("HH:mm"). */
  kind?: "options" | "date" | "time";
  options?: FilterOptionItem[];
  /** Paired fields: a row picks one of these first, then its options. */
  groups?: FilterOptionGroup[];
  /** Placeholder for the group picker ("Which track"). */
  groupLabel?: string;
  /** With a single group, leave its picker out rather than showing it
   *  locked: a one-track tournament has no track to choose. */
  hideSingleGroup?: boolean;
  /** Yes/no fields: one value at a time, so the operator reads "is". */
  single?: boolean;
  /** How values are picked. Defaults to buttons for a handful of options,
   *  chips with a searchable picker for more. */
  control?: "buttons" | "divisions" | "chips";
  /** Chips only: force the picker's search on, for a list that is long in
   *  practice even when it starts short. */
  searchable?: boolean;
  /** Chips only: each picked value can be narrowed to some of these, stored
   *  as "{value}:{scope}" (a role held on Day 1). */
  scopes?: FilterOptionItem[];
  /** Ranked answers: the operator picker also bounds the rank ("ranked any
   *  of in the top 3"), stored as one more value, "rank:{op}:{n}". */
  rank?: boolean;
  /** "Is any of" takes typed values, for answers with no options to pick. */
  freeText?: boolean;
  /** Wording for an operator where the stock one reads oddly ("is empty"
   *  on lunch is "not answered"). */
  opLabels?: Partial<Record<FilterOp, string>>;
  /** The row's values for this field, as option values or ISO dates; empty
   *  when it has none. `group` is the row's group for a paired field. */
  rowValues?: (row: Row, group: string | null) => string[];
}

export const OP_LABELS: Record<FilterOp, string> = {
  any_of: "is any of",
  all_of: "is all of",
  none_of: "is none of",
  contains_any_of: "contains any of",
  contains_all_of: "contains all of",
  contains_none_of: "contains none of",
  empty: "is empty",
  not_empty: "is not empty",
  before: "is before",
  after: "is after",
  within_last: "is within the last",
  within_next: "is within the next",
  between: "is within",
};

const SINGLE_OP_LABELS: Partial<Record<FilterOp, string>> = { any_of: "is", none_of: "is not" };

export const VALUELESS_OPS: ReadonlySet<FilterOp> = new Set(["empty", "not_empty"]);
export const DAY_COUNT_OPS: ReadonlySet<FilterOp> = new Set(["within_last", "within_next"]);
export const CONTAINS_OPS: ReadonlySet<FilterOp> = new Set([
  "contains_any_of",
  "contains_all_of",
  "contains_none_of",
]);

export function opLabel(field: FilterField<never> | undefined, op: FilterOp, count = 2): string {
  const custom = field?.opLabels?.[op];
  if (custom) return custom;
  const single = field?.single || count === 1 ? SINGLE_OP_LABELS[op] : undefined;
  return single ?? OP_LABELS[op];
}

export function emptyFilter(): FilterGroup {
  return { op: "and", conditions: [] };
}

export function isGroup(item: FilterCondition | FilterGroup): item is FilterGroup {
  return "conditions" in item;
}

/** A fresh row on `field`. A field with one group starts on it, since
 *  there is nothing else to pick. */
export function newCondition(field: FilterField<never>): FilterCondition {
  const group = field.groups?.length === 1 ? field.groups[0].value : null;
  return { field: field.key, group, op: field.ops[0], values: [] };
}

/** Whether a row says enough to filter by. A half-built row (no values yet,
 *  no group picked) is kept in the draft but narrows nothing. */
export function isConditionComplete(
  condition: FilterCondition,
  field: FilterField<never> | undefined,
): boolean {
  if (!field?.ops.includes(condition.op)) return false;
  if (field.groups && !condition.group) return false;
  if (VALUELESS_OPS.has(condition.op)) return true;
  if (DAY_COUNT_OPS.has(condition.op)) return /^\d+$/.test(condition.values[0] ?? "");
  if (condition.op === "between")
    return condition.values.length === 2 && condition.values.some(Boolean);
  const rank = rankOf(condition);
  if (rank && !/^\d+$/.test(rank.n)) return false;
  return condition.values.length > 0;
}

function* leaves(filter: FilterGroup): Generator<FilterCondition> {
  for (const item of filter.conditions) {
    if (isGroup(item)) yield* leaves(item);
    else yield item;
  }
}

/** Whether any row, inside groups too, is on `key`. */
export function filterUses(filter: FilterGroup | null | undefined, key: string): boolean {
  if (!filter) return false;
  for (const condition of leaves(filter)) if (condition.field === key) return true;
  return false;
}

/** Whether all, some, or none of a filter's rows are on fields this table lacks,
 *  which narrow nothing here. */
export function missingFields(
  filter: FilterGroup,
  fields: Map<string, FilterField<never>>,
): "all" | "some" | "none" {
  const rows = [...leaves(filter)];
  const missing = rows.filter((row) => !fields.has(row.field)).length;
  if (missing === 0) return "none";
  return missing === rows.length ? "all" : "some";
}

export const RANK_PREFIX = "rank:";
const RANK_SYMBOLS: Record<string, string> = { lt: "<", le: "≤", eq: "=", ge: "≥", gt: ">" };

/** A row's rank bound, from its "rank:{op}:{n}" value. */
export function rankOf(condition: FilterCondition): { op: string; n: string } | null {
  const value = condition.values.find((v) => v.startsWith(RANK_PREFIX));
  if (!value) return null;
  const [op = "", n = ""] = value.slice(RANK_PREFIX.length).split(":");
  return { op, n };
}

// The bounds the operator picker offers beside each operator. A saved row
// holding another one (lt, ge, gt) still filters and is listed as it is.
const RANK_BOUNDS: Partial<Record<FilterOp, { op: string; label: string }[]>> = {
  any_of: [
    { op: "le", label: "in the top" },
    { op: "eq", label: "at exactly" },
  ],
  none_of: [{ op: "le", label: "in the top" }],
};

/** A rank field's operator picker entry: the operator, plus ":{rank op}" when bounded. */
export function rankEntryKey(condition: FilterCondition): string {
  const rank = rankOf(condition);
  return rank ? `${condition.op}:${rank.op}` : condition.op;
}

function rankEntryLabel(field: FilterField<never>, op: FilterOp, rankOp: string | null): string {
  const base = opLabel(field, op);
  if (!rankOp) return base;
  const bound = RANK_BOUNDS[op]?.find((b) => b.op === rankOp)?.label;
  return `${base} ${bound ?? `at rank ${RANK_SYMBOLS[rankOp] ?? rankOp}`}`;
}

/** A rank field's operator picker: each operator, then its rank bounds. */
export function rankEntries(
  field: FilterField<never>,
  condition: FilterCondition,
): { value: string; label: string }[] {
  const entries = field.ops.flatMap((op) => [
    { value: op, label: opLabel(field, op) },
    ...(RANK_BOUNDS[op] ?? []).map((bound) => ({
      value: `${op}:${bound.op}`,
      label: rankEntryLabel(field, op, bound.op),
    })),
  ]);
  const current = rankEntryKey(condition);
  const rank = rankOf(condition);
  if (rank && !entries.some((entry) => entry.value === current)) {
    entries.push({ value: current, label: rankEntryLabel(field, condition.op, rank.op) });
  }
  return entries;
}

/** What a row still needs before it can filter, or null if nothing. A row
 *  with no field yet is simply dropped, so it needs nothing. */
export function conditionProblem(
  condition: FilterCondition,
  field: FilterField<never> | undefined,
): string | null {
  if (!field || isConditionComplete(condition, field)) return null;
  if (field.groups && !condition.group) {
    return `Pick ${(field.groupLabel ?? "which one").toLowerCase()}.`;
  }
  if (condition.op === "before" || condition.op === "after") return "Pick a date.";
  if (DAY_COUNT_OPS.has(condition.op)) return "Enter a number of days.";
  if (condition.op === "between") return "Pick a start or end time.";
  const rank = rankOf(condition);
  if (rank && !/^\d+$/.test(rank.n)) return "Enter a rank.";
  if (CONTAINS_OPS.has(condition.op) || field.freeText) return "Type at least one value.";
  return "Pick at least one value.";
}

/** The badge count: rows that actually filter, inside groups too. Without
 *  `fields` every row counts, so pass them where a saved filter can bring in
 *  a field this table lacks. */
export function countActiveConditions(
  filter: FilterGroup | null | undefined,
  fields?: Map<string, FilterField<never>>,
): number {
  if (!filter) return 0;
  let count = 0;
  for (const condition of leaves(filter)) {
    if (!fields || isConditionComplete(condition, fields.get(condition.field))) count++;
  }
  return count;
}

/** The filter with half-built rows and emptied groups dropped: what gets
 *  saved, sent to the roster, or compared against defaults. A row on a field
 *  this table lacks stays: a saved filter may come from a page that has it. */
export function pruneFilter(
  filter: FilterGroup,
  fields: Map<string, FilterField<never>>,
): FilterGroup {
  const conditions: (FilterCondition | FilterGroup)[] = [];
  for (const item of filter.conditions) {
    if (isGroup(item)) {
      const inner = pruneFilter(item, fields);
      if (inner.conditions.length > 0) conditions.push(inner);
    } else if (item.field !== "" && !fields.has(item.field)) {
      conditions.push(item);
    } else if (isConditionComplete(item, fields.get(item.field))) {
      conditions.push(VALUELESS_OPS.has(item.op) ? { ...item, values: [] } : item);
    }
  }
  return { op: filter.op, conditions };
}

/** A stored filter, kept to what this table can still show: rows on a field
 *  the table no longer has are dropped, so nothing narrows from nowhere. */
export function filterFromStored(
  stored: FilterGroup | null | undefined,
  fields: Map<string, FilterField<never>>,
): FilterGroup {
  if (!stored || !Array.isArray(stored.conditions)) return emptyFilter();
  const keep = (item: FilterCondition | FilterGroup): boolean =>
    isGroup(item) ? true : fields.has(item.field);
  return {
    op: stored.op === "or" ? "or" : "and",
    conditions: stored.conditions
      .filter(keep)
      .map((item) =>
        isGroup(item)
          ? { op: item.op === "or" ? "or" : "and", conditions: item.conditions.filter(keep) }
          : item,
      ),
  };
}

function canonical(item: FilterCondition | FilterGroup): unknown {
  return isGroup(item)
    ? [item.op, item.conditions.map(canonical)]
    : [item.field, item.group ?? null, item.op, item.values];
}

/** Whether two filters say the same thing, however their JSON was ordered. */
export function sameFilter(a: FilterGroup, b: FilterGroup): boolean {
  return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
}

export function fieldMap<Row>(fields: FilterField<Row>[]): Map<string, FilterField<Row>> {
  return new Map(fields.map((field) => [field.key, field]));
}

/** A row in words, for suggestions and saved-filter previews:
 *  "Track status: Day 1 is any of Confirmed, Interested". */
export function describeCondition(
  condition: FilterCondition,
  field: FilterField<never> | undefined,
): string {
  if (!field) return condition.field;
  const group = condition.group
    ? field.groups?.find((g) => g.value === condition.group)
    : undefined;
  const subject = group ? `${field.label}: ${group.label}` : field.label;
  const options = group?.options ?? field.options ?? [];
  const labelOf = (value: string) =>
    options.find((option) => option.value === value)?.label ?? value;
  const named = condition.values
    .filter((value) => !value.startsWith(RANK_PREFIX))
    .map((value) => {
      const [base, scope] = value.split(":");
      const scopeLabel = scope && field.scopes?.find((s) => s.value === scope)?.label;
      return scopeLabel ? `${labelOf(base)} (${scopeLabel})` : labelOf(value);
    });
  const rank = rankOf(condition);
  const verb = rank
    ? `${rankEntryLabel(field, condition.op, rank.op)} ${rank.n}`
    : opLabel(field, condition.op, named.length);
  if (VALUELESS_OPS.has(condition.op)) return `${subject} ${verb}`;
  if (DAY_COUNT_OPS.has(condition.op)) return `${subject} ${verb} ${named[0] ?? "…"} days`;
  if (condition.op === "between") {
    const [from, to] = condition.values;
    return `${subject} ${verb} ${from ? formatTimeOfDay(from) : "…"}–${to ? formatTimeOfDay(to) : "…"}`;
  }
  if (named.length > 0) return `${subject} ${verb} ${named.join(", ")}`;
  return rank ? `${subject} ${verb}` : `${subject} ${verb} …`;
}
