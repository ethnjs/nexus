"use client";

import { useEffect, useState } from "react";
import { AddEmailModal } from "@/components/settings/AddEmailModal";
import { SettingsSection } from "@/components/settings/SettingsRow";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { IconCheckCircle, IconDotsVertical, IconPlus } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { PillMenu } from "@/components/ui/PillMenu";
import { Popover } from "@/components/ui/Popover";
import { Tooltip } from "@/components/ui/Tooltip";
import { ApiError, authApi, type UserEmail, usersApi } from "@/lib/api";
import { EMAIL_LABELS } from "@/lib/emailLabels";
import { useAuth } from "@/lib/useAuth";
import { isStepUpRequired, useStepUp } from "@/lib/useStepUp";
import styles from "./Settings.module.css";

// Mirrors MAX_EMAILS in backend/app/core/user_emails.py.
const MAX_EMAILS = 5;

type Open =
  | { kind: "add" }
  | { kind: "verify" | "make-primary" | "remove"; email: UserEmail }
  | null;

export function EmailsSection() {
  const { user, refreshUser } = useAuth();
  const { withStepUp, stepUpModal } = useStepUp();
  const [emails, setEmails] = useState<UserEmail[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [open, setOpen] = useState<Open>(null);
  const [adding, setAdding] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  useEffect(() => {
    usersApi
      .listEmails()
      .then(setEmails)
      .catch(() => setLoadError(true));
  }, []);

  async function openAdd() {
    setAdding(true);
    setAddError(null);
    try {
      await withStepUp(() => authApi.checkStepUp());
      setOpen({ kind: "add" });
    } catch (err: unknown) {
      // Closing the code popup rejects with the original 403, which isn't an error to show.
      if (!isStepUpRequired(err)) {
        setAddError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      }
    } finally {
      setAdding(false);
    }
  }

  const primary = emails?.find((e) => e.is_primary);
  const close = () => setOpen(null);

  return (
    <SettingsSection
      title="Emails"
      description="Any verified email can sign in, and staff of tournaments you join can see them. Your primary gets email from NEXUS and the codes that approve account changes, so switch it before you lose access, such as when you graduate."
      action={
        emails &&
        emails.length < MAX_EMAILS && (
          <Button type="button" variant="secondary" size="sm" loading={adding} onClick={openAdd}>
            <IconPlus />
            Add email
          </Button>
        )
      }
    >
      {stepUpModal}
      {addError && (
        <p role="alert" className={styles.rowHelper} style={{ color: "var(--color-danger)" }}>
          {addError}
        </p>
      )}
      {loadError && <p className={styles.rowHelper}>Failed to load your emails.</p>}
      {!emails && !loadError && <LoadingState context="section" />}
      {emails?.map((email, i) => (
        <EmailRow
          key={email.id}
          email={email}
          hasPassword={!!user?.has_password}
          last={i === emails.length - 1}
          onLabel={async (label) => setEmails(await usersApi.updateEmail(email.id, { label }))}
          onAction={(kind) => setOpen({ kind, email })}
        />
      ))}

      {open?.kind === "add" && <AddEmailModal onSaved={setEmails} onClose={close} />}
      {open?.kind === "verify" && (
        <AddEmailModal
          verifying={open.email.email}
          onSaved={(next) => {
            setEmails(next);
            refreshUser();
          }}
          onClose={close}
        />
      )}
      {open?.kind === "make-primary" && (
        <ConfirmModal
          title="Make primary"
          variant="primary"
          confirmLabel="Make primary"
          description={
            <>
              Email from NEXUS and your tournaments will go to <strong>{open.email.email}</strong>.
              You can still sign in with <strong>{primary?.email}</strong>.
            </>
          }
          onConfirm={async () => {
            setEmails(
              await withStepUp(() => usersApi.updateEmail(open.email.id, { is_primary: true })),
            );
            await refreshUser();
          }}
          onClose={close}
        />
      )}
      {open?.kind === "remove" && (
        <ConfirmModal
          title="Remove email"
          confirmLabel="Remove"
          description={
            <>
              You won&apos;t be able to sign in with <strong>{open.email.email}</strong>, and
              tournaments won&apos;t match it to your account.
              {open.email.google && " This also disconnects Google."}
            </>
          }
          onConfirm={async () =>
            setEmails(await withStepUp(() => usersApi.removeEmail(open.email.id)))
          }
          onClose={close}
        />
      )}
    </SettingsSection>
  );
}

const ACTION_LABELS = { "make-primary": "Make primary", remove: "Remove" } as const;

function EmailRow({
  email,
  hasPassword,
  last,
  onLabel,
  onAction,
}: {
  email: UserEmail;
  hasPassword: boolean;
  last: boolean;
  onLabel: (label: NonNullable<UserEmail["label"]>) => Promise<void>;
  onAction: (kind: "verify" | "make-primary" | "remove") => void;
}) {
  const actions: (keyof typeof ACTION_LABELS)[] = email.verified
    ? ["make-primary", "remove"]
    : ["remove"];
  const label = EMAIL_LABELS.find((l) => l.value === email.label);

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "12px",
        padding: "16px 0",
        borderBottom: last ? undefined : "1px solid var(--color-border)",
      }}
    >
      <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: "8px" }}>
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "4px 8px" }}>
          <span className={styles.rowLabelText} style={{ overflowWrap: "anywhere" }}>
            {email.email}
          </span>
          <Tooltip
            variant={email.verified ? "success" : "warning"}
            message={email.verified ? "Verified" : "Unverified"}
            showIcon={false}
          >
            <span
              role="img"
              aria-label={email.verified ? "Verified" : "Unverified"}
              style={{
                display: "flex",
                color: email.verified ? "var(--color-success)" : "var(--color-warning)",
              }}
            >
              <IconCheckCircle size={14} />
            </span>
          </Tooltip>
          {email.is_primary && <Badge>Primary</Badge>}
          {email.google && <Badge>Google</Badge>}
          <PillMenu
            label={label?.label ?? "Add label"}
            tone={label ? "default" : "muted"}
            align="left"
            items={EMAIL_LABELS}
            getKey={(l) => l.value}
            renderLabel={(l) => l.label}
            isSelected={(l) => l.value === email.label}
            onSelect={(l) => onLabel(l.value)}
          />
        </div>
        {email.undeliverable && (
          <span className={styles.rowHelper} style={{ marginTop: 0 }}>
            Email to this address has bounced, so it can&apos;t be verified.
          </span>
        )}
      </div>
      {!email.verified && !email.undeliverable && (
        <Button type="button" variant="secondary" size="sm" onClick={() => onAction("verify")}>
          Verify
        </Button>
      )}
      {!email.is_primary && (
        <Popover
          align="right"
          trigger={
            <Button
              type="button"
              variant="ghost"
              size="sm"
              iconOnly
              title={`Actions for ${email.email}`}
            >
              <IconDotsVertical size={14} />
            </Button>
          }
          items={actions}
          getKey={(a) => a}
          renderLabel={(a) => ACTION_LABELS[a]}
          isDisabled={(a) => a === "remove" && email.google && !hasPassword}
          disabledReason={() =>
            "Set a password in Security settings first, since this also disconnects Google."
          }
          onSelect={onAction}
        />
      )}
    </div>
  );
}
