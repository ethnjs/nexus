"use client";

import { useState } from "react";
import { CodeEntry } from "@/components/auth/CodeEntry";
import { Button } from "@/components/ui/Button";
import { ButtonGroup } from "@/components/ui/ButtonGroup";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { ApiError, type CodeChallenge, type EmailLabel, type UserEmail, usersApi } from "@/lib/api";
import { validateEmail } from "@/lib/auth";
import { loadOpenChallenge, saveChallenge } from "@/lib/codeChallengeStore";
import { EMAIL_LABELS, suggestEmailLabel } from "@/lib/emailLabels";
import { useStepUp } from "@/lib/useStepUp";

const storageKey = (email: string) => `addEmailChallenge:${email.toLowerCase()}`;

interface AddEmailModalProps {
  /** An address already on the account to verify, instead of adding a new one. */
  verifying?: string;
  onSaved: (emails: UserEmail[]) => void;
  onClose: () => void;
}

export function AddEmailModal({ verifying, onSaved, onClose }: AddEmailModalProps) {
  const [email, setEmail] = useState(verifying ?? "");
  const [pickedLabel, setPickedLabel] = useState<EmailLabel | null>(null);
  const [challenge, setChallenge] = useState<CodeChallenge | null>(null);
  const [error, setError] = useState<string | undefined>(undefined);
  const [sending, setSending] = useState(false);
  const { withStepUp, stepUpModal } = useStepUp();

  const label = pickedLabel ?? (validateEmail(email) ? null : suggestEmailLabel(email));

  async function handleSend(e: React.SyntheticEvent) {
    e.preventDefault();
    const invalid = validateEmail(email);
    if (invalid) {
      setError(invalid);
      return;
    }
    setError(undefined);
    setSending(true);
    try {
      const next = await withStepUp(() => usersApi.startAddingEmail(email));
      saveChallenge(storageKey(email), next);
      setChallenge(next);
    } catch (err: unknown) {
      // The code sent to this address under a minute ago is still open, so go back to it.
      const last =
        err instanceof ApiError && err.status === 429 && loadOpenChallenge(storageKey(email));
      if (last) setChallenge(last);
      else setError(err instanceof ApiError ? err.message : "Couldn't send a code. Try again.");
    } finally {
      setSending(false);
    }
  }

  return (
    <Modal
      title={verifying ? "Verify email" : "Add email"}
      onClose={onClose}
      onBack={challenge && !verifying ? () => setChallenge(null) : undefined}
    >
      {stepUpModal}
      {challenge ? (
        <CodeEntry
          challenge={challenge}
          email={email}
          submitLabel={verifying ? "Verify email" : "Add email"}
          onClosed={() => saveChallenge(storageKey(email), null)}
          onSubmit={async (challengeToken, code) => {
            const emails = await usersApi.verifyEmail(challengeToken, code, label);
            saveChallenge(storageKey(email), null);
            onSaved(emails);
            onClose();
          }}
        />
      ) : (
        <form
          onSubmit={handleSend}
          noValidate
          style={{ display: "flex", flexDirection: "column", gap: "16px" }}
        >
          <Input
            label="Email"
            fullWidth
            font="sans"
            type="email"
            value={email}
            locked={!!verifying}
            onChange={(e) => {
              setEmail(e.target.value.trim());
              setError(undefined);
            }}
            error={error}
            placeholder="you@example.com"
            autoFocus={!verifying}
          />
          {!verifying && (
            <ButtonGroup
              label="Label"
              options={EMAIL_LABELS}
              value={label ?? ""}
              onChange={(value) => setPickedLabel(value as EmailLabel)}
            />
          )}
          <Button
            type="submit"
            loading={sending}
            disabled={!email || (!verifying && !label)}
            fullWidth
          >
            Send code
          </Button>
        </form>
      )}
    </Modal>
  );
}
