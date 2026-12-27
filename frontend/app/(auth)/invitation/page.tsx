"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, Suspense, useEffect, useRef, useState } from "react";
import { AuthHeading } from "@/components/auth/AuthHeading";
import { CodeEntry } from "@/components/auth/CodeEntry";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { LoadingState } from "@/components/ui/LoadingState";
import {
  ApiError,
  authApi,
  type CodeChallenge,
  type Invitation,
  type UserMeSlim,
  usersApi,
} from "@/lib/api";
import {
  INVITATION_PATH,
  loadInvitationLink,
  safeRedirectPath,
  saveInvitationLink,
  takeInvitationLink,
} from "@/lib/auth";

export default function InvitationPage() {
  return (
    <Suspense fallback={<LoadingState context="section" />}>
      <InvitationContent />
    </Suspense>
  );
}

const textStyle = {
  fontFamily: "var(--font-sans)",
  fontSize: "14px",
  color: "var(--color-text-secondary)",
  lineHeight: 1.6,
  margin: 0,
};

const signInHref = (redirect: string, email: string) =>
  `/sign-in?${new URLSearchParams({ redirect })}#${new URLSearchParams({ linked_email: email })}`;

/** Where someone signed out goes: to the invited address's own account, or to make one. */
const signedOutHref = ({ claimed, email }: Invitation) =>
  claimed
    ? signInHref(INVITATION_PATH, email)
    : `/sign-up?${new URLSearchParams({ redirect: INVITATION_PATH })}#${new URLSearchParams({ linked_email: email })}`;

const errorMessage = (error: unknown) =>
  error instanceof ApiError ? error.message : "Something went wrong. Try again.";

