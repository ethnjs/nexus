"use client";

import { notFound, useRouter } from "next/navigation";
import { use, useEffect, useMemo, useState } from "react";
import { FieldList } from "@/components/forms/builder/FieldList";
import { TitleCard } from "@/components/forms/builder/TitleCard";
import { ImportSourcePanel } from "@/components/forms/import/ImportSourcePanel";
import { ImportSourceContext, importAddon } from "@/components/forms/import/importAddon";
import { NoFormAccess } from "@/components/forms/NoFormAccess";
import { CONTENT_MAX_WIDTH, SubHeader } from "@/components/forms/SubHeader";
import { tournamentAddon } from "@/components/forms/tournament/tournamentAddon";
import { Banner } from "@/components/ui/Banner";
import { LoadingState } from "@/components/ui/LoadingState";
import { type Form, formsApi, type ImportReport, type ImportSettings, importsApi } from "@/lib/api";
import { builderLoadFailure } from "@/lib/forms/builderLoad";
import { FORM_ARCHIVED_REASON } from "@/lib/forms/formStatusActions";
import { ARCHIVED_REASON } from "@/lib/useArchiveLock";

export default function FormEditPage({ params }: { params: Promise<{ formId: string }> }) {
  const { formId } = use(params);
  const router = useRouter();

  const [form, setForm] = useState<Form | null>(null);
  // An import form's source settings; its questions' mappings are merged into `form.fields`
  // at load, and the builder owns them from then on.
  const [importSettings, setImportSettings] = useState<ImportSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [noAccess, setNoAccess] = useState(false);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    formsApi
      .getForEdit(formId)
      .then(async (loaded) => {
        if (loaded.kind !== "import") {
          setForm(loaded);
          return;
        }
        const settings = await importsApi.getSettings(formId);
        setImportSettings(settings);
        setForm({
          ...loaded,
          fields: loaded.fields.map((f) => ({
            ...f,
            import_mapping: settings.mappings[f.id] ?? null,
          })),
        });
      })
      .catch((e) => {
        const failure = builderLoadFailure([e], "Failed to load form.");
        if (failure === "no-access") setNoAccess(true);
        else if (failure === "not-found") setMissing(true);
        else setLoadError(failure.message);
      });
  }, [formId]);

  function handleDeleted() {
    if (form?.owner_type === "tournament") {
      router.push(`/dashboard/tournaments/${form.tournament_id}/forms`);
    } else {
      router.back();
    }
  }

  // Every read of the source refreshes its stored headers, and an import adds responses.
  // Only those two are taken, so the builder keeps its fields and their mappings.
  function handleImportRead(report: ImportReport | null) {
    importsApi
      .getSettings(formId)
      .then(setImportSettings)
      .catch(() => {});
    if (report && !report.dry_run)
      formsApi
        .getForEdit(formId)
        .then((fresh) =>
          setForm((prev) => (prev ? { ...prev, response_count: fresh.response_count } : prev)),
        )
        .catch(() => {});
  }

  const addon = useMemo(
    () =>
      importSettings ? importAddon : form?.tournament_id != null ? tournamentAddon : undefined,
    [importSettings, form?.tournament_id],
  );

  if (missing) notFound();
  if (noAccess) return <NoFormAccess />;

  if (loadError) {
    return (
      <div style={{ padding: "22px 24px" }}>
        <p
          style={{ fontFamily: "var(--font-sans)", fontSize: "13px", color: "var(--color-danger)" }}
        >
          {loadError}
        </p>
      </div>
    );
  }

  if (!form) {
    return <LoadingState />;
  }

  // This page lives outside the tournament layout, so the archive flag rides
  // on the form itself rather than coming from useTournament.
  const locked = !!form.tournament_is_archived;
  const lockedReason = locked
    ? ARCHIVED_REASON
    : form.status === "archived"
      ? FORM_ARCHIVED_REASON
      : undefined;

  return (
    <div>
      <SubHeader
        form={form}
        onUpdated={setForm}
        onDeleted={handleDeleted}
        locked={locked}
        activeTab="questions"
        importSource={importSettings?.source}
        onImportRead={handleImportRead}
        onImportSettingsChange={setImportSettings}
      />
      <div
        style={{ maxWidth: `${CONTENT_MAX_WIDTH}px`, margin: "0 auto", padding: "22px 24px 120px" }}
      >
        {lockedReason && (
          <div style={{ marginBottom: "16px" }}>
            <Banner variant="warning" message={lockedReason} />
          </div>
        )}
        {importSettings && (
          <ImportSourcePanel
            form={form}
            settings={importSettings}
            onSettingsChange={setImportSettings}
            lockedReason={lockedReason}
          />
        )}
        <TitleCard form={form} onUpdated={setForm} locked={!!lockedReason} />
        <ImportSourceContext.Provider value={importSettings?.source ?? null}>
          <FieldList form={form} lockedReason={lockedReason} addon={addon} />
        </ImportSourceContext.Provider>
      </div>
    </div>
  );
}
