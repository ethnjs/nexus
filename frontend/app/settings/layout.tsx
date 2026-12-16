"use client";

import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import shell from "@/components/layout/Shell.module.css";
import { Topbar } from "@/components/layout/Topbar";
import styles from "@/components/settings/Settings.module.css";
import { SettingsNav } from "@/components/settings/SettingsNav";
import { NavDrawerProvider } from "@/lib/useNavDrawer";
import { UnsavedChangesProvider } from "@/lib/useUnsavedChanges";

export default function SettingsLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const scrollRef = useRef<HTMLDivElement>(null);

  // Next.js only scrolls a new page's first element into view, which in this inner
  // scroller leaves it flush under the Topbar instead of back at the top.
  useEffect(() => {
    scrollRef.current?.scrollTo(0, 0);
  }, [pathname]);

  return (
    <NavDrawerProvider>
      <UnsavedChangesProvider>
        <div className={shell.standalone}>
          <Topbar showWordmark showAvatar showNavToggle="mobile-only" />
          <div ref={scrollRef} className={shell.standaloneScroll}>
            <div className={styles.container}>
              <SettingsNav />
              <div className={styles.content}>{children}</div>
            </div>
          </div>
        </div>
      </UnsavedChangesProvider>
    </NavDrawerProvider>
  );
}
