import type { MaterialRef } from "./material-library-api";
import { validMaterials } from "./material-library-api";
/** Entry-independent contracts for the shared effect execution and review workspace. */
export type EditTimeRange = { start: number; end: number };
export type LongEditProgress = {
  schema: 1; status: string; source_duration?: number | null; completed_segments: number;
  total_segments: number; failed_segments: number; resumable: boolean;
  segments: { id: string; index: number; start: number; end: number; status: string; progress: number; project_unavailable?: boolean; error?: { code?: string; message?: string } | string | null }[];
};
export type EditingExecutionCapability = { available: boolean; message?: string; max_seconds?: number;
  supports_segmentation?: boolean; segment_max_seconds?: number; target_segment_seconds?: number };
export const editingDurationExceeded = (duration: number | undefined, capability?: Pick<EditingExecutionCapability, "max_seconds">) =>
  typeof duration === "number" && Number.isFinite(duration) && typeof capability?.max_seconds === "number" && Number.isFinite(capability.max_seconds) && capability.max_seconds > 0 && duration > capability.max_seconds;
export type EffectVersion = {
  id: string; project_id: string; source_job_id: string | null; request_id?: string;
  business_number?: string; effect_id?: string; effect_revision?: string; effect_version?: number;
  editing_retired?: boolean; retirement_message?: string; status: string; stage: string; progress: number; stale: boolean; can_resume_original?: boolean; can_resume?: boolean;
  error: { code?: string; message: string } | null;
  inputs: { options?: Record<string, unknown> };
  output: { engine?: string; duration?: number; review_notes?: { message?: string }[]; long_edit?: LongEditProgress } | null;
  agent_edit?: { long_edit?: LongEditProgress };
  created_at: string; updated_at: string; file_url: string; report_url?: string;
};
export type EffectBatchInput = { video_aspect?: "portrait" | "landscape"; request_id: string; project_id: string; source_job_id: string; effect_ids: string[]; instruction: string; materials?: MaterialRef[]; required_article_images?: string[] };
export type EffectJobInput = { request_id: string; project_id: string; source_job_id: string; options: Record<string, unknown> };
export type EffectBatch = EffectBatchInput & { id: string; business_number?: string; status: string; jobs: EffectVersion[]; created_at: string; error?: string | { message?: string }; children?: { effect_id: string; request_id: string; job_id: string | null; error: { code: string; message: string } | null }[]; errors?: { effect_id: string; code: string; message: string }[] };
export type EffectsDraft = { effectIds: string[]; instruction: string; materials?: MaterialRef[]; requiredArticleImages?: string[]; pending?: EffectBatchInput; pendingJob?: EffectJobInput };
export type EditingMethodReadiness = Partial<Record<"adu" | "templates", EditingExecutionCapability>>;
export type EffectsAdapter = {
  selectionMode?: "single" | "multiple";
  sourceAspect?: string;
  onEditAspect?: () => void;
  articlePicturesOnly?: boolean;
  preferencesKey?: string; sourceLabel?: string;
  presenterMode?: "presenter" | "narration";
  feeScope: 'production' | 'ai-edit';
  articleShort?: import("./production-api").ProductionContext["article_short"];
  key: string; projectId: string; sourceId: string; hasSource: boolean;
  includeSourceHistory?: boolean;
  resumeBlocked?: boolean;
  reuseSource?: (job: EffectVersion) => Promise<void>;
  ready: boolean; unavailableMessage?: string; jobs: EffectVersion[]; selectedId?: string;
  methodReadiness?: EditingMethodReadiness;
  sourceDuration?: number;
  draft: EffectsDraft; updateDraft: (patch: Partial<EffectsDraft>) => boolean | void;
  list: () => Promise<EffectBatch[]>; get: (id: string) => Promise<EffectBatch>;
  start: (input: EffectBatchInput) => Promise<EffectBatch>;
  run: (input: EffectJobInput) => Promise<EffectVersion>;
  cancel: (id: string) => Promise<unknown>; select: (id: string) => Promise<unknown>;
  resume?: (id: string, originalInputs?: boolean) => Promise<EffectVersion>;
  retryLegacy?: (job: EffectVersion) => void;
};
// Legacy identifiers are immutable: a saved request must never be redirected to a native template.
export const legacyEffectIds = ["01", "02", "03", "04", "05"];
export const maxEffectSelections = 8;
export const isEffectId = (value: unknown): value is string => typeof value === "string" && /^(?:[a-z0-9][a-z0-9-]{0,127}|tpl\.[a-z0-9-]{1,48}\.[a-zA-Z0-9_-]{1,40})$/.test(value);
export const validArticleImageIds = (value: unknown): value is string[] =>
  Array.isArray(value) && value.length <= 300 && new Set(value).size === value.length &&
  value.every(id => typeof id === "string" && id.length > 0 && id.length <= 128);
export const validEffectIds = (value: unknown): value is string[] => Array.isArray(value) && value.length <= maxEffectSelections && new Set(value).size === value.length && value.every(isEffectId);
export function historicalEffectName(id: string, fallback?: string) {
  const names: Record<string, string> = { "adu-paper-balance": "纸面天平", "adu-dark-showcase": "多屏展陈", "adu-vivid-sticker": "角色接力", "adu-vibrant-color": "简洁图文", "video-talkcraft": "智能口播剪辑", "01": "纸面拼贴", "02": "科技多屏", "03": "卡通图解", "04": "亮色大字", "05": "素材讲解" };
  return names[id] || fallback || "自定义剪辑";
}
export function isEffectsDraft(value: unknown): value is EffectsDraft {
  if (!value || typeof value !== "object") return false;
  const draft = value as EffectsDraft;
  const source = (input: EffectBatchInput | EffectJobInput) => typeof input.request_id === "string" && !!input.request_id && typeof input.project_id === "string" && typeof input.source_job_id === "string";
  return validEffectIds(draft.effectIds) && typeof draft.instruction === "string"
    && (draft.materials === undefined || validMaterials(draft.materials))
    && (draft.requiredArticleImages === undefined || validArticleImageIds(draft.requiredArticleImages))
    && (!draft.pending || source(draft.pending) && validEffectIds(draft.pending.effect_ids) && draft.pending.effect_ids.length > 0 && typeof draft.pending.instruction === "string")
    && (!draft.pendingJob || source(draft.pendingJob) && !!draft.pendingJob.options && typeof draft.pendingJob.options === "object" && !Array.isArray(draft.pendingJob.options));
}
