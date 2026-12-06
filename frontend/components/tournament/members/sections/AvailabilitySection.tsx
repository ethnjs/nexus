"use client";

import { useState } from "react";
import { FieldValue, PanelField } from "@/components/profile/PanelField";
import { ProfileCard } from "@/components/profile/ProfileCard";
import { SectionHeading } from "@/components/profile/SectionHeading";
import {
  AvailabilityTimeline,
  type TimelineShift,
} from "@/components/tournament/members/AvailabilityTimeline";
import { Badge } from "@/components/ui/Badge";
import type { MembershipAvailability, TournamentShift } from "@/lib/api";
import { formatDayLabel, formatTime, toDateInput, zoneHint } from "@/lib/timeFormat";
import { useTournament } from "@/lib/useTournament";

interface AvailabilitySectionProps {
  availability: MembershipAvailability[];
  /**
   * Every shift the tournament offers — sets each day's timeline window, so
   * hours the member was offered but declined show as unavailable. Omit it
   * (e.g. a caller that hasn't loaded shifts) and the window falls back to
   * the member's own span, where only gaps between their shifts read as red.
   */
  allShifts?: TournamentShift[];
}

const HOUR_MS = 3600000;

// Buckets shifts by the tournament's calendar day they start on, days and shifts
// both in chronological order. A shift crossing midnight still belongs to
// the day it starts — matching how the schedule itself is presented.
function groupByDay<T extends { start: string }>(shifts: T[], timeZone: string): Map<string, T[]> {
  const byDay = new Map<string, T[]>();
  for (const shift of shifts) {
    const day = toDateInput(shift.start, timeZone);
    const group = byDay.get(day);
    if (group) group.push(shift);
    else byDay.set(day, [shift]);
  }
  for (const group of byDay.values()) {
    group.sort((a, b) => a.start.localeCompare(b.start));
  }
  return byDay;
}

// Snapped out to whole hours so every block on the bar is a full hour wide —
// a window of 7:30–6:15 would otherwise leave slivers at both ends.
function hourWindow(shifts: { start: string; end: string }[]): { start: number; end: number } {
  const starts = shifts.map((s) => new Date(s.start).getTime());
  const ends = shifts.map((s) => new Date(s.end).getTime());
  return {
    start: Math.floor(Math.min(...starts) / HOUR_MS) * HOUR_MS,
    end: Math.ceil(Math.max(...ends) / HOUR_MS) * HOUR_MS,
  };
}

function toTimelineShifts(slots: MembershipAvailability[]): TimelineShift[] {
  return slots.map((slot) => ({
    id: slot.shift_id,
    label: slot.label,
    start: new Date(slot.start).getTime(),
    end: new Date(slot.end).getTime(),
  }));
}

// One day's row: badges on the left, timeline on the right, sharing a single
// hovered-shift state so pointing at either one highlights the other.
function AvailabilityDay({
  day,
  slots,
  offered,
  stacked,
}: {
  day: string;
  slots: MembershipAvailability[];
  offered: TournamentShift[] | undefined;
  stacked?: boolean;
}) {
  const { timeZone } = useTournament();
  const [hoveredId, setHoveredId] = useState<number | null>(null);

  const barWindow = hourWindow(offered?.length ? offered : slots);
  const lastEnd = slots.reduce((latest, s) => (s.end > latest ? s.end : latest), slots[0].end);

  return (
    <div
      style={{
        display: "flex",
        flexDirection: stacked ? "column" : "row",
        alignItems: "stretch",
        gap: stacked ? "8px" : "16px",
      }}
    >
      <div style={{ flex: stacked ? undefined : 1, minWidth: 0 }}>
        <PanelField
          label={`${formatDayLabel(day)}, ${formatTime(slots[0].start, timeZone)}–${formatTime(lastEnd, timeZone)}`}
        >
          <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
            {slots.map((slot) => (
              <Badge
                key={slot.shift_id}
                // "confirmed" is the design system's green — reusing it keeps
                // the highlighted badge visually tied to its green bar block
                // without a one-off style.
                variant={hoveredId === slot.shift_id ? "confirmed" : "default"}
                title={`${formatTime(slot.start, timeZone)}–${formatTime(slot.end, timeZone)}`}
                onMouseEnter={() => setHoveredId(slot.shift_id)}
                onMouseLeave={() => setHoveredId(null)}
              >
                {slot.label}
              </Badge>
            ))}
          </div>
        </PanelField>
      </div>
      <AvailabilityTimeline
        dayStart={barWindow.start}
        dayEnd={barWindow.end}
        shifts={toTimelineShifts(slots)}
        hoveredId={hoveredId}
        onHover={setHoveredId}
        fullWidth={stacked}
      />
    </div>
  );
}

/**
 * One row per day the member marked shifts on — badges plus the timeline.
 * `stacked` puts the timeline under the badges, for cards too narrow to fit
 * both side by side.
 */
export function AvailabilityDays({
  availability,
  allShifts,
  stacked,
}: AvailabilitySectionProps & { stacked?: boolean }) {
  const { timeZone } = useTournament();
  const offeredByDay = groupByDay(allShifts ?? [], timeZone);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      {Array.from(groupByDay(availability, timeZone).entries())
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([day, slots]) => (
          <AvailabilityDay
            key={day}
            day={day}
            slots={slots}
            offered={offeredByDay.get(day)}
            stacked={stacked}
          />
        ))}
    </div>
  );
}

// Self-contained ProfileCard — renders nothing when there's no data, so
// callers can drop this in unconditionally (MemberPanel, and the member's
// own profile page, once per tournament membership).
export function AvailabilitySection({ availability, allShifts }: AvailabilitySectionProps) {
  const { timeZone, days } = useTournament();
  const zoneNote = zoneHint(timeZone, days[0]);
  return (
    <ProfileCard>
      <SectionHeading title="Availability">
        {availability.length === 0 ? (
          <FieldValue muted>No info yet</FieldValue>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
            <AvailabilityDays availability={availability} allShifts={allShifts} />
            {zoneNote && <FieldValue muted>{zoneNote}</FieldValue>}
          </div>
        )}
      </SectionHeading>
    </ProfileCard>
  );
}
