"use client";

import { useRouter } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import styles from "@/components/layout/CenteredCard.module.css";
import { Button } from "@/components/ui/Button";
import { IconCheckCircle, IconDiscord, IconXCircle } from "@/components/ui/Icons";
import { Spinner } from "@/components/ui/Spinner";
import { ApiError, authApi } from "@/lib/api";
import { discordLinkErrorMessage } from "@/lib/auth";
import { useAuth } from "@/lib/useAuth";
import { useOneTimeParams } from "@/lib/useOneTimeParams";
import { useStepUp } from "@/lib/useStepUp";

// Where the bot's link buttons point. Signed out: sign in and come back. Signed in: on to
// Discord (after a code if this session hasn't entered one lately), whose callback returns here
// with ?linked= or ?error=.
export default function ConnectDiscordPage() {
  return (
    <div className={styles.page}>
      <section className={styles.card}>
        <h1 className={styles.wordmark}>NEXUS</h1>
        <Suspense fallback={<Spinner size="lg" />}>
          <ConnectDiscordContent />
        </Suspense>
      </section>
    </div>
  );
}

function ConnectDiscordContent() {
  const { user, loading } = useAuth();
  const router = useRouter();
  const query = useOneTimeParams("linked", "error");
  const linked = query.linked === "discord";
  const callbackError = discordLinkErrorMessage(query.error);
  const [startError, setStartError] = useState<string | null>(null);
  const error = startError ?? callbackError;
  const { withStepUp, stepUpModal } = useStepUp();
  const started = useRef(false);

  function start() {
    withStepUp(() => authApi.startDiscordLink())
      .then(({ url }) => window.location.assign(url))
      .catch((err: unknown) =>
        setStartError(
          err instanceof ApiError
            ? err.message
            : "Something went wrong linking Discord. Try again.",
        ),
      );
  }

  // biome-ignore lint/correctness/useExhaustiveDependencies: start is recreated each render
  useEffect(() => {
    if (loading || linked || callbackError || started.current) return;
    if (!user) {
      router.replace(`/sign-in?redirect=${encodeURIComponent("/connect/discord")}`);
      return;
    }
    started.current = true;
    start();
  }, [loading, user, linked, callbackError, router]);

  if (!linked && !error)
    return (
      <>
        <Spinner size="lg" />
        {stepUpModal}
      </>
    );

  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "16px" }}>
      <IconDiscord size={32} />
      <p
        style={{
          display: "flex",
          alignItems: "center",
          gap: "6px",
          margin: 0,
          fontFamily: "var(--font-sans)",
          fontSize: "16px",
          color: "var(--color-text-primary)",
          textAlign: "center",
        }}
      >
        {linked ? (
          <>
            <IconCheckCircle style={{ color: "var(--color-success)" }} />
            Linked. Head back to Discord.
          </>
        ) : (
          <>
            <IconXCircle style={{ color: "var(--color-danger)" }} />
            {error}
          </>
        )}
      </p>
      {error && (
        <Button
          variant="secondary"
          onClick={() => {
            setStartError(null);
            start();
          }}
        >
          Try again
        </Button>
      )}
      {stepUpModal}
    </div>
  );
}
