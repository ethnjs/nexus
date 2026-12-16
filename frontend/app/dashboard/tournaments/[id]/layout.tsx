"use client";

import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, use, useEffect, useState } from "react";
import { LayoutPanelSlot } from "@/components/layout/LayoutPanelSlot";
import styles from "@/components/layout/Shell.module.css";
import { Topbar } from "@/components/layout/Topbar";
import { BoardDndProvider } from "@/components/tournament/assignments/BoardDnd";
import { AcceptInvitationModal } from "@/components/tournament/members/AcceptInvitationModal";
import { AgeDisclosureModal } from "@/components/tournament/members/AgeDisclosureModal";
import { TournamentSidebar } from "@/components/tournament/TournamentSidebar";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconWarning } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { Spinner } from "@/components/ui/Spinner";
import { ApiError, tournamentsApi } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { HeaderCollapseProvider } from "@/lib/useHeaderCollapse";
import { LayoutPanelProvider } from "@/lib/useLayoutPanel";
import { MyMembershipProvider, useMyMembership } from "@/lib/useMyMembership";
import { NavDrawerProvider } from "@/lib/useNavDrawer";
import { PageCrumbProvider } from "@/lib/usePageCrumb";
import { TournamentProvider, useTournament } from "@/lib/useTournament";
import { UnsavedChangesProvider } from "@/lib/useUnsavedChanges";

function TournamentNotFound() {
  const router = useRouter();
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        height: "100vh",
        gap: "12px",
        textAlign: "center",
        background: "var(--color-bg)",
      }}
    >
      <div style={{ color: "var(--color-text-tertiary)" }}>
        <IconWarning size={28} />
      </div>
      <p
        style={{
          fontFamily: "var(--font-serif)",
          fontSize: "20px",
          color: "var(--color-text-primary)",
        }}
      >
        Tournament not found
      </p>
      <p
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          color: "var(--color-text-secondary)",
          maxWidth: "300px",
        }}
      >
        It may have been deleted, or you may not have access to it.
      </p>
      <div style={{ marginTop: "4px" }}>
        <Button variant="secondary" onClick={() => router.push("/dashboard")}>
          Back to dashboard
        </Button>
      </div>
    </div>
  );
}

function TournamentShell({
  tournamentId,
  children,
}: {
  tournamentId: string;
  children: ReactNode;
}) {
  const [notFound, setNotFound] = useState(false);
  const [failedId, setFailedId] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const { selectedTournament, setSelectedTournament } = useTournament();
  const { membership, setMembership, reload: reloadMembership } = useMyMembership();
  const { user } = useAuth();
  // The terms come first: answering these shares the user's details with the tournament.
  const termsAccepted = !!user && !user.needs_terms_acceptance;
  const pathname = usePathname();
  const router = useRouter();
  // Sidebar is locked open (not just hover-expanded) on settings routes —
  // reserve its full width there instead of letting it overlay content. The
  // mobile override (the drawer reserves nothing) is in Shell.module.css.
  const onSettingsRoute = pathname.startsWith(`/dashboard/tournaments/${tournamentId}/settings`);

  useEffect(() => {
    // Switching tournaments quickly can land an older response last; drop it.
    let current = true;
    tournamentsApi
      .get(Number(tournamentId))
      .then((t) => current && setSelectedTournament(t))
      .catch((err) => {
        if (!current) return;
        // 422 is a malformed id, which can't name a tournament either.
        if (err instanceof ApiError && (err.status === 404 || err.status === 422)) {
          setNotFound(true);
        } else {
          console.error(err);
          setFailedId(tournamentId);
        }
      });
    return () => {
      current = false;
    };
  }, [tournamentId, setSelectedTournament, attempt]);

  // The backend exempts anyone holding a tournament permission, so staff never land here.
  const needsOnboarding = !!membership?.needs_onboarding;
  useEffect(() => {
    if (needsOnboarding) router.replace(`/tournaments/${tournamentId}/onboarding`);
  }, [needsOnboarding, router, tournamentId]);

  if (notFound) {
    return <TournamentNotFound />;
  }

  if (needsOnboarding) {
    return (
      <div
        style={{
          display: "flex",
          justifyContent: "center",
          padding: "80px 0",
          minHeight: "100dvh",
          background: "var(--color-bg)",
        }}
      >
        <Spinner size="lg" />
      </div>
    );
  }

  return (
    <div className={styles.shell}>
      <TournamentSidebar tournamentId={tournamentId} />
      <div className={onSettingsRoute ? `${styles.column} ${styles.columnWide}` : styles.column}>
        {/* The rail carries the wordmark on desktop, but it's an off-canvas
            drawer on mobile — so the bar takes over there, and the tournament
            switcher moves into the drawer for want of room. */}
        <Topbar
          showWordmark="mobile-only"
          showDropdown
          tournamentId={tournamentId}
          showAvatar
          showNavToggle
        />
        {/* Pages wait for the tournament: shift times read and write in its timezone. */}
        <main className={styles.main}>
          {selectedTournament?.id === Number(tournamentId) ? (
            children
          ) : failedId === tournamentId ? (
            <EmptyState
              icon={<IconWarning size={28} />}
              title="Couldn't load this tournament"
              description="Check your connection and try again."
              action={
                <Button
                  variant="secondary"
                  onClick={() => {
                    setFailedId(null);
                    setAttempt((n) => n + 1);
                    // It failed alongside the tournament and would read as no access.
                    reloadMembership();
                  }}
                >
                  Try again
                </Button>
              }
            />
          ) : (
            <LoadingState />
          )}
        </main>
      </div>
      <LayoutPanelSlot />

      {termsAccepted && membership?.needs_acceptance && (
        <AcceptInvitationModal
          tournamentId={Number(tournamentId)}
          tournament={selectedTournament}
          onResolved={setMembership}
        />
      )}
      {termsAccepted && membership?.needs_age_consent && (
        <AgeDisclosureModal
          tournamentId={Number(tournamentId)}
          tournament={selectedTournament}
          onResolved={setMembership}
        />
      )}
    </div>
  );
}

export default function TournamentLayout({
  children,
  params,
}: {
  children: ReactNode;
  params: Promise<{ id: string }>;
}) {
  const { id: tournamentId } = use(params);

  return (
    <TournamentProvider>
      <MyMembershipProvider tournamentId={tournamentId}>
        {/* Above the shell so Sidebar/Topbar can read the dirty flag a nested
            page (e.g. the roles editor) registers. */}
        <UnsavedChangesProvider>
          {/* Above the shell for the same reason as the panel provider: a
              page lends its title to the Topbar, which is <main>'s sibling
              and so out of reach by nesting. */}
          <PageCrumbProvider>
            {/* One fold state for every page of the tournament (see useHeaderCollapse). */}
            <HeaderCollapseProvider tournamentId={Number(tournamentId)}>
              <LayoutPanelProvider>
                {/* Above the shell so the assignments board's drag context
                reaches both <main> and the panel slot — its member belt is
                rendered into the latter, a sibling of <main> rather than a
                descendant of it. Inert on every other tab. */}
                <BoardDndProvider>
                  {/* Above the shell so the Topbar's drawer toggle and the rail
                  it opens share one state — they're siblings inside it. */}
                  <NavDrawerProvider>
                    <TournamentShell tournamentId={tournamentId}>{children}</TournamentShell>
                  </NavDrawerProvider>
                </BoardDndProvider>
              </LayoutPanelProvider>
            </HeaderCollapseProvider>
          </PageCrumbProvider>
        </UnsavedChangesProvider>
      </MyMembershipProvider>
    </TournamentProvider>
  );
}
