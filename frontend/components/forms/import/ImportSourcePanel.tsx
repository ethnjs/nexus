"use client";

import { type ReactNode, useEffect, useState } from "react";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { Button } from "@/components/ui/Button";
import { Dropdown } from "@/components/ui/Dropdown";
import { IconExpand } from "@/components/ui/Icons";
import { Switch } from "@/components/ui/Switch";
import {
  ApiError,
  type Form,
  type ImportSettings,
  type ImportSettingsUpdate,
  importsApi,
} from "@/lib/api";
import { useEmailUsage } from "@/lib/useEmailUsage";
import { useToast } from "@/lib/useToast";

export function sheetUrl(spreadsheetId: string): string {
  return `https://docs.google.com/spreadsheets/d/${spreadsheetId}/edit`;
}

function OpenButton({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Button
      type="button"
      variant="secondary"
      size="sm"
      onClick={() => window.open(href, "_blank", "noopener,noreferrer")}
    >
      {children} <IconExpand size={12} />
    </Button>
  );
}

const valueStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  lineHeight: "20px",
} as const;

/** Where an import form's rows come from, and whether they become guests. Each change saves as
 *  it's made. */
export function ImportSourcePanel({
  form,
  settings,
  onSettingsChange,
  lockedReason,
}: {
  form: Form;
  settings: ImportSettings;
  onSettingsChange: (settings: ImportSettings) => void;
  lockedReason?: string;
}) {
  const { source } = settings;
  const { show } = useToast();
  const [tabs, setTabs] = useState<string[] | null>(null);
  const [saving, setSaving] = useState(false);
  const locked = !!lockedReason || saving;
  const { usage } = useEmailUsage(form.tournament_id);
  const guestsOnly = usage?.is_verified === false;

  const spreadsheetId = source.kind === "google_sheet" ? source.spreadsheet_id : null;
  useEffect(() => {
    if (!spreadsheetId || form.tournament_id == null) return;
    importsApi
      .tabs(form.tournament_id, { sheetUrl: sheetUrl(spreadsheetId) })
      .then((result) => setTabs(result.tabs))
      .catch(() => setTabs(null));
  }, [spreadsheetId, form.tournament_id]);

  async function save(body: ImportSettingsUpdate) {
    setSaving(true);
    try {
      onSettingsChange(await importsApi.updateSettings(form.id, body));
    } catch (err) {
      show(err instanceof ApiError ? err.message : "Failed to save.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <SettingsSection title="Source">
      <SettingsRow
        label={source.kind === "google_sheet" ? "Google Sheet" : "Uploaded file"}
        helper={
          source.kind === "google_sheet"
            ? "Read again at every dry run and import."
            : "Choose the file again each time you run the import."
        }
      >
        {spreadsheetId ? (
          <OpenButton href={sheetUrl(spreadsheetId)}>Open sheet</OpenButton>
        ) : (
          <span style={valueStyle}>{source.file_type?.toUpperCase()}</span>
        )}
      </SettingsRow>
      {(source.kind === "google_sheet" || source.sheet_tab) && (
        <SettingsRow label={source.kind === "google_sheet" ? "Tab" : "Sheet"}>
          {tabs && tabs.length > 1 ? (
            <Dropdown
              options={tabs.map((t) => ({ value: t, label: t }))}
              value={source.sheet_tab ?? ""}
              onChange={(tab) => save({ sheet_tab: tab })}
              locked={locked}
              fullWidth
            />
          ) : (
            <span style={valueStyle}>{source.sheet_tab}</span>
          )}
        </SettingsRow>
      )}
      {source.google_form_id && (
        <SettingsRow
          label="Google Form"
          helper="Questions taken from it keep its wording and options, since the source's cells match them."
        >
          <OpenButton href={`https://docs.google.com/forms/d/${source.google_form_id}/edit`}>
            Open form
          </OpenButton>
        </SettingsRow>
      )}
      <SettingsRow
        label="Add as guests"
        helper={`Everyone in the source joins as a guest, who never makes an account and isn't emailed. Rows need an email or a name. ${
          guestsOnly
            ? "Until this tournament is verified, imports can only add guests."
            : "Off, they're asked to accept and sign in."
        }`}
      >
        <Switch
          checked={source.as_guests}
          onChange={(asGuests) => save({ as_guests: asGuests })}
          locked={locked || (guestsOnly && source.as_guests)}
        />
      </SettingsRow>
      <SettingsRow label="Columns" last>
        <span style={valueStyle}>
          {source.headers.length > 0
            ? `${source.headers.length}, as of the last time the source was read`
            : "None loaded yet. A dry run reads them."}
        </span>
      </SettingsRow>
    </SettingsSection>
  );
}
