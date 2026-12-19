import { api, type MediaAsset } from "./api";
import type { CloudQuote, CloudJob, CloudBillingInfo } from "./cloud-media-api";

export type ReferenceExecution = {
  id?: string | null; execution_id?: string | null; build_id?: string | null; status?: string;
  started_at?: string | null; finished_at?: string | null; elapsed_seconds?: number | null;
  reference_asset_id?: string | null; presenter_job_id?: string | null;
  build_submission_pending?: boolean; hypit_outcome?: "failed" | "complete" | null;
};
export type ReferenceJob = {
  id: string; business_number?: string; version: number;
  status: "awaiting_analysis" | "ready" | "running" | "succeeded" | "failed" | "interrupted";
  brief: string; transcript: string; reference: MediaAsset;
  frames: { index: number; time: number; url: string }[];
  analysis: string; own_script: string;
  segments: { start: number; end: number; role: string; adaptation: string }[];
  progress: number; stage: string; error: { code: string; message: string } | null;
  build_id?: string; build_submission_pending?: boolean; hypit_outcome?: "failed" | "complete" | null;
  presenter_job_id?: string | null; presenter_script?: string | null;
  presenter_stale?: boolean;
  plan_compatibility?: { status: "needs_update" | "current"; version: string; message: string };
  execution_id?: string | null; started_at?: string | null; finished_at?: string | null; elapsed_seconds?: number | null;
  execution_history?: ReferenceExecution[];
  analysis_job_id?: string | null; analysis_status?: string;
  analysis_job?: { id: string; status: string; stage?: string; error?: { message?: string } | null } | null;
  analysis_run?: { id: string; status: "running" | "succeeded" | "failed" | "interrupted"; started_at?: string; finished_at?: string; elapsed_seconds?: number; error?: { message?: string } | null } | null;
  composition_run?: { id: string; status: string; started_at?: string; finished_at?: string; elapsed_seconds?: number; error?: { message?: string } | null } | null;
  generation_plan?: { model_code?: string; shots?: ShotInput[] };
  workflow_mode?: "adaptation" | "replacement" | "scenario";
  legacy_read_only?: boolean;
  legacy_build_recoverable?: boolean;
  replacement_batch_id?: string;
};
export type ModelParameter = {
  type?: string; title?: string; description?: string; enum?: (string | number | boolean)[];
  default?: string | number | boolean; minimum?: number; maximum?: number;
};
export type ModelSchema = { properties?: Record<string, ModelParameter>; required?: string[] };
export type GenerationModel = {
  modelCode: string; name: string; enabled: boolean; unavailableReason?: string;
  parameterSchema?: ModelSchema; assetSlots?: unknown[]; outputKinds?: string[];
};
export type ShotInput = {
  id: string; prompt: string; duration_seconds: number;
  parameters: Record<string, string | number | boolean>; assets: { slot: string; asset_id: string }[];
};
export type GenerationShot = ShotInput & {
  status: string; model_code?: string; cloud_job_id?: string; cloud_task_id?: string; task_id?: string;
  job_id?: string;
  execution?: { businessNumber?: string; modelCode?: string; createdAt?: string; startedAt?: string; finishedAt?: string; actualPoints?: string };
  file_url?: string; points?: string | number; final_points?: string | number;
  billing?: CloudBillingInfo;
  started_at?: string; finished_at?: string; elapsed_seconds?: number;
  error?: { code?: string; message?: string } | null;
};
export type GenerationBatch = {
  id: string; job_id?: string; request_id?: string; status: string; model_code?: string; shots: GenerationShot[];
  business_number?: string;
  plan_current?: boolean;
  quote?: Omit<CloudQuote, "operation"> & { operation: "video_generate" | "video_transform" };
  replacement?: { mode: "person" | "product" | "both"; part_count: number; source_duration: number;
    selection: { mode: string; person_asset_id: string | null; product_asset_id: string | null };
    assembly: { status: string; error?: { message?: string }; elapsed_seconds?: number } };
  confirmed_at?: string | null; created_at?: string; error?: { message?: string } | null;
};
export type GenerationState = {
  batch: GenerationBatch | null; history: GenerationBatch[]; available_points: string | number; job_version: number;
};
export type PresenterDirectory = {
  completed: { id: string; name: string; script: string; duration?: number; file_url?: string }[];
  avatars: MediaAsset[];
  voices: { id?: string; voice_asset_id?: string; name: string; status?: string }[];
};
export type NarrationCloudJob = CloudJob & { business_number?: string; local_record_id?: string };
export type NarrationState = {
  job: ReferenceJob; stage?: string; request_id?: string; status?: string;
  audio_job?: NarrationCloudJob | null; avatar_job?: NarrationCloudJob | null;
  cloud_job?: NarrationCloudJob | null;
  unresolved_request_id?: string | null;
  presenter_stale?: boolean;
  history?: { id: string; business_number?: string; request_id: string; stage: string; status: string; cloud_job_id?: string | null; started_at?: string; finished_at?: string; elapsed_seconds?: number; error?: { message?: string } | null }[];
};
const json = (value: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(value), signal: AbortSignal.timeout(180_000) });
const jobPath = (id: string) => `/remix/jobs/${encodeURIComponent(id)}`;
export const referenceGenerationApi = {
  models: () => api<{ models: GenerationModel[] }>("/remix/generation/models"),
  state: (id: string) => api<GenerationState>(`${jobPath(id)}/generation`),
  quote: (id: string, input: { expected_version: number; request_id: string; model_code: string; shots: ShotInput[] }) => api<GenerationState>(`${jobPath(id)}/generation/quotes`, json(input)),
  submit: (id: string, batchId: string, points: string | number) => api<GenerationState>(`${jobPath(id)}/generation/submit`, json({ batch_id: batchId, accepted_points: points })),
  recover: (id: string, batchId: string) => api<GenerationState>(`${jobPath(id)}/generation/recover`, json({ batch_id: batchId })),
  analyze: (id: string, version: number) => api<{ job: ReferenceJob; analysis_job_id: string }>(`${jobPath(id)}/analyze`, json({ expected_version: version })),
  presenters: () => api<PresenterDirectory>("/remix/presenters"),
  bindPresenter: (id: string, version: number, presenterId: string) => api<{ job: ReferenceJob }>(`${jobPath(id)}/presenter`, json({ expected_version: version, presenter_job_id: presenterId })),
  clearPresenter: (id: string, version: number) => api<{ job: ReferenceJob }>(`${jobPath(id)}/presenter/clear`, json({ expected_version: version })),
  saveScript: (id: string, version: number, script: string) => api<{ job: ReferenceJob }>(`${jobPath(id)}/script`, { method: "PUT", body: JSON.stringify({ expected_version: version, own_script: script }) }),
  narration: (id: string) => api<NarrationState>(`${jobPath(id)}/narration`),
  narrationQuote: (id: string, input: { expected_version: number; request_id: string; stage: "audio" | "avatar"; avatar_asset_id?: string; voice_asset_id?: string }) => api<{ quote: CloudQuote; available_points: string | number; request_id: string; stage: string }>(`${jobPath(id)}/narration/quotes`, json(input)),
  narrationSubmit: (id: string, requestId: string, quoteId: string, points: string | number) => api<{ job: ReferenceJob; cloud_job: CloudJob }>(`${jobPath(id)}/narration/submit`, json({ request_id: requestId, quote_id: quoteId, accepted_points: points })),
  narrationRecover: (id: string, requestId: string) => api<NarrationState>(`${jobPath(id)}/narration/recover`, json({ request_id: requestId })),
  compose: (id: string, input: { expected_version: number; batch_id?: string; include_presenter: boolean }) => api<{ job: ReferenceJob }>(`${jobPath(id)}/compose`, json(input)),
};

export const generationModelCode = (model: GenerationModel) => model.modelCode;
export const generationSchema = (model?: GenerationModel) => model?.parameterSchema || {};
export const generationRunning = (status?: string) => ["queued", "submitting", "running", "generating", "downloading", "archiving"].includes(status || "");
export const generationUncertain = (status?: string) => ["unknown", "attention", "submission_unknown", "submission_uncertain", "reconciliation_required", "interrupted"].includes(status || "");
export function generationStateLabel(status?: string) {
  const labels: Record<string, string> = { quoted: "等待确认", queued: "等待处理", submitting: "正在提交", running: "正在生成", generating: "正在生成", downloading: "正在保存", archiving: "正在保存", succeeded: "已完成", failed: "生成失败", partial: "部分完成", partially_succeeded: "部分完成", cancelled: "未提交", rejected: "未提交", not_submitted: "未提交", unknown: "进度待查询", attention: "进度待查询", submission_unknown: "进度待查询", submission_uncertain: "进度待查询", reconciliation_required: "状态待核对", interrupted: "进度待查询" };
  return labels[status || ""] || "等待更新";
}
