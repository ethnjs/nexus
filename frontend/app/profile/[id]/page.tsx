"use client";

import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ProfileHeader } from "@/components/profile/sections/ProfileHeader";
import { LoadingState } from "@/components/ui/LoadingState";
// AdminUserFull minus its admin-only extras: UserMeFull is structurally a
// subtype of that (both extend UserFull, and UserMeSlim extends
// AdminUserSlim), so one type holds either fetch. Nothing here reads the
// me-only fields.
import type { AdminUserFull } from "@/lib/api";
import {
  adminUsersApi,
  type CanonicalEvent,
  type CompetitionExperience,
  canonicalEventsApi,
  usersApi,
  type VolunteerExperience,
} from "@/lib/api";
import { useAuth } from "@/lib/useAuth";

type ProfileUser = Omit<
  AdminUserFull,
  "owned_tournaments" | "discord_username" | "emails" | "email_suppression"
> &
  Partial<Pick<AdminUserFull, "email_suppression">>;

import { AccountBadges, EmailVerifiedIcon } from "@/components/admin/AccountBadges";
import { AccountSection } from "@/components/admin/AccountSection";
import shell from "@/components/layout/Shell.module.css";
import { Topbar } from "@/components/layout/Topbar";
import type {
  CompetitionExperienceDraft,
  VolunteerExperienceDraft,
} from "@/components/profile/ExperienceTables";
import styles from "@/components/profile/Profile.module.css";
import { ProfileCard } from "@/components/profile/ProfileCard";
import { CompetitionExperienceSection } from "@/components/profile/sections/CompetitionExperienceSection";
import { EducationCareerSection } from "@/components/profile/sections/EducationCareerSection";
import { LogisticsSection } from "@/components/profile/sections/LogisticsSection";
import {
  membershipRows,
  VolunteerExperienceSection,
} from "@/components/profile/sections/VolunteerExperienceSection";
import { FloatingEditButton } from "@/components/ui/FloatingEditButton";

