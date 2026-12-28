"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { AdminOwnerCell, ownerName } from "@/components/admin/AdminOwnerCell";
import { ADMIN_USER_PANEL_WIDTH, AdminUserPanel } from "@/components/admin/AdminUserPanel";
import { ManageTournamentModal } from "@/components/admin/ManageTournamentModal";
import { TournamentRequests } from "@/components/admin/TournamentRequests";
import { TournamentName } from "@/components/tournament/TournamentName";
import { seasonsOf, tournamentFilterFields } from "@/components/tournament/tournamentFilterFields";
import { Badge } from "@/components/ui/Badge";
import { BulkDeleteModal } from "@/components/ui/BulkDeleteModal";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { EmptyState } from "@/components/ui/EmptyState";
import { FilterBuilderModal } from "@/components/ui/FilterBuilderModal";
import { FilterButton } from "@/components/ui/FilterButton";
import { HoverCard } from "@/components/ui/HoverCard";
import {
  IconArchive,
  IconRestore,
  IconSearch,
  IconShield,
  IconTrash,
  IconTrophy,
} from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { PageHeader } from "@/components/ui/PageHeader";
import { ProgressRing } from "@/components/ui/ProgressRing";
import { SortButton } from "@/components/ui/SortButton";
import { SortModal } from "@/components/ui/SortModal";
import table from "@/components/ui/Table.module.css";
import { TabStrip } from "@/components/ui/TabStrip";
import {
  type AdminTournament,
  type AdminTournamentRequest,
  ApiError,
  adminTournamentsApi,
  type FilterGroup,
  tournamentsApi,
} from "@/lib/api";
import { emailUsageColor } from "@/lib/emailLimit";
import { matchesFilter } from "@/lib/filters/match";
import { countActiveConditions, emptyFilter, fieldMap } from "@/lib/filters/model";
import { rowActivation } from "@/lib/rowActivation";
import { type SortRule, sameSortRules, sortRows } from "@/lib/sorting";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDuration } from "@/lib/timeFormat";
import {
  formatDates,
  formatTrackDates,
  placeOf,
  placeOfShort,
  placeOfTrack,
  primaryTracks,
  stateAbbreviation,
  tournamentDisplayName,
} from "@/lib/tournamentDisplay";
import {
  DEFAULT_TOURNAMENT_SORT,
  TOURNAMENT_SORT_OPTIONS,
  TOURNAMENT_SORT_TIEBREAK,
  type TournamentSortField,
  tournamentSortTiebreak,
  tournamentSortValue,
} from "@/lib/tournamentSort";
import { useActionToast } from "@/lib/useActionToast";
import { useSetLayoutPanel } from "@/lib/useLayoutPanel";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";
import { useStepUp } from "@/lib/useStepUp";

// Fixed px wherever the content has a known maximum — a formatted date range,
// a count, a badge — and minmax() only where it is open-ended. The min half
// of each minmax is what stops a narrow window from squeezing a cell until it
// wraps; an `fr` track alone shrinks to nothing.
const COLUMNS = [
  "max-content", // name — fits the longest, which wraps past MAX_NAME_WIDTH
  "minmax(170px, 0.9fr)", // owner — avatar + gap eat ~32px before the name
  "minmax(180px, 1fr)", // venue — wraps rather than cutting off a long one
  "minmax(190px, 0.9fr)", // dates — wraps like venue
  "64px", // tracks
  "104px", // level
  "72px", // state
  "88px", // division
  "76px", // members
  "68px", // events
  "minmax(116px, max-content)", // emails
  "128px", // status
  "88px", // created
  "108px", // actions
].join(" ");

const MAX_NAME_WIDTH = 320;

// Mono is for data you compare down a column — the counts. Everything that
// reads as prose (owner, venue, dates) is sans, per the app's font split.
const NUM_CELL: React.CSSProperties = {
  fontFamily: "var(--font-mono)",
  fontSize: "12px",
  color: "var(--color-text-secondary)",
  textAlign: "center",
};

