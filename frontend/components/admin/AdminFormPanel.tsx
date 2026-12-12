"use client";

import { type CSSProperties, useEffect, useState } from "react";
import { QuestionRenderer } from "@/components/forms/QuestionRenderer";
import { DockedPanel } from "@/components/layout/DockedPanel";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconExpand, IconForms } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { type AdminForm, ApiError, type Form, type FormStatus, formsApi } from "@/lib/api";
import { tournamentNameWithYear } from "@/lib/tournamentDisplay";

export const ADMIN_FORM_PANEL_WIDTH = 560;

export const FORM_STATUS_BADGE_VARIANT: Record<FormStatus, "warning" | "confirmed" | "removed"> = {
  draft: "warning",
  published: "confirmed",
  archived: "removed",
};

export function adminFormTournamentLabel(form: AdminForm): string {
  return tournamentNameWithYear(form.tournament_name, form.tournament_year);
}

export function AdminFormTypeBadge({ form, style }: { form: AdminForm; style?: CSSProperties }) {
  if (form.kind === "import")
    return (
      <Badge variant="divisionC" style={style}>
        Import
      </Badge>
    );
  return form.is_onboarding ? (
    <Badge variant="divisionB" style={style}>
      Onboarding
    </Badge>
  ) : (
    <Badge variant="default" style={style}>
      Standard
    </Badge>
  );
}

/** Every live question of a form, read-only and unbranched, so an admin sees the whole form at once. */
export function AdminFormPanel({
  form,
  onClose,
  onPrev,
  onNext,
  hasPrev,
  hasNext,
}: {
  form: AdminForm;
  onClose: () => void;
  onPrev?: () => void;
  onNext?: () => void;
  hasPrev?: boolean;
  hasNext?: boolean;
}) {
  const [full, setFull] = useState<Form | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedFor, setLoadedFor] = useState(form.id);

  // Cleared during render, not in an effect, so the next form's header never
  // sits above the previous form's questions for a frame.
  if (loadedFor !== form.id) {
    setLoadedFor(form.id);
    setFull(null);
    setError(null);
  }

  useEffect(() => {
    let cancelled = false;
    formsApi
      .get(form.id)
      .then((f) => {
        if (!cancelled) setFull(f);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof ApiError ? err.message : "Couldn't load this form.");
      });
    return () => {
      cancelled = true;
    };
  }, [form.id]);

  const fields = (full?.fields ?? [])
    .filter((f) => !f.is_archived)
    .sort((a, b) => a.order - b.order);

  return (
    <DockedPanel
      width={ADMIN_FORM_PANEL_WIDTH}
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      prevDisabled={!hasPrev}
      nextDisabled={!hasNext}
      headerActions={
        <Button
          type="button"
          variant="secondary"
          size="sm"
          iconOnly
          title="Open in builder"
          onClick={() => window.open(`/forms/${form.id}/edit`, "_blank", "noopener,noreferrer")}
        >
          <IconExpand size={13} />
        </Button>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "16px", padding: "20px" }}>
        {/* ProfileHeader's card, minus the avatar. */}
        <div
          style={{
            background: "var(--color-surface)",
            border: "1px solid var(--color-border)",
            borderRadius: "var(--radius-lg)",
            boxShadow: "var(--shadow-sm)",
            padding: "28px",
          }}
        >
          <h2
            style={{
              fontFamily: "var(--font-serif)",
              fontSize: "22px",
              fontWeight: 400,
              color: "var(--color-text-primary)",
              overflowWrap: "break-word",
              margin: 0,
            }}
          >
            {form.name}
          </h2>
          <div
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              color: "var(--color-text-secondary)",
              marginTop: "10px",
            }}
          >
            {adminFormTournamentLabel(form)}
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "12px" }}>
            <Badge variant={FORM_STATUS_BADGE_VARIANT[form.status]}>{form.status}</Badge>
            <AdminFormTypeBadge form={form} />
          </div>
        </div>

        {error ? (
          <p
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              color: "var(--color-danger)",
            }}
          >
            {error}
          </p>
        ) : !full ? (
          <LoadingState context="section" />
        ) : fields.length === 0 ? (
          <Card radius="lg" style={{ padding: "8px 12px" }}>
            <EmptyState icon={<IconForms size={26} />} title="No questions yet" />
          </Card>
        ) : (
          fields.map((field) => (
            <Card key={field.id} radius="lg" style={{ padding: "16px 18px" }}>
              <QuestionRenderer field={field} interactive={false} />
            </Card>
          ))
        )}
      </div>
    </DockedPanel>
  );
}
