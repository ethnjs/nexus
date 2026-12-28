"use client";

import { useState } from "react";
import { ImportPreviewPanel, PREVIEW_SLIDE } from "@/components/forms/import/ImportPreviewPanel";
import { MEMBER_PANEL_WIDTH } from "@/components/tournament/members/MemberPanel";
import { Badge } from "@/components/ui/Badge";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { Checkbox } from "@/components/ui/Checkbox";
import { FileInput } from "@/components/ui/FileInput";
import { IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { StatCard } from "@/components/ui/StatCard";
import { Switch } from "@/components/ui/Switch";
import {
  ApiError,
  type ImportHeldBack,
  type ImportPerson,
  type ImportProblem,
  type ImportReport,
  type ImportSettings,
  type ImportSource,
  importsApi,
  type MembershipFull,
} from "@/lib/api";
import { useEmailUsage } from "@/lib/useEmailUsage";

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
  const emailed = report.sign_up_emails + report.sign_in_emails;
  // A dry run lists the people held back on their own, with a checkbox each.
  const heldRows = new Set(would ? report.held_back.map((h) => h.row) : []);
  const problems = report.problems.filter(
    (p) => !(p.skipped && p.row !== null && heldRows.has(p.row)),
  );
  const skippedRows = new Set(report.problems.filter((p) => p.skipped).map((p) => p.row)).size;
  const extras = [
    `${plural(report.rows, "row")} read.`,
    report.new_memberships > 0 &&
      `${plural(report.new_memberships, "person", "people")} ${would ? "to add" : "added"} to the tournament.`,
    report.overwritten_responses > 0 &&
      `${plural(report.overwritten_responses, "earlier imported response")} ${would ? "to replace" : "replaced"}.`,
    !would && emailed > 0 && `${plural(emailed, "person", "people")} emailed an invitation.`,
  ].filter((line): line is string => !!line);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: "10px" }}>
        <StatCard label={would ? "To import" : "Imported"} value={report.imported} />
        <StatCard label="Existing accounts" value={report.existing_users} />
        <StatCard label="New accounts" value={report.invited_users} />
        <StatCard
          label="Skipped rows"
          value={skippedRows}
          color={skippedRows > 0 ? "var(--color-danger)" : undefined}
        />
      </div>
      <p style={noteStyle}>{extras.join(" ")}</p>
      {problems.length > 0 && (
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
            {plural(problems.length, "problem")}
          </span>
          {groupProblems(problems).map((group) => {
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

const HELD_BACK_REASON: Record<ImportHeldBack["reason"], string> = {
  declined: "Declined",
  removed: "Removed",
  left: "Left",
};

/** People the import leaves alone unless they're ticked. */
function HeldBackList({
  people,
  asGuests,
  selected,
  onToggle,
}: {
  people: ImportHeldBack[];
  asGuests: boolean;
  selected: ReadonlySet<string>;
  onToggle: (key: string, selected: boolean) => void;
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <span style={{ ...textStyle, fontWeight: 600, color: "var(--color-text-primary)" }}>
        Not added automatically
      </span>
      <span style={noteStyle}>
        {asGuests
          ? "They left this tournament or were removed. Check anyone you want to add back as a guest."
          : "They declined an earlier invitation, left, or were removed. Check anyone you want to invite again. They'll be emailed."}
      </span>
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          maxHeight: "200px",
          overflowY: "auto",
          border: "1px solid var(--color-border)",
          borderRadius: "var(--radius-md)",
        }}
      >
        {people.map((person) => (
          <label
            key={person.key}
            style={{
              ...textStyle,
              display: "flex",
              alignItems: "center",
              gap: "8px",
              padding: "8px 12px",
              borderBottom: "1px solid var(--color-border)",
              cursor: "pointer",
            }}
          >
            <Checkbox
              checked={selected.has(person.key)}
              onChange={(next) => onToggle(person.key, next)}
            />
            <span style={{ flexShrink: 0, color: "var(--color-text-tertiary)", width: "56px" }}>
              Row {person.row}
            </span>
            <span style={{ minWidth: 0, flex: 1, overflow: "hidden", textOverflow: "ellipsis" }}>
              {person.name && (
                <strong style={{ fontWeight: 500, color: "var(--color-text-primary)" }}>
                  {person.name}{" "}
                </strong>
              )}
              {person.email}
            </span>
            <Badge variant={person.reason === "declined" ? "declined" : "removed"}>
              {HELD_BACK_REASON[person.reason]}
            </Badge>
          </label>
        ))}
      </div>
    </div>
  );
}

/** Everyone the dry run would import, each opening their member-panel preview. */
function PeopleList({
  report,
  people,
  search,
  onSearch,
  selected,
  onSelect,
}: {
  report: ImportReport;
  /** report.people narrowed by `search`. */
  people: ImportPerson[];
  search: string;
  onSearch: (search: string) => void;
  selected: number | null;
  onSelect: (row: number) => void;
}) {
  const problemCounts = new Map<number, number>();
  for (const p of report.problems)
    if (p.row != null) problemCounts.set(p.row, (problemCounts.get(p.row) ?? 0) + 1);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <span style={{ ...textStyle, fontWeight: 600, color: "var(--color-text-primary)" }}>
        People
      </span>
      <span style={noteStyle}>Click someone to see their member panel after the import.</span>
      <Input
        placeholder="Search name or email"
        value={search}
        onChange={(e) => onSearch(e.target.value)}
        onClear={() => onSearch("")}
        icon={<IconSearch size={16} />}
        size="md"
        font="sans"
        variant="secondary"
        fullWidth
      />
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          maxHeight: "280px",
          overflowY: "auto",
          border: "1px solid var(--color-border)",
          borderRadius: "var(--radius-md)",
        }}
      >
        {people.length === 0 && (
          <span style={{ ...noteStyle, padding: "8px 12px" }}>No one matches.</span>
        )}
        {people.map((person) => (
          <PersonRow
            key={person.row}
            person={person}
            problems={problemCounts.get(person.row) ?? 0}
            selected={person.row === selected}
            onClick={() => onSelect(person.row)}
          />
        ))}
      </div>
    </div>
  );
}

