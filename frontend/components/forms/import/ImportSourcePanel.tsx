"use client";

import { type ReactNode, useEffect, useState } from "react";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { Dropdown } from "@/components/ui/Dropdown";
import {
  ApiError,
  type Form,
  type ImportIdentity,
  type ImportSettings,
  importsApi,
} from "@/lib/api";
import { useToast } from "@/lib/useToast";

type IdentityKey = keyof ImportIdentity;

// Grouped into a few rows, so a dozen pickers don't push the questions off the page.
const PERSON_ROWS: { label: string; helper?: string; keys: [IdentityKey, string][] }[] = [
  {
    label: "Email",
    helper: "Finds each row's account, or invites one.",
    keys: [["email", "Email"]],
  },
  {
    label: "Name",
    helper: "A full name is used when there's no first and last name.",
    keys: [
      ["first_name", "First name"],
      ["last_name", "Last name"],
      ["full_name", "Full name"],
    ],
  },
  {
    label: "Contact",
    keys: [
      ["phone", "Phone"],
      ["pronouns", "Pronouns"],
    ],
  },
  {
    label: "School or work",
    helper:
      "An affiliation on the university list is a student's university; anything else, or a non-student's, is their employer.",
    keys: [
      ["affiliation", "Affiliation"],
      ["student_status", "Year in school"],
      ["major", "Major"],
      ["graduation_year", "Graduation year"],
    ],
  },
  {
    label: "Event day",
    keys: [
      ["shirt_size", "Shirt size"],
      ["dietary_restriction", "Dietary restriction"],
    ],
  },
  {
    label: "Timestamp",
    helper: "Becomes the submitted time, and picks the newest row when an email repeats.",
    keys: [["timestamp", "Timestamp"]],
  },
];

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

/** Where an import form's rows come from, and which columns describe each row's person.
 *  Person columns save as they're picked, like any settings row. */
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

  async function save(body: { identity?: ImportIdentity; sheet_tab?: string }) {
    setSaving(true);
    try {
      onSettingsChange(await importsApi.updateSettings(form.id, body));
    } catch (err) {
      show(err instanceof ApiError ? err.message : "Failed to save.", "error");
    } finally {
      setSaving(false);
    }
  }

  // A column the source no longer has stays listed, so the TD sees what's set.
  function columnOptions(current: string | null | undefined, optional: boolean) {
    const options = source.headers.map((h) => ({ value: h, label: h }));
    if (current && !source.headers.includes(current))
      options.unshift({ value: current, label: `${current} (not in the source)` });
    return optional ? [{ value: "", label: "None" }, ...options] : options;
  }

  return (
    <>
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

      <SettingsSection title="Person columns">
        {PERSON_ROWS.map((row, index) => (
          <SettingsRow
            key={row.label}
            label={row.label}
            helper={row.helper}
            last={index === PERSON_ROWS.length - 1}
          >
            <div
              style={{
                display: "grid",
                gridTemplateColumns: row.keys.length > 1 ? "1fr 1fr" : "1fr",
                gap: "10px",
              }}
            >
              {row.keys.map(([key, label]) => (
                <Dropdown
                  key={key}
                  label={row.keys.length > 1 ? label : undefined}
                  options={columnOptions(source.identity[key], key !== "email")}
                  value={source.identity[key] ?? ""}
                  onChange={(value) =>
                    save({ identity: { ...source.identity, [key]: value || null } })
                  }
                  placeholder="None"
                  locked={locked}
                  variant="secondary"
                  searchable
                  wrapOptions
                  fullWidth
                />
              ))}
            </div>
          </SettingsRow>
        ))}
      </SettingsSection>
    </>
  );
}
