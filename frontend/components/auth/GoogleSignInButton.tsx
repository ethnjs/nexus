"use client";

import { Button } from "@/components/ui/Button";
import { IconGoogle } from "@/components/ui/Icons";

/** The Continue with Google button and the "or" divider below it, above the email form. */
export function GoogleSignInButton({ href }: { href: string }) {
  return (
    <>
      <Button
        type="button"
        variant="secondary"
        fullWidth
        onClick={() => window.location.assign(href)}
      >
        <IconGoogle size={18} />
        Continue with Google
      </Button>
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
