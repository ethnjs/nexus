"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useLayoutEffect, useRef, useState } from "react";
import { AuthHeading } from "@/components/auth/AuthHeading";
import { CodeEntry } from "@/components/auth/CodeEntry";
import { GoogleSignInButton } from "@/components/auth/GoogleSignInButton";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { ApiError, apiErrorCode, authApi, type CodeChallenge, onLocalClock } from "@/lib/api";
import {
  googleAuthErrorMessage,
  INVITATION_PATH,
  leaveForAgeRestriction,
  loadInvitationLink,
  loadSignInLock,
  safeRedirectPath,
  saveSignInLock,
  takeLinkedEmail,
  validateEmail,
} from "@/lib/auth";
import { loadOpenChallenge, saveChallenge } from "@/lib/codeChallengeStore";
import { useAuthEmail } from "@/lib/useAuthEmail";
import { useGoogleStart } from "@/lib/useGoogleStart";
import { useIsClient } from "@/lib/useIsClient";
import { useOneTimeParams } from "@/lib/useOneTimeParams";

export default function SignInPage() {
  // The content's first render reads the URL fragment, which the server never sees.
  const isClient = useIsClient();
  return (
    <Suspense fallback={<LoadingState context="section" />}>
      {isClient ? <SignInContent /> : <LoadingState context="section" />}
    </Suspense>
  );
}

// What a Google code finishes when the Google account isn't linked yet: "link" connects it to an
// account that has a password, and "sign_up" creates or claims one.
type GoogleSignUp = "link" | "sign_up";

// A Google sign-up is a different challenge from a password or Google sign-in, so each kind is
// saved under its own key and a reopened challenge always matches its kind.
const challengeKey = (email: string, googleSignUp: GoogleSignUp | null) =>
  `${googleSignUp ? "googleSignUpChallenge" : "signInChallenge"}:${email.trim().toLowerCase()}`;

const GOOGLE_SIGN_UP_SUBTITLES: Record<GoogleSignUp, string> = {
  link: "Enter the code to connect Google to your NEXUS account and sign in.",
  sign_up: "Enter the code to finish signing in with Google.",
};

// The Google callback is a redirect, so it hands over the code step in the URL fragment, which
// never reaches a server. With no challenge_token, a code went out under a minute ago.
function readGoogleHandoff(): {
  email: string;
  challenge: CodeChallenge | null;
  googleSignUp: GoogleSignUp | null;
} | null {
  const params = new URLSearchParams(window.location.hash.slice(1));
  const email = params.get("email");
  if (!email) return null;
  const google = params.get("google");
  const googleSignUp = google === "link" || google === "sign_up" ? google : null;
  const token = params.get("challenge_token");
  if (!token) {
    return { email, challenge: loadOpenChallenge(challengeKey(email, googleSignUp)), googleSignUp };
  }
  return {
    email,
    googleSignUp,
    challenge: onLocalClock({
      challenge_token: token,
      expires_in: Number(params.get("expires_in")),
      resend_in: Number(params.get("resend_in")),
      email_undeliverable: params.get("email_undeliverable") === "1",
    }),
  };
}

