"use client";

import { startTransition, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { DockedPanel } from "@/components/layout/DockedPanel";
import { ProfileHeader } from "@/components/profile/sections/ProfileHeader";
import { InvitedBadge } from "@/components/tournament/members/InvitedBadge";
import { MEMBER_PANEL_WIDTH } from "@/components/tournament/members/MemberPanel";
import { MemberPanelConfigModal } from "@/components/tournament/members/MemberPanelConfigModal";
import { MemberSections } from "@/components/tournament/members/sections/MemberSections";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { IconEye } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import {
  type DisplayConfigSection,
  displayConfigApi,
  type MembershipFull,
  type Role,
  rolesApi,
  type Tournament,
  type TournamentShift,
  type TournamentTrack,
  tournamentShiftsApi,
  tournamentsApi,
  tournamentTracksApi,
} from "@/lib/api";
import { MEMBERS_PANEL } from "@/lib/displayConfigSurfaces";
import { useIsClient } from "@/lib/useIsClient";
import { TournamentProvider, useTournament } from "@/lib/useTournament";

/** The layout slot's slide, so the preview opens and closes like the members panel. */
export const PREVIEW_SLIDE = "220ms ease";

/** Gives the member sections the tournament context they read, which the form builder's
 *  route doesn't provide. */
function SelectTournament({ tournament }: { tournament: Tournament | null }) {
  const { setSelectedTournament } = useTournament();
  useEffect(() => setSelectedTournament(tournament), [tournament, setSelectedTournament]);
  return null;
}

/** A dry run's member, drawn as the members panel would show them after the import, at the
 *  right edge over the Run import modal's backdrop. Nothing in it can be edited. */
export function ImportPreviewPanel({
  tournamentId,
  open,
  preview,
  error,
  onClose,
  onClosed,
  onConfigSaved,
  onPrev,
  onNext,
  hasPrev,
  hasNext,
}: {
  tournamentId: number;
  /** false slides the panel out; `onClosed` fires once it's gone. */
  open: boolean;
  /** null while the person's dry run is still loading. */
  preview: MembershipFull | null;
  error?: string;
  onClose: () => void;
  onClosed: () => void;
  /** The panel's display config changed. Previews are filtered by it server-side, so they
   *  need reading again. */
  onConfigSaved: () => void;
  onPrev: () => void;
  onNext: () => void;
  hasPrev: boolean;
  hasNext: boolean;
}) {
  const mounted = useIsClient();
  // Flips a frame after mount, so there's a painted off-screen position to slide from.
  const [armed, setArmed] = useState(false);
  const [shifts, setShifts] = useState<TournamentShift[]>([]);
  const [tracks, setTracks] = useState<TournamentTrack[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [tournament, setTournament] = useState<Tournament | null>(null);
  const [sectionConfig, setSectionConfig] = useState<DisplayConfigSection[] | null>(null);
  const [hiddenItems, setHiddenItems] = useState<string[]>([]);
  const [showConfig, setShowConfig] = useState(false);
  const [configVersion, setConfigVersion] = useState(0);

  useEffect(() => {
    let raf2 = 0;
    const raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(() => setArmed(true));
    });
    return () => {
      cancelAnimationFrame(raf1);
      cancelAnimationFrame(raf2);
    };
  }, []);

  useEffect(() => {
    tournamentShiftsApi
      .list(tournamentId)
      .then((data) => startTransition(() => setShifts(data)))
      .catch(() => {});
    tournamentTracksApi
      .list(tournamentId, { public: true })
      .then((data) => startTransition(() => setTracks(data)))
      .catch(() => {});
    rolesApi
      .list(tournamentId)
      .then((data) => startTransition(() => setRoles(data)))
      .catch(() => {});
    tournamentsApi
      .get(tournamentId)
      .then((data) => startTransition(() => setTournament(data)))
      .catch(() => {});
  }, [tournamentId]);

  useEffect(() => {
    displayConfigApi
      .get(tournamentId)
      .then((config) =>
        startTransition(() => {
          setSectionConfig(config?.[MEMBERS_PANEL]?.sections ?? null);
          setHiddenItems(config?.[MEMBERS_PANEL]?.hidden ?? []);
        }),
      )
      .catch(() => {});
  }, [tournamentId, configVersion]);

  const hiddenTrackIds = new Set(
    hiddenItems
      .filter((item) => item.startsWith("assignment_track:"))
      .map((item) => Number(item.slice("assignment_track:".length)))
      .filter((id) => Number.isInteger(id)),
  );

  if (!mounted) return null;

  const slidIn = open && armed;

  return createPortal(
    // The modal-overlay class makes this the topmost overlay, so Escape closes the panel and
    // leaves the Run import modal (and its dry run) open. A modal opened from the panel mounts
    // later at the same z-index, so it still lands on top.
    <div
      className="modal-overlay"
      data-modal-id="import-preview"
      style={{
        position: "fixed",
        top: 0,
        right: 0,
        bottom: 0,
        zIndex: 200,
        // "none" once in, since a transform would trap the sections' fixed popovers.
        transform: slidIn ? "none" : "translateX(100%)",
        transition: `transform ${PREVIEW_SLIDE}`,
      }}
      onTransitionEnd={(e) => {
        if (e.target === e.currentTarget && !open) onClosed();
      }}
    >
      <TournamentProvider>
        <SelectTournament tournament={tournament} />
        <DockedPanel
          onClose={onClose}
          width={MEMBER_PANEL_WIDTH}
          onPrev={onPrev}
          onNext={onNext}
          prevDisabled={!hasPrev}
          nextDisabled={!hasNext}
          headerActions={
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title="Configure panel"
              onClick={() => setShowConfig(true)}
            >
              <IconEye size={14} />
            </Button>
          }
        >
          <div
            style={{ padding: "20px 28px", display: "flex", flexDirection: "column", gap: "20px" }}
          >
            <Banner variant="info" message="Preview from the dry run. Nothing has been imported." />
            {error ? (
              <Banner variant="error" message={error} />
            ) : !preview ? (
              <LoadingState />
            ) : (
              <>
                <ProfileHeader
                  user={preview.user}
                  badges={preview.is_invited ? <InvitedBadge /> : undefined}
                />
                <MemberSections
                  tournamentId={tournamentId}
                  membership={preview}
                  sectionConfig={sectionConfig}
                  shifts={shifts}
                  tracks={tracks}
                  hiddenTrackIds={hiddenTrackIds}
                  membershipId={preview.id}
                  allRoles={roles}
                  canTouchRole={() => false}
                  canGrantRole={() => false}
                  rolesLocked
                  collectIsOver18={tournament?.collect_is_over_18 ?? false}
                  collectIsOver21={tournament?.collect_is_over_21 ?? false}
                  onRolesUpdated={() => {}}
                />
              </>
            )}
          </div>
        </DockedPanel>
        {showConfig && (
          <MemberPanelConfigModal
            tournamentId={tournamentId}
            onSaved={() => {
              setConfigVersion((v) => v + 1);
              onConfigSaved();
            }}
            onClose={() => setShowConfig(false)}
          />
        )}
      </TournamentProvider>
    </div>,
    document.body,
  );
}
