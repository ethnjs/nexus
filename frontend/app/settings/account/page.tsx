"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { ConfirmDateOfBirthModal } from "@/components/auth/ConfirmDateOfBirthModal";
import { ParentConsentCheckbox } from "@/components/auth/ParentConsentCheckbox";
import { ChangeEmailModal } from "@/components/settings/ChangeEmailModal";
import { DeactivateAccountModal } from "@/components/settings/DeactivateAccountModal";
import { DeleteAccountModal } from "@/components/settings/DeleteAccountModal";
import { SetPasswordFirstModal } from "@/components/settings/SetPasswordFirstModal";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { DatePicker } from "@/components/ui/DatePicker";
import { FloatingSaveBar } from "@/components/ui/FloatingSaveBar";
import { IconInfo } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { PageHeader } from "@/components/ui/PageHeader";
import { Tooltip } from "@/components/ui/Tooltip";
import {
  ApiError,
  apiErrorCode,
  authApi,
  type EmailPendingChange,
  type UserMeFull,
  usersApi,
} from "@/lib/api";
import {
  DATE_OF_BIRTH_DISCLAIMER,
  formatPhone,
  leaveForAgeRestriction,
  validateDateOfBirth,
  validatePhone,
} from "@/lib/auth";
import { todayLocalDateString } from "@/lib/date";
import { useAuth } from "@/lib/useAuth";
import { useFormattedInputChange } from "@/lib/useFormattedInput";
import { useStepUp } from "@/lib/useStepUp";

interface ProfileDraft {
  first_name: string;
  last_name: string;
  phone: string;
  date_of_birth: string;
}

function toDraft(user: UserMeFull): ProfileDraft {
  return {
    first_name: user.first_name ?? "",
    last_name: user.last_name ?? "",
    phone: user.phone ?? "",
    date_of_birth: user.date_of_birth ?? "",
  };
}

