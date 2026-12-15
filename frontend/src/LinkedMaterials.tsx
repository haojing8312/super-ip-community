import { createPortal } from "react-dom";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useState } from "react";
import { ProductionModal } from "./production/common";
import MaterialBrowser from "./MaterialBrowser";
import { materialApi, type MaterialItem, type MaterialRef } from "./material-library-api";
import "./material-library.css";
import "./async-task-notice.css";

export default function LinkedMaterials({ value, onChange, disabled, onAuthError, onReadinessChange }: {
  value: MaterialRef[]; onChange: (refs: MaterialRef[]) => boolean | void; disabled?: boolean; onAuthError: (error: unknown) => void;
  onReadinessChange?: (ready: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<MaterialItem[]>([]);
  const [error, setError] = useScopedError();
  const identity = value.map(i => `${i.id}:${i.version}`).join(",");
  useEffect(() => {
    let alive = true;
    if (!value.length) { setItems([]); setError(""); onReadinessChange?.(true); return; }
    onReadinessChange?.(false);
    const read = () => void materialApi.select(value).then(v => { if (alive) { setItems(v.items); setError(""); onReadinessChange?.(v.items.every(i => !!i.description.trim() || i.analysis_status === "succeeded")); } }).catch(e => { if (alive) { setError(e instanceof Error ? e : "素材暂不可读，请重新选择。"); onReadinessChange?.(false); if (isAuthenticationError(e)) onAuthError(e); } });
    read(); const timer = setInterval(read, 4000);
    return () => { alive = false; clearInterval(timer); };
  }, [identity, open]);
  return <section className="ml-linked" aria-label="关联素材"><header><h3>关联素材</h3><button type="button" className="pd-secondary" disabled={disabled} onClick={() => setOpen(true)}>从素材库选择 / 上传</button></header>
    {value.length ? <><div className="ml-linked-items">{items.slice(0, 8).map(item => <span key={item.id}>{item.name}<button type="button" aria-label={`移除关联 ${item.name}`} disabled={disabled} onClick={() => onChange(value.filter(i => i.id !== item.id))}>×</button></span>)}</div><p>已关联 {value.length} 份，AI会按口播内容选择合适片段。<button type="button" className="pd-text-button" disabled={disabled} onClick={() => onChange([])}>清空关联</button></p></> : <p>可选自己的照片和视频，让画面更贴合内容。</p>}
    {error && <p className="pd-error-text" role="alert">{error}<button type="button" disabled={disabled} onClick={() => setOpen(true)}>重新选择</button></p>}
    {items.some(i => !i.description.trim() && i.analysis_status !== "succeeded") && <p>关联素材尚未整理完成，可等待整理，或在素材详情补充画面说明。</p>}
    {open && createPortal(<div className="async-task-notice-modal ml-selection-modal"><ProductionModal title="关联素材" wide onClose={() => setOpen(false)}><MaterialBrowser selecting initial={value} onChoose={onChange} onClose={() => setOpen(false)} onAuthError={onAuthError} /></ProductionModal></div>, document.body)}
  </section>;
}
