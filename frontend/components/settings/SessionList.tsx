"use client";

import { useState } from "react";
import { SettingsRow } from "@/components/settings/SettingsRow";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { ApiError, type UserSession, usersApi } from "@/lib/api";
import { formatRelativeTime, parseUserAgent } from "@/lib/timeFormat";

export function SessionList({
  initialSessions,
  onChanged,
}: {
  /** null when they failed to load. */
  initialSessions: UserSession[] | null;
  /** Called after the other sessions are signed out. */
  onChanged: () => void;
}) {
  const [sessions, setSessions] = useState(initialSessions);
  const [loggingOut, setLoggingOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | undefined>(undefined);
  const [logoutSuccess, setLogoutSuccess] = useState(false);

  async function handleLogoutOthers() {
    setLoggingOut(true);
    setLogoutError(undefined);
    setLogoutSuccess(false);
    try {
      await usersApi.logoutOtherSessions();
      setLogoutSuccess(true);
      onChanged();
      setSessions(sessions?.filter((s) => s.is_current) ?? null);
    } catch (error: unknown) {
      setLogoutError(error instanceof ApiError ? error.message : "Something went wrong.");
    } finally {
      setLoggingOut(false);
    }
  }

  if (!sessions) {
    return (
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          color: "var(--color-text-tertiary)",
        }}
      >
        Failed to load sessions.
      </p>
    );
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
                Signs out every other session. This device stays logged in.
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
