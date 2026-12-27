"use client";

import { Button } from "@/components/ui/Button";
import { IconGoogle } from "@/components/ui/Icons";

/** The Continue with Google button and the "or" divider below it, above the email form. */
export function GoogleSignInButton({
  onClick,
  loading,
  error,
}: {
  onClick: () => void;
  loading?: boolean;
  error?: string;
}) {
  return (
    <>
      <Button type="button" variant="secondary" fullWidth onClick={onClick} loading={loading}>
        <IconGoogle size={18} />
        Continue with Google
      </Button>
      {error && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "14px",
            color: "var(--color-danger)",
            margin: "12px 0 0",
          }}
        >
          {error}
        </p>
      )}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "12px",
          margin: "20px 0",
          color: "var(--color-text-tertiary)",
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
        }}
      >
        <span style={{ flex: 1, height: "1px", background: "var(--color-border)" }} />
        or
        <span style={{ flex: 1, height: "1px", background: "var(--color-border)" }} />
      </div>
    </>
  );
}
