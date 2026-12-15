import { useEffect, useId, useRef, useState } from "react";
import AudioWaveform from "../production/AudioWaveform";
import { productionAssetFile, type ProductionAsset } from "../production-api";
import "./generation-inputs.css";

export interface VoicePickerProps {
  assets: ProductionAsset[];
  value: string;
  onChange: (id: string) => void;
  disabled?: boolean;
  active?: boolean;
  onAdd?: () => void;
  label?: string;
  optionNotes?: Record<string, string>;
}

/** Shared input only. The caller owns cloning, model requirements and generation. */
export default function VoicePicker({ assets, value, onChange, disabled = false, active = true, onAdd, label = "选择声音", optionNotes = {} }: VoicePickerProps) {
  const id = useId();
  const voices = assets.filter(asset => asset.kind === "voice");
  const selected = voices.find(asset => asset.id === value);
  const [previewOpen, setPreviewOpen] = useState(false);
  const preview = useRef<HTMLDivElement>(null);
  useEffect(() => { setPreviewOpen(false); }, [value]);
  useEffect(() => { if (!active) setPreviewOpen(false); }, [active]);
  useEffect(() => {
    const audio = preview.current?.querySelector("audio");
    return () => { audio?.pause(); };
  }, [active, previewOpen, selected?.id]);

  return <div className="generation-input generation-voice-input">
    <div className="generation-input-heading">
      <label htmlFor={id}>{label}</label>
      {onAdd && <button type="button" className="generation-input-link" disabled={disabled || !active} onClick={onAdd}>添加声音</button>}
    </div>
    <div className="generation-input-row">
      <select id={id} aria-label={label} value={selected ? value : ""} disabled={disabled || !active} onChange={event => onChange(event.target.value)}>
        <option value="">选择声音</option>
        {voices.map(asset => <option key={asset.id} value={asset.id} disabled={asset.available === false}>{asset.name}{asset.available === false ? ` · ${asset.reason || "暂不可用"}` : optionNotes[asset.id] ? ` · ${optionNotes[asset.id]}` : ""}</option>)}
      </select>
      <button type="button" className="generation-input-button" disabled={!selected || !active} aria-expanded={active && previewOpen && Boolean(selected)} aria-controls={active && previewOpen && selected ? `${id}-preview` : undefined} onClick={() => setPreviewOpen(previous => !previous)}>{active && previewOpen ? "收起试听" : "试听"}</button>
    </div>
    {!voices.length && <p className="generation-input-empty">还没有声音，请先添加声音样本。</p>}
    {value && !selected && voices.length > 0 && <p className="generation-input-empty" role="status">之前选择的声音暂不可用，请重新选择。</p>}
    {selected?.available === false && <p className="generation-input-empty" role="status">{selected.reason || "当前声音暂不可用，请选择其他声音。"}</p>}
    {active && previewOpen && selected && <div ref={preview} id={`${id}-preview`} className="generation-input-preview"><AudioWaveform key={selected.id} src={productionAssetFile(selected)} label="声音样本" duration={selected.duration} compact /></div>}
  </div>;
}
