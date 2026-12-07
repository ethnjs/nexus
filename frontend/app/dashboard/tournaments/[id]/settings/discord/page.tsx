"use client";

import { useParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { SettingsRow, SettingsSection } from "@/components/settings/SettingsRow";
import { DiscordBuildModal } from "@/components/tournament/settings/DiscordBuildModal";
import { SettingsPageHeader } from "@/components/tournament/settings/SettingsPageHeader";
import { Badge } from "@/components/ui/Badge";
import { Banner } from "@/components/ui/Banner";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ConfirmModal } from "@/components/ui/ConfirmModal";
import { Dropdown } from "@/components/ui/Dropdown";
import { EmptyState } from "@/components/ui/EmptyState";
import { IconDiscord, IconLock } from "@/components/ui/Icons";
import { Spinner } from "@/components/ui/Spinner";
import { Switch } from "@/components/ui/Switch";
import {
  ApiError,
  type DiscordCategoryGrouping,
  type DiscordLinkSettings,
  type DiscordTrackStatus,
  discordApi,
  type TournamentTrack,
} from "@/lib/api";
import { DISCORD_STAFF_GUIDE_URL } from "@/lib/docs";
import { useAuth } from "@/lib/useAuth";
import { useMyMembership } from "@/lib/useMyMembership";
import { useOneTimeParams } from "@/lib/useOneTimeParams";
import { useTournament } from "@/lib/useTournament";

const LEFT = "lobot left the server.";

const INSTALL_ERRORS: Record<string, string> = {
  owner_not_linked: `The server owner hasn't linked their Discord account to NEXUS. ${LEFT}`,
  no_permission: `You no longer have permission to add Discord servers. ${LEFT}`,
  tournament_archived: `This tournament is archived. ${LEFT}`,
  track_unavailable: `This track is being deleted or no longer exists. ${LEFT}`,
  guild_linked_elsewhere: "That Discord server is already linked to another track.",
  track_linked_elsewhere: `This track is linked to a different Discord server. Unlink it first. ${LEFT}`,
  discord_cancelled: "Adding lobot was cancelled in Discord.",
  start_tournament_archived: "This tournament is archived.",
  start_track_deleting: "This track is being deleted.",
  start_track_linked: "This track already has a Discord server.",
  discord_no_guild:
    "Discord didn't say which server lobot joined. If lobot was just removed from that server, wait a few seconds and try again.",
};

function installErrorMessage(code: string, owner: string | null): string {
  if (code === "owner_lacks_permission") {
    return `The server owner (${owner ?? "unknown"}) doesn't have Manage Tournament in this tournament. ${LEFT}`;
  }
  if (code === "owner_inactive") {
    return `The server owner's NEXUS account (${owner ?? "unknown"}) isn't active. ${LEFT}`;
  }
  return INSTALL_ERRORS[code] ?? "Something went wrong adding lobot. Try again.";
}

const GROUPING_OPTIONS = [
  { value: "building", label: "Building" },
  { value: "zone", label: "Zone" },
  { value: "category", label: "Event category" },
  { value: "format", label: "Format" },
];

const MERGE_HELPER =
  "Events that are the same catalog event in the same category share one channel, like #circuit-lab-bc.";
const BUILD_POLL_MS = 3000;
// A running build refreshes last_build_at every 30 s; one this quiet was interrupted.
// Matches STALE_BUILD_MINUTES in backend/app/core/discord/build.py.
const BUILD_STALE_MS = 2 * 60_000;
const GROUPING_HELPER =
  "Each building, zone, event category, or format gets a category of its events' channels, with a channel named for it for everyone with an event there.";

export default function DiscordSettingsPage() {
  return (
    <Suspense>
      <DiscordSettingsContent />
    </Suspense>
  );
}

