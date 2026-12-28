"use client";

import { startTransition, useEffect, useState } from "react";
import { DockedPanel } from "@/components/layout/DockedPanel";
import { ProfileHeader } from "@/components/profile/sections/ProfileHeader";
import { InviteMembersModal } from "@/components/tournament/members/InviteMembersModal";
import {
  MemberDetailsForm,
  type PersonDraft,
  type PersonErrors,
  personDraft,
  personDraftErrors,
  personErrorsFrom,
  personWrite,
} from "@/components/tournament/members/MemberDetailsForm";
import { MemberPanelConfigModal } from "@/components/tournament/members/MemberPanelConfigModal";
import { memberStatusBadges } from "@/components/tournament/members/MemberStatusBadges";
import { OtherEmails } from "@/components/tournament/members/OtherEmails";
import { MemberSections } from "@/components/tournament/members/sections/MemberSections";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { FloatingSaveBar } from "@/components/ui/FloatingSaveBar";
import {
  IconEdit,
  IconExpand,
  IconEye,
  IconGuest,
  IconMail,
  IconTrash,
} from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { Switch } from "@/components/ui/Switch";
import {
  ApiError,
  type DisplayConfigSection,
  displayConfigApi,
  type MembershipFull,
  type MembershipUpdated,
  membersApi,
  type Role,
  type TournamentShift,
  type TournamentTrack,
  tournamentShiftsApi,
  tournamentTracksApi,
} from "@/lib/api";
import { MEMBERS_PANEL } from "@/lib/displayConfigSurfaces";
import { useMemberRoleLock } from "@/lib/roles/useMemberRoleLock";
import { ARCHIVED_REASON } from "@/lib/useArchiveLock";
import { useEmailUsage } from "@/lib/useEmailUsage";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";

// Exported so the caller registering this panel in the layout slot reserves
// exactly the width the panel itself renders at.
export const MEMBER_PANEL_WIDTH = 700;

interface MemberPanelProps {
  tournamentId: number;
  membershipId: number;
  allRoles: Role[];
  /** The tournament's shifts and tracks, when the caller already holds them —
   *  given, the panel skips fetching its own. */
  shifts?: TournamentShift[];
  tracks?: TournamentTrack[];
  canTouchRole: (role: Role) => boolean;
  canGrantRole: (role: Role) => boolean;
  canEditMember: (target: MembershipFull) => boolean;
  /** Tournament's age-disclosure toggles — the Age field is dropped entirely when neither is on, since there's nothing to show for any member. */
  collectIsOver18: boolean;
  collectIsOver21: boolean;
  /** Archived tournaments hide the Remove control entirely rather than showing it disabled — same rule the table row follows. */
  isArchived?: boolean;
  /** This panel is showing the current user's own membership — removal redirects to the General Settings leave flow. */
  isSelf?: boolean;
  /** Opens the caller's remove-member confirmation. Omit to hide the control (e.g. a surface with no removal flow). */
  onRemove?: (membership: MembershipFull) => void;
  onSelfRemove?: (membership: MembershipFull) => void;
  onClose: () => void;
  /** Bubbles role changes up so the caller's list stays in sync. */
  onUpdated?: (updated: MembershipFull) => void;
  /** Fires after the assignments section writes, so a board beside this panel can re-read. */
  onAssignmentsChanged?: () => void;
  /** Bumped by the caller after it writes this member's assignments elsewhere — re-reads the member. */
  assignmentsVersion?: number;
  /** Prev/next through the table's current filtered/sorted order — omit both to hide the controls (e.g. while this panel is showing one member of a multi-select). */
  onPrev?: () => void;
  onNext?: () => void;
  hasPrev?: boolean;
  hasNext?: boolean;
}

