import { api } from "./api";
import type { TaskTarget } from "./task-records";
import type { WorkflowExecution, WorkflowExecutionSummary } from "./workflow-execution-api";

export type HistoryTarget = { source: TaskTarget["source"] | "writing" | "transcription" | "voices" | "scenes" | "orchestration" | "downloads" | "reviews" | "covers"; id: string };
export type HistoryTask = {
  execution?: WorkflowExecutionSummary | null;
  key: string; task_number: string; target: HistoryTarget; title: string; kind: string; status: string;
  state: "running" | "attention" | "ended"; created_at: string | null; updated_at: string | null;
  attempt_count: number; is_workflow: boolean;
};
export type TaskTiming = { created_at: string | null; started_at: string | null; finished_at: string | null;
  queue_seconds: number | null; processing_seconds: number | null; total_seconds: number | null; imported: boolean };
export type HistoryAttempt = {
  business_number?: string | null; cloud_business_number?: string | null; workflow_number?: string | null;
  key: string; id: string; kind: string; label: string; status: string; state: HistoryTask["state"]; attempt_number: number;
  selected: boolean; reference: boolean; timing: TaskTiming; cloud_timing: TaskTiming | null; stale: boolean | null; execution: "cloud" | "local";
  timing_basis: "cloud" | "local_tracking" | "local"; provider_run_seconds: number | null;
  identifiers: { workflow_id: string | null; execution_id: string; cloud_job_id: string | null; request_id: string | null };
  model: string | null; parameters: Record<string, string | number | boolean>;
  input_text: string; output_text: string; assets: { role: string; id: string; name: string; version: number | null; preview_url?: string }[];
  revision: number | null; revision_role: "input" | "output"; creation_id: string; source_job_id: string | null;
  actual_points: string | null; billing_status: string; duration_seconds: number | null;
  file_url: string | null; error: string | null; target: HistoryTarget;
};
export type HistoryPage = { items: HistoryTask[]; next_cursor: string | null; running_count: number; attention_count?: number };
export type HistoryDetail = { task: HistoryTask; attempts: HistoryAttempt[]; total: number; next_offset: number | null;
  execution?: WorkflowExecution | null;
  destination?: TaskTarget | null; destinations?: { target: TaskTarget; label: string }[]; destination_message?: string;
  revisions: { creation_id: string; number: number; title: string; body: string; created_at: string; actor: "user" | "agent" }[];
  totals: { processing_seconds_sum: number | null; timed_attempts: number; own_attempts: number; references: number; recorded_span_seconds: number | null;
    actual_points: string | null; settled_attempts: number; billing_pending: number } };
export type HistoryFilters = { kind: string; model: string; since: string; until: string };
export const emptyHistoryFilters: HistoryFilters = { kind: "", model: "", since: "", until: "" };
export function historyQuery(query: string, filters: HistoryFilters = emptyHistoryFilters) {
  return new URLSearchParams({ q: query, ...filters });
}
export const taskHistory = {
  list: (query: string, state: string, before: string | null, signal: AbortSignal, filters: HistoryFilters = emptyHistoryFilters) => api<HistoryPage>(`/task-activity/history?${new URLSearchParams({ q: query, state, ...filters, ...(before ? { before } : {}) })}`, { signal }),
  detail: (target: HistoryTarget, offset: number, signal: AbortSignal) => api<HistoryDetail>(`/task-activity/history/${encodeURIComponent(target.source)}/${encodeURIComponent(target.id)}?offset=${offset}`, { signal }),
};
export function formatTaskTime(value: string | null) {
  return value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "未记录";
}
export function formatTaskDuration(seconds: number | null) {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "未记录";
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 2 : 1)} 秒`;
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600), minutes = Math.floor(total % 3600 / 60), rest = total % 60;
  return `${hours ? `${hours} 小时 ` : ""}${minutes ? `${minutes} 分 ` : ""}${rest} 秒`;
}
