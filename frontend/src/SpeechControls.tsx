import { emotionLabels, speechConflicts, resolveSpeechConflicts, speechParameterLabels, speechParameterOptionLabel, type SpeechProfile, type SpeechValues } from "./speech-controls";
import "./speech-controls.css";
import { AudioPreview } from "./MediaPreview";

export type EmotionAudioOption = { id: string; name: string; url?: string };
export interface SpeechControlsProps {
  profile: SpeechProfile; values: SpeechValues; text: string;
  onChange: (values: SpeechValues) => void; disabled?: boolean;
  emotionAudioOptions?: EmotionAudioOption[];
  showSpeed?: boolean;
}

export function SpeechSpeedControl({ profile, values, onChange, disabled = false, showDetail = true }: Pick<SpeechControlsProps, "profile" | "values" | "onChange" | "disabled"> & { showDetail?: boolean }) {
  const { speed } = profile.controls;
  if (!speed?.supported) return null;
  return <label className="speech-speed-control">语速 <span>{values.speed.toFixed(2)}×</span><input type="range" aria-label="语速" min={speed.min} max={speed.max} step={speed.step || .05} value={values.speed} disabled={disabled} onChange={event => onChange({ ...values, speed: Number(event.target.value) })} />{showDetail && speed.detail && <small>{speed.detail}</small>}</label>;
}