function DiscordSettingsContent() {
  const params = useParams();
  const tournamentId = Number(params.id);
  const query = useOneTimeParams("linked", "error", "owner");
  const { user: currentUser } = useAuth();
  const { selectedTournament, tracks, isSimple, isArchived } = useTournament();
  const { membership, hasPermission, loading: membershipLoading } = useMyMembership();
  const canManageDiscord =
    currentUser?.role === "admin" || !!membership?.is_owner || hasPermission("manage_discord");

  const [statuses, setStatuses] = useState<Record<number, DiscordTrackStatus> | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [notice] = useState<{ variant: "success" | "error"; message: string } | null>(() => {
    if (query.error) {
      return { variant: "error", message: installErrorMessage(query.error, query.owner) };
    }
    if (Number(query.linked))
      return { variant: "success", message: "The Discord server is linked." };
    return null;
  });

  const trackIds = tracks.map((t) => t.id).join(",");
  // `tracks` is also empty while the tournament loads, so check it's this tournament's list.
  const noTracks = selectedTournament?.id === tournamentId && tracks.length === 0;
  useEffect(() => {
    if (!canManageDiscord || !trackIds) return;
    const ids = trackIds.split(",").map(Number);
    Promise.all(ids.map((id) => discordApi.status(tournamentId, id)))
      .then((rows) => setStatuses(Object.fromEntries(rows.map((row) => [row.track_id, row]))))
      .catch((e) => {
        if (e instanceof ApiError && e.status === 404) setUnavailable(true);
        else setLoadError(e instanceof ApiError ? e.message : "Couldn't load Discord settings.");
      });
  }, [tournamentId, trackIds, canManageDiscord]);

  if (membershipLoading) {
    return (
      <div style={{ display: "flex", justifyContent: "center", padding: "80px 0" }}>
        <Spinner size="lg" />
      </div>
    );
  }

  if (!canManageDiscord) {
    return (
      <div>
        <SettingsPageHeader page="discord" heading="Discord" />
        <Card radius="lg" style={{ padding: "8px" }}>
          <EmptyState
            icon={<IconLock size={28} />}
            title="No access"
            description="You need the manage Discord permission to view this page."
          />
        </Card>
      </div>
    );
  }

  return (
    <div>
      <SettingsPageHeader
        page="discord"
        heading="Discord"
        action={
          <Button
            variant="secondary"
            size="md"
            onClick={() => window.open(DISCORD_STAFF_GUIDE_URL, "_blank", "noopener,noreferrer")}
          >
            Discord guide
          </Button>
        }
      />

      {notice && (
        <div style={{ marginBottom: "16px" }}>
          <Banner variant={notice.variant} message={notice.message} />
        </div>
      )}
      {loadError && (
        <div style={{ marginBottom: "16px" }}>
          <Banner variant="error" message={loadError} />
        </div>
      )}

      {unavailable ? (
        <Card radius="lg" style={{ padding: "8px" }}>
          <EmptyState
            icon={<IconDiscord size={28} />}
            title="Discord isn't available"
            description="Discord isn't turned on for this NEXUS deployment."
          />
        </Card>
      ) : noTracks ? (
        <Card radius="lg" style={{ padding: "8px" }}>
          <EmptyState
            icon={<IconDiscord size={28} />}
            title="No tracks yet"
            description="Add a track in Settings → General, then link a Discord server to it here."
          />
        </Card>
      ) : statuses === null ? (
        !loadError && (
          <div style={{ display: "flex", justifyContent: "center", padding: "80px 0" }}>
            <Spinner size="lg" />
          </div>
        )
      ) : (
        tracks.map((track) => (
          <TrackDiscord
            key={track.id}
            tournamentId={tournamentId}
            track={track}
            title={isSimple ? "Tournament server" : track.name}
            status={statuses[track.id]}
            locked={isArchived}
            onChange={(status) => setStatuses((prev) => ({ ...prev, [status.track_id]: status }))}
          />
        ))
      )}
    </div>
  );
}

function layoutChangeCopy(change: Partial<DiscordLinkSettings>) {
  if (change.merge_divisions === true)
    return {
      title: "Turn on division merge?",
      description:
        "Within a few seconds, lobot will merge the divisions of each catalog event in the same category into one channel, like #circuit-lab-bc. Each merged channel will keep the messages of the division added first; the others will move to Archived, where only staff can see them.",
      confirmLabel: "Merge channels",
    };
  if (change.merge_divisions === false)
    return {
      title: "Turn off division merge?",
      description:
        "Within a few seconds, lobot will split each merged channel into one channel per division. The division added first will keep the merged channel and its messages; the others will get new channels.",
      confirmLabel: "Split channels",
    };
  const place = (
    GROUPING_OPTIONS.find((o) => o.value === change.category_grouping) ?? GROUPING_OPTIONS[0]
  ).label.toLowerCase();
  return {
    title: `Group channels by ${place}?`,
    description: `Within a few seconds, lobot will move every event channel into a category for its ${place}, each with a channel named for it. Old categories left empty will be deleted.`,
    confirmLabel: "Regroup channels",
  };
}

