"use client";

import { useEffect, useState } from "react";
import { SettingsRow } from "@/components/settings/SettingsRow";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { LoadingState } from "@/components/ui/LoadingState";
import { ApiError, type UserSession, usersApi } from "@/lib/api";
import { formatRelativeTime, parseUserAgent } from "@/lib/timeFormat";

export function SessionList() {
  const [sessions, setSessions] = useState<UserSession[] | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [loggingOut, setLoggingOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | undefined>(undefined);
  const [logoutSuccess, setLogoutSuccess] = useState(false);

  function load() {
    usersApi
      .listSessions()
      .then(setSessions)
      .catch(() => setLoadError("Failed to load sessions."));
  }

  // biome-ignore lint/correctness/useExhaustiveDependencies: runs once on mount; load is recreated each render
  useEffect(() => {
    load();
  }, []);

  async function handleLogoutOthers() {
    setLoggingOut(true);
    setLogoutError(undefined);
    setLogoutSuccess(false);
    try {
      await usersApi.logoutOtherSessions();
      setLogoutSuccess(true);
      load();
    } catch (error: unknown) {
      setLogoutError(error instanceof ApiError ? error.message : "Something went wrong.");
    } finally {
      setLoggingOut(false);
    }
  }

  if (loadError) {
    return (
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          color: "var(--color-text-tertiary)",
        }}
      >
        {loadError}
      </p>
    );
  }

  if (!sessions) {
    return <LoadingState context="section" />;
  }

  const otherCount = sessions.filter((s) => !s.is_current).length;

  return (
    <div>
      {sessions.map((s, i) => (
        <SettingsRow
          key={s.id}
          label={
            <span style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              {parseUserAgent(s.user_agent)}
              {s.is_current && (
                <span
                  style={{
                    fontSize: "10px",
                    fontWeight: 600,
                    lineHeight: "normal",
                    textTransform: "uppercase",
                    letterSpacing: "0.05em",
                    color: "var(--color-text-secondary)",
                    background: "var(--color-accent-subtle)",
                    padding: "2px 7px",
                    borderRadius: "var(--radius-sm)",
                  }}
                >
                  This device
                </span>
              )}
            </span>
          }
          helper={
            <span
              style={{
                display: "flex",
                flexWrap: "wrap",
                columnGap: "16px",
                fontFamily: "var(--font-mono)",
              }}
            >
              <span>{s.ip_address ?? "Unknown IP"}</span>
              <span>Active {formatRelativeTime(s.last_active_at)}</span>
            </span>
          }
          last={i === sessions.length - 1}
        />
      ))}

      {(otherCount > 0 || logoutSuccess || logoutError) && (
        <div style={{ paddingBottom: "20px" }}>
          {otherCount > 0 && (
            <div>
              <Button
                type="button"
                variant="secondary"
                onClick={handleLogoutOthers}
                loading={loggingOut}
              >
                Log out everywhere else
              </Button>
              <p
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "12px",
                  color: "var(--color-text-tertiary)",
                  marginTop: "8px",
                }}
              >
                Signs out every other session — this device stays logged in.
              </p>
            </div>
          )}

          {logoutSuccess && (
            <div style={{ marginTop: "12px" }}>
              <Banner variant="success" message="Logged out of all other sessions." />
            </div>
          )}
          {logoutError && (
            <div style={{ marginTop: "12px" }}>
              <Banner variant="error" message={logoutError} />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