function SignInContent() {
  const searchParams = useSearchParams();
  // From an invitation to an address that already has an account, so only that account can accept.
  const [lockedEmail, setLockedEmail] = useState<string | null>(null);
  const [handoff] = useState(readGoogleHandoff);
  const [email, setEmail] = useAuthEmail();
  // Before paint, so the code step never shows an empty address.
  useLayoutEffect(() => {
    if (handoff) setEmail(handoff.email);
  }, [handoff, setEmail]);
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [errors, setErrors] = useState<{ email?: string; password?: string; form?: string }>(
    handoff && !handoff.challenge
      ? { form: "We sent you a code less than a minute ago. Wait a minute, then try again." }
      : {},
  );
  const [challenge, setChallenge] = useState<CodeChallenge | null>(handoff?.challenge ?? null);
  const [googleSignUp, setGoogleSignUp] = useState(handoff?.googleSignUp ?? null);
  const passwordRef = useRef<HTMLInputElement>(null);

  const router = useRouter();
  const redirect = safeRedirectPath(searchParams.get("redirect"));

  useLayoutEffect(() => {
    const linked = takeLinkedEmail();
    if (linked) saveSignInLock({ email: linked, redirect });
    const locked = linked ?? loadSignInLock(redirect);
    if (!locked) return;
    setLockedEmail(locked);
    // A Google code can go to another of the account's addresses, which the code step shows.
    if (!handoff) setEmail(locked);
  }, [handoff, redirect, setEmail]);

  const invitationToken =
    redirect === INVITATION_PATH ? (loadInvitationLink()?.token ?? null) : null;
  const { startGoogle, googleLoading, googleStartError } = useGoogleStart(
    redirect,
    invitationToken,
    false,
  );
  const googleError = googleAuthErrorMessage(useOneTimeParams("error").error);
  const storageKey = challengeKey(email, googleSignUp);

  useEffect(() => {
    if (!handoff) return;
    if (handoff.challenge) {
      saveChallenge(challengeKey(handoff.email, handoff.googleSignUp), handoff.challenge);
    }
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }, [handoff]);

  async function handleSubmit(e: React.SyntheticEvent) {
    e.preventDefault();
    setLoading(true);
    setErrors({});

    const emailError = validateEmail(email);
    const passwordError = !password ? "Cannot be empty." : null;

    if (emailError || passwordError) {
      setErrors({ email: emailError ?? undefined, password: passwordError ?? undefined });
      setLoading(false);
      return;
    }

    try {
      const res = await authApi.login(email, password, invitationToken);
      if (res.challenge) {
        saveChallenge(challengeKey(email, null), res.challenge);
        setChallenge(res.challenge);
        setGoogleSignUp(null);
        return;
      }
      saveSignInLock(null);
      window.location.href = redirect ?? "/dashboard";
    } catch (error: unknown) {
      // A 429 comes only after a correct password, when this account's code went out under a
      // minute ago. If that was from this tab, reopen it: the emailed code still works.
      const last =
        error instanceof ApiError &&
        error.status === 429 &&
        loadOpenChallenge(challengeKey(email, null));
      if (last) {
        setChallenge(last);
        setGoogleSignUp(null);
      } else if (apiErrorCode(error) === "under_minimum_age") {
        leaveForAgeRestriction(true);
      } else if (error instanceof ApiError) {
        setErrors({ form: error.message });
        if (error.status === 401) {
          setPassword("");
          passwordRef.current?.focus();
        }
      } else {
        setErrors({ form: "Something went wrong :(" });
      }
    } finally {
      setLoading(false);
    }
  }

  if (challenge) {
    return (
      <div style={{ width: "100%" }}>
        <AuthHeading
          title="Check your email"
          subtitle={googleSignUp ? GOOGLE_SIGN_UP_SUBTITLES[googleSignUp] : undefined}
        />
        <CodeEntry
          challenge={challenge}
          email={email}
          submitLabel={googleSignUp ? "Continue" : "Sign in"}
          // A sign-up challenge takes only the emailed code.
          acceptsAdminCode={!googleSignUp}
          onClosed={() => saveChallenge(storageKey, null)}
          onSubmit={async (challengeToken, code) => {
            await authApi.verifyCode(challengeToken, code);
            saveChallenge(storageKey, null);
            saveSignInLock(null);
            window.location.href = redirect ?? "/dashboard";
          }}
        />
        <div style={{ marginTop: "20px", textAlign: "center" }}>
          <button
            type="button"
            onClick={() => {
              setChallenge(null);
              setGoogleSignUp(null);
              setPassword("");
              if (lockedEmail) setEmail(lockedEmail);
            }}
            className="link-subtle"
            style={{ fontFamily: "var(--font-sans)", fontSize: "13px" }}
          >
            Back to sign in
          </button>
        </div>
      </div>
    );
  }

  return (
    <div style={{ width: "100%" }}>
      <AuthHeading title="Welcome back" subtitle="Sign in to your account." />

      <GoogleSignInButton
        onClick={startGoogle}
        loading={googleLoading}
        error={googleStartError ?? googleError ?? undefined}
      />

      <form
        // Remounts once the locked email is read, so the password field takes focus.
        key={lockedEmail ?? ""}
        onSubmit={handleSubmit}
        noValidate
        style={{ display: "flex", flexDirection: "column", gap: "16px" }}
      >
        <Input
          font="sans"
          label="Email"
          type="email"
          placeholder="you@email.com"
          value={email}
          onChange={(e) => {
            setEmail(e.target.value);
            setErrors((er) => ({ ...er, email: undefined }));
          }}
          autoComplete="email"
          autoFocus={!lockedEmail}
          locked={!!lockedEmail}
          helper={lockedEmail ? "Your invitation was sent to this email." : undefined}
          error={errors.email}
          fullWidth
        />
        {/* The link comes after the field in the DOM, so Tab reaches the
            password first, and is placed back onto the label row. */}
        <div style={{ position: "relative" }}>
          <Input
            ref={passwordRef}
            font="sans"
            label="Password"
            type="password"
            placeholder="••••••••"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
              setErrors((er) => ({ ...er, password: undefined }));
            }}
            autoComplete="current-password"
            autoFocus={!!lockedEmail}
            error={errors.password}
            fullWidth
          />
          <button
            type="button"
            onClick={() => router.push("/forgot-password")}
            className="link-subtle"
            style={{
              position: "absolute",
              top: 0,
              right: 0,
              fontFamily: "var(--font-sans)",
              fontSize: "12px",
              lineHeight: "16px",
            }}
          >
            Forgot password?
          </button>
        </div>
        {errors.form && (
          <p
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "14px",
              color: "var(--color-danger)",
              margin: 0,
            }}
          >
            {errors.form}
          </p>
        )}
        <Button type="submit" loading={loading} fullWidth style={{ marginTop: "8px" }}>
          Sign in
        </Button>
      </form>
    </div>
  );
}
