"use client";

import { type CSSProperties, useEffect, useMemo, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Banner } from "@/components/ui/Banner";
import { Card } from "@/components/ui/Card";
import { Dropdown } from "@/components/ui/Dropdown";
import { EmptyState } from "@/components/ui/EmptyState";
import { HoverCard } from "@/components/ui/HoverCard";
import { IconDiscord, IconSearch } from "@/components/ui/Icons";
import { Input } from "@/components/ui/Input";
import { LoadingState } from "@/components/ui/LoadingState";
import { PageHeader } from "@/components/ui/PageHeader";
import table from "@/components/ui/Table.module.css";
import { Tooltip } from "@/components/ui/Tooltip";
import {
  type AdminDiscordServer,
  type AdminDiscordServers,
  ApiError,
  adminDiscordApi,
} from "@/lib/api";
import { stickyHeader } from "@/lib/stickyHeader";
import { formatDateTime, formatRelativeTime } from "@/lib/timeFormat";
import { tournamentNameWithYear } from "@/lib/tournamentDisplay";

const COLUMNS = [
  "minmax(220px, 1.6fr)", // server
  "minmax(220px, 1.6fr)", // tournament and track
  "130px", // status
  "110px", // last build
  "minmax(160px, 1fr)", // problems
].join(" ");

const MIN_TABLE_WIDTH = 880;

const CELL_TEXT: CSSProperties = {
  fontFamily: "var(--font-sans)",
  fontSize: "13px",
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
};

const SUBTEXT: CSSProperties = {
  ...CELL_TEXT,
  fontSize: "12px",
  color: "var(--color-text-tertiary)",
};

type ServerStatus = "removed" | "building" | "syncing" | "built" | "not_built" | "not_linked";

const STATUS_BADGES: Record<
  ServerStatus,
  { label: string; variant: "removed" | "pending" | "confirmed" | "default" }
> = {
  removed: { label: "lobot removed", variant: "removed" },
  building: { label: "Building…", variant: "pending" },
  syncing: { label: "Syncing…", variant: "pending" },
  built: { label: "Built", variant: "confirmed" },
  not_built: { label: "Not built yet", variant: "pending" },
  not_linked: { label: "Not linked", variant: "default" },
};

const STATUS_FILTERS = [
  { value: "all", label: "All statuses" },
  ...Object.entries(STATUS_BADGES).map(([value, { label }]) => ({ value, label })),
  { value: "problems", label: "With problems" },
];

function serverStatus(server: AdminDiscordServer): ServerStatus {
  const link = server.link;
  if (!link) return "not_linked";
  // Discord no longer listing lobot there is a removal the gateway missed.
  if (link.bot_removed_at || server.in_server === false) return "removed";
  if (link.build_running) return "building";
  if (link.sync_running) return "syncing";
  return link.built_at ? "built" : "not_built";
}

interface Problem {
  label: string;
  message: string;
  variant: "declined" | "warning";
}

function serverProblems(server: AdminDiscordServer): Problem[] {
  const link = server.link;
  if (!link) return [];
  const problems: Problem[] = [];
  if (link.last_build_error && !link.build_running)
    problems.push({ label: "Build failed", message: link.last_build_error, variant: "declined" });
  if (link.last_build_status === "running" && !link.build_running)
    problems.push({
      label: "Build interrupted",
      message: "The last build stopped before it finished.",
      variant: "warning",
    });
  if (link.last_sync_error)
    problems.push({ label: "Sync failed", message: link.last_sync_error, variant: "declined" });
  else if (link.last_sync_warning)
    problems.push({ label: "Sync warning", message: link.last_sync_warning, variant: "warning" });
  return problems;
}

function tournamentLabel(server: AdminDiscordServer): string {
  const link = server.link;
  return link ? tournamentNameWithYear(link.tournament_name, link.tournament_year) : "";
}

