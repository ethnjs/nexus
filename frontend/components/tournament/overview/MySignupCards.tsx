"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { FieldList, FieldValue, PanelField } from "@/components/profile/PanelField";
import { AvailabilityDays } from "@/components/tournament/members/sections/AvailabilitySection";
import { LunchCategoryRows } from "@/components/tournament/members/sections/LunchSection";
import { OverviewCard } from "@/components/tournament/overview/OverviewCard";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  type MembershipAvailability,
  type MembershipEventPreference,
  type MembershipField,
  type MembershipLunch,
  type MembershipMe,
  type MembershipTrackStatus,
  membersApi,
  type TournamentShift,
  tournamentShiftsApi,
} from "@/lib/api";
import { eventNameWithDivision } from "@/lib/eventDisplay";
import { toDateInput, zoneHint } from "@/lib/timeFormat";
import { useTournament } from "@/lib/useTournament";

// Its own getMe rather than widening useMyMembership's: that provider loads
// on every page, and only this card needs availability and lunch.
const FIELDS: MembershipField[] = ["tracks", "availability", "lunch", "event_prefs"];

// A ranked list can run 20+ deep — the member page has the rest.
const TOP_EVENTS = 3;

/** One card per live track: what the member answered for it, and a way to change it. */
export function MySignupCards({ tournamentId }: { tournamentId: number }) {
  const router = useRouter();
  const [me, setMe] = useState<MembershipMe | null>(null);
  // Every offered shift, so each timeline spans its whole day rather than
  // just the member's own shifts.
  const [shifts, setShifts] = useState<TournamentShift[]>([]);

  useEffect(() => {
    membersApi
      .getMe(tournamentId, FIELDS)
      .then(setMe)
      .catch(() => setMe(null));
    tournamentShiftsApi
      .list(tournamentId)
      .then(setShifts)
      .catch(() => setShifts([]));
  }, [tournamentId]);

  // No row (e.g. a site admin who never joined) — nothing of theirs to show.
  if (!me || me.id === null) return null;

  const memberPath = `/dashboard/tournaments/${tournamentId}/members/${me.id}`;
  // Archived here means pending deletion, taking this data with it — not
  // something to surface on a volunteer's dashboard.
  const tracks = (me.track_statuses ?? []).filter((track) => !track.is_archived);

  return (
    <>
      {tracks.map((track) => (
        <TrackSignupCard
          key={track.track_id}
          track={track}
          availability={(me.availability ?? []).filter((a) => a.track_id === track.track_id)}
          shifts={shifts.filter((shift) => shift.track_id === track.track_id)}
          lunch={(me.lunch ?? []).filter((l) => l.track_id === track.track_id)}
          eventPreference={me.event_preferences?.find((p) => p.track_id === track.track_id) ?? null}
          onView={() => router.push(memberPath)}
        />
      ))}
    </>
  );
}

function TrackSignupCard({
  track,
  availability,
  shifts,
  lunch,
  eventPreference,
  onView,
}: {
  track: MembershipTrackStatus;
  availability: MembershipAvailability[];
  shifts: TournamentShift[];
  lunch: MembershipLunch[];
  eventPreference: MembershipEventPreference | null;
  onView: () => void;
}) {
  const { timeZone } = useTournament();
  const zoneNote = zoneHint(timeZone, toDateInput(shifts[0]?.start ?? null, timeZone) || undefined);
  const pending = track.status === "pending";
  // Details don't matter once they've said no, and don't exist before they answer.
  const summary = pending
    ? "You haven't answered for this track yet."
    : track.status === "declined"
      ? "You're not volunteering for this track."
      : null;

  return (
    <OverviewCard title={track.name} action={<Badge variant={track.status}>{track.status}</Badge>}>
      {summary ? (
        <FieldValue muted>{summary}</FieldValue>
      ) : (
        <>
          <PanelField label="Availability">
            {/* The member panel's timeline, stacked under its badges to fit the card. */}
            {availability.length === 0 ? (
              <FieldValue muted>No info yet</FieldValue>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
                <AvailabilityDays availability={availability} allShifts={shifts} stacked />
                {zoneNote && <FieldValue muted>{zoneNote}</FieldValue>}
              </div>
            )}
          </PanelField>
          <PanelField label="Lunch">
            {lunch.length === 0 ? (
              <FieldValue muted>No info yet</FieldValue>
            ) : (
              <LunchCategoryRows selections={lunch} />
            )}
          </PanelField>
          <PanelField label="Event Preferences">
            <EventPreferenceSummary pref={eventPreference} />
          </PanelField>
        </>
      )}

      <div
        style={{
          display: "flex",
          justifyContent: "flex-end",
          alignItems: "center",
          gap: "8px",
          flexWrap: "wrap",
        }}
      >
        <Button type="button" variant="ghost" size="sm" onClick={onView}>
          View all
        </Button>
      </div>
    </OverviewCard>
  );
}

function EventPreferenceSummary({ pref }: { pref: MembershipEventPreference | null }) {
  if (!pref || pref.options.length === 0) return <FieldValue muted>No info yet</FieldValue>;

  const shown = pref.options.slice(0, TOP_EVENTS);
  const rest = pref.options.length - shown.length;

  return (
    <FieldList>
      {shown.map((option, i) => (
        <div
          key={option.option_id ?? `orphan-${i}`}
          style={{ display: "flex", alignItems: "center", gap: "6px" }}
        >
          {option.rank !== null && (
            <span style={{ fontFamily: "var(--font-sans)", fontSize: "14px", fontWeight: 500 }}>
              {option.rank}.
            </span>
          )}
          {/* Same rule as the member page: a single-event option is just that event. */}
          <Badge>
            {option.events.length === 1 ? eventNameWithDivision(option.events[0]) : option.label}
          </Badge>
          {option.is_archived && <Badge variant="warning">Out of date</Badge>}
        </div>
      ))}
      {rest > 0 && <FieldValue muted>+{rest} more</FieldValue>}
    </FieldList>
  );
}
