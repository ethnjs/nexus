"use client";

import { type ReactNode, useEffect, useMemo, useState } from "react";
import { DockedPanel } from "@/components/layout/DockedPanel";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { TrackPicker } from "@/components/tournament/TrackPicker";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ButtonGroup } from "@/components/ui/ButtonGroup";
import { Card } from "@/components/ui/Card";
import { DivisionButtonGroup } from "@/components/ui/DivisionButtonGroup";
import { Dropdown } from "@/components/ui/Dropdown";
import { FloatingSaveBar } from "@/components/ui/FloatingSaveBar";
import { FormPopover } from "@/components/ui/FormPopover";
import { IconMinus, IconPlus, IconX } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { type MassNote, MassResultsCard } from "@/components/ui/MassResultsCard";
import { Popover } from "@/components/ui/Popover";
import { Tooltip } from "@/components/ui/Tooltip";
import {
  ApiError,
  type EventFormat,
  type Role,
  rolesApi,
  type TournamentDivision,
  type TournamentEvent,
  type TournamentEventInput,
  type TournamentShift,
  type TournamentTrack,
  tournamentEventsApi,
  tournamentShiftsApi,
  tournamentTracksApi,
} from "@/lib/api";
import { eventNameWithDivision } from "@/lib/eventDisplay";
import {
  chosenStaffing,
  type StaffingOption,
  staffingGroup,
  staffingKey,
  staffingOptions,
  toTrackDetailInput,
  withStaffingCount,
} from "@/lib/eventTrackDetails";
import {
  formatOptions,
  NO_FORMAT,
  NO_SEASON_DEFAULTS,
  ON_OFF,
  onOff,
  seasonDefaultsFor,
  useSeasonEvents,
} from "@/lib/seasonDefaults";
import { isSimpleMode, useTournament } from "@/lib/useTournament";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

// Only fields shared and safe to blanket-apply across arbitrary events —
// name/category/building/room/etc. are per-event enough that mass-editing
// them would almost always be wrong. Day is deliberately excluded too: it
// isn't offered here, only time-of-day, applied against each event's own
// existing date.
// Exported so the caller registering this panel in the layout slot reserves
// exactly the width the panel itself renders at.
export const MASS_EVENT_EDITOR_WIDTH = 480;

// No times here any more: an event's schedule *is* its shifts, so the way to
// move several events is to change which shifts they hold.
interface MassEventDraft {
  division?: TournamentDivision;
  event_type?: "standard" | "trial";
  format?: EventFormat | null;
  has_impound?: boolean;
  has_self_schedule?: boolean;
}

interface EventResult {
  event: TournamentEvent;
  error?: string;
  notes?: MassNote[];
}

/** A pending staffing change on one track: a role's need or an age rule.
 *  Keyed by track and option, so setting the same one twice keeps the last. */
interface NeedChange {
  trackId: number;
  option: StaffingOption;
  /** Only on a set. */
  count?: number;
}

const needKey = (change: NeedChange) => `${change.trackId}:${staffingKey(change.option)}`;

// A pending add/remove, shown git-diff style before Save is pressed —
// undoing just drops it back out of the pending set, nothing hits the
// backend until Save. Shared by shifts and tracks: both are whole-set
// properties of an event, applied the same way.
type DiffSign = "+" | "-";

// The badge carries the sign and the colour, so a pending change reads as
// one thing rather than a symbol sitting next to a neutral chip.
function DiffBadge({ sign, children }: { sign: DiffSign; children: ReactNode }) {
  return (
    <Badge variant={sign === "+" ? "confirmed" : "declined"}>
      {sign} {children}
    </Badge>
  );
}

function DiffRow({ label, onUndo }: { label: ReactNode; onUndo: () => void }) {
  return (
    <div
      style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "8px" }}
    >
      <span style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
        {label}
      </span>
      <Button type="button" variant="ghost" size="xs" iconOnly title="Undo" onClick={onUndo}>
        <IconX size={11} />
      </Button>
    </div>
  );
}

