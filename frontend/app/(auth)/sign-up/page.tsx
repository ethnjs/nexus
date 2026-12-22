"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { AuthHeading } from "@/components/auth/AuthHeading";
import { CodeEntry } from "@/components/auth/CodeEntry";
import { CredentialsForm } from "@/components/auth/CredentialsForm";
import { GoogleSignInButton } from "@/components/auth/GoogleSignInButton";
import { TermsAgreement } from "@/components/auth/TermsAgreement";
import { LoadingState } from "@/components/ui/LoadingState";
import { ApiError, authApi, type CodeChallenge } from "@/lib/api";
import { safeRedirectPath, takeLinkedEmail } from "@/lib/auth";
import { useAuthEmail } from "@/lib/useAuthEmail";

export default function SignUpPage() {
  return (
    <Suspense fallback={<LoadingState context="section" />}>
      <SignUpContent />
    </Suspense>
  );
}

function SignUpContent() {
  const searchParams = useSearchParams();
  // An invitation email links here with the address its account was created under.
  const [linkedEmail, setLinkedEmail] = useState<string | null>(null);
  const [email, setEmail] = useAuthEmail();
  const [acceptedTerms, setAcceptedTerms] = useState(false);
  const [loading, setLoading] = useState(false);
  const [formError, setFormError] = useState<string | undefined>(undefined);
  const [challenge, setChallenge] = useState<CodeChallenge | null>(null);

  useEffect(() => {
    const linked = takeLinkedEmail();
    if (linked) {
      setLinkedEmail(linked);
      setEmail(linked);
    }
  }, [setEmail]);

  const redirect = safeRedirectPath(searchParams.get("redirect"));
  const onboardingHref = redirect
    ? `/onboarding?redirect=${encodeURIComponent(redirect)}`
    : "/onboarding";

  async function handleRegister(password: string) {
    if (!acceptedTerms) {
      setFormError("Please accept the Terms of Service and Privacy Policy.");
      return;
    }
    setLoading(true);
    setFormError(undefined);

    try {
      setChallenge(await authApi.register({ email, password, accepted_terms: true }));
    } catch (error: unknown) {
      setFormError(error instanceof ApiError ? error.message : "Something went wrong :(");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{ width: "100%" }}>
      {challenge ? (
        <>
          <AuthHeading title="Verify your email" />
          <CodeEntry
            challenge={challenge}
            email={email}
            submitLabel="Create account"
            onSubmit={async (challengeToken, code) => {
              await authApi.verifyCode(challengeToken, code);
              window.location.href = onboardingHref;
            }}
          />
          <div style={{ marginTop: "20px", textAlign: "center" }}>
            <button
              type="button"
              onClick={() => setChallenge(null)}
              className="link-subtle"
              style={{ fontFamily: "var(--font-sans)", fontSize: "13px" }}
            >
              Use a different email
            </button>
          </div>
        </>
      ) : (
        <>
          <AuthHeading
            title="Create your account"
            subtitle="Volunteer at tournaments, or run your own."
          />
          <GoogleSignInButton href={authApi.googleStartUrl(redirect)} />
          <CredentialsForm
            // Remounts once the linked email is read, so the password field takes focus.
            key={linkedEmail ?? ""}
            email={email}
            onEmailChange={setEmail}
            onSubmit={handleRegister}
            submitLabel="Sign up"
            loading={loading}
            formError={formError}
            focusPassword={!!linkedEmail}
          >
            <TermsAgreement
              checked={acceptedTerms}
              onChange={(checked) => {
                setAcceptedTerms(checked);
                setFormError(undefined);
              }}
            />
          </CredentialsForm>
        </>
      )}
    </div>
  );
}
