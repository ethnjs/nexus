"use client";

import { useMemo, useState } from "react";
import { TrackDayPicker, trackDays } from "@/components/tournament/TrackDayPicker";
import { TrackPicker } from "@/components/tournament/TrackPicker";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { TimeRangePicker } from "@/components/ui/TimeRangePicker";
import {
  ApiError,
  type TournamentShift,
  type TournamentTrack,
  tournamentShiftsApi,
} from "@/lib/api";
import { fromDayAndTime, zoneHint } from "@/lib/timeFormat";
import { soleTrackOf, useTournament } from "@/lib/useTournament";

interface CreateShiftFormProps {
  tournamentId: number;
  /**
   * The competition days this shift may be created on — for the event panel,
   * the tracks the event itself is on. A shift needs a track: it is what
   * gives it a date range to validate against, and what an availability
   * question groups it under.
   */
  tracks: TournamentTrack[];
  /** Off in a single-track tournament, where the only track is filled in. */
  showTrack: boolean;
  /** Called once the shift exists on the backend; the caller owns attaching it and closing the popover once that succeeds. May throw/reject — the form shows the error inline and stays open. */
  onCreated: (shift: TournamentShift) => void | Promise<void>;
  onCancel: () => void;
}

export function CreateShiftForm({
  tournamentId,
  tracks,
  showTrack,
  onCreated,
  onCancel,
}: CreateShiftFormProps) {
  const { timeZone } = useTournament();
  const [trackId, setTrackId] = useState<number | null>(soleTrackOf(tracks)?.id ?? null);
  const [label, setLabel] = useState("");
  const [startTime, setStartTime] = useState("");
  const [endTime, setEndTime] = useState("");
  const [error, setError] = useState<string | undefined>(undefined);
  const [saving, setSaving] = useState(false);

  const track = useMemo(() => tracks.find((t) => t.id === trackId), [tracks, trackId]);
  const days = useMemo(() => trackDays(track), [track]);
  // A track that runs one day has nothing to pick, so the day is taken from
  // it rather than left to the (locked) control to report.
  const [day, setDay] = useState("");
  const resolvedDay = days.length === 1 ? days[0] : day;

  function pickTrack(nextId: number) {
    setTrackId(nextId);
    // The old day may not exist on the new track at all.
    setDay("");
  }

  async function handleSubmit() {
    if (trackId === null) {
      setError("Pick a track.");
      return;
    }
    if (!label.trim() || !resolvedDay || !startTime || !endTime) {
      setError("Day, label, start, and end are all required.");
      return;
    }
    if (endTime <= startTime) {
      setError("End must be after the start.");
      return;
    }
    setSaving(true);
    setError(undefined);
    try {
      const shift = await tournamentShiftsApi.create(tournamentId, {
        track_id: trackId,
        label: label.trim(),
        start: fromDayAndTime(resolvedDay, startTime, timeZone)!,
        end: fromDayAndTime(resolvedDay, endTime, timeZone)!,
      });
      await onCreated(shift);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to create shift.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
      <Input
        label="Label"
        required
        font="sans"
        size="sm"
        fullWidth
        value={label}
        onChange={(e) => setLabel(e.target.value)}
        placeholder="Morning"
      />
      {showTrack && (
        <TrackPicker
          label="Track"
          required
          size="sm"
          fullWidth
          value={trackId}
          onChange={pickTrack}
          tracks={tracks}
        />
      )}
      <TrackDayPicker
        label="Day"
        required
        size="sm"
        fullWidth
        track={track}
        value={resolvedDay}
        onChange={setDay}
      />
      <TimeRangePicker
        label="Time"
        required
        size="sm"
        fullWidth
        helper={zoneHint(timeZone, resolvedDay) ?? undefined}
        start={startTime}
        end={endTime}
        onChange={(start, end) => {
          setStartTime(start);
          setEndTime(end);
        }}
      />
      {error && (
        <p
          style={{ fontFamily: "var(--font-sans)", fontSize: "12px", color: "var(--color-danger)" }}
        >
          {error}
        </p>
      )}
      <div style={{ display: "flex", justifyContent: "flex-end", gap: "6px", marginTop: "2px" }}>
        <Button type="button" variant="secondary" size="xs" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
        <Button type="button" variant="primary" size="xs" onClick={handleSubmit} loading={saving}>
          Create
        </Button>
      </div>
    </div>
  );
}
