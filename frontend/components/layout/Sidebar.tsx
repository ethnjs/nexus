"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { type MouseEvent, type ReactNode, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { IconChevronLeft, IconChevronRight } from "@/components/ui/Icons";
import { useNavDrawer } from "@/lib/useNavDrawer";
import styles from "./Sidebar.module.css";

export interface SidebarSubitem {
  href: string;
  label: string;
  icon: ReactNode;
}

export interface SidebarItem {
  /** Stable identity for the row — the href isn't one for a group, which has none. */
  key: string;
  icon: ReactNode;
  label: string;
  /** Where the row navigates. Omitted on a group, which only opens its subitems. */
  href?: string;
  /**
   * Route prefix that marks this row active. Defaults to `href`; a group needs
   * it explicitly, since it has no href to derive it from.
   */
  match?: string;
  /**
   * Match the route exactly instead of as a prefix. Needed by any row whose
   * href is an ancestor of its siblings' — "/dashboard" would otherwise read
   * as active on every "/dashboard/..." page.
   */
  exact?: boolean;
  subitems?: SidebarSubitem[];
}

interface SidebarProps {
  items: SidebarItem[];
  /** Href for the wordmark. */
  homeHref?: string;
  /**
   * Rendered under the wordmark where the Topbar is too narrow for it (see
   * .navHeader in Sidebar.module.css). Today, the tournament switcher.
   */
  navHeader?: ReactNode;
}

function cx(...names: (string | false | undefined)[]): string {
  return names.filter(Boolean).join(" ");
}

/**
 * The app's nav. Presentational only — it renders whatever items it is handed
 * and knows nothing about tournaments or admin. See TournamentSidebar and
 * AdminSidebar for the two item sets.
 *
 * One markup tree, two arrangements chosen by media query in Sidebar.module.css:
 *  - desktop: a collapsed rail that widens on hover and overlays the page.
 *  - phone or touch tablet: an off-canvas drawer behind a scrim, since
 *    hover-to-expand has no touch equivalent. The button that opens it belongs
 *    to the Topbar; this reads its state from NavDrawerProvider.
 *
 * A group (an item with subitems) drills down: its panel slides in over the
 * main list. Every panel is always rendered, so the one the route opens is
 * already in place in the server's HTML.
 *
 * The viewport switch is CSS, not a useIsMobile() branch, so the first painted
 * frame is already correct — see the note at the top of the stylesheet.
 */
export function Sidebar({ items, homeHref = "/dashboard", navHeader }: SidebarProps) {
  const pathname = usePathname();
  // The toggle lives in the Topbar, so the open state is shared through a
  // context rather than held here. See lib/useNavDrawer.tsx.
  const { open: drawerOpen, setOpen: setDrawerOpen } = useNavDrawer();
  const asideRef = useRef<HTMLElement>(null);

  function isActive(item: SidebarItem): boolean {
    const prefix = item.match ?? item.href;
    if (!prefix) return false;
    if (item.exact) return pathname === prefix;
    return pathname === prefix || pathname.startsWith(`${prefix}/`);
  }

  // Each navigation reopens the panel its route belongs to, so the current
  // page is always visible; Back only closes it until the next one.
  const routeGroup = items.find((i) => i.subitems && isActive(i))?.key ?? null;
  const [panel, setPanel] = useState({ pathname, group: routeGroup });
  if (panel.pathname !== pathname) setPanel({ pathname, group: routeGroup });
  const openGroup = panel.group;

  function swap(group: string | null, focusSelector: string, e: MouseEvent) {
    flushSync(() => setPanel({ pathname, group }));
    // A keyboard press clicks with detail 0. After a mouse click, Safari would otherwise
    // treat this scripted focus as keyboard focus, which keeps the rail wide.
    asideRef.current
      ?.querySelector<HTMLElement>(focusSelector)
      ?.focus({ focusVisible: e.detail === 0 } as FocusOptions);
  }

  return (
    <>
      <div
        onClick={() => setDrawerOpen(false)}
        className={cx(styles.scrim, drawerOpen && styles.open)}
      />

      <aside ref={asideRef} className={cx(styles.aside, drawerOpen && styles.open)}>
        <div className={styles.header}>
          <Link href={homeHref} className={styles.homeLink}>
            <span className={cx(styles.wordmark, styles.wordmarkFull)}>NEXUS</span>
            <span className={cx(styles.wordmark, styles.wordmarkShort)}>NX</span>
          </Link>
        </div>

        {navHeader && <div className={styles.navHeader}>{navHeader}</div>}

        <nav className={styles.nav}>
          <div
            className={cx(styles.panel, openGroup !== null && styles.panelBehind)}
            inert={openGroup !== null}
          >
            {items.map((item) => {
              const active = isActive(item);
              return item.subitems ? (
                <button
                  key={item.key}
                  type="button"
                  data-group={item.key}
                  onClick={(e) => swap(item.key, `[data-back="${item.key}"]`, e)}
                  title={item.label}
                  className={cx(styles.row, active && styles.active)}
                >
                  {active && <div className={styles.activeBar} />}
                  {item.icon}
                  <span className={styles.label}>{item.label}</span>
                  <IconChevronRight size={12} className={styles.chevron} />
                </button>
              ) : (
                <Link
                  key={item.key}
                  href={item.href!}
                  title={item.label}
                  onClick={() => setDrawerOpen(false)}
                  className={cx(styles.row, active && styles.active)}
                >
                  {active && <div className={styles.activeBar} />}
                  {item.icon}
                  <span className={styles.label}>{item.label}</span>
                </Link>
              );
            })}
          </div>

          {items.map(
            (item) =>
              item.subitems && (
                <div
                  key={item.key}
                  className={cx(styles.panel, openGroup !== item.key && styles.panelAhead)}
                  inert={openGroup !== item.key}
                >
                  <button
                    type="button"
                    data-back={item.key}
                    onClick={(e) => swap(null, `[data-group="${item.key}"]`, e)}
                    title="Back"
                    aria-label={`Back from ${item.label}`}
                    className={cx(styles.row, styles.backRow)}
                  >
                    <IconChevronLeft size={18} />
                    <span className={styles.label}>{item.label}</span>
                  </button>
                  {item.subitems.map(({ href, label, icon }) => {
                    const active = pathname === href || pathname.startsWith(`${href}/`);
                    return (
                      <Link
                        key={href}
                        href={href}
                        title={label}
                        onClick={() => setDrawerOpen(false)}
                        className={cx(styles.row, active && styles.active)}
                      >
                        {active && <div className={styles.activeBar} />}
                        {icon}
                        <span className={styles.label}>{label}</span>
                      </Link>
                    );
                  })}
                </div>
              ),
          )}
        </nav>
      </aside>
    </>
  );
}
