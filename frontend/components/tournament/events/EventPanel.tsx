"use client";

import { startTransition, useEffect, useMemo, useRef, useState } from "react";
import { DockedPanel } from "@/components/layout/DockedPanel";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { CreateShiftForm } from "@/components/tournament/events/CreateShiftForm";
import { DeleteEventModal } from "@/components/tournament/events/DeleteEventModal";
import { EventPanelConfigModal } from "@/components/tournament/events/EventPanelConfigModal";
import {
  type DraftTrackDetail,
  EventLocations,
  EventStaffing,
} from "@/components/tournament/events/EventTrackDetails";
import { PENDING_TRACK_NOTE, pendingTracks } from "@/components/tournament/PendingTrackBanner";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ButtonGroup } from "@/components/ui/ButtonGroup";
import { Card } from "@/components/ui/Card";
import { ChecklistPopover } from "@/components/ui/ChecklistPopover";
import { ChipInput } from "@/components/ui/ChipInput";
import { Combobox } from "@/components/ui/Combobox";
import { DivisionButtonGroup } from "@/components/ui/DivisionButtonGroup";
import { FloatingSaveBar } from "@/components/ui/FloatingSaveBar";
import { FormPopover } from "@/components/ui/FormPopover";
import { IconCalendar, IconEye, IconPlus, IconTrash, IconX } from "@/components/ui/Icons";
import { Switch } from "@/components/ui/Switch";
import { Tooltip } from "@/components/ui/Tooltip";
import {
  ApiError,
  type Assignment,
  assignmentsApi,
  type CanonicalEvent,
  displayConfigApi,
  type EventFormat,
  type EventTrackDetail,
  type Role,
  type TournamentBuilding,
  type TournamentDivision,
  type TournamentEvent,
  type TournamentEventInput,
  type TournamentShift,
  type TournamentTrack,
  tournamentEventsApi,
} from "@/lib/api";
import { ensureBuildingOnTrack, ensureRooms } from "@/lib/buildings";
import { EVENT_PANEL } from "@/lib/displayConfigSurfaces";
import { toTrackDetailInput } from "@/lib/eventTrackDetails";
import {
  formatOptions,
  NO_FORMAT,
  NO_SEASON_DEFAULTS,
  SEASON_FIELDS,
  type SeasonDefaults,
  seasonDefaultsFor,
  useSeasonEvents,
} from "@/lib/seasonDefaults";
import { formatTime, toDateInput, zoneHint } from "@/lib/timeFormat";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";
import { isSimpleMode, soleTrackOf, useTournament } from "@/lib/useTournament";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

// Exported so the caller registering this panel in the layout slot reserves
// exactly the width the panel itself renders at.
export const EVENT_PANEL_WIDTH = 600;

interface EventDraft {
  eventText: string;
  event_id: number | null;
  name: string | null;
  division: TournamentDivision | null;
  event_type: "standard" | "trial";
  format: EventFormat | null;
  has_impound: boolean;
  has_self_schedule: boolean;
  // The tracks this event runs on, each with where it happens there and how
  // many of each role it wants. Not derived from its shifts: a cosmetic track
  // (Test Writing) has none by construction, so an event that belongs to one
  // can only say so outright.
  //
  // This one field replaced the old trackIds *and* the flat building/room/
  // floor/volunteers_needed, because on the wire it is one whole-set value —
  // see lib/eventTrackDetails.
  trackDetails: DraftTrackDetail[];
}

/** `soleTrackId` puts a new event on a simple tournament's only track. */
function draftFromEvent(event: TournamentEvent | null, soleTrackId: number | null): EventDraft {
  if (!event && soleTrackId !== null) {
    return {
      ...draftFromEvent(null, null),
      trackDetails: [
        { track_id: soleTrackId, building_id: null, floor: null, room_names: [], needs: [] },
      ],
    };
  }
  return {
    eventText: event?.event?.name ?? event?.name ?? "",
    event_id: event?.event_id ?? null,
    name: event?.name ?? null,
    division: event?.division ?? null,
    event_type: event?.event_type ?? "standard",
    format: event?.format ?? null,
    has_impound: event?.has_impound ?? false,
    has_self_schedule: event?.has_self_schedule ?? false,
    // Sorted on both levels so the isDirty JSON compare comes out stable —
    // the server has no guaranteed order for either list, and an unsorted
    // round trip would leave an untouched panel reading as dirty.
    trackDetails: (event?.track_details ?? [])
      .map((read) => {
        const { room_ids: _, ...detail } = toTrackDetailInput(read);
        return {
          ...detail,
          building_id: read.building_id,
          room_names: read.rooms.map((room) => room.name),
        };
      })
      .sort((a, b) => a.track_id - b.track_id)
      .map((d) => ({ ...d, needs: [...(d.needs ?? [])].sort((x, y) => x.role_id - y.role_id) })),
  };
}

