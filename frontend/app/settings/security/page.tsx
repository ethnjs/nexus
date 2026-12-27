"use client";

import { useRouter } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { PasswordChecklist } from "@/components/auth/PasswordChecklist";
import { RecentActivity } from "@/components/settings/RecentActivity";
import { SessionList } from "@/components/settings/SessionList";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { IconDiscord, IconGoogle } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { PageHeader } from "@/components/ui/PageHeader";
import {
  ApiError,
  authApi,
  type MySecurityLogPage,
  type OAuthIdentity,
  type UserSession,
  usersApi,
} from "@/lib/api";
import {
  checkPassword,
  discordLinkErrorMessage,
  EMPTY_PASSWORD_CHECKS,
  googleAuthErrorMessage,
  type PasswordChecks,
  validatePassword,
} from "@/lib/auth";
import { DISCORD_VOLUNTEER_GUIDE_URL } from "@/lib/docs";
import { useAuth } from "@/lib/useAuth";
import { useOneTimeParams } from "@/lib/useOneTimeParams";
import { useStepUp } from "@/lib/useStepUp";

/** What the page's sections show; null for one that failed to load. */
interface SecurityData {
  identities: OAuthIdentity[] | null;
  sessions: UserSession[] | null;
  activity: MySecurityLogPage | null;
}