const TEXT_CELL: React.CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  color: "var(--color-text-secondary)",
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
  minWidth: 0,
};

const WRAP_CELL: React.CSSProperties = {
  ...TEXT_CELL,
  whiteSpace: "normal",
  overflowWrap: "break-word",
};

/** Every venue the tournament's tracks name, lowercased for search — by track
 *  because a multi-site tournament has no single venue of its own. */
function venueSearchText(tournament: AdminTournament): string {
  return tournament.tracks
    .flatMap((track) => [track.location, track.university?.name, track.university?.abbreviation])
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
}

/**
 * Where the tournament happens.
 *
 * A tournament's own `location`/`university` resolve only when it has exactly
 * one primary track — with two venues there is no single answer and the
 * backend leaves both null. So those rows say how many sites there are and
 * put the per-track detail behind a hover, rather than showing a blank cell.
 */
function VenueCell({ tournament }: { tournament: AdminTournament }) {
  const primary = primaryTracks(tournament);

  if (primary.length <= 1) {
    // Read the sole primary track rather than the tournament: the two say the
    // same thing, but only the track knows a missing venue means TBD.
    const [track] = primary;
    const place = track ? placeOfTrack(track, { short: true }) : placeOfShort(tournament);
    // Full name in the title — the abbreviation is for scanning the column,
    // not for hiding which university it is.
    const full = track ? placeOfTrack(track) : placeOf(tournament);
    return (
      <span style={WRAP_CELL} title={full ?? undefined}>
        {place ?? "—"}
      </span>
    );
  }

  return (
    <HoverCard
      width={260}
      content={
        <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          {primary.map((track) => (
            <div key={track.id} style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
              <span style={{ fontFamily: "var(--font-sans)", fontSize: "12px", fontWeight: 600 }}>
                {track.name}
              </span>
              <span
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "12px",
                  color: "var(--color-text-secondary)",
                }}
              >
                {placeOfTrack(track)}
              </span>
              <span
                style={{
                  fontFamily: "var(--font-mono)",
                  fontSize: "11px",
                  color: "var(--color-text-tertiary)",
                }}
              >
                {formatTrackDates(track)}
              </span>
            </div>
          ))}
        </div>
      }
    >
      <span
        style={{
          ...TEXT_CELL,
          borderBottom: "1px dotted var(--color-border-strong)",
          cursor: "help",
        }}
      >
        {primary.length} sites
      </span>
    </HoverCard>
  );
}

// Level is a fixed four-value enum; each gets a stable colour so the column
// can be read by shape rather than by reading every word.
const LEVEL_VARIANT: Record<string, "admin" | "confirmed" | "assigned" | "default"> = {
  nationals: "admin",
  state: "confirmed",
  regionals: "assigned",
  invitational: "default",
};

function divisionVariant(division: string) {
  if (division === "A") return "divisionA" as const;
  if (division === "B") return "divisionB" as const;
  return "divisionC" as const;
}