/** Supply locally owned audio choices; selecting a reference never starts generation. */
export default function SpeechControls({ profile, values, text, onChange, disabled = false, emotionAudioOptions = [], showSpeed = true }: SpeechControlsProps) {
  const { speed, emotion, pitch, volume, prosody, pauses, emotion_reference: reference, emotion_strength: strength } = profile.controls;
  const adjustablePitch = pitch.supported && pitch.min != null && pitch.max != null;
  const adjustableProsody = prosody?.supported && prosody.method === "text";
  const parameters = Object.entries(profile.controls.parameters || {});
  const hasAdvancedSettings = showSpeed && speed.supported || emotion.supported || adjustablePitch || adjustableProsody || volume?.supported || reference?.supported || strength?.supported || pauses.supported || parameters.length > 0;
  const issues = speechConflicts(profile, values, text);
  const parameterIssues = speechConflicts(profile, values, "");
  const selectedReference = emotionAudioOptions.find(item => item.id === values.emotion_audio_asset_id);
  const missingReference = Boolean(reference?.supported && values.emotion_audio_asset_id && !selectedReference);
  if (!hasAdvancedSettings && !issues.length) return null;
  return <div className="speech-controls">
    {issues.length > 0 && <div className="speech-conflicts" role="alert"><strong>{parameterIssues.length ? "请调整声音设置" : "请调整配音文本"}</strong>{issues.map(issue => <p key={issue}>{issue}</p>)}{parameterIssues.length > 0 && <button type="button" disabled={disabled} onClick={() => onChange(resolveSpeechConflicts(profile, values))}>按当前模型调整不兼容参数</button>}</div>}
    {hasAdvancedSettings && <details className="speech-advanced"><summary>高级设置</summary>
      <p className="speech-model">当前模型：<strong>{profile.label}</strong></p>
      {showSpeed && <SpeechSpeedControl profile={profile} values={values} onChange={onChange} disabled={disabled} />}
      {emotion.supported && <label>表达情绪<select aria-label="表达情绪" value={values.emotion} disabled={disabled} onChange={event => onChange({ ...values, emotion: event.target.value })}>{!emotion.choices.includes(values.emotion) && <option value={values.emotion} disabled>{emotionLabels[values.emotion] || values.emotion} · 不适用于当前模型</option>}{emotion.choices.map(value => <option key={value} value={value}>{emotionLabels[value] || value}</option>)}</select></label>}
      {adjustablePitch && <label>音高 <span>{values.pitch ?? pitch.default}</span><input type="range" aria-label="音高" min={pitch.min} max={pitch.max} step={pitch.step ?? 1} value={values.pitch ?? pitch.default} disabled={disabled} onChange={event => onChange({ ...values, pitch: Number(event.target.value) })} />{pitch.detail && <small>{pitch.detail}</small>}</label>}
      {volume?.supported && <label>音量 <span>{(values.volume ?? volume.default).toFixed(2)}×</span><input type="range" aria-label="音量" min={volume.min} max={volume.max} step={volume.step ?? .05} value={values.volume ?? volume.default} disabled={disabled} onChange={event => onChange({ ...values, volume: Number(event.target.value) })} />{volume.detail && <small>{volume.detail}</small>}</label>}
      {adjustableProsody && <label>语调与说话方式<textarea aria-label="语调与说话方式" rows={2} maxLength={prosody.max_length} value={values.emotion_prompt ?? ""} disabled={disabled} onChange={event => onChange({ ...values, emotion_prompt: event.target.value || undefined })} />{prosody.detail && <small>{prosody.detail}</small>}</label>}
      {reference?.supported && <label>情绪参考音频<select aria-label="情绪参考音频" value={values.emotion_audio_asset_id ?? ""} disabled={disabled} onChange={event => onChange({ ...values, emotion_audio_asset_id: event.target.value || undefined })}>
        <option value="">跟随所选声音</option>
        {missingReference && <option value={values.emotion_audio_asset_id} disabled>原情绪参考音频不可用</option>}
        {emotionAudioOptions.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>{reference.detail && <small>{reference.detail}</small>}{!emotionAudioOptions.length && <small>请先在声音库添加参考录音。</small>}{selectedReference?.url && <AudioPreview controls preload="none" aria-label="情绪参考音频试听" src={selectedReference.url} />}{missingReference && <small role="alert">请重新选择情绪参考音频。</small>}</label>}
      {strength?.supported && <label>情绪强度 <span>{values.emotion_strength ?? strength.default}</span><input type="range" aria-label="情绪强度" min={strength.min} max={strength.max} step={strength.step ?? .05} value={values.emotion_strength ?? strength.default} disabled={disabled} onChange={event => onChange({ ...values, emotion_strength: Number(event.target.value) })} />{strength.detail && <small>{strength.detail}</small>}</label>}
      {parameters.map(([key, schema]) => {
        const label = speechParameterLabels[key] || schema.title || "声音参数";
        const value = values.model_parameters?.[key] ?? schema.default;
        const change = (next: string | number | boolean) => onChange({ ...values, model_parameters: { ...values.model_parameters, [key]: next } });
        return <label key={key} className={schema.type === "boolean" ? "speech-checkbox" : undefined}>{label}
          {schema.enum ? <select aria-label={label} value={value == null ? "" : String(value)} disabled={disabled} onChange={event => {
            const selected = schema.enum!.find(item => String(item) === event.target.value);
            if (selected != null) change(selected);
          }}>{value == null && <option value="">请选择</option>}{value != null && !schema.enum.includes(value) && <option value={String(value)} disabled>原设置不适用于当前模型</option>}{schema.enum.map(option => <option key={String(option)} value={String(option)}>{speechParameterOptionLabel(key, option)}</option>)}</select>
            : schema.type === "boolean" ? <input type="checkbox" aria-label={label} checked={value === true} disabled={disabled} onChange={event => change(event.target.checked)} />
              : schema.type === "number" || schema.type === "integer" ? <input type="number" aria-label={label} min={schema.minimum} max={schema.maximum} step={schema.multipleOf ?? (schema.type === "integer" ? 1 : "any")} value={typeof value === "number" ? value : ""} disabled={disabled} onChange={event => change(event.target.value === "" ? "" : Number(event.target.value))} />
                : <input type="text" aria-label={label} maxLength={schema.maxLength} value={typeof value === "string" ? value : ""} disabled={disabled} onChange={event => change(event.target.value)} />}
        </label>;
      })}
      {pauses.supported && <dl className="speech-support">
        {pauses.supported && <div><dt>精确停顿</dt><dd>{pauses.detail || "支持"}</dd></div>}
      </dl>}
    </details>}
  </div>;
}
