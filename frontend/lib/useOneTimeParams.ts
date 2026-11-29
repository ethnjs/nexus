"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { replaceSearchParams } from "@/lib/usePanelUrl";

/**
 * Reads query params that report a one-time outcome, such as a redirect's `?linked=` or
 * `?error=`, on first render, then removes them from the address bar so a refresh or Back
 * doesn't show the message again. Returns the values as they arrived.
 */
export function useOneTimeParams<K extends string>(...keys: K[]): Record<K, string | null> {
  const searchParams = useSearchParams();
  const [values] = useState(
    () =>
      Object.fromEntries(keys.map((key) => [key, searchParams.get(key)])) as Record<
        K,
        string | null
      >,
  );

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    for (const key of Object.keys(values)) params.delete(key);
    replaceSearchParams(params);
  }, [values]);

  return values;
}
