"use client";

import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Button } from "@/components/ui/Button";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { IconX } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { RichTextInput } from "@/components/ui/RichTextInput";
import {
  type AnnouncementAudience,
  type AnnouncementContent,
  ApiError,
  adminAnnouncementsApi,
} from "@/lib/api";
import { toPlainText } from "@/lib/markdown";
import { useAuth } from "@/lib/useAuth";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import { useExitAnimation } from "@/lib/useExitAnimation";
import { useStepUp } from "@/lib/useStepUp";
import { useToast } from "@/lib/useToast";
import styles from "./AnnouncementModal.module.css";

const MAX_BODY = 10_000;
const EMPTY = { subject: "", heading: "", body: "", buttonLabel: "", buttonUrl: "" };

type Draft = typeof EMPTY;
type Errors = Partial<Record<keyof Draft, string>>;

const textStyle = {
  margin: 0,
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
} as const;

function isWebAddress(url: string): boolean {
  return /^https?:\/\/[^\s/]+\S*$/i.test(url) && URL.canParse(url);
}

function isBlank(body: string): boolean {
  return !toPlainText(body, "rich").trim();
}

function validate(draft: Draft): Errors {
  const errors: Errors = {};
  const label = draft.buttonLabel.trim();
  const url = draft.buttonUrl.trim();
  if (!draft.subject.trim()) errors.subject = "Cannot be empty.";
  if (!draft.heading.trim()) errors.heading = "Cannot be empty.";
  if (isBlank(draft.body)) errors.body = "Cannot be empty.";
  else if (draft.body.trim().length > MAX_BODY)
    errors.body = `Shorten this to ${MAX_BODY.toLocaleString()} characters. Formatting and links count.`;
  if (url && !label) errors.buttonLabel = "Add a label, or clear the link.";
  if (label && !url) errors.buttonUrl = "Add a link, or clear the label.";
  else if (url && !isWebAddress(url))
    errors.buttonUrl = "Enter a full address that starts with https://.";
  return errors;
}

function toContent(draft: Draft): AnnouncementContent {
  return {
    subject: draft.subject.trim(),
    heading: draft.heading.trim(),
    body: draft.body.trim(),
    button_label: draft.buttonLabel.trim() || null,
    button_url: draft.buttonUrl.trim() || null,
  };
}

/** What the preview shows for a draft that can't be sent yet: stand-ins for empty fields, and no
 *  button until it has a label and a working link. */
function toPreview(draft: Draft): AnnouncementContent {
  const content = toContent(draft);
  const hasButton = !!content.button_label && isWebAddress(content.button_url ?? "");
  return {
    subject: content.subject || "Subject",
    heading: content.heading || "Heading",
    body: isBlank(content.body) ? "Your message" : content.body,
    button_label: hasButton ? content.button_label : null,
    button_url: hasButton ? content.button_url : null,
  };
}

function Section({ children }: { children: ReactNode }) {
  return (
    <div style={{ padding: "20px", display: "flex", flexDirection: "column", gap: "16px" }}>
      {children}
    </div>
  );
}

