"use client";

import { createContext, type ReactNode, useContext } from "react";
import { ImportMappingEditor } from "@/components/forms/import/ImportMappingEditor";
import { tournamentAddon } from "@/components/forms/tournament/tournamentAddon";
import type { Form, ImportSource } from "@/lib/api";
import type { ExtendableField, FormBuilderAddon } from "@/lib/forms/builderAddon";

const ImportSourceContext = createContext<ImportSource | null>(null);

export function useImportSource(): ImportSource {
  const source = useContext(ImportSourceContext);
  if (!source) throw new Error("useImportSource is used outside an import form's builder");
  return source;
}

const LABELS_LOCKED_REASON =
  "Locked to the Google Form's labels, since the source's cells match them. Use a custom value to change how it shows.";

/** The tournament add-on, plus what an import form needs: each question's column mapping,
 *  no required questions or branching, and option labels locked to a Google Form. */
export function importAddon(source: ImportSource): FormBuilderAddon {
  function Provider({ form, children }: { form: Form; children: ReactNode }) {
    return (
      <tournamentAddon.Provider form={form}>
        <ImportSourceContext.Provider value={source}>{children}</ImportSourceContext.Provider>
      </tournamentAddon.Provider>
    );
  }
  return {
    ...tournamentAddon,
    Provider,
    extendField: (field: ExtendableField) => ({
      ...tournamentAddon.extendField(field),
      requiredLocked: true,
      allowsBranching: false,
      ...(source.google_form_id ? { labelsLockedReason: LABELS_LOCKED_REASON } : {}),
    }),
    FieldFooter: ImportMappingEditor,
  };
}
