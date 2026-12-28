"use client";

import { createContext, type ReactNode, useContext, useState } from "react";

type AuthEmail = [string, (email: string) => void];
type InvitedEmail = [string | null, (email: string) => void];

const AuthEmailContext = createContext<AuthEmail | null>(null);
const InvitedEmailContext = createContext<InvitedEmail | null>(null);

/** The email typed on sign-in or sign-up, kept while the visitor switches between them, and the
 *  one an invitation locks sign-up to. */
export function AuthEmailProvider({ children }: { children: ReactNode }) {
  const typed = useState("");
  const invited = useState<string | null>(null);
  return (
    <AuthEmailContext.Provider value={typed}>
      <InvitedEmailContext.Provider value={invited}>{children}</InvitedEmailContext.Provider>
    </AuthEmailContext.Provider>
  );
}

export function useAuthEmail(): AuthEmail {
  const state = useContext(AuthEmailContext);
  if (!state) throw new Error("useAuthEmail must be used inside AuthEmailProvider");
  return state;
}

export function useInvitedEmail(): InvitedEmail {
  const state = useContext(InvitedEmailContext);
  if (!state) throw new Error("useInvitedEmail must be used inside AuthEmailProvider");
  return state;
}
