"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { AuthHeading } from "@/components/auth/AuthHeading";
import { CredentialsForm } from "@/components/auth/CredentialsForm";
import { Button } from "@/components/ui/Button";
import { IconCheckCircle } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { ApiError, authApi } from "@/lib/api";

export default function RevertEmailChangePage() {
  return (
    <Suspense fallback={<LoadingState context="section" />}>
      <RevertEmailChangeContent />
    </Suspense>
  );
}

function RevertEmailChangeContent() {
  const searchParams = useSearchParams();
  const token = searchParams.get("token") ?? "";
  const router = useRouter();

  const [loading, setLoading] = useState(false);
  const [formError, setFormError] = useState<string | undefined>(undefined);
  const [restored, setRestored] = useState<boolean | null>(null);

  async function handleRevert(password: string) {
    setLoading(true);
    setFormError(undefined);

    try {
      setRestored((await authApi.revertEmailChange(token, password)).restored);
    } catch (error: unknown) {
      setFormError(error instanceof ApiError ? error.message : "Something went wrong :(");
    } finally {
      setLoading(false);
    }
  }

  if (!token) {
    return (
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "14px",
          color: "var(--color-danger)",
          textAlign: "center",
        }}
      >
        This link is missing or invalid.
      </p>
    );
  }

  return (
    <div style={{ width: "100%" }}>
      <AuthHeading
        title="Secure your account"
        subtitle={
          restored === null
            ? "Choose a new password to undo the email change. Every device will be signed out."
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
              ? "The email change was undone, your password was changed, and every device was signed out. If you got an email about another change you didn't make, undo that one too."
              : "Your password was changed and every device was signed out, but the email change couldn't be undone because another NEXUS account now uses that email. Contact support@nexus.socalscioly.org."}
          </p>
          <Button onClick={() => router.push("/sign-in")}>Sign in</Button>
        </div>
      ) : (
        <CredentialsForm
          onSubmit={handleRevert}
          submitLabel="Secure account"
          loading={loading}
          formError={formError}
        />
      )}
    </div>
  );
}
