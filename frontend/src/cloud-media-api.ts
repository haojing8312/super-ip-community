import { formatPoints } from "./points";
import type { CloudNodeProgress } from "./CloudTaskProgress";
import { api, ApiError, type Session } from "./api";
import { clearCloudIntent, readCloudIntents } from "./cloud-submission-intents";
import { acceptedProductionJob, productionApi } from "./production-api";
import type { SpeechProfile } from "./speech-controls";
import type { CloudSpeechModel } from "./CloudSpeechModelSelect";

export type CloudBillingInfo = {mode: "actual_cost_v1" | "composite_v1"; reservationMode?: "initial_hold_v1"; status?: "reserved" | "awaiting_cost" | "awaiting_confirmation" | "awaiting_funds" | "captured"; multiplier?: string | number; reservedPoints?: string | number; frozenPoints?: string | number; finalPoints?: string | number; additionalPoints?: string | number; costCny?: string | number};
export type CloudPoints = { balance: string | number; frozen: string | number; available: string | number };
export type CloudOperation = "voice_clone" | "tts" | "lip_sync" | "photo_avatar" | "economy_avatar";
export type CloudCapabilities = { enabled: boolean; provider?: string; speech?: SpeechProfile; speech_models?: CloudSpeechModel[]; operations: Partial<Record<CloudOperation, { enabled: boolean; points?: string | number; pointsPerCharacter?: string | number; minPoints?: string | number; pointsPerSecond?: string | number; billingMode?: string; costMultiplier?: string | number; ultraPointsPerSecond?: string | number; acceptsVideoTemplate?: boolean; segmentedGeneration?: boolean; maxDurationSeconds?: number }>> };
export type CloudVoice = { voice_asset_id: string; cloud_voice_id: string; name: string; status: string; sample_sha256?: string };
export type CloudAvatar = { avatar_asset_id: string; cloud_asset_id: string; name: string; status: string };
export type CloudSpeechInput = {
  text: string; model_code: string;
  voice: { id: string; version: number; sha256?: string };
  controls: { speed: number; emotion: string; pitch: number; volume: number; emotion_audio_asset_id: string | null;
    emotion_prompt: string | null; emotion_strength: number | null; dialect: string | null; model_parameters: Record<string, string | number | boolean> };
  emotion_audio?: { id: string; version: number; sha256?: string };
};
export type CloudJob = {
  id: string; requestId?: string; request_id?: string; operation: CloudOperation;
  model_code?: string;
  speech_input?: CloudSpeechInput;
  status: "queued" | "submitting" | "running" | "succeeded" | "failed" | "reconciliation_required";
  progress?: CloudNodeProgress;
  points: string | number; createdAt?: string; created_at?: string; name?: string; stage?: string;
  timing?: { warningMinutes: number; timeoutMinutes: number; createdAt: string; deadlineAt: string; slow: boolean; timedOut: boolean };
  settlement?: "reserved" | "captured" | "released"; billing_status?: string;
  result?: { billing?: CloudBillingInfo; voiceId?: string; assetId?: string; templateAssetId?: string; stage?: string; durationSeconds?: number; completedParts?: number; totalParts?: number; canRetryAssembly?: boolean; canRetryGeneration?: boolean; sourceJobId?: string; continuationJobId?: string }; error?: { code?: string; message?: string } | null;
  file_url?: string; local_asset_id?: string; media_job_id?: string;
  archive_status?: "pending" | "ready" | "failed";
  archive_error?: { code?: string; message?: string } | null;
};
export type CloudSubmission = { request_id: string; quote_id: string; points: string | number; operation: CloudOperation; status: "unknown" | "submitting" };
export type CloudContext = { user_id?: string; points: CloudPoints; capabilities: CloudCapabilities; voices: CloudVoice[]; avatars?: CloudAvatar[]; jobs: CloudJob[]; unresolved_submissions?: CloudSubmission[] };
export type CloudQuoteInput = {
  request_id: string; operation: CloudOperation; name?: string; text?: string;
  voice_asset_id?: string; avatar_asset_id?: string; audio_job_id?: string; audio_asset_id?: string;
  project_id?: string; source_job_id?: string;
  speed?: number; emotion?: string;
  model_code?: string; pitch?: number; volume?: number; emotion_audio_asset_id?: string;
  emotion_prompt?: string; emotion_strength?: number; model_parameters?: Record<string, string | number | boolean>;
};
export type CloudQuote = { workbuddy?: boolean; id: string; operation: CloudOperation; points: string | number; expiresAt?: string; expires_at?: string; billing?: CloudBillingInfo };
const json = (value: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(value), signal: AbortSignal.timeout(180_000) });
type Preparation = { id: string; status: "preparing" | "paused" | "cancelled" | "ready" | "failed"; quote?: CloudQuote; asset?: { id: string; status: string }; progress?: { phase: "uploading" | "validating"; bytesDone: number; bytesTotal: number }; error?: { code: string; message: string } };
type PreparationOptions = { onProgress?: (phase: "uploading" | "validating", progress: Preparation["progress"]) => void; isCurrent?: () => boolean };
async function waitPreparation(path: string, value: unknown, options: PreparationOptions = {}) {
  let preparation: Preparation | undefined;
  for (let attempt = 0; attempt < 2; attempt++) {
    try { preparation = (await api<{ preparation: Preparation }>(path, json(value))).preparation; break; }
    catch (error) { if (!(error instanceof ApiError) || error.status > 0 && error.status < 500 || attempt) throw error; }
  }
  if (!preparation?.id) throw new ApiError(502, "quote_preparation_invalid", "素材准备状态暂不可用，请重试。");
  const started = Date.now();
  while (preparation.status === "preparing") {
    if (options.isCurrent && !options.isCurrent()) throw new ApiError(409, "quote_preparation_stopped", "本次准备已结束，已有素材保留。");
    if (Date.now() - started > 24 * 3600_000) throw new ApiError(409, "quote_preparation_stopped", "素材准备仍未完成，请从原任务继续。");
    if (preparation.progress) options.onProgress?.(preparation.progress.phase, preparation.progress);
    await new Promise(resolve => setTimeout(resolve, 1000));
    preparation = (await api<{ preparation: Preparation }>(`${path}/${encodeURIComponent(preparation.id)}`)).preparation;
  }
  if (preparation.status !== "ready") throw new ApiError(409, preparation.error?.code || "quote_preparation_stopped", preparation.error?.message || "素材准备已暂停或未完成，请从原任务继续。");
  return preparation;
}
function acceptedCloudJob(value: { job: CloudJob }, requestId: string) {
  const job = value?.job;
  if (!job || typeof job.id !== "string" || !job.id || (job.request_id || job.requestId) !== requestId || !["queued", "submitting", "running", "succeeded", "failed", "reconciliation_required"].includes(job.status)) throw new ApiError(502, "submission_uncertain", "提交结果尚未确认，请先查看上次任务，避免重复扣费。");
  return value;
}
export const cloudMediaApi = {
  retryPhotoQuote: (id: string, requestId: string) => api<{quote: CloudQuote}>(`/cloud-media/jobs/${encodeURIComponent(id)}/retry-photo-quote`, json({request_id: requestId})),
  retryAssembly: (id: string) => api<{job: CloudJob}>(`/cloud-media/jobs/${encodeURIComponent(id)}/retry-assembly`, json({})),
  saveTemplate: (id: string, name: string) => api<{asset: {id: string; name: string; kind: "avatar"}}>(`/cloud-media/jobs/${encodeURIComponent(id)}/avatar-template`, json({name})),
  confirmBilling: (id: string, amount: string | number) => api<{job: CloudJob}>(`/cloud-media/jobs/${encodeURIComponent(id)}/confirm-billing`, json({accepted_points: amount})),
  balance: () => api<CloudPoints>("/cloud-media/balance"),
  context: async () => {
    const result = await api<CloudContext>("/cloud-media/context");
    if (!result.user_id) {
      const session = await api<Session>("/session");
      if (session.status !== "authenticated" || !session.user?.id) throw new ApiError(401, "invalid_session", "无法确认当前账号，请重新登录。");
      result.user_id = session.user.id;
    }
    const local = readCloudIntents(result.user_id);
    const unresolved = new Map((result.unresolved_submissions || []).map(item => [item.request_id, item]));
    for (const intent of local) {
      if (!readCloudIntents(result.user_id).some(item => item.request_id === intent.request_id)) continue;
      if (intent.production_payload) {
        try {
          const job = (await productionApi.jobs(intent.production_payload.project_id)).items.find(item => item.request_id === intent.request_id);
          if (job) { acceptedProductionJob({ job }, intent.production_payload); clearCloudIntent(result.user_id, intent.request_id); continue; }
        } catch { /* A failed read keeps the account guard and exact production route. */ }
      }
      const job = !intent.production_payload && result.jobs.find(item => (item.request_id || item.requestId) === intent.request_id);
      if (job) {
        acceptedCloudJob({ job }, intent.request_id);
        try { clearCloudIntent(result.user_id, intent.request_id); continue; } catch { /* Preserve the durable guard until the record can be cleared. */ }
      }
      if (!readCloudIntents(result.user_id).some(item => item.request_id === intent.request_id)) continue;
      if (!unresolved.has(intent.request_id)) unresolved.set(intent.request_id, { request_id: intent.request_id, quote_id: intent.quote_id, points: intent.accepted_points, operation: intent.operation, status: "unknown" });
    }
    return { ...result, unresolved_submissions: [...unresolved.values()] };
  },
  quote: async (value: CloudQuoteInput, options: PreparationOptions = {}) => {
    const preparation = await waitPreparation("/cloud-media/quotes/preparations", value, options);
    if (!preparation.quote) throw new ApiError(502, "quote_preparation_invalid", "预计积分暂不可用，请重试。");
    return { quote: preparation.quote };
  },
  start: async (value: { request_id: string; quote_id: string; accepted_points: string | number }) => acceptedCloudJob(await api<{ job: CloudJob }>("/cloud-media/jobs", json(value)), value.request_id),
  job: (id: string) => api<{ job: CloudJob }>(`/cloud-media/jobs/${encodeURIComponent(id)}`, { signal: AbortSignal.timeout(180_000) }),
  recover: async (requestId: string) => acceptedCloudJob(await api<{ job: CloudJob }>(`/cloud-media/submissions/${encodeURIComponent(requestId)}/recover`, json({})), requestId),
  registerAvatar: async (assetId: string, requestId: string, kind: "avatar_video" | "avatar_image" = "avatar_video", options: PreparationOptions = {}) => {
    const result = await waitPreparation("/cloud-media/asset-preparations", { request_id: requestId, asset_id: assetId, kind }, options);
    if (!result.asset?.id) throw new ApiError(502, "asset_preparation_invalid", "素材准备结果暂不可用，请从原任务继续。");
    return { asset: result.asset };
  },
  preparation: (id: string) => api<{preparation: Preparation}>(`/cloud-media/asset-preparations/${encodeURIComponent(id)}`),
  preparationControl: (id: string, action: "pause" | "resume" | "cancel") => api<{preparation: Preparation}>(`/cloud-media/asset-preparations/${encodeURIComponent(id)}/${action}`, json({})),
};
export const cloudPointsChanged = () => window.dispatchEvent(new Event("cloud-points-changed"));
export const cloudOperationReady = (context: CloudContext | null, operation: CloudOperation) => context?.capabilities.enabled === true && context.capabilities.operations[operation]?.enabled === true;
export const videoAvatarOperation = (context: CloudContext | null): CloudOperation => cloudOperationReady(context, "economy_avatar") && context?.capabilities.operations.economy_avatar?.acceptsVideoTemplate === true ? "economy_avatar" : "lip_sync";
export const cloudJobStatus = (job: CloudJob) => job.result?.canRetryAssembly ? "等待合成" : cloudJobStatuses[job.status];
export const cloudJobRunning = (job: CloudJob) => ["queued", "submitting", "running"].includes(job.status);
export const definitiveCloudRejection = (failure: unknown) => failure instanceof ApiError && failure.status >= 400 && failure.status < 500 && ![408, 425, 429].includes(failure.status) && !["submission_uncertain", "submission_in_progress", "cloud_submission_pending", "submission_verification_failed"].includes(failure.code);
export const cloudOperationNames: Record<CloudOperation, string> = { voice_clone: "声音克隆", tts: "云端配音", lip_sync: "数字人视频", photo_avatar: "图片数字人 · 高级版", economy_avatar: "数字人视频" };
export const cloudJobStatuses: Record<CloudJob["status"], string> = { queued: "等待处理", submitting: "正在提交", running: "处理中（含排队）", succeeded: "已完成", failed: "失败", reconciliation_required: "待核对" };
export function cloudTimingNotice(job: CloudJob) {
  if (!job.timing || ["succeeded", "failed"].includes(job.status)) return "";
  if (job.timing.timedOut) return `已超过本次 ${job.timing.timeoutMinutes} 分钟等待时限，正在核对原任务；请勿重复提交，稍后可继续查看结果。`;
  return job.timing.slow ? `等待已超过 ${job.timing.warningMinutes} 分钟，仍在查询原任务；单次生成等待上限为 ${job.timing.timeoutMinutes} 分钟。` : "";
}
export function cloudSettlement(job: CloudJob) { return job.status === "reconciliation_required" ? "请核对原服务中的任务" : ""; }