function PersonRow({
  person,
  problems,
  selected,
  onClick,
}: {
  person: ImportPerson;
  problems: number;
  selected: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      style={{
        ...textStyle,
        display: "flex",
        alignItems: "center",
        gap: "8px",
        padding: "8px 12px",
        textAlign: "left",
        border: "none",
        borderBottom: "1px solid var(--color-border)",
        background: selected ? "var(--color-accent-subtle)" : "transparent",
        cursor: "pointer",
      }}
    >
      <span style={{ flexShrink: 0, color: "var(--color-text-tertiary)", width: "56px" }}>
        Row {person.row}
      </span>
      <span style={{ minWidth: 0, flex: 1, overflow: "hidden", textOverflow: "ellipsis" }}>
        {person.name && (
          <strong style={{ fontWeight: 500, color: "var(--color-text-primary)" }}>
            {person.name}{" "}
          </strong>
        )}
        {person.email}
      </span>
      {problems > 0 && <Badge variant="warning">{plural(problems, "problem")}</Badge>}
      {person.invited && <Badge variant="pending">Email</Badge>}
      {person.replaces_response && <Badge variant="default">Replaces response</Badge>}
      {(person.new_member || !person.invited) && (
        <Badge variant={person.new_account ? "pending" : "default"}>
          {person.new_account
            ? "New account"
            : person.new_member
              ? person.guest
                ? "New guest"
                : "Joins"
              : person.guest
                ? "Already a guest"
                : "Already a member"}
        </Badge>
      )}
    </button>
  );
}

/** Reads the source (an upload chosen again, or the Google Sheet fetched), shows a dry run's
 *  report, and imports only after one. `onSourceRead` fires after every read, since each
 *  refreshes the stored headers. */
