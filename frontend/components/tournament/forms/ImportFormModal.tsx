"use client";

import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { ButtonGroup } from "@/components/ui/ButtonGroup";
import { Dropdown } from "@/components/ui/Dropdown";
import { FileInput } from "@/components/ui/FileInput";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { ApiError, type Form, type ImportSourceInput, importsApi } from "@/lib/api";

interface ImportFormModalProps {
  tournamentId: number;
  onClose: () => void;
  onCreated: (form: Form) => void;
}

type SourceKind = "google_sheet" | "upload";

const SPREADSHEET_ID = /\/spreadsheets\/d\/([\w-]{20,})/;
// The backend's 422 when inference finds no email column; the TD then names it.
const NO_EMAIL_COLUMN = "Pick the email column";

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

export function ImportFormModal({ tournamentId, onClose, onCreated }: ImportFormModalProps) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<SourceKind>("google_sheet");
  const [sheetUrl, setSheetUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [tabs, setTabs] = useState<string[]>([]);
  const [tab, setTab] = useState<string | null>(null);
  const [tabsError, setTabsError] = useState<string | undefined>();
  const [formUrl, setFormUrl] = useState("");
  const [emailColumn, setEmailColumn] = useState("");
  const [askEmailColumn, setAskEmailColumn] = useState(false);
  // null while loading; a string error when Google imports aren't set up here.
  const [serviceAccount, setServiceAccount] = useState<{ email: string } | string | null>(null);
  const [nameError, setNameError] = useState<string | undefined>();
  const [error, setError] = useState<string | undefined>();
  const [loading, setLoading] = useState(false);
  // Only the latest tab lookup may land, so a slow one can't overwrite a newer source's tabs.
  const tabsRequest = useRef(0);

  useEffect(() => {
    importsApi
      .serviceAccount(tournamentId)
      .then(setServiceAccount)
      .catch((err) => setServiceAccount(errorMessage(err, "Google imports aren't available.")));
  }, [tournamentId]);

  const googleReady = typeof serviceAccount === "object" && serviceAccount !== null;

  function resetSource() {
    tabsRequest.current += 1;
    setTabs([]);
    setTab(null);
    setTabsError(undefined);
    setError(undefined);
    setAskEmailColumn(false);
    setEmailColumn("");
  }

  function loadTabs(source: ImportSourceInput) {
    const request = ++tabsRequest.current;
    importsApi
      .tabs(tournamentId, source)
      .then((result) => {
        if (request !== tabsRequest.current) return;
        setTabs(result.tabs);
        setTab(result.selected);
      })
      .catch((err) => {
        if (request !== tabsRequest.current) return;
        setTabsError(errorMessage(err, "Couldn't read the spreadsheet."));
      });
  }

  function changeSheetUrl(url: string) {
    const previousId = sheetUrl.match(SPREADSHEET_ID)?.[1];
    setSheetUrl(url);
    const id = url.match(SPREADSHEET_ID)?.[1];
    if (id === previousId) return;
    resetSource();
    if (id) loadTabs({ sheetUrl: url });
  }

  function changeFile(next: File | null) {
    setFile(next);
    resetSource();
    if (next?.name.toLowerCase().endsWith(".xlsx")) loadTabs({ file: next });
  }

  function source(): ImportSourceInput | null {
    if (kind === "upload") return file ? { file } : null;
    return sheetUrl.trim() ? { sheetUrl: sheetUrl.trim() } : null;
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setNameError("Name is required");
      return;
    }
    const picked = source();
    if (!picked) {
      setError(kind === "upload" ? "Choose a file to import." : "Paste a Google Sheets link.");
      return;
    }
    setLoading(true);
    setError(undefined);
    try {
      const form = await importsApi.create(tournamentId, {
        name: trimmed,
        source: picked,
        tab,
        formUrl: formUrl.trim() || null,
        emailColumn: askEmailColumn ? emailColumn.trim() || null : null,
      });
      onCreated(form);
    } catch (err) {
      const message = errorMessage(err, "Failed to create the import.");
      if (message.includes(NO_EMAIL_COLUMN)) setAskEmailColumn(true);
      setError(message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <Modal title="New Import" onClose={onClose} closeOnOverlayClick={false} width={520}>
      <form
        onSubmit={handleSubmit}
        noValidate
        style={{ display: "flex", flexDirection: "column", gap: "16px" }}
      >
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-text-secondary)",
            lineHeight: 1.5,
          }}
        >
          Brings existing volunteer responses into NEXUS. Each row becomes a response from the email
          listed, and anyone without an account gets invited to create one. Nothing is imported
          until you run it from the builder.
        </p>
        <Input
          font="sans"
          label="Name"
          required
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            setNameError(undefined);
          }}
          error={nameError}
          placeholder="e.g. 2026 Volunteer Interest Form"
          fullWidth
          autoFocus
        />
        <ButtonGroup
          options={[
            { value: "google_sheet", label: "Google Sheet" },
            { value: "upload", label: "Upload CSV or XLSX" },
          ]}
          value={kind}
          onChange={(value) => {
            setKind(value as SourceKind);
            resetSource();
          }}
        />

        {kind === "google_sheet" ? (
          <>
            {typeof serviceAccount === "string" ? (
              <Banner variant="warning" message={serviceAccount} />
            ) : (
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  alignItems: "center",
                  gap: "6px",
                  fontFamily: "var(--font-sans)",
                  fontSize: "13px",
                  color: "var(--color-text-secondary)",
                }}
              >
                Share the files with your NEXUS email, and with
                {serviceAccount ? (
                  <Badge
                    copyValue={serviceAccount.email}
                    style={{ cursor: "pointer", textTransform: "none" }}
                  >
                    {serviceAccount.email}
                  </Badge>
                ) : (
                  "…"
                )}
                as an editor
              </div>
            )}
            <Input
              label="Google Sheets link"
              required
              value={sheetUrl}
              onChange={(e) => changeSheetUrl(e.target.value)}
              placeholder="https://docs.google.com/spreadsheets/d/…"
              error={tabsError}
              locked={!googleReady}
              fullWidth
            />
          </>
        ) : (
          <FileInput
            label="File"
            file={file}
            onChange={changeFile}
            accept=".csv,.xlsx"
            error={tabsError}
            helper="Up to 4 MB, 5,000 rows and 200 columns."
          />
        )}

        {tabs.length > 1 && tab != null && (
          <Dropdown
            label={kind === "upload" ? "Sheet" : "Tab"}
            options={tabs.map((t) => ({ value: t, label: t }))}
            value={tab}
            onChange={setTab}
            helper="The tab with one row per response."
          />
        )}

        <Input
          label="Google Form edit link (optional)"
          value={formUrl}
          onChange={(e) => setFormUrl(e.target.value)}
          placeholder="https://docs.google.com/forms/d/…/edit"
          helper="Attach the corresponding Google Form to help NEXUS map your columns to form questions."
          locked={!googleReady}
          fullWidth
        />

        {askEmailColumn && (
          <Input
            label="Email column"
            required
            value={emailColumn}
            onChange={(e) => setEmailColumn(e.target.value)}
            placeholder="The column's header, exactly"
            fullWidth
          />
        )}

        {error && <Banner variant="error" message={error} />}

        <div style={{ display: "flex", gap: "10px", marginTop: "4px" }}>
          <Button type="button" variant="secondary" size="md" fullWidth onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" size="md" fullWidth loading={loading}>
            Create
          </Button>
        </div>
      </form>
    </Modal>
  );
}
