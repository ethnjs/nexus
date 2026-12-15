"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { DeleteAccountModal } from "@/components/settings/DeleteAccountModal";
import { AvatarCircle } from "@/components/ui/AvatarCircle";
import { IconLogout, IconSettings, IconTrash, IconUser } from "@/components/ui/Icons";
import { useAuth } from "@/lib/useAuth";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

interface UserAvatarProps {
  /**
   * Replaces Profile and Settings, which useAuth redirects back to onboarding until it's
   * complete, with Delete account, which is otherwise only in Settings.
   */
  onboarding?: boolean;
}

export function UserAvatar({ onboarding = false }: UserAvatarProps) {
  const { user, logout } = useAuth();
  const { guard } = useUnsavedChanges();
  const [open, setOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", handleClick);
    return () => document.removeEventListener("mousedown", handleClick);
  }, []);

  if (!user) return null;

  const fullName =
    user.first_name && user.last_name ? `${user.first_name} ${user.last_name}` : null;

  return (
    <div ref={ref} style={{ position: "relative" }}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        style={{ border: "none", background: "transparent", padding: 0, cursor: "pointer" }}
      >
        <AvatarCircle user={user} size={32} />
      </button>

      {open && (
        <div
          style={{
            position: "absolute",
            top: "calc(100% + 8px)",
            right: 0,
            width: "220px",
            background: "var(--color-surface)",
            border: "1px solid var(--color-border)",
            borderRadius: "var(--radius-lg)",
            boxShadow: "var(--shadow-lg)",
            overflow: "hidden",
            zIndex: 100,
          }}
        >
          <div style={{ padding: "14px 16px", borderBottom: "1px solid var(--color-border)" }}>
            <div
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "14px",
                fontWeight: 600,
                color: "var(--color-text-primary)",
              }}
            >
              {fullName ?? user.email}
            </div>
            {/* Only when it isn't already standing in as the heading — an
                account part-way through onboarding has no name yet. */}
            {fullName && (
              <div
                style={{
                  fontFamily: "var(--font-mono)",
                  fontSize: "11px",
                  color: "var(--color-text-tertiary)",
                  marginTop: "3px",
                }}
              >
                {user.email}
              </div>
            )}
            <div style={{ marginTop: "8px" }}>
              <span
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "10px",
                  fontWeight: 600,
                  textTransform: "uppercase",
                  letterSpacing: "0.07em",
                  color: "var(--color-text-secondary)",
                  background: "var(--color-accent-subtle)",
                  padding: "2px 7px",
                  borderRadius: "var(--radius-sm)",
                }}
              >
                {user.role}
              </span>
            </div>
          </div>
          {!onboarding && (
            <>
              <Link
                href={`/profile/${user.id}`}
                onClick={() => setOpen(false)}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: "8px",
                  width: "100%",
                  padding: "11px 16px",
                  fontFamily: "var(--font-sans)",
                  fontSize: "13px",
                  fontWeight: 500,
                  color: "var(--color-text-primary)",
                  textDecoration: "none",
                  borderBottom: "1px solid var(--color-border)",
                }}
                onMouseEnter={(e) => {
                  e.currentTarget.style.background = "var(--color-bg)";
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.background = "transparent";
                }}
              >
                <IconUser size={16} />
                Profile
              </Link>
              <Link
                href="/settings/account"
                onClick={() => setOpen(false)}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: "8px",
                  width: "100%",
                  padding: "11px 16px",
                  fontFamily: "var(--font-sans)",
                  fontSize: "13px",
                  fontWeight: 500,
                  color: "var(--color-text-primary)",
                  textDecoration: "none",
                  borderBottom: "1px solid var(--color-border)",
                }}
                onMouseEnter={(e) => {
                  e.currentTarget.style.background = "var(--color-bg)";
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.background = "transparent";
                }}
              >
                <IconSettings size={16} />
                Settings
              </Link>
            </>
          )}
          <button
            type="button"
            onClick={() =>
              guard(() => {
                setOpen(false);
                logout();
              })
            }
            style={{
              display: "flex",
              alignItems: "center",
              gap: "8px",
              width: "100%",
              padding: "11px 16px",
              border: "none",
              background: "transparent",
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              fontWeight: 500,
              color: "var(--color-danger)",
              cursor: "pointer",
            }}
            onMouseEnter={(e) => {
              e.currentTarget.style.background = "var(--color-danger-subtle)";
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.background = "transparent";
            }}
          >
            <IconLogout />
            Sign out
          </button>
          {onboarding && (
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                setDeleting(true);
              }}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "8px",
                width: "100%",
                padding: "11px 16px",
                border: "none",
                borderTop: "1px solid var(--color-border)",
                background: "transparent",
                fontFamily: "var(--font-sans)",
                fontSize: "13px",
                fontWeight: 500,
                color: "var(--color-danger)",
                cursor: "pointer",
              }}
              onMouseEnter={(e) => {
                e.currentTarget.style.background = "var(--color-danger-subtle)";
              }}
              onMouseLeave={(e) => {
                e.currentTarget.style.background = "transparent";
              }}
            >
              <IconTrash size={16} />
              Delete account
            </button>
          )}
        </div>
      )}

      {deleting && <DeleteAccountModal onClose={() => setDeleting(false)} />}
    </div>
  );
}