// Read-only member detail panel — reuses the same profile section
// components as /profile/[id] (header, education, experience, logistics),
// plus the tournament-specific membership info those don't cover
// (status, join method, roles). Meant to be dropped into any tournament
// page that lists members (roster, event rosters, etc.) behind an
// "expand" action.
export function MemberPanel({
  tournamentId,
  membershipId,
  allRoles,
  shifts: shiftsProp,
  tracks: tracksProp,
  canTouchRole,
  canGrantRole,
  canEditMember,
  collectIsOver18,
  collectIsOver21,
  onClose,
  onUpdated,
  onAssignmentsChanged,
  assignmentsVersion,
  isArchived,
  isSelf,
  onRemove,
  onSelfRemove,
  onPrev,
  onNext,
  hasPrev,
  hasNext,
}: MemberPanelProps) {
  // Read here rather than taken as a prop: every caller already builds its
  // canEditMember from this same hook, so the reason would be the same value
  // passed down a second time.
  const { memberLockReason } = useMemberRoleLock();
  const [full, setFull] = useState<MembershipFull | null>(null);
  // Sets the availability timeline's window — without it the bar can only
  // show gaps between the member's own shifts, never hours they declined.
  const [fetchedShifts, setShifts] = useState<TournamentShift[]>([]);
  const shifts = shiftsProp ?? fetchedShifts;
  // The assignments section draws one timeline per competition day, so it
  // needs the tracks themselves — a shift names its track by id only.
  const [fetchedTracks, setTracks] = useState<TournamentTrack[]>([]);
  const tracks = tracksProp ?? fetchedTracks;
  // Which tracks this viewer turned off, read from the same surface config
  // the section list comes from.
  const [hiddenItems, setHiddenItems] = useState<string[]>([]);
  // Section order, per-section visibility, and the TD's custom sections.
  const [sectionConfig, setSectionConfig] = useState<DisplayConfigSection[] | null>(null);
  const [showSectionsModal, setShowSectionsModal] = useState(false);
  // Bumped when the display config is saved. Refetching the *membership* is
  // the point, not just the section list: hidden items are stripped
  // server-side (see apply_display_config), so a track turned back on in the
  // modal isn't in the payload this panel is already holding.
  const [reloadKey, setReloadKey] = useState(0);
  // Bumped after this panel's own assignment writes — re-reads only the member.
  const [memberVersion, setMemberVersion] = useState(0);
  // Bumped when the browser tab regains focus, so collaborators' edits show up.
  const [focusVersion, setFocusVersion] = useState(0);
  useRefetchOnFocus(() => setFocusVersion((v) => v + 1));
  const [error, setError] = useState<string | null>(null);
  // Editing what's entered for a guest or pending member, and switching between the two.
  const [draft, setDraft] = useState<PersonDraft | null>(null);
  const [switching, setSwitching] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string>();
  const [fieldErrors, setFieldErrors] = useState<PersonErrors>({});

  // These usually resolve inside the ~220ms the panel spends sliding open,
  // and the commit they trigger swaps a spinner for the full section stack
  // (availability timeline, experience tables, logistics). As an urgent update
  // that render blocks the frame and visibly stutters the slide; marked as a
  // transition, React can slice it across frames and let the animation win.
  useEffect(() => {
    // Superseded responses are dropped: back-to-back writes each trigger a
    // re-read, and an older one landing last would show stale assignments.
    let current = true;
    membersApi
      .get(tournamentId, membershipId, MEMBERS_PANEL)
      .then((data) => {
        if (current) startTransition(() => setFull(data));
      })
      .catch((e) => {
        if (current) setError(e instanceof ApiError ? e.message : "Failed to load member.");
      });
    return () => {
      current = false;
    };
  }, [tournamentId, membershipId, reloadKey, memberVersion, assignmentsVersion, focusVersion]);

  // Keyed on whether the caller supplies them, not on the arrays, so a prop
  // update doesn't re-run the config fetch beside them.
  const ownShifts = shiftsProp === undefined;
  const ownTracks = tracksProp === undefined;
  useEffect(() => {
    if (ownShifts)
      tournamentShiftsApi
        .list(tournamentId)
        .then((data) => startTransition(() => setShifts(data)))
        .catch(() => {});
    if (ownTracks)
      tournamentTracksApi
        .list(tournamentId, { public: true })
        .then((data) => startTransition(() => setTracks(data)))
        .catch(() => {});
    displayConfigApi
      .get(tournamentId)
      .then((config) =>
        startTransition(() => {
          setSectionConfig(config?.[MEMBERS_PANEL]?.sections ?? null);
          setHiddenItems(config?.[MEMBERS_PANEL]?.hidden ?? []);
        }),
      )
      .catch(() => {});
  }, [tournamentId, membershipId, reloadKey, ownShifts, ownTracks]);

  // The Assignments section's own key for a hidden track, apart from the
  // Membership section's "track:3", which hides only that track's status.
  const hiddenTrackIds = new Set(
    hiddenItems
      .filter((item) => item.startsWith("assignment_track:"))
      .map((item) => Number(item.slice("assignment_track:".length)))
      .filter((id) => Number.isInteger(id)),
  );

  const manageable = !!full && !isArchived && canEditMember(full);
  // Only a guest's details are staff's to edit; an invited member's came with their invitation.
  const editable = manageable && !!full?.is_guest;
  const [confirmingGuest, setConfirmingGuest] = useState(false);
  const [inviting, setInviting] = useState(false);
  const { usage } = useEmailUsage(editable ? tournamentId : null);
  const canEmail = usage?.is_verified !== false;
  // From a save that invited a guest.
  const [inviteResult, setInviteResult] = useState<MembershipUpdated["invite_result"]>(null);

  function startEditing() {
    if (!full) return;
    setDraft(personDraft(full.user));
    setSwitching(false);
    setInviteResult(null);
    setSaveError(undefined);
    setFieldErrors({});
  }

  async function saveDetails() {
    if (!full || !draft) return;
    setSaveError(undefined);
    const problems = personDraftErrors(draft);
    if (switching && !draft.email?.trim())
      problems.email = "Add an email to ask them to make an account.";
    setFieldErrors(problems);
    if (Object.keys(problems).length > 0) return;
    setSaving(true);
    try {
      const updated = await membersApi.update(tournamentId, membershipId, {
        person: personWrite(draft),
        ...(switching && { is_guest: false }),
      });
      onUpdated?.(updated);
      setInviteResult(updated.invite_result);
      setDraft(null);
      setMemberVersion((v) => v + 1);
    } catch (err) {
      const { errors, message } = personErrorsFrom(err);
      setFieldErrors(errors);
      setSaveError(message);
    } finally {
      setSaving(false);
    }
  }

  // Inviting someone who declined makes them pending, which the caller's list shows too.
  function reloadAfterInvite() {
    setInviteResult(null);
    membersApi
      .get(tournamentId, membershipId, MEMBERS_PANEL)
      .then((updated) => {
        setFull(updated);
        onUpdated?.(updated);
      })
      .catch(() => {});
  }

  function handleRolesUpdated(updated: MembershipFull) {
    setFull((f) => (f ? { ...f, roles: updated.roles } : f));
    onUpdated?.(updated);
  }

  return (
    <DockedPanel
      onClose={onClose}
      width={MEMBER_PANEL_WIDTH}
      onPrev={onPrev}
      onNext={onNext}
      prevDisabled={!hasPrev}
      nextDisabled={!hasNext}
      footer={
        draft && (
          <FloatingSaveBar
            visible
            saving={saving}
            error={saveError}
            onSave={saveDetails}
            onCancel={() => setDraft(null)}
          />
        )
      }
      headerActions={
        <>
          {manageable && !draft && (full.is_pending || full.is_declined) && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title="Email invite again"
              onClick={() => setInviting(true)}
            >
              <IconMail size={14} />
            </Button>
          )}
          {manageable && full.is_pending && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title="Make guest"
              onClick={() => setConfirmingGuest(true)}
            >
              <IconGuest size={14} />
            </Button>
          )}
          {editable && !draft && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title="Edit details"
              onClick={startEditing}
            >
              <IconEdit size={14} />
            </Button>
          )}
          {/* The table's Actions column collapses while this panel is open, so
              Remove lives here instead. Same gate the row used: archived or
              outranked/owner locks it, and your own row redirects to the leave
              flow. Waits for `full` — the lock can't be judged without the
              member it applies to. */}
          {full && (onRemove || onSelfRemove) && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              title={
                isArchived
                  ? ARCHIVED_REASON
                  : isSelf
                    ? "Leave tournament"
                    : !canEditMember(full)
                      ? "You can't remove this member."
                      : "Remove member"
              }
              disabled={isArchived || (!isSelf && !canEditMember(full))}
              onClick={() => (isSelf ? onSelfRemove?.(full) : onRemove?.(full))}
            >
              <IconTrash size={14} style={{ color: "var(--color-danger)" }} />
            </Button>
          )}
          {/* The panel is the configurable, skimmable view; the page is the
              whole record with nothing hidden. */}
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            title="Open full page"
            onClick={() =>
              window.open(
                `/dashboard/tournaments/${tournamentId}/members/${membershipId}`,
                "_blank",
                "noopener,noreferrer",
              )
            }
          >
            <IconExpand size={14} />
          </Button>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            title="Configure panel"
            onClick={() => setShowSectionsModal(true)}
          >
            <IconEye size={14} />
          </Button>
        </>
      }
    >
      <div
        style={{
          padding: `20px 28px ${draft ? "100px" : "20px"}`,
          display: "flex",
          flexDirection: "column",
          gap: "20px",
        }}
      >
        {error ? (
          <p
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              color: "var(--color-danger)",
            }}
          >
            {error}
          </p>
        ) : !full ? (
          <LoadingState />
        ) : draft ? (
          <>
            <ProfileHeader
              user={full.user}
              badges={memberStatusBadges(full)}
              emailExtra={<OtherEmails emails={full.user.emails} />}
            />
            <MemberDetailsForm
              draft={draft}
              onChange={setDraft}
              guest={!switching}
              errors={fieldErrors}
              onErrorsChange={setFieldErrors}
            />
            <Card radius="lg" style={{ padding: "16px 20px" }}>
              <SwitchRow
                label="Ask them to make an account"
                helper={
                  canEmail
                    ? "They're emailed an invitation as soon as you save. Once they sign in and accept, their own profile replaces these details."
                    : "This tournament has to be verified before it can email anyone an invitation."
                }
                locked={!canEmail && !switching}
                checked={switching}
                onChange={setSwitching}
              />
            </Card>
          </>
        ) : (
          <>
            {inviteResult && (
              // Pinned, since saving leaves the panel scrolled down.
              <div style={{ position: "sticky", top: "20px", zIndex: 1 }}>
                <Banner
                  variant={inviteResult === "queued" ? "success" : "warning"}
                  message={
                    inviteResult === "queued"
                      ? "We're emailing them an invitation."
                      : "They're pending now, but we can't email them: their address bounced or reported an invite as spam. To use another address, make them a guest again and edit their details."
                  }
                  onDismiss={() => setInviteResult(null)}
                />
              </div>
            )}
            <ProfileHeader
              user={full.user}
              badges={memberStatusBadges(full)}
              emailExtra={<OtherEmails emails={full.user.emails} />}
            />

            <MemberSections
              tournamentId={tournamentId}
              membership={full}
              sectionConfig={sectionConfig}
              shifts={shifts}
              tracks={tracks}
              hiddenTrackIds={hiddenTrackIds}
              membershipId={membershipId}
              onAssignmentsChanged={() => {
                setMemberVersion((v) => v + 1);
                onAssignmentsChanged?.();
              }}
              allRoles={allRoles}
              canTouchRole={canTouchRole}
              canGrantRole={canGrantRole}
              rolesLocked={!canEditMember(full)}
              rolesLockedReason={memberLockReason(full)}
              collectIsOver18={collectIsOver18}
              collectIsOver21={collectIsOver21}
              onRolesUpdated={handleRolesUpdated}
            />
          </>
        )}
      </div>
      {confirmingGuest && full && (
        <ConfirmModal
          title="Make them a guest?"
          description="They won't be asked to accept, and their NEXUS account is unlinked from this tournament. You can edit their details as a guest."
          confirmLabel="Make guest"
          variant="primary"
          onConfirm={async () => {
            const updated = await membersApi.update(tournamentId, membershipId, {
              is_guest: true,
            });
            onUpdated?.(updated);
            setInviteResult(null);
            setMemberVersion((v) => v + 1);
          }}
          onClose={() => setConfirmingGuest(false)}
        />
      )}
      {inviting && full && (
        <InviteMembersModal
          tournamentId={tournamentId}
          members={[full]}
          onInvited={reloadAfterInvite}
          onClose={() => setInviting(false)}
        />
      )}
      {showSectionsModal && (
        <MemberPanelConfigModal
          tournamentId={tournamentId}
          onSaved={() => setReloadKey((key) => key + 1)}
          onClose={() => setShowSectionsModal(false)}
        />
      )}
    </DockedPanel>
  );
}

function SwitchRow({
  label,
  helper,
  checked,
  locked,
  onChange,
}: {
  label: string;
  helper: string;
  checked: boolean;
  locked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <div style={{ display: "flex", alignItems: "flex-start", gap: "12px" }}>
      <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: "2px" }}>
        <span style={{ fontFamily: "var(--font-sans)", fontSize: "14px", fontWeight: 500 }}>
          {label}
        </span>
        <span
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "12px",
            color: "var(--color-text-secondary)",
          }}
        >
          {helper}
        </span>
      </div>
      <Switch checked={checked} onChange={onChange} locked={locked} />
    </div>
  );
}
