import type { FormField, FormFieldOption } from "@/lib/api";

// Custom values: an option's stored `value` differs from the label respondents
// see (e.g. label "Yes, I'll be there", value "yes"). Off by default, where
// the value just follows the label.

export function hasCustomValues(options: FormFieldOption[] | null | undefined): boolean {
  return customValueCount(options) > 0;
}

export function customValueCount(options: FormFieldOption[] | null | undefined): number {
  return (options ?? []).filter((o) => typeof o.value === "string" && o.value !== o.label).length;
}

// Seeds the builder's custom-values toggle from a loaded field, so it reflects
// real data instead of hiding values an earlier session set up.
export function deriveCustomValuesEnabled(field: FormField): boolean {
  const config = field.config;
  return (
    hasCustomValues(config?.options) ||
    hasCustomValues(config?.rows) ||
    hasCustomValues(config?.columns)
  );
}

// Turning custom values off folds each value back into its label.
export function withoutCustomValues<T extends FormFieldOption>(options: T[]): T[] {
  return options.map((o) => ({ ...o, value: o.label }));
}
