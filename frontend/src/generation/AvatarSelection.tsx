import { useEffect, useRef, useState, type ReactNode } from "react";
import type { ProductionAsset } from "../production-api";
import AvatarPicker from "../production/AvatarPicker";
import AvatarPreview from "../production/AvatarPreview";
import "./generation-inputs.css";

export type AvatarType = "avatar" | "avatar_image";
export interface AvatarInputCapabilities { image?: boolean; video?: boolean }

export interface AvatarTypeSwitchProps {
  value: AvatarType;
  onChange: (type: AvatarType) => void;
  disabled?: boolean;
  capabilities?: AvatarInputCapabilities;
}

export function AvatarTypeSwitch({ value, onChange, disabled = false, capabilities = {} }: AvatarTypeSwitchProps) {
  return <div className="generation-avatar-types" role="group" aria-label="数字人类型">
    <button type="button" aria-pressed={value === "avatar_image"} disabled={disabled || capabilities.image === false} title={capabilities.image === false ? "当前生成方式不支持图片数字人" : undefined} onClick={() => onChange("avatar_image")}>图片数字人</button>
    <button type="button" aria-pressed={value === "avatar"} disabled={disabled || capabilities.video === false} title={capabilities.video === false ? "当前生成方式不支持视频数字人" : undefined} onClick={() => onChange("avatar")}>视频数字人</button>
  </div>;
}

export interface AvatarSelectionProps {
  assets: ProductionAsset[];
  value: string;
  onChange: (id: string) => void;
  type: AvatarType;
  onTypeChange: (type: AvatarType) => void;
  disabled?: boolean;
  active?: boolean;
  onAdd?: (type: AvatarType) => void;
  onRename?: (asset: ProductionAsset) => void;
  capabilities?: AvatarInputCapabilities;
  aspectFiltered?: boolean;
  children?: ReactNode;
}

/** Caller controls asset/type; execution-specific quality controls compose as children. */
export default function AvatarSelection({ assets, value, onChange, type, onTypeChange, disabled = false, active = true, onAdd, onRename, capabilities, aspectFiltered, children }: AvatarSelectionProps) {
  const choices = assets.filter(asset => asset.kind === type);
  const selected = choices.find(asset => asset.id === value);
  const [previewOpen, setPreviewOpen] = useState(false);
  const holder = useRef<HTMLDivElement>(null);
  useEffect(() => { setPreviewOpen(false); }, [value, type]);
  useEffect(() => { if (!active) setPreviewOpen(false); }, [active]);
  useEffect(() => {
    const video = holder.current?.querySelector<HTMLVideoElement>(".avatar-original-dialog video");
    return () => { video?.pause(); };
  }, [active, previewOpen, selected?.id, type]);

  return <div ref={holder} className="generation-input generation-avatar-input">
    <AvatarTypeSwitch value={type} onChange={onTypeChange} disabled={disabled || !active} capabilities={capabilities} />
    {children}
    <div className="generation-input-heading">
      <span>选择形象</span>
      {onAdd && <button type="button" className="generation-input-link" disabled={disabled || !active} onClick={() => onAdd(type)}>{type === "avatar_image" ? "添加人物照片" : "添加形象视频"}</button>}
    </div>
    <div className="generation-input-row">
      <AvatarPicker assets={choices} value={value} disabled={disabled || !active} onChange={onChange} />
      <button type="button" className="generation-input-button" disabled={!selected || !active} onClick={() => setPreviewOpen(true)}>预览</button>
      {onRename && <button type="button" className="generation-input-link" disabled={disabled || !active || !selected} onClick={() => { if (selected) onRename(selected); }}>改名</button>}
    </div>
    {aspectFiltered && choices.some(a => !a.width || !a.height) && <p className="generation-input-empty">部分形象尚未标注宽高，请预览核对。</p>}
    {aspectFiltered && !choices.length && <p className="generation-input-empty">当前比例下没有这种形象，可更换比例或添加匹配的素材。</p>}
    {value && !selected && choices.length > 0 && <p className="generation-input-empty" role="status">之前选择的形象暂不可用，请重新选择。</p>}
    {active && previewOpen && selected && <AvatarPreview key={selected.id} asset={selected} onClose={() => setPreviewOpen(false)} />}
  </div>;
}
