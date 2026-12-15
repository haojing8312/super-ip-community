import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type MediaConfig, type MediaExecution } from "./api";

/** New desktop tasks use cloud generation; saved legacy modes remain untouched. */
export default function useMediaExecution(active: boolean, onAuthError: (error: unknown) => void) {
  const [execution, setExecution] = useState<MediaExecution>("cloud");
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const auth = useRef(onAuthError); auth.current = onAuthError;
  const sequence = useRef(0);
  const request = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    const current = ++sequence.current;
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    setReady(false); setError("");
    try {
      await api<{ config: MediaConfig }>("/media/config", { signal: controller.signal });
      if (current !== sequence.current) return;
      setExecution("cloud"); setReady(true);
    } catch (failure) {
      if (controller.signal.aborted || current !== sequence.current) return;
      if (failure instanceof ApiError && [401, 403].includes(failure.status)) auth.current(failure);
      else setError(failure instanceof Error ? failure.message : "无法读取制作配置，请重试。");
    }
  }, []);
  useEffect(() => {
    if (!active) return;
    void refresh();
    const changed = () => { void refresh(); };
    window.addEventListener("media-config-changed", changed);
    return () => {
      ++sequence.current; request.current?.abort();
      window.removeEventListener("media-config-changed", changed);
    };
  }, [active, refresh]);
  return { execution, ready, error, refresh };
}
