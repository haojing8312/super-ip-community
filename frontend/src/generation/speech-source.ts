import type { MediaAsset } from "../api";
import type { CloudJob, CloudSpeechInput } from "../cloud-media-api";
import { serializeSpeechValues, type SpeechValues } from "../speech-controls";

export function speechInputControls(values: SpeechValues): CloudSpeechInput["controls"] {
  const input = serializeSpeechValues(values);
  return { speed: input.speed, emotion: input.emotion === "normal" ? "neutral" : input.emotion,
    pitch: input.pitch ?? 0, volume: input.volume ?? 1, emotion_audio_asset_id: input.emotion_audio_asset_id ?? null,
    emotion_prompt: input.emotion_prompt ?? null, emotion_strength: input.emotion_strength ?? null, dialect: null,
    model_parameters: input.model_parameters ?? {} };
}
export function stableGenerationInput(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableGenerationInput).join(",")}]`;
  if (value !== null && typeof value === "object") return `{${Object.entries(value).filter(([, item]) => item !== undefined).sort(([a], [b]) => a.localeCompare(b)).map(([key, item]) => `${JSON.stringify(key)}:${stableGenerationInput(item)}`).join(",")}}`;
  return JSON.stringify(value) ?? "null";
}
/** Unknown historical inputs never qualify as the current script's narration. */
export function matchesSpeechInput(job: CloudJob | undefined, input: {
  text: string; voice?: Pick<MediaAsset, "id" | "version">; modelCode: string; values: SpeechValues;
  assets: Pick<MediaAsset, "id" | "version">[];
}): boolean {
  const source = job?.speech_input;
  if (!source || !input.voice || job?.operation !== "tts" || source.text !== input.text || source.voice.id !== input.voice.id || source.voice.version !== input.voice.version || source.model_code !== input.modelCode) return false;
  if (stableGenerationInput(source.controls) !== stableGenerationInput(speechInputControls(input.values))) return false;
  if (source.controls.emotion_audio_asset_id) {
    const current = input.assets.find(asset => asset.id === source.controls.emotion_audio_asset_id);
    if (!current || !source.emotion_audio || current.id !== source.emotion_audio.id || current.version !== source.emotion_audio.version) return false;
  }
  return true;
}
