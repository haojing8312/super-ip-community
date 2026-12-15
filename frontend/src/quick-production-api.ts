import { api, ApiError } from "./api";
import type { CloudQuoteInput } from "./cloud-media-api";
import type { ProductionKind } from "./production-api";
import type { ProductionDraft, SubtitleStyle } from "./production/types";
import { canonicalProductionOptions, narrationDraftOptions } from "./production/types";
import type { SpeechValues } from "./speech-controls";

/** Reusable settings only: manuscript, timed captions and billing stay on each run. */
export type PresetOptions = {
  video_aspect?: "landscape" | "portrait";
  ai_edit?: { effect_id: string };
  narration: SpeechValues & { voice_id: string; model_code?: string };
  avatar: { avatar_id: string; mode?: "presenter" | "narration"; quality?: "economy" | "advanced"; shots?: { avatar_id: string; weight: number }[] };
  subtitles: { enabled: boolean; style: SubtitleStyle };
  edit: { template: string; bgm_asset_id: string | null; voice_volume: number; bgm_volume: number; remove_silence: boolean };
  cover: { engine?: "local" | "codebuddy"; instruction?: string; template: string; width: number; height: number; font: string; font_size: number; color: string;
    mask: { enabled: boolean; color: string; opacity: number; roundness: number }; background_asset_id: string | null };
};
export type PresetAssetReference = { id: string; version: number; kind: string; name: string; size?: number; sha256?: string };
export type ProductionPreset = { id: string; version: number; name: string; options: PresetOptions;
  asset_refs: Partial<Record<"voice" | "emotion_audio" | "avatar" | "bgm" | "background" | `avatar_${number}`, PresetAssetReference>>;
  available: boolean; issues: { code: string; field: string; message: string }[]; archived: boolean; created_at?: string; updated_at?: string };
export type ProductionRunStatus = "queued" | "scheduled" | "running" | "paused" | "waiting_confirmation" | "failed" | "completed" | "interrupted" | "stale" | "cancelled";
export type ProductionRunStep = { kind: ProductionKind; status: string; job_id?: string | null; request_id?: string; attempt: number; error?: { code?: string; message?: string } | null };
export type ProductionRun = { id: string; version: number; request_id?: string; project_id: string;
  schema_version?: number; fee_policy?: "confirm_each" | "automatic";
  creation: { id: string; version: number; revision: number; title: string }; preset_snapshot: ProductionPreset;
  execution: "local" | "cloud"; status: ProductionRunStatus; stage: string; steps: ProductionRunStep[];
  quote_input?: Omit<CloudQuoteInput, "request_id"> | null; paused_reason?: string | null;
  recovery_available?: boolean;
  error?: { code?: string; message?: string } | null; created_at?: string; updated_at?: string };
export type CreateProductionRun = { request_id: string; project_id: string; preset_id: string; preset_version: number;
  expected_creation_version: number; execution: "local" | "cloud"; fee_policy?: "automatic" };
