import { useScopedError } from "./Notifications";
import { useState } from "react";
import { api } from "./api";
import "./EditTaskSupport.css";
import { openDiagnostics } from "./SupportDiagnostics";
import EditSessionPanel from "./EditSessionPanel";

/** Both editing entry points identify the exact execution, never a selected/latest job. */
export default function EditTaskSupport({ scope, id, onAuthError }: {
  scope: "production" | "ai-edit"; id: string; onAuthError: (error: unknown) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [sessionOpen, setSessionOpen] = useState(false);
  const [error, setError] = useScopedError();
  const base = `/edit-task-support/${scope}/${encodeURIComponent(id)}`;
  async function openFolder() {
    setBusy(true); setError("");
    try {
      await api(`${base}/open-folder`, { method: "POST" });
    } catch (failure) {
      setError(failure instanceof Error ? failure : "操作未完成，请重试。");
      onAuthError(failure);
    } finally { setBusy(false); }
  }
  return <div className="ee-task-support">
    <button type="button" className="pd-text-button" onClick={() => setSessionOpen(true)}>查看制作过程</button>
    <button type="button" className="pd-text-button" disabled={busy} onClick={() => void openFolder()}>打开任务文件夹</button>
    <button type="button" className="pd-text-button" disabled={busy} onClick={() => openDiagnostics({ scope, identifier: id })}>查看故障资料</button>
    {error && <p role="alert">{error}</p>}
    {sessionOpen && <EditSessionPanel base={base} onClose={() => setSessionOpen(false)} />}
  </div>;
}
