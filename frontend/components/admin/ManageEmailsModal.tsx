"use client";

import { useState } from "react";
import { EmailVerifiedIcon, SUPPRESSION_LABEL } from "@/components/admin/AccountBadges";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { IconDotsVertical } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { Popover } from "@/components/ui/Popover";
import { type AdminUserEmails, type AdminUserListItem, ApiError, adminUsersApi } from "@/lib/api";
import { validateEmail } from "@/lib/auth";
import { EMAIL_LABELS } from "@/lib/emailLabels";
import { useActionToast } from "@/lib/useActionToast";
import { useStepUp } from "@/lib/useStepUp";

type Email = AdminUserListItem["emails"][number];
type Action = "change" | "make-primary" | "allow" | "remove";

const ACTION_LABELS: Record<Action, string> = {
  change: "Change address",
  "make-primary": "Make primary",
  allow: "Allow email again",
  remove: "Remove",
};

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
};

export function ManageEmailsModal({
  user,
  name,
  onChanged,
  onClose,
}: {
  user: AdminUserListItem;
  name: string;
  onChanged: (user: AdminUserEmails) => void;
  onClose: () => void;
}) {
  const run = useActionToast();
  const { withStepUp, stepUpModal } = useStepUp();
  const [open, setOpen] = useState<{ action: Action; email: Email } | null>(null);
  const close = () => setOpen(null);

  const changePrimary = (email: string) =>
    run("Primary email updated", () =>
      withStepUp(() => adminUsersApi.update(user.id, { email })).then(onChanged),
    );

  return (
    <Modal title="Manage emails" onClose={onClose} width={520} showClose>
      <p style={{ ...textStyle, margin: 0 }}>
        <strong>{name}</strong> can sign in with any verified email. NEXUS writes to the primary.
      </p>
      <div style={{ marginTop: "8px" }}>
        {user.emails.map((email, i) => (
          <EmailRow
            key={email.id}
            email={email}
            last={i === user.emails.length - 1}
            onAction={(action) => setOpen({ action, email })}
          />
        ))}
      </div>

      {open?.action === "change" && (
        <ChangePrimaryModal email={open.email} onSave={changePrimary} onClose={close} />
      )}
      {open?.action === "make-primary" && (
        <ConfirmModal
          title="Make primary"
          variant="primary"
          confirmLabel="Make primary"
          description={
            <>
              Email from NEXUS will go to <strong>{open.email.email}</strong>, including the codes
              that approve account changes. <strong>{user.email}</strong> stays on the account. They
              aren&apos;t emailed about this.
            </>
          }
          onConfirm={() => changePrimary(open.email.email)}
          onClose={close}
        />
      )}
      {open?.action === "allow" && (
        <ConfirmModal
          title="Allow email again"
          variant="primary"
          confirmLabel="Allow email"
          description={
            <>
              {open.email.suppression?.reason === "complaint"
                ? "This address marked a NEXUS email as spam, so invites to it are skipped."
                : "Email to this address bounced, so NEXUS stopped sending to it."}{" "}
              Only allow it again once <strong>{open.email.email}</strong> is confirmed to work. If
              it bounces again, it&apos;s blocked again.
            </>
          }
          onConfirm={() =>
            run(`Email allowed for ${open.email.email}`, async () => {
              await adminUsersApi.clearEmailSuppression(user.id, open.email.id);
              onChanged({
                ...user,
                email_suppression: open.email.is_primary ? null : user.email_suppression,
                emails: user.emails.map((e) =>
                  e.id === open.email.id ? { ...e, suppression: null } : e,
                ),
              });
            })
          }
          onClose={close}
        />
      )}
      {open?.action === "remove" && (
        <ConfirmModal
          title="Remove email"
          confirmLabel="Remove"
          description={
            <>
              They won&apos;t be able to sign in with <strong>{open.email.email}</strong>, and
              tournaments won&apos;t match it to their account.
              {open.email.google && " This also disconnects Google."} They aren&apos;t emailed about
              this.
            </>
          }
          onConfirm={() =>
            run("Email removed", () =>
              withStepUp(() => adminUsersApi.removeEmail(user.id, open.email.id)).then(onChanged),
            )
          }
          onClose={close}
        />
      )}
      {stepUpModal}
    </Modal>
  );
}

function EmailRow({
  email,
  last,
  onAction,
}: {
  email: Email;
  last: boolean;
  onAction: (action: Action) => void;
}) {
  const label = EMAIL_LABELS.find((l) => l.value === email.label)?.label;
  const actions: Action[] = [
    email.is_primary ? "change" : "make-primary",
    ...(email.suppression ? (["allow"] as const) : []),
    ...(email.is_primary ? [] : (["remove"] as const)),
  ];

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "12px",
        padding: "12px 0",
        borderBottom: last ? undefined : "1px solid var(--color-border)",
      }}
    >
      <div
        style={{
          flex: 1,
          minWidth: 0,
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "4px 8px",
        }}
      >
        <span
          style={{
            ...textStyle,
            color: "var(--color-text-primary)",
            fontWeight: 500,
            overflowWrap: "anywhere",
          }}
        >
          {email.email}
        </span>
        <EmailVerifiedIcon verified={email.verified} />
        {email.is_primary && <Badge>Primary</Badge>}
        {email.google && <Badge>Google</Badge>}
        {label && <Badge>{label}</Badge>}
        {email.suppression && (
          <Badge variant="declined">{SUPPRESSION_LABEL[email.suppression.reason]}</Badge>
        )}
      </div>
      <Popover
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
        getKey={(action) => action}
        renderLabel={(action) => (
          <span style={{ color: action === "remove" ? "var(--color-danger)" : undefined }}>
            {ACTION_LABELS[action]}
          </span>
        )}
        onSelect={onAction}
      />
    </div>
  );
}

function ChangePrimaryModal({
  email,
  onSave,
  onClose,
}: {
  email: Email;
  onSave: (email: string) => Promise<unknown>;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState(email.email);
  const [error, setError] = useState<string | undefined>(undefined);
  const [saving, setSaving] = useState(false);

  async function handleSubmit(e: React.SyntheticEvent) {
    e.preventDefault();
    const invalid = validateEmail(draft.trim());
    if (invalid) {
      setError(invalid);
      return;
    }
    setError(undefined);
    setSaving(true);
    try {
      await onSave(draft.trim());
      onClose();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Something went wrong.");
      setSaving(false);
    }
  }

  return (
    <Modal title="Change address" onClose={onClose}>
      <form
        onSubmit={handleSubmit}
        noValidate
        style={{ display: "flex", flexDirection: "column", gap: "14px" }}
      >
        <p style={{ ...textStyle, margin: 0 }}>
          This replaces <strong>{email.email}</strong>. The new address is unverified until they
          sign in with a code sent to it.
          {email.google && " Google is disconnected too, since this is its address."} They
          aren&apos;t emailed about this.
        </p>
        <Input
          label="Email"
          type="email"
          font="sans"
          fullWidth
          value={draft}
          onChange={(e) => {
            setDraft(e.target.value);
            setError(undefined);
          }}
          error={error}
          autoFocus
        />
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px" }}>
          <Button type="button" variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" loading={saving} disabled={draft.trim() === email.email}>
            Save
          </Button>
        </div>
      </form>
    </Modal>
  );
}
