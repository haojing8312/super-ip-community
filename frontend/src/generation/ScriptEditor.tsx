import type { ReactNode } from "react";
import { countCopyWords } from "../writing-api";
import "./script-editor.css";

export default function ScriptEditor({ id, label, value, onChange, disabled, readOnly, rows = 14, className = "", tools, status, footer, placeholder, required }: {
  id?: string; label: string; value: string; onChange: (value: string) => void; disabled?: boolean; readOnly?: boolean;
  rows?: number; className?: string; tools?: ReactNode; status?: ReactNode; footer?: ReactNode; placeholder?: string; required?: boolean;
}) {
  return <div className="generation-script-editor">
    {tools && <div className="generation-script-tools" role="group" aria-label={`${label}工具`}>{tools}</div>}
    {status}
    <textarea id={id} aria-label={label} className={className} rows={rows} maxLength={30000} spellCheck={false}
      value={value} disabled={disabled} readOnly={readOnly} required={required} placeholder={placeholder} onChange={event => onChange(event.target.value)} />
    <div className="generation-script-foot"><span>{countCopyWords(value)} 字</span>
      {footer}</div>
  </div>;
}

export function ScriptCandidate({ body, title, busy, pending, adopted, reason, onAdopt, onDiscard, onUndo, progress, targetWords, label = "AI 改写候选", adoptedLabel = "已采用这次改写" }: {
  body: string; title?: string; busy?: boolean; pending?: boolean; adopted?: boolean; reason?: string;
  onAdopt?: () => void; onDiscard?: () => void; onUndo?: () => void; progress?: ReactNode;
  label?: string; adoptedLabel?: string; targetWords?: number | null;
}) {
  return <section className="generation-script-candidate" aria-label={label} aria-busy={busy}>
    <div className="generation-script-candidate-heading"><h3>{adopted ? adoptedLabel : label}</h3>{progress}</div>
    {!adopted && <><strong>{title}</strong><textarea aria-label="候选正文" readOnly value={body} rows={8} spellCheck={false} /><small>{countCopyWords(body)} 字{targetWords != null && ` · 本次目标约 ${targetWords} 字`}</small><p>当前正文保持不变，采用后用于后续制作。</p></>}
    {reason && <p role="status">{reason}</p>}
    <div className="generation-script-candidate-actions">
      {onAdopt && <button type="button" className="primary" disabled={busy || pending || !!reason || !body.trim()} onClick={onAdopt}>采用这版文案</button>}
      {onDiscard && <button type="button" className="secondary" disabled={busy || pending} onClick={onDiscard}>保留原稿</button>}
      {onUndo && <button type="button" className="secondary" disabled={busy || pending || !!reason} onClick={onUndo}>撤销采用</button>}
    </div>
  </section>;
}