/** Writes an email to every active user, beside a preview of it, then tests or sends it. */
export function AnnouncementModal({
  onSent,
  onClose,
}: {
  onSent: () => void;
  onClose: () => void;
}) {
  const { user } = useAuth();
  const { show } = useToast();
  const { withStepUp, stepUpModal } = useStepUp();
  const exitRef = useExitAnimation<HTMLDivElement>();
  const mouseDownOnOverlay = useRef(false);

  const [draft, setDraft] = useState(EMPTY);
  const [errors, setErrors] = useState<Errors>({});
  // One for the whole draft, so a retry after a lost response can't email everyone twice.
  const [sendKey] = useState(() => crypto.randomUUID());
  const [audience, setAudience] = useState<AnnouncementAudience | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [busy, setBusy] = useState<"test" | "send" | null>(null);
  const [error, setError] = useState<string | null>(null);

  function edit(field: keyof Draft, value: string) {
    setDraft((current) => ({ ...current, [field]: value }));
    // A label and link are checked together, so changing either clears both.
    setErrors((current) => ({
      ...current,
      [field]: undefined,
      ...(field.startsWith("button") && { buttonLabel: undefined, buttonUrl: undefined }),
    }));
  }

  const dirty = Object.values(draft).some((value) => value.trim());
  const requestClose = useCallback(() => {
    if (dirty) setConfirmDiscard(true);
    else onClose();
  }, [dirty, onClose]);

  // stepUpModal only opens over the audience one.
  const childModalOpen = confirmDiscard || audience !== null;
  useEffect(() => {
    // A child modal or the link editor handles its own Escape.
    function handleKey(e: KeyboardEvent) {
      if (e.key === "Escape" && !childModalOpen && !e.defaultPrevented) requestClose();
    }
    document.addEventListener("keydown", handleKey);
    return () => document.removeEventListener("keydown", handleKey);
  }, [childModalOpen, requestClose]);

  /** Runs `action` if the draft can be sent, showing what's wrong with it otherwise. */
  async function submit(kind: "test" | "send", action: () => Promise<void>) {
    const found = validate(draft);
    setErrors(found);
    setError(null);
    if (Object.keys(found).length > 0) return;
    setBusy(kind);
    try {
      await action();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
    } finally {
      setBusy(null);
    }
  }

  const sendTest = () =>
    submit("test", async () => {
      await adminAnnouncementsApi.sendTest(toContent(draft));
      show(`Test sent to ${user?.email ?? "you"}`, "success");
    });

  const reviewSend = () =>
    submit("send", async () => setAudience(await adminAnnouncementsApi.audience()));

  return createPortal(
    <div
      ref={exitRef}
      className="modal-overlay"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 200,
        padding: "10px",
        background: "rgba(0,0,0,0.35)",
        display: "flex",
      }}
      // Both press and release on the overlay, so a text selection dragged out of a field
      // doesn't close it.
      onMouseDown={(e) => {
        mouseDownOnOverlay.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        if (mouseDownOnOverlay.current && e.target === e.currentTarget) requestClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="New announcement"
        className="modal-panel"
        style={{
          flex: 1,
          minWidth: 0,
          display: "flex",
          flexDirection: "column",
          overflow: "hidden",
          background: "var(--color-bg)",
          border: "1px solid var(--color-border)",
          borderRadius: "var(--radius-lg)",
          boxShadow: "var(--shadow-lg)",
        }}
      >
        <header
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "12px",
            padding: "12px 16px",
            borderBottom: "1px solid var(--color-border)",
            background: "var(--color-surface)",
          }}
        >
          <h2
            style={{
              margin: 0,
              fontFamily: "var(--font-serif)",
              fontSize: "20px",
              fontWeight: 400,
              color: "var(--color-text-primary)",
            }}
          >
            New announcement
          </h2>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            iconOnly
            title="Close"
            onClick={requestClose}
          >
            <IconX size={14} />
          </Button>
        </header>

        <div className={styles.panes}>
          <div className={styles.form}>
            <Section>
              <p style={textStyle}>This is emailed to every active user.</p>
              <Input
                label="Subject"
                font="sans"
                fullWidth
                maxLength={255}
                value={draft.subject}
                onChange={(e) => edit("subject", e.target.value)}
                error={errors.subject}
                autoFocus
              />
              <Input
                label="Heading"
                font="sans"
                fullWidth
                maxLength={255}
                value={draft.heading}
                onChange={(e) => edit("heading", e.target.value)}
                error={errors.heading}
              />
              <RichTextInput
                label="Message"
                variant="rich"
                fullWidth
                style={{ minHeight: "220px" }}
                value={draft.body}
                onChange={(value) => edit("body", value)}
                error={errors.body}
              />
              <Input
                label="Button label (optional)"
                font="sans"
                fullWidth
                maxLength={64}
                value={draft.buttonLabel}
                onChange={(e) => edit("buttonLabel", e.target.value)}
                error={errors.buttonLabel}
              />
              <Input
                label="Button link (optional)"
                type="url"
                fullWidth
                maxLength={2048}
                placeholder="https://"
                value={draft.buttonUrl}
                onChange={(e) => edit("buttonUrl", e.target.value)}
                error={errors.buttonUrl}
              />
            </Section>
          </div>
          <Preview draft={draft} />
        </div>

        <footer
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "flex-end",
            gap: "10px",
            padding: "12px 16px",
            borderTop: "1px solid var(--color-border)",
            background: "var(--color-surface)",
          }}
        >
          {error && (
            <p role="alert" style={{ ...textStyle, color: "var(--color-danger)", flex: 1 }}>
              {error}
            </p>
          )}
          <Button
            type="button"
            variant="secondary"
            loading={busy === "test"}
            disabled={busy !== null}
            onClick={sendTest}
          >
            Send test to me
          </Button>
          <Button
            type="button"
            loading={busy === "send"}
            disabled={busy !== null}
            onClick={reviewSend}
          >
            Send
          </Button>
        </footer>
      </div>

      {audience && (
        <ConfirmModal
          title="Send announcement"
          variant="primary"
          confirmLabel="Send"
          description={
            <>
              <strong>{draft.subject.trim()}</strong> will be emailed to{" "}
              {audience.recipient_count.toLocaleString()}{" "}
              {audience.recipient_count === 1 ? "person" : "people"}. NEXUS can send{" "}
              {audience.emails_left.toLocaleString()} more emails today. This can&rsquo;t be undone.
            </>
          }
          onConfirm={() =>
            withStepUp(() => adminAnnouncementsApi.send({ ...toContent(draft), send_key: sendKey }))
          }
          onConfirmed={() => {
            show("Announcement sent", "success");
            onSent();
            onClose();
          }}
          onClose={() => setAudience(null)}
        />
      )}
      {stepUpModal}
      {confirmDiscard && (
        <ConfirmModal
          title="Discard announcement"
          description="Discard this announcement? What you've written isn't saved."
          confirmLabel="Discard"
          onConfirm={async () => onClose()}
          onClose={() => setConfirmDiscard(false)}
        />
      )}
    </div>,
    document.body,
  );
}

