"use client";

import { useRouter } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { PasswordChecklist } from "@/components/auth/PasswordChecklist";
import { SessionList } from "@/components/settings/SessionList";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { IconDiscord } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { PageHeader } from "@/components/ui/PageHeader";
import { ApiError, authApi, type OAuthIdentity, usersApi } from "@/lib/api";
import {
  checkPassword,
  discordLinkErrorMessage,
  EMPTY_PASSWORD_CHECKS,
  type PasswordChecks,
  validatePassword,
} from "@/lib/auth";
import { DISCORD_VOLUNTEER_GUIDE_URL } from "@/lib/docs";
import { useAuth } from "@/lib/useAuth";
import { useOneTimeParams } from "@/lib/useOneTimeParams";
import { useStepUp } from "@/lib/useStepUp";

export default function SecuritySettingsPage() {
  const { user: currentUser, loading: authLoading } = useAuth();
  const router = useRouter();

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [checks, setChecks] = useState<PasswordChecks>(EMPTY_PASSWORD_CHECKS);

  const [errors, setErrors] = useState<Record<string, string | undefined>>({});
  const [submitting, setSubmitting] = useState(false);
  const [success, setSuccess] = useState(false);

  useEffect(() => {
    if (authLoading) return;
    if (!currentUser) router.replace("/");
  }, [authLoading, currentUser, router]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSuccess(false);
    setErrors({});

    if (!currentPassword) {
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
      await authApi.changePassword(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setChecks(EMPTY_PASSWORD_CHECKS);
      setSuccess(true);
    } catch (error: unknown) {
      if (error instanceof ApiError && error.status === 401) {
        setErrors((er) => ({ ...er, current_password: error.message }));
      } else if (error instanceof ApiError && error.status === 422) {
        setErrors((er) => ({ ...er, new_password: error.message }));
      } else {
        setErrors((er) => ({ ...er, form: "Something went wrong. Try again." }));
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div>
      <PageHeader heading="Security" />

      <SettingsSection title="Connected accounts">
        <Suspense>
          <ConnectedAccounts />
        </Suspense>
      </SettingsSection>

      <SettingsSection title="Password">
        <form onSubmit={handleSubmit}>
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
              <Banner variant="success" message="Your password has been changed." />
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
            Update password
          </Button>
        </form>
      </SettingsSection>

      <SettingsSection title="Sessions">
        <SessionList />
      </SettingsSection>
    </div>
  );
}

function ConnectedAccounts() {
  const query = useOneTimeParams("linked", "error");
  const [discord, setDiscord] = useState<OAuthIdentity | null>(null);
  const [loading, setLoading] = useState(true);
  const [unlinking, setUnlinking] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const { withStepUp, stepUpModal } = useStepUp();
  const [notice, setNotice] = useState<string | null>(
    query.linked === "discord" ? "Discord is connected." : null,
  );
  const [error, setError] = useState<string | null>(discordLinkErrorMessage(query.error));

  useEffect(() => {
    usersApi
      .identities()
      .then((rows) => setDiscord(rows.find((row) => row.provider === "discord") ?? null))
      .catch(() => setError("Couldn't load connected accounts."))
      .finally(() => setLoading(false));
  }, []);

  async function handleUnlink() {
    setUnlinking(true);
    setNotice(null);
    setError(null);
    try {
      await withStepUp(() => usersApi.unlinkDiscord());
      setDiscord(null);
      setNotice("Discord was disconnected.");
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
    } finally {
      setUnlinking(false);
    }
  }

  async function handleConnect() {
    setConnecting(true);
    setNotice(null);
    setError(null);
    try {
      const { url } = await withStepUp(() => authApi.startDiscordLink("/settings/security"));
      window.location.assign(url);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
      setConnecting(false);
    }
  }

  return (
    <>
      <SettingsRow
        label={
          <span style={{ display: "inline-flex", alignItems: "center", gap: "8px" }}>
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
        {loading ? null : discord ? (
          <Button variant="secondary" loading={unlinking} onClick={handleUnlink}>
            Disconnect
          </Button>
        ) : (
          <Button variant="secondary" loading={connecting} onClick={handleConnect}>
            Connect
          </Button>
        )}
      </SettingsRow>
      {(notice || error) && (
        <div style={{ marginBottom: "16px" }}>
          <Banner variant={error ? "error" : "success"} message={error ?? notice ?? ""} />
        </div>
      )}
      {stepUpModal}
    </>
  );
}
