import { ConfirmModal } from "@/components/ui/ConfirmModal";
import type { EmailSuppression } from "@/lib/api";
import { useActionToast } from "@/lib/useActionToast";

/** Confirms sending to an address again after it bounced or reported spam. */
export function AllowEmailModal({
  email,
  reason,
  onAllow,
  onClose,
}: {
  email: string;
  reason: EmailSuppression["reason"] | undefined;
  onAllow: () => Promise<void>;
  onClose: () => void;
}) {
  const run = useActionToast();
  return (
    <ConfirmModal
      title="Allow email again"
      variant="primary"
      confirmLabel="Allow email"
      description={
        reason === "complaint" ? (
          <>
            This address marked a NEXUS email as spam, so it only gets email about account security.
            Only allow it again if <strong>{email}</strong> wants email from NEXUS. If it&apos;s
            reported as spam again, it&apos;s blocked again.
          </>
        ) : (
          <>
            Email to this address bounced, so NEXUS stopped sending to it. Only allow it again once{" "}
            <strong>{email}</strong> is confirmed to work. If it bounces again, it&apos;s blocked
            again.
          </>
        )
      }
      onConfirm={() => run(`Email allowed for ${email}`, onAllow)}
      onClose={onClose}
    />
  );
}
