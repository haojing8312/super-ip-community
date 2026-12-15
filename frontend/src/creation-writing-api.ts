import { api, ApiError, type VideoCopyRun } from "./api";
import type { CandidateRequest } from "./generation/useRewriteCandidate";
export type WritingRequest = { request_id: string; expected_version: number; model_policy: "fast" | "configured" };
export type WritingRun = { id: string; request_id: string; creation_id: string; source_version: number; kind: string;
  status: VideoCopyRun["status"]; stage: string; created_at: string; started_at?: string | null; finished_at?: string | null;
  model: string; model_policy: "fast" | "configured"; preview_body?: string | null; candidate?: VideoCopyRun["candidate"]; error: { code: string; message: string } | null };
const path = (id: string) => `/creations/${encodeURIComponent(id)}/writing-runs`;
const send = (method: string, body: unknown) => ({ method, body: JSON.stringify(body) });
export const creationWritingApi = {
  list: (id: string, requestId?: string) => api<{ items: WritingRun[] }>(path(id) + (requestId ? "?" + new URLSearchParams({ request_id: requestId }) : "")),
  start: async (id: string, request: WritingRequest) => {
    const value = await api<{ run: WritingRun }>(path(id), send("POST", request));
    if (value?.run?.creation_id !== id || value.run.request_id !== request.request_id || value.run.source_version !== request.expected_version || !value.run.id) throw new ApiError(502, "writing_submission_unknown", "写稿提交结果尚未确认，请先查询原任务。");
    return value;
  },
  cancel: (id: string) => api<{ run: WritingRun }>(`/creation-writing/${encodeURIComponent(id)}/cancel`, send("POST", {})),
  candidate: (request: CandidateRequest) => api<{ run: WritingRun }>(`/creation-writing/${encodeURIComponent(request.runId)}/candidate`, send("POST", {
    request_id: request.id, action: request.action, expected_creation_version: request.creationVersion })),
};
