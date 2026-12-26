import { useMediaQuery } from "@/lib/useMediaQuery";

/** Lets layout code switch between desktop and mobile arrangements without a CSS file. */
export function useIsMobile(): boolean {
  return useMediaQuery("(max-width: 640px)");
}
