import { ApiError } from "./api";
export type RewriteUpdate = { id: string; status: string; stage: string; preview_body?: string | null; preview_seq?: number; error?: { message: string } | null };
export async function* streamRewrite(id: string, signal: AbortSignal): AsyncGenerator<RewriteUpdate> {
  const response = await fetch(`/api/video-copy/runs/${encodeURIComponent(id)}/stream`, { signal, headers: { Accept: "application/x-ndjson" } });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError(response.status, body.error?.code || "stream_unavailable", body.error?.message || "实时显示暂时中断，稿件仍在后台生成。");
  }
  if (!response.body) throw new Error("实时显示暂时不可用，稿件仍在后台生成。");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n"); buffer = lines.pop() || "";
      for (const line of lines) if (line.trim()) yield JSON.parse(line) as RewriteUpdate;
      if (done) { if (buffer.trim()) yield JSON.parse(buffer) as RewriteUpdate; break; }
      if (buffer.length > 300000) throw new Error("实时显示数据异常，已保留原稿。");
    }
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
}
