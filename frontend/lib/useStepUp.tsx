"use client";

import { useState } from "react";
import { CodeEntry } from "@/components/auth/CodeEntry";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { ApiError, authApi, type CodeChallenge } from "@/lib/api";
import { loadOpenChallenge, saveChallenge } from "@/lib/codeChallengeStore";
import { useAuth } from "@/lib/useAuth";

export function isStepUpRequired(err: unknown): err is ApiError {
  return (
    err instanceof ApiError &&
    err.status === 403 &&
    (err.detail as { code?: unknown } | null)?.code === "step_up_required"
  );
}

type StepUpChallenge = CodeChallenge & { email: string };

interface PendingStepUp {
  challenge: StepUpChallenge;
  otherEmails: string[];
  resolve: () => void;
  cancel: () => void;
}

// One key for every component, since a session has one open code at a time.
const STORAGE_KEY = "stepUpChallenge";

/**
 * Runs a sensitive action, and when the backend answers `step_up_required`, emails a code to the
 * primary address, asks for it in a modal, and retries. The modal offers to send it to
 * `otherEmails` instead. Render `stepUpModal` once in the calling component.
 * Closing the modal rejects with the original 403, whose message says a code is needed.
 */
export function useStepUp() {
  const { user } = useAuth();
  const [pending, setPending] = useState<PendingStepUp | null>(null);

  async function start(email?: string): Promise<StepUpChallenge> {
    const challenge = {
      ...(await authApi.startStepUp(email)),
      email: email ?? user?.email ?? "your email address",
    };
    saveChallenge(STORAGE_KEY, challenge);
    return challenge;
  }

  async function startOrReopen(): Promise<StepUpChallenge> {
    try {
      return await start();
    } catch (err: unknown) {
      // A 429 means a code sent under a minute ago is still open, so reopen it rather than
      // making someone who closed the prompt wait. onClosed forgets one that's out of attempts.
      const last =
        err instanceof ApiError &&
        err.status === 429 &&
        loadOpenChallenge<StepUpChallenge>(STORAGE_KEY);
      if (last) return last;
      throw err;
    }
  }

  async function withStepUp<T>(
    action: () => Promise<T>,
    { otherEmails = [] }: { otherEmails?: string[] } = {},
  ): Promise<T> {
    try {
      return await action();
    } catch (err: unknown) {
      if (!isStepUpRequired(err)) throw err;
      const challenge = await startOrReopen();
      await new Promise<void>((resolve, reject) =>
        setPending({ challenge, otherEmails, resolve, cancel: () => reject(err) }),
      );
      return action();
    }
  }

  const stepUpModal = pending && (
    <Modal
      title="Confirm it's you"
      onClose={() => {
        pending.cancel();
        setPending(null);
      }}
    >
      <CodeEntry
        key={pending.challenge.challenge_token}
        challenge={pending.challenge}
        email={pending.challenge.email}
        submitLabel="Confirm"
        onClosed={() => saveChallenge(STORAGE_KEY, null)}
        onSubmit={async (challengeToken, code) => {
          await authApi.verifyStepUp(challengeToken, code);
          saveChallenge(STORAGE_KEY, null);
          setPending(null);
          pending.resolve();
        }}
      />
      <OtherInboxes
        emails={pending.otherEmails.filter((email) => email !== pending.challenge.email)}
        onPick={async (email) => {
          const challenge = await start(email);
          setPending({ ...pending, challenge });
        }}
      />
    </Modal>
  );

  return { withStepUp, stepUpModal };
}

function OtherInboxes({
  emails,
  onPick,
}: {
  emails: string[];
  onPick: (email: string) => Promise<void>;
}) {
  const [sending, setSending] = useState<string | null>(null);
  const [error, setError] = useState<string | undefined>(undefined);
  if (emails.length === 0) return null;

  async function handlePick(email: string) {
    setError(undefined);
    setSending(email);
    try {
      await onPick(email);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Couldn't send a code. Try again.");
    } finally {
      setSending(null);
    }
  }

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        marginTop: "12px",
        fontFamily: "var(--font-sans)",
        fontSize: "13px",
        color: "var(--color-text-secondary)",
      }}
    >
      <span>Can&apos;t open that inbox?</span>
      {emails.map((email) => (
        <Button
          key={email}
          type="button"
          variant="ghost"
          size="sm"
          loading={sending === email}
          disabled={sending !== null}
          onClick={() => handlePick(email)}
        >
          Send it to {email}
        </Button>
      ))}
      {error && <span style={{ color: "var(--color-danger)" }}>{error}</span>}
    </div>
  );
}
