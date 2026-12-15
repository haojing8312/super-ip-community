export type SpeechParameterValue = string | number | boolean;
export type SpeechParameterSchema = {
  type: "number" | "integer" | "string" | "boolean";
  minimum?: number; maximum?: number; multipleOf?: number; maxLength?: number;
  enum?: SpeechParameterValue[]; default?: SpeechParameterValue; title?: string;
};
export type SpeechProfile = {
  revision: string; execution: "local" | "cloud"; provider: string; model_id: string; label: string;
  max_text_length?: number;
  controls: {
    speed: { supported: boolean; min: number; max: number; default: number; step?: number; method: string; detail?: string };
    emotion: { supported: boolean; default: string; choices: string[]; method: string; detail?: string };
    pitch: { supported: boolean; default: number; unit: string; method: string; min?: number; max?: number; step?: number; detail?: string };
    volume?: { supported: boolean; default: number; min: number; max: number; step?: number; method: string; detail?: string };
    prosody?: { supported: boolean; method: string; max_length?: number; detail?: string };
    emotion_reference?: { supported: boolean; method?: string; detail?: string };
    emotion_strength?: { supported: boolean; default: number; min: number; max: number; step?: number; detail?: string };
    parameters?: Record<string, SpeechParameterSchema>;
    pauses: { supported: boolean; unit: string; method: string; syntaxes: string[]; detail?: string };
  };
};
export type SpeechSource = { speech?: SpeechProfile; engine?: string; model?: string; provider?: string; speed?: { supported?: boolean; min?: number; max?: number }; emotion?: { supported?: boolean }; emotions?: string[] };
export type SpeechValues = {
  speed: number; emotion: string; pitch?: number; volume?: number;
  emotion_audio_asset_id?: string; emotion_prompt?: string; emotion_strength?: number;
  model_parameters?: Record<string, SpeechParameterValue>;
};
export function speechTextLength(text: string): number { return Array.from(text).length; }
/** Omit cleared optional inputs; keep meaningful settings for strict model validation. */
export function serializeSpeechValues(values: SpeechValues): SpeechValues {
  const payload = { ...values };
  if (payload.emotion_audio_asset_id === "" || payload.emotion_audio_asset_id == null) delete payload.emotion_audio_asset_id;
  if (payload.emotion_prompt == null || !payload.emotion_prompt.trim()) delete payload.emotion_prompt;
  return payload;
}
export const speechParameterLabels: Record<string, string> = {
  accuracy: "音色相似度", model: "声音版本", need_noise_reduction: "参考录音降噪",
  need_volume_normalization: "参考录音音量归一", language_boost: "语言增强",
};
export function speechParameterOptionLabel(key: string, value: SpeechParameterValue): string {
  if (key !== "language_boost") return String(value);
  const languages: Record<string, string> = { auto: "自动", Chinese: "中文", English: "英语", Japanese: "日语", Korean: "韩语", Cantonese: "粤语", French: "法语", German: "德语", Spanish: "西班牙语", Portuguese: "葡萄牙语", Russian: "俄语", Arabic: "阿拉伯语", Italian: "意大利语" };
  return languages[String(value)] || String(value);
}
export const emotionLabels: Record<string, string> = { neutral: "自然", normal: "正常", happy: "开心", angry: "愤怒", sad: "悲伤" };
export const speechMarkup = /<#|<\/?(?:speak|break|prosody|emphasis|phoneme|say-as)\b|\[\[(?:pause|停顿)(?=[:= \]])|\[(?:停顿|暂停|pause)\s*[:=]?\s*\d+(?:\.\d+)?\s*(?:ms|毫秒|s|秒)\]/i;

function parameterValid(schema: SpeechParameterSchema, value: SpeechParameterValue): boolean {
  if (schema.enum && !schema.enum.includes(value)) return false;
  if (schema.type === "number" || schema.type === "integer") return typeof value === "number" && Number.isFinite(value)
    && (schema.type !== "integer" || Number.isInteger(value))
    && (schema.minimum == null || value >= schema.minimum) && (schema.maximum == null || value <= schema.maximum)
    && (!schema.multipleOf || Math.abs(value / schema.multipleOf - Math.round(value / schema.multipleOf)) < 1e-7);
  return typeof value === schema.type && (schema.type !== "string" || !schema.maxLength || String(value).length <= schema.maxLength);
}

/** Match the existing quote request bound; this is not a provider model limit. */
export function speechProfile(execution: "cloud" | "local", source?: SpeechSource): SpeechProfile {
  if (source?.speech) return execution === "cloud" && source.speech.max_text_length == null
    ? { ...source.speech, max_text_length: 12000 } : source.speech;
  const local = execution === "local";
  return { revision: "speech-controls-v1", execution, provider: source?.provider || source?.engine || execution,
    ...(!local ? { max_text_length: 12000 } : {}),
    model_id: source?.model || (local ? "IndexTTS2" : "provider-default"), label: local ? source?.model || "IndexTTS2" : "云端声音模型",
    controls: {
      speed: { supported: local && source?.speed?.supported === true, min: local ? source?.speed?.min ?? .5 : 1, max: local ? source?.speed?.max ?? 2 : 1, default: 1, step: .05, method: local ? "postprocess" : "fixed", detail: local ? "音频生成后调整语速，保持音高。" : "当前声音仅支持标准语速。" },
      emotion: { supported: local && source?.emotion?.supported === true, default: "neutral", choices: local && source?.emotion?.supported ? source.emotions || ["neutral", "normal", "happy", "angry", "sad"] : ["neutral", "normal"], method: local && source?.emotion?.supported ? "native" : "fixed" },
      pitch: { supported: false, default: 0, unit: "semitones", method: "unsupported", detail: "当前声音暂不支持调整音高。" },
      prosody: { supported: false, method: "unsupported", detail: "当前声音暂不支持调整语调和说话方式。" },
      pauses: { supported: false, unit: "milliseconds", method: "unsupported", syntaxes: [], detail: "暂不支持指定停顿时长；可用标点和换行自然断句。" },
    } };
}

