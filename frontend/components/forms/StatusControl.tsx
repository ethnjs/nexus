"use client";

import { useState } from "react";
import { FormActionIcon } from "@/components/forms/FormActionIcon";
import { SplitButton, type SplitButtonOption } from "@/components/ui/SplitButton";
import { ApiError, type Form, formsApi } from "@/lib/api";
import { type FormActionOption, formStatusActions } from "@/lib/forms/formStatusActions";

export function StatusControl({
  form,
  onUpdated,
  onDeleted,
  lockedReason,
  action,
}: {
  form: Form;
  onUpdated: (form: Form) => void;
  onDeleted: () => void;
  /** Set when no status move may run at all (archived tournament). */
  lockedReason?: string;
  /** Takes the primary segment, moving every status move into the menu. */
  action?: { label: string; onClick: () => void; disabledReason?: string };
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);

  // The rules for which moves exist live in formStatusActions, shared with
  // the forms table; this only runs them.
  const moves = formStatusActions(form, lockedReason);
  const primary = action ? null : moves[0];
  const rest = action ? moves : moves.slice(1);

  async function run(option: FormActionOption) {
    setError(undefined);
    if (option.action === "delete") {
      try {
        await formsApi.delete(form.id);
        onDeleted();
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Failed to delete form.");
      }
      return;
    }
    setBusy(true);
    try {
      onUpdated(await formsApi.update(form.id, { status: option.target }));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : `Failed to ${option.label.toLowerCase()}.`);
    } finally {
      setBusy(false);
    }
  }

  const options: SplitButtonOption[] = rest.map((option) => ({
    label: option.label,
    subtitle: option.subtitle,
    icon: <FormActionIcon action={option.action} />,
    danger: option.danger,
    disabled: !!option.disabledReason,
    disabledReason: option.disabledReason,
    action: () => run(option),
  }));

  return (
    <div
      style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: "4px" }}
      title={lockedReason ?? (primary ? undefined : action?.disabledReason)}
    >
      <SplitButton
        label={primary ? primary.label : (action?.label ?? "")}
        variant="primary"
        size="md"
        loading={busy}
        primaryDisabled={!!(primary ? primary.disabledReason : action?.disabledReason)}
        onClick={() => (primary ? run(primary) : action?.onClick())}
        options={options}
      />
      {error && (
        <p
          style={{ fontFamily: "var(--font-sans)", fontSize: "12px", color: "var(--color-danger)" }}
        >
          {error}
        </p>
      )}
    </div>
  );
}
