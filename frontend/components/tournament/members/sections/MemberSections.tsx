"use client";

import type { ReactNode } from "react";
import { FieldValue } from "@/components/profile/PanelField";
import { ProfileCard } from "@/components/profile/ProfileCard";
import { SectionHeading } from "@/components/profile/SectionHeading";
import { CompetitionExperienceSection } from "@/components/profile/sections/CompetitionExperienceSection";
import { EducationCareerSection } from "@/components/profile/sections/EducationCareerSection";
import { LogisticsSection } from "@/components/profile/sections/LogisticsSection";
import { VolunteerExperienceSection } from "@/components/profile/sections/VolunteerExperienceSection";
import { AssignmentsSection } from "@/components/tournament/members/sections/AssignmentsSection";
import { AvailabilitySection } from "@/components/tournament/members/sections/AvailabilitySection";
import { CustomResponsesSection } from "@/components/tournament/members/sections/CustomResponsesSection";
import { EventPreferencesSection } from "@/components/tournament/members/sections/EventPreferencesSection";
import { LunchSection } from "@/components/tournament/members/sections/LunchSection";
import { MembershipSection } from "@/components/tournament/members/sections/MembershipSection";
import { Banner } from "@/components/ui/Banner";
import type {
  DisplayConfigSection,
  MembershipFull,
  MembershipView,
  Role,
  TournamentShift,
  TournamentTrack,
} from "@/lib/api";
import {
  hiddenFieldsOf,
  isCustomSection,
  orderedSections,
  splitCustomAnswers,
} from "@/lib/panelSections";

export interface MemberSectionsProps {
  tournamentId: number;
  membership: MembershipView;
  /** Section order and per-section visibility. null = every section, in
      default order — what the member page passes, since it has no display
      config of its own. */
  sectionConfig: DisplayConfigSection[] | null;
  /** Every shift the tournament offers — sets the availability timeline's window. */
  shifts: TournamentShift[];
  /** Every track, for the assignments section's per-day timelines. */
  tracks: TournamentTrack[];
  /** Tracks whose timelines the viewer turned off in the Assignments section
   *  ("assignment_track:3" in the surface's hidden list). */
  hiddenTrackIds: Set<number>;
  /** Membership id — the assignments section writes against it. */
  membershipId: number;
  /** Re-read the member after this section writes. */
  onAssignmentsChanged?: () => void;
  allRoles: Role[];
  canTouchRole: (role: Role) => boolean;
  canGrantRole: (role: Role) => boolean;
  /** Role editing off. Not the same as "can't act on this member": someone
      viewing their own page passes canEditMember but still can't hand
      themselves a role. */
  rolesLocked: boolean;
  /** Why, when it is something the viewer could act on. */
  rolesLockedReason?: string;
  collectIsOver18: boolean;
  collectIsOver21: boolean;
  onRolesUpdated: (updated: MembershipFull) => void;
}

/**
 * The member record's section stack, shared by the docked panel and the full
 * member page.
 *
 * Everything under sections/ draws one section's contents; this is the layer
 * above them that says which sections exist and in what order. That's
 * entirely `sectionConfig`'s business — the panel passes the viewer's saved
 * config, the page passes null for "all of them" — so nothing here decides
 * visibility on its own.
 */
export function MemberSections(props: MemberSectionsProps) {
  const { membership, sectionConfig } = props;
  const sections = orderedSections(sectionConfig);
  // `hidden_sections` is a separate mechanism from `section.hidden`: the TD
  // turned a section off explicitly there, whereas this covers a section
  // whose every item was filtered away by the hidden-item list. Empty when
  // the caller fetched without a surface (the member page), since nothing
  // was filtered in the first place.
  const hiddenSections = new Set(membership.hidden_sections ?? []);
  // `unassigned` is only non-empty once the catch-all section is deleted,
  // which is a TD choosing for those answers not to show.
  const { assigned } = splitCustomAnswers(membership.custom_responses ?? [], sections);

  return (
    <>
      {membership.is_pending && (
        <Banner
          variant="info"
          message="Imported onto their existing account. Their contact info and profile show once they accept."
        />
      )}
      {sections.map((section) => {
        if (hiddenSections.has(section.id)) return null;
        if (membership.is_pending && PROFILE_SECTIONS.has(section.id)) return null;
        const body = isCustomSection(section.id) ? (
          // biome-ignore lint/correctness/useJsxKeyInIterable: rendered inside the keyed div below
          <CustomResponsesSection
            title={section.title || "Custom Responses"}
            customResponses={assigned.get(section.id) ?? []}
          />
        ) : (
          RENDERERS[section.id]?.(props, hiddenFieldsOf(section))
        );
        return body ? <div key={section.id}>{body}</div> : null;
      })}
    </>
  );
}

