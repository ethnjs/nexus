"use client";

import { type ReactNode, useEffect, useState } from "react";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { Dropdown } from "@/components/ui/Dropdown";
import { ApiError, type Form, type ImportSettings, importsApi } from "@/lib/api";
import { useToast } from "@/lib/useToast";

export function sheetUrl(spreadsheetId: string): string {
  return `https://docs.google.com/spreadsheets/d/${spreadsheetId}/edit`;
}

function ExternalLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      style={{
        fontFamily: "var(--font-sans)",
        fontSize: "13px",
        color: "var(--color-text-primary)",
        textDecoration: "underline",
      }}
    >
      {children}
    </a>
  );
}

const valueStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  lineHeight: "20px",
} as const;

/** Where an import form's rows come from. A tab change saves as it's picked. */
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

  const spreadsheetId = source.kind === "google_sheet" ? source.spreadsheet_id : null;
  useEffect(() => {
    if (!spreadsheetId || form.tournament_id == null) return;
    importsApi
      .tabs(form.tournament_id, { sheetUrl: sheetUrl(spreadsheetId) })
      .then((result) => setTabs(result.tabs))
      .catch(() => setTabs(null));
  }, [spreadsheetId, form.tournament_id]);

  async function save(body: { sheet_tab: string }) {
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
          <ExternalLink href={sheetUrl(spreadsheetId)}>Open the sheet</ExternalLink>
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
              variant="secondary"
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
          helper="Its option labels are locked, since the source's cells match them."
        >
          <ExternalLink href={`https://docs.google.com/forms/d/${source.google_form_id}/edit`}>
            Open the form
          </ExternalLink>
        </SettingsRow>
      )}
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