export default function SecuritySettingsPage() {
  const { user: currentUser, loading: authLoading, refreshUser } = useAuth();
  const { withStepUp, stepUpModal } = useStepUp();
  const router = useRouter();

  const [data, setData] = useState<SecurityData | null>(null);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [checks, setChecks] = useState<PasswordChecks>(EMPTY_PASSWORD_CHECKS);

  const [errors, setErrors] = useState<Record<string, string | undefined>>({});
  const [submitting, setSubmitting] = useState(false);
  const [success, setSuccess] = useState<string | null>(null);
  const hasPassword = currentUser?.has_password ?? true;

  useEffect(() => {
    if (authLoading) return;
    if (!currentUser) router.replace("/");
  }, [authLoading, currentUser, router]);

  useEffect(() => {
    Promise.all([
      usersApi.identities().catch(() => null),
      usersApi.listSessions().catch(() => null),
      usersApi.securityLog().catch(() => null),
    ]).then(([identities, sessions, activity]) => setData({ identities, sessions, activity }));
  }, []);

  /** Shows what was just done on this page in the recent activity. */
  function refreshActivity() {
    usersApi
      .securityLog()
      .then((activity) => setData((prev) => prev && { ...prev, activity }))
      .catch(() => {});
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSuccess(null);
    setErrors({});

    if (hasPassword && !currentPassword) {
      setErrors((er) => ({ ...er, current_password: "Cannot be empty." }));
      return;
    }

    const passwordErr = validatePassword(newPassword);
    if (passwordErr) {
      setErrors((er) => ({ ...er, new_password: passwordErr }));
      return;
    }
    if (newPassword !== confirmPassword) {
      setErrors((er) => ({ ...er, confirm_password: "Passwords don't match." }));
      return;
    }

    setSubmitting(true);
    try {
      if (hasPassword) {
        await authApi.changePassword(currentPassword, newPassword);
      } else {
        await withStepUp(() => authApi.setPassword(newPassword));
        await refreshUser();
      }
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setChecks(EMPTY_PASSWORD_CHECKS);
      refreshActivity();
      setSuccess(hasPassword ? "Your password has been changed." : "Your password has been set.");
    } catch (error: unknown) {
      if (hasPassword && error instanceof ApiError && error.status === 401) {
        setErrors((er) => ({ ...er, current_password: error.message }));
      } else if (error instanceof ApiError && error.status === 422) {
        setErrors((er) => ({ ...er, new_password: error.message }));
      } else {
        setErrors((er) => ({
          ...er,
          form: error instanceof ApiError ? error.message : "Something went wrong. Try again.",
        }));
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (authLoading || !currentUser || !data) {
    return <LoadingState />;
  }

  return (
    <div>
      <PageHeader heading="Security" />
      {stepUpModal}

      <SettingsSection title="Connected accounts">
        <Suspense>
          <ConnectedAccounts
            initialIdentities={data.identities}
            hasPassword={hasPassword}
            withStepUp={withStepUp}
            onChanged={refreshActivity}
          />
        </Suspense>
      </SettingsSection>

      <SettingsSection title="Password">
        <form onSubmit={handleSubmit}>
          {hasPassword && (
            <SettingsRow label="Current password">
              <Input
                fullWidth
                font="sans"
                type="password"
                value={currentPassword}
                onChange={(e) => {
                  setCurrentPassword(e.target.value);
                  setErrors((er) => ({ ...er, current_password: undefined }));
                }}
                autoComplete="current-password"
                error={errors.current_password}
              />
            </SettingsRow>
          )}
          <SettingsRow label="New password">
            <Input
              fullWidth
              font="sans"
              type="password"
              value={newPassword}
              onChange={(e) => {
                setNewPassword(e.target.value);
                setChecks(checkPassword(e.target.value, confirmPassword));
                setErrors((er) => ({ ...er, new_password: undefined }));
              }}
              autoComplete="new-password"
              error={errors.new_password}
            />
          </SettingsRow>
          <SettingsRow label="Confirm new password" last>
            <Input
              fullWidth
              font="sans"
              type="password"
              value={confirmPassword}
              onChange={(e) => {
                setConfirmPassword(e.target.value);
                setChecks(checkPassword(newPassword, e.target.value));
                setErrors((er) => ({ ...er, confirm_password: undefined }));
              }}
              autoComplete="new-password"
              error={errors.confirm_password}
            />
          </SettingsRow>

          {newPassword && (
            <div style={{ margin: "20px 0" }}>
              <PasswordChecklist checks={checks} />
            </div>
          )}

          {success && (
            <div style={{ marginBottom: "16px" }}>
              <Banner variant="success" message={success} />
            </div>
          )}
          {errors.form && (
            <div style={{ marginBottom: "16px" }}>
              <Banner variant="error" message={errors.form} />
            </div>
          )}

          <Button
            type="submit"
            variant="primary"
            loading={submitting}
            style={{ marginBottom: "20px" }}
          >
            {hasPassword ? "Update password" : "Set password"}
          </Button>
        </form>
      </SettingsSection>

      <SettingsSection title="Sessions">
        <SessionList initialSessions={data.sessions} onChanged={refreshActivity} />
      </SettingsSection>

      <SettingsSection title="Recent activity">
        <RecentActivity key={data.activity?.items[0]?.id} initialPage={data.activity} />
      </SettingsSection>
    </div>
  );
}

function ConnectedAccounts({
  initialIdentities,
  hasPassword,
  withStepUp,
  onChanged,
}: {
  /** null when they failed to load. */
  initialIdentities: OAuthIdentity[] | null;
  hasPassword: boolean;
  withStepUp: ReturnType<typeof useStepUp>["withStepUp"];
  /** Called after an account is disconnected. */
  onChanged: () => void;
}) {
  const query = useOneTimeParams("linked", "error");
  const loadFailed = initialIdentities === null;
  const [identities, setIdentities] = useState(initialIdentities ?? []);
  const [unlinking, setUnlinking] = useState<"google" | "discord" | null>(null);
  const [connecting, setConnecting] = useState<"google" | "discord" | null>(null);
  const [notice, setNotice] = useState<string | null>(
    query.linked === "discord"
      ? "Discord is connected."
      : query.linked === "google"
        ? "Google is connected."
        : null,
  );
  const [error, setError] = useState<string | null>(
    discordLinkErrorMessage(query.error) ??
      googleAuthErrorMessage(query.error) ??
      (loadFailed ? "Couldn't load connected accounts." : null),
  );
  const google = identities.find((row) => row.provider === "google");
  const discord = identities.find((row) => row.provider === "discord");

  async function handleUnlink(provider: "google" | "discord") {
    setUnlinking(provider);
    setNotice(null);
    setError(null);
    try {
      await withStepUp(() =>
        provider === "google" ? usersApi.unlinkGoogle() : usersApi.unlinkDiscord(),
      );
      onChanged();
      setIdentities((rows) => rows.filter((row) => row.provider !== provider));
      setNotice(`${provider === "google" ? "Google" : "Discord"} was disconnected.`);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
    } finally {
      setUnlinking(null);
    }
  }

  async function handleConnect(provider: "google" | "discord") {
    setConnecting(provider);
    setNotice(null);
    setError(null);
    try {
      const { url } = await withStepUp(() =>
        provider === "google"
          ? authApi.startGoogleLink()
          : authApi.startDiscordLink("/settings/security"),
      );
      window.location.assign(url);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setConnecting(null);
    }
  }

  return (
    <>
      <SettingsRow
        label={
          <span style={{ display: "flex", alignItems: "center", gap: "8px" }}>
            <IconGoogle />
            Google
          </span>
        }
        helper={
          google && !hasPassword
            ? "Set a password before disconnecting Google, or you won't be able to sign in."
            : (google?.email_at_provider ?? "Sign in with Google as well as your password.")
        }
        alignEnd
      >
        {loadFailed ? null : google ? (
          <Button
            variant="secondary"
            loading={unlinking === "google"}
            disabled={!hasPassword}
            onClick={() => handleUnlink("google")}
          >
            Disconnect
          </Button>
        ) : (
          <Button
            variant="secondary"
            loading={connecting === "google"}
            onClick={() => handleConnect("google")}
          >
            Connect
          </Button>
        )}
      </SettingsRow>
      <SettingsRow
        label={
          <span style={{ display: "flex", alignItems: "center", gap: "8px" }}>
            <IconDiscord />
            Discord
          </span>
        }
        helper={
          discord ? (
            `@${discord.username_at_provider ?? "unknown"}`
          ) : (
            <>
              Link Discord to get your roles and channels on tournament servers.{" "}
              <a
                href={DISCORD_VOLUNTEER_GUIDE_URL}
                target="_blank"
                rel="noopener noreferrer"
                style={{
                  color: "inherit",
                  textDecoration: "underline",
                  textUnderlineOffset: "2px",
                }}
              >
                Read the Discord guide
              </a>
            </>
          )
        }
        alignEnd
        last
      >
        {loadFailed ? null : discord ? (
          <Button
            variant="secondary"
            loading={unlinking === "discord"}
            onClick={() => handleUnlink("discord")}
          >
            Disconnect
          </Button>
        ) : (
          <Button
            variant="secondary"
            loading={connecting === "discord"}
            onClick={() => handleConnect("discord")}
          >
            Connect
          </Button>
        )}
      </SettingsRow>
      {(notice || error) && (
        <div style={{ marginBottom: "16px" }}>
          <Banner variant={error ? "error" : "success"} message={error ?? notice ?? ""} />
        </div>
      )}
    </>
  );
}
