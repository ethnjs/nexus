"use client";

import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";

/** Shown in place of a password-confirmed action to an account that has no password yet. */
export function SetPasswordFirstModal({ title, onClose }: { title: string; onClose: () => void }) {
  const router = useRouter();

  return (
    <Modal title={title} onClose={onClose} variant="danger">
      <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-text-secondary)",
          }}
        >
          Set a password in Security settings first.
        </p>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: "10px", marginTop: "6px" }}>
          <Button type="button" variant="secondary" onClick={onClose}>
            Close
          </Button>
          <Button type="button" variant="primary" onClick={() => router.push("/settings/security")}>
            Security settings
          </Button>
        </div>
      </div>
    </Modal>
  );
}
