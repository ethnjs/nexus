"use client";

import { useState } from "react";
import { ApiError, authApi } from "@/lib/api";

/** Starts Google sign-in, tied to the invitation whose link the visitor opened, if any. */
export function useGoogleStart(
  redirect: string | null,
  invitationToken: string | null,
  newAccount: boolean,
) {
  const [googleLoading, setGoogleLoading] = useState(false);
  const [googleStartError, setGoogleStartError] = useState<string | undefined>(undefined);

  async function startGoogle() {
    if (!invitationToken) {
      window.location.assign(authApi.googleStartUrl(redirect));
      return;
    }
    setGoogleLoading(true);
    setGoogleStartError(undefined);
    try {
      const { url } = await authApi.startInvitedGoogle(invitationToken, newAccount);
      window.location.assign(url);
    } catch (error: unknown) {
      setGoogleStartError(error instanceof ApiError ? error.message : "Something went wrong :(");
      setGoogleLoading(false);
    }
  }

  return { startGoogle, googleLoading, googleStartError };
}
