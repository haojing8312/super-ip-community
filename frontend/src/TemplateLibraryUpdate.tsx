import type { TemplateLibrarySnapshot } from "./template-library-state";
import "./template-library-update.css";
const refreshIcon = new URL("./template-update-icons/arrow-repeat.svg", import.meta.url).href;

export default function TemplateLibraryUpdate({ value, onCheck, compact = false, disabled = false }: {
  value: Pick<TemplateLibrarySnapshot, "checking" | "updateError" | "feedback">;
  onCheck: () => void; compact?: boolean; disabled?: boolean;
}) {
  const failed = Boolean(value.updateError);
  if (compact && !failed && !value.checking) return null;
  return <div className={`template-library-update${compact ? " is-compact" : ""}`} aria-busy={value.checking}>
    {value.feedback && <span role="status" aria-live="polite" className={failed ? "is-error" : ""}>{value.feedback}</span>}
    {(!compact || failed) && <button type="button" className="template-update-button" disabled={disabled || value.checking} onClick={onCheck}>
      {!compact && <img src={refreshIcon} alt="" aria-hidden="true" />}{value.checking ? "正在检查…" : compact ? "重试" : "检查更新"}
    </button>}
  </div>;
}
