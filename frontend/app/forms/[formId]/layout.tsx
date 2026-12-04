"use client";

import shell from "@/components/layout/Shell.module.css";
import { Topbar } from "@/components/layout/Topbar";
import { useAuth } from "@/lib/useAuth";
import { UnsavedChangesProvider } from "@/lib/useUnsavedChanges";

// Outside app/dashboard/ since a form's URL never encodes who owns it.
export default function FormLayout({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();

  return (
    <UnsavedChangesProvider>
      <div className={shell.standalone}>
        {/* Held back until a user is confirmed: signed out only reaches a shared
            /view link, whose sign-in card is a full page. */}
        {user && <Topbar showWordmark showAvatar />}
        <div className={shell.standaloneScroll}>{children}</div>
      </div>
    </UnsavedChangesProvider>
  );
}
