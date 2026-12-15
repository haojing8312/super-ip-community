import { api } from "./api";
import { acceptedProductionJob, type ProductionContext, type ProductionJob, type ProductionStartInput, type PublishInput } from "./production-api";
import { createTitleCoverApi } from "./title-cover-api";
export type PreparationSource = { source_kind: "ai_edit" | "media" | "content"; source_id: string };
export type PreparationSpeechJob = { id: string; stale?: boolean; business_number?: string; project_id: string; media_job_id: string; expected_version: number; status: string; stage: string; created_at: string; started_at?: string; finished_at?: string; reused?: boolean; result?: { text: string; segments: { start: number; end: number; text: string }[] } | null; partial_result?: { text: string }; progress?: { recognized_seconds?: number; duration?: number }; error?: { message: string } | null };
export type PreparationWorkspace = PreparationSource & { id: string; version: number; media_job_id: string; source_title: string; source_text: string; content_version: number; source_version: number;
  production_project_id?: string;
  legacy_materials?: { id: string; platform: string; title: string; description: string; version: number; source_version: number; file_url?: string }[] };
const json = (method: string, body: unknown) => ({ method, body: JSON.stringify(body) });
const path = (id: string) => `/publish-preparation/projects/${encodeURIComponent(id)}`;
export const preparationApi = {
  speechJob: (id: string) => api<{ job: PreparationSpeechJob }>(`/publish-preparation/speech-jobs/${encodeURIComponent(id)}`),
  speech: (id: string) => api<{ job: PreparationSpeechJob | null; available: boolean; message: string }>(path(id) + "/speech"),
  recognize: (id: string, expected_version: number, request_id: string) => api<{ job: PreparationSpeechJob }>(path(id) + "/speech", json("POST", { expected_version, request_id })),
  stopSpeech: (id: string, job: string) => api<{ job: PreparationSpeechJob }>(path(id) + `/speech/${encodeURIComponent(job)}/cancel`, json("POST", {})),
  workspace: (id: string) => api<{ workspace: PreparationWorkspace }>(`/publish-preparation/workspaces/${encodeURIComponent(id)}`),
  open: (source: PreparationSource) => api<{ workspace: PreparationWorkspace }>("/publish-preparation/workspaces", json("POST", source)),
  context: (id: string) => api<ProductionContext>(path(id) + "/context"),
  text: (id: string, body: string, expected_version: number) => api<{ workspace: PreparationWorkspace }>(path(id) + "/source-text", json("PUT", { body, expected_version })),
  publish: (id: string) => api<PublishInput & { source_key: string }>(path(id) + "/publish-input?unified_copy=true"),
};
export const preparationTitleCoverApi = createTitleCoverApi("/publish-preparation");
export const preparationJobsApi = {
  start: async (value: ProductionStartInput) => acceptedProductionJob(await api<{ job: ProductionJob }>("/publish-preparation/jobs", json("POST", value)), value),
  cancel: (id: string) => api<{ job: ProductionJob }>(`/publish-preparation/jobs/${encodeURIComponent(id)}/cancel`, json("POST", {})),
};
export const preparationFile = (job: ProductionJob) => `/api/publish-preparation/jobs/${encodeURIComponent(job.id)}/file`;
