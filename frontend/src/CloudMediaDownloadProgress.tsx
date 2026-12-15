import { isAuthenticationError } from "./feedback-policy";
import { useEffect, useState } from "react";
import { api, ApiError } from "./api";

type DownloadProgress = {
  phase: "transferring" | "verifying" | "completed" | "paused" | "failed";
  bytes_done: number;
  bytes_total: number | null;
};

function readableBytes(value: number) {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

export default function CloudMediaDownloadProgress({ jobId, active, downloading, onAuthError }: {
  jobId: string; active: boolean; downloading: boolean; onAuthError: (error: unknown) => void;
}) {
  const [progress, setProgress] = useState<DownloadProgress | null>(null);
  useEffect(() => {
    setProgress(null);
    if (!active) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    async function read() {
      try {
        const response = await api<{ progress: DownloadProgress | null }>(`/cloud-media/jobs/${encodeURIComponent(jobId)}/download-progress`, { signal: controller.signal });
        if (!alive) return;
        const value = response.progress;
        if (value && (!Number.isSafeInteger(value.bytes_done) || value.bytes_done < 0
          || value.bytes_total !== null && (!Number.isSafeInteger(value.bytes_total) || value.bytes_total < value.bytes_done || value.bytes_total < 1)
          || !["transferring", "verifying", "completed", "paused", "failed"].includes(value.phase))) return;
        setProgress(value);
        if (downloading || value?.phase === "transferring" || value?.phase === "verifying") timer = setTimeout(() => void read(), 750);
      } catch (error) {
        if (!alive) return;
        if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error);
        else if (downloading && !(error instanceof ApiError && error.status === 404)) timer = setTimeout(() => void read(), 2000);
      }
    }
    void read();
    return () => { alive = false; controller.abort(); clearTimeout(timer); };
  }, [jobId, active, downloading, onAuthError]);
  if (!progress || progress.phase === "completed" && !downloading) return null;
  const { bytes_done: done, bytes_total: total } = progress;
  const label = progress.phase === "verifying" ? "下载完成，正在校验…"
    : progress.phase === "completed" ? "下载完成，正在保存…"
    : progress.phase === "paused" ? "下载已暂停，可继续保存到本机"
    : progress.phase === "failed" ? "下载尚未完成，可重试保存到本机" : "正在下载到本机";
  return <div className="cloud-download-progress" role="status" aria-live="polite">
    <p>{label}</p>
    {total !== null ? <><progress aria-label="下载到本机的进度" value={done} max={total} /><small>{readableBytes(done)} / {readableBytes(total)} · {Math.floor(done / total * 100)}%</small></>
      : <small>已下载 {readableBytes(done)}</small>}
  </div>;
}
