"use client";

import { createContext, type ReactNode, useContext, useMemo, useSyncExternalStore } from "react";

export type ThemePreference = "light" | "dark" | "system";

const STORAGE_KEY = "nexus:theme";
const CHANGE_EVENT = "nexus:theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

/** Runs in <head> before first paint, so a dark page never flashes light. Mirrors applyTheme. */
export const THEME_SCRIPT = `try{var p=localStorage.getItem(${JSON.stringify(STORAGE_KEY)});if(p==="dark"||(p==="system"&&matchMedia(${JSON.stringify(DARK_QUERY)}).matches))document.documentElement.dataset.theme="dark"}catch(e){}`;

// Storage can be missing or throw (private mode, blocked site data); the app then stays light.
function readPreference(): ThemePreference {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value === "dark" || value === "system" ? value : "light";
  } catch {
    return "light";
  }
}

function readSystemDark(): boolean {
  return window.matchMedia(DARK_QUERY).matches;
}

// Written from storage and the OS, never from render state: the hydration render
// sees the server's "light" and would briefly undo the head script.
function applyTheme() {
  const preference = readPreference();
  const dark = preference === "dark" || (preference === "system" && readSystemDark());
  if (dark) document.documentElement.dataset.theme = "dark";
  else delete document.documentElement.dataset.theme;
}

// Applies the theme before React re-renders, so effects that read the colors see the new ones.
function subscribePreference(onChange: () => void) {
  const handler = () => {
    applyTheme();
    onChange();
  };
  window.addEventListener("storage", handler);
  window.addEventListener(CHANGE_EVENT, handler);
  return () => {
    window.removeEventListener("storage", handler);
    window.removeEventListener(CHANGE_EVENT, handler);
  };
}

function subscribeSystem(onChange: () => void) {
  const query = window.matchMedia(DARK_QUERY);
  const handler = () => {
    applyTheme();
    onChange();
  };
  query.addEventListener("change", handler);
  return () => query.removeEventListener("change", handler);
}

function setPreference(preference: ThemePreference) {
  try {
    window.localStorage.setItem(STORAGE_KEY, preference);
  } catch {
    // Blocked storage keeps the app light; readPreference reports that too.
  }
  applyTheme();
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

interface Theme {
  preference: ThemePreference;
  resolvedTheme: "light" | "dark";
  setPreference: (preference: ThemePreference) => void;
}

const ThemeContext = createContext<Theme | null>(null);

export function ThemeProvider({ children }: { children: ReactNode }) {
  const preference = useSyncExternalStore(
    subscribePreference,
    readPreference,
    () => "light" as const,
  );
  const systemDark = useSyncExternalStore(subscribeSystem, readSystemDark, () => false);
  const resolvedTheme: Theme["resolvedTheme"] =
    preference === "dark" || (preference === "system" && systemDark) ? "dark" : "light";

  const value = useMemo(
    () => ({ preference, resolvedTheme, setPreference }),
    [preference, resolvedTheme],
  );
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): Theme {
  const theme = useContext(ThemeContext);
  if (!theme) throw new Error("useTheme must be used within ThemeProvider");
  return theme;
}