export default function ProfilePage() {
  const { user: currentUser, loading: authLoading } = useAuth();
  const router = useRouter();
  const params = useParams();
  const profileId = params.id as string;

  const [profile, setProfile] = useState<ProfileUser | null>(null);
  const [events, setEvents] = useState<CanonicalEvent[]>([]);
  const [error, setError] = useState<string | null>(null);

  const isOwnProfile = !!currentUser && !!profile && String(currentUser.id) === String(profile.id);
  const isAdmin = currentUser?.role === "admin";

  useEffect(() => {
    if (authLoading) return; // wait for auth to resolve either way

    if (!currentUser) {
      router.replace("/"); // not logged in at all
      return;
    }

    const isSelf = String(currentUser.id) === String(profileId);

    // Anyone can read their own; a platform admin can read anyone's. Everybody
    // else is bounced rather than shown an error — the id in the URL shouldn't
    // confirm whether an account exists.
    if (!isSelf && !isAdmin) {
      router.replace("/dashboard");
      return;
    }

    const load = isSelf ? usersApi.meFull() : adminUsersApi.get(Number(profileId));

    load.then(setProfile).catch(() => setError("Failed to load profile."));

    canonicalEventsApi
      .list()
      .then(setEvents)
      .catch(() => {});
  }, [authLoading, currentUser, isAdmin, profileId, router]);

  // ── Competition experience CRUD (fast-edit, "view-edit" mode) ──────────────
  function draftToCompetitionCreate(row: CompetitionExperienceDraft) {
    return {
      event_id: row.event_id as number,
      school: row.school,
      notes: row.notes || null,
    };
  }

  async function handleAddCompetition(
    row: CompetitionExperienceDraft,
  ): Promise<CompetitionExperienceDraft> {
    const created: CompetitionExperience = await usersApi.addCompetitionExperience(
      draftToCompetitionCreate(row),
    );
    setProfile((p) =>
      p ? { ...p, competition_experience: [...p.competition_experience, created] } : p,
    );
    return {
      id: created.id,
      school: created.school,
      event_id: created.event.id,
      event_name: created.event.name,
      notes: created.notes ?? "",
    };
  }

  async function handleUpdateCompetition(
    id: number,
    row: CompetitionExperienceDraft,
  ): Promise<CompetitionExperienceDraft> {
    const updated: CompetitionExperience = await usersApi.updateCompetitionExperience(
      id,
      draftToCompetitionCreate(row),
    );
    setProfile((p) =>
      p
        ? {
            ...p,
            competition_experience: p.competition_experience.map((exp) =>
              exp.id === id ? updated : exp,
            ),
          }
        : p,
    );
    return {
      id: updated.id,
      school: updated.school,
      event_id: updated.event.id,
      event_name: updated.event.name,
      notes: updated.notes ?? "",
    };
  }

  async function handleDeleteCompetition(id: number): Promise<void> {
    await usersApi.deleteCompetitionExperience(id);
    setProfile((p) =>
      p
        ? {
            ...p,
            competition_experience: p.competition_experience.filter((exp) => exp.id !== id),
          }
        : p,
    );
  }

  // ── Volunteer experience CRUD (fast-edit, "view-edit" mode) ─────────────────
  function draftToVolunteerCreate(row: VolunteerExperienceDraft) {
    const hasCustomEvent = row.event_id === null && row.event_name.trim();
    const hasNotesOther = row.notes_other.trim();
    return {
      tournament_name: row.tournament_name,
      year: Number(row.year),
      role: row.role,
      event_id: row.event_id ?? undefined,
      notes:
        hasCustomEvent || hasNotesOther
          ? {
              ...(hasCustomEvent ? { event: row.event_name.trim() } : {}),
              ...(hasNotesOther ? { other: row.notes_other.trim() } : {}),
            }
          : undefined,
    };
  }

  async function handleAddVolunteer(
    row: VolunteerExperienceDraft,
  ): Promise<VolunteerExperienceDraft> {
    const created: VolunteerExperience = await usersApi.addVolunteerExperience(
      draftToVolunteerCreate(row),
    );
    setProfile((p) =>
      p ? { ...p, volunteer_experience: [...p.volunteer_experience, created] } : p,
    );
    return {
      id: created.id,
      tournament_name: created.tournament_name,
      year: String(created.year),
      event_id: created.event?.id ?? null,
      event_name: created.event?.name ?? created.notes?.event ?? "",
      role: created.role,
      notes_other: created.notes?.other ?? "",
    };
  }

  async function handleUpdateVolunteer(
    id: number,
    row: VolunteerExperienceDraft,
  ): Promise<VolunteerExperienceDraft> {
    const updated: VolunteerExperience = await usersApi.updateVolunteerExperience(
      id,
      draftToVolunteerCreate(row),
    );
    setProfile((p) =>
      p
        ? {
            ...p,
            volunteer_experience: p.volunteer_experience.map((exp) =>
              exp.id === id ? updated : exp,
            ),
          }
        : p,
    );
    return {
      id: updated.id,
      tournament_name: updated.tournament_name,
      year: String(updated.year),
      event_id: updated.event?.id ?? null,
      event_name: updated.event?.name ?? updated.notes?.event ?? "",
      role: updated.role,
      notes_other: updated.notes?.other ?? "",
    };
  }

  async function handleDeleteVolunteer(id: number): Promise<void> {
    await usersApi.deleteVolunteerExperience(id);
    setProfile((p) =>
      p
        ? {
            ...p,
            volunteer_experience: p.volunteer_experience.filter((exp) => exp.id !== id),
          }
        : p,
    );
  }

  if (authLoading || (!profile && !error)) {
    return <LoadingState />;
  }

  if (error || !profile) {
    return (
      <div
        style={{
          padding: "40px",
          fontFamily: "var(--font-sans)",
          color: "var(--color-text-tertiary)",
        }}
      >
        {error ?? "Profile not found."}
      </div>
    );
  }

  return (
    <div className={shell.standalone}>
      <Topbar showWordmark showAvatar />
      <div className={shell.standaloneScroll}>
        <div className={styles.page}>
          {/* Account state is admin-only — /profile/[id] is otherwise readable by
            the person themselves, who has no use for it. */}
          <ProfileHeader
            user={profile}
            showEditButton={isOwnProfile}
            badges={isAdmin ? <AccountBadges user={profile} /> : undefined}
            emailExtra={
              isAdmin ? <EmailVerifiedIcon verified={profile.email_verified} /> : undefined
            }
          />
          {isAdmin && (
            <ProfileCard>
              <AccountSection user={profile} />
            </ProfileCard>
          )}
          <ProfileCard>
            <EducationCareerSection user={profile} />
          </ProfileCard>
          {profile.has_competition_experience !== false && (
            <ProfileCard>
              <CompetitionExperienceSection
                user={profile}
                mode={isOwnProfile ? "view-edit" : "view"}
                events={events}
                onAdd={handleAddCompetition}
                onUpdate={handleUpdateCompetition}
                onDelete={handleDeleteCompetition}
              />
            </ProfileCard>
          )}

          {(profile.has_volunteer_experience !== false ||
            membershipRows(profile.tournament_memberships).length > 0) && (
            <ProfileCard>
              <VolunteerExperienceSection
                user={profile}
                mode={isOwnProfile ? "view-edit" : "view"}
                events={events}
                onAdd={handleAddVolunteer}
                onUpdate={handleUpdateVolunteer}
                onDelete={handleDeleteVolunteer}
              />
            </ProfileCard>
          )}
          <ProfileCard>
            <LogisticsSection user={profile} />
          </ProfileCard>
        </div>
        {currentUser?.id === profile.id && (
          <FloatingEditButton href={`/profile/${profile.id}/edit`} title="Edit your profile" />
        )}
      </div>
    </div>
  );
}
