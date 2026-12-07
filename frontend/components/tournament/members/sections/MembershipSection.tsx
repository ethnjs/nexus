"use client";

import { FieldGrid, FieldList, FieldValue, PanelField } from "@/components/profile/PanelField";
import { ProfileCard } from "@/components/profile/ProfileCard";
import { SectionHeading } from "@/components/profile/SectionHeading";
import { DiscordServerBadge } from "@/components/tournament/members/DiscordServerBadge";
import { JoinMethodCell } from "@/components/tournament/members/JoinMethodCell";
import { OnboardingProgress } from "@/components/tournament/members/OnboardingProgress";
import { AgeFlagsBadges } from "@/components/tournament/members/sections/AgeFlagsBadges";
import { RolesCell } from "@/components/tournament/roles/RolesCell";
import { Badge } from "@/components/ui/Badge";
import { IconDiscord } from "@/components/ui/Icons";
import type { MembershipDiscordServer, MembershipFull, MembershipView, Role } from "@/lib/api";
import { formatDate } from "@/lib/timeFormat";

interface MembershipSectionProps {
  tournamentId: number;
  membership: MembershipView;
  allRoles: Role[];
  canTouchRole: (role: Role) => boolean;
  canGrantRole: (role: Role) => boolean;
  locked: boolean;
  /** Why, for the roles cell's locked add control. */
  lockedReason?: string;
  collectIsOver18: boolean;
  collectIsOver21: boolean;
  onRolesUpdated: (updated: MembershipFull) => void;
  /**
   * Field ids the TD turned off for this section — "joined", "join_method",
   * "roles", "age", "onboarding". Individual tracks aren't here: they're entities filtered
   * server-side by the surface's hidden list.
   */
  hiddenFields: Set<string>;
}

// The tournament-specific half of the panel: how they joined, what they're
// signed up for, and what they can do. Split out of MemberPanel so the panel
// can order it against the other sections and hide its fields individually.
export function MembershipSection({
  tournamentId,
  membership,
  allRoles,
  canTouchRole,
  canGrantRole,
  locked,
  lockedReason,
  collectIsOver18,
  collectIsOver21,
  onRolesUpdated,
  hiddenFields,
}: MembershipSectionProps) {
  const shows = (field: string) => !hiddenFields.has(field);

  const showJoined = shows("joined");
  const showMethod = shows("join_method");
  // Tracks are hidden individually via the surface's hidden list, which the
  // server already applies — so an empty list here means every track was
  // turned off (or none exist), and the field has nothing to show either way.
  const trackStatuses = membership.track_statuses ?? [];
  const discordServers = new Map((membership.discord_servers ?? []).map((s) => [s.track_id, s]));
  // A server whose track this member has no status on still gets a row.
  const serversOnly = [...discordServers.values()].filter(
    (server) => !trackStatuses.some((ts) => ts.track_id === server.track_id),
  );
  const showTracks = trackStatuses.length > 0 || serversOnly.length > 0;
  const showRoles = shows("roles");
  const showAge = shows("age") && (collectIsOver18 || collectIsOver21);
  // null means no onboarding step is on this member's path — nothing to show,
  // same as age when the tournament doesn't collect it.
  const showOnboarding = shows("onboarding") && !!membership.onboarding;

  // Every field off leaves an empty card, which reads as a rendering fault
  // rather than a deliberate choice — hide the section instead.
  if (!showJoined && !showMethod && !showTracks && !showRoles && !showAge && !showOnboarding)
    return null;

  return (
    <ProfileCard>
      <SectionHeading title="Membership">
        <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
          {(showJoined || showMethod) && (
            <FieldGrid>
              {showJoined && (
                <PanelField label="Joined">
                  <FieldValue>
                    {membership.created_at ? formatDate(membership.created_at) : "—"}
                  </FieldValue>
                </PanelField>
              )}
              {showMethod && (
                <PanelField label="Join Method">
                  <JoinMethodCell membership={membership} />
                </PanelField>
              )}
            </FieldGrid>
          )}

          {(showTracks || showRoles) && (
            <FieldGrid>
              {showTracks && (
                <PanelField label="Tracks">
                  <FieldList>
                    {trackStatuses.map((ts) => (
                      // Every live track appears, answered or not — a
                      // "pending" one is a member who still owes an answer,
                      // which absence alone wouldn't show. An archived
                      // track's statuses stay readable — the catalog entry is
                      // retired, the commitment still happened — so it's
                      // dimmed rather than hidden.
                      <div
                        key={ts.track_id}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: "8px",
                          opacity: ts.is_archived ? 0.55 : undefined,
                        }}
                        title={ts.is_archived ? "Archived track" : undefined}
                      >
                        <FieldValue>{ts.name}</FieldValue>
                        <span style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                          <DiscordServerState server={discordServers.get(ts.track_id)} />
                          <Badge variant={ts.status === "pending" ? "pending" : ts.status}>
                            {ts.status}
                          </Badge>
                        </span>
                      </div>
                    ))}
                    {serversOnly.map((server) => (
                      <div
                        key={server.track_id}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: "8px",
                        }}
                      >
                        <FieldValue>{server.name}</FieldValue>
                        <DiscordServerState server={server} />
                      </div>
                    ))}
                  </FieldList>
                </PanelField>
              )}

              {showRoles && (
                <PanelField label="Roles">
                  <RolesCell
                    tournamentId={tournamentId}
                    membership={membership}
                    allRoles={allRoles}
                    canTouchRole={canTouchRole}
                    canGrantRole={canGrantRole}
                    locked={locked}
                    lockedReason={lockedReason}
                    emptyLabel="None"
                    onUpdated={onRolesUpdated}
                  />
                </PanelField>
              )}
            </FieldGrid>
          )}

          {(showAge || showOnboarding) && (
            <FieldGrid>
              {showAge && (
                <PanelField label="Age">
                  <AgeFlagsBadges
                    isOver18={membership.is_over_18}
                    isOver21={membership.is_over_21}
                    collectIsOver18={collectIsOver18}
                    collectIsOver21={collectIsOver21}
                  />
                </PanelField>
              )}
              {showOnboarding && (
                <PanelField label="Onboarding">
                  <OnboardingProgress progress={membership.onboarding} steps="inline" />
                </PanelField>
              )}
            </FieldGrid>
          )}
        </div>
      </SectionHeading>
    </ProfileCard>
  );
}

function DiscordServerState({ server }: { server: MembershipDiscordServer | undefined }) {
  if (!server) return null;
  return (
    <span
      style={{ display: "flex", alignItems: "center", gap: "4px" }}
      title={`Discord server: ${server.state.replace("_", " ")}`}
    >
      <IconDiscord size={14} />
      <DiscordServerBadge state={server.state} />
    </span>
  );
}