export function speechConflicts(profile: SpeechProfile, values: SpeechValues, text: string): string[] {
  const issues: string[] = [];
  const { speed, emotion, pauses } = profile.controls;
  if (!Number.isFinite(values.speed) || speed.supported && (values.speed < speed.min || values.speed > speed.max)) issues.push(`语速 ${values.speed}× 超出当前模型范围（${speed.min}–${speed.max}×）。`);
  else if (!speed.supported && values.speed !== speed.default) issues.push(`当前模型不支持此前设置的 ${values.speed}× 语速。`);
  if (!emotion.choices.includes(values.emotion)) issues.push(`当前模型不支持此前设置的“${emotionLabels[values.emotion] || values.emotion}”表达。`);
  for (const [key, label, fallback] of [["pitch", "音高", 0], ["volume", "音量", 1], ["emotion_strength", "情绪强度", 1]] as const) {
    const setting = profile.controls[key];
    const value = values[key];
    if (value == null) continue;
    if (!Number.isFinite(value)) issues.push(`${label}设置无效，请重新调整。`);
    else if (!setting?.supported && value !== (setting?.default ?? fallback)) issues.push(`当前模型不支持此前设置的${label}。`);
    else if (setting?.supported && ((setting.min != null && value < setting.min) || (setting.max != null && value > setting.max))) issues.push(`${label}超出当前模型支持的范围。`);
  }
  if (values.emotion_audio_asset_id && !profile.controls.emotion_reference?.supported) issues.push("当前模型不支持情绪参考音频，请调整设置或选择其他模型。");
  if (values.emotion_prompt?.trim() && (!profile.controls.prosody?.supported || profile.controls.prosody.method !== "text")) issues.push("当前模型不支持文字描述的语调设置，请调整设置或选择其他模型。");
  if (values.emotion_prompt && profile.controls.prosody?.max_length && values.emotion_prompt.length > profile.controls.prosody.max_length) issues.push(`语调描述不能超过 ${profile.controls.prosody.max_length} 字。`);
  for (const [key, value] of Object.entries(values.model_parameters || {})) {
    const schema = profile.controls.parameters?.[key];
    const label = speechParameterLabels[key] || schema?.title || "声音参数";
    if (!schema) issues.push(`当前模型不支持此前设置的“${label}”。`);
    else if (!parameterValid(schema, value)) issues.push(`“${label}”超出当前模型支持的范围，请重新选择。`);
  }
  if (!pauses.supported && speechMarkup.test(text)) issues.push("稿件包含不支持的语音控制标记，请移除这些标记后生成，避免将标记读出来。");
  const textLength = speechTextLength(text);
  if (profile.max_text_length && textLength > profile.max_text_length) issues.push(`本次配音最多可提交 ${profile.max_text_length} 字，已超出 ${textLength - profile.max_text_length} 字，请缩短或分段后生成。`);
  return issues;
}

export function resolveSpeechConflicts(profile: SpeechProfile, values: SpeechValues): SpeechValues {
  const { speed, emotion } = profile.controls;
  const validSpeed = Number.isFinite(values.speed) && (speed.supported ? values.speed >= speed.min && values.speed <= speed.max : values.speed === speed.default);
  const resolved = { ...values, speed: validSpeed ? values.speed : speed.default, emotion: emotion.choices.includes(values.emotion) ? values.emotion : emotion.default };
  for (const [key, fallback] of [["pitch", 0], ["volume", 1], ["emotion_strength", 1]] as const) {
    if (values[key] == null) continue;
    const setting = profile.controls[key];
    const valid = Number.isFinite(values[key]) && (setting?.supported
      ? (setting.min == null || values[key]! >= setting.min) && (setting.max == null || values[key]! <= setting.max)
      : values[key] === (setting?.default ?? fallback));
    if (!valid) resolved[key] = setting?.default ?? fallback;
  }
  if (values.emotion_audio_asset_id && !profile.controls.emotion_reference?.supported) delete resolved.emotion_audio_asset_id;
  if (values.emotion_prompt?.trim() && (!profile.controls.prosody?.supported || profile.controls.prosody.method !== "text")) delete resolved.emotion_prompt;
  if (values.model_parameters) {
    const parameters: Record<string, SpeechParameterValue> = {};
    for (const [key, value] of Object.entries(values.model_parameters)) {
      const schema = profile.controls.parameters?.[key];
      if (schema && parameterValid(schema, value)) parameters[key] = value;
      else if (schema?.default != null) parameters[key] = schema.default;
    }
    resolved.model_parameters = parameters;
  }
  return resolved;
}
