import type { PresetOptions } from "./quick-production-api";
import type { EditEffect } from "./edit-effects-api";

export type WorkflowVideoAspect = import("./video-aspect").VideoAspect;
type VideoDraft = { videoAspect?: WorkflowVideoAspect; options: PresetOptions };
/** New presets restore their exact template and matching aspect; legacy presets keep the current choice. */
export function applyWorkflowPreset<T extends VideoDraft & { presetId: string; effectIds: string[]; primaryEffectId: string; pending?: unknown }>(draft: T, preset: { id: string; options: PresetOptions }): T {
  if (draft.pending) return draft;
  const options = structuredClone(preset.options);
  const effectId = options.ai_edit?.effect_id;
  if (!effectId) {
    const videoAspect = options.video_aspect || workflowVideoAspect(draft);
    return { ...draft, ...(options.video_aspect ? {aspectExplicit:true} : {}), presetId: preset.id, videoAspect, options: workflowVideoOptions({ videoAspect, options }) };
  }
  return { ...draft, aspectExplicit:true, presetId: preset.id, options, videoAspect: workflowVideoAspect({ options }), effectIds: [effectId], primaryEffectId: effectId };
}
export const workflowVideoAspect = (draft: VideoDraft): WorkflowVideoAspect => draft.videoAspect || draft.options.video_aspect
  || (draft.options.cover.width > draft.options.cover.height ? "landscape" : "portrait");

/** Keep the existing production protocol in sync with the visible video choice. */
export function workflowVideoOptions(draft: VideoDraft): PresetOptions {
  return { ...draft.options, video_aspect: workflowVideoAspect(draft) };
}
export const workflowTemplateCompatible = (item: Pick<EditEffect, "aspect" | "aspects" | "modes">, draft: VideoDraft) =>
  (item.aspects?.length ? item.aspects.includes(workflowVideoAspect(draft)) : !item.aspect || item.aspect === workflowVideoAspect(draft)) && (item.modes || ["presenter"]).includes(draft.options.avatar.mode || "presenter");

export function selectWorkflowVideoAspect<T extends VideoDraft & { effectIds: string[]; primaryEffectId: string; pending?: unknown }>(draft: T, videoAspect: WorkflowVideoAspect, effects: EditEffect[]): T {
  if (draft.pending) return draft;
  const next = { ...draft, videoAspect };
  const effectIds = draft.effectIds.filter(id => {
    const item = effects.find(effect => effect.id === id);
    return !item || workflowTemplateCompatible(item, next);
  });
  return { ...next, options: workflowVideoOptions(next), effectIds, primaryEffectId: effectIds.includes(draft.primaryEffectId) ? draft.primaryEffectId : "" };
}

const stringFields = ["url", "title", "body", "creationId", "creationVersion", "instructions", "seconds", "presetId", "primaryEffectId", "editInstruction", "scheduledAt", "timezone", "budget", "expiryHours"] as const;
const listFields = ["accounts", "effectIds", "modelCodes"] as const;
const record = (value: unknown): value is Record<string, unknown> => Boolean(value && typeof value === "object" && !Array.isArray(value));

/** Restore saved input and normalize unsubmitted one-click drafts.
 * Preserve an explicit effect choice; never guess among alternatives, truncate text,
 * modify a pending request or write to storage. */
export function normalizeWorkflowSetupDraft(value: unknown): Record<string, unknown> | null {
  if (!record(value) || !["url", "creation", "text", "article"].includes(value.sourceKind as string)
    || !["generate_only", "manual", "automatic", "scheduled"].includes(value.publishMode as string)) return null;
  if (!record(value.options) || !["narration", "avatar", "subtitles", "cover", "edit"].every(key => record(value.options && (value.options as Record<string, unknown>)[key]))) return null;
  if (stringFields.some(key => Object.hasOwn(value, key) && typeof value[key] !== "string")
    || listFields.some(key => Object.hasOwn(value, key) && (!Array.isArray(value[key]) || !(value[key] as unknown[]).every(item => typeof item === "string")))
    || Object.hasOwn(value, "review") && typeof value.review !== "boolean") return null;
  if (value.startWhen !== undefined && !["now", "scheduled"].includes(value.startWhen as string)) return null;
  if (value.startAt !== undefined && typeof value.startAt !== "string") return null;
  if (value.startMissedPolicy !== undefined && !["ask", "catch_up"].includes(value.startMissedPolicy as string)) return null;
  if (value.lengthMode !== undefined && !["source", "custom"].includes(value.lengthMode as string)) return null;
  if (value.aspectExplicit !== undefined && typeof value.aspectExplicit !== 'boolean') return null;
  if (value.videoAspect !== undefined && !["portrait", "landscape"].includes(value.videoAspect as string)) return null;
  if (value.pending !== undefined && (!record(value.pending) || value.pending.schema_version !== 2 || typeof value.pending.request_id !== "string")) return null;
  const result = { ...value };
  for (const key of stringFields) if (!Object.hasOwn(result, key)) result[key] = key === "expiryHours" ? "24" : "";
  for (const key of listFields) if (!Object.hasOwn(result, key)) result[key] = [];
  if (!Object.hasOwn(result, "review")) result.review = false;
  if (!result.pending) {
    result.videoAspect = workflowVideoAspect(result as unknown as VideoDraft);
    Object.assign(result, { publishMode: "generate_only", accounts: [], scheduledAt: "", timezone: "", review: false });
    const ids = [...new Set(result.effectIds as string[])].filter(Boolean);
    const selected = ids.includes(result.primaryEffectId as string) ? result.primaryEffectId as string : ids.length === 1 ? ids[0] : "";
    Object.assign(result, { effectIds: selected ? [selected] : [], primaryEffectId: selected });
  }
  // Missing lengthMode stays missing: saved custom duration needs a user choice.
  return result;
}