// A shift reads as its label plus the competition day it sits on. The time
// range it used to show was the least distinguishing part — several shifts
// share one, and the track is what a TD is actually choosing between.
// `sign` marks this as a pending change rather than a row in a picker, and
// folds the whole shift into one coloured badge — the shift is what's being
// added or removed, not just its track.
function shiftLabel(
  shift: TournamentShift,
  trackNames: Map<number, string>,
  sign?: DiffSign,
): ReactNode {
  const track = trackNames.get(shift.track_id);
  if (sign) {
    return <DiffBadge sign={sign}>{track ? `${shift.label} (${track})` : shift.label}</DiffBadge>;
  }
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
      <span
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
        }}
      >
        {shift.label}
      </span>
      {track && <Badge>{track}</Badge>}
    </span>
  );
}

interface MassEventEditorProps {
  tournamentId: number;
  events: TournamentEvent[];
  onClose: () => void;
  /** Called once per event that saved successfully, so the caller can patch its local list the same way EventPanel's onSaved does. */
  onSaved: (updated: TournamentEvent) => void;
  /** Lets the owning table block selection changes while this panel is dirty. */
  onDirtyChange?: (dirty: boolean) => void;
}

export function MassEventEditor({
  tournamentId,
  events,
  onClose,
  onSaved,
  onDirtyChange,
}: MassEventEditorProps) {
  const { selectedTournament } = useTournament();
  const divisions = selectedTournament?.division ?? [];
  const { guard } = useUnsavedChanges();

  const [draft, setDraft] = useState<MassEventDraft>({});
  const [shiftsToAdd, setShiftsToAdd] = useState<Set<number>>(new Set());
  const [shiftsToRemove, setShiftsToRemove] = useState<Set<number>>(new Set());
  const [tracksToAdd, setTracksToAdd] = useState<Set<number>>(new Set());
  const [tracksToRemove, setTracksToRemove] = useState<Set<number>>(new Set());
  const [needsToSet, setNeedsToSet] = useState<Map<string, NeedChange>>(new Map());
  const [needsToRemove, setNeedsToRemove] = useState<Map<string, NeedChange>>(new Map());
  const [saving, setSaving] = useState(false);
  const [results, setResults] = useState<EventResult[] | null>(null);

  const [allShifts, setAllShifts] = useState<TournamentShift[] | null>(null);
  // Every live track, cosmetic ones included — an event belonging to Test
  // Writing is exactly what the event/track bridge exists for.
  const [allTracks, setAllTracks] = useState<TournamentTrack[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);

  useEffect(() => {
    tournamentShiftsApi
      .list(tournamentId)
      .then(setAllShifts)
      .catch(() => setAllShifts([]));
    tournamentTracksApi
      .list(tournamentId, { public: true })
      .then(setAllTracks)
      .catch(() => setAllTracks([]));
    rolesApi
      .list(tournamentId)
      .then(setRoles)
      .catch(() => setRoles([]));
  }, [tournamentId]);

  // Every shift currently attached to at least one selected event — the
  // only ones "Remove shift" makes sense for.
  const attachedShifts = (() => {
    const byId = new Map<number, TournamentShift>();
    for (const e of events) for (const s of e.shifts) byId.set(s.id, s);
    return [...byId.values()];
  })();

  const trackNames = useMemo(() => new Map(allTracks.map((t) => [t.id, t.name])), [allTracks]);

  const pendingAddShifts = (allShifts ?? []).filter((s) => shiftsToAdd.has(s.id));
  const pendingRemoveShifts = attachedShifts.filter((s) => shiftsToRemove.has(s.id));

  // Every track at least one selected event is on — the only ones "Remove
  // track" makes sense for.
  const attachedTracks = allTracks.filter((t) =>
    events.some((e) => e.tracks.some((et) => et.id === t.id)),
  );
  // Add offers live tracks only — the backend refuses a new link to one that
  // is pending delete. Remove still lists them, since that link exists and
  // dropping it is exactly what unblocks the delete.
  const addableTracks = allTracks.filter((t) => !t.is_archived);
  const pendingAddTracks = allTracks.filter((t) => tracksToAdd.has(t.id));
  const pendingRemoveTracks = attachedTracks.filter((t) => tracksToRemove.has(t.id));

  const isDirty =
    draft.division !== undefined ||
    draft.event_type !== undefined ||
    draft.format !== undefined ||
    draft.has_impound !== undefined ||
    draft.has_self_schedule !== undefined ||
    shiftsToAdd.size > 0 ||
    shiftsToRemove.size > 0 ||
    tracksToAdd.size > 0 ||
    tracksToRemove.size > 0 ||
    needsToSet.size > 0 ||
    needsToRemove.size > 0;

  // A diff row names its track only when there is more than one to confuse
  // it with — same rule as the event panel's shift badges.
  const showTrackInDiff = addableTracks.length > 1;
  function needLabel(change: NeedChange): string {
    const role = change.option.label;
    const count = change.count !== undefined ? ` × ${change.count}` : "";
    const track = showTrackInDiff ? ` (${trackNames.get(change.trackId) ?? "track"})` : "";
    return `${role}${count}${track}`;
  }

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  function addShift(shift: TournamentShift) {
    setShiftsToAdd((prev) => new Set(prev).add(shift.id));
    setShiftsToRemove((prev) =>
      prev.has(shift.id) ? new Set([...prev].filter((id) => id !== shift.id)) : prev,
    );
  }

  function removeShift(shift: TournamentShift) {
    setShiftsToRemove((prev) => new Set(prev).add(shift.id));
    setShiftsToAdd((prev) =>
      prev.has(shift.id) ? new Set([...prev].filter((id) => id !== shift.id)) : prev,
    );
  }

  function addTrack(track: TournamentTrack) {
    setTracksToAdd((prev) => new Set(prev).add(track.id));
    setTracksToRemove((prev) =>
      prev.has(track.id) ? new Set([...prev].filter((id) => id !== track.id)) : prev,
    );
  }

  function removeTrack(track: TournamentTrack) {
    setTracksToRemove((prev) => new Set(prev).add(track.id));
    setTracksToAdd((prev) =>
      prev.has(track.id) ? new Set([...prev].filter((id) => id !== track.id)) : prev,
    );
  }

  // Staging the same role on the same track again replaces the earlier
  // change, and a set and a remove for it cancel each other out.
  function setNeed(change: NeedChange) {
    const key = needKey(change);
    setNeedsToSet((prev) => new Map(prev).set(key, change));
    setNeedsToRemove((prev) => {
      const next = new Map(prev);
      next.delete(key);
      return next;
    });
  }

  function removeNeed(change: NeedChange) {
    const key = needKey(change);
    setNeedsToRemove((prev) =>
      new Map(prev).set(key, { trackId: change.trackId, option: change.option }),
    );
    setNeedsToSet((prev) => {
      const next = new Map(prev);
      next.delete(key);
      return next;
    });
  }

  // Discards the pending changes only — the panel stays open.
  function handleCancel() {
    setDraft({});
    setShiftsToAdd(new Set());
    setShiftsToRemove(new Set());
    setTracksToAdd(new Set());
    setTracksToRemove(new Set());
    setNeedsToSet(new Map());
    setNeedsToRemove(new Map());
  }

  async function handleSave() {
    setSaving(true);
    setResults(null);

    const outcomes = await Promise.allSettled(
      events.map(async (event) => {
        let current = event;

        const patch: Partial<TournamentEventInput> = {};
        if (draft.division !== undefined) patch.division = draft.division;
        if (draft.event_type !== undefined) patch.event_type = draft.event_type;
        if (draft.format !== undefined) patch.format = draft.format;
        if (draft.has_impound !== undefined) patch.has_impound = draft.has_impound;
        if (draft.has_self_schedule !== undefined)
          patch.has_self_schedule = draft.has_self_schedule;

        // Shifts are a property of the event and set whole-set, so the pending
        // adds and removes fold into the same PATCH — one request per event
        // instead of one per link, and the two can never half-apply.
        if (shiftsToAdd.size > 0 || shiftsToRemove.size > 0) {
          const kept = current.shifts.map((s) => s.id).filter((id) => !shiftsToRemove.has(id));
          patch.shift_ids = [...new Set([...kept, ...shiftsToAdd])];
        }
        // track_details replaced track_ids, and it is whole-set: every entry
        // the event keeps has to be resent in full, needs included, or the
        // PATCH clears them. Tracks and staffing both edit this one list, so
        // it is built once — track changes first, so staffing a track added in
        // this same save counts that track as one the event is on.
        let details = current.track_details.map(toTrackDetailInput);
        let detailsChanged = false;
        if (tracksToAdd.size > 0 || tracksToRemove.size > 0) {
          details = details.filter((d) => !tracksToRemove.has(d.track_id));
          const keptIds = new Set(details.map((d) => d.track_id));
          details = [
            ...details,
            ...[...tracksToAdd]
              .filter((id) => !keptIds.has(id))
              .map((id) => ({
                track_id: id,
                floor: null,
                room_ids: [],
                needs: [],
              })),
          ];
          detailsChanged = true;
        }

        const notes: MassNote[] = [];
        const staffTracks = new Set(
          [...needsToSet.values(), ...needsToRemove.values()].map((c) => c.trackId),
        );
        for (const trackId of staffTracks) {
          const trackName = trackNames.get(trackId) ?? "that track";
          const detail = details.find((d) => d.track_id === trackId);
          // Skipped, not joined to the track: staffing a day an event doesn't
          // run is almost always a mis-selection, and adding the track is one
          // click in the Tracks section above.
          if (!detail) {
            notes.push({ text: `staffing skipped — not on ${trackName}`, tone: "muted" });
            continue;
          }
          let staffing = detail;
          for (const change of needsToSet.values()) {
            if (change.trackId !== trackId || change.count === undefined) continue;
            // Upsert: the new count wins whatever the event had before.
            staffing = withStaffingCount(staffing, change.option, change.count);
          }
          for (const change of needsToRemove.values()) {
            if (change.trackId !== trackId) continue;
            const has = chosenStaffing(staffing, roles).some(
              (o) => staffingKey(o) === staffingKey(change.option),
            );
            if (has) {
              staffing = withStaffingCount(staffing, change.option, null);
            } else {
              notes.push({
                text: `no ${change.option.label} on ${trackName} to remove`,
                tone: "danger",
              });
            }
          }
          details = details.map((d) => (d.track_id === trackId ? staffing : d));
          detailsChanged = true;
        }
        if (detailsChanged) patch.track_details = details;

        if (Object.keys(patch).length > 0) {
          current = await tournamentEventsApi.update(tournamentId, event.id, patch);
        }

        return { event: current, notes };
      }),
    );

    collectResults(outcomes);
    setDraft({});
    setShiftsToAdd(new Set());
    setShiftsToRemove(new Set());
    setTracksToAdd(new Set());
    setTracksToRemove(new Set());
    setNeedsToSet(new Map());
    setNeedsToRemove(new Map());
    setSaving(false);
  }

  const { seasonEvents, error: seasonEventsError } = useSeasonEvents(
    selectedTournament?.season_year ?? null,
  );
  const anySeasonDefaults =
    !!seasonEvents && events.some((e) => seasonDefaultsFor(e, seasonEvents) !== null);
  const [resetting, setResetting] = useState(false);

  // Saves straight away and leaves the pending changes above staged.
  async function handleResetToDefaults() {
    if (!seasonEvents) return;
    setResetting(true);
    setResults(null);
    const outcomes = await Promise.allSettled(
      events.map(async (event) => {
        const defaults = seasonDefaultsFor(event, seasonEvents);
        if (!defaults) {
          const notes: MassNote[] = [{ text: "skipped — no season defaults", tone: "muted" }];
          return { event, notes };
        }
        return { event: await tournamentEventsApi.update(tournamentId, event.id, defaults) };
      }),
    );
    collectResults(outcomes);
    setResetting(false);
  }

  function collectResults(
    outcomes: PromiseSettledResult<{ event: TournamentEvent; notes?: MassNote[] }>[],
  ) {
    const nextResults: EventResult[] = [];
    outcomes.forEach((outcome, i) => {
      const event = events[i];
      if (outcome.status === "fulfilled") {
        onSaved(outcome.value.event);
        nextResults.push({ event: outcome.value.event, notes: outcome.value.notes });
      } else {
        const err = outcome.reason;
        nextResults.push({
          event,
          error:
            err instanceof ApiError
              ? err.message
              : err instanceof Error
                ? err.message
                : "Failed to save.",
        });
      }
    });
    setResults(nextResults);
  }

  return (
    <DockedPanel
      onClose={() => guard(onClose)}
      width={MASS_EVENT_EDITOR_WIDTH}
      footer={
        <FloatingSaveBar
          visible={isDirty}
          saving={saving}
          onSave={handleSave}
          onCancel={handleCancel}
        />
      }
    >
      <div style={{ padding: `20px 28px ${isDirty ? "100px" : "20px"}` }}>
        <Card radius="lg" style={{ padding: "16px 20px", marginBottom: "24px" }}>
          <h2 style={{ fontFamily: "var(--font-serif)", fontSize: "22px" }}>
            Edit {events.length} events
          </h2>
          <p
            style={{
              fontFamily: "var(--font-sans)",
              fontSize: "13px",
              color: "var(--color-text-tertiary)",
              marginTop: "4px",
            }}
          >
            Only fields you change below are applied — the rest are left as-is on every selected
            event.
          </p>
        </Card>

        <SettingsSection title="Fields to apply">
          <SettingsRow label="Division">
            <DivisionButtonGroup
              options={divisions.map((d) => ({ value: d, label: d }))}
              value={draft.division ?? ""}
              onChange={(v) => setDraft((d) => ({ ...d, division: v as TournamentDivision }))}
            />
          </SettingsRow>

          <SettingsRow label="Type">
            <ButtonGroup
              options={[
                { value: "standard", label: "Standard" },
                { value: "trial", label: "Trial" },
              ]}
              value={draft.event_type ?? ""}
              onChange={(v) => setDraft((d) => ({ ...d, event_type: v as "standard" | "trial" }))}
            />
          </SettingsRow>

          <SettingsRow label="Format">
            <ButtonGroup
              options={formatOptions()}
              value={draft.format === undefined ? "" : (draft.format ?? NO_FORMAT)}
              onChange={(v) =>
                setDraft((d) => ({ ...d, format: v === NO_FORMAT ? null : (v as EventFormat) }))
              }
            />
          </SettingsRow>

          <SettingsRow label="Impound">
            <ButtonGroup
              options={ON_OFF}
              value={onOff(draft.has_impound)}
              onChange={(v) => setDraft((d) => ({ ...d, has_impound: v === "on" }))}
            />
          </SettingsRow>

          <SettingsRow label="Self-schedule">
            <ButtonGroup
              options={ON_OFF}
              value={onOff(draft.has_self_schedule)}
              onChange={(v) => setDraft((d) => ({ ...d, has_self_schedule: v === "on" }))}
            />
          </SettingsRow>

          <SettingsRow
            label="Season defaults"
            helper="Saves this season's format, impound, and self-schedule to each selected event."
            last
          >
            <Tooltip
              variant={seasonEventsError ? "error" : "info"}
              message={
                seasonEventsError ?? (seasonEvents && !anySeasonDefaults ? NO_SEASON_DEFAULTS : "")
              }
              showIcon={false}
            >
              <Button
                type="button"
                variant="secondary"
                size="sm"
                loading={resetting}
                disabled={!anySeasonDefaults || resetting || saving}
                onClick={handleResetToDefaults}
                style={{ whiteSpace: "nowrap" }}
              >
                Reset to defaults
              </Button>
            </Tooltip>
          </SettingsRow>
        </SettingsSection>

        {!isSimpleMode(addableTracks) && (
          <SettingsSection title="Tracks">
            <div style={{ padding: "20px 0" }}>
              <div style={{ display: "flex", gap: "8px" }}>
                <Popover
                  trigger={
                    <Button type="button" variant="secondary" size="sm" fullWidth>
                      <IconPlus size={12} /> Add track
                    </Button>
                  }
                  items={addableTracks}
                  getKey={(t) => t.id}
                  renderLabel={(t) => t.name}
                  emptyMessage="No tracks exist yet in this tournament."
                  onSelect={addTrack}
                  width={280}
                />
                <Popover
                  trigger={
                    <Button type="button" variant="secondary" size="sm" fullWidth>
                      <IconMinus size={12} /> Remove track
                    </Button>
                  }
                  items={attachedTracks}
                  getKey={(t) => t.id}
                  renderLabel={(t) => t.name}
                  emptyMessage="None of the selected events are on a track."
                  onSelect={removeTrack}
                  width={280}
                />
              </div>

              {(pendingAddTracks.length > 0 || pendingRemoveTracks.length > 0) && (
                <div
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    gap: "6px",
                    marginTop: "10px",
                  }}
                >
                  {pendingAddTracks.map((t) => (
                    <DiffRow
                      key={t.id}
                      label={<DiffBadge sign="+">{t.name}</DiffBadge>}
                      onUndo={() =>
                        setTracksToAdd((prev) => new Set([...prev].filter((id) => id !== t.id)))
                      }
                    />
                  ))}
                  {pendingRemoveTracks.map((t) => (
                    <DiffRow
                      key={t.id}
                      label={<DiffBadge sign="-">{t.name}</DiffBadge>}
                      onUndo={() =>
                        setTracksToRemove((prev) => new Set([...prev].filter((id) => id !== t.id)))
                      }
                    />
                  ))}
                </div>
              )}

              <p
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "12px",
                  color: "var(--color-text-tertiary)",
                  marginTop: "8px",
                }}
              >
                Removing a track leaves any shifts on it attached — detach those below if you meant
                to drop them too.
              </p>
            </div>
          </SettingsSection>
        )}

        <SettingsSection title="Shifts">
          <div style={{ padding: "20px 0" }}>
            <div style={{ display: "flex", gap: "8px" }}>
              <Popover
                trigger={
                  <Button type="button" variant="secondary" size="sm" fullWidth>
                    <IconPlus size={12} /> Add shift
                  </Button>
                }
                items={allShifts ?? []}
                getKey={(s) => s.id}
                renderLabel={(s) => shiftLabel(s, trackNames)}
                emptyMessage="No shifts exist yet in this tournament."
                onSelect={addShift}
                width={280}
              />
              <Popover
                trigger={
                  <Button type="button" variant="secondary" size="sm" fullWidth>
                    <IconMinus size={12} /> Remove shift
                  </Button>
                }
                items={attachedShifts}
                getKey={(s) => s.id}
                renderLabel={(s) => shiftLabel(s, trackNames)}
                emptyMessage="None of the selected events have a shift attached."
                onSelect={removeShift}
                width={280}
              />
            </div>

            {(pendingAddShifts.length > 0 || pendingRemoveShifts.length > 0) && (
              <div
                style={{ display: "flex", flexDirection: "column", gap: "6px", marginTop: "10px" }}
              >
                {pendingAddShifts.map((s) => (
                  <DiffRow
                    key={s.id}
                    label={shiftLabel(s, trackNames, "+")}
                    onUndo={() =>
                      setShiftsToAdd((prev) => new Set([...prev].filter((id) => id !== s.id)))
                    }
                  />
                ))}
                {pendingRemoveShifts.map((s) => (
                  <DiffRow
                    key={s.id}
                    label={shiftLabel(s, trackNames, "-")}
                    onUndo={() =>
                      setShiftsToRemove((prev) => new Set([...prev].filter((id) => id !== s.id)))
                    }
                  />
                ))}
              </div>
            )}

            <p
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "12px",
                color: "var(--color-text-tertiary)",
                marginTop: "8px",
              }}
            >
              Adding a shift also adds its track to the event; removing one never takes the track
              away.
            </p>
          </div>
        </SettingsSection>

        <SettingsSection title="Staffing">
          <div style={{ padding: "20px 0" }}>
            {/* Popover forms, like the Add/Remove buttons above: the track,
                role and count only say what to stage, so they live inside
                the step that stages it rather than as loose fields that look
                like edits but mark nothing as changed. */}
            <div style={{ display: "flex", gap: "8px" }}>
              <FormPopover
                align="left"
                width={300}
                trigger={
                  <Button type="button" variant="secondary" size="sm" fullWidth>
                    <IconPlus size={12} /> Set staffing
                  </Button>
                }
              >
                {(close) => (
                  <NeedForm
                    mode="set"
                    tracks={addableTracks}
                    roles={roles}
                    onSubmit={(change) => {
                      setNeed(change);
                      close();
                    }}
                    onCancel={close}
                  />
                )}
              </FormPopover>
              <FormPopover
                width={300}
                trigger={
                  <Button type="button" variant="secondary" size="sm" fullWidth>
                    <IconMinus size={12} /> Remove staffing
                  </Button>
                }
              >
                {(close) => (
                  <NeedForm
                    mode="remove"
                    tracks={addableTracks}
                    roles={roles}
                    onSubmit={(change) => {
                      removeNeed(change);
                      close();
                    }}
                    onCancel={close}
                  />
                )}
              </FormPopover>
            </div>

            {(needsToSet.size > 0 || needsToRemove.size > 0) && (
              <div
                style={{ display: "flex", flexDirection: "column", gap: "6px", marginTop: "10px" }}
              >
                {[...needsToSet.entries()].map(([key, change]) => (
                  <DiffRow
                    key={key}
                    label={<DiffBadge sign="+">{needLabel(change)}</DiffBadge>}
                    onUndo={() =>
                      setNeedsToSet((prev) => {
                        const next = new Map(prev);
                        next.delete(key);
                        return next;
                      })
                    }
                  />
                ))}
                {[...needsToRemove.entries()].map(([key, change]) => (
                  <DiffRow
                    key={key}
                    label={<DiffBadge sign="-">{needLabel(change)}</DiffBadge>}
                    onUndo={() =>
                      setNeedsToRemove((prev) => {
                        const next = new Map(prev);
                        next.delete(key);
                        return next;
                      })
                    }
                  />
                ))}
              </div>
            )}

            <p
              style={{
                fontFamily: "var(--font-sans)",
                fontSize: "12px",
                color: "var(--color-text-tertiary)",
                marginTop: "8px",
              }}
            >
              Set adds the role or age rule, or overwrites its count. Events not on the track are
              skipped.
            </p>
          </div>
        </SettingsSection>

        {results && (
          <MassResultsCard
            results={results.map((r) => ({
              key: r.event.id,
              label: eventNameWithDivision(r.event),
              error: r.error,
              notes: r.notes,
            }))}
          />
        )}
      </div>
    </DockedPanel>
  );
}