export function canonicalPresetOptions(options: PresetOptions): PresetOptions {
  const shots = options.avatar.mode === "narration" ? undefined : options.avatar.shots?.map(shot => ({ ...shot }));
  if (shots?.length) {
    const total = shots.reduce((sum, shot) => sum + shot.weight, 0);
    shots.forEach(shot => { shot.weight = Math.round(shot.weight / total * 1e6) / 1e6; });
    shots[shots.length - 1].weight = Math.round((1 - shots.slice(0, -1).reduce((sum, shot) => sum + shot.weight, 0)) * 1e6) / 1e6;
  }
  const font = (name: string) => ({ "微软雅黑": "Microsoft YaHei", "黑体": "SimHei", "宋体": "SimSun" }[name] || name);
  return { ...(options.video_aspect ? {video_aspect: options.video_aspect} : {}), ...(options.ai_edit ? { ai_edit: { ...options.ai_edit } } : {}), narration: canonicalProductionOptions("narration", options.narration) as PresetOptions["narration"],
    avatar: { avatar_id: options.avatar.avatar_id, ...(options.avatar.mode === "narration" ? { mode: "narration" as const } : {}), ...(options.avatar.quality ? { quality: options.avatar.quality } : {}), ...(shots ? { shots } : {}) }, subtitles: { enabled: options.subtitles.enabled, style: { ...options.subtitles.style, font: font(options.subtitles.style.font), color: options.subtitles.style.color.toUpperCase(), outline_color: options.subtitles.style.outline_color.toUpperCase() } },
    edit: { ...options.edit, bgm_asset_id: options.edit.bgm_asset_id || null },
    cover: { ...options.cover, engine: options.cover.engine || "local", instruction: options.cover.instruction || "", font: font(options.cover.font), color: options.cover.color.toUpperCase(), mask: { ...options.cover.mask, color: options.cover.mask.color.toUpperCase() }, background_asset_id: options.cover.background_asset_id || null } };
}
/** Callers decide whether automatic subtitles are enabled; existing timed edits are excluded. */
export function presetOptionsFromDraft(form: ProductionDraft, subtitlesEnabled = true, photo = false): PresetOptions {
  return canonicalPresetOptions({ ...(form.videoAspect ? {video_aspect: form.videoAspect} : {}), narration: narrationDraftOptions(form), avatar: { avatar_id: form.avatarMode === "multi" && form.shots.length ? form.shots[0].avatar_id : form.avatarId,
    ...(photo && form.avatarQuality ? { quality: form.avatarQuality } : {}), ...(form.avatarMode === "multi" && form.shots.length ? { shots: form.shots.map((shot, index) => ({ avatar_id: shot.avatar_id, weight: form.shotWeights?.[index] || shot.duration || 1 })) } : {}) },
    subtitles: { enabled: subtitlesEnabled, style: { ...form.style } },
    edit: { template: form.editTemplate, bgm_asset_id: form.bgmId || null, voice_volume: form.voiceVolume, bgm_volume: form.bgmVolume, remove_silence: form.removeSilence },
    cover: { engine: form.coverEngine || "local", instruction: form.coverInstruction || "", template: form.coverTemplate, width: form.coverWidth, height: form.coverHeight, font: form.coverFont || "Microsoft YaHei", font_size: form.layers[0]?.font_size || 96,
      color: form.layers[0]?.color || "#FFFFFF", mask: { ...form.mask }, background_asset_id: form.backgroundId || null } });
}
const id = encodeURIComponent;
const json = (method: string, value: unknown): RequestInit => ({ method, body: JSON.stringify(value), signal: AbortSignal.timeout(180_000) });
function acceptedRun(value: { run: ProductionRun }, input: CreateProductionRun) {
  if (!value?.run?.id || value.run.project_id !== input.project_id || value.run.request_id && value.run.request_id !== input.request_id)
    throw new ApiError(502, "submission_uncertain", "制作任务提交结果尚未确认，请先恢复上次任务。");
  return value;
}
export const quickProductionApi = {
  continueAutomatically: (runId: string, expected_version: number) => api<{ run: ProductionRun }>(`/production/runs/${id(runId)}/continue-automatically`, json("POST", { expected_version })),
  preset: (presetId: string) => api<{preset: ProductionPreset}>(`/production/presets/${id(presetId)}`),
  presets: () => api<{ items: ProductionPreset[] }>("/production/presets"),
  createPreset: (value: { request_id: string; name: string; options: PresetOptions; scope?: "task" | "saved" }) => api<{ preset: ProductionPreset }>("/production/presets", json("POST", value.options.avatar.mode === "narration" ? { ...value, options: canonicalPresetOptions(value.options) } : value)),
  updatePreset: (presetId: string, value: { expected_version: number; name: string; options: PresetOptions }) => api<{ preset: ProductionPreset }>(`/production/presets/${id(presetId)}`, json("PUT", value.options.avatar.mode === "narration" ? { ...value, options: canonicalPresetOptions(value.options) } : value)),
  archivePreset: (presetId: string, version: number) => api<{ preset: ProductionPreset }>(`/production/presets/${id(presetId)}/archive`, json("POST", { expected_version: version })),
  runs: (projectId: string) => api<{ items: ProductionRun[] }>(`/production/runs?project_id=${id(projectId)}`),
  createRun: async (value: CreateProductionRun) => acceptedRun(await api<{ run: ProductionRun }>("/production/runs", json("POST", value)), value),
  run: (runId: string) => api<{ run: ProductionRun }>(`/production/runs/${id(runId)}`),
  control: (runId: string, action: "pause" | "resume" | "retry" | "cancel", version: number) => api<{ run: ProductionRun }>(`/production/runs/${id(runId)}/${action}`, json("POST", { expected_version: version })),
  approve: (runId: string, value: { expected_version: number; quote_id: string; accepted_points: string | number }) => api<{ run: ProductionRun }>(`/production/runs/${id(runId)}/approve`, json("POST", value)),
  deliveryUrl: (projectId: string) => `/api/production/projects/${id(projectId)}/delivery`,
};
export const runStatusNames: Record<ProductionRunStatus, string> = { queued: "等待开始", scheduled: "待定时开始", running: "正在制作", paused: "已暂停", waiting_confirmation: "等待继续", failed: "当前步骤失败", completed: "已完成", interrupted: "制作已中断", stale: "稿件已有新版本", cancelled: "流程已结束" };

/** Save the visible single AI template choice, never a stale choice from an applied preset. */
export function withPresetAiTemplate(options: PresetOptions, effectId: string): PresetOptions {
  const { ai_edit: _previous, ...rest } = options;
  return effectId ? { ...rest, ai_edit: { effect_id: effectId } } : rest;
}
