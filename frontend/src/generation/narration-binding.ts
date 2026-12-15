import { api, ApiError } from "../api";
import { importManagedAsset, managementApi } from "../management-api";
import type { ProductionAsset } from "../production-api";
import { serializeSpeechValues, type SpeechValues } from "../speech-controls";
import { stableGenerationInput } from "./speech-source";

export type NarrationValues = {
  text: string; voiceId: string; modelCode: string; speech: SpeechValues; source: "generate" | "existing";
  localJob?: { id: string; inputKey: string };
  savedAudio?: { jobId: string; assetId: string };
  applied?: { assetId: string; inputKey: string };
  referenceKey?: string;
};
export type NarrationResult = { jobId: string; fileUrl: string; localAssetId?: string; name: string; duration?: number };
export type NarrationBinding = {
  userId: string; value: NarrationValues; disabled: boolean;
  change: (patch: Partial<NarrationValues>) => boolean;
  onUse: (result: NarrationResult) => Promise<void>;
  onBusy: (busy: boolean) => void;
};
export const emptyNarration = (): NarrationValues => ({ text: "", voiceId: "", modelCode: "rh-indextts2", speech: { speed: 1, emotion: "neutral" }, source: "generate" });
export function validNarration(value: unknown): value is NarrationValues {
  const v = value as NarrationValues;
  return !!v && typeof v.text === "string" && typeof v.voiceId === "string" && typeof v.modelCode === "string"
    && !!v.speech && typeof v.speech.speed === "number" && typeof v.speech.emotion === "string" && ["generate", "existing"].includes(v.source)
    && (!v.localJob || typeof v.localJob.id === "string" && typeof v.localJob.inputKey === "string")
    && (!v.savedAudio || typeof v.savedAudio.jobId === "string" && typeof v.savedAudio.assetId === "string")
    && (!v.applied || typeof v.applied.assetId === "string" && typeof v.applied.inputKey === "string")
    && (v.referenceKey === undefined || typeof v.referenceKey === "string");
}
export function narrationInputKey(value: NarrationValues) {
  return stableGenerationInput({ text: value.text, voiceId: value.voiceId, modelCode: value.modelCode, speech: serializeSpeechValues(value.speech), referenceKey: value.referenceKey });
}
export function narrationReady(value: NarrationValues, selectedId: string) {
  return Boolean(selectedId && (value.source === "existing" || value.applied?.assetId === selectedId && value.applied.inputKey === narrationInputKey(value)));
}
export function localNarrationInputKey(text: string, voice: { id: string; version: number } | undefined, speech: SpeechValues, model: string) {
  return stableGenerationInput({ text: text.trim(), voice, speech: serializeSpeechValues(speech), model, execution: "local" });
}
export async function requireNarrationAccount(userId: string) {
  const session = await api<{ status: string; user?: { id: string } }>("/session");
  if (session.status !== "authenticated" || session.user?.id !== userId) throw new ApiError(409, "generation_account_changed", "账号已变化，请重新打开当前页面。");
}

/** Reuse a saved cloud recording, or import an owned local result. Never starts generation. */
export async function narrationResultAsset(result: NarrationResult, userId: string, savedAssetId?: string): Promise<ProductionAsset> {
  async function requireOwner() {
    await requireNarrationAccount(userId);
  }
  function usable(asset: ProductionAsset) {
    if (asset.kind !== "reference_audio" || !asset.duration || !Number.isFinite(asset.duration) || asset.duration <= 0)
      throw new Error("这段配音还不能使用，请先保存到本机后重试。");
    if (asset.duration > 60) throw new Error("这段配音超过60秒，请缩短口播内容后重新生成。原配音仍可试听和下载。");
    return asset;
  }
  await requireOwner();
  const assetId = result.localAssetId || savedAssetId;
  if (assetId) {
    const asset = (await managementApi.assets()).items.find(item => item.id === assetId);
    if (!asset) throw new Error("这段配音暂不可用，请刷新素材后重试。");
    await requireOwner(); return usable(asset);
  }
  if (result.duration != null && result.duration > 60) throw new Error("这段配音超过60秒，请缩短口播内容后重新生成。原配音仍可试听和下载。");
  const prefix = `/api/management/voice-synthesis/${encodeURIComponent(result.jobId)}/file`;
  if (result.fileUrl !== prefix && !result.fileUrl.startsWith(prefix + "?")) throw new Error("配音来源无法确认，请从已有配音中选择。");
  const response = await fetch(result.fileUrl, { credentials: "same-origin" });
  if (!response.ok) throw new Error("暂时无法读取这段配音，请稍后重试。");
  const blob = await response.blob(); if (!blob.size) throw new Error("配音文件为空，请重新查询原任务。");
  await requireOwner();
  const suffix = blob.type.includes("mpeg") ? ".mp3" : blob.type.includes("flac") ? ".flac" : ".wav";
  const imported = await importManagedAsset(new File([blob], "narration" + suffix, { type: blob.type || "audio/wav" }), "reference_audio", result.name, "", undefined, userId);
  await requireOwner(); return usable(imported.asset);
}
