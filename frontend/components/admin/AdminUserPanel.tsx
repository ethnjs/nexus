"use client";

import { useEffect, useState } from "react";
import { AccountBadges, EmailVerifiedIcon } from "@/components/admin/AccountBadges";
import { AccountSection } from "@/components/admin/AccountSection";
import { DockedPanel } from "@/components/layout/DockedPanel";
import { ProfileCard } from "@/components/profile/ProfileCard";
import { CompetitionExperienceSection } from "@/components/profile/sections/CompetitionExperienceSection";
import { EducationCareerSection } from "@/components/profile/sections/EducationCareerSection";
import { LogisticsSection } from "@/components/profile/sections/LogisticsSection";
import { ProfileHeader } from "@/components/profile/sections/ProfileHeader";
import { VolunteerExperienceSection } from "@/components/profile/sections/VolunteerExperienceSection";
import { OtherEmails } from "@/components/tournament/members/OtherEmails";
import { Button } from "@/components/ui/Button";
import { IconExpand } from "@/components/ui/Icons";
import { LoadingState } from "@/components/ui/LoadingState";
import { type AdminUserFull, ApiError, adminUsersApi } from "@/lib/api";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";

// Exported so a caller registering this in the layout slot reserves exactly
// the width it renders at.
export const ADMIN_USER_PANEL_WIDTH = 620;

/**
 * Read-only account detail, for any admin surface that names a user — the
 * users table, and a tournament's owner.
 *
 * Reuses the same profile sections as /profile/[id] rather than restating
 * them, and adds the account-level facts those don't carry (role, status,
 * email verification) since that is what an admin opened this for.
 */
export function AdminUserPanel({
  userId,
  onClose,
  onPrev,
  onNext,
  hasPrev,
  hasNext,
}: {
  userId: number;
  onClose: () => void;
  /** Step through the caller's current filtered/sorted order. Omit both to hide the controls. */
  onPrev?: () => void;
  onNext?: () => void;
  hasPrev?: boolean;
  hasNext?: boolean;
}) {
  const [user, setUser] = useState<AdminUserFull | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadedFor, setLoadedFor] = useState(userId);
  const [focusVersion, setFocusVersion] = useState(0);
  useRefetchOnFocus(() => setFocusVersion((v) => v + 1));

  // Adjust-state-during-render rather than an effect: switching users has to
  // drop the previous profile in the *same* render, or the new person's name
  // shows above the old person's details for a frame. Clearing it in an effect
  // would cost an extra render pass and paint that stale pairing first.
  if (loadedFor !== userId) {
    setLoadedFor(userId);
    setUser(null);
    setError(null);
  }

  useEffect(() => {
    let cancelled = false;
    adminUsersApi
      .get(userId)
      .then((u) => {
        if (!cancelled) setUser(u);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof ApiError ? err.message : "Couldn't load this account.");
      });
    return () => {
      cancelled = true;
    };
  }, [userId, focusVersion]);

  return (
    <DockedPanel
      width={ADMIN_USER_PANEL_WIDTH}
      onClose={onClose}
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
          title="Open full profile"
          onClick={() => window.open(`/profile/${userId}`, "_blank", "noopener,noreferrer")}
        >
          <IconExpand size={13} />
        </Button>
      }
    >
      {error ? (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
            padding: "20px",
          }}
        >
          {error}
        </p>
      ) : !user ? (
        <LoadingState />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: "16px", padding: "20px" }}>
          {/* Account state rides in the header beside the name — it's the
              reason an admin opened this rather than /profile/[id], and the
              shared profile sections don't carry any of it. */}
          <ProfileHeader
            user={user}
            badges={<AccountBadges user={user} />}
            emailExtra={
              <>
                <EmailVerifiedIcon verified={user.email_verified} />
                <OtherEmails
                  emails={user.emails}
                  renderExtra={(e) => <EmailVerifiedIcon verified={e.verified} />}
                />
              </>
            }
          />

          {/* One ProfileCard per section, same as /profile/[id] and MemberPanel —
              the sections render their heading and content only, and rely on a
              card around them for separation. */}
          <ProfileCard>
            <AccountSection user={user} />
          </ProfileCard>
          <ProfileCard>
            <EducationCareerSection user={user} />
          </ProfileCard>
          <ProfileCard>
            <CompetitionExperienceSection user={user} />
          </ProfileCard>
          <ProfileCard>
            <VolunteerExperienceSection user={user} />
          </ProfileCard>
          <ProfileCard>
            <LogisticsSection user={user} />
          </ProfileCard>
        </div>
      )}
    </DockedPanel>
  );
}
