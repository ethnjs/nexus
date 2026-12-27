"use client";

import { useCallback, useEffect, useState } from "react";
import { type EmailUsage, tournamentsApi } from "@/lib/api";
import { useRefetchOnFocus } from "@/lib/useRefetchOnFocus";

/** How much email a tournament has left. Null until loaded, and when the viewer can't see it:
 *  the backend still refuses what's over. */
export function useEmailUsage(tournamentId: number | null | undefined) {
  const [usage, setUsage] = useState<EmailUsage | null>(null);

  const reload = useCallback(() => {
    if (tournamentId == null) return;
    tournamentsApi
      .emailUsage(tournamentId)
      .then(setUsage)
      .catch(() => {});
  }, [tournamentId]);

  useEffect(reload, [reload]);
  useRefetchOnFocus(reload, tournamentId != null);

  return { usage, reload };
}
