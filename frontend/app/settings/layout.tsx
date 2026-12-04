"use client";

import { Topbar } from "@/components/layout/Topbar";
import styles from "@/components/settings/Settings.module.css";
import { SettingsNav } from "@/components/settings/SettingsNav";
import { NavDrawerProvider } from "@/lib/useNavDrawer";
import { UnsavedChangesProvider } from "@/lib/useUnsavedChanges";

export default function SettingsLayout({ children }: { children: React.ReactNode }) {
  return (
    <NavDrawerProvider>
      <UnsavedChangesProvider>
        <div className={styles.page}>
          <Topbar showWordmark showAvatar showNavToggle />
          <div className={styles.container}>
            <SettingsNav />
            <div className={styles.content}>{children}</div>
          </div>
        </div>
      </UnsavedChangesProvider>
    </NavDrawerProvider>
  );
}
