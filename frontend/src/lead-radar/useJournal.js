import { useEffect, useState } from "react";
import { api } from "../api";

export default function useJournal() {
  const [result, setResult] = useState({ loaded: false, items: [], failed: false, at: null });
  useEffect(() => {
    const controller = new AbortController();
    let timer,
      fetching = false;
    async function read() {
      if (fetching || controller.signal.aborted) return;
      clearTimeout(timer);
      fetching = true;
      try {
        if (document.hidden) return;
        const page = await api("/acquisition/overview", {
          headers: { "X-Lead-Workspace": "1" },
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]),
        });
        if (!Array.isArray(page.items)) throw Error("任务记录格式错误");
        if (!controller.signal.aborted)
          setResult({ loaded: true, items: page.items, failed: false, at: Date.now() });
      } catch {
        if (!controller.signal.aborted) setResult((old) => ({ ...old, failed: true }));
      } finally {
        fetching = false;
        if (!controller.signal.aborted) timer = setTimeout(read, 5000);
      }
    }
    read();
    document.addEventListener("visibilitychange", read);
    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", read);
    };
  }, []);
  return result;
}