function ServerRow({ server }: { server: AdminDiscordServer }) {
  const status = STATUS_BADGES[serverStatus(server)];
  const link = server.link;
  return (
    <div className={table.row}>
      <span style={{ display: "flex", alignItems: "center", gap: "10px", minWidth: 0 }}>
        {server.icon_url ? (
          // biome-ignore lint/performance/noImgElement: a 24px icon from Discord's CDN needs no optimizing
          <img
            src={server.icon_url}
            alt=""
            width={24}
            height={24}
            style={{ borderRadius: "50%", flexShrink: 0 }}
          />
        ) : (
          <span
            style={{
              width: 24,
              height: 24,
              borderRadius: "50%",
              flexShrink: 0,
              display: "inline-flex",
              alignItems: "center",
              justifyContent: "center",
              background: "var(--color-accent-subtle)",
            }}
          >
            <IconDiscord size={14} />
          </span>
        )}
        <span style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
          <span style={{ ...CELL_TEXT, fontWeight: 500 }}>{server.name ?? "Unknown server"}</span>
          <span style={{ ...SUBTEXT, fontFamily: "var(--font-mono)" }}>{server.guild_id}</span>
        </span>
      </span>
      <span style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
        {link ? (
          <>
            <span style={CELL_TEXT}>{tournamentLabel(server)}</span>
            <span style={SUBTEXT}>{link.track_name}</span>
          </>
        ) : (
          <span style={{ ...CELL_TEXT, color: "var(--color-text-tertiary)" }}>—</span>
        )}
      </span>
      <Badge variant={status.variant} style={{ justifySelf: "start" }}>
        {status.label}
      </Badge>
      {link?.last_build_at ? (
        <span style={{ justifySelf: "start" }}>
          <Tooltip variant="info" message={formatDateTime(link.last_build_at)} showIcon={false}>
            <span style={{ ...CELL_TEXT, color: "var(--color-text-secondary)", cursor: "default" }}>
              {formatRelativeTime(link.last_build_at)}
            </span>
          </Tooltip>
        </span>
      ) : (
        <span style={{ ...CELL_TEXT, color: "var(--color-text-tertiary)" }}>—</span>
      )}
      <span style={{ display: "flex", flexWrap: "wrap", gap: "4px", minWidth: 0 }}>
        {serverProblems(server).map((problem) => (
          <HoverCard
            key={problem.label}
            width={320}
            content={
              <p
                style={{
                  fontFamily: "var(--font-sans)",
                  fontSize: "13px",
                  color: "var(--color-text-secondary)",
                  whiteSpace: "pre-line",
                  overflowWrap: "anywhere",
                }}
              >
                {problem.message}
              </p>
            }
          >
            <Badge variant={problem.variant}>{problem.label}</Badge>
          </HoverCard>
        ))}
      </span>
    </div>
  );
}

export default function AdminDiscordPage() {
  const [data, setData] = useState<AdminDiscordServers | null>(null);
  const [loadError, setLoadError] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");

  useEffect(() => {
    adminDiscordApi
      .servers()
      .then(setData)
      .catch((err: unknown) => {
        setData({ discord_enabled: true, discord_unreachable: false, servers: [] });
        setLoadError(err instanceof ApiError ? err.message : "Couldn't load Discord servers.");
      });
  }, []);

  const visible = useMemo(() => {
    const query = search.trim().toLowerCase();
    return (data?.servers ?? []).filter((server) => {
      if (
        statusFilter === "problems"
          ? serverProblems(server).length === 0
          : statusFilter !== "all" && serverStatus(server) !== statusFilter
      )
        return false;
      if (!query) return true;
      return (
        (server.name ?? "").toLowerCase().includes(query) ||
        server.guild_id.includes(query) ||
        tournamentLabel(server).toLowerCase().includes(query) ||
        (server.link?.track_name ?? "").toLowerCase().includes(query)
      );
    });
  }, [data, search, statusFilter]);

  const isFiltered = search.trim() !== "" || statusFilter !== "all";

  return (
    <>
      <PageHeader heading="Discord" />

      {loadError && (
        <div style={{ marginBottom: "16px" }}>
          <Banner variant="error" message={loadError} />
        </div>
      )}
      {data && !data.discord_enabled && (
        <div style={{ marginBottom: "16px" }}>
          <Banner
            variant="info"
            message="Discord isn't turned on for this NEXUS deployment. Linked servers are listed as last recorded, and servers lobot is in without a link can't be shown."
          />
        </div>
      )}
      {data?.discord_unreachable && (
        <div style={{ marginBottom: "16px" }}>
          <Banner
            variant="warning"
            message="Discord didn't answer, so linked servers are listed as last recorded, and servers lobot is in without a link can't be shown. Reload to try again."
          />
        </div>
      )}

      <div style={{ display: "flex", gap: "8px", marginBottom: "16px" }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <Input
            placeholder="Search server, tournament, or track"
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
        <Dropdown
          value={statusFilter}
          onChange={setStatusFilter}
          options={STATUS_FILTERS}
          size="md"
          variant="secondary"
          width={168}
        />
      </div>

      {data === null ? (
        <LoadingState />
      ) : visible.length === 0 ? (
        <Card radius="lg" style={{ padding: "8px 12px" }}>
          <EmptyState
            icon={<IconDiscord size={28} />}
            title={isFiltered ? "No matching servers" : "No servers yet"}
            description={
              isFiltered
                ? "Try adjusting your search or status."
                : "Servers show up here once lobot is added to one."
            }
          />
        </Card>
      ) : (
        <Card radius="lg" className={table.scroll} style={{ padding: "8px 12px" }}>
          <div
            className={table.table}
            style={{ gridTemplateColumns: COLUMNS, minWidth: `${MIN_TABLE_WIDTH}px` }}
          >
            <div ref={stickyHeader} className={table.header}>
              <span>Server</span>
              <span>Tournament</span>
              <span>Status</span>
              <span>Last build</span>
              <span>Problems</span>
            </div>
            {visible.map((server) => (
              <ServerRow key={server.guild_id} server={server} />
            ))}
          </div>
        </Card>
      )}
    </>
  );
}