/**
 * One staffing change, staged from a popover: which track, which role, and
 * (for a set) how many. Holds its own state, so every open starts clean and
 * nothing here counts as a change until the TD confirms it.
 */
function NeedForm({
  mode,
  tracks,
  roles,
  onSubmit,
  onCancel,
}: {
  mode: "set" | "remove";
  tracks: TournamentTrack[];
  roles: Role[];
  onSubmit: (change: NeedChange) => void;
  onCancel: () => void;
}) {
  const [trackId, setTrackId] = useState<number | null>(null);
  const options = staffingOptions(roles);
  const [key, setKey] = useState<string | null>(null);
  const option = options.find((o) => staffingKey(o) === key) ?? null;
  const [count, setCount] = useState("1");
  const valid = trackId !== null && option !== null && (mode === "remove" || Number(count) >= 1);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
      {/* Fills itself in and locks when there is one track to pick. */}
      <TrackPicker
        label="Track"
        size="sm"
        fullWidth
        value={trackId}
        onChange={setTrackId}
        tracks={tracks}
      />
      <div style={{ display: "flex", gap: "8px", alignItems: "flex-end" }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <Dropdown
            label="Role or age"
            value={key ?? ""}
            onChange={setKey}
            options={["Roles", "Age, any role"].map((group) => ({
              group,
              options: options
                .filter((o) => staffingGroup(o) === group)
                .map((o) => ({ value: staffingKey(o), label: o.label })),
            }))}
            placeholder="Select one"
            size="sm"
            fullWidth
          />
        </div>
        {mode === "set" && (
          <Input
            label="Count"
            size="sm"
            charset="numeric"
            value={count}
            onChange={(e) => setCount(e.target.value)}
            style={{ width: "64px" }}
          />
        )}
      </div>
      <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px", marginTop: "4px" }}>
        <Button type="button" variant="secondary" size="sm" onClick={onCancel}>
          Cancel
        </Button>
        <Button
          type="button"
          variant="primary"
          size="sm"
          disabled={!valid}
          onClick={() =>
            valid &&
            onSubmit({
              trackId: trackId!,
              option: option!,
              ...(mode === "set" ? { count: Number(count) } : {}),
            })
          }
        >
          {mode === "set" ? "Set" : "Remove"}
        </Button>
      </div>
    </div>
  );
}
