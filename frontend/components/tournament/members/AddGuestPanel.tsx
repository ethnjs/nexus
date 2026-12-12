"use client";

import { useEffect, useState } from "react";
import { DockedPanel } from "@/components/layout/DockedPanel";
import {
  MemberDetailsForm,
  type PersonErrors,
  personDraft,
  personDraftErrors,
  personErrorsFrom,
  personWrite,
} from "@/components/tournament/members/MemberDetailsForm";
import { MEMBER_PANEL_WIDTH } from "@/components/tournament/members/MemberPanel";
import { Card } from "@/components/ui/Card";
import { FloatingSaveBar } from "@/components/ui/FloatingSaveBar";
import { type MembershipFull, membersApi } from "@/lib/api";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

const EMPTY = personDraft();

/** Adds a guest: someone staff track without a NEXUS account, such as a parent volunteer. */
export function AddGuestPanel({
  tournamentId,
  onClose,
  onAdded,
  onDirtyChange,
}: {
  tournamentId: number;
  onClose: () => void;
  onAdded: (membership: MembershipFull) => void;
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const { guard } = useUnsavedChanges();
  const [draft, setDraft] = useState(EMPTY);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const [fieldErrors, setFieldErrors] = useState<PersonErrors>({});
  const isDirty = JSON.stringify(draft) !== JSON.stringify(EMPTY);

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  async function handleSave() {
    setError(undefined);
    const problems = personDraftErrors(draft);
    setFieldErrors(problems);
    if (Object.keys(problems).length > 0) return;
    setSaving(true);
    try {
      const added = await membersApi.addGuest(tournamentId, personWrite(draft));
      onDirtyChange?.(false);
      onAdded(added);
    } catch (err) {
      const { errors, message } = personErrorsFrom(err);
      setFieldErrors(errors);
      setError(message);
      setSaving(false);
    }
  }

  return (
    <DockedPanel
      onClose={() => guard(onClose)}
      width={MEMBER_PANEL_WIDTH}
      footer={
        <FloatingSaveBar
          visible={isDirty}
          saving={saving}
          error={error}
          onSave={handleSave}
          onCancel={onClose}
        />
      }
    >
      <div style={{ padding: `20px 28px ${isDirty ? "100px" : "20px"}` }}>
        <Card radius="lg" style={{ padding: "16px 20px", marginBottom: "16px" }}>
          <h2 style={{ fontFamily: "var(--font-serif)", fontSize: "22px" }}>New guest</h2>
          <p
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              color: "var(--color-text-secondary)",
              marginTop: "4px",
            }}
          >
            Someone you track without a NEXUS account, like a parent volunteer. They count toward
            your numbers and can be staffed, but never sign in.
          </p>
        </Card>
        <MemberDetailsForm
          draft={draft}
          onChange={setDraft}
          guest
          errors={fieldErrors}
          onErrorsChange={setFieldErrors}
        />
      </div>
    </DockedPanel>
  );
}
