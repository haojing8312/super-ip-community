import { useEffect } from "react";
import { api } from "./api";

/** Sync data only. A failed check leaves the signed local cache in use. */
export default function AiPolicySync({ enabled }: { enabled: boolean }) {
  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let pending = false;
    const controller = new AbortController();
    async function sync() {
      if (stopped || pending) return;
      pending = true;
      try {
        await api("/ai-policies/sync", { method: "POST", signal: controller.signal });
      } catch {
        // The server records the reason; no repeated toast on background polls.
      } finally {
        pending = false;
      }
    }
    void sync();
    const timer = setInterval(() => void sync(), 300_000);
    return () => { stopped = true; controller.abort(); clearInterval(timer); };
  }, [enabled]);
  return null;
}