function Preview({ draft }: { draft: Draft }) {
  // A string, so an edit that changes nothing in the preview doesn't reload it.
  const content = useDebouncedValue(JSON.stringify(toPreview(draft)), 400);
  const [html, setHtml] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    adminAnnouncementsApi
      .preview(JSON.parse(content))
      .then((preview) => {
        if (!current) return;
        // Its links open in a new tab, not in the frame.
        setHtml(preview.html.replace("<head>", '<head><base target="_blank">'));
        setFailed(false);
      })
      .catch(() => {
        if (current) setFailed(true);
      });
    return () => {
      current = false;
    };
  }, [content]);

  return (
    <section className={styles.preview} aria-label="Preview">
      <div
        style={{
          padding: "14px 20px",
          borderBottom: "1px solid var(--color-border)",
          background: "var(--color-surface)",
        }}
      >
        <p style={{ ...textStyle, fontSize: "12px", color: "var(--color-text-tertiary)" }}>
          Subject
        </p>
        <p
          style={{
            ...textStyle,
            fontSize: "14px",
            fontWeight: 600,
            overflowWrap: "anywhere",
            color: draft.subject.trim()
              ? "var(--color-text-primary)"
              : "var(--color-text-tertiary)",
          }}
        >
          {draft.subject.trim() || "No subject yet"}
        </p>
      </div>
      {failed && (
        <p style={{ ...textStyle, padding: "14px 20px 0", color: "var(--color-danger)" }}>
          Failed to update the preview.
        </p>
      )}
      {html !== null && (
        <iframe
          title="Email preview"
          className={styles.frame}
          sandbox="allow-popups allow-popups-to-escape-sandbox"
          srcDoc={html}
        />
      )}
    </section>
  );
}