function InvitationContent() {
  const router = useRouter();
  const redirect = safeRedirectPath(useSearchParams().get("redirect"));
  const [token, setToken] = useState<string | null>(null);
  const [invitation, setInvitation] = useState<Invitation | null>(null);
  const [user, setUser] = useState<UserMeSlim | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [challenge, setChallenge] = useState<CodeChallenge | null>(null);
  const lastChallenge = useRef<CodeChallenge | null>(null);
  const [busy, setBusy] = useState<"add" | "switch" | null>(null);
  const [error, setError] = useState<string | undefined>(undefined);

  useEffect(() => {
    const opened = takeInvitationLink(redirect);
    if (opened) saveInvitationLink(opened);
    const link = opened ?? loadInvitationLink();
    if (!link) {
      setLoadError("Open the link in your invitation email again.");
      return;
    }

    async function load(link: { token: string; email: string; redirect: string }) {
      const me = await usersApi.me().catch((err: unknown) => {
        if (err instanceof ApiError && err.status === 401) return null;
        throw err;
      });
      let found: Invitation;
      try {
        found = await authApi.lookUpInvitation(link.token);
      } catch (err: unknown) {
        if (!(err instanceof ApiError) || err.status !== 404) throw err;
        // Its account is gone, usually because another invitation to the same address was
        // added to their account, which brought this one along.
        saveInvitationLink(null);
        window.location.replace(me ? link.redirect : signInHref(link.redirect, link.email));
        return;
      }
      if (found.yours) {
        saveInvitationLink(null);
        window.location.replace(link.redirect);
      } else if (!me) {
        window.location.replace(signedOutHref(found));
      } else {
        setToken(link.token);
        setUser(me);
        setInvitation(found);
      }
    }
    load(link).catch((err: unknown) => setLoadError(errorMessage(err)));
  }, [redirect]);

  if (loadError) {
    return (
      <div style={{ width: "100%" }}>
        <AuthHeading title="We couldn't open this invitation" subtitle={loadError} />
        <Button fullWidth onClick={() => router.push("/")}>
          Go to NEXUS
        </Button>
      </div>
    );
  }
  if (!invitation || !user || !token) return <LoadingState context="section" />;

  const { email, tournament_name, claimed, expired } = invitation;

  async function add(challengeToken?: string, code?: string) {
    if (!token || !invitation) return;
    await authApi.addInvitedEmail(token, challengeToken, code);
    saveInvitationLink(null);
    window.location.href = `/dashboard/tournaments/${invitation.tournament_id}/overview`;
  }

  async function handleAdd() {
    if (!token || !invitation) return;
    setBusy("add");
    setError(undefined);
    try {
      if (invitation.needs_code) {
        lastChallenge.current = await authApi.sendInvitationCode(token);
        setChallenge(lastChallenge.current);
      } else {
        await add();
      }
    } catch (err: unknown) {
      if (err instanceof ApiError && err.status === 403) {
        // The sign-in that allowed this was too long ago.
        setInvitation({ ...invitation, needs_code: true });
        setError("It's been a while since you signed in. Choose Add again to get a code.");
      } else if (err instanceof ApiError && err.status === 429 && lastChallenge.current) {
        // They went back and chose Add again within a minute: that code still works.
        setChallenge(lastChallenge.current);
      } else {
        setError(errorMessage(err));
      }
    } finally {
      setBusy(null);
    }
  }

  async function handleSwitch() {
    if (!invitation) return;
    setBusy("switch");
    setError(undefined);
    try {
      await authApi.logout();
      window.location.href = signedOutHref(invitation);
    } catch (err: unknown) {
      setError(errorMessage(err));
      setBusy(null);
    }
  }

  if (challenge) {
    return (
      <div style={{ width: "100%" }}>
        <AuthHeading title="Confirm it's you" />
        <CodeEntry
          challenge={challenge}
          email={user.email}
          submitLabel="Add email"
          onClosed={() => {
            lastChallenge.current = null;
          }}
          onSubmit={add}
        />
        <div style={{ marginTop: "20px", textAlign: "center" }}>
          <button
            type="button"
            onClick={() => setChallenge(null)}
            className="link-subtle"
            style={{ fontFamily: "var(--font-sans)", fontSize: "13px" }}
          >
            Back
          </button>
        </div>
      </div>
    );
  }

  const name = [user.first_name, user.last_name].filter(Boolean).join(" ");
  const signedInAs = (
    <>
      You&apos;re signed in as <strong>{name || user.email}</strong>
      {name && ` (${user.email})`}.
    </>
  );

  let body: ReactNode;
  let actions: ReactNode;
  if (claimed) {
    body = (
      <p style={textStyle}>
        This invitation was sent to <strong>{email}</strong>, which has its own NEXUS account.{" "}
        {signedInAs} Switch accounts to accept it.
      </p>
    );
    actions = (
      <Button fullWidth loading={busy === "switch"} onClick={handleSwitch}>
        Switch accounts
      </Button>
    );
  } else {
    body = (
      <>
        <p style={textStyle}>
          This invitation was sent to <strong>{email}</strong>. {signedInAs}
        </p>
        <Banner
          variant="warning"
          message={
            expired
              ? `This link has expired. To accept with this account, add ${email} in Settings with a code sent to it.`
              : `Only add ${email} if it's your email. Anyone who can read it will be able to sign in to your account.`
          }
        />
      </>
    );
    actions = (
      <>
        {expired ? (
          <Button fullWidth onClick={() => router.push("/settings/account")}>
            Open Settings
          </Button>
        ) : (
          <Button
            fullWidth
            loading={busy === "add"}
            disabled={busy === "switch"}
            onClick={handleAdd}
          >
            {user.first_name ? `Add to ${user.first_name}'s account` : "Add to this account"}
          </Button>
        )}
        <Button
          variant="secondary"
          fullWidth
          loading={busy === "switch"}
          disabled={busy === "add"}
          onClick={handleSwitch}
        >
          Use a different account
        </Button>
      </>
    );
  }

  return (
    <div style={{ width: "100%" }}>
      <AuthHeading title={`Join ${tournament_name}`} />
      <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
        {body}
        {error && <p style={{ ...textStyle, color: "var(--color-danger)" }}>{error}</p>}
        <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>{actions}</div>
      </div>
    </div>
  );
}