function TrackDiscord({
  tournamentId,
  track,
  title,
  status,
  locked,
  onChange,
}: {
  tournamentId: number;
  track: TournamentTrack;
  title: string;
  status: DiscordTrackStatus | undefined;
  locked: boolean;
  onChange: (status: DiscordTrackStatus) => void;
}) {
  const link = status?.link ?? null;
  const [draft, setDraft] = useState<DiscordLinkSettings>({
    merge_divisions: link?.merge_divisions ?? false,
    category_grouping: link?.category_grouping ?? "building",
  });
  const [saveError, setSaveError] = useState<string | null>(null);
  const [unlinking, setUnlinking] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const building =
    link?.last_build_status === "running" &&
    link.last_build_at !== null &&
    now - new Date(link.last_build_at).getTime() < BUILD_STALE_MS;
  // The backend stopped mid-build, so the build never recorded how it ended.
  const interrupted = link?.last_build_status === "running" && !building;

  // A build runs in the background; poll until it finishes.
  useEffect(() => {
    if (!building) return;
    const interval = setInterval(() => {
      setNow(Date.now());
      discordApi
        .status(tournamentId, track.id)
        .then(onChange)
        .catch(() => {});
    }, BUILD_POLL_MS);
    return () => clearInterval(interval);
  }, [building, tournamentId, track.id, onChange]);

  function install() {
    window.location.assign(discordApi.installUrl(tournamentId, track.id, draft));
  }

  async function save(change: Partial<DiscordLinkSettings>) {
    const previous = draft;
    setDraft({ ...draft, ...change });
    setSaveError(null);
    if (!link) return;
    try {
      onChange(await discordApi.update(tournamentId, track.id, change));
    } catch (e) {
      setDraft(previous);
      setSaveError(e instanceof ApiError ? e.message : "Couldn't save. Try again.");
    }
  }

  // On a built server either setting regroups every channel within seconds, so it's confirmed.
  const [confirming, setConfirming] = useState<Partial<DiscordLinkSettings> | null>(null);
  function request(change: Partial<DiscordLinkSettings>) {
    if (link?.built_at) setConfirming(change);
    else save(change);
  }

  const settingsRows = (
    <>
      <SettingsRow label="Division merge" helper={MERGE_HELPER} alignEnd>
        <Switch
          checked={draft.merge_divisions}
          onChange={(merge_divisions) => request({ merge_divisions })}
          locked={locked}
        />
      </SettingsRow>
      <SettingsRow label="Categories by" helper={GROUPING_HELPER} alignEnd>
        <Dropdown
          options={GROUPING_OPTIONS}
          value={draft.category_grouping}
          onChange={(value) => request({ category_grouping: value as DiscordCategoryGrouping })}
          width={160}
          variant="secondary"
          locked={locked}
        />
      </SettingsRow>
    </>
  );

  if (!link) {
    return (
      <SettingsSection title={title}>
        {settingsRows}
        <SettingsRow
          label="Add to Discord"
          helper="Pick a server in Discord. Its owner must have linked their Discord account to NEXUS and have the Manage Tournament permission in this tournament. Adding lobot won't change anything in the server until you build it."
          last
          alignEnd
        >
          <Button variant="primary" onClick={install} disabled={locked}>
            <IconDiscord variant="inverse" /> Add to Discord
          </Button>
        </SettingsRow>
      </SettingsSection>
    );
  }

  const removed = link.bot_removed_at !== null;
  return (
    <SettingsSection title={title}>
      <SettingsRow
        label="Server"
        helper={link.installed_by_name ? `Added by ${link.installed_by_name}` : undefined}
        alignEnd
        contentStyle={{
          alignItems: "center",
          gap: "8px",
        }}
      >
        <span style={{ fontFamily: "var(--font-sans)", fontSize: "14px", fontWeight: 600 }}>
          {link.guild_name ?? link.guild_id}
        </span>
        {removed ? (
          <Badge variant="removed">lobot removed</Badge>
        ) : building ? (
          <Badge variant="pending">Building…</Badge>
        ) : link.built_at ? (
          <Badge variant="confirmed">Built</Badge>
        ) : (
          <Badge variant="pending">Not built yet</Badge>
        )}
      </SettingsRow>
      {removed && (
        <div style={{ margin: "12px 0" }}>
          <Banner
            variant="warning"
            message="lobot was removed from this server, or the server was deleted, so syncing has stopped. Add lobot back to resume, or unlink to use a different server."
            action={
              <Button size="sm" variant="secondary" onClick={install} disabled={locked}>
                Add lobot back
              </Button>
            }
          />
        </div>
      )}
      {link.last_build_error && !building && (
        <div style={{ margin: "12px 0" }}>
          <Banner variant="error" message={`Last build failed: ${link.last_build_error}`} />
        </div>
      )}
      {interrupted && !removed && (
        <div style={{ margin: "12px 0" }}>
          <Banner
            variant="warning"
            message="The last build stopped before it finished. Run it again to pick up where it left off."
          />
        </div>
      )}
      {link.last_sync_error ? (
        <div style={{ margin: "12px 0" }}>
          <Banner variant="error" message={`Last sync failed: ${link.last_sync_error}`} />
        </div>
      ) : (
        link.last_sync_warning && (
          <div style={{ margin: "12px 0" }}>
            <Banner variant="warning" message={link.last_sync_warning} />
          </div>
        )
      )}
      {settingsRows}
      {saveError && (
        <div style={{ margin: "12px 0" }}>
          <Banner variant="error" message={saveError} />
        </div>
      )}
      <SettingsRow
        label={link.built_at ? "Reset to defaults" : "Build server"}
        helper={
          link.built_at
            ? "Puts the permissions of NEXUS's roles and channels back the way NEXUS sets them up, undoing hand edits. Shows a preview of exactly what changes first."
            : "Creates the server's roles, categories, and channels, and the #verify gate. Shows a preview of exactly what changes first."
        }
        alignEnd
      >
        <Button
          variant={link.built_at ? "secondary" : "primary"}
          onClick={() => setPreviewing(true)}
          disabled={locked || removed || building}
        >
          {link.built_at ? "Reset to defaults" : "Build server"}
        </Button>
      </SettingsRow>
      <SettingsRow
        label="Unlink"
        helper="lobot leaves the server. The server's roles and channels stay as they are but stop syncing."
        last
        alignEnd
      >
        <Button variant="secondary" onClick={() => setUnlinking(true)}>
          Unlink
        </Button>
      </SettingsRow>
      {previewing && (
        <DiscordBuildModal
          tournamentId={tournamentId}
          trackId={track.id}
          reset={link.built_at !== null}
          onClose={() => {
            setPreviewing(false);
            // A failed preview can find lobot gone from the server, which the status now says.
            discordApi
              .status(tournamentId, track.id)
              .then(onChange)
              .catch(() => {});
          }}
          onStarted={onChange}
        />
      )}
      {confirming && (
        <ConfirmModal
          {...layoutChangeCopy(confirming)}
          variant="primary"
          onConfirm={async () => {
            onChange(await discordApi.update(tournamentId, track.id, confirming));
            setDraft((current) => ({ ...current, ...confirming }));
          }}
          onClose={() => setConfirming(null)}
        />
      )}
      {unlinking && (
        <ConfirmModal
          title="Unlink this Discord server?"
          description={`lobot will leave ${link.guild_name ?? "the server"} and stop syncing it until you add lobot back. The server's roles and channels will stay as they are.`}
          confirmLabel="Unlink"
          onConfirm={() => discordApi.unlink(tournamentId, track.id)}
          onClose={() => setUnlinking(false)}
          onConfirmed={() => {
            setDraft({ merge_divisions: false, category_grouping: "building" });
            onChange({ track_id: track.id, link: null });
          }}
        />
      )}
    </SettingsSection>
  );
}