export function RunImportModal({
  tournamentId,
  formId,
  source,
  onClose,
  onSourceRead,
  onViewResponses,
  onSettingsChange,
}: {
  tournamentId: number;
  formId: string;
  source: ImportSource;
  onClose: () => void;
  onSourceRead: (report: ImportReport | null) => void;
  onViewResponses: () => void;
  /** After "Add as guests" is changed here, so the caller's copy of the settings stays current. */
  onSettingsChange?: (settings: ImportSettings) => void;
}) {
  const isUpload = source.kind === "upload";
  const [asGuests, setAsGuests] = useState(source.as_guests);
  const [savingGuests, setSavingGuests] = useState(false);
  const { usage } = useEmailUsage(tournamentId);
  const guestsOnly = usage?.is_verified === false;
  const [file, setFile] = useState<File | null>(null);
  // Keys ticked in "Not added automatically", and the ones the dry run shown was run with.
  const [addBack, setAddBack] = useState<ReadonlySet<string>>(new Set());
  const [ranAddBack, setRanAddBack] = useState<ReadonlySet<string>>(addBack);
  const [dryRun, setDryRun] = useState<ImportReport | null>(null);
  const [result, setResult] = useState<ImportReport | null>(null);
  const [running, setRunning] = useState<"dry" | "import" | null>(null);
  const [error, setError] = useState<string | undefined>();
  // Who the panel shows. It stays set while the panel slides out, so `previewOpen` says
  // whether it's open.
  const [previewRow, setPreviewRow] = useState<number | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  // The dry run's sample, plus anyone previewed since.
  const [previews, setPreviews] = useState<Record<number, MembershipFull>>({});
  const [previewErrors, setPreviewErrors] = useState<Record<number, string>>({});
  const [search, setSearch] = useState("");

  function openPreview(row: number) {
    setPreviewRow(row);
    setPreviewOpen(true);
    if (!previews[row]) loadPreview(row);
  }

  function toggleAddBack(key: string, selected: boolean) {
    const next = new Set(addBack);
    if (selected) next.add(key);
    else next.delete(key);
    setAddBack(next);
  }

  // Saved on the import, like the builder's switch. A dry run already shown no longer says what
  // the import would do, so it's cleared.
  async function changeAsGuests(next: boolean) {
    setSavingGuests(true);
    setError(undefined);
    try {
      const settings = await importsApi.updateSettings(formId, { as_guests: next });
      setAsGuests(next);
      setDryRun(null);
      setAddBack(new Set());
      setPreviewOpen(false);
      setPreviews({});
      setPreviewErrors({});
      onSettingsChange?.(settings);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't save the setting.");
    } finally {
      setSavingGuests(false);
    }
  }

  function closePreview() {
    setPreviewOpen(false);
  }

  async function loadPreview(row: number) {
    setPreviewErrors(({ [row]: _, ...rest }) => rest);
    try {
      const report = await importsApi.run(formId, {
        dryRun: true,
        addBack: ranAddBack,
        file,
        previewRow: row,
      });
      const preview = report.member_previews[row];
      if (preview) setPreviews((all) => ({ ...all, [row]: preview }));
      else
        setPreviewErrors((all) => ({
          ...all,
          [row]: "This row doesn't import anymore. Run the dry run again.",
        }));
    } catch (err) {
      setPreviewErrors((all) => ({
        ...all,
        [row]: err instanceof ApiError ? err.message : "Couldn't load the preview.",
      }));
    }
  }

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
        addBack,
        file,
      });
      if (asDryRun) {
        setDryRun(report);
        setRanAddBack(addBack);
      } else setResult(report);
      setPreviewOpen(false);
      setPreviews(report.member_previews);
      setPreviewErrors({});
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

  const query = search.trim().toLowerCase();
  const people = (dryRun?.people ?? []).filter(
    (p) => !query || p.name.toLowerCase().includes(query) || !!p.email?.includes(query),
  );
  const outdated =
    addBack.size !== ranAddBack.size || [...addBack].some((key) => !ranAddBack.has(key));
  const emailed = (dryRun?.sign_up_emails ?? 0) + (dryRun?.sign_in_emails ?? 0);
  const previewIndex = people.findIndex((p) => p.row === previewRow);

  return (
    <Modal
      title="Run import"
      onClose={onClose}
      closeOnOverlayClick={false}
      width={650}
      // Slides the modal left so the preview panel sits beside it rather than over it, as far as
      // the viewport allows. `left` rather than a transform, which would trap fixed popovers.
      contentStyle={{
        position: "relative",
        left: previewOpen ? `calc(-1 * min(${MEMBER_PANEL_WIDTH / 2}px, (100vw - 682px) / 2))` : 0,
        transition: `left ${PREVIEW_SLIDE}`,
      }}
    >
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
        <div style={{ display: "flex", alignItems: "flex-start", gap: "12px" }}>
          <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: "2px" }}>
            <span style={{ ...textStyle, color: "var(--color-text-primary)" }}>Add as guests</span>
            <span style={noteStyle}>
              Everyone in the source joins as a guest, who never makes an account and isn&rsquo;t
              emailed. Rows need an email or a name.
              {guestsOnly && " Until this tournament is verified, imports can only add guests."}
            </span>
          </div>
          <Switch
            checked={asGuests}
            onChange={changeAsGuests}
            locked={savingGuests || running !== null || (guestsOnly && asGuests)}
          />
        </div>
        {isUpload && (
          <FileInput
            label="File"
            file={file}
            onChange={(next) => {
              setFile(next);
              setDryRun(null);
              setAddBack(new Set());
              setPreviewOpen(false);
              setError(undefined);
            }}
            accept={`.${source.file_type}`}
          />
        )}

        {dryRun && (
          <>
            <ReportSummary report={dryRun} />
            {dryRun.held_back.length > 0 && (
              <HeldBackList
                people={dryRun.held_back}
                asGuests={asGuests}
                selected={addBack}
                onToggle={toggleAddBack}
              />
            )}
            {dryRun.people.length > 0 && (
              <PeopleList
                report={dryRun}
                people={people}
                search={search}
                onSearch={setSearch}
                selected={previewOpen ? previewRow : null}
                onSelect={openPreview}
              />
            )}
            {!asGuests && !dryRun.refusal && (
              <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
                <span style={{ ...textStyle, fontWeight: 600, color: "var(--color-text-primary)" }}>
                  {emailed === 0
                    ? "No one will be emailed"
                    : `${plural(emailed, "person", "people")} will be emailed an invitation`}
                </span>
                <span style={noteStyle}>
                  {emailed === 0
                    ? "There's no one new to invite."
                    : `${[
                        dryRun.sign_up_emails > 0 &&
                          `${dryRun.sign_up_emails.toLocaleString()} to sign up and accept`,
                        dryRun.sign_in_emails > 0 &&
                          `${dryRun.sign_in_emails.toLocaleString()} to sign in and accept`,
                      ]
                        .filter(Boolean)
                        .join(
                          ", and ",
                        )}. Emails go out as soon as you import. To add people without emailing them, turn on Add as guests.`}
                </span>
              </div>
            )}
            <p style={noteStyle}>
              {asGuests
                ? "Everyone joins as a guest. Their details follow the newest import, and guests are never emailed."
                : "People join as pending members. Their details follow the newest import until they accept, when their own profile takes over."}
            </p>
          </>
        )}

        {dryRun?.refusal && !outdated && <Banner variant="danger" message={dryRun.refusal} />}
        {dryRun && outdated && (
          <Banner
            variant="info"
            message="You changed who to add back. Dry run again to update the numbers before importing."
          />
        )}
        {error && <Banner variant="error" message={error} />}

        {dryRun && previewRow !== null && (
          <ImportPreviewPanel
            tournamentId={tournamentId}
            open={previewOpen}
            preview={previews[previewRow] ?? null}
            error={previewErrors[previewRow]}
            onClose={closePreview}
            onClosed={() => setPreviewRow(null)}
            onConfigSaved={() => {
              setPreviews({});
              loadPreview(previewRow);
            }}
            onPrev={() => openPreview(people[previewIndex - 1].row)}
            onNext={() => openPreview(people[previewIndex + 1].row)}
            hasPrev={previewIndex > 0}
            hasNext={previewIndex >= 0 && previewIndex < people.length - 1}
          />
        )}

        <div style={{ display: "flex", gap: "10px", justifyContent: "flex-end" }}>
          <Button type="button" variant="secondary" size="md" onClick={onClose}>
            Cancel
          </Button>
          {dryRun ? (
            <>
              <Button
                type="button"
                variant={outdated ? "primary" : "secondary"}
                size="md"
                loading={running === "dry"}
                disabled={!!running}
                onClick={() => run(true)}
              >
                Dry run again
              </Button>
              <Button
                type="button"
                variant={outdated ? "secondary" : "primary"}
                size="md"
                loading={running === "import"}
                disabled={!!running || outdated || !!dryRun.refusal || dryRun.imported === 0}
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