// Read off the account, so absent for a pending member rather than empty.
const PROFILE_SECTIONS = new Set([
  "education",
  "competition_experience",
  "volunteer_experience",
  "logistics",
]);

// One entry per built-in section id. A table rather than a switch because
// every arm is the same shape — id in, one component out — and the ids are
// the same set the backend's PANEL_SECTIONS declares, so a missing entry
// should read as an obvious gap in a list.
const RENDERERS: Record<
  string,
  (props: MemberSectionsProps, hiddenFields: Set<string>) => ReactNode
> = {
  membership: (p, hiddenFields) => (
    <MembershipSection
      tournamentId={p.tournamentId}
      membership={p.membership}
      allRoles={p.allRoles}
      canTouchRole={p.canTouchRole}
      canGrantRole={p.canGrantRole}
      locked={p.rolesLocked}
      lockedReason={p.rolesLockedReason}
      collectIsOver18={p.collectIsOver18}
      collectIsOver21={p.collectIsOver21}
      onRolesUpdated={p.onRolesUpdated}
      hiddenFields={hiddenFields}
    />
  ),
  availability: (p) => (
    <AvailabilitySection availability={p.membership.availability ?? []} allShifts={p.shifts} />
  ),
  // hiddenFields carries this section's one static field: the shading behind
  // the timeline, which is off by naming it here rather than by a flag of
  // its own.
  assignments: (p, hiddenFields) => (
    <AssignmentsSection
      tournamentId={p.tournamentId}
      membershipId={p.membershipId}
      member={p.membership}
      allShifts={p.shifts}
      tracks={p.tracks}
      roleCatalog={p.allRoles}
      hiddenTrackIds={p.hiddenTrackIds}
      showAvailability={!hiddenFields.has("availability")}
      locked={p.rolesLocked}
      lockedReason={p.rolesLockedReason}
      onChanged={p.onAssignmentsChanged}
    />
  ),
  // Lunch rows are filtered per category server-side; only the dietary
  // restriction is a static field of this section.
  lunch: (p, hiddenFields) => (
    <LunchSection
      lunch={p.membership.lunch ?? []}
      dietaryRestriction={
        hiddenFields.has("dietary_restriction") ? null : p.membership.user.dietary_restriction
      }
    />
  ),
  event_preferences: (p) => (
    <EventPreferencesSection eventPreferences={p.membership.event_preferences ?? []} />
  ),
  education: (p, hiddenFields) => (
    <ProfileCard>
      <EducationCareerSection user={p.membership.user} hiddenFields={hiddenFields} />
    </ProfileCard>
  ),
  // The experience sections render whatever the data — each distinguishes
  // "None" (answered, has none) from "No info yet" (never answered), which
  // an absent card can't. No `events`: that's the picker catalog for
  // view-edit mode, and each row already carries its own resolved event.
  competition_experience: (p) => (
    <ProfileCard>
      {p.membership.user.id === null ? (
        <ExperienceText
          title="Competition Experience"
          text={p.membership.user.competition_experience_text}
        />
      ) : (
        <CompetitionExperienceSection user={p.membership.user} mode="view" />
      )}
    </ProfileCard>
  ),
  volunteer_experience: (p) => (
    <ProfileCard>
      {p.membership.user.id === null ? (
        <ExperienceText
          title="Volunteer Experience"
          text={p.membership.user.volunteer_experience_text}
        />
      ) : (
        <VolunteerExperienceSection user={p.membership.user} mode="view" />
      )}
    </ProfileCard>
  ),
  logistics: (p, hiddenFields) => (
    <ProfileCard>
      <LogisticsSection user={p.membership.user} hiddenFields={hiddenFields} />
    </ProfileCard>
  ),
};

/** A guest's or pending member's experience, which staff or an import entered as free text
 *  rather than as event rows on an account. */
function ExperienceText({ title, text }: { title: string; text?: string | null }) {
  return (
    <SectionHeading title={title}>
      {text ? (
        <FieldValue>
          <span style={{ whiteSpace: "pre-wrap" }}>{text}</span>
        </FieldValue>
      ) : (
        <FieldValue muted>No info yet</FieldValue>
      )}
    </SectionHeading>
  );
}
