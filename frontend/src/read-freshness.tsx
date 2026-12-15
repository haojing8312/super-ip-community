import { createContext, type ReactNode } from "react";
export const ReadFreshnessContext = createContext(false);
export function ReadFreshnessBoundary({ stale, children }: { stale: boolean; children: ReactNode }) {
  return <ReadFreshnessContext.Provider value={stale}>{children}</ReadFreshnessContext.Provider>;
}
