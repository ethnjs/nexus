"use client";

import { useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { FileInput } from "@/components/ui/FileInput";
import { Modal } from "@/components/ui/Modal";
import { StatCard } from "@/components/ui/StatCard";
import { Switch } from "@/components/ui/Switch";
import {
  ApiError,
  type ImportProblem,
  type ImportReport,
  type ImportSource,
  importsApi,
} from "@/lib/api";

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  lineHeight: 1.5,
} as const;

const noteStyle = { ...textStyle, fontSize: "12px", color: "var(--color-text-tertiary)" } as const;

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count.toLocaleString()} ${count === 1 ? one : many}`;
}

interface ProblemGroup {
  message: string;
  skipped: boolean;
  problems: ImportProblem[];
}

/** Rows with the same message (a value off a list, say) share one line. */
function groupProblems(problems: ImportProblem[]): ProblemGroup[] {
  const groups = new Map<string, ProblemGroup>();
  for (const problem of problems) {
    const key = `${problem.skipped}|${problem.message}`;
    const group = groups.get(key);
    if (group) group.problems.push(problem);
    else
      groups.set(key, { message: problem.message, skipped: problem.skipped, problems: [problem] });
  }
  return [...groups.values()];
}

function ReportSummary({ report }: { report: ImportReport }) {
  const would = report.dry_run;
  const skippedRows = new Set(report.problems.filter((p) => p.skipped).map((p) => p.row)).size;
  const extras = [
    `${plural(report.rows, "row")} read.`,
    report.new_memberships > 0 &&
      `${plural(report.new_memberships, "person", "people")} ${would ? "to add" : "added"} to the tournament.`,
    report.overwritten_responses > 0 &&
      `${plural(report.overwritten_responses, "earlier imported response")} ${would ? "to replace" : "replaced"}.`,
  ].filter((line): line is string => !!line);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: "10px" }}>
        <StatCard label={would ? "To import" : "Imported"} value={report.imported} />
        <StatCard label="Existing accounts" value={report.existing_users} />
        <StatCard label={would ? "New accounts" : "Invited"} value={report.invited_users} />
        <StatCard
          label="Skipped rows"
          value={skippedRows}
          color={skippedRows > 0 ? "var(--color-danger)" : undefined}
        />
      </div>
      <p style={noteStyle}>{extras.join(" ")}</p>
      {report.problems.length > 0 && (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: "8px",
            maxHeight: "280px",
            overflowY: "auto",
            padding: "10px 12px",
            border: "1px solid var(--color-border)",
            borderRadius: "var(--radius-md)",
          }}
        >
          <span style={{ ...textStyle, fontWeight: 600, color: "var(--color-text-primary)" }}>
            {plural(report.problems.length, "problem")}
          </span>
          {groupProblems(report.problems).map((group) => {
            const [first] = group.problems;
            const many = group.problems.length > 1;
            return (
              <div
                key={`${group.skipped}|${group.message}`}
                style={{ ...textStyle, display: "flex", gap: "8px", alignItems: "baseline" }}
              >
                {!many && (
                  <span style={{ flexShrink: 0, color: "var(--color-text-tertiary)" }}>
                    {first.row == null ? "Source" : `Row ${first.row}`}
                  </span>
                )}
                <span style={{ minWidth: 0, flex: 1 }}>
                  {!many && first.email && (
                    <strong style={{ fontWeight: 500 }}>{first.email}: </strong>
                  )}
                  {group.message}
                  {many && (
                    <span style={{ display: "block", ...noteStyle }}>
                      Rows {group.problems.map((p) => p.row).join(", ")}
                    </span>
                  )}
                </span>
                {many && (
                  <span style={{ flexShrink: 0, color: "var(--color-text-tertiary)" }}>
                    {plural(group.problems.length, "row")}
                  </span>
                )}
                {group.skipped && (
                  <Badge variant="removed" style={{ flexShrink: 0 }}>
                    Skipped
                  </Badge>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** Reads the source (an upload chosen again, or the Google Sheet fetched), shows a dry run's
 *  report, and imports only after one. `onSourceRead` fires after every read, since each
 *  refreshes the stored headers. */
export function RunImportModal({
  formId,
  source,
  onClose,
  onSourceRead,
  onViewResponses,
}: {
  formId: string;
  source: ImportSource;
  onClose: () => void;
  onSourceRead: (report: ImportReport | null) => void;
  onViewResponses: () => void;
}) {
  const isUpload = source.kind === "upload";
  const [file, setFile] = useState<File | null>(null);
  const [sendEmails, setSendEmails] = useState(false);
  const [dryRun, setDryRun] = useState<ImportReport | null>(null);
  const [result, setResult] = useState<ImportReport | null>(null);
  const [running, setRunning] = useState<"dry" | "import" | null>(null);
  const [error, setError] = useState<string | undefined>();

  async function run(asDryRun: boolean) {
    if (isUpload && !file) {
      setError("Choose the file to import.");
      return;
    }
    setRunning(asDryRun ? "dry" : "import");
    setError(undefined);
    try {
      const report = await importsApi.run(formId, {
        dryRun: asDryRun,
        sendEmails: !asDryRun && sendEmails,
        file,
      });
      if (asDryRun) setDryRun(report);
      else setResult(report);
      onSourceRead(report);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't read the source.");
      // A 422 after the source was read still refreshed its headers.
      if (err instanceof ApiError && err.status === 422) onSourceRead(null);
    } finally {
      setRunning(null);
    }
  }

  if (result) {
    return (
      <Modal title="Import finished" onClose={onClose} width={650}>
        <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
          <ReportSummary report={result} />
          <div style={{ display: "flex", gap: "10px", justifyContent: "flex-end" }}>
            <Button type="button" variant="secondary" size="md" onClick={onClose}>
              Done
            </Button>
            <Button type="button" variant="primary" size="md" onClick={onViewResponses}>
              View responses
            </Button>
          </div>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title="Run import" onClose={onClose} closeOnOverlayClick={false} width={650}>
      <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
        <p style={textStyle}>
          {isUpload ? (
            `Choose the .${source.file_type} file again. `
          ) : source.sheet_tab ? (
            <>
              Reads the{" "}
              <Badge variant="default" style={{ textTransform: "none" }}>
                {source.sheet_tab}
              </Badge>{" "}
              tab as it is now.{" "}
            </>
          ) : (
            "Reads the sheet as it is now. "
          )}
          A dry run shows what the import would do without saving anything. Running it again
          replaces the responses of the people in the source and keeps everyone else&rsquo;s.
        </p>
        {isUpload && (
          <FileInput
            label="File"
            file={file}
            onChange={(next) => {
              setFile(next);
              setDryRun(null);
              setError(undefined);
            }}
            accept={`.${source.file_type}`}
          />
        )}

        {dryRun && (
          <>
            <ReportSummary report={dryRun} />
            <div style={{ display: "flex", alignItems: "flex-start", gap: "12px" }}>
              <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: "2px" }}>
                <span style={{ ...textStyle, color: "var(--color-text-primary)" }}>
                  Email people
                </span>
                <span style={noteStyle}>
                  {dryRun.sign_up_emails + dryRun.sign_in_emails === 0
                    ? "Nobody new joins the tournament, so no one would be emailed."
                    : `${plural(dryRun.sign_up_emails, "new account")} would get an email to sign up and claim it, and ${plural(dryRun.sign_in_emails, "existing account")} an email to sign in. People already in the tournament aren't emailed.`}
                </span>
              </div>
              <Switch checked={sendEmails} onChange={setSendEmails} />
            </div>
            <p style={noteStyle}>
              Profile details (name, phone, school, etc.) fill only the accounts this import
              creates.{" "}
              <strong style={{ fontWeight: 600, color: "var(--color-text-primary)" }}>
                Once those accounts exist, importing again won&rsquo;t update their profiles, even
                to fix a wrong first import.
              </strong>{" "}
              Check the problems above before importing.
            </p>
          </>
        )}

        {error && <Banner variant="error" message={error} />}

        <div style={{ display: "flex", gap: "10px", justifyContent: "flex-end" }}>
          <Button type="button" variant="secondary" size="md" onClick={onClose}>
            Cancel
          </Button>
          {dryRun ? (
            <>
              <Button
                type="button"
                variant="secondary"
                size="md"
                loading={running === "dry"}
                disabled={!!running}
                onClick={() => run(true)}
              >
                Dry run again
              </Button>
              <Button
                type="button"
                variant="primary"
                size="md"
                loading={running === "import"}
                disabled={!!running || dryRun.imported === 0}
                onClick={() => run(false)}
              >
                Import {plural(dryRun.imported, "response")}
              </Button>
            </>
          ) : (
            <Button
              type="button"
              variant="primary"
              size="md"
              loading={running === "dry"}
              onClick={() => run(true)}
            >
              Dry run
            </Button>
          )}
        </div>
      </div>
    </Modal>
  );
}
