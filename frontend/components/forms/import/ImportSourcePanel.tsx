"use client";

import { type ReactNode, useEffect, useState } from "react";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dropdown } from "@/components/ui/Dropdown";
import {
  ApiError,
  type Form,
  type ImportIdentity,
  type ImportSettings,
  importsApi,
} from "@/lib/api";
import { useToast } from "@/lib/useToast";

const IDENTITY_FIELDS: { key: keyof ImportIdentity; label: string; helper?: string }[] = [
  { key: "email", label: "Email" },
  { key: "first_name", label: "First name" },
  { key: "last_name", label: "Last name" },
  { key: "full_name", label: "Full name", helper: "Used when there's no first and last name." },
  { key: "phone", label: "Phone" },
  {
    key: "timestamp",
    label: "Timestamp",
    helper: "Becomes the submitted time, and picks the newest row when an email repeats.",
  },
];

export function sheetUrl(spreadsheetId: string): string {
  return `https://docs.google.com/spreadsheets/d/${spreadsheetId}/edit`;
}

function Section({
  title,
  description,
  children,
}: {
  title: string;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Card radius="lg" style={{ padding: "20px 24px", marginBottom: "16px" }}>
      <h2
        style={{
          fontFamily: "var(--font-serif)",
          fontSize: "17px",
          fontWeight: 500,
          marginBottom: description ? "4px" : "14px",
        }}
      >
        {title}
      </h2>
      {description && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-text-secondary)",
            lineHeight: 1.5,
            marginBottom: "14px",
          }}
        >
          {description}
        </p>
      )}
      {children}
    </Card>
  );
}

function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div style={{ display: "flex", gap: "12px", fontFamily: "var(--font-sans)", fontSize: "13px" }}>
      <span style={{ width: "110px", flexShrink: 0, color: "var(--color-text-tertiary)" }}>
        {label}
      </span>
      <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>{children}</span>
    </div>
  );
}

/** Where an import form's rows come from, and which columns identify each row's person. */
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
  const [identity, setIdentity] = useState<ImportIdentity>(source.identity);
  const [savingIdentity, setSavingIdentity] = useState(false);
  const [tabs, setTabs] = useState<string[] | null>(null);
  const [changingTab, setChangingTab] = useState(false);
  const locked = !!lockedReason;

  const spreadsheetId = source.kind === "google_sheet" ? source.spreadsheet_id : null;
  useEffect(() => {
    if (!spreadsheetId || form.tournament_id == null) return;
    importsApi
      .tabs(form.tournament_id, { sheetUrl: sheetUrl(spreadsheetId) })
      .then((result) => setTabs(result.tabs))
      .catch(() => setTabs(null));
  }, [spreadsheetId, form.tournament_id]);

  const identityDirty = IDENTITY_FIELDS.some(
    ({ key }) => (identity[key] ?? null) !== (source.identity[key] ?? null),
  );

  async function saveIdentity() {
    setSavingIdentity(true);
    try {
      const saved = await importsApi.updateSettings(form.id, { identity });
      onSettingsChange(saved);
      setIdentity(saved.source.identity);
      show("Saved");
    } catch (err) {
      show(err instanceof ApiError ? err.message : "Failed to save.", "error");
    } finally {
      setSavingIdentity(false);
    }
  }

  async function changeTab(tab: string) {
    setChangingTab(true);
    try {
      onSettingsChange(await importsApi.updateSettings(form.id, { sheet_tab: tab }));
    } catch (err) {
      show(err instanceof ApiError ? err.message : "Failed to change the tab.", "error");
    } finally {
      setChangingTab(false);
    }
  }

  // A column the source no longer has stays pickable, so the TD sees what's set.
  function columnOptions(current: string | null | undefined, optional: boolean) {
    const options = source.headers.map((h) => ({ value: h, label: h }));
    if (current && !source.headers.includes(current))
      options.unshift({ value: current, label: `${current} (not in the source)` });
    return optional ? [{ value: "", label: "None" }, ...options] : options;
  }

  return (
    <>
      <Section title="Source">
        <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
          {source.kind === "google_sheet" && spreadsheetId ? (
            <>
              <Detail label="Google Sheet">
                <a
                  href={sheetUrl(spreadsheetId)}
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{ color: "var(--color-text-primary)", textDecoration: "underline" }}
                >
                  Open the sheet
                </a>
              </Detail>
              <Detail label="Tab">
                {tabs && tabs.length > 1 ? (
                  <Dropdown
                    options={tabs.map((t) => ({ value: t, label: t }))}
                    value={source.sheet_tab ?? ""}
                    onChange={changeTab}
                    locked={locked || changingTab}
                    width={260}
                  />
                ) : (
                  source.sheet_tab
                )}
              </Detail>
            </>
          ) : (
            <>
              <Detail label="Uploaded file">
                {source.file_type?.toUpperCase()}. Choose the file again each time you run the
                import.
              </Detail>
              {source.sheet_tab && <Detail label="Sheet">{source.sheet_tab}</Detail>}
            </>
          )}
          {source.google_form_id && (
            <Detail label="Google Form">
              <a
                href={`https://docs.google.com/forms/d/${source.google_form_id}/edit`}
                target="_blank"
                rel="noopener noreferrer"
                style={{ color: "var(--color-text-primary)", textDecoration: "underline" }}
              >
                Open the form
              </a>
              . Its questions' option labels are locked, since cells match them.
            </Detail>
          )}
          <Detail label="Columns">
            {source.headers.length > 0
              ? `${source.headers.length}, as of the last time the source was read`
              : "None loaded yet. A dry run reads them."}
          </Detail>
        </div>
      </Section>

      <Section
        title="Who each row is"
        description="These columns find or invite each row's person. They're never stored as answers, and they fill in only the accounts an import creates."
      >
        {source.headers.length === 0 && (
          <div style={{ marginBottom: "14px" }}>
            <Banner variant="info" message="Run a dry run to load the source's columns." />
          </div>
        )}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fill, minmax(320px, 1fr))",
            gap: "14px",
          }}
        >
          {IDENTITY_FIELDS.map(({ key, label, helper }) => (
            <Dropdown
              key={key}
              label={label}
              required={key === "email"}
              searchable
              options={columnOptions(identity[key], key !== "email")}
              value={identity[key] ?? ""}
              onChange={(value) => setIdentity((prev) => ({ ...prev, [key]: value || null }))}
              helper={helper}
              placeholder="None"
              locked={locked}
              fullWidth
            />
          ))}
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: "16px" }}>
          <Button
            type="button"
            variant="primary"
            size="md"
            onClick={saveIdentity}
            loading={savingIdentity}
            disabled={locked || !identityDirty || !identity.email}
            title={lockedReason}
          >
            Save
          </Button>
        </div>
      </Section>
    </>
  );
}
