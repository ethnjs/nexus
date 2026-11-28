"use client";

import { notFound, useRouter } from "next/navigation";
import { use, useEffect, useState } from "react";
import { ImportSourcePanel } from "@/components/forms/import/ImportSourcePanel";
import { NoFormAccess } from "@/components/forms/NoFormAccess";
import { CONTENT_MAX_WIDTH, SubHeader } from "@/components/forms/SubHeader";
import { Banner } from "@/components/ui/Banner";
import { LoadingState } from "@/components/ui/LoadingState";
import { type Form, formsApi, type ImportSettings, importsApi } from "@/lib/api";
import { builderLoadFailure } from "@/lib/forms/builderLoad";
import { FORM_ARCHIVED_REASON } from "@/lib/forms/formStatusActions";
import { ARCHIVED_REASON } from "@/lib/useArchiveLock";

export default function FormSourcePage({ params }: { params: Promise<{ formId: string }> }) {
  const { formId } = use(params);
  const router = useRouter();

  const [form, setForm] = useState<Form | null>(null);
  const [settings, setSettings] = useState<ImportSettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [noAccess, setNoAccess] = useState(false);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    Promise.all([formsApi.getForEdit(formId), importsApi.getSettings(formId)])
      .then(([loaded, loadedSettings]) => {
        setForm(loaded);
        setSettings(loadedSettings);
      })
      .catch((e) => {
        const failure = builderLoadFailure([e], "Failed to load the import.");
        if (failure === "no-access") setNoAccess(true);
        else if (failure === "not-found") setMissing(true);
        else setLoadError(failure.message);
      });
  }, [formId]);

  if (missing) notFound();
  if (noAccess) return <NoFormAccess />;
  if (loadError) {
    return (
      <div style={{ padding: "22px 24px" }}>
        <Banner variant="error" message={loadError} />
      </div>
    );
  }
  if (!form || !settings) return <LoadingState />;

  const lockedReason = form.tournament_is_archived
    ? ARCHIVED_REASON
    : form.status === "archived"
      ? FORM_ARCHIVED_REASON
      : undefined;

  return (
    <div>
      <SubHeader
        form={form}
        onUpdated={setForm}
        onDeleted={() => router.push(`/dashboard/tournaments/${form.tournament_id}/forms`)}
        locked={!!form.tournament_is_archived}
        activeTab="source"
      />
      <div
        style={{ maxWidth: `${CONTENT_MAX_WIDTH}px`, margin: "0 auto", padding: "22px 24px 120px" }}
      >
        {lockedReason && (
          <div style={{ marginBottom: "16px" }}>
            <Banner variant="warning" message={lockedReason} />
          </div>
        )}
        <ImportSourcePanel
          form={form}
          settings={settings}
          onSettingsChange={setSettings}
          lockedReason={lockedReason}
        />
      </div>
    </div>
  );
}
