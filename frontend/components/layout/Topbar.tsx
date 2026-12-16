"use client";

import { useEffect, useRef, useState } from "react";
import { TopbarCrumb } from "@/components/layout/TopbarCrumb";
import { TournamentDropdown } from "@/components/layout/TournamentDropdown";
import { Button } from "@/components/ui/Button";
import { IconMenu } from "@/components/ui/Icons";
import { UserAvatar } from "@/components/ui/UserAvatar";
import { useNavDrawer } from "@/lib/useNavDrawer";
import { useTheme } from "@/lib/useTheme";
import styles from "./Topbar.module.css";

// Shared with DockedPanel so its own header strip lines up exactly with
// Topbar's bottom border, reading as one continuous bar across both.
export const TOPBAR_HEIGHT = 52;

interface TopbarProps {
  /**
   * `true` shows the wordmark at every width. `"mobile-only"` is for the app
   * shells, where the rail carries it except where the rail is a drawer.
   */
  showWordmark?: boolean | "mobile-only";
  showDropdown?: boolean;
  /**
   * `"onboarding"` limits the avatar's menu to Sign out and Delete account, since Profile and
   * Settings redirect back to onboarding until it's complete.
   */
  showAvatar?: boolean | "onboarding";
  tournamentId?: string | number;
  /**
   * Render the nav drawer's toggle as the bar's first item. Needs a
   * NavDrawerProvider above this Topbar and the drawer it controls. `true`
   * matches the app rail, a drawer on phones and touch tablets; `"phone-only"`
   * is for a drawer that exists at phone width only.
   */
  showNavToggle?: boolean | "phone-only";
}

export function Topbar({
  showWordmark = false,
  showDropdown = false,
  showAvatar = true,
  tournamentId,
  showNavToggle = false,
}: TopbarProps) {
  const { open, setOpen } = useNavDrawer();
  const { resolvedTheme } = useTheme();
  const headerRef = useRef<HTMLElement>(null);
  const sampledTheme = useRef<string | null>(null);

  // iOS Safari tints its status bar from this sticky bar but re-samples only when the element
  // is re-inserted, not when its colors change. Moving the same node keeps React state intact.
  useEffect(() => {
    const header = headerRef.current;
    if (!header?.parentNode) return;
    // The DOM, not resolvedTheme: hydration flips resolvedTheme without a real change.
    const theme = document.documentElement.dataset.theme ?? "light";
    const changed = sampledTheme.current !== null && sampledTheme.current !== theme;
    sampledTheme.current = theme;
    if (!changed) return;
    const focused = document.activeElement;
    header.parentNode.insertBefore(header, header.nextSibling);
    if (focused instanceof HTMLElement && header.contains(focused)) {
      focused.focus({ preventScroll: true });
    }
  }, [resolvedTheme]);

  // Touch has no hover to reveal the folded header's caret, so a tap on the bar does,
  // until a tap lands anywhere else. Topbar.module.css applies it to touch only.
  const [caretShown, setCaretShown] = useState(false);
  useEffect(() => {
    if (!caretShown) return;
    const hide = (e: PointerEvent) => {
      if (!headerRef.current?.contains(e.target as Node)) setCaretShown(false);
    };
    document.addEventListener("pointerdown", hide);
    return () => document.removeEventListener("pointerdown", hide);
  }, [caretShown]);

  return (
    <header
      ref={headerRef}
      className={caretShown ? `${styles.topbar} ${styles.caretShown}` : styles.topbar}
      onClick={(e) => {
        if (!(e.target as Element).closest("button, a")) setCaretShown(true);
      }}
    >
      <div className={styles.start}>
        {/* In the bar's normal flow, not a fixed overlay — see NavDrawerProvider
            for why. Hidden on desktop, where the rail expands on hover. */}
        {showNavToggle && (
          <span
            className={[
              styles.navToggle,
              showNavToggle === "phone-only" && styles.navTogglePhoneOnly,
            ]
              .filter(Boolean)
              .join(" ")}
          >
            <Button
              type="button"
              variant="secondary"
              size="sm"
              iconOnly
              aria-label="Toggle navigation menu"
              aria-expanded={open}
              onClick={() => setOpen(!open)}
            >
              <IconMenu size={14} />
            </Button>
          </span>
        )}

        {showWordmark && (
          <a
            href="/dashboard"
            className={[
              styles.wordmark,
              showWordmark === "mobile-only" && styles.wordmarkMobileOnly,
            ]
              .filter(Boolean)
              .join(" ")}
          >
            NEXUS
          </a>
        )}

        {showDropdown && (
          <div className={styles.dropdownSlot}>
            <TournamentDropdown tournamentId={tournamentId} />
          </div>
        )}
      </div>

      {/* The folded page header. Renders nothing until a page folds its header away. */}
      <div className={styles.crumbSlot}>
        <TopbarCrumb />
      </div>

      <div className={styles.end}>
        {showAvatar && <UserAvatar onboarding={showAvatar === "onboarding"} />}
      </div>
    </header>
  );
}
