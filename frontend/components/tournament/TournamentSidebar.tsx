"use client";

import type { ReactNode } from "react";
import { Sidebar, type SidebarItem } from "@/components/layout/Sidebar";
import { TournamentDropdown } from "@/components/layout/TournamentDropdown";
import {
  IconAssignments,
  IconBuilding,
  IconCalendar,
  IconDiscord,
  IconEvents,
  IconForms,
  IconHistory,
  IconHome,
  IconInvite,
  IconLocation,
  IconMembers,
  IconSettings,
  IconSliders,
  IconUserShield,
} from "@/components/ui/Icons";
import type { Permission } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { useMyMembership } from "@/lib/useMyMembership";
import { type SettingsPageKey, useSettingsPages } from "@/lib/useSettingsPages";

const SETTINGS_ICONS: Record<SettingsPageKey, ReactNode> = {
  general: <IconSliders />,
  roles: <IconUserShield />,
  invites: <IconInvite size={18} />,
  discord: <IconDiscord size={18} variant="current" />,
  "audit-log": <IconHistory />,
};

interface TournamentSidebarProps {
  tournamentId: string | number;
}

export function TournamentSidebar({ tournamentId }: TournamentSidebarProps) {
  const base = `/dashboard/tournaments/${tournamentId}`;
  const settingsBase = `${base}/settings`;

  const { user: currentUser } = useAuth();
  const { membership, hasPermission } = useMyMembership();

  // A site admin or the tournament's owner bypasses every per-permission
  // check; everyone else needs the specific grant.
  const isPrivileged = currentUser?.role === "admin" || !!membership?.is_owner;
  const can = (permission: Permission) => isPrivileged || hasPermission(permission);

  const canManageEvents = can("manage_events");
  const canManageMembers = can("manage_members");
  const settingsPages = useSettingsPages(tournamentId);

  const items: SidebarItem[] = [
    { key: "overview", href: `${base}/overview`, icon: <IconHome />, label: "Overview" },
    ...(canManageEvents
      ? [
          { key: "events", href: `${base}/events`, icon: <IconEvents />, label: "Events" },
          {
            key: "shifts",
            href: `${base}/shifts`,
            icon: <IconCalendar size={17} />,
            label: "Shifts",
          },
          {
            key: "buildings",
            href: `${base}/buildings`,
            icon: <IconBuilding size={17} />,
            label: "Buildings",
          },
        ]
      : []),
    ...(canManageEvents || canManageMembers
      ? [{ key: "zones", href: `${base}/zones`, icon: <IconLocation size={17} />, label: "Zones" }]
      : []),
    ...(canManageMembers
      ? [
          {
            key: "assignments",
            href: `${base}/assignments`,
            icon: <IconAssignments />,
            label: "Assignments",
          },
        ]
      : []),
    ...(can("manage_forms")
      ? [{ key: "forms", href: `${base}/forms`, icon: <IconForms />, label: "Forms" }]
      : []),
    ...(canManageMembers
      ? [{ key: "members", href: `${base}/members`, icon: <IconMembers />, label: "Members" }]
      : []),
    {
      key: "settings",
      match: settingsBase,
      icon: <IconSettings size={18} />,
      label: "Settings",
      // Shared with the folded settings header's Topbar dropdown.
      subitems: settingsPages.map((page) => ({
        href: page.href,
        label: page.label,
        icon: SETTINGS_ICONS[page.key],
      })),
    },
  ];

  return (
    <Sidebar
      items={items}
      // Mobile only — the drawer is where the switcher goes when the Topbar
      // is too narrow for it. Sidebar hides this slot on desktop.
      navHeader={<TournamentDropdown tournamentId={tournamentId} fullWidth />}
    />
  );
}
