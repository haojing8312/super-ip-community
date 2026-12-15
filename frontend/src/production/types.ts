import { validMaterials } from "../material-library-api";
import { validArticleImageIds, validEffectIds, type EffectJobInput } from "../edit-effects-types";
import type { EditBatchInput } from "../edit-effects-api";
import type { CaptionSegment, CoverLayer, ProductionContext, ProductionKind, ProductionMetadata, ProductionStartInput } from "../production-api";
import { resolveEditInstruction } from "./editing-instruction";
import type { SpeechValues } from "../speech-controls";

export type Shot = { avatar_id: string; duration: number };
export type SubtitleStyle = { font: string; font_size: number; color: string; outline_color: string; outline_width: number; position: "top" | "middle" | "bottom" };
export type ProductionDraft = {
  videoAspect?: "portrait" | "landscape";
  editMaterials?: import("../material-library-api").MaterialRef[];
  requiredArticleImages?: string[];
  articlePicturesOnly?: boolean;
  editEngine?: "local" | "talkcraft" | "adu"; aiEditInstruction?: string;
  editEffectRequestsBySource?: Record<string, EffectJobInput>;
  editEffectIdsBySource?: Record<string, string[]>;
  editBatchRequestsBySource?: Record<string, EditBatchInput>;
  voiceId: string; speed: number; emotion: string; avatarMode: "single" | "multi"; avatarId: string; shots: Shot[];
  avatarQuality?: "economy" | "advanced";
  shotWeights?: number[];
  shotWeightsAudioId?: string;
  sourceAudioAssetId?: string;
  speechModelCode?: string; speechSettings?: Omit<SpeechValues, "speed" | "emotion">;
  captions: CaptionSegment[]; captionSourceJobId: string; style: SubtitleStyle; editTitle: string; editSubtitle: string;
  bgmId: string; voiceVolume: number; bgmVolume: number; removeSilence: boolean; editTemplate: string;
  frame: number; coverWidth: number; coverHeight: number; coverTemplate: string; layers: CoverLayer[];
  coverFont?: string;
  coverEngine?: "local" | "codebuddy"; coverInstruction?: string; coverReferenceJobId?: string;
  mask: { enabled: boolean; color: string; opacity: number; roundness: number }; backgroundId: string;
  metadata: ProductionMetadata; metadataBase: ProductionMetadata; metadataDirty: boolean;
  titleTemplateId: string; titleTemplateVersion: number | null;
  requests: Partial<Record<ProductionKind, { signature: string; id: string; payload?: ProductionStartInput }>>;
};
export function defaultLayer(index = 0): CoverLayer { return { text: "", x: 540, y: 900 + index * 140, font_size: index ? 70 : 96, color: "#ffffff", rotation: 0 }; }
export function initialProductionDraft(context: ProductionContext): ProductionDraft {
  const metadata = context.workspace.metadata || { title: context.creation?.title || "", description: "", tags: [], cover_lines: [] };
  const form: ProductionDraft = { voiceId: "", speed: 1, emotion: "neutral", avatarMode: "single", avatarId: "", shots: [], captions: [], captionSourceJobId: "",
    style: { font: "Microsoft YaHei", font_size: 48, color: "#ffffff", outline_color: "#000000", outline_width: 2, position: "bottom" },
    editTitle: "", editSubtitle: "", bgmId: "", voiceVolume: 1, bgmVolume: .3, removeSilence: false, editTemplate: "none",
    frame: 0, coverWidth: 1080, coverHeight: 1920, coverTemplate: "default", layers: [defaultLayer()], coverEngine: "codebuddy",
    mask: { enabled: false, color: "#000000", opacity: .45, roundness: 0 }, backgroundId: "", metadata, metadataBase: metadata, metadataDirty: false,
    titleTemplateId: "", titleTemplateVersion: null, requests: {}, editEffectIdsBySource: {}, editBatchRequestsBySource: {} };
  const audioDuration = context.jobs.find(job => job.id === context.workspace.selected.narration)?.output?.duration || 0;
  const options = (kind: ProductionKind) => { const job = context.jobs.find(job => job.id === context.workspace.selected[kind]); return job ? canonicalProductionOptions(kind, job.inputs.options || {}, audioDuration) : undefined; };
  const narration = options("narration"), avatar = options("avatar"), edit = options("edit"), cover = options("cover");
  if (narration?.source_audio_asset_id) form.sourceAudioAssetId = String(narration.source_audio_asset_id);
  if (narration && !narration.source_audio_asset_id) { form.voiceId = String(narration.voice_id || ""); form.speed = Number(narration.speed || 1); form.emotion = String(narration.emotion || "neutral");
    form.speechModelCode = String(narration.model_code || "provider-default");
    form.speechSettings = narrationExtraSettings(narration);
  }
  if (avatar && Array.isArray(avatar.shots)) { form.shots = avatar.shots as Shot[]; form.avatarMode = form.shots.length > 1 ? "multi" : "single"; form.avatarId = form.shots[0]?.avatar_id || ""; }
  if (edit) {
    form.editEngine = edit.engine === "adu" ? "adu" : edit.engine === "talkcraft" ? "talkcraft" : "local";
    form.aiEditInstruction = typeof edit.instruction === "string" ? edit.instruction : undefined;
    form.captions = Array.isArray(edit.captions) ? edit.captions as CaptionSegment[] : [];
    form.captionSourceJobId = context.jobs.find(job => job.id === context.workspace.selected.edit)?.source_job_id || "";
    if (typeof edit.effect_id === "string" && form.captionSourceJobId) form.editEffectIdsBySource = { [form.captionSourceJobId]: [edit.effect_id] };
    form.style = { ...form.style, ...(edit.style && typeof edit.style === "object" ? edit.style : {}) };
    form.editTitle = String(edit.title || ""); form.editSubtitle = String(edit.subtitle || ""); form.bgmId = String(edit.bgm_asset_id || "");
    form.voiceVolume = Number(edit.voice_volume ?? 1); form.bgmVolume = Number(edit.bgm_volume ?? .3); form.removeSilence = edit.remove_silence === true; form.editTemplate = String(edit.template || "none");
  }
  if (cover) {
    form.coverEngine = cover.engine === "codebuddy" ? "codebuddy" : "local";
    form.coverInstruction = String(cover.instruction || ""); form.coverReferenceJobId = String(cover.reference_cover_job_id || "");
    form.frame = Number(cover.at || 0); form.coverWidth = Number(cover.width || 1080); form.coverHeight = Number(cover.height || 1920); form.coverTemplate = String(cover.template || "default");
    form.layers = Array.isArray(cover.layers) ? cover.layers as CoverLayer[] : form.layers; form.backgroundId = String(cover.background_asset_id || "");
    form.coverFont = String(cover.font || "Microsoft YaHei");
    form.mask = { ...form.mask, ...(cover.mask && typeof cover.mask === "object" ? cover.mask : {}) };
  }
  return form;
}
export function isProductionDraft(value: unknown): value is ProductionDraft {
  if (!value || typeof value !== "object") return false;
  const item = value as ProductionDraft;
  const strings = ["voiceId", "emotion", "avatarId", "captionSourceJobId", "editTitle", "editSubtitle", "bgmId", "editTemplate", "coverTemplate", "backgroundId", "titleTemplateId"];
  const numbers = ["speed", "voiceVolume", "bgmVolume", "frame", "coverWidth", "coverHeight"];
  const metadataValid = (meta: ProductionMetadata) => Boolean(meta && typeof meta.title === "string" && typeof meta.description === "string" && Array.isArray(meta.tags) && meta.tags.every(tag => typeof tag === "string") && Array.isArray(meta.cover_lines) && meta.cover_lines.every(line => typeof line === "string"));
  const requestsValid = Boolean(item.requests && typeof item.requests === "object" && Object.values(item.requests).every(request => request === undefined || request && typeof request.id === "string" && typeof request.signature === "string" && (request.payload === undefined || request.payload && request.payload.request_id === request.id && typeof request.payload.project_id === "string" && ["narration", "avatar", "captions", "edit", "metadata", "cover"].includes(request.payload.kind) && typeof request.payload.options === "object" && request.payload.options !== null && (request.payload.source_job_id === undefined || typeof request.payload.source_job_id === "string"))));
  const idsValid = validEffectIds;
  const effectDraftValid = (item.articlePicturesOnly === undefined || typeof item.articlePicturesOnly === "boolean")
    && (item.requiredArticleImages === undefined || validArticleImageIds(item.requiredArticleImages))
    && (item.editMaterials === undefined || validMaterials(item.editMaterials)) && (item.editEffectIdsBySource === undefined || Boolean(item.editEffectIdsBySource && typeof item.editEffectIdsBySource === "object" && !Array.isArray(item.editEffectIdsBySource) && Object.values(item.editEffectIdsBySource).every(idsValid)))
    && (item.editBatchRequestsBySource === undefined || Boolean(item.editBatchRequestsBySource && typeof item.editBatchRequestsBySource === "object" && !Array.isArray(item.editBatchRequestsBySource) && Object.entries(item.editBatchRequestsBySource).every(([source, request]) => request && request.source_job_id === source && typeof request.request_id === "string" && typeof request.project_id === "string" && typeof request.instruction === "string" && idsValid(request.effect_ids) && request.effect_ids.length > 0 && (request.required_article_images === undefined || validArticleImageIds(request.required_article_images)))));
  if (item.shotWeights !== undefined && (!Array.isArray(item.shotWeights) || item.shotWeights.length !== item.shots?.length || !item.shotWeights.every(weight => Number.isFinite(weight) && weight > 0))) return false;
  if (item.shotWeightsAudioId !== undefined && typeof item.shotWeightsAudioId !== "string") return false;
  return (item.avatarQuality === undefined || ["economy", "advanced"].includes(item.avatarQuality)) && (item.sourceAudioAssetId === undefined || typeof item.sourceAudioAssetId === "string") && (item.speechModelCode === undefined || typeof item.speechModelCode === "string") && (item.speechSettings === undefined || Boolean(item.speechSettings && typeof item.speechSettings === "object" && !Array.isArray(item.speechSettings))) && (item.coverEngine === undefined || ["local", "codebuddy"].includes(item.coverEngine)) && (item.coverInstruction === undefined || typeof item.coverInstruction === "string") && (item.coverReferenceJobId === undefined || typeof item.coverReferenceJobId === "string") && strings.every(key => typeof item[key as keyof ProductionDraft] === "string") && numbers.every(key => typeof item[key as keyof ProductionDraft] === "number" && Number.isFinite(item[key as keyof ProductionDraft])) &&
    ["single", "multi"].includes(item.avatarMode) && Array.isArray(item.shots) && item.shots.every(shot => typeof shot.avatar_id === "string" && typeof shot.duration === "number" && Number.isFinite(shot.duration)) &&
    Array.isArray(item.captions) && item.captions.every(segment => typeof segment.id === "string" && typeof segment.text === "string" && Number.isFinite(segment.start) && Number.isFinite(segment.end)) &&
    Array.isArray(item.layers) && item.layers.every(layer => typeof layer.text === "string" && typeof layer.color === "string" && [layer.x, layer.y, layer.font_size, layer.rotation].every(Number.isFinite)) &&
    Boolean(item.style && typeof item.style.font === "string" && typeof item.style.color === "string" && typeof item.style.outline_color === "string" && [item.style.font_size, item.style.outline_width].every(Number.isFinite) && ["top", "middle", "bottom"].includes(item.style.position)) &&
    Boolean(item.mask && typeof item.mask.enabled === "boolean" && typeof item.mask.color === "string" && [item.mask.opacity, item.mask.roundness].every(Number.isFinite)) &&
    typeof item.removeSilence === "boolean" && typeof item.metadataDirty === "boolean" && metadataValid(item.metadata) && metadataValid(item.metadataBase) && (item.videoAspect === undefined || item.videoAspect === "landscape" || item.videoAspect === "portrait") && requestsValid && effectDraftValid && (item.editEffectRequestsBySource === undefined || Boolean(item.editEffectRequestsBySource && typeof item.editEffectRequestsBySource === "object" && !Array.isArray(item.editEffectRequestsBySource) && Object.entries(item.editEffectRequestsBySource).every(([source, request]) => request && request.source_job_id === source && typeof request.request_id === "string" && typeof request.project_id === "string" && request.options && typeof request.options === "object" && !Array.isArray(request.options))));
}
export function stableSignature(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableSignature).join(",")}]`;
  if (value && typeof value === "object") return `{${Object.keys(value).filter(key => (value as Record<string, unknown>)[key] !== undefined).sort().map(key => `${JSON.stringify(key)}:${stableSignature((value as Record<string, unknown>)[key])}`).join(",")}}`;
  return JSON.stringify(value) ?? "null";
}
export type DraftChange = <K extends keyof ProductionDraft>(key: K, value: ProductionDraft[K]) => boolean | void;

/** Omit only neutral defaults so old drafts and presets retain their signatures. */
export function narrationExtraSettings(input: Record<string, unknown>): Omit<SpeechValues, "speed" | "emotion"> {
  const output: Omit<SpeechValues, "speed" | "emotion"> = {};
  if (input.pitch != null && input.pitch !== 0) output.pitch = Number(input.pitch);
  if (input.volume != null && input.volume !== 1) output.volume = Number(input.volume);
  if (input.emotion_audio_asset_id) output.emotion_audio_asset_id = String(input.emotion_audio_asset_id);
  if (input.emotion_prompt) output.emotion_prompt = String(input.emotion_prompt);
  if (input.emotion_strength != null) output.emotion_strength = Number(input.emotion_strength);
  if (input.model_parameters && typeof input.model_parameters === "object" && !Array.isArray(input.model_parameters)
      && Object.keys(input.model_parameters).length) output.model_parameters = { ...input.model_parameters as NonNullable<SpeechValues["model_parameters"]> };
  return output;
}
export function narrationDraftValues(form: ProductionDraft): SpeechValues {
  return { ...form.speechSettings, speed: form.speed, emotion: form.emotion };
}
export function narrationDraftOptions(form: ProductionDraft) {
  return { voice_id: form.voiceId, ...narrationDraftValues(form),
    ...(form.speechModelCode && form.speechModelCode !== "provider-default" ? { model_code: form.speechModelCode } : {}) };
}

/** Compare effective settings so API defaults and omitted optional IDs stay equivalent. */
export function canonicalProductionOptions(kind: ProductionKind, input: Record<string, unknown>, audioDuration = 0): Record<string, unknown> {
  const fontNames: Record<string, string> = { "微软雅黑": "Microsoft YaHei", "黑体": "SimHei", "宋体": "SimSun" };
  const font = (value: unknown) => fontNames[String(value)] || value || "Microsoft YaHei";
  const color = (value: unknown, fallback: string) => String(value || fallback).toLowerCase();
  if (kind === "narration" && input.source_audio_asset_id) return { source_audio_asset_id: input.source_audio_asset_id, source_audio_version: input.source_audio_version, audio_source_creation_id: input.audio_source_creation_id, audio_source_revision: input.audio_source_revision, confirmed_audio_content: true };
  if (kind === "narration") return { voice_id: input.voice_id || "", speed: Number(input.speed ?? 1), emotion: input.emotion === "normal" ? "neutral" : input.emotion || "neutral",
    ...(input.model_code && input.model_code !== "provider-default" ? { model_code: input.model_code } : {}), ...narrationExtraSettings(input) };
  if (kind === "avatar") {
    const shots = Array.isArray(input.shots) ? input.shots as { avatar_id: string; duration?: number | null }[] : [];
    const unset = shots.filter(shot => shot.duration == null).length;
    const remaining = audioDuration - shots.reduce((sum, shot) => sum + (shot.duration || 0), 0);
    return { shots: shots.map(shot => ({ avatar_id: shot.avatar_id, duration: shot.duration == null ? remaining / Math.max(1, unset) : shot.duration })) };
  }
  if (kind === "edit") {
    if (input.effect_id || input.engine === "talkcraft" || input.engine === "adu") return { ...(input.engine ? { engine: input.engine } : {}), instruction: input.effect_id ? String(input.instruction || "") : resolveEditInstruction(input.instruction), ...(input.effect_id ? { effect_id: input.effect_id, effect_revision: input.effect_revision, reference_edit_job_id: input.reference_edit_job_id || null } : {}) };
    const style = input.style && typeof input.style === "object" ? input.style as Record<string, unknown> : {};
    return { captions: (Array.isArray(input.captions) ? input.captions as CaptionSegment[] : []).map(row => ({ id: String(row.id), start: row.start, end: row.end, text: row.text, overlay_asset_id: row.overlay_asset_id || null })),
      style: { font: font(style.font), font_size: Number(style.font_size ?? 36), color: color(style.color, "#ffffff"), outline_color: color(style.outline_color, "#121212"), outline_width: Number(style.outline_width ?? 2), position: style.position || "bottom" },
      title: input.title || "", subtitle: input.subtitle || "", bgm_asset_id: input.bgm_asset_id || null, voice_volume: Number(input.voice_volume ?? 1), bgm_volume: Number(input.bgm_volume ?? .3), remove_silence: input.remove_silence === true, template: input.template || "none" };
  }
  if (kind === "cover") {
    if (input.engine === "codebuddy") return { engine: "codebuddy", width: Number(input.width ?? 1080), height: Number(input.height ?? 1920), instruction: input.instruction || "", reference_cover_job_id: input.reference_cover_job_id || null };
    const mask = input.mask && typeof input.mask === "object" ? input.mask as Record<string, unknown> : {};
    return { at: Number(input.at ?? 0), width: Number(input.width ?? 1080), height: Number(input.height ?? 1920), font: font(input.font), template: input.template || "default",
      layers: (Array.isArray(input.layers) ? input.layers as CoverLayer[] : []).map(layer => ({ text: layer.text, x: layer.x, y: layer.y, font_size: Number(layer.font_size ?? 96), color: color(layer.color, "#ffffff"), rotation: Number(layer.rotation ?? 0) })),
      mask: { enabled: mask.enabled === true, color: color(mask.color, "#000000"), opacity: Number(mask.opacity ?? .45), roundness: Number(mask.roundness ?? 0) }, background_asset_id: input.background_asset_id || null };
  }
  return input;
}