function TournamentRow({
  tournament,
  onOpenOwner,
  onManage,
  onArchive,
  onUnarchive,
  onDelete,
}: {
  tournament: AdminTournament;
  onOpenOwner: (userId: number) => void;
  onManage: () => void;
  onArchive: () => void;
  onUnarchive: () => void;
  onDelete: () => void;
}) {
  const primary = primaryTracks(tournament);

  // A new tab, so the admin keeps their place in this list. Site admins hold
  // every permission, so the overview opens whatever the tournament.
  function openTournament() {
    window.open(`/dashboard/tournaments/${tournament.id}/overview`, "_blank", "noopener");
  }

  // The owner link and the action buttons do their own thing.
  function fromOwnControl(e: React.MouseEvent) {
    return (e.target as HTMLElement).closest("button, a") !== null;
  }

  return (
    // Deliberately not dimmed. A dimmed row reads as "unavailable to you",
    // which is backwards here: an archived tournament is exactly the one an
    // admin is here to unarchive or purge. The Archived badge carries the state.
    <div
      className={table.row}
      onClick={(e) => {
        if (!fromOwnControl(e)) openTournament();
      }}
      onAuxClick={(e) => {
        if (e.button === 1 && !fromOwnControl(e)) openTournament();
      }}
      {...rowActivation(openTournament)}
      title="Open in a new tab"
      style={{ cursor: "pointer" }}
    >
      <span
        style={{
          fontFamily: "var(--font-sans)",
          fontSize: "13px",
          fontWeight: 500,
          maxWidth: `${MAX_NAME_WIDTH}px`,
          overflowWrap: "break-word",
        }}
      >
        <TournamentName
          name={tournamentDisplayName(tournament)}
          verified={tournament.is_verified}
        />
      </span>

      <AdminOwnerCell owner={tournament.owner} onOpen={onOpenOwner} />

      <VenueCell tournament={tournament} />

      <span style={WRAP_CELL}>
        {primary.length === 1
          ? formatTrackDates(primary[0])
          : (formatDates(tournament.dates) ?? "—")}
      </span>

      {/* Primary over total: a cosmetic track carries no dates or venue, so
          the two numbers explain an empty Venue or Dates cell. */}
      <span
        style={NUM_CELL}
        title={`${primary.length} primary of ${tournament.tracks.length} tracks`}
      >
        {primary.length}/{tournament.tracks.length}
      </span>

      <span style={{ display: "flex", justifyContent: "center" }}>
        <Badge variant={LEVEL_VARIANT[tournament.level] ?? "default"}>{tournament.level}</Badge>
      </span>
      <span style={{ display: "flex", justifyContent: "center" }}>
        <Badge variant="default" title={tournament.state}>
          {stateAbbreviation(tournament.state)}
        </Badge>
      </span>

      <span style={{ display: "flex", gap: "3px", justifyContent: "center", flexWrap: "wrap" }}>
        {tournament.division.length === 0 ? (
          <span style={NUM_CELL}>—</span>
        ) : (
          tournament.division.map((d) => (
            <Badge key={d} variant={divisionVariant(d)}>
              {d}
            </Badge>
          ))
        )}
      </span>

      <span style={NUM_CELL}>{tournament.volunteer_count}</span>
      <span style={NUM_CELL}>{tournament.event_count}</span>
      <span
        style={{
          ...NUM_CELL,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          gap: "6px",
        }}
        title="Used in the last 24 hours, of its limit"
      >
        {tournament.is_verified ? (
          <>
            <ProgressRing
              completed={tournament.emails_used}
              total={tournament.daily_email_limit}
              size={13}
              strokeWidth={16}
              color={emailUsageColor(tournament.emails_used, tournament.daily_email_limit)}
            />
            {tournament.emails_used.toLocaleString()}/
            {tournament.daily_email_limit.toLocaleString()}
          </>
        ) : (
          "—"
        )}
      </span>

      {/* Active was previously implied by the absence of an Archived badge,
          which left the cell blank for most rows. It's a state, so it says so. */}
      <span style={{ display: "flex", justifyContent: "center" }}>
        <Badge variant={tournament.is_archived ? "removed" : "confirmed"}>
          {tournament.is_archived ? "Archived" : "Active"}
        </Badge>
      </span>

      {/* Relative is what an admin actually reads this for ("made last week");
          the exact timestamp is one hover away rather than spending the column. */}
      <HoverCard
        width="fit"
        style={{ justifyContent: "center", width: "100%" }}
        content={
          // One line, in a card sized to it — dateStyle:"full" spells the
          // weekday and month out, which wrapped to two lines.
          <span style={{ fontFamily: "var(--font-sans)", fontSize: "12px", whiteSpace: "nowrap" }}>
            {new Date(tournament.created_at).toLocaleString("en-US", {
              weekday: "short",
              month: "short",
              day: "numeric",
              year: "numeric",
              hour: "numeric",
              minute: "2-digit",
            })}
          </span>
        }
      >
        <span
          style={{
            ...NUM_CELL,
            borderBottom: "1px dotted var(--color-border-strong)",
            cursor: "help",
          }}
        >
          {formatDuration(tournament.created_at)} ago
        </span>
      </HoverCard>

      <div style={{ display: "flex", justifyContent: "center", gap: "4px" }}>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          iconOnly
          disabled={tournament.is_archived}
          title={
            tournament.is_archived
              ? "Unarchive it to change its verification or email limit"
              : "Verification and email limit"
          }
          onClick={onManage}
        >
          <IconShield size={13} />
        </Button>
        {tournament.is_archived ? (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            title="Unarchive"
            onClick={onUnarchive}
          >
            <IconRestore size={13} />
          </Button>
        ) : (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            iconOnly
            title="Archive"
            onClick={onArchive}
          >
            <IconArchive size={13} />
          </Button>
        )}
        <Button
          type="button"
          variant="secondary"
          size="sm"
          iconOnly
          title="Delete tournament"
          onClick={onDelete}
        >
          <IconTrash size={13} style={{ color: "var(--color-danger)" }} />
        </Button>
      </div>
    </div>
  );
}

