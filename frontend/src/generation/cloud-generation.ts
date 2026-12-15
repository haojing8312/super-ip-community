import { comparePoints, formatPoints } from "../points";
import { ApiError } from "../api";
import type { ConfirmOptions } from "../ConfirmDialog";
import { cloudMediaApi, definitiveCloudRejection, type CloudContext, type CloudJob, type CloudQuote, type CloudQuoteInput } from "../cloud-media-api";
import { cloudTaskConfirmation, type CloudTaskSummary } from "../cloud-task-confirmation";
import { clearCloudIntent, saveCloudIntent } from "../cloud-submission-intents";

export type CloudGenerationPhase = "checking" | "quoting" | "confirming" | "submitting" | "uploading" | "validating";
export const cloudGenerationPhaseLabels: Record<CloudGenerationPhase, string> = {
  checking: "正在检查生成条件", uploading: "正在上传素材", validating: "正在检查素材", quoting: "正在读取预计积分", confirming: "等待确认生成", submitting: "正在提交生成",
};
export function cloudGenerationStage(phase: CloudGenerationPhase, progress?: number | null) {
  return phase === "uploading" && progress != null && Number.isFinite(progress)
    ? `正在上传素材 ${Math.max(0, Math.min(100, Math.floor(progress)))}%` : cloudGenerationPhaseLabels[phase];
}
export type ConfirmedCloudGeneration = { context: CloudContext; quote: CloudQuote; input: Omit<CloudQuoteInput, "request_id"> };

/** Shared transaction boundary. Page shells still own their inputs and result selection. */
export async function confirmCloudGeneration(options: {
  input: Omit<CloudQuoteInput, "request_id">;
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  isCurrent: () => boolean;
  accountId?: string;
  summary?: CloudTaskSummary;
  retryPhotoJobId?: string;
  onContext?: (value: CloudContext) => void;
  onPhase?: (phase: CloudGenerationPhase, progress?: number | null) => void;
}): Promise<ConfirmedCloudGeneration | null> {
  // Never retain caller-owned mutable settings across a confirmation dialog.
  const input = structuredClone(options.input);
  if (!options.isCurrent()) return null;
  options.onPhase?.("checking");
  const context = await cloudMediaApi.context();
  if (!options.isCurrent()) return null;
  if (!context.user_id || options.accountId && context.user_id !== options.accountId)
    throw new ApiError(409, "generation_account_changed", "当前账号已变化，请返回当前任务后重试。");
  options.onContext?.(context);
  if (context.unresolved_submissions?.length)
    throw new ApiError(409, "cloud_submission_pending", "请先核对并恢复原提交，再发起新的生成。");
  options.onPhase?.("quoting");
  const [{ quote }, points] = await Promise.all([
    options.retryPhotoJobId ? cloudMediaApi.retryPhotoQuote(options.retryPhotoJobId, crypto.randomUUID()) : cloudMediaApi.quote({ ...input, request_id: crypto.randomUUID() }, { isCurrent: options.isCurrent, onProgress: (phase, progress) => options.onPhase?.(phase, phase === "uploading" && progress && progress.bytesTotal > 0 ? progress.bytesDone * 100 / progress.bytesTotal : null) }), cloudMediaApi.balance(),
  ]);
  if (!options.isCurrent()) return null;
  options.onContext?.({ ...context, points });
  if (!quote?.id || quote.operation !== input.operation || !Number.isFinite(Number(quote.points)) || Number(quote.points) < 0 || !Number.isFinite(Number(points.available)))
    throw new Error("预计积分暂时无法确认，请稍后重试。尚未提交生成。");
  if (!quote.workbuddy && comparePoints(points.available, quote.points) === -1)
    throw new ApiError(409, "insufficient_points", `本次需要 ${formatPoints(quote.points)} 积分，可用 ${formatPoints(points.available, { rounding: "floor" })} 积分。请充值后重试，当前内容会保留。`);
  options.onPhase?.("confirming");
  const accepted = await options.confirm(cloudTaskConfirmation({ operation: input.operation, quote, availablePoints: points.available, text: input.text, ...options.summary }));
  if (!accepted || !options.isCurrent()) return null;
  return { context: { ...context, points }, quote, input };
}

export class CloudGenerationUncertain extends Error {
  constructor(public readonly requestId: string, options?: ErrorOptions) {
    super("提交结果尚未确认，正在核对原任务。请先恢复原提交，避免重复生成。", options);
    this.name = "CloudGenerationUncertain";
  }
}

/** Persist before submitting; an uncertain response keeps the exact original intent. */
export async function submitConfirmedCloudGeneration(confirmed: ConfirmedCloudGeneration, options: {
  requestId?: string;
  beforeSubmit?: (requestId: string) => boolean | void;
  onPhase?: (phase: CloudGenerationPhase) => void;
} = {}): Promise<CloudJob | undefined> {
  const requestId = options.requestId || crypto.randomUUID();
  const accountId = confirmed.context.user_id;
  if (!accountId) throw new Error("无法确认当前账号，请刷新后继续。");
  if (options.beforeSubmit?.(requestId) === false) return undefined;
  saveCloudIntent(accountId, { request_id: requestId, quote_id: confirmed.quote.id, accepted_points: confirmed.quote.points, operation: confirmed.input.operation });
  options.onPhase?.("submitting");
  let job: CloudJob;
  try {
    ({ job } = await cloudMediaApi.start({ request_id: requestId, quote_id: confirmed.quote.id, accepted_points: confirmed.quote.points }));
  } catch (failure) {
    if (!definitiveCloudRejection(failure)) throw new CloudGenerationUncertain(requestId, { cause: failure });
    try { clearCloudIntent(accountId, requestId); } catch { /* The durable record remains available for recovery. */ }
    throw failure;
  }
  try { clearCloudIntent(accountId, requestId); } catch { /* An accepted result is still usable; refresh clears the guard. */ }
  return job;
}
