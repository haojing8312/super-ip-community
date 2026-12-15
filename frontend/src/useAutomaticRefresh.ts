import { useEffect, useRef, useState } from "react";

/** Single, visibility-aware loop. User actions may call the same coalesced refresh. */
export function useAutomaticRefresh<T>(active: boolean, refresh: () => Promise<T>, isRunning: (result: T) => boolean, onAuthFailure: (failure: unknown) => void) {
  const [unavailable, setUnavailable] = useState(false);
  const latest = useRef({ refresh, isRunning, onAuthFailure }); latest.current = { refresh, isRunning, onAuthFailure };
  useEffect(() => {
    if (!active) return;
    let disposed = false, running = false, rerun = false, failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      if (disposed || document.visibilityState === "hidden") return;
      if (running) { rerun = true; return; }
      clearTimeout(timer); running = true;
      let delay = 60000;
      try {
        const value = await latest.current.refresh();
        if (disposed) return;
        failures = 0; setUnavailable(false);
        if (latest.current.isRunning(value)) delay = 5000;
      } catch (failure) {
        if (disposed) return;
        failures++; setUnavailable(true); latest.current.onAuthFailure(failure);
        delay = Math.min(60000, 5000 * 2 ** Math.min(failures - 1, 4));
      } finally {
        running = false;
        if (!disposed) { timer = setTimeout(() => void poll(), rerun ? 0 : delay); rerun = false; }
      }
    }
    const wake = () => { if (document.visibilityState !== "hidden") void poll(); };
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("focus", wake);
    window.addEventListener("online", wake);
    window.addEventListener("cloud-points-changed", wake);
    void poll();
    return () => { disposed = true; clearTimeout(timer); document.removeEventListener("visibilitychange", wake); window.removeEventListener("focus", wake); window.removeEventListener("online", wake); window.removeEventListener("cloud-points-changed", wake); };
  }, [active]);
  return unavailable;
}
