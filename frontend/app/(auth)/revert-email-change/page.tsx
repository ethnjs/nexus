"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { AuthHeading } from "@/components/auth/AuthHeading";
import { CredentialsForm } from "@/components/auth/CredentialsForm";
import { Button } from "@/components/ui/Button";
import { IconCheckCircle } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { ApiError, authApi, type EmailChangeRevertPreview } from "@/lib/api";

export default function RevertEmailChangePage() {
  return (
    <Suspense fallback={<LoadingState context="section" />}>
      <RevertEmailChangeContent />
    </Suspense>
  );
}

const errorMessage = (error: unknown) =>
  error instanceof ApiError ? error.message : "Something went wrong :(";

function changesOf(preview: EmailChangeRevertPreview): string[] {
  const changes = preview.removed.map((email) => `${email} will be removed`);
  changes.push(...preview.put_back.map((email) => `${email} will be added back`));
  if (preview.primary) changes.push(`${preview.primary} will be your primary email`);
  if (preview.google_reconnected) changes.push("Your earlier Google account will be reconnected");
  else if (preview.google_disconnected) changes.push("Google will be disconnected");
  return changes;
}

function RevertEmailChangeContent() {
  const searchParams = useSearchParams();
  const token = searchParams.get("token") ?? "";
  const router = useRouter();

  const [loading, setLoading] = useState(false);
  const [formError, setFormError] = useState<string | undefined>(undefined);
  const [restored, setRestored] = useState<boolean | null>(null);
  const [preview, setPreview] = useState<EmailChangeRevertPreview | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);

  useEffect(() => {
    if (!token) return;
    authApi
      .lookUpEmailChangeRevert(token)
      .then(setPreview)
      .catch((error: unknown) => setLoadError(errorMessage(error)));
  }, [token]);

  async function handleRevert(password: string) {
    setLoading(true);
    setFormError(undefined);

    try {
      setRestored((await authApi.revertEmailChange(token, password)).restored);
    } catch (error: unknown) {
      setFormError(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }

  if (!token || loadError) {
    return (
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "14px",
          color: "var(--color-danger)",
          textAlign: "center",
        }}
      >
        {loadError ?? "This link is missing or invalid."}
      </p>
    );
  }
  if (!preview) return <LoadingState context="section" />;

  const changes = changesOf(preview);

  return (
    <div style={{ width: "100%" }}>
      <AuthHeading
        title="Secure your account"
        subtitle={
          restored === null
            ? "Choose a new password to restore your account. Every device will be signed out."
            : undefined
        }
      />

      {restored !== null ? (
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center" }}>
          <span
            style={{
              marginBottom: "16px",
              display: "flex",
              gap: "5px",
              alignItems: "center",
              fontFamily: "var(--font-sans)",
              fontSize: "16px",
              color: "var(--color-text-primary)",
            }}
          >
            <IconCheckCircle style={{ color: "var(--color-success)" }} size={16} />
            Your account has been secured.
          </span>
          <p
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "14px",
              color: "var(--color-text-secondary)",
              textAlign: "center",
              marginBottom: "20px",
            }}
          >
            {restored
              ? "Your emails were restored, your password was changed, and every device was signed out."
              : "Your password was changed and every device was signed out, but not everything could be restored because another NEXUS account now uses one of your emails or your Google account. Contact support@nexus.socalscioly.org."}
          </p>
          <Button onClick={() => router.push("/sign-in")}>Sign in</Button>
        </div>
      ) : (
        <CredentialsForm
          onSubmit={handleRevert}
          submitLabel="Secure account"
          loading={loading}
          formError={formError}
        >
          {changes.length > 0 && (
            <div
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "14px",
                color: "var(--color-text-secondary)",
                overflowWrap: "anywhere",
              }}
            >
              This will also change your account:
              <ul style={{ margin: "6px 0 0", paddingLeft: "20px", listStyle: "disc" }}>
                {changes.map((change) => (
                  <li key={change}>{change}</li>
                ))}
              </ul>
            </div>
          )}
        </CredentialsForm>
      )}
    </div>
  );
}
