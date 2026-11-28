"use client";

import { createContext, useContext } from "react";
import { ImportChecklist } from "@/components/forms/import/ImportChecklist";
import { ImportMappingEditor } from "@/components/forms/import/ImportMappingEditor";
import { tournamentAddon } from "@/components/forms/tournament/tournamentAddon";
import type { ImportSource } from "@/lib/api";
import type { ExtendableField, FormBuilderAddon } from "@/lib/forms/builderAddon";

// Provided by the builder page rather than the add-on, so a refreshed source (a new tab's
// headers) reaches the mapping editors without remounting the builder and its unsaved edits.
export const ImportSourceContext = createContext<ImportSource | null>(null);

export function useImportSource(): ImportSource {
  const source = useContext(ImportSourceContext);
  if (!source) throw new Error("useImportSource is used outside an import form's builder");
  return source;
}

const LABELS_LOCKED_REASON =
  "Locked to the Google Form's labels, since the source's cells match them. Use a custom value to change how it shows.";

function withImport(labelsLocked: boolean): FormBuilderAddon {
  return {
    ...tournamentAddon,
    extendField: (field: ExtendableField) => ({
      ...tournamentAddon.extendField(field),
      requiredLocked: true,
      allowsBranching: false,
      ...(labelsLocked ? { labelsLockedReason: LABELS_LOCKED_REASON } : {}),
    }),
    FieldFooter: ImportMappingEditor,
    Aside: ImportChecklist,
  };
}

const IMPORT_ADDON = withImport(false);
const GOOGLE_FORM_IMPORT_ADDON = withImport(true);

/** The tournament add-on, plus what an import form needs: each question's column mapping, no
 *  required questions or branching, and options fixed to a Google Form's when one supplied
 *  them. Needs ImportSourceContext above the builder. */
export function importAddon(source: ImportSource): FormBuilderAddon {
  return source.google_form_id ? GOOGLE_FORM_IMPORT_ADDON : IMPORT_ADDON;
}