export default function AccountSettingsPage() {
  const { user: currentUser, loading: authLoading } = useAuth();
  const router = useRouter();

  const [original, setOriginal] = useState<UserMeFull | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState<ProfileDraft | null>(null);
  const [errors, setErrors] = useState<Record<string, string | undefined>>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | undefined>(undefined);
  const [confirmingDateOfBirth, setConfirmingDateOfBirth] = useState(false);
  const [needsParentConsent, setNeedsParentConsent] = useState(false);
  const [parentConsent, setParentConsent] = useState(false);

  const [showEmailModal, setShowEmailModal] = useState(false);
  const [pendingEmailChange, setPendingEmailChange] = useState<EmailPendingChange | null>(null);

  const [showDeactivateModal, setShowDeactivateModal] = useState(false);
  const [showDeleteModal, setShowDeleteModal] = useState(false);

  const [emailChangeResendError, setEmailChangeResendError] = useState<string | undefined>(
    undefined,
  );
  const [emailChangeResending, setEmailChangeResending] = useState(false);
  const [now, setNow] = useState(Date.now());
  const { withStepUp, stepUpModal } = useStepUp();

  useEffect(() => {
    if (authLoading) return;
    if (!currentUser) {
      router.replace("/");
      return;
    }

    usersApi
      .meFull()
      .then((user) => {
        setOriginal(user);
        setDraft(toDraft(user));
      })
      .catch(() => setLoadError("Failed to load account settings."));

    authApi
      .getPendingEmailChange()
      .then(setPendingEmailChange)
      .catch(() => {});
  }, [authLoading, currentUser, router]);

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  const isDirty = useMemo(() => {
    if (!original || !draft) return false;
    return JSON.stringify(draft) !== JSON.stringify(toDraft(original));
  }, [draft, original]);

  const phoneChange = useFormattedInputChange(
    draft?.phone ?? "",
    (next) => setDraft((d) => (d ? { ...d, phone: next } : d)),
    formatPhone,
  );

  function handleCancel() {
    if (!original) return;
    setDraft(toDraft(original));
    setErrors({});
    setSaveError(undefined);
    setNeedsParentConsent(false);
    setParentConsent(false);
  }

  async function handleSave() {
    if (!original || !draft) return;
    setSaving(true);
    setSaveError(undefined);
    setErrors({});

    const ers: Record<string, string> = {};
    if (!draft.first_name.trim()) ers.first_name = "Cannot be empty.";
    if (!draft.last_name.trim()) ers.last_name = "Cannot be empty.";
    const phoneErr = validatePhone(draft.phone);
    if (phoneErr) ers.phone = phoneErr;
    const dobErr = validateDateOfBirth(draft.date_of_birth);
    if (dobErr) ers.date_of_birth = dobErr;
    if (Object.keys(ers).length > 0) {
      setErrors(ers);
      setSaving(false);
      return;
    }

    if (needsParentConsent && !parentConsent) {
      setErrors((e) => ({ ...e, parent_consent: "Check this box to continue." }));
      setSaving(false);
      return;
    }

    if (draft.date_of_birth !== original.date_of_birth && !needsParentConsent) {
      setConfirmingDateOfBirth(true);
      setSaving(false);
      return;
    }

    await save();
    setSaving(false);
  }

  async function save() {
    if (!original || !draft) return;
    const dateOfBirthChanged = draft.date_of_birth !== original.date_of_birth;
    try {
      const updated = await usersApi.updateMe({
        first_name: draft.first_name,
        last_name: draft.last_name,
        phone: draft.phone,
        ...(dateOfBirthChanged && {
          date_of_birth: draft.date_of_birth,
          parent_consent: parentConsent,
        }),
      });
      setOriginal(updated);
      setDraft(toDraft(updated));
      setNeedsParentConsent(false);
    } catch (error: unknown) {
      const code = apiErrorCode(error);
      if (code === "under_minimum_age") {
        leaveForAgeRestriction(original.date_of_birth !== null);
      } else if (code === "parent_consent_required") {
        setNeedsParentConsent(true);
      } else {
        setSaveError(
          error instanceof ApiError ? error.message : "Something went wrong. Try again.",
        );
      }
    }
  }

  async function handleResendEmailChange() {
    if (!pendingEmailChange?.new_email) return;
    setEmailChangeResendError(undefined);
    setEmailChangeResending(true);
    try {
      const newEmail = pendingEmailChange.new_email;
      const result = await withStepUp(() => authApi.requestEmailChange(newEmail));
      setPendingEmailChange(result);
    } catch (error: unknown) {
      setEmailChangeResendError(
        error instanceof ApiError ? error.message : "Failed to resend confirmation email.",
      );
    } finally {
      setEmailChangeResending(false);
    }
  }

  if (authLoading || (!original && !loadError)) {
    return <LoadingState />;
  }

  if (loadError || !original || !draft) {
    return (
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          color: "var(--color-text-tertiary)",
        }}
      >
        {loadError ?? "Account not found."}
      </p>
    );
  }

  return (
    <div>
      {stepUpModal}
      <PageHeader heading="Account" />

      <SettingsSection>
        <SettingsRow label="First name">
          <Input
            fullWidth
            value={draft.first_name}
            onChange={(e) => {
              setDraft((d) => (d ? { ...d, first_name: e.target.value.slice(0, 100) } : d));
              setErrors((er) => ({ ...er, first_name: undefined }));
            }}
            maxLength={100}
            error={errors.first_name}
          />
        </SettingsRow>
        <SettingsRow label="Last name">
          <Input
            fullWidth
            value={draft.last_name}
            onChange={(e) => {
              setDraft((d) => (d ? { ...d, last_name: e.target.value.slice(0, 100) } : d));
              setErrors((er) => ({ ...er, last_name: undefined }));
            }}
            maxLength={100}
            error={errors.last_name}
          />
        </SettingsRow>
        <SettingsRow
          label="Email"
          helper="Changing your email requires confirming the new address."
          contentStyle={{ flex: "0 0 60%" }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: "12px",
              }}
            >
              <span
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "14px",
                  color: "var(--color-text-primary)",
                }}
              >
                {original.email}
              </span>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => setShowEmailModal(true)}
              >
                Change email
              </Button>
            </div>

            {pendingEmailChange?.new_email && (
              <Banner
                variant="info"
                message={`Email change pending confirmation for ${pendingEmailChange.new_email}.`}
                action={
                  <Tooltip
                    status={emailChangeResendError ? "error" : "idle"}
                    message={{ error: emailChangeResendError }}
                  >
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={handleResendEmailChange}
                      loading={emailChangeResending}
                      disabled={
                        !!pendingEmailChange.can_resend_at &&
                        now < new Date(pendingEmailChange.can_resend_at).getTime()
                      }
                    >
                      Resend
                    </Button>
                  </Tooltip>
                }
              />
            )}
          </div>
        </SettingsRow>
        <SettingsRow label="Phone">
          <Input
            fullWidth
            font="mono"
            type="tel"
            value={formatPhone(draft.phone)}
            onChange={(e) => {
              phoneChange(e);
              setErrors((er) => ({ ...er, phone: undefined }));
            }}
            error={errors.phone}
          />
        </SettingsRow>
        <SettingsRow
          label={
            <span style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}>
              Date of birth
              <Tooltip
                variant="info"
                message={DATE_OF_BIRTH_DISCLAIMER}
                showIcon={false}
                maxWidth={400}
              >
                <span style={{ display: "flex", color: "var(--color-text-tertiary)" }}>
                  <IconInfo size={13} />
                </span>
              </Tooltip>
            </span>
          }
          last
        >
          <DatePicker
            required
            fullWidth
            aria-label="Date of birth"
            max={todayLocalDateString()}
            value={draft.date_of_birth}
            onChange={(v) => {
              setDraft((d) => (d ? { ...d, date_of_birth: v } : d));
              setErrors((er) => ({ ...er, date_of_birth: undefined }));
            }}
            error={errors.date_of_birth}
          />
          {needsParentConsent && (
            <div style={{ marginTop: "12px" }}>
              <ParentConsentCheckbox
                checked={parentConsent}
                onChange={(checked) => {
                  setParentConsent(checked);
                  setErrors((er) => ({ ...er, parent_consent: undefined }));
                }}
                error={errors.parent_consent}
              />
            </div>
          )}
          {confirmingDateOfBirth && (
            <ConfirmDateOfBirthModal
              value={draft.date_of_birth}
              onConfirm={save}
              onClose={() => setConfirmingDateOfBirth(false)}
            />
          )}
        </SettingsRow>
      </SettingsSection>

      <SettingsSection title="Danger zone" variant="danger">
        <SettingsRow
          label="Deactivate account"
          helper="Temporarily disable your account. Contact support to reactivate."
          alignEnd
          contentStyle={{ marginTop: "10px" }}
        >
          <Button
            type="button"
            variant="danger"
            size="md"
            onClick={() => setShowDeactivateModal(true)}
          >
            Deactivate
          </Button>
        </SettingsRow>
        <SettingsRow
          label="Delete account"
          helper="Permanently delete your account and all associated data. This cannot be undone."
          alignEnd
          contentStyle={{ marginTop: "10px" }}
          last
        >
          <Button type="button" variant="danger" size="md" onClick={() => setShowDeleteModal(true)}>
            Delete
          </Button>
        </SettingsRow>
      </SettingsSection>

      {showEmailModal && (
        <ChangeEmailModal
          currentEmail={original.email}
          pendingChange={pendingEmailChange ?? { new_email: null, can_resend_at: null }}
          onChange={setPendingEmailChange}
          onClose={() => setShowEmailModal(false)}
        />
      )}

      {showDeactivateModal &&
        (currentUser?.has_password ? (
          <DeactivateAccountModal onClose={() => setShowDeactivateModal(false)} />
        ) : (
          <SetPasswordFirstModal
            title="Deactivate account"
            onClose={() => setShowDeactivateModal(false)}
          />
        ))}
      {showDeleteModal &&
        (currentUser?.has_password ? (
          <DeleteAccountModal onClose={() => setShowDeleteModal(false)} />
        ) : (
          <SetPasswordFirstModal title="Delete account" onClose={() => setShowDeleteModal(false)} />
        ))}

      <FloatingSaveBar
        visible={isDirty}
        saving={saving}
        error={saveError}
        onSave={handleSave}
        onCancel={handleCancel}
      />
    </div>
  );
}
