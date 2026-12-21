"use client";

import { createContext, type ReactNode, useContext, useState } from "react";

type AuthEmail = [string, (email: string) => void];

const AuthEmailContext = createContext<AuthEmail | null>(null);

/** The email typed on sign-in or sign-up, kept while the visitor switches between them. */
export function AuthEmailProvider({ children }: { children: ReactNode }) {
  const state = useState("");
  return <AuthEmailContext.Provider value={state}>{children}</AuthEmailContext.Provider>;
}

export function useAuthEmail(): AuthEmail {
  const state = useContext(AuthEmailContext);
  if (!state) throw new Error("useAuthEmail must be used inside AuthEmailProvider");
  return state;
}
