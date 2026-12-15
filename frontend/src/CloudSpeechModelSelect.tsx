import { useState } from "react";
import type { CloudContext } from "./cloud-media-api";
import { serializeSpeechValues, speechProfile, type SpeechProfile, type SpeechValues } from "./speech-controls";
import "./speech-controls.css";

export type CloudSpeechModel = {
  model_code: string; label: string; enabled: boolean; unavailable_reason?: string;
  requires_voice_clone: boolean; speech: SpeechProfile;
};

export function cloudSpeechModels(context: CloudContext | null): CloudSpeechModel[] {
  if (!context) return [];
  const available = context.capabilities as typeof context.capabilities & { speech_models?: CloudSpeechModel[] };
  if (Array.isArray(available.speech_models)) return available.speech_models.map(model => model.speech.max_text_length == null
    ? { ...model, speech: speechProfile("cloud", model) } : model);
  return [{ model_code: "provider-default", label: available.speech?.label || "云端声音模型",
    enabled: available.enabled && available.operations.tts?.enabled === true,
    requires_voice_clone: true, speech: speechProfile("cloud", available) }];
}

export function selectedCloudSpeechModel(context: CloudContext | null, modelCode = "provider-default"): CloudSpeechModel {
  return cloudSpeechModels(context).find(item => item.model_code === modelCode) || {
    model_code: modelCode, label: "所选声音模型", enabled: false, requires_voice_clone: true,
    unavailable_reason: context ? "所选模型暂不可用，请选择其他模型或联系管理员。" : "正在读取声音模型…",
    speech: speechProfile("cloud"),
  };
}

/** The initial choice is stable. Availability updates never select a different paid model. */
export function useCloudSpeechModels(context: CloudContext | null) {
  const [modelCode, setModelCode] = useState("provider-default");
  const model = selectedCloudSpeechModel(context, modelCode);
  return { modelCode, setModelCode, model, models: cloudSpeechModels(context), profile: model.speech,
    ready: model.enabled, requiresVoiceClone: model.requires_voice_clone };
}

export function cloudSpeechQuoteFields(modelCode: string, values: SpeechValues) {
  return { model_code: modelCode, ...serializeSpeechValues(values) };
}

export interface CloudSpeechModelSelectProps {
  context: CloudContext | null; value: string; onChange: (modelCode: string) => void; disabled?: boolean;
}

// <CloudSpeechModelSelect context={cloud.context} value={speech.modelCode} onChange={speech.setModelCode} />
export default function CloudSpeechModelSelect({ context, value, onChange, disabled = false }: CloudSpeechModelSelectProps) {
  const choices = cloudSpeechModels(context);
  const selected = selectedCloudSpeechModel(context, value);
  return <div className="speech-model-select">
    <label>声音模型<select aria-label="声音模型" value={value} disabled={disabled || !context} onChange={event => onChange(event.target.value)}>
      {!choices.some(item => item.model_code === value) && <option value={value} disabled>{context ? "原声音模型不可用" : "正在读取声音模型…"}</option>}
      {choices.map(item => <option key={item.model_code} value={item.model_code} disabled={!item.enabled}>{item.label}{item.enabled ? "" : " · 暂不可用"}</option>)}
    </select></label>
    {context && !selected.enabled && <p className="speech-help" role="status">{selected.unavailable_reason || "当前模型暂不可用，请选择其他模型或联系管理员。"}</p>}
  </div>;
}
