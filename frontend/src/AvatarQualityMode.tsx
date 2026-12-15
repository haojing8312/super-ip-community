import { useEffect, useState } from "react";
export type AvatarQuality = "economy" | "advanced";
export function useAvatarQuality(available: boolean | undefined) {
  const [choice, setChoice] = useState<AvatarQuality>();
  useEffect(() => {
    if (choice === undefined && available !== undefined) setChoice(available ? "economy" : "advanced");
  }, [available, choice]);
  // Once selected, availability changes must never switch to a more expensive mode.
  return [choice ?? "economy", setChoice] as const;
}
export default function AvatarQualityMode({ value, onChange, disabled, available, alwaysShow = false }: { value: AvatarQuality; onChange: (value: AvatarQuality) => void; disabled?: boolean; available: boolean; alwaysShow?: boolean }) {
  if (!alwaysShow && !available && value === "advanced") return null;
  return <div className="pd-config-block avatar-quality-mode">
    {(alwaysShow || available || value === "economy") && <div className="pd-segmented" aria-label="图片数字人版本">
      {(alwaysShow || available) && <button type="button" disabled={disabled || !available} title={!available ? "普通版暂不可用" : undefined} aria-pressed={value === "economy"} onClick={() => onChange("economy")}>普通版</button>}
      <button type="button" disabled={disabled} aria-pressed={value === "advanced"} onClick={() => onChange("advanced")}>高级版</button>
    </div>}
    <p className="pd-muted">{value === "economy" ? "首次从照片创建可复用的视频模板，再生成完整口播；再次使用同一形象可节省创建费用。人物动作可能重复，生成信息以提交前显示为准。" : "使用照片驱动整段口播，保留原有生成方式。完成后可保存为视频模板。"}</p>
    {!available && (alwaysShow || value === "economy") && <p className="pd-muted" role="status">{alwaysShow ? "普通版暂不可用，可选择高级版或稍后重试。" : "当前选择的版本暂不可用，请选择高级版或稍后重试。"}</p>}
  </div>;
}
