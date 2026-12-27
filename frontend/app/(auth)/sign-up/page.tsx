"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useLayoutEffect, useState } from "react";
import { AuthHeading } from "@/components/auth/AuthHeading";
import { CodeEntry } from "@/components/auth/CodeEntry";
import { CredentialsForm } from "@/components/auth/CredentialsForm";
import { GoogleSignInButton } from "@/components/auth/GoogleSignInButton";
import { TermsAgreement } from "@/components/auth/TermsAgreement";
import { LoadingState } from "@/components/ui/LoadingState";
import { ApiError, authApi, type CodeChallenge } from "@/lib/api";
import {
  googleAuthErrorMessage,
  INVITATION_PATH,
  loadInvitationLink,
  loadInvitedEmail,
  safeRedirectPath,
  saveInvitedEmail,
  takeLinkedEmail,
} from "@/lib/auth";
import { useAuthEmail, useInvitedEmail } from "@/lib/useAuthEmail";
import { useGoogleStart } from "@/lib/useGoogleStart";
import { useIsClient } from "@/lib/useIsClient";
import { useOneTimeParams } from "@/lib/useOneTimeParams";

export default function SignUpPage() {
  // The content reads the invited email before its first paint, which the server can't.
  const isClient = useIsClient();
  return (
    <Suspense fallback={<LoadingState context="section" />}>
      {isClient ? <SignUpContent /> : <LoadingState context="section" />}
    </Suspense>
  );
}

function SignUpContent() {
  const searchParams = useSearchParams();
  // Signing up with any other email would leave the invitation on an account nobody uses.
  const [invitedEmail, setInvitedEmail] = useInvitedEmail();
  const [typedEmail, setTypedEmail] = useAuthEmail();
  const email = invitedEmail ?? typedEmail;
  const [acceptedTerms, setAcceptedTerms] = useState(false);
  const [loading, setLoading] = useState(false);
  const [formError, setFormError] = useState<string | undefined>(undefined);
  const [challenge, setChallenge] = useState<CodeChallenge | null>(null);

  useLayoutEffect(() => {
    const linked = takeLinkedEmail();
    if (linked) saveInvitedEmail(linked);
    const invited = linked ?? loadInvitedEmail();
    if (invited) setInvitedEmail(invited);
  }, [setInvitedEmail]);

  const redirect = safeRedirectPath(searchParams.get("redirect"));
  const invitationToken =
    redirect === INVITATION_PATH ? (loadInvitationLink()?.token ?? null) : null;
  const { startGoogle, googleLoading, googleStartError } = useGoogleStart(
    redirect,
    invitationToken,
    true,
  );
  const googleError = googleAuthErrorMessage(useOneTimeParams("error").error);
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
              saveInvitedEmail(null);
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
              {invitedEmail ? "Back" : "Use a different email"}
            </button>
          </div>
        </>
      ) : (
        <>
          <AuthHeading
            title="Create your account"
            subtitle="Volunteer at tournaments, or run your own."
          />
          {/* Without its link, nothing would hold Google to the invited email. */}
          {(!invitedEmail || invitationToken) && (
            <GoogleSignInButton
              onClick={startGoogle}
              loading={googleLoading}
              error={googleStartError ?? googleError ?? undefined}
            />
          )}
          <CredentialsForm
            // Remounts once the invited email is read, so the password field takes focus.
            key={invitedEmail ?? ""}
            email={email}
            onEmailChange={setTypedEmail}
            onSubmit={handleRegister}
            submitLabel="Sign up"
            loading={loading}
            formError={formError}
            lockedEmailReason={
              invitedEmail
                ? "Your invitation was sent to this email. You can add others in Settings after signing up."
                : undefined
            }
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
