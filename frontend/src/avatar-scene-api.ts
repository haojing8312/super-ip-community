import { api, ApiError } from "./api";
import type { CloudBillingInfo, CloudJob } from "./cloud-media-api";
import type { ManagedAsset } from "./management-api";

export type AvatarSceneQuote = { id: string; operation: "image_edit"; points: string | number; expiresAt?: string; billing?: CloudBillingInfo };
export type AvatarSceneResult = { index: number; width?: number; height?: number; mime?: string; size?: number; sha256?: string; saved_asset_id?: string; aspect_ratio_matches?: boolean };
export type AvatarSceneItem = {
  id: string; name: string; prompt: string;
  style_snapshot?: { outfit: import("./avatar-style-api").AvatarStyleItem | null; scene: import("./avatar-style-api").AvatarStyleItem | null };
  status: "quoted" | "queued" | "submitting" | "running" | "unknown" | "succeeded" | "failed" | "cancelled";
  results: AvatarSceneResult[]; quote?: AvatarSceneQuote;
  job?: CloudJob; error?: { code?: string; message?: string } | null;
};
export type AvatarSceneBatch = {
  id: string; request_id: string; source_asset_id: string; aspect_ratio?: string; gender?: "preserve" | "male" | "female";
  status: "preparing" | "quoted" | "queued" | "running" | "partial" | "succeeded" | "failed" | "cancelled" | "attention";
  quote: AvatarSceneQuote; scenes: AvatarSceneItem[]; created_at: string; updated_at?: string;
  confirmed_at?: string; accepted_points?: string | number;
  source_pose?: "seated" | "standing" | "identity"; target_pose?: "seated" | "standing"; pose_mode?: "preserve" | "recompose";
};
export type AvatarSceneCapabilities = { photo_studio_version?: number; enabled: boolean; model_code?: string; model_name?: string; aspect_ratios?: string[]; unavailable_reason?: string };
export type AvatarSceneQuoteInput = {
  request_id: string; source_asset_id: string; aspect_ratio: string; catalog_revision?: number; gender?: "preserve" | "male" | "female";
  source_pose?: "seated" | "standing" | "identity"; target_pose?: "seated" | "standing"; pose_mode?: "preserve" | "recompose";
  scenes: { id: string; name: string; prompt: string; outfit_id?: string | null; outfit_revision?: number | null; scene_id?: string | null; scene_revision?: number | null; personal_scene_id?: string | null; personal_scene_revision?: number | null; personal_outfit_id?: string | null; personal_outfit_revision?: number | null }[];
};

const post = (value: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(value), signal: AbortSignal.timeout(180_000) });
const route = (id: string) => `/avatar-scenes/batches/${encodeURIComponent(id)}`;
function accepted(value: { batch: AvatarSceneBatch }, id: string) {
  if (!value?.batch?.id || value.batch.id !== id || !value.batch.confirmed_at || !Array.isArray(value.batch.scenes)) {
    throw new ApiError(502, "submission_uncertain", "提交结果尚未确认，请查看上次任务，避免重复扣费。");
  }
  return value;
}
export const avatarSceneApi = {
  capabilities: () => api<AvatarSceneCapabilities>("/avatar-scenes/capabilities"),
  batches: () => api<{ items: AvatarSceneBatch[] }>("/avatar-scenes/batches"),
  batch: (id: string) => api<{ batch: AvatarSceneBatch }>(route(id)),
  quote: (value: AvatarSceneQuoteInput) => api<{ batch: AvatarSceneBatch }>("/avatar-scenes/quotes", post(value)),
  submit: async (id: string, points: string | number) => accepted(await api<{ batch: AvatarSceneBatch }>(`${route(id)}/submit`, post({ accepted_points: points })), id),
  recover: async (id: string) => accepted(await api<{ batch: AvatarSceneBatch }>(`${route(id)}/recover`, post({})), id),
  cancel: (id: string) => api<{ batch: AvatarSceneBatch }>(`${route(id)}/cancel`, post({ only_unconfirmed: true })),
  save: (id: string, items: { scene_id: string; index: number; name?: string }[]) => api<{ assets: ManagedAsset[]; batch: AvatarSceneBatch }>(`${route(id)}/save`, post({ items })),
};
export const avatarSceneImageUrl = (batchId: string, sceneId: string, index: number) => `/api${route(batchId)}/scenes/${encodeURIComponent(sceneId)}/results/${index}/file`;
export const avatarSceneStatuses: Record<AvatarSceneItem["status"], string> = {
  quoted: "等待确认", queued: "等待处理", submitting: "正在提交", running: "正在生成", unknown: "正在核对任务", succeeded: "已完成", failed: "生成失败", cancelled: "已取消",
};
export const avatarBatchActive = (batch: AvatarSceneBatch) => batch.scenes.some(scene => ["queued", "submitting", "running", "unknown"].includes(scene.status) || ["awaiting_cost", "awaiting_confirmation", "awaiting_funds"].includes(scene.job?.result?.billing?.status || ""));
export const avatarBatchUncertain = (batch: AvatarSceneBatch) => batch.status === "attention" || batch.scenes.some(scene => scene.status === "unknown");
