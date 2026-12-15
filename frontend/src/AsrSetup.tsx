import { useEffect, useRef, useState } from "react";
import { api, ApiError, type VideoAsrStatus } from "./api";
import { isAuthenticationError } from "./feedback-policy";
import AsyncTaskNotice from "./AsyncTaskNotice";

type Props = { active: boolean; onAuthError: (error: unknown) => void; onReady?: () => void; onStatus?: (status: VideoAsrStatus) => void; onSettings?: () => void; onWorkDirectory?: () => void; purpose?: "extract" | "brain"; refreshKey?: string | number; preparationBlocked?: boolean; capability?: "asr" | "alignment" };

/** Read-only cloud service status. Never install or submit a speech job. */
export default function AsrSetup({ active, onAuthError, onReady, onStatus, refreshKey, capability = "asr" }: Props) {
  const [state, setState] = useState<VideoAsrStatus | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const callbacks = useRef({ onAuthError, onReady, onStatus });
  callbacks.current = { onAuthError, onReady, onStatus };
  useEffect(() => {
    if (!active) return;
    let live = true;
    let controller: AbortController | null = null;
    let sequence = 0;
    const read = async () => {
      const current = ++sequence;
      controller?.abort();
      const requestController = new AbortController();
      controller = requestController;
      const timeout = AbortSignal.timeout(60000);
      setError("");
      callbacks.current.onStatus?.({ available: false, backend: "volcengine_cloud", configured: false, missing: [], message: "正在读取语音服务状态。" });
      try {
        const result = await api<VideoAsrStatus>("/media/video-asr/status", { signal: AbortSignal.any([requestController.signal, timeout]) });
        if (!live || current !== sequence) return;
        setState(result); callbacks.current.onStatus?.(result);
        if (result.available) callbacks.current.onReady?.();
      } catch (reason) {
        if (!live || current !== sequence) return;
        setState(null);
        callbacks.current.onStatus?.({ available: false, backend: "volcengine_cloud", configured: false, missing: [], message: "语音服务状态未更新，请重新检查。" });
        if (reason instanceof ApiError && isAuthenticationError(reason)) callbacks.current.onAuthError(reason);
        else setError(timeout.aborted ? "语音服务状态读取超时，请重新检查。" : reason instanceof Error ? reason.message : "语音服务状态读取失败，请重新检查。");
      }
    };
    setState(null); void read();
    const refresh = () => { void read(); };
    window.addEventListener("media-config-changed", refresh);
    return () => { live = false; sequence++; controller?.abort(); window.removeEventListener("media-config-changed", refresh); };
  }, [active, refreshKey, capability, retry]);
  if (!active) return null;
  return <AsyncTaskNotice active={!state?.available || Boolean(error)} label={error ? "语音服务状态未更新" : state ? "语音服务暂不可用" : "正在检查语音服务…"}>
    <p>{error || state?.message || "正在读取云语音服务状态。"}</p>
    <p>语音转写与逐字对齐使用云端服务，处理前确认费用；历史记录和结果仍可查看。</p>
    <button type="button" className="secondary" onClick={() => setRetry(value => value + 1)}>重新检查状态</button>
  </AsyncTaskNotice>;
}