/** Same event, ignoring list order — the server guarantees none, so a
 *  reordered round trip mustn't read as a change. A false "changed" only
 *  costs a redundant push, so inner lists are left as they come. */
function sameEvent(a: TournamentEvent, b: TournamentEvent): boolean {
  const norm = (e: TournamentEvent) =>
    JSON.stringify({
      ...e,
      shifts: [...e.shifts].sort((x, y) => x.id - y.id),
      tracks: [...e.tracks].sort((x, y) => x.id - y.id),
      track_details: [...e.track_details].sort((x, y) => x.track_id - y.track_id),
    });
  return norm(a) === norm(b);
}

interface EventPanelProps {
  tournamentId: number;
  /** null = creating a new event. */
  event: TournamentEvent | null;
  locked: boolean;
  onClose: () => void;
  onSaved: (event: TournamentEvent) => void;
  onDeleted: (id: number) => void;
  /** Catalogs, loaded once by the page — the panel remounts per event, so
   *  fetching them here re-requested all three on every arrow press. */
  canonicalEvents: CanonicalEvent[];
  allShifts: TournamentShift[] | null;
  tracks: TournamentTrack[];
  buildings: TournamentBuilding[];
  roles: Role[];
  /** A shift created from this panel, for the page's catalog. */
  onShiftCreated: (shift: TournamentShift) => void;
  /** A building created or tagged from this panel, likewise. */
  onBuildingSaved: (building: TournamentBuilding) => void;
  /** Lets the owning table block selection changes while this panel is dirty. */
  onDirtyChange?: (dirty: boolean) => void;
  /** Prev/next through the table's current filtered/sorted order — omit both to hide the controls (e.g. while creating a new event, or editing several at once). */
  onPrev?: () => void;
  onNext?: () => void;
  hasPrev?: boolean;
  hasNext?: boolean;
}

