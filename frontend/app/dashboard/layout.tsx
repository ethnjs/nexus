"use client";

import { usePathname } from "next/navigation";
import { type ReactNode, useState } from "react";
import { AdminSidebar } from "@/components/admin/AdminSidebar";
import { LayoutPanelSlot } from "@/components/layout/LayoutPanelSlot";
import styles from "@/components/layout/Shell.module.css";
import { Topbar } from "@/components/layout/Topbar";
import { useAuth } from "@/lib/useAuth";
import { LayoutPanelProvider } from "@/lib/useLayoutPanel";
import { NavDrawerProvider } from "@/lib/useNavDrawer";

/**
 * Shell for the dashboard root and the admin pages under it. Same structure
 * as the tournament shell (see tournaments/[id]/layout.tsx): a fixed rail, a
 * column holding the Topbar and a scrolling <main>, and the rail's collapsed
 * width reserved as a margin so hovering it overlays rather than reflows.
 *
 * Tournament routes are excluded deliberately: they nest under this layout by
 * path but bring their own rail and Topbar, and rendering both would stack two
 * fixed rails. The alternative — a route group to un-nest them — would move
 * every tournament page on disk for no gain, so the exclusion lives here as
 * one condition.
 */
export default function DashboardLayout({ children }: { children: ReactNode }) {
  const pathname = usePathname();

  if (pathname.startsWith("/dashboard/tournaments/")) {
    return <>{children}</>;
  }

  return <DashboardShell>{children}</DashboardShell>;
}

function DashboardShell({ children }: { children: ReactNode }) {
  const { user } = useAuth();

  // AdminSidebar's only non-admin entry is Home, which on /dashboard is the
  // page you're already on — so for a regular volunteer the rail is a strip
  // (or a drawer) holding one dead link. Drop it entirely and let the Topbar
  // wordmark be the way back. Admins still get the platform areas.
  //
  // `user` is null until useAuth's fetch lands, so on a fresh load this starts
  // false and the rail slides in for an admin once it's known.
  const showRail = user?.role === "admin";
  // False when the user was already known, as when coming back from a tournament.
  const [railEntering] = useState(!showRail);

  return (
    // Above the shell so the Topbar's drawer toggle and the rail it opens
    // share one state — they're siblings inside it.
    <NavDrawerProvider>
      <LayoutPanelProvider>
        <div className={railEntering ? `${styles.shell} ${styles.railEntering}` : styles.shell}>
          {showRail && <AdminSidebar />}
          <div className={showRail ? styles.column : `${styles.column} ${styles.columnBare}`}>
            {/* With no rail, the bar is the only thing carrying the wordmark. */}
            <Topbar
              showWordmark={showRail ? "mobile-only" : true}
              showAvatar
              showNavToggle={showRail}
            />
            <main className={styles.main}>{children}</main>
          </div>
          <LayoutPanelSlot />
        </div>
      </LayoutPanelProvider>
    </NavDrawerProvider>
  );
}
