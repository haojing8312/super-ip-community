import type { SpeechValues } from "../speech-controls";
export type CloudComposerDraft = {
  localText: string; voiceId: string; avatarId: string;
  audioId: string; audioMode: "current" | "existing";
  modelCode: string; speechValues: SpeechValues;
  quality?: "economy" | "advanced";
  narrationRequestId: string; videoRequestId: string; selectedJob: string;
  narrationJobId?: string; videoJobId?: string;
};
export const emptyCloudComposerDraft = (): CloudComposerDraft => ({ localText: "", voiceId: "", avatarId: "", audioId: "", audioMode: "current", modelCode: "provider-default", speechValues: { speed: 1, emotion: "neutral" }, narrationRequestId: "", videoRequestId: "", selectedJob: "" });
export function isCloudComposerDraft(value: unknown): value is CloudComposerDraft {
  if (!value || typeof value !== "object") return false;
  const v = value as Partial<CloudComposerDraft>;
  const speech = v.speechValues;
  if (!speech || typeof speech !== "object" || Array.isArray(speech)) return false;
  if (!( ["pitch", "volume", "emotion_strength"] as const).every(key => speech[key] === undefined || typeof speech[key] === "number" && Number.isFinite(speech[key]))) return false;
  if (!( ["emotion_audio_asset_id", "emotion_prompt"] as const).every(key => speech[key] === undefined || typeof speech[key] === "string")) return false;
  if (speech.model_parameters !== undefined && (!speech.model_parameters || typeof speech.model_parameters !== "object" || Array.isArray(speech.model_parameters) || Object.values(speech.model_parameters).some(item => !["string", "number", "boolean"].includes(typeof item) || typeof item === "number" && !Number.isFinite(item)))) return false;
  return [v.localText, v.voiceId, v.avatarId, v.audioId, v.modelCode, v.narrationRequestId, v.videoRequestId, v.selectedJob].every(item => typeof item === "string")
    && [v.narrationJobId, v.videoJobId].every(item => item === undefined || typeof item === "string")
    && (v.audioMode === "current" || v.audioMode === "existing") && (v.quality === undefined || v.quality === "economy" || v.quality === "advanced")
    && typeof speech.speed === "number" && Number.isFinite(speech.speed) && typeof speech.emotion === "string";
}