export function EventPanel({
  tournamentId,
  event,
  locked,
  onClose,
  onSaved,
  onDeleted,
  onDirtyChange,
  onPrev,
  onNext,
  hasPrev,
  hasNext,
  canonicalEvents,
  allShifts,
  tracks,
  buildings,
  roles,
  onShiftCreated,
  onBuildingSaved,
}: EventPanelProps) {
  const { selectedTournament, timeZone } = useTournament();
  const divisions = selectedTournament?.division ?? [];
  const { guard } = useUnsavedChanges();

  // The event this panel is editing. Starts as `event` (null for "new"),
  // and becomes the real row once a create lands — so the Shifts section
  // can appear without closing the panel.
  const [current, setCurrent] = useState<TournamentEvent | null>(event);
  const soleTrackId = soleTrackOf(tracks)?.id ?? null;
  const [draft, setDraft] = useState<EventDraft>(() => draftFromEvent(event, soleTrackId));

  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | undefined>(undefined);
  const [showDelete, setShowDelete] = useState(false);
  const [shiftError, setShiftError] = useState<string | undefined>(undefined);

  // This viewer's hidden tracks for the location and staffing section, read
  // the way MemberPanel reads its own surface. Bumped on save so the open
  // panel picks up the change without closing.
  const [hiddenItems, setHiddenItems] = useState<string[]>([]);
  const [showConfigModal, setShowConfigModal] = useState(false);
  const [configKey, setConfigKey] = useState(0);
  useEffect(() => {
    displayConfigApi
      .get(tournamentId)
      .then((config) => startTransition(() => setHiddenItems(config?.[EVENT_PANEL]?.hidden ?? [])))
      .catch(() => {});
  }, [tournamentId, configKey]);
  // "track:3" is the surface's own vocabulary — the keys the modal writes.
  const hiddenTrackIds = useMemo(
    () =>
      new Set(
        hiddenItems
          .filter((item) => item.startsWith("track:"))
          .map((item) => Number(item.slice("track:".length)))
          .filter((id) => Number.isInteger(id)),
      ),
    [hiddenItems],
  );

  const isNew = current === null;
  // For a new event this compares against the blank default draft, so an
  // untouched "New event" panel reads as clean — closing it needs no
  // confirmation until the user actually types something.
  const isDirty = useMemo(
    () => JSON.stringify(draft) !== JSON.stringify(draftFromEvent(current, soleTrackId)),
    [draft, current, soleTrackId],
  );

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  // The list's copy can be stale (a collaborator's edit), so the panel reads
  // its own row on open and whenever the tab regains focus. Applied only while
  // the draft is untouched — a ref, since the response lands after render.
  const dirtyRef = useRef(isDirty);
  useEffect(() => {
    dirtyRef.current = isDirty;
  });
  // The page's copy changing under an open panel (an edit made elsewhere on
  // the page) flows in here too. `current` always follows; the draft only
  // while untouched, so a half-typed edit is never overwritten.
  const seenEventRef = useRef(event);
  useEffect(() => {
    if (seenEventRef.current === event) return;
    seenEventRef.current = event;
    if (!event) return;
    setCurrent(event);
    if (!dirtyRef.current) setDraft(draftFromEvent(event, soleTrackId));
  }, [event, soleTrackId]);
  // Tracks can load after a new event's panel opens, and simple mode has no
  // Tracks row to pick one, so the draft takes the sole track then.
  useEffect(() => {
    if (current || soleTrackId === null) return;
    setDraft((d) =>
      d.trackDetails.length > 0
        ? d
        : { ...d, trackDetails: draftFromEvent(null, soleTrackId).trackDetails },
    );
  }, [current, soleTrackId]);
  const eventId = event?.id ?? null;
  const [refreshKey, setRefreshKey] = useState(0);
  useRefetchOnFocus(() => setRefreshKey((k) => k + 1), eventId !== null);

  const [assignments, setAssignments] = useState<Assignment[] | null>(null);
  useEffect(() => {
    if (eventId === null) return;
    let active = true;
    assignmentsApi
      .list(tournamentId, { eventId })
      .then((rows) => {
        if (active) setAssignments(rows);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [tournamentId, eventId, refreshKey]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: a new onSaved per page render must not refetch
  useEffect(() => {
    if (eventId === null) return;
    let active = true;
    tournamentEventsApi
      .get(tournamentId, eventId)
      .then((fresh) => {
        if (!active || dirtyRef.current) return;
        // Unchanged is the usual answer. Pushing it anyway hands the caller a
        // new object, which re-rendered the whole assignments board per open.
        if (seenEventRef.current && sameEvent(seenEventRef.current, fresh)) return;
        setCurrent(fresh);
        setDraft(draftFromEvent(fresh, soleTrackId));
        onSaved(fresh);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
    // onSaved is deliberately left out: a new identity per page render must
    // not refetch.
  }, [tournamentId, eventId, refreshKey]);

  function patch(p: Partial<EventDraft>) {
    setDraft((d) => ({ ...d, ...p }));
  }

  function handleEventTextChange(text: string, matched: CanonicalEvent | null) {
    patch({ eventText: text, event_id: matched ? matched.id : null, name: matched ? null : text });
  }

  function patchSeason(p: Partial<SeasonDefaults>) {
    patch(p);
    setSetByTd((prev) => new Set([...prev, ...(Object.keys(p) as (keyof SeasonDefaults)[])]));
  }

  function buildPayload(trackDetails: EventTrackDetail[]): TournamentEventInput {
    return {
      name: draft.event_id ? null : draft.name?.trim() || null,
      division: draft.division,
      event_type: draft.event_type,
      ...seasonValues,
      event_id: draft.event_id,
      track_details: trackDetails,
    };
  }

  /**
   * Creates every typed-but-uncreated building and room, and returns the
   * drafts pointing at those buildings by id alongside the wire details.
   *
   * The same new name on two tracks is created once and reused for the
   * second, because `known` grows as it goes.
   */
  async function resolveDraftLocations(
    details: DraftTrackDetail[],
  ): Promise<{ drafts: DraftTrackDetail[]; wire: EventTrackDetail[] }> {
    const known = [...buildings];
    const remember = (building: TournamentBuilding) => {
      const at = known.findIndex((b) => b.id === building.id);
      if (at >= 0) known[at] = building;
      else known.push(building);
      onBuildingSaved(building);
    };
    const drafts: DraftTrackDetail[] = [];
    const wire: EventTrackDetail[] = [];
    for (const { new_building_name, room_names, ...detail } of details) {
      let building = known.find((b) => b.id === detail.building_id);
      const newName = new_building_name?.trim();
      if (newName) {
        building = await ensureBuildingOnTrack(tournamentId, newName, detail.track_id, known);
        remember(building);
      }
      let roomIds: number[] = [];
      if (building && room_names.length > 0) {
        const ensured = await ensureRooms(tournamentId, building, room_names);
        if (ensured.building.rooms !== building.rooms) remember(ensured.building);
        roomIds = ensured.roomIds;
      }
      const buildingId = building?.id ?? null;
      drafts.push({ ...detail, building_id: buildingId, new_building_name: null, room_names });
      const { building_id: _, ...wireDetail } = detail;
      wire.push({ ...wireDetail, room_ids: roomIds });
    }
    return { drafts, wire };
  }

  async function handleSave() {
    setSaving(true);
    setSaveError(undefined);
    try {
      const { drafts, wire } = await resolveDraftLocations(draft.trackDetails);
      // Point the draft at the new rows before the event save, so if that
      // save fails a retry reuses them instead of creating them again.
      setDraft((d) => ({ ...d, trackDetails: drafts }));
      const payload = buildPayload(wire);
      const saved = isNew
        ? await tournamentEventsApi.create(tournamentId, {
            ...payload,
            tournament_id: tournamentId,
          })
        : await tournamentEventsApi.update(tournamentId, current!.id, payload);
      setCurrent(saved);
      setDraft(draftFromEvent(saved, soleTrackId));
      onSaved(saved);
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : "Failed to save event.");
    } finally {
      setSaving(false);
    }
  }

  // Matched on the saved event, since the reset saves straight away. The rest
  // of the draft is kept, so an unsaved edit elsewhere survives it.
  const { seasonEvents, error: seasonEventsError } = useSeasonEvents(
    selectedTournament?.season_year ?? null,
  );
  const seasonDefaults = current && seasonEvents ? seasonDefaultsFor(current, seasonEvents) : null;

  // A new event shows its season defaults in the fields the TD hasn't set, and saves what it shows.
  const [setByTd, setSetByTd] = useState<ReadonlySet<keyof SeasonDefaults>>(new Set());
  const newEventDefaults = isNew && seasonEvents ? seasonDefaultsFor(draft, seasonEvents) : null;
  const seasonValues: SeasonDefaults = {
    format: draft.format,
    has_impound: draft.has_impound,
    has_self_schedule: draft.has_self_schedule,
  };
  if (newEventDefaults) {
    for (const field of SEASON_FIELDS) {
      if (!setByTd.has(field)) Object.assign(seasonValues, { [field]: newEventDefaults[field] });
    }
  }
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | undefined>(undefined);
  async function handleResetToDefaults() {
    if (!current || !seasonDefaults) return;
    setResetting(true);
    setResetError(undefined);
    try {
      const updated = await tournamentEventsApi.update(tournamentId, current.id, seasonDefaults);
      setCurrent(updated);
      setDraft((d) => ({
        ...d,
        format: updated.format,
        has_impound: updated.has_impound,
        has_self_schedule: updated.has_self_schedule,
      }));
      onSaved(updated);
    } catch (err) {
      setResetError(err instanceof ApiError ? err.message : "Failed to reset to defaults.");
    } finally {
      setResetting(false);
    }
  }

  // Discards the draft only — the panel stays open, matching the table's own
  // "Cancel" bar (the shifts page) rather than treating Cancel as a second Close.
  function handleCancel() {
    setDraft(draftFromEvent(current, soleTrackId));
    setSaveError(undefined);
  }

  // Shifts on a track this event is already on, minus the ones it holds.
  // Not every shift in the tournament: attaching one adds its track
  // server-side, so an unfiltered list would let an event join a track as a
  // side effect of picking a time. Add the track above first.
  const eligibleShifts = useMemo(() => {
    if (!allShifts || !current) return [];
    const attachedIds = new Set(current.shifts.map((s) => s.id));
    const eventTracks = new Set(current.tracks.map((t) => t.id));
    return allShifts.filter((s) => !attachedIds.has(s.id) && eventTracks.has(s.track_id));
  }, [allShifts, current]);

  // An event's shifts are a property of the event, set whole-set — there is
  // no attach/detach route left to call, so both directions are one PATCH.
  // Adding also pulls in the shift's track server-side; removing never
  // takes a track away.
  async function setShiftIds(shiftIds: number[]) {
    if (!current) return;
    setShiftError(undefined);
    try {
      const updated = await tournamentEventsApi.update(tournamentId, current.id, {
        shift_ids: shiftIds,
      });
      setCurrent(updated);
      setDraft(draftFromEvent(updated, soleTrackId));
      onSaved(updated);
    } catch (err) {
      setShiftError(err instanceof ApiError ? err.message : "Failed to update shifts.");
      throw err;
    }
  }

  async function handleAttachShift(shift: TournamentShift) {
    if (!current) return;
    await setShiftIds([...current.shifts.map((s) => s.id), shift.id]);
  }

  // The shift already exists on the backend by the time this runs — the
  // PATCH failing would orphan a created-but-unattached shift, but it stays
  // visible on the Shifts tab and in the Add-shift list either way.
  async function handleCreateAndAttachShift(shift: TournamentShift) {
    onShiftCreated(shift);
    await handleAttachShift(shift);
  }

  async function handleDetachShift(shiftId: number) {
    if (!current) return;
    await setShiftIds(current.shifts.filter((s) => s.id !== shiftId).map((s) => s.id)).catch(
      () => {},
    );
  }

  // Seeded from the event's own tracks, which the events GET already names —
  // the catalog fetch lands after mount, and chips showed raw ids until then.
  const trackNames = useMemo(
    () => new Map([...(current?.tracks ?? []), ...tracks].map((t) => [t.id, t.name])),
    [current, tracks],
  );
  const pendingTrackNames = useMemo(
    () => new Set(pendingTracks(tracks).map((t) => t.name)),
    [tracks],
  );
  // Advanced tournaments can have same-labeled shifts on different tracks
  // (the backend only forbids duplicates within a track), so the picker
  // needs the track to disambiguate; simple mode has exactly one track, so
  // naming it would be noise.
  const simple = isSimpleMode(tracks);

  // The backend refuses a *new* link to a pending-delete track but allows an
  // existing one to round-trip, so the picker offers exactly that: live
  // tracks, plus any the event already holds.
  const trackIds = useMemo(() => draft.trackDetails.map((d) => d.track_id), [draft.trackDetails]);
  const selectableTracks = useMemo(
    () => tracks.filter((t) => !t.is_archived || trackIds.includes(t.id)),
    [tracks, trackIds],
  );

  /** Adding a track starts it unplaced; removing one takes its location and
   *  its staffing needs with it, which is the point — they described an
   *  arrangement on a day this event no longer runs. */
  function toggleTrack(trackId: number) {
    patch({
      trackDetails: trackIds.includes(trackId)
        ? draft.trackDetails.filter((d) => d.track_id !== trackId)
        : [
            ...draft.trackDetails,
            { track_id: trackId, building_id: null, floor: null, room_names: [], needs: [] },
          ].sort((a, b) => a.track_id - b.track_id),
    });
  }

  // The competition days a new shift could land on: this event's own tracks.
  // The form picks between them, so several is fine — but a cosmetic track
  // has no dates and can hold no shift, and an unsaved track change isn't
  // attachable yet, so both are filtered out.
  const newShiftTracks = useMemo(
    () =>
      tracks.filter(
        (t) =>
          t.is_primary && !t.is_archived && (current?.tracks ?? []).some((et) => et.id === t.id),
      ),
    [tracks, current],
  );

  const categoryName = draft.event_id
    ? (canonicalEvents.find((e) => e.id === draft.event_id)?.category.name ??
      current?.event?.category.name)
    : undefined;
  // Set on the catalog by an admin, so read-only here, like the category.
  const relatedEvents = draft.event_id
    ? (canonicalEvents.find((e) => e.id === draft.event_id)?.related_events ??
      current?.event?.related_events ??
      [])
    : [];
  const firstShift = current?.shifts[0];
  const shiftZoneNote = firstShift
    ? zoneHint(timeZone, toDateInput(firstShift.start, timeZone))
    : null;

  return (
    <DockedPanel
      onClose={() => guard(onClose)}
      width={EVENT_PANEL_WIDTH}
      onPrev={onPrev}
      onNext={onNext}
      prevDisabled={!hasPrev}
      nextDisabled={!hasNext}
      // Nothing to configure with one track — its block is the whole section.
      headerActions={
        !simple && (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            title="Configure panel"
            onClick={() => setShowConfigModal(true)}
          >
            <IconEye size={14} />
          </Button>
        )
      }
      footer={
        !locked && (
          <FloatingSaveBar
            visible={isDirty}
            saving={saving}
            error={saveError}
            onSave={handleSave}
            onCancel={handleCancel}
          />
        )
      }
    >
      {/* Extra bottom padding only while the FloatingSaveBar is showing —
          it floats over the last 80-ish px of this scroll area, so without
          this the Danger Zone section would be unreachable while it's up. */}
      <div style={{ padding: `20px 28px ${!locked && isDirty ? "100px" : "20px"}` }}>
        <Card radius="lg" style={{ padding: "16px 20px", marginBottom: "24px" }}>
          <h2 style={{ fontFamily: "var(--font-serif)", fontSize: "22px" }}>
            {draft.eventText || (isNew ? "New event" : "Event")}
          </h2>
        </Card>

        <SettingsSection title="Details">
          <SettingsRow label="Event">
            <Combobox
              options={canonicalEvents}
              getId={(e) => e.id}
              getLabel={(e) => e.name}
              value={draft.eventText}
              onChange={handleEventTextChange}
              allowFreeText
              font="sans"
              locked={locked}
              placeholder="Search or type a custom event name"
            />
          </SettingsRow>

          {categoryName && (
            <SettingsRow label="Category">
              <span
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "14px",
                  color: "var(--color-text-secondary)",
                }}
              >
                {categoryName}
              </span>
            </SettingsRow>
          )}

          {relatedEvents.length > 0 && (
            <SettingsRow label="Related events">
              <span style={{ display: "flex", flexWrap: "wrap", gap: "4px" }}>
                {relatedEvents.map((r) => (
                  <Badge key={r.id} variant="default">
                    {r.name}
                  </Badge>
                ))}
              </span>
            </SettingsRow>
          )}

          <SettingsRow label="Division">
            <DivisionButtonGroup
              options={divisions.map((d) => ({ value: d, label: d }))}
              value={draft.division ?? ""}
              onChange={(v) => patch({ division: v as TournamentDivision })}
              locked={locked}
            />
          </SettingsRow>

          <SettingsRow label="Type">
            <ButtonGroup
              options={[
                { value: "standard", label: "Standard" },
                { value: "trial", label: "Trial" },
              ]}
              value={draft.event_type}
              onChange={(v) => patch({ event_type: v as "standard" | "trial" })}
              locked={locked}
            />
          </SettingsRow>

          <SettingsRow
            label="Format"
            helper={newEventDefaults ? "Starts from this season's events." : undefined}
          >
            <ButtonGroup
              options={formatOptions()}
              value={seasonValues.format ?? NO_FORMAT}
              onChange={(v) => patchSeason({ format: v === NO_FORMAT ? null : (v as EventFormat) })}
              locked={locked}
            />
          </SettingsRow>

          <SettingsRow label="Impound">
            <Switch
              checked={seasonValues.has_impound}
              onChange={(v) => patchSeason({ has_impound: v })}
              locked={locked}
            />
          </SettingsRow>

          <SettingsRow label="Self-schedule" last={simple && (isNew || locked)}>
            <Switch
              checked={seasonValues.has_self_schedule}
              onChange={(v) => patchSeason({ has_self_schedule: v })}
              locked={locked}
            />
          </SettingsRow>

          {!isNew && !locked && (
            <SettingsRow
              last={simple}
              label="Season defaults"
              helper="Saves this season's format, impound, and self-schedule to the event."
            >
              <Tooltip
                variant={resetError || seasonEventsError ? "error" : "info"}
                message={
                  resetError ??
                  seasonEventsError ??
                  (seasonEvents && !seasonDefaults ? NO_SEASON_DEFAULTS : "")
                }
                showIcon={false}
              >
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  loading={resetting}
                  disabled={!seasonDefaults || resetting}
                  onClick={handleResetToDefaults}
                  style={{ whiteSpace: "nowrap" }}
                >
                  Reset to defaults
                </Button>
              </Tooltip>
            </SettingsRow>
          )}

          {/* Adding a shift adds its track automatically; this is how an
              event reaches an undated track (Test Writing) that has no
              shifts to infer it from. */}
          {!simple && (
            <SettingsRow label="Tracks" last>
              <ChipInput
                value={trackIds.map((id) => trackNames.get(id) ?? String(id))}
                onChange={(names) =>
                  patch({
                    trackDetails: draft.trackDetails.filter((d) =>
                      names.includes(trackNames.get(d.track_id) ?? String(d.track_id)),
                    ),
                  })
                }
                variant="transparent"
                size="sm"
                disableInput
                locked={locked}
                fullWidth
                // A pending-delete track reads as a warning rather than a
                // normal chip: this event is one of the references holding it
                // there, which is not obvious from the name alone.
                getChipStatus={(name) => (pendingTrackNames.has(name) ? "warning" : "default")}
                getChipTooltip={(name) =>
                  pendingTrackNames.has(name) ? PENDING_TRACK_NOTE : undefined
                }
                addButton={
                  <ChecklistPopover
                    trigger={
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        iconOnly
                        title="Add track"
                        style={{ padding: 0, flexShrink: 0 }}
                      >
                        <IconPlus size={14} />
                      </Button>
                    }
                    items={selectableTracks}
                    getKey={(t) => t.id}
                    renderLabel={(t) => t.name}
                    isSelected={(t) => trackIds.includes(t.id)}
                    onToggle={(t) => toggleTrack(t.id)}
                    emptyMessage="No tracks yet."
                    width={280}
                  />
                }
              />
            </SettingsRow>
          )}
        </SettingsSection>

        <SettingsSection title="Location">
          <EventLocations
            details={draft.trackDetails}
            hiddenTrackIds={hiddenTrackIds}
            tracks={tracks}
            buildings={buildings}
            locked={locked}
            simple={simple}
            onChange={(trackDetails) => patch({ trackDetails })}
          />
        </SettingsSection>

        <SettingsSection title="Staffing">
          <EventStaffing
            details={draft.trackDetails}
            hiddenTrackIds={hiddenTrackIds}
            tracks={tracks}
            roles={roles}
            assignments={assignments}
            locked={locked}
            simple={simple}
            onChange={(trackDetails) => patch({ trackDetails })}
          />
        </SettingsSection>

        {/* Attaching a shift needs a real event id, so this only shows up
            once the event has been created — matches how the roles editor
            hides its Members tab for an unsaved role. */}
        {!isNew && current && (
          <SettingsSection title="Shifts">
            {/* Straight in the section, no SettingsRow: the row's label only
                repeated the section title, and its 60% control column left
                the shift labels truncating in a panel with room to spare. */}
            <div style={{ padding: "16px 0 20px" }}>
              {/* A list, not chips — shifts can share a label but differ
                  only by time, so each row needs room to show its own
                  start/end (condensed to time-of-day; the event's own
                  date is already shown above). */}
              {current.shifts.length > 0 && (
                <div
                  style={{
                    display: "flex",
                    flexDirection: "column",
                    gap: "6px",
                    marginBottom: current.shifts.length > 0 ? "10px" : "0",
                  }}
                >
                  {current.shifts.map((shift) => (
                    <div
                      key={shift.id}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: "8px",
                        padding: "8px 10px",
                        borderRadius: "var(--radius-md)",
                        border: "1px solid var(--color-border)",
                      }}
                    >
                      <div
                        style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}
                      >
                        <IconCalendar
                          size={13}
                          style={{ color: "var(--color-text-tertiary)", flexShrink: 0 }}
                        />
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
                        {/* Same badge, same place as the Add-shift popover:
                            labels only have to be unique within a track, so
                            two "Morning" rows are ambiguous without it. */}
                        {!simple && (
                          <Badge style={{ flexShrink: 0 }}>
                            {trackNames.get(shift.track_id) ?? ""}
                          </Badge>
                        )}
                        <span
                          style={{
                            fontFamily: "var(--font-mono)",
                            fontSize: "12px",
                            color: "var(--color-text-tertiary)",
                            flexShrink: 0,
                          }}
                        >
                          {formatTime(shift.start, timeZone)}–{formatTime(shift.end, timeZone)}
                        </span>
                      </div>
                      {!locked && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          iconOnly
                          title="Remove"
                          onClick={() => handleDetachShift(shift.id)}
                        >
                          <IconX size={12} />
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              )}
              {shiftZoneNote && (
                <p
                  style={{
                    fontFamily: "var(--font-sans)",
                    fontSize: "12px",
                    color: "var(--color-text-secondary)",
                    marginBottom: "10px",
                  }}
                >
                  {shiftZoneNote}
                </p>
              )}

              {!locked && (
                <div>
                  {(eligibleShifts.length > 0 || newShiftTracks.length > 0) && (
                    <ChecklistPopover
                      trigger={
                        <Button type="button" variant="dashed" size="xs" fullWidth>
                          <IconPlus size={11} /> Add shift
                        </Button>
                      }
                      items={eligibleShifts}
                      getKey={(s) => s.id}
                      renderLabel={(s) => (
                        <span
                          style={{ display: "flex", alignItems: "center", gap: "6px", minWidth: 0 }}
                        >
                          <span
                            style={{
                              overflow: "hidden",
                              textOverflow: "ellipsis",
                              whiteSpace: "nowrap",
                            }}
                          >
                            {s.label}
                          </span>
                          {!simple && (
                            <Badge style={{ flexShrink: 0 }}>
                              {trackNames.get(s.track_id) ?? ""}
                            </Badge>
                          )}
                        </span>
                      )}
                      onToggle={handleAttachShift}
                      isSelected={() => false}
                      width={280}
                      emptyMessage="No shifts left on this event's tracks — create one above."
                      // A new shift needs a track, and the form asks for
                      // one — but only from the tracks this event is
                      // already on, so creating a shift can't quietly move
                      // the event somewhere new.
                      header={
                        newShiftTracks.length > 0 && (
                          <FormPopover
                            width={280}
                            trigger={
                              <Button type="button" variant="secondary" size="sm" fullWidth>
                                <IconPlus size={12} /> New shift
                              </Button>
                            }
                          >
                            {(close) => (
                              <CreateShiftForm
                                tournamentId={tournamentId}
                                tracks={newShiftTracks}
                                showTrack={!simple}
                                onCreated={async (shift) => {
                                  await handleCreateAndAttachShift(shift);
                                  close();
                                }}
                                onCancel={close}
                              />
                            )}
                          </FormPopover>
                        )
                      }
                    />
                  )}
                  {/* No competition day on this event yet — the New shift
                        form above has no track to offer, so point at the
                        Tracks field instead of a dead-end popover. */}
                  {allShifts !== null &&
                    eligibleShifts.length === 0 &&
                    newShiftTracks.length === 0 && (
                      <p
                        style={{
                          fontFamily: "var(--font-sans)",
                          fontSize: "12px",
                          color: "var(--color-text-tertiary)",
                          marginTop: "8px",
                        }}
                      >
                        Add a competition day above, and save, to attach shifts from it.
                      </p>
                    )}
                </div>
              )}

              {shiftError && (
                <p
                  style={{
                    fontFamily: "var(--font-sans)",
                    fontSize: "12px",
                    color: "var(--color-danger)",
                    marginTop: "8px",
                  }}
                >
                  {shiftError}
                </p>
              )}
            </div>
          </SettingsSection>
        )}

        {!locked && !isNew && current && (
          <SettingsSection title="Danger Zone" variant="danger">
            <SettingsRow
              label="Delete event"
              helper="This also detaches every shift from it."
              last
              alignEnd
            >
              <Button
                type="button"
                variant="secondary"
                onClick={() => setShowDelete(true)}
                style={{ color: "var(--color-danger)" }}
              >
                <IconTrash size={13} /> Delete
              </Button>
            </SettingsRow>
          </SettingsSection>
        )}
      </div>

      {showDelete && current && (
        <DeleteEventModal
          tournamentId={tournamentId}
          events={[current]}
          onClose={() => setShowDelete(false)}
          onDeleted={() => {
            onDeleted(current.id);
            onClose();
          }}
        />
      )}
      {showConfigModal && (
        <EventPanelConfigModal
          tournamentId={tournamentId}
          onSaved={() => setConfigKey((key) => key + 1)}
          onClose={() => setShowConfigModal(false)}
        />
      )}
    </DockedPanel>
  );
}
