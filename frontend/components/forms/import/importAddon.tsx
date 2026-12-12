"use client";

import { createContext, useContext } from "react";
import { ImportChecklist } from "@/components/forms/import/ImportChecklist";
import { ImportMappingEditor } from "@/components/forms/import/ImportMappingEditor";
import { tournamentAddon } from "@/components/forms/tournament/tournamentAddon";
import type { ImportSource } from "@/lib/api";
import type {
  AddonToolbarProps,
  ExtendableField,
  FormBuilderAddon,
} from "@/lib/forms/builderAddon";
import type { EditableField } from "@/lib/forms/editableField";

// Provided by the builder page rather than the add-on, so a refreshed source (a new tab's
// headers) reaches the mapping editors without remounting the builder and its unsaved edits.
export const ImportSourceContext = createContext<ImportSource | null>(null);

export function useImportSource(): ImportSource {
  const source = useContext(ImportSourceContext);
  if (!source) throw new Error("useImportSource is used outside an import form's builder");
  return source;
}

const FROM_FORM_REASON = "Taken from the Google Form, whose wording the source's cells match.";

/** An import form's questions are never required, though some presets turn Required on. */
export function neverRequired(updates: Partial<EditableField>): Partial<EditableField> {
  return updates.config ? { ...updates, config: { ...updates.config, required: false } } : updates;
}

function ImportToolbar(props: AddonToolbarProps) {
  const Toolbar = tournamentAddon.Toolbar;
  if (!Toolbar) return null;
  return (
    <Toolbar {...props} onFieldChange={(updates) => props.onFieldChange(neverRequired(updates))} />
  );
}

/** The tournament add-on, plus what an import form needs: each question's column mapping, no
 *  required questions or branching, and a Google Form question's wording and options kept as
 *  the form has them. Needs ImportSourceContext above the builder. */
export const importAddon: FormBuilderAddon = {
  ...tournamentAddon,
  extendField: (field: ExtendableField) => {
    const fromForm = !!field.import_mapping?.from_google_form;
    return {
      ...tournamentAddon.extendField(field),
      requiredLocked: true,
      allowsBranching: false,
      ...(fromForm
        ? { labelsLockedReason: FROM_FORM_REASON, wordingLockedReason: FROM_FORM_REASON }
        : {}),
    };
  },
  Toolbar: ImportToolbar,
  FieldFooter: ImportMappingEditor,
  Aside: ImportChecklist,
};