function AllTournaments({ onReviewed }: { onReviewed: () => void }) {
  const [tournaments, setTournaments] = useState<AdminTournament[] | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState("");
  // The dashboard's filters and sorts, shared with it rather than redefined.
  const [filter, setFilter] = useState<FilterGroup>(emptyFilter);
  const [sortRules, setSortRules] =
    useState<SortRule<TournamentSortField>[]>(DEFAULT_TOURNAMENT_SORT);
  const [showFilterModal, setShowFilterModal] = useState(false);
  const [showSortModal, setShowSortModal] = useState(false);

  const run = useActionToast();
  const { withStepUp, stepUpModal } = useStepUp();
  const [ownerUserId, setOwnerUserId] = useState<number | null>(null);
  const { setPanel, clearPanel } = useSetLayoutPanel();

  const [manageTarget, setManageTarget] = useState<AdminTournament | null>(null);
  const [archiveTarget, setArchiveTarget] = useState<AdminTournament | null>(null);
  const [unarchiveTarget, setUnarchiveTarget] = useState<AdminTournament | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<AdminTournament | null>(null);

  useEffect(() => {
    adminTournamentsApi
      .list()
      .then(setTournaments)
      .catch((err: unknown) => {
        setTournaments([]);
        setLoadError(err instanceof ApiError ? err.message : "Couldn't load tournaments.");
      });
  }, []);

  const filterFields = useMemo(
    () => tournamentFilterFields(seasonsOf(tournaments ?? []), { withStatus: true }),
    [tournaments],
  );
  const filterFieldMap = useMemo(() => fieldMap(filterFields), [filterFields]);

  const visible = useMemo(() => {
    const rows = tournaments ?? [];
    const query = search.trim().toLowerCase();
    const matching = rows.filter((t) => {
      if (!matchesFilter(t, filter, filterFieldMap)) return false;
      if (!query) return true;
      return (
        t.name.toLowerCase().includes(query) ||
        (t.short_name?.toLowerCase().includes(query) ?? false) ||
        ownerName(t.owner).toLowerCase().includes(query) ||
        (t.owner?.email.toLowerCase().includes(query) ?? false) ||
        venueSearchText(t).includes(query)
      );
    });
    return sortRows(matching, sortRules, tournamentSortValue, tournamentSortTiebreak);
  }, [tournaments, search, filter, filterFieldMap, sortRules]);

  /** Replaces one row in place — archive and unarchive both return the row. */
  function replaceRow(updated: { id: number }) {
    setTournaments((prev) =>
      (prev ?? []).map((t) => (t.id === updated.id ? { ...t, ...updated } : t)),
    );
  }

  function removeRows(ids: (number | string)[]) {
    setTournaments((prev) => (prev ?? []).filter((t) => !ids.includes(t.id)));
  }

  // Registered into the layout's panel slot rather than rendered here, so it
  // takes horizontal space beside the table instead of covering it.
  useEffect(() => {
    if (ownerUserId === null) {
      clearPanel();
      return;
    }
    setPanel(
      <AdminUserPanel userId={ownerUserId} onClose={() => setOwnerUserId(null)} />,
      ADMIN_USER_PANEL_WIDTH,
    );
  }, [ownerUserId, setPanel, clearPanel]);

  // Leaving the page has to drop the panel too — the slot lives in the layout
  // and would otherwise outlive the table that registered it.
  useEffect(() => clearPanel, [clearPanel]);

  const filterCount = countActiveConditions(filter);
  const isFiltered = search.trim() !== "" || filterCount > 0;

  return (
    <>
      {stepUpModal}

      {loadError && (
        <p
          style={{
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
            marginBottom: "10px",
          }}
        >
          {loadError}
        </p>
      )}

      <div style={{ display: "flex", gap: "10px", alignItems: "center", marginBottom: "16px" }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <Input
            placeholder="Search name, owner, or venue"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onClear={() => setSearch("")}
            icon={<IconSearch size={16} />}
            size="md"
            font="sans"
            variant="secondary"
            fullWidth
          />
        </div>
        <FilterButton
          count={filterCount}
          onOpen={() => setShowFilterModal(true)}
          onClear={() => setFilter(emptyFilter())}
          hotkey
        />
        <SortButton
          active={!sameSortRules(sortRules, DEFAULT_TOURNAMENT_SORT)}
          onOpen={() => setShowSortModal(true)}
          onReset={() => setSortRules(DEFAULT_TOURNAMENT_SORT)}
        />
      </div>

      {showFilterModal && (
        <FilterBuilderModal
          title="Filter tournaments"
          fields={filterFields}
          filter={filter}
          onApply={setFilter}
          onClose={() => setShowFilterModal(false)}
        />
      )}
      {showSortModal && (
        <SortModal
          title="Sort tournaments"
          fields={TOURNAMENT_SORT_OPTIONS}
          rules={sortRules}
          defaults={DEFAULT_TOURNAMENT_SORT}
          tiebreakLabel={TOURNAMENT_SORT_TIEBREAK}
          onApply={(next) => setSortRules(next as SortRule<TournamentSortField>[])}
          onClose={() => setShowSortModal(false)}
        />
      )}

      {tournaments === null ? (
        <LoadingState />
      ) : visible.length === 0 ? (
        <Card radius="lg" style={{ padding: "8px 12px" }}>
          <EmptyState
            icon={<IconTrophy size={26} />}
            title={isFiltered ? "No matching tournaments" : "No tournaments yet"}
            description={
              isFiltered
                ? "Try adjusting your search or filters."
                : "Nothing has been created on the platform."
            }
          />
        </Card>
      ) : (
        <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
          {/* One grid owns the tracks; header and rows are subgrids of it. */}
          <div
            className={table.table}
            style={{ gridTemplateColumns: COLUMNS, minWidth: "min-content" }}
          >
            <div ref={stickyHeader} className={table.header}>
              <span>Name</span>
              <span>Owner</span>
              <span>Venue</span>
              <span>Dates</span>
              <span style={{ textAlign: "center" }}>Tracks</span>
              <span style={{ textAlign: "center" }}>Level</span>
              <span style={{ textAlign: "center" }}>State</span>
              <span style={{ textAlign: "center" }}>Division</span>
              <span style={{ textAlign: "center" }}>Members</span>
              <span style={{ textAlign: "center" }}>Events</span>
              <span style={{ textAlign: "center" }}>Emails</span>
              <span style={{ textAlign: "center" }}>Status</span>
              <span style={{ textAlign: "center" }}>Created</span>
              <span style={{ textAlign: "center" }}>Actions</span>
            </div>

            {visible.map((t) => (
              <TournamentRow
                key={t.id}
                tournament={t}
                onOpenOwner={setOwnerUserId}
                onManage={() => setManageTarget(t)}
                onArchive={() => setArchiveTarget(t)}
                onUnarchive={() => setUnarchiveTarget(t)}
                onDelete={() => setDeleteTarget(t)}
              />
            ))}
          </div>
        </Card>
      )}

      {manageTarget && (
        <ManageTournamentModal
          tournament={manageTarget}
          onSaved={(changes) => {
            replaceRow({ id: manageTarget.id, ...changes });
            onReviewed();
          }}
          onClose={() => setManageTarget(null)}
        />
      )}

      {archiveTarget && (
        <ConfirmModal
          title="Archive tournament"
          confirmLabel="Archive"
          description={
            <>
              Archive <strong>{tournamentDisplayName(archiveTarget)}</strong>? It stays readable to
              its members but nothing in it can be changed while archived.
            </>
          }
          onConfirm={() =>
            run(`${tournamentDisplayName(archiveTarget)} archived`, () =>
              tournamentsApi.archive(archiveTarget.id).then(replaceRow),
            )
          }
          onClose={() => setArchiveTarget(null)}
        />
      )}

      {unarchiveTarget && (
        <ConfirmModal
          title="Unarchive tournament"
          variant="primary"
          confirmLabel="Unarchive"
          description={
            <>
              Unarchive <strong>{tournamentDisplayName(unarchiveTarget)}</strong>? Its members will
              be able to make changes again. A tournament past its end date stays out of the
              auto-archive job once you do this.
            </>
          }
          onConfirm={() =>
            run(`${tournamentDisplayName(unarchiveTarget)} unarchived`, () =>
              tournamentsApi.unarchive(unarchiveTarget.id).then(replaceRow),
            )
          }
          onClose={() => setUnarchiveTarget(null)}
        />
      )}

      {deleteTarget && (
        <BulkDeleteModal
          items={[deleteTarget]}
          noun="tournament"
          description={
            <>
              Delete <strong>{tournamentDisplayName(deleteTarget)}</strong>? This destroys its
              events, shifts, roles, forms, and every membership in it:{" "}
              {deleteTarget.volunteer_count} member
              {deleteTarget.volunteer_count === 1 ? "" : "s"} and {deleteTarget.event_count} event
              {deleteTarget.event_count === 1 ? "" : "s"}. This can&rsquo;t be undone.
            </>
          }
          onDelete={(t) =>
            run(`${tournamentDisplayName(t)} deleted`, () =>
              withStepUp(() => tournamentsApi.delete(t.id)),
            )
          }
          onClose={() => setDeleteTarget(null)}
          onDeleted={removeRows}
        />
      )}
    </>
  );
}

type Tab = "all" | "requests";

function AdminTournaments() {
  const [tab, setTab] = useState<Tab>(
    useSearchParams().get("tab") === "requests" ? "requests" : "all",
  );
  const [requests, setRequests] = useState<AdminTournamentRequest[] | null>(null);
  const [error, setError] = useState<string>();

  const loadRequests = useCallback(() => {
    adminTournamentsApi
      .requests()
      .then((loaded) => {
        setRequests(loaded);
        setError(undefined);
      })
      .catch((err: unknown) =>
        setError(err instanceof ApiError ? err.message : "Couldn't load requests."),
      );
  }, []);
  useEffect(loadRequests, [loadRequests]);
  useRefetchOnFocus(loadRequests);

  const pending = requests?.filter((r) => r.status === "pending").length ?? 0;

  return (
    <>
      <PageHeader heading="Tournaments" />
      <TabStrip<Tab>
        tabs={[
          { key: "all", label: "All" },
          { key: "requests", label: pending > 0 ? `Requests (${pending})` : "Requests" },
        ]}
        activeKey={tab}
        onChange={setTab}
      />
      {tab === "all" ? (
        <AllTournaments onReviewed={loadRequests} />
      ) : (
        <TournamentRequests requests={requests} error={error} onReviewed={loadRequests} />
      )}
    </>
  );
}

export default function AdminTournamentsPage() {
  return (
    <Suspense>
      <AdminTournaments />
    </Suspense>
  );
}
