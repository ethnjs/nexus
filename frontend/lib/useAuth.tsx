"use client";

import { usePathname, useRouter } from "next/navigation";
import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { TermsGate } from "@/components/auth/TermsGate";
import { ApiError, apiErrorCode, authApi, type UserMeSlim, usersApi } from "@/lib/api";
import { isProtectedPath, leaveForAgeRestriction } from "@/lib/auth";

// -------------------------------------------------------------------------
// Context
// -------------------------------------------------------------------------
interface AuthState {
  user: UserMeSlim | null;
  loading: boolean;
  logout: () => Promise<void>;
  /** Refetches the user after a change that alters `user`; resolves even if the fetch fails. */
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthState>({
  user: null,
  loading: true,
  logout: async () => {},
  refreshUser: async () => {},
});

// Onboarding and the terms gate ask the user to agree to these, so neither may block them.
const LEGAL_ROUTES = ["/terms", "/privacy"];

// Routes reachable without a completed onboarding — public/pre-session pages
// plus onboarding itself. '/' and '/sign-in' aren't here — proxy.ts's
// AUTH_ROUTES already redirects an authenticated visit to those server-side.
// '/sign-up' still needs it: the sign-up code step signs the user in before
// the page navigates to onboarding, which proxy.ts never sees.
// '/join' needs to show the invite (with a "finish onboarding first" prompt
// in place of the join button) rather than bouncing straight to /onboarding
// before the visitor ever sees it.
const ONBOARDING_EXEMPT_ROUTES = [
  "/sign-up",
  "/forgot-password",
  "/reset-password",
  "/confirm-email-change",
  "/revert-email-change",
  "/onboarding",
  "/join",
  ...LEGAL_ROUTES,
];

// -------------------------------------------------------------------------
// Provider
// -------------------------------------------------------------------------
export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserMeSlim | null>(null);
  const [loading, setLoading] = useState(true);
  const router = useRouter();
  const pathname = usePathname();

  // Checked on every page change, since the session can end while the app is open, and only then,
  // so a failed save or refetch never takes the user away from what they've entered.
  useEffect(() => {
    usersApi
      .me()
      // Pages reload their data when `user` changes, so a recheck keeps the same object
      // unless another tab signed in to a different account.
      .then((me) => setUser((current) => (current?.id === me.id ? current : me)))
      .catch((err: unknown) => {
        if (apiErrorCode(err) === "under_minimum_age") leaveForAgeRestriction(true);
        else if (err instanceof ApiError && err.status === 401) {
          // The page open now, since the user may have moved on before this reply.
          // Loading "/" also clears the dead cookie (proxy.ts).
          if (isProtectedPath(window.location.pathname)) window.location.href = "/";
          else setUser(null);
        }
      })
      .finally(() => setLoading(false));
  }, [pathname]);

  // Re-checked on every route change (not just once on load) so navigating
  // client-side into a page after onboarding was left incomplete still redirects.
  useEffect(() => {
    if (loading || !user || user.is_onboarding_complete) return;
    if (ONBOARDING_EXEMPT_ROUTES.includes(pathname)) return;
    const destination = `${pathname}${window.location.search}`;
    router.replace(`/onboarding?redirect=${encodeURIComponent(destination)}`);
  }, [loading, user, pathname, router]);

  async function logout() {
    try {
      await authApi.logout();
    } finally {
      // No setUser(null): the full reload resets it anyway, and clearing it
      // first flashes whatever the current page shows signed-out visitors.
      window.location.href = "/";
    }
  }

  async function refreshUser() {
    try {
      setUser(await usersApi.me());
    } catch {
      // A failed refetch keeps the current user; the next full load refetches anyway.
    }
  }

  return (
    <AuthContext.Provider value={{ user, loading, logout, refreshUser }}>
      {children}
      {user?.needs_terms_acceptance && !LEGAL_ROUTES.includes(pathname) && (
        <TermsGate
          needsParentConsent={user.needs_parent_consent}
          onAccepted={setUser}
          onSignOut={logout}
        />
      )}
    </AuthContext.Provider>
  );
}

// -------------------------------------------------------------------------
// Hook
// -------------------------------------------------------------------------
export function useAuth() {
  return useContext(AuthContext);
}
