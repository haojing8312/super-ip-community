import type { LongEditProgress, EditingExecutionCapability, EditingMethodReadiness } from "./edit-effects-types";
import type { CloudBillingInfo, CloudQuote } from "./cloud-media-api";
import type { CloudNodeProgress } from "./CloudTaskProgress";
import { api, ApiError, type MediaAsset, type MediaJob } from "./api";
import type { SpeechProfile } from "./speech-controls";
import type { ReferenceArtifact } from "./reference-clone";
import type { ChannelCopy } from "./channel-copy";

export type ProductionStep = 3 | 4 | 5 | 6 | 7;
export type ProductionKind = "narration" | "avatar" | "captions" | "edit" | "metadata" | "cover";
export type CaptionSegment = { id: string; start: number; end: number; text: string; overlay_asset_id?: string };
export type CoverLayer = { text: string; x: number; y: number; font_size: number; color: string; rotation: number };
export type ProductionMetadata = { title: string; description: string; tags: string[]; cover_lines: string[] };
export type ProductionAsset = { id: string; kind: MediaAsset["kind"] | "image" | "bgm"; name: string; version?: number; warnings?: string[]; available?: boolean; reason?: string; duration?: number; width?: number; height?: number; file_url?: string };
export type ProductionJob = {
  raw_output?: string; raw_output_truncated?: boolean;
  effect_id?: string; effect_revision?: string; effect_version?: number;
  reference_edit_job_id?: string | null; edit_batch_id?: string;
  business_number?: string; parent_task_id?: string; parent_business_number?: string;
  agent_edit?: { model?: string; events?: { at: number; stage: string; message: string }[]; long_edit?: LongEditProgress };
  can_resume?: boolean;
  id: string; project_id: string; kind: ProductionKind; creation_id: string; revision: number;
  request_id?: string;
  source_job_id: string | null; status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted" | "reconciliation_required";
  execution?: "cloud" | "local";
  recovery_required?: boolean; can_retry_save?: boolean;
  points?: string | number; billing_status?: "reserved" | "captured" | "released"; cloud_job_id?: string;
  cloud_billing?: CloudBillingInfo;
  cloud_recovery?: { status: string; job_id: string; completed_parts?: number; total_parts?: number; can_continue: boolean; can_retry_assembly: boolean };
  cloud_progress?: CloudNodeProgress;
  progress: number; stage: string; error: { code: string; message: string } | null;
  inputs: Record<string, unknown> & { options?: Record<string, unknown> };
  output: (Partial<ProductionMetadata> & { channel_metadata?: Record<string, ChannelCopy>; channel_rules_revision?: string; warnings?: string[]; duration?: number; width?: number; height?: number; segments?: CaptionSegment[]; media_job_id?: string; points?: string | number; billing_status?: string; engine?: string; prompt?: string; publish_metadata?: ProductionMetadata; summary?: string; long_edit?: LongEditProgress; review_notes?: { code?: string; message?: string }[] }) | null;
  editing_retired?: boolean; retirement_message?: string;
  created_at: string; updated_at: string; stale: boolean; can_resume_original?: boolean; file_url?: string;
};
export type ProductionCapability = { ai_available?: boolean; agent?: EditingExecutionCapability & { model: string; methods?: EditingMethodReadiness }; speech?: SpeechProfile; speed?: { supported: boolean; min: number; max: number }; available?: boolean; configured?: boolean; engine?: string; model?: string; reason?: string; message?: string; emotions?: string[]; emotion?: { supported?: boolean; choices?: string[] }; templates?: string[]; multi_shot?: boolean };
export type ProductionWorkspace = { version: number; selected: Partial<Record<ProductionKind, string>>; metadata: ProductionMetadata; title_cover?: { ready: boolean; channels: string[]; source_job_id: string; version: number } };
export type ProductionContext = {
  project_id: string; creation: { id: string; version: number; revision: number; title: string; body: string; approved: boolean } | null;
  workspace: ProductionWorkspace; jobs: ProductionJob[]; assets: ProductionAsset[];
  capabilities: Partial<Record<ProductionKind, ProductionCapability>>;
  unresolved_cloud_jobs?: ProductionJob[];
  article_short?: { id: string; sha256: string; title: string; url: string;
    images: { id: string; version: number; name: string }[] };
};
export type ProductionState = { artifact: ReferenceArtifact; statusText: string; busy: boolean; canNext: boolean; nextLabel?: string; unlockedSteps?: number[]; next?: () => void };
export type PublishInput = { media_job: MediaJob; cover_data_url?: string; title: string; body: string; tags: string[]; copy_source?: import('./manual-publishing-api').ManualCopySource; channels?: string[]; channel_covers?: Record<string, string>; channel_cover_variants?: Record<string, {usage:string;data_url:string}[]>; channel_metadata?: Record<string, ChannelCopy> };
const id = (value: string) => encodeURIComponent(value);
const json = (method: string, value?: unknown): RequestInit => ({ method, body: JSON.stringify(value ?? {}) });
export type ProductionStartInput = { request_id: string; project_id: string; kind: ProductionKind; source_job_id?: string; options: Record<string, unknown> };
export function acceptedProductionJob(result: { job: ProductionJob }, value: ProductionStartInput) {
  if (!result?.job || typeof result.job.id !== "string" || !result.job.id || result.job.request_id !== value.request_id || result.job.project_id !== value.project_id || result.job.kind !== value.kind || !["queued", "running", "succeeded", "failed", "cancelled", "interrupted", "reconciliation_required"].includes(result.job.status)) throw new ApiError(502, "submission_uncertain", "提交结果尚未确认，请先查看上次任务，避免重复扣费。");
  return result;
}
export const productionApi = {
  context: (projectId: string) => api<ProductionContext>(`/production/context?project_id=${id(projectId)}`),
  jobs: (projectId: string) => api<{ items: ProductionJob[] }>(`/production/jobs?project_id=${id(projectId)}`),
  start: async (value: ProductionStartInput) => {
    const result = await api<{ job: ProductionJob }>("/production/jobs", { ...json("POST", value), signal: AbortSignal.timeout(180_000) });
    return acceptedProductionJob(result, value);
  },
  job: (jobId: string) => api<{ job: ProductionJob }>(`/production/jobs/${id(jobId)}`),
  cancel: (jobId: string) => api<{ job: ProductionJob }>(`/production/jobs/${id(jobId)}/cancel`, json("POST")),
  recover: (jobId: string) => api<{ job: ProductionJob }>(`/production/jobs/${id(jobId)}/recover`, json("POST")),
  continueQuote: (jobId: string, requestId: string) => api<{ quote: CloudQuote; source_job_id: string }>(`/production/jobs/${id(jobId)}/continue-quote`, json("POST", { request_id: requestId })),
  continueCloud: (jobId: string, payload: { request_id: string; quote_id: string; accepted_points: string | number; source_job_id: string }) => api<{ job: ProductionJob }>(`/production/jobs/${id(jobId)}/continue`, json("POST", payload)),
  select: (projectId: string, kind: ProductionKind, jobId: string) => api<{ workspace: ProductionWorkspace }>("/production/select", json("POST", { project_id: projectId, kind, job_id: jobId })),
  metadata: (projectId: string, value: ProductionMetadata & { expected_version: number }) => api<{ workspace: ProductionWorkspace }>(`/production/projects/${id(projectId)}/metadata`, json("PUT", value)),
  publishInput: (projectId: string) => api<PublishInput>(`/production/projects/${id(projectId)}/publish-input?unified_copy=true`),
  refreshVideo: (projectId: string) => api<{ changed: boolean; job_id?: string }>(`/production/projects/${id(projectId)}/refresh-video`, { ...json("POST"), signal: AbortSignal.timeout(660000) }),
  assets: () => api<{ items: ProductionAsset[] }>("/production/assets"),
  mediaAssets: () => api<{ items: MediaAsset[] }>("/media/assets"),
  voiceSample: (value: { asset_id: string; start: number; end: number; name: string }) => api<{ asset: MediaAsset }>("/production/voice-sample", json("POST", value)),
};
export async function importProductionAsset(file: File, kind: ProductionAsset["kind"], name: string, signal?: AbortSignal) {
  const extra = kind === "image" || kind === "bgm";
  const query = new URLSearchParams({ kind, name });
  const response = await fetch(`/api/${extra ? "production/assets/import" : "media/import"}?${query}`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, body: file, signal });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(response.status, result.error?.code || "asset_import_failed", result.error?.message || "素材导入失败，请重试。");
  return result as { asset: ProductionAsset };
}
export const jobNames: Record<ProductionKind, string> = { narration: "配音", avatar: "数字人视频", captions: "字幕", edit: "剪辑成片", metadata: "标题文案", cover: "封面" };
export const jobStatuses: Record<ProductionJob["status"], string> = { queued: "等待处理", running: "正在处理", succeeded: "已完成", failed: "失败", cancelled: "已取消", interrupted: "已中断", reconciliation_required: "待管理员核对" };
export const jobRunning = (job?: ProductionJob | null) => Boolean(job && ["queued", "running"].includes(job.status));
export function productionFile(job: ProductionJob) { return `/api/production/jobs/${id(job.id)}/file`; }
export function mediaAssetFile(asset: Pick<MediaAsset, "id">) { return `/api/media/assets/${id(asset.id)}/file`; }
export function productionAssetFile(asset: ProductionAsset) {
  if (asset.file_url?.startsWith("/api/")) return asset.file_url;
  return asset.kind === "image" || asset.kind === "bgm" ? `/api/production/assets/${id(asset.id)}/file` : mediaAssetFile(asset);
}
export function capabilityReady(capability?: ProductionCapability) { return capability?.available === true || capability?.available === undefined && capability?.configured === true; }
