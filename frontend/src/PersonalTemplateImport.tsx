import { useRef, useState } from "react";
import { editEffectsApi } from "./edit-effects-api";

/** Upload goes only to the loopback workbench; never to the management server. */
export function PersonalTemplateImport({ id, disabled, onReady, onError }: {
  id: string; disabled?: boolean; onReady: () => Promise<unknown> | void; onError: (error: unknown) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  async function importFile(file?: File) {
    if (!file || busy || disabled) return;
    setBusy(true);
    try {
      if (file.size > 128 * 1024 * 1024) throw new Error("模板文件不能超过128MB。");
      await editEffectsApi.importPersonal(id, file);
      await onReady();
    } catch (error) { onError(error); }
    finally { setBusy(false); if (input.current) input.current.value = ""; }
  }
  return <div>
    <input ref={input} type="file" accept=".motion,.zip" hidden aria-label="选择个人模板包" onChange={event => void importFile(event.target.files?.[0])} />
    <button type="button" className="pd-secondary" disabled={disabled || busy} onClick={() => input.current?.click()}>{busy ? "正在检查模板…" : "导入个人模板包"}</button>
    <small>个人包仅保存在本机当前账号下。</small>
  </div>;
}
