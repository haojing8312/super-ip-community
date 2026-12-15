import { api, ApiError, type VideoCopyProject } from "./api";

export type LearningKind = "topics" | "marketing" | "brain" | "scripts";
export type LearningStatus = "queued" | "running" | "awaiting_workbuddy" | "completed" | "incomplete" | "failed" | "cancelled" | "interrupted";
export type LearningInputs = {
  industry?: string; persona_direction?: string; persona?: string; audience?: string;
  product_name?: string; selling_points?: string; offer?: string; template_id?: string; target_words?: number;
};
export type LearningSampleInput =
  | { kind: "link"; url: string }
  | { kind: "video_text"; source_id: string; text_id: string }
  | { kind: "user_text"; title: string; text: string; url: string; spoken_complete?: boolean };
export type LearningSample = {
  id: string; title: string; text: string; source_url?: string; text_kind?: string; observed_at?: string;
  provenance?: string; author?: string; account_url?: string; account_match?: boolean | string;
  limitations?: string | string[]; source_id?: string; text_id?: string;
  cached_from_run_id?: string; spoken_complete?: boolean;
};
export type LearningBrain = {
  id: string; version: number; name: string; homepage_url: string; mode: "shallow" | "deep";
  name_source?: "manual" | "profile" | "sample" | "pending"; name_notice?: string;
  samples: LearningSampleInput[]; latest_run_id: string | null; created_at: string; updated_at: string;
};
export type LearningTopic = { id: string; title: string; hook: string; angle: string; source_refs: string[] };
export type LearningCandidate = { id: string; title: string; body: string; notes: string };
export type LearningResult = {
  account_profile?: Record<"industry" | "audience" | "offering" | "persona", { conclusion: string; certainty: "observed" | "inferred" | "unknown"; source_refs: string[] }> | null;
  opportunity: string; style_analysis: string; limitations: string[]; topics: LearningTopic[];
  candidates: LearningCandidate[]; findings: { sample_id: string; excerpt: string; observation: string }[];
  coverage?: LearningRun["coverage"];
};
export type LearningRunEvent = {
  seq: number; at: string; kind: "stage" | "mcp" | "tool" | "lifecycle";
  code: "queued" | "starting" | "reading_context" | "generating" | "completed" | "incomplete" | "failed" | "cancelled" | "interrupted"
    | "mcp_ready" | "mcp_pending" | "tool_started" | "tool_ok" | "tool_pending" | "tool_error" | "schema_validation";
  tool?: string;
};
export type LearningRun = {
  raw_output?: string; raw_output_truncated?: boolean;
  can_retry_save?: boolean;
  id: string; version: number; kind: LearningKind; inputs: LearningInputs; brain_id: string | null;
  brain_version: number | null; parent_run_id: string | null; topic_id: string | null;
  status: LearningStatus; stage: string; result: LearningResult | null;
  error: { code: string; message: string } | null; created_at: string; updated_at: string;
  samples?: LearningSample[];
  source_catalog?: { status: string; code?: string; message?: string; items: unknown[] };
  actual_samples?: LearningSample[];
  coverage?: { mode: "shallow" | "deep"; actual: number; target: number; sample_count: number; verified_account_count: number; limited: boolean; cached_sample_count?: number };
  brain_snapshot?: LearningBrain | null;
  execution_mode?: "workbuddy";
  recovery_of_run_id?: string;
  sample_read_job?: { status: "pending" | "failed"; url: string; error?: { code: string; message: string } };
  cached_sample_count?: number;
  events?: LearningRunEvent[];
};
export type LearningRunInput = {
  kind: LearningKind; inputs: LearningInputs; brain_id?: string; brain_version?: number;
  parent_run_id?: string; topic_id?: string;
};
export type LearningTemplate = { id: string; name: string; description: string };
export type LearningRunPage = { items: LearningRun[]; next_cursor?: number | null };
const json = (method: string, value?: unknown): RequestInit => ({ method, ...(value === undefined ? {} : { body: JSON.stringify(value) }) });
const path = (id: string) => encodeURIComponent(id);
export async function* streamLearningRunEvents(id: string, after: number, signal: AbortSignal): AsyncGenerator<LearningRunEvent> {
  const response = await fetch(`/api/learning/runs/${path(id)}/events?after=${after}`, {
    headers: { Accept: "application/x-ndjson" }, signal,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError(response.status, body.error?.code || "request_failed", body.error?.message || "处理进度暂时无法读取，请稍后重试");
  }
  if (!response.body) throw new Error("实时连接未建立");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) if (line.trim()) yield JSON.parse(line) as LearningRunEvent;
      if (done) {
        if (buffer.trim()) yield JSON.parse(buffer) as LearningRunEvent;
        break;
      }
      if (buffer.length > 65536) throw new Error("处理进度暂时无法显示，请稍后重试");
    }
  } finally {
    reader.releaseLock();
  }
}
export const learningApi = {
  openBrowser: (homepageUrl: string) => api<{ status: string; message: string }>("/learning/browser/open", json("POST", { homepage_url: homepageUrl })),
  templates: () => api<{ items: LearningTemplate[] }>("/learning/templates"),
  brains: () => api<{ items: LearningBrain[] }>("/learning/brains"),
  brain: (id: string) => api<{ brain: LearningBrain }>(`/learning/brains/${path(id)}`),
  createBrain: (value: Pick<LearningBrain, "name" | "homepage_url" | "mode" | "samples"> & { request_id: string }) =>
    api<{ brain: LearningBrain }>("/learning/brains", { ...json("POST", value), signal: AbortSignal.timeout(35000) }),
  saveBrain: (id: string, value: Pick<LearningBrain, "name" | "homepage_url" | "mode" | "samples"> & { expected_version: number }) =>
    api<{ brain: LearningBrain }>(`/learning/brains/${path(id)}`, { ...json("PUT", value), signal: AbortSignal.timeout(35000) }),
  deleteBrain: (id: string, version: number) => api<{ brain: LearningBrain }>(`/learning/brains/${path(id)}`, json("DELETE", { expected_version: version })),
  runs: (options: { kind?: LearningKind; brain_id?: string; limit?: number; before?: number } = {}) => {
    const query = new URLSearchParams(Object.entries(options).map(([key, value]) => [key, String(value)]));
    return api<LearningRunPage>(`/learning/runs${query.size ? `?${query}` : ""}`);
  },
  run: (id: string) => api<{ run: LearningRun }>(`/learning/runs/${path(id)}`),
  start: (value: LearningRunInput & { request_id: string }) => api<{ run: LearningRun }>("/learning/runs", json("POST", value)),
  retrySave: (id: string) => api<{ run: LearningRun }>(`/learning/runs/${path(id)}/retry-save`, json("POST")),
  cancel: (id: string) => api<{ run: LearningRun }>(`/learning/runs/${path(id)}/cancel`, json("POST")),
  adopt: (id: string, candidateId: string, requestId: string) =>
    api<{ project: VideoCopyProject; adoption: { project_id?: string; creation_id?: string } }>(`/learning/runs/${path(id)}/adopt`, json("POST", { request_id: requestId, candidate_id: candidateId })),
};
